from __future__ import annotations

import json
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps
from brain.rich_content import collect_media


def _task_payload(t: Any) -> Dict[str, Any]:
    from brain.task_runner import (
        extract_task_verification,
        result_summary_preview,
        task_report_body,
    )

    checkpoint = t.checkpoint if isinstance(t.checkpoint, dict) else {}
    watchdog = getattr(t, "watchdog_state", None)
    if not isinstance(watchdog, dict):
        legacy_watchdog = checkpoint.get("watchdog")
        watchdog = legacy_watchdog if isinstance(legacy_watchdog, dict) else {}
    pending_approval = (
        checkpoint.get("pending_approval")
        if isinstance(checkpoint.get("pending_approval"), dict)
        else None
    )
    recovery_approval = (
        checkpoint.get("recovery_approval")
        if isinstance(checkpoint.get("recovery_approval"), dict)
        else None
    )
    active_approval_id = (
        str(
            (pending_approval or {}).get("approval_id")
            or (recovery_approval or {}).get("approval_id")
            or ""
        ).strip()
        if t.status == "waiting_approval"
        else ""
    )
    ver_status, ver_issues = extract_task_verification(t)
    is_draft = ver_status == "failed" or t.status in ("failed", "cancelled", "stalled", "interrupted")
    report_body = task_report_body(t)
    summary_preview = (
        result_summary_preview(report_body) if report_body else t.result_summary
    )
    return {
        "task_id": t.task_id,
        "origin_turn_id": str(checkpoint.get("origin_turn_id") or ""),
        "title": t.title,
        "status": t.status,
        "verification_status": ver_status,
        "verification_issues": ver_issues,
        "is_draft": is_draft,
        "progress_pct": t.progress_pct,
        "current_step": t.current_step,
        "result_summary": summary_preview,
        "result_body": report_body,
        "artifact_path": t.artifact_path,
        "bundle_path": t.bundle_path,
        "wiki_topic_path": str(checkpoint.get("wiki_topic_path") or ""),
        "wiki_topic_title": str(checkpoint.get("wiki_topic_title") or ""),
        "rework_count": max(0, int(checkpoint.get("rework_count") or 0)),
        "sandbox_used": bool(checkpoint.get("sandbox_used")),
        "harness_policy": str(checkpoint.get("harness_policy") or "control"),
        "harness_visible_tools": [
            str(item) for item in (checkpoint.get("harness_visible_tools") or []) if str(item)
        ],
        "injected_skill_ids": [
            str(item) for item in (checkpoint.get("injected_skill_ids") or []) if str(item)
        ],
        "injected_external_skill_ids": [
            str(item) for item in (checkpoint.get("injected_external_skill_ids") or []) if str(item)
        ],
        "injected_client_skill_ids": [
            str(item) for item in (checkpoint.get("injected_client_skill_ids") or []) if str(item)
        ],
        "block_reason": str(
            watchdog.get("block_reason")
            or (
                t.current_step
                if t.status in ("waiting_approval", "waiting_input")
                else ""
            )
            or (t.error_message if t.status in ("failed", "stalled") else "")
            or ""
        ),
        "watchdog_reason": str(watchdog.get("last_reason") or ""),
        "result_files": list(t.result_files),
        "result_media": (
            collect_media(t.result_files)
            if t.status
            in (
                "completed",
                "failed",
                "cancelled",
                "interrupted",
                "stalled",
            )
            else []
        ),
        "trigger_provenance": checkpoint.get("trigger_provenance"),
        "approval_id": active_approval_id,
        "pending_approval": pending_approval,
        "recovery_approval": recovery_approval,
        "error_message": t.error_message,
        "created_at": t.created_at,
        "started_at": t.started_at,
        "finished_at": t.finished_at,
    }


def _scheduled_payload(t: Any) -> Dict[str, Any]:
    try:
        payload = json.loads(t.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    return {
        "task_id": t.task_id,
        "title": t.title,
        "task_type": t.task_type,
        "schedule_kind": t.schedule_kind,
        "schedule_expr": t.schedule_expr,
        "next_run_at": t.next_run_at,
        "last_run_at": t.last_run_at,
        "status": t.status,
        "created_at": t.created_at,
        "payload": payload if isinstance(payload, dict) else {},
    }


def build_tasks_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/tasks")
    async def list_background_tasks(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task access is restricted to localhost."
            )
        status_filter = request.query_params.get("status") or None
        limit = max(1, min(100, int(request.query_params.get("limit") or 20)))
        tasks = await deps.task_runner.list_tasks(
            status=status_filter, limit=limit  # type: ignore[arg-type]
        )
        task_payloads = []
        for task in tasks:
            payload = _task_payload(task)
            get_git_state = getattr(deps.task_runner, "get_ticket_git_state", None)
            payload["git_state"] = (
                get_git_state(task.task_id)
                if callable(get_git_state)
                else {"merged_commit": "", "reverted_commit": "", "can_revert": False}
            )
            task_payloads.append(payload)
        return JSONResponse(
            {
                "status": "ok",
                "active_count": deps.task_runner.active_count(),
                "tasks": task_payloads,
            }
        )

    @router.post("/api/tasks/{task_id}/cancel")
    async def cancel_background_task(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task control is restricted to localhost."
            )
        ok, msg = await deps.task_runner.cancel(task_id)
        if not ok and "未找到" in msg:
            raise HTTPException(status_code=404, detail=msg)
        return JSONResponse(
            {"status": "ok" if ok else "noop", "ok": ok, "message": msg}
        )

    @router.post("/api/tasks/{task_id}/approval")
    async def resolve_task_approval(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task approval is restricted to localhost."
            )
        body = await request.json()
        if not isinstance(body, dict) or "approved" not in body:
            raise HTTPException(status_code=400, detail="Missing boolean 'approved' field.")
        raw_approved = body.get("approved")
        if not isinstance(raw_approved, bool):
            raise HTTPException(
                status_code=422,
                detail="Field 'approved' must be a strict JSON boolean (true or false).",
            )
        expected_approval_id = None
        if "approval_id" in body:
            raw_approval_id = body.get("approval_id")
            if not isinstance(raw_approval_id, str) or not raw_approval_id.strip():
                raise HTTPException(
                    status_code=422,
                    detail="Field 'approval_id' must be a non-empty string when provided.",
                )
            expected_approval_id = raw_approval_id.strip()
        ok, msg = await deps.task_runner.resolve_approval(
            task_id,
            approved=raw_approved,
            expected_approval_id=expected_approval_id,
        )
        if not ok and "未找到" in msg:
            raise HTTPException(status_code=404, detail=msg)
        if not ok and ("轮次已变更" in msg or "缺少审批编号" in msg or "审批编号无效" in msg):
            return JSONResponse(
                status_code=409,
                content={
                    "status": "conflict",
                    "ok": False,
                    "code": "approval_round_conflict",
                    "message": msg,
                },
            )
        return JSONResponse({"status": "ok" if ok else "error", "ok": ok, "message": msg})

    @router.post("/api/tasks/{task_id}/steer")
    async def steer_background_task(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task control is restricted to localhost."
            )
        body = await request.json()
        instruction = str((body or {}).get("instruction") or "").strip()
        ok, msg = await deps.task_runner.steer(task_id, instruction)
        if not ok and "未找到" in msg:
            raise HTTPException(status_code=404, detail=msg)
        return JSONResponse({"status": "ok" if ok else "error", "ok": ok, "message": msg})

    @router.get("/api/tasks/{task_id}/git-state")
    async def get_task_git_state(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task access is restricted to localhost."
            )
        get_git_state = getattr(deps.task_runner, "get_ticket_git_state", None)
        state = (
            get_git_state(task_id)
            if callable(get_git_state)
            else {"merged_commit": "", "reverted_commit": "", "can_revert": False}
        )
        return JSONResponse({"status": "ok", "git_state": state})

    @router.get("/api/tasks/{task_id}/diff")
    async def get_task_git_diff(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task access is restricted to localhost."
            )
        diff = await deps.task_runner.get_ticket_diff(task_id)
        if diff is None:
            raise HTTPException(status_code=404, detail="No Git diff available for this task.")
        return JSONResponse({"status": "ok", "diff": diff})

    @router.post("/api/tasks/{task_id}/merge")
    async def merge_task_worktree(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task control is restricted to localhost."
            )
        result = await deps.task_runner.merge_ticket(task_id)
        return JSONResponse({"status": "ok" if result.get("ok") else "conflict", **result})

    @router.post("/api/tasks/{task_id}/revert")
    async def revert_task_merge(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Task control is restricted to localhost."
            )
        result = await deps.task_runner.revert_ticket(task_id)
        return JSONResponse({"status": "ok" if result.get("ok") else "error", **result})

    @router.get("/api/scheduled_tasks")
    async def list_scheduled_tasks(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Scheduled task access is restricted to localhost.",
            )
        status_filter = request.query_params.get("status") or None
        if status_filter in ("all", ""):
            status_filter = None
        limit = max(1, min(200, int(request.query_params.get("limit") or 100)))
        tasks = await deps.backend.list_scheduled_tasks(
            status=status_filter, limit=limit  # type: ignore[arg-type]
        )
        return JSONResponse(
            {
                "status": "ok",
                "tasks": [_scheduled_payload(t) for t in tasks],
            }
        )

    @router.delete("/api/scheduled_tasks/{task_id}")
    async def cancel_scheduled_task(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Scheduled task control is restricted to localhost.",
            )
        updated = await deps.backend.update_scheduled_task(
            task_id, status="cancelled"
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Scheduled task not found.")
        return JSONResponse(
            {"status": "ok", "task": _scheduled_payload(updated)}
        )

    @router.post("/api/scheduled_tasks/{task_id}/toggle")
    async def toggle_scheduled_task(task_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Scheduled task control is restricted to localhost.",
            )
        current = await deps.backend.get_scheduled_task(task_id)
        if current is None:
            raise HTTPException(status_code=404, detail="Scheduled task not found.")
        enabled = current.status != "active"
        try:
            body = await request.json()
        except Exception:
            body = None
        if isinstance(body, dict) and "enabled" in body:
            enabled = bool(body.get("enabled"))
        updated = await deps.backend.update_scheduled_task(
            task_id, status="active" if enabled else "paused"
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Scheduled task not found.")
        return JSONResponse(
            {"status": "ok", "enabled": enabled, "task": _scheduled_payload(updated)}
        )

    return router
