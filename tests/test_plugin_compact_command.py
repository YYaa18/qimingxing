from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.context_builder import ContextBuilder
from brain.hub import Hub
from brain.hub.builtin_commands import execute_builtin_command, resolve_builtin_command
from brain.llm_router import LLMRouter
from brain.memory.sqlite_store import SQLiteMemoryStore


class FakeConn:
    def __init__(self) -> None:
        self.client_id = "body"
        self.client_type = "test"
        self.role = "body"
        self.session_id = ""
        self.active_turn_id = None
        self.active_thread_id = None
        self.active_task = None
        self.capabilities = SimpleNamespace(mirror_turns=True)
        self.sent = []

    async def send_envelope(self, envelope) -> None:
        self.sent.append(envelope)


class CountingRouter(LLMRouter):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.stream_calls = 0

    async def stream_chat(self, messages, profile_name=None, **kwargs):
        self.stream_calls += 1
        yield "normal answer"


def _config() -> AppConfig:
    config = AppConfig(
        default_profile="mock",
        profiles={"mock": ProfileConfig(name="mock", label="Mock", provider="mock", model="mock-v1")},
    )
    config.audio.enabled = False
    config.memory.extraction.enabled = False
    return config


@pytest.mark.asyncio
async def test_compact_is_atomic_deterministic_and_preserves_l1(tmp_path: Path) -> None:
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    await backend.initialize()
    try:
        session = await backend.get_or_create_session("thread-compact", title="compact")
        first = await backend.append_message(session_id=session.session_id, turn_id="t1", role="user", content="Remember the launch date")
        second = await backend.append_message(session_id=session.session_id, turn_id="t1", role="assistant", content="Launch is on Friday; see https://example.com/launch")
        # This independent extractor cursor must not be advanced by /compact.
        await backend.update_session_summary(session.session_id, "extractor summary", first.msg_id)
        builder = ContextBuilder()
        builder._l1_snapshots[(session.session_id, 2048)] = "stable L1 profile"
        builder._recent_anchors[session.session_id] = "stale L2 anchor"
        before_l1 = dict(builder._l1_snapshots)

        result = await execute_builtin_command(
            resolve_builtin_command("/compact"),
            {
                "thread_id": session.session_id,
                "memory_backend": backend,
                "context_builder": builder,
            },
        )

        updated = await backend.get_session(session.session_id)
        assert updated.compacted_up_to_msg_id == second.msg_id
        assert updated.last_summarized_msg_id == first.msg_id
        assert "Launch is on Friday" in updated.rolling_summary
        assert "extractor summary" in updated.rolling_summary
        assert "https://example.com/launch" in updated.rolling_summary
        assert builder._l1_snapshots == before_l1
        assert session.session_id not in builder._recent_anchors
        assert result["compacted_up_to_msg_id"] == second.msg_id
        assert result["compacted_message_count"] == 2
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_compact_additive_migration_for_existing_database(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE sessions (session_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', "
        "started_at REAL NOT NULL, updated_at REAL NOT NULL, rolling_summary TEXT NOT NULL DEFAULT '', "
        "last_summarized_msg_id INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active')"
    )
    conn.execute("INSERT INTO sessions (session_id, started_at, updated_at) VALUES ('legacy', 1, 1)")
    conn.commit()
    conn.close()

    backend = SQLiteMemoryStore(db)
    await backend.initialize()
    try:
        session = await backend.get_session("legacy")
        assert session is not None
        assert session.compacted_up_to_msg_id == 0
        columns = {row["name"] for row in backend._ensure_conn().execute("PRAGMA table_info(sessions)")}
        assert "compacted_up_to_msg_id" in columns
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_compact_command_zero_llm_and_next_turn_uses_cursor(tmp_path: Path, monkeypatch) -> None:
    config = _config()
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    await backend.initialize()
    router = CountingRouter(config)
    builder = ContextBuilder()
    hub = Hub(llm_router=router, config=config, memory_backend=backend, context_builder=builder)
    conn = FakeConn()
    try:
        session = await backend.get_or_create_session("thread-next", title="next")
        old = await backend.append_message(session_id=session.session_id, turn_id="old", role="user", content="SECRET_OLD_HISTORY launch planning")
        await backend.append_message(session_id=session.session_id, turn_id="old", role="assistant", content="Old launch decision")
        builder._l1_snapshots[(session.session_id, 2048)] = "stable L1 profile"

        await hub._start_turn(conn, "compact-turn", "/compact", thread_id=session.session_id)
        await asyncio.wait_for(conn.active_task, timeout=3)
        assert router.stream_calls == 0
        updated = await backend.get_session(session.session_id)
        assert updated.compacted_up_to_msg_id > old.msg_id
        assert builder._l1_snapshots[(session.session_id, 2048)] == "stable L1 profile"

        captured = {}
        original_build = builder.build

        def capture_build(**kwargs):
            captured.update(kwargs)
            return original_build(**kwargs)

        monkeypatch.setattr(builder, "build", capture_build)
        await backend.append_message(session_id=session.session_id, turn_id="new", role="user", content="NEW_HISTORY follow-up")
        await backend.append_message(session_id=session.session_id, turn_id="new", role="assistant", content="New follow-up answer")
        await hub._start_turn(conn, "normal-turn", "continue", thread_id=session.session_id)
        await asyncio.wait_for(conn.active_task, timeout=3)

        assert router.stream_calls == 1
        recent = "\n".join(message["content"] for message in captured["recent_messages"])
        assert "SECRET_OLD_HISTORY" not in recent
        assert "NEW_HISTORY" in recent
        assert captured["rolling_summary"] == updated.rolling_summary
        assert builder._l1_snapshots[(session.session_id, 2048)] == "stable L1 profile"
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_compact_noop_does_not_reset_l2_or_advance_cursor() -> None:
    class EmptyMemory:
        session = SimpleNamespace(session_id="empty", last_summarized_msg_id=7, compacted_up_to_msg_id=9)

        async def get_session(self, session_id):
            return self.session

        async def get_messages(self, *args, **kwargs):
            return []

    class Builder:
        def __init__(self):
            self.resets = []

        def reset_l2_anchor(self, session_id):
            self.resets.append(session_id)

    builder = Builder()
    result = await execute_builtin_command(
        resolve_builtin_command("/compact"),
        {"thread_id": "empty", "memory_backend": EmptyMemory(), "context_builder": builder},
    )
    assert result["compacted_up_to_msg_id"] == 9
    assert builder.resets == []
