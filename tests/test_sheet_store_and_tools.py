from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig
from brain.config_models import WikiConfig
from brain.platform import SurfaceActionResult, SurfaceBroker
from brain.sheet.store import (
    SheetNotFoundError,
    SheetPathError,
    SheetStore,
    SheetStoreError,
    compute_sheet_revision,
)
from brain.tools import build_default_tool_registry
from brain.tools.base import ToolExecutionContext
from brain.tools.sheet_tools import (
    SheetControlViewTool,
    SheetQueryTool,
    SheetReadTool,
    SheetSaveViewTool,
)
from brain.tools.ui_control import OpenQimingxingUITool
from brain.worker import ROUTER_TOOL_NAMES, WORKER_PACK_TOOLS
from brain.wiki.inline_assist import _sheet_tool_scope
from protocol.models import (
    SheetSelection,
    SurfaceContextChangedPayload,
    make_envelope,
    parse_envelope,
    parse_payload,
)


def _sample_table() -> Dict[str, Any]:
    return {
        "schema_version": 1,
        "title": "项目跟踪",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "status", "name": "状态", "type": "select"},
                {"column_id": "amount", "name": "金额", "type": "currency"},
                {"column_id": "notes", "name": "备注", "type": "long_text"},
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [
            {"row_id": "r1", "name": "甲", "status": "进行中", "amount": "1200.50", "notes": ""},
            {"row_id": "r2", "name": "乙", "status": "已完成", "amount": "800", "notes": "已验收"},
            {"row_id": "r3", "name": "丙", "status": "进行中", "amount": "1500", "notes": ""},
        ],
        "revision": "stale-revision",
    }


def _write_table(root: Path, name: str = "projects", *, raw: Dict[str, Any] | None = None) -> Path:
    sheets = root / "sheets"
    sheets.mkdir(parents=True, exist_ok=True)
    path = sheets / f"{name}.qtable.json"
    path.write_text(json.dumps(raw or _sample_table(), ensure_ascii=False), encoding="utf-8")
    return path


def _ctx(root: Path) -> ToolExecutionContext:
    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(root)))
    return ToolExecutionContext(turn_id="t1", session_id="s1", config=cfg)


def test_sheet_revision_is_stable_and_excludes_revision_field() -> None:
    raw = _sample_table()
    revision = compute_sheet_revision(raw)
    assert len(revision) == 12
    assert revision == compute_sheet_revision({**raw, "revision": "anything"})
    assert revision != compute_sheet_revision({**raw, "title": "changed"})


def test_sheet_store_read_list_and_revision(tmp_path: Path) -> None:
    _write_table(tmp_path)
    store = SheetStore(tmp_path / "sheets")
    table = store.read_table("projects.qtable.json")

    assert table.path == "projects.qtable.json"
    assert table.title == "项目跟踪"
    assert table.row_count == 3
    assert table.revision == compute_sheet_revision(_sample_table())
    assert table.stored_revision == "stale-revision"
    assert table.revision_stale is True
    assert [column["column_id"] for column in table.columns] == [
        "name",
        "status",
        "amount",
        "notes",
    ]

    items = store.list_tables()
    assert len(items) == 1
    assert items[0]["path"] == "projects.qtable.json"
    assert items[0]["row_count"] == 3


def test_sheet_store_path_guards_and_invalid_tables(tmp_path: Path) -> None:
    _write_table(tmp_path)
    outside = tmp_path / "outside.qtable.json"
    outside.write_text(json.dumps(_sample_table()), encoding="utf-8")
    link = tmp_path / "sheets" / "link.qtable.json"
    link.symlink_to(outside)
    malformed = tmp_path / "sheets" / "broken.qtable.json"
    malformed.write_text("{not-json", encoding="utf-8")

    store = SheetStore(tmp_path / "sheets")
    with pytest.raises(SheetPathError):
        store.read_table("../outside.qtable.json")
    with pytest.raises(SheetPathError):
        store.read_table("projects.json")
    with pytest.raises(SheetPathError):
        store.read_table("_recipes/recipe.qtable.json")
    with pytest.raises(SheetPathError):
        store.read_table("link.qtable.json")
    with pytest.raises(SheetNotFoundError):
        store.read_table("missing.qtable.json")
    with pytest.raises(SheetStoreError):
        store.read_table("broken.qtable.json")

    # Malformed tables are skipped by listing instead of breaking the nav.
    assert [item["path"] for item in store.list_tables()] == ["projects.qtable.json"]


def test_sheet_query_filters_sort_pagination_and_projection(tmp_path: Path) -> None:
    _write_table(tmp_path)
    store = SheetStore(tmp_path / "sheets")

    payload = store.query_rows(
        "projects.qtable.json",
        filters=[{"column": "status", "op": "eq", "value": "进行中"}],
        sort=[{"column": "amount", "direction": "desc"}],
        limit=10,
    )
    assert payload["matched"] == 2
    assert [row["name"] for row in payload["rows"]] == ["丙", "甲"]

    page = store.query_rows(
        "projects.qtable.json",
        sort=[{"column": "amount", "direction": "asc"}],
        limit=1,
        offset=1,
    )
    assert page["matched"] == 3
    assert page["returned"] == 1
    assert page["truncated"] is True
    assert page["rows"][0]["name"] == "甲"

    projected = store.query_rows(
        "projects.qtable.json",
        columns=["名称", "amount"],
        limit=1,
    )
    assert projected["columns"] == ["name", "amount"]
    assert set(projected["rows"][0].keys()) == {"row_id", "name", "amount"}

    searched = store.query_rows("projects.qtable.json", search="已验收")
    assert searched["matched"] == 1
    assert searched["rows"][0]["name"] == "乙"

    empty = store.query_rows(
        "projects.qtable.json",
        filters=[{"column": "notes", "op": "is_empty"}],
    )
    assert empty["matched"] == 2

    with pytest.raises(SheetStoreError):
        store.query_rows(
            "projects.qtable.json",
            filters=[{"column": "missing", "op": "eq", "value": 1}],
        )
    with pytest.raises(SheetStoreError):
        store.query_rows(
            "projects.qtable.json",
            filters=[{"column": "status", "op": "bad_op", "value": 1}],
        )


def test_sheet_summary_counts_and_numeric_stats(tmp_path: Path) -> None:
    _write_table(tmp_path)
    summary = SheetStore(tmp_path / "sheets").summary("projects.qtable.json")

    assert summary["row_count"] == 3
    assert summary["column_count"] == 4
    by_id = {item["column_id"]: item for item in summary["columns"]}
    assert by_id["status"]["non_null"] == 3
    assert by_id["notes"]["non_null"] == 1
    assert by_id["amount"]["numeric"]["sum"] == pytest.approx(3500.5)


@pytest.mark.asyncio
async def test_sheet_read_and_query_tools(tmp_path: Path) -> None:
    _write_table(tmp_path)
    ctx = _ctx(tmp_path)

    schema_res = await SheetReadTool().execute(
        {"path": "projects.qtable.json", "mode": "schema"}, ctx
    )
    assert schema_res.ok is True
    assert "项目跟踪" in schema_res.output
    assert "名称 (text)" in schema_res.output
    assert schema_res.metadata["column_count"] == 4

    rows_res = await SheetReadTool().execute(
        {"path": "projects.qtable.json", "mode": "rows", "limit": 2},
        ctx,
    )
    assert rows_res.ok is True
    assert rows_res.metadata["returned"] == 2
    assert "甲" in rows_res.output

    summary_res = await SheetReadTool().execute(
        {"path": "projects.qtable.json", "mode": "summary"}, ctx
    )
    assert summary_res.ok is True
    assert summary_res.metadata["row_count"] == 3

    query_res = await SheetQueryTool().execute(
        {
            "path": "projects.qtable.json",
            "filters": [{"column": "状态", "op": "eq", "value": "进行中"}],
            "sort": [{"column": "amount", "direction": "desc"}],
        },
        ctx,
    )
    assert query_res.ok is True
    assert query_res.metadata["matched"] == 2
    assert "丙" in query_res.output

    missing_res = await SheetReadTool().execute(
        {"path": "missing.qtable.json"}, ctx
    )
    assert missing_res.ok is False
    assert "不存在" in missing_res.output


def test_sheet_tools_are_registered_in_router_and_worker_packs(tmp_path: Path) -> None:
    expected = {"sheet_read", "sheet_query", "sheet_control_view", "sheet_save_view"}
    assert expected <= ROUTER_TOOL_NAMES
    assert expected <= WORKER_PACK_TOOLS["knowledge_wiki"]
    assert expected <= WORKER_PACK_TOOLS["doc_office"]

    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path)))
    registry = build_default_tool_registry(cfg)
    names = {tool.name for tool in registry.list_tools()}
    assert expected <= names


def test_sheet_view_intents_narrow_the_tool_surface() -> None:
    assert _sheet_tool_scope("帮我把状态为已完成的记录保存成一个「已完成」视图") == {
        "sheet_save_view", "sheet_read", "sheet_query",
    }
    assert _sheet_tool_scope("删除「已完成」视图") == {
        "sheet_save_view", "sheet_read", "sheet_query",
    }
    assert _sheet_tool_scope("只看改签数据") == {
        "sheet_control_view", "sheet_read", "sheet_query",
    }
    assert _sheet_tool_scope("只看已完成的数据，临时筛选即可，不要保存成持久化视图。") == {
        "sheet_control_view", "sheet_read", "sheet_query",
    }
    assert _sheet_tool_scope("帮我分析这张表") == set()


@pytest.mark.asyncio
async def test_sheet_control_view_tool_dispatches_live_sheet_actions() -> None:
    calls: List[tuple[str, str, Dict[str, Any]]] = []

    async def _surface(
        surface_type: str,
        action: str,
        args: Dict[str, Any],
        timeout_sec: float | None,
    ) -> SurfaceActionResult:
        calls.append((surface_type, action, args))
        return SurfaceActionResult(ok=True, status="applied", data={"sheet_path": "tickets.qtable.json"})

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=AppConfig(),
        on_surface_action=_surface,
    )
    tool = SheetControlViewTool()

    res = await tool.execute(
        {"row_ids": ["row_72", "row_73"], "label": "仅看改签数据"},
        ctx,
    )
    assert res.ok is True
    assert calls[-1] == (
        "live_sheet",
        "sheet.apply_filter",
        {"row_ids": ["row_72", "row_73"], "label": "仅看改签数据"},
    )

    opened = await tool.execute(
        {"action": "open", "sheet_path": "真实应用验收-2026-12-03.qtable.json"},
        ctx,
    )
    assert opened.ok is True
    assert calls[-1] == (
        "live_sheet",
        "sheet.open",
        {"sheet_path": "真实应用验收-2026-12-03.qtable.json"},
    )

    missing_path = await tool.execute({"action": "open"}, ctx)
    assert missing_path.ok is False

    cleared = await tool.execute({"action": "clear_filter"}, ctx)
    assert cleared.ok is True
    assert calls[-1] == ("live_sheet", "sheet.clear_filter", {})

    mode = await tool.execute({"action": "set_render_mode", "render_mode": "kanban"}, ctx)
    assert mode.ok is True
    assert calls[-1] == ("live_sheet", "sheet.set_render_mode", {"render_mode": "kanban"})


@pytest.mark.asyncio
async def test_sheet_save_view_tool_persists_and_reloads(tmp_path: Path) -> None:
    _write_table(tmp_path)
    calls: List[tuple[str, str, Dict[str, Any]]] = []

    async def _surface(
        surface_type: str,
        action: str,
        args: Dict[str, Any],
        timeout_sec: float | None,
    ) -> SurfaceActionResult:
        calls.append((surface_type, action, args))
        return SurfaceActionResult(ok=True, status="reloaded")

    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path)))
    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=cfg,
        on_surface_action=_surface,
    )
    tool = SheetSaveViewTool()

    saved = await tool.execute(
        {
            "sheet_path": "projects.qtable.json",
            "name": "进行中项目",
            "filters": [{"column": "状态", "op": "eq", "value": "进行中"}],
            "sort": {"column": "金额", "direction": "desc"},
            "row_ids": ["r1", "r3"],
        },
        ctx,
    )
    assert saved.ok is True
    view_id = saved.metadata["view_id"]
    assert calls[-1] == (
        "live_sheet",
        "sheet.reload",
        {"sheet_path": "projects.qtable.json", "view_id": view_id},
    )

    reloaded = SheetStore(tmp_path / "sheets").read_table("projects.qtable.json")
    created_view = next(v for v in reloaded.views if v["view_id"] == view_id)
    assert created_view["name"] == "进行中项目"
    assert created_view["filters"] == [{"column": "status", "op": "eq", "value": "进行中"}]
    assert created_view["sort"] == {"column": "amount", "direction": "desc"}
    assert created_view["row_ids"] == ["r1", "r3"]

    deleted = await tool.execute(
        {"sheet_path": "projects.qtable.json", "action": "delete", "view_id": view_id},
        ctx,
    )
    assert deleted.ok is True
    after_delete = SheetStore(tmp_path / "sheets").read_table("projects.qtable.json")
    assert all(v["view_id"] != view_id for v in after_delete.views)


def test_sheet_context_payload_round_trip() -> None:
    payload = SurfaceContextChangedPayload(
        surface_type="live_sheet",
        surface_id="workspace_live_sheet",
        sheet_path="projects.qtable.json",
        sheet_title="项目跟踪",
        sheet_revision="abc123def456",
        active_view="table",
        sheet_schema={"columns": [{"column_id": "name", "name": "名称", "type": "text"}]},
        sheet_selection=SheetSelection(
            row_ids=["r1"],
            column_ids=["name"],
            cell_range="A1:A1",
            selected_text="甲",
        ),
        sample_rows=[{"name": "甲"}],
        bound_scripts=[{"script_id": "s1", "name": "周报汇总"}],
    )
    env = make_envelope("body", "surface.context_changed", payload)
    parsed = parse_payload(parse_envelope(env.model_dump_json()))
    assert isinstance(parsed, SurfaceContextChangedPayload)
    assert parsed.surface_type == "live_sheet"
    assert parsed.sheet_path == "projects.qtable.json"
    assert parsed.sheet_revision == "abc123def456"
    assert parsed.sheet_selection is not None
    assert parsed.sheet_selection.row_ids == ["r1"]
    assert parsed.sample_rows == [{"name": "甲"}]


def test_surface_broker_keeps_sheet_and_doc_contexts_separate() -> None:
    broker = SurfaceBroker()
    broker.update_context(
        "c1",
        SurfaceContextChangedPayload(
            surface_type="live_doc",
            doc_path="topics/arch.md",
            doc_title="架构",
            doc_revision="docrev123456",
        ),
    )
    broker.update_context(
        "c1",
        SurfaceContextChangedPayload(
            surface_type="live_sheet",
            surface_id="workspace_live_sheet",
            sheet_path="projects.qtable.json",
            sheet_title="项目跟踪",
            sheet_revision="sheetrev1234",
            active_view="table",
            sheet_schema={
                "columns": [
                    {"column_id": "name", "name": "名称", "type": "text"},
                    {"column_id": "amount", "name": "金额", "type": "currency"},
                ]
            },
            sheet_selection=SheetSelection(
                row_ids=["r1"],
                column_ids=["name"],
                cell_range="A1:A1",
                selected_text="甲",
            ),
            sample_rows=[
                {"name": "甲", "secret": "sk-live-123"},
                *[{"name": f"行{i}"} for i in range(10)],
            ],
            bound_scripts=[{"script_id": "s1", "name": "周报汇总"}],
        ),
    )

    assert broker.get_active_context("live_doc") is not None
    sheet = broker.get_active_context("live_sheet")
    assert sheet is not None
    assert sheet.sheet_path == "projects.qtable.json"
    assert sheet.resource_path == "projects.qtable.json"
    assert len(sheet.sample_rows) == 8
    assert sheet.sample_rows[0]["secret"] == "sk-live-123"  # bounded at render time

    rendered = broker.format_l3_context(
        surface_type="live_sheet",
        redact_fn=lambda text: text.replace("sk-live-123", "[REDACTED]"),
    )
    assert "项目跟踪" in rendered
    assert "sheetrev1234" in rendered
    assert "名称 (text)" in rendered
    assert "周报汇总" in rendered
    assert "sheet_propose_diff" in rendered
    assert "[REDACTED]" in rendered
    assert "sk-live-123" not in rendered

    doc_rendered = broker.format_l3_context(surface_type="live_doc")
    assert "topics/arch.md" in doc_rendered
    assert "doc_propose_diff" in doc_rendered

    # Closing the sheet context must not clear the doc context.
    broker.update_context(
        "c1",
        SurfaceContextChangedPayload(
            surface_type="live_sheet",
            active=False,
            sheet_path="projects.qtable.json",
        ),
    )
    assert broker.get_active_context("live_sheet") is None
    assert broker.get_active_context("live_doc") is not None


def test_sheet_context_bounds_long_cells() -> None:
    broker = SurfaceBroker()
    broker.update_context(
        "c1",
        SurfaceContextChangedPayload(
            surface_type="live_sheet",
            sheet_path="wide.qtable.json",
            sheet_schema={"columns": [{"column_id": f"c{i}"} for i in range(100)]},
            sample_rows=[{"note": "x" * 2000}],
        ),
    )
    sheet = broker.get_active_context("live_sheet")
    assert sheet is not None
    assert len(sheet.sheet_schema["columns"]) == 60
    assert "…(truncated)" in sheet.sample_rows[0]["note"]
    assert len(sheet.sample_rows[0]["note"]) < 2000


@pytest.mark.asyncio
async def test_open_qimingxing_ui_sheet_path_surface_and_fallback() -> None:
    surface_calls: List[tuple[str, str, Dict[str, Any]]] = []
    ui_calls: List[tuple[str, Dict[str, Any]]] = []

    async def _surface(
        surface_type: str,
        action: str,
        args: Dict[str, Any],
        timeout_sec: float | None,
    ) -> SurfaceActionResult:
        surface_calls.append((surface_type, action, args))
        if surface_type == "live_sheet" and action == "sheet.open" and args.get("sheet_path") == "open.qtable.json":
            return SurfaceActionResult(ok=True, status="opened")
        return SurfaceActionResult(ok=False, error_code="not_supported")

    async def _ui(action: str, args: Dict[str, Any]) -> tuple[bool, str]:
        ui_calls.append((action, args))
        return True, ""

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=AppConfig(),
        on_surface_action=_surface,
        on_ui_command=_ui,
    )
    tool = OpenQimingxingUITool()

    opened = await tool.execute(
        {"action": "open_workspace", "sheet_path": "open.qtable.json"}, ctx
    )
    assert opened.ok is True
    assert surface_calls[-1][0] == "live_sheet"
    assert surface_calls[-1][1] == "sheet.open"
    assert ui_calls == []

    fallback = await tool.execute(
        {"action": "open_workspace", "sheet_path": "cold.qtable.json"}, ctx
    )
    assert fallback.ok is True
    assert ui_calls[-1] == ("open_workspace", {"sheet_path": "cold.qtable.json"})

    conflict = await tool.execute(
        {"action": "open_workspace", "doc_path": "docs/a.md", "sheet_path": "a.qtable.json"},
        ctx,
    )
    assert conflict.ok is False
