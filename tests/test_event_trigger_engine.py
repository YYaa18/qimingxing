from __future__ import annotations

from types import SimpleNamespace
import pytest

from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.memory.trigger_store import TriggerRuleRecord, new_trigger_id
from brain.triggers.engine import EventTriggerEngine
from brain.triggers.models import NormalizedTriggerEvent


class _FakeTaskRunner:
    def __init__(self) -> None:
        self.submitted = []
        self.provenance = {}

    async def submit(self, **kwargs):
        task_id = f"bg_fake_{len(self.submitted) + 1}"
        self.submitted.append({"task_id": task_id, **kwargs})
        return SimpleNamespace(task_id=task_id)

    async def attach_trigger_provenance(self, task_id: str, prov: dict) -> None:
        self.provenance[task_id] = prov


@pytest.mark.asyncio
async def test_dispatch_three_action_kinds_and_dedup(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    notices = []
    sheet_calls = []
    runner = _FakeTaskRunner()

    async def _on_notice(payload):
        notices.append(payload)

    async def _on_sheet(sheet_path: str, row_id: str, trigger: str):
        sheet_calls.append((sheet_path, row_id, trigger))
        return "ok"

    engine = EventTriggerEngine(
        store,
        task_runner=runner,
        on_notice=_on_notice,
        on_sheet_row_trigger=_on_sheet,
    )
    try:
        r_notice = TriggerRuleRecord(
            trigger_id=new_trigger_id(),
            connector_id="webhook",
            event_type="webhook.received",
            name="通知规则",
            action_kind="proactive_notice",
            cooldown_sec=0,
        )
        r_sheet = TriggerRuleRecord(
            trigger_id=new_trigger_id(),
            connector_id="webhook",
            event_type="webhook.received",
            name="智能表规则",
            action_kind="sheet_row",
            action_config={"sheet_path": "inbox.qtable.json", "row_id": "row_1"},
            cooldown_sec=0,
        )
        r_worker = TriggerRuleRecord(
            trigger_id=new_trigger_id(),
            connector_id="webhook",
            event_type="webhook.received",
            name="Worker规则",
            action_kind="worker_task",
            action_config={"packs": ["dev_ops", "knowledge_wiki"], "goal_template": "摘要工单"},
            trust_tier="untrusted_external",
            cooldown_sec=0,
        )
        for r in (r_notice, r_sheet, r_worker):
            await store.upsert_trigger_rule(r)

        event = NormalizedTriggerEvent(
            connector_id="webhook",
            event_type="webhook.received",
            dedup_key="wh:evt-100",
            verified_identity="ci-bot",
            payload={"title": "Build failed"},
            trust_tier="untrusted_external",
        )
        decisions = await engine.ingest(event, now=1000.0)
        assert len(decisions) == 3
        assert all(d.decision == "dispatched" for d in decisions)
        assert len({d.event_id for d in decisions}) == 3
        assert len(notices) == 1
        assert sheet_calls == [("inbox.qtable.json", "row_1", "event")]
        assert len(runner.submitted) == 1
        mandate = runner.submitted[0]["mandate"]
        assert mandate["origin"] == "event_trigger:untrusted_external"
        assert "dev_ops" not in mandate["allowed_packs"]
        assert mandate["shell_policy"] == "deny"

        # Second ingestion of same dedup_key must be deduped
        replay = await engine.ingest(event, now=1001.0)
        assert all(d.decision == "deduped" for d in replay)
        assert {d.event_id for d in replay} == {d.event_id for d in decisions}
        assert replay[-1].linked_task_id == decisions[-1].linked_task_id
        assert len(runner.submitted) == 1
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_three_consecutive_rejections_trip_circuit_breaker(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    notices = []

    async def _on_notice(payload):
        notices.append(payload)

    engine = EventTriggerEngine(store, on_notice=_on_notice)
    try:
        tid = new_trigger_id()
        await store.upsert_trigger_rule(
            TriggerRuleRecord(
                trigger_id=tid,
                connector_id="webhook",
                event_type="webhook.received",
                name="敏感规则",
                action_kind="worker_task",
            )
        )
        r1 = await engine.handle_approval_outcome(tid, approved=False)
        assert r1 is not None and r1.status == "active" and r1.consecutive_rejections == 1
        r2 = await engine.handle_approval_outcome(tid, approved=False)
        assert r2 is not None and r2.status == "active" and r2.consecutive_rejections == 2
        r3 = await engine.handle_approval_outcome(tid, approved=False)
        assert r3 is not None and r3.status == "paused" and r3.consecutive_rejections == 3
        assert len(notices) == 1
        assert "自动暂停" in notices[0].title
    finally:
        await store.close()
