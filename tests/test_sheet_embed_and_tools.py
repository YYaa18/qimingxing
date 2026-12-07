from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.sheet.embed_service import (
    resolve_inline_metric,
    resolve_sheet_embed,
    update_embed_cell,
)
from brain.sheet.store import SheetStore
from brain.sheet.workbook_store import WorkbookStore
from brain.tools.sheet.embed_tools import DocInsertSheetEmbedTool


def _make_record_table(sheets_root: Path) -> tuple[str, str]:
    store = SheetStore(sheets_root)
    table = store.create_empty_table("研发任务表")
    raw = dict(table.raw)
    raw["schema"]["columns"] = [
        {"column_id": "title", "name": "任务", "type": "text"},
        {"column_id": "status", "name": "状态", "type": "select"},
        {"column_id": "amount", "name": "预算", "type": "number"},
    ]
    raw["rows"] = [
        {"row_id": "r1", "title": "需求评审", "status": "进行中", "amount": 1200},
        {"row_id": "r2", "title": "联调发布", "status": "已完成", "amount": 3800},
        {"row_id": "r3", "title": "复盘总结", "status": "进行中", "amount": 500},
    ]
    raw["views"] = [
        {"view_id": "all", "name": "全部"},
        {
            "view_id": "v_active",
            "name": "进行中",
            "filters": [{"column": "status", "op": "eq", "value": "进行中"}],
        },
    ]
    saved = store.save_table(table.path, raw, base_revision=table.revision)
    return saved.path, saved.revision


def _make_workbook(sheets_root: Path) -> tuple[str, str]:
    wb_store = WorkbookStore(sheets_root)
    doc = wb_store.create_empty_workbook("Q4预算总表")
    payload = doc.to_payload()
    payload["sheets"] = [
        {
            "sheet_id": "s1",
            "name": "总预算",
            "cells": {
                "0:0": {"v": "Q4预算汇总"},
                "1:0": {"v": "项目"},
                "1:1": {"v": "金额"},
                "2:0": {"v": "研发"},
                "2:1": {"v": 15000},
                "3:0": {"v": "总计"},
                "3:1": {"v": 15000, "f": "=SUM(B3:B3)"},
            },
            "merges": [{"r1": 0, "c1": 0, "r2": 0, "c2": 1}],
        }
    ]
    payload["active_sheet"] = "s1"
    saved = wb_store.save_workbook(doc.path, payload, base_revision=doc.revision)
    return saved.path, saved.revision


def test_resolve_record_embed_and_metric(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    path, rev = _make_record_table(sheets_root)

    embed = resolve_sheet_embed(sheets_root, path=path, view="v_active")
    assert embed["kind"] == "record"
    assert embed["view_id"] == "v_active"
    assert embed["total_rows"] == 2
    assert [r["row_id"] for r in embed["rows"]] == ["r1", "r3"]

    cnt = resolve_inline_metric(sheets_root, path=path, view="v_active", agg="count")
    assert cnt["raw_value"] == 2
    assert cnt["display"] == "2"

    total = resolve_inline_metric(sheets_root, path=path, view="v_active", column="预算", agg="sum")
    assert total["raw_value"] == 1700.0
    assert total["display"] == "1,700"

    saved = update_embed_cell(
        sheets_root,
        path=path,
        base_revision=rev,
        row_id="r1",
        column_id="amount",
        value=2000,
    )
    assert saved["ok"] is True
    assert saved["revision"] != rev

    updated_total = resolve_inline_metric(sheets_root, path=path, view="v_active", column="amount", agg="sum")
    assert updated_total["raw_value"] == 2500.0


def test_resolve_workbook_embed_and_metric(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    path, rev = _make_workbook(sheets_root)

    embed = resolve_sheet_embed(sheets_root, path=path, sheet="总预算", range_expr="A1:B4")
    assert embed["kind"] == "workbook"
    assert embed["sheet_name"] == "总预算"
    assert len(embed["merges"]) == 1
    assert len(embed["rows"]) == 4

    metric = resolve_inline_metric(sheets_root, path=path, sheet="总预算", cell="B4")
    assert metric["kind"] == "workbook"
    assert metric["raw_value"] == 15000
    assert metric["display"] == "15,000"

    saved = update_embed_cell(
        sheets_root,
        path=path,
        base_revision=rev,
        sheet="总预算",
        cell_ref="B4",
        value=18500,
    )
    assert saved["ok"] is True
    updated = resolve_inline_metric(sheets_root, path=path, sheet="总预算", cell="B4")
    assert updated["raw_value"] == 18500


@pytest.mark.asyncio
async def test_doc_insert_sheet_embed_tool(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    path, _ = _make_record_table(sheets_root)

    captured: list[tuple[str, str, dict]] = []

    async def fake_invoke(surface: str, action: str, args: dict):
        captured.append((surface, action, args))
        return SimpleNamespace(ok=True, error_message="", error_code="")

    ctx = SimpleNamespace(
        config=SimpleNamespace(wiki=SimpleNamespace(root_dir=str(tmp_path))),
        invoke_surface_action=fake_invoke,
    )

    tool = DocInsertSheetEmbedTool()
    res_table = await tool.execute(
        {
            "doc_path": "docs/weekly.md",
            "base_revision": "rev_1",
            "embed_kind": "table",
            "sheet_path": path,
            "view_id": "v_active",
            "height": 300,
        },
        ctx,  # type: ignore[arg-type]
    )
    assert res_table.ok is True
    assert captured[-1][0] == "live_doc"
    assert captured[-1][1] == "doc.propose_diff"
    hunk_text = captured[-1][2]["hunks"][0]["new_text"]
    assert f'path="{path}"' in hunk_text
    assert 'view="v_active"' in hunk_text
    assert 'height="300"' in hunk_text

    res_metric = await tool.execute(
        {
            "doc_path": "docs/weekly.md",
            "base_revision": "rev_1",
            "embed_kind": "metric",
            "sheet_path": path,
            "view_id": "v_active",
            "agg": "sum",
            "column": "amount",
            "prefix_text": "当前进行中预算：",
        },
        ctx,  # type: ignore[arg-type]
    )
    assert res_metric.ok is True
    metric_text = captured[-1][2]["hunks"][0]["new_text"]
    assert metric_text == f"当前进行中预算：[[metric:{path}#view=v_active&agg=sum&col=amount]]"
