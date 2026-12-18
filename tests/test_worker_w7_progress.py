from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig, SlotRouteConfig
from brain.config_models import ProviderConfig
from brain.llm_router import (
    LLMCompletionResult,
    LLMRouter,
    LLMUsage,
    ToolCallRequest,
)
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.registry import ToolRegistry
from brain.worker_plan import WorkerPlan
from brain.worker_stages.plan import apply_worker_plan_update
from brain.worker_stages.progress import (
    WorkerProgressTracker,
    audit_data_presentation_evidence,
)


class _ScriptedTool(Tool):
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "path": {"type": "string"},
            "content": {"type": "string"},
        },
    }
    default_risk = "safe"

    def __init__(
        self,
        name: str,
        fn: Callable[[Dict[str, Any], int], ToolResult],
    ) -> None:
        self.name = name
        self.description = f"Scripted tool {name}"
        self._fn = fn
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls.append(dict(arguments))
        return self._fn(arguments, len(self.calls))


class _RecordingRouter(LLMRouter):
    def __init__(
        self,
        config: AppConfig,
        handler: Callable[[List[Dict[str, Any]], Optional[str], int], LLMCompletionResult],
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
        idx = len(self.calls) + 1
        prof = None
        try:
            prof = self.get_profile(profile_name)
        except Exception:
            prof = None
        self.calls.append(
            {
                "call": idx,
                "profile_name": profile_name,
                "resolved_model": getattr(prof, "model", None),
                "joined": "\n".join(str(m.get("content") or "") for m in messages),
            }
        )
        return self._handler(messages, profile_name, idx)


def _w7_config(
    tmp_path: Path,
    *,
    critic_enabled: bool = True,
    explicit_worker: bool = False,
) -> AppConfig:
    providers = {
        "p1": ProviderConfig(
            name="p1",
            label="Test",
            protocol="openai_compatible",
            base_url="http://127.0.0.1:9999/v1",
            api_key="sk-w7-secret-777777",
            auth_required=False,
            models=["fast-mini", "strong-pro"],
        )
    }
    cfg = AppConfig(
        default_profile="fast_prof",
        profiles={
            "fast_prof": ProfileConfig(
                name="fast_prof",
                label="Fast",
                provider="openai_compatible",
                provider_id="p1",
                model="fast-mini",
                api_key="sk-w7-secret-777777",
                base_url="http://127.0.0.1:9999/v1",
            ),
            "strong_prof": ProfileConfig(
                name="strong_prof",
                label="Strong",
                provider="openai_compatible",
                provider_id="p1",
                model="strong-pro",
                api_key="sk-w7-secret-777777",
                base_url="http://127.0.0.1:9999/v1",
            ),
        },
        providers=providers,
        has_explicit_routing=True,
    )
    cfg.model_routing.fast_utility = SlotRouteConfig("p1", "fast-mini")
    cfg.model_routing.chat = SlotRouteConfig("p1", "strong-pro")
    cfg.model_routing.worker_planner = SlotRouteConfig("p1", "strong-pro")
    cfg.model_routing.worker_critic = SlotRouteConfig("p1", "fast-mini")
    if explicit_worker:
        cfg.model_routing.worker = SlotRouteConfig("p1", "fast-mini")
    cfg.background_tasks.prefer_fast_worker_slot = True
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = critic_enabled
    cfg.background_tasks.watchdog_enabled = False
    cfg.memory.sqlite_path = str(tmp_path / "w7.db")
    cfg.memory.extraction.enabled = False
    cfg.tools.telemetry.enabled = False
    cfg.wiki.enabled = False
    return cfg


# ---------------------------------------------------------------------------
# P01: Simple deterministic task & old checkpoint without worker_progress_v1
#      incurs zero extra planning/routing calls and preserves W2 hard verification
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p01_simple_task_and_legacy_checkpoint_zero_extra_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    cfg = _w7_config(tmp_path, critic_enabled=True)
    out_file = tmp_path / "metrics.json"

    def _write_fn(args, n):
        p = Path(args["path"])
        p.write_text(str(args["content"]), encoding="utf-8")
        return ToolResult(ok=True, output=f"saved to {p}", summary=f"wrote {p.name}", status="ok")

    reg = ToolRegistry([_ScriptedTool("doc_generate", _write_fn)])
    dr_calls = {"n": 0}

    class _CountingDR:
        available = True

        async def decide(self, *, state, questions, timeout_sec):
            dr_calls["n"] += 1
            return {}, None, "fast_utility"

    def _handler(msgs, prof, idx):
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(out_file), "content": '{"enabled": true}'}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        return LLMCompletionResult(
            content=f"已写入 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
        )

    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, reg, artifact_dir=tmp_path / "artifacts", decision_router=_CountingDR()
    )
    rec = BackgroundTaskRecord(
        task_id="w7_p01_simple",
        title="P01 简单任务",
        goal_prompt=f'原样保存 JSON `{{"enabled": true}}` 到 `{out_file}`',
        source_session_id="s_p01",
        worker_session_id="w_p01",
        mandate={"origin": "explicit_user", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)], "max_steps": 4, "max_cost_cny": 1.0},
        checkpoint={
            # Legacy checkpoint without worker_progress_v1, with explicit W2 contract
            "verification_contract": {
                "mode": "verbatim_json",
                "task_id": "w7_p01_simple",
                "targets": [
                    {"path": str(out_file), "expected_json": {"enabled": True}}
                ],
                "coverage": "full",
            }
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task("w7_p01_simple")
        assert final is not None and final.status == "completed"
        assert dr_calls["n"] == 0  # Zero extra routing or decision calls!
        assert len(router.calls) == 2
        assert final.checkpoint["worker_progress_v1"]["original_goal"] == rec.goal_prompt
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# P02: Same-args new data = progress; different-args identical data / A-B loop = stagnant
# ---------------------------------------------------------------------------
def test_p02_distinguish_new_evidence_vs_stagnant_duplicate_and_ab_loop() -> None:
    tracker = WorkerProgressTracker(original_goal="调研最新状态")

    # 1) Same query returns NEW content -> genuine progress!
    s1 = tracker.record_step(
        1,
        SimpleNamespace(tool_name="web_search", status="ok", arguments={"query": "status"}, summary="v1", output="price=100"),
    )
    s2 = tracker.record_step(
        2,
        SimpleNamespace(tool_name="web_search", status="ok", arguments={"query": "status"}, summary="v2", output="price=120"),
    )
    assert s1.kind == "new_evidence" and s1.has_new_evidence is True
    assert s2.kind == "new_evidence" and s2.has_new_evidence is True

    # 2) Different query returns IDENTICAL content -> stagnant_duplicate!
    s3 = tracker.record_step(
        3,
        SimpleNamespace(tool_name="web_search", status="ok", arguments={"query": "status_alt"}, summary="v2", output="price=120"),
    )
    assert s3.kind == "stagnant_duplicate" and s3.has_new_evidence is False

    # 3) A/B alternating loop returning previously seen contents -> stagnant_duplicate!
    s4 = tracker.record_step(
        4,
        SimpleNamespace(tool_name="web_fetch", status="ok", arguments={"url": "a"}, summary="v1", output="price=100"),
    )
    assert s4.kind == "stagnant_duplicate" and s4.has_new_evidence is False


# ---------------------------------------------------------------------------
# P03: Tool returns ok with empty payload -> classified as empty_result (repeat -> stagnant)
# ---------------------------------------------------------------------------
def test_p03_empty_result_vs_repeated_empty_stagnation() -> None:
    tracker = WorkerProgressTracker(original_goal="查找特定合同")
    s1 = tracker.record_step(
        1,
        SimpleNamespace(tool_name="wiki_search", status="ok", arguments={"query": "x"}, summary="0 matches", output="[]"),
    )
    assert s1.kind == "empty_result"
    assert s1.is_empty_result is True
    assert s1.has_new_evidence is False

    # Repeating the exact same empty result -> stagnant_duplicate
    s2 = tracker.record_step(
        2,
        SimpleNamespace(tool_name="wiki_search", status="ok", arguments={"query": "x2"}, summary="0 matches", output="[]"),
    )
    assert s2.kind == "stagnant_duplicate"
    assert s2.is_empty_result is True


# ---------------------------------------------------------------------------
# P04: Missing comparison side & conflicting sources preserved; never forces agreement
# ---------------------------------------------------------------------------
def test_p04_gaps_and_conflicting_sources_preserved_for_verification() -> None:
    tracker = WorkerProgressTracker(original_goal="对比产品 A 与产品 B 价格")
    tracker.add_gap(code="missing_side", summary="缺少产品 B 报价数据", target_ref="product_b")
    tracker.add_conflict(summary="来源 1 报价 100 元，来源 2 报价 120 元", sources=["src1", "src2"])

    ev = tracker.build_verification_evidence(["step:1:web_search (产品 A 100 元)"])
    joined = "\n".join(ev)
    assert "gap:missing_side" in joined
    assert "conflict:来源 1 报价 100 元，来源 2 报价 120 元" in joined

    # After supplying product B, resolve missing_side gap while keeping genuine source conflict
    tracker.resolve_gap(code="missing_side", target_ref="product_b")
    ev2 = tracker.build_verification_evidence(["step:1:web_search (产品 A)", "step:2:web_search (产品 B)"])
    joined2 = "\n".join(ev2)
    assert "gap:missing_side" not in joined2
    assert "conflict:来源 1 报价 100 元，来源 2 报价 120 元" in joined2


# ---------------------------------------------------------------------------
# P05: Model plan_update self-claims kept separate from objective evidence;
#      original_goal immutable; explicit user scope change recorded with source
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p05_plan_claims_separate_from_evidence_and_user_scope_change(
    tmp_path: Path,
) -> None:
    cfg = _w7_config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    plan_dict = {
        "goal": "完整原始目标：生成 A 和 B",
        "revision": 1,
        "milestones": [{"id": "m1", "title": "完成 A", "status": "pending", "note": ""}],
        "facts": [],
    }
    rec = BackgroundTaskRecord(
        task_id="w7_p05",
        title="P05 计划隔离",
        goal_prompt="完整原始目标：生成 A 和 B",
        source_session_id="s_p05",
        worker_session_id="w_p05",
        mandate={"max_steps": 10},
        checkpoint={"plan": plan_dict},
    )
    await backend.add_background_task(rec)
    try:
        res = await apply_worker_plan_update(
            backend=backend,
            emit_status=lambda _r: asyncio.sleep(0),
            task_id="w7_p05",
            arguments={"action": "milestone", "milestone_id": "m1", "status": "done", "note": "已全部完成"},
        )
        assert res.ok is True
        updated = await backend.get_background_task("w7_p05")
        assert updated is not None
        prog_dict = updated.checkpoint["worker_progress_v1"]
        assert prog_dict["original_goal"] == "完整原始目标：生成 A 和 B"
        assert len(prog_dict["model_claims"]) == 1
        assert len(prog_dict["evidence_entries"]) == 0  # Self-claim is NOT objective evidence!

        # User explicitly narrows scope -> recorded with source
        tracker = WorkerProgressTracker.from_checkpoint(
            updated.checkpoint, original_goal=updated.goal_prompt
        )
        tracker.record_user_scope_change(source="user", content="只需交付 A，跳过 B")
        assert tracker.original_goal == "完整原始目标：生成 A 和 B"
        assert tracker.scope_changes[-1] == {"source": "user", "summary": "只需交付 A，跳过 B"}
    finally:
        await backend.close()


# ---------------------------------------------------------------------------
# P06: >15 evidence items with critical tail gap + rework newer artifact version
# ---------------------------------------------------------------------------
def test_p06_over_15_evidence_preserves_tail_gap_and_latest_artifact_version(
    tmp_path: Path,
) -> None:
    f = tmp_path / "report.json"
    f.write_text('{"v": 1}', encoding="utf-8")
    tracker = WorkerProgressTracker(original_goal="长任务核验", allowed_roots=[str(tmp_path)])
    tracker.record_step(
        1,
        SimpleNamespace(tool_name="doc_generate", status="ok", arguments={"path": str(f)}, summary="v1", output="ok"),
        artifact_paths=[str(f)],
    )
    assert tracker.artifact_versions[str(f.resolve())]["version"] == 1

    # Rework writes newer version (different size)
    f.write_text('{"v": 2, "fixed": true}', encoding="utf-8")
    tracker.record_step(
        18,
        SimpleNamespace(tool_name="doc_generate", status="ok", arguments={"path": str(f)}, summary="v2", output="ok2"),
        artifact_paths=[str(f)],
    )
    assert tracker.artifact_versions[str(f.resolve())]["version"] == 2
    tracker.add_gap(code="tail_gap", summary="尾部第 20 项待核对", target_ref="item20")

    base_refs = [f"step:{i}:web_search (evidence_{i})" for i in range(1, 25)]
    prioritized = tracker.build_verification_evidence(base_refs, max_items=18)
    joined = "\n".join(prioritized)
    assert "artifact:report.json (v2," in joined
    assert "gap:tail_gap" in joined
    assert "evidence_24" in joined  # Tail evidence preserved even with 24 items!


# ---------------------------------------------------------------------------
# P07: Stagnation triggers autonomous DecisionRouter adjustment (no manual checkpoint injection)
#      + fixed-model / no-router fallback injects concise observation without extra Router
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p07_stagnation_triggers_autonomous_upgrade_and_fixed_model_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")

    # Part A: Multi-candidate autonomous upgrade on stagnant duplicate (NO manual checkpoint injection!)
    cfg = _w7_config(tmp_path, critic_enabled=False, explicit_worker=False)
    out_file = tmp_path / "p07_done.txt"
    dr_seen: List[Dict[str, Any]] = []

    class _UpgradeDR:
        available = True

        async def decide(self, *, state, questions, timeout_sec):
            if "routing_action" in questions:
                dr_seen.append(state)
                target = next(o for o in questions["routing_action"]["options"] if o.startswith("@slot:"))
                return (
                    {"routing_action": SimpleNamespace(choice=target, confidence=0.95)},
                    LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.05),
                    "gemini_decisions",
                )
            return {}, None, "fast_utility"

    search_tool = _ScriptedTool(
        "web_search",
        lambda args, n: ToolResult(ok=True, output="SAME_STALE_DATA", summary="same", status="ok"),
    )
    write_tool = _ScriptedTool(
        "doc_generate",
        lambda args, n: (
            out_file.write_text("upgraded_delivery", encoding="utf-8"),
            ToolResult(ok=True, output=f"saved to {out_file}", summary="wrote", status="ok"),
        )[1],
    )

    def _handler(msgs, prof, idx):
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="s1", name="web_search", arguments_json='{"query":"q1"}')],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        if idx == 2:
            # Different query returns SAME_STALE_DATA -> stagnant_duplicate!
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="s2", name="web_search", arguments_json='{"query":"q2"}')],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        if idx == 3:
            # Now upgraded to strong-pro -> pivots to doc_generate!
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="w1", name="doc_generate", arguments_json=json.dumps({"path": str(out_file), "content": "ok"}))],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, model="strong-pro", estimated_cost_cny=0.20),
            )
        return LLMCompletionResult(
            content=f"已切换工具完成 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="strong-pro", estimated_cost_cny=0.10),
        )

    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([search_tool, write_tool]), artifact_dir=tmp_path / "a1", decision_router=_UpgradeDR()
    )
    rec = BackgroundTaskRecord(
        task_id="w7_p07_auto",
        title="P07 停滞自主调整",
        goal_prompt=f"调研并输出 `{out_file}`",
        source_session_id="s_p07",
        worker_session_id="w_p07",
        mandate={"origin": "explicit_user", "allowed_packs": ["web_research", "doc_office"], "writable_paths": [str(tmp_path)], "max_steps": 6, "max_cost_cny": 2.0},
        checkpoint={},
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        assert len(dr_seen) == 1
        assert "stagnant_duplicate" in dr_seen[0]["evidence_summary"]
        assert [c["resolved_model"] for c in router.calls] == ["fast-mini", "fast-mini", "strong-pro", "strong-pro"]
        assert out_file.read_text(encoding="utf-8") == "upgraded_delivery"
    finally:
        await runner.shutdown()
        await backend.close()

    # Part B: Fixed model with no DecisionRouter gets [进展观察] hint so it can pivot itself
    cfg_fixed = _w7_config(tmp_path, critic_enabled=False, explicit_worker=True)
    saw_hint = {"ok": False}

    def _fixed_handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "[进展观察]" in joined:
            saw_hint["ok"] = True
        if idx in (1, 2):
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id=f"fs{idx}", name="web_search", arguments_json=json.dumps({"query": f"fq{idx}"}))],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        return LLMCompletionResult(
            content="已根据观察停止重复搜索并总结。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
        )

    b2 = create_memory_backend(cfg_fixed.memory)
    await b2.initialize()
    r2 = _RecordingRouter(cfg_fixed, _fixed_handler)
    run2 = BackgroundTaskRunner(
        b2,
        r2,
        cfg_fixed,
        ToolRegistry([_ScriptedTool("web_search", lambda args, n: ToolResult(ok=True, output="SAME", summary="same", status="ok"))]),
        artifact_dir=tmp_path / "a2",
    )
    rec2 = BackgroundTaskRecord(
        task_id="w7_p07_fixed",
        title="P07 固定模型对照",
        goal_prompt="查询信息",
        source_session_id="s_p07b",
        worker_session_id="w_p07b",
        mandate={"origin": "explicit_user", "allowed_packs": ["web_research"], "max_steps": 5, "max_cost_cny": 1.0},
        checkpoint={},
    )
    await b2.add_background_task(rec2)
    try:
        await run2._run_task(rec2, asyncio.Event())
        assert saw_hint["ok"] is True
        assert all(c["resolved_model"] == "fast-mini" for c in r2.calls)
    finally:
        await run2.shutdown()
        await b2.close()


# ---------------------------------------------------------------------------
# P08: Confirmed write tracked as non-replayable; permission denial & unconfirmed write
#      never trigger upgrade; rework context lists non-replayable writes
# ---------------------------------------------------------------------------
def test_p08_confirmed_writes_permission_denied_and_unconfirmed_write_boundaries(
    tmp_path: Path,
) -> None:
    f = tmp_path / "sent.json"
    f.write_text('{"sent": true}', encoding="utf-8")
    tracker = WorkerProgressTracker(original_goal="发送并核对", allowed_roots=[str(tmp_path)])

    # 1) Confirmed write recorded once
    tracker.record_step(
        1,
        SimpleNamespace(tool_name="doc_generate", status="ok", arguments={"path": str(f)}, summary="wrote", output="ok"),
        artifact_paths=[str(f)],
    )
    assert len(tracker.confirmed_writes) == 1
    note = tracker.build_rework_context_note(issues=["需补充摘要"])
    assert "禁止重复提交" in note

    # 2) Permission denied classified as permission_denied (not upgrade trigger)
    s_perm = tracker.record_step(
        2,
        SimpleNamespace(tool_name="shell_exec", status="denied", arguments={"command": "rm"}, summary="permission_denied", output="permission_denied"),
    )
    assert s_perm.kind == "permission_denied"

    # 3) Side-effect write timeout classified as unconfirmed_write (no blind retry)
    s_unconf = tracker.record_step(
        3,
        SimpleNamespace(tool_name="macos_mail_draft", status="timeout", arguments={"title": "通知"}, summary="timeout", output=""),
    )
    assert s_unconf.kind == "unconfirmed_write"
    assert any(g["code"] == "unconfirmed_write" for g in tracker.gaps)


# ---------------------------------------------------------------------------
# P09: Idempotent callback, checkpoint restore re-verification, redaction, isolation
# ---------------------------------------------------------------------------
def test_p09_idempotent_callbacks_restore_recheck_redaction_and_isolation(
    tmp_path: Path,
) -> None:
    f = tmp_path / "keep.json"
    f.write_text('{"a": 1}', encoding="utf-8")
    redactor = lambda s: str(s).replace("sk-w7-secret-777777", "[REDACTED]")

    t1 = WorkerProgressTracker(original_goal="任务 1 sk-w7-secret-777777", allowed_roots=[str(tmp_path)])
    step_obj = SimpleNamespace(
        tool_name="doc_generate",
        status="ok",
        arguments={"path": str(f)},
        summary="token sk-w7-secret-777777",
        output="ok",
    )
    t1.record_step(1, step_obj, artifact_paths=[str(f)], redactor=redactor)
    # Duplicate callback at same step -> idempotent!
    t1.record_step(1, step_obj, artifact_paths=[str(f)], redactor=redactor)
    assert len(t1.evidence_entries) == 1

    snap = t1.to_checkpoint_dict(redactor=redactor)
    assert "sk-w7-secret-777777" not in json.dumps(snap, ensure_ascii=False)

    # Delete file before restore -> restore detects missing artifact and records gap (no replay)
    f.unlink()
    t2 = WorkerProgressTracker.from_checkpoint(
        {"worker_progress_v1": snap},
        original_goal="任务 1",
        allowed_roots=[str(tmp_path)],
    )
    assert str(f.resolve()) not in t2.artifact_versions
    assert any(g["code"] == "artifact_missing_on_restore" for g in t2.gaps)


# ---------------------------------------------------------------------------
# P10: Data presentation structural audit (600-row filter, zero denominator, draft ref,
#      visual render marked pending when only JSON/data exists)
# ---------------------------------------------------------------------------
def test_p10_data_presentation_audit_zero_denom_filter_and_pending_visual() -> None:
    bad = audit_data_presentation_evidence(
        metrics={
            "row_count": 600,
            "denominator": 0,
            "ratio": 0.0,
            "filter_applied": True,
            "filter_description": "",
            "has_missing_values": True,
            "missing_disclosed": False,
        },
        draft_ref="",
        rendered_verified=False,
    )
    assert bad["data_grounded_ok"] is False
    assert len(bad["issues"]) == 4
    assert bad["visual_render_status"] == "pending_visual_verification"

    good = audit_data_presentation_evidence(
        metrics={
            "row_count": 600,
            "denominator": 0,
            "ratio": None,
            "filter_applied": True,
            "filter_description": "region=华东, status=active",
            "has_missing_values": True,
            "missing_disclosed": True,
        },
        draft_ref="sheet_view_q4_001",
        rendered_verified=False,
    )
    assert good["data_grounded_ok"] is True
    assert good["issues"] == []
    assert good["draft_ref"] == "sheet_view_q4_001"
    assert good["visual_render_status"] == "pending_visual_verification"


# ---------------------------------------------------------------------------
# R1 P0-2: Real ToolTraceStep.output_preview, independent sources, and valid zero value
# ---------------------------------------------------------------------------
def test_r1_p0_2_real_tool_trace_step_output_preview_sources_and_zero() -> None:
    from brain.tools.base import ToolTraceStep

    # 1) Distinct output_preview with identical summary -> both new_evidence
    t_new = WorkerProgressTracker(original_goal="核实报价")
    s1 = t_new.record_step(1, ToolTraceStep(step=1, tool_name="web_search", arguments={"q": "1"}, risk_level="safe", status="ok", summary="查询完成", output_preview="price 1", sources=[{"url": "https://a.invalid/1"}]))
    s2 = t_new.record_step(2, ToolTraceStep(step=2, tool_name="web_search", arguments={"q": "2"}, risk_level="safe", status="ok", summary="查询完成", output_preview="price 2", sources=[{"url": "https://a.invalid/1"}]))
    assert s1.has_new_evidence is True and s2.has_new_evidence is True

    # 2) Same content from NEW independent source -> new_evidence
    t_ind = WorkerProgressTracker(original_goal="交叉验证")
    i1 = t_ind.record_step(1, ToolTraceStep(step=1, tool_name="web_search", arguments={"q": "1"}, risk_level="safe", status="ok", summary="完成", output_preview="price 10", sources=[{"url": "https://src1.invalid"}]))
    i2 = t_ind.record_step(2, ToolTraceStep(step=2, tool_name="web_search", arguments={"q": "2"}, risk_level="safe", status="ok", summary="完成", output_preview="price 10", sources=[{"url": "https://src2.invalid"}]))
    assert i1.has_new_evidence is True and i2.has_new_evidence is True

    # 3) Numeric zero ("0") is valid data, NOT empty_result
    t_zero = WorkerProgressTracker(original_goal="核对缺陷数")
    z1 = t_zero.record_step(1, ToolTraceStep(step=1, tool_name="doc_inspect", arguments={}, risk_level="safe", status="ok", summary="完成", output_preview="0"))
    assert z1.has_new_evidence is True and z1.is_empty_result is False


# ---------------------------------------------------------------------------
# R1 P1-1: Unchanged stagnation does NOT repeatedly bill DecisionRouter,
#          and new evidence resets dedup so subsequent stagnation re-evaluates
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r1_p1_1_stagnation_dedup_no_repeat_billing_and_resets_on_new_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_ROUTING", "adaptive")
    monkeypatch.setenv("QMX_WORKER_BUDGET", "adaptive")
    cfg = _w7_config(tmp_path, critic_enabled=False, explicit_worker=False)
    decisions: List[Dict[str, Any]] = []

    class _KeepDR:
        available = True

        async def decide(self, *, state, questions, timeout_sec):
            if "routing_action" in questions:
                decisions.append(state)
                return (
                    {"routing_action": SimpleNamespace(choice="keep_current", confidence=1.0)},
                    LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.05),
                    "gemini_decisions",
                )
            return {}, None, "fast_utility"

    # Steps 1..4 return identical "price 10" -> only 1 decision call (NOT 3!)
    tool = _ScriptedTool(
        "web_search",
        lambda args, n: ToolResult(ok=True, output="price 10", summary="查询完成", status="ok"),
    )

    def _handler(msgs, prof, idx):
        if idx <= 4:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id=f"s{idx}", name="web_search", arguments_json=json.dumps({"query": f"q{idx}"}))],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
            )
        return LLMCompletionResult(
            content="结束",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, model="fast-mini", estimated_cost_cny=0.05),
        )

    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art", decision_router=_KeepDR()
    )
    rec = BackgroundTaskRecord(
        task_id="w7_r1_p1_1",
        title="R1 停滞去重",
        goal_prompt="核实报价",
        source_session_id="s_r1",
        worker_session_id="w_r1",
        mandate={"origin": "explicit_user", "allowed_packs": ["web_research"], "writable_paths": [str(tmp_path)], "max_steps": 8, "max_cost_cny": 2.0},
        checkpoint={},
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        assert len(tool.calls) == 4
        assert len(decisions) == 1
        rows = await backend.list_usage_records(limit=100)
        dec_rows = [r for r in rows if r.slot == "decision"]
        assert len(dec_rows) == 1
        assert float(dec_rows[0].estimated_cost_cny or 0.0) == pytest.approx(0.05)
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R1 P0-3 + P04 + P10: 22-step tail evidence reaches Critic inside 1500-char window,
#                      conflicting sources delivered to Critic, and P10 audit runs in verify.py
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r1_p0_3_and_p10_tail_evidence_and_presentation_audit_in_real_verify(
    tmp_path: Path,
) -> None:
    cfg = _w7_config(tmp_path, critic_enabled=True, explicit_worker=True)
    cfg.background_tasks.max_steps = 32
    critic_prompts: List[str] = []

    def _inspect_fn(args, n):
        label = "TAIL_PRICE_731" if n == 22 else f"data-{n}"
        return ToolResult(ok=True, output=label, summary=label, status="ok")

    tool = _ScriptedTool("doc_inspect", _inspect_fn)

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            critic_prompts.append(joined)
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx <= 22:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id=f"s{idx}", name="doc_inspect", arguments_json=json.dumps({"query": f"q{idx}"}))],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(content="已汇总全部 22 家报价。", usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01))

    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(backend, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art")
    rec = BackgroundTaskRecord(
        task_id="w7_r1_p0_3_22",
        title="R1 22步尾部证据",
        goal_prompt="查询并核实最后一家报价",
        source_session_id="s_r1_22",
        worker_session_id="w_r1_22",
        mandate={"origin": "explicit_user", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)], "max_cost_cny": 2.0, "max_steps": 32, "max_reworks": 0},
        checkpoint={
            "data_presentation_metrics": {
                "row_count": 600,
                "denominator": 0,
                "ratio": None,
                "filter_applied": True,
                "filter_description": "region=华东",
                "has_missing_values": False,
                "missing_disclosed": True,
            },
            "data_presentation_draft_ref": "sheet_view_01",
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task("w7_r1_p0_3_22")
        assert final is not None and final.status == "completed"
        assert len(tool.calls) == 22
        assert critic_prompts and any("TAIL_PRICE_731" in p for p in critic_prompts)
        assert final.checkpoint["data_presentation_audit"]["data_grounded_ok"] is True
        assert final.checkpoint["data_presentation_audit"]["visual_render_status"] == "pending_visual_verification"
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R2 P0-1 & P1-3: Rework cannot bypass failed data-grounding audit; fixing metrics passes;
#                 empty metrics -> unverified (not True); string "false" -> not visually verified
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["unfixed_rework", "fixed_rework", "empty_metrics", "string_false_visual"])
async def test_r2_p0_1_and_p1_3_rework_data_audit_consistency_and_strict_flags(
    mode: str, tmp_path: Path
) -> None:
    cfg = _w7_config(tmp_path, critic_enabled=True, explicit_worker=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    tid = f"w7_r2_{mode}"

    async def _maybe_fix_on_rework(args, n):
        if mode == "fixed_rework" and n == 2:
            cur = await backend.get_background_task(tid)
            cp = dict(cur.checkpoint or {})
            cp["data_presentation_metrics"] = {"row_count": 600, "denominator": 0, "ratio": None}
            await backend.update_background_task(tid, checkpoint=cp)
        return ToolResult(ok=True, output=f"checked_{n}", summary="核对完成", status="ok")

    class _AsyncTool(Tool):
        name = "doc_inspect"
        description = "Inspect"
        parameters_schema = {"type": "object", "properties": {"query": {"type": "string"}}}
        default_risk = "safe"

        def __init__(self) -> None:
            self.n = 0

        async def execute(self, arguments, ctx):
            self.n += 1
            return await _maybe_fix_on_rework(arguments, self.n)

    tool = _AsyncTool()

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(content='{"passed": true, "issues": []}', usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01))
        if idx in (1, 3) and (idx == 1 or mode in ("unfixed_rework", "fixed_rework")):
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id=f"c{idx}", name="doc_inspect", arguments_json=json.dumps({"query": f"q{idx}"}))],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(content="已核对数据。", usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01))

    cp: Dict[str, Any]
    if mode in ("unfixed_rework", "fixed_rework"):
        cp = {"data_presentation_metrics": {"row_count": 600, "denominator": 0, "ratio": 0.5}, "data_presentation_draft_ref": "d1"}
    elif mode == "empty_metrics":
        cp = {"data_presentation_metrics": {}}
    else:
        cp = {
            "data_presentation_metrics": {"row_count": 600, "denominator": 0, "ratio": None},
            "data_presentation_draft_ref": "d1",
            "data_presentation_rendered_verified": "false",
        }

    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(backend, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art")
    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R2 {mode}",
        goal_prompt="核对展示数据与口径",
        source_session_id="s_r2",
        worker_session_id="w_r2",
        mandate={"origin": "explicit_user", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)], "max_cost_cny": 2.0, "max_steps": 10, "max_reworks": 1 if "rework" in mode else 0},
        checkpoint=cp,
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        audit = final.checkpoint["data_presentation_audit"]
        if mode == "unfixed_rework":
            assert audit["data_grounded_ok"] is False
            assert final.status != "completed"
        elif mode == "fixed_rework":
            assert audit["data_grounded_ok"] is True
            assert final.status == "completed"
        elif mode == "empty_metrics":
            assert audit["data_grounded_ok"] is None
            assert audit["grounding_status"] == "unverified"
        else:
            assert audit["visual_render_status"] == "pending_visual_verification"
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R2 P0-2, P1-1, P1-2: Source redaction, multi-source + crowded window <= max_chars,
#                      and restored stagnation parity
# ---------------------------------------------------------------------------
def test_r2_p0_2_p1_1_p1_2_source_redaction_crowded_window_and_restored_stagnation(
    tmp_path: Path,
) -> None:
    from brain.tools.base import ToolTraceStep

    clean = lambda s: str(s).replace("SECRET_CANARY_99", "[REDACTED]")
    t = WorkerProgressTracker(original_goal="多源与窗口核验", allowed_roots=[str(tmp_path)])

    # 1) Source URL redaction in checkpoint
    s1 = ToolTraceStep(
        step=1,
        tool_name="doc_inspect",
        arguments={},
        risk_level="safe",
        status="ok",
        summary="核对",
        output_preview="price=100 vs 120",
        sources=[
            {"url": "https://a.invalid/p?tok=SECRET_CANARY_99"},
            {"url": "https://b.invalid/p"},
        ],
    )
    t.record_step(1, s1, redactor=clean)
    cp = json.loads(json.dumps({"worker_progress_v1": t.to_checkpoint_dict(clean)}))
    assert "SECRET_CANARY_99" not in json.dumps(cp, ensure_ascii=False)

    # 2) Restored tracker detects identical content + same sources as stagnant_duplicate!
    t_restored = WorkerProgressTracker.from_checkpoint(cp, original_goal="多源与窗口核验", allowed_roots=[str(tmp_path)])
    sig_same = t_restored.record_step(2, s1, redactor=clean)
    assert sig_same.kind == "stagnant_duplicate" and sig_same.has_new_evidence is False

    # 3) Crowded 16 long artifacts + gap + multi-source tail step strictly <= 1450 chars
    paths = []
    for i in range(16):
        fp = tmp_path / f"{i}_long_report_{'x' * 70}.json"
        fp.write_text("{}", encoding="utf-8")
        paths.append(str(fp))
    s_tail = ToolTraceStep(
        step=22,
        tool_name="doc_inspect",
        arguments={},
        risk_level="safe",
        status="ok",
        summary="末条",
        output_preview="TAIL_R2_OK",
        sources=[{"url": "https://a.invalid/p"}, {"url": "https://b.invalid/p"}],
    )
    t_restored.record_step(22, s_tail, artifact_paths=paths, redactor=clean)
    t_restored.add_gap(code="missing_side", summary="MISSING_SIDE_B", target_ref="B")
    lines = t_restored.build_verification_evidence([], trace_steps=[s_tail], max_chars=1450, max_items=18, redactor=clean)
    rendered = "\n".join(f"- {ln}" for ln in lines)
    assert len(rendered) <= 1450
    assert "TAIL_R2_OK" in rendered
    assert "MISSING_SIDE_B" in rendered
    assert "https://a.invalid/p" in rendered and "https://b.invalid/p" in rendered


# ---------------------------------------------------------------------------
# R3 P0: Persistent deterministic obligations across rework + authorized target switch
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,expected_status,expected_grounding,expected_learn",
    [
        ("unchanged", "failed", "failed", 0),
        ("correct", "completed", "passed", 1),
        ("empty", "failed", "unverified", 0),
        ("null", "failed", "unverified", 0),
        ("deleted_key", "failed", "unverified", 0),
        ("irrelevant", "failed", "unverified", 0),
        ("other_draft", "failed", "failed", 0),
        ("removed_ratio", "failed", "unverified", 0),
        ("authorized_other_draft", "completed", "passed", 1),
    ],
)
async def test_r3_p0_rework_obligations_and_learning_consistency(
    case: str,
    expected_status: str,
    expected_grounding: str,
    expected_learn: int,
    tmp_path: Path,
) -> None:
    cfg = _w7_config(tmp_path, critic_enabled=True, explicit_worker=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    tid = f"w7_r3_{case}"
    learn_calls: List[str] = []

    async def _on_rework_tool(n: int) -> ToolResult:
        if n == 2 and case != "unchanged":
            cur = await backend.get_background_task(tid)
            cp = dict(cur.checkpoint or {})
            if case == "correct":
                cp["data_presentation_metrics"] = {"row_count": 600, "denominator": 0, "ratio": None}
            elif case == "empty":
                cp["data_presentation_metrics"] = {}
            elif case == "null":
                cp["data_presentation_metrics"] = None
            elif case == "deleted_key":
                cp.pop("data_presentation_metrics", None)
            elif case == "irrelevant":
                cp["data_presentation_metrics"] = {"note": "done"}
            elif case == "other_draft":
                cp["data_presentation_draft_ref"] = "d2"
                cp["data_presentation_metrics"] = {"row_count": 600, "denominator": 0, "ratio": None}
            elif case == "removed_ratio":
                cp["data_presentation_metrics"] = {"row_count": 600, "denominator": 0}
            elif case == "authorized_other_draft":
                cp["data_presentation_draft_ref"] = "d2"
                cp["authorized_draft_ref"] = "d2"
                cp["data_presentation_metrics"] = {"row_count": 600, "denominator": 0, "ratio": None}
            await backend.update_background_task(tid, checkpoint=cp)
        return ToolResult(ok=True, output=f"checked_{n}", summary="核对完成", status="ok")

    class _ReworkTool(Tool):
        name = "doc_inspect"
        description = "Inspect"
        parameters_schema = {"type": "object", "properties": {"query": {"type": "string"}}}
        default_risk = "safe"

        def __init__(self) -> None:
            self.n = 0

        async def execute(self, arguments, ctx):
            self.n += 1
            return await _on_rework_tool(self.n)

    tool = _ReworkTool()

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx in (1, 3):
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"r3_{idx}",
                        name="doc_inspect",
                        arguments_json=json.dumps({"query": f"q{idx}"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已核对数据。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art"
    )
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(tid)  # type: ignore[method-assign]
    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R3 {case}",
        goal_prompt="核对指定草稿分母和比率口径",
        source_session_id="s_r3",
        worker_session_id="w_r3",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path)],
            "max_cost_cny": 2.0,
            "max_steps": 10,
            "max_reworks": 1,
        },
        checkpoint={
            "data_presentation_metrics": {"row_count": 600, "denominator": 0, "ratio": 0.5},
            "data_presentation_draft_ref": "d1",
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        assert tool.n == 2
        assert final.status == expected_status
        audit = final.checkpoint["data_presentation_audit"]
        assert audit["grounding_status"] == expected_grounding
        assert len(learn_calls) == expected_learn
        if expected_status == "completed":
            assert audit["data_grounded_ok"] is True
            assert final.checkpoint.get("data_presentation_obligations") is None
        else:
            assert audit["data_grounded_ok"] is not True
            assert final.checkpoint.get("data_presentation_obligations") is not None
    finally:
        await runner.shutdown()
        await backend.close()


def test_r3_p0_generic_filter_disclosure_obligation_and_ordinary_task() -> None:
    # Generalized non-ratio check: filter_disclosure obligation cannot be cleared by dropping filter_applied
    first = audit_data_presentation_evidence(
        metrics={"filter_applied": True},
        draft_ref="view-7",
        task_id="t_filter",
    )
    assert first["data_grounded_ok"] is False
    assert "filter_disclosure" in first["failed_checks"]
    obs = first["obligations"]
    assert obs is not None

    dropped = audit_data_presentation_evidence(
        metrics={"note": "updated"},
        draft_ref="view-7",
        task_id="t_filter",
        prior_obligations=obs,
    )
    assert dropped["data_grounded_ok"] is None
    assert dropped["grounding_status"] == "unverified"

    fixed = audit_data_presentation_evidence(
        metrics={"filter_applied": True, "filter_description": "仅 2026Q1 已结算订单"},
        draft_ref="view-7",
        task_id="t_filter",
        prior_obligations=obs,
    )
    assert fixed["data_grounded_ok"] is True
    assert fixed["grounding_status"] == "passed"
    assert fixed["obligations"] is None


# ---------------------------------------------------------------------------
# R3 P1-1 & P1-2: Long 4-source Critic delivery + crowded gaps/conflicts preservation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r3_p1_long_multisource_reaches_critic_and_crowded_gaps_not_silently_dropped(
    tmp_path: Path,
) -> None:
    # 1) End-to-end Critic prompt receives all 4 long URLs + tail fact
    cfg = _w7_config(tmp_path, critic_enabled=True, explicit_worker=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    urls = [f"https://{ch}.example.invalid/{'x' * 58}" for ch in "abcd"]
    critic_prompts: List[str] = []

    tool = _ScriptedTool(
        "doc_inspect",
        lambda args, n: ToolResult(
            ok=True,
            output="FINAL_PRICE_901" + ("x" * 90),
            summary="多源核对",
            status="ok",
            metadata={"sources": [{"url": u} for u in urls]},
        ),
    )

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            critic_prompts.append(joined)
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c1",
                        name="doc_inspect",
                        arguments_json=json.dumps({"query": "all"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已完成四个来源核对。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art"
    )
    rec = BackgroundTaskRecord(
        task_id="w7_r3_p1_critic",
        title="R3 P1 Critic",
        goal_prompt="核对四个独立长链接来源并给出最终报价",
        source_session_id="s_r3p1",
        worker_session_id="w_r3p1",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path)],
            "max_cost_cny": 2.0,
            "max_steps": 6,
            "max_reworks": 0,
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task("w7_r3_p1_critic")
        assert final is not None and final.status == "completed"
        assert len(critic_prompts) == 1
        assert "FINAL_PRICE_901" in critic_prompts[0]
        for u in urls:
            assert u.split("/")[2] in critic_prompts[0]
    finally:
        await runner.shutdown()
        await backend.close()

    # 2) Crowded 6 gaps + 4 conflicts keeps all 6 gap IDs + tail fact within 1450 chars;
    #    extreme 25-gap overflow explicitly reports omitted + unverified and still redacts secrets.
    from brain.tools.base import ToolTraceStep

    clean = lambda s: str(s).replace("SYNTH_SECRET", "[redacted]")
    t = WorkerProgressTracker(original_goal="拥挤窗口核验")
    for i in range(6):
        t.add_gap(code=f"gap{i}", summary=f"欠缺{i}" + ("甲" * 160), redactor=clean)
    for i in range(4):
        t.add_conflict(
            summary=f"冲突{i}" + ("乙" * 160),
            sources=["https://s1.invalid/?k=SYNTH_SECRET", "b"],
            redactor=clean,
        )
    st = ToolTraceStep(
        step=1,
        tool_name="doc_inspect",
        arguments={},
        risk_level="safe",
        status="ok",
        output_preview="FINAL_PRICE_901",
        sources=[{"url": u} for u in urls],
    )
    lines = t.build_verification_evidence([], trace_steps=[st], max_chars=1450, redactor=clean)
    body = "\n".join(f"- {ln}" for ln in lines)
    assert len(body) <= 1450
    assert "FINAL_PRICE_901" in body
    assert "SYNTH_SECRET" not in body
    assert all(f"gap{i}" in body for i in range(6))

    # Extreme overflow: 25 gaps -> explicit unverified omission notice & strict budget compliance
    t_over = WorkerProgressTracker(original_goal="极端拥挤窗口")
    for i in range(25):
        t_over.add_gap(code=f"huge_gap_{i}", summary=f"未完成项{i}" + ("丙" * 120), redactor=clean)
    lines_over = t_over.build_verification_evidence([], trace_steps=[st], max_chars=1450, redactor=clean)
    body_over = "\n".join(f"- {ln}" for ln in lines_over)
    assert len(body_over) <= 1450
    assert "FINAL_PRICE_901" in body_over
    assert "unverified" in body_over


# ---------------------------------------------------------------------------
# R4 P0-1: Strict task- & target-bound structured target-change authorization
# ---------------------------------------------------------------------------
def test_r4_p0_1_target_change_authorization_strict_contract() -> None:
    from brain.worker_stages.progress import is_target_change_authorized

    # Bare boolean alone or conflicting with authorized_draft_ref MUST reject
    assert not is_target_change_authorized(
        {"data_presentation_target_authorized_change": True},
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    assert not is_target_change_authorized(
        {"authorized_draft_ref": "d20", "data_presentation_target_authorized_change": True},
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    # Explicit denial overrides matching authorized_draft_ref
    assert not is_target_change_authorized(
        {"authorized_draft_ref": "d2", "data_presentation_target_authorized_change": False},
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    # Cross-task replay, wrong origin draft, missing task_id, or model self-confirmation MUST reject
    assert not is_target_change_authorized(
        {
            "data_presentation_target_authorization": {
                "task_id": "old_task",
                "from_draft_ref": "d1",
                "to_draft_ref": "d2",
                "approved": True,
                "confirmed_by": "user",
            }
        },
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    assert not is_target_change_authorized(
        {
            "data_presentation_target_authorization": {
                "task_id": "t1",
                "from_draft_ref": "d0",
                "to_draft_ref": "d2",
                "approved": True,
                "confirmed_by": "user",
            }
        },
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    assert not is_target_change_authorized(
        {
            "data_presentation_target_authorization": {
                "to_draft_ref": "d2",
                "approved": True,
                "confirmed_by": "user",
            }
        },
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    assert not is_target_change_authorized(
        {
            "data_presentation_target_authorization": {
                "task_id": "t1",
                "from_draft_ref": "d1",
                "to_draft_ref": "d2",
                "approved": True,
                "confirmed_by": "model",
            }
        },
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    # Old grant followed by revocation or conflicting new grant MUST reject
    assert not is_target_change_authorized(
        {
            "data_presentation_target_authorizations": [
                {"task_id": "t1", "from_draft_ref": "d1", "to_draft_ref": "d2", "approved": True, "confirmed_by": "user"},
                {"task_id": "t1", "from_draft_ref": "d1", "to_draft_ref": "d2", "approved": False, "confirmed_by": "user"},
            ]
        },
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    assert not is_target_change_authorized(
        {
            "authorized_draft_ref": "d2",
            "data_presentation_target_authorization": {
                "task_id": "t1",
                "from_draft_ref": "d1",
                "to_draft_ref": "d20",
                "approved": True,
                "confirmed_by": "user",
            },
        },
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    # Valid exact-matched structured grants MUST accept
    assert is_target_change_authorized(
        {
            "data_presentation_target_authorization": {
                "task_id": "t1",
                "from_draft_ref": "d1",
                "to_draft_ref": "d2",
                "approved": True,
                "confirmed_by": "user",
            }
        },
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )
    assert is_target_change_authorized(
        {"authorized_draft_ref": "d2"},
        task_id="t1",
        prior_target_ref="d1",
        current_draft_ref="d2",
    )


# ---------------------------------------------------------------------------
# R4 P0-2: Unified initial & rework typed metric validation (facts vs display_text)
# ---------------------------------------------------------------------------
def test_r4_p0_2_unified_initial_and_rework_metric_type_validation() -> None:
    # Direct initial-round failures for strings, containers, booleans, non-finite floats
    for bad_metrics in (
        {"denominator": 0, "ratio": "0.5"},
        {"denominator": 0, "ratio": "50%"},
        {"denominator": 0, "ratio": "暂无数据"},
        {"denominator": 0, "ratio": False},
        {"denominator": 0, "ratio": {"text": "N/A"}},
        {"denominator": 0, "ratio": [None]},
        {"denominator": 100, "ratio": {"invalid": True}},
        {"denominator": 100, "ratio": [0.5]},
        {"denominator": 100, "ratio": "0.5"},
        {"denominator": 100, "ratio": True},
        {"denominator": 100, "ratio": float("nan")},
        {"denominator": 100, "ratio": float("inf")},
        {"denominator": float("inf"), "ratio": 0.5},
        {"denominator": "100", "ratio": 0.5},
    ):
        res = audit_data_presentation_evidence(
            metrics=bad_metrics, draft_ref="d1", task_id="t_init"
        )
        assert res["data_grounded_ok"] is False, f"expected failure for {bad_metrics}"
        assert res["grounding_status"] == "failed"

    # Valid separated calculation facts + free display copy, and valid zero ratio on nonzero denom
    for good_metrics in (
        {"denominator": 0, "ratio": None, "calculation_status": "undefined", "display_text": "暂无可计算数据"},
        {"denominator": 0, "ratio": None, "display_text": "—"},
        {"denominator": 100, "ratio": 0.0},
        {"denominator": 100, "ratio": 0},
        {"denominator": 100, "ratio": 0.5},
    ):
        res = audit_data_presentation_evidence(
            metrics=good_metrics, draft_ref="d1", task_id="t_init"
        )
        assert res["data_grounded_ok"] is True, f"expected pass for {good_metrics}"
        assert res["grounding_status"] == "passed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,expected_status,expected_learn",
    [
        ("denied_inbox", "failed", 0),
        ("question_inbox", "failed", 0),
        ("similar_id_inbox", "failed", 0),
        ("conflicting_auth", "failed", 0),
        ("stale_task_grant", "failed", 0),
        ("structured_grant_ok", "completed", 1),
        ("numeric_text", "failed", 0),
        ("percent_text", "failed", 0),
        ("bad_type_obj", "failed", 0),
        ("nonfinite_inf", "failed", 0),
        ("valid_zero_ratio", "completed", 1),
        ("separated_display_text", "completed", 1),
    ],
)
async def test_r4_p0_1_and_p0_2_end_to_end_rework_runner(
    case: str,
    expected_status: str,
    expected_learn: int,
    tmp_path: Path,
) -> None:
    cfg = _w7_config(tmp_path, critic_enabled=True, explicit_worker=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    tid = f"w7_r4_{case}"
    learn_calls: List[str] = []

    async def _rework_mutate(n: int) -> ToolResult:
        if n == 2:
            cur = await backend.get_background_task(tid)
            cp = dict(cur.checkpoint or {})
            cp["data_presentation_metrics"] = {"row_count": 600, "denominator": 0, "ratio": None}
            if case in ("denied_inbox", "question_inbox", "similar_id_inbox"):
                cp["data_presentation_draft_ref"] = "d2"
            elif case == "conflicting_auth":
                cp.update(
                    data_presentation_draft_ref="d2",
                    authorized_draft_ref="d20",
                    data_presentation_target_authorized_change=True,
                )
            elif case == "stale_task_grant":
                cp.update(
                    data_presentation_draft_ref="d2",
                    data_presentation_target_authorization={
                        "task_id": "other_task",
                        "from_draft_ref": "d1",
                        "to_draft_ref": "d2",
                        "approved": True,
                        "confirmed_by": "user",
                    },
                )
            elif case == "structured_grant_ok":
                cp.update(
                    data_presentation_draft_ref="d2",
                    data_presentation_target_authorization={
                        "task_id": tid,
                        "from_draft_ref": "d1",
                        "to_draft_ref": "d2",
                        "approved": True,
                        "confirmed_by": "user",
                    },
                )
            elif case == "numeric_text":
                cp["data_presentation_metrics"]["ratio"] = "0.5"
            elif case == "percent_text":
                cp["data_presentation_metrics"]["ratio"] = "50%"
            elif case == "bad_type_obj":
                cp["data_presentation_metrics"].update(denominator=100, ratio={"invalid": True})
            elif case == "nonfinite_inf":
                cp["data_presentation_metrics"].update(denominator=100, ratio=float("inf"))
            elif case == "valid_zero_ratio":
                cp["data_presentation_metrics"].update(denominator=100, ratio=0.0)
            elif case == "separated_display_text":
                cp["data_presentation_metrics"].update(
                    denominator=0,
                    ratio=None,
                    calculation_status="undefined",
                    display_text="暂无可计算数据",
                )
            await backend.update_background_task(tid, checkpoint=cp)
        return ToolResult(ok=True, output=f"checked_{n}", summary="核对完成", status="ok")

    class _MutTool(Tool):
        name = "doc_inspect"
        description = "Inspect"
        parameters_schema = {"type": "object", "properties": {"query": {"type": "string"}}}
        default_risk = "safe"

        def __init__(self) -> None:
            self.n = 0

        async def execute(self, arguments, ctx):
            self.n += 1
            return await _rework_mutate(self.n)

    tool = _MutTool()

    def _handler(msgs, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx in (1, 3):
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"r4_{idx}",
                        name="doc_inspect",
                        arguments_json=json.dumps({"query": f"q{idx}"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已核对数据。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art"
    )
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(tid)  # type: ignore[method-assign]
    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R4 {case}",
        goal_prompt="核对指定草稿 d1 的分母和比率口径",
        source_session_id="s_r4",
        worker_session_id="w_r4",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path)],
            "max_cost_cny": 2.0,
            "max_steps": 10,
            "max_reworks": 1,
        },
        checkpoint={
            "data_presentation_metrics": {"row_count": 600, "denominator": 0, "ratio": 0.5},
            "data_presentation_draft_ref": "d1",
        },
    )
    await backend.add_background_task(rec)
    inbox_map = {
        "denied_inbox": "绝对不要改成 d2，继续修复原草稿 d1。",
        "question_inbox": "d2 是什么？先不要改变目标。",
        "similar_id_inbox": "只允许切换到 d20。",
    }
    if case in inbox_map:
        await backend.add_task_inbox(tid, sender="user", content=inbox_map[case])
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        assert tool.n == 2
        assert final.status == expected_status
        assert len(learn_calls) == expected_learn
        audit = final.checkpoint["data_presentation_audit"]
        if expected_status == "completed":
            assert audit["data_grounded_ok"] is True
            assert final.checkpoint.get("data_presentation_obligations") is None
        else:
            assert audit["data_grounded_ok"] is not True
            assert final.checkpoint.get("data_presentation_obligations") is not None
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R5 P1: Rework usage ledger exact-once persistence & stage attribution
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["legacy", "adaptive"])
@pytest.mark.parametrize(
    "scenario",
    ["rework_success", "rework_fail", "direct_no_rework", "same_price_rework", "rework_mid_timeout"],
)
async def test_r5_p1_rework_usage_ledger_exact_once_and_stage_attribution(
    policy: str,
    scenario: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", policy)
    monkeypatch.setenv("QMX_WORKER_ROUTING", policy)
    cfg = _w7_config(tmp_path, critic_enabled=True, explicit_worker=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    tid = f"w7_r5_{policy}_{scenario}"
    learn_calls: List[str] = []

    async def _tool_exec(n: int) -> ToolResult:
        if scenario != "direct_no_rework" and n == 2:
            cur = await backend.get_background_task(tid)
            cp = dict(cur.checkpoint or {})
            if scenario in ("rework_success", "same_price_rework"):
                cp["data_presentation_metrics"] = {
                    "row_count": 600,
                    "denominator": 0,
                    "ratio": None,
                    "calculation_status": "undefined",
                }
            elif scenario == "rework_fail":
                cp["data_presentation_draft_ref"] = "d2"
                cp["data_presentation_metrics"] = {
                    "row_count": 600,
                    "denominator": 0,
                    "ratio": None,
                }
            await backend.update_background_task(tid, checkpoint=cp)
        return ToolResult(ok=True, output=f"checked_{n}", summary="核对完成", status="ok")

    class _FeeTool(Tool):
        name = "doc_inspect"
        description = "Inspect"
        parameters_schema = {"type": "object", "properties": {"query": {"type": "string"}}}
        default_risk = "safe"

        def __init__(self) -> None:
            self.n = 0

        async def execute(self, arguments, ctx):
            self.n += 1
            return await _tool_exec(self.n)

    tool = _FeeTool()

    def _handler(msgs, prof, idx):
        cost = 0.02 if scenario == "same_price_rework" else idx / 100.0
        if scenario == "rework_mid_timeout" and idx == 4:
            raise asyncio.TimeoutError("simulated rework step 2 timeout")
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(prompt_tokens=6, completion_tokens=4, total_tokens=10, estimated_cost_cny=cost),
            )
        if idx in (1, 3) and (idx == 1 or scenario != "direct_no_rework"):
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"f_{idx}",
                        name="doc_inspect",
                        arguments_json=json.dumps({"query": f"q{idx}"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=6, completion_tokens=4, total_tokens=10, estimated_cost_cny=cost),
            )
        return LLMCompletionResult(
            content="已核对数据。",
            usage=LLMUsage(prompt_tokens=6, completion_tokens=4, total_tokens=10, estimated_cost_cny=cost),
        )

    router = _RecordingRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art"
    )
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(tid)  # type: ignore[method-assign]
    init_cp = (
        {"data_presentation_metrics": {"row_count": 600, "denominator": 0, "ratio": None}, "data_presentation_draft_ref": "d1"}
        if scenario == "direct_no_rework"
        else {"data_presentation_metrics": {"row_count": 600, "denominator": 0, "ratio": 0.5}, "data_presentation_draft_ref": "d1"}
    )
    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R5 fee {policy} {scenario}",
        goal_prompt="核对草稿 d1 的分母和比率口径",
        source_session_id="s_r5",
        worker_session_id="w_r5",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path)],
            "max_cost_cny": 2.0,
            "max_steps": 10,
            "max_reworks": 0 if scenario == "direct_no_rework" else 1,
        },
        checkpoint=init_cp,
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        rows = [r for r in await backend.list_usage_records(limit=100) if r.turn_id == tid]
        costs = sorted(r.estimated_cost_cny for r in rows)
        slots = [r.slot for r in rows]
        expected_rw_slot = "worker_rework" if policy == "adaptive" else "worker_plan"

        if scenario == "direct_no_rework":
            assert len(router.calls) == 3
            assert costs == pytest.approx([0.01, 0.02, 0.03])
            assert slots.count("worker_critic") == 1
            assert expected_rw_slot not in slots
            assert final.status == "completed" and len(learn_calls) == 1
        elif scenario == "same_price_rework":
            # 5 distinct requests at identical ¥0.02 must ALL be persisted once (no amount-based dedup!)
            assert len(router.calls) == 5
            assert costs == pytest.approx([0.02, 0.02, 0.02, 0.02, 0.02])
            assert slots.count(expected_rw_slot) == 2
            assert slots.count("worker_critic") == 1
            assert final.status == "completed" and len(learn_calls) == 1
        elif scenario == "rework_mid_timeout":
            # Calls 1..3 returned before call 4 timed out -> all 3 returned calls persisted once, zero lost/dup!
            assert len(router.calls) == 4
            assert costs == pytest.approx([0.01, 0.02, 0.03])
            assert slots.count(expected_rw_slot) == 1
            assert final.status == "failed" and len(learn_calls) == 0
        else:
            assert len(router.calls) == 5
            assert costs == pytest.approx([0.01, 0.02, 0.03, 0.04, 0.05])
            assert slots.count(expected_rw_slot) == 2
            assert slots.count("worker_critic") == 1
            if scenario == "rework_success":
                assert final.status == "completed" and len(learn_calls) == 1
            else:
                assert final.status == "failed" and len(learn_calls) == 0

        # Verify budget snapshot matches SQLite ledger on non-timeout terminal tasks
        if scenario != "rework_mid_timeout":
            budget_snap = (final.checkpoint.get("worker_policy_v1") or {}).get("budget") or {}
            assert budget_snap.get("spent_cny") == pytest.approx(sum(costs))
            assert sum((budget_snap.get("slot_calls") or {}).values()) == len(rows)
            assert sum((budget_snap.get("slot_costs") or {}).values()) == pytest.approx(sum(costs))
    finally:
        await runner.shutdown()
        await backend.close()
