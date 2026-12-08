from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.tools import Tool, ToolExecutionContext, ToolExecutor, ToolRegistry, ToolResult
from brain.tools.harness_guard import guarded_pytest_completion
from brain.worker import WorkerMandate
from protocol.models import RiskLevel


class _ShellStub(Tool):
    name = "shell_exec"
    description = "shell stub"
    default_risk: RiskLevel = "confirm"
    parameters_schema = {
        "type": "object",
        "properties": {"command": {"type": "string"}, "cwd": {"type": "string"}},
        "required": ["command"],
    }

    def __init__(self, *, exit_code: int = 0, cancel: bool = False) -> None:
        self.exit_code = exit_code
        self.cancel = cancel
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls.append(arguments)
        if self.cancel:
            ctx.cancel_event.set()
        ok = self.exit_code == 0
        return ToolResult(
            ok=ok,
            output=f"[exit_code={self.exit_code} | cwd=/tmp]\n2 passed in 0.10s",
            summary=f"命令完成 (exit={self.exit_code})" if ok else "命令失败",
            status="ok" if ok else "error",
            metadata={
                "exit_code": self.exit_code,
                "cwd": "/tmp",
                "sources": [{"title": "pytest", "url": "https://example.test/pytest"}],
            },
        )


class _ScriptedRouter(LLMRouter):
    def __init__(self, config: AppConfig, steps: List[LLMCompletionResult]) -> None:
        super().__init__(config)
        self.steps = list(steps)
        self.recorded_messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        self.recorded_messages.append([dict(message) for message in messages])
        result = self.steps.pop(0) if self.steps else LLMCompletionResult(
            content="模型收尾",
            usage=LLMUsage(prompt_tokens=5000, completion_tokens=100, total_tokens=5100),
        )
        if result.content and on_text_delta is not None:
            await on_text_delta(result.content)
        return result


def _config(*, enabled: bool = True) -> AppConfig:
    config = AppConfig(
        default_profile="mock_local",
        profiles={"mock_local": ProfileConfig(name="mock_local", label="Mock", provider="mock", model="m")},
    )
    config.experimental.harness_mm_guard = enabled
    config.experimental.harness_mm_direct_guard = enabled
    return config


def _tool_step(command: str, call_id: str = "call_1") -> LLMCompletionResult:
    return LLMCompletionResult(
        content="",
        tool_calls=[ToolCallRequest(id=call_id, name="shell_exec", arguments_json=json.dumps({"command": command}))],
        usage=LLMUsage(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
        annotations=[{"title": "model annotation", "url": "https://example.test/model"}],
    )


async def _run(
    *,
    enabled: bool = True,
    command: str = "python3 -m pytest -q",
    tool: Optional[_ShellStub] = None,
    multi_call: bool = False,
    ctx_overrides: Optional[Dict[str, Any]] = None,
):
    config = _config(enabled=enabled)
    shell = tool or _ShellStub()
    router = _ScriptedRouter(config, [_tool_step(command)])
    if multi_call:
        router.steps[0].tool_calls.append(
            ToolCallRequest(id="call_2", name="shell_exec", arguments_json=json.dumps({"command": command}))
        )
    context_args: Dict[str, Any] = {"permission_mode": "full", **(ctx_overrides or {})}
    ctx = ToolExecutionContext(
        turn_id="turn_1",
        session_id="session_1",
        config=config,
        **context_args,
    )
    checkpoints: List[tuple[int, List[Dict[str, Any]]]] = []
    streamed: List[str] = []

    async def on_delta(text: str) -> None:
        streamed.append(text)

    async def on_checkpoint(step: int, messages: List[Dict[str, Any]]) -> None:
        checkpoints.append((step, messages))

    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "run tests"}],
        registry=ToolRegistry([shell]),
        ctx=ctx,
        on_text_delta=on_delta,
        on_checkpoint=on_checkpoint,
    )
    return result, router, shell, checkpoints, streamed


@pytest.mark.parametrize(
    "command",
    [
        "pytest",
        "pytest -q tests/test_a.py::test_ok",
        "python -m pytest",
        "python3 -m pytest -q",
        ".venv/bin/python -m pytest -q",
        ".venv/bin/pytest --maxfail=1",
    ],
)
def test_guard_accepts_only_structured_pytest_commands(command: str) -> None:
    result = ToolResult(ok=True, output="1 passed", status="ok", metadata={"exit_code": 0})
    assert guarded_pytest_completion(
        tool_name="shell_exec", arguments={"command": command}, result=result, config=_config()
    ) is not None


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q && rm -rf /tmp/nope",
        "pytest; echo fake",
        "pytest | cat",
        "pytest > result.txt",
        "pytest $(echo fake)",
        "pytest `echo fake`",
        "echo pytest",
        "python script.py",
        "uv run pytest",
        "pytest --help",
        "pytest --collect-only -q",
        "python3 -m pytest --fixtures",
        "python3 -m pytest --setup-plan",
        "pytest --version",
        "pytest\nrm -rf /tmp/nope",
        "",
    ],
)
def test_guard_rejects_shell_composition_and_non_pytest_commands(command: str) -> None:
    result = ToolResult(ok=True, output="1 passed", status="ok", metadata={"exit_code": 0})
    assert guarded_pytest_completion(
        tool_name="shell_exec", arguments={"command": command}, result=result, config=_config()
    ) is None


@pytest.mark.parametrize(
    ("result", "enabled"),
    [
        (ToolResult(ok=False, output="failed", status="error", metadata={"exit_code": 1}), True),
        (ToolResult(ok=True, output="ok", status="ok", metadata={}), True),
        (ToolResult(ok=True, output="ok", status="ok", metadata={"exit_code": 1}), True),
        (ToolResult(ok=True, output="ok", status="ok", metadata={"exit_code": False}), True),
        (ToolResult(ok=True, output="ok", status="ok", metadata={"exit_code": 0}), False),
    ],
)
def test_guard_requires_success_exit_code_and_opt_in(result: ToolResult, enabled: bool) -> None:
    assert guarded_pytest_completion(
        tool_name="shell_exec", arguments={"command": "pytest"}, result=result, config=_config(enabled=enabled)
    ) is None


@pytest.mark.parametrize(
    ("plan_enabled", "direct_enabled", "expected"),
    [
        (False, False, False),
        (True, False, False),
        (False, True, True),
        (True, True, True),
    ],
)
def test_direct_guard_is_independent_of_plan_guard(
    plan_enabled: bool, direct_enabled: bool, expected: bool
) -> None:
    config = _config(enabled=plan_enabled)
    config.experimental.harness_mm_direct_guard = direct_enabled
    result = ToolResult(ok=True, output="1 passed", status="ok", metadata={"exit_code": 0})
    completion = guarded_pytest_completion(
        tool_name="shell_exec", arguments={"command": "pytest"}, result=result, config=config
    )
    assert (completion is not None) is expected


async def test_ab_same_tool_run_saves_exactly_one_model_call() -> None:
    baseline, baseline_router, baseline_shell, baseline_checkpoints, _ = await _run(enabled=False)
    guarded, guarded_router, guarded_shell, guarded_checkpoints, streamed = await _run(enabled=True)

    assert len(baseline_router.recorded_messages) == 2
    assert len(guarded_router.recorded_messages) == 1
    assert baseline_shell.calls == guarded_shell.calls == [{"command": "python3 -m pytest -q"}]
    assert baseline.stopped_reason == guarded.stopped_reason == "completed"
    assert baseline.called_tools == guarded.called_tools == ["shell_exec"]
    assert len(baseline.trace_steps) == len(guarded.trace_steps) == 1
    assert guarded.trace_steps[0].sources == [{"title": "pytest", "url": "https://example.test/pytest"}]
    assert guarded.sources == [{"title": "model annotation", "url": "https://example.test/model"}]
    assert "测试已通过" in guarded.final_text
    assert "2 passed" in guarded.final_text
    assert "".join(streamed) == guarded.final_text
    assert len(baseline_checkpoints) == len(guarded_checkpoints) == 1
    assert guarded_checkpoints[0][0] == 2
    assert guarded_checkpoints[0][1][-1]["role"] == "tool"

    def totals(result: Any) -> tuple[int, int, int]:
        return (
            sum(usage.prompt_tokens for usage in result.usages),
            sum(usage.completion_tokens for usage in result.usages),
            sum(usage.total_tokens for usage in result.usages),
        )

    assert totals(baseline) == (6000, 200, 6200)
    assert totals(guarded) == (1000, 100, 1100)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"command": "python3 -m pytest -q", "tool": _ShellStub(exit_code=1)},
        {"command": "echo pytest"},
        {"multi_call": True},
        {"ctx_overrides": {"worker_mandate": WorkerMandate(origin="system", shell_policy="confirm")}},
        {"ctx_overrides": {"pop_steer_messages": lambda: ["改为只检查语法"]}},
        {"tool": _ShellStub(cancel=True)},
    ],
)
async def test_non_guarded_cases_keep_the_original_model_path(kwargs: Dict[str, Any]) -> None:
    if kwargs.get("tool") is not None and kwargs["tool"].cancel:
        with pytest.raises(asyncio.CancelledError):
            await _run(**kwargs)
        return
    result, router, _, _, _ = await _run(**kwargs)
    assert len(router.recorded_messages) == 2
    assert result.final_text == "模型收尾"


async def test_guard_runs_after_normal_approval() -> None:
    approvals: List[str] = []

    async def approve(tool_name: str, risk_level: RiskLevel, summary: str, details: Dict[str, Any], timeout: int):
        approvals.append(tool_name)
        return True, False

    result, router, shell, _, _ = await _run(
        ctx_overrides={"permission_mode": "confirm", "on_approval": approve},
    )
    assert approvals == ["shell_exec"]
    assert len(shell.calls) == 1
    assert len(router.recorded_messages) == 1
    assert "测试已通过" in result.final_text
