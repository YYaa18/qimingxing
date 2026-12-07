from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.sheet.base_store import SheetStoreError
from brain.sheet.store import SheetStore, SheetTable
from brain.sheet.workbook_layout import inspect_sheet_layout, read_workbook_range
from brain.sheet.workbook_store import WorkbookStore, a1_to_rc, cell_key


def is_workbook_path(path: str) -> bool:
    return str(path or "").strip().lower().endswith(".qsheet.json")


def _filter_record_rows(table: SheetTable, view_id: str) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    view: Dict[str, Any] = {}
    if view_id:
        for item in table.views:
            if isinstance(item, dict) and str(item.get("view_id") or "") == view_id:
                view = item
                break
    elif table.views and isinstance(table.views[0], dict):
        view = table.views[0]

    rows = list(table.rows)
    row_ids = view.get("row_ids")
    if isinstance(row_ids, list) and row_ids:
        allowed = {str(rid) for rid in row_ids}
        rows = [r for r in rows if str(r.get("row_id") or "") in allowed]

    filters = view.get("filters")
    if isinstance(filters, list) and filters:
        for flt in filters:
            if not isinstance(flt, dict):
                continue
            col = str(flt.get("column") or "").strip()
            op = str(flt.get("op") or "eq").strip().lower()
            val = flt.get("value")
            if not col:
                continue
            rows = [r for r in rows if _match_filter(r.get(col), op, val)]

    sort = view.get("sort")
    if isinstance(sort, dict) and str(sort.get("column") or "").strip():
        scol = str(sort["column"]).strip()
        desc = str(sort.get("direction") or "asc").strip().lower() == "desc"
        rows.sort(key=lambda r: _sort_key(r.get(scol)), reverse=desc)

    return rows, view


def _match_filter(cell_val: Any, op: str, target: Any) -> bool:
    s_cell = "" if cell_val is None else str(cell_val).strip()
    s_target = "" if target is None else str(target).strip()
    if op == "is_empty":
        return s_cell == ""
    if op == "is_not_empty":
        return s_cell != ""
    if op == "eq":
        return s_cell == s_target
    if op == "ne":
        return s_cell != s_target
    if op == "contains":
        return s_target.lower() in s_cell.lower()
    if op == "not_contains":
        return s_target.lower() not in s_cell.lower()
    if op in {"in", "not_in"}:
        allowed = [str(x).strip() for x in (target if isinstance(target, list) else [target])]
        hit = s_cell in allowed
        return hit if op == "in" else not hit
    try:
        n_cell = float(s_cell.replace(",", "").replace("¥", "").replace("$", ""))
        n_target = float(s_target.replace(",", "").replace("¥", "").replace("$", ""))
        if op == "gt":
            return n_cell > n_target
        if op == "gte":
            return n_cell >= n_target
        if op == "lt":
            return n_cell < n_target
        if op == "lte":
            return n_cell <= n_target
    except ValueError:
        return False
    return True


def _sort_key(value: Any) -> tuple[int, Any]:
    if value is None or value == "":
        return (2, "")
    try:
        return (0, float(str(value).replace(",", "").replace("¥", "").replace("$", "")))
    except ValueError:
        return (1, str(value).lower())


def resolve_sheet_embed(
    sheets_root: Path,
    *,
    path: str,
    view: str = "",
    sheet: str = "",
    range_expr: str = "",
    limit: int = 40,
) -> Dict[str, Any]:
    """Fetch a compact live snapshot for an embedded table block inside a LiveDoc."""
    clean_path = str(path or "").strip()
    if not clean_path:
        raise SheetStoreError("path 不能为空")

    if is_workbook_path(clean_path):
        wb_store = WorkbookStore(sheets_root)
        doc = wb_store.read_workbook(clean_path)
        target_sheet = doc.get_sheet(sheet or None)
        eff_range = str(range_expr or "").strip()
        if not eff_range:
            layout = inspect_sheet_layout(target_sheet)
            eff_range = layout.get("used_range") or "A1:H12"
        rng = read_workbook_range(doc, eff_range, sheet_ref=target_sheet["sheet_id"], max_cells=300)
        return {
            "kind": "workbook",
            "path": doc.path,
            "title": doc.title,
            "revision": doc.revision,
            "sheet_id": rng["sheet_id"],
            "sheet_name": rng["sheet_name"],
            "sheets": [{"sheet_id": s["sheet_id"], "name": s["name"]} for s in doc.sheets],
            "range": rng["range"],
            "merges": rng["merges"],
            "rows": rng["rows"],
            "styles": doc.styles,
        }

    store = SheetStore(sheets_root)
    table = store.read_table(clean_path)
    filtered_rows, active_view = _filter_record_rows(table, view)
    capped = max(1, min(100, int(limit or 40)))
    return {
        "kind": "record",
        "path": table.path,
        "title": table.title,
        "revision": table.revision,
        "view_id": str(active_view.get("view_id") or "all"),
        "view_name": str(active_view.get("name") or "全部"),
        "views": [
            {"view_id": str(v.get("view_id") or ""), "name": str(v.get("name") or "")}
            for v in table.views
            if isinstance(v, dict)
        ],
        "columns": table.columns[:16],
        "rows": filtered_rows[:capped],
        "total_rows": len(filtered_rows),
        "truncated": len(filtered_rows) > capped,
    }


def resolve_inline_metric(
    sheets_root: Path,
    *,
    path: str,
    view: str = "",
    column: str = "",
    agg: str = "count",
    sheet: str = "",
    cell: str = "",
) -> Dict[str, Any]:
    """Resolve a live inline metric pill (`[[metric:...]]`) to a formatted display value."""
    clean_path = str(path or "").strip()
    if not clean_path:
        raise SheetStoreError("path 不能为空")

    if is_workbook_path(clean_path):
        wb_store = WorkbookStore(sheets_root)
        doc = wb_store.read_workbook(clean_path)
        target_sheet = doc.get_sheet(sheet or None)
        ref = str(cell or "A1").strip()
        r, c = a1_to_rc(ref)
        entry = (target_sheet.get("cells") or {}).get(cell_key(r, c)) or {}
        raw_val = entry.get("v", entry.get("f", ""))
        display = _format_metric_number(raw_val) if isinstance(raw_val, (int, float)) else str(raw_val or "—")
        return {
            "ok": True,
            "kind": "workbook",
            "path": doc.path,
            "title": doc.title,
            "sheet": target_sheet["name"],
            "cell": ref.upper(),
            "raw_value": raw_val,
            "display": display,
            "label": f"{doc.title} · {target_sheet['name']}!{ref.upper()}",
        }

    store = SheetStore(sheets_root)
    table = store.read_table(clean_path)
    rows, active_view = _filter_record_rows(table, view)
    eff_agg = str(agg or "count").strip().lower()
    if eff_agg == "count" or not column:
        val: Any = len(rows)
        return {
            "ok": True,
            "kind": "record",
            "path": table.path,
            "title": table.title,
            "view": str(active_view.get("view_id") or ""),
            "agg": "count",
            "column": column,
            "raw_value": val,
            "display": f"{val:,}",
            "label": f"{table.title} · {active_view.get('name') or '全部'} 行数",
        }

    col_id = _resolve_col(table.columns, column)
    nums: List[float] = []
    for row in rows:
        raw = row.get(col_id)
        if raw is None or raw == "":
            continue
        try:
            nums.append(float(str(raw).replace(",", "").replace("¥", "").replace("$", "")))
        except ValueError:
            continue

    if not nums:
        result_val = 0.0
    elif eff_agg == "sum":
        result_val = sum(nums)
    elif eff_agg in {"avg", "average"}:
        result_val = sum(nums) / len(nums)
    elif eff_agg == "min":
        result_val = min(nums)
    elif eff_agg == "max":
        result_val = max(nums)
    else:
        result_val = float(len(nums))

    return {
        "ok": True,
        "kind": "record",
        "path": table.path,
        "title": table.title,
        "view": str(active_view.get("view_id") or ""),
        "agg": eff_agg,
        "column": col_id,
        "raw_value": result_val,
        "display": _format_metric_number(result_val),
        "label": f"{table.title} · {column} ({eff_agg})",
    }


def update_embed_cell(
    sheets_root: Path,
    *,
    path: str,
    base_revision: str,
    value: Any,
    row_id: str = "",
    column_id: str = "",
    sheet: str = "",
    cell_ref: str = "",
) -> Dict[str, Any]:
    """Persist an in-place cell edit from an embedded table block back to disk."""
    clean_path = str(path or "").strip()
    if is_workbook_path(clean_path):
        wb_store = WorkbookStore(sheets_root)
        cell_op: Dict[str, Any] = {"ref": cell_ref}
        if isinstance(value, str) and value.strip().startswith("="):
            cell_op["f"] = value.strip()
        else:
            cell_op["v"] = value
        new_raw, _ = wb_store.apply_ops(
            clean_path,
            [{"op": "set_cells", "sheet": sheet, "cells": [cell_op]}],
            base_revision=base_revision,
        )
        saved = wb_store.save_workbook(clean_path, new_raw, base_revision=base_revision)
        return {"ok": True, "kind": "workbook", "path": saved.path, "revision": saved.revision}

    store = SheetStore(sheets_root)
    new_raw, _ = store.apply_ops(
        clean_path,
        [{"op": "update_cells", "cells": [{"row_id": row_id, "column_id": column_id, "value": value}]}],
        base_revision=base_revision,
    )
    saved = store.save_table(clean_path, new_raw, base_revision=base_revision)
    return {"ok": True, "kind": "record", "path": saved.path, "revision": saved.revision}


def _resolve_col(columns: List[Dict[str, Any]], requested: str) -> str:
    key = str(requested or "").strip()
    for col in columns:
        if not isinstance(col, dict):
            continue
        cid = str(col.get("column_id") or "").strip()
        name = str(col.get("name") or "").strip()
        if key == cid or (name and key == name):
            return cid or key
    return key


def _format_metric_number(val: float | int) -> str:
    if isinstance(val, int) or float(val).is_integer():
        return f"{int(val):,}"
    return f"{float(val):,.2f}"
