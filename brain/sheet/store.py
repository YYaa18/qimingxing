from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from brain.sheet.formula import evaluate_formulas
from brain.sheet.relations import evaluate_relations

QTABLE_SUFFIX = ".qtable.json"
MAX_TABLE_BYTES = 32 * 1024 * 1024
MAX_QUERY_LIMIT = 200
MAX_SCAN_ROWS = 50000
MAX_OPS = 200
MAX_OP_CELLS = 5000
MAX_ANNOTATION_CHARS = 2000
MAX_ANNOTATIONS_PER_ROW = 200
MAX_SNAPSHOTS = 20
_FILTER_OPS = {
    "eq",
    "ne",
    "contains",
    "not_contains",
    "in",
    "not_in",
    "gt",
    "gte",
    "lt",
    "lte",
    "is_empty",
    "is_not_empty",
}


class SheetStoreError(ValueError):
    """Base error for malformed tables and invalid sheet operations."""


class SheetPathError(SheetStoreError):
    """Raised when a sheet path escapes the store root or is malformed."""


class SheetNotFoundError(FileNotFoundError):
    """Raised when a requested .qtable.json file does not exist."""


class SheetRevisionConflict(SheetStoreError):
    """Raised when a write's base revision no longer matches disk."""

    def __init__(self, current_revision: str) -> None:
        self.current_revision = current_revision
        super().__init__(
            f"智能表修订号冲突（当前 {current_revision or '不存在'}）"
        )



@dataclass
class SheetTable:
    path: str
    title: str
    revision: str
    stored_revision: str
    schema_version: int
    columns: List[Dict[str, Any]] = field(default_factory=list)
    views: List[Dict[str, Any]] = field(default_factory=list)
    rows: List[Dict[str, Any]] = field(default_factory=list)
    relation_targets: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    origin: str = ""
    linked_docs: List[Any] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def revision_stale(self) -> bool:
        return bool(self.stored_revision) and self.stored_revision != self.revision

    def metadata(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "title": self.title,
            "revision": self.revision,
            "stored_revision": self.stored_revision,
            "revision_stale": self.revision_stale,
            "schema_version": self.schema_version,
            "columns": self.columns,
            "views": self.views,
            "row_count": self.row_count,
            "relation_targets": self.relation_targets,
            "origin": self.origin,
            "linked_docs": self.linked_docs,
        }


def canonical_sheet_bytes(raw: Dict[str, Any]) -> bytes:
    """Canonical JSON bytes excluding the self-referential `revision` field."""
    payload = {key: value for key, value in raw.items() if key != "revision"}
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return canonical.encode("utf-8")


def compute_sheet_revision(raw: Dict[str, Any]) -> str:
    return hashlib.sha256(canonical_sheet_bytes(raw)).hexdigest()[:12]


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def _as_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _is_empty(value: Any) -> bool:
    return value in (None, "", [], {}) and value is not False and value != 0


def _column_id_map(columns: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for column in columns:
        if not isinstance(column, dict):
            continue
        column_id = str(
            column.get("column_id")
            or column.get("id")
            or column.get("name")
            or column.get("title")
            or ""
        ).strip()
        if not column_id:
            continue
        for label in (
            column_id,
            str(column.get("name") or "").strip(),
            str(column.get("title") or "").strip(),
        ):
            if label:
                mapping[label] = column_id
    return mapping


def _resolve_column_key(table: SheetTable, requested: str) -> str:
    key = str(requested or "").strip()
    if not key:
        raise SheetStoreError("列名不能为空")
    mapping = _column_id_map(table.columns)
    if key in mapping:
        return mapping[key]
    if table.rows and key in table.rows[0]:
        return key
    if not table.columns:
        return key
    raise SheetStoreError(f"未知列: {key}")


def _normalize_filters(
    filters: Optional[Sequence[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    if not filters:
        return []
    if isinstance(filters, dict):  # type: ignore[unreachable]
        filters = [filters]  # type: ignore[list-item]
    normalized: List[Dict[str, Any]] = []
    for item in filters:
        if not isinstance(item, dict):
            raise SheetStoreError("filters 必须是对象数组")
        op = str(item.get("op") or "eq").strip().lower()
        if op not in _FILTER_OPS:
            raise SheetStoreError(f"不支持的筛选操作: {op}")
        normalized.append(
            {
                "column": str(item.get("column") or "").strip(),
                "op": op,
                "value": item.get("value"),
            }
        )
    return normalized


def _matches_filter(value: Any, op: str, expected: Any) -> bool:
    if op == "is_empty":
        return _is_empty(value)
    if op == "is_not_empty":
        return not _is_empty(value)
    if op == "contains":
        return _cell_text(expected).casefold() in _cell_text(value).casefold()
    if op == "not_contains":
        return _cell_text(expected).casefold() not in _cell_text(value).casefold()
    if op in {"in", "not_in"}:
        candidates = expected if isinstance(expected, (list, tuple, set)) else [expected]
        matched = _cell_text(value) in {_cell_text(item) for item in candidates}
        return matched if op == "in" else not matched

    left_number = _as_number(value)
    right_number = _as_number(expected)
    if left_number is not None and right_number is not None:
        left: Any = left_number
        right: Any = right_number
    else:
        left = _cell_text(value)
        right = _cell_text(expected)

    if op == "eq":
        return left == right
    if op == "ne":
        return left != right
    if op == "gt":
        return left > right
    if op == "gte":
        return left >= right
    if op == "lt":
        return left < right
    if op == "lte":
        return left <= right
    raise SheetStoreError(f"不支持的筛选操作: {op}")


def _row_matches_search(row: Dict[str, Any], query: str) -> bool:
    needle = str(query or "").strip().casefold()
    if not needle:
        return True
    return any(needle in _cell_text(value).casefold() for value in row.values())


def _sort_key(value: Any) -> Tuple[int, float, str]:
    if value is None or value == "":
        return (2, 0.0, "")
    number = _as_number(value)
    if number is not None:
        return (0, number, "")
    return (1, 0.0, _cell_text(value).casefold())


class SheetStore:
    """Read-only `.qtable.json` store for Smart Tables.

    The store root is `WikiConfig.root_dir / "sheets"`. It deliberately does not
    use `WikiStore` page roots, so table files never enter Markdown FTS scans.
    """

    def __init__(self, root_dir: Path | str) -> None:
        self.root = Path(root_dir).expanduser().resolve()

    # ---------------------------------------------------------------- paths
    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for name in (".snapshots", "_recipes"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def slug_from_path(relative: str) -> str:
        name = Path(str(relative or "")).name
        if name.endswith(QTABLE_SUFFIX):
            return name[: -len(QTABLE_SUFFIX)]
        return Path(name).stem

    def _path(self, relative: str, *, must_exist: bool = True) -> Path:
        raw = str(relative or "").strip().replace("\\", "/").lstrip("/")
        parts = [part for part in raw.split("/") if part]
        if not parts or any(part in (".", "..") for part in parts):
            raise SheetPathError("非法表格路径")
        if any(any(ord(char) < 32 for char in part) for part in parts):
            raise SheetPathError("表格路径包含控制字符")
        if parts[0] in {".snapshots", "_recipes"} or parts[0].startswith("."):
            raise SheetPathError("表格路径不能指向保留目录")
        if not parts[-1].endswith(QTABLE_SUFFIX):
            raise SheetPathError(f"表格路径必须以 {QTABLE_SUFFIX} 结尾")

        raw_target = self.root / Path(*parts)
        probe = raw_target
        while probe != self.root:
            if probe.is_symlink():
                raise SheetPathError("表格路径包含符号链接")
            probe = probe.parent
        target = raw_target.resolve()
        if target != self.root and self.root not in target.parents:
            raise SheetPathError("表格路径越界")
        if must_exist and not target.is_file():
            raise SheetNotFoundError(f"智能表不存在: {relative}")
        return target

    def _relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    # ---------------------------------------------------------------- read
    def _load_raw(self, path: Path) -> Dict[str, Any]:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise SheetNotFoundError(f"智能表不存在: {path.name}") from exc
        if size > MAX_TABLE_BYTES:
            raise SheetStoreError(
                f"智能表超过大小上限 {MAX_TABLE_BYTES} 字节: {path.name}"
            )
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            raise SheetStoreError(f"读取智能表失败: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise SheetStoreError(f"智能表不是合法 JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise SheetStoreError("智能表根节点必须是 JSON 对象")
        return raw

    def _table_from_raw(
        self,
        relative: str,
        raw: Dict[str, Any],
        *,
        compute_formulas: bool = True,
        relation_stack: frozenset[str] = frozenset(),
    ) -> SheetTable:
        schema = raw.get("schema")
        columns: List[Dict[str, Any]] = []
        if isinstance(schema, dict) and isinstance(schema.get("columns"), list):
            columns = [item for item in schema["columns"] if isinstance(item, dict)]
        elif isinstance(schema, list):
            columns = [item for item in schema if isinstance(item, dict)]

        raw_rows = raw.get("rows")
        rows: List[Dict[str, Any]] = []
        if isinstance(raw_rows, list):
            for index, item in enumerate(raw_rows):
                if not isinstance(item, dict):
                    continue
                row = dict(item)
                row_id = str(row.get("row_id") or row.get("id") or "").strip()
                if not row_id:
                    row_id = f"row_{index + 1}"
                row["row_id"] = row_id
                rows.append(row)

        raw_views = raw.get("views")
        views = (
            [item for item in raw_views if isinstance(item, dict)]
            if isinstance(raw_views, list)
            else []
        )
        try:
            schema_version = int(raw.get("schema_version") or 1)
        except (TypeError, ValueError):
            schema_version = 1

        title = str(raw.get("title") or "").strip() or self.slug_from_path(relative)
        stored_revision = str(raw.get("revision") or "").strip()
        relation_targets: Dict[str, List[Dict[str, str]]] = {}
        computed_rows = rows
        if compute_formulas:
            computed_rows, relation_targets = evaluate_relations(
                self,
                relative,
                columns,
                rows,
                relation_stack=relation_stack,
            )
            computed_rows = evaluate_formulas(columns, computed_rows)
        return SheetTable(
            path=relative,
            title=title,
            revision=compute_sheet_revision(raw),
            stored_revision=stored_revision,
            schema_version=schema_version,
            columns=columns,
            views=views,
            rows=computed_rows,
            relation_targets=relation_targets,
            origin=str(raw.get("origin") or "").strip(),
            linked_docs=raw.get("linked_docs") if isinstance(raw.get("linked_docs"), list) else [],
            raw=raw,
        )

    def load_related_table(
        self,
        relative: str,
        relation_stack: Iterable[str] = (),
    ) -> SheetTable:
        stack = {str(item) for item in relation_stack}
        path = self._path(relative, must_exist=True)
        relative_path = self._relative(path)
        if relative_path in stack:
            raise SheetStoreError(f"检测到循环关联: {relative_path}")
        return self._table_from_raw(
            relative_path,
            self._load_raw(path),
            compute_formulas=True,
            relation_stack=frozenset(stack | {relative_path}),
        )

    def read_table(self, relative: str) -> SheetTable:
        path = self._path(relative, must_exist=True)
        return self._table_from_raw(self._relative(path), self._load_raw(path))

    # --------------------------------------------------------------- write
    def save_table(
        self,
        relative: str,
        raw: Dict[str, Any],
        *,
        base_revision: Optional[str] = None,
    ) -> SheetTable:
        """Atomically save a full table with optimistic locking and a snapshot."""
        self.ensure()
        path = self._path(relative, must_exist=False)
        exists = path.is_file()
        if exists:
            current = self._load_raw(path)
            current_revision = compute_sheet_revision(current)
            if str(base_revision or "").strip() != current_revision:
                raise SheetRevisionConflict(current_revision)
            self._snapshot(path, relative, current_revision)
        elif str(base_revision or "").strip():
            raise SheetRevisionConflict("")

        normalized = self._normalize_raw(raw, relative)
        normalized["revision"] = compute_sheet_revision(normalized)
        text = json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True)
        self._atomic_write(path, text)
        return self._table_from_raw(self._relative(path), normalized)

    def apply_ops(
        self,
        relative: str,
        ops: Sequence[Dict[str, Any]],
        *,
        base_revision: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], List[str]]:
        """Validate and apply mutation ops in memory; never writes to disk."""
        path = self._path(relative, must_exist=True)
        raw = self._load_raw(path)
        current_revision = compute_sheet_revision(raw)
        if str(base_revision or "").strip() != current_revision:
            raise SheetRevisionConflict(current_revision)
        if not isinstance(ops, Sequence) or isinstance(ops, (str, bytes)):
            raise SheetStoreError("ops 必须是数组")
        if not ops:
            raise SheetStoreError("ops 不能为空")
        if len(ops) > MAX_OPS:
            raise SheetStoreError(f"单次最多 {MAX_OPS} 个操作")

        normalized = self._normalize_raw(raw, relative)
        summaries: List[str] = []
        for index, op in enumerate(ops):
            if not isinstance(op, dict):
                raise SheetStoreError(f"第 {index + 1} 个操作不是对象")
            summaries.append(self._apply_op(normalized, op, index))
        normalized["revision"] = compute_sheet_revision(normalized)
        return normalized, summaries

    def _normalize_raw(self, raw: Dict[str, Any], relative: str) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            raise SheetStoreError("智能表根节点必须是 JSON 对象")
        try:
            payload = json.loads(
                json.dumps(raw, ensure_ascii=False, default=str)
            )
        except (TypeError, ValueError) as exc:
            raise SheetStoreError(f"智能表包含不可序列化内容: {exc}") from exc
        payload.pop("revision", None)
        try:
            payload["schema_version"] = int(payload.get("schema_version") or 1)
        except (TypeError, ValueError):
            payload["schema_version"] = 1
        payload["title"] = (
            str(payload.get("title") or "").strip()
            or self.slug_from_path(relative)
        )

        schema = payload.get("schema")
        if isinstance(schema, list):
            columns_raw = schema
            schema_extra: Dict[str, Any] = {}
        elif isinstance(schema, dict):
            columns_raw = schema.get("columns")
            schema_extra = dict(schema)
        else:
            columns_raw = []
            schema_extra = {}
        if not isinstance(columns_raw, list):
            columns_raw = []

        columns: List[Dict[str, Any]] = []
        seen_columns: set[str] = set()
        for index, item in enumerate(columns_raw):
            if not isinstance(item, dict):
                continue
            column = dict(item)
            column_id = str(
                column.get("column_id")
                or column.get("id")
                or f"c{index + 1}"
            ).strip()
            while column_id in seen_columns:
                column_id = f"{column_id}_{index + 1}"
            seen_columns.add(column_id)
            column["column_id"] = column_id
            column["name"] = str(
                column.get("name") or column.get("title") or column_id
            ).strip()
            column["type"] = str(column.get("type") or "text").strip()
            columns.append(column)
        payload["schema"] = {**schema_extra, "columns": columns}

        raw_rows = payload.get("rows")
        rows: List[Dict[str, Any]] = []
        seen_rows: set[str] = set()
        if isinstance(raw_rows, list):
            for index, item in enumerate(raw_rows):
                if not isinstance(item, dict):
                    continue
                row = dict(item)
                row_id = str(row.get("row_id") or row.get("id") or "").strip()
                if not row_id:
                    row_id = f"row_{index + 1}"
                while row_id in seen_rows:
                    row_id = f"{row_id}_{index + 1}"
                seen_rows.add(row_id)
                row["row_id"] = row_id
                rows.append(row)
        derived_ids = {
            str(column.get("column_id") or "").strip()
            for column in columns
            if str(column.get("type") or "").strip() in {"formula", "lookup", "rollup"}
        }
        if derived_ids:
            for row in rows:
                for column_id in derived_ids:
                    row.pop(column_id, None)
        payload["rows"] = rows

        raw_views = payload.get("views")
        views = (
            [dict(item) for item in raw_views if isinstance(item, dict)]
            if isinstance(raw_views, list)
            else []
        )
        payload["views"] = views
        if not isinstance(payload.get("linked_docs"), list):
            payload["linked_docs"] = []
        payload["origin"] = str(payload.get("origin") or "").strip()
        return payload

    def _apply_op(
        self,
        raw: Dict[str, Any],
        op: Dict[str, Any],
        index: int,
    ) -> str:
        op_type = str(op.get("op") or op.get("type") or "").strip().lower()
        columns: List[Dict[str, Any]] = raw["schema"]["columns"]
        rows: List[Dict[str, Any]] = raw["rows"]

        def find_column(column_id: str) -> Optional[Dict[str, Any]]:
            return next(
                (column for column in columns if column.get("column_id") == column_id),
                None,
            )

        if op_type in ("set_title", "rename_table"):
            new_title = str(op.get("title") or "").strip()
            if not new_title:
                raise SheetStoreError("标题不能为空")
            raw["title"] = new_title[:120]
            return f"重命名表格为 {raw['title']}"

        if op_type == "add_column":
            column = op.get("column")
            if not isinstance(column, dict):
                raise SheetStoreError(f"第 {index + 1} 个操作缺少 column")
            column = dict(column)
            column_id = str(column.get("column_id") or column.get("id") or "").strip()
            col_name = str(column.get("name") or "").strip()
            if not column_id:
                if not col_name:
                    raise SheetStoreError("add_column 需要 column_id 或 name")
                existing_ids = {str(c.get("column_id") or "") for c in columns}
                next_idx = len(columns) + 1
                while f"c_{next_idx}" in existing_ids:
                    next_idx += 1
                column_id = f"c_{next_idx}"
            if find_column(column_id):
                raise SheetStoreError(f"列已存在: {column_id}")
            column["column_id"] = column_id
            column["name"] = col_name or column_id
            column["type"] = str(column.get("type") or "text").strip()
            columns.append(column)
            return f"新增列 {column.get('name')}"

        if op_type == "update_column":
            column_id = str(op.get("column_id") or "").strip()
            patch = op.get("patch") or op.get("column")
            target = find_column(column_id)
            if target is None:
                raise SheetStoreError(f"列不存在: {column_id}")
            if not isinstance(patch, dict):
                raise SheetStoreError("update_column 需要 patch")
            for key in (
                "name",
                "type",
                "options",
                "width",
                "ai",
                "formula",
                "relation",
                "lookup",
                "rollup",
                "attachment",
            ):
                if key in patch:
                    target[key] = patch[key]
            return f"更新列 {target.get('name')}"

        if op_type == "delete_column":
            column_id = str(op.get("column_id") or "").strip()
            target = find_column(column_id)
            if target is None:
                raise SheetStoreError(f"列不存在: {column_id}")
            if len(columns) <= 1:
                raise SheetStoreError("表格至少保留一列")
            columns.remove(target)
            for row in rows:
                row.pop(column_id, None)
            return f"删除列 {target.get('name')}"

        if op_type == "update_cells":
            cells = op.get("cells")
            if not isinstance(cells, list):
                row_id = str(op.get("row_id") or "").strip()
                updates = op.get("updates")
                if not row_id or not isinstance(updates, dict):
                    raise SheetStoreError("update_cells 需要 cells 或 row_id+updates")
                cells = [
                    {"row_id": row_id, "column_id": column_id, "value": value}
                    for column_id, value in updates.items()
                ]
            if len(cells) > MAX_OP_CELLS:
                raise SheetStoreError(f"单次最多更新 {MAX_OP_CELLS} 个单元格")
            rows_by_id = {str(row.get("row_id")): row for row in rows}
            count = 0
            for cell in cells:
                if not isinstance(cell, dict):
                    raise SheetStoreError("update_cells 的 cells 必须是对象数组")
                row_id = str(cell.get("row_id") or "").strip()
                column_id = str(cell.get("column_id") or "").strip()
                if row_id not in rows_by_id:
                    raise SheetStoreError(f"行不存在: {row_id}")
                target_column = find_column(column_id)
                if target_column is None:
                    raise SheetStoreError(f"列不存在: {column_id}")
                if str(target_column.get("type") or "").strip() in {
                    "formula",
                    "lookup",
                    "rollup",
                }:
                    label = (
                        "公式列"
                        if str(target_column.get("type") or "").strip() == "formula"
                        else "关联派生列"
                    )
                    raise SheetStoreError(f"{label}由计算生成，不能直接写入: {column_id}")
                rows_by_id[row_id][column_id] = cell.get("value")
                count += 1
            return f"更新 {count} 个单元格"

        if op_type == "insert_rows":
            incoming = op.get("rows")
            if not isinstance(incoming, list) or not incoming:
                raise SheetStoreError("insert_rows 需要 rows")
            if len(incoming) > MAX_OP_CELLS:
                raise SheetStoreError(f"单次最多插入 {MAX_OP_CELLS} 行")
            existing = {str(row.get("row_id")) for row in rows}
            normalized_incoming: List[Dict[str, Any]] = []
            for item in incoming:
                if not isinstance(item, dict):
                    raise SheetStoreError("insert_rows 的行必须是对象")
                row = dict(item)
                row_id = str(row.get("row_id") or "").strip()
                if not row_id:
                    counter = len(rows) + len(normalized_incoming) + 1
                    row_id = f"row_{counter}"
                    while row_id in existing:
                        counter += 1
                        row_id = f"row_{counter}"
                if row_id in existing:
                    raise SheetStoreError(f"行已存在: {row_id}")
                existing.add(row_id)
                row["row_id"] = row_id
                normalized_incoming.append(row)
            before = str(op.get("before_row_id") or "").strip()
            after = str(op.get("after_row_id") or "").strip()
            insert_at = len(rows)
            if before:
                insert_at = next(
                    (i for i, row in enumerate(rows) if str(row.get("row_id")) == before),
                    -1,
                )
                if insert_at < 0:
                    raise SheetStoreError(f"before_row_id 不存在: {before}")
            elif after:
                found = next(
                    (i for i, row in enumerate(rows) if str(row.get("row_id")) == after),
                    -1,
                )
                if found < 0:
                    raise SheetStoreError(f"after_row_id 不存在: {after}")
                insert_at = found + 1
            rows[insert_at:insert_at] = normalized_incoming
            return f"插入 {len(normalized_incoming)} 行"

        if op_type == "delete_rows":
            row_ids = op.get("row_ids")
            if not isinstance(row_ids, list) or not row_ids:
                raise SheetStoreError("delete_rows 需要 row_ids")
            if len(row_ids) > MAX_OP_CELLS:
                raise SheetStoreError(f"单次最多删除 {MAX_OP_CELLS} 行")
            wanted = {str(row_id).strip() for row_id in row_ids if str(row_id).strip()}
            if not wanted:
                raise SheetStoreError("delete_rows 需要非空 row_ids")
            remained = [row for row in rows if str(row.get("row_id")) not in wanted]
            deleted = len(rows) - len(remained)
            rows[:] = remained
            return f"删除 {deleted} 行"

        if op_type == "set_view":
            view = op.get("view")
            if not isinstance(view, dict):
                raise SheetStoreError("set_view 需要 view")
            view_id = str(view.get("view_id") or "").strip()
            if not view_id:
                raise SheetStoreError("set_view 需要 view_id")
            views = raw["views"]
            for index_view, existing_view in enumerate(views):
                if str(existing_view.get("view_id")) == view_id:
                    views[index_view] = dict(view)
                    break
            else:
                views.append(dict(view))
            return f"设置视图 {view_id}"

        if op_type == "delete_view":
            view_id = str(op.get("view_id") or "").strip()
            if not view_id:
                raise SheetStoreError("delete_view 需要 view_id")
            views = raw["views"]
            remained = [
                view for view in views if str(view.get("view_id") or "") != view_id
            ]
            if len(remained) == len(views):
                raise SheetStoreError(f"视图不存在: {view_id}")
            views[:] = remained
            return f"删除视图 {view_id}"

        if op_type == "annotate_cells":
            cells = op.get("cells")
            if not isinstance(cells, list) or not cells:
                raise SheetStoreError("annotate_cells 需要 cells")
            rows_by_id = {str(row.get("row_id")): row for row in rows}
            for cell in cells:
                if not isinstance(cell, dict):
                    raise SheetStoreError("annotate_cells 的 cells 必须是对象数组")
                row_id = str(cell.get("row_id") or "").strip()
                column_id = str(cell.get("column_id") or "").strip()
                note = str(cell.get("note") or "").strip()
                kind = str(cell.get("kind") or "note").strip()[:40] or "note"
                if row_id not in rows_by_id:
                    raise SheetStoreError(f"行不存在: {row_id}")
                if find_column(column_id) is None:
                    raise SheetStoreError(f"列不存在: {column_id}")
                if not note:
                    raise SheetStoreError("批注内容不能为空")
                if len(note) > MAX_ANNOTATION_CHARS:
                    raise SheetStoreError(f"批注不能超过 {MAX_ANNOTATION_CHARS} 字符")
                row = rows_by_id[row_id]
                annotations = row.setdefault("annotations", [])
                if not isinstance(annotations, list):
                    annotations = []
                    row["annotations"] = annotations
                if len(annotations) >= MAX_ANNOTATIONS_PER_ROW:
                    raise SheetStoreError("单行批注数量超过上限")
                annotations.append(
                    {
                        "column_id": column_id,
                        "kind": kind,
                        "note": note,
                    }
                )
            return f"标注 {len(cells)} 个单元格"

        if op_type == "delete_annotation":
            row_id = str(op.get("row_id") or "").strip()
            column_id = str(op.get("column_id") or "").strip()
            if row_id not in {str(row.get("row_id")): row for row in rows}:
                raise SheetStoreError(f"行不存在: {row_id}")
            row = next(
                (item for item in rows if str(item.get("row_id")) == row_id),
                None,
            )
            if row is None:
                raise SheetStoreError(f"行不存在: {row_id}")
            annotations = row.get("annotations")
            if not isinstance(annotations, list) or not annotations:
                raise SheetStoreError("该行没有批注")
            index_value = op.get("index")
            before = len(annotations)
            if index_value is not None and index_value != "":
                try:
                    index = int(index_value)
                except (TypeError, ValueError) as exc:
                    raise SheetStoreError("批注 index 必须是整数") from exc
                if index < 0 or index >= len(annotations):
                    raise SheetStoreError(f"批注不存在: {index}")
                if column_id and str(annotations[index].get("column_id") or "") != column_id:
                    raise SheetStoreError(f"批注不属于列: {column_id}")
                annotations.pop(index)
            else:
                if not column_id:
                    raise SheetStoreError("删除批注需要 column_id 或 index")
                kept = [
                    item
                    for item in annotations
                    if not isinstance(item, dict)
                    or str(item.get("column_id") or "") != column_id
                ]
                annotations[:] = kept
            if len(annotations) == before:
                raise SheetStoreError("批注不存在")
            if not annotations:
                row.pop("annotations", None)
            return f"删除 {before - len(annotations)} 条批注"

        raise SheetStoreError(f"不支持的操作: {op_type or 'unknown'}")

    def _snapshot(self, path: Path, relative: str, revision: str) -> None:
        if not revision:
            return
        snapshot_dir = self.root / ".snapshots" / self.slug_from_path(relative)
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        target = snapshot_dir / f"{revision}.qtable.json"
        try:
            target.write_text(path.read_text(encoding="utf-8-sig"), encoding="utf-8")
            os.chmod(target, 0o600)
        except OSError:
            return
        snapshots = sorted(
            snapshot_dir.glob("*.qtable.json"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for old in snapshots[MAX_SNAPSHOTS:]:
            old.unlink(missing_ok=True)

    def _atomic_write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    # ---------------------------------------------------------- import/export
    def import_csv(
        self,
        text: str,
        *,
        title: str,
        target_path: Optional[str] = None,
    ) -> SheetTable:
        reader = csv.reader(io.StringIO(str(text).lstrip("\ufeff")))
        rows = [row for row in reader if any(str(cell).strip() for cell in row)]
        if not rows:
            raise SheetStoreError("CSV 为空")
        headers = [str(cell) for cell in rows[0]]
        return self._import_matrix(headers, rows[1:], title=title, target_path=target_path)

    def import_xlsx(
        self,
        data: bytes,
        *,
        title: str,
        sheet_name: Optional[str] = None,
        target_path: Optional[str] = None,
    ) -> SheetTable:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise SheetStoreError("缺少 openpyxl，无法导入 XLSX") from exc
        try:
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:
            raise SheetStoreError(f"无法读取 XLSX: {exc}") from exc
        worksheet = workbook[sheet_name] if sheet_name else workbook.active
        if worksheet is None:
            raise SheetStoreError("XLSX 没有可用工作表")
        matrix: List[List[Any]] = []
        for row in worksheet.iter_rows(values_only=True):
            values = [self._normalize_import_cell(value) for value in row]
            if any(value not in ("", None) for value in values):
                matrix.append(values)
        if not matrix:
            raise SheetStoreError("XLSX 工作表为空")
        headers = [
            str(value) if value not in ("", None) else f"列 {index + 1}"
            for index, value in enumerate(matrix[0])
        ]
        return self._import_matrix(headers, matrix[1:], title=title, target_path=target_path)

    def _relation_export_value(
        self,
        table: SheetTable,
        column: Dict[str, Any],
        value: Any,
    ) -> Any:
        if str(column.get("type") or "") == "attachment":
            items = value if isinstance(value, list) else [value]
            names = []
            for item in items:
                if isinstance(item, dict):
                    name = str(item.get("name") or item.get("asset_id") or "").strip()
                    if name:
                        names.append(name)
                elif item is not None and str(item).strip():
                    names.append(str(item).strip())
            return "、".join(names)
        if str(column.get("type") or "") != "relation":
            return value
        column_id = str(column.get("column_id") or "")
        targets = {
            str(item.get("row_id") or ""): str(item.get("display") or item.get("row_id") or "")
            for item in table.relation_targets.get(column_id, [])
            if isinstance(item, dict)
        }
        if isinstance(value, (list, tuple)):
            ids = [str(item) for item in value if str(item).strip()]
        elif isinstance(value, dict):
            ids = [str(value.get("row_id") or value.get("id") or "")]
        else:
            text = str(value or "").strip()
            ids = [item for item in re.split(r"[、,，]", text) if item.strip()] if text else []
        return "、".join(targets.get(row_id, row_id) for row_id in ids if row_id)

    def export_csv(self, relative: str) -> bytes:
        table = self.read_table(relative)
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow([str(column.get("name") or column.get("column_id")) for column in table.columns])
        for row in table.rows:
            writer.writerow(
                [
                    self._csv_cell(
                        self._relation_export_value(
                            table,
                            column,
                            row.get(str(column.get("column_id"))),
                        )
                    )
                    for column in table.columns
                ]
            )
        # UTF-8 BOM keeps CJK Excel imports readable.
        return output.getvalue().encode("utf-8-sig")

    def export_xlsx(self, relative: str) -> bytes:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font
            from openpyxl.utils import get_column_letter
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise SheetStoreError("缺少 openpyxl，无法导出 XLSX") from exc
        table = self.read_table(relative)
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = str(table.title or "Sheet")[:31] or "Sheet"
        headers = [str(column.get("name") or column.get("column_id")) for column in table.columns]
        worksheet.append(headers)
        for cell in worksheet[1]:
            cell.font = Font(bold=True)
        for row in table.rows:
            worksheet.append(
                [
                    self._export_cell(
                        self._relation_export_value(
                            table,
                            column,
                            row.get(str(column.get("column_id"))),
                        )
                    )
                    for column in table.columns
                ]
            )
        worksheet.freeze_panes = "A2"
        for index, header in enumerate(headers, start=1):
            width = min(42, max(10, len(header) + 4))
            worksheet.column_dimensions[get_column_letter(index)].width = width
        output = io.BytesIO()
        workbook.save(output)
        return output.getvalue()

    def _import_matrix(
        self,
        headers: List[str],
        matrix: Sequence[Sequence[Any]],
        *,
        title: str,
        target_path: Optional[str] = None,
    ) -> SheetTable:
        if len(matrix) > MAX_SCAN_ROWS:
            raise SheetStoreError(f"导入行数超过上限 {MAX_SCAN_ROWS}")
        normalized_headers: List[str] = []
        seen_headers: set[str] = set()
        for index, raw_header in enumerate(headers):
            name = str(raw_header or "").strip() or f"列 {index + 1}"
            candidate = name
            suffix = 2
            while candidate in seen_headers:
                candidate = f"{name} ({suffix})"
                suffix += 1
            seen_headers.add(candidate)
            normalized_headers.append(candidate)
        column_count = max(
            [len(normalized_headers)] + [len(row) for row in matrix]
        )
        columns = [
            {
                "column_id": f"c{index + 1}",
                "name": (
                    normalized_headers[index]
                    if index < len(normalized_headers)
                    else f"列 {index + 1}"
                ),
                "type": self._infer_column_type(
                    [row[index] if index < len(row) else "" for row in matrix]
                ),
            }
            for index in range(column_count)
        ]
        rows: List[Dict[str, Any]] = []
        for row_index, row in enumerate(matrix):
            record: Dict[str, Any] = {"row_id": f"r{row_index + 1:06d}"}
            for column_index, column in enumerate(columns):
                raw_value = row[column_index] if column_index < len(row) else ""
                record[str(column["column_id"])] = self._coerce_import_value(
                    raw_value,
                    str(column.get("type") or "text"),
                )
            rows.append(record)
        raw = {
            "schema_version": 1,
            "title": str(title or "").strip() or "导入表格",
            "schema": {"columns": columns},
            "views": [{"view_id": "all", "name": "全部", "type": "table"}],
            "rows": rows,
            "origin": "import",
        }
        relative = target_path or self._unique_table_path(str(title or "导入表格"))
        return self.save_table(relative, raw, base_revision="")

    def _unique_table_path(self, title: str) -> str:
        normalized = unicodedata.normalize("NFKC", str(title or "")).strip()
        normalized = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", normalized)
        normalized = re.sub(r"\s+", "-", normalized).strip(".-")[:60]
        slug = normalized or "imported"
        candidate = f"{slug}.qtable.json"
        suffix = 2
        while (self.root / candidate).exists():
            candidate = f"{slug}-{suffix}.qtable.json"
            suffix += 1
        return candidate

    @staticmethod
    def _normalize_import_cell(value: Any) -> Any:
        if value is None:
            return ""
        if hasattr(value, "isoformat"):
            try:
                return value.isoformat()
            except Exception:
                return str(value)
        if isinstance(value, (bool, int, float, str)):
            return value
        return str(value)

    @staticmethod
    def _infer_column_type(values: Sequence[Any]) -> str:
        cleaned = [value for value in values if value not in ("", None)]
        if not cleaned:
            return "text"
        if all(
            isinstance(value, bool)
            or str(value).strip().lower() in {"true", "false", "yes", "no", "是", "否"}
            for value in cleaned
        ):
            return "checkbox"
        numeric = True
        for value in cleaned:
            if isinstance(value, bool):
                numeric = False
                break
            try:
                float(str(value).replace(",", "").strip())
            except ValueError:
                numeric = False
                break
        if numeric:
            return "number"
        date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ].*)?$")
        if all(date_pattern.match(str(value).strip()) for value in cleaned):
            return "date"
        return "text"

    @staticmethod
    def _coerce_import_value(value: Any, column_type: str) -> Any:
        if column_type != "checkbox":
            return value
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"true", "yes", "1", "是", "✓"}:
            return True
        if text in {"false", "no", "0", "否", ""}:
            return False
        return bool(value)

    @staticmethod
    def _csv_cell(value: Any) -> Any:
        if isinstance(value, bool):
            return "true" if value else "false"
        return SheetStore._export_cell(value)

    @staticmethod
    def _export_cell(value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, (list, tuple)):
            return "、".join(str(item) for item in value)
        if isinstance(value, dict):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    def create_empty_table(self, title: str) -> SheetTable:
        self.ensure()
        clean_title = str(title or "").strip() or "未命名表格"
        slug = self._title_slug(clean_title)
        candidate = f"{slug}.qtable.json"
        suffix = 2
        while (self.root / candidate).exists():
            candidate = f"{slug}-{suffix}.qtable.json"
            suffix += 1
        raw = {
            "schema_version": 1,
            "title": clean_title,
            "schema": {
                "columns": [
                    {"column_id": "name", "name": "名称", "type": "text"},
                ]
            },
            "views": [{"view_id": "all", "name": "全部", "type": "table"}],
            "rows": [],
            "origin": "user",
            "linked_docs": [],
        }
        return self.save_table(candidate, raw, base_revision="")

    def delete_table(self, relative: str) -> str:
        path = self._path(relative, must_exist=True)
        trash = (self.root / ".trash").resolve()
        trash.mkdir(parents=True, exist_ok=True)
        target = trash / f"{self.slug_from_path(relative)}.{int(time.time() * 1000)}.qtable.json"
        os.replace(path, target)
        return target.relative_to(self.root).as_posix()

    def list_trash(self) -> List[Dict[str, Any]]:
        """List soft-deleted Smart Tables currently in ``sheets/.trash``."""
        self.ensure()
        trash_dir = (self.root / ".trash").resolve()
        if not trash_dir.is_dir():
            return []
        items: List[Dict[str, Any]] = []
        for path in trash_dir.glob(f"*{QTABLE_SUFFIX}"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                raw = self._load_raw(path)
                deleted_at = path.stat().st_mtime
            except (SheetStoreError, SheetNotFoundError, OSError):
                continue
            slug = re.sub(r"\.\d{10,16}$", "", self.slug_from_path(path.name)) or self.slug_from_path(path.name)
            title = str(raw.get("title") or "").strip() or slug
            rows = raw.get("rows")
            row_count = len(rows) if isinstance(rows, list) else 0
            schema = raw.get("schema")
            cols = schema.get("columns") if isinstance(schema, dict) else []
            col_count = len(cols) if isinstance(cols, list) else 0
            items.append(
                {
                    "kind": "sheet",
                    "trash_name": path.name,
                    "title": title,
                    "summary": f"{row_count} 行 · {col_count} 列",
                    "deleted_at": deleted_at,
                }
            )
        items.sort(key=lambda item: item["deleted_at"], reverse=True)
        return items

    def restore_from_trash(self, trash_name: str) -> Dict[str, Any]:
        """Restore a soft-deleted Smart Table from ``sheets/.trash``."""
        self.ensure()
        clean_name = Path(str(trash_name or "").strip()).name
        if not clean_name or clean_name != str(trash_name or "").strip() or not clean_name.endswith(QTABLE_SUFFIX):
            raise SheetPathError("非法回收站表格文件名")
        trash_dir = (self.root / ".trash").resolve()
        source = (trash_dir / clean_name).resolve()
        if trash_dir not in source.parents or source.is_symlink() or not source.is_file():
            raise SheetNotFoundError(f"回收站中不存在智能表: {clean_name}")
        raw = self._load_raw(source)
        slug = re.sub(r"\.\d{10,16}$", "", self.slug_from_path(clean_name)) or "restored"
        candidate = f"{slug}{QTABLE_SUFFIX}"
        suffix = 2
        while (self.root / candidate).exists():
            candidate = f"{slug}-restored-{suffix}{QTABLE_SUFFIX}"
            suffix += 1
        dest = self._path(candidate, must_exist=False)
        os.replace(source, dest)
        title = str(raw.get("title") or "").strip() or slug
        return {"restored": True, "kind": "sheet", "path": candidate, "title": title}

    def purge_trash(self, trash_name: Optional[str] = None) -> Dict[str, Any]:
        """Permanently delete one trashed sheet or empty ``sheets/.trash``."""
        self.ensure()
        trash_dir = (self.root / ".trash").resolve()
        if not trash_dir.is_dir():
            return {"purged": 0}
        if trash_name:
            clean_name = Path(str(trash_name).strip()).name
            if not clean_name or clean_name != str(trash_name).strip() or not clean_name.endswith(QTABLE_SUFFIX):
                raise SheetPathError("非法回收站表格文件名")
            target = (trash_dir / clean_name).resolve()
            if trash_dir not in target.parents or target.is_symlink() or not target.is_file():
                raise SheetNotFoundError(f"回收站中不存在智能表: {clean_name}")
            target.unlink(missing_ok=True)
            return {"purged": 1}
        count = 0
        for path in list(trash_dir.glob(f"*{QTABLE_SUFFIX}")):
            if path.is_file() and not path.is_symlink():
                path.unlink(missing_ok=True)
                count += 1
        return {"purged": count}

    @staticmethod
    def _title_slug(title: str) -> str:
        allowed = set("-_")
        output: List[str] = []
        last_dash = False
        for char in str(title or "").strip():
            if char.isalnum() or char in allowed:
                output.append(char)
                last_dash = False
            elif not last_dash:
                output.append("-")
                last_dash = True
        slug = "".join(output).strip("-_")
        return (slug or f"table-{int(time.time())}")[:48]

    def list_tables(self, *, limit: int = 100) -> List[Dict[str, Any]]:
        self.ensure()
        items: List[Dict[str, Any]] = []
        for path in sorted(self.root.glob(f"*{QTABLE_SUFFIX}")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                table = self._table_from_raw(
                    self._relative(path),
                    self._load_raw(path),
                    compute_formulas=False,
                )
            except (SheetStoreError, SheetNotFoundError, OSError):
                continue
            items.append(
                {
                    "path": table.path,
                    "title": table.title,
                    "revision": table.revision,
                    "row_count": table.row_count,
                    "column_count": len(table.columns),
                }
            )
        items.sort(key=lambda item: (item["title"], item["path"]))
        return items[: max(1, min(500, int(limit or 100)))]

    def query_rows(
        self,
        relative: str,
        *,
        filters: Optional[Sequence[Dict[str, Any]]] = None,
        sort: Optional[Sequence[Dict[str, Any]]] = None,
        limit: int = 50,
        offset: int = 0,
        columns: Optional[Sequence[str]] = None,
        search: str = "",
    ) -> Dict[str, Any]:
        table = self.read_table(relative)
        if len(table.rows) > MAX_SCAN_ROWS:
            raise SheetStoreError(
                f"智能表行数 {len(table.rows)} 超过查询扫描上限 {MAX_SCAN_ROWS}"
            )

        normalized_filters = _normalize_filters(filters)
        matched = list(table.rows)
        for item in normalized_filters:
            key = _resolve_column_key(table, item["column"])
            op = item["op"]
            value = item["value"]
            matched = [row for row in matched if _matches_filter(row.get(key), op, value)]
        if search.strip():
            matched = [row for row in matched if _row_matches_search(row, search)]
        matched_count = len(matched)

        if sort:
            sort_specs = [sort] if isinstance(sort, dict) else list(sort)  # type: ignore[list-item]
            for spec in reversed(sort_specs):
                if not isinstance(spec, dict):
                    raise SheetStoreError("sort 必须是对象数组")
                key = _resolve_column_key(table, str(spec.get("column") or ""))
                direction = str(spec.get("direction") or "asc").strip().lower()
                if direction not in {"asc", "desc"}:
                    raise SheetStoreError(f"不支持的排序方向: {direction}")
                matched.sort(
                    key=lambda row, key=key: _sort_key(row.get(key)),
                    reverse=direction == "desc",
                )

        safe_limit = max(1, min(MAX_QUERY_LIMIT, int(limit or 50)))
        safe_offset = max(0, int(offset or 0))
        page = matched[safe_offset : safe_offset + safe_limit]

        projected_columns: List[str] = []
        if columns:
            for raw_column in columns:
                projected_columns.append(_resolve_column_key(table, str(raw_column)))
            page = [
                {
                    "row_id": row.get("row_id", ""),
                    **{key: row.get(key) for key in projected_columns},
                }
                for row in page
            ]

        return {
            "path": table.path,
            "title": table.title,
            "revision": table.revision,
            "stored_revision": table.stored_revision,
            "revision_stale": table.revision_stale,
            "matched": matched_count,
            "returned": len(page),
            "offset": safe_offset,
            "limit": safe_limit,
            "truncated": safe_offset + len(page) < matched_count,
            "columns": projected_columns,
            "rows": page,
        }

    def summary(self, relative: str) -> Dict[str, Any]:
        table = self.read_table(relative)
        column_summaries: List[Dict[str, Any]] = []
        column_map = _column_id_map(table.columns)
        for column in table.columns:
            if not isinstance(column, dict):
                continue
            column_id = str(
                column.get("column_id")
                or column.get("id")
                or column.get("name")
                or column.get("title")
                or ""
            ).strip()
            if not column_id:
                continue
            key = column_map.get(column_id, column_id)
            values = [
                row.get(key)
                for row in table.rows
                if not _is_empty(row.get(key))
            ]
            unique_text = {_cell_text(value) for value in values}
            item: Dict[str, Any] = {
                "column_id": column_id,
                "name": str(column.get("name") or column.get("title") or column_id),
                "type": str(column.get("type") or ""),
                "non_null": len(values),
                "unique": len(unique_text),
            }
            numbers = [
                number
                for number in (_as_number(value) for value in values)
                if number is not None
            ]
            if numbers and len(numbers) == len(values):
                item["numeric"] = {
                    "min": min(numbers),
                    "max": max(numbers),
                    "sum": sum(numbers),
                }
            column_summaries.append(item)

        return {
            "path": table.path,
            "title": table.title,
            "revision": table.revision,
            "stored_revision": table.stored_revision,
            "revision_stale": table.revision_stale,
            "schema_version": table.schema_version,
            "row_count": table.row_count,
            "column_count": len(table.columns),
            "view_count": len(table.views),
            "views": table.views,
            "columns": column_summaries,
        }
