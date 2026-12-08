from __future__ import annotations

import asyncio
import pytest

from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.memory.trigger_store import TriggerRuleRecord, new_trigger_id
from brain.triggers.adapters.file_watch import FileWatchAdapter
from brain.triggers.engine import EventTriggerEngine


@pytest.mark.asyncio
async def test_file_watch_debounces_rapid_writes_and_blocks_secrets(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    notices = []

    async def _on_notice(payload):
        notices.append(payload)

    engine = EventTriggerEngine(store, on_notice=_on_notice)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    try:
        tid = new_trigger_id()
        await store.upsert_trigger_rule(
            TriggerRuleRecord(
                trigger_id=tid,
                connector_id="local_fs",
                event_type="file.created",
                name="收件箱通知",
                action_kind="proactive_notice",
                source_config={"paths": [str(inbox)]},
                cooldown_sec=0,
            )
        )
        adapter = FileWatchAdapter(engine, default_dirs=[str(inbox)], debounce_sec=0.08)
        await adapter.reload_rules()

        # Blocked credential / noise paths never schedule events
        assert adapter.notify_fs_change(str(inbox / ".DS_Store")) is False
        assert adapter.notify_fs_change(str(inbox / "draft.tmp")) is False
        assert adapter.notify_fs_change(str(inbox / ".env")) is False
        assert adapter.notify_fs_change("/Users/alice/.ssh/id_rsa") is False

        # Rapid writes to the same file coalesce into 1 debounced event
        target = inbox / "invoice.pdf"
        for i in range(5):
            target.write_text(f"chunk-{i}", encoding="utf-8")
            assert adapter.notify_fs_change(str(target), event_type="file.created") is True
            await asyncio.sleep(0.01)

        await adapter.flush_pending_now()
        assert len(notices) == 1
        assert "invoice.pdf" in notices[0].content
    finally:
        await store.close()
