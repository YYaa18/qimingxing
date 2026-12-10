"""Declarative plugin tool effects and fail-closed policy intersection.

Tool names are never used to infer permissions. Effects and path roles come from
validated manifest metadata; worker, event, session and plugin permission objects
can only narrow the resulting capability envelope.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_PATH_ROLE_KEY = "x-qmx-path-role"
_PATH_ROLES = {"read", "write"}
_EFFECT_FIELDS = {"read_fs", "write_fs", "network", "exec_process", "host_capabilities"}
_MACROS = {"WORKSPACE", "PLUGIN_DIR", "PLUGIN_DATA"}


class EffectPolicyError(ValueError):
    """Malformed or unknown tool effect/path metadata."""


@dataclass(frozen=True)
class ToolEffect:
    read_fs: bool = False
    write_fs: bool = False
    network: bool = False
    exec_process: bool = False
    host_capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("read_fs", "write_fs", "network", "exec_process"):
            if not isinstance(getattr(self, name), bool):
                raise EffectPolicyError(f"Tool effect {name} must be boolean")
        capabilities = self.host_capabilities
        if isinstance(capabilities, str) or not isinstance(capabilities, (tuple, list, set, frozenset)):
            raise EffectPolicyError("Tool effect host_capabilities must be a list")
        if any(not isinstance(item, str) or not item.strip() for item in capabilities):
            raise EffectPolicyError("Tool effect host_capabilities contains an invalid name")
        object.__setattr__(
            self, "host_capabilities", tuple(sorted({item.strip() for item in capabilities}))
        )


@dataclass(frozen=True)
class ToolEffectDecision:
    """The narrowed envelope; ``allowed`` is the only authorization decision."""

    allowed: bool
    reasons: tuple[str, ...] = ()
    read_paths: tuple[str, ...] = ()
    write_paths: tuple[str, ...] = ()
    network: bool = False
    domains: tuple[str, ...] = ()
    exec_process: bool = False
    host_capabilities: tuple[str, ...] = ()


def parse_tool_effect(raw: object) -> ToolEffect:
    if not isinstance(raw, Mapping):
        raise EffectPolicyError("Tool effects must be an object")
    unknown = set(raw) - _EFFECT_FIELDS
    if unknown:
        raise EffectPolicyError("Tool effects contain unknown fields")
    for name in ("read_fs", "write_fs", "network", "exec_process"):
        if name not in raw or not isinstance(raw[name], bool):
            raise EffectPolicyError(f"Tool effect {name} must be explicitly boolean")
    return ToolEffect(
        read_fs=raw["read_fs"],
        write_fs=raw["write_fs"],
        network=raw["network"],
        exec_process=raw["exec_process"],
        host_capabilities=raw.get("host_capabilities", ()),
    )


def _walk_schema(node: object, prefix: str = "") -> Iterable[tuple[str, object]]:
    if not isinstance(node, Mapping):
        raise EffectPolicyError("Parameter schema must be an object")
    yield prefix, node
    properties = node.get("properties", {})
    if not isinstance(properties, Mapping):
        raise EffectPolicyError("Parameter schema properties must be an object")
    for name, child in properties.items():
        if not isinstance(name, str) or not name:
            raise EffectPolicyError("Parameter schema contains an invalid property name")
        path = f"{prefix}.{name}" if prefix else name
        yield from _walk_schema(child, path)


def parse_path_roles(parameters_schema: object) -> dict[str, str]:
    """Return dotted argument paths carrying a validated ``x-qmx-path-role``."""
    roles: dict[str, str] = {}
    for path, node in _walk_schema(parameters_schema):
        assert isinstance(node, Mapping)
        if _PATH_ROLE_KEY not in node:
            continue
        role = node[_PATH_ROLE_KEY]
        if not isinstance(role, str) or role not in _PATH_ROLES:
            raise EffectPolicyError("x-qmx-path-role must be read or write")
        if not path or path in roles:
            raise EffectPolicyError("x-qmx-path-role requires a unique parameter path")
        roles[path] = role
    return roles


def _schema_at(parameters_schema: object, dotted_path: str) -> Mapping[str, Any]:
    node = parameters_schema
    for part in dotted_path.split("."):
        if not isinstance(node, Mapping):
            raise EffectPolicyError("Path role references a non-object parameter")
        properties = node.get("properties", {})
        if not isinstance(properties, Mapping) or part not in properties:
            raise EffectPolicyError("Path role references an unknown parameter")
        node = properties[part]
    if not isinstance(node, Mapping):
        raise EffectPolicyError("Path role parameter schema must be an object")
    return node


def _argument_at(arguments: object, dotted_path: str) -> tuple[bool, object]:
    if not isinstance(arguments, Mapping):
        raise EffectPolicyError("Tool arguments must be an object")
    if dotted_path in arguments:
        return True, arguments[dotted_path]
    value: object = arguments
    for part in dotted_path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return False, None
        value = value[part]
    return True, value


def extract_declared_paths(
    parameters_schema: object,
    arguments: object,
) -> dict[str, tuple[str, ...]]:
    """Extract only paths explicitly annotated in the parameter schema.

    Missing optional arguments are ignored; present arguments with malformed
    shapes fail closed rather than falling back to argument-name heuristics.
    """
    roles = parse_path_roles(parameters_schema)
    result: dict[str, list[str]] = {"read": [], "write": []}
    for path, role in roles.items():
        schema = _schema_at(parameters_schema, path)
        present, value = _argument_at(arguments, path)
        if not present:
            continue
        if schema.get("type") == "array":
            if not isinstance(value, (list, tuple)):
                raise EffectPolicyError("Declared path array argument must be a list")
            values = list(value)
        else:
            values = [value]
        for item in values:
            if not isinstance(item, str) or not item.strip():
                raise EffectPolicyError("Declared path argument must be a non-empty string")
            result[role].append(item.strip())
    return {role: tuple(paths) for role, paths in result.items()}


def _field(source: object, name: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _normalize_path(raw: object, variables: Mapping[str, str]) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise EffectPolicyError("Policy paths must be non-empty strings")
    value = raw.strip()
    for macro, replacement in variables.items():
        value = value.replace(f"${macro}", replacement)
    if "$" in value:
        raise EffectPolicyError("Policy path contains an unknown macro")
    try:
        return os.path.realpath(os.path.expanduser(value))
    except (OSError, ValueError):
        raise EffectPolicyError("Policy path is invalid") from None


def _path_list(source: object, name: str, variables: Mapping[str, str]) -> tuple[str, ...] | None:
    value = _field(source, name)
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise EffectPolicyError(f"Policy {name} must be a list")
    return tuple(dict.fromkeys(_normalize_path(item, variables) for item in value))


def _within(path: str, roots: Iterable[str]) -> bool:
    return any(path == root or path.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


def _intersect_roots(left: tuple[str, ...] | None, right: tuple[str, ...] | None) -> tuple[str, ...] | None:
    if left is None:
        return right
    if right is None:
        return left
    narrowed: set[str] = set()
    for a in left:
        for b in right:
            if _within(a, (b,)):
                narrowed.add(a)
            elif _within(b, (a,)):
                narrowed.add(b)
    return tuple(sorted(narrowed))


def _domains(source: object) -> tuple[str, ...] | None:
    value = _field(source, "allowed_domains")
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise EffectPolicyError("Policy allowed_domains must be a list")
    result: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise EffectPolicyError("Policy allowed_domains contains an invalid domain")
        domain = item.strip().lower().lstrip(".").rstrip(".")
        if not domain or "*" in domain or "/" in domain or ":" in domain or " " in domain:
            raise EffectPolicyError("Policy allowed_domains contains an invalid domain")
        result.add(domain)
    return tuple(sorted(result))


def _intersect_domains(left: tuple[str, ...] | None, right: tuple[str, ...]) -> tuple[str, ...]:
    if left is None:
        return right
    narrowed: set[str] = set()
    for a in left:
        for b in right:
            if a == b or a.endswith("." + b):
                narrowed.add(a)
            elif b.endswith("." + a):
                narrowed.add(b)
    return tuple(sorted(narrowed))


def _capabilities(source: object) -> tuple[str, ...] | None:
    value = _field(source, "host_capabilities")
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise EffectPolicyError("Policy host_capabilities must be a list")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise EffectPolicyError("Policy host_capabilities contains an invalid name")
    return tuple(sorted({item.strip() for item in value}))


def authorize_tool_effect(
    effect: ToolEffect | object,
    *,
    parameters_schema: object,
    arguments: object,
    policies: Iterable[object] = (),
    permissions: object | None = None,
    path_variables: Mapping[str, str] | None = None,
) -> ToolEffectDecision:
    """Intersect a declared effect with every supplied policy (logical AND).

    ``permissions`` is the plugin's own manifest permission ceiling. Worker,
    event and session-like objects are independent additional ceilings. Missing
    policy objects never imply authorization for a requested capability.
    """
    if not isinstance(effect, ToolEffect):
        effect = parse_tool_effect(effect)
    if isinstance(policies, (str, bytes)) or not isinstance(policies, Iterable):
        raise EffectPolicyError("Policies must be an iterable")
    policy_list = list(policies)
    sources = ([permissions] if permissions is not None else []) + policy_list
    variables = dict(path_variables or {})
    if any(not isinstance(key, str) or key not in _MACROS or not isinstance(value, str) for key, value in variables.items()):
        raise EffectPolicyError("Invalid path variable bindings")

    declared = extract_declared_paths(parameters_schema, arguments)
    roles = parse_path_roles(parameters_schema)
    reasons: list[str] = []
    read_roots: tuple[str, ...] | None = None
    write_roots: tuple[str, ...] | None = None
    network = effect.network
    domains: tuple[str, ...] | None = None
    capabilities: tuple[str, ...] | None = None
    shell_allowed = False
    shell_known = False
    shell_denied = False

    for source in sources:
        try:
            readable = _path_list(source, "readable_paths", variables)
            if readable is None:
                readable = _path_list(source, "allowed_paths", variables)
            if readable is None:
                readable = _path_list(source, "writable_paths", variables)
            read_roots = _intersect_roots(read_roots, readable)
            writable = _path_list(source, "writable_paths", variables)
            write_roots = _intersect_roots(write_roots, writable)

            if not bool(_field(source, "allow_network", True)):
                network = False
            if _field(source, "egress_policy", "allowlist_only") == "deny":
                network = False
            source_domains = _domains(source)
            if source_domains is not None:
                domains = _intersect_domains(domains, source_domains)
            source_capabilities = _capabilities(source)
            if source_capabilities is not None:
                capabilities = (
                    source_capabilities
                    if capabilities is None
                    else tuple(sorted(set(capabilities) & set(source_capabilities)))
                )
            if _field(source, "shell_policy") is not None:
                shell_known = True
                if _field(source, "shell_policy") not in ("allow", "confirm"):
                    shell_denied = True
                else:
                    shell_allowed = True
        except EffectPolicyError as exc:
            reasons.append(str(exc))
            network = False
            read_roots = ()
            write_roots = ()
            domains = ()
            capabilities = ()
            shell_allowed = False
            shell_denied = True

    if not policy_list and permissions is None:
        # Even a zero-effect declaration needs an explicit execution context.
        reasons.append("No permission policy supplied")

    try:
        read_paths = tuple(_normalize_path(path, variables) for path in declared["read"])
        write_paths = tuple(_normalize_path(path, variables) for path in declared["write"])
    except EffectPolicyError as exc:
        reasons.append(str(exc))
        read_paths = ()
        write_paths = ()
    if any(role == "read" for role in roles.values()) and not effect.read_fs:
        reasons.append("Declared read path requires read_fs")
    if any(role == "write" for role in roles.values()) and not effect.write_fs:
        reasons.append("Declared write path requires write_fs")
    if effect.read_fs:
        if not read_roots:
            reasons.append("No readable path intersection")
        elif any(not _within(path, read_roots) for path in read_paths):
            reasons.append("Declared read path is outside the readable intersection")
    elif read_paths:
        reasons.append("Read path supplied without read_fs")
    if effect.write_fs:
        if not write_roots:
            reasons.append("No writable path intersection")
        elif any(not _within(path, write_roots) for path in write_paths):
            reasons.append("Declared write path is outside the writable intersection")
    elif write_paths:
        reasons.append("Write path supplied without write_fs")

    if effect.network:
        if not policy_list:
            reasons.append("Network requires an execution policy")
        if not network:
            reasons.append("Network denied by policy")
        if not domains:
            reasons.append("Network requires a non-empty domain intersection")
    domains = domains or ()
    if effect.exec_process:
        if not policy_list or not shell_known or not shell_allowed or shell_denied:
            reasons.append("Process execution denied by shell policy")
    host_capabilities = tuple(sorted(set(effect.host_capabilities) & set(capabilities or ())))
    if effect.host_capabilities and host_capabilities != effect.host_capabilities:
        reasons.append("Host capabilities denied by policy intersection")

    allowed = not reasons
    return ToolEffectDecision(
        allowed=allowed,
        reasons=tuple(dict.fromkeys(reasons)),
        read_paths=(read_paths or (read_roots or ())) if effect.read_fs and allowed else (),
        write_paths=(write_paths or (write_roots or ())) if effect.write_fs and allowed else (),
        network=bool(effect.network and network and domains and allowed),
        domains=domains if effect.network and allowed else (),
        exec_process=bool(effect.exec_process and shell_known and shell_allowed and not shell_denied and allowed),
        host_capabilities=host_capabilities if allowed else (),
    )


# Explicit alias for callers that model this as a pure intersection operation.
intersect_tool_effect = authorize_tool_effect
