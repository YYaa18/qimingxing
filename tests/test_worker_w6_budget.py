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
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate
from brain.worker_stages import build_durable_checkpoint_snapshot
from brain.worker_stages.budget import TaskBudgetManager


def _budget_config(
    tmp_path: Path,
    *,
    plan_enabled: bool = False,
    critic_enabled: bool = True,
    telemetry_enabled: bool = False,
    timeout_sec: int = 300,
    local_exec: bool = False,
) -> AppConfig:
    providers = {
        "remote_prov": ProviderConfig(
            name="remote_prov",
            label="Remote",
            protocol="openai_compatible",
            base_url="https://remote.example.invalid/v1",
            api_key="sk-budget-secret-999999",
            auth_required=False,
            models=["remote-exec", "remote-plan", "remote-critic"],
        ),
        "local_prov": ProviderConfig(
            name="local_prov",
            label="Local",
            protocol="ollama",
            base_url="http://127.0.0.1:11434/v1",
            api_key="",
            auth_required=False,
            models=["local-model"],
        ),
    }
    exec_prof = (
        ProfileConfig(
            name="default_prof",
            label="Local",
            provider="ollama",
            provider_id="local_prov",
            model="local-model",
            base_url="http://127.0.0.1:11434/v1",
        )
        if local_exec
        else ProfileConfig(
            name="default_prof",
            label="Remote",
            provider="openai_compatible",
            provider_id="remote_prov",
            model="remote-exec",
            base_url="https://remote.example.invalid/v1",
            api_key="sk-budget-secret-999999",
        )
    )
    cfg = AppConfig(
        default_profile="default_prof",
        profiles={"default_prof": exec_prof},
        providers=providers,
        has_explicit_routing=not local_exec,
    )
    if not local_exec:
        cfg.model_routing.chat = SlotRouteConfig("remote_prov", "remote-exec")
        cfg.model_routing.worker = SlotRouteConfig("remote_prov", "remote-exec")
        cfg.model_routing.worker_planner = SlotRouteConfig("remote_prov", "remote-plan")
        cfg.model_routing.worker_critic = SlotRouteConfig("remote_prov", "remote-critic")
    cfg.background_tasks.plan_enabled = plan_enabled
    cfg.background_tasks.critic_enabled = critic_enabled
    cfg.background_tasks.watchdog_enabled = False
    cfg.background_tasks.timeout_sec = timeout_sec
    cfg.background_tasks.max_steps = 12
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.extraction.enabled = False
    cfg.tools.telemetry.enabled = telemetry_enabled
    cfg.wiki.enabled = False
    return cfg


class _FakeLookupTool(Tool):
    name = "web_search"
    description = "Simulated lookup"
    parameters_schema = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
    default_risk = "safe"

    def __init__(self) -> None:
        self.queries: List[str] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        q = str(arguments.get("query") or "")
        self.queries.append(q)
        return ToolResult(ok=True, output=f"fact:{q}", summary=f"已核实 {q}")


class _FakeWriteTool(Tool):
    name = "doc_generate"
    description = "Simulated writer"
    parameters_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"],
    }
    default_risk = "safe"

    def __init__(self) -> None:
        self.writes: List[str] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        p = Path(str(arguments["path"]))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(arguments.get("content") or ""), encoding="utf-8")
        self.writes.append(str(p))
        return ToolResult(ok=True, output=f"wrote {p.name}", summary=f"已写入 {p.name}")


class _ScriptedBudgetRouter(LLMRouter):
    def __init__(
        self,
        config: AppConfig,
        *,
        handler: Callable[[List[Dict[str, Any]], Optional[str], int], Any],
    ) -> None:
        super().__init__(config)
        self._handler = handler
        self.call_count = 0

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        self.call_count += 1
        res = self._handler(messages, profile_name, self.call_count)
        if asyncio.iscoroutine(res):
            return await res
        return res


async def _run_budget_task(
    *,
    tmp_path: Path,
    cfg: AppConfig,
    router: LLMRouter,
    goal_prompt: str,
    title: str = "W6测试",
    tools: Optional[Sequence[Tool]] = None,
    mandate: Optional[Dict[str, Any]] = None,
    checkpoint: Optional[Dict[str, Any]] = None,
    decision_router: Any = None,
    monotonic_fn: Optional[Callable[[], float]] = None,
    backend_override: Any = None,
    task_id: Optional[str] = None,
) -> Dict[str, Any]:
    backend = backend_override or create_memory_backend(cfg.memory)
    if backend_override is None:
        await backend.initialize()
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry(list(tools or [])),
        artifact_dir=tmp_path / "artifacts",
        decision_router=decision_router,
    )
    if monotonic_fn is not None:
        runner._monotonic_clock = monotonic_fn  # type: ignore[attr-defined]
    base_mandate = {
        "origin": "explicit_user",
        "allowed_packs": ["doc_office", "web_research"],
        "writable_paths": [str(tmp_path)],
        "max_steps": 12,
        "max_reworks": 1,
        "max_wall_seconds": cfg.background_tasks.timeout_sec,
        "max_cost_cny": 10.0,
    }
    if mandate:
        base_mandate.update(mandate)
    tid = task_id or f"w6_{int(time.time() * 1000)}_{abs(hash(title)) % 10000}"
    existing = await backend.get_background_task(tid)
    if existing is None:
        record = BackgroundTaskRecord(
            task_id=tid,
            title=title,
            goal_prompt=goal_prompt,
            source_session_id="sess_w6",
            status="queued",
            mandate=base_mandate,
            checkpoint=dict(checkpoint or {}),
        )
        await backend.add_background_task(record)
    else:
        record = existing
        record.mandate = base_mandate
        if checkpoint:
            cp = dict(record.checkpoint or {})
            cp.update(checkpoint)
            record.checkpoint = cp
        await backend.update_background_task(
            tid, status="queued", checkpoint=record.checkpoint
        )
    await runner._run_task(record, asyncio.Event())
    final_task = await backend.get_background_task(tid)
    usages = [
        u for u in await backend.list_usage_records(limit=100) if u.turn_id == tid
    ]
    return {"task": final_task, "usages": usages, "runner": runner, "backend": backend}


# ---------------------------------------------------------------------------
# B01: 计划、执行、模型决策、返工、两段复核分槽记账之和等于实际费用，每笔一次
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b01_phase_usage_ledger_exact_sum_without_double_counting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, plan_enabled=True, critic_enabled=True)
    critic_calls = {"n": 0}

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "规划器" in joined:
            return LLMCompletionResult(
                content=json.dumps(
                    {
                        "goal_summary": "完成分析",
                        "acceptance_criteria": ["结论准确"],
                        "milestones": [{"title": "分析"}, {"title": "交付"}],
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, estimated_cost_cny=0.10),
            )
        if "独立交付验收 Critic" in joined:
            critic_calls["n"] += 1
            if critic_calls["n"] == 1:
                return LLMCompletionResult(
                    content=json.dumps({"passed": False, "issues": ["缺少细节"]}),
                    usage=LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20, estimated_cost_cny=0.20),
                )
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20, estimated_cost_cny=0.25),
            )
        if "交付验收发现以下问题" in joined:
            return LLMCompletionResult(
                content="补充完整细节结论。",
                usage=LLMUsage(prompt_tokens=25, completion_tokens=10, total_tokens=35, estimated_cost_cny=0.30),
            )
        return LLMCompletionResult(
            content="初步分析结论。",
            usage=LLMUsage(prompt_tokens=30, completion_tokens=15, total_tokens=45, estimated_cost_cny=0.40),
        )

    router = _ScriptedBudgetRouter(cfg, handler=_handler)
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="完成深度分析并输出结论",
        title="B01 分槽对账",
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "completed"
        by_slot: Dict[str, float] = {}
        for u in res["usages"]:
            by_slot[u.slot] = by_slot.get(u.slot, 0.0) + float(u.estimated_cost_cny or 0.0)
        assert pytest.approx(by_slot.get("worker_plan", 0.0)) == 0.10
        assert pytest.approx(by_slot.get("worker_exec", 0.0)) == 0.40
        assert pytest.approx(by_slot.get("worker_rework", 0.0)) == 0.30
        assert pytest.approx(by_slot.get("worker_critic", 0.0)) == 0.45  # 0.20 + 0.25
        total_sql = sum(by_slot.values())
        assert pytest.approx(total_sql) == 1.25
        snap = task.checkpoint["worker_policy_v1"]["budget"]
        assert pytest.approx(snap["spent_cny"]) == 1.25
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# B02: 零预算本地执行配远程决策禁收费链；全本地允许
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b02_zero_budget_blocks_remote_chain_allows_all_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, local_exec=True, critic_enabled=True)
    remote_dr = SimpleNamespace(
        available=True,
        profile=ProfileConfig(
            name="remote_dec",
            label="Remote Dec",
            provider="openai_compatible",
            provider_id="remote_prov",
            model="gemini-decision-2",
            base_url="https://generativelanguage.googleapis.com",
        ),
        decide=lambda **kw: (_ for _ in ()).throw(AssertionError("remote decision must not be called")),
    )
    router = _ScriptedBudgetRouter(
        cfg,
        handler=lambda msgs, prof, idx: (
            LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.0),
            )
            if "独立交付验收 Critic" in "\n".join(str(m.get("content") or "") for m in msgs)
            else LLMCompletionResult(
                content="本地模型回答完成。",
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.0),
            )
        ),
    )
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="零预算本地执行测试",
        title="B02 零预算全本地",
        mandate={"max_cost_cny": 0.0},
        decision_router=remote_dr,
    )
    try:
        assert res["task"] is not None and res["task"].status == "completed"
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# B03: 规划/执行/返工共用同一虚拟时钟，超限不发下一次模型请求
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b03_unified_monotonic_clock_stops_after_deadline_without_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, plan_enabled=True, critic_enabled=True, timeout_sec=60)
    fake_clock = {"t": 1000.0}

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "规划器" in joined:
            # Planning consumes 65s (> 60s total budget!)
            fake_clock["t"] += 65.0
            return LLMCompletionResult(
                content=json.dumps({"goal_summary": "x", "acceptance_criteria": ["y"], "milestones": [{"title": "m1"}]}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.05),
            )
        raise AssertionError("Executor must NOT be called after unified deadline expired during planning!")

    router = _ScriptedBudgetRouter(cfg, handler=_handler)
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="统一时钟超时测试",
        title="B03 统一时钟",
        mandate={"max_wall_seconds": 60},
        monotonic_fn=lambda: fake_clock["t"],
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "failed"
        assert task.checkpoint["worker_outcome"]["stop_reason"] == "timeout"
        assert router.call_count == 1  # only planning ran; executor NEVER called!
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# B04: 剩 0 步不因最小值钳制多跑一步；返工共享剩余步数
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b04_zero_remaining_steps_runs_zero_calls_and_rework_shares_step_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, plan_enabled=False, critic_enabled=True)
    router = _ScriptedBudgetRouter(
        cfg,
        handler=lambda msgs, prof, idx: (_ for _ in ()).throw(
            AssertionError("Executor must NOT be called when 0 steps remain!")
        ),
    )
    # Restore checkpoint where 4/4 steps are already used -> 0 steps remain
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="零剩余步数测试",
        title="B04 零剩余步数",
        mandate={"max_steps": 4},
        checkpoint={"worker_policy_v1": {"budget": {"used_steps": 4}}},
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "failed"
        assert task.checkpoint["worker_outcome"]["stop_reason"] == "max_steps"
        assert router.call_count == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# B05: 7/10 预算耗尽保留部分成果；授权续跑增量额度后仅处理剩余 3 家，不重置旧费用
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b05_partial_then_authorized_continuation_grant_completes_remaining_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    lookup = _FakeLookupTool()
    writer = _FakeWriteTool()
    csv_path = tmp_path / "companies.csv"
    tid = "w6_b05_cont"

    # Run 1: verifies 7 companies + writes partial table, exhausts 0.50 CNY budget
    def _run1_handler(msgs, prof, idx):
        if idx <= 7:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"q_{idx}",
                        name="web_search",
                        arguments_json=json.dumps({"query": f"公司{idx}"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, estimated_cost_cny=0.06),
            )
        return LLMCompletionResult(
            content="",
            tool_calls=[
                ToolCallRequest(
                    id="w_partial",
                    name="doc_generate",
                    arguments_json=json.dumps(
                        {"path": str(csv_path), "content": "name\n" + "\n".join(f"公司{i}" for i in range(1, 8)) + "\n"}
                    ),
                )
            ],
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, estimated_cost_cny=0.10),
        )

    res1 = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=_ScriptedBudgetRouter(cfg, handler=_run1_handler),
        goal_prompt="调研 10 家公司",
        title="B05 首轮",
        tools=[lookup, writer],
        mandate={"max_cost_cny": 0.50, "max_steps": 15},
        backend_override=backend,
        task_id=tid,
    )
    try:
        t1 = res1["task"]
        assert t1 is not None and t1.status == "failed"
        assert t1.checkpoint["worker_outcome"]["kind"] == "partial"
        assert csv_path.is_file()
        spent_run1 = t1.checkpoint["worker_policy_v1"]["budget"]["spent_cny"]
        assert spent_run1 >= 0.50

        # Run 2: explicit user continuation_grant adds +1.00 CNY and +10 steps (does NOT reset spent_run1!)
        def _run2_handler(msgs, prof, idx):
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            if "独立交付验收 Critic" in joined:
                return LLMCompletionResult(
                    content=json.dumps({"passed": True, "issues": []}),
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.05),
                )
            if idx <= 3:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"q_rem_{idx}",
                            name="web_search",
                            arguments_json=json.dumps({"query": f"公司{7 + idx}"}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, estimated_cost_cny=0.05),
                )
            return LLMCompletionResult(
                content="已补齐剩余 3 家公司，全部 10 家调研完成。",
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, estimated_cost_cny=0.05),
            )

        res2 = await _run_budget_task(
            tmp_path=tmp_path,
            cfg=cfg,
            router=_ScriptedBudgetRouter(cfg, handler=_run2_handler),
            goal_prompt="调研 10 家公司",
            title="B05 续跑",
            tools=[lookup, writer],
            mandate={"max_cost_cny": 0.50, "max_steps": 15},
            checkpoint={
                "continuation_grant": {
                    "authorized": True,
                    "additional_cost_cny": 1.00,
                    "additional_steps": 10,
                }
            },
            backend_override=backend,
            task_id=tid,
        )
        t2 = res2["task"]
        assert t2 is not None and t2.status == "completed"
        assert lookup.queries == [f"公司{i}" for i in range(1, 11)]  # only 3 remaining queried in run 2!
        snap2 = t2.checkpoint["worker_policy_v1"]["budget"]
        assert snap2["spent_cny"] > spent_run1  # prior spend NOT reset!
        assert snap2["continuation_grants_applied"] == 1
        await res2["runner"].shutdown()
    finally:
        await res1["runner"].shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# B07: 两个并发申请争用最后一份额度 + 取消释放 + 超时未知回执
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b07_concurrent_reservations_approve_only_one_and_track_unconfirmed() -> None:
    bm = TaskBudgetManager(
        mandate=WorkerMandate(max_cost_cny=1.0),
        max_steps=10,
        timeout_sec=120,
        mode="adaptive",
    )
    bm.start_execution_clock()
    # Two concurrent callers each request 0.60 CNY out of 1.00 CNY -> ONLY ONE approved!
    r1, r2 = await asyncio.gather(
        bm.reserve(0.60, label="sub_a", slot="worker"),
        bm.reserve(0.60, label="sub_b", slot="worker"),
    )
    approved = [r for r in (r1, r2) if r is not None]
    denied = [r for r in (r1, r2) if r is None]
    assert len(approved) == 1 and len(denied) == 1

    # Confirm usage -> never rolled back
    await bm.settle(
        approved[0].reservation_id,
        usage=LLMUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70, estimated_cost_cny=0.55),
        slot="worker",
    )
    assert pytest.approx(bm.spent_cny()) == 0.55
    assert pytest.approx(bm.reserved_cny()) == 0.0

    # Reserve remaining 0.40, then cancel -> released cleanly
    r3 = await bm.reserve(0.40, label="sub_c", slot="worker")
    assert r3 is not None
    await bm.release(r3.reservation_id)
    assert pytest.approx(bm.reserved_cny()) == 0.0

    # Reserve 0.40, then timeout with unknown outcome -> tracked separately in unconfirmed_calls
    r4 = await bm.reserve(0.40, label="sub_d", slot="worker")
    assert r4 is not None
    await bm.settle(r4.reservation_id, usage=None, unknown_outcome=True)
    assert bm.unconfirmed_calls == 1
    assert pytest.approx(bm.spent_cny()) == 0.55  # confirmed spend unchanged, unknown not fabricated


# ---------------------------------------------------------------------------
# B08: 恢复前已花费用先于规划载入，不重复入 SQLite 账本
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b08_early_restore_blocks_planning_and_does_not_duplicate_historical_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, plan_enabled=True, critic_enabled=True)
    durable = build_durable_checkpoint_snapshot(
        next_step=2,
        working_messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "恢复任务"},
        ],
        usages=[
            LLMUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150, estimated_cost_cny=0.80, slot="worker_exec")
        ],
    )
    router = _ScriptedBudgetRouter(
        cfg,
        handler=lambda msgs, prof, idx: (_ for _ in ()).throw(
            AssertionError("Neither planner nor executor should be called when restored spend >= limit!")
        ),
    )
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="恢复后测试早加载预算",
        title="B08 早恢复不重记",
        mandate={"max_cost_cny": 0.50},  # restored 0.80 >= 0.50 -> blocks planning AND execution!
        checkpoint={"durable_state": durable},
    )
    try:
        assert router.call_count == 0
        assert res["task"].status == "failed"
        assert res["task"].checkpoint["worker_outcome"]["stop_reason"] == "budget_exceeded"
        # Historical 0.80 was NOT re-inserted as a new SQLite usage row!
        assert len(res["usages"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# B09: 无报价与回执高于估算 -> 标记未知费用与超额，停止后续收费调用
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b09_unknown_pricing_and_cost_overrun_recorded_honestly() -> None:
    bm = TaskBudgetManager(
        mandate=WorkerMandate(max_cost_cny=0.50),
        max_steps=10,
        timeout_sec=120,
        mode="adaptive",
    )
    bm.start_execution_clock()
    remote_prof = ProfileConfig(
        name="rem",
        label="Rem",
        provider="openai_compatible",
        provider_id="remote_prov",
        model="unpriced-model",
        base_url="https://remote.example.invalid/v1",
    )
    # 1) Unpriced remote model returns tokens > 0 with estimated_cost_cny == 0.0 -> marked has_unknown_cost!
    bm.record_usage(
        LLMUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150, estimated_cost_cny=0.0),
        slot="worker",
        profile=remote_prof,
    )
    assert bm.has_unknown_cost is True
    assert bm.unknown_cost_calls == 1

    # 2) Actual cost exceeds limit (0.75 > 0.50) -> overrun recorded & subsequent billable call rejected!
    bm.record_usage(
        LLMUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150, estimated_cost_cny=0.75),
        slot="worker",
        profile=remote_prof,
    )
    assert pytest.approx(bm.cost_overrun_cny) == 0.25
    assert bm.budget_rejection(profile=remote_prof) is not None


# ---------------------------------------------------------------------------
# B10: Trace 关闭 + 检查点并发更新 + 无旧字段回滚
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b10_trace_off_and_concurrent_checkpoint_preserves_policy_and_other_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, telemetry_enabled=False, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    orig_update = backend.update_background_task
    injected = {"done": False}

    async def _inject_concurrent(task_id: str, **kwargs: Any) -> Any:
        res = await orig_update(task_id, **kwargs)
        if not injected["done"] and kwargs.get("status") == "running":
            injected["done"] = True
            cur = await backend.get_background_task(task_id)
            cp = dict((cur.checkpoint if cur else {}) or {})
            cp["external_concurrent_key"] = "must_survive"
            await orig_update(task_id, checkpoint=cp)
        return res

    backend.update_background_task = _inject_concurrent  # type: ignore[method-assign]
    router = _ScriptedBudgetRouter(
        cfg,
        handler=lambda msgs, prof, idx: (
            LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.05),
            )
            if "独立交付验收 Critic" in "\n".join(str(m.get("content") or "") for m in msgs)
            else LLMCompletionResult(
                content="完成。",
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.05),
            )
        ),
    )
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="并发检查点保留测试",
        title="B10 并发保留",
        backend_override=backend,
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "completed"
        assert task.checkpoint.get("external_concurrent_key") == "must_survive"
        assert "worker_policy_v1" in task.checkpoint
        assert pytest.approx(task.checkpoint["worker_policy_v1"]["budget"]["spent_cny"]) == 0.10
    finally:
        await res["runner"].shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# B06: 末段刚好用尽且完整验收通过允许成功，费用不丢不重
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b06_last_segment_exact_budget_completes_and_preserves_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")

    cfg = _budget_config(tmp_path, critic_enabled=True)
    cfg.profiles["default_prof"].context_window = 4096  # type: ignore[attr-defined]
    # Also ensure remote-critic slot profile has context_window=4096 via router override
    orig_get_profile = LLMRouter.get_profile

    class _TwoSegRouter(_ScriptedBudgetRouter):
        def get_profile(self, name=None):
            p = orig_get_profile(self, name)
            p.context_window = 4096  # type: ignore[attr-defined]
            return p

    router = _TwoSegRouter(
        cfg,
        handler=lambda msgs, prof, idx: (
            LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=30, completion_tokens=10, total_tokens=40, estimated_cost_cny=0.50),
            )
            if "独立交付验收 Critic" in "\n".join(str(m.get("content") or "") for m in msgs)
            else LLMCompletionResult(
                content="完成全部两段交付。",
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.0),
            )
        ),
    )
    long_goal = "请核验完整需求：" + ("详细验收条款说明。" * 800)  # 2 segments -> 0.50 + 0.50 = 1.00 exact!
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt=long_goal,
        title="B06 末段恰好耗尽",
        mandate={"max_cost_cny": 1.00},
    )
    try:
        task = res["task"]
        assert task is not None and task.status == "completed"
        critic_rows = [u for u in res["usages"] if u.slot == "worker_critic"]
        assert len(critic_rows) == 2
        assert pytest.approx(sum(float(u.estimated_cost_cny or 0.0) for u in critic_rows)) == 1.00
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R1 P0-1: Continuation grant strict type/source validation & idempotency
# ---------------------------------------------------------------------------
def test_r1_p0_1_continuation_grant_strict_validation_and_idempotency() -> None:
    bm = TaskBudgetManager(
        mandate=WorkerMandate(max_cost_cny=1.0, max_steps=3),
        max_steps=3,
        timeout_sec=60,
        mode="adaptive",
    )
    # Invalid authorized types, invalid numeric values, and untrusted source must ALL be rejected
    bad_grants = [
        {"authorized": "false", "additional_cost_cny": 2.0},
        {"authorized": "true", "additional_cost_cny": 2.0},
        {"authorized": 1, "additional_cost_cny": 2.0},
        {"authorized": False, "additional_cost_cny": 2.0},
        {"authorized": True, "additional_cost_cny": float("inf")},
        {"authorized": True, "additional_cost_cny": float("nan")},
        {"authorized": True, "additional_cost_cny": -1.0},
        {"authorized": True, "additional_cost_cny": "2.0"},
        {"authorized": True, "additional_steps": True},
        {"authorized": True, "additional_cost_cny": 2.0, "source": "worker"},
    ]
    for g in bad_grants:
        assert bm.apply_continuation_grant(g) is False
    assert bm.max_cost_cny == pytest.approx(1.0)
    assert bm.continuation_grants_applied == 0

    # Valid grant applied once; repeated restore with same grant must NOT double-apply
    valid = {"authorized": True, "additional_cost_cny": 2.0, "source": "user", "grant_id": "g_001"}
    cp = {"continuation_grant": valid}
    bm.restore_from_checkpoint(cp)
    assert bm.max_cost_cny == pytest.approx(3.0)
    assert bm.continuation_grants_applied == 1
    # Second restore on same manager
    bm.restore_from_checkpoint(cp)
    assert bm.max_cost_cny == pytest.approx(3.0)
    # Cross-run restore with persisted worker_policy_v1 snapshot + original mandate
    cp_round2 = {
        "continuation_grant": valid,
        "worker_policy_v1": {"budget": bm.to_snapshot(phase="terminal")},
    }
    bm2 = TaskBudgetManager(
        mandate=WorkerMandate(max_cost_cny=1.0, max_steps=3),
        max_steps=3,
        timeout_sec=60,
        mode="adaptive",
    )
    bm2.restore_from_checkpoint(cp_round2)
    assert bm2.max_cost_cny == pytest.approx(3.0)
    assert bm2.continuation_grants_applied == 1


# ---------------------------------------------------------------------------
# R1 P0-2: Conflicting ledgers (forward + reverse) never underestimate or double-sum
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["durable_higher", "snapshot_higher"])
async def test_r1_p0_2_ledger_conflict_forward_and_reverse(
    direction: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    cfg = _budget_config(tmp_path, critic_enabled=False)

    def _mk_ledger(costs: List[float]):
        return build_durable_checkpoint_snapshot(
            next_step=3,
            working_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "查询"}],
            usages=[
                LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=c, slot="worker_exec")
                for c in costs
            ],
        )

    if direction == "durable_higher":
        cp = {
            "durable_state": _mk_ledger([1.0]),
            "worker_policy_v1": {"budget": {"usage_ledger": _mk_ledger([0.1, 0.1])["usage_ledger"], "spent_cny": 0.2}},
        }
    else:
        cp = {
            "durable_state": _mk_ledger([0.1, 0.1]),
            "worker_policy_v1": {"budget": {"usage_ledger": _mk_ledger([1.0])["usage_ledger"], "spent_cny": 1.0}},
        }

    router = _ScriptedBudgetRouter(cfg, handler=lambda msgs, prof, idx: LLMCompletionResult(content="不应调用"))
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="账本冲突测试",
        title=f"R1 冲突-{direction}",
        mandate={"max_cost_cny": 1.0, "max_steps": 5},
        checkpoint=cp,
    )
    try:
        assert router.call_count == 0
        snap = res["task"].checkpoint["worker_policy_v1"]["budget"]
        assert snap["spent_cny"] == pytest.approx(1.0)
        assert snap["ledger_conflict"] is True
        # Historical usages must NOT be re-inserted into SQLite
        assert len(res["usages"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R1 P0-3: Timeout / Error / Cancel interruptions never drop confirmed step-1 usage
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("failure_kind", ["timeout", "error", "cancel"])
async def test_r1_p0_3_interrupted_usage_persisted_and_visible_on_resume(
    failure_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    cfg = _budget_config(tmp_path, critic_enabled=False)
    tool = _FakeLookupTool()

    def _handler(msgs, prof, idx):
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="q1",
                        name="web_search",
                        arguments_json=json.dumps({"query": "item1"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=0.20, slot="worker_exec"),
            )
        if failure_kind == "timeout":
            raise asyncio.TimeoutError()
        if failure_kind == "cancel":
            raise asyncio.CancelledError("user_cancel")
        raise RuntimeError("simulated_crash")

    router = _ScriptedBudgetRouter(cfg, handler=_handler)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    tid = f"w6_r1_interrupt_{failure_kind}"
    res = None
    try:
        try:
            res = await _run_budget_task(
                tmp_path=tmp_path,
                cfg=cfg,
                router=router,
                tools=[tool],
                goal_prompt="中断记账测试",
                title=f"R1 中断-{failure_kind}",
                mandate={"max_cost_cny": 1.0, "max_steps": 5},
                backend_override=backend,
                task_id=tid,
            )
        except asyncio.CancelledError:
            assert failure_kind == "cancel"
        usages_rows = await backend.list_usage_records()
        task = await backend.get_background_task(tid)
        paid = sum(float(u.estimated_cost_cny or 0.0) for u in usages_rows)
        assert paid == pytest.approx(0.20)
        assert task is not None
        snap = task.checkpoint["worker_policy_v1"]["budget"]
        assert snap["spent_cny"] == pytest.approx(0.20)
    finally:
        if res is not None:
            await res["runner"].shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R1 P0-4: Remaining steps strictly enforced on resume (policy / legacy / durable)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("source_kind", ["policy_used", "legacy_step", "durable_next"])
async def test_r1_p0_4_resumed_remaining_steps_enforced(
    source_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    cfg = _budget_config(tmp_path, critic_enabled=False)
    tool = _FakeLookupTool()

    if source_kind == "policy_used":
        cp: Dict[str, Any] = {"worker_policy_v1": {"budget": {"used_steps": 2}}}
    elif source_kind == "legacy_step":
        cp = {"step": 2}
    else:
        cp = {
            "durable_state": build_durable_checkpoint_snapshot(
                next_step=3,
                working_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "继续查询"}],
                usages=[],
            )
        }

    def _handler(msgs, prof, idx):
        if idx <= 3:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"q{idx}",
                        name="web_search",
                        arguments_json=json.dumps({"query": f"item{idx}"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=0.10, slot="worker_exec"),
            )
        return LLMCompletionResult(content="完成", usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.10))

    router = _ScriptedBudgetRouter(cfg, handler=_handler)
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[tool],
        goal_prompt="剩余1步限制测试",
        title=f"R1 剩余步数-{source_kind}",
        mandate={"max_cost_cny": 1.0, "max_steps": 3},
        checkpoint=cp,
    )
    try:
        assert len(tool.queries) == 1
        assert router.call_count > 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R2 P0-1: Cumulative spent floor constrains planning and every execution step
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["floor_plan", "floor_partial", "floor_exact"])
async def test_r2_p0_1_floor_constrains_planning_and_step_execution(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    cfg = _budget_config(tmp_path, critic_enabled=False, plan_enabled=(case == "floor_plan"))
    tool = _FakeLookupTool()
    ledger_cost = 0.8 if case == "floor_exact" else 0.2
    spent_wm = 1.0 if case == "floor_plan" else 0.8
    snap = build_durable_checkpoint_snapshot(
        next_step=2,
        working_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "查询"}],
        usages=[LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=ledger_cost, slot="worker_exec")],
    )
    cp = {"worker_policy_v1": {"budget": {"spent_cny": spent_wm, "usage_ledger": snap["usage_ledger"]}}}

    def _handler(msgs, prof, idx):
        if idx <= 3:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id=f"q{idx}", name="web_search", arguments_json=json.dumps({"query": f"item{idx}"}))],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=0.20, slot="worker_exec"),
            )
        return LLMCompletionResult(content="完成", usage=LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=0.20, slot="worker_exec"))

    router = _ScriptedBudgetRouter(cfg, handler=_handler)
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[tool],
        goal_prompt="下界约束全部阶段测试",
        title=f"R2 P0-1 {case}",
        mandate={"max_cost_cny": 1.0, "max_steps": 6},
        checkpoint=cp,
    )
    try:
        paid = sum(float(u.estimated_cost_cny or 0.0) for u in res["usages"])
        b = res["task"].checkpoint["worker_policy_v1"]["budget"]
        if case == "floor_plan":
            assert router.call_count == 0
            assert paid == pytest.approx(0.0)
            assert b["spent_cny"] == pytest.approx(1.0)
        else:
            assert router.call_count == 1
            assert paid == pytest.approx(0.20)
            assert b["spent_cny"] == pytest.approx(1.0)
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R2 P0-2: Same-amount same-length divergent ledgers detected without blind summing
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["same", "prefix", "separate_tight", "separate_generous"])
async def test_r2_p0_2_ledger_reconciliation_same_prefix_and_separate(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    cfg = _budget_config(tmp_path, critic_enabled=False)
    tool = _FakeLookupTool()

    def _u(cost: float, slot: str = "worker_exec") -> LLMUsage:
        return LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=cost, slot=slot, model="mini")

    def _mk(*rows: LLMUsage):
        return build_durable_checkpoint_snapshot(
            next_step=2,
            working_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "查询"}],
            usages=list(rows),
        )

    is_sep = case.startswith("separate")
    durable = _mk(_u(0.6), _u(0.2)) if case == "prefix" else _mk(_u(0.6, "worker_exec"))
    snap_rows = _mk(_u(0.6, "worker_planner" if is_sep else "worker_exec"))["usage_ledger"]
    cp = {
        "durable_state": durable,
        "worker_policy_v1": {"budget": {"spent_cny": 0.6, "usage_ledger": snap_rows}},
    }

    def _handler(msgs, prof, idx):
        if idx <= 3:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id=f"q{idx}", name="web_search", arguments_json=json.dumps({"query": f"item{idx}"}))],
                usage=_u(0.2),
            )
        return LLMCompletionResult(content="完成", usage=_u(0.2))

    router = _ScriptedBudgetRouter(cfg, handler=_handler)
    max_cost = 2.0 if case == "separate_generous" else 1.0
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[tool],
        goal_prompt="多源账本对账测试",
        title=f"R2 P0-2 {case}",
        mandate={"max_cost_cny": max_cost, "max_steps": 6},
        checkpoint=cp,
    )
    try:
        paid = sum(float(u.estimated_cost_cny or 0.0) for u in res["usages"])
        b = res["task"].checkpoint["worker_policy_v1"]["budget"]
        if case == "same":
            assert b["ledger_conflict"] is False
            assert router.call_count == 2 and paid == pytest.approx(0.40)
        elif case == "prefix":
            assert b["ledger_conflict"] is False
            assert router.call_count == 1 and paid == pytest.approx(0.20)
        elif case == "separate_tight":
            assert b["ledger_conflict"] is True
            assert b["spent_cny"] == pytest.approx(0.60)  # NOT blindly summed to 1.20
            assert router.call_count == 0 and paid == pytest.approx(0.0)
        else:
            # Generous limit (2.0 > worst-case 1.2) must NOT block unnecessarily!
            assert b["ledger_conflict"] is True
            assert router.call_count > 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R2 P0-3: Unconfirmed / receiptless / conflicting terminal commits keep exact SQLite ledger
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["single_unconfirmed", "two_unconfirmed", "receiptless_committed", "conflict_cancelled"])
async def test_r2_p0_3_terminal_commit_edge_cases_keep_exact_sqlite_ledger(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    cfg = _budget_config(tmp_path, critic_enabled=False)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    orig_update = backend.update_background_task

    async def _patched_update(*args, **kwargs):
        if kwargs.get("status") in ("failed", "completed", "cancelled"):
            if mode in ("single_unconfirmed", "two_unconfirmed"):
                return None
            if mode == "receiptless_committed":
                await orig_update(*args, **kwargs)
                return None
            if mode == "conflict_cancelled":
                kwargs["status"] = "cancelled"
                return await orig_update(*args, **kwargs)
        return await orig_update(*args, **kwargs)

    monkeypatch.setattr(backend, "update_background_task", _patched_update)

    def _handler(msgs, prof, idx):
        if mode == "single_unconfirmed":
            return LLMCompletionResult(
                content="单步完成",
                usage=LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=0.10),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="aa", name="web_search", arguments_json='{"query":"a"}')],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=0.10),
            )
        return LLMCompletionResult(
            content="两步完成",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=0.20),
        )

    router = _ScriptedBudgetRouter(cfg, handler=_handler)
    tid = f"r2_p0_3_{mode}"
    res = await _run_budget_task(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[_FakeLookupTool()],
        goal_prompt="终态异常记账测试",
        title=f"R2 P0-3 {mode}",
        backend_override=backend,
        task_id=tid,
    )
    try:
        costs = sorted(float(u.estimated_cost_cny or 0.0) for u in res["usages"])
        if mode == "single_unconfirmed":
            assert costs == pytest.approx([0.10])
        else:
            assert costs == pytest.approx([0.10, 0.20])
    finally:
        await res["runner"].shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R2 P0-4: Continuation grant idempotency (numeric normalization, effective mandate, tighten, wall, new ID)
# ---------------------------------------------------------------------------
def test_r2_p0_4_continuation_grant_idempotency_and_user_tightening() -> None:
    # 1) Numeric equivalence without grant_id: 2.0 vs 2
    g_float = {"authorized": True, "source": "user", "additional_cost_cny": 2.0, "additional_steps": 2, "additional_wall_seconds": 60.0}
    m1 = TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=1.0, max_steps=6), max_steps=6, timeout_sec=300, mode="adaptive")
    m1.restore_from_checkpoint({"continuation_grant": g_float})
    assert (m1.max_cost_cny, m1.max_steps, m1.max_wall_seconds) == (3.0, 8, 360.0)

    g_int = {"authorized": True, "source": "user", "additional_cost_cny": 2, "additional_steps": 2, "additional_wall_seconds": 60}
    m_num = TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=1.0, max_steps=6), max_steps=6, timeout_sec=300, mode="adaptive")
    m_num.restore_from_checkpoint({"continuation_grant": g_int, "worker_policy_v1": {"budget": m1.to_snapshot()}})
    assert (m_num.max_cost_cny, m_num.max_steps, m_num.max_wall_seconds) == (3.0, 8, 360.0)

    # 2) Already-effective mandate + same grant_id + snapshot (must NOT double-add to 5.0/10)
    g1 = {"authorized": True, "source": "user", "grant_id": "g1", "additional_cost_cny": 2.0, "additional_steps": 2, "additional_wall_seconds": 60.0}
    m_eff0 = TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=1.0, max_steps=6), max_steps=6, timeout_sec=300, mode="adaptive")
    m_eff0.restore_from_checkpoint({"continuation_grant": g1})
    snap1 = m_eff0.to_snapshot()

    m_eff1 = TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=3.0, max_steps=8), max_steps=8, timeout_sec=360, mode="adaptive")
    m_eff1.restore_from_checkpoint({"continuation_grant": g1, "worker_policy_v1": {"budget": snap1}})
    assert (m_eff1.max_cost_cny, m_eff1.max_steps, m_eff1.max_wall_seconds) == (3.0, 8, 360.0)

    # 3) User tightened ceiling between runs (must respect tightened 2.0 / 7 / 320, not re-inflate to 3.0 / 8 / 360)
    m_tight = TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=2.0, max_steps=7), max_steps=7, timeout_sec=320, mode="adaptive")
    m_tight.restore_from_checkpoint({"continuation_grant": g1, "worker_policy_v1": {"budget": snap1}})
    assert (m_tight.max_cost_cny, m_tight.max_steps, m_tight.max_wall_seconds) == (2.0, 7, 320.0)

    # 4) Different legitimate grant_id with same amount DOES apply incrementally
    g2 = {"authorized": True, "source": "user", "grant_id": "g2", "additional_cost_cny": 2.0, "additional_steps": 2, "additional_wall_seconds": 60.0}
    m_g2 = TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=3.0, max_steps=8), max_steps=8, timeout_sec=360, mode="adaptive")
    m_g2.restore_from_checkpoint({"continuation_grant": g2, "worker_policy_v1": {"budget": snap1}})
    assert (m_g2.max_cost_cny, m_g2.max_steps, m_g2.max_wall_seconds) == (5.0, 10, 420.0)
    assert m_g2.continuation_grants_applied == 2


# ---------------------------------------------------------------------------
# R3 P0: Unresolved ledger conflict persists across repeated requeues & tracks new spend after grant
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["conflict", "conflict_reverse", "partial_overlap"])
async def test_r3_p0_unresolved_conflict_persists_across_requeues_and_tracks_grant_spend(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    cfg = _budget_config(tmp_path, critic_enabled=False)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    def _u(cost: float, slot: str) -> LLMUsage:
        return LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20, estimated_cost_cny=cost, slot=slot, model="mini")

    def _mk(*rows: LLMUsage):
        return build_durable_checkpoint_snapshot(
            next_step=2,
            working_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "查询"}],
            usages=list(rows),
        )

    a = _u(0.6, "worker_exec")
    b = _u(0.6, "worker_planner")
    c = _u(0.4, "decision")
    if case == "conflict":
        d, s, limit_cny, exp_spent, exp_ub = [a], [b], 1.0, 0.6, 1.2
    elif case == "conflict_reverse":
        d, s, limit_cny, exp_spent, exp_ub = [b], [a], 1.0, 0.6, 1.2
    else:
        d, s, limit_cny, exp_spent, exp_ub = [c, a], [c, b], 1.4, 1.0, 1.6

    cp = {
        "durable_state": _mk(*d),
        "worker_policy_v1": {
            "budget": {
                "spent_cny": sum(x.estimated_cost_cny for x in s),
                "usage_ledger": _mk(*s)["usage_ledger"],
            }
        },
    }

    def _handler(msgs, prof, idx):
        return LLMCompletionResult(content="已处理", usage=_u(0.4, "worker_exec"))

    tid = f"r3_p0_{case}"
    try:
        for round_idx in range(3):
            router = _ScriptedBudgetRouter(cfg, handler=_handler)
            res = await _run_budget_task(
                tmp_path=tmp_path,
                cfg=cfg,
                router=router,
                tools=[_FakeLookupTool()],
                goal_prompt="多轮恢复冲突持久化测试",
                title=f"R3 P0 {case}",
                backend_override=backend,
                task_id=tid,
                mandate={"max_cost_cny": limit_cny},
                checkpoint=cp if round_idx == 0 else None,
            )
            await res["runner"].shutdown()
            snap = res["task"].checkpoint["worker_policy_v1"]["budget"]
            assert router.call_count == 0
            assert snap["ledger_conflict"] is True
            assert snap["spent_cny"] == pytest.approx(exp_spent)
            assert snap["conflict_upper_bound_cny"] == pytest.approx(exp_ub)
            assert snap["conflict_basis"]
            assert len(res["usages"]) == 0

        # Round 4: explicit user continuation grant (+1.0) allows 1 call (0.40) and tracks new spend without double counting
        cur_task = await backend.get_background_task(tid)
        assert cur_task is not None
        grant_cp = dict(cur_task.checkpoint or {})
        grant_cp["continuation_grant"] = {
            "authorized": True,
            "source": "user",
            "grant_id": f"g_r3_{case}",
            "additional_cost_cny": 1.0,
        }
        router4 = _ScriptedBudgetRouter(cfg, handler=_handler)
        res4 = await _run_budget_task(
            tmp_path=tmp_path,
            cfg=cfg,
            router=router4,
            tools=[_FakeLookupTool()],
            goal_prompt="授权后冲突继续记账",
            title=f"R3 P0 grant {case}",
            backend_override=backend,
            task_id=tid,
            mandate={"max_cost_cny": limit_cny},
            checkpoint=grant_cp,
        )
        await res4["runner"].shutdown()
        snap4 = res4["task"].checkpoint["worker_policy_v1"]["budget"]
        assert router4.call_count == 1
        assert snap4["ledger_conflict"] is True
        assert snap4["spent_cny"] == pytest.approx(exp_spent + 0.4)
        assert snap4["conflict_upper_bound_cny"] == pytest.approx(exp_ub + 0.4)
        assert [float(u.estimated_cost_cny or 0.0) for u in res4["usages"]] == pytest.approx([0.4])
    finally:
        await backend.close()


# ---------------------------------------------------------------------------
# R3 P1: Post-tighten continuation grants persist across baseline, effective, and re-tighten restores
# ---------------------------------------------------------------------------
def test_r3_p1_post_tighten_grant_persists_across_base_effective_and_retighten() -> None:
    def _restore(limits: tuple[float, int, int], gid: str, prev: Dict[str, Any]) -> Dict[str, Any]:
        cost, steps, wall = limits
        m = TaskBudgetManager(
            mandate=WorkerMandate(max_cost_cny=cost, max_steps=steps),
            max_steps=steps,
            timeout_sec=wall,
            mode="adaptive",
        )
        m.restore_from_checkpoint(
            {
                "worker_policy_v1": {"budget": prev},
                "continuation_grant": {
                    "authorized": True,
                    "source": "user",
                    "grant_id": gid,
                    "additional_cost_cny": 2.0,
                    "additional_steps": 2,
                    "additional_wall_seconds": 60,
                },
            }
        )
        return m.to_snapshot()

    def _lims(snap: Dict[str, Any]) -> tuple[float, int, float]:
        return (snap["max_cost_cny"], snap["max_steps"], snap["max_wall_seconds"])

    # 1) Initial (1, 6, 300) + g1 -> (3, 8, 360)
    s1 = _restore((1.0, 6, 300), "g1", {})
    assert _lims(s1) == (3.0, 8, 360.0)

    # 2) User tightens to (2, 7, 320) with g1 still present -> (2, 7, 320)
    s2 = _restore((2.0, 7, 320), "g1", s1)
    assert _lims(s2) == (2.0, 7, 320.0)

    # 3) New grant g2 on tightened baseline -> (4, 9, 380)
    s3 = _restore((2.0, 7, 320), "g2", s2)
    assert _lims(s3) == (4.0, 9, 380.0)

    # 4) Restore s3 with tightened baseline (2, 7, 320) + g2 -> stays (4, 9, 380)
    s4_base = _restore((2.0, 7, 320), "g2", s3)
    assert _lims(s4_base) == (4.0, 9, 380.0)

    # 5) Restore s3 with already-effective limits (4, 9, 380) + g2 -> stays (4, 9, 380)
    s4_eff = _restore((4.0, 9, 380), "g2", s3)
    assert _lims(s4_eff) == (4.0, 9, 380.0)

    # 6) Explicit second tighten to (3, 8, 350) -> respects new user ceiling
    s5_retight = _restore((3.0, 8, 350), "g2", s4_eff)
    assert _lims(s5_retight) == (3.0, 8, 350.0)
