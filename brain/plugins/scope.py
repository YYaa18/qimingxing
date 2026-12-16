"""Immutable, narrow-only plugin activation scopes.

A scope is an authorization snapshot, not an activation request. Local worker
and session overlays can only remove capabilities from an already active host
scope. Event-trigger contexts additionally apply the rule's code-plugin
allowlist, with an absent allowlist selecting no executable plugins.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any

from brain.plugins.manifest import HOOK_POINTS, PluginPermissions, PluginTool

TRUST_TIERS = frozenset({"declarative", "sandboxed", "in_process_trusted"})
ACTIVE_STATUSES = frozenset({"active", "degraded"})
HOST_PLUGIN_ID = "__host__"
_PERMISSION_FIELDS = frozenset(
    {"allow_network", "allowed_domains", "readable_paths", "writable_paths", "host_capabilities"}
)


class ScopeError(ValueError):
    """A scope is invalid or an overlay attempts to widen authorization."""


def deep_freeze(value: Any) -> Any:
    """Return an isolated immutable snapshot of ordinary hook payload values."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: deep_freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(deep_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(deep_freeze(item) for item in value)
    if is_dataclass(value) and not isinstance(value, type):
        # Clone mutable dataclasses before freezing so caller-owned trace/result
        # objects are never modified. Frozen dataclasses still get isolated
        # nested containers through the same path.
        import copy

        clone = copy.copy(value)
        for item in fields(clone):
            object.__setattr__(clone, item.name, deep_freeze(getattr(clone, item.name)))
        return clone
    return value


def _names(value: Iterable[str] | str | None, *, label: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise ScopeError(f"{label} must be an array of names")
    result = tuple(value)
    if any(not isinstance(item, str) or not item for item in result):
        raise ScopeError(f"{label} contains an invalid name")
    return tuple(dict.fromkeys(result))


def _path_within(path: str, root: str) -> bool:
    candidate = PurePosixPath(path)
    parent = PurePosixPath(root)
    return candidate == parent or parent in candidate.parents


def _domain_within(domain: str, root: str) -> bool:
    return domain == root or domain.endswith("." + root)


def _permission_snapshot(value: PluginPermissions | Mapping[str, Any] | None) -> Mapping[str, Any]:
    raw = value.model_dump(mode="json") if isinstance(value, PluginPermissions) else value
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping) or set(raw) - _PERMISSION_FIELDS:
        raise ScopeError("permissions contain unknown fields")
    result: dict[str, Any] = {}
    network = raw.get("allow_network", False)
    if not isinstance(network, bool):
        raise ScopeError("allow_network must be boolean")
    result["allow_network"] = network
    for name in ("allowed_domains", "readable_paths", "writable_paths", "host_capabilities"):
        items = raw.get(name, ())
        if isinstance(items, str) or not isinstance(items, (list, tuple, set, frozenset)):
            raise ScopeError(f"{name} must be an array")
        normalized = tuple(sorted(set(items)))
        if any(not isinstance(item, str) or not item or ".." in PurePosixPath(item).parts for item in normalized):
            raise ScopeError(f"{name} contains an invalid entry")
        result[name] = normalized
    return deep_freeze(result)


def _narrow_permissions(
    current: Mapping[str, Any], overlay: PluginPermissions | Mapping[str, Any] | None
) -> Mapping[str, Any]:
    if overlay is None:
        return current
    requested = _permission_snapshot(overlay)
    if requested["allow_network"] and not current["allow_network"]:
        raise ScopeError("local scope cannot enable network access")
    result = dict(current)
    result["allow_network"] = current["allow_network"] and requested["allow_network"]
    for name in ("allowed_domains", "readable_paths", "writable_paths"):
        candidates = requested[name]
        roots = current[name]
        if name == "allowed_domains":
            allowed = [item for item in candidates if any(_domain_within(item, root) for root in roots)]
        else:
            allowed = [item for item in candidates if any(_path_within(item, root) for root in roots)]
        if len(allowed) != len(candidates):
            raise ScopeError(f"local {name} exceeds the frozen plugin scope")
        result[name] = tuple(sorted(set(allowed)))
    unknown = set(requested["host_capabilities"]) - set(current["host_capabilities"])
    if unknown:
        raise ScopeError("local host capabilities exceed the frozen plugin scope")
    result["host_capabilities"] = requested["host_capabilities"]
    return deep_freeze(result)


@dataclass(frozen=True)
class FrozenPluginTool:
    """The immutable authorization-relevant projection of a plugin tool."""

    name: str
    default_risk: str = "safe"
    read_only: bool = False
    concurrency_safe: bool = False
    effects: Mapping[str, Any] | None = None
    parameters_schema: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ScopeError("tool name must be non-empty")
        if self.default_risk not in {"safe", "confirm", "blocked"}:
            raise ScopeError("invalid tool default_risk")
        if not isinstance(self.read_only, bool) or not isinstance(self.concurrency_safe, bool):
            raise ScopeError("tool flags must be boolean")
        for name in ("effects", "parameters_schema"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, Mapping):
                raise ScopeError(f"tool {name} must be an object")
            object.__setattr__(self, name, deep_freeze(value) if value is not None else None)


def _tool_snapshot(value: PluginTool | FrozenPluginTool | Mapping[str, Any]) -> FrozenPluginTool:
    if isinstance(value, FrozenPluginTool):
        return value
    if isinstance(value, PluginTool):
        return FrozenPluginTool(
            name=value.name,
            default_risk=value.default_risk,
            read_only=value.read_only,
            concurrency_safe=value.concurrency_safe,
            effects=value.effects,
            parameters_schema=value.parameters_schema,
        )
    if not isinstance(value, Mapping) or not isinstance(value.get("name"), str):
        raise ScopeError("tools must contain named tool definitions")
    allowed = {"name", "default_risk", "read_only", "concurrency_safe", "effects", "parameters_schema"}
    if set(value) - allowed:
        raise ScopeError("tool snapshot contains unknown fields")
    return FrozenPluginTool(**dict(value))


@dataclass(frozen=True)
class PluginScopeOverlay:
    """A local worker/session/event ceiling; every field is subtractive."""

    plugins: tuple[str, ...] | None = None
    disable_plugins: tuple[str, ...] = ()
    allowed_plugins: tuple[str, ...] | None = None
    tools: tuple[str, ...] | None = None
    permissions: PluginPermissions | Mapping[str, Any] | None = None
    hook_points: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        for name in ("plugins", "disable_plugins", "allowed_plugins", "tools", "hook_points"):
            normalized = _names(getattr(self, name), label=name)
            object.__setattr__(self, name, () if name == "disable_plugins" and normalized is None else normalized)
        if self.permissions is not None:
            _permission_snapshot(self.permissions)


@dataclass(frozen=True)
class ScopedPluginView:
    plugin_id: str
    generation_hash: str
    config_epoch: int
    trust_tier: str
    permissions: Mapping[str, Any]
    tools: tuple[FrozenPluginTool, ...]
    hook_points: frozenset[str]
    enabled: bool = True
    status: str = "active"

    def __post_init__(self) -> None:
        if not isinstance(self.plugin_id, str) or not self.plugin_id:
            raise ScopeError("plugin_id must be non-empty")
        if self.plugin_id != HOST_PLUGIN_ID and (
            not isinstance(self.generation_hash, str)
            or len(self.generation_hash) != 64
            or any(char not in "0123456789abcdef" for char in self.generation_hash)
        ):
            raise ScopeError("generation_hash must be a lowercase SHA-256 digest")
        if isinstance(self.config_epoch, bool) or not isinstance(self.config_epoch, int) or self.config_epoch < 0:
            raise ScopeError("config_epoch must be a non-negative integer")
        if self.trust_tier not in TRUST_TIERS:
            raise ScopeError("unknown trust tier")
        if not self.enabled or self.status not in ACTIVE_STATUSES:
            raise ScopeError("disabled, inactive, or quarantined plugins cannot have an active scope")
        hooks = frozenset(self.hook_points)
        if hooks - HOOK_POINTS:
            raise ScopeError("scope contains unknown hook points")
        tools = tuple(_tool_snapshot(item) for item in self.tools)
        if len({item.name for item in tools}) != len(tools):
            raise ScopeError("scope contains duplicate tool names")
        object.__setattr__(self, "permissions", _permission_snapshot(self.permissions))
        object.__setattr__(self, "tools", tools)
        object.__setattr__(self, "hook_points", hooks)

    @classmethod
    def freeze(
        cls,
        *,
        plugin_id: str,
        generation_hash: str,
        config_epoch: int,
        trust_tier: str,
        permissions: PluginPermissions | Mapping[str, Any] | None = None,
        tools: Iterable[PluginTool | FrozenPluginTool | Mapping[str, Any]] = (),
        hook_points: Iterable[str] | None = None,
        enabled: bool = True,
        status: str = "active",
    ) -> "ScopedPluginView":
        if isinstance(tools, (str, bytes)) or not isinstance(tools, Iterable):
            raise ScopeError("tools must be an iterable")
        return cls(
            plugin_id=plugin_id,
            generation_hash=generation_hash,
            config_epoch=config_epoch,
            trust_tier=trust_tier,
            permissions=permissions if permissions is not None else {},
            tools=tuple(tools),
            hook_points=frozenset(HOOK_POINTS if hook_points is None else hook_points),
            enabled=enabled,
            status=status,
        )

    @classmethod
    def host(cls, *, hook_points: Iterable[str] | None = None) -> "ScopedPluginView":
        """Create the trusted internal observer scope (not an installable plugin)."""
        return cls.freeze(
            plugin_id=HOST_PLUGIN_ID,
            generation_hash="0" * 64,
            config_epoch=0,
            trust_tier="in_process_trusted",
            permissions={},
            hook_points=hook_points,
        )

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(sorted(tool.name for tool in self.tools))

    @property
    def active(self) -> bool:
        return self.enabled and self.status in ACTIVE_STATUSES

    @property
    def fingerprint(self) -> str:
        payload = {
            "plugin_id": self.plugin_id,
            "generation_hash": self.generation_hash,
            "config_epoch": self.config_epoch,
            "trust_tier": self.trust_tier,
            "permissions": self.permissions,
            "tools": [
                {
                    "name": tool.name,
                    "default_risk": tool.default_risk,
                    "read_only": tool.read_only,
                    "concurrency_safe": tool.concurrency_safe,
                    "effects": tool.effects,
                    "parameters_schema": tool.parameters_schema,
                }
                for tool in sorted(self.tools, key=lambda item: item.name)
            ],
            "hook_points": sorted(self.hook_points),
            "status": self.status,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=_json_default)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def narrow(
        self,
        overlay: PluginScopeOverlay | Mapping[str, Any] | None = None,
        *,
        origin: str | None = None,
        **ceilings: Any,
    ) -> "ScopedPluginView | None":
        """Apply local/event ceilings, returning ``None`` when stripped.

        Keyword ceilings are conveniences for ``tools=``, ``hook_points=``,
        ``permissions=``, ``plugins=``, ``disable_plugins=`` and
        ``allowed_plugins=``. Unknown keywords are rejected.
        """
        if overlay is None:
            overlay = PluginScopeOverlay(**ceilings) if ceilings else PluginScopeOverlay()
        elif isinstance(overlay, Mapping):
            if ceilings:
                raise ScopeError("supply either an overlay mapping or keyword ceilings")
            overlay = PluginScopeOverlay(**dict(overlay))
        elif ceilings or not isinstance(overlay, PluginScopeOverlay):
            raise ScopeError("invalid scope overlay")
        if not self.active:
            return None
        if self.plugin_id in overlay.disable_plugins:
            return None
        if overlay.plugins is not None and self.plugin_id not in overlay.plugins:
            return None
        if origin is not None and origin.startswith("event_trigger"):
            if self.trust_tier in {"sandboxed", "in_process_trusted"}:
                if overlay.allowed_plugins is None or self.plugin_id not in overlay.allowed_plugins:
                    return None
        permissions = _narrow_permissions(self.permissions, overlay.permissions)
        tools = self.tools
        if overlay.tools is not None:
            selected = set(overlay.tools)
            tools = tuple(tool for tool in tools if tool.name in selected)
        hooks = self.hook_points
        if overlay.hook_points is not None:
            requested = set(overlay.hook_points)
            if requested - HOOK_POINTS:
                raise ScopeError("overlay contains unknown hook points")
            hooks = hooks & requested
        return ScopedPluginView(
            plugin_id=self.plugin_id,
            generation_hash=self.generation_hash,
            config_epoch=self.config_epoch,
            trust_tier=self.trust_tier,
            permissions=permissions,
            tools=tools,
            hook_points=frozenset(hooks),
            enabled=self.enabled,
            status=self.status,
        )

    def for_context(
        self,
        overlay: PluginScopeOverlay | Mapping[str, Any] | None = None,
        *,
        origin: str | None = None,
    ) -> "ScopedPluginView | None":
        return self.narrow(overlay, origin=origin)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "generation_hash": self.generation_hash,
            "config_epoch": self.config_epoch,
            "trust_tier": self.trust_tier,
            "permissions": _thaw(self.permissions),
            "tools": [
                {
                    "name": tool.name,
                    "default_risk": tool.default_risk,
                    "read_only": tool.read_only,
                    "concurrency_safe": tool.concurrency_safe,
                    "effects": _thaw(tool.effects) if tool.effects is not None else None,
                    "parameters_schema": _thaw(tool.parameters_schema) if tool.parameters_schema is not None else None,
                }
                for tool in self.tools
            ],
            "hook_points": sorted(self.hook_points),
            "enabled": self.enabled,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ScopedPluginView":
        if not isinstance(raw, Mapping):
            raise ScopeError("scope snapshot must be an object")
        return cls.freeze(
            plugin_id=raw["plugin_id"],
            generation_hash=raw["generation_hash"],
            config_epoch=raw["config_epoch"],
            trust_tier=raw["trust_tier"],
            permissions=raw.get("permissions"),
            tools=raw.get("tools") or (),
            hook_points=raw.get("hook_points"),
            enabled=bool(raw.get("enabled", True)),
            status=str(raw.get("status") or "active"),
        )


def serialize_scope_set(scopes: ScopedPluginView | Iterable[ScopedPluginView] | None) -> list[dict[str, Any]]:
    if scopes is None:
        return []
    if isinstance(scopes, ScopedPluginView):
        scopes = (scopes,)
    return [scope.to_dict() for scope in sorted(scopes, key=lambda item: item.plugin_id)]


def deserialize_scope_set(raw: Any) -> tuple[ScopedPluginView, ...]:
    if raw is None:
        return ()
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise ScopeError("scope snapshot set must be an array")
    return tuple(ScopedPluginView.from_dict(item) for item in raw)


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, frozenset)):
        return [_thaw(item) for item in value]
    return value


def _json_default(value: Any) -> Any:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (tuple, frozenset)):
        return list(value)
    raise TypeError(f"unsupported scope value: {type(value).__name__}")


__all__ = [
    "ACTIVE_STATUSES",
    "FrozenPluginTool",
    "HOST_PLUGIN_ID",
    "PluginScopeOverlay",
    "ScopeError",
    "ScopedPluginView",
    "TRUST_TIERS",
    "deep_freeze",
]
