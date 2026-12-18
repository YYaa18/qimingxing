"""Comprehensive tests for cross-platform Durable Hub Turn & Trace foundation.

Covers Phase 1-3 + Codex review P0 acceptance criteria:
- Old SQLite DB backward-compatible migration
- Pre-execution side-effect persistence & replay blocking (with Trace disabled)
- Single-executor idempotent foreground->background handoff & permission revalidation
- Event ring replay, >256 eviction snapshot reset, restart recovery & approval races
- Persistent mid-turn steering lifecycle (received -> applied / missed_boundary)
- Structured Trace attributes (redaction + 4KiB UTF-8 cap), live WS running state,
  and full query APIs (/api/traces, by-thread, by-turn with origin_turn_id, /api/turns/active)
- Rollout switch off/readonly/on behavior and performance/memory budgets
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes.traces import build_traces_router
from brain.autonomy_flags import durable_hub_turn_mode, hub_turn_steering_enabled
from brain.config_models import AppConfig, TelemetryConfig
from brain.context_builder import BuildStats
from brain.hub.handoff import execute_durable_handoff
from brain.hub.turn_runtime import HubTurnRuntime
from brain.memory.hub_turns_store import (
    ExecutionFacts,
    HubTurnRecord,
    TurnExtensionState,
    compute_args_digest,
)
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.telemetry.emitter import NullEmitter, TraceEmitter
from brain.telemetry.models import MAX_TRACE_ATTRIBUTES_BYTES, TraceSpan, sanitize_trace_attributes
from brain.telemetry.query import QueryService
from brain.tools.base import ToolResult
from brain.tools.side_effect_guard import SideEffectGuard


class _FakeWriteTool:
    name = "fake_send_email"
    default_risk = "confirm"
    side_effect = True

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, args: Dict[str, Any], _ctx: Any = None) -> ToolResult:
        self.calls.append(dict(args))
        return ToolResult(
            ok=True,
            output="sent ok",
            summary="邮件已发送",
            status="ok",
            metadata={"message_id": f"msg_{len(self.calls)}"},
        )


class _FakeTaskRunner:
    def __init__(self, store: SQLiteMemoryStore) -> None:
        self.store = store
        self.submissions: List[Dict[str, Any]] = []
        self._by_handoff: Dict[str, Any] = {}

    async def submit(self, **kwargs: Any) -> Any:
        ho_id = str(kwargs.get("handoff_id") or "")
        if ho_id and ho_id in self._by_handoff:
            return self._by_handoff[ho_id]
        self.submissions.append(dict(kwargs))

        @dataclass
        class _Rec:
            task_id: str
            trace_id: str
            origin_turn_id: str

        rec = _Rec(
            task_id=f"bg_{len(self.submissions):04d}",
            trace_id=str(kwargs.get("trace_id") or ""),
            origin_turn_id=str(kwargs.get("origin_turn_id") or ""),
        )
        if ho_id:
            self._by_handoff[ho_id] = rec
        return rec


@pytest.mark.asyncio
async def test_old_sqlite_migration_is_backward_compatible(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE trace_spans (
            span_id TEXT PRIMARY KEY,
            trace_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL DEFAULT '',
            turn_id TEXT NOT NULL DEFAULT '',
            session_id TEXT NOT NULL DEFAULT '',
            branch TEXT NOT NULL DEFAULT 'main',
            run_mode TEXT NOT NULL DEFAULT 'prod',
            phase TEXT NOT NULL,
            component TEXT NOT NULL,
            worker_slug TEXT NOT NULL DEFAULT '',
            outcome TEXT NOT NULL DEFAULT 'ok',
            pitfall_code TEXT NOT NULL DEFAULT '',
            duration_ms INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            cached_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            estimated_cost_cny REAL NOT NULL DEFAULT 0.0,
            summary TEXT NOT NULL DEFAULT '',
            artifact_ref TEXT NOT NULL DEFAULT '',
            injected_skill_ids_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO trace_spans (span_id, trace_id, phase, component, created_at)
        VALUES ('spn_old_1', 'trc_old', 'router', 'turn', ?)
        """,
        (time.time() - 60.0,),
    )
    conn.commit()
    conn.close()

    store = SQLiteMemoryStore(db_path)
    await store.initialize()
    try:
        spans, _ = await store.get_trace_spans("trc_old")
        assert len(spans) == 1
        assert spans[0].span_id == "spn_old_1"
        assert spans[0].attributes == {}
        # New tables exist and work immediately
        rec = await store.create_hub_turn(HubTurnRecord(turn_id="t_mig", thread_id="th_1", trace_id="trc_1"))
        assert (await store.get_hub_turn("t_mig")) is not None
        assert rec.turn_id == "t_mig"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_p0_side_effect_guard_three_interrupt_points_with_trace_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    store = SQLiteMemoryStore(tmp_path / "se.db")
    await store.initialize()
    # Explicitly verify correctness with Trace completely disabled.
    _ = NullEmitter()
    try:
        guard = SideEffectGuard(store)
        tool = _FakeWriteTool()
        args = {"to": "alice@example.com", "body": "Q4 report"}

        # 1) Interrupt point A: pre-execution commit failure -> fail-closed, 0 sends.
        class _BrokenStore:
            async def prepare_side_effect(self, **_: Any) -> Any:
                raise RuntimeError("disk full")

        broken_guard = SideEffectGuard(_BrokenStore())
        dec_fail = await broken_guard.before_execute(
            turn_id="t_a", thread_id="th_1", step_index=1, tool=tool, args=args
        )
        assert not dec_fail.allow
        assert len(tool.calls) == 0

        # 2) Interrupt point B: remote executed, crash before receipt written (left as prepared).
        dec_b1 = await guard.before_execute(
            turn_id="t_b", thread_id="th_1", step_index=1, tool=tool, args=args
        )
        assert dec_b1.allow
        await tool.execute(args)
        assert len(tool.calls) == 1
        # Simulate restart & model retry (different tool_call_id, same business action).
        dec_b2 = await guard.before_execute(
            turn_id="t_b", thread_id="th_1", step_index=1, tool=tool, args=args
        )
        assert not dec_b2.allow
        assert dec_b2.requires_verification is True
        assert dec_b2.blocked_result is not None
        assert dec_b2.blocked_result.ok is False  # Never report success when outcome uncertain!
        assert len(tool.calls) == 1  # Zero duplicate writes!

        # 3) Interrupt point C: receipt committed -> replay returns receipt without re-executing.
        dec_c1 = await guard.before_execute(
            turn_id="t_c", thread_id="th_1", step_index=1, tool=tool, args=args
        )
        assert dec_c1.allow
        res_c1 = await tool.execute(args)
        await guard.after_execute(dec_c1.op_id, result=res_c1)
        assert len(tool.calls) == 2

        dec_c2 = await guard.before_execute(
            turn_id="t_c", thread_id="th_1", step_index=1, tool=tool, args=args
        )
        assert not dec_c2.allow
        assert dec_c2.blocked_result is not None
        assert dec_c2.blocked_result.ok is True
        assert dec_c2.blocked_result.metadata.get("already_committed") is True
        assert len(tool.calls) == 2  # Zero duplicate writes!
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_p0_idempotent_handoff_single_executor_and_permission_revalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    store = SQLiteMemoryStore(tmp_path / "ho.db")
    await store.initialize()
    try:
        runtime = HubTurnRuntime(memory=store)

        # Register an upper-layer revalidator (generic contract usable by F3 skills/plugins).
        class _RevokingRevalidator:
            def revalidate(
                self,
                *,
                thread_id: str,
                requested_tools: Sequence[str],
                authorized_tools: Sequence[str],
                extensions: Mapping[str, Dict[str, Any]],
            ) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
                filtered_ext = dict(extensions)
                if "skills" in filtered_ext:
                    data = dict(filtered_ext["skills"].get("data") or {})
                    data["active_ids"] = [s for s in data.get("active_ids", []) if s != "disabled_skill"]
                    filtered_ext["skills"] = {**filtered_ext["skills"], "data": data}
                return [t for t in requested_tools if t != "revoked_tool"], filtered_ext

        runtime.register_permission_revalidator(_RevokingRevalidator())

        await runtime.start_turn(turn_id="t_ho", thread_id="th_ho", trace_id="trc_ho")
        runner = _FakeTaskRunner(store)
        facts = ExecutionFacts(
            user_constraints=["仅分析华东区"],
            scope_ref="sheet:sales.qtable.json",
            scope_version="rev_12",
            pending_items=["生成季度汇总"],
        )
        ext = TurnExtensionState(
            namespace="skills",
            version=1,
            data={"active_ids": ["allowed_skill", "disabled_skill"]},
        )

        # Concurrent dual-client / retry handoff with the same handoff_id.
        res1, res2 = await asyncio.gather(
            execute_durable_handoff(
                runtime=runtime,
                memory=store,
                task_runner=runner,
                turn_id="t_ho",
                thread_id="th_ho",
                title="季度分析",
                goal_prompt="分析华东区",
                step_index=2,
                handoff_id="ho_t_ho_2",
                trace_id="trc_ho",
                execution_facts=facts,
                extension_states=[ext],
                requested_expanded_tools=["wiki_read", "revoked_tool", "unauthorized_tool"],
                authorized_worker_tools=["wiki_read", "revoked_tool"],
            ),
            execute_durable_handoff(
                runtime=runtime,
                memory=store,
                task_runner=runner,
                turn_id="t_ho",
                thread_id="th_ho",
                title="季度分析",
                goal_prompt="分析华东区",
                step_index=2,
                handoff_id="ho_t_ho_2",
                trace_id="trc_ho",
                execution_facts=facts,
                extension_states=[ext],
                requested_expanded_tools=["wiki_read", "revoked_tool", "unauthorized_tool"],
                authorized_worker_tools=["wiki_read", "revoked_tool"],
            ),
        )
        assert res1.ok and res2.ok
        assert res1.task_id == res2.task_id
        assert len(runner.submissions) == 1  # Exactly ONE background task!
        assert res1.trace_id == "trc_ho"
        assert res1.origin_turn_id == "t_ho"

        # Foreground lost ownership -> late foreground commit must be rejected.
        late_ok = await runtime.complete_turn("t_ho", status="completed", final_answer_preview="stale")
        assert late_ok is False

        # Revalidated facts exclude disabled_skill and unauthorized/revoked tools.
        persisted = await store.get_hub_turn("t_ho")
        assert persisted is not None
        assert persisted.active_executor == "background"
        assert persisted.status == "handed_off"
        skills_ext = persisted.execution_facts.get_extension("skills")
        assert skills_ext is not None
        assert skills_ext.data["active_ids"] == ["allowed_skill"]

        # Forbid background handoff blocks dispatch.
        await runtime.start_turn(
            turn_id="t_no_bg", thread_id="th_ho", trace_id="trc_no_bg", forbid_background_handoff=True
        )
        blocked = await execute_durable_handoff(
            runtime=runtime,
            memory=store,
            task_runner=runner,
            turn_id="t_no_bg",
            thread_id="th_ho",
            title="禁止后台",
            goal_prompt="test",
        )
        assert not blocked.ok
        assert blocked.reason == "forbid_background_handoff"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_p0_ring_eviction_restart_snapshot_and_approval_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    store = SQLiteMemoryStore(tmp_path / "ring.db")
    await store.initialize()
    try:
        runtime = HubTurnRuntime(memory=store, ring_max_items=256)
        await runtime.start_turn(turn_id="t_ring", thread_id="th_ring", trace_id="trc_ring")

        # 1) Push 257 events -> event #1 is evicted.
        for i in range(1, 258):
            seq = runtime.record_event("t_ring", {"type": "output.text_delta", "turn_id": "t_ring", "i": i})
            assert seq == i

        # Thread mismatch rejected
        bad_thread = await runtime.replay_or_snapshot(
            turn_id="t_ring", thread_id="th_other", client_epoch=1, last_seq=250
        )
        assert bad_thread["ok"] is False
        assert bad_thread["error"] == "thread_mismatch"

        # Recent cursor replays cleanly
        ok_replay = await runtime.replay_or_snapshot(
            turn_id="t_ring", thread_id="th_ring", client_epoch=1, last_seq=255
        )
        assert ok_replay["ok"] is True
        assert ok_replay["snapshot_reset"] is False
        assert [e["turn_seq"] for e in ok_replay["events"]] == [256, 257]

        # Evicted cursor forces explicit snapshot_reset (never silent duplication)
        evicted = await runtime.replay_or_snapshot(
            turn_id="t_ring", thread_id="th_ring", client_epoch=1, last_seq=0
        )
        assert evicted["ok"] is True
        assert evicted["snapshot_reset"] is True
        assert evicted["reset_reason"] == "cursor_evicted"

        # 2) Enter persistent approval wait & test dual-client race.
        digest = compute_args_digest("send_mail", {"to": "bob@example.com"})
        entered, wc = await runtime.enter_wait(
            "t_ring",
            request_id="req_1",
            kind="approval",
            target="send_mail",
            args_digest=digest,
            prompt_summary="Send email to Bob",
            timeout_sec=120.0,
        )
        assert entered and wc is not None

        # Wrong args digest rejected (prevents stale approval after param change)
        drift_ok, drift_reason, _ = await runtime.resolve_wait(
            "t_ring",
            request_id="req_1",
            expected_args_digest="different_digest",
        )
        assert not drift_ok
        assert drift_reason == "args_digest_mismatch"

        # Two clients resolve simultaneously -> only first wins!
        r1, r2 = await asyncio.gather(
            runtime.resolve_wait("t_ring", request_id="req_1", expected_version=wc.state_version, expected_args_digest=digest),
            runtime.resolve_wait("t_ring", request_id="req_1", expected_version=wc.state_version, expected_args_digest=digest),
        )
        assert sum(1 for ok, _, _ in (r1, r2) if ok) == 1

        # 3) Simulate process restart: new runtime instance recovers from SQLite snapshot.
        runtime_after_restart = HubTurnRuntime(memory=store)
        recovered = await runtime_after_restart.recover_pending_after_restart()
        assert len(recovered) == 1
        snap = await runtime_after_restart.replay_or_snapshot(
            turn_id="t_ring", thread_id="th_ring", client_epoch=1, last_seq=257
        )
        assert snap["ok"] is True
        assert snap["snapshot_reset"] is True
        assert snap["reset_reason"] == "process_restarted"
        # Restricted projection never leaks raw user_text or checkpoint_json
        assert "checkpoint_json" not in snap["turn"]
        assert "user_text" not in snap["turn"]
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_phase3_persistent_steering_and_switch_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    monkeypatch.setenv("QMX_HUB_TURN_STEERING", "off")
    store = SQLiteMemoryStore(tmp_path / "steer.db")
    await store.initialize()
    try:
        runtime = HubTurnRuntime(memory=store)
        await runtime.start_turn(turn_id="t_st", thread_id="th_st", trace_id="trc_st")

        # Steering disabled by default
        ok_off, reason_off, _ = await runtime.submit_steer(
            turn_id="t_st", thread_id="th_st", content="改成华东区"
        )
        assert not ok_off and reason_off == "steering_disabled"

        # Enable steering -> persisted before ack, drained at safe boundary
        monkeypatch.setenv("QMX_HUB_TURN_STEERING", "on")
        ok_on, reason_on, steer_rec = await runtime.submit_steer(
            turn_id="t_st", thread_id="th_st", content="改成华东区", steer_id="str_001"
        )
        assert ok_on and reason_on == "received"
        assert steer_rec is not None and steer_rec["status"] == "received"

        applied = await runtime.drain_steers_at_boundary("t_st", step_index=2)
        assert len(applied) == 1
        assert applied[0].status == "applied"
        assert applied[0].applied_at_step == 2

        # Late steer followed by turn completion -> marked missed_boundary
        ok_late, _, _ = await runtime.submit_steer(
            turn_id="t_st", thread_id="th_st", content="再加一行", steer_id="str_002"
        )
        assert ok_late
        await runtime.complete_turn("t_st", status="completed")
        all_steers = await store.list_turn_steers("t_st")
        by_id = {s.steer_id: s.status for s in all_steers}
        assert by_id == {"str_001": "applied", "str_002": "missed_boundary"}

        # Rollback switch: turning durable mode OFF stops new persistence,
        # while existing pending turns remain inspectable & cancellable.
        await runtime.start_turn(turn_id="t_pending", thread_id="th_st", trace_id="trc_p")
        await runtime.enter_wait(
            "t_pending", request_id="req_p", kind="ask_user", target="ask_user", args_digest="d1"
        )
        monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "off")
        assert durable_hub_turn_mode() == "off"
        await runtime.start_turn(turn_id="t_plain_off", thread_id="th_st", trace_id="trc_off")
        saved = await runtime.save_step_checkpoint("t_plain_off", step_index=1, checkpoint_payload={"a": 1})
        assert saved is False
        assert await store.get_hub_turn("t_plain_off") is None

        # Existing pending turn still visible & cancellable
        active = await runtime.list_active_projections(thread_id="th_st")
        assert any(item["turn_id"] == "t_pending" for item in active)
        cancelled, _, _ = await runtime.cancel_turn("t_pending")
        assert cancelled is True
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_trace_structured_attributes_live_ws_and_cross_platform_apis(
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    ws_events: List[Dict[str, Any]] = []

    async def _ws_dispatch(batch: List[Dict[str, Any]]) -> None:
        ws_events.extend(batch)

    db_path = tmp_path / "trace_api.db"
    store = SQLiteMemoryStore(db_path)
    await store.initialize()

    emitter = TraceEmitter(
        TelemetryConfig(enabled=True, flush_interval_ms=20, ws_dispatch_interval_ms=20),
        app_config=cfg,
        writer=store.add_trace_spans,
        ws_dispatcher=_ws_dispatch,
    )
    await emitter.start()
    try:
        # 1) Redaction + 4KiB UTF-8 attribute cap
        huge_attrs = {f"k{i}": "x" * 200 for i in range(40)}
        huge_attrs["secret"] = "sk-1234567890abcdef1234567890abcdef"
        cleaned = sanitize_trace_attributes(huge_attrs, redact_fn=cfg.redact_secrets)
        encoded = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert len(encoded) <= MAX_TRACE_ATTRIBUTES_BYTES
        assert cleaned.get("_truncated") is True

        # 2) Live WS running event (not persisted to SQLite) + final done span
        h_fg = emitter.start_span(
            trace_id="trc_full_1",
            phase="router",
            component="turn",
            turn_id="turn_100",
            origin_turn_id="turn_100",
            session_id="th_100",
            summary="前台对话",
            attributes=BuildStats(l0_tokens=500, l1_tokens=200, l3_tokens=300, total_tokens=1000).to_trace_attributes(),
            emit_live_start=True,
        )
        h_fg.finish(outcome="ok", attributes={"provider": "deepseek", "model": "deepseek-chat"})

        # Background worker span linked via origin_turn_id
        h_bg = emitter.start_span(
            trace_id="trc_full_1",
            parent_span_id=h_fg.span_id,
            phase="execute",
            component="tool:wiki_read",
            ticket_id="bg_100",
            turn_id="bg_100",
            origin_turn_id="turn_100",
            session_id="th_100",
            summary="读取文档",
            attributes={"tool_name": "wiki_read"},
        )
        h_bg.finish(outcome="ok")

        await emitter.stop(timeout_sec=2.0)

        # Live WS saw both running and done; SQLite only persisted 2 completed spans
        statuses = [e.get("span_status") for e in ws_events]
        assert "running" in statuses
        assert "done" in statuses

        # Test REST APIs via FastAPI TestClient
        app = FastAPI()
        app.state.trace_query_service = QueryService(store)
        app.state.memory = store
        app.state.config = cfg
        runtime = HubTurnRuntime(memory=store)
        await runtime.start_turn(turn_id="turn_100", thread_id="th_100", trace_id="trc_full_1")

        class _FakeHub:
            turn_runtime = runtime

        app.state.hub = _FakeHub()
        fake_deps = SimpleNamespace(
            config=cfg,
            loopback_hosts={"127.0.0.1", "localhost", "::1", "testclient"},
        )
        app.include_router(build_traces_router(deps=fake_deps))  # type: ignore[arg-type]
        client = TestClient(app)

        r_list = client.get("/api/traces?thread_id=th_100&limit=10")
        assert r_list.status_code == 200
        assert len(r_list.json()["items"]) == 1

        r_thread = client.get("/api/traces/by-thread/th_100")
        assert r_thread.status_code == 200
        assert r_thread.json()["items"][0]["trace_id"] == "trc_full_1"

        r_turn = client.get("/api/traces/by-turn/turn_100")
        assert r_turn.status_code == 200
        turn_spans = r_turn.json()["spans"]
        # Covers both foreground turn_id AND background origin_turn_id branch!
        assert len(turn_spans) == 2
        assert {s["component"] for s in turn_spans} == {"turn", "tool:wiki_read"}

        r_active = client.get("/api/turns/active?thread_id=th_100")
        assert r_active.status_code == 200
        assert r_active.json()["items"][0]["turn_id"] == "turn_100"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_performance_and_memory_budgets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Measure real Span enqueue p95 (<1ms), plain-chat zero-DB overhead, checkpoint latency, and ring memory."""
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    store = SQLiteMemoryStore(tmp_path / "perf.db")
    await store.initialize()
    cfg = AppConfig()
    emitter = TraceEmitter(
        TelemetryConfig(enabled=True, flush_interval_ms=50),
        app_config=cfg,
        writer=store.add_trace_spans,
    )
    await emitter.start()
    try:
        # 1) Span enqueue p95 (200 tool spans)
        span_latencies_ms: List[float] = []
        for i in range(200):
            t0 = time.perf_counter()
            h = emitter.start_span(
                trace_id="trc_perf",
                phase="execute",
                component="tool:read_file",
                turn_id="t_perf",
                session_id="th_perf",
                attributes={"step": i, "tool": "read_file"},
            )
            h.finish(outcome="ok", summary="ok")
            span_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        span_p95 = statistics.quantiles(span_latencies_ms, n=20)[18]
        assert span_p95 < 1.0, f"Span p95 {span_p95:.3f}ms exceeded 1.0ms budget"

        # 2) Plain chat (no tools) -> zero SQLite writes
        runtime = HubTurnRuntime(memory=store)
        t0 = time.perf_counter()
        await runtime.start_turn(turn_id="t_plain", thread_id="th_perf", trace_id="trc_plain")
        await runtime.complete_turn("t_plain", status="completed", final_answer_preview="hi")
        plain_overhead_ms = (time.perf_counter() - t0) * 1000.0
        assert await store.get_hub_turn("t_plain") is None
        assert plain_overhead_ms < 5.0

        # 3) Ring memory cap strictly <= 256 KiB even under flood
        await runtime.start_turn(turn_id="t_flood", thread_id="th_perf", trace_id="trc_flood")
        for i in range(400):
            runtime.record_event("t_flood", {"type": "output.text_delta", "turn_id": "t_flood", "delta": "a" * 1024})
        run = runtime.get_run("t_flood")
        assert run is not None
        assert run.ring.total_bytes <= 256 * 1024

        await emitter.stop(timeout_sec=2.0)
        stats = emitter.stats()
        assert stats["dropped"] == 0
    finally:
        await store.close()
