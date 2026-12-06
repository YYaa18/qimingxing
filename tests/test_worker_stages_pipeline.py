from __future__ import annotations

from typing import Any, Dict, List

import pytest

from brain.config import AppConfig
from brain.llm.models import LLMCompletionResult, LLMUsage
from brain.memory.models import BackgroundTaskRecord
from brain.skills.profile_merge import ProfileProjection
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate
from brain.worker_plan import PlanMilestone, WorkerPlan
from brain.worker_stages import (
    apply_worker_plan_update,
    assemble_worker_registry,
    build_durable_checkpoint_snapshot,
    compute_step_complete_state,
    create_worker_plan,
    maybe_archive_wiki,
    prepare_execution_messages,
    run_verify_and_rework_stage,
)
from brain.worker_verifier import SemanticVerdict


class _StubTool(Tool):
    def __init__(self, name: str) -> None:
        self.name = name
        self.description = f"stub {name}"
        self.default_risk = "safe"
        self.parameters_schema = {"type": "object", "properties": {}}

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        return ToolResult(ok=True, output="ok", summary="ok", status="ok")


def _make_record(task_id: str = "bg_stage_1", **overrides: Any) -> BackgroundTaskRecord:
    base = dict(
        task_id=task_id,
        title="阶段测试任务",
        goal_prompt="整理分析报告",
        source_session_id="sess_1",
        status="running",
        progress_pct=15,
        current_step="running",
        mandate=WorkerMandate().to_dict(),
        checkpoint={},
    )
    base.update(overrides)
    return BackgroundTaskRecord(**base)


@pytest.mark.asyncio
async def test_plan_stage_create_and_apply_update() -> None:
    record = _make_record()

    class _PlanRouter:
        def get_profile(self, name=None):
            return None

        async def complete_with_tools(self, messages, tools, **kwargs):
            return LLMCompletionResult(
                content=(
                    '{"goal": "整理分析报告", '
                    '"milestones": [{"id": "m1", "title": "收集资料", "status": "in_progress"}], '
                    '"acceptance_criteria": ["包含来源"]}'
                ),
                usage=LLMUsage(prompt_tokens=80, completion_tokens=40, estimated_cost_cny=0.01),
            )

    # Skips cleanly when mock=True or max_steps < 6.
    skipped_plan, _ = await create_worker_plan(
        record=record,
        context_text="",
        max_steps=4,
        plan_enabled=True,
        is_mock=False,
        llm_router=_PlanRouter(),
        profile_name=None,
    )
    assert skipped_plan is None

    # Generates structured WorkerPlan when enabled.
    plan, usage = await create_worker_plan(
        record=record,
        context_text="背景上下文",
        max_steps=10,
        plan_enabled=True,
        is_mock=False,
        llm_router=_PlanRouter(),
        profile_name=None,
    )
    assert plan is not None
    assert usage is not None
    assert plan.milestones[0].milestone_id == "m1"

    # apply_worker_plan_update increments revision and emits status.
    record.checkpoint = {"plan": plan.to_dict(), "step": 2}
    emitted: List[BackgroundTaskRecord] = []

    class _FakeBackend:
        async def get_background_task(self, tid: str):
            return record

        async def update_background_task(self, tid: str, **fields: Any):
            for k, v in fields.items():
                setattr(record, k, v)
            return record

    async def _emit(rec: BackgroundTaskRecord) -> None:
        emitted.append(rec)

    res = await apply_worker_plan_update(
        backend=_FakeBackend(),
        emit_status=_emit,
        task_id=record.task_id,
        arguments={"action": "milestone", "milestone_id": "m1", "status": "done", "note": "已完成"},
        record=record,
    )
    assert res.ok is True
    assert res.metadata["plan_revision"] == 2
    assert len(emitted) == 1
    assert record.checkpoint["plan"]["milestones"][0]["status"] == "done"


def test_execute_stage_registry_messages_and_step_complete_state() -> None:
    cfg = AppConfig()
    mandate = WorkerMandate(allowed_packs=["web_research"])
    base_reg = ToolRegistry([_StubTool("wiki_read")])
    assembled = assemble_worker_registry(
        sub_registry=base_reg,
        full_registry=base_reg,
        mandate=mandate,
        config=cfg,
        profile_name=None,
        plan_enabled=True,
    )
    assert assembled.get("plan_update") is not None
    assert assembled.get("subagent_explore") is not None

    # Respects profile disable_tools=["subagent_explore"].
    reg2 = ToolRegistry([_StubTool("wiki_read")])
    proj = ProfileProjection(
        profile_id="no_sub",
        mandate=mandate,
        disabled_tools=["subagent_explore"],
    )
    assembled2 = assemble_worker_registry(
        sub_registry=reg2,
        full_registry=reg2,
        mandate=mandate,
        config=cfg,
        profile_name=None,
        plan_enabled=False,
        profile_projection=proj,
    )
    assert assembled2.get("subagent_explore") is None

    # prepare_execution_messages restores from durable checkpoint.
    snap = build_durable_checkpoint_snapshot(
        next_step=3,
        working_messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "goal"},
        ],
        usages=[LLMUsage(prompt_tokens=50, estimated_cost_cny=0.02)],
    )
    prep = prepare_execution_messages(
        context_checkpoint={"durable_state": snap},
        goal_prompt="goal",
        worktree_path=None,
        context_text="",
        profile_projection=None,
        worker_spec=None,
        plan=None,
        resumed_with_plan=False,
        deferred_tools_prompt="",
    )
    assert prep.resumed_from_checkpoint is True
    assert prep.start_step == 3
    assert len(prep.restored_usages) == 1

    # compute_step_complete_state detects identical repeat loop on 2nd call.
    st1, cp1, rep1 = compute_step_complete_state(
        base_state={},
        base_checkpoint={},
        step_idx=1,
        tool_name="wiki_read",
        arguments={"q": "x"},
        status="error",
        now=100.0,
        prompt_tokens_total=50,
    )
    assert rep1 is False
    assert st1["error_streak"] == 1
    assert cp1["step"] == 1

    st2, cp2, rep2 = compute_step_complete_state(
        base_state=st1,
        base_checkpoint=cp1,
        step_idx=2,
        tool_name="wiki_read",
        arguments={"q": "x"},
        status="ok",
        now=105.0,
        prompt_tokens_total=120,
    )
    assert rep2 is True
    assert st2["repeat_count"] == 2
    assert st2["error_streak"] == 0
    assert cp2["prompt_tokens_total"] == 120


@pytest.mark.asyncio
async def test_verify_stage_reworks_once_and_passes() -> None:
    cfg = AppConfig()
    record = _make_record()
    mandate = WorkerMandate(max_reworks=2)

    class _ReworkRouter:
        def get_profile(self, name=None):
            return None

        async def complete_with_tools(self, messages, tools, **kwargs):
            return LLMCompletionResult(
                content="已补全最终交付内容",
                usage=LLMUsage(prompt_tokens=60, completion_tokens=20, estimated_cost_cny=0.01),
            )

    class _FakeBackend:
        async def get_background_task(self, tid: str):
            return record

        async def update_background_task(self, tid: str, **fields: Any):
            for k, v in fields.items():
                setattr(record, k, v)
            return record

    verify_calls = 0

    def _verify_delivery(*, summary: str, artifact_paths: List[str], mandate: WorkerMandate):
        nonlocal verify_calls
        verify_calls += 1
        if verify_calls == 1:
            return False, ["缺少最终交付结论"]
        return True, []

    async def _noop_semantic(**kwargs: Any) -> SemanticVerdict:
        return SemanticVerdict(passed=True)

    async def _collect_paths() -> List[str]:
        return []

    async def _cp_with(patch: Dict[str, Any]) -> Dict[str, Any]:
        cp = dict(record.checkpoint or {})
        cp.update(patch)
        record.checkpoint = cp
        return cp

    async def _noop_async(*args: Any, **kwargs: Any) -> None:
        return None

    router = _ReworkRouter()
    ctx = ToolExecutionContext(turn_id=record.task_id, session_id="s1", config=cfg, worker_mandate=mandate)
    result = await run_verify_and_rework_stage(
        record=record,
        messages=[{"role": "user", "content": "整理分析报告"}],
        summary_text="草稿",
        trace_steps=[],
        mandate=mandate,
        plan=WorkerPlan(goal_summary="整理分析报告", milestones=[PlanMilestone(milestone_id="m1", title="完成")]),
        profile_projection=None,
        worker_spec=None,
        executor=ToolExecutor(router),  # type: ignore[arg-type]
        sub_registry=ToolRegistry(),
        ctx=ctx,
        usages=[],
        progress_state={"pct": 80, "step": 3, "in_rework": False},
        checkpoint={},
        max_steps=8,
        timeout_sec=60,
        usage_slot="worker",
        exec_usage_slot="worker",
        phase_routing_used=False,
        config=cfg,
        backend=_FakeBackend(),
        llm_router=router,
        decision_router=None,
        ticket_store=None,
        trace_query_service=None,
        trace_id="",
        is_mock=True,
        resolve_phase_profile=lambda phase: None,
        collect_artifact_paths=_collect_paths,
        checkpoint_with=_cp_with,
        emit_status=_noop_async,
        record_bg_usage=_noop_async,
        start_span=lambda **kw: None,
        trace_context_fn=lambda: {},
        verify_delivery_fn=_verify_delivery,
        verify_semantic_fn=_noop_semantic,
    )
    assert result.verify_ok is True
    assert result.rework_done is True
    assert result.summary_text == "已补全最终交付内容"
    assert verify_calls == 2


@pytest.mark.asyncio
async def test_archive_stage_respects_read_only_mandate() -> None:
    cfg = AppConfig()
    cfg.wiki.enabled = True
    cfg.wiki.auto_compile_enabled = True
    called = False

    class _TrapWikiStore:
        async def append_journal(self, **kwargs: Any) -> None:
            nonlocal called
            called = True

    ro_record = _make_record(
        mandate=WorkerMandate(surface_write_policy="read_only").to_dict()
    )
    await maybe_archive_wiki(
        record=ro_record,
        summary_text="x" * 300,
        trace_steps=[],
        verify_ok=True,
        config=cfg,
        backend=None,
        llm_router=None,
        wiki_store=_TrapWikiStore(),
        decision_router=None,
        emit_status=lambda rec: None,  # type: ignore[arg-type]
        record_bg_usage=lambda *a, **kw: None,  # type: ignore[arg-type]
    )
    assert called is False
