from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.llm_router import LLMUsage
from brain.memory.models import BackgroundTaskRecord
from brain.skills.profile_merge import ProfileProjection
from brain.tools.base import ToolExecutionContext, finish_trace_span, trace_metrics
from brain.tools.executor import ToolExecutor, network_restricted_router
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate, worker_budget_rejection
from brain.worker_bundle import (
    artifact_state,
    describe_deliverable_disk_state,
    verify_rework_disk_change,
)
from brain.worker_plan import WorkerPlan
from brain.worker_stages.formatting import build_rework_messages
from brain.worker_verifier import SemanticVerdict
from brain.workers.spec import WorkerSpec

logger = logging.getLogger("qimingxing.worker.stages.verify")


@dataclass
class VerifyStageResult:
    summary_text: str
    verify_ok: bool
    verify_issues: List[str] = field(default_factory=list)
    artifact_paths: List[str] = field(default_factory=list)
    rework_done: bool = False
    rework_usages: List[LLMUsage] = field(default_factory=list)
    phase_routing_used: bool = False
    exec_usage_slot: str = "worker"
    checkpoint: Dict[str, Any] = field(default_factory=dict)


async def run_verify_and_rework_stage(
    *,
    record: BackgroundTaskRecord,
    messages: List[Dict[str, Any]],
    summary_text: str,
    trace_steps: List[Any],
    mandate: WorkerMandate,
    plan: Optional[WorkerPlan],
    profile_projection: Optional[ProfileProjection],
    worker_spec: Optional[WorkerSpec],
    executor: ToolExecutor,
    sub_registry: ToolRegistry,
    ctx: ToolExecutionContext,
    usages: List[LLMUsage],
    progress_state: Dict[str, Any],
    checkpoint: Dict[str, Any],
    max_steps: int,
    timeout_sec: int,
    usage_slot: str,
    exec_usage_slot: str,
    phase_routing_used: bool,
    config: Any,
    backend: Any,
    llm_router: Any,
    decision_router: Any,
    ticket_store: Any,
    trace_query_service: Any,
    trace_id: str,
    is_mock: bool,
    resolve_phase_profile: Callable[[str], Optional[str]],
    collect_artifact_paths: Callable[[], Awaitable[List[str]]],
    checkpoint_with: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
    emit_status: Callable[[BackgroundTaskRecord], Awaitable[None]],
    record_bg_usage: Callable[..., Awaitable[None]],
    start_span: Callable[..., Any],
    trace_context_fn: Callable[[], Dict[str, Any]],
    verify_delivery_fn: Callable[..., tuple[bool, List[str]]],
    verify_semantic_fn: Callable[..., Awaitable[SemanticVerdict]],
    max_context_tokens: Optional[int] = None,
    soft_compact_tokens: Optional[int] = None,
    warm_messages: Optional[List[Dict[str, Any]]] = None,
    exec_profile_name: Optional[str] = None,
) -> VerifyStageResult:
    """Two-layer pre-delivery verification (deterministic + semantic Critic) with bounded rework."""
    task_id = record.task_id
    rework_usages: List[LLMUsage] = []
    rework_done = False
    active_warm_messages: Optional[List[Dict[str, Any]]] = (
        [dict(m) for m in warm_messages]
        if warm_messages and len(warm_messages) >= len(messages)
        else None
    )

    def _run_verify_delivery(summary: str, paths: List[str]) -> tuple[bool, List[str]]:
        kwargs: Dict[str, Any] = {
            "summary": summary,
            "artifact_paths": paths,
            "mandate": mandate,
        }
        try:
            sig = inspect.signature(verify_delivery_fn)
            if "goal_prompt" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            ):
                kwargs["goal_prompt"] = record.goal_prompt
        except (TypeError, ValueError):
            pass
        return verify_delivery_fn(**kwargs)

    artifact_paths = await collect_artifact_paths()
    pre_rework_state = artifact_state(artifact_paths)
    verify_ok, verify_issues = _run_verify_delivery(summary_text, artifact_paths)
    acceptance_criteria = list(plan.acceptance_criteria) if plan is not None else []
    if profile_projection is not None:
        for criterion in profile_projection.verifier_criteria:
            if criterion not in acceptance_criteria:
                acceptance_criteria.append(criterion)
    if worker_spec is not None:
        spec_ok, spec_issues = worker_spec.verify_output(summary_text)
        if not spec_ok:
            verify_ok = False
            verify_issues.extend(spec_issues)
        for criterion in worker_spec.effective_acceptance_criteria():
            if criterion not in acceptance_criteria:
                acceptance_criteria.append(criterion)

    def _emit_verifier(
        passed: bool,
        issues: List[str],
        *,
        component: str = "verifier:deterministic",
        usage: Any = None,
    ) -> None:
        handle = start_span(
            phase="verify",
            component=component,
            summary="交付验收通过" if passed else "交付验收未通过",
            output_preview="; ".join(issues[:5]),
        )
        finish_trace_span(
            config,
            handle,
            outcome="ok" if passed else "error",
            summary="交付验收通过" if passed else "交付验收未通过",
            output_preview="; ".join(issues[:5]),
            pitfall_code=None if passed else "VERIFIER_REJECT",
            metrics=trace_metrics(
                usage,
                rework_count=int(checkpoint.get("rework_count") or 0),
            ),
        )

    _emit_verifier(verify_ok, verify_issues)

    async def _critic_pass(
        paths: List[str],
        *,
        step_count: int,
    ) -> Optional[SemanticVerdict]:
        nonlocal phase_routing_used, exec_usage_slot
        if not config.background_tasks.critic_enabled or is_mock or (step_count < 3 and not paths):
            return None
        critic_profile = resolve_phase_profile("critic")
        budget_reason = worker_budget_rejection(
            mandate,
            usages,
            profile=llm_router.get_profile(critic_profile),
        )
        if budget_reason:
            logger.info("Semantic Critic skipped for %s: %s", task_id, budget_reason)
            return None
        verify_pct = max(int(progress_state["pct"]), int(record.progress_pct or 0), 90)
        progress_state["pct"] = verify_pct
        record.progress_pct = verify_pct
        verifying_rec = await backend.update_background_task(
            task_id,
            status="verifying",
            progress_pct=verify_pct,
            current_step="正在进行独立语义验收…",
        )
        if verifying_rec is not None:
            await emit_status(verifying_rec)
        verdict = await verify_semantic_fn(
            goal_prompt=record.goal_prompt,
            acceptance_criteria=acceptance_criteria,
            summary=summary_text,
            artifact_paths=paths,
            router=network_restricted_router(llm_router, mandate, critic_profile),
            profile_name=critic_profile,
            decision_router=decision_router,
            fastpass_noul=config.decision.critic_fastpass_noul,
            fastpass_score=config.decision.critic_fastpass_score,
            trace_context=trace_context_fn(),
        )
        if int(verdict.usage.prompt_tokens or 0) + int(verdict.usage.completion_tokens or 0) > 0:
            usages.append(verdict.usage)
            await record_bg_usage(
                record.source_session_id,
                task_id,
                [verdict.usage],
                slot=("decision" if verdict.usage.slot == "decision" else "worker_critic"),
            )
            phase_routing_used = True
            if usage_slot == "worker":
                exec_usage_slot = "worker_exec"
        if verdict.error:
            logger.info("Semantic Critic degraded for %s: %s", task_id, verdict.error)
        return verdict

    deterministic_ok = verify_ok
    semantic = await _critic_pass(artifact_paths, step_count=len(trace_steps))
    if semantic is not None and not semantic.passed:
        verify_ok = False
        verify_issues.extend(semantic.issues or ["独立验收 Critic 未通过"])

    def _remaining_wall_sec() -> Optional[float]:
        started = float(getattr(record, "started_at", 0.0) or 0.0)
        if started <= 0 or timeout_sec <= 0:
            return None
        return float(timeout_sec) - (time.time() - started)

    while not verify_ok:
        rework_checkpoint = await checkpoint_with({})
        rework_count = int(rework_checkpoint.get("rework_count") or 0)
        max_reworks = max(0, min(5, int(mandate.max_reworks)))
        if rework_count >= max_reworks:
            break
        remaining_wall = _remaining_wall_sec()
        if deterministic_ok and remaining_wall is not None and remaining_wall < 110.0:
            logger.info(
                "Skipping semantic rework for %s: deterministic checks passed and only %.1fs wall-clock left",
                task_id,
                remaining_wall,
            )
            verify_ok = True
            verify_issues = []
            break
        rework_count += 1
        rework_checkpoint["rework_count"] = rework_count
        checkpoint = dict(rework_checkpoint)
        if ticket_store is not None:
            ticket = ticket_store.get_ticket(task_id)
            if ticket is not None:
                ticket.rework_count = rework_count
                ticket_store.save_ticket(ticket)
            active_events = ticket_store.load_active_branch(task_id)
            healthy_parent = next(
                (
                    ev.event_id
                    for ev in reversed(active_events)
                    if ev.kind in ("ticket_created", "checkpoint_commit")
                    or (ev.kind == "tool_result" and ev.payload.get("status") == "ok")
                ),
                active_events[-1].event_id if active_events else "",
            )
            ticket_store.append_event(
                task_id,
                "verifier_result",
                {"ok": False, "issues": list(verify_issues[:5])},
                phase="verify",
                outcome="error",
                pitfall_code="VERIFIER_REJECT",
                metrics={"rework_count": rework_count},
            )
            if healthy_parent:
                new_branch = f"rework-{rework_count}"
                fork_handle = start_span(
                    phase="verify",
                    component="ticket:fork",
                    summary=f"Verifier 打回，切换到分支 {new_branch}",
                    output_preview="; ".join(verify_issues[:2]),
                )
                ticket_store.fork_from(
                    task_id,
                    healthy_parent,
                    branch=new_branch,
                    reason="; ".join(verify_issues[:2]),
                )
                ctx.branch = new_branch
                rework_checkpoint["branch"] = new_branch
                finish_trace_span(
                    config,
                    fork_handle,
                    outcome="retried",
                    summary=f"Verifier 打回，切换到分支 {new_branch}",
                    output_preview="; ".join(verify_issues[:2]),
                    pitfall_code="DETOUR_WASTE",
                    metrics={"rework_count": rework_count},
                )

        progress_state["in_rework"] = True
        rework_pct = max(int(progress_state["pct"]), int(record.progress_pct or 0), 93)
        progress_state["pct"] = rework_pct
        record.progress_pct = rework_pct
        rework_rec = await backend.update_background_task(
            task_id,
            status="verifying",
            progress_pct=rework_pct,
            current_step=f"交付自检未通过，正在返工（{rework_count}/{max_reworks}）…",
            checkpoint=rework_checkpoint,
        )
        if rework_rec is not None:
            await emit_status(rework_rec)

        rework_instruction = (
            "交付验收发现以下问题，请立即调用文件写入工具（如 doc_generate / shell_exec / sheet_transform）"
            "把缺失或有误的磁盘文件实际补齐并修正，然后再输出最终结论。"
            "严禁只输出一份「需修正问题清单」而不修改磁盘文件，也严禁编造或声称未真实生成的文件；"
            "上一版草稿中的过程叙述不要重复：\n- "
            + "\n- ".join(verify_issues[:5])
        )
        if semantic is not None and semantic.rework_hint:
            rework_instruction += "\n定向返工提示：" + semantic.rework_hint[:300]
        rework_instruction += "\n\n" + describe_deliverable_disk_state(trace_steps)
        if trace_id and trace_query_service is not None:
            try:
                from brain.telemetry.digest import build_model_trace_digest

                trace = trace_query_service.get_trace(trace_id, limit=200)
                if inspect.isawaitable(trace):
                    trace = await trace
                digest = build_model_trace_digest(trace, budget_tokens=800, focus="pitfalls")
                if digest:
                    rework_instruction += f"\n\n【刚发生的踩坑简报】\n{digest}"
            except Exception:
                logger.debug("Trace rework digest unavailable", exc_info=True)

        # Warm-Prefix Continuation: reuse the execution loop's warm message
        # trajectory when intact (no dangling assistant tool_calls) so Rework
        # hits the hot KV-cache immediately and retains all obs_id evidence.
        # If the trajectory already grew past 40K tokens, run lossless Stage-0
        # obs_id folding first so Rework stays fast and within wall-clock budget.
        warm_usable = bool(
            active_warm_messages
            and not (
                active_warm_messages[-1].get("role") == "assistant"
                and active_warm_messages[-1].get("tool_calls")
            )
        )
        base_rework_messages = active_warm_messages if warm_usable else messages
        obs_store = getattr(executor, "observation_store", None)
        if warm_usable and obs_store is not None and active_warm_messages is not None:
            from brain.context_compactor import (
                estimate_messages_tokens,
                fold_referenced_tool_outputs,
            )

            diet_limit = min(40_000, int(soft_compact_tokens or 40_000))
            if estimate_messages_tokens(active_warm_messages) > diet_limit:
                folded_warm, folded_cnt = fold_referenced_tool_outputs(
                    active_warm_messages,
                    obs_store,
                    keep_recent_turns=2,
                )
                if folded_cnt > 0:
                    active_warm_messages = folded_warm
                    base_rework_messages = active_warm_messages
        rework_messages = build_rework_messages(
            base_rework_messages, summary_text, rework_instruction
        )

        pre_rework_state = artifact_state(artifact_paths)
        rework_done = True
        # Sticky model for warm-prefix rework to avoid cross-model cache cold starts.
        rework_profile = (
            exec_profile_name
            if (warm_usable and exec_profile_name)
            else resolve_phase_profile("replan")
        )
        rework_timeout = min(150.0, float(timeout_sec))
        if remaining_wall is not None:
            rework_timeout = min(rework_timeout, max(35.0, remaining_wall - 25.0))
        rework = await asyncio.wait_for(
            executor.run(
                messages=rework_messages,
                registry=sub_registry,
                ctx=ctx,
                profile_name=rework_profile,
                max_steps=min(6, max_steps),
                max_context_tokens=max_context_tokens,
                soft_compact_tokens=soft_compact_tokens,
            ),
            timeout=rework_timeout,
        )
        if getattr(rework, "final_messages", None):
            active_warm_messages = [dict(m) for m in rework.final_messages]
        for rework_step in rework.trace_steps:
            if not any(existing is rework_step for existing in trace_steps):
                trace_steps.append(rework_step)
        new_rework_usages = list(rework.usages)
        rework_usages.extend(new_rework_usages)
        if new_rework_usages:
            phase_routing_used = True
            if usage_slot == "worker":
                exec_usage_slot = "worker_exec"
            await record_bg_usage(
                record.source_session_id,
                record.task_id,
                new_rework_usages,
                slot="worker_plan",
            )
        if rework.stopped_reason == "budget_exceeded":
            summary_text = (rework.final_text or "").strip() or summary_text
            verify_ok = False
            verify_issues.append(rework.final_text or "模型预算已用尽，无法继续返工")
            break
        summary_text = (rework.final_text or "").strip() or summary_text
        artifact_paths = await collect_artifact_paths()
        disk_ok, disk_issue = verify_rework_disk_change(
            pre_rework_state,
            artifact_paths,
            rework.final_text or "",
        )
        verify_ok, verify_issues = _run_verify_delivery(summary_text, artifact_paths)
        deterministic_ok = verify_ok and disk_ok
        if worker_spec is not None:
            spec_ok, spec_issues = worker_spec.verify_output(summary_text)
            if not spec_ok:
                verify_ok = False
                deterministic_ok = False
                verify_issues.extend(spec_issues)
        if not disk_ok:
            verify_ok = False
            verify_issues.append(disk_issue)
        remaining_after = _remaining_wall_sec()
        if deterministic_ok and remaining_after is not None and remaining_after < 90.0:
            semantic = None
        else:
            semantic = await _critic_pass(artifact_paths, step_count=len(trace_steps))
            if semantic is not None and not semantic.passed:
                verify_ok = False
                verify_issues.extend(semantic.issues or ["独立验收 Critic 未通过"])

    if not verify_ok:
        summary_text = (
            "⚠️ 交付自检未通过："
            + "；".join(verify_issues[:3])
            + "\n\n"
            + summary_text
        )

    _emit_verifier(verify_ok, verify_issues, component="verifier:rework")
    return VerifyStageResult(
        summary_text=summary_text,
        verify_ok=verify_ok,
        verify_issues=verify_issues,
        artifact_paths=artifact_paths,
        rework_done=rework_done,
        rework_usages=rework_usages,
        phase_routing_used=phase_routing_used,
        exec_usage_slot=exec_usage_slot,
        checkpoint=checkpoint,
    )
