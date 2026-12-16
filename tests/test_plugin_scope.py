from __future__ import annotations

from dataclasses import FrozenInstanceError, dataclass
from types import MappingProxyType

import pytest

from brain.plugins.manifest import PluginPermissions, PluginTool
from brain.plugins.scope import PluginScopeOverlay, ScopedPluginView, ScopeError, deep_freeze


def tool(name: str = "read_file", *, read_only: bool = True) -> PluginTool:
    return PluginTool(
        name=name,
        description=f"{name} tool",
        read_only=read_only,
        effects={
            "read_fs": read_only,
            "write_fs": not read_only,
            "network": False,
            "exec_process": False,
        },
    )


def view(**changes: object) -> ScopedPluginView:
    values = {
        "plugin_id": "demo",
        "generation_hash": "a" * 64,
        "config_epoch": 3,
        "trust_tier": "in_process_trusted",
        "permissions": PluginPermissions(
            allow_network=True,
            allowed_domains=("example.com",),
            readable_paths=("/workspace",),
            writable_paths=("/workspace/out",),
            host_capabilities=("calendar.list",),
        ),
        "tools": (tool(), tool("write_file", read_only=False)),
        "hook_points": ("turn/pre_step", "tools/guard"),
    }
    values.update(changes)
    return ScopedPluginView.freeze(**values)


def test_scope_freezes_identity_permissions_tools_and_hooks() -> None:
    scoped = view()
    assert scoped.tool_names == ("read_file", "write_file")
    assert scoped.hook_points == frozenset({"turn/pre_step", "tools/guard"})
    assert scoped.fingerprint == scoped.fingerprint
    with pytest.raises(TypeError):
        scoped.permissions["allow_network"] = False  # type: ignore[index]
    with pytest.raises(TypeError):
        scoped.tools[0].effects["network"] = True  # type: ignore[index]
    with pytest.raises(FrozenInstanceError):
        scoped.config_epoch = 4  # type: ignore[misc]
    original = scoped.permissions["readable_paths"]
    assert original == ("/workspace",)


def test_deep_freeze_handles_dataclasses_with_existing_mapping_proxies() -> None:
    @dataclass
    class Payload:
        metadata: object

    source = Payload(MappingProxyType({"nested": MappingProxyType({"value": 1})}))
    frozen = deep_freeze(source)
    assert frozen is not source
    assert frozen.metadata["nested"]["value"] == 1
    with pytest.raises(TypeError):
        frozen.metadata["nested"]["value"] = 2  # type: ignore[index]


@pytest.mark.parametrize(
    "changes",
    [
        {"enabled": False},
        {"status": "disabled"},
        {"status": "quarantined"},
        {"status": "inactive"},
        {"trust_tier": "untrusted"},
        {"hook_points": ("not/a/hook",)},
    ],
)
def test_scope_never_activates_disabled_quarantined_or_invalid_plugins(changes: object) -> None:
    with pytest.raises(ScopeError):
        view(**changes)  # type: ignore[arg-type]


def test_narrow_overlay_intersects_tools_permissions_and_hooks_without_mutation() -> None:
    scoped = view()
    narrowed = scoped.narrow(
        PluginScopeOverlay(
            tools=("read_file", "unknown_tool"),
            permissions={
                "allow_network": True,
                "allowed_domains": ("api.example.com",),
                "readable_paths": ("/workspace/src",),
                "writable_paths": ("/workspace/out/cache",),
                "host_capabilities": ("calendar.list",),
            },
            hook_points=("tools/guard",),
        )
    )
    assert narrowed is not None
    assert narrowed.tool_names == ("read_file",)
    assert narrowed.hook_points == frozenset({"tools/guard"})
    assert narrowed.permissions["allowed_domains"] == ("api.example.com",)
    assert narrowed.permissions["readable_paths"] == ("/workspace/src",)
    assert narrowed.permissions["writable_paths"] == ("/workspace/out/cache",)
    assert narrowed.permissions["host_capabilities"] == ("calendar.list",)
    assert (narrowed.plugin_id, narrowed.generation_hash, narrowed.config_epoch, narrowed.trust_tier) == (
        scoped.plugin_id, scoped.generation_hash, scoped.config_epoch, scoped.trust_tier,
    )
    assert scoped.tool_names == ("read_file", "write_file")
    assert scoped.permissions["allowed_domains"] == ("example.com",)


def test_narrow_overlay_cannot_expand_permissions_or_change_identity() -> None:
    scoped = view()
    with pytest.raises(ScopeError):
        scoped.narrow(permissions={"allowed_domains": ("other.example",)})
    with pytest.raises(ScopeError):
        scoped.narrow(permissions={"readable_paths": ("/",)})
    with pytest.raises(ScopeError):
        scoped.narrow(permissions={"allow_network": False, "unknown": True})
    assert scoped.narrow(permissions={"allow_network": True}).permissions["allow_network"] is True  # type: ignore[union-attr]


def test_worker_disable_returns_no_scope_and_allowlist_only_selects() -> None:
    scoped = view()
    assert scoped.for_context(PluginScopeOverlay(disable_plugins=("demo",))) is None
    assert scoped.for_context(PluginScopeOverlay(plugins=("other",))) is None
    assert scoped.for_context(PluginScopeOverlay(plugins=("demo",))) == scoped


def test_event_origin_strips_unlisted_code_plugins_and_never_activates_new_ones() -> None:
    scoped = view()
    assert scoped.for_context(PluginScopeOverlay(), origin="event_trigger:rule") is None
    assert scoped.for_context(PluginScopeOverlay(allowed_plugins=("other",)), origin="event_trigger:rule") is None
    assert scoped.for_context(
        PluginScopeOverlay(allowed_plugins=("demo",)), origin="event_trigger:rule"
    ) == scoped
    declarative = view(trust_tier="declarative")
    assert declarative.for_context(PluginScopeOverlay(), origin="event_trigger:rule") == declarative


def test_narrowing_is_idempotent_and_cannot_restore_stripped_capabilities() -> None:
    scoped = view().narrow(tools=("read_file",), hook_points=("tools/guard",))
    assert scoped is not None
    again = scoped.narrow(tools=("read_file", "write_file"), hook_points=("tools/guard", "turn/pre_step"))
    assert again == scoped
    assert again.tool_names == ("read_file",)  # type: ignore[union-attr]


def test_fingerprint_changes_with_identity_and_narrowing() -> None:
    scoped = view()
    assert scoped.fingerprint != view(config_epoch=4).fingerprint
    narrowed = scoped.narrow(tools=("read_file",))
    assert narrowed is not None and narrowed.fingerprint != scoped.fingerprint
