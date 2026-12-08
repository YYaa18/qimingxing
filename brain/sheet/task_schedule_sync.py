from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from brain.memory.models import ScheduleKind, ScheduledTaskRecord
from brain.scheduler import compute_next_run_at
from brain.sheet.task_template import is_autonomous_task_table, resolve_task_columns

logger = logging.getLogger("qimingxing.sheet.task_schedule_sync")

_SYNC_LOCKS: Dict[str, asyncio.Lock] = {}

_CN_INTERVAL_RE = re.compile(
    r"^每\s*(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|时|天)$"
)
_CN_DAILY_RE = re.compile(r"^(?:每天|每日)\s*(\d{1,2}:\d{2}(?::\d{2})?)$")
_CN_WORKDAY_RE = re.compile(r"^(?:工作日|每个工作日)\s*(\d{1,2}:\d{2}(?::\d{2})?)$")
_CN_WEEKEND_RE = re.compile(r"^(?:周末|每周末)\s*(\d{1,2}:\d{2}(?::\d{2})?)$")
_CN_WEEKLY_RE = re.compile(
    r"^(?:每)?(?:周|星期)([一二三四五六日天,，、\s]+?)\s+(\d{1,2}:\d{2}(?::\d{2})?)$"
)
_CN_ONCE_RE = re.compile(r"^(?:一次性|单次)\s+(.+)$")
_EN_INTERVAL_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr|d|day)$", re.IGNORECASE)
_EN_DAILY_RE = re.compile(r"^(\d{1,2}:\d{2}(?::\d{2})?)$")
_EN_WEEKLY_RE = re.compile(
    r"^(weekdays|workdays|weekends|(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:[,，、](?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun))*)\s+(\d{1,2}:\d{2}(?::\d{2})?)$",
    re.IGNORECASE,
)

_CN_DAY_TO_EN = {
    "一": "mon",
    "二": "tue",
    "三": "wed",
    "四": "thu",
    "五": "fri",
    "六": "sat",
    "日": "sun",
    "天": "sun",
}


def _sheet_sync_lock(sheet_path: str) -> asyncio.Lock:
    lock = _SYNC_LOCKS.get(sheet_path)
    if lock is None:
        lock = asyncio.Lock()
        _SYNC_LOCKS[sheet_path] = lock
    return lock


async def _list_all_scheduled_tasks(backend: Any, *, status: Optional[str] = None) -> List[ScheduledTaskRecord]:
    """Fetch all matches without silently truncating sheet schedules at the default cap."""
    limit = 500
    while True:
        batch = await backend.list_scheduled_tasks(status=status, limit=limit)
        if len(batch) < limit or limit >= 64_000:
            return batch
        limit *= 2


def deterministic_sheet_schedule_id(sheet_path: str, row_id: str) -> str:
    digest = hashlib.sha1(f"{sheet_path}::{row_id}".encode("utf-8")).hexdigest()[:12]
    return f"sched_sheet_{digest}"


def parse_human_schedule(raw_expr: str) -> Optional[Tuple[ScheduleKind, str]]:
    """Parse Chinese natural expressions or canonical schedule strings into (kind, expr)."""
    expr = (raw_expr or "").strip()
    if not expr:
        return None

    m = _CN_INTERVAL_RE.match(expr)
    if m:
        val, unit = m.group(1), m.group(2)
        u_map = {"秒": "s", "分钟": "m", "分": "m", "小时": "h", "时": "h", "天": "d"}
        return ("interval", f"{val}{u_map[unit]}")

    m = _CN_DAILY_RE.match(expr)
    if m:
        return ("daily", m.group(1))

    m = _CN_WORKDAY_RE.match(expr)
    if m:
        return ("weekly", f"weekdays {m.group(1)}")

    m = _CN_WEEKEND_RE.match(expr)
    if m:
        return ("weekly", f"weekends {m.group(1)}")

    m = _CN_WEEKLY_RE.match(expr)
    if m:
        days_raw, hm = m.group(1), m.group(2)
        en_days: List[str] = []
        for ch in days_raw:
            if ch in _CN_DAY_TO_EN and _CN_DAY_TO_EN[ch] not in en_days:
                en_days.append(_CN_DAY_TO_EN[ch])
        if en_days:
            return ("weekly", f"{','.join(en_days)} {hm}")

    m = _CN_ONCE_RE.match(expr)
    if m:
        body = m.group(1).strip().replace(" ", "T", 1)
        return ("once", body)

    m = _EN_INTERVAL_RE.match(expr)
    if m:
        unit = m.group(2).lower()[0]
        return ("interval", f"{m.group(1)}{unit}")

    m = _EN_DAILY_RE.match(expr)
    if m:
        return ("daily", m.group(1))

    m = _EN_WEEKLY_RE.match(expr)
    if m:
        return ("weekly", f"{m.group(1).lower()} {m.group(2)}")

    if expr.startswith("+") or re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", expr):
        return ("once", expr.replace(" ", "T", 1))

    return None


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"true", "1", "yes", "y", "是", "✓", "已勾选"}


async def sync_sheet_schedules(
    backend: Any,
    table_or_raw: Any,
    sheet_path: str,
    *,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Serialize & idempotently sync schedule rows without clobbering scheduler-advanced next_run_at."""
    if backend is None or not hasattr(backend, "list_scheduled_tasks"):
        return {"active": 0, "cancelled": 0, "invalid": []}

    async with _sheet_sync_lock(sheet_path):
        current = now if now is not None else time.time()
        all_existing = await _list_all_scheduled_tasks(backend, status=None)
        existing_for_sheet: Dict[str, ScheduledTaskRecord] = {}
        for rec in all_existing:
            if rec.task_type != "sheet_row_agent":
                continue
            try:
                payload = json.loads(rec.payload_json or "{}")
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict) and payload.get("sheet_path") == sheet_path:
                existing_for_sheet[rec.task_id] = rec

        if not is_autonomous_task_table(table_or_raw):
            cancelled = 0
            for rec in existing_for_sheet.values():
                if rec.status == "active":
                    await backend.update_scheduled_task(rec.task_id, status="cancelled")
                    cancelled += 1
            return {"active": 0, "cancelled": cancelled, "invalid": []}

        columns = getattr(table_or_raw, "columns", None)
        rows = getattr(table_or_raw, "rows", None)
        if columns is None and isinstance(table_or_raw, dict):
            columns = (table_or_raw.get("schema") or {}).get("columns") or []
            rows = table_or_raw.get("rows") or []
        col_map = resolve_task_columns(columns or [])
        expr_col = col_map.get("schedule_expr", "")
        enabled_col = col_map.get("schedule_enabled", "")
        title_col = col_map.get("title", "")
        prompt_col = col_map.get("prompt", "")
        status_col = col_map.get("status", "")

        active_ids: set[str] = set()
        invalid_rows: List[str] = []
        active_count = 0

        for row in rows or []:
            if not isinstance(row, dict):
                continue
            row_id = str(row.get("row_id") or "").strip()
            if not row_id:
                continue
            enabled = _is_truthy(row.get(enabled_col)) if enabled_col else False
            raw_expr = str(row.get(expr_col) or "").strip() if expr_col else ""
            prompt_text = str(row.get(prompt_col) or "").strip() if prompt_col else ""
            if not enabled or not raw_expr or not prompt_text:
                continue
            if status_col and str(row.get(status_col) or "").strip() == "已完成":
                continue

            parsed = parse_human_schedule(raw_expr)
            if parsed is None:
                invalid_rows.append(row_id)
                continue
            schedule_kind, normalized_expr = parsed
            next_ts = compute_next_run_at(schedule_kind, normalized_expr, now=current)
            if next_ts is None or (schedule_kind == "once" and next_ts < current):
                invalid_rows.append(row_id)
                continue

            task_id = deterministic_sheet_schedule_id(sheet_path, row_id)
            active_ids.add(task_id)
            row_title = (
                str(row.get(title_col) or "").strip() if title_col else ""
            ) or f"表格任务 {row_id}"
            payload_json = json.dumps(
                {
                    "sheet_path": sheet_path,
                    "row_id": row_id,
                    "trigger": "schedule",
                    "raw_expr": raw_expr,
                },
                ensure_ascii=False,
            )

            existing = existing_for_sheet.get(task_id)
            if existing is None:
                await backend.add_scheduled_task(
                    ScheduledTaskRecord(
                        task_id=task_id,
                        title=row_title[:120],
                        task_type="sheet_row_agent",
                        schedule_kind=schedule_kind,
                        schedule_expr=normalized_expr,
                        payload_json=payload_json,
                        next_run_at=next_ts,
                        status="active",
                        created_at=current,
                    )
                )
            else:
                rule_changed = (
                    existing.schedule_kind != schedule_kind
                    or existing.schedule_expr != normalized_expr
                )
                if existing.schedule_kind == "once" and existing.status != "active" and not rule_changed:
                    continue
                changed_rule = rule_changed or existing.status != "active"
                # Pass next_run_at=None when rule is unchanged so scheduler-advanced timestamps stay intact.
                await backend.update_scheduled_task(
                    task_id,
                    status="active",
                    next_run_at=next_ts if changed_rule else None,
                    title=row_title[:120],
                    schedule_kind=schedule_kind,
                    schedule_expr=normalized_expr,
                    payload_json=payload_json,
                )
            active_count += 1

        cancelled = 0
        for task_id, rec in existing_for_sheet.items():
            if task_id not in active_ids and rec.status == "active":
                await backend.update_scheduled_task(task_id, status="cancelled")
                cancelled += 1

        return {"active": active_count, "cancelled": cancelled, "invalid": invalid_rows}


async def cancel_sheet_schedules(backend: Any, sheet_path: str) -> int:
    """Cancel all active scheduled tasks belonging to a deleted sheet."""
    if backend is None or not hasattr(backend, "list_scheduled_tasks"):
        return 0
    async with _sheet_sync_lock(sheet_path):
        all_active = await _list_all_scheduled_tasks(backend, status="active")
        cancelled = 0
        for rec in all_active:
            if rec.task_type != "sheet_row_agent":
                continue
            try:
                payload = json.loads(rec.payload_json or "{}")
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict) and payload.get("sheet_path") == sheet_path:
                await backend.update_scheduled_task(rec.task_id, status="cancelled")
                cancelled += 1
        return cancelled
