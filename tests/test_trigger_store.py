from __future__ import annotations

import asyncio
import time
import pytest

from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.memory.threaded import ThreadedMemoryBackend
from brain.memory.trigger_store import (
    ConnectorStateRecord,
    TriggerEventRecord,
    TriggerRuleRecord,
    new_event_id,
    new_trigger_id,
)


@pytest.mark.asyncio
async def test_trigger_event_dedup_is_atomic(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    try:
        tid = new_trigger_id()

        async def _insert() -> tuple[bool, str]:
            inserted, record = await store.record_trigger_event_if_new(
                TriggerEventRecord(
                    event_id=new_event_id(),
                    trigger_id=tid,
                    dedup_key="webhook:req-001",
                    payload_sha256="abc123",
                    trust_tier="verified_webhook",
                    decision="dispatched",
                )
            )
            return inserted, record.event_id

        results = await asyncio.gather(*[_insert() for _ in range(5)])
        assert sum(inserted for inserted, _ in results) == 1
        assert sum(not inserted for inserted, _ in results) == 4
        persisted_event_id = next(record_id for inserted, record_id in results if inserted)
        assert all(record_id == persisted_event_id for _, record_id in results)
        assert await store.count_recent_dispatched_events(tid, since_ts=0.0) == 1
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_cursor_and_rule_persist_across_reopen(tmp_path) -> None:
    db_file = tmp_path / "mem.db"
    store = SQLiteMemoryStore(db_file)
    await store.initialize()
    tid = new_trigger_id()
    try:
        rule = TriggerRuleRecord(
            trigger_id=tid,
            connector_id="local_fs",
            event_type="file.created",
            name="收件箱新文件入表",
            action_kind="sheet_row",
            source_config={"paths": ["~/Desktop/给启明星"]},
            action_config={"sheet_path": "inbox.qtable.json"},
            trust_tier="local_event",
        )
        await store.upsert_trigger_rule(rule)
        await store.set_trigger_cursor(tid, "cursor_v42")
    finally:
        await store.close()

    reopened = SQLiteMemoryStore(db_file)
    await reopened.initialize()
    try:
        loaded = await reopened.get_trigger_rule(tid)
        assert loaded is not None
        assert loaded.name == "收件箱新文件入表"
        assert loaded.action_kind == "sheet_row"
        assert await reopened.get_trigger_cursor(tid) == "cursor_v42"
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_store_rejects_plaintext_secrets_in_rule_and_state(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    try:
        with pytest.raises(ValueError, match="Plaintext secret field"):
            await store.upsert_connector_state(
                ConnectorStateRecord(
                    connector_id="webhook",
                    enabled=True,
                    settings={"nested": {"api_key": "sk-12345"}},
                )
            )

        with pytest.raises(ValueError, match="Plaintext secret field"):
            await store.upsert_trigger_rule(
                TriggerRuleRecord(
                    trigger_id=new_trigger_id(),
                    connector_id="webhook",
                    event_type="webhook.received",
                    name="bad rule",
                    action_kind="proactive_notice",
                    source_config={"access_token": "tok-abc"},
                )
            )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_threaded_backend_proxies_trigger_store_methods(tmp_path) -> None:
    raw = SQLiteMemoryStore(tmp_path / "mem.db")
    backend = ThreadedMemoryBackend(raw)
    await backend.initialize()
    try:
        tid = new_trigger_id()
        await backend.upsert_trigger_rule(
            TriggerRuleRecord(
                trigger_id=tid,
                connector_id="webhook",
                event_type="webhook.received",
                name="threaded check",
                action_kind="proactive_notice",
            )
        )
        updated = await backend.update_trigger_rule_status(
            tid, status="paused", consecutive_rejections=3, last_triggered_at=time.time()
        )
        assert updated is not None
        assert updated.status == "paused"
        assert updated.consecutive_rejections == 3
    finally:
        await backend.close()
