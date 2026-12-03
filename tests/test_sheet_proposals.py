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
from brain.sheet.store import SheetStore
from brain.tools.base import ToolExecutionContext
from brain.tools.sheet_tools import SheetProposeDiffTool


def _raw() -> dict:
    return {
        "schema_version": 1,
        "title": "项目跟踪",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [{"row_id": "r1", "name": "甲"}],
    }


async def _setup(tmp_path: Path):
    wiki = tmp_path / "wiki"
    store = SheetStore(wiki / "sheets")
    table = store.save_table("projects.qtable.json", _raw(), base_revision="")
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    await backend.initialize()
    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(wiki)))
    return store, backend, cfg, table


@pytest.mark.asyncio
async def test_sheet_proposal_store_lifecycle(tmp_path: Path) -> None:
    _store, backend, _cfg, table = await _setup(tmp_path)
    created = await backend.create_sheet_proposal(
        proposal_id="prop_1",
        sheet_path=table.path,
        base_revision=table.revision,
        ops=[{"op": "delete_rows", "row_ids": ["r1"]}],
        summary="删除一行",
    )
    assert created["status"] == "pending"

    items = await backend.list_sheet_proposals(table.path)
    assert [item["proposal_id"] for item in items] == ["prop_1"]
    assert items[0]["ops"][0]["op"] == "delete_rows"

    assert await backend.finish_sheet_proposal("prop_1", "rejected") is True
    assert await backend.list_sheet_proposals(table.path) == []


@pytest.mark.asyncio
async def test_sheet_propose_diff_tool_stages_without_writing(tmp_path: Path) -> None:
    store, backend, cfg, table = await _setup(tmp_path)
    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=cfg,
        memory_backend=backend,
    )
    result = await SheetProposeDiffTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": table.revision,
            "summary": "把甲改名为乙",
            "ops": [
                {
                    "op": "update_cells",
                    "cells": [{"row_id": "r1", "column_id": "name", "value": "乙"}],
                }
            ],
        },
        ctx,
    )
    assert result.ok is True
    proposal_id = result.metadata["proposal_id"]
    items = await backend.list_sheet_proposals(table.path)
    assert [item["proposal_id"] for item in items] == [proposal_id]
    assert store.read_table(table.path).rows[0]["name"] == "甲"

    stale = await SheetProposeDiffTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": "stale0000000",
            "ops": [{"op": "delete_rows", "row_ids": ["r1"]}],
        },
        ctx,
    )
    assert stale.ok is False
    assert stale.metadata["error_code"] == "conflict"


def _client(tmp_path: Path, backend: SQLiteMemoryStore) -> TestClient:
    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))
    app = FastAPI()
    deps = RouteDeps(
        hub=None,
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
    return TestClient(app)


@pytest.mark.asyncio
async def test_sheet_proposal_http_apply_and_reject(tmp_path: Path) -> None:
    store, backend, _cfg, table = await _setup(tmp_path)
    client = _client(tmp_path, backend)
    await backend.create_sheet_proposal(
        proposal_id="prop_apply",
        sheet_path=table.path,
        base_revision=table.revision,
        ops=[
            {
                "op": "update_cells",
                "cells": [{"row_id": "r1", "column_id": "name", "value": "乙"}],
            }
        ],
        summary="改名",
    )
    listed = client.get("/api/sheet/proposals", params={"path": table.path})
    assert listed.status_code == 200
    assert listed.json()["items"][0]["proposal_id"] == "prop_apply"

    applied = client.post("/api/sheet/proposals/prop_apply/apply")
    assert applied.status_code == 200
    assert applied.json()["status"] == "applied"
    assert store.read_table(table.path).rows[0]["name"] == "乙"
    assert (await backend.get_sheet_proposal("prop_apply"))["status"] == "applied"

    await backend.create_sheet_proposal(
        proposal_id="prop_reject",
        sheet_path=table.path,
        base_revision=applied.json()["revision"],
        ops=[{"op": "delete_rows", "row_ids": ["r1"]}],
    )
    rejected = client.delete("/api/sheet/proposals/prop_reject")
    assert rejected.status_code == 200
    assert (await backend.get_sheet_proposal("prop_reject"))["status"] == "rejected"
