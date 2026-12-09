from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ContextBudgetConfig, ProfileConfig
from brain.context_builder import ContextBuilder
from brain.context_compactor import ContextTokenTracker
from brain.context_store import ContextStore
from brain.llm_router import LLMCompletionResult, LLMUsage, ToolCallRequest
from brain.providers import AnthropicAdapter, OpenAICompatibleAdapter
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.observation_store import ObservationStore
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate
from brain.worker_stages.formatting import BG_TASK_SYSTEM_PROMPT, build_worker_initial_messages


def test_worker_initial_messages_keep_l0_static_across_tasks_and_minutes() -> None:
    t1 = _dt.datetime(2026, 12, 9, 17, 10, tzinfo=_dt.timezone(_dt.timedelta(hours=8)))
    t2 = _dt.datetime(2026, 12, 9, 18, 45, tzinfo=_dt.timezone(_dt.timedelta(hours=8)))
    m1 = build_worker_initial_messages(
        goal_prompt="任务 A",
        worktree_path="/tmp/wt-a",
        context_text="背景 A",
        now=t1,
    )
    m2 = build_worker_initial_messages(
        goal_prompt="任务 B",
        worktree_path="/tmp/wt-b",
        context_text="背景 B",
        now=t2,
    )
    # Message 0 is 100% byte-identical across tasks & minutes for cross-task KV-cache sharing.
    assert m1[0] == m2[0] == {"role": "system", "content": BG_TASK_SYSTEM_PROMPT}
    # Minute-level time anchor is pushed to the tail right before the user goal.
    assert "【当前本地时间】2026-12-09 17:10" in m1[-2]["content"]
    assert "【当前本地时间】2026-12-09 18:45" in m2[-2]["content"]
    assert m1[-1] == {"role": "user", "content": "任务 A"}
    assert m2[-1] == {"role": "user", "content": "任务 B"}


@pytest.mark.asyncio
async def test_executor_keeps_tool_schema_immutable_and_blocks_suppressed_tool_at_runtime(
    tmp_path: Path,
) -> None:
    class _RepeatReadTool(Tool):
        name = "web_search"
        description = "search"
        default_risk = "safe"
        parameters_schema = {"type": "object", "properties": {"q": {"type": "string"}}}
        concurrency_safe = True

        def __init__(self) -> None:
            self.exec_count = 0

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            self.exec_count += 1
            return ToolResult(ok=True, output="same static search result", summary="ok")

    class _WriteTool(Tool):
        name = "doc_generate"
        description = "write"
        default_risk = "safe"
        parameters_schema = {"type": "object", "properties": {"path": {"type": "string"}}}
        concurrency_safe = False

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="written", summary="written")

    class _LoopingRouter:
        def __init__(self) -> None:
            self.calls = 0
            self.seen_tool_names: List[List[str]] = []
            self.seen_messages: List[List[Dict[str, Any]]] = []

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            self.seen_messages.append([dict(m) for m in messages])
            self.seen_tool_names.append(
                [str((t.get("function") or {}).get("name")) for t in tools]
            )
            if self.calls <= 4:
                return LLMCompletionResult(
                    tool_calls=[
                        ToolCallRequest(
                            id=f"c{self.calls}",
                            name="web_search",
                            arguments_json='{"q":"same"}',
                        )
                    ]
                )
            return LLMCompletionResult(content="done")

    read_tool = _RepeatReadTool()
    router = _LoopingRouter()
    executor = ToolExecutor(router)
    ctx = ToolExecutionContext(
        turn_id="t-schema",
        session_id="s-schema",
        config=AppConfig(),
        worker_mandate=WorkerMandate(),
    )
    res = await executor.run(
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        registry=ToolRegistry([read_tool, _WriteTool()]),
        ctx=ctx,
        max_steps=6,
    )
    assert res.final_text == "done"
    assert res.final_messages
    # Schema sent to the model MUST stay 100% identical across all turns (never breaks Token-0 KV cache).
    assert all(names == router.seen_tool_names[0] for names in router.seen_tool_names)
    # 3 identical executions triggered suppression; 4th call was blocked at runtime without executing.
    assert read_tool.exec_count == 3
    last_tool_msgs = [m["content"] for m in router.seen_messages[-1] if m.get("role") == "tool"]
    assert any("BLOCKED_CONVERGENCE" in c for c in last_tool_msgs)


@pytest.mark.asyncio
async def test_observation_store_deduplicates_identical_large_tool_outputs(tmp_path: Path) -> None:
    big_doc = "# Pricing\n" + ("model-a input 2.0 output 8.0\n" * 160)

    class _FetchTool(Tool):
        name = "web_fetch"
        description = "fetch"
        default_risk = "safe"
        parameters_schema = {"type": "object", "properties": {"url": {"type": "string"}}}
        concurrency_safe = True

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output=big_doc, summary="fetched")

    class _TwoUrlRouter:
        def __init__(self) -> None:
            self.calls = 0
            self.seen_messages: List[List[Dict[str, Any]]] = []

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            self.seen_messages.append([dict(m) for m in messages])
            if self.calls == 1:
                return LLMCompletionResult(
                    tool_calls=[ToolCallRequest(id="c1", name="web_fetch", arguments_json='{"url":"https://a.test"}')]
                )
            if self.calls == 2:
                return LLMCompletionResult(
                    tool_calls=[ToolCallRequest(id="c2", name="web_fetch", arguments_json='{"url":"https://b.test"}')]
                )
            return LLMCompletionResult(content="done")

    store = ObservationStore(root_dir=tmp_path / "obs")
    router = _TwoUrlRouter()
    executor = ToolExecutor(router, observation_store=store)
    ctx = ToolExecutionContext(
        turn_id="t-dup",
        session_id="s-dup",
        config=AppConfig(),
        worker_mandate=WorkerMandate(),
    )
    res = await executor.run(
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "compare"}],
        registry=ToolRegistry([_FetchTool()]),
        ctx=ctx,
        max_steps=4,
    )
    assert res.final_text == "done"
    turn3_tools = [m["content"] for m in router.seen_messages[2] if m.get("role") == "tool"]
    assert len(turn3_tools) == 2
    assert "[引用归档: obs_001" in turn3_tools[0]
    assert "[去重引用: obs_001" in turn3_tools[1]
    assert len(turn3_tools[1]) < 400


def test_anthropic_adapter_two_block_system_and_no_mid_loop_hoist() -> None:
    profile = ProfileConfig(
        name="claude",
        label="Claude",
        provider="anthropic",
        provider_id="anthropic",
        model="claude-sonnet-4-5",
        base_url="https://api.anthropic.com",
        api_key="sk-ant-test",
    )
    adapter = AnthropicAdapter()
    tools = [
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "search",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    messages = [
        {"role": "system", "content": "STATIC_L0_PROMPT"},
        {"role": "system", "content": "TASK_DYNAMIC_WORKTREE"},
        {"role": "user", "content": "start task"},
        {"role": "assistant", "content": "working"},
        {"role": "system", "content": "[实时纠偏指令/steer] 改用中文输出"},
    ]
    req = adapter.build_request(messages, tools, profile, AppConfig())
    # System payload has 2 independently cached blocks (global L0 + task dynamic),
    # and MUST NOT contain the mid-loop steer message!
    assert isinstance(req.body["system"], list)
    assert len(req.body["system"]) == 2
    assert req.body["system"][0]["text"] == "STATIC_L0_PROMPT"
    assert req.body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req.body["system"][1]["text"] == "TASK_DYNAMIC_WORKTREE"
    assert req.body["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert "改用中文输出" not in str(req.body["system"])
    # Mid-loop system message stays at the tail as a user <system-reminder>.
    last_msg = req.body["messages"][-1]
    assert last_msg["role"] == "user"
    assert "<system-reminder>" in str(last_msg["content"])
    assert "改用中文输出" in str(last_msg["content"])


def test_openai_prompt_cache_key_only_on_official_openai() -> None:
    adapter = OpenAICompatibleAdapter()
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hello"}]
    oa_profile = ProfileConfig(
        name="oa",
        label="OA",
        provider="openai_compatible",
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
    )
    other_profile = ProfileConfig(
        name="sf",
        label="SF",
        provider="openai_compatible",
        model="step-router-v1",
        base_url="https://api.stepfun.com/v1",
        api_key="sk-test",
    )
    oa_req = adapter.build_request(msgs, [], oa_profile, AppConfig())
    other_req = adapter.build_request(msgs, [], other_profile, AppConfig())
    assert str(oa_req.body.get("prompt_cache_key", "")).startswith("qmx-")
    assert "prompt_cache_key" not in other_req.body


def test_context_builder_hysteresis_watermark_pins_recent_prefix() -> None:
    cfg = ContextBudgetConfig(l2_recent_tokens=800, total_max_tokens=16000)
    cb = ContextBuilder(cfg)
    store = ContextStore()

    history: List[Dict[str, str]] = []
    # Build 4 turns (~520 tokens, under 800 high watermark)
    for i in range(4):
        history.append({"role": "user", "content": f"U{i} " + ("word " * 34)})
        history.append({"role": "assistant", "content": f"A{i} " + ("reply " * 34)})
    b1 = cb.build(
        user_text="next",
        user_content="next",
        core_facts=[],
        rolling_summary="",
        recent_messages=history,
        recalled_memories=[],
        context_store=store,
        session_id="sess-wm",
    )
    recent1 = [m for m in b1.messages if m["role"] in ("user", "assistant")][:-1]
    assert recent1[0]["content"].startswith("U0 ")

    # Grow past high watermark (800 tokens -> ~1300 tokens) -> triggers batch eviction to ~60% low watermark
    for i in range(4, 10):
        history.append({"role": "user", "content": f"U{i} " + ("word " * 34)})
        history.append({"role": "assistant", "content": f"A{i} " + ("reply " * 34)})
    b2 = cb.build(
        user_text="next2",
        user_content="next2",
        core_facts=[],
        rolling_summary="",
        recent_messages=history,
        recalled_memories=[],
        context_store=store,
        session_id="sess-wm",
    )
    recent2 = [m for m in b2.messages if m["role"] in ("user", "assistant")][:-1]
    pinned_head = recent2[0]["content"]
    assert not pinned_head.startswith("U0 ")
    assert len(recent2) < len(history)

    # Next turn appends 1 more pair while staying under 800 high watermark ->
    # MUST keep the EXACT same pinned start message (100% prefix KV-cache match!).
    history.append({"role": "user", "content": "U10 short"})
    history.append({"role": "assistant", "content": "A10 short"})
    b3 = cb.build(
        user_text="next3",
        user_content="next3",
        core_facts=[],
        rolling_summary="",
        recent_messages=history,
        recalled_memories=[],
        context_store=store,
        session_id="sess-wm",
    )
    recent3 = [m for m in b3.messages if m["role"] in ("user", "assistant")][:-1]
    assert recent3[0]["content"] == pinned_head
    assert len(recent3) == len(recent2) + 2


def test_cache_miss_spike_detector_flags_unexplained_drop_only() -> None:
    tracker = ContextTokenTracker()
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}]
    # Warm turn: 80% cache hit
    assert (
        tracker.observe_turn_usage(
            msgs,
            usage=LLMUsage(prompt_tokens=10_000, prompt_cache_hit_tokens=8_000),
            history_mutated=False,
        )
        is None
    )
    # Expected drop right after compaction (history_mutated=True) -> suppressed
    assert (
        tracker.observe_turn_usage(
            msgs,
            usage=LLMUsage(prompt_tokens=6_000, prompt_cache_hit_tokens=500),
            history_mutated=True,
        )
        is None
    )
    # Warm again: 85% cache hit
    assert (
        tracker.observe_turn_usage(
            msgs,
            usage=LLMUsage(prompt_tokens=10_000, prompt_cache_hit_tokens=8_500),
            history_mutated=False,
        )
        is None
    )
    # Unexplained drop on append-only turn -> flagged!
    drop = tracker.observe_turn_usage(
        msgs,
        usage=LLMUsage(prompt_tokens=12_000, prompt_cache_hit_tokens=600),
        history_mutated=False,
    )
    assert drop is not None
    assert drop["prev_cache_hit_ratio"] == 0.85
    assert drop["cache_hit_ratio"] == 0.05


@pytest.mark.asyncio
async def test_suppressed_tool_evicts_from_schema_after_second_violation() -> None:
    class _RepeatTool(Tool):
        name = "web_search"
        description = "search"
        default_risk = "safe"
        parameters_schema = {"type": "object", "properties": {"q": {"type": "string"}}}
        concurrency_safe = True

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="same result", summary="ok")

    class _WriteTool(Tool):
        name = "doc_generate"
        description = "write"
        default_risk = "safe"
        parameters_schema = {"type": "object", "properties": {"path": {"type": "string"}}}
        concurrency_safe = False

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="ok", summary="ok")

    class _StubbornRouter:
        def __init__(self) -> None:
            self.calls = 0
            self.seen_tool_names: List[List[str]] = []

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            names = [str((t.get("function") or {}).get("name")) for t in tools]
            self.seen_tool_names.append(names)
            if self.calls <= 5:
                return LLMCompletionResult(
                    tool_calls=[
                        ToolCallRequest(
                            id=f"c{self.calls}",
                            name="web_search",
                            arguments_json='{"q":"same"}',
                        )
                    ]
                )
            return LLMCompletionResult(content="done")

    router = _StubbornRouter()
    executor = ToolExecutor(router)
    ctx = ToolExecutionContext(
        turn_id="t-evict",
        session_id="s-evict",
        config=AppConfig(),
        worker_mandate=WorkerMandate(),
    )
    res = await executor.run(
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        registry=ToolRegistry([_RepeatTool(), _WriteTool()]),
        ctx=ctx,
        max_steps=8,
    )
    assert res.final_text == "done"
    # Turns 1..4 keep full schema (1st violation on turn 4 preserves KV-cache).
    assert "web_search" in router.seen_tool_names[3]
    assert "web_search" in router.seen_tool_names[4]
    # After 2nd violation (turn 5), turn 6 physically evicts web_search from schema!
    assert "web_search" not in router.seen_tool_names[5]
    assert "doc_generate" in router.seen_tool_names[5]
