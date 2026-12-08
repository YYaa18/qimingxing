from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig, WebSearchToolConfig
from brain.context_builder import estimate_tokens
from brain.hub.tool_schema import build_turn_tools_schema, select_harness_plan_mode
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.tools import Tool, ToolExecutionContext, ToolExecutor, ToolRegistry, ToolResult, ToolTraceStep
from brain.tools.harness_plan import (
    HARNESS_PLAN_COMPACT_TOOL_SCHEMA,
    HARNESS_PLAN_TOOL_NAME,
    HARNESS_PLAN_TOOL_SCHEMA,
    format_plan_completion,
    format_plan_record,
    parse_harness_plan,
    render_harness_step,
)
from brain.tools.web_search import FetchPageResult, SearchHit, WebFetchTool, WebSearchTool
from brain.worker import WorkerMandate, build_router_registry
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

    def __init__(
        self,
        outcomes: List[int],
        *,
        cancel_on: Optional[int] = None,
        stdouts: Optional[List[str]] = None,
    ) -> None:
        self.outcomes = list(outcomes)
        self.cancel_on = cancel_on
        self.stdouts = list(stdouts or [])
        self.calls: List[Dict[str, Any]] = []

    def approval_scope_key(self, arguments: Dict[str, Any]) -> str:
        return "shell_exec:python3 -m"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls.append(arguments)
        index = len(self.calls) - 1
        if self.cancel_on == index:
            ctx.cancel_event.set()
        exit_code = self.outcomes[index] if index < len(self.outcomes) else 0
        ok = exit_code == 0
        metadata: Dict[str, Any] = {"exit_code": exit_code, "cwd": "/tmp"}
        data: Dict[str, Any] = {}
        if arguments.get("_harness_capture_stdout") is True:
            data["stdout_lines"] = (self.stdouts[index] if index < len(self.stdouts) else "").splitlines()
            data["stdout_truncated"] = False
        return ToolResult(
            ok=ok,
            output=f"[exit_code={exit_code} | cwd=/tmp]\nstep {index + 1} finished",
            summary=f"命令完成 (exit={exit_code})" if ok else "命令失败",
            status="ok" if ok else "error",
            metadata=metadata,
            data=data,
        )


class _WikiSearchStub(Tool):
    name = "wiki_search"
    description = "wiki search stub"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["query"],
    }

    def __init__(self, items: Optional[List[Dict[str, Any]]] = None) -> None:
        self.items = items if items is not None else [{"path": "topics/invoice.md", "title": "发票"}]
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls.append(arguments)
        return ToolResult(
            ok=True,
            output="Wiki 命中 1 条",
            summary="Wiki 命中 1 条",
            metadata={"items": self.items},
            data={"items": self.items},
        )


class _WikiReadStub(Tool):
    name = "wiki_read"
    description = "wiki read stub"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls.append(arguments)
        if self.fail:
            return ToolResult(ok=False, output="Wiki 读取失败", summary="Wiki 读取失败", status="error")
        return ToolResult(
            ok=True,
            output="# 发票\n\n核对流程",
            summary="已读取 Wiki 页面",
            data={"path": arguments["path"], "title": "发票", "markdown": "# 发票"},
        )


class _Emitter:
    def __init__(self) -> None:
        self.spans: List[Dict[str, Any]] = []

    def start_span(self, **kwargs: Any) -> Any:
        handle = type("Handle", (), {"span_id": f"span_{len(self.spans)}", "finish": lambda self, **_: None})()
        self.spans.append({"component": kwargs.get("component"), "handle": handle})
        return handle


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
            content="模型恢复总结",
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
    return config


def _plan_step(commands: List[str], *, cwd: str = "/tmp/project", call_id: str = "plan_1") -> LLMCompletionResult:
    arguments = {"cwd": cwd, "steps": [{"command": command} for command in commands]}
    return LLMCompletionResult(
        content="",
        tool_calls=[
            ToolCallRequest(
                id=call_id,
                name=HARNESS_PLAN_TOOL_NAME,
                arguments_json=json.dumps(arguments),
            )
        ],
        usage=LLMUsage(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
        annotations=[{"title": "plan", "url": "https://example.test/plan"}],
    )


def _schema(config: AppConfig, shell: _ShellStub, *, enabled: bool = True) -> List[Dict[str, Any]]:
    registry = ToolRegistry([shell])
    schema, _ = build_turn_tools_schema(
        registry,
        config,
        config.profiles["mock_local"],
        use_tools=enabled,
        harness_plan_mode="full",
    )
    return schema


async def _run_plan(
    commands: List[str],
    *,
    outcomes: Optional[List[int]] = None,
    enabled: bool = True,
    max_steps: int = 8,
    mixed: bool = False,
    ctx_overrides: Optional[Dict[str, Any]] = None,
    plan_arguments: Optional[Dict[str, Any]] = None,
    cancel_on: Optional[int] = None,
    cwd: str = "/tmp/project",
    stdouts: Optional[List[str]] = None,
):
    config = _config(enabled=enabled)
    shell = _ShellStub(outcomes or [0] * len(commands), cancel_on=cancel_on, stdouts=stdouts)
    plan_result = _plan_step(commands, cwd=cwd)
    if plan_arguments is not None:
        plan_result.tool_calls[0].arguments_json = json.dumps(plan_arguments)
    if mixed:
        plan_result.tool_calls.append(
            ToolCallRequest(id="direct_1", name="shell_exec", arguments_json='{"command":"pytest -q"}')
        )
    router = _ScriptedRouter(config, [plan_result])
    emitter = _Emitter()
    context_args: Dict[str, Any] = {
        "permission_mode": "full",
        "trace_emitter": emitter,
        **(ctx_overrides or {}),
    }
    ctx = ToolExecutionContext(
        turn_id="turn_plan",
        session_id="session_plan",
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
        messages=[{"role": "user", "content": "compile and test"}],
        registry=ToolRegistry([shell]),
        ctx=ctx,
        tools_schema=_schema(config, shell, enabled=enabled),
        max_steps=max_steps,
        on_text_delta=on_delta,
        on_checkpoint=on_checkpoint,
    )
    return result, router, shell, emitter, checkpoints, streamed


def test_plan_schema_is_opt_in_and_requires_shell() -> None:
    config = _config(enabled=False)
    shell = _ShellStub([0])
    registry = ToolRegistry([shell])
    profile = config.profiles["mock_local"]

    default_registry = build_router_registry(registry, bucket="quick")
    default_schema, _ = build_turn_tools_schema(default_registry, config, profile, use_tools=True, harness_plan_mode="full")
    assert not any((tool.get("function") or {}).get("name") == "shell_exec" for tool in default_schema)
    assert HARNESS_PLAN_TOOL_SCHEMA not in default_schema

    config.experimental.harness_mm_guard = True
    experimental_registry = build_router_registry(
        registry, bucket="quick", extra_tool_names={"shell_exec"}
    )
    schema, _ = build_turn_tools_schema(experimental_registry, config, profile, use_tools=True, harness_plan_mode="full")
    assert any((tool.get("function") or {}).get("name") == "shell_exec" for tool in schema)
    assert HARNESS_PLAN_TOOL_SCHEMA in schema

    config.tools.shell.enabled = False
    disabled_schema, _ = build_turn_tools_schema(ToolRegistry([]), config, profile, use_tools=True)
    assert HARNESS_PLAN_TOOL_SCHEMA not in disabled_schema

    config.tools.shell.enabled = True
    no_tools_schema, _ = build_turn_tools_schema(experimental_registry, config, profile, use_tools=False)
    assert no_tools_schema == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"steps": []},
        {"steps": [{"command": "pytest -q"}] * 5},
        {"steps": [{"command": "pytest -q"}], "extra": True},
        {"steps": [{"command": "pytest -q", "cwd": "/tmp"}]},
        {"steps": [{"command": ""}]},
        {"steps": [{"command": "pytest -q && rm -rf /tmp/nope"}]},
        {"steps": [{"command": "pytest -q | cat"}]},
        {"steps": [{"command": "pytest > result.txt"}]},
        {"steps": [{"command": "pytest $(echo fake)"}]},
        {"steps": [{"command": "pytest\nrm -rf /tmp/nope"}]},
        {"steps": [{"command": "pytest 'unterminated"}]},
        {"steps": [{"command": "x" * 513}]},
        {"steps": [{"command": "pytest"}], "cwd": 123},
    ],
)
def test_parse_plan_rejects_invalid_shapes_and_shell_composition(arguments: Dict[str, Any]) -> None:
    plan, error = parse_harness_plan(arguments)
    assert plan is None
    assert error


def test_parse_plan_accepts_bounded_single_commands() -> None:
    plan, error = parse_harness_plan(
        {"cwd": "/tmp/project", "steps": [{"command": "python3 -m py_compile a.py"}, {"command": "pytest -q"}]}
    )
    assert error == ""
    assert plan is not None
    assert plan.cwd == "/tmp/project"
    assert [step.command for step in plan.steps] == ["python3 -m py_compile a.py", "pytest -q"]


def test_parse_plan_accepts_optional_shell_tool_and_quoted_semicolons() -> None:
    plan, error = parse_harness_plan(
        {
            "steps": [
                {"command": "python3 -c \"print('a'); print('b')\"", "tool": "shell_exec"},
                {"command": "pytest -q"},
            ]
        }
    )
    assert error == ""
    assert plan is not None
    assert plan.steps[0].tool == "shell_exec"


def test_parse_plan_accepts_safe_find_variants_but_rejects_writing_flags() -> None:
    safe = {
        "cwd": "/tmp/project",
        "steps": [
            {"command": "find . -type f -name \"test_*.py\" -not -path \"*/.git/*\""},
            {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
        ],
    }
    plan, error = parse_harness_plan(safe)
    assert error == "" and plan is not None
    safe["steps"][0]["command"] = "find . -name 'test_*.py' -delete"
    plan, error = parse_harness_plan(safe)
    assert plan is None and error


async def test_plan_ab_saves_intermediate_and_final_model_calls() -> None:
    commands = ["python3 -m py_compile a.py", "python3 -m pytest -q"]
    planned, plan_router, plan_shell, _, _, _ = await _run_plan(commands)

    config = _config(enabled=False)
    baseline_shell = _ShellStub([0, 0])
    baseline_router = _ScriptedRouter(
        config,
        [
            LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="base_1", name="shell_exec", arguments_json=json.dumps({"command": commands[0], "cwd": "/tmp/project"}))],
                usage=LLMUsage(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
            ),
            LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="base_2", name="shell_exec", arguments_json=json.dumps({"command": commands[1], "cwd": "/tmp/project"}))],
                usage=LLMUsage(prompt_tokens=2000, completion_tokens=100, total_tokens=2100),
            ),
        ],
    )
    baseline = await ToolExecutor(baseline_router).run(
        messages=[{"role": "user", "content": "compile and test"}],
        registry=ToolRegistry([baseline_shell]),
        ctx=ToolExecutionContext(turn_id="baseline", session_id="baseline", config=config, permission_mode="full"),
        tools_schema=_schema(config, baseline_shell, enabled=False),
        max_steps=4,
    )

    assert len(baseline_router.recorded_messages) == 3
    assert len(plan_router.recorded_messages) == 1
    assert baseline_shell.calls == plan_shell.calls
    assert baseline.called_tools == ["shell_exec", "shell_exec"]
    assert planned.called_tools == ["harness_plan", "shell_exec", "shell_exec"]


async def test_two_step_plan_uses_one_model_call_and_no_fake_usage_or_spans() -> None:
    commands = ["python3 -m py_compile a.py", "python3 -m pytest -q"]
    result, router, shell, emitter, checkpoints, streamed = await _run_plan(commands)

    assert len(router.recorded_messages) == 1
    assert shell.calls == [
        {"command": commands[0], "cwd": "/tmp/project"},
        {"command": commands[1], "cwd": "/tmp/project"},
    ]
    assert result.final_text == "".join(streamed)
    assert "2/2 个步骤成功" in result.final_text
    assert result.called_tools == ["harness_plan", "shell_exec", "shell_exec"]
    assert [step.tool_name for step in result.trace_steps] == ["harness_plan", "shell_exec", "shell_exec"]
    assert sum(usage.total_tokens for usage in result.usages) == 1100
    assert [item[0] for item in checkpoints] == [2, 3, 4]
    components = [span["component"] for span in emitter.spans]
    assert components.count("model_turn") == 1
    assert components.count("harness_plan") == 1
    assert components.count("tool:shell_exec") == 2


async def test_plan_steps_each_require_approval_even_with_shared_scope() -> None:
    approvals: List[str] = []

    async def approve(tool_name: str, risk_level: RiskLevel, summary: str, details: Dict[str, Any], timeout: int):
        approvals.append(summary)
        return True, True

    result, _, shell, _, _, _ = await _run_plan(
        ["python3 -m py_compile a.py", "python3 -m pytest -q"],
        ctx_overrides={"permission_mode": "confirm", "on_approval": approve},
    )
    assert len(approvals) == 2
    assert len(shell.calls) == 2
    assert "2/2 个步骤成功" in result.final_text


async def test_failed_plan_step_stops_queue_and_folds_synthetic_history() -> None:
    result, router, shell, _, _, _ = await _run_plan(
        ["python3 -m py_compile a.py", "python3 -m pytest -q", "python3 -m py_compile b.py"],
        outcomes=[0, 1, 0],
    )
    assert len(router.recorded_messages) == 2
    assert len(shell.calls) == 2
    assert result.final_text == "模型恢复总结"
    fallback_messages = router.recorded_messages[-1]
    assert not any(
        call.get("id", "").startswith("plan_1_step_")
        for message in fallback_messages
        for call in (message.get("tool_calls") or [])
    )
    record = next(message["content"] for message in fallback_messages if "[Harness Plan 执行记录]" in message.get("content", ""))
    assert "步骤 2" in record and "error" in record
    assert "步骤 3" in record and "SKIPPED" in record


async def test_denied_plan_step_stops_before_shell_and_returns_to_model() -> None:
    async def deny(*args: Any) -> tuple[bool, bool]:
        return False, False

    result, router, shell, _, _, _ = await _run_plan(
        ["python3 -m py_compile a.py", "python3 -m pytest -q"],
        ctx_overrides={"permission_mode": "confirm", "on_approval": deny},
    )
    assert shell.calls == []
    assert len(router.recorded_messages) == 2
    assert result.final_text == "模型恢复总结"
    record = next(message["content"] for message in router.recorded_messages[-1] if "[Harness Plan 执行记录]" in message.get("content", ""))
    assert "denied" in record and "SKIPPED" in record


async def test_steer_cancels_remaining_plan_and_preserves_steer_message() -> None:
    result, router, shell, _, _, _ = await _run_plan(
        ["python3 -m py_compile a.py", "python3 -m pytest -q"],
        ctx_overrides={"pop_steer_messages": lambda: ["只做语法检查"]},
    )
    assert len(shell.calls) == 1
    assert len(router.recorded_messages) == 2
    assert result.final_text == "模型恢复总结"
    fallback_messages = router.recorded_messages[-1]
    assert any("[实时纠偏指令/steer] 只做语法检查" in message.get("content", "") for message in fallback_messages)
    assert any("SKIPPED" in message.get("content", "") for message in fallback_messages)


async def test_cancel_during_plan_raises_without_wrapup_model_call() -> None:
    with pytest.raises(asyncio.CancelledError):
        await _run_plan(
            ["python3 -m py_compile a.py", "python3 -m pytest -q"],
            cancel_on=0,
        )


async def test_invalid_mixed_and_oversized_plans_execute_no_shell() -> None:
    invalid, invalid_router, invalid_shell, _, _, _ = await _run_plan(
        ["pytest -q"], plan_arguments={"steps": [{"command": "pytest -q && echo bad"}]}
    )
    mixed, mixed_router, mixed_shell, _, _, _ = await _run_plan(["pytest -q"], mixed=True)
    oversized, oversized_router, oversized_shell, _, _, _ = await _run_plan(
        ["pytest -q", "pytest -q"], max_steps=2
    )
    for result, router, shell in (
        (invalid, invalid_router, invalid_shell),
        (mixed, mixed_router, mixed_shell),
        (oversized, oversized_router, oversized_shell),
    ):
        assert shell.calls == []
        assert len(router.recorded_messages) == 2
        assert result.final_text == "模型恢复总结"


async def test_flag_off_and_worker_context_do_not_accept_plan() -> None:
    disabled, disabled_router, disabled_shell, _, _, _ = await _run_plan(["pytest -q"], enabled=False)
    worker, worker_router, worker_shell, _, _, _ = await _run_plan(
        ["pytest -q"],
        ctx_overrides={"worker_mandate": WorkerMandate(origin="system", shell_policy="confirm")},
    )
    for result, router, shell in (
        (disabled, disabled_router, disabled_shell),
        (worker, worker_router, worker_shell),
    ):
        assert shell.calls == []
        assert len(router.recorded_messages) == 2
        assert result.final_text == "模型恢复总结"


def test_plan_record_marks_unexecuted_steps_and_completion_is_bounded() -> None:
    plan, error = parse_harness_plan(
        {"steps": [{"command": "python3 -m py_compile a.py"}, {"command": "pytest -q"}]}
    )
    assert error == "" and plan is not None
    record = format_plan_record(plan, [], plan_call_id="plan_1", reason="测试取消")
    assert "plan_1_step_1" in record and "SKIPPED" in record
    summary = format_plan_completion(plan, [])
    assert "0/2 个步骤成功" in summary
    assert "python3 -m py_compile a.py" in summary
    assert "未请求模型逐步确认或总结" in summary


def test_plan_completion_preserves_bounded_output_beyond_trace_preview() -> None:
    plan, error = parse_harness_plan({"steps": [{"command": "pytest -q"}]})
    assert error == "" and plan is not None
    trace = ToolTraceStep(
        step=2,
        tool_name="shell_exec",
        arguments={"command": "pytest -q"},
        risk_level="confirm",
        status="ok",
        output_preview="short preview",
    )
    summary = format_plan_completion(
        plan,
        [trace],
        outputs=["x" * 400 + "\n1 passed in 0.10s"],
    )
    assert "1/1 个步骤成功" in summary
    assert "1 passed in 0.10s" in summary


def _write_python(root: Path, relative: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("VALUE = 1\n", encoding="utf-8")


def test_parse_file_template_and_render_safe_pytest_arguments(tmp_path: Path) -> None:
    _write_python(tmp_path, "tests/test_a.py")
    _write_python(tmp_path, "tests/test space.py")
    plan, error = parse_harness_plan(
        {
            "cwd": str(tmp_path),
            "steps": [
                {"command": "git diff --name-only -- '*.py'"},
                {
                    "command": "python3 -m pytest -q -- {files}",
                    "files_from": {"step": 1, "max_files": 20},
                },
            ],
        }
    )
    assert error == "" and plan is not None
    arguments, render_error = render_harness_step(
        plan.steps[1],
        [{"stdout_lines": ["tests/test_a.py", "tests/test space.py", "tests/test_a.py"], "stdout_truncated": False}],
        str(tmp_path),
    )
    assert render_error == ""
    assert arguments["command"] == "python3 -m pytest -q -- ./tests/test_a.py './tests/test space.py'"


def test_render_file_template_supports_nodeid(tmp_path: Path) -> None:
    _write_python(tmp_path, "tests/test_a.py")
    plan, error = parse_harness_plan(
        {
            "cwd": str(tmp_path),
            "steps": [
                {"command": "find . -name 'test_*.py'"},
                {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
            ],
        }
    )
    assert error == "" and plan is not None
    arguments, render_error = render_harness_step(
        plan.steps[1],
        [{"stdout_lines": ["./tests/test_a.py::test_ok"], "stdout_truncated": False}],
        str(tmp_path),
    )
    assert render_error == ""
    assert arguments["command"] == "pytest -q -- ./tests/test_a.py::test_ok"


@pytest.mark.parametrize(
    "line",
    [
        "/tmp/outside.py",
        "../outside.py",
        "tests/../outside.py",
        "tests/missing.py",
        "tests/not_python.txt",
        "--evil.py",
        "@args.txt",
        ".git/test_a.py",
        "tests\\test_a.py",
        '"tests/test_a.py"',
        "tests/test_a.py::bad node",
    ],
)
def test_render_file_template_rejects_unsafe_or_invalid_lines(tmp_path: Path, line: str) -> None:
    _write_python(tmp_path, "tests/test_a.py")
    plan, error = parse_harness_plan(
        {
            "cwd": str(tmp_path),
            "steps": [
                {"command": "find . -name 'test_*.py'"},
                {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
            ],
        }
    )
    assert error == "" and plan is not None
    _, render_error = render_harness_step(
        plan.steps[1],
        [{"stdout_lines": [line], "stdout_truncated": False}],
        str(tmp_path),
    )
    assert render_error


def test_render_file_template_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("VALUE = 1\n", encoding="utf-8")
    (root / "link.py").symlink_to(outside)
    plan, error = parse_harness_plan(
        {
            "cwd": str(root),
            "steps": [
                {"command": "find . -name 'test_*.py'"},
                {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
            ],
        }
    )
    assert error == "" and plan is not None
    _, render_error = render_harness_step(
        plan.steps[1],
        [{"stdout_lines": ["link.py"], "stdout_truncated": False}],
        str(root),
    )
    assert render_error


@pytest.mark.parametrize(
    "source",
    [
        {},
        {"stdout_lines": [], "stdout_truncated": False},
        {"stdout_lines": ["tests/test_a.py"], "stdout_truncated": True},
        {"stdout_lines": ["tests/test_a.py"]},
    ],
)
def test_render_file_template_fails_closed_on_bad_source_metadata(tmp_path: Path, source: Dict[str, Any]) -> None:
    _write_python(tmp_path, "tests/test_a.py")
    plan, error = parse_harness_plan(
        {
            "cwd": str(tmp_path),
            "steps": [
                {"command": "find . -name 'test_*.py'"},
                {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
            ],
        }
    )
    assert error == "" and plan is not None
    _, render_error = render_harness_step(plan.steps[1], [source], str(tmp_path))
    assert render_error


def test_render_file_template_enforces_limit_and_command_length(tmp_path: Path) -> None:
    _write_python(tmp_path, "tests/test_a.py")
    _write_python(tmp_path, "tests/test_b.py")
    plan, error = parse_harness_plan(
        {
            "cwd": str(tmp_path),
            "steps": [
                {"command": "find . -name 'test_*.py'"},
                {"command": "pytest -q -- {files}", "files_from": {"step": 1, "max_files": 1}},
            ],
        }
    )
    assert error == "" and plan is not None
    _, render_error = render_harness_step(
        plan.steps[1],
        [{"stdout_lines": ["tests/test_a.py", "tests/test_b.py"], "stdout_truncated": False}],
        str(tmp_path),
    )
    assert "max_files" in render_error


def test_render_file_template_rejects_rendered_command_over_512_chars(tmp_path: Path) -> None:
    names = [f"tests/{'a' * 180}_{index}.py" for index in range(3)]
    for name in names:
        _write_python(tmp_path, name)
    plan, error = parse_harness_plan(
        {
            "cwd": str(tmp_path),
            "steps": [
                {"command": "find . -name 'test_*.py'"},
                {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
            ],
        }
    )
    assert error == "" and plan is not None
    _, render_error = render_harness_step(
        plan.steps[1],
        [{"stdout_lines": names, "stdout_truncated": False}],
        str(tmp_path),
    )
    assert "512" in render_error


@pytest.mark.parametrize(
    "arguments",
    [
        {"steps": [{"command": "pytest -q -- {files}", "files_from": {"step": 1}}]},
        {"cwd": "relative", "steps": [{"command": "find . -name 'test_*.py'"}, {"command": "pytest -q -- {files}", "files_from": {"step": 1}}]},
        {"cwd": "/tmp", "steps": [{"command": "echo files"}, {"command": "pytest -q -- {files}", "files_from": {"step": 1}}]},
        {"cwd": "/tmp", "steps": [{"command": "find . -name 'test_*.py'"}, {"command": "rm {files}", "files_from": {"step": 1}}]},
        {"cwd": "/tmp", "steps": [{"command": "find . -name 'test_*.py'"}, {"command": "pytest -q -- {files}", "files_from": {"step": True}}]},
        {"cwd": "/tmp", "steps": [{"command": "find . -name 'test_*.py'"}, {"command": "pytest -q -- {files}", "files_from": {"step": 2}}]},
    ],
)
def test_parse_file_template_rejects_invalid_contracts(arguments: Dict[str, Any]) -> None:
    plan, error = parse_harness_plan(arguments)
    assert plan is None
    assert error


async def test_dynamic_file_template_runs_before_approval_with_rendered_command(tmp_path: Path) -> None:
    _write_python(tmp_path, "tests/test_a.py")
    _write_python(tmp_path, "tests/test_b.py")
    approval_details: List[Dict[str, Any]] = []

    async def approve(tool_name: str, risk_level: RiskLevel, summary: str, details: Dict[str, Any], timeout: int):
        approval_details.append(dict(details))
        return True, False

    plan_arguments = {
        "cwd": str(tmp_path),
        "steps": [
            {"command": "find . -name 'test_*.py'"},
            {"command": "python3 -m pytest -q -- {files}", "files_from": {"step": 1}},
        ],
    }
    result, router, shell, _, _, _ = await _run_plan(
        ["find . -name 'test_*.py'", "python3 -m pytest -q -- {files}"],
        cwd=str(tmp_path),
        stdouts=["./tests/test_a.py\n./tests/test_b.py"],
        plan_arguments=plan_arguments,
        ctx_overrides={"permission_mode": "confirm", "on_approval": approve},
    )
    assert len(router.recorded_messages) == 1
    assert len(approval_details) == 2
    assert shell.calls[0]["_harness_capture_stdout"] is True
    assert shell.calls[1]["command"] == "python3 -m pytest -q -- ./tests/test_a.py ./tests/test_b.py"
    assert approval_details[1]["command"] == shell.calls[1]["command"]
    assert "{files}" not in approval_details[1]["command"]
    assert "2/2 个步骤成功" in result.final_text
    assert "./tests/test_b.py" in result.final_text


async def test_dynamic_template_render_failure_skips_target_and_returns_to_model(tmp_path: Path) -> None:
    plan_arguments = {
        "cwd": str(tmp_path),
        "steps": [
            {"command": "find . -name 'test_*.py'"},
            {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
        ],
    }
    result, router, shell, _, _, _ = await _run_plan(
        ["find . -name 'test_*.py'", "pytest -q -- {files}"],
        cwd=str(tmp_path),
        stdouts=[""],
        plan_arguments=plan_arguments,
    )
    assert len(shell.calls) == 1
    assert len(router.recorded_messages) == 2
    assert result.final_text == "模型恢复总结"
    record = next(message["content"] for message in router.recorded_messages[-1] if "[Harness Plan 执行记录]" in message.get("content", ""))
    assert "渲染失败" in record and "SKIPPED" in record


async def test_steer_during_target_approval_prevents_execution(tmp_path: Path) -> None:
    _write_python(tmp_path, "tests/test_a.py")
    approvals = 0

    async def approve(tool_name: str, risk_level: RiskLevel, summary: str, details: Dict[str, Any], timeout: int):
        nonlocal approvals
        approvals += 1
        return True, False

    plan_arguments = {
        "cwd": str(tmp_path),
        "steps": [
            {"command": "find . -name 'test_*.py'"},
            {"command": "pytest -q -- {files}", "files_from": {"step": 1}},
        ],
    }
    result, router, shell, _, _, _ = await _run_plan(
        ["find . -name 'test_*.py'", "pytest -q -- {files}"],
        cwd=str(tmp_path),
        stdouts=["./tests/test_a.py"],
        plan_arguments=plan_arguments,
        ctx_overrides={
            "permission_mode": "confirm",
            "on_approval": approve,
            "pop_steer_messages": lambda: ["暂停测试"] if approvals >= 2 else [],
        },
    )
    assert approvals == 2
    assert len(shell.calls) == 1
    assert len(router.recorded_messages) == 2
    assert result.final_text == "模型恢复总结"
    record = next(message["content"] for message in router.recorded_messages[-1] if "[Harness Plan 执行记录]" in message.get("content", ""))
    assert "blocked" in record
    assert any("暂停测试" in message.get("content", "") for message in router.recorded_messages[-1])


def test_tool_result_data_defaults_are_isolated() -> None:
    first = ToolResult(ok=True, output="one")
    second = ToolResult(ok=True, output="two")
    first.data["items"] = []
    assert second.data == {}


def test_harness_plan_schema_is_visible_with_wiki_tools_only() -> None:
    config = _config()
    registry = ToolRegistry([_WikiSearchStub(), _WikiReadStub()])
    schema, _ = build_turn_tools_schema(
        registry,
        config,
        config.profiles["mock_local"],
        use_tools=True,
        harness_plan_mode="full",
    )
    assert HARNESS_PLAN_TOOL_SCHEMA in schema
    assert not any((tool.get("function") or {}).get("name") == "shell_exec" for tool in schema)


async def test_wiki_search_to_read_plan_uses_typed_pointer_and_one_model_call() -> None:
    config = _config()
    search = _WikiSearchStub()
    read = _WikiReadStub()
    registry = ToolRegistry([search, read])
    schema, _ = build_turn_tools_schema(
        registry,
        config,
        config.profiles["mock_local"],
        use_tools=True,
        harness_plan_mode="full",
    )
    plan_arguments = {
        "steps": [
            {"tool": "wiki_search", "arguments": {"query": "发票", "limit": 5}},
            {
                "tool": "wiki_read",
                "arguments": {"path": "{{ /steps/1/data/items/0/path }}"},
            },
        ]
    }
    router = _ScriptedRouter(
        config,
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="wiki_plan",
                        name=HARNESS_PLAN_TOOL_NAME,
                        arguments_json=json.dumps(plan_arguments),
                    )
                ],
                usage=LLMUsage(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
            )
        ],
    )
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "搜索并读取发票页面"}],
        registry=registry,
        ctx=ToolExecutionContext(turn_id="wiki", session_id="wiki", config=config, permission_mode="full"),
        tools_schema=schema,
        max_steps=4,
    )
    assert len(router.recorded_messages) == 1
    assert search.calls == [{"query": "发票", "limit": 5}]
    assert read.calls == [{"path": "topics/invoice.md"}]
    assert result.called_tools == ["harness_plan", "wiki_search", "wiki_read"]
    assert "2/2 个步骤成功" in result.final_text
    assert "wiki_read" in result.final_text and "topics/invoice.md" in result.final_text
    assert sum(usage.total_tokens for usage in result.usages) == 1100


def test_json_pointer_supports_escaped_keys_and_rejects_incompatible_lists(tmp_path: Path) -> None:
    plan, error = parse_harness_plan(
        {
            "steps": [
                {"tool": "wiki_search", "arguments": {"query": "发票"}},
                {"tool": "wiki_read", "arguments": {"path": "{{ /steps/1/data/a~1b/~0key }}"}},
            ]
        }
    )
    assert error == "" and plan is not None
    arguments, render_error = render_harness_step(
        plan.steps[1],
        [{"a/b": {"~key": "topics/invoice.md"}}],
        "",
    )
    assert render_error == ""
    assert arguments["path"] == "topics/invoice.md"

    list_plan, list_error = parse_harness_plan(
        {
            "steps": [
                {"tool": "wiki_search", "arguments": {"query": "发票"}},
                {"tool": "wiki_read", "arguments": {"path": "{{ /steps/1/data/items }}"}},
            ]
        }
    )
    assert list_error == "" and list_plan is not None
    arguments, render_error = render_harness_step(
        list_plan.steps[1],
        [{"items": ["topics/a.md", "topics/b.md"]}],
        "",
    )
    assert render_error
    assert arguments["path"] == ["topics/a.md", "topics/b.md"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"steps": [{"tool": "wiki_search", "arguments": {"query": "x", "_harness_capture_stdout": True}}]},
        {"steps": [{"tool": "wiki_search", "arguments": {"query": "x", "extra": "y"}}]},
        {"steps": [{"tool": "wiki_read", "arguments": {"path": "x", "limit": 1}}]},
        {"steps": [{"tool": "wiki_search", "arguments": {"query": ""}}]},
        {"steps": [{"tool": "wiki_search", "arguments": {"query": "x", "limit": 0}}]},
        {"steps": [{"tool": "web_image_search", "arguments": {"query": "x"}}]},
        {"steps": [{"tool": "wiki_read", "arguments": {"path": "prefix{{ /steps/1/data/items/0/path }}"}}]},
        {"steps": [{"tool": "wiki_search", "arguments": {"query": "x"}}, {"tool": "wiki_read", "arguments": {"path": "{{ /steps/2/data/path }}"}}]},
        {"steps": [{"tool": "wiki_search", "arguments": {"query": "x"}}, {"tool": "wiki_read", "arguments": {"path": "{{ /steps/0/data/path }}"}}]},
        {"steps": [{"tool": "shell_exec", "arguments": {"command": "pytest {{ /steps/1/data/path }}"}}]},
    ],
)
def test_parse_generic_plan_rejects_unknown_tools_and_unsafe_arguments(arguments: Dict[str, Any]) -> None:
    plan, error = parse_harness_plan(arguments)
    assert plan is None
    assert error


@pytest.mark.parametrize(
    "source",
    [
        {},
        {"items": []},
        {"items": [{}]},
        {"path": ""},
        {"path": {"nested": "value"}},
        {"path": "x" * 4097},
        {"path": ["a"] * 21},
    ],
)
def test_json_pointer_fails_closed_on_missing_or_unsafe_values(source: Dict[str, Any]) -> None:
    plan, error = parse_harness_plan(
        {
            "steps": [
                {"tool": "wiki_search", "arguments": {"query": "发票"}},
                {"tool": "wiki_read", "arguments": {"path": "{{ /steps/1/data/items/0/path }}"}},
            ]
        }
    )
    assert error == "" and plan is not None
    _, render_error = render_harness_step(plan.steps[1], [source], "")
    assert render_error


def test_json_pointer_rejects_leading_zero_and_excessive_depth() -> None:
    plan, error = parse_harness_plan(
        {
            "steps": [
                {"tool": "wiki_search", "arguments": {"query": "发票"}},
                {"tool": "wiki_read", "arguments": {"path": "{{ /steps/1/data/items/00/path }}"}},
            ]
        }
    )
    assert error == "" and plan is not None
    _, render_error = render_harness_step(plan.steps[1], [{"items": [{"path": "x"}]}], "")
    assert render_error

    deep_plan, deep_error = parse_harness_plan(
        {
            "steps": [
                {"tool": "wiki_search", "arguments": {"query": "发票"}},
                {"tool": "wiki_read", "arguments": {"path": "{{ /steps/1/data/a/b/c/d/e/f/g/h/i }}"}},
            ]
        }
    )
    assert deep_error == "" and deep_plan is not None
    _, render_error = render_harness_step(deep_plan.steps[1], [{"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": "x"}}}}}}}}}], "")
    assert render_error


async def test_wiki_plan_failure_returns_to_model_with_typed_record() -> None:
    config = _config()
    search = _WikiSearchStub()
    read = _WikiReadStub(fail=True)
    registry = ToolRegistry([search, read])
    schema, _ = build_turn_tools_schema(registry, config, config.profiles["mock_local"], use_tools=True, harness_plan_mode="full")
    plan_arguments = {
        "steps": [
            {"tool": "wiki_search", "arguments": {"query": "发票"}},
            {"tool": "wiki_read", "arguments": {"path": "{{ /steps/1/data/items/0/path }}"}},
        ]
    }
    router = _ScriptedRouter(
        config,
        [
            LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="wiki_fail", name=HARNESS_PLAN_TOOL_NAME, arguments_json=json.dumps(plan_arguments))],
                usage=LLMUsage(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
            )
        ],
    )
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "搜索并读取"}],
        registry=registry,
        ctx=ToolExecutionContext(turn_id="wiki_fail", session_id="wiki_fail", config=config, permission_mode="full"),
        tools_schema=schema,
        max_steps=4,
    )
    assert len(router.recorded_messages) == 2
    assert read.calls == [{"path": "topics/invoice.md"}]
    assert result.final_text == "模型恢复总结"
    record = next(message["content"] for message in router.recorded_messages[-1] if "[Harness Plan 执行记录]" in message.get("content", ""))
    assert "wiki_read" in record and "error" in record
    assert "topics/invoice.md" in record


def test_compact_plan_schema_stays_below_token_budget() -> None:
    assert estimate_tokens(json.dumps(HARNESS_PLAN_COMPACT_TOOL_SCHEMA, ensure_ascii=False)) < 300
    assert "步骤从1开始" in HARNESS_PLAN_COMPACT_TOOL_SCHEMA["function"]["description"]
    assert "/steps/1/data/items/0/path" in HARNESS_PLAN_COMPACT_TOOL_SCHEMA["function"]["description"]


@pytest.mark.parametrize(
    ("text", "tools", "expected"),
    [
        ("编译 calc.py 然后运行 pytest", ["shell_exec"], "compact"),
        ("搜索 Wiki 并读取最匹配页面", ["wiki_search", "wiki_read"], "compact"),
        ("搜索网页并抓取正文", ["web_search", "web_fetch"], "compact"),
        ("列出 Python 测试文件并运行 pytest", ["shell_exec"], "full"),
        ("列出变更文件并运行测试", ["shell_exec"], "full"),
        ("修复代码并运行测试", ["shell_exec"], "off"),
        ("搜索页面；如果没有结果，不要读取", ["wiki_search", "wiki_read"], "off"),
        ("你好", ["shell_exec", "wiki_search", "wiki_read"], "off"),
        ("编译并测试", ["wiki_search", "wiki_read"], "off"),
    ],
)
def test_select_harness_plan_mode_requires_matching_intent_and_tools(text: str, tools: List[str], expected: str) -> None:
    assert select_harness_plan_mode(text, tools, permission_mode="full", native_web=False) == expected
    if expected != "off":
        assert select_harness_plan_mode(text, tools, permission_mode="plan", native_web=False) == "off"
        assert select_harness_plan_mode(text, tools, permission_mode="full", native_web=True) == "off"


def test_build_schema_defaults_off_without_user_text() -> None:
    config = _config()
    registry = ToolRegistry([_ShellStub([0])])
    implicit, _ = build_turn_tools_schema(
        registry, config, config.profiles["mock_local"], use_tools=True
    )
    assert HARNESS_PLAN_TOOL_SCHEMA not in implicit
    assert HARNESS_PLAN_COMPACT_TOOL_SCHEMA not in implicit

    explicit, _ = build_turn_tools_schema(
        registry,
        config,
        config.profiles["mock_local"],
        use_tools=True,
        harness_plan_mode="full",
    )
    assert HARNESS_PLAN_TOOL_SCHEMA in explicit


def test_build_schema_auto_compact_off_and_explicit_full() -> None:
    config = _config()
    shell = _ShellStub([0])
    registry = ToolRegistry([shell])
    profile = config.profiles["mock_local"]

    compact, _ = build_turn_tools_schema(
        registry,
        config,
        profile,
        use_tools=True,
        user_text="编译 calc.py 然后运行 pytest",
        permission_mode="full",
    )
    assert HARNESS_PLAN_COMPACT_TOOL_SCHEMA in compact
    assert HARNESS_PLAN_TOOL_SCHEMA not in compact

    hidden, _ = build_turn_tools_schema(
        registry,
        config,
        profile,
        use_tools=True,
        user_text="你好",
        permission_mode="full",
    )
    assert HARNESS_PLAN_COMPACT_TOOL_SCHEMA not in hidden
    assert HARNESS_PLAN_TOOL_SCHEMA not in hidden

    full, _ = build_turn_tools_schema(
        registry,
        config,
        profile,
        use_tools=True,
        user_text="你好",
        harness_plan_mode="full",
        permission_mode="full",
    )
    assert HARNESS_PLAN_TOOL_SCHEMA in full


async def test_hidden_plan_is_rejected_without_worker_escalation() -> None:
    config = _config()
    shell = _ShellStub([0])
    router = _ScriptedRouter(
        config,
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="direct_1",
                        name="shell_exec",
                        arguments_json=json.dumps({"command": "python3 -m py_compile a.py"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=100, completion_tokens=10, total_tokens=110),
            ),
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="hidden_plan",
                        name=HARNESS_PLAN_TOOL_NAME,
                        arguments_json=json.dumps({"steps": [{"command": "pytest -q"}]}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=100, completion_tokens=10, total_tokens=110),
            ),
        ],
    )
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "compile then test"}],
        registry=ToolRegistry([shell]),
        ctx=ToolExecutionContext(turn_id="hidden", session_id="hidden", config=config, permission_mode="full"),
        tools_schema=ToolRegistry([shell]).to_openai_tools(),
        max_steps=4,
        escalate_after_steps=1,
    )
    assert result.stopped_reason == "completed"
    assert len(router.recorded_messages) == 3
    assert len(shell.calls) == 1
    rejected = [step for step in result.trace_steps if step.tool_name == HARNESS_PLAN_TOOL_NAME]
    assert len(rejected) == 1 and rejected[0].status == "error"
    assert "未在本轮 schema 中暴露" in rejected[0].output_preview


class _WebProvider:
    def __init__(self, *, empty: bool = False) -> None:
        self.empty = empty
        self.fetch_calls: List[str] = []

    async def search(self, query: str, *, max_results: int = 5):
        if self.empty:
            return []
        return [SearchHit(title="HarnessMM", url="https://8.8.8.8/paper", summary="Paper")]

    async def fetch(self, url: str):
        self.fetch_calls.append(url)
        return FetchPageResult(url=url, title="HarnessMM", content="Paper body")


async def _run_web_plan(*, empty: bool = False):
    config = _config()
    config.tools.web_search = WebSearchToolConfig(max_results=5, max_fetch_chars=2000)
    provider = _WebProvider(empty=empty)
    registry = ToolRegistry([
        WebSearchTool(config.tools.web_search, provider=provider),
        WebFetchTool(config.tools.web_search, provider=provider),
    ])
    schema, _ = build_turn_tools_schema(registry, config, config.profiles["mock_local"], use_tools=True, harness_plan_mode="full")
    plan_arguments = {
        "steps": [
            {"tool": "web_search", "arguments": {"query": "HarnessMM", "max_results": 5}},
            {"tool": "web_fetch", "arguments": {"url": "{{ /steps/1/data/items/0/url }}"}},
        ]
    }
    router = _ScriptedRouter(
        config,
        [
            LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="web_plan", name=HARNESS_PLAN_TOOL_NAME, arguments_json=json.dumps(plan_arguments))],
                usage=LLMUsage(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
            )
        ],
    )
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "搜索并读取 HarnessMM 论文"}],
        registry=registry,
        ctx=ToolExecutionContext(turn_id="web_plan", session_id="web_plan", config=config, permission_mode="full"),
        tools_schema=schema,
        max_steps=4,
    )
    return result, router, provider


async def test_web_fetch_redacts_sensitive_hostname_in_url_validation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config()
    config._secrets.append("sensitive.example")
    provider = _WebProvider()

    def reject_url(url: str) -> str:
        raise ValueError("无法解析域名: sensitive.example")

    monkeypatch.setattr("brain.browser_security.validate_browser_url", reject_url)
    tool = WebFetchTool(config.tools.web_search, provider=provider)
    result = await tool.execute(
        {"url": "https://sensitive.example/private"},
        ToolExecutionContext(turn_id="fetch", session_id="fetch", config=config),
    )

    assert result.ok is False
    assert result.status == "blocked"
    assert "sensitive.example" not in result.output
    assert "***REDACTED***" in result.output
    assert provider.fetch_calls == []


async def test_web_search_to_fetch_plan_uses_structured_url_and_one_model_call() -> None:
    result, router, provider = await _run_web_plan()
    assert len(router.recorded_messages) == 1
    assert provider.fetch_calls == ["https://8.8.8.8/paper"]
    assert result.called_tools == ["harness_plan", "web_search", "web_fetch"]
    assert "2/2 个步骤成功" in result.final_text
    assert "https://8.8.8.8/paper" in result.final_text
    assert "Paper body" in result.final_text


async def test_web_plan_empty_search_fails_closed_before_fetch() -> None:
    result, router, provider = await _run_web_plan(empty=True)
    assert len(router.recorded_messages) == 2
    assert provider.fetch_calls == []
    assert result.final_text == "模型恢复总结"
    record = next(message["content"] for message in router.recorded_messages[-1] if "[Harness Plan 执行记录]" in message.get("content", ""))
    assert "SKIPPED" in record and "web_fetch" in record


def test_native_web_mode_hides_client_web_tools_and_harness_plan() -> None:
    config = _config()
    config.deepseek.native_web_tools = True
    profile = ProfileConfig(
        name="ds",
        label="DeepSeek",
        provider="openai_compatible",
        provider_id="deepseek",
        model="deepseek-flash",
        base_url="https://api.deepseek.com/v1",
        api_key="k",
    )
    registry = ToolRegistry([_WikiSearchStub(), _WikiReadStub()])
    schema, native = build_turn_tools_schema(registry, config, profile, use_tools=True)
    assert native is True
    assert HARNESS_PLAN_TOOL_SCHEMA not in schema
    assert {"type": "deepseek_web_search"} in schema
    assert {"type": "deepseek_read_url"} in schema
