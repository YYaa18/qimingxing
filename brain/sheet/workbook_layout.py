from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from brain.sheet.workbook_store import (
    WorkbookDocument,
    cell_key,
    col_index_to_letters,
    parse_a1_range,
    parse_cell_key,
    rc_to_a1,
)

_SUMMARY_KEYWORDS = ("合计", "总计", "小计", "汇总", "总金额", "total", "subtotal", "grand total")
_AGG_FORMULA_RE = re.compile(r"^=\s*(SUM|AVERAGE|AVG|COUNT|SUBTOTAL)\s*\(", re.IGNORECASE)


def _sheet_bounds(sheet: Dict[str, Any]) -> Tuple[int, int, int, int]:
    """Return ``(min_r, min_c, max_r, max_c)`` covering all non-empty cells and merges."""
    cells = sheet.get("cells") or {}
    merges = sheet.get("merges") or []
    if not cells and not merges:
        return 0, 0, -1, -1
    min_r, min_c = 10**9, 10**9
    max_r, max_c = -1, -1
    for key in cells:
        coord = parse_cell_key(key)
        if coord is None:
            continue
        r, c = coord
        min_r = min(min_r, r)
        min_c = min(min_c, c)
        max_r = max(max_r, r)
        max_c = max(max_c, c)
    for m in merges:
        min_r = min(min_r, int(m["r1"]))
        min_c = min(min_c, int(m["c1"]))
        max_r = max(max_r, int(m["r2"]))
        max_c = max(max_c, int(m["c2"]))
    return min_r, min_c, max_r, max_c


def _row_non_empty_cols(sheet: Dict[str, Any], row: int) -> List[int]:
    cols: List[int] = []
    prefix = f"{row}:"
    for key in sheet.get("cells") or {}:
        if key.startswith(prefix):
            coord = parse_cell_key(key)
            if coord is not None:
                cols.append(coord[1])
    cols.sort()
    return cols


def _detect_regions(sheet: Dict[str, Any], min_r: int, max_r: int) -> List[Dict[str, Any]]:
    """Split contiguous non-empty row bands into semantic regions / subtables."""
    if max_r < min_r:
        return []
    merge_rows = set()
    for m in sheet.get("merges") or []:
        for rr in range(int(m["r1"]), int(m["r2"]) + 1):
            merge_rows.add(rr)

    regions: List[Dict[str, Any]] = []
    band_start: Optional[int] = None
    band_min_c = 10**9
    band_max_c = -1

    def flush(end_row: int) -> None:
        nonlocal band_start, band_min_c, band_max_c
        if band_start is None or band_max_c < band_min_c:
            band_start = None
            return
        regions.append(
            {
                "range": f"{rc_to_a1(band_start, band_min_c)}:{rc_to_a1(end_row, band_max_c)}",
                "r1": band_start,
                "c1": band_min_c,
                "r2": end_row,
                "c2": band_max_c,
                "row_count": end_row - band_start + 1,
                "col_count": band_max_c - band_min_c + 1,
            }
        )
        band_start = None
        band_min_c = 10**9
        band_max_c = -1

    for r in range(min_r, max_r + 1):
        cols = _row_non_empty_cols(sheet, r)
        if cols or r in merge_rows:
            if band_start is None:
                band_start = r
            if cols:
                band_min_c = min(band_min_c, cols[0])
                band_max_c = max(band_max_c, cols[-1])
            for m in sheet.get("merges") or []:
                if int(m["r1"]) <= r <= int(m["r2"]):
                    band_min_c = min(band_min_c, int(m["c1"]))
                    band_max_c = max(band_max_c, int(m["c2"]))
        else:
            flush(r - 1)
    flush(max_r)
    return regions


def inspect_sheet_layout(sheet: Dict[str, Any]) -> Dict[str, Any]:
    """Produce a concise semantic layout map for a single workbook sheet."""
    cells: Dict[str, Dict[str, Any]] = sheet.get("cells") or {}
    merges: List[Dict[str, int]] = sheet.get("merges") or []
    min_r, min_c, max_r, max_c = _sheet_bounds(sheet)
    used_range = f"{rc_to_a1(min_r, min_c)}:{rc_to_a1(max_r, max_c)}" if max_r >= 0 else ""

    title_banners: List[Dict[str, Any]] = []
    merge_summaries: List[str] = []
    for m in merges[:40]:
        r1, c1, r2, c2 = int(m["r1"]), int(m["c1"]), int(m["r2"]), int(m["c2"])
        ref = f"{rc_to_a1(r1, c1)}:{rc_to_a1(r2, c2)}"
        val = str((cells.get(cell_key(r1, c1)) or {}).get("v") or "").strip()
        merge_summaries.append(f"{ref} ({val[:24]})" if val else ref)
        if r1 == r2 and (c2 - c1) >= 2 and r1 <= 3 and val:
            title_banners.append({"range": ref, "text": val[:80]})

    summary_rows: List[Dict[str, Any]] = []
    formula_cells: List[Dict[str, Any]] = []
    for key, cell in cells.items():
        coord = parse_cell_key(key)
        if coord is None:
            continue
        r, c = coord
        f_str = str(cell.get("f") or "").strip()
        v_str = str(cell.get("v") or "").strip()
        if f_str:
            formula_cells.append(
                {"ref": rc_to_a1(r, c), "formula": f_str, "value": cell.get("v")}
            )
        lowered = v_str.lower()
        is_summary_kw = any(kw in lowered for kw in _SUMMARY_KEYWORDS)
        is_summary_formula = bool(f_str and _AGG_FORMULA_RE.match(f_str))
        if is_summary_kw or is_summary_formula:
            if not any(item["row"] == r + 1 for item in summary_rows):
                summary_rows.append(
                    {
                        "row": r + 1,
                        "label": v_str[:40] if is_summary_kw else f_str[:40],
                        "sample_ref": rc_to_a1(r, c),
                    }
                )

    regions = _detect_regions(sheet, min_r, max_r)
    header_preview: List[Dict[str, Any]] = []
    if max_r >= 0:
        for r in range(min_r, min(max_r + 1, min_r + 5)):
            row_vals: Dict[str, Any] = {}
            for c in range(min_c, min(max_c + 1, min_c + 16)):
                cell = cells.get(cell_key(r, c))
                if cell and ("v" in cell or "f" in cell):
                    row_vals[col_index_to_letters(c)] = cell.get("v", cell.get("f"))
            if row_vals:
                header_preview.append({"row": r + 1, "values": row_vals})

    return {
        "sheet_id": sheet["sheet_id"],
        "name": sheet["name"],
        "used_range": used_range,
        "cell_count": len(cells),
        "merge_count": len(merges),
        "formula_count": len(formula_cells),
        "frozen": sheet.get("frozen") or {"rows": 0, "cols": 0},
        "title_banners": title_banners[:5],
        "regions": regions[:12],
        "merges_sample": merge_summaries[:20],
        "summary_rows": summary_rows[:12],
        "formula_samples": formula_cells[:15],
        "top_rows_preview": header_preview,
    }


def inspect_workbook_layout(doc: WorkbookDocument) -> Dict[str, Any]:
    return {
        "path": doc.path,
        "title": doc.title,
        "revision": doc.revision,
        "active_sheet": doc.active_sheet,
        "sheet_count": doc.sheet_count,
        "sheets": [inspect_sheet_layout(s) for s in doc.sheets],
    }


def read_workbook_range(
    doc: WorkbookDocument,
    range_expr: str,
    *,
    sheet_ref: Optional[str] = None,
    max_cells: int = 400,
) -> Dict[str, Any]:
    """Read a rectangular A1 range with cell values, formulas, styles, and overlapping merges."""
    parsed_sheet, r1, c1, r2, c2 = parse_a1_range(range_expr)
    sheet = doc.get_sheet(parsed_sheet or sheet_ref)
    cells_map: Dict[str, Dict[str, Any]] = sheet.get("cells") or {}
    merges: List[Dict[str, int]] = sheet.get("merges") or []

    total_cells = (r2 - r1 + 1) * (c2 - c1 + 1)
    truncated = False
    if total_cells > max_cells:
        cols = max(1, c2 - c1 + 1)
        allowed_rows = max(1, max_cells // cols)
        r2 = min(r2, r1 + allowed_rows - 1)
        truncated = True

    rows_data: List[Dict[str, Any]] = []
    for r in range(r1, r2 + 1):
        row_cells: Dict[str, Any] = {}
        for c in range(c1, c2 + 1):
            cell = cells_map.get(cell_key(r, c))
            if cell is not None:
                entry: Dict[str, Any] = {}
                if "v" in cell:
                    entry["v"] = cell["v"]
                if "f" in cell:
                    entry["f"] = cell["f"]
                if "fmt" in cell:
                    entry["fmt"] = cell["fmt"]
                if "s" in cell:
                    entry["s"] = cell["s"]
                if "doc_ref" in cell:
                    entry["doc_ref"] = cell["doc_ref"]
                row_cells[col_index_to_letters(c)] = entry
        rows_data.append({"row": r + 1, "cells": row_cells})

    overlapping_merges = [
        {
            "range": f"{rc_to_a1(m['r1'], m['c1'])}:{rc_to_a1(m['r2'], m['c2'])}",
            "r1": m["r1"],
            "c1": m["c1"],
            "r2": m["r2"],
            "c2": m["c2"],
        }
        for m in merges
        if not (m["r2"] < r1 or r2 < m["r1"] or m["c2"] < c1 or c2 < m["c1"])
    ]

    return {
        "path": doc.path,
        "revision": doc.revision,
        "sheet_id": sheet["sheet_id"],
        "sheet_name": sheet["name"],
        "range": f"{rc_to_a1(r1, c1)}:{rc_to_a1(r2, c2)}",
        "truncated": truncated,
        "merges": overlapping_merges,
        "rows": rows_data,
    }
