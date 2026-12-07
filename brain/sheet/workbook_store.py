from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from brain.sheet.base_store import (
    BaseSheetStore,
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStoreError,
)

WORKBOOK_SCHEMA_VERSION = 1
DEFAULT_ROW_COUNT = 50
DEFAULT_COL_COUNT = 16
MAX_WORKBOOK_ROWS = 5000
MAX_WORKBOOK_COLS = 100
MAX_SHEETS_PER_WORKBOOK = 40

_A1_CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9]\d{0,5})$")
_CELL_KEY_RE = re.compile(r"^(\d+):(\d+)$")


def col_index_to_letters(col: int) -> str:
    """Convert 0-based column index to Excel letters (0 -> A, 25 -> Z, 26 -> AA)."""
    if col < 0:
        raise SheetStoreError(f"列索引不能为负数: {col}")
    n = col + 1
    chars: List[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def letters_to_col_index(letters: str) -> int:
    """Convert Excel column letters to 0-based index (A -> 0, AA -> 26)."""
    clean = str(letters or "").strip().upper()
    if not clean or not clean.isalpha() or len(clean) > 3:
        raise SheetStoreError(f"非法列标: {letters}")
    value = 0
    for ch in clean:
        value = value * 26 + (ord(ch) - ord("A") + 1)
    return value - 1


def rc_to_a1(row: int, col: int) -> str:
    return f"{col_index_to_letters(col)}{row + 1}"


def a1_to_rc(ref: str) -> Tuple[int, int]:
    match = _A1_CELL_RE.match(str(ref or "").strip())
    if not match:
        raise SheetStoreError(f"非法 A1 坐标: {ref}")
    col = letters_to_col_index(match.group(1))
    row = int(match.group(2)) - 1
    if row < 0 or row >= MAX_WORKBOOK_ROWS or col >= MAX_WORKBOOK_COLS:
        raise SheetStoreError(f"A1 坐标超出范围: {ref}")
    return row, col


def parse_a1_range(range_expr: str) -> Tuple[Optional[str], int, int, int, int]:
    """Parse ``[SheetName!]A1[:D10]`` into ``(sheet_name, r1, c1, r2, c2)``."""
    raw = str(range_expr or "").strip()
    if not raw:
        raise SheetStoreError("区域表达式不能为空")
    sheet_name: Optional[str] = None
    if "!" in raw:
        left, right = raw.split("!", 1)
        left = left.strip()
        if len(left) >= 2 and left[0] == "'" and left[-1] == "'":
            left = left[1:-1].replace("''", "'")
        sheet_name = left or None
        raw = right.strip()
    if ":" in raw:
        start_ref, end_ref = raw.split(":", 1)
        r1, c1 = a1_to_rc(start_ref)
        r2, c2 = a1_to_rc(end_ref)
    else:
        r1, c1 = a1_to_rc(raw)
        r2, c2 = r1, c1
    if r1 > r2:
        r1, r2 = r2, r1
    if c1 > c2:
        c1, c2 = c2, c1
    return sheet_name, r1, c1, r2, c2


def cell_key(row: int, col: int) -> str:
    return f"{row}:{col}"


def parse_cell_key(key: str) -> Optional[Tuple[int, int]]:
    match = _CELL_KEY_RE.match(str(key or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def compute_workbook_revision(payload: Dict[str, Any]) -> str:
    canonical_obj = {
        "schema_version": payload.get("schema_version", WORKBOOK_SCHEMA_VERSION),
        "kind": "workbook",
        "title": payload.get("title", ""),
        "active_sheet": payload.get("active_sheet", ""),
        "sheets": payload.get("sheets", []),
        "styles": payload.get("styles", {}),
        "linked_docs": payload.get("linked_docs", []),
    }
    blob = json.dumps(canonical_obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _normalize_merge(raw: Any) -> Optional[Dict[str, int]]:
    if not isinstance(raw, dict):
        return None
    try:
        r1 = int(raw["r1"])
        c1 = int(raw["c1"])
        r2 = int(raw["r2"])
        c2 = int(raw["c2"])
    except (KeyError, TypeError, ValueError):
        return None
    if r1 > r2:
        r1, r2 = r2, r1
    if c1 > c2:
        c1, c2 = c2, c1
    if r1 < 0 or c1 < 0 or (r1 == r2 and c1 == c2):
        return None
    return {"r1": r1, "c1": c1, "r2": r2, "c2": c2}


def _merges_overlap(a: Dict[str, int], b: Dict[str, int]) -> bool:
    return not (a["r2"] < b["r1"] or b["r2"] < a["r1"] or a["c2"] < b["c1"] or b["c2"] < a["c1"])


def _normalize_cell(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    cell: Dict[str, Any] = {}
    if "v" in raw and raw["v"] is not None and raw["v"] != "":
        cell["v"] = raw["v"]
    if "f" in raw and str(raw["f"] or "").strip():
        formula = str(raw["f"]).strip()
        cell["f"] = formula if formula.startswith("=") else f"={formula}"
    if "fmt" in raw and str(raw["fmt"] or "").strip():
        cell["fmt"] = str(raw["fmt"]).strip()
    if "s" in raw and str(raw["s"] or "").strip():
        cell["s"] = str(raw["s"]).strip()
    if isinstance(raw.get("doc_ref"), dict) and str(raw["doc_ref"].get("path") or "").strip():
        cell["doc_ref"] = {
            "path": str(raw["doc_ref"]["path"]).strip(),
            "title": str(raw["doc_ref"].get("title") or "").strip(),
        }
    return cell or None


def normalize_sheet(raw: Dict[str, Any], index: int) -> Dict[str, Any]:
    sheet_id = str(raw.get("sheet_id") or f"s{index + 1}").strip() or f"s{index + 1}"
    name = str(raw.get("name") or f"Sheet{index + 1}").strip() or f"Sheet{index + 1}"
    raw_cells = raw.get("cells") if isinstance(raw.get("cells"), dict) else {}
    cells: Dict[str, Dict[str, Any]] = {}
    max_r = 0
    max_c = 0
    for key, value in raw_cells.items():
        coord = parse_cell_key(key)
        if coord is None:
            continue
        r, c = coord
        if r >= MAX_WORKBOOK_ROWS or c >= MAX_WORKBOOK_COLS:
            continue
        cleaned = _normalize_cell(value)
        if cleaned is not None:
            cells[cell_key(r, c)] = cleaned
            max_r = max(max_r, r + 1)
            max_c = max(max_c, c + 1)

    merges: List[Dict[str, int]] = []
    for item in raw.get("merges") or []:
        norm = _normalize_merge(item)
        if norm is None:
            continue
        if any(_merges_overlap(norm, existing) for existing in merges):
            continue
        merges.append(norm)
        max_r = max(max_r, norm["r2"] + 1)
        max_c = max(max_c, norm["c2"] + 1)

    row_count = max(
        DEFAULT_ROW_COUNT if max_r == 0 else max_r + 10,
        int(raw.get("row_count") or 0),
    )
    col_count = max(
        DEFAULT_COL_COUNT if max_c == 0 else max_c + 4,
        int(raw.get("col_count") or 0),
    )
    row_count = min(max(1, row_count), MAX_WORKBOOK_ROWS)
    col_count = min(max(1, col_count), MAX_WORKBOOK_COLS)

    frozen_raw = raw.get("frozen") if isinstance(raw.get("frozen"), dict) else {}
    frozen = {
        "rows": max(0, min(int(frozen_raw.get("rows") or 0), 20)),
        "cols": max(0, min(int(frozen_raw.get("cols") or 0), 10)),
    }
    col_widths = {
        str(k): max(40, min(600, int(v)))
        for k, v in (raw.get("col_widths") or {}).items()
        if str(k).isdigit() and isinstance(v, (int, float))
    }
    row_heights = {
        str(k): max(22, min(400, int(v)))
        for k, v in (raw.get("row_heights") or {}).items()
        if str(k).isdigit() and isinstance(v, (int, float))
    }
    return {
        "sheet_id": sheet_id,
        "name": name[:64],
        "row_count": row_count,
        "col_count": col_count,
        "frozen": frozen,
        "col_widths": col_widths,
        "row_heights": row_heights,
        "merges": merges,
        "cells": cells,
    }


def normalize_workbook_payload(raw: Dict[str, Any], fallback_title: str = "未命名电子表格") -> Dict[str, Any]:
    title = str(raw.get("title") or "").strip() or fallback_title
    raw_sheets = raw.get("sheets") if isinstance(raw.get("sheets"), list) else []
    sheets = [
        normalize_sheet(item, idx)
        for idx, item in enumerate(raw_sheets[:MAX_SHEETS_PER_WORKBOOK])
        if isinstance(item, dict)
    ]
    if not sheets:
        sheets = [normalize_sheet({"sheet_id": "s1", "name": "Sheet1"}, 0)]

    sheet_ids = {s["sheet_id"] for s in sheets}
    active_sheet = str(raw.get("active_sheet") or "").strip()
    if active_sheet not in sheet_ids:
        active_sheet = sheets[0]["sheet_id"]

    raw_styles = raw.get("styles") if isinstance(raw.get("styles"), dict) else {}
    styles = {
        str(k): dict(v)
        for k, v in raw_styles.items()
        if str(k).strip() and isinstance(v, dict)
    }
    linked_docs = raw.get("linked_docs") if isinstance(raw.get("linked_docs"), list) else []

    normalized: Dict[str, Any] = {
        "schema_version": WORKBOOK_SCHEMA_VERSION,
        "kind": "workbook",
        "title": title,
        "active_sheet": active_sheet,
        "sheets": sheets,
        "styles": styles,
        "linked_docs": linked_docs,
    }
    normalized["revision"] = compute_workbook_revision(normalized)
    return normalized


@dataclass
class WorkbookDocument:
    path: str
    title: str
    revision: str
    active_sheet: str
    sheets: List[Dict[str, Any]]
    styles: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    linked_docs: List[Dict[str, Any]] = field(default_factory=list)
    updated_at: float = 0.0

    @property
    def sheet_count(self) -> int:
        return len(self.sheets)

    @property
    def total_cells(self) -> int:
        return sum(len(s.get("cells") or {}) for s in self.sheets)

    @property
    def total_merges(self) -> int:
        return sum(len(s.get("merges") or []) for s in self.sheets)

    def get_sheet(self, ref: Optional[str] = None) -> Dict[str, Any]:
        if not self.sheets:
            raise SheetStoreError("工作簿不包含任何工作表")
        target = str(ref or "").strip()
        if not target:
            for sheet in self.sheets:
                if sheet["sheet_id"] == self.active_sheet:
                    return sheet
            return self.sheets[0]
        for sheet in self.sheets:
            if sheet["sheet_id"] == target or sheet["name"] == target:
                return sheet
        raise SheetStoreError(f"找不到工作表: {target}")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "schema_version": WORKBOOK_SCHEMA_VERSION,
            "kind": "workbook",
            "sheet_path": self.path,
            "title": self.title,
            "revision": self.revision,
            "active_sheet": self.active_sheet,
            "sheets": self.sheets,
            "styles": self.styles,
            "linked_docs": self.linked_docs,
            "read_only": False,
        }


class WorkbookStore(BaseSheetStore):
    """Persistence and transactional op engine for `.qsheet.json` freeform workbooks."""

    file_suffix: str = ".qsheet.json"

    def _trash_summary(self, raw: Dict[str, Any]) -> str:
        sheets = raw.get("sheets") if isinstance(raw.get("sheets"), list) else []
        cell_count = sum(
            len(s.get("cells") or {}) for s in sheets if isinstance(s, dict)
        )
        return f"自由表格 · {len(sheets)} 个工作表 · {cell_count} 单元格"

    def list_workbooks(self, *, limit: int = 100) -> List[Dict[str, Any]]:
        self.ensure()
        items: List[Dict[str, Any]] = []
        for path in sorted(self.root.rglob(f"*{self.file_suffix}")):
            rel_parts = path.relative_to(self.root).parts
            if any(part in self.reserved_roots or part.startswith(".") for part in rel_parts):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            try:
                doc = self.read_workbook(self._relative(path))
            except (SheetStoreError, SheetNotFoundError):
                continue
            first_sheet = doc.sheets[0] if doc.sheets else {}
            items.append(
                {
                    "kind": "workbook",
                    "sheet_path": doc.path,
                    "title": doc.title,
                    "revision": doc.revision,
                    "sheet_count": doc.sheet_count,
                    "row_count": int(first_sheet.get("row_count") or 0),
                    "column_count": int(first_sheet.get("col_count") or 0),
                    "cell_count": doc.total_cells,
                    "merge_count": doc.total_merges,
                    "updated_at": doc.updated_at,
                }
            )
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return items[: max(1, min(500, int(limit)))]

    def create_empty_workbook(self, title: str = "") -> WorkbookDocument:
        self.ensure()
        clean_title = str(title or "").strip() or "未命名电子表格"
        slug = self._title_slug(clean_title)
        candidate = f"{slug}{self.file_suffix}"
        suffix = 2
        while (self.root / candidate).exists():
            candidate = f"{slug}-{suffix}{self.file_suffix}"
            suffix += 1
        payload = normalize_workbook_payload(
            {
                "title": clean_title,
                "active_sheet": "s1",
                "sheets": [{"sheet_id": "s1", "name": "Sheet1"}],
            },
            fallback_title=clean_title,
        )
        return self.save_workbook(candidate, payload, base_revision="")

    def read_workbook(self, relative: str) -> WorkbookDocument:
        path = self._path(relative, must_exist=True)
        raw = self._load_raw(path)
        rel = self._relative(path)
        norm = normalize_workbook_payload(raw, fallback_title=self.slug_from_path(rel))
        return WorkbookDocument(
            path=rel,
            title=norm["title"],
            revision=norm["revision"],
            active_sheet=norm["active_sheet"],
            sheets=norm["sheets"],
            styles=norm["styles"],
            linked_docs=norm["linked_docs"],
            updated_at=path.stat().st_mtime,
        )

    def save_workbook(
        self,
        relative: str,
        payload: Dict[str, Any],
        *,
        base_revision: str = "",
    ) -> WorkbookDocument:
        self.ensure()
        path = self._path(relative, must_exist=False)
        rel = self._relative(path)
        if path.exists():
            existing = self.read_workbook(rel)
            if base_revision and base_revision != existing.revision:
                raise SheetRevisionConflict(existing.revision)
            self._snapshot(path, rel, existing.revision)
        elif base_revision:
            raise SheetRevisionConflict("")

        norm = normalize_workbook_payload(payload, fallback_title=self.slug_from_path(rel))
        serialized = json.dumps(norm, ensure_ascii=False, indent=2)
        if len(serialized.encode("utf-8")) > 32 * 1024 * 1024:
            raise SheetStoreError("自由表格超出体积上限")
        self._atomic_write(path, serialized)
        return self.read_workbook(rel)

    def apply_ops(
        self,
        relative: str,
        ops: List[Dict[str, Any]],
        *,
        base_revision: str = "",
    ) -> Tuple[Dict[str, Any], List[str]]:
        """Apply structured workbook mutations in memory and return ``(new_payload, summaries)``."""
        doc = self.read_workbook(relative)
        if base_revision and base_revision != doc.revision:
            raise SheetRevisionConflict(doc.revision)
        state = copy.deepcopy(doc.to_payload())
        summaries: List[str] = []

        for op_item in ops:
            if not isinstance(op_item, dict):
                raise SheetStoreError("每条 op 必须是对象")
            op_name = str(op_item.get("op") or "").strip()
            summaries.append(self._apply_single_op(state, op_name, op_item))

        normalized = normalize_workbook_payload(state, fallback_title=doc.title)
        return normalized, summaries

    def _find_sheet(self, state: Dict[str, Any], sheet_ref: Optional[str]) -> Dict[str, Any]:
        sheets: List[Dict[str, Any]] = state["sheets"]
        target = str(sheet_ref or "").strip()
        if not target:
            active = state.get("active_sheet")
            for sheet in sheets:
                if sheet["sheet_id"] == active:
                    return sheet
            return sheets[0]
        for sheet in sheets:
            if sheet["sheet_id"] == target or sheet["name"] == target:
                return sheet
        raise SheetStoreError(f"找不到工作表: {target}")

    def _apply_single_op(self, state: Dict[str, Any], op: str, item: Dict[str, Any]) -> str:
        if op == "set_cells":
            sheet = self._find_sheet(state, item.get("sheet"))
            raw_cells = item.get("cells")
            if not isinstance(raw_cells, list) or not raw_cells:
                raise SheetStoreError("set_cells 需要非空 cells 数组")
            count = 0
            for entry in raw_cells:
                if not isinstance(entry, dict):
                    continue
                if "ref" in entry:
                    r, c = a1_to_rc(str(entry["ref"]))
                else:
                    r, c = int(entry["r"]), int(entry["c"])
                key = cell_key(r, c)
                existing = dict(sheet["cells"].get(key) or {})
                if entry.get("clear"):
                    sheet["cells"].pop(key, None)
                else:
                    if "v" in entry:
                        if entry["v"] is None or entry["v"] == "":
                            existing.pop("v", None)
                        else:
                            existing["v"] = entry["v"]
                    if "f" in entry:
                        f_str = str(entry["f"] or "").strip()
                        if f_str:
                            existing["f"] = f_str if f_str.startswith("=") else f"={f_str}"
                        else:
                            existing.pop("f", None)
                    if "fmt" in entry:
                        if entry["fmt"]:
                            existing["fmt"] = str(entry["fmt"]).strip()
                        else:
                            existing.pop("fmt", None)
                    if "s" in entry:
                        if entry["s"]:
                            existing["s"] = str(entry["s"]).strip()
                        else:
                            existing.pop("s", None)
                    if "doc_ref" in entry:
                        if isinstance(entry["doc_ref"], dict) and entry["doc_ref"].get("path"):
                            existing["doc_ref"] = entry["doc_ref"]
                        else:
                            existing.pop("doc_ref", None)
                    if existing:
                        sheet["cells"][key] = existing
                    else:
                        sheet["cells"].pop(key, None)
                sheet["row_count"] = max(sheet["row_count"], r + 5)
                sheet["col_count"] = max(sheet["col_count"], c + 2)
                count += 1
            return f"在「{sheet['name']}」更新 {count} 个单元格"

        if op == "merge_cells":
            sheet = self._find_sheet(state, item.get("sheet"))
            if "range" in item:
                _, r1, c1, r2, c2 = parse_a1_range(str(item["range"]))
            else:
                r1, c1, r2, c2 = int(item["r1"]), int(item["c1"]), int(item["r2"]), int(item["c2"])
            new_merge = _normalize_merge({"r1": r1, "c1": c1, "r2": r2, "c2": c2})
            if new_merge is None:
                raise SheetStoreError("合并区域至少需要包含 2 个单元格")
            sheet["merges"] = [m for m in sheet["merges"] if not _merges_overlap(m, new_merge)]
            sheet["merges"].append(new_merge)
            return f"在「{sheet['name']}」合并 {rc_to_a1(new_merge['r1'], new_merge['c1'])}:{rc_to_a1(new_merge['r2'], new_merge['c2'])}"

        if op == "unmerge_cells":
            sheet = self._find_sheet(state, item.get("sheet"))
            if "range" in item:
                _, r1, c1, r2, c2 = parse_a1_range(str(item["range"]))
            else:
                r1, c1, r2, c2 = int(item["r1"]), int(item["c1"]), int(item["r2"]), int(item["c2"])
            box = {"r1": r1, "c1": c1, "r2": r2, "c2": c2}
            before = len(sheet["merges"])
            sheet["merges"] = [m for m in sheet["merges"] if not _merges_overlap(m, box)]
            removed = before - len(sheet["merges"])
            return f"在「{sheet['name']}」取消 {removed} 处单元格合并"

        if op in {"insert_rows", "delete_rows"}:
            sheet = self._find_sheet(state, item.get("sheet"))
            index = max(0, int(item.get("index") or 0))
            count = max(1, min(100, int(item.get("count") or 1)))
            delta = count if op == "insert_rows" else -count
            _shift_sheet_axis(sheet, axis="row", index=index, delta=delta)
            verb = "插入" if delta > 0 else "删除"
            return f"在「{sheet['name']}」第 {index + 1} 行{verb} {count} 行"

        if op in {"insert_cols", "delete_cols"}:
            sheet = self._find_sheet(state, item.get("sheet"))
            index = max(0, int(item.get("index") or 0))
            count = max(1, min(50, int(item.get("count") or 1)))
            delta = count if op == "insert_cols" else -count
            _shift_sheet_axis(sheet, axis="col", index=index, delta=delta)
            verb = "插入" if delta > 0 else "删除"
            return f"在「{sheet['name']}」第 {col_index_to_letters(index)} 列{verb} {count} 列"

        if op == "add_sheet":
            if len(state["sheets"]) >= MAX_SHEETS_PER_WORKBOOK:
                raise SheetStoreError("工作表数量已达上限")
            name = str(item.get("name") or f"Sheet{len(state['sheets']) + 1}").strip()
            existing_ids = {s["sheet_id"] for s in state["sheets"]}
            idx = len(state["sheets"]) + 1
            while f"s{idx}" in existing_ids:
                idx += 1
            new_sheet = normalize_sheet({"sheet_id": f"s{idx}", "name": name}, idx - 1)
            state["sheets"].append(new_sheet)
            state["active_sheet"] = new_sheet["sheet_id"]
            return f"新增工作表「{new_sheet['name']}」"

        if op == "rename_sheet":
            sheet = self._find_sheet(state, item.get("sheet"))
            new_name = str(item.get("name") or "").strip()
            if not new_name:
                raise SheetStoreError("工作表名称不能为空")
            old_name = sheet["name"]
            sheet["name"] = new_name[:64]
            return f"工作表「{old_name}」重命名为「{sheet['name']}」"

        if op == "delete_sheet":
            if len(state["sheets"]) <= 1:
                raise SheetStoreError("工作簿至少需要保留一个工作表")
            sheet = self._find_sheet(state, item.get("sheet"))
            state["sheets"] = [s for s in state["sheets"] if s["sheet_id"] != sheet["sheet_id"]]
            if state["active_sheet"] == sheet["sheet_id"]:
                state["active_sheet"] = state["sheets"][0]["sheet_id"]
            return f"删除工作表「{sheet['name']}」"

        if op == "set_style":
            style_id = str(item.get("style_id") or "").strip()
            style_def = item.get("style")
            if not style_id or not isinstance(style_def, dict):
                raise SheetStoreError("set_style 需要 style_id 与 style 对象")
            state.setdefault("styles", {})[style_id] = dict(style_def)
            return f"更新样式「{style_id}」"

        if op == "set_frozen":
            sheet = self._find_sheet(state, item.get("sheet"))
            sheet["frozen"] = {
                "rows": max(0, min(20, int(item.get("rows") or 0))),
                "cols": max(0, min(10, int(item.get("cols") or 0))),
            }
            return f"更新「{sheet['name']}」冻结窗格"

        raise SheetStoreError(f"不支持的自由表格操作: {op}")


def _shift_sheet_axis(sheet: Dict[str, Any], *, axis: str, index: int, delta: int) -> None:
    """Shift sparse cells and merges when inserting (delta>0) or deleting (delta<0) rows/cols."""
    new_cells: Dict[str, Dict[str, Any]] = {}
    for key, val in sheet.get("cells", {}).items():
        coord = parse_cell_key(key)
        if coord is None:
            continue
        r, c = coord
        pos = r if axis == "row" else c
        if delta < 0 and index <= pos < index - delta:
            continue
        if pos >= index:
            pos += delta
        nr, nc = (pos, c) if axis == "row" else (r, pos)
        if nr >= 0 and nc >= 0:
            new_cells[cell_key(nr, nc)] = val
    sheet["cells"] = new_cells

    new_merges: List[Dict[str, int]] = []
    for merge in sheet.get("merges", []):
        p1, p2 = (merge["r1"], merge["r2"]) if axis == "row" else (merge["c1"], merge["c2"])
        if delta > 0:
            if p1 >= index:
                p1 += delta
                p2 += delta
            elif p2 >= index:
                p2 += delta
        else:
            del_end = index - delta - 1
            if p2 < index:
                pass
            elif p1 > del_end:
                p1 += delta
                p2 += delta
            else:
                if p1 >= index and p2 <= del_end:
                    continue
                if p1 < index and p2 > del_end:
                    p2 += delta
                elif p1 < index <= p2 <= del_end:
                    p2 = index - 1
                else:
                    p1 = index
                    p2 += delta
        updated = (
            {"r1": p1, "c1": merge["c1"], "r2": p2, "c2": merge["c2"]}
            if axis == "row"
            else {"r1": merge["r1"], "c1": p1, "r2": merge["r2"], "c2": p2}
        )
        norm = _normalize_merge(updated)
        if norm is not None:
            new_merges.append(norm)
    sheet["merges"] = new_merges
    if axis == "row":
        sheet["row_count"] = max(1, min(MAX_WORKBOOK_ROWS, int(sheet["row_count"]) + delta))
    else:
        sheet["col_count"] = max(1, min(MAX_WORKBOOK_COLS, int(sheet["col_count"]) + delta))
