from __future__ import annotations

import io
import json
from typing import Any, Dict, List, Optional, Tuple

from brain.sheet.base_store import SheetStoreError
from brain.sheet.workbook_store import (
    WorkbookDocument,
    cell_key,
    col_index_to_letters,
    normalize_workbook_payload,
    parse_cell_key,
    rc_to_a1,
)


def _load_openpyxl():
    try:
        import openpyxl  # type: ignore
        from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore
        from openpyxl.utils import get_column_letter  # type: ignore
    except ImportError as exc:
        raise SheetStoreError("缺少 openpyxl 依赖，无法读写 .xlsx 文件。") from exc
    return openpyxl, Alignment, Font, PatternFill, get_column_letter


def _rgb_hex(color_obj: Any) -> str:
    if color_obj is None:
        return ""
    if getattr(color_obj, "type", None) == "rgb":
        rgb = str(getattr(color_obj, "rgb", "") or "").strip().upper()
        if len(rgb) == 8 and rgb != "00000000":
            return f"#{rgb[2:]}"
        if len(rgb) == 6:
            return f"#{rgb}"
    return ""


def _extract_cell_style(cell: Any) -> Dict[str, Any]:
    style: Dict[str, Any] = {}
    font = getattr(cell, "font", None)
    if font is not None:
        if font.bold:
            style["bold"] = True
        if font.italic:
            style["italic"] = True
        if font.size and int(font.size) != 11:
            style["fontSize"] = int(font.size)
        fg = _rgb_hex(getattr(font, "color", None))
        if fg and fg not in {"#000000", "#FFFFFF"}:
            style["color"] = fg
    fill = getattr(cell, "fill", None)
    if fill is not None and getattr(fill, "fill_type", None) == "solid":
        bg = _rgb_hex(getattr(fill, "fgColor", None)) or _rgb_hex(getattr(fill, "start_color", None))
        if bg and bg != "#FFFFFF":
            style["bg"] = bg
    alignment = getattr(cell, "alignment", None)
    if alignment is not None:
        if alignment.horizontal in {"left", "center", "right"}:
            style["align"] = alignment.horizontal
        if alignment.vertical in {"top", "center", "bottom"}:
            style["valign"] = "middle" if alignment.vertical == "center" else alignment.vertical
        if alignment.wrap_text:
            style["wrap"] = True
    return style


def detect_xlsx_mode(data: bytes) -> Dict[str, Any]:
    """Inspect an ``.xlsx`` workbook and recommend ``record`` vs ``workbook`` mode."""
    openpyxl, _, _, _, _ = _load_openpyxl()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=False, read_only=False)
    except Exception as exc:
        raise SheetStoreError(f"解析 Excel 失败: {exc}") from exc

    reasons: List[str] = []
    sheet_count = len(wb.sheetnames)
    merge_count = 0
    formula_count = 0
    for ws in wb.worksheets:
        merge_count += len(ws.merged_cells.ranges)
        for row in ws.iter_rows(max_row=min(ws.max_row or 0, 200), max_col=min(ws.max_column or 0, 50)):
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    formula_count += 1
                    if formula_count >= 5:
                        break
            if formula_count >= 5:
                break

    if sheet_count > 1:
        reasons.append(f"包含 {sheet_count} 个工作表")
    if merge_count > 0:
        reasons.append(f"包含 {merge_count} 处合并单元格")
    if formula_count > 0:
        reasons.append("包含单元格坐标公式")

    mode = "workbook" if reasons else "record"
    return {
        "recommended_mode": mode,
        "sheet_count": sheet_count,
        "merge_count": merge_count,
        "formula_count": formula_count,
        "reasons": reasons,
    }


def import_xlsx_to_workbook(data: bytes, *, title: str = "导入电子表格") -> Dict[str, Any]:
    """Losslessly convert ``.xlsx`` bytes into a normalized ``.qsheet.json`` payload."""
    openpyxl, _, _, _, _ = _load_openpyxl()
    try:
        wb_formulas = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
        wb_values = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:
        raise SheetStoreError(f"解析 Excel 失败: {exc}") from exc

    styles_by_sig: Dict[str, str] = {}
    styles_table: Dict[str, Dict[str, Any]] = {}
    sheets: List[Dict[str, Any]] = []

    for idx, ws_f in enumerate(wb_formulas.worksheets):
        ws_v = wb_values[ws_f.title]
        cells: Dict[str, Dict[str, Any]] = {}
        max_r = ws_f.max_row or 0
        max_c = ws_f.max_column or 0

        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                cf = ws_f.cell(r, c)
                cv = ws_v.cell(r, c)
                raw_f = cf.value
                raw_v = cv.value
                style_dict = _extract_cell_style(cf)
                num_fmt = str(cf.number_format or "").strip()
                has_fmt = bool(num_fmt and num_fmt.lower() != "general")

                if raw_f is None and raw_v is None and not style_dict and not has_fmt:
                    continue

                entry: Dict[str, Any] = {}
                if isinstance(raw_f, str) and raw_f.startswith("="):
                    entry["f"] = raw_f
                    if raw_v is not None:
                        entry["v"] = _json_safe_scalar(raw_v)
                elif raw_f is not None:
                    entry["v"] = _json_safe_scalar(raw_f)

                if has_fmt:
                    entry["fmt"] = num_fmt

                if style_dict:
                    sig = json.dumps(style_dict, sort_keys=True, ensure_ascii=False)
                    style_id = styles_by_sig.get(sig)
                    if style_id is None:
                        style_id = f"st_{len(styles_table) + 1}"
                        styles_by_sig[sig] = style_id
                        styles_table[style_id] = style_dict
                    entry["s"] = style_id

                if entry:
                    cells[cell_key(r - 1, c - 1)] = entry

        merges: List[Dict[str, int]] = []
        for rng in ws_f.merged_cells.ranges:
            merges.append(
                {
                    "r1": rng.min_row - 1,
                    "c1": rng.min_col - 1,
                    "r2": rng.max_row - 1,
                    "c2": rng.max_col - 1,
                }
            )

        col_widths: Dict[str, int] = {}
        for col_letter, dim in ws_f.column_dimensions.items():
            if dim.width:
                try:
                    c_idx = openpyxl.utils.column_index_from_string(col_letter) - 1
                    col_widths[str(c_idx)] = max(48, min(500, int(round(dim.width * 8.2))))
                except Exception:
                    continue

        row_heights: Dict[str, int] = {}
        for r_idx, dim in ws_f.row_dimensions.items():
            if dim.height:
                row_heights[str(int(r_idx) - 1)] = max(24, min(320, int(round(dim.height * 1.35))))

        frozen_rows, frozen_cols = _parse_freeze_panes(ws_f.freeze_panes)
        sheets.append(
            {
                "sheet_id": f"s{idx + 1}",
                "name": ws_f.title,
                "row_count": max(50, max_r + 12),
                "col_count": max(16, max_c + 4),
                "frozen": {"rows": frozen_rows, "cols": frozen_cols},
                "col_widths": col_widths,
                "row_heights": row_heights,
                "merges": merges,
                "cells": cells,
            }
        )

    return normalize_workbook_payload(
        {
            "title": title,
            "active_sheet": sheets[0]["sheet_id"] if sheets else "s1",
            "sheets": sheets,
            "styles": styles_table,
        },
        fallback_title=title,
    )


def export_workbook_to_xlsx(doc: WorkbookDocument) -> bytes:
    """Losslessly export a ``WorkbookDocument`` back to ``.xlsx`` bytes."""
    openpyxl, Alignment, Font, PatternFill, get_column_letter = _load_openpyxl()
    wb = openpyxl.Workbook()
    default_ws = wb.active

    for idx, sheet in enumerate(doc.sheets):
        ws = default_ws if idx == 0 else wb.create_sheet(title=sheet["name"][:31])
        ws.title = sheet["name"][:31]

        for key, cell in (sheet.get("cells") or {}).items():
            coord = parse_cell_key(key)
            if coord is None:
                continue
            r, c = coord
            target = ws.cell(row=r + 1, column=c + 1)
            if cell.get("f"):
                target.value = cell["f"]
            elif "v" in cell:
                target.value = cell["v"]
            if cell.get("fmt"):
                target.number_format = str(cell["fmt"])
            style_id = cell.get("s")
            if style_id and style_id in doc.styles:
                _apply_openpyxl_style(target, doc.styles[style_id], Alignment, Font, PatternFill)

        for m in sheet.get("merges") or []:
            start = rc_to_a1(int(m["r1"]), int(m["c1"]))
            end = rc_to_a1(int(m["r2"]), int(m["c2"]))
            ws.merge_cells(f"{start}:{end}")

        for c_str, width_px in (sheet.get("col_widths") or {}).items():
            if str(c_str).isdigit():
                letter = get_column_letter(int(c_str) + 1)
                ws.column_dimensions[letter].width = round(float(width_px) / 8.2, 1)

        for r_str, height_px in (sheet.get("row_heights") or {}).items():
            if str(r_str).isdigit():
                ws.row_dimensions[int(r_str) + 1].height = round(float(height_px) / 1.35, 1)

        frozen = sheet.get("frozen") or {}
        f_rows = int(frozen.get("rows") or 0)
        f_cols = int(frozen.get("cols") or 0)
        if f_rows > 0 or f_cols > 0:
            ws.freeze_panes = f"{col_index_to_letters(f_cols)}{f_rows + 1}"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _apply_openpyxl_style(target: Any, style: Dict[str, Any], Alignment: Any, Font: Any, PatternFill: Any) -> None:
    font_kwargs: Dict[str, Any] = {}
    if style.get("bold"):
        font_kwargs["bold"] = True
    if style.get("italic"):
        font_kwargs["italic"] = True
    if style.get("fontSize"):
        font_kwargs["size"] = int(style["fontSize"])
    color = str(style.get("color") or "").lstrip("#")
    if len(color) == 6:
        font_kwargs["color"] = f"FF{color.upper()}"
    if font_kwargs:
        target.font = Font(**font_kwargs)

    bg = str(style.get("bg") or "").lstrip("#")
    if len(bg) == 6:
        target.fill = PatternFill(fill_type="solid", start_color=f"FF{bg.upper()}", end_color=f"FF{bg.upper()}")

    align_kwargs: Dict[str, Any] = {}
    if style.get("align") in {"left", "center", "right"}:
        align_kwargs["horizontal"] = style["align"]
    if style.get("valign") in {"top", "middle", "bottom"}:
        align_kwargs["vertical"] = "center" if style["valign"] == "middle" else style["valign"]
    if style.get("wrap"):
        align_kwargs["wrap_text"] = True
    if align_kwargs:
        target.alignment = Alignment(**align_kwargs)


def _parse_freeze_panes(freeze_panes: Any) -> Tuple[int, int]:
    if not freeze_panes or not isinstance(freeze_panes, str):
        return 0, 0
    try:
        from brain.sheet.workbook_store import a1_to_rc

        r, c = a1_to_rc(freeze_panes)
        return r, c
    except Exception:
        return 0, 0


def _json_safe_scalar(val: Any) -> Any:
    if isinstance(val, (str, int, float, bool)) or val is None:
        return val
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)
