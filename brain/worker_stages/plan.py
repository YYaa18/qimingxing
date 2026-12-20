from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.llm.gateway import is_slow_model_name
from brain.llm_router import LLMUsage
from brain.memory.models import BackgroundTaskRecord
from brain.tools.base import ToolResult
from brain.tools.executor import network_restricted_router
from brain.worker import WorkerMandate, worker_budget_rejection
from brain.worker_plan import WorkerPlan, build_plan_messages, parse_worker_plan
from brain.worker_stages.formatting import compute_worker_progress_pct

logger = logging.getLogger("qimingxing.worker.stages.plan")


async def create_worker_plan(
    *,
    record: BackgroundTaskRecord,
    context_text: str,
    max_steps: int,
    plan_enabled: bool,
    is_mock: bool,
    llm_router: Any,
    profile_name: Optional[str],
    usages: Optional[List[LLMUsage]] = None,
    mandate: Optional[WorkerMandate] = None,
    timeout_sec_override: Optional[float] = None,
) -> tuple[Optional[WorkerPlan], Optional[LLMUsage]]:
    """Generate an initial structured WorkerPlan before the execute loop."""
    if not plan_enabled or max_steps < 6 or is_mock:
        return None, None
    effective_mandate = mandate or WorkerMandate.from_dict(record.mandate)
    budget_reason = worker_budget_rejection(
        effective_mandate,
        usages or [],
        profile=llm_router.get_profile(profile_name),
    )
    if budget_reason:
        logger.info("Worker planning skipped for %s: %s", record.task_id, budget_reason)
        return None, None
    if timeout_sec_override is not None and float(timeout_sec_override) <= 0.0:
        logger.info("Worker planning skipped for %s: no wall-clock time remaining", record.task_id)
        return None, None
    try:
        plan_router = network_restricted_router(
            llm_router,
            effective_mandate,
            profile_name,
        )
        plan_kwargs: Dict[str, Any] = {"profile_name": profile_name}
        try:
            sig = inspect.signature(plan_router.complete_with_tools)
            if "thinking_effort" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            ):
                plan_kwargs["thinking_effort"] = "off"
        except (TypeError, ValueError):
            pass
        plan_profile = llm_router.get_profile(profile_name)
        plan_timeout = (
            65.0
            if (plan_profile is not None and is_slow_model_name(getattr(plan_profile, "model", "")))
            else 30.0
        )
        if timeout_sec_override is not None:
            plan_timeout = min(plan_timeout, max(0.05, float(timeout_sec_override)))
        route = (record.checkpoint or {}).get("routing_v1") or {}
        roles = route.get("planning_roles") if route.get("task_id") == record.task_id else None
        messages = build_plan_messages(record.goal_prompt, context_text, planning_roles=roles)
        if roles:
            from brain.workers.team import planning_prompt
            messages[0]["content"] += planning_prompt(route["planning_roles"])
        result = await asyncio.wait_for(
            plan_router.complete_with_tools(
                messages,
                [],
                **plan_kwargs,
            ),
            timeout=plan_timeout,
        )
    except Exception:
        logger.warning("Worker planning call failed; continuing without a plan", exc_info=True)
        return None, None
    if roles and (getattr(result, "refusal", None) or getattr(result, "tool_calls", None)
                  or getattr(result, "finish_reason", "stop") not in ("stop", "end_turn")):
        return None, result.usage
    plan = parse_worker_plan(result.content or "", record.goal_prompt)
    if plan is None:
        logger.info("Worker planner returned no parseable plan; continuing without one")
    return plan, result.usage


async def apply_worker_plan_update(
    *,
    backend: Any,
    emit_status: Callable[[BackgroundTaskRecord], Awaitable[None]],
    task_id: str,
    arguments: Dict[str, Any],
    record: Optional[BackgroundTaskRecord] = None,
) -> ToolResult:
    """Apply a `plan_update` tool call and persist updated milestone progress."""
    latest = record if record is not None else await backend.get_background_task(task_id)
    if latest is None:
        return ToolResult(
            ok=False,
            output="任务记录不存在，无法更新计划。",
            summary="计划更新失败",
            status="error",
        )
    checkpoint = dict(latest.checkpoint or {})
    plan = WorkerPlan.from_dict(checkpoint.get("plan"))
    if plan is None:
        return ToolResult(
            ok=False,
            output="当前任务没有执行计划；请继续完成实际交付。",
            summary="没有可更新的计划",
            status="error",
        )

    action = str(arguments.get("action") or "").strip().lower()
    changed = False
    if action in ("milestone", "update_milestone"):
        changed = plan.update_milestone(
            str(arguments.get("milestone_id") or ""),
            str(arguments.get("status") or ""),
            note=str(arguments.get("note") or ""),
        )
    elif action in ("fact", "add_fact"):
        changed = plan.add_fact(str(arguments.get("fact") or ""))
    elif action == "note":
        current = plan.current_milestone()
        if current is not None:
            current.note = str(arguments.get("note") or "")[:300]
            changed = True
    else:
        return ToolResult(
            ok=False,
            output=f"未知的 plan_update action: {action or '空'}",
            summary="计划更新参数无效",
            status="error",
        )

    if not changed:
        return ToolResult(
            ok=True,
            output=plan.reminder_text(),
            summary="计划无需变更",
            status="ok",
        )

    plan.revision += 1
    checkpoint["plan"] = plan.to_dict()
    # W7.1a: Record model plan self-claims separately from objective evidence
    # without ever altering original_goal.
    from brain.worker_stages.progress import WorkerProgressTracker

    prog = WorkerProgressTracker.from_checkpoint(
        checkpoint, original_goal=latest.goal_prompt
    )
    claim_detail = (
        f"{action}:{arguments.get('milestone_id') or ''}:{arguments.get('status') or arguments.get('fact') or arguments.get('note') or ''}"
    )
    prog.record_model_claim(kind=action, detail=claim_detail)
    checkpoint["worker_progress_v1"] = prog.to_checkpoint_dict()
    latest.checkpoint = checkpoint
    label = plan.progress_label() or "执行计划已更新"
    mandate_limit = max(1, int((latest.mandate or {}).get("max_steps") or 24))
    cp_step = int(checkpoint.get("step") or 0) or None
    plan_pct = compute_worker_progress_pct(
        prev_pct=int(latest.progress_pct or 0),
        step=cp_step,
        limit=mandate_limit,
        plan=plan,
    )
    updated = await backend.update_background_task(
        task_id,
        status="running",
        progress_pct=plan_pct,
        current_step=label,
        checkpoint=checkpoint,
        last_heartbeat_at=time.time(),
    )
    if updated is not None:
        latest.progress_pct = updated.progress_pct
        await emit_status(updated)
    return ToolResult(
        ok=True,
        output=plan.reminder_text(),
        summary=label,
        status="ok",
        metadata={"plan_revision": plan.revision},
    )
