from __future__ import annotations

import json

from brain.config import AppConfig
from brain.tools import build_default_tool_registry
from brain.tools.base import Tool, ToolResult
from brain.tools.registry import ToolRegistry
from brain.worker import ROUTER_TOOL_BUCKETS, build_router_registry


class DemoPluginTool(Tool):
    name = "demo__echo"
    description = "Echo"
    default_risk = "safe"
    read_only = True
    concurrency_safe = True
    parameters_schema = {"type": "object", "properties": {}}

    async def execute(self, arguments, ctx):
        return ToolResult(ok=True, output="ok")


def _schema_bytes(registry: ToolRegistry) -> bytes:
    return json.dumps(registry.to_openai_tools(), ensure_ascii=False, sort_keys=True).encode("utf-8")


def test_router_baseline_includes_tool_expand_and_plugin_changes_are_frozen() -> None:
    full = build_default_tool_registry(AppConfig())
    baseline = {
        bucket: _schema_bytes(build_router_registry(full, bucket=bucket))
        for bucket in ROUTER_TOOL_BUCKETS
    }
    for bucket, schema in baseline.items():
        names = {item["function"]["name"] for item in json.loads(schema)}
        assert "tool_expand" in names, bucket

    plugin = DemoPluginTool()
    full.register(plugin, deferred=True)
    for bucket in ROUTER_TOOL_BUCKETS:
        assert _schema_bytes(build_router_registry(full, bucket=bucket)) == baseline[bucket]

    expanded = build_router_registry(full, bucket="quick", extra_tool_names={plugin.name})
    assert expanded.is_deferred(plugin.name)
    assert _schema_bytes(expanded) == baseline["quick"]
    expanded.expand_tools([plugin.name])
    assert plugin.name in {item["function"]["name"] for item in json.loads(_schema_bytes(expanded))}

    full.unregister(plugin.name)
    for bucket in ROUTER_TOOL_BUCKETS:
        assert _schema_bytes(build_router_registry(full, bucket=bucket)) == baseline[bucket]
