from __future__ import annotations

import pytest

from brain.plugins.command_registry import (
    CommandParseError,
    CommandRegistrationError,
    PluginCommandRegistry,
    SlashCommandSpec,
)


async def test_core_command_names_are_reserved_and_plugin_collisions_fail() -> None:
    registry = PluginCommandRegistry()

    def core(_resolved, _arguments, _context):
        return "core"

    def plugin(_resolved, _arguments, _context):
        return "plugin"

    registry.register_core_command("compact", core)
    with pytest.raises(CommandRegistrationError, match="reserved"):
        registry.register("plugins", plugin, plugin_id="demo")
    registry.register("sync", plugin, plugin_id="one")
    with pytest.raises(CommandRegistrationError, match="already registered"):
        registry.register("sync", plugin, plugin_id="two")
    assert registry.resolve_command("/compact now").name == "compact"


def test_command_resolution_is_exact_case_insensitive_and_parses_quoted_args() -> None:
    registry = PluginCommandRegistry()
    registry.register(
        SlashCommandSpec(name="jira-sync", input_hint="[project]"),
        lambda _resolved, _args, _ctx: None,
        plugin_id="jira",
    )
    resolved = registry.resolve_command('/JIRA-SYNC "Project One" urgent')
    assert resolved is not None
    assert resolved.arguments == ("Project One", "urgent")
    assert resolved.plugin_id == "jira"
    assert registry.resolve_command("/jira-sync-extra") is None
    assert registry.resolve_command("hello /jira-sync") is None
    with pytest.raises(CommandParseError):
        registry.resolve_command('/jira-sync "unterminated')


def test_unregister_removes_only_the_owning_plugin() -> None:
    registry = PluginCommandRegistry()
    handler = lambda _resolved, _args, _ctx: None
    registry.register("sync", handler, plugin_id="demo")
    assert registry.resolve_command("/sync") is not None
    registry.unregister("sync", plugin_id="other")
    assert registry.resolve_command("/sync") is not None
    registry.unregister("sync", plugin_id="demo")
    assert registry.resolve_command("/sync") is None
    assert registry.list_commands() == []


def test_command_listing_is_deterministic() -> None:
    registry = PluginCommandRegistry()
    handler = lambda _resolved, _args, _ctx: None
    for name in ("zebra", "alpha", "middle"):
        registry.register(name, handler, plugin_id="demo")
    assert [item.name for item in registry.list_commands()] == ["alpha", "middle", "zebra"]
