from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from brain.sheet.base_store import SheetStoreError
from brain.sheet.embed_service import _filter_record_rows
from brain.sheet.store import SheetStore, SheetTable
from brain.sheet.workbook_layout import inspect_sheet_layout
from brain.sheet.workbook_store import (
    WorkbookDocument,
    WorkbookStore,
    cell_key,
    col_index_to_letters,
    parse_a1_range,
)

_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$")
_CURRENCY_RE = re.compile(r"^[¥$€£]\s*-?[\d,]+(?:\.\d+)?$")


def _infer_column_type(values: List[Any]) -> str:
    non_empty = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_empty:
        return "text"
    if all(isinstance(v, bool) or str(v).strip().lower() in {"true", "false", "是", "否"} for v in non_empty):
        return "checkbox"
    if all(_CURRENCY_RE.match(str(v).strip()) for v in non_empty):
        return "currency"
    if all(_is_numeric(v) for v in non_empty):
        return "number"
    if all(_DATE_RE.match(str(v).strip()) for v in non_empty):
        return "date"
    if all(str(v).strip().startswith(("[[", "docs/", "topics/")) for v in non_empty):
        return "wikilink"
    return "text"


def _is_numeric(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        return True
    s = str(val).strip().replace(",", "").replace("¥", "").replace("$", "")
    if not s:
        return False
    try:
        float(s)
        return True
    except ValueError:
        return False


def _slug_col_id(name: str, idx: int, seen: set[str]) -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "_", name.strip().lower()).strip("_")
    base = ascii_part if ascii_part else f"col_{idx + 1}"
    cand = base
    n = 2
    while cand in seen:
        cand = f"{base}_{n}"
        n += 1
    seen.add(cand)
    return cand


def _unmerge_value_matrix(
    sheet: Dict[str, Any],
    r1: int,
    c1: int,
    r2: int,
    c2: int,
) -> List[List[Any]]:
    """Build a dense matrix for [r1..r2, c1..c2] propagating merged top-left values."""
    cells = sheet.get("cells") or {}
    merges = sheet.get("merges") or []

    # Map every covered coordinate in range to its merge origin value
    merge_fill: Dict[Tuple[int, int], Any] = {}
    for m in merges:
        if not isinstance(m, dict):
            continue
        mr1, mc1 = int(m.get("r1", 0)), int(m.get("c1", 0))
        mr2, mc2 = int(m.get("r2", 0)), int(m.get("c2", 0))
        origin = cells.get(cell_key(mr1, mc1)) or {}
        val = origin.get("v", origin.get("f", ""))
        for r in range(max(r1, mr1), min(r2, mr2) + 1):
            for c in range(max(c1, mc1), min(c2, mc2) + 1):
                merge_fill[(r, c)] = val

    matrix: List[List[Any]] = []
    for r in range(r1, r2 + 1):
        row_vals: List[Any] = []
        for c in range(c1, c2 + 1):
            entry = cells.get(cell_key(r, c))
            if isinstance(entry, dict):
                val = entry.get("v", entry.get("f", ""))
            elif (r, c) in merge_fill:
                val = merge_fill[(r, c)]
            else:
                val = ""
            row_vals.append(val)
        matrix.append(row_vals)
    return matrix


def workbook_range_to_record(
    wb_store: WorkbookStore,
    record_store: SheetStore,
    *,
    workbook_path: str,
    sheet_ref: str = "",
    range_expr: str = "",
    title: str = "",
    header_row: int = 0,
) -> SheetTable:
    """Convert a workbook sheet/range into a structured `.qtable.json` by unmerging cells."""
    doc = wb_store.read_workbook(workbook_path)
    target_sheet = doc.get_sheet(sheet_ref or None)
    eff_range = str(range_expr or "").strip()
    if not eff_range:
        layout = inspect_sheet_layout(target_sheet)
        eff_range = layout.get("used_range") or ""
    if not eff_range:
        raise SheetStoreError("目标自由表工作表为空，无法提取结构化表。")

    _, r1, c1, r2, c2 = parse_a1_range(eff_range)
    matrix = _unmerge_value_matrix(target_sheet, r1, c1, r2, c2)
    if len(matrix) < 1:
        raise SheetStoreError("选区没有可提取的数据行。")

    h_idx = max(0, min(len(matrix) - 1, int(header_row or 0)))
    raw_headers = matrix[h_idx]
    data_rows = [
        r for r in matrix[h_idx + 1 :]
        if any(v is not None and str(v).strip() != "" for v in r)
    ]

    seen_ids: set[str] = set()
    columns: List[Dict[str, Any]] = []
    for ci, raw_h in enumerate(raw_headers):
        col_name = str(raw_h or "").strip() or f"列{ci + 1}"
        col_id = _slug_col_id(col_name, ci, seen_ids)
        col_vals = [row[ci] for row in data_rows if ci < len(row)]
        col_type = _infer_column_type(col_vals)
        columns.append(
            {
                "column_id": col_id,
                "name": col_name,
                "type": col_type,
                "width": 160,
            }
        )

    rows: List[Dict[str, Any]] = []
    for ri, raw_row in enumerate(data_rows):
        record: Dict[str, Any] = {"row_id": f"r{ri + 1}"}
        for ci, col in enumerate(columns):
            val = raw_row[ci] if ci < len(raw_row) else ""
            if col["type"] == "number" and _is_numeric(val):
                try:
                    num = float(str(val).replace(",", "").replace("¥", "").replace("$", ""))
                    val = int(num) if num.is_integer() else num
                except ValueError:
                    pass
            record[col["column_id"]] = val
        rows.append(record)

    out_title = str(title or "").strip() or f"{doc.title}（结构化）"
    table = record_store.create_empty_table(out_title)
    raw = dict(table.raw)
    raw["schema"]["columns"] = columns
    raw["rows"] = rows
    raw["views"] = [{"view_id": "all", "name": "全部", "type": "table"}]
    return record_store.save_table(table.path, raw, base_revision=table.revision)


def record_to_workbook(
    record_store: SheetStore,
    wb_store: WorkbookStore,
    *,
    table_path: str,
    view_id: str = "",
    title: str = "",
    include_summary_row: bool = True,
) -> WorkbookDocument:
    """Convert a structured `.qtable.json` into a formatted `.qsheet.json` report workbook."""
    table = record_store.read_table(table_path)
    filtered_rows, active_view = _filter_record_rows(table, view_id)
    cols = list(table.columns)
    if not cols:
        raise SheetStoreError("源结构化表没有定义任何列，无法转换。")

    out_title = str(title or "").strip() or f"{table.title}（自由报表）"
    sheet_name = str(active_view.get("name") or "总表")[:31]
    col_count = max(1, len(cols))

    cells: Dict[str, Dict[str, Any]] = {}
    merges: List[Dict[str, int]] = []
    col_widths: Dict[str, int] = {}

    # Row 0: Merged banner title
    cells["0:0"] = {"v": out_title, "s": "st_title"}
    if col_count > 1:
        merges.append({"r1": 0, "c1": 0, "r2": 0, "c2": col_count - 1})

    # Row 1: Styled column headers
    numeric_col_indices: List[int] = []
    for ci, col in enumerate(cols):
        cells[cell_key(1, ci)] = {
            "v": str(col.get("name") or col.get("column_id") or f"列{ci + 1}"),
            "s": "st_header",
        }
        w = int(col.get("width") or 140)
        col_widths[str(ci)] = max(90, min(320, w))
        if str(col.get("type") or "") in {"number", "currency"}:
            numeric_col_indices.append(ci)

    # Row 2..N+1: Data rows
    for ri, row in enumerate(filtered_rows):
        grid_r = ri + 2
        for ci, col in enumerate(cols):
            cid = str(col.get("column_id") or "")
            val = row.get(cid)
            if val is None or val == "":
                continue
            entry: Dict[str, Any] = {}
            ctype = str(col.get("type") or "")
            if ctype == "wikilink":
                raw_s = str(val).strip()
                clean = raw_s.strip("[]")
                doc_path = clean.split("|")[0].strip()
                doc_label = clean.split("|")[1].strip() if "|" in clean else doc_path
                entry["v"] = doc_label
                if doc_path:
                    entry["doc_ref"] = {"path": doc_path, "title": doc_label}
            else:
                entry["v"] = val
            if ctype == "currency":
                entry["fmt"] = "¥#,##0"
            cells[cell_key(grid_r, ci)] = entry

    # Optional summary row with live =SUM(...) formulas
    total_rows = len(filtered_rows) + 2
    if include_summary_row and filtered_rows and numeric_col_indices:
        sum_r = len(filtered_rows) + 2
        cells[cell_key(sum_r, 0)] = {"v": "合计", "s": "st_summary"}
        for ci in numeric_col_indices:
            col_letter = col_index_to_letters(ci)
            start_a1 = f"{col_letter}3"
            end_a1 = f"{col_letter}{len(filtered_rows) + 2}"
            cid = str(cols[ci].get("column_id") or "")
            s_val = 0.0
            for r in filtered_rows:
                raw_v = r.get(cid)
                if _is_numeric(raw_v):
                    s_val += float(str(raw_v).replace(",", "").replace("¥", "").replace("$", ""))
            display_sum: Any = int(s_val) if s_val.is_integer() else round(s_val, 2)
            entry_sum: Dict[str, Any] = {
                "f": f"=SUM({start_a1}:{end_a1})",
                "v": display_sum,
                "s": "st_summary",
            }
            if str(cols[ci].get("type") or "") == "currency":
                entry_sum["fmt"] = "¥#,##0"
            cells[cell_key(sum_r, ci)] = entry_sum
        total_rows += 1

    styles = {
        "st_title": {"bold": True, "fontSize": 15, "align": "center", "bg": "#F5F6F8"},
        "st_header": {"bold": True, "align": "left", "bg": "#F0F2F5"},
        "st_summary": {"bold": True, "bg": "#FAFBFD"},
    }
    workbook = wb_store.create_empty_workbook(out_title)
    payload = workbook.to_payload()
    payload["sheets"] = [
        {
            "sheet_id": "s1",
            "name": sheet_name,
            "row_count": max(30, total_rows + 10),
            "col_count": max(12, col_count + 4),
            "frozen": {"rows": 2, "cols": 0},
            "col_widths": col_widths,
            "row_heights": {"0": 36, "1": 32},
            "merges": merges,
            "cells": cells,
        }
    ]
    payload["active_sheet"] = "s1"
    payload["styles"] = styles
    return wb_store.save_workbook(workbook.path, payload, base_revision=workbook.revision)
