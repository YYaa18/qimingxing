from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.sheet import build_sheet_router
from brain.config import AppConfig
from brain.config_models import WikiConfig
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.sheet.scripts import SheetScriptError, SheetScriptStore
from brain.sheet.store import SheetStore
from brain.tools.base import ToolExecutionContext
from brain.tools.sheet_tools import SheetRunScriptTool, SheetScriptSaveTool


def _raw() -> dict:
    return {
        "schema_version": 1,
        "title": "项目跟踪",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "amount", "name": "金额", "type": "currency"},
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [{"row_id": "r1", "name": "甲", "amount": "1200.50"}],
    }


SCRIPT = """
import json
import os

with open(json.loads(os.environ["QMX_INPUT_PATHS"])[0], encoding="utf-8") as handle:
    snapshot = json.load(handle)
out_dir = os.environ["QMX_OUT_DIR"]
with open(os.path.join(out_dir, "output_diff.json"), "w", encoding="utf-8") as handle:
    json.dump(
        {
            "summary": "把甲改名为乙",
            "ops": [
                {
                    "op": "update_cells",
                    "cells": [{"row_id": "r1", "column_id": "name", "value": "乙"}],
                }
            ],
        },
        handle,
        ensure_ascii=False,
    )
"""
PARAM_SCRIPT = """
import json
import os

with open(json.loads(os.environ["QMX_INPUT_PATHS"])[0], encoding="utf-8") as handle:
    snapshot = json.load(handle)
label = str(snapshot.get("parameters", {}).get("label", ""))
out_dir = os.environ["QMX_OUT_DIR"]
with open(os.path.join(out_dir, "output_diff.json"), "w", encoding="utf-8") as handle:
    json.dump(
        {
            "summary": label,
            "ops": [
                {
                    "op": "update_cells",
                    "cells": [{"row_id": "r1", "column_id": "name", "value": label or "乙"}],
                }
            ],
        },
        handle,
        ensure_ascii=False,
    )
"""
CHART_SCRIPT = """
import base64
import json
import os

out_dir = os.environ["QMX_OUT_DIR"]
with open(os.path.join(out_dir, "output_diff.json"), "w", encoding="utf-8") as handle:
    json.dump(
        {
            "summary": "生成图表",
            "ops": [
                {
                    "op": "update_cells",
                    "cells": [{"row_id": "r1", "column_id": "name", "value": "乙"}],
                }
            ],
        },
        handle,
        ensure_ascii=False,
    )
with open(os.path.join(out_dir, "chart.png"), "wb") as handle:
    handle.write(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lYQ9WQAAAABJRU5ErkJggg=="
        )
    )
"""



async def _setup(tmp_path: Path):
    store = SheetStore(tmp_path / "wiki" / "sheets")
    table = store.save_table("projects.qtable.json", _raw(), base_revision="")
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    await backend.initialize()
    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))
    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=cfg,
        memory_backend=backend,
    )
    return store, backend, cfg, ctx, table


def test_script_store_saves_lists_and_matches_recipes(tmp_path: Path) -> None:
    scripts = SheetScriptStore(tmp_path / "sheets")
    saved = scripts.save_script(
        "projects.qtable.json",
        "mark_rows",
        name="标记行",
        code="print('ok')",
        expected_columns=["名称"],
    )
    assert saved.script_id == "mark_rows"
    assert [item.script_id for item in scripts.list_scripts("projects.qtable.json")] == [
        "mark_rows"
    ]
    assert scripts.read_script("projects.qtable.json", "mark_rows").name == "标记行"

    recipe = scripts.save_recipe(
        "weekly",
        name="周报清洗",
        code="print('recipe')",
        expected_columns=["名称", "金额"],
    )
    assert recipe.kind == "recipe"
    assert [item.recipe_slug for item in scripts.match_recipes(["名称", "金额", "状态"])] == [
        "weekly"
    ]
    assert scripts.match_recipes(["名称"]) == []

    promoted = scripts.promote_script(
        "projects.qtable.json",
        "mark_rows",
        recipe_slug="mark_rows_recipe",
        expected_columns=["名称"],
    )
    assert promoted.kind == "recipe"
    assert [item.recipe_slug for item in scripts.match_recipes(["名称", "金额"])] == [
        "weekly",
        "mark_rows_recipe",
    ]

    with pytest.raises(SheetScriptError):
        scripts.read_script("projects.qtable.json", "../escape")


@pytest.mark.asyncio
async def test_sheet_run_script_creates_proposal_from_sandbox_diff(tmp_path: Path) -> None:
    store, backend, _cfg, ctx, table = await _setup(tmp_path)
    scripts = SheetScriptStore(tmp_path / "wiki" / "sheets")
    scripts.save_script(
        "projects.qtable.json",
        "rename",
        name="改名",
        code=SCRIPT,
        expected_columns=["名称"],
    )

    result = await SheetRunScriptTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": table.revision,
            "script_id": "rename",
            "timeout_sec": 20,
        },
        ctx,
    )
    assert result.ok is True, result.output
    proposal_id = result.metadata["proposal_id"]
    proposals = await backend.list_sheet_proposals(table.path)
    assert [item["proposal_id"] for item in proposals] == [proposal_id]
    assert proposals[0]["ops"][0]["op"] == "update_cells"
    assert store.read_table(table.path).rows[0]["name"] == "甲"

    recipe_result = await SheetRunScriptTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": table.revision,
            "recipe_slug": "weekly",
            "timeout_sec": 20,
        },
        ctx,
    )
    assert recipe_result.ok is False
    assert "配方不存在" in recipe_result.output


@pytest.mark.asyncio
async def test_sheet_script_save_blocks_unsafe_code(tmp_path: Path) -> None:
    _store, _backend, _cfg, ctx, table = await _setup(tmp_path)
    result = await SheetScriptSaveTool().execute(
        {
            "sheet_path": table.path,
            "script_id": "unsafe",
            "name": "unsafe",
            "code": "import subprocess\nsubprocess.run(['ls'])",
        },
        ctx,
    )
    assert result.ok is False
    assert result.status == "blocked"


@pytest.mark.asyncio
async def test_sheet_run_script_passes_parameters(tmp_path: Path) -> None:
    store, backend, _cfg, ctx, table = await _setup(tmp_path)
    scripts = SheetScriptStore(tmp_path / "wiki" / "sheets")
    scripts.save_script(
        "projects.qtable.json",
        "label",
        name="标记",
        code=PARAM_SCRIPT,
        expected_columns=["名称"],
        parameters={"label": "默认"},
    )
    result = await SheetRunScriptTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": table.revision,
            "script_id": "label",
            "parameters": {"label": "高风险"},
            "timeout_sec": 20,
        },
        ctx,
    )
    assert result.ok is True, result.output
    proposals = await backend.list_sheet_proposals(table.path)
    assert proposals[0]["summary"] == "高风险"
    assert store.read_table(table.path).rows[0]["name"] == "甲"


@pytest.mark.asyncio
async def test_sheet_run_script_returns_chart_preview(tmp_path: Path) -> None:
    _store, _backend, _cfg, ctx, table = await _setup(tmp_path)
    scripts = SheetScriptStore(tmp_path / "wiki" / "sheets")
    scripts.save_script(
        "projects.qtable.json",
        "chart",
        name="出图",
        code=CHART_SCRIPT,
        expected_columns=["名称"],
    )
    result = await SheetRunScriptTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": table.revision,
            "script_id": "chart",
            "timeout_sec": 20,
        },
        ctx,
    )
    assert result.ok is True, result.output
    assert result.metadata["chart_count"] == 1
    assert result.metadata["charts"][0]["data_url"].startswith("data:image/png;base64,")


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
async def test_sheet_script_http_list_and_run(tmp_path: Path) -> None:
    store, backend, _cfg, _ctx, table = await _setup(tmp_path)
    scripts = SheetScriptStore(tmp_path / "wiki" / "sheets")
    scripts.save_script(
        "projects.qtable.json",
        "rename",
        name="改名",
        code=SCRIPT,
        expected_columns=["名称"],
    )
    client = _client(tmp_path, backend)

    listed = client.get("/api/sheet/scripts", params={"path": table.path})
    assert listed.status_code == 200
    assert listed.json()["scripts"][0]["script_id"] == "rename"
    assert listed.json()["scripts"][0]["needs_approval"] is False
    assert listed.json()["scripts"][0]["content_hash"]

    run = client.post(
        "/api/sheet/run_script",
        json={
            "path": table.path,
            "base_revision": table.revision,
            "script_id": "rename",
            "timeout_sec": 20,
        },
    )
    assert run.status_code == 200, run.text
    assert run.json()["ok"] is True
    assert run.json()["metadata"]["proposal_id"]
    assert store.read_table(table.path).rows[0]["name"] == "甲"

    promoted = client.post(
        "/api/sheet/scripts/promote",
        json={
            "path": table.path,
            "script_id": "rename",
            "recipe_slug": "rename_recipe",
            "expected_columns": ["名称"],
        },
    )
    assert promoted.status_code == 200
    assert promoted.json()["recipe"]["recipe_slug"] == "rename_recipe"


@pytest.mark.asyncio
async def test_script_hash_requires_reapproval_and_records_runs(tmp_path: Path) -> None:
    store, _backend, _cfg, ctx, table = await _setup(tmp_path)
    scripts = SheetScriptStore(tmp_path / "wiki" / "sheets")
    scripts.save_script(
        "projects.qtable.json",
        "rename",
        name="改名",
        code=SCRIPT,
        expected_columns=["名称"],
    )
    script_path = tmp_path / "wiki" / "sheets" / "projects.scripts" / "rename.py"
    script_path.write_text(SCRIPT + "\n# edited outside the app\n", encoding="utf-8")
    assert scripts.read_script("projects.qtable.json", "rename").needs_approval is True

    blocked = await SheetRunScriptTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": table.revision,
            "script_id": "rename",
            "timeout_sec": 20,
        },
        ctx,
    )
    assert blocked.ok is False
    assert blocked.status == "blocked"
    assert blocked.metadata["error_code"] == "needs_approval"
    assert scripts.read_script("projects.qtable.json", "rename").run_count == 0

    approved = scripts.approve_script("projects.qtable.json", "rename")
    assert approved.needs_approval is False
    assert approved.approved_hash == approved.content_hash

    result = await SheetRunScriptTool().execute(
        {
            "sheet_path": table.path,
            "base_revision": table.revision,
            "script_id": "rename",
            "timeout_sec": 20,
        },
        ctx,
    )
    assert result.ok is True, result.output
    recorded = scripts.read_script("projects.qtable.json", "rename")
    assert recorded.run_count == 1
    assert recorded.last_status == "ok"
    assert recorded.last_summary
    assert recorded.runs[-1]["proposal_id"] == result.metadata["proposal_id"]
    assert store.read_table(table.path).rows[0]["name"] == "甲"


@pytest.mark.asyncio
async def test_script_delete_removes_file_and_meta(tmp_path: Path) -> None:
    _store, _backend, _cfg, _ctx, _table = await _setup(tmp_path)
    scripts = SheetScriptStore(tmp_path / "wiki" / "sheets")
    scripts.save_script(
        "projects.qtable.json",
        "rename",
        name="改名",
        code=SCRIPT,
    )
    scripts.delete_script("projects.qtable.json", "rename")
    assert scripts.list_scripts("projects.qtable.json") == []
    with pytest.raises(SheetScriptError):
        scripts.delete_script("projects.qtable.json", "rename")
