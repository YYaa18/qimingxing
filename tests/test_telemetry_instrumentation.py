from __future__ import annotations

import asyncio
import json
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.git_engine import GitEngine
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.telemetry.distiller import PitfallDistiller
from brain.telemetry.models import TraceSpan
from brain.tickets import TicketMandate, TicketStore
from brain.tools.base import (
    Tool,
    ToolExecutionContext,
    ToolResult,
    current_tool_trace,
    tool_trace_context,
)
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.worker_verifier import verify_semantic
from brain.workers.dry_run import run_worker_dry_run
from brain.workers.spec import WorkerIdentitySpec, WorkerSpec, WorkerToolsSpec


class RecordingEmitter:
    def __init__(self) -> None:
        self.spans: List[Dict[str, Any]] = []

    def start_span(self, **kwargs: Any) -> "RecordingHandle":
        return RecordingHandle(self, kwargs)

    def by_component(self, component: str) -> List[Dict[str, Any]]:
        return [span for span in self.spans if span["component"] == component]

    def pitfalls(self) -> set[str]:
        return {str(getattr(span["pitfall_code"], "value", span["pitfall_code"])) for span in self.spans if span.get("pitfall_code")}


class RecordingHandle:
    def __init__(self, emitter: RecordingEmitter, span: Dict[str, Any]) -> None:
        self.emitter = emitter
        self.span = {**span, "span_id": f"spn_{secrets.token_hex(6)}"}
        self.span_id = self.span["span_id"]
        self.finished = False

    def finish(
        self, *, outcome: str = "ok", pitfall_code: Optional[str] = None,
        summary: str = "", output_preview: str = "", duration_ms: Optional[int] = None,
        usage: Any = None, artifact_ref: str = "",
    ) -> None:
        if self.finished:
            return
        self.finished = True
        values = usage if isinstance(usage, dict) else vars(usage) if usage else {}
        self.span.update({
            "outcome": outcome, "pitfall_code": pitfall_code,
            "summary": summary, "output_preview": output_preview,
            "duration_ms": duration_ms or 0, "artifact_ref": artifact_ref,
            "prompt_tokens": int(values.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(values.get("completion_tokens", 0) or 0),
        })
        self.emitter.spans.append(self.span)


class ScriptRouter(LLMRouter):
    def __init__(self, config: AppConfig, responses: List[LLMCompletionResult]) -> None:
        super().__init__(config)
        self.responses = list(responses)
        self.calls = 0

    async def complete_with_tools(self, messages: Any, tools: Any, **kwargs: Any) -> LLMCompletionResult:
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return self.responses[index]


class EchoTool(Tool):
    name = "echo"
    description = "echo"
    parameters_schema = {"type": "object", "properties": {"tag": {"type": "string"}}}
    default_risk = "safe"
    concurrency_safe = True

    def __init__(self, *, fail: bool = False, risk: str = "safe", delay: float = 0.0) -> None:
        self.fail = fail
        self.risk = risk
        self.delay = delay
        self.calls = 0

    def classify_risk(self, arguments: Dict[str, Any]) -> str:
        return self.risk  # type: ignore[return-value]

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            return ToolResult(ok=False, output="sk-secret-failure", summary="failed", status="error")
        return ToolResult(ok=True, output=f"echo:{arguments.get('tag', '')}", summary="echo ok")


def config(tmp_path: Path) -> AppConfig:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.profiles["mock"] = ProfileConfig(name="mock", label="Mock", provider="mock", model="mock")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    return cfg


def response(*calls: ToolCallRequest, text: str = "") -> LLMCompletionResult:
    return LLMCompletionResult(
        content=text, tool_calls=list(calls),
        usage=LLMUsage(prompt_tokens=11, completion_tokens=7, total_tokens=18, estimated_cost_cny=0.01),
    )


def context(cfg: AppConfig, emitter: Any, **kwargs: Any) -> ToolExecutionContext:
    return ToolExecutionContext(
        turn_id="task-1", session_id="session-1", config=cfg,
        trace_emitter=emitter, trace_id="trc_test", origin_turn_id="turn-origin",
        ticket_id="ticket-1", branch="main", run_mode="prod", **kwargs,
    )


def test_ticket_event_legacy_defaults_and_branch_inheritance(tmp_path: Path) -> None:
    store = TicketStore(tmp_path)
    rec = store.create_ticket(
        title="legacy", mandate=TicketMandate(goal="g"), trace_id="trc_1", origin_turn_id="turn_1",
    )
    legacy = store.load_events(rec.ticket_id)[0]
    assert legacy.trace_id == "trc_1"
    assert legacy.origin_turn_id == "turn_1"
    assert legacy.metrics == {}
    first = store.append_event(rec.ticket_id, "status_change", {"n": 1})
    assert first.branch == "main"
    store.fork_from(rec.ticket_id, first.event_id, branch="rework-1")
    assert store.get_ticket(rec.ticket_id).current_event_branch == "rework-1"
    inherited = store.append_event(rec.ticket_id, "tool_result", {"status": "ok"})
    explicit = store.append_event(rec.ticket_id, "tool_result", {}, branch="other")
    assert inherited.branch == "rework-1"
    assert explicit.branch == "other"
    assert inherited.trace_id == "trc_1"


@pytest.mark.asyncio
async def test_executor_context_redaction_and_parallel_parent(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    emitter = RecordingEmitter()
    tool = EchoTool(delay=0.01)
    registry = ToolRegistry()
    registry.register(tool)
    calls = [
        ToolCallRequest("a", "echo", '{"tag":"one"}'),
        ToolCallRequest("b", "echo", '{"tag":"two"}'),
    ]
    router = ScriptRouter(cfg, [response(*calls), response(text="done")])
    ctx = context(cfg, emitter)
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "secret sk-input-value"}], registry=registry, ctx=ctx,
    )
    assert result.final_text == "done"
    models = emitter.by_component("model_turn")
    assert len(models) == 2
    assert models[0]["parent_span_id"] == models[1]["parent_span_id"] == ""
    model_id = models[0]["span_id"]
    tools = emitter.by_component("tool:echo")
    assert len(tools) == 2
    assert all(span["parent_span_id"] == model_id for span in tools)
    assert all(span["trace_id"] == "trc_test" and span["origin_turn_id"] == "turn-origin" for span in tools)
    assert emitter.by_component("tool_batch")[0]["parent_span_id"] == model_id
    assert models[0]["prompt_tokens"] == 11
    assert "sk-input-value" not in models[0]["input_preview"]
    assert len(models[0]["summary"]) <= 160
    assert len(models[0]["input_preview"]) <= 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setup, expected",
    [
        ("unregistered", "TOOL_SCHEMA_ERROR"),
        ("invalid_json", "TOOL_SCHEMA_ERROR"),
        ("mandate", "PATH_MANDATE_VIOLATION"),
        ("safety", "SAFETY_BLOCKED"),
        ("approval", "APPROVAL_DENIED"),
        ("loop", "LOOP_REPEAT"),
        ("detour", "DETOUR_WASTE"),
        ("context", "CONTEXT_OVERFLOW"),
    ],
)
async def test_executor_deterministic_pitfalls(tmp_path: Path, setup: str, expected: str) -> None:
    cfg = config(tmp_path)
    emitter = RecordingEmitter()
    tool = EchoTool(fail=setup == "loop", risk="blocked" if setup == "safety" else "confirm" if setup == "approval" else "safe")
    if setup == "loop":
        tool.concurrency_safe = False
    registry = ToolRegistry()
    registry.register(tool)
    call = ToolCallRequest(
        "c1", "missing" if setup == "unregistered" else "echo",
        "{bad" if setup == "invalid_json" else '{"tag":"x"}',
    )
    calls = [call, call] if setup == "loop" else [call]
    router = ScriptRouter(cfg, [response(*calls), response(text="done")])
    kwargs: Dict[str, Any] = {}
    if setup == "mandate":
        kwargs["tool_argument_narrowing"] = {"echo": {"tag": {"allowed_values": ["yes"]}}}
    if setup == "approval":
        async def deny(*args: Any, **kwargs: Any) -> tuple[bool, bool]:
            return False, False
        kwargs["on_approval"] = deny
    ctx = context(cfg, emitter, **kwargs)
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "go"}], registry=registry, ctx=ctx,
        max_steps=1 if setup == "detour" else 4,
        max_context_tokens=1 if setup == "context" else None,
    )
    assert expected in emitter.pitfalls()
    assert result is not None


@pytest.mark.asyncio
async def test_steer_skip_and_context_tool_trace_propagation(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    emitter = RecordingEmitter()
    steers: List[str] = []
    tool = EchoTool()
    tool.concurrency_safe = False
    registry = ToolRegistry()
    registry.register(tool)

    def inject() -> List[str]:
        items = list(steers)
        steers.clear()
        return items

    original = tool.execute
    async def execute(arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        steers.append("change direction")
        assert current_tool_trace()["trace_id"] == "trc_test"
        assert current_tool_trace()["origin_turn_id"] == "turn-origin"
        return await original(arguments, ctx)
    tool.execute = execute  # type: ignore[method-assign]
    calls = [ToolCallRequest("a", "echo", '{"tag":"a"}'), ToolCallRequest("b", "echo", '{"tag":"b"}')]
    router = ScriptRouter(cfg, [response(*calls), response(text="done")])
    ctx = context(cfg, emitter, pop_steer_messages=inject)
    await ToolExecutor(router).run(messages=[{"role": "user", "content": "go"}], registry=registry, ctx=ctx)
    assert "DETOUR_WASTE" in emitter.pitfalls()


@pytest.mark.asyncio
async def test_verifier_reject_and_unverified_are_distinct(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    emitter = RecordingEmitter()
    trace_context = {
        "trace_emitter": emitter, "config": cfg, "trace_id": "trc_v",
        "ticket_id": "t1", "turn_id": "task", "origin_turn_id": "origin",
        "branch": "main", "run_mode": "prod",
    }
    rejecting = ScriptRouter(cfg, [response(text='{"passed": false, "issues": ["missing artifact"]}')])
    verdict = await verify_semantic(
        goal_prompt="g", acceptance_criteria=["a"], summary="s", artifact_paths=[],
        router=rejecting, profile_name=None, trace_context=trace_context,
    )
    assert not verdict.passed
    assert "VERIFIER_REJECT" in emitter.pitfalls()

    class BrokenRouter:
        async def complete_with_tools(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("critic offline")
    degraded = await verify_semantic(
        goal_prompt="g", acceptance_criteria=["a"], summary="s", artifact_paths=[],
        router=BrokenRouter(), profile_name=None, trace_context=trace_context,
    )
    assert not degraded.passed and degraded.error and degraded.status == "unverified"
    semantic = emitter.by_component("verifier:semantic")[-1]
    assert semantic["outcome"] == "error"
    assert "未验证" in semantic["summary"]


@pytest.mark.asyncio
async def test_dry_run_uses_independent_trace_and_mode(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    emitter = RecordingEmitter()
    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="trace_dry", name="Trace Dry"),
        tools=WorkerToolsSpec(allowed_packs=[]),
    )
    router = ScriptRouter(cfg, [response(text="试跑完成")])
    report = await run_worker_dry_run(
        spec=spec, test_prompt="hello", llm_router=router,
        full_registry=ToolRegistry(), config=cfg, trace_emitter=emitter,
    )
    assert report.ok
    root = emitter.by_component("worker:dry_run")[0]
    assert root["run_mode"] == "dry_run"
    assert root["trace_id"].startswith("trc_dryrun_")
    model = emitter.by_component("model_turn")[0]
    assert model["trace_id"] == root["trace_id"]
    assert model["parent_span_id"] == root["span_id"]


@pytest.mark.asyncio
async def test_git_concurrent_explicit_trace_context_does_not_cross(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    emitter = RecordingEmitter()
    repo = tmp_path / "repo"
    engine = GitEngine()
    await engine.ensure_workspace_repo(repo)
    (repo / "a.txt").write_text("a", encoding="utf-8")
    (repo / "b.txt").write_text("b", encoding="utf-8")
    await engine.checkpoint_commit(repo, "seed")

    def trace_context(trace_id: str, ticket_id: str) -> Dict[str, Any]:
        return {
            "trace_emitter": emitter, "config": cfg, "trace_id": trace_id,
            "ticket_id": ticket_id, "turn_id": ticket_id, "origin_turn_id": "origin",
            "branch": "main", "run_mode": "prod",
        }

    wt_a = await engine.create_worktree(repo, "ticket_a")
    wt_b = await engine.create_worktree(repo, "ticket_b")
    await asyncio.gather(
        engine.checkpoint_commit(wt_a.worktree_path, "empty A", trace_context=trace_context("trc_a", "ticket_a")),
        engine.checkpoint_commit(wt_b.worktree_path, "empty B", trace_context=trace_context("trc_b", "ticket_b")),
    )
    checkpoints = emitter.by_component("git_engine:checkpoint")
    assert {span["trace_id"] for span in checkpoints} == {"trc_a", "trc_b"}
    assert {span["ticket_id"] for span in checkpoints} == {"ticket_a", "ticket_b"}
    assert all(span["trace_id"].endswith(span["ticket_id"][-1]) for span in checkpoints)


@pytest.mark.asyncio
async def test_null_emitter_and_trace_failures_do_not_affect_execution(tmp_path: Path) -> None:
    from brain.telemetry.emitter import NullEmitter

    cfg = config(tmp_path)
    registry = ToolRegistry()
    registry.register(EchoTool())
    router = ScriptRouter(cfg, [response(ToolCallRequest("a", "echo", '{"tag":"a"}')), response(text="done")])
    ctx = ToolExecutionContext(
        turn_id="t", session_id="s", config=cfg, trace_emitter=NullEmitter(),
        trace_id="trc_null", origin_turn_id="t",
    )
    result = await ToolExecutor(router).run(messages=[{"role": "user", "content": "go"}], registry=registry, ctx=ctx)
    assert result.final_text == "done"

    class BrokenEmitter:
        def start_span(self, **kwargs: Any) -> Any:
            raise RuntimeError("trace unavailable")
    ctx.trace_emitter = BrokenEmitter()
    result = await ToolExecutor(router).run(messages=[{"role": "user", "content": "go"}], registry=registry, ctx=ctx)
    assert result.final_text == "done"


@pytest.mark.asyncio
async def test_submit_persists_trace_and_worker_verifier_failure_is_not_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = config(tmp_path)
    backend = SQLiteMemoryStore(cfg.memory.sqlite_path)
    await backend.initialize()
    emitter = RecordingEmitter()

    class NoopRouter(ScriptRouter):
        async def complete_with_tools(self, messages: Any, tools: Any, **kwargs: Any) -> LLMCompletionResult:
            return response(text="done")

    runner = BackgroundTaskRunner(
        backend=backend, llm_router=NoopRouter(cfg, []), config=cfg,
        tool_registry=ToolRegistry(), artifact_dir=tmp_path / "artifacts",
    )
    runner.trace_emitter = emitter
    enqueued: List[tuple[str, str]] = []
    class Distiller:
        def enqueue(self, trace_id: str, ticket_id: str) -> None:
            enqueued.append((trace_id, ticket_id))
    runner.trace_distiller = Distiller()
    consumer_calls: List[tuple[str, str, str, str]] = []
    def enqueue_proposal(trace_id: str, task_id: str, worker_slug: str, run_mode: str) -> None:
        assert emitter.by_component("worker")[-1]["outcome"] == "error"
        consumer_calls.append((trace_id, task_id, worker_slug, run_mode))
    runner.proposal_service = SimpleNamespace(enqueue_trace=enqueue_proposal)
    runner.skill_efficacy_service = SimpleNamespace(enqueue_trace=lambda *args: consumer_calls.append(args))
    monkeypatch.setattr("brain.worker_runner.verify_delivery", lambda **kwargs: (False, ["missing required output"]))
    try:
        rec = await runner.submit(
            title="trace", goal_prompt="goal", trace_id="trc_worker",
            origin_turn_id="turn_origin", run_mode="prod", worker_slug="coder",
        )
        task = runner._tasks[rec.task_id]
        await asyncio.wait_for(task, timeout=10)
        latest = await backend.get_background_task(rec.task_id)
        assert latest is not None and latest.status == "failed"
        assert latest.checkpoint["trace_id"] == "trc_worker"
        assert latest.checkpoint["origin_turn_id"] == "turn_origin"
        assert runner.ticket_store.get_ticket(rec.task_id).status == "failed"
        assert "VERIFIER_REJECT" in emitter.pitfalls()
        assert emitter.by_component("worker")[-1]["outcome"] == "error"
        assert enqueued == []
        assert consumer_calls == [
            ("trc_worker", rec.task_id, "coder", "prod"),
            ("trc_worker", rec.task_id, "coder", False, "prod"),
        ]
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["timeout", "exception", "cancel"])
async def test_worker_timeout_exception_and_cancel_consumer_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terminal: str,
) -> None:
    cfg = config(tmp_path)
    backend = SQLiteMemoryStore(cfg.memory.sqlite_path)
    await backend.initialize()
    runner = BackgroundTaskRunner(
        backend=backend, llm_router=ScriptRouter(cfg, []), config=cfg,
        tool_registry=ToolRegistry(), artifact_dir=tmp_path / "artifacts",
    )
    proposals: List[tuple[Any, ...]] = []
    observations: List[tuple[Any, ...]] = []

    async def enqueue_proposal(*args: Any) -> None:
        proposals.append(args)

    runner.proposal_service = SimpleNamespace(enqueue_trace=enqueue_proposal)
    runner.skill_efficacy_service = SimpleNamespace(enqueue_trace=lambda *args: observations.append(args))

    async def stop_executor(*args: Any, **kwargs: Any) -> Any:
        if terminal == "timeout":
            raise asyncio.TimeoutError()
        if terminal == "exception":
            raise RuntimeError("unexpected worker failure")
        raise asyncio.CancelledError()

    monkeypatch.setattr("brain.worker_runner.ToolExecutor.run", stop_executor)
    try:
        rec = await runner.submit(
            title="terminal", goal_prompt="goal", trace_id="trc_terminal",
            run_mode="prod", worker_slug="coder",
        )
        task = runner._tasks[rec.task_id]
        if terminal == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=10)
        else:
            await asyncio.wait_for(task, timeout=10)
        latest = await backend.get_background_task(rec.task_id)
        assert latest is not None
        assert latest.status == ("cancelled" if terminal == "cancel" else "failed")
        if terminal == "cancel":
            assert proposals == []
            assert observations == []
        else:
            assert proposals == [("trc_terminal", rec.task_id, "coder", "prod")]
            assert observations == [("trc_terminal", rec.task_id, "coder", False, "prod")]
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_task_dispatch_tool_inherits_active_trace(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    backend = SQLiteMemoryStore(cfg.memory.sqlite_path)
    await backend.initialize()
    emitter = RecordingEmitter()
    runner = BackgroundTaskRunner(
        backend=backend, llm_router=ScriptRouter(cfg, []), config=cfg,
        tool_registry=ToolRegistry(), artifact_dir=tmp_path / "artifacts",
    )
    submitted: List[Any] = []

    async def noop(record: Any, cancel_ev: Any) -> None:
        return None
    runner._run_task = noop  # type: ignore[method-assign]

    class DispatchTool(Tool):
        name = "task_dispatch"
        description = "dispatch"
        parameters_schema = {"type": "object"}
        default_risk = "safe"

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            submitted.append(await runner.submit(title="child", goal_prompt="child goal"))
            return ToolResult(ok=True, output="dispatched")

    registry = ToolRegistry()
    registry.register(DispatchTool())
    router = ScriptRouter(cfg, [response(ToolCallRequest("d", "task_dispatch", "{}")), response(text="done")])
    ctx = ToolExecutionContext(
        turn_id="router-turn", session_id="s", config=cfg, trace_emitter=emitter,
        trace_id="trc_router", origin_turn_id="router-turn", parent_span_id="spn_router",
    )
    try:
        await ToolExecutor(router).run(messages=[{"role": "user", "content": "go"}], registry=registry, ctx=ctx)
        assert len(submitted) == 1
        child = submitted[0]
        assert child.checkpoint["trace_id"] == "trc_router"
        assert child.checkpoint["origin_turn_id"] == "router-turn"
        dispatch_tool_span = emitter.by_component("tool:task_dispatch")[0]
        assert child.checkpoint["parent_span_id"] == dispatch_tool_span["span_id"]
        assert runner.ticket_store.get_ticket(child.task_id).trace_id == "trc_router"
        dispatch = emitter.by_component("task_runner")[0]
        assert dispatch["trace_id"] == "trc_router"
        assert dispatch["parent_span_id"] == dispatch_tool_span["span_id"]
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_git_merge_conflict_has_deterministic_pitfall(tmp_path: Path) -> None:
    cfg = config(tmp_path)
    emitter = RecordingEmitter()
    repo = tmp_path / "conflict-repo"
    engine = GitEngine()
    await engine.ensure_workspace_repo(repo)
    target = repo / "shared.txt"
    target.write_text("base\n", encoding="utf-8")
    await engine.checkpoint_commit(repo, "base")
    worktree = await engine.create_worktree(repo, "ticket_conflict")
    (worktree.worktree_path / "shared.txt").write_text("worker\n", encoding="utf-8")
    await engine.checkpoint_commit(worktree.worktree_path, "worker")
    target.write_text("human\n", encoding="utf-8")
    await engine.checkpoint_commit(repo, "human")
    result = await engine.merge_ticket(
        repo, worktree.branch_name,
        trace_context={
            "trace_emitter": emitter, "config": cfg, "trace_id": "trc_conflict",
            "ticket_id": "ticket_conflict", "turn_id": "ticket_conflict",
            "origin_turn_id": "origin", "branch": "main", "run_mode": "prod",
        },
    )
    assert not result.ok and result.has_conflict
    merge = emitter.by_component("git_engine:merge")[0]
    assert merge["pitfall_code"] == "GIT_CONFLICT"
    assert merge["outcome"] == "error"


@pytest.mark.asyncio
async def test_real_emitter_contract_and_span_handle_ids(tmp_path: Path) -> None:
    from brain.telemetry.emitter import TraceEmitter
    from brain.telemetry.models import TraceSpan

    cfg = config(tmp_path)
    batches: List[List[TraceSpan]] = []

    async def writer(spans: List[TraceSpan]) -> None:
        batches.append(spans)

    emitter = TraceEmitter(config=cfg, writer=writer)
    registry = ToolRegistry()
    tool = EchoTool()
    tool.concurrency_safe = False
    registry.register(tool)
    router = ScriptRouter(cfg, [response(ToolCallRequest("a", "echo", '{"tag":"a"}')), response(text="done")])
    ctx = context(cfg, emitter, parent_span_id="spn_root")
    await emitter.start()
    try:
        result = await ToolExecutor(router).run(
            messages=[{"role": "user", "content": "go"}], registry=registry, ctx=ctx,
        )
        assert result.final_text == "done"
    finally:
        await emitter.stop()
    spans = [span for batch in batches for span in batch]
    model = next(span for span in spans if span.component == "model_turn")
    tool_span = next(span for span in spans if span.component == "tool:echo")
    assert model.parent_span_id == "spn_root"
    assert tool_span.parent_span_id == model.span_id
    assert model.prompt_tokens == 11


class _DistillBackend:
    def __init__(self) -> None:
        self.distilled: List[tuple[str, str]] = []
        self.skills: List[Dict[str, Any]] = []

    async def is_trace_distilled(self, trace_id: str) -> bool:
        return False

    async def mark_trace_distilled(self, trace_id: str, ticket_id: str, status: str) -> None:
        self.distilled.append((trace_id, status))

    async def upsert_pitfall_skill(self, **kwargs: Any) -> None:
        self.skills.append(kwargs)


class _DistillQuery:
    def __init__(self, spans: List[TraceSpan]) -> None:
        self.spans = spans

    async def get_trace(self, trace_id: str, **kwargs: Any) -> Dict[str, Any]:
        return {"spans": [item.model_dump(mode="json") for item in self.spans]}


class _DistillRouter:
    def __init__(self) -> None:
        self.calls = 0

    async def stream_chat(self, *args: Any, **kwargs: Any):
        self.calls += 1
        yield json.dumps({
            "trigger_pattern": "重复调用失败工具",
            "pitfall_code": "LOOP_REPEAT",
            "wrong_action": "重复相同调用",
            "correct_action": "检查错误并更换方案",
            "confidence": 0.9,
        })


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "success_span",
    [
        TraceSpan(trace_id="trc_d", phase="verify", component="verifier:semantic", outcome="ok"),
        TraceSpan(trace_id="trc_d", phase="deliver", component="delivery", outcome="ok"),
    ],
)
async def test_distiller_accepts_verifier_prefix_and_deliver_ok(success_span: TraceSpan) -> None:
    backend = _DistillBackend()
    router = _DistillRouter()
    query = _DistillQuery([
        TraceSpan(
            trace_id="trc_d", phase="execute", component="tool:shell_exec",
            worker_slug="coder", outcome="error", pitfall_code="LOOP_REPEAT",
        ),
        success_span,
    ])
    distiller = PitfallDistiller(
        backend=backend, query_service=query, llm_router=router, config=AppConfig(),
    )
    await distiller.distill("trc_d", "task-d")
    assert router.calls == 1
    assert backend.distilled == [("trc_d", "distilled")]


@pytest.mark.asyncio
async def test_distiller_rejects_failed_deliver() -> None:
    backend = _DistillBackend()
    router = _DistillRouter()
    query = _DistillQuery([
        TraceSpan(
            trace_id="trc_d", phase="execute", component="tool:shell_exec",
            outcome="error", pitfall_code="LOOP_REPEAT",
        ),
        TraceSpan(trace_id="trc_d", phase="deliver", component="delivery", outcome="error"),
    ])
    distiller = PitfallDistiller(
        backend=backend, query_service=query, llm_router=router, config=AppConfig(),
    )
    await distiller.distill("trc_d", "task-d")
    assert router.calls == 0
    assert backend.distilled == [("trc_d", "skipped")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,run_mode,worker_slug,proposal_count,efficacy_count",
    [
        ("completed", "prod", "coder", 1, 1),
        ("failed", "prod", "coder", 1, 1),
        ("cancelled", "prod", "coder", 0, 0),
        ("completed", "dry_run", "coder", 0, 0),
        ("completed", "prod", "general", 0, 0),
    ],
)
async def test_worker_trace_consumer_enqueue_policy(
    status: str, run_mode: str, worker_slug: str,
    proposal_count: int, efficacy_count: int,
) -> None:
    runner = BackgroundTaskRunner.__new__(BackgroundTaskRunner)
    proposals: List[tuple[Any, ...]] = []
    observations: List[tuple[Any, ...]] = []

    async def enqueue_proposal(*args: Any) -> None:
        proposals.append(args)

    runner.proposal_service = SimpleNamespace(enqueue_trace=enqueue_proposal)
    runner.skill_efficacy_service = SimpleNamespace(enqueue_trace=lambda *args: observations.append(args))
    await runner._enqueue_trace_consumers(
        trace_id="trc_policy", task_id="task-policy", worker_slug=worker_slug,
        run_mode=run_mode, terminal_status=status,
    )
    assert proposals == (
        [("trc_policy", "task-policy", "coder", "prod")] if proposal_count else []
    )
    assert observations == (
        [("trc_policy", "task-policy", "coder", status == "completed", "prod")]
        if efficacy_count else []
    )


@pytest.mark.asyncio
async def test_worker_consumer_errors_are_silent_and_isolated() -> None:
    runner = BackgroundTaskRunner.__new__(BackgroundTaskRunner)
    observations: List[tuple[Any, ...]] = []

    async def broken_proposal(*args: Any) -> None:
        raise RuntimeError("proposal unavailable")

    def broken_efficacy(*args: Any) -> None:
        raise RuntimeError("efficacy unavailable")

    runner.proposal_service = SimpleNamespace(enqueue_trace=broken_proposal)
    runner.skill_efficacy_service = SimpleNamespace(enqueue_trace=broken_efficacy)
    await runner._enqueue_trace_consumers(
        trace_id="trc_policy", task_id="task-policy", worker_slug="coder",
        run_mode="prod", terminal_status="failed",
    )
    runner.proposal_service = SimpleNamespace(enqueue_trace=broken_proposal)
    runner.skill_efficacy_service = SimpleNamespace(enqueue_trace=lambda *args: observations.append(args))
    await runner._enqueue_trace_consumers(
        trace_id="trc_policy", task_id="task-policy", worker_slug="coder",
        run_mode="prod", terminal_status="failed",
    )
    assert len(observations) == 1
