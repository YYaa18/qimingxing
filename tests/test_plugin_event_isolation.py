from __future__ import annotations

from types import SimpleNamespace

from brain.plugins.scope import PluginScopeOverlay, ScopedPluginView
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolResult
from brain.tools.registry import ToolRegistry
from brain.triggers.guard import EventMandatePolicy
from brain.worker import WorkerMandate, build_worker_registry
from brain.workers.spec import WorkerSpec


class DemoTool(Tool):
    default_risk = "safe"
    read_only = True
    parameters_schema = {"type": "object", "properties": {}}

    def __init__(self, name: str, plugin_id: str) -> None:
        self.name = name
        self.plugin_id = plugin_id
        self.description = name

    async def execute(self, arguments, ctx):
        return ToolResult(ok=True, output="ok")


def test_event_policy_strips_unlisted_plugin_packs() -> None:
    policy = EventMandatePolicy.for_trust_tier("local_event", allowed_plugins=["demo"])
    mandate = policy.apply_to_mandate(
        allowed_packs=["plugin:demo", "plugin:other", "knowledge_wiki"]
    )
    assert mandate.allowed_packs == ["plugin:demo", "knowledge_wiki"]
    assert mandate.allowed_plugins == ["demo"]

    no_allowlist = EventMandatePolicy.for_trust_tier("local_event")
    assert no_allowlist.apply_to_mandate(allowed_packs=["plugin:demo"]).allowed_packs == []


def test_event_empty_packs_never_fall_back_to_full_surface() -> None:
    full = ToolRegistry([DemoTool("demo__echo", "demo"), DemoTool("native", "native"), DemoTool("ask_user", "native")])
    runner = BackgroundTaskRunner.__new__(BackgroundTaskRunner)
    runner.tool_registry = full
    record = SimpleNamespace(goal_prompt="", title="")
    mandate = WorkerMandate(origin="event_trigger:local_event", allowed_packs=[])
    sub = runner._build_sub_registry(record, mandate=mandate, strict_packs=True)
    assert [tool.name for tool in sub.list_tools()] == ["ask_user"]


def test_worker_spec_plugin_packs_and_disable_list() -> None:
    spec = WorkerSpec.model_validate(
        {
            "identity": {"slug": "plugin_worker", "name": "Plugin Worker"},
            "tools": {
                "plugins": ["demo"],
                "disable_plugins": ["other"],
                "allowed_packs": ["knowledge_wiki"],
            },
        }
    )
    spec.validate_references()
    mandate = spec.to_worker_mandate()
    assert "plugin:demo" in mandate.allowed_packs
    full = ToolRegistry([DemoTool("demo__echo", "demo"), DemoTool("other__echo", "other")])
    registry = build_worker_registry(full, mandate.allowed_packs)
    assert registry.get("demo__echo") is not None
    assert registry.get("other__echo") is None


def test_scope_event_allowlist_is_narrow_only() -> None:
    scope = ScopedPluginView.freeze(
        plugin_id="demo",
        generation_hash="a" * 64,
        config_epoch=0,
        trust_tier="sandboxed",
    )
    assert scope.for_context(PluginScopeOverlay(allowed_plugins=()), origin="event_trigger:local_event") is None
    assert scope.for_context(PluginScopeOverlay(allowed_plugins=("demo",)), origin="event_trigger:local_event") is not None
