from __future__ import annotations

import pytest

from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.memory.trigger_store import TriggerRuleRecord, new_trigger_id
from brain.triggers.adapters.macos_native import MacOSNativeEventAdapter
from brain.triggers.engine import EventTriggerEngine


@pytest.mark.asyncio
async def test_macos_adapter_noop_on_non_macos(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    engine = EventTriggerEngine(store)
    try:
        adapter = MacOSNativeEventAdapter(engine, platform_name="linux")
        assert adapter.is_supported is False
        await adapter.start()
        assert await adapter.poll_once() == 0
        await adapter.stop()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_macos_adapter_emits_upcoming_calendar_once(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    notices = []

    async def _on_notice(payload):
        notices.append(payload)

    async def _fake_calendar(start_ts: float, end_ts: float):
        return [{"uid": "ev-99", "title": "周会评审", "start_at": "2026-12-08T14:00:00"}]

    engine = EventTriggerEngine(store, on_notice=_on_notice)
    try:
        await store.upsert_trigger_rule(
            TriggerRuleRecord(
                trigger_id=new_trigger_id(),
                connector_id="macos_native",
                event_type="calendar.upcoming",
                name="会前提醒",
                action_kind="proactive_notice",
                cooldown_sec=0,
            )
        )
        adapter = MacOSNativeEventAdapter(
            engine,
            fetch_upcoming_events=_fake_calendar,
            platform_name="darwin",
        )
        assert await adapter.poll_once(now=1000.0) == 1
        # Polling again for the same meeting is deduped
        assert await adapter.poll_once(now=1010.0) == 0
        assert len(notices) == 1
    finally:
        await store.close()
