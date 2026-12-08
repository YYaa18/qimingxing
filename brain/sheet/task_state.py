from __future__ import annotations

from typing import Any, Dict, Optional

from brain.sheet.base_store import SheetStoreError
from brain.sheet.task_template import (
    TASK_STATUS_OPTIONS,
    is_autonomous_task_table,
    resolve_task_columns,
)

RUNNING_TASK_STATUSES = frozenset({"排队中", "执行中"})
RUNNABLE_TASK_STATUSES = frozenset({"待办", "失败", "待审阅"})
TERMINAL_TASK_STATUSES = frozenset({"已完成"})

USER_TASK_STATUS_TRANSITIONS: Dict[str, frozenset[str]] = {
    "待办": frozenset(),
    "排队中": frozenset(),
    "执行中": frozenset(),
    "待审阅": frozenset({"已完成", "待办"}),
    "已完成": frozenset(),
    "失败": frozenset({"待办"}),
}


def can_user_transition_task_status(current: str, target: str) -> bool:
    return target in USER_TASK_STATUS_TRANSITIONS.get(current, frozenset())


def task_status_transition_error(current: str, target: str) -> str:
    if current in RUNNING_TASK_STATUSES:
        return "任务正在执行，请先停止再调整状态。"
    if target in RUNNING_TASK_STATUSES:
        return "请使用运行按钮或拖入「排队中 / 执行中」泳道启动任务。"
    if current == "已完成":
        return "已完成任务为终态，不能回退；请新建任务行重新运行。"
    return f"自主任务状态不能从「{current or '待办'}」改为「{target or '未填写'}」。"


def _columns(raw: Dict[str, Any]) -> list[Dict[str, Any]]:
    schema = raw.get("schema")
    if not isinstance(schema, dict):
        return []
    columns = schema.get("columns")
    return [item for item in columns if isinstance(item, dict)] if isinstance(columns, list) else []


def _rows(raw: Dict[str, Any]) -> list[Dict[str, Any]]:
    rows = raw.get("rows")
    return [item for item in rows if isinstance(item, dict)] if isinstance(rows, list) else []


def _status_value(row: Dict[str, Any], column_id: str) -> str:
    return str(row.get(column_id) or "待办").strip() or "待办"


def _active_task_id(row: Dict[str, Any]) -> str:
    meta = row.get("_task_meta")
    if not isinstance(meta, dict):
        return ""
    return str(meta.get("active_bg_task_id") or "").strip()


def validate_task_status_transition(current_raw: Dict[str, Any], next_raw: Dict[str, Any]) -> None:
    """Reject user writes that bypass the autonomous task lifecycle."""
    current_is_task = is_autonomous_task_table(current_raw)
    next_is_task = is_autonomous_task_table(next_raw)
    if not current_is_task and not next_is_task:
        return
    if current_is_task and not next_is_task:
        raise SheetStoreError("自主任务表不能通过普通编辑移除任务预设或状态列。")

    next_columns = _columns(next_raw)
    next_col_map = resolve_task_columns(next_columns)
    next_status_col = next_col_map.get("status", "")
    if not next_status_col:
        raise SheetStoreError("自主任务表必须保留状态列。")

    next_rows = _rows(next_raw)
    if not current_is_task:
        for row in next_rows:
            if _status_value(row, next_status_col) != "待办":
                raise SheetStoreError("新建自主任务必须先进入「待办」状态。")
        return

    current_col_map = resolve_task_columns(_columns(current_raw))
    current_status_col = current_col_map.get("status", "")
    if not current_status_col:
        raise SheetStoreError("自主任务表必须保留状态列。")
    current_rows = {str(row.get("row_id") or ""): row for row in _rows(current_raw)}

    for row in next_rows:
        row_id = str(row.get("row_id") or "")
        current = current_rows.get(row_id)
        target = _status_value(row, next_status_col)
        if target not in TASK_STATUS_OPTIONS:
            raise SheetStoreError(f"未知的自主任务状态：「{target}」。")
        if current is None:
            if target != "待办":
                raise SheetStoreError("新建自主任务必须先进入「待办」状态。")
            continue

        source = _status_value(current, current_status_col)
        if source not in TASK_STATUS_OPTIONS:
            raise SheetStoreError(f"未知的自主任务状态：「{source}」。")
        current_active = _active_task_id(current)
        if current_active and _active_task_id(row) != current_active:
            raise SheetStoreError("运行中任务的所有权只能由系统修改。")
        if source == target:
            continue
        if not can_user_transition_task_status(source, target):
            raise SheetStoreError(task_status_transition_error(source, target))
