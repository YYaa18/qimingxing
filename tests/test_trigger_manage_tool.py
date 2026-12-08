from __future__ import annotations

import pytest

from brain.config import AppConfig
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.tools.base import ToolExecutionContext
from brain.tools.trigger_tools import TriggerManageTool


def _make_ctx(store: SQLiteMemoryStore) -> ToolExecutionContext:
    return ToolExecutionContext(
        config=AppConfig(),
        memory_backend=store,
        turn_id="turn_trigger_manage_test",
        session_id="session_trigger_manage_test",
    )


@pytest.mark.asyncio
async def test_trigger_manage_tool_lifecycle_and_fail_closed(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    tool = TriggerManageTool()
    ctx = _make_ctx(store)
    try:
        # Risk classification checks
        assert tool.classify_risk({"action": "list"}) == "safe"
        assert tool.classify_risk({"action": "list_connectors"}) == "safe"
        assert tool.classify_risk({"action": "pause"}) == "safe"
        assert tool.classify_risk({"action": "create", "action_kind": "proactive_notice"}) == "safe"
        assert tool.classify_risk({"action": "create", "action_kind": "worker_task"}) == "confirm"
        assert tool.classify_risk({"action": "delete"}) == "confirm"

        # 1. List connectors includes email_gmail & github
        res_conn = await tool.execute({"action": "list_connectors"}, ctx)
        assert res_conn.ok is True
        assert "email_gmail" in res_conn.output
        assert "github" in res_conn.output

        # 2. Email worker rule without allow_senders is blocked (fail-closed)
        res_blocked = await tool.execute(
            {
                "action": "create",
                "connector_id": "email_gmail",
                "event_type": "email.received",
                "name": "危险无白名单规则",
                "action_kind": "worker_task",
            },
            ctx,
        )
        assert res_blocked.ok is False
        assert res_blocked.status == "blocked"
        assert "fail-closed" in res_blocked.output

        # source_config is not read by TriggerGuard and cannot satisfy the allowlist.
        res_misplaced = await tool.execute(
            {
                "action": "create",
                "connector_id": "email_gmail",
                "event_type": "email.received",
                "name": "白名单放错位置",
                "action_kind": "worker_task",
                "source_config": {"allow_senders": ["@finance.example.com"]},
            },
            ctx,
        )
        assert res_misplaced.ok is False
        assert res_misplaced.status == "blocked"
        assert "fail-closed" in res_misplaced.output

        res_redacted = await tool.execute(
            {
                "action": "create",
                "connector_id": "local_fs",
                "event_type": "file.created",
                "name": "脱敏检查",
                "action_kind": "sk-sensitive-value",
            },
            ctx,
        )
        assert res_redacted.ok is False
        assert "sk-sensitive-value" not in res_redacted.output

        # 3. Plaintext secret in source_config is rejected
        res_secret = await tool.execute(
            {
                "action": "create",
                "connector_id": "local_fs",
                "event_type": "file.created",
                "name": "泄露密钥",
                "action_kind": "proactive_notice",
                "source_config": {"api_key": "sk-secret"},
            },
            ctx,
        )
        assert res_secret.ok is False
        assert res_secret.status == "blocked"

        # 4. Valid email worker rule with allow_senders succeeds
        res_create = await tool.execute(
            {
                "action": "create",
                "connector_id": "email_gmail",
                "event_type": "email.received",
                "name": "财务账单处理",
                "action_kind": "worker_task",
                "filter_config": {"allow_senders": ["@finance.example.com"]},
                "action_config": {"goal_template": "提取账单并生成提案"},
            },
            ctx,
        )
        assert res_create.ok is True
        tid = res_create.metadata["trigger_id"]

        # 5. List, pause, resume, events, delete
        res_list = await tool.execute({"action": "list"}, ctx)
        assert tid in res_list.output

        res_pause = await tool.execute({"action": "pause", "trigger_id": tid}, ctx)
        assert res_pause.ok is True
        assert (await store.get_trigger_rule(tid)).status == "paused"

        res_resume = await tool.execute({"action": "resume", "trigger_id": tid}, ctx)
        assert res_resume.ok is True
        assert (await store.get_trigger_rule(tid)).status == "active"

        res_events = await tool.execute({"action": "events", "trigger_id": tid}, ctx)
        assert res_events.ok is True

        res_del = await tool.execute({"action": "delete", "trigger_id": tid}, ctx)
        assert res_del.ok is True
        assert await store.get_trigger_rule(tid) is None
    finally:
        await store.close()
