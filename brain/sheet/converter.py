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
_VERT_AGG_FORMULA_RE = re.compile(
    r"^=\s*(?:SUM|AVERAGE|AVG|SUBTOTAL|COUNT|COUNTA|MIN|MAX)\s*\((.*)\)\s*$",
    re.IGNORECASE,
)
_A1_RANGE_TOKEN_RE = re.compile(r"([A-Z]{1,3})(\d+)\s*:\s*([A-Z]{1,3})(\d+)", re.IGNORECASE)
_A1_CELL_TOKEN_RE = re.compile(r"\b([A-Z]{1,3})(\d+)\b", re.IGNORECASE)
_EXACT_SUMMARY_LABELS = frozenset(
    {"合计", "总计", "小计", "汇总", "总金额", "total", "grand total", "subtotal", "sum"}
)


def _to_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "").replace("¥", "").replace("$", "").replace("€", "").replace("£", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


_LEADING_ZERO_CODE_RE = re.compile(r"^[+-]?0\d+$")


def _is_banner_title_row(
    sheet: Dict[str, Any],
    grid_r: int,
    c1: int,
    c2: int,
    matrix_row: List[Any],
) -> bool:
    """Return True if *grid_r* looks like a leading banner/title/subtitle row."""
    cells = sheet.get("cells") or {}
    merges = sheet.get("merges") or []

    non_empty_indices = [
        ci for ci, v in enumerate(matrix_row) if v is not None and str(v).strip() != ""
    ]
    if not non_empty_indices:
        return True

    distinct_values = {str(matrix_row[ci]).strip() for ci in non_empty_indices}
    origin = cells.get(cell_key(grid_r, c1))
    if isinstance(origin, dict) and origin.get("s") == "st_title" and len(distinct_values) == 1:
        return True

    if c2 <= c1:
        return False

    # Single-cell title/subtitle row (e.g. "单位：元" in A2 while headers span A3:D3)
    raw_non_empty_cols = [
        c for c in range(c1, c2 + 1)
        if isinstance(cells.get(cell_key(grid_r, c)), dict)
        and str(cells[cell_key(grid_r, c)].get("v", cells[cell_key(grid_r, c)].get("f", ""))).strip() != ""
    ]
    if len(raw_non_empty_cols) <= 1 and len(distinct_values) == 1:
        return True

    # Horizontal merge covering multiple columns with only one distinct banner value
    for m in merges:
        if not isinstance(m, dict):
            continue
        mr1, mc1 = int(m.get("r1", 0)), int(m.get("c1", 0))
        mr2, mc2 = int(m.get("r2", 0)), int(m.get("c2", 0))
        if mr1 <= grid_r <= mr2 and mc2 > mc1 and len(distinct_values) == 1:
            if mc1 <= c1 and mc2 >= c2:
                return True
            if all(mc1 <= (c1 + ci) <= mc2 for ci in non_empty_indices):
                return True

    return False


def _detect_header_index(
    sheet: Dict[str, Any],
    r1: int,
    c1: int,
    c2: int,
    matrix: List[List[Any]],
) -> Tuple[int, List[int]]:
    """Auto-detect the header row index within *matrix*, skipping leading banner/empty rows."""
    cells = sheet.get("cells") or {}
    max_scan = min(len(matrix) - 1, 6)
    skipped_banner_rows: List[int] = []
    idx = 0
    while idx < max_scan:
        if not _is_banner_title_row(sheet, r1 + idx, c1, c2, matrix[idx]):
            break
        has_header_below = False
        if c2 <= c1:
            # Single-column sheet: skip leading empty / st_title row if a header + data exist below
            for probe in range(idx + 1, len(matrix)):
                entry = cells.get(cell_key(r1 + probe, c1))
                if isinstance(entry, dict) and entry.get("s") == "st_header":
                    has_header_below = True
                    break
            if not has_header_below:
                non_empty_below = [
                    p for p in range(idx + 1, len(matrix))
                    if any(v is not None and str(v).strip() != "" for v in matrix[p])
                ]
                if len(non_empty_below) >= 2:
                    has_header_below = True
        else:
            # Multi-column sheet: require a subsequent row with >= 2 distinct non-empty cells
            for probe in range(idx + 1, len(matrix)):
                probe_vals = [str(v).strip() for v in matrix[probe] if v is not None and str(v).strip() != ""]
                if len(probe_vals) >= 2 and len(set(probe_vals)) >= 2:
                    has_header_below = True
                    break
        if not has_header_below:
            break
        skipped_banner_rows.append(r1 + idx + 1)  # 1-based Excel row number
        idx += 1
    return idx, skipped_banner_rows


def _has_vertical_aggregate_formula(sheet: Dict[str, Any], grid_r: int, c1: int, c2: int) -> bool:
    """Return True if *grid_r* contains a vertical aggregation formula referencing rows above it."""
    cells = sheet.get("cells") or {}
    excel_row = grid_r + 1
    for c in range(c1, c2 + 1):
        entry = cells.get(cell_key(grid_r, c))
        if not isinstance(entry, dict):
            continue
        formula = str(entry.get("f") or "").strip()
        match = _VERT_AGG_FORMULA_RE.match(formula)
        if not match:
            continue
        args = match.group(1)
        for col_a, row_a_s, col_b, row_b_s in _A1_RANGE_TOKEN_RE.findall(args):
            row_a, row_b = int(row_a_s), int(row_b_s)
            if col_a.upper() == col_b.upper() and row_a < row_b and row_b < excel_row:
                return True
        # Also handle explicit cell lists like =SUM(B3,B4,B5) in the same column above excel_row
        refs = _A1_CELL_TOKEN_RE.findall(args)
        above_by_col: Dict[str, set[int]] = {}
        for col_ref, row_ref_s in refs:
            row_ref = int(row_ref_s)
            if row_ref < excel_row:
                above_by_col.setdefault(col_ref.upper(), set()).add(row_ref)
        if any(len(rows_in_col) >= 2 for rows_in_col in above_by_col.values()):
            return True
    return False


def _is_summary_style_row(sheet: Dict[str, Any], grid_r: int, c1: int, c2: int) -> bool:
    cells = sheet.get("cells") or {}
    for c in range(c1, c2 + 1):
        entry = cells.get(cell_key(grid_r, c))
        if isinstance(entry, dict) and entry.get("s") == "st_summary":
            return True
    return False


def _first_text_label(row_vals: List[Any]) -> str:
    for v in row_vals:
        if v is None:
            continue
        text = str(v).strip()
        if text and _to_float(v) is None:
            return text
    return ""


def _matches_row_sum(row_vals: List[Any], candidate_rows: List[List[Any]]) -> bool:
    if not candidate_rows:
        return False
    numeric_checked = 0
    for ci, val in enumerate(row_vals):
        num = _to_float(val)
        if num is None:
            continue
        col_sum = 0.0
        col_has_num = False
        for prev in candidate_rows:
            if ci < len(prev):
                pv = _to_float(prev[ci])
                if pv is not None:
                    col_sum += pv
                    col_has_num = True
        if not col_has_num:
            return False
        tol = max(1e-6, abs(num) * 1e-6)
        if abs(col_sum - num) > tol:
            return False
        numeric_checked += 1
    return numeric_checked > 0


def _match_value_verified_summary_row(
    row_vals: List[Any],
    all_detail_rows: List[List[Any]],
    segment_detail_rows: List[List[Any]],
) -> Optional[str]:
    """Return a summary reason only when the row has an EXACT summary label AND matches segment or grand total."""
    if not all_detail_rows:
        return None
    label = _first_text_label(row_vals).rstrip("：:").strip().lower()
    if label not in _EXACT_SUMMARY_LABELS:
        return None
    if segment_detail_rows and _matches_row_sum(row_vals, segment_detail_rows):
        if len(segment_detail_rows) < len(all_detail_rows) or label in {"小计", "subtotal"}:
            return "verified_subtotal_row"
        return "verified_total_row"
    if _matches_row_sum(row_vals, all_detail_rows):
        return "verified_total_row"
    return None


def _classify_summary_row(
    sheet: Dict[str, Any],
    grid_r: int,
    c1: int,
    c2: int,
    row_vals: List[Any],
    all_detail_rows: List[List[Any]],
    segment_detail_rows: List[List[Any]],
) -> Optional[str]:
    """Return an exclusion reason if *grid_r* is a structural summary/subtotal row, else None."""
    if _has_vertical_aggregate_formula(sheet, grid_r, c1, c2):
        return "formula_summary"
    if _is_summary_style_row(sheet, grid_r, c1, c2):
        return "styled_summary"
    return _match_value_verified_summary_row(row_vals, all_detail_rows, segment_detail_rows)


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
    s = str(val).strip().replace(",", "").replace("¥", "").replace("$", "").replace("€", "").replace("£", "")
    if not s:
        return False
    # Preserve leading-zero text codes like "001", "01", "000123" as text rather than coercing to int.
    if _LEADING_ZERO_CODE_RE.match(s):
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


def _extract_workbook_plan(
    wb_store: WorkbookStore,
    *,
    workbook_path: str,
    sheet_ref: str = "",
    range_expr: str = "",
    header_row: Optional[int] = None,
    grid_header_row: Optional[int] = None,
    exclude_summary_rows: bool = True,
    excluded_rows: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Analyze a workbook sheet/range and return the extraction plan (columns, rows, diagnostics)."""
    doc = wb_store.read_workbook(workbook_path)
    target_sheet = doc.get_sheet(sheet_ref or None)
    eff_range = str(range_expr or "").strip()
    layout = inspect_sheet_layout(target_sheet)
    warnings: List[str] = []
    if not eff_range:
        eff_range = layout.get("used_range") or ""
        regions = layout.get("regions") or []
        if len(regions) > 1:
            warnings.append(f"检测到 {len(regions)} 个不连续数据区域，默认按整表范围 {eff_range} 提取，可在预览中指定精确选区。")
    if not eff_range:
        raise SheetStoreError("目标自由表工作表为空，无法提取结构化表。")

    _, r1, c1, r2, c2 = parse_a1_range(eff_range)
    matrix = _unmerge_value_matrix(target_sheet, r1, c1, r2, c2)
    if len(matrix) < 1:
        raise SheetStoreError("选区没有可提取的数据行。")

    skipped_banner_rows: List[int] = []
    if grid_header_row is not None and header_row is None:
        target_grid_r = int(grid_header_row) - 1
        if r1 <= target_grid_r <= r2:
            h_idx = target_grid_r - r1
        else:
            h_idx, skipped_banner_rows = _detect_header_index(target_sheet, r1, c1, c2, matrix)
            warnings.append(
                f"原指定的第 {int(grid_header_row)} 行表头不在选区 {eff_range} 内，已自动以第 {r1 + h_idx + 1} 行作为表头。"
            )
    elif header_row is None:
        h_idx, skipped_banner_rows = _detect_header_index(target_sheet, r1, c1, c2, matrix)
        if len(skipped_banner_rows) > 1:
            warnings.append(
                f"检测到多行标题（第 {', '.join(str(r) for r in skipped_banner_rows)} 行），已自动以第 {r1 + h_idx + 1} 行作为表头。"
            )
    else:
        h_idx = max(0, min(len(matrix) - 1, int(header_row)))

    explicit_excluded = {int(r) for r in (excluded_rows or []) if int(r) > 0}
    raw_headers = matrix[h_idx]
    detail_rows: List[List[Any]] = []
    segment_detail_rows: List[List[Any]] = []
    excluded_summary_rows: List[Dict[str, Any]] = []
    for rel_offset, raw_row in enumerate(matrix[h_idx + 1 :], start=h_idx + 1):
        if not any(v is not None and str(v).strip() != "" for v in raw_row):
            continue
        grid_r = r1 + rel_offset
        excel_row = grid_r + 1
        if excel_row in explicit_excluded:
            excluded_summary_rows.append(
                {
                    "row": excel_row,
                    "reason": "manual_excluded",
                    "label": _first_text_label(raw_row),
                }
            )
            segment_detail_rows = []
            continue
        if exclude_summary_rows:
            reason = _classify_summary_row(
                target_sheet, grid_r, c1, c2, raw_row, detail_rows, segment_detail_rows
            )
            if reason is not None:
                excluded_summary_rows.append(
                    {
                        "row": excel_row,
                        "reason": reason,
                        "label": _first_text_label(raw_row),
                    }
                )
                segment_detail_rows = []
                continue
        detail_rows.append(raw_row)
        segment_detail_rows.append(raw_row)

    if excluded_summary_rows:
        row_nums = ", ".join(str(item["row"]) for item in excluded_summary_rows)
        warnings.append(f"已自动排除 {len(excluded_summary_rows)} 行汇总/合计行（第 {row_nums} 行），避免重复计入明细。")

    cells = target_sheet.get("cells") or {}
    source_cols_meta = target_sheet.get("source_columns") or []
    seen_ids: set[str] = set()
    columns: List[Dict[str, Any]] = []
    for ci, raw_h in enumerate(raw_headers):
        col_name = str(raw_h or "").strip() or f"列{ci + 1}"
        col_id = _slug_col_id(col_name, ci, seen_ids)
        col_vals = [row[ci] for row in detail_rows if ci < len(row)]
        col_type = _infer_column_type(col_vals)
        grid_c = c1 + ci
        if (
            isinstance(source_cols_meta, list)
            and 0 <= grid_c < len(source_cols_meta)
            and isinstance(source_cols_meta[grid_c], dict)
            and str(source_cols_meta[grid_c].get("name") or "").strip() == col_name
        ):
            src_type = str(source_cols_meta[grid_c].get("type") or "").strip()
            if src_type in {"text", "number", "currency", "date", "checkbox", "wikilink"}:
                col_type = src_type
        if col_type == "number":
            # Preserve currency type when workbook cells carry currency formatting
            has_currency_fmt = any(
                isinstance(cells.get(cell_key(r, grid_c)), dict)
                and str(cells[cell_key(r, grid_c)].get("fmt") or "").lstrip().startswith(("¥", "$", "€", "£"))
                for r in range(r1 + h_idx + 1, r2 + 1)
            )
            if has_currency_fmt:
                col_type = "currency"
        columns.append(
            {
                "column_id": col_id,
                "name": col_name,
                "type": col_type,
                "width": 160,
            }
        )

    rows: List[Dict[str, Any]] = []
    for ri, raw_row in enumerate(detail_rows):
        record: Dict[str, Any] = {"row_id": f"r{ri + 1}"}
        for ci, col in enumerate(columns):
            val = raw_row[ci] if ci < len(raw_row) else ""
            if col["type"] in {"number", "currency"} and _is_numeric(val):
                num = _to_float(val)
                if num is not None:
                    val = int(num) if num.is_integer() else num
            elif col["type"] == "text" and val is not None and not isinstance(val, str):
                val = str(val)
            record[col["column_id"]] = val
        rows.append(record)

    return {
        "doc": doc,
        "detected_range": eff_range,
        "header_row": h_idx,
        "grid_header_row": r1 + h_idx + 1,
        "skipped_banner_rows": skipped_banner_rows,
        "excluded_summary_rows": excluded_summary_rows,
        "warnings": warnings,
        "columns": columns,
        "rows": rows,
    }


def preview_workbook_to_record(
    wb_store: WorkbookStore,
    *,
    workbook_path: str,
    sheet_ref: str = "",
    range_expr: str = "",
    header_row: Optional[int] = None,
    grid_header_row: Optional[int] = None,
    exclude_summary_rows: bool = True,
    excluded_rows: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Preview how a workbook sheet/range will be converted into a structured record table."""
    plan = _extract_workbook_plan(
        wb_store,
        workbook_path=workbook_path,
        sheet_ref=sheet_ref,
        range_expr=range_expr,
        header_row=header_row,
        grid_header_row=grid_header_row,
        exclude_summary_rows=exclude_summary_rows,
        excluded_rows=excluded_rows,
    )
    return {
        "ok": True,
        "preview": True,
        "source_title": plan["doc"].title,
        "detected_range": plan["detected_range"],
        "header_row": plan["header_row"],
        "grid_header_row": plan["grid_header_row"],
        "skipped_banner_rows": plan["skipped_banner_rows"],
        "excluded_summary_rows": plan["excluded_summary_rows"],
        "warnings": plan["warnings"],
        "columns": plan["columns"],
        "row_count": len(plan["rows"]),
        "sample_rows": plan["rows"][:5],
    }


def workbook_range_to_record(
    wb_store: WorkbookStore,
    record_store: SheetStore,
    *,
    workbook_path: str,
    sheet_ref: str = "",
    range_expr: str = "",
    title: str = "",
    header_row: Optional[int] = None,
    grid_header_row: Optional[int] = None,
    exclude_summary_rows: bool = True,
    excluded_rows: Optional[List[int]] = None,
) -> SheetTable:
    """Convert a workbook sheet/range into a structured `.qtable.json` by unmerging cells."""
    plan = _extract_workbook_plan(
        wb_store,
        workbook_path=workbook_path,
        sheet_ref=sheet_ref,
        range_expr=range_expr,
        header_row=header_row,
        grid_header_row=grid_header_row,
        exclude_summary_rows=exclude_summary_rows,
        excluded_rows=excluded_rows,
    )
    doc: WorkbookDocument = plan["doc"]
    out_title = str(title or "").strip() or f"{doc.title}（结构化）"
    table = record_store.create_empty_table(out_title)
    raw = dict(table.raw)
    raw["schema"]["columns"] = plan["columns"]
    raw["rows"] = plan["rows"]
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
            "source_columns": [
                {
                    "column_id": str(col.get("column_id") or ""),
                    "name": str(col.get("name") or col.get("column_id") or f"列{ci + 1}"),
                    "type": str(col.get("type") or "text"),
                }
                for ci, col in enumerate(cols)
            ],
        }
    ]
    payload["active_sheet"] = "s1"
    payload["styles"] = styles
    return wb_store.save_workbook(workbook.path, payload, base_revision=workbook.revision)
