from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

_LOOKUP_TYPES = {"lookup"}
_ROLLUP_TYPES = {"rollup"}
MAX_RELATION_TARGETS = 1000


def _relation_target_path(column: Mapping[str, Any]) -> str:
    config = column.get("relation")
    if isinstance(config, dict):
        for key in ("table_path", "target_path", "path", "table"):
            value = config.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    for key in ("table_path", "relation_table"):
        value = column.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _relation_display_column(column: Mapping[str, Any]) -> str:
    config = column.get("relation")
    if isinstance(config, dict):
        for key in ("display_column", "display", "label_column"):
            value = config.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _row_ids(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, dict):
        for key in ("row_id", "id"):
            item = value.get(key)
            if item is not None and str(item).strip():
                return [str(item).strip()]
        return []
    if isinstance(value, (list, tuple)):
        result: List[str] = []
        for item in value:
            result.extend(_row_ids(item))
        return result
    text = str(value).strip()
    return [text] if text else []


def _cell_text(value: Any, limit: int = 300) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        import json

        try:
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))[:limit]
        except (TypeError, ValueError):
            return str(value)[:limit]
    return str(value).strip()[:limit]


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("¥", "").replace("￥", "").replace(",", "").replace("，", "")
    if text.endswith("%"):
        text = text[:-1]
        try:
            return float(text) / 100
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _column_id(columns: Sequence[Mapping[str, Any]], requested: str) -> str:
    key = str(requested or "").strip()
    for column in columns:
        if not isinstance(column, dict):
            continue
        if str(column.get("column_id") or "") == key:
            return key
        if str(column.get("name") or "") == key:
            return str(column.get("column_id") or "")
    return key


def _display_column_id(table: Any, requested: str) -> str:
    columns = [item for item in (getattr(table, "columns", None) or []) if isinstance(item, dict)]
    resolved = _column_id(columns, requested)
    if resolved and any(str(item.get("column_id") or "") == resolved for item in columns):
        return resolved
    for item in columns:
        if str(item.get("type") or "") in {"text", "long_text", "select", "number", "currency"}:
            column_id = str(item.get("column_id") or "")
            if column_id:
                return column_id
    return ""


def evaluate_relations(
    store: Any,
    table_path: str,
    columns: Sequence[Dict[str, Any]],
    rows: Sequence[Dict[str, Any]],
    *,
    relation_stack: Iterable[str] = (),
) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, str]]]]:
    """Resolve relation targets and compute lookup/rollup columns without mutating inputs."""
    relation_columns = [
        column
        for column in columns
        if isinstance(column, dict) and str(column.get("type") or "") == "relation"
    ]
    lookup_columns = [
        column
        for column in columns
        if isinstance(column, dict) and str(column.get("type") or "") in _LOOKUP_TYPES
    ]
    rollup_columns = [
        column
        for column in columns
        if isinstance(column, dict) and str(column.get("type") or "") in _ROLLUP_TYPES
    ]
    if not relation_columns and not lookup_columns and not rollup_columns:
        return [dict(row) for row in rows], {}

    stack = {str(item) for item in relation_stack}
    stack.add(str(table_path))
    targets: Dict[str, List[Dict[str, str]]] = {}
    target_tables: Dict[str, Tuple[Any, str]] = {}
    loaded_tables: Dict[str, Any] = {}
    referenced: Dict[str, set[str]] = {}
    for column in relation_columns:
        column_id = str(column.get("column_id") or "").strip()
        if not column_id:
            continue
        referenced[column_id] = {
            row_id
            for row in rows
            if isinstance(row, dict)
            for row_id in _row_ids(row.get(column_id))
        }
    for column in relation_columns:
        column_id = str(column.get("column_id") or "").strip()
        if not column_id:
            continue
        target_path = _relation_target_path(column)
        if not target_path or target_path in stack:
            targets[column_id] = []
            continue
        try:
            target_table = loaded_tables.get(target_path)
            if target_table is None:
                target_table = store.load_related_table(target_path, stack)
                loaded_tables[target_path] = target_table
        except Exception:
            targets[column_id] = []
            continue
        display_id = _display_column_id(target_table, _relation_display_column(column))
        target_tables[column_id] = (target_table, display_id)
        all_targets = [
            {
                "row_id": str(row.get("row_id") or ""),
                "display": _cell_text(row.get(display_id)) or str(row.get("row_id") or ""),
            }
            for row in getattr(target_table, "rows", None) or []
            if isinstance(row, dict)
        ]
        wanted = referenced.get(column_id, set())
        preferred = [item for item in all_targets if item["row_id"] in wanted][
            :MAX_RELATION_TARGETS
        ]
        preferred_ids = {item["row_id"] for item in preferred}
        if len(preferred) < MAX_RELATION_TARGETS:
            preferred.extend(
                item
                for item in all_targets
                if item["row_id"] not in preferred_ids
            )
            preferred = preferred[:MAX_RELATION_TARGETS]
        targets[column_id] = preferred

    computed: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        current = dict(row)
        for column in lookup_columns:
            column_id = str(column.get("column_id") or "").strip()
            config = column.get("lookup") if isinstance(column.get("lookup"), dict) else {}
            relation_id = _column_id(columns, str(config.get("relation_column") or config.get("relation") or ""))
            target_column = str(config.get("target_column") or config.get("column") or "").strip()
            source_ids = _row_ids(current.get(relation_id))
            target_info = target_tables.get(relation_id)
            if not target_info:
                current[column_id] = ""
                continue
            target_table, _ = target_info
            target_key = _column_id(
                [item for item in getattr(target_table, "columns", None) or [] if isinstance(item, dict)],
                target_column,
            )
            by_id = {
                str(item.get("row_id") or ""): item
                for item in getattr(target_table, "rows", None) or []
                if isinstance(item, dict)
            }
            values = [
                _cell_text(by_id[row_id].get(target_key))
                for row_id in source_ids
                if row_id in by_id
            ]
            current[column_id] = "、".join(item for item in values if item) if values else ""
        for column in rollup_columns:
            column_id = str(column.get("column_id") or "").strip()
            config = column.get("rollup") if isinstance(column.get("rollup"), dict) else {}
            relation_id = _column_id(columns, str(config.get("relation_column") or config.get("relation") or ""))
            target_column = str(config.get("target_column") or config.get("column") or "").strip()
            aggregate = str(config.get("aggregate") or "sum").strip().lower()
            source_ids = _row_ids(current.get(relation_id))
            target_info = target_tables.get(relation_id)
            if not target_info:
                current[column_id] = None
                continue
            target_table, _ = target_info
            target_key = _column_id(
                [item for item in getattr(target_table, "columns", None) or [] if isinstance(item, dict)],
                target_column,
            )
            by_id = {
                str(item.get("row_id") or ""): item
                for item in getattr(target_table, "rows", None) or []
                if isinstance(item, dict)
            }
            numbers = [
                value
                for row_id in source_ids
                if row_id in by_id
                for value in [_number(by_id[row_id].get(target_key))]
                if value is not None
            ]
            if aggregate == "count":
                current[column_id] = len([row_id for row_id in source_ids if row_id in by_id])
            elif not numbers:
                current[column_id] = None
            elif aggregate == "avg":
                current[column_id] = sum(numbers) / len(numbers)
            elif aggregate == "min":
                current[column_id] = min(numbers)
            elif aggregate == "max":
                current[column_id] = max(numbers)
            else:
                current[column_id] = sum(numbers)
        computed.append(current)
    return computed, targets
