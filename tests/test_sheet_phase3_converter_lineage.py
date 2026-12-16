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


def test_workbook_to_record_round_trip_all_modes_preserves_rows_and_types(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    record_store = SheetStore(sheets_root)
    wb_store = WorkbookStore(sheets_root)
    src = _make_record(
        record_store,
        "样例记录",
        columns=[
            {"column_id": "project", "name": "项目", "type": "text"},
            {"column_id": "amount", "name": "金额", "type": "number"},
        ],
        rows=[
            {"row_id": "r1", "project": "项目1", "amount": 12000},
            {"row_id": "r2", "project": "项目2", "amount": 8000},
            {"row_id": "r3", "project": "项目3", "amount": 5000},
        ],
    )
    wb = record_to_workbook(
        record_store,
        wb_store,
        table_path=src.path,
        title="项目月报",
        include_summary_row=True,
    )
    orig_wb_bytes = (sheets_root / Path(wb.path).name).read_bytes()

    for label, kwargs in [
        ("默认整表", {}),
        ("仅指定表头行", {"header_row": 1}),
        ("指定明细范围", {"range_expr": "A2:B5"}),
    ]:
        out = workbook_range_to_record(wb_store, record_store, workbook_path=wb.path, title=label, **kwargs)
        assert [c["name"] for c in out.columns[:2]] == ["项目", "金额"]
        assert out.columns[1]["type"] == "number"
        vals = [r[out.columns[1]["column_id"]] for r in out.rows]
        assert vals == [12000, 8000, 5000]
        assert sum(vals) == 25000

    # Original workbook file must remain completely untouched
    assert (sheets_root / Path(wb.path).name).read_bytes() == orig_wb_bytes


def test_workbook_to_record_preserves_zero_empty_rows_and_name_containing_total(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    record_store = SheetStore(sheets_root)
    wb_store = WorkbookStore(sheets_root)
    wb = wb_store.create_empty_workbook("外部边界样例")
    payload = wb.to_payload()
    payload["sheets"] = [
        {
            "sheet_id": "s1",
            "name": "Sheet1",
            "row_count": 20,
            "col_count": 6,
            "merges": [
                {"r1": 0, "c1": 0, "r2": 0, "c2": 1},
                {"r1": 1, "c1": 0, "r2": 1, "c2": 1},
            ],
            "cells": {
                "0:0": {"v": "2026 Q4 预算汇总", "s": "st_title"},
                "1:0": {"v": "单位：人民币元"},
                "2:0": {"v": "项目"},
                "2:1": {"v": "金额"},
                "3:0": {"v": "零成本试用项"},
                "3:1": {"v": 0},
                # Row 4 intentionally blank
                "5:0": {"v": "合计项目准备费"},
                "5:1": {"v": 1000},
                "6:0": {"v": "正式实施"},
                "6:1": {"v": 4000},
                # Plain-value verified total row (exact label "合计" + sum matches 0+1000+4000=5000)
                "7:0": {"v": "合计"},
                "7:1": {"v": 5000},
            },
        }
    ]
    wb = wb_store.save_workbook(wb.path, payload, base_revision=wb.revision)

    from brain.sheet.converter import preview_workbook_to_record

    preview = preview_workbook_to_record(wb_store, workbook_path=wb.path)
    assert preview["ok"] is True
    assert preview["grid_header_row"] == 3
    assert preview["skipped_banner_rows"] == [1, 2]
    assert len(preview["excluded_summary_rows"]) == 1
    assert preview["excluded_summary_rows"][0]["row"] == 8
    assert preview["row_count"] == 3
    assert any("多行标题" in w for w in preview["warnings"])

    out = workbook_range_to_record(wb_store, record_store, workbook_path=wb.path, title="提取结果")
    names = [r[out.columns[0]["column_id"]] for r in out.rows]
    amounts = [r[out.columns[1]["column_id"]] for r in out.rows]
    assert names == ["零成本试用项", "合计项目准备费", "正式实施"]
    assert amounts == [0, 1000, 4000]
    assert out.columns[1]["type"] == "number"

    # Explicit opt-out preserves summary row when requested
    out_all = workbook_range_to_record(
        wb_store,
        record_store,
        workbook_path=wb.path,
        title="保留全部",
        exclude_summary_rows=False,
    )
    assert len(out_all.rows) == 4


def test_http_sheet_convert_supports_preview_and_auto_header(tmp_path: Path) -> None:
    import json
    from brain.app.routes.phase3_helpers import handle_sheet_convert

    sheets_root = tmp_path / "sheets"
    record_store = SheetStore(sheets_root)
    wb_store = WorkbookStore(sheets_root)
    src = _make_record(
        record_store,
        "HTTP转换测试",
        columns=[
            {"column_id": "project", "name": "项目", "type": "text"},
            {"column_id": "amount", "name": "金额", "type": "number"},
        ],
        rows=[
            {"row_id": "r1", "project": "A", "amount": 12000},
            {"row_id": "r2", "project": "B", "amount": 8000},
            {"row_id": "r3", "project": "C", "amount": 5000},
        ],
    )
    wb = record_to_workbook(record_store, wb_store, table_path=src.path, title="HTTP月报")

    preview_resp = handle_sheet_convert(
        tmp_path,
        {"direction": "workbook_to_record", "source_path": wb.path, "preview": True},
    )
    assert preview_resp.status_code == 200
    preview_body = json.loads(preview_resp.body)
    assert preview_body["row_count"] == 3
    assert preview_body["grid_header_row"] == 2
    assert len(preview_body["excluded_summary_rows"]) == 1

    commit_resp = handle_sheet_convert(
        tmp_path,
        {"direction": "workbook_to_record", "source_path": wb.path},
    )
    assert commit_resp.status_code == 201
    commit_body = json.loads(commit_resp.body)
    assert commit_body["row_count"] == 3

    # Using 1-based grid_header_row=2 with edited range A2:B5 keeps all 3 rows and 25000
    range_resp = handle_sheet_convert(
        tmp_path,
        {
            "direction": "workbook_to_record",
            "source_path": wb.path,
            "range": "A2:B5",
            "grid_header_row": 2,
        },
    )
    assert range_resp.status_code == 201
    assert json.loads(range_resp.body)["row_count"] == 3


def test_workbook_to_record_leading_zeros_single_column_and_segmented_subtotals(tmp_path: Path) -> None:
    sheets_root = tmp_path / "sheets"
    record_store = SheetStore(sheets_root)
    wb_store = WorkbookStore(sheets_root)

    # 1. Leading-zero text codes ("001", "01", "1") must remain text, not int 1
    codes_src = _make_record(
        record_store,
        "编号源表",
        columns=[
            {"column_id": "code", "name": "项目编号", "type": "text"},
            {"column_id": "amount", "name": "金额", "type": "number"},
        ],
        rows=[
            {"row_id": "r1", "code": "001", "amount": 12000},
            {"row_id": "r2", "code": "01", "amount": 8000},
            {"row_id": "r3", "code": "1", "amount": 5000},
        ],
    )
    codes_wb = record_to_workbook(record_store, wb_store, table_path=codes_src.path, title="编号报表")
    codes_out = workbook_range_to_record(wb_store, record_store, workbook_path=codes_wb.path)
    assert codes_out.columns[0]["type"] == "text"
    assert [r[codes_out.columns[0]["column_id"]] for r in codes_out.rows] == ["001", "01", "1"]

    # 2. Single-column numeric report must skip st_title and detect st_header
    single_src = _make_record(
        record_store,
        "单列源表",
        columns=[{"column_id": "amount", "name": "金额", "type": "number"}],
        rows=[
            {"row_id": "r1", "amount": 12000},
            {"row_id": "r2", "amount": 8000},
            {"row_id": "r3", "amount": 5000},
        ],
    )
    single_wb = record_to_workbook(record_store, wb_store, table_path=single_src.path, title="单列报表")
    single_out = workbook_range_to_record(wb_store, record_store, workbook_path=single_wb.path)
    assert len(single_out.columns) == 1
    assert single_out.columns[0]["name"] == "金额"
    assert single_out.columns[0]["type"] == "number"
    assert [r[single_out.columns[0]["column_id"]] for r in single_out.rows] == [12000, 8000, 5000]

    # 3. External workbook with two segmented subtotals + grand total
    sub_wb = wb_store.create_empty_workbook("分段小计")
    payload = sub_wb.to_payload()
    payload["sheets"] = [
        {
            "sheet_id": "s1",
            "name": "Sheet1",
            "row_count": 20,
            "col_count": 4,
            "merges": [],
            "cells": {
                "0:0": {"v": "项目"}, "0:1": {"v": "金额"},
                "1:0": {"v": "甲"}, "1:1": {"v": 10},
                "2:0": {"v": "乙"}, "2:1": {"v": 20},
                "3:0": {"v": "小计"}, "3:1": {"v": 30},
                "4:0": {"v": "丙"}, "4:1": {"v": 40},
                "5:0": {"v": "丁"}, "5:1": {"v": 50},
                "6:0": {"v": "小计"}, "6:1": {"v": 90},
                "7:0": {"v": "合计"}, "7:1": {"v": 120},
            },
        }
    ]
    sub_wb = wb_store.save_workbook(sub_wb.path, payload, base_revision=sub_wb.revision)
    sub_out = workbook_range_to_record(wb_store, record_store, workbook_path=sub_wb.path)
    names = [r[sub_out.columns[0]["column_id"]] for r in sub_out.rows]
    vals = [r[sub_out.columns[1]["column_id"]] for r in sub_out.rows]
    assert names == ["甲", "乙", "丙", "丁"]
    assert vals == [10, 20, 40, 50]
    assert sum(vals) == 120
