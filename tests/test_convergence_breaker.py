"""Convergence-suppression loop breaker must converge, not fail the task.

Reproduces the failure mode of the PCIe 5.0 research task: after 18 combined
web_search/web_fetch calls the executor suppresses search tools; the model then
emitted four parallel web_search calls in one round. Counting each call as a
separate violation tripped the loop breaker on that single round and aborted
the whole task with circuit_breaker.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from brain.config import AppConfig
from brain.llm_router import LLMCompletionResult, ToolCallRequest
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate


class _WebSearchTool(Tool):
    name = "web_search"
    description = "search"
    default_risk = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        query = str(arguments.get("query") or "")
        return ToolResult(ok=True, output=f"result for {query}", summary="ok")


class _WriteTool(Tool):
    name = "doc_generate"
    description = "write"
    default_risk = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
    }

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        return ToolResult(ok=True, output="written", summary="written")


class _BurstAfterBudgetRouter:
    """Fires 6 distinct searches per round for 3 rounds, then 4 parallel
    web_search calls per round (the shape that used to trip the breaker)."""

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
        if self.calls <= 3:
            return LLMCompletionResult(
                tool_calls=[
                    ToolCallRequest(
                        id=f"s{self.calls}_{i}",
                        name="web_search",
                        arguments_json=f'{{"query":"q{self.calls}_{i}"}}',
                    )
                    for i in range(6)
                ]
            )
        if self.calls == 4:
            # Suppression is now active (18 search calls). 4 parallel calls in a
            # single round = ONE stubborn round, not 4 violations.
            return LLMCompletionResult(
                tool_calls=[
                    ToolCallRequest(
                        id=f"b{self.calls}_{i}",
                        name="web_search",
                        arguments_json=f'{{"query":"b{self.calls}_{i}"}}',
                    )
                    for i in range(4)
                ]
            )
        if self.calls == 5:
            return LLMCompletionResult(
                tool_calls=[
                    ToolCallRequest(
                        id=f"b{self.calls}_{i}",
                        name="web_search",
                        arguments_json=f'{{"query":"b{self.calls}_{i}"}}',
                    )
                    for i in range(4)
                ]
            )
        return LLMCompletionResult(content="done")


@pytest.mark.asyncio
async def test_suppressed_parallel_burst_does_not_trip_circuit_breaker() -> None:
    router = _BurstAfterBudgetRouter()
    executor = ToolExecutor(router)
    ctx = ToolExecutionContext(
        turn_id="t-converge",
        session_id="s-converge",
        config=AppConfig(),
        worker_mandate=WorkerMandate(),
    )
    res = await executor.run(
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        registry=ToolRegistry([_WebSearchTool(), _WriteTool()]),
        ctx=ctx,
        max_steps=14,
    )
    assert res.final_text == "done"
    assert res.stopped_reason != "circuit_breaker"
    # Round 4 still sees web_search; after its 1 violation the tool remains in
    # schema; round 5 is the 2nd violation and evicts web_search.
    assert "web_search" in router.seen_tool_names[3]
    assert "web_search" in router.seen_tool_names[4]
    assert "web_search" not in router.seen_tool_names[5]
    # All 8 blocked calls were answered with BLOCKED_CONVERGENCE tool messages.
    last_messages = router.seen_messages[-1]
    blocked = [m for m in last_messages if m.get("role") == "tool" and "BLOCKED_CONVERGENCE" in str(m.get("content"))]
    assert len(blocked) == 8


class _StubbornRouter:
    """Keeps calling the suppressed tool every round, ignoring the schema eviction."""

    def __init__(self) -> None:
        self.calls = 0
        self.seen_messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(self, messages, tools, **kwargs):
        self.calls += 1
        self.seen_messages.append([dict(m) for m in messages])
        if self.calls <= 3:
            return LLMCompletionResult(
                tool_calls=[
                    ToolCallRequest(
                        id=f"s{self.calls}_{i}",
                        name="web_search",
                        arguments_json=f'{{"query":"q{self.calls}_{i}"}}',
                    )
                    for i in range(6)
                ]
            )
        if self.calls <= 7:
            return LLMCompletionResult(
                tool_calls=[
                    ToolCallRequest(
                        id=f"x{self.calls}",
                        name="web_search",
                        arguments_json=f'{{"query":"x{self.calls}"}}',
                    )
                ]
            )
        return LLMCompletionResult(content="done")


@pytest.mark.asyncio
async def test_repeated_suppressed_violations_escalate_to_forced_convergence() -> None:
    router = _StubbornRouter()
    executor = ToolExecutor(router)
    ctx = ToolExecutionContext(
        turn_id="t-converge-2",
        session_id="s-converge-2",
        config=AppConfig(),
        worker_mandate=WorkerMandate(),
    )
    res = await executor.run(
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}],
        registry=ToolRegistry([_WebSearchTool(), _WriteTool()]),
        ctx=ctx,
        max_steps=14,
    )
    assert res.final_text == "done"
    assert res.stopped_reason != "circuit_breaker"
    final_messages = router.seen_messages[-1]
    assert any("收敛熔断" in str(m.get("content")) for m in final_messages)
