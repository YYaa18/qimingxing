"""Strict, data-only parsing and validation for ``qmx-plugin.yaml``.

No YAML tag is ever constructed. JSON Schemas are restricted to a small,
non-recursive subset so that neither manifest loading nor form projection can
trigger remote resolution or unbounded schema traversal.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from brain.plugins.effects import ToolEffect, parse_path_roles, parse_tool_effect
from brain.utils import get_app_version

PLUGIN_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,62}$"
SECRET_SENTINEL_PREFIX = "keychain:com.qimingxing.plugin-secret:"
PATH_ROLE_KEY = "x-qmx-path-role"
SECRET_KEY = "x-qmx-secret"
SUPPORTED_PLATFORMS = frozenset({"darwin", "win32", "linux"})
HOOK_POINTS = frozenset(
    {
        "turn/pre_step",
        "tools/pre_execute",
        "tools/guard",
        "tools/post_execute",
        "tools/result",
        "turn/stopping",
        "llm/request_error",
    }
)

# v1 dependencies name host services, never other plugins. Keep this registry
# explicit: adding a host service is a reviewed host capability change.
HOST_SERVICES = frozenset(
    {
        "browser.tabs",
        "calendar.create",
        "calendar.list",
        "clipboard.read",
        "desktop.action",
        "desktop.get_selection",
        "mail.draft",
        "mail.search",
        "notes.create",
        "notes.search",
        "reminders.list",
        "reminders.mutate",
        "http.fetch",
        "filesystem.read",
        "filesystem.write",
    }
)

# Only these keywords are accepted. In particular $ref, $dynamicRef, recursive
# anchors, conditionals, dependencies and propertyNames are intentionally absent.
_SCHEMA_KEYS = frozenset(
    {
        "type", "title", "description", "default", "examples", "enum", "const",
        "properties", "required", "additionalProperties", "minProperties",
        "maxProperties", "items", "minItems", "maxItems", "uniqueItems",
        "minLength", "maxLength", "pattern", "minimum", "maximum",
        "exclusiveMinimum", "exclusiveMaximum", "multipleOf", SECRET_KEY,
        PATH_ROLE_KEY,
    }
)
_SCHEMA_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean", "null"})
_SCHEMA_MAPS = {"properties"}
_SCHEMA_LISTS = {"required", "examples", "enum"}
_SCHEMA_BOOL_FIELDS = {"additionalProperties", "uniqueItems", SECRET_KEY}
_SCHEMA_NUMERIC_FIELDS = {
    "minProperties", "maxProperties", "minItems", "maxItems", "minLength",
    "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
}
_JSONSCALAR_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "null": type(None)}


class PluginManifestError(ValueError):
    """A manifest is malformed, unsafe, or incompatible with this host."""


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader variant that rejects duplicate mapping keys at every depth."""


def _construct_unique_mapping(loader: UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    result: dict[Any, Any] = {}
    # Yield first so ordinary recursive YAML aliases can be constructed; the
    # strict JSON walker below rejects those cycles explicitly and safely.
    yield result
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in result
        except TypeError:
            raise PluginManifestError("YAML mapping keys must be scalar") from None
        if duplicate:
            raise PluginManifestError(f"Duplicate YAML key: {key!r}")
        result[key] = loader.construct_object(value_node, deep=deep)


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def _strict_json(value: Any, *, label: str = "value") -> Any:
    """Reject YAML objects/aliases, non-string keys and non-finite numbers.

    Both nesting and total entries are bounded before recursive schema walkers
    or JSON serializers see the value. YAML aliases may share acyclic values,
    but each occurrence is copied and counts toward the entry budget.
    """
    active: set[int] = set()
    entries = 0
    max_depth = 64
    max_entries = 10_000

    def walk(item: Any, depth: int) -> Any:
        nonlocal entries
        entries += 1
        if entries > max_entries:
            raise PluginManifestError(f"{label} exceeds the JSON entry limit")
        if depth > max_depth:
            raise PluginManifestError(f"{label} exceeds the JSON nesting limit")
        if item is None or isinstance(item, (str, bool, int)):
            return item
        if isinstance(item, float):
            if item != item or item in (float("inf"), float("-inf")):
                raise PluginManifestError(f"{label} must contain finite JSON values")
            return item
        if isinstance(item, (list, Mapping)):
            if id(item) in active:
                raise PluginManifestError(f"{label} must not contain recursive aliases")
            active.add(id(item))
            try:
                if isinstance(item, list):
                    return [walk(child, depth + 1) for child in item]
                result: dict[str, Any] = {}
                for key, child in item.items():
                    if not isinstance(key, str):
                        raise PluginManifestError(f"{label} keys must be strings")
                    result[key] = walk(child, depth + 1)
                return result
            finally:
                active.remove(id(item))
        raise PluginManifestError(f"{label} must contain only JSON values")

    return walk(value, 0)


def _validate_schema_keyword_types(node: Mapping[str, Any]) -> None:
    schema_type = node.get("type")
    if schema_type is not None:
        types = [schema_type] if isinstance(schema_type, str) else schema_type
        if not isinstance(types, list) or not types or any(item not in _SCHEMA_TYPES for item in types):
            raise PluginManifestError("Schema type must name supported JSON types")
        if len(set(types)) != len(types):
            raise PluginManifestError("Schema type contains duplicates")
    for key in _SCHEMA_MAPS:
        if key in node and not isinstance(node[key], Mapping):
            raise PluginManifestError(f"Schema {key} must be an object")
    for key in _SCHEMA_LISTS:
        if key in node and (not isinstance(node[key], list) or (key == "required" and any(not isinstance(x, str) for x in node[key]))):
            raise PluginManifestError(f"Schema {key} must be an array")
    if "required" in node and len(set(node["required"])) != len(node["required"]):
        raise PluginManifestError("Schema required contains duplicates")
    for key in _SCHEMA_BOOL_FIELDS:
        if key in node and not isinstance(node[key], bool):
            raise PluginManifestError(f"Schema {key} must be boolean")
    for key in _SCHEMA_NUMERIC_FIELDS:
        if key in node:
            value = node[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise PluginManifestError(f"Schema {key} must be numeric")
            if key in {"minProperties", "maxProperties", "minItems", "maxItems", "minLength", "maxLength"} and (not isinstance(value, int) or value < 0):
                raise PluginManifestError(f"Schema {key} must be a non-negative integer")
            if key == "multipleOf" and value <= 0:
                raise PluginManifestError("Schema multipleOf must be positive")
    if "pattern" in node:
        if not isinstance(node["pattern"], str):
            raise PluginManifestError("Schema pattern must be a string")
        try:
            re.compile(node["pattern"])
        except re.error:
            raise PluginManifestError("Schema pattern is invalid") from None
    if SECRET_KEY in node and node[SECRET_KEY] and schema_type not in (None, "string"):
        raise PluginManifestError("Secret fields must be strings")
    if PATH_ROLE_KEY in node and node[PATH_ROLE_KEY] not in {"read", "write"}:
        raise PluginManifestError("x-qmx-path-role must be read or write")
    if PATH_ROLE_KEY in node:
        types = {schema_type} if isinstance(schema_type, str) else set(schema_type or ())
        if types == {"array"}:
            if not isinstance(node.get("items"), Mapping) or node["items"].get("type") != "string":
                raise PluginManifestError("Array path-role fields must contain strings")
        elif types != {"string"}:
            raise PluginManifestError("Path-role fields must be strings or arrays of strings")


def validate_schema(schema: Any, *, label: str = "schema") -> dict[str, Any]:
    """Validate and return a JSON-safe member of the controlled schema subset."""
    if not isinstance(schema, Mapping):
        raise PluginManifestError(f"{label} must be an object")
    clean = _strict_json(schema, label=label)
    seen: set[int] = set()

    def walk(node: Any, path: str) -> None:
        if not isinstance(node, Mapping):
            raise PluginManifestError(f"{label}.{path} must be a schema object")
        if id(node) in seen:
            raise PluginManifestError(f"{label} must not contain recursive schemas")
        seen.add(id(node))
        unknown = set(node) - _SCHEMA_KEYS
        if unknown:
            raise PluginManifestError(f"{label}.{path} contains unsupported keyword(s): {', '.join(sorted(unknown))}")
        _validate_schema_keyword_types(node)
        if node.get(SECRET_KEY) and "default" in node:
            raise PluginManifestError("Secret fields must not declare defaults")
        if "default" in node:
            if any(_get_path(node["default"], field)[0] for field in secret_paths(node)):
                raise PluginManifestError("Defaults must not contain secret fields")
            if next(Draft202012Validator(dict(node)).iter_errors(node["default"]), None) is not None:
                raise PluginManifestError(f"{label}.{path}.default does not satisfy its schema")
        if "enum" in node and not node["enum"]:
            raise PluginManifestError(f"{label}.{path}.enum must not be empty")
        if "additionalProperties" in node and isinstance(node["additionalProperties"], Mapping):
            walk(node["additionalProperties"], f"{path}.additionalProperties")
        if "items" in node:
            walk(node["items"], f"{path}.items")
        properties = node.get("properties", {})
        if any(not isinstance(name, str) or not name for name in properties):
            raise PluginManifestError(f"{label}.{path}.properties contains an invalid name")
        for name, child in properties.items():
            walk(child, f"{path}.properties.{name}")
        seen.remove(id(node))

    walk(clean, "")
    try:
        Draft202012Validator.check_schema(clean)
    except SchemaError as exc:
        # Do not echo schema values (defaults may be sensitive).
        raise PluginManifestError(f"{label} is not a valid JSON Schema") from None
    return clean


def secret_paths(schema: Mapping[str, Any]) -> tuple[str, ...]:
    """Return dotted property paths marked ``x-qmx-secret``."""
    result: list[str] = []

    def walk(node: Mapping[str, Any], prefix: str) -> None:
        for name, child in node.get("properties", {}).items():
            path = f"{prefix}.{name}" if prefix else name
            if child.get(SECRET_KEY):
                result.append(path)
            elif child.get("type") == "object":
                walk(child, path)

    walk(schema, "")
    return tuple(sorted(set(result)))


def _get_path(values: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    current: Any = values
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _set_path(values: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    current = values
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = value


def _delete_path(values: dict[str, Any], path: str) -> None:
    parts = path.split(".")
    current: Any = values
    for part in parts[:-1]:
        if not isinstance(current, dict) or part not in current:
            return
        current = current[part]
    if isinstance(current, dict):
        current.pop(parts[-1], None)


def secret_sentinel(plugin_id: str, field_path: str) -> str:
    """Build the only permitted on-disk representation of a plugin secret.

    Top-level fields retain the documented ``<id>:<field>`` account. Nested
    fields use dotted paths, which remain stable across generations and epochs.
    """
    if not re.fullmatch(PLUGIN_ID_PATTERN, plugin_id) or not field_path:
        raise PluginManifestError("Invalid secret sentinel identity")
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in field_path.split(".")):
        raise PluginManifestError("Invalid secret field path")
    return f"{SECRET_SENTINEL_PREFIX}{plugin_id}:{field_path}"


def _relative_path(value: str, *, label: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value or value.startswith("~"):
        raise PluginManifestError(f"{label} must be a safe relative POSIX path")
    if value.startswith("/") or PureWindowsPath(value).is_absolute() or PureWindowsPath(value).drive:
        raise PluginManifestError(f"{label} must be relative")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts or value.endswith("/") or ":" in value:
        raise PluginManifestError(f"{label} must not contain traversal")
    if value != path.as_posix():
        raise PluginManifestError(f"{label} must be normalized")
    return value


def _host_name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", value):
        raise PluginManifestError("Host service/capability names must be dotted lowercase identifiers")
    return value


def _domain(value: str) -> str:
    if not isinstance(value, str):
        raise PluginManifestError("allowed_domains entries must be strings")
    domain = value.strip().lower().rstrip(".")
    if not domain or len(domain) > 253 or "*" in domain or "/" in domain or ":" in domain:
        raise PluginManifestError("allowed_domains contains an invalid domain")
    labels = domain.split(".")
    if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
        raise PluginManifestError("allowed_domains contains an invalid domain")
    return domain


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    @model_validator(mode="before")
    @classmethod
    def accept_yaml_arrays_for_tuples(cls, value: Any) -> Any:
        # YAML sequences are lists; strict scalar validation must not reject
        # these ordinary sequences before the per-field validators can run.
        if not isinstance(value, Mapping):
            return value
        result = dict(value)
        for name, field in cls.model_fields.items():
            if field.annotation and getattr(field.annotation, "__origin__", None) is tuple and isinstance(result.get(name), list):
                result[name] = tuple(result[name])
        return result


class PluginPermissions(_StrictModel):
    allow_network: bool = False
    allowed_domains: tuple[str, ...] = ()
    readable_paths: tuple[str, ...] = ()
    writable_paths: tuple[str, ...] = ()
    host_capabilities: tuple[str, ...] = ()

    @field_validator("allowed_domains")
    @classmethod
    def normalize_domains(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted({_domain(item) for item in value}))

    @field_validator("host_capabilities")
    @classmethod
    def validate_capabilities(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        names = {_host_name(item) for item in value}
        unknown = names - HOST_SERVICES
        if unknown:
            raise ValueError(f"Unknown host capabilities: {', '.join(sorted(unknown))}")
        return tuple(sorted(names))

    @field_validator("readable_paths", "writable_paths")
    @classmethod
    def validate_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        result: set[str] = set()
        for raw in value:
            if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
                raise ValueError("Permission paths must be non-empty strings")
            item = raw.strip()
            if ".." in PurePosixPath(item).parts:
                raise ValueError("Permission paths must not contain traversal")
            if item.startswith("$"):
                if not re.fullmatch(r"\$(?:WORKSPACE|PLUGIN_DIR|PLUGIN_DATA)(?:/.*)?", item):
                    raise ValueError("Only $WORKSPACE, $PLUGIN_DIR and $PLUGIN_DATA macros are supported")
            else:
                # Absolute, explicitly user-authorized directories only. No
                # implicit ~ expansion and no credential/config blacklist access.
                if not item.startswith("/") or ".." in PurePosixPath(item).parts:
                    raise ValueError("Permission paths must be controlled macros or absolute authorized directories")
                lower = item.lower()
                if PurePosixPath(item) in {PurePosixPath("/etc"), PurePosixPath("/usr"), PurePosixPath("/bin"), PurePosixPath("/sbin"), PurePosixPath("/var"), PurePosixPath("/System"), PurePosixPath("/Library"), PurePosixPath("/private")}:
                    raise ValueError("Permission paths must reference user-authorized directories")
                if any(part in lower for part in ("/.ssh", "/.aws", "/.kube", "/.qimingxing")) or lower.endswith(("/config.yaml", "/credentials.json", "/secrets.json", "/secrets.yaml")):
                    raise ValueError("Permission path targets a protected credential/config location")
            result.add(item)
        return tuple(sorted(result))


def _specifier_set(value: str) -> SpecifierSet:
    """Accept documented space-separated ranges as well as PEP 440 commas."""
    normalized = re.sub(r"(?<=[0-9A-Za-z*+!])\s+(?=[<>=!~])", ",", value.strip())
    if not normalized or ",," in normalized:
        raise InvalidSpecifier("Empty specifier clause")
    return SpecifierSet(normalized)


class PluginEngines(_StrictModel):
    qimingxing: str

    @field_validator("qimingxing")
    @classmethod
    def validate_specifier(cls, value: str) -> str:
        try:
            _specifier_set(value)
        except InvalidSpecifier:
            raise ValueError("engines.qimingxing must be a valid PEP 440 specifier") from None
        return value


class PluginCommand(_StrictModel):
    name: str
    description: str = Field(min_length=1)
    input_hint: str = ""
    risk: Literal["safe", "confirm", "blocked"] = "safe"
    template: str | None = None
    card_template: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value):
            raise ValueError("Command name must be a safe lowercase slug")
        return value

    @field_validator("template")
    @classmethod
    def validate_inline_template(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value) > 64 * 1024 or any(ord(char) < 32 and char not in "\n\r\t" for char in value) or "\x7f" in value:
            raise ValueError("Command template must be bounded text without control characters")
        return value

    @field_validator("card_template")
    @classmethod
    def validate_card_template(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _relative_path(value, label="command card_template")
        if not value.endswith(".html"):
            raise ValueError("Command card_template must be a relative .html path")
        return value


class PluginTool(_StrictModel):
    name: str
    description: str = Field(min_length=1)
    default_risk: Literal["safe", "confirm", "blocked"] = "safe"
    read_only: bool = False
    concurrency_safe: bool = False
    effects: dict[str, Any]
    expose_in_router: bool = False
    parameters_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    output_schema: dict[str, Any] | None = None
    card_template: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value):
            raise ValueError("Tool name must be a safe lowercase identifier")
        return value

    @field_validator("effects")
    @classmethod
    def validate_effects(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            parse_tool_effect(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        return _strict_json(value, label="effects")

    @field_validator("parameters_schema")
    @classmethod
    def validate_parameters(cls, value: dict[str, Any]) -> dict[str, Any]:
        schema = validate_schema(value, label="parameters_schema")
        if schema.get("type") != "object":
            raise ValueError("parameters_schema must have type object")
        try:
            parse_path_roles(schema)
        except ValueError as exc:
            raise ValueError(str(exc)) from None
        return schema

    @field_validator("output_schema")
    @classmethod
    def validate_output(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if value is None else validate_schema(value, label="output_schema")

    @field_validator("card_template")
    @classmethod
    def validate_template(cls, value: str | None) -> str | None:
        return None if value is None else _relative_path(value, label="card_template")

    @model_validator(mode="after")
    def validate_router_and_effects(self) -> PluginTool:
        effect = parse_tool_effect(self.effects)
        roles = parse_path_roles(self.parameters_schema)
        if any(role == "read" for role in roles.values()) and not effect.read_fs:
            raise ValueError("Read path parameters require effects.read_fs")
        if any(role == "write" for role in roles.values()) and not effect.write_fs:
            raise ValueError("Write path parameters require effects.write_fs")
        if self.expose_in_router and not (self.read_only and self.default_risk == "safe" and self.concurrency_safe):
            raise ValueError("Router exposure requires read_only, safe and concurrency_safe")
        if self.expose_in_router and any((effect.read_fs, effect.write_fs, effect.network, effect.exec_process, effect.host_capabilities)):
            raise ValueError("Router exposure requires a side-effect-free tool")
        return self

    @property
    def effect(self) -> ToolEffect:
        return parse_tool_effect(self.effects)

    def validate_input(self, values: Any) -> Any:
        return validate_instance(self.parameters_schema, values, label="tool input")

    def validate_structured_output(self, values: Any) -> Any:
        if self.output_schema is None:
            return _strict_json(values, label="tool output")
        return validate_instance(self.output_schema, values, label="tool output")


class PluginHook(_StrictModel):
    point: str
    filter_tools: tuple[str, ...] = ()
    timeout_ms: int = Field(default=1500, ge=1, le=30_000)

    @field_validator("point")
    @classmethod
    def validate_point(cls, value: str) -> str:
        if value not in HOOK_POINTS:
            raise ValueError("Unknown hook point")
        return value

    @field_validator("filter_tools")
    @classmethod
    def validate_filter_tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            if not re.fullmatch(r"[a-z][a-z0-9_]*(?:__[a-z][a-z0-9_]*)?", name):
                raise ValueError("filter_tools must contain safe tool names")
        return tuple(sorted(set(value)))


class PluginCardAction(_StrictModel):
    id: str
    description: str = Field(min_length=1)
    risk: Literal["safe", "confirm", "blocked"] = "safe"
    parameters_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", value):
            raise ValueError("Card action id must be a safe lowercase identifier")
        return value

    @field_validator("parameters_schema")
    @classmethod
    def validate_parameters(cls, value: dict[str, Any]) -> dict[str, Any]:
        schema = validate_schema(value, label="card action parameters_schema")
        if schema.get("type") != "object":
            raise ValueError("Card action parameters_schema must have type object")
        return schema


class PluginContributions(_StrictModel):
    skills: tuple[str, ...] = ()
    workers: tuple[str, ...] = ()
    connectors: tuple[str, ...] = ()
    cards: tuple[str, ...] = ()
    commands: tuple[PluginCommand, ...] = ()
    tools: tuple[PluginTool, ...] = ()
    hooks: tuple[PluginHook, ...] = ()
    card_actions: tuple[PluginCardAction, ...] = ()

    @field_validator("skills", "workers", "connectors", "cards", mode="before")
    @classmethod
    def validate_path_lists(cls, value: Any) -> tuple[str, ...]:
        if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
            raise ValueError("Contribution paths must be arrays")
        paths = tuple(_relative_path(item, label="Contribution path") for item in value)
        if len(set(paths)) != len(paths):
            raise ValueError("Contribution paths must be unique")
        return paths

    @model_validator(mode="after")
    def unique_names(self) -> PluginContributions:
        for field in ("commands", "tools", "card_actions"):
            values = getattr(self, field)
            names = [item.name if hasattr(item, "name") else item.id for item in values]
            if len(set(names)) != len(names):
                raise ValueError(f"Contribution {field} must have unique names")
        # Multiple hooks may intentionally observe the same point with distinct
        # filters/timeouts; their registration identity is not just the point.
        if any(not path.endswith(".html") for path in self.cards):
            raise ValueError("Contributed cards must be relative .html templates")
        if any(tool.card_template is not None and not tool.card_template.endswith(".html") for tool in self.tools):
            raise ValueError("Tool card templates must be relative .html paths")
        return self


class QmxPluginManifest(_StrictModel):
    manifest_version: Literal[1]
    id: str
    version: str
    trust_tier: Literal["declarative", "sandboxed", "in_process_trusted"]
    platforms: tuple[str, ...] = ()
    engines: PluginEngines
    requires: tuple[str, ...] = ()
    permissions: PluginPermissions = Field(default_factory=PluginPermissions)
    config_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    contributes: PluginContributions = Field(default_factory=PluginContributions)
    icon: str | None = None
    docs: tuple[str, ...] = ()
    locale: tuple[str, ...] = ()

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not re.fullmatch(PLUGIN_ID_PATTERN, value):
            raise ValueError("id must be a safe lowercase namespace identifier")
        return value

    @field_validator("version")
    @classmethod
    def validate_version(cls, value: str) -> str:
        try:
            Version(value)
        except InvalidVersion:
            raise ValueError("version must be a valid SemVer") from None
        # packaging.Version accepts extra spellings; the manifest requires SemVer.
        if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", value):
            raise ValueError("version must be a valid SemVer")
        if value.startswith("v") or value != value.strip():
            raise ValueError("version must be a valid SemVer")
        prerelease = value.split("+", 1)[0].partition("-")[2]
        if any(part.isdigit() and len(part) > 1 and part.startswith("0") for part in prerelease.split(".") if part):
            raise ValueError("version must be a valid SemVer")
        return value

    @field_validator("platforms")
    @classmethod
    def validate_platforms(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value) or any(item not in SUPPORTED_PLATFORMS for item in value):
            raise ValueError("platforms contains duplicates or unsupported platforms")
        return value

    @field_validator("requires")
    @classmethod
    def validate_requires(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        names = {_host_name(item) for item in value}
        unknown = names - HOST_SERVICES
        if unknown:
            raise ValueError(f"requires may only name built-in host services: {', '.join(sorted(unknown))}")
        return tuple(sorted(names))

    @field_validator("config_schema")
    @classmethod
    def validate_config_schema(cls, value: dict[str, Any]) -> dict[str, Any]:
        schema = validate_schema(value, label="config_schema")
        if schema.get("type") != "object":
            raise ValueError("config_schema must have type object")
        for path in secret_paths(schema):
            present, default = _get_path(schema, path)
            node = schema
            for part in path.split("."):
                node = node["properties"][part]
            if node.get(SECRET_KEY) and present and "default" in node:
                raise ValueError("Secret fields must not declare defaults")
        return schema

    @field_validator("icon")
    @classmethod
    def validate_icon(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _relative_path(value, label="icon")
        if not value.endswith(".svg"):
            raise ValueError("icon must be a relative .svg path")
        return value

    @field_validator("docs", "locale")
    @classmethod
    def validate_static_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        paths = tuple(_relative_path(item, label="Static metadata path") for item in value)
        if len(set(paths)) != len(paths):
            raise ValueError("Static metadata paths must be unique")
        return paths

    @model_validator(mode="after")
    def validate_trust_payload(self) -> QmxPluginManifest:
        tier = self.trust_tier
        if tier == "declarative":
            # Declarative plugins never carry executable handlers. Cards/templates
            # are inert static payloads; tools/hooks require Tier 1/2.
            if self.contributes.tools or self.contributes.hooks or self.contributes.card_actions:
                raise ValueError("Tools, hooks and card actions require sandboxed or in_process_trusted trust")
        elif tier == "sandboxed":
            # Runtime entry existence is verified by the package scanner/kernel;
            # no manifest field may smuggle an inproc_entry.py into Tier 1.
            if any(item.lower().endswith("runtime/inproc_entry.py") for item in (*self.docs, *self.locale, *self.contributes.skills, *self.contributes.workers, *self.contributes.connectors, *self.contributes.cards)):
                raise ValueError("Tier 1 cannot declare an in-process runtime entry")
        if self.contributes.commands and tier == "declarative" and any(cmd.risk != "safe" for cmd in self.contributes.commands):
            raise ValueError("Tier-0 commands must be safe; side-effect commands require a runtime-backed tier")
        if self.contributes.cards and self.icon is not None and self.icon in self.contributes.cards:
            raise ValueError("icon must not also be contributed as a card")
        return self

    @property
    def secret_fields(self) -> tuple[str, ...]:
        return secret_paths(self.config_schema)

    def config_defaults(self) -> dict[str, Any]:
        """Project Layer-1 defaults without exposing any schema internals."""
        result: dict[str, Any] = {}

        def walk(node: Mapping[str, Any], prefix: str) -> None:
            if prefix and "default" in node and not node.get(SECRET_KEY):
                _set_path(result, prefix, _strict_json(node["default"], label="config default"))
            for name, child in node.get("properties", {}).items():
                walk(child, f"{prefix}.{name}" if prefix else name)

        walk(self.config_schema, "")
        return result

    def _reject_plaintext_secrets(self, values: Mapping[str, Any]) -> None:
        for path in self.secret_fields:
            present, value = _get_path(values, path)
            if present and value is not None:
                if not isinstance(value, str) or not value.startswith(SECRET_SENTINEL_PREFIX):
                    raise PluginManifestError(f"Secret field {path} must use a keychain sentinel")
                if value != secret_sentinel(self.id, path):
                    raise PluginManifestError(f"Secret field {path} has the wrong sentinel identity")

    def validate_config(self, values: Any) -> dict[str, Any]:
        """Validate a complete config, rejecting plaintext secret fields.

        Call :meth:`compose_config` before validation when defaults should be
        applied. ``None`` means no configured value for optional fields.
        """
        clean = _strict_json(values, label="config")
        if not isinstance(clean, dict):
            raise PluginManifestError("Config values must be an object")
        self._reject_plaintext_secrets(clean)
        return validate_instance(self.config_schema, clean, label="config")

    def compose_config(self, patch_values: Mapping[str, Any] | None = None, local_values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Compose defaults -> global patch -> narrow local scope.

        Patch secret values must already be keychain sentinels. Local scopes may
        override ordinary values but cannot remove secret bindings. The final
        object is schema-validated and secret plaintext is never accepted.
        """
        if patch_values is not None and not isinstance(patch_values, Mapping):
            raise PluginManifestError("Patch config must be an object")
        if local_values is not None and not isinstance(local_values, Mapping):
            raise PluginManifestError("Local config must be an object")
        def merge(target: dict[str, Any], source: Mapping[str, Any]) -> None:
            for name, value in source.items():
                if isinstance(value, Mapping) and isinstance(target.get(name), dict):
                    merge(target[name], value)
                else:
                    target[name] = _strict_json(value, label="config")

        composed = self.config_defaults()
        for layer in (patch_values or {}, local_values or {}):
            merge(composed, layer)
            for path in self.secret_fields:
                present, value = _get_path(layer, path)
                if present and value is None:
                    raise PluginManifestError("Secret fields cannot be cleared through config composition")
                if present:
                    _set_path(composed, path, value)
        return self.validate_config(composed)

    def check_compatibility(self, *, host_version: str | None = None, platform: str | None = None) -> None:
        """Fail activation on an incompatible host or current OS platform."""
        current = host_version if host_version is not None else get_app_version()
        try:
            compatible = Version(current) in _specifier_set(self.engines.qimingxing)
        except InvalidVersion:
            raise PluginManifestError("Host version is invalid") from None
        if not compatible:
            raise PluginManifestError(f"Plugin {self.id} requires qimingxing {self.engines.qimingxing}, host is {current}")
        current_platform = platform if platform is not None else sys.platform
        if self.platforms and current_platform not in self.platforms:
            raise PluginManifestError(f"Plugin {self.id} does not support platform {current_platform}")

    def masked_config(self, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Return schema defaults plus config with all secret values masked."""
        result = self.compose_config(values)
        for path in self.secret_fields:
            present, _ = _get_path(result, path)
            if present:
                _set_path(result, path, "********")
        return result


def validate_instance(schema: Mapping[str, Any], value: Any, *, label: str) -> Any:
    """Validate a JSON instance against an already controlled schema."""
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(value), key=lambda error: list(error.absolute_path))
    if errors:
        # Field paths are safe; messages/values can contain secrets, so never
        # include offending values or arbitrary schema text in the exception.
        paths = [".".join(str(part) for part in error.absolute_path) or "<root>" for error in errors[:5]]
        raise PluginManifestError(f"{label} validation failed at: {', '.join(paths)}")
    return _strict_json(value, label=label)


def load_manifest(path: str | Path, *, host_version: str | None = None, platform: str | None = None) -> QmxPluginManifest:
    """Read one bounded YAML manifest using SafeLoader with duplicate rejection."""
    source = Path(path)
    try:
        with source.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
    except OSError:
        raise PluginManifestError("Plugin manifest is unreadable") from None
    if len(raw) > 1024 * 1024:
        raise PluginManifestError("Plugin manifest exceeds the 1 MiB limit")
    try:
        value = yaml.load(raw.decode("utf-8"), Loader=UniqueKeyLoader)
    except (UnicodeDecodeError, yaml.YAMLError):
        raise PluginManifestError("Plugin manifest is not valid safe YAML") from None
    if not isinstance(value, Mapping):
        raise PluginManifestError("Plugin manifest must be a mapping")
    try:
        manifest = QmxPluginManifest.model_validate(_strict_json(value, label="manifest"))
    except ValidationError as exc:
        # Pydantic errors may include input values. Expose locations only.
        locations = [".".join(str(part) for part in error["loc"]) or "<root>" for error in exc.errors()[:8]]
        raise PluginManifestError(f"Invalid plugin manifest at: {', '.join(locations)}") from None
    manifest.check_compatibility(host_version=host_version, platform=platform)
    return manifest


__all__ = [
    "HOST_SERVICES",
    "HOOK_POINTS",
    "QmxPluginManifest",
    "PluginCommand",
    "PluginCardAction",
    "PluginContributions",
    "PluginEngines",
    "PluginHook",
    "PluginManifestError",
    "PluginPermissions",
    "PluginTool",
    "SECRET_SENTINEL_PREFIX",
    "SUPPORTED_PLATFORMS",
    "load_manifest",
    "secret_paths",
    "secret_sentinel",
    "validate_instance",
    "validate_schema",
]
