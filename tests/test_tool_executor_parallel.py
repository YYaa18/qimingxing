from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.config import AppConfig, ProfileConfig, ShellToolConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, ToolCallRequest
from brain.tools import Tool, ToolExecutionContext, ToolExecutor, ToolRegistry, ToolResult
from brain.tools.shell_tool import ShellTool
from protocol.models import RiskLevel


class _ScriptedRouter(LLMRouter):
    def __init__(self, config: AppConfig, steps: List[LLMCompletionResult]) -> None:
        super().__init__(config)
        self._steps = list(steps)
        self.recorded_messages: List[List[Dict[str, Any]]] = []
        self.profile_names: List[Optional[str]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> LLMCompletionResult:
        self.recorded_messages.append([dict(m) for m in messages])
        self.profile_names.append(profile_name)
        if not self._steps:
            return LLMCompletionResult(content="完成")
        res = self._steps.pop(0)
        if res.content and on_text_delta is not None:
            await on_text_delta(res.content)
        return res


class _Tracker:
    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self.events: List[str] = []


class _ReadTool(Tool):
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    def __init__(
        self,
        name: str,
        tracker: _Tracker,
        *,
        delay: float = 0.05,
        fail: bool = False,
        safe: bool = True,
    ) -> None:
        self.name = name
        self.description = name
        self.parameters_schema = {"type": "object", "properties": {}}
        self.concurrency_safe = safe
        self.tracker = tracker
        self.delay = delay
        self.fail = fail

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        self.tracker.active += 1
        self.tracker.max_active = max(self.tracker.max_active, self.tracker.active)
        self.tracker.events.append(f"{self.name}:start")
        try:
            await asyncio.sleep(self.delay)
            self.tracker.events.append(f"{self.name}:end")
            if self.fail:
                raise RuntimeError("boom")
            return ToolResult(ok=True, output=f"ok:{self.name}", summary="成功")
        finally:
            self.tracker.active -= 1


def _config() -> AppConfig:
    return AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="m"
            )
        },
    )


async def test_readonly_tools_run_in_batch_and_write_back_in_model_order() -> None:
    tracker = _Tracker()
    registry = ToolRegistry(
        [
            _ReadTool("read_a", tracker),
            _ReadTool("read_b", tracker),
            _ReadTool("serial_c", tracker, safe=False),
            _ReadTool("read_d", tracker),
        ]
    )
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="c1", name="read_a", arguments_json="{}"),
                    ToolCallRequest(id="c2", name="read_b", arguments_json="{}"),
                    ToolCallRequest(id="c3", name="serial_c", arguments_json="{}"),
                    ToolCallRequest(id="c4", name="read_d", arguments_json="{}"),
                ],
            ),
            LLMCompletionResult(content="完成"),
        ],
    )
    completed: List[str] = []
    statuses: List[str] = []

    async def _on_status(status, tool, label, step, limit):
        statuses.append(f"{status}:{tool}")

    async def _on_step_complete(step_idx, step):
        completed.append(step.tool_name)

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=_config(),
        on_status=_on_status,
        on_step_complete=_on_step_complete,
    )
    await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "查"}],
        registry=registry,
        ctx=ctx,
    )

    # read_a/read_b overlap; serial_c is a hard barrier; read_d runs alone.
    assert tracker.max_active == 2
    assert tracker.events.index("read_b:end") < tracker.events.index("serial_c:start")
    assert tracker.events.index("serial_c:end") < tracker.events.index("read_d:start")

    # Trace, callbacks and tool messages all follow the model's original order.
    assert completed == ["read_a", "read_b", "serial_c", "read_d"]
    tool_ids = [
        m["tool_call_id"]
        for m in router.recorded_messages[1]
        if m.get("role") == "tool"
    ]
    assert tool_ids == ["c1", "c2", "c3", "c4"]
    assert [s for s in statuses if s.startswith("running:")] == [
        "running:read_a",
        "running:read_b",
        "running:serial_c",
        "running:read_d",
    ]


async def test_single_readonly_tool_stays_serial() -> None:
    tracker = _Tracker()
    registry = ToolRegistry([_ReadTool("read_a", tracker)])
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="c1", name="read_a", arguments_json="{}")
                ],
            ),
            LLMCompletionResult(content="完成"),
        ],
    )
    ctx = ToolExecutionContext(turn_id="t2", session_id="s1", config=_config())
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "查"}],
        registry=registry,
        ctx=ctx,
    )

    assert tracker.max_active == 1
    assert len(result.trace_steps) == 1


async def test_parallel_exception_isolated_and_order_preserved() -> None:
    tracker = _Tracker()
    registry = ToolRegistry(
        [
            _ReadTool("read_a", tracker, fail=True),
            _ReadTool("read_b", tracker),
        ]
    )
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="c1", name="read_a", arguments_json="{}"),
                    ToolCallRequest(id="c2", name="read_b", arguments_json="{}"),
                ],
            ),
            LLMCompletionResult(content="完成"),
        ],
    )
    ctx = ToolExecutionContext(turn_id="t3", session_id="s1", config=_config())
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "查"}],
        registry=registry,
        ctx=ctx,
    )

    assert tracker.max_active == 2
    assert [step.tool_name for step in result.trace_steps] == ["read_a", "read_b"]
    assert result.trace_steps[0].status == "error"
    assert result.trace_steps[1].status == "ok"


async def test_parallel_switch_falls_back_to_serial_batches() -> None:
    tracker = _Tracker()
    registry = ToolRegistry(
        [_ReadTool("read_a", tracker), _ReadTool("read_b", tracker)]
    )
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="c1", name="read_a", arguments_json="{}"),
                    ToolCallRequest(id="c2", name="read_b", arguments_json="{}"),
                ],
            ),
            LLMCompletionResult(content="完成"),
        ],
    )
    cfg = _config()
    cfg.background_tasks.parallel_readonly_tools = False
    ctx = ToolExecutionContext(turn_id="t5", session_id="s1", config=cfg)
    await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "查"}],
        registry=registry,
        ctx=ctx,
    )
    assert tracker.max_active == 1


async def test_parallel_batch_still_writes_back_results_after_breaker() -> None:
    tracker = _Tracker()
    registry = ToolRegistry([_ReadTool("read_fail", tracker, fail=True)])
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="c1", name="read_fail", arguments_json="{}"),
                    ToolCallRequest(id="c2", name="read_fail", arguments_json="{}"),
                    ToolCallRequest(id="c3", name="read_fail", arguments_json="{}"),
                ],
            ),
        ],
    )
    ctx = ToolExecutionContext(turn_id="t4", session_id="s1", config=_config())
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "查"}],
        registry=registry,
        ctx=ctx,
    )

    assert tracker.max_active == 3
    assert len(result.trace_steps) == 3
    assert result.stopped_reason == "circuit_breaker"
    tool_ids = [
        m["tool_call_id"]
        for m in router.recorded_messages[-1]
        if m.get("role") == "tool"
    ]
    assert tool_ids == ["c1", "c2", "c3"]


async def test_max_steps_guard_injects_disk_ground_truth(tmp_path: Path) -> None:
    artifact = tmp_path / "summary.md"
    artifact.write_text("已写入", encoding="utf-8")
    tracker = _Tracker()
    registry = ToolRegistry(
        [_ReadTool("doc_generate", tracker, safe=False)]
    )
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="write",
                        name="doc_generate",
                        arguments_json=f'{{"output_path": "{artifact}"}}',
                    )
                ],
            ),
            LLMCompletionResult(content="完成"),
        ],
    )
    ctx = ToolExecutionContext(turn_id="t8", session_id="s1", config=_config())
    await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "写文件"}],
        registry=registry,
        ctx=ctx,
        max_steps=1,
    )
    wrap_system = "\n".join(
        str(message.get("content") or "")
        for message in router.recorded_messages[-1]
        if message.get("role") == "system"
    )
    assert "Ground Truth" in wrap_system
    assert "summary.md" in wrap_system
    assert "严禁否认已落盘文件" in wrap_system


async def test_plan_update_only_rounds_are_exempt_from_max_steps() -> None:
    tracker = _Tracker()
    registry = ToolRegistry(
        [
            _ReadTool("plan_update", tracker, safe=False),
            _ReadTool("read_a", tracker),
        ]
    )
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="meta", name="plan_update", arguments_json="{}"
                    )
                ],
            ),
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="work", name="read_a", arguments_json="{}")
                ],
            ),
            LLMCompletionResult(content="完成"),
        ],
    )
    ctx = ToolExecutionContext(turn_id="t7", session_id="s1", config=_config())
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "做"}],
        registry=registry,
        ctx=ctx,
        max_steps=1,
    )
    assert [step.tool_name for step in result.trace_steps] == [
        "plan_update",
        "read_a",
    ]
    assert "read_a" in result.called_tools


async def test_profile_resolver_can_switch_phase_per_step() -> None:
    tracker = _Tracker()
    registry = ToolRegistry([_ReadTool("read_a", tracker)])
    router = _ScriptedRouter(
        _config(),
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="c1", name="read_a", arguments_json="{}")
                ],
            ),
            LLMCompletionResult(content="完成"),
        ],
    )
    ctx = ToolExecutionContext(turn_id="t6", session_id="s1", config=_config())
    await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "查"}],
        registry=registry,
        ctx=ctx,
        profile_name="exec",
        profile_name_resolver=lambda step: (
            "@slot:worker_planner" if step == 2 else "exec"
        ),
    )
    assert router.profile_names == ["exec", "@slot:worker_planner"]


def test_shell_exec_only_allows_safe_commands_into_parallel_batches(
    tmp_path: Path,
) -> None:
    tool = ShellTool(
        ShellToolConfig(
            safe_commands=["git status"],
            blocked_patterns=["rm -rf"],
            default_cwd=str(tmp_path),
        )
    )
    assert tool.is_concurrency_safe({"command": "git status"}) is True
    assert tool.is_concurrency_safe({"command": "echo hi"}) is False
    assert tool.is_concurrency_safe({"command": "rm -rf /"}) is False
