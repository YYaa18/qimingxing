from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Tuple

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from brain.sheet.indexer import SheetIndexer
from brain.sheet.store import (
    SheetNotFoundError,
    SheetPathError,
    SheetStore,
    SheetStoreError,
)
from brain.sheet.task_executor import SheetTaskExecutor, sanitize_public_error
from brain.sheet.task_schedule_sync import sync_sheet_schedules
from brain.sheet.task_template import build_autonomous_task_table_payload


def _redact_fn(deps: Any):
    cfg = getattr(deps, "config", None)
    fn = getattr(cfg, "redact_secrets", None)
    return fn if callable(fn) else None


def _require_row_target(body: Dict[str, Any]) -> Tuple[str, str]:
    sheet_path = str(body.get("path") or body.get("sheet_path") or "").strip()
    row_id = str(body.get("row_id") or "").strip()
    if not sheet_path or not row_id:
        raise HTTPException(status_code=400, detail="path and row_id are required.")
    return sheet_path, row_id


def _resolve_shared_executor(deps: Any) -> SheetTaskExecutor:
    existing = getattr(deps, "sheet_task_executor", None)
    if existing is not None:
        return existing
    runner = getattr(deps, "task_runner", None)
    runner_exec = getattr(runner, "sheet_task_executor", None) if runner is not None else None
    if runner_exec is not None:
        return runner_exec
    raise HTTPException(status_code=503, detail="自主任务执行引擎尚未就绪。")


async def handle_task_sheet_create_template(
    store: SheetStore,
    deps: Any,
    body: Dict[str, Any],
) -> JSONResponse:
    title = str(body.get("title") or "AI 自主任务总控表").strip()
    include_samples = body.get("include_samples", True)
    try:
        empty = store.create_empty_table(title)
        payload = build_autonomous_task_table_payload(
            title=title,
            include_samples=bool(include_samples),
        )
        table = store.save_table(empty.path, payload, base_revision=empty.revision)
    except (SheetPathError, SheetStoreError) as exc:
        raise HTTPException(
            status_code=400,
            detail=sanitize_public_error(exc, fallback="创建自主任务表失败。", redact=_redact_fn(deps)),
        ) from exc

    await SheetIndexer.index_table(deps.backend, table)
    sync_stats = await sync_sheet_schedules(deps.backend, table, table.path)
    return JSONResponse(
        {
            "kind": "record",
            "preset": "autonomous_tasks",
            "sheet_path": table.path,
            "title": table.title,
            "revision": table.revision,
            "row_count": table.row_count,
            "column_count": len(table.columns),
            "schedule_sync": sync_stats,
        },
        status_code=201,
    )


async def handle_task_sheet_run(
    _wiki_root: Path,
    deps: Any,
    body: Dict[str, Any],
) -> JSONResponse:
    sheet_path, row_id = _require_row_target(body)
    executor = _resolve_shared_executor(deps)
    result = await executor.trigger_row(sheet_path, row_id, trigger="manual")
    status_code = 200 if result.get("ok") else (409 if result.get("already_running") else 400)
    return JSONResponse(result, status_code=status_code)


async def handle_task_sheet_cancel(
    _wiki_root: Path,
    deps: Any,
    body: Dict[str, Any],
) -> JSONResponse:
    sheet_path, row_id = _require_row_target(body)
    executor = _resolve_shared_executor(deps)
    result = await executor.cancel_row(sheet_path, row_id)
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)


async def handle_task_sheet_history(
    _wiki_root: Path,
    deps: Any,
    *,
    sheet_path: str,
    row_id: str,
) -> JSONResponse:
    if not sheet_path or not row_id:
        raise HTTPException(status_code=400, detail="path and row_id are required.")
    executor = _resolve_shared_executor(deps)
    try:
        result = await executor.get_row_history(sheet_path, row_id)
    except SheetNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=sanitize_public_error(exc, fallback="目标智能表不存在。", redact=_redact_fn(deps)),
        ) from exc
    except SheetStoreError as exc:
        raise HTTPException(
            status_code=400,
            detail=sanitize_public_error(exc, fallback="读取执行记录失败。", redact=_redact_fn(deps)),
        ) from exc
    return JSONResponse(result, status_code=200 if result.get("ok") else 404)
