from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.sheet import build_sheet_router
from brain.config import AppConfig
from brain.config_models import WikiConfig
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.sheet.ai_fill import (
    build_ai_fill_messages,
    parse_ai_fill_response,
    select_ai_fill_rows,
)
from brain.sheet.store import SheetStore


def _raw() -> dict:
    return {
        "schema_version": 1,
        "title": "渠道台账",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "渠道", "type": "text"},
                {"column_id": "amount", "name": "消耗", "type": "currency"},
                {
                    "column_id": "summary",
                    "name": "AI 摘要",
                    "type": "ai",
                    "ai": {"prompt": "用一句话总结渠道表现"},
                },
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [
            {"row_id": "r1", "name": "搜索", "amount": "1200"},
            {"row_id": "r2", "name": "知乎", "amount": "800"},
        ],
    }


def _table(tmp_path: Path):
    store = SheetStore(tmp_path / "wiki" / "sheets")
    table = store.save_table("channels.qtable.json", _raw(), base_revision="")
    return store, table


def test_ai_fill_prompt_and_parser(tmp_path: Path) -> None:
    _store, table = _table(tmp_path)
    ai_column = table.columns[2]
    rows = select_ai_fill_rows(table, target_column_id="summary", limit=5)
    assert [row["row_id"] for row in rows] == ["r1", "r2"]
    messages = build_ai_fill_messages(table, ai_column, rows)
    assert "用一句话总结渠道表现" in messages[1]["content"]
    assert "r1" in messages[1]["content"]

    parsed = parse_ai_fill_response(
        '```json\n[{"row_id":"r1","value":"搜索渠道稳定"},{"row_id":"r2","value":"知乎待优化"}]\n```',
        allowed_row_ids={"r1", "r2"},
    )
    assert parsed == {"r1": "搜索渠道稳定", "r2": "知乎待优化"}
    assert parse_ai_fill_response(
        '{"r1": "甲", "r2": "乙"}', allowed_row_ids={"r1"}
    ) == {"r1": "甲"}
    assert parse_ai_fill_response("not json", allowed_row_ids={"r1"}) == {}


def _client(
    tmp_path: Path,
    hub,
    *,
    backend: SQLiteMemoryStore | None = None,
) -> tuple[TestClient, SQLiteMemoryStore]:
    backend = backend or SQLiteMemoryStore(tmp_path / "memory.db")
    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))
    app = FastAPI()
    deps = RouteDeps(
        hub=hub,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=backend,
        task_runner=None,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app.include_router(build_sheet_router(deps=deps))
    return TestClient(app), backend


@pytest.mark.asyncio
async def test_ai_fill_creates_reviewable_proposal(tmp_path: Path) -> None:
    store, table = _table(tmp_path)
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    await backend.initialize()

    class _FakeProfile:
        name = "test_profile"

    class _FakeRouter:
        def get_profile(self):
            return _FakeProfile()

        async def stream_chat(self, messages, *, profile_name=None, json_mode=False):
            assert json_mode is True
            assert any("用一句话总结渠道表现" in message["content"] for message in messages)
            yield '[{"row_id":"r1","value":"搜索渠道稳定"},'
            yield '{"row_id":"r2","value":"知乎待优化"}]'

    class _FakeHub:
        llm_router = _FakeRouter()

    client, _ = _client(tmp_path, _FakeHub(), backend=backend)
    response = client.post(
        "/api/sheet/ai_fill",
        json={
            "path": table.path,
            "base_revision": table.revision,
            "column_id": "summary",
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["filled"] == 2
    assert payload["proposal_id"]
    proposals = await backend.list_sheet_proposals(table.path)
    assert proposals[0]["proposal_id"] == payload["proposal_id"]
    assert proposals[0]["ops"][0]["op"] == "update_cells"
    assert store.read_table(table.path).rows[0].get("summary") in (None, "")


def test_ai_fill_rejects_non_ai_columns(tmp_path: Path) -> None:
    _store, table = _table(tmp_path)

    class _FakeHub:
        llm_router = object()

    client, _ = _client(tmp_path, _FakeHub())
    response = client.post(
        "/api/sheet/ai_fill",
        json={"path": table.path, "column_id": "name"},
    )
    assert response.status_code == 400
