from __future__ import annotations

from typing import Any, Dict, List

import pytest

from brain.config import AppConfig
from brain.llm.models import LLMCompletionResult, LLMUsage, ToolCallRequest
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolExpandTool, ToolRegistry
from brain.worker import WorkerMandate
from brain.worker_runner import (
    clean_result_narration,
    compute_worker_progress_pct,
    result_summary_preview,
)
from brain.worker_stages import (
    build_result_refs,
    build_watchdog_abort_report,
    build_worker_initial_messages,
    mark_mcp_tools_deferred,
    narrow_mandate_for_worker_spec,
)
from brain.workers.spec import WorkerIdentitySpec, WorkerMandateSpec, WorkerModelSpec, WorkerSpec


class _DummyTool(Tool):
    def __init__(self, name: str, desc: str = "dummy") -> None:
        self.name = name
        self.description = desc
        self.parameters_schema = {"type": "object", "properties": {}}

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        return ToolResult(ok=True, output=f"ran:{self.name}", summary="ok", status="ok")


def test_registry_progressive_discovery_and_mcp_deferral() -> None:
    reg = ToolRegistry([_DummyTool("wiki_read", "read wiki")])
    for i in range(8):
        reg.register(_DummyTool(f"mcp__srv__tool_{i}", f"MCP tool {i}"))

    deferred = mark_mcp_tools_deferred(reg, threshold=8)
    assert deferred is True
    assert reg.get("tool_expand") is not None

    active_names = [item["function"]["name"] for item in reg.to_openai_tools()]
    assert "wiki_read" in active_names
    assert "tool_expand" in active_names
    assert all(not n.startswith("mcp__") for n in active_names)

    catalog = reg.deferred_catalog_prompt()
    assert "mcp__srv__tool_0" in catalog
    assert "tool_expand" in catalog

    expanded = reg.expand_tools(["mcp__srv__tool_0", "mcp__srv__tool_3"])
    assert expanded == ["mcp__srv__tool_0", "mcp__srv__tool_3"]
    active_after = [item["function"]["name"] for item in reg.to_openai_tools()]
    assert "mcp__srv__tool_0" in active_after
    assert "mcp__srv__tool_3" in active_after
    assert "mcp__srv__tool_1" not in active_after


@pytest.mark.asyncio
async def test_executor_refreshes_schema_after_tool_expand_and_exempts_step() -> None:
    reg = ToolRegistry([_DummyTool("core_tool")])
    reg.register(_DummyTool("mcp__github__list_issues"), deferred=True)
    reg.register(ToolExpandTool(reg))

    seen_schemas: List[List[str]] = []

    class _FakeRouter:
        def __init__(self) -> None:
            self.turn = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            seen_schemas.append([t["function"]["name"] for t in tools])
            self.turn += 1
            if self.turn == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="c1",
                            name="tool_expand",
                            arguments_json='{"tool_names": ["mcp__github__list_issues"]}',
                        )
                    ],
                    usage=LLMUsage(),
                )
            if self.turn == 2:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="c2",
                            name="mcp__github__list_issues",
                            arguments_json="{}",
                        )
                    ],
                    usage=LLMUsage(),
                )
            return LLMCompletionResult(content="done", usage=LLMUsage())

    executor = ToolExecutor(_FakeRouter())
    ctx = ToolExecutionContext(turn_id="t1", session_id="s1", config=AppConfig())
    # max_steps=1 still succeeds because tool_expand is a meta-tool exempt from budget.
    result = await executor.run(
        messages=[{"role": "user", "content": "check issues"}],
        registry=reg,
        ctx=ctx,
        max_steps=1,
    )
    assert result.final_text == "done"
    assert "mcp__github__list_issues" not in seen_schemas[0]
    assert "mcp__github__list_issues" in seen_schemas[1]


def test_narrow_mandate_for_worker_spec_never_expands() -> None:
    mandate = WorkerMandate(
        max_steps=12,
        max_reworks=1,
        max_cost_cny=1.0,
        max_wall_seconds=300,
        allow_network=False,
        shell_policy="safe_only",
        surface_write_policy="propose_diff",
    )
    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="tester", name="Tester"),
        model=WorkerModelSpec(max_steps=30, max_reworks=3, max_cost_cny=5.0, max_wall_seconds=900),
        mandate=WorkerMandateSpec(
            allow_network=True,
            shell_policy="confirm",
            surface_write_policy="direct",
        ),
    )
    narrowed = narrow_mandate_for_worker_spec(mandate, spec)
    assert narrowed.max_steps == 12
    assert narrowed.max_reworks == 1
    assert narrowed.max_cost_cny == 1.0
    assert narrowed.max_wall_seconds == 300
    assert narrowed.allow_network is False
    assert narrowed.shell_policy == "safe_only"
    assert narrowed.surface_write_policy == "propose_diff"


def test_worker_stages_helpers_and_backward_compat_exports() -> None:
    msgs = build_worker_initial_messages(
        goal_prompt="分析数据",
        worktree_path="/tmp/wt",
        deferred_tools_prompt="【可按需展开的延迟工具目录】\n- `mcp__a__b`",
    )
    assert msgs[-1] == {"role": "user", "content": "分析数据"}
    assert any("隔离工作目录：/tmp/wt" in m["content"] for m in msgs)
    assert any("mcp__a__b" in m["content"] for m in msgs)

    refs = build_result_refs("bg_1", "/tmp/report.md", [])
    assert refs == ["ref:bg_1:report", "ref:bg_1:md"]
    abort = build_watchdog_abort_report("循环超时", [])
    assert "循环超时" in abort

    # Re-exports from brain.worker_runner stay intact.
    assert compute_worker_progress_pct(prev_pct=10, step=2, limit=10) >= 10
    assert clean_result_narration("我先查看目录。\n最终结果：已完成")
    assert result_summary_preview("短摘要") == "短摘要"
