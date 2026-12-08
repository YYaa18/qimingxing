from __future__ import annotations

import pytest

from brain.config import AppConfig
from brain.llm_router import LLMRouter
from brain.memory.models import BackgroundTaskRecord, new_bg_task_id
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.memory.trigger_store import TriggerRuleRecord, new_trigger_id
from brain.task_runner import BackgroundTaskRunner
from brain.tools.registry import ToolRegistry
from brain.triggers.engine import EventTriggerEngine


def _make_runner(store: SQLiteMemoryStore, tmp_path) -> BackgroundTaskRunner:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "mem.db")
    cfg.background_tasks.auto_resume_on_restart = True
    return BackgroundTaskRunner(
        store,
        LLMRouter(cfg),
        cfg,
        ToolRegistry(),
        artifact_dir=tmp_path / "artifacts",
    )


@pytest.mark.asyncio
async def test_async_approval_parks_and_survives_restart_without_replay(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    runner = _make_runner(store, tmp_path)
    try:
        task_id = new_bg_task_id()
        await store.add_background_task(
            BackgroundTaskRecord(
                task_id=task_id,
                title="[事件] 外部工单",
                goal_prompt="test",
                status="running",
                worker_session_id="sess_w1",
                origin="event_trigger:untrusted_external",
                checkpoint={"step": 1},
            )
        )
        parked = await runner.park_approval(
            task_id,
            tool_name="mcp__gmail__send",
            canonical_args={"to": "ext@example.com"},
            risk_reason="外部邮件发送需人工确认",
            egress_preview="To: ext@example.com",
            ttl_sec=86400,
            now=1000.0,
        )
        assert parked is not None
        assert parked.status == "waiting_approval"
        assert parked.checkpoint["pending_approval"]["allow_remember"] is False

        # Simulate Brain restart: waiting_approval MUST stay parked, never auto-replayed
        runner2 = _make_runner(store, tmp_path)
        await runner2.initialize()
        reloaded = await store.get_background_task(task_id)
        assert reloaded is not None
        assert reloaded.status == "waiting_approval"
        assert runner2.active_count() == 0
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_approval_ttl_expires_and_reject_trips_rule(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    runner = _make_runner(store, tmp_path)
    engine = EventTriggerEngine(store, task_runner=runner)
    runner.on_trigger_approval_outcome = lambda tid, ok: engine.handle_approval_outcome(
        tid, approved=ok
    )
    try:
        rule_id = new_trigger_id()
        await store.upsert_trigger_rule(
            TriggerRuleRecord(
                trigger_id=rule_id,
                connector_id="webhook",
                event_type="webhook.received",
                name="外部通知",
                action_kind="worker_task",
            )
        )

        # Case 1: TTL expiry cancels task cleanly
        t_exp = new_bg_task_id()
        await store.add_background_task(
            BackgroundTaskRecord(
                task_id=t_exp,
                title="expiring",
                goal_prompt="test",
                status="running",
                origin="event_trigger:verified_webhook",
                checkpoint={"trigger_provenance": {"trigger_id": rule_id}},
            )
        )
        await runner.park_approval(
            t_exp,
            tool_name="mcp__slack__post",
            canonical_args={"channel": "#ops"},
            risk_reason="外发消息",
            ttl_sec=120,
            now=1000.0,
        )
        expired = await runner.expire_stale_approvals(now=1200.0)
        assert expired == 1
        rec_exp = await store.get_background_task(t_exp)
        assert rec_exp is not None and rec_exp.status == "cancelled"

        # Case 2: 3 consecutive rejections pause rule
        for _ in range(3):
            tid = new_bg_task_id()
            await store.add_background_task(
                BackgroundTaskRecord(
                    task_id=tid,
                    title="reject-me",
                    goal_prompt="test",
                    status="running",
                    origin="event_trigger:untrusted_external",
                    checkpoint={"trigger_provenance": {"trigger_id": rule_id}},
                )
            )
            await runner.park_approval(
                tid,
                tool_name="mcp__mail__send",
                canonical_args={},
                risk_reason="外发",
                ttl_sec=3600,
                now=2000.0,
            )
            ok, _ = await runner.resolve_approval(tid, approved=False, now=2010.0)
            assert ok is True
        rule = await store.get_trigger_rule(rule_id)
        assert rule is not None and rule.status == "paused"
    finally:
        await store.close()
