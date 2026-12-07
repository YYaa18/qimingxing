from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.sheet.converter import record_to_workbook, workbook_range_to_record
from brain.sheet.lineage import (
    build_doc_lineage,
    build_sheet_lineage,
    extract_doc_sheet_refs,
)
from brain.sheet.store import SheetStore
from brain.sheet.workbook_store import WorkbookStore
from brain.tools.sheet.phase3_tools import (
    SheetLinkDocTool,
    WorkbookConvertModeTool,
    link_doc_to_sheet,
)


def _make_record(store: SheetStore, title: str, columns: list[dict], rows: list[dict]):
    table = store.create_empty_table(title)
    raw = dict(table.raw)
    raw["schema"]["columns"] = columns
    raw["rows"] = rows
    return store.save_table(table.path, raw, base_revision=table.revision)


def _make_workbook(store: WorkbookStore, title: str, sheets: list[dict] | None = None):
    workbook = store.create_empty_workbook(title)
    payload = workbook.to_payload()
    if sheets:
        payload["sheets"] = sheets
        payload["active_sheet"] = sheets[0]["sheet_id"]
    return store.save_workbook(workbook.path, payload, base_revision=workbook.revision)


def test_bidirectional_mode_converter(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    record_store = SheetStore(sheets_root)
    wb_store = WorkbookStore(sheets_root)

    # 1. Workbook with merged vertical category -> unmerged structured record table
    wb = _make_workbook(
        wb_store,
        "部门费用明细",
        sheets=[
            {
                "sheet_id": "s1",
                "name": "Q4费用",
                "cells": {
                    "0:0": {"v": "部门"},
                    "0:1": {"v": "项目"},
                    "0:2": {"v": "金额"},
                    "1:0": {"v": "研发部"},
                    "1:1": {"v": "云主机"},
                    "1:2": {"v": 8000},
                    "2:1": {"v": "测试机"},
                    "2:2": {"v": 4000},
                },
                "merges": [{"r1": 1, "c1": 0, "r2": 2, "c2": 0}],
            }
        ],
    )

    rec = workbook_range_to_record(
        wb_store,
        record_store,
        workbook_path=wb.path,
        sheet_ref="Q4费用",
        range_expr="A1:C3",
    )
    assert rec.row_count == 2
    col_ids = [c["column_id"] for c in rec.columns]
    # Merged "研发部" should be propagated to row 2
    assert rec.rows[0][col_ids[0]] == "研发部"
    assert rec.rows[1][col_ids[0]] == "研发部"
    assert rec.columns[2]["type"] == "number"
    assert rec.rows[1][col_ids[2]] == 4000

    # 2. Structured record table -> formatted report workbook with merged title + SUM row
    wb2 = record_to_workbook(
        record_store,
        wb_store,
        table_path=rec.path,
        title="Q4费用汇总表",
        include_summary_row=True,
    )
    assert wb2.title == "Q4费用汇总表"
    s1 = wb2.sheets[0]
    assert len(s1["merges"]) == 1
    assert s1["cells"]["0:0"]["v"] == "Q4费用汇总表"
    # Row 4 (0-indexed) should be the summary row with =SUM(C3:C4) = 12000
    assert s1["cells"]["4:0"]["v"] == "合计"
    assert s1["cells"]["4:2"]["f"] == "=SUM(C3:C4)"
    assert s1["cells"]["4:2"]["v"] == 12000


def test_unified_lineage_and_doc_linking(tmp_path: Path) -> None:
    wiki_root = tmp_path
    sheets_root = wiki_root / "sheets"
    record_store = SheetStore(sheets_root)
    wb_store = WorkbookStore(sheets_root)

    table = _make_record(
        record_store,
        "项目台账",
        columns=[{"column_id": "title", "name": "项目", "type": "text"}],
        rows=[{"row_id": "r1", "title": "智能表格 V2"}],
    )
    wb = _make_workbook(wb_store, "年度预算")

    # Auto-create and link a LiveDoc to the record row
    link_res = link_doc_to_sheet(
        wiki_root,
        sheet_path=table.path,
        doc_title="智能表格V2方案",
        create_if_missing=True,
        row_id="r1",
    )
    assert link_res["ok"] is True
    assert link_res["created_doc"] is True
    doc_path = link_res["doc_path"]
    assert (wiki_root / doc_path).is_file()

    # Link the same doc to a workbook cell
    wb_link = link_doc_to_sheet(
        wiki_root,
        sheet_path=wb.path,
        doc_path=doc_path,
        cell_ref="B2",
    )
    assert wb_link["ok"] is True
    assert wb_link["created_doc"] is False

    # Embed both tables and a metric pill inside the LiveDoc
    doc_file = wiki_root / doc_path
    doc_file.write_text(
        f"# 智能表格V2方案\n\n"
        f"当前任务数：[[metric:{table.path}#agg=count]]\n\n"
        f":::sheet-embed{{path=\"{table.path}\" mode=\"table\" height=\"320\"}}:::\n\n"
        f":::sheet-embed{{path=\"{wb.path}\" sheet=\"Sheet1\" range=\"A1:C5\"}}:::\n",
        encoding="utf-8",
    )

    refs = extract_doc_sheet_refs(doc_file.read_text(encoding="utf-8"))
    assert len(refs["embedded_sheets"]) == 2
    assert len(refs["embedded_metrics"]) == 1

    # Sheet lineage sees incoming doc embeds + outgoing doc links
    s_lineage = build_sheet_lineage(wiki_root, table.path)
    assert len(s_lineage["linked_docs"]) == 1
    assert s_lineage["linked_docs"][0]["doc_path"] == doc_path
    assert len(s_lineage["referenced_by_docs"]) == 1
    assert s_lineage["referenced_by_docs"][0]["embed_count"] == 1
    assert s_lineage["referenced_by_docs"][0]["metric_count"] == 1

    # Doc lineage sees embedded sheets + metrics + both referencing sheets
    d_lineage = build_doc_lineage(wiki_root, doc_path)
    assert len(d_lineage["embedded_sheets"]) == 2
    assert len(d_lineage["embedded_metrics"]) == 1
    ref_paths = {item["sheet_path"] for item in d_lineage["referenced_by_sheets"]}
    assert table.path in ref_paths
    assert wb.path in ref_paths


@pytest.mark.asyncio
async def test_phase3_ai_tools(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    record_store = SheetStore(sheets_root)
    table = _make_record(
        record_store,
        "采购清单",
        columns=[
            {"column_id": "item", "name": "物品", "type": "text"},
            {"column_id": "cost", "name": "费用", "type": "number"},
        ],
        rows=[{"row_id": "r1", "item": "显示器", "cost": 2600}],
    )
    ctx = SimpleNamespace(config=SimpleNamespace(wiki=SimpleNamespace(root_dir=str(tmp_path))))

    conv_tool = WorkbookConvertModeTool()
    res = await conv_tool.execute(
        {"direction": "record_to_workbook", "source_path": table.path},
        ctx,  # type: ignore[arg-type]
    )
    assert res.ok is True
    assert res.metadata["kind"] == "workbook"
    wb_path = res.metadata["sheet_path"]

    link_tool = SheetLinkDocTool()
    link_res = await link_tool.execute(
        {
            "sheet_path": wb_path,
            "doc_title": "采购审批说明",
            "create_if_missing": True,
            "cell_ref": "C3",
        },
        ctx,  # type: ignore[arg-type]
    )
    assert link_res.ok is True
    assert link_res.metadata["doc_path"].endswith(".md")
