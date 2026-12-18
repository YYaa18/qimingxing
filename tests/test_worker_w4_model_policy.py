from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence

import pytest

from brain.config import AppConfig, ProfileConfig, SlotRouteConfig
from brain.config_models import ProviderConfig
from brain.llm_router import LLMCompletionResult, LLMError, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord, TaskInboxRecord
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.registry import ToolRegistry
from brain.worker_plan import PlanMilestone, WorkerPlan
from brain.worker_stages.budget import TaskBudgetManager
from brain.worker_stages.model_policy import WorkerModelPolicy


def _multi_model_config(
    tmp_path: Path,
    *,
    explicit_worker: bool = False,
    plan_enabled: bool = False,
    critic_enabled: bool = True,
    prefer_fast: bool = True,
) -> AppConfig:
    providers = {
        "fast_prov": ProviderConfig(
            name="fast_prov",
            label="Fast",
            protocol="openai_compatible",
            base_url="https://fast.example.invalid/v1",
            api_key="sk-fast-secret-123456",
            auth_required=False,
            models=["fast-mini", "strong-pro", "no-tools-embed"],
        ),
        "local_prov": ProviderConfig(
            name="local_prov",
            label="Local",
            protocol="ollama",
            base_url="http://127.0.0.1:11434/v1",
            api_key="",
            auth_required=False,
            models=["qwen-local"],
        ),
    }
    cfg = AppConfig(
        default_profile="fast_default",
        profiles={
            "fast_default": ProfileConfig(
                name="fast_default",
                label="Fast Default",
                provider="openai_compatible",
                provider_id="fast_prov",
                model="fast-mini",
                base_url="https://fast.example.invalid/v1",
                api_key="sk-fast-secret-123456",
            ),
            "strong_prof": ProfileConfig(
                name="strong_prof",
                label="Strong Pro",
                provider="openai_compatible",
                provider_id="fast_prov",
                model="strong-pro",
                base_url="https://fast.example.invalid/v1",
                api_key="sk-fast-secret-123456",
            ),
            "small_ctx_prof": ProfileConfig(
                name="small_ctx_prof",
                label="Small Ctx",
                provider="openai_compatible",
                provider_id="fast_prov",
                model="small-ctx-model",
                base_url="https://fast.example.invalid/v1",
                api_key="sk-fast-secret-123456",
            ),
            "no_tools_prof": ProfileConfig(
                name="no_tools_prof",
                label="No Tools",
                provider="openai_compatible",
                provider_id="fast_prov",
                model="text-embedding-3-small",
                base_url="https://fast.example.invalid/v1",
                api_key="sk-fast-secret-123456",
            ),
            "local_prof": ProfileConfig(
                name="local_prof",
                label="Local",
                provider="ollama",
                provider_id="local_prov",
                model="qwen-local",
                base_url="http://127.0.0.1:11434/v1",
            ),
        },
        providers=providers,
        has_explicit_routing=True,
    )
    cfg.profiles["small_ctx_prof"].context_window = 20  # type: ignore[attr-defined]
    cfg.model_routing.chat = SlotRouteConfig("fast_prov", "strong-pro")
    cfg.model_routing.fast_utility = SlotRouteConfig("fast_prov", "fast-mini")
    cfg.model_routing.worker_planner = SlotRouteConfig("fast_prov", "strong-pro")
    cfg.model_routing.worker_critic = SlotRouteConfig("fast_prov", "fast-mini")
    if explicit_worker:
        cfg.model_routing.worker = SlotRouteConfig("fast_prov", "fast-mini")
    cfg.background_tasks.prefer_fast_worker_slot = prefer_fast
    cfg.background_tasks.plan_enabled = plan_enabled
    cfg.background_tasks.critic_enabled = critic_enabled
    cfg.background_tasks.watchdog_enabled = False
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.extraction.enabled = False
    cfg.tools.telemetry.enabled = False
    cfg.wiki.enabled = False
    return cfg


class _FakeWriteTool(Tool):
    name = "doc_generate"
    description = "Simulated file writer"
    parameters_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"],
    }
    default_risk = "safe"

    def __init__(self, *, on_write: Optional[Callable[[str], None]] = None) -> None:
        self.write_count = 0
        self.paths: List[str] = []
        self._on_write = on_write

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        p = Path(str(arguments["path"]))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(arguments.get("content") or ""), encoding="utf-8")
        self.write_count += 1
        self.paths.append(str(p))
        if self._on_write is not None:
            res = self._on_write(str(p))
            if asyncio.iscoroutine(res):
                await res
        return ToolResult(ok=True, output=f"wrote {p.name}", summary=f"已写入 {p.name}")


class _RecordingRouter(LLMRouter):
    def __init__(
        self,
        config: AppConfig,
        *,
        handler: Callable[[List[Dict[str, Any]], Optional[str], int], Any],
    ) -> None:
        super().__init__(config)
        self._handler = handler
        self.calls: List[Dict[str, Any]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        prof = None
        try:
            prof = self.get_profile(profile_name)
        except Exception:
            prof = None
        call_idx = len(self.calls) + 1
        self.calls.append(
            {
                "call": call_idx,
                "profile_name": profile_name,
                "resolved_model": getattr(prof, "model", None),
                "messages_count": len(messages),
                "joined": "\n".join(str(m.get("content") or "") for m in messages),
            }
        )
        res = self._handler(messages, profile_name, call_idx)
        if asyncio.iscoroutine(res):
            return await res
        return res


async def _run_task(
    *,
    tmp_path: Path,
    cfg: AppConfig,
    router: _RecordingRouter,
    goal_prompt: str,
    title: str = "W4测试",
    tools: Optional[Sequence[Tool]] = None,
    mandate: Optional[Dict[str, Any]] = None,
    checkpoint: Optional[Dict[str, Any]] = None,
    decision_router: Any = None,
    task_id: Optional[str] = None,
    pre_run_hook: Optional[Callable[[BackgroundTaskRunner, Any, str], Any]] = None,
) -> Dict[str, Any]:
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry(list(tools or [])),
        artifact_dir=tmp_path / "artifacts",
        decision_router=decision_router,
    )
    base_mandate = {
        "origin": "explicit_user",
        "allowed_packs": ["doc_office", "web_research"],
        "writable_paths": [str(tmp_path)],
        "max_steps": 10,
        "max_reworks": 1,
        "max_wall_seconds": 300,
        "max_cost_cny": 10.0,
    }
    if mandate:
        base_mandate.update(mandate)
    tid = task_id or f"w4_{int(time.time() * 1000)}_{abs(hash(title)) % 10000}"
    record = BackgroundTaskRecord(
        task_id=tid,
        title=title,
        goal_prompt=goal_prompt,
        source_session_id="sess_w4",
        status="queued",
        mandate=base_mandate,
        checkpoint=dict(checkpoint or {}),
    )
    await backend.add_background_task(record)
    if pre_run_hook is not None:
        hook_res = pre_run_hook(runner, backend, tid)
        if asyncio.iscoroutine(hook_res):
            await hook_res
    await runner._run_task(record, asyncio.Event())
    final_task = await backend.get_background_task(tid)
    return {"task": final_task, "runner": runner, "backend": backend}


# ---------------------------------------------------------------------------
# M01: legacy 模式下简单问答、计划、断点续接与旧行为一致
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_m01_legacy_mode_preserves_qa_plan_and_resume_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "legacy")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "legacy")

    # 1) Simple QA
    cfg_qa = _multi_model_config(tmp_path / "qa", plan_enabled=False, critic_enabled=True)

    def _qa_handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini"),
            )
        return LLMCompletionResult(
            content="回答完成。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini"),
        )

    r_qa = _RecordingRouter(cfg_qa, handler=_qa_handler)
    res_qa = await _run_task(tmp_path=tmp_path / "qa", cfg=cfg_qa, router=r_qa, goal_prompt="简单问答")
    try:
        assert res_qa["task"].status == "completed"
        assert r_qa.calls[0]["profile_name"] == "@slot:fast_utility"
        assert res_qa["task"].checkpoint["worker_policy_v1"]["routing"]["mode"] == "legacy"
    finally:
        await res_qa["runner"].shutdown()
        await res_qa["backend"].close()

    # 2) Resumed with plan -> skips planning, preserves completed milestones
    cfg_res = _multi_model_config(tmp_path / "res", plan_enabled=True, critic_enabled=True)
    plan = WorkerPlan(
        goal_summary="继续分析",
        acceptance_criteria=["交付分析"],
        milestones=[
            PlanMilestone("M1", "采集", status="done"),
            PlanMilestone("M2", "汇总", status="in_progress"),
        ],
    )
    r_res = _RecordingRouter(cfg_res, handler=_qa_handler)
    res_r = await _run_task(
        tmp_path=tmp_path / "res",
        cfg=cfg_res,
        router=r_res,
        goal_prompt="继续分析",
        checkpoint={"plan": plan.to_dict()},
    )
    try:
        assert res_r["task"].status == "completed"
        assert all(c["profile_name"] != "@slot:worker_planner" for c in r_res.calls)
        assert res_r["task"].checkpoint["plan"]["milestones"][0]["status"] == "done"
    finally:
        await res_r["runner"].shutdown()
        await res_r["backend"].close()


# ---------------------------------------------------------------------------
# M02: 显式 WorkerSpec、固定 worker 槽位、快速槽位、单模型别名去重
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_m02_fixed_priority_alias_dedup_and_single_candidate_no_extra_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    # 1) Explicit WorkerSpec.model.profile_name -> fixed, cannot switch
    cfg1 = _multi_model_config(tmp_path / "spec", explicit_worker=False)
    r1 = LLMRouter(cfg1)
    spec = SimpleNamespace(model=SimpleNamespace(profile_name="strong_prof"))
    pol1 = WorkerModelPolicy(
        config=cfg1,
        llm_router=r1,
        mandate=SimpleNamespace(max_cost_cny=5.0),  # type: ignore[arg-type]
        initial_profile_name="strong_prof",
        worker_spec=spec,
    )
    assert pol1.is_fixed is True
    assert pol1.fixed_reason == "worker_spec"
    bm = TaskBudgetManager(
        mandate=SimpleNamespace(max_cost_cny=5.0), max_steps=8, timeout_sec=60  # type: ignore[arg-type]
    )
    ok, reason = pol1.apply_suggestion(
        target_ref="@slot:chat",
        reason_code="upgrade",
        step=2,
        phase="execute",
        budget_manager=bm,
    )
    assert ok is False and "fixed_model:worker_spec" in reason

    # 2) Explicit complete worker slot -> fixed
    cfg2 = _multi_model_config(tmp_path / "explicit", explicit_worker=True)
    pol2 = WorkerModelPolicy(
        config=cfg2,
        llm_router=LLMRouter(cfg2),
        mandate=SimpleNamespace(max_cost_cny=5.0),  # type: ignore[arg-type]
        initial_profile_name="@slot:worker",
    )
    assert pol2.is_fixed is True
    assert pol2.fixed_reason == "explicit_worker_slot"

    # 3) Multiple slots pointing to the SAME model -> deduped as single candidate, alias != upgrade
    cfg3 = _multi_model_config(tmp_path / "alias", explicit_worker=False)
    cfg3.model_routing.chat = SlotRouteConfig("fast_prov", "fast-mini")
    cfg3.model_routing.worker_planner = SlotRouteConfig("fast_prov", "fast-mini")
    cfg3.model_routing.fast_utility = SlotRouteConfig("fast_prov", "fast-mini")
    pol3 = WorkerModelPolicy(
        config=cfg3,
        llm_router=LLMRouter(cfg3),
        mandate=SimpleNamespace(max_cost_cny=5.0),  # type: ignore[arg-type]
        initial_profile_name="@slot:fast_utility",
    )
    assert pol3.candidate_status == "single"
    assert len(pol3.candidates) == 1
    assert pol3.deduped_aliases
    ok_alias, reason_alias = pol3.apply_suggestion(
        target_ref="@slot:chat",
        reason_code="upgrade",
        step=2,
        phase="execute",
        budget_manager=bm,
    )
    assert ok_alias is False and reason_alias == "same_underlying_model_alias"


# ---------------------------------------------------------------------------
# M03: 合法升级后下一步真实请求切换至目标模型，外部文件只写一次，证据连续
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_m03_adaptive_upgrade_switches_real_request_preserves_evidence_no_duplicate_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    cfg = _multi_model_config(tmp_path, explicit_worker=False, critic_enabled=True)
    out_file = tmp_path / "draft.json"
    backend_ref: Dict[str, Any] = {}
    tid = "w4_m03_upgrade"

    async def _on_write(path: str) -> None:
        # Inject model routing suggestion after step 1 writes the file
        cur = await backend_ref["backend"].get_background_task(tid)
        cp = dict(cur.checkpoint or {})
        cp["model_routing_suggestion"] = {
            "target_profile": "@slot:chat",
            "reason": "complex_synthesis_upgrade",
        }
        await backend_ref["backend"].update_background_task(tid, checkpoint=cp)

    writer = _FakeWriteTool(on_write=_on_write)

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(out_file), "content": '{"ok": true}'}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, model="fast-mini", estimated_cost_cny=0.05),
            )
        # Step 2 must see step 1's tool result in messages AND run on strong-pro!
        assert "wrote draft.json" in joined
        return LLMCompletionResult(
            content=f"已基于 `{out_file}` 完成最终综合分析。",
            usage=LLMUsage(prompt_tokens=30, completion_tokens=15, total_tokens=45, model="strong-pro", estimated_cost_cny=0.20),
        )

    router = _RecordingRouter(cfg, handler=_handler)

    def _capture_backend(runner, backend, _tid):
        backend_ref["backend"] = backend

    res = await _run_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt=f"先写入 `{out_file}` 再综合分析结论",
        title="M03 合法升级",
        tools=[writer],
        task_id=tid,
        pre_run_hook=_capture_backend,
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "completed"
        assert writer.write_count == 1  # written ONCE only!
        exec_calls = [c for c in router.calls if "独立交付验收 Critic" not in c["joined"]]
        assert len(exec_calls) == 2
        assert exec_calls[0]["resolved_model"] == "fast-mini"
        assert exec_calls[1]["resolved_model"] == "strong-pro"  # REAL request switched!
        routing_snap = task.checkpoint["worker_policy_v1"]["routing"]
        assert routing_snap["upgrades_used"] == 1
        assert routing_snap["active_profile"] in ("@slot:worker", "@slot:worker_planner", "@slot:chat")
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# M04: 拒绝陌生模型 ID、无工具能力、上下文窗口过小、隐私/零预算越界
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_m04_rejects_unknown_no_tools_small_ctx_and_privacy_violations(
    tmp_path: Path,
) -> None:
    cfg = _multi_model_config(tmp_path, explicit_worker=False)
    bm = TaskBudgetManager(
        mandate=SimpleNamespace(max_cost_cny=5.0), max_steps=8, timeout_sec=60  # type: ignore[arg-type]
    )
    pol = WorkerModelPolicy(
        config=cfg,
        llm_router=LLMRouter(cfg),
        mandate=SimpleNamespace(max_cost_cny=5.0),  # type: ignore[arg-type]
        initial_profile_name="local_prof",
        checkpoint={
            "allowed_model_candidates": [
                "small_ctx_prof",
                "no_tools_prof",
                "strong_prof",
            ]
        },
        mode="adaptive",
        privacy_local_only=True,
    )

    # 1) Unknown / hallucinated model ID
    ok1, r1 = pol.apply_suggestion(
        target_ref="gpt-99-hallucinated",
        reason_code="upgrade",
        step=1,
        phase="execute",
        budget_manager=bm,
    )
    assert ok1 is False and r1 == "unauthorized_or_unknown_candidate"

    # 2) No tool capability (embedding model)
    ok2, r2 = pol.apply_suggestion(
        target_ref="no_tools_prof",
        reason_code="upgrade",
        step=1,
        phase="execute",
        budget_manager=bm,
    )
    assert ok2 is False and r2 == "candidate_lacks_tool_support"

    # 3) Context window too small (20 < 500)
    ok3, r3 = pol.apply_suggestion(
        target_ref="small_ctx_prof",
        reason_code="upgrade",
        step=1,
        phase="execute",
        budget_manager=bm,
        required_context_tokens=500,
    )
    assert ok3 is False and r3 == "context_window_too_small"

    # 4) Privacy local-only blocks remote strong_prof
    ok4, r4 = pol.apply_suggestion(
        target_ref="strong_prof",
        reason_code="upgrade",
        step=1,
        phase="execute",
        budget_manager=bm,
    )
    assert ok4 is False and r4 == "privacy_or_zero_budget_local_only"
    assert pol.active_profile_name == "local_prof"
    assert pol.upgrades_used == 0


# ---------------------------------------------------------------------------
# M05: Watchdog 重规划仅作用于一步，随后返回合法执行模型，返工与独立 Critic 归属正确
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_m05_watchdog_replan_single_step_then_rework_and_independent_critic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    cfg = _multi_model_config(tmp_path, explicit_worker=False, critic_enabled=True)
    out_file = tmp_path / "m05.json"
    writer = _FakeWriteTool()
    critic_seen = {"n": 0}
    tid = "w4_m05_watchdog"

    async def _seed_watchdog(runner, backend, _tid):
        # Inject watchdog inbox item before step 1 -> step 1 uses replan profile (strong-pro),
        # step 2 returns to active execution profile (fast-mini)!
        await backend.add_task_inbox(
            _tid,
            sender="watchdog",
            content="请调整执行路径并落盘结果",
        )

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            critic_seen["n"] += 1
            if critic_seen["n"] == 1:
                return LLMCompletionResult(
                    content=json.dumps({"passed": False, "issues": ["需补充结论"]}),
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
                )
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        if "交付验收发现以下问题" in joined:
            return LLMCompletionResult(
                content="补充结论完成。",
                usage=LLMUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25, model="fast-mini", estimated_cost_cny=0.05),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_m05",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(out_file), "content": '{"v": 1}'}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, model="strong-pro", estimated_cost_cny=0.10),
            )
        return LLMCompletionResult(
            content=f"已生成 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, model="fast-mini", estimated_cost_cny=0.05),
        )

    router = _RecordingRouter(cfg, handler=_handler)
    res = await _run_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt=f"生成 `{out_file}` 并总结结论",
        title="M05 Watchdog与返工",
        tools=[writer],
        task_id=tid,
        pre_run_hook=_seed_watchdog,
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "completed"
        # Call 1 (step 1 with watchdog): @slot:worker_planner (strong-pro)
        # Call 2 (step 2 after watchdog): back to @slot:fast_utility (fast-mini)!
        assert router.calls[0]["profile_name"] == "@slot:worker_planner"
        assert router.calls[1]["profile_name"] == "@slot:fast_utility"
        # Independent Critic calls used @slot:worker_critic
        critic_calls = [c for c in router.calls if "独立交付验收 Critic" in c["joined"]]
        assert len(critic_calls) == 2
        assert all(c["profile_name"] == "@slot:worker_critic" for c in critic_calls)
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# M06: 权限不足、未确认写副作用、上限保护与 429 自愈区分，无循环升级或重复写
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_m06_disallowed_upgrade_reasons_and_upgrade_cap_prevent_loops(
    tmp_path: Path,
) -> None:
    cfg = _multi_model_config(tmp_path, explicit_worker=False)
    bm = TaskBudgetManager(
        mandate=SimpleNamespace(max_cost_cny=5.0), max_steps=8, timeout_sec=60  # type: ignore[arg-type]
    )
    pol = WorkerModelPolicy(
        config=cfg,
        llm_router=LLMRouter(cfg),
        mandate=SimpleNamespace(max_cost_cny=5.0),  # type: ignore[arg-type]
        initial_profile_name="@slot:fast_utility",
        mode="adaptive",
        max_upgrades=1,
    )

    # 1) Permission denied must NOT trigger upgrade
    ok_perm, r_perm = pol.apply_suggestion(
        target_ref="@slot:chat",
        reason_code="permission_denied",
        step=2,
        phase="execute",
        budget_manager=bm,
    )
    assert ok_perm is False and "disallowed_reason" in r_perm

    # 2) In-flight unconfirmed write must NOT trigger upgrade
    ok_inf, r_inf = pol.apply_suggestion(
        target_ref="@slot:chat",
        reason_code="capability_upgrade",
        step=2,
        phase="execute",
        budget_manager=bm,
        has_in_flight_side_effect=True,
    )
    assert ok_inf is False and r_inf == "in_flight_side_effect_unconfirmed"

    # 3) First legitimate upgrade succeeds; second hits max_upgrades=1 cap (no ping-pong loop!)
    ok_up1, _ = pol.apply_suggestion(
        target_ref="@slot:chat",
        reason_code="capability_upgrade",
        step=3,
        phase="execute",
        budget_manager=bm,
    )
    assert ok_up1 is True and pol.upgrades_used == 1

    ok_up2, r_up2 = pol.apply_suggestion(
        target_ref="@slot:fast_utility",
        reason_code="downgrade_loop",
        step=4,
        phase="execute",
        budget_manager=bm,
    )
    assert ok_up2 is False and r_up2 == "upgrade_limit_reached"


# ---------------------------------------------------------------------------
# M07: 双任务并发与开关四种组合无串用，回切不损害 W1-W3
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "routing_mode,budget_mode",
    [
        ("legacy", "legacy"),
        ("adaptive", "legacy"),
        ("legacy", "adaptive"),
        ("adaptive", "adaptive"),
    ],
)
async def test_m07_concurrent_tasks_and_flag_combinations_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    routing_mode: str,
    budget_mode: str,
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", routing_mode)
    monkeypatch.setenv("QMX_WORKER_BUDGET", budget_mode)

    cfg = _multi_model_config(tmp_path, explicit_worker=False, critic_enabled=True)

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        return LLMCompletionResult(
            content="并发任务完成。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
        )

    r_a = _RecordingRouter(cfg, handler=_handler)
    r_b = _RecordingRouter(cfg, handler=_handler)
    res_a, res_b = await asyncio.gather(
        _run_task(
            tmp_path=tmp_path / "a",
            cfg=_multi_model_config(tmp_path / "a"),
            router=r_a,
            goal_prompt="任务A",
            title="并发A",
        ),
        _run_task(
            tmp_path=tmp_path / "b",
            cfg=_multi_model_config(tmp_path / "b"),
            router=r_b,
            goal_prompt="任务B",
            title="并发B",
        ),
    )
    try:
        assert res_a["task"].status == "completed"
        assert res_b["task"].status == "completed"
        assert res_a["task"].checkpoint["worker_policy_v1"]["routing"]["mode"] == routing_mode
        assert res_b["task"].checkpoint["worker_policy_v1"]["budget"]["mode"] == budget_mode
        assert res_a["task"].checkpoint["worker_outcome"]["kind"] == "complete"
        assert res_b["task"].checkpoint["worker_outcome"]["kind"] == "complete"
    finally:
        await res_a["runner"].shutdown()
        await res_a["backend"].close()
        await res_b["runner"].shutdown()
        await res_b["backend"].close()


# ---------------------------------------------------------------------------
# M08: 请求模型与实际回执不同（供应商内部回退）及缺失 usage（unknown）与脱敏
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_m08_actual_model_mismatch_missing_usage_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    cfg = _multi_model_config(tmp_path, explicit_worker=False, critic_enabled=True)

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            # Missing model field in usage -> must be recorded as "unknown"
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model=""),
            )
        # Provider internally fell back from fast-mini -> backup-provider-model!
        return LLMCompletionResult(
            content="完成任务。",
            usage=LLMUsage(
                prompt_tokens=15,
                completion_tokens=10,
                total_tokens=25,
                model="backup-provider-model",
                estimated_cost_cny=0.05,
            ),
        )

    router = _RecordingRouter(cfg, handler=_handler)
    res = await _run_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="测试实际模型回执记录",
        title="M08 实际回执",
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "completed"
        routing = task.checkpoint["worker_policy_v1"]["routing"]
        obs = routing["actual_observations"]
        exec_obs = [o for o in obs if o["phase"] == "execute"]
        critic_obs = [o for o in obs if o["phase"] == "critic"]
        assert exec_obs and exec_obs[0]["requested_model"] == "fast-mini"
        assert exec_obs[0]["actual_model"] == "backup-provider-model"
        assert exec_obs[0]["provider_fallback"] is True
        assert critic_obs and critic_obs[0]["actual_model"] == "unknown"
        assert "sk-fast-secret-123456" not in json.dumps(routing, ensure_ascii=False)
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R1 P1-1: Per-request model attribution (upgrade, watchdog override, resume step)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r1_p1_1_per_request_attribution_upgrade_watchdog_and_resumed_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    from brain.worker_stages.checkpoint import build_durable_checkpoint_snapshot

    # Case A: Watchdog single-step override (step 1 strong-pro, step 2 fast-mini)
    cfg = _multi_model_config(tmp_path, explicit_worker=False, critic_enabled=False)
    out_file = tmp_path / "wd_attr.json"
    writer = _FakeWriteTool()

    async def _seed_wd(runner, backend, tid):
        await backend.add_task_inbox(tid, sender="watchdog", content="调整方案")

    def _wd_handler(msgs, prof, idx):
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="wd1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(out_file), "content": '{"a": 1}'}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="strong-pro", estimated_cost_cny=0.10),
            )
        return LLMCompletionResult(
            content="完成",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
        )

    router_wd = _RecordingRouter(cfg, handler=_wd_handler)
    res_wd = await _run_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router_wd,
        goal_prompt=f"生成 `{out_file}`",
        title="R1 Watchdog归因",
        tools=[writer],
        pre_run_hook=_seed_wd,
    )
    try:
        obs_wd = [
            o
            for o in res_wd["task"].checkpoint["worker_policy_v1"]["routing"]["actual_observations"]
            if o["phase"] == "execute"
        ]
        assert [o["step"] for o in obs_wd] == [1, 2]
        assert [o["requested_model"] for o in obs_wd] == ["strong-pro", "fast-mini"]
        assert not any(o["provider_fallback"] for o in obs_wd)
    finally:
        await res_wd["runner"].shutdown()
        await res_wd["backend"].close()

    # Case B: Resumed at step 3 (must record step=3, not step=1)
    durable_cp = build_durable_checkpoint_snapshot(
        next_step=3,
        working_messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "继续完成"},
        ],
        usages=[],
    )
    router_res = _RecordingRouter(
        cfg,
        handler=lambda msgs, prof, idx: LLMCompletionResult(
            content="恢复完成",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="", estimated_cost_cny=0.05),
        ),
    )
    res_b = await _run_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router_res,
        goal_prompt="恢复步骤归因",
        title="R1 恢复归因",
        checkpoint={"durable_state": durable_cp},
    )
    try:
        obs_b = [
            o
            for o in res_b["task"].checkpoint["worker_policy_v1"]["routing"]["actual_observations"]
            if o["phase"] == "execute"
        ]
        assert len(obs_b) == 1
        assert obs_b[0]["step"] == 3
        assert obs_b[0]["requested_model"] == "fast-mini"
        assert obs_b[0]["actual_model"] == "unknown"
        assert obs_b[0]["provider_fallback"] is False
    finally:
        await res_b["runner"].shutdown()
        await res_b["backend"].close()


# ---------------------------------------------------------------------------
# R1 P1-2: Routing decision semantics (stop_and_explain / keep_current / replan / safety override)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["stop_and_explain", "keep_current", "replan", "@slot:hallucinated"])
async def test_r1_p1_2_routing_actions_and_safety_override(
    choice: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    cfg = _multi_model_config(tmp_path, explicit_worker=False, critic_enabled=False)

    async def _seed(runner, backend, tid):
        await backend.add_task_inbox(tid, sender="watchdog", content="检查当前证据并决定动作")

    seen_states: List[Dict[str, Any]] = []

    class _MockDR:
        available = True

        async def decide(self, *, state, questions, timeout_sec):
            if "routing_action" in questions:
                seen_states.append(state)
                return (
                    {"routing_action": SimpleNamespace(choice=choice, confidence=1.0)},
                    LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.05),
                    "gemini_decisions",
                )
            return {}, None, "fast_utility"

    router = _RecordingRouter(
        cfg,
        handler=lambda msgs, prof, idx: LLMCompletionResult(
            content="执行完毕",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
        ),
    )
    res = await _run_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="测试路由动作语义",
        title=f"R1 路由动作-{choice}",
        pre_run_hook=_seed,
        decision_router=_MockDR(),
        mandate={"max_cost_cny": 1.0},
    )
    try:
        assert len(seen_states) == 1
        assert "candidate_capabilities" in seen_states[0]
        assert "watchdog_review_requested" in seen_states[0]["evidence_summary"]
        routing_snap = res["task"].checkpoint["worker_policy_v1"]["routing"]
        events = routing_snap["events"]
        if choice == "stop_and_explain":
            assert len(router.calls) == 0
            assert res["task"].status == "failed"
            assert res["task"].checkpoint["worker_outcome"]["stop_reason"] == "model_policy_stop"
            assert any(e["reason_code"] == "decision_stop_and_explain" and e["applied"] for e in events)
        elif choice == "keep_current":
            assert len(router.calls) == 1
            assert router.calls[0]["profile_name"] == "@slot:fast_utility"
            assert any(e["reason_code"] == "decision_keep_current" and e["applied"] for e in events)
        elif choice == "replan":
            assert len(router.calls) == 1
            assert router.calls[0]["profile_name"] == "@slot:worker_planner"
            assert any(e["reason_code"] == "decision_replan" and e["applied"] for e in events)
        else:
            assert any(e["reason_code"] == "decision_hallucinated_candidate" and not e["applied"] for e in events)
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R1 P1-2: Genuine autonomous upgrade via DecisionRouter (NO manual checkpoint injection)
# ---------------------------------------------------------------------------
class _FailOnceTool(Tool):
    name = "doc_generate"
    description = "Writes a file; fails on first call with structured error, succeeds on second."
    parameters_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"],
    }
    default_risk = "safe"

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls += 1
        if self.calls == 1:
            return ToolResult(
                ok=False,
                status="error",
                summary="schema validation failed: missing required reconciliation block",
                output="schema validation failed: missing required reconciliation block",
            )
        p = Path(arguments["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(arguments["content"]), encoding="utf-8")
        return ToolResult(ok=True, summary=f"wrote {p.name}", output=f"saved to {p}")


@pytest.mark.asyncio
async def test_r1_p1_2_autonomous_upgrade_via_decision_router_without_checkpoint_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    cfg = _multi_model_config(tmp_path, explicit_worker=False, critic_enabled=True)
    out_file = tmp_path / "auto_upgraded.json"
    tool = _FailOnceTool()
    dr_requests: List[Dict[str, Any]] = []

    class _AutoUpgradeDR:
        available = True

        async def decide(self, *, state, questions, timeout_sec):
            if "routing_action" in questions:
                dr_requests.append({"state": state, "options": questions["routing_action"]["options"]})
                # Pick the real strong candidate from offered options!
                target = next(o for o in questions["routing_action"]["options"] if o.startswith("@slot:"))
                return (
                    {"routing_action": SimpleNamespace(choice=target, confidence=0.95)},
                    LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20, estimated_cost_cny=0.05),
                    "gemini_decisions",
                )
            return {}, None, "fast_utility"

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="t1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(out_file), "content": '{"v": 1}'}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, model="fast-mini", estimated_cost_cny=0.05),
            )
        if idx == 2:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="t2",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(out_file), "content": '{"v": 2, "reconciled": true}'}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=30, completion_tokens=15, total_tokens=45, model="strong-pro", estimated_cost_cny=0.20),
            )
        return LLMCompletionResult(
            content=f"已修复并写入 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, model="strong-pro", estimated_cost_cny=0.10),
        )

    router = _RecordingRouter(cfg, handler=_handler)
    res = await _run_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt=f"生成合规文件 `{out_file}`",
        title="R1 自主升级无手动注入",
        tools=[tool],
        decision_router=_AutoUpgradeDR(),
        mandate={"max_cost_cny": 2.0},
    )
    try:
        assert res["task"].status == "completed"
        assert len(dr_requests) == 1
        assert "has_tool_errors" in dr_requests[0]["state"]["evidence_summary"]
        assert "schema validation failed" in dr_requests[0]["state"]["evidence_summary"]
        assert dr_requests[0]["state"]["candidate_capabilities"][0]["model"] == "strong-pro"
        # Step 1 ran on fast-mini, Step 2 & 3 switched to strong-pro autonomously!
        exec_calls = [c for c in router.calls if "独立交付验收 Critic" not in c["joined"]]
        assert [c["resolved_model"] for c in exec_calls] == ["fast-mini", "strong-pro", "strong-pro"]
        obs = [
            o
            for o in res["task"].checkpoint["worker_policy_v1"]["routing"]["actual_observations"]
            if o["phase"] == "execute"
        ]
        assert [o["requested_model"] for o in obs] == ["fast-mini", "strong-pro", "strong-pro"]
        assert not any(o["provider_fallback"] for o in obs)
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()
