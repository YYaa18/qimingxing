from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig
from brain.llm.models import LLMCompletionResult, LLMUsage, ToolCallRequest
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.orchestration_tools import (
    MAX_SUBAGENT_CONCURRENCY,
    MAX_SUBAGENT_DEPTH,
    SubagentExploreTool,
    build_readonly_subagent_mandate,
    build_readonly_subagent_registry,
)
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate, build_router_registry
from protocol.models import RiskLevel


class _MockTool(Tool):
    def __init__(self, name: str, risk: RiskLevel = "safe") -> None:
        self.name = name
        self.description = f"mock {name}"
        self.default_risk = risk
        self.parameters_schema = {
            "type": "object",
            "properties": {"q": {"type": "string"}},
        }

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        return ToolResult(
            ok=True,
            output=f"read:{self.name}:{arguments.get('q', '')}",
            summary=f"{self.name} ok",
            status="ok",
        )


class _RecordingSpanHandle:
    def __init__(self, span_id: str, record: Dict[str, Any]) -> None:
        self.span_id = span_id
        self._record = record

    def finish(self, **kwargs: Any) -> None:
        self._record["finished"] = True
        self._record["finish_kwargs"] = dict(kwargs)


class _RecordingTraceEmitter:
    def __init__(self) -> None:
        self.spans: List[Dict[str, Any]] = []

    def start_span(self, **kwargs: Any) -> _RecordingSpanHandle:
        span_id = f"span_{len(self.spans) + 1}"
        record = {"span_id": span_id, "start_kwargs": dict(kwargs), "finished": False}
        self.spans.append(record)
        return _RecordingSpanHandle(span_id, record)


def test_readonly_subagent_mandate_and_registry_hard_guards() -> None:
    parent = WorkerMandate(
        allowed_packs=["dev_ops", "doc_office", "web_research"],
        writable_paths=["/tmp/workspace"],
        allow_network=False,
        shell_policy="confirm",
        surface_write_policy="direct",
        max_steps=20,
        max_reworks=2,
        max_cost_cny=1.5,
        browser_mode="live",
        allowed_domains=["example.com"],
        allow_downloads=True,
    )
    sub_mandate = build_readonly_subagent_mandate(parent, max_steps=12)
    assert sub_mandate.writable_paths == []
    assert sub_mandate.surface_write_policy == "read_only"
    assert sub_mandate.shell_policy == "safe_only"
    assert sub_mandate.allow_network is False
    assert sub_mandate.max_steps == 8  # capped at MAX_SUBAGENT_STEPS
    assert sub_mandate.max_reworks == 0
    assert sub_mandate.browser_mode == "isolated"
    assert sub_mandate.allow_downloads is False

    denied_parent = WorkerMandate(shell_policy="deny")
    assert build_readonly_subagent_mandate(denied_parent).shell_policy == "deny"

    parent_reg = ToolRegistry(
        [
            _MockTool("wiki_search"),
            _MockTool("wiki_read"),
            _MockTool("shell_exec", risk="confirm"),
            _MockTool("web_search"),
            _MockTool("doc_generate", risk="confirm"),
            _MockTool("doc_propose_diff", risk="confirm"),
            _MockTool("task_dispatch"),
            _MockTool("ask_user"),
            _MockTool("mcp__github__list_issues"),
            SubagentExploreTool(),
        ]
    )
    sub_reg = build_readonly_subagent_registry(parent_reg, sub_mandate)
    names = {t.name for t in sub_reg.list_tools()}
    assert "wiki_search" in names
    assert "wiki_read" in names
    assert "shell_exec" in names  # safe_only still allows safe shell commands
    assert "web_search" not in names  # allow_network=False
    assert "doc_generate" not in names
    assert "doc_propose_diff" not in names
    assert "task_dispatch" not in names
    assert "ask_user" not in names
    assert "mcp__github__list_issues" not in names
    assert "subagent_explore" not in names

    # Router registry physically excludes subagent_explore.
    router_reg = build_router_registry(parent_reg)
    assert router_reg.get("subagent_explore") is None


@pytest.mark.asyncio
async def test_subagent_explore_blocks_router_depth_and_excess_concurrency() -> None:
    tool = SubagentExploreTool()
    cfg = AppConfig()

    # 1. Foreground Router (worker_mandate=None) is blocked.
    router_ctx = ToolExecutionContext(turn_id="t0", session_id="s1", config=cfg)
    res_router = await tool.execute({"tasks": [{"goal": "check a"}]}, router_ctx)
    assert res_router.ok is False
    assert res_router.status == "blocked"

    # 2. Nested subagent (subagent_depth >= MAX_SUBAGENT_DEPTH) is blocked.
    nested_ctx = ToolExecutionContext(
        turn_id="t1:sub1",
        session_id="s1",
        config=cfg,
        worker_mandate=WorkerMandate(),
        subagent_depth=MAX_SUBAGENT_DEPTH,
    )
    res_nested = await tool.execute({"tasks": [{"goal": "nested"}]}, nested_ctx)
    assert res_nested.ok is False
    assert res_nested.status == "blocked"

    # 3. Exceeding MAX_SUBAGENT_CONCURRENCY (4 > 3) is rejected.
    worker_ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=cfg,
        worker_mandate=WorkerMandate(),
    )
    res_many = await tool.execute(
        {"tasks": [{"goal": f"g{i}"} for i in range(MAX_SUBAGENT_CONCURRENCY + 1)]},
        worker_ctx,
    )
    assert res_many.ok is False
    assert res_many.status == "error"


@pytest.mark.asyncio
async def test_subagent_explore_parallel_fanout_isolated_context_and_trace_tree() -> None:
    parent_reg = ToolRegistry([_MockTool("wiki_read")])
    tool = SubagentExploreTool(parent_registry=parent_reg)
    emitter = _RecordingTraceEmitter()

    in_flight = 0
    peak_in_flight = 0
    seen_user_prompts: List[str] = []

    class _ConcurrentFakeRouter:
        async def complete_with_tools(self, messages, tools, **kwargs):
            nonlocal in_flight, peak_in_flight
            user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
            assert len(user_msgs) == 1  # isolated window per subagent
            goal = str(user_msgs[0])
            seen_user_prompts.append(goal)

            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            await asyncio.sleep(0.03)
            in_flight -= 1

            # First round calls wiki_read; second round returns finding.
            has_tool_msg = any(m.get("role") == "tool" for m in messages)
            if not has_tool_msg:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"tc_{goal}",
                            name="wiki_read",
                            arguments_json=f'{{"q": "{goal}"}}',
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=20, estimated_cost_cny=0.01),
                )
            return LLMCompletionResult(
                content=f"发现结论：{goal}",
                usage=LLMUsage(prompt_tokens=120, completion_tokens=30, estimated_cost_cny=0.01),
            )

    shared_usages: List[LLMUsage] = []
    ctx = ToolExecutionContext(
        turn_id="task_42",
        session_id="sess_1",
        config=AppConfig(),
        llm_router=_ConcurrentFakeRouter(),  # type: ignore[arg-type]
        usage_collector=shared_usages,
        worker_mandate=WorkerMandate(max_cost_cny=1.0),
        trace_emitter=emitter,
        trace_id="trace_42",
        parent_span_id="worker_tool_span",
    )

    result = await tool.execute(
        {
            "tasks": [
                {"label": "模块A", "goal": "检查A"},
                {"label": "模块B", "goal": "检查B"},
                {"label": "模块C", "goal": "检查C"},
            ]
        },
        ctx,
    )

    assert result.ok is True
    assert peak_in_flight >= 2  # genuinely ran concurrently
    assert "发现结论：检查A" in result.output
    assert "发现结论：检查B" in result.output
    assert "发现结论：检查C" in result.output
    # Shared parent usage_collector received all 6 LLM calls (2 rounds x 3 subagents).
    assert len(shared_usages) == 6
    assert abs(sum(u.estimated_cost_cny for u in shared_usages) - 0.06) < 1e-6

    sub_spans = [
        s for s in emitter.spans
        if s["start_kwargs"].get("component") == "subagent:explore"
    ]
    assert len(sub_spans) == 3
    sub_span_ids = {s["span_id"] for s in sub_spans}
    for s in sub_spans:
        assert s["start_kwargs"].get("parent_span_id") == "worker_tool_span"
        assert s["finished"] is True

    # Child model_turn spans nest underneath their respective subagent span.
    child_model_spans = [
        s for s in emitter.spans
        if s["start_kwargs"].get("component") == "model_turn"
    ]
    assert len(child_model_spans) == 6
    assert all(s["start_kwargs"].get("parent_span_id") in sub_span_ids for s in child_model_spans)


@pytest.mark.asyncio
async def test_subagent_explore_shares_parent_budget_and_isolates_branch_errors() -> None:
    parent_reg = ToolRegistry([_MockTool("wiki_read")])
    tool = SubagentExploreTool(parent_registry=parent_reg)

    # Case A: shared parent budget already exhausted -> stops with budget_exceeded.
    class _NeverCalledRouter:
        def __init__(self) -> None:
            self.called = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.called += 1
            return LLMCompletionResult(content="should not run", usage=LLMUsage())

    exhausted_router = _NeverCalledRouter()
    budget_ctx = ToolExecutionContext(
        turn_id="task_budget",
        session_id="s1",
        config=AppConfig(),
        llm_router=exhausted_router,  # type: ignore[arg-type]
        usage_collector=[LLMUsage(estimated_cost_cny=0.50)],
        worker_mandate=WorkerMandate(max_cost_cny=0.50),
    )
    budget_res = await tool.execute(
        {"tasks": [{"label": "预算测试", "goal": "探查"}]},
        budget_ctx,
    )
    assert budget_res.ok is False
    assert budget_res.status == "blocked"
    assert exhausted_router.called == 0

    # Case B: 1 failing branch does not break the other 2 concurrent branches.
    class _PartialFailRouter:
        async def complete_with_tools(self, messages, tools, **kwargs):
            goal = str(messages[-1]["content"])
            if "BOOM" in goal:
                raise RuntimeError("simulated branch failure")
            return LLMCompletionResult(content=f"OK:{goal}", usage=LLMUsage())

    partial_ctx = ToolExecutionContext(
        turn_id="task_partial",
        session_id="s1",
        config=AppConfig(),
        llm_router=_PartialFailRouter(),  # type: ignore[arg-type]
        worker_mandate=WorkerMandate(max_cost_cny=1.0),
    )
    partial_res = await tool.execute(
        {
            "tasks": [
                {"label": "健康1", "goal": "G1"},
                {"label": "异常分支", "goal": "BOOM"},
                {"label": "健康2", "goal": "G2"},
            ]
        },
        partial_ctx,
    )
    assert partial_res.ok is True
    assert "成功 2/3" in partial_res.summary
    assert "OK:G1" in partial_res.output
    assert "OK:G2" in partial_res.output
    assert "simulated branch failure" in partial_res.output
    meta = partial_res.metadata["subagents"]
    assert [m["ok"] for m in meta] == [True, False, True]
