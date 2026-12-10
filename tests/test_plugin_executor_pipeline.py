from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import ToolCallRequest
from brain.tools import Tool, ToolExecutionContext, ToolExecutor, ToolRegistry, ToolResult
from brain.tools.result_cache import ToolResultCache


def _config() -> AppConfig:
    return AppConfig(default_profile="mock", profiles={
        "mock": ProfileConfig(name="mock", label="Mock", provider="mock", model="m")
    })


class _Read(Tool):
    name = "web_search"
    description = "read"
    parameters_schema = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
    default_risk = "safe"
    concurrency_safe = True
    read_only = True

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls += 1
        return ToolResult(ok=True, output=f"result:{arguments['q']}",
                          structured_value={"items": [1]}, card_intent={"type": "output.card"})


@dataclass
class _Allow:
    decision: str = "allow"


@dataclass
class _Ask:
    reason: str = "confirm plugin read"


@dataclass
class _Deny:
    reason: str = "denied"
    pitfall_code: str = "TEST_DENY"
    plugin_id: str = "p"


@dataclass
class _Accept:
    additional_contexts: tuple = ()


@dataclass
class _Block:
    feedback: str = "bad result"
    pitfall_code: str = "TEST_BLOCK"
    plugin_id: str = "p"


class _Bus:
    def __init__(self) -> None:
        self.events: List[str] = []
        self.pre = _Allow()
        self.guard_denial = None
        self.post = _Accept()
        self.observed = []
        self.fail_pre = False

    async def pre_execute(self, tool_name, frozen_args, risk_level, exec_meta, *, scope=None):
        self.events.append("pre")
        if self.fail_pre:
            raise TimeoutError("pre timeout")
        return self.pre

    async def guard(self, tool_name, frozen_args, exec_meta, *, scope=None):
        self.events.append("guard")
        return self.guard_denial

    async def post_execute(self, tool_name, frozen_args, tool_result, exec_meta, *, scope=None):
        self.events.append("post")
        return self.post

    def observe_result(self, trace_step, tool_result, *, scope=None):
        self.events.append("observe")
        self.observed.append((trace_step, tool_result))

    def drain_result_observations(self, max_items=None):
        return None


async def _call(tool: Tool, ctx: ToolExecutionContext, cache=None, bus=None):
    call = ToolCallRequest(id="c1", name=tool.name, arguments_json='{"q":"x"}')
    return await ToolExecutor(None, result_cache=cache, hook_bus=bus)._execute_call(
        call, registry=ToolRegistry([tool]), ctx=ctx, step_idx=1, limit=2)


async def test_real_hook_bus_enqueues_and_drains_result_observer() -> None:
    from brain.plugins.hook_bus import PluginHookBus

    bus = PluginHookBus()
    observed = []
    bus.register_host("tools/result", lambda step, result: observed.append((step, result)))
    tool = _Read()
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=_config())
    await _call(tool, ctx, bus=bus)
    assert bus.result_queue_depth == 1
    assert observed == []
    assert bus.drain_result_observations() == 1
    assert observed[0][0].tool_name == tool.name


async def test_single_call_order_cache_hit_guard_and_structured_result() -> None:
    bus, tool, cache = _Bus(), _Read(), ToolResultCache()
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=_config())
    first = await _call(tool, ctx, cache, bus)
    second = await _call(tool, ctx, cache, bus)
    assert first.result.structured_value == {"items": [1]}
    assert second.result.card_intent == {"type": "output.card"}
    assert tool.calls == 1
    assert bus.events == ["pre", "guard", "post", "observe", "pre", "guard", "post", "observe"]
    second.result.structured_value["items"].append(2)
    third = await _call(tool, ctx, cache, bus)
    assert third.result.structured_value == {"items": [1]}


async def test_post_block_never_publishes_cache_and_early_errors_observe() -> None:
    bus, tool, cache = _Bus(), _Read(), ToolResultCache()
    bus.post = _Block()
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=_config())
    blocked = await _call(tool, ctx, cache, bus)
    assert blocked.result.status == "blocked"
    assert cache.get(tool.name, {"q": "x"}) is None
    bus.post = _Accept()
    await _call(tool, ctx, cache, bus)
    assert tool.calls == 2

    bus.events.clear()
    unknown = ToolCallRequest(id="bad", name="missing", arguments_json="{}")
    outcome = await ToolExecutor(None, hook_bus=bus)._execute_call(
        unknown, registry=ToolRegistry([tool]), ctx=ctx, step_idx=1, limit=2)
    assert outcome.result.status == "error"
    assert bus.events == ["observe"]


async def test_security_hook_timeout_fails_closed() -> None:
    bus, tool = _Bus(), _Read()
    bus.fail_pre = True
    outcome = await _call(tool, ToolExecutionContext(turn_id="t", session_id="s", config=_config()), bus=bus)
    assert outcome.result.status == "blocked"
    assert tool.calls == 0
    assert bus.events == ["pre", "observe"]


async def test_parallel_pretool_ask_becomes_serial_barrier() -> None:
    from tests.test_tool_executor_parallel import _ReadTool, _ScriptedRouter, _Tracker, _config as cfg
    from brain.llm_router import LLMCompletionResult

    tracker = _Tracker()
    tools = [_ReadTool("a", tracker), _ReadTool("b", tracker)]
    router = _ScriptedRouter(cfg(), [LLMCompletionResult(content="", tool_calls=[
        ToolCallRequest(id="1", name="a", arguments_json="{}"),
        ToolCallRequest(id="2", name="b", arguments_json="{}")]), LLMCompletionResult(content="done")])
    bus = _Bus()
    bus.pre = _Ask()
    async def approve(*args, **kwargs):
        return True, False

    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=cfg(), on_approval=approve)
    result = await ToolExecutor(router, hook_bus=bus).run(
        messages=[{"role": "user", "content": "x"}], registry=ToolRegistry(tools), ctx=ctx)
    assert tracker.max_active == 1
    assert all(step.status == "ok" for step in result.trace_steps)


@pytest.mark.parametrize("risk,expected", [("safe", 1), ("confirm", 1)])
async def test_allowed_tools_only_rejection_in_serial_and_parallel(risk, expected) -> None:
    from tests.test_tool_executor_parallel import _ReadTool, _ScriptedRouter, _Tracker, _config as cfg
    from brain.llm_router import LLMCompletionResult

    tracker = _Tracker()
    tool = _ReadTool("denied", tracker)
    tool.default_risk = risk
    router = _ScriptedRouter(cfg(), [LLMCompletionResult(content="", tool_calls=[
        ToolCallRequest(id="1", name="denied", arguments_json="{}")]), LLMCompletionResult(content="done")])
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=cfg(), allowed_tools=set())
    result = await ToolExecutor(router).run(messages=[{"role": "user", "content": "x"}],
                                            registry=ToolRegistry([tool]), ctx=ctx)
    assert tracker.max_active == expected - 1
    assert result.trace_steps[0].status == "blocked"
