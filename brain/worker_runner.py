from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import os
import re
import stat
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional

from protocol.models import (
    OutputArtifactCapsulePayload,
    OutputProactiveNoticePayload,
    RiskLevel,
)

from brain.browser_runtime import shutdown_runtime
from brain.llm_router import LLMUsage, parse_dsml_tool_calls
from brain.memory.models import BackgroundTaskRecord
from brain.skills.profile_merge import (
    ProfileProjection,
    ProfileValidationError,
    apply_tool_policy,
)
from brain.skills.profile_store import WorkerProfileStore
from brain.tools.base import ToolExecutionContext, ToolResult, finish_trace_span, resolve_trace_emitter, start_trace_span, trace_metrics, trace_span_id
from brain.tools.executor import ToolExecutor, ToolLoopResult, network_restricted_router
from brain.tools.observation_store import ObservationStore
from brain.tools.shell_tool import ShellTool
from brain.worker import WorkerMandate, artifact_ref, path_within, result_ref, verify_delivery
from brain.worker_bundle import (
    artifact_state,
    collect_result_files,
    copy_task_results,
    describe_deliverable_disk_state,
    verify_rework_disk_change,
    write_report_artifact,
)
from brain.worker_context import build_worker_context
from brain.worker_harness import apply_lean_tool_policy
from brain.worker_plan import (
    PlanUpdateTool,
    WorkerPlan,
    build_plan_messages,
    parse_worker_plan,
)
from brain.workers.dry_run import apply_worker_spec_tool_policy
from brain.workers.spec import BUILTIN_WORKERS, WorkerSpec
from brain.worker_verifier import SemanticVerdict, verify_semantic

logger = logging.getLogger("qimingxing.worker.runner")

_LOCK_WAIT_SECONDS = 120.0
_LOCK_RETRY_SECONDS = 3.0
_LOCK_LEASE_SECONDS = 120.0


from brain.worker_stages import (
    BG_TASK_SYSTEM_PROMPT as _BG_TASK_SYSTEM_PROMPT,
    apply_worker_plan_update,
    assemble_worker_registry,
    build_durable_checkpoint_snapshot,
    build_result_refs,
    build_rework_messages,
    build_watchdog_abort_report,
    build_worker_initial_messages,
    clean_result_narration,
    compute_step_complete_state,
    compute_worker_progress_pct,
    create_worker_plan,
    fallback_summary_from_deliverables,
    has_side_effect_step,
    is_recoverable_worker_llm_error,
    mark_mcp_tools_deferred,
    maybe_archive_wiki,
    narrow_mandate_for_worker_spec,
    prepare_execution_messages,
    prepare_step_recovery,
    restore_durable_checkpoint,
    result_summary_preview,
    run_verify_and_rework_stage,
    with_doc_key_facts,
)
from brain.worker_stages.budget import BudgetExhaustedStop, TaskBudgetManager
from brain.worker_stages.capabilities import (
    build_skill_usage_summary,
    format_capability_notice,
    resolve_task_capabilities,
)
from brain.worker_stages.progress import WorkerProgressTracker
from brain.worker_stages.model_policy import WorkerModelPolicy
from brain.worker_stages.outcome import (
    WorkerOutcome,
    build_worker_outcome,
    classify_execution_stop,
    format_outcome_summary,
    redact_and_clip,
)
from brain.worker_stages.continuity import (
    ContinuityPromptBundle,
    HandoffAdmission,
    HandoffBudgetResult,
    WorkerContinuitySideEffectGuard,
    build_authority_snapshot,
    build_handoff_continuity_prompt,
    dedup_inbox_items,
    detect_authority_narrowing,
    drop_orphaned_tool_messages,
    filter_currently_authorized_skills,
    format_handoff_continuity_prompt,
    format_verify_continuity_goal,
    has_effective_positive_grant,
    load_and_validate_handoff,
    resolve_authoritative_scope,
    resolve_handoff_budget_bounds,
    resolve_scope_change_authorization,
    scope_change_grant_key,
)
from brain.plugins.scope import serialize_scope_set


def _publish_checked_file(path: Path, payload: bytes) -> None:
    """Publish atomically without overwriting another file, including on recovery."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".checked-") as tmp:
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            # A crash can leave a complete file before the terminal receipt.
            # Never open a link, FIFO or device as the previous delivery.
            if not stat.S_ISREG(path.lstat().st_mode):
                raise
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as existing:
                info = os.fstat(existing.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_size != len(payload)
                        or existing.read(len(payload) + 1) != payload):
                    raise


class WorkerRunMixin:
    """Background task execution loop (moved verbatim from BackgroundTaskRunner)."""

    async def _record_injected_skill_feedback(
        self,
        record: BackgroundTaskRecord,
        *,
        success: bool,
    ) -> None:
        """Update success/failure counters for skills injected into this task.

        The marker is in-memory only: it prevents double counting when a
        failure path runs after the completion path, without another DB write.
        """
        checkpoint = record.checkpoint if isinstance(record.checkpoint, dict) else {}
        if checkpoint.get("skill_feedback_recorded"):
            return
        skill_ids = [
            str(item)
            for item in (checkpoint.get("injected_skill_ids") or [])
            if str(item).strip()
        ]
        if not skill_ids:
            return
        checkpoint["skill_feedback_recorded"] = True
        record.checkpoint = checkpoint
        manager = getattr(self, "skill_manager", None)
        if manager is None:
            return
        for skill_id in skill_ids:
            try:
                await manager.record_feedback(skill_id, success=success)
            except Exception:
                logger.debug(
                    "Failed recording skill feedback for %s",
                    skill_id,
                    exc_info=True,
                )

    async def _record_injected_external_skill_feedback(
        self,
        record: BackgroundTaskRecord,
        *,
        success: bool,
        step_count: int = 0,
    ) -> None:
        checkpoint = record.checkpoint if isinstance(record.checkpoint, dict) else {}
        if checkpoint.get("external_skill_feedback_recorded"):
            return
        skill_ids = [
            str(item)
            for item in (checkpoint.get("injected_external_skill_ids") or [])
            if str(item).strip()
        ]
        if not skill_ids:
            return
        checkpoint["external_skill_feedback_recorded"] = True
        record.checkpoint = checkpoint
        store = getattr(self, "external_skill_store", None)
        if store is None:
            return
        rework_count = int(checkpoint.get("rework_count") or 0)
        for skill_id in skill_ids:
            try:
                await store.record_outcome(
                    skill_id,
                    success=success,
                    rework_count=rework_count,
                    step_count=step_count,
                )
            except Exception:
                logger.debug(
                    "Failed recording external skill outcome for %s",
                    skill_id,
                    exc_info=True,
                )

    @staticmethod
    def _record_pack_tags(record: BackgroundTaskRecord) -> List[str]:
        raw = record.mandate if isinstance(record.mandate, dict) else {}
        return [
            str(pack)
            for pack in (raw.get("allowed_packs") or [])
            if str(pack).strip()
        ]

    async def _enqueue_trace_consumers(
        self,
        *,
        trace_id: str,
        task_id: str,
        worker_slug: str,
        run_mode: str,
        terminal_status: str,
    ) -> None:
        """Fan out a finished Worker trace without affecting task completion."""
        worker_slug = str(worker_slug or "").strip().lower()
        if (
            not trace_id
            or run_mode != "prod"
            or not worker_slug
            or worker_slug == "general"
            or terminal_status == "cancelled"
        ):
            return
        proposal_service = getattr(self, "proposal_service", None)
        if proposal_service is not None:
            try:
                enqueued = proposal_service.enqueue_trace(trace_id, task_id, worker_slug, run_mode)
                if inspect.isawaitable(enqueued):
                    await enqueued
            except Exception:
                logger.debug("Trace proposal enqueue failed", exc_info=True)
        efficacy_service = getattr(self, "skill_efficacy_service", None)
        if efficacy_service is not None and terminal_status in ("completed", "failed"):
            try:
                efficacy_service.enqueue_trace(
                    trace_id, task_id, worker_slug,
                    terminal_status == "completed", run_mode,
                )
            except Exception:
                logger.debug("Skill efficacy enqueue failed", exc_info=True)

    def _schedule_skill_learning(
        self,
        record: BackgroundTaskRecord,
        trace_steps: list,
        summary_text: str,
    ) -> None:
        manager = getattr(self, "skill_manager", None)
        if manager is None:
            return
        if str((record.checkpoint or {}).get("harness_policy") or "control") == "lean":
            return
        try:
            manager.schedule_learn_from_trace(
                user_text=record.goal_prompt,
                trace_steps=list(trace_steps),
                final_summary=summary_text,
                pack_tags=self._record_pack_tags(record),
            )
        except Exception:
            logger.debug("Failed scheduling skill distillation", exc_info=True)

    def _schedule_pitfall_learning(
        self,
        record: BackgroundTaskRecord,
        trace_steps: list,
        summary_text: str,
        signal: str,
    ) -> None:
        manager = getattr(self, "skill_manager", None)
        if manager is None:
            return
        if str((record.checkpoint or {}).get("harness_policy") or "control") == "lean":
            return
        try:
            manager.schedule_learn_pitfall(
                user_text=record.goal_prompt,
                trace_steps=list(trace_steps),
                final_summary=summary_text,
                signal=signal,
                pack_tags=self._record_pack_tags(record),
            )
        except Exception:
            logger.debug("Failed scheduling pitfall distillation", exc_info=True)

    async def _maybe_archive_wiki(
        self,
        record: BackgroundTaskRecord,
        summary_text: str,
        trace_steps: list,
        *,
        verify_ok: bool,
    ) -> None:
        await maybe_archive_wiki(
            record=record,
            summary_text=summary_text,
            trace_steps=trace_steps,
            verify_ok=verify_ok,
            config=getattr(self, "config", None),
            backend=getattr(self, "backend", None),
            llm_router=getattr(self, "llm_router", None),
            wiki_store=getattr(self, "wiki_store", None),
            decision_router=getattr(self, "decision_router", None),
            emit_status=getattr(self, "_emit_status", None),
            record_bg_usage=getattr(self, "_record_bg_usage", None),
        )

    def _worker_is_mock(self) -> bool:
        try:
            return self.llm_router.get_profile().provider == "mock"
        except Exception:
            return True

    async def _create_worker_plan(
        self,
        record: BackgroundTaskRecord,
        context_text: str,
        *,
        max_steps: int,
        usages: Optional[List[LLMUsage]] = None,
        mandate: Optional[WorkerMandate] = None,
        timeout_sec_override: Optional[float] = None,
    ) -> tuple[Optional[WorkerPlan], Optional[LLMUsage]]:
        return await create_worker_plan(
            record=record,
            context_text=context_text,
            max_steps=max_steps,
            plan_enabled=bool(self.config.background_tasks.plan_enabled),
            is_mock=self._worker_is_mock(),
            llm_router=self.llm_router,
            profile_name=self._resolve_worker_phase_profile("plan"),
            usages=usages,
            mandate=mandate,
            timeout_sec_override=timeout_sec_override,
        )

    async def apply_plan_update(
        self,
        task_id: str,
        arguments: Dict[str, Any],
        *,
        record: Optional[BackgroundTaskRecord] = None,
    ) -> ToolResult:
        """Apply a `plan_update` tool call and surface milestone progress."""
        return await apply_worker_plan_update(
            backend=self.backend,
            emit_status=self._emit_status,
            task_id=task_id,
            arguments=arguments,
            record=record,
        )

    async def _run_task(
        self,
        record: BackgroundTaskRecord,
        cancel_ev: asyncio.Event,
        *,
        preclaimed_lease: Optional[tuple[str, int]] = None,
    ) -> None:
        task_id = record.task_id
        # P0-1 (R3): Acquire or adopt persistent execution-instance lease BEFORE
        # emitting any trace span, calling any model/tool, or mutating DB state.
        exec_lease_owner = ""
        exec_lease_epoch = 0
        exec_lease_held = False
        exec_lease_lost = False
        deferred_exit = False
        lease_heartbeat_task: Optional[asyncio.Task[None]] = None
        claim_fn = getattr(self.backend, "claim_background_task_execution", None)
        if preclaimed_lease is None:
            preclaimed_map = getattr(self, "_preclaimed_leases", None)
            if isinstance(preclaimed_map, dict):
                preclaimed_lease = preclaimed_map.pop(task_id, None)
        if preclaimed_lease is not None:
            exec_lease_owner, exec_lease_epoch = preclaimed_lease
            exec_lease_held = bool(exec_lease_owner and exec_lease_epoch > 0)
        elif callable(claim_fn):
            runner_id = str(
                getattr(self, "_runner_instance_id", "") or f"runner_{os.getpid()}"
            )
            cand_owner = f"{runner_id}:{uuid.uuid4().hex[:8]}"
            lease_ttl = float(getattr(self, "_exec_lease_seconds", 120.0))
            acquired, claimed_rec, claimed_epoch = await claim_fn(
                task_id,
                owner_id=cand_owner,
                lease_seconds=lease_ttl,
            )
            if not acquired:
                logger.info(
                    "Skipping duplicate execution for task %s (active lease or terminal)",
                    task_id,
                )
                if self._tasks.get(task_id) is asyncio.current_task():
                    self._tasks.pop(task_id, None)
                return
            exec_lease_owner = cand_owner
            exec_lease_epoch = claimed_epoch
            exec_lease_held = True

        _update_bg_fn = getattr(self.backend, "update_background_task", None)
        _supports_lease_fence = False
        if exec_lease_held and callable(_update_bg_fn):
            try:
                _supports_lease_fence = (
                    "expected_exec_owner_id" in inspect.signature(_update_bg_fn).parameters
                )
            except Exception:
                _supports_lease_fence = False

        _continuity_guard_ref: List[Any] = [None]

        def _mark_exec_lease_lost(reason_msg: str = "") -> None:
            nonlocal exec_lease_lost
            if not exec_lease_lost:
                exec_lease_lost = True
                logger.warning(
                    "Execution lease lost for task %s (owner=%s epoch=%d)%s",
                    task_id,
                    exec_lease_owner,
                    exec_lease_epoch,
                    f": {reason_msg}" if reason_msg else "",
                )
            guard_obj = _continuity_guard_ref[0]
            if guard_obj is not None and hasattr(guard_obj, "revoke_ownership"):
                try:
                    guard_obj.revoke_ownership()
                except Exception:
                    pass
            cancel_ev.set()

        _verify_lease_fn = getattr(self.backend, "verify_background_task_lease", None)

        async def _ensure_exec_lease_active() -> bool:
            if not exec_lease_held:
                return True
            if exec_lease_lost:
                return False
            if callable(_verify_lease_fn):
                try:
                    ok = bool(
                        await _verify_lease_fn(
                            task_id,
                            owner_id=exec_lease_owner,
                            exec_epoch=exec_lease_epoch,
                        )
                    )
                except Exception:
                    ok = False
                if not ok:
                    _mark_exec_lease_lost("authoritative_lease_check_failed")
                    return False
            return True

        async def _update_task_fenced(
            tid: str, **kwargs: Any
        ) -> Optional[BackgroundTaskRecord]:
            if exec_lease_lost:
                return None
            if _supports_lease_fence and exec_lease_held:
                kwargs.setdefault("expected_exec_owner_id", exec_lease_owner)
                kwargs.setdefault("expected_exec_epoch", exec_lease_epoch)
            updated = await self.backend.update_background_task(tid, **kwargs)
            if updated is None and _supports_lease_fence and exec_lease_held:
                await _ensure_exec_lease_active()
            return updated

        base_mandate = WorkerMandate.from_dict(record.mandate)
        harness_policy = str((record.checkpoint or {}).get("harness_policy") or "control")
        if harness_policy not in ("control", "lean"):
            harness_policy = "control"
        profile_projection: Optional[ProfileProjection] = None
        profile_config = getattr(self.config.tools, "worker_profiles", None)
        if profile_config is not None and getattr(profile_config, "enabled", False):
            try:
                profile_projection = WorkerProfileStore(profile_config).resolve(
                    base_mandate
                )
            except (ProfileValidationError, OSError) as exc:
                failed = await _update_task_fenced(
                    task_id,
                    status="failed",
                    current_step="WorkerProfile 校验失败，任务已安全中止",
                    error_message=f"WorkerProfile 加载失败: {exc}",
                )
                if exec_lease_held:
                    release_lease_fn = getattr(self.backend, "release_background_task_lease", None)
                    if callable(release_lease_fn):
                        try:
                            await release_lease_fn(
                                task_id,
                                owner_id=exec_lease_owner,
                                exec_epoch=exec_lease_epoch,
                            )
                        except Exception:
                            pass
                if failed is not None:
                    await self._emit_status(failed)
                return
        mandate = (
            profile_projection.mandate if profile_projection is not None else base_mandate
        )
        worker_spec: Optional[WorkerSpec] = None
        cp_slug = str((record.checkpoint or {}).get("worker_slug") or "").strip().lower()
        if cp_slug and cp_slug != "general":
            raw_spec = (record.checkpoint or {}).get("worker_spec")
            try:
                if isinstance(raw_spec, dict):
                    worker_spec = WorkerSpec.model_validate(raw_spec)
                elif cp_slug in BUILTIN_WORKERS:
                    # Legacy tasks may predate snapshots. Built-ins are code-defined
                    # and safe to reconstruct; mutable custom specs are never loaded
                    # from the live store for an already-submitted task.
                    worker_spec = BUILTIN_WORKERS[cp_slug].model_copy(deep=True)
            except Exception:
                logger.debug("Frozen WorkerSpec snapshot invalid for %s", cp_slug, exc_info=True)
            if worker_spec is not None:
                mandate = narrow_mandate_for_worker_spec(mandate, worker_spec)
                # Persist the effective (never expanded) boundary for auxiliary
                # phases such as automatic Wiki archiving and failure handling.
                record.mandate = mandate.to_dict()
        max_steps = max(
            1, min(int(self.config.background_tasks.max_steps), mandate.max_steps)
        )
        timeout_sec = max(
            10,
            min(int(self.config.background_tasks.timeout_sec), mandate.max_wall_seconds),
        )
        usages: List[LLMUsage] = []
        # Executor vs cognition-phase usage buckets keep the ledger honest:
        # planner/critic calls are recorded under their own slots.
        exec_usages: List[LLMUsage] = []
        planner_usages: List[LLMUsage] = []
        rework_usages: List[LLMUsage] = []
        phase_routing_used = False
        rework_done = False
        trace_steps = []
        held_locks: List[str] = []
        usage_slot = "worker" if mandate.allowed_packs or mandate.reasoning_only else "bg_task"
        exec_usage_slot = usage_slot
        self._resume_events.setdefault(task_id, asyncio.Event()).set()

        worktree_handle = None
        ticket_store = getattr(self, "ticket_store", None)
        git_engine = getattr(self, "git_engine", None)
        checkpoint = dict(record.checkpoint or {})
        try:
            initial_ticket = ticket_store.get_ticket(task_id) if ticket_store is not None else None
        except Exception:
            logger.debug("Trace ticket lookup failed", exc_info=True)
            initial_ticket = None
        trace_id = str(
            checkpoint.get("trace_id")
            or (initial_ticket.trace_id if initial_ticket else "")
            or f"trc_{task_id}"
        )
        origin_turn_id = str(checkpoint.get("origin_turn_id") or (initial_ticket.origin_turn_id if initial_ticket else "") or "")
        run_mode = str(checkpoint.get("run_mode") or (initial_ticket.run_mode if initial_ticket else "prod"))
        trace_emitter = resolve_trace_emitter(self)
        worker_outcome = "error"
        terminal_committed = False
        committed_terminal_status = ""
        learning_dispatched = False
        _checkpoint_with_ref: Any = None
        _collect_artifacts_ref: Any = None
        _flush_exec_usages_ref: Any = None
        budget_manager = TaskBudgetManager(
            mandate=mandate,
            max_steps=max_steps,
            timeout_sec=timeout_sec,
            monotonic_fn=getattr(self, "_monotonic_clock", time.monotonic),
        )
        model_policy: Optional[WorkerModelPolicy] = None
        restored_historical_usages: List[LLMUsage] = []
        worker_handle = start_trace_span(
            trace_emitter, self.config,
            trace_id=trace_id, parent_span_id=str(checkpoint.get("parent_span_id", "")),
            ticket_id=task_id, turn_id=task_id, origin_turn_id=origin_turn_id,
            session_id=record.source_session_id,
            branch=initial_ticket.current_event_branch if initial_ticket else "main",
            run_mode=run_mode, phase="execute", component="worker",
            worker_slug=checkpoint.get("worker_slug", ""),
            summary=f"Worker 执行 {record.title}", input_preview=record.goal_prompt,
        )
        worker_span_id = trace_span_id(worker_handle)

        def _trace_context() -> Dict[str, Any]:
            try:
                ticket = ticket_store.get_ticket(task_id) if ticket_store is not None else initial_ticket
            except Exception:
                ticket = initial_ticket
            return {
                "trace_emitter": trace_emitter, "config": self.config,
                "trace_id": trace_id, "parent_span_id": worker_span_id,
                "ticket_id": task_id, "turn_id": task_id, "origin_turn_id": origin_turn_id,
                "session_id": record.source_session_id,
                "branch": ticket.current_event_branch if ticket else "main",
                "run_mode": run_mode, "worker_slug": checkpoint.get("worker_slug", ""),
            }

        def _start_span(**kwargs: Any) -> Any:
            try:
                context = {k: v for k, v in _trace_context().items() if k not in ("trace_emitter", "config")}
                return start_trace_span(trace_emitter, self.config, **context, **kwargs)
            except Exception:
                logger.debug("Trace span preparation failed", exc_info=True)
                return None

        try:
            renew_fn = getattr(self.backend, "renew_background_task_lease", None)
            if exec_lease_held and callable(renew_fn):
                _lease_ttl = float(getattr(self, "_exec_lease_seconds", 120.0))
                _hb_interval = max(0.5, min(15.0, _lease_ttl / 3.0))

                async def _lease_heartbeat_loop() -> None:
                    nonlocal exec_lease_lost
                    while not cancel_ev.is_set():
                        await asyncio.sleep(_hb_interval)
                        if cancel_ev.is_set():
                            break
                        try:
                            renewed = await renew_fn(
                                task_id,
                                owner_id=exec_lease_owner,
                                exec_epoch=exec_lease_epoch,
                                lease_seconds=_lease_ttl,
                            )
                        except Exception:
                            logger.debug(
                                "Execution lease renewal error for %s", task_id, exc_info=True
                            )
                            continue
                        if not renewed:
                            _mark_exec_lease_lost("heartbeat_renewal_rejected")
                            break

                lease_heartbeat_task = asyncio.create_task(_lease_heartbeat_loop())

            async with self._semaphore:
                if cancel_ev.is_set():
                    raise asyncio.CancelledError("Task cancelled before execution")

                # W8.1 (A1/A2): Validate handoff identity, payload integrity, forbid flags,
                # and authoritative SQLite hub_turns binding BEFORE any model/tool/budget side effects.
                admission: HandoffAdmission = await load_and_validate_handoff(
                    record=record,
                    checkpoint=checkpoint,
                    backend=self.backend,
                    trace_id=trace_id,
                    origin_turn_id=origin_turn_id,
                )
                if admission.trace_id:
                    trace_id = admission.trace_id
                if admission.origin_turn_id:
                    origin_turn_id = admission.origin_turn_id

                async def _abort_before_execution(
                    *,
                    stop_reason: str,
                    reason: str,
                    defer_without_fail: bool = False,
                ) -> None:
                    nonlocal worker_outcome, worker_handle, terminal_committed, committed_terminal_status, deferred_exit
                    if defer_without_fail:
                        deferred_exit = True
                        logger.info(
                            "Deferring handoff task %s pending authoritative binding (%s)",
                            task_id,
                            stop_reason,
                        )
                        finish_trace_span(
                            self.config,
                            worker_handle,
                            outcome="cancelled",
                            summary=redact_and_clip(reason, self.config.redact_secrets, limit=160),
                            metrics={"trace_id": trace_id, "stop_reason": stop_reason, "deferred": True},
                        )
                        worker_handle = None
                        return
                    early_outcome = build_worker_outcome(
                        stop_reason=stop_reason,
                        verification="unverified",
                        verify_ok=False,
                        trace_steps=[],
                        artifact_paths=[],
                        issues=[reason] if reason else [],
                        reason=reason,
                        prev_progress_pct=int(record.progress_pct or 0),
                        redactor=self.config.redact_secrets,
                    )
                    early_summary = format_outcome_summary(
                        early_outcome,
                        "",
                        [],
                        redactor=self.config.redact_secrets,
                    )
                    early_artifact = write_report_artifact(
                        self.artifact_dir, record, early_summary
                    )
                    early_cp = dict(checkpoint)
                    early_cp["worker_outcome"] = early_outcome.to_checkpoint_dict(
                        self.config.redact_secrets
                    )
                    early_cp["worker_continuity_v1"] = admission.to_snapshot(
                        self.config.redact_secrets
                    )
                    early_cp["verification"] = {
                        "status": early_outcome.verification,
                        "issues": [
                            redact_and_clip(reason, self.config.redact_secrets, limit=240)
                        ]
                        if reason
                        else [],
                        "rounds": [],
                    }
                    done_early = await _update_task_fenced(
                        task_id,
                        status=early_outcome.task_status,
                        progress_pct=early_outcome.progress_pct,
                        current_step=early_outcome.current_step,
                        result_summary=early_summary[:600],
                        error_message=early_outcome.error_message,
                        checkpoint=early_cp,
                        artifact_path=early_artifact,
                        bundle_path=str(Path(early_artifact).parent),
                        result_files=[early_artifact],
                        last_heartbeat_at=time.time(),
                        finished_at=time.time(),
                    )
                    if done_early is None and exec_lease_lost:
                        worker_outcome = "cancelled"
                        worker_handle = None
                        return
                    if done_early is not None:
                        terminal_committed = True
                        committed_terminal_status = str(done_early.status)
                        try:
                            await self._emit_status(done_early)
                        except Exception:
                            pass
                    worker_outcome = "error"
                    if ticket_store is not None and ticket_store.get_ticket(task_id) is not None:
                        try:
                            ticket_store.update_ticket_status(
                                task_id, "failed", reason=stop_reason
                            )
                        except Exception:
                            pass
                    try:
                        await self._archive_work_history(
                            record, early_summary, [], status="error"
                        )
                    except Exception:
                        pass
                    finish_trace_span(
                        self.config,
                        worker_handle,
                        outcome="error",
                        summary=early_outcome.current_step,
                        output_preview=redact_and_clip(
                            early_summary, self.config.redact_secrets, limit=400
                        ),
                        metrics={
                            "trace_id": trace_id,
                            "stop_reason": stop_reason,
                            "outcome_kind": early_outcome.kind,
                        },
                    )
                    worker_handle = None

                if not admission.allow_execution:
                    await _abort_before_execution(
                        stop_reason=admission.stop_reason or "handoff_rejected",
                        reason=admission.reason or "交接校验未通过，已拒绝执行",
                        defer_without_fail=admission.defer_without_terminal_fail,
                    )
                    return

                if admission.extensions_passthrough:
                    checkpoint["handoff_extensions_passthrough"] = copy.deepcopy(
                        admission.extensions_passthrough
                    )

                # W8.1 (A3): Bind remaining handoff budget strictly BEFORE TaskBudgetManager restore.
                handoff_budget: HandoffBudgetResult = resolve_handoff_budget_bounds(
                    admission=admission,
                    mandate=mandate,
                    max_steps=max_steps,
                    timeout_sec=timeout_sec,
                    checkpoint=checkpoint,
                )
                if not handoff_budget.valid:
                    await _abort_before_execution(
                        stop_reason="handoff_budget_invalid",
                        reason=handoff_budget.invalid_reason or "交接预算参数非法，已拒绝执行",
                    )
                    return
                if handoff_budget.has_handoff_budget:
                    mandate.max_cost_cny = handoff_budget.effective_max_cost_cny
                    mandate.max_steps = max(1, handoff_budget.effective_max_steps)
                    mandate.max_wall_seconds = max(1, handoff_budget.effective_timeout_sec)
                    max_steps = max(1, handoff_budget.effective_max_steps)
                    timeout_sec = max(1, handoff_budget.effective_timeout_sec)
                    record.mandate = mandate.to_dict()
                    if handoff_budget.baseline_record is not None:
                        checkpoint["handoff_budget_baseline_v1"] = dict(
                            handoff_budget.baseline_record
                        )
                    budget_manager = TaskBudgetManager(
                        mandate=mandate,
                        max_steps=max_steps,
                        timeout_sec=timeout_sec,
                        monotonic_fn=getattr(self, "_monotonic_clock", time.monotonic),
                    )
                    if handoff_budget.explicit_zero_steps:
                        budget_manager.max_steps = 0
                        budget_manager._base_max_steps = 0
                    if handoff_budget.explicit_zero_wall:
                        budget_manager.max_wall_seconds = 0.0
                        budget_manager._base_max_wall_seconds = 0.0

                if ticket_store is not None and git_engine is not None:
                    tkt = ticket_store.get_ticket(task_id)
                    if tkt is not None and tkt.repo_root:
                        worktree_handle = await git_engine.create_worktree(
                            Path(tkt.repo_root),
                            task_id,
                            trace_context=_trace_context(),
                        )
                        tkt.worktree_path = str(worktree_handle.worktree_path)
                        tkt.branch_name = worktree_handle.branch_name
                        tkt.base_commit = worktree_handle.base_commit
                        tkt.is_git_backed = worktree_handle.is_git_backed
                        tkt.status = "running"
                        ticket_store.save_ticket(tkt)
                        if str(worktree_handle.worktree_path) not in mandate.writable_paths:
                            mandate.writable_paths.append(str(worktree_handle.worktree_path))
                        cp_init = dict(record.checkpoint or {})
                        cp_init["worktree_path"] = str(worktree_handle.worktree_path)
                        cp_init["branch_name"] = worktree_handle.branch_name
                        record.checkpoint = cp_init

                lock_keys = mandate.resource_keys()
                for key in lock_keys:
                    acquired = False
                    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
                    waited = 0.0
                    while not acquired:
                        acquired = await self.backend.acquire_resource_lock(
                            key, task_id, mode="exclusive",
                            lease_seconds=_LOCK_LEASE_SECONDS,
                        )
                        if acquired:
                            break
                        if cancel_ev.is_set():
                            raise asyncio.CancelledError("Task cancelled while waiting for lock")
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        waited += min(_LOCK_RETRY_SECONDS, remaining)
                        await _update_task_fenced(
                            task_id,
                            status="queued",
                            current_step=f"等待资源锁 {key}（已等待 {int(waited)} 秒）…",
                        )
                        await asyncio.sleep(min(_LOCK_RETRY_SECONDS, remaining))
                    if not acquired:
                        raise RuntimeError(
                            f"等待资源锁超时（{int(_LOCK_WAIT_SECONDS)} 秒）: {key}"
                        )
                    held_locks.append(key)

                # W6.1a / W6.1b: Start unified monotonic clock from execution grant
                # and restore prior usage/steps/elapsed BEFORE context/planning calls!
                budget_manager.start_execution_clock()
                restored_historical_usages = budget_manager.restore_from_checkpoint(
                    checkpoint, usage_collector=usages
                )
                max_steps = budget_manager.max_steps
                timeout_sec = int(budget_manager.max_wall_seconds)
                if handoff_budget.has_handoff_budget:
                    if handoff_budget.explicit_zero_cost and not has_effective_positive_grant(
                        budget_manager, "cost"
                    ):
                        await _abort_before_execution(
                            stop_reason="budget_exceeded",
                            reason="交接剩余费用预算为 0 且未获得新增费用授权，已停止执行",
                        )
                        return
                    if handoff_budget.explicit_zero_steps and not has_effective_positive_grant(
                        budget_manager, "steps"
                    ):
                        await _abort_before_execution(
                            stop_reason="max_steps",
                            reason="交接剩余步数为 0 且未获得新增步数授权，已停止执行",
                        )
                        return
                    if handoff_budget.explicit_zero_wall and not has_effective_positive_grant(
                        budget_manager, "wall"
                    ):
                        await _abort_before_execution(
                            stop_reason="timeout",
                            reason="交接剩余时长为 0 且未获得新增时长授权，已停止执行",
                        )
                        return

                prep_rec = await _update_task_fenced(
                    task_id,
                    status="running",
                    progress_pct=5,
                    current_step="正在召回相关记忆、技能与近期任务…",
                    started_at=time.time(),
                )
                if prep_rec is None and exec_lease_lost:
                    worker_outcome = "cancelled"
                    return
                if prep_rec is not None:
                    await self._emit_status(prep_rec)

                skill_visibility = (
                    profile_projection.skill_visibility
                    if profile_projection is not None
                    else "inherit"
                )
                pinned_skill_ids = (
                    profile_projection.pinned_skill_ids
                    if profile_projection is not None
                    else None
                )
                if harness_policy == "lean":
                    skill_visibility = "strict"
                    pinned_skill_ids = []
                raw_selected_skill_ids = [
                    str(item) for item in (checkpoint.get("selected_skill_ids") or [])
                    if str(item).strip()
                ]
                revoked_skill_ids = [
                    str(item) for item in (checkpoint.get("revoked_skill_ids") or [])
                    if str(item).strip()
                ]
                selected_skill_ids, dropped_selected_skills, current_skill_versions = (
                    filter_currently_authorized_skills(
                        raw_selected_skill_ids,
                        skill_manager=getattr(self, "skill_manager", None),
                        external_skill_store=getattr(self, "external_skill_store", None),
                        client_skill_catalog=getattr(self, "client_skill_catalog", None),
                        revoked_skill_ids=revoked_skill_ids,
                        allowed_skill_tags=(
                            profile_projection.allowed_skill_tags
                            if profile_projection is not None
                            else None
                        ),
                    )
                )
                if harness_policy == "lean":
                    selected_skill_ids = []
                ctx_decision_router = getattr(self, "decision_router", None)
                if ctx_decision_router is not None and (
                    budget_manager.mode == "adaptive" or handoff_budget.has_handoff_budget
                ):
                    from brain.worker_stages.verify import _decision_router_budget_rejection

                    if _decision_router_budget_rejection(
                        mandate, usages, ctx_decision_router, llm_router=self.llm_router
                    ) or budget_manager.budget_rejection(
                        profile=getattr(ctx_decision_router, "profile", None)
                    ):
                        ctx_decision_router = None
                context_bundle = await build_worker_context(
                    goal_prompt=record.goal_prompt,
                    backend=self.backend,
                    memory_retriever=getattr(self, "memory_retriever", None),
                    skill_manager=getattr(self, "skill_manager", None),
                    context_builder=getattr(self, "context_builder", None),
                    current_turn_id=task_id,
                    allowed_packs=mandate.allowed_packs or None,
                    recall_min_score=float(
                        getattr(self.config.memory, "recall_min_score", 0.0)
                    ),
                    decision_router=ctx_decision_router,
                    recall_min_noul=self.config.decision.recall_min_noul,
                    wiki_store=getattr(self, "wiki_store", None),
                    wiki_min_noul=self.config.wiki.read_min_noul,
                    external_skill_store=getattr(
                        self, "external_skill_store", None
                    ),
                    skill_visibility=skill_visibility,
                    allowed_skill_tags=(
                        profile_projection.allowed_skill_tags
                        if profile_projection is not None
                        else None
                    ),
                    pinned_skill_ids=pinned_skill_ids,
                    selected_skill_ids=selected_skill_ids,
                    client_skill_catalog=getattr(self, "client_skill_catalog", None),
                )
                if context_bundle.decision_usages:
                    newly_ctx_usages = budget_manager.record_usages(
                        context_bundle.decision_usages,
                        slot="decision",
                        profile=getattr(ctx_decision_router, "profile", None),
                        usage_collector=usages,
                    )
                    if newly_ctx_usages:
                        await self._record_bg_usage(
                            record.source_session_id,
                            task_id,
                            newly_ctx_usages,
                            slot="decision",
                        )
                        budget_manager.mark_persisted(newly_ctx_usages)
                injected_skill_ids = list(context_bundle.injected_skill_ids)
                injected_external_ids = list(
                    context_bundle.injected_external_skill_ids
                )
                context_checkpoint = dict(record.checkpoint or {})
                if "handoff_budget_baseline_v1" in checkpoint:
                    context_checkpoint["handoff_budget_baseline_v1"] = dict(
                        checkpoint["handoff_budget_baseline_v1"]
                    )
                if "handoff_extensions_passthrough" in checkpoint:
                    context_checkpoint["handoff_extensions_passthrough"] = copy.deepcopy(
                        checkpoint["handoff_extensions_passthrough"]
                    )
                plugin_scope = None
                revoked_plugins = {
                    str(item).strip()
                    for item in (context_checkpoint.get("revoked_plugins") or ())
                    if str(item).strip()
                }
                # W8.2 (A4): Prefer live plugin_kernel resolution over stale checkpoint snapshot
                # so revoked/disabled plugins cannot survive across resume or handoff.
                if getattr(self, "plugin_kernel", None) is not None:
                    resolver = getattr(self.plugin_kernel, "resolve_worker_scope", None)
                    if callable(resolver):
                        plugin_scope = resolver(
                            worker_slug=str(
                                (record.checkpoint or {}).get("worker_slug")
                                or (worker_spec.slug if worker_spec is not None else "general")
                            ),
                            mandate=mandate,
                            worker_spec=worker_spec,
                        )
                raw_plugin_scope = context_checkpoint.get("plugin_scope")
                if plugin_scope is None and raw_plugin_scope:
                    try:
                        from brain.plugins.scope import deserialize_scope_set

                        plugin_scope = deserialize_scope_set(raw_plugin_scope)
                    except Exception:
                        plugin_scope = None
                if plugin_scope is not None and (revoked_plugins or getattr(mandate, "allowed_plugins", None)):
                    allowed_plg_set = {
                        str(p).strip()
                        for p in (getattr(mandate, "allowed_plugins", ()) or ())
                        if str(p).strip()
                    }
                    scopes_seq = (
                        (plugin_scope,)
                        if hasattr(plugin_scope, "plugin_id") or hasattr(plugin_scope, "for_context")
                        else (tuple(plugin_scope) if isinstance(plugin_scope, (list, tuple, set)) else ())
                    )
                    if scopes_seq:
                        filtered_scopes = []
                        for sc in scopes_seq:
                            pid = str(getattr(sc, "plugin_id", "") or getattr(sc, "id", "") or "").strip()
                            if pid and pid in revoked_plugins:
                                continue
                            if pid and allowed_plg_set and pid not in allowed_plg_set:
                                continue
                            filtered_scopes.append(sc)
                        plugin_scope = tuple(filtered_scopes)
                if str(getattr(mandate, "origin", "") or "").startswith("event_trigger") and plugin_scope is not None:
                    scopes = (plugin_scope,) if hasattr(plugin_scope, "for_context") else tuple(plugin_scope)
                    restricted: list[Any] = []
                    for scope in scopes:
                        from brain.plugins.scope import PluginScopeOverlay

                        narrowed = scope.for_context(
                            PluginScopeOverlay(
                                allowed_plugins=tuple(sorted(getattr(mandate, "allowed_plugins", ()) or ()))
                            ),
                            origin=str(getattr(mandate, "origin", "") or "event_trigger"),
                        )
                        if narrowed is not None:
                            restricted.append(narrowed)
                    plugin_scope = tuple(restricted)
                if profile_projection is not None:
                    context_checkpoint["worker_profile"] = (
                        profile_projection.to_checkpoint()
                    )
                    context_checkpoint["effective_mandate"] = mandate.to_dict()
                else:
                    context_checkpoint.pop("worker_profile", None)
                    context_checkpoint.pop("effective_mandate", None)
                if injected_skill_ids:
                    context_checkpoint["injected_skill_ids"] = injected_skill_ids
                if injected_external_ids:
                    context_checkpoint["injected_external_skill_ids"] = (
                        injected_external_ids
                    )
                if context_bundle.injected_client_skill_ids:
                    context_checkpoint["injected_client_skill_ids"] = list(
                        context_bundle.injected_client_skill_ids
                    )
                record.checkpoint = context_checkpoint
                checkpoint = dict(context_checkpoint)

                async def _checkpoint_with(patch: Dict[str, Any]) -> Dict[str, Any]:
                    """Merge checkpoint telemetry against the latest DB row.

                    Plan updates and Wiki archiving also write checkpoints; a
                    stale in-memory base would otherwise roll them back.
                    """
                    latest = await self.backend.get_background_task(task_id)
                    base = dict(
                        (latest.checkpoint if latest is not None else None)
                        or context_checkpoint
                        or {}
                    )
                    base.update(patch)
                    context_checkpoint.update(base)
                    record.checkpoint = base
                    return base

                _checkpoint_with_ref = _checkpoint_with

                plan = WorkerPlan.from_dict(context_checkpoint.get("plan"))
                resumed_with_plan = plan is not None
                should_plan = (
                    plan is None
                    and self.config.background_tasks.plan_enabled
                    and max_steps >= 6
                    and not self._worker_is_mock()
                )
                if should_plan and (
                    budget_manager.mode == "adaptive" or handoff_budget.has_handoff_budget
                ):
                    plan_prof_obj = None
                    try:
                        plan_prof_obj = self.llm_router.get_profile(
                            self._resolve_worker_phase_profile("plan")
                        )
                    except Exception:
                        plan_prof_obj = None
                    if budget_manager.budget_rejection(profile=plan_prof_obj):
                        should_plan = False
                if should_plan:
                    if not await _ensure_exec_lease_active():
                        worker_outcome = "cancelled"
                        return
                    planning_rec = await _update_task_fenced(
                        task_id,
                        status="planning",
                        progress_pct=7,
                        current_step="正在制定执行计划…",
                    )
                    if planning_rec is None and exec_lease_lost:
                        worker_outcome = "cancelled"
                        return
                    if planning_rec is not None:
                        await self._emit_status(planning_rec)
                    plan_timeout_override = (
                        budget_manager.remaining_wall_sec()
                        if budget_manager.mode == "adaptive"
                        else None
                    )
                    # A2 / P0-4: Ensure planning also receives complete handoff constraints & pending items.
                    plan_context_text = context_bundle.text
                    if admission.is_handoff or admission.inherited_receipts or admission.has_receipt_lookup_errors:
                        from brain.context_budget import resolve_worker_context_budget

                        plan_prof_for_budget = None
                        try:
                            plan_prof_for_budget = self.llm_router.get_profile(
                                self._resolve_worker_phase_profile("plan")
                            )
                        except Exception:
                            plan_prof_for_budget = None
                        plan_ctx_budget = resolve_worker_context_budget(
                            profile=plan_prof_for_budget,
                            config=self.config,
                        )
                        plan_cont_bundle = build_handoff_continuity_prompt(
                            admission=admission,
                            receipts=admission.inherited_receipts,
                            allowed_roots=mandate.writable_paths,
                            redactor=self.config.redact_secrets,
                            max_tokens=max(512, int(plan_ctx_budget.effective_limit * 0.25)),
                        )
                        if plan_cont_bundle.text:
                            plan_context_text = (
                                f"{plan_context_text}\n\n{plan_cont_bundle.text}"
                                if plan_context_text
                                else plan_cont_bundle.text
                            )
                    plan, planner_usage = await self._create_worker_plan(
                        record,
                        plan_context_text,
                        max_steps=max_steps,
                        usages=usages,
                        mandate=mandate,
                        timeout_sec_override=plan_timeout_override,
                    )
                    if plan is not None:
                        context_checkpoint["plan"] = plan.to_dict()
                        record.checkpoint = context_checkpoint
                        phase_routing_used = True
                    if planner_usage is not None:
                        added_plan = budget_manager.record_usage(
                            planner_usage,
                            slot="worker_plan",
                            profile=self.llm_router.get_profile(
                                self._resolve_worker_phase_profile("plan")
                            ),
                            usage_collector=usages,
                        )
                        if added_plan:
                            planner_usages.append(planner_usage)
                            await self._record_bg_usage(
                                record.source_session_id,
                                task_id,
                                [planner_usage],
                                slot="worker_plan",
                            )
                            budget_manager.mark_persisted([planner_usage])
                elif plan is not None:
                    phase_routing_used = True
                if phase_routing_used and usage_slot == "worker":
                    exec_usage_slot = "worker_exec"

                started_pct = max(int(record.progress_pct or 0), 10)
                started_now = time.time()
                record.started_at = started_now
                start_patch = {}
                if plan is not None and not resumed_with_plan:
                    start_patch["plan"] = plan.to_dict()
                    route = context_checkpoint.get("routing_v1") or {}
                    if route.get("planning_roles") and route.get("task_id") == task_id:
                        from brain.workers.team import adopt_plan
                        try:
                            start_patch["routing_v1"] = adopt_plan(
                                route, plan.proposed_subtasks, self.worker_spec_store, self.config.redact_secrets
                            )
                        except (ValueError, TypeError, KeyError) as conflict:
                            # One bounded repair before any branch has run. Retain the original
                            # milestones and acceptance criteria even if a replacement is offered.
                            start_patch["routing_v1"] = dict(route, source="invalid_proposal")
                            profile = self.llm_router.get_profile(self._resolve_worker_phase_profile("plan"))
                            if (budget_manager.remaining_steps() >= 6 and not cancel_ev.is_set()
                                    and not budget_manager.budget_rejection(profile=profile, min_wall_sec=5)
                                    and await _ensure_exec_lease_active()):
                                budget_manager.record_step_used()
                                amended, usage = await self._create_worker_plan(
                                    record,
                                    "上次分工未通过校验，请重新安排。无依赖分支必须使用不同 worker_slug。"
                                    + self.config.redact_secrets(str(conflict))[:160],
                                    max_steps=max_steps, usages=usages, mandate=mandate,
                                    timeout_sec_override=min(30, budget_manager.remaining_wall_sec()),
                                )
                                if usage and budget_manager.record_usage(
                                    usage, slot="worker_replan", profile=profile, usage_collector=usages
                                ):
                                    await self._record_bg_usage(record.source_session_id, task_id,
                                                                [usage], slot="worker_replan")
                                    budget_manager.mark_persisted([usage])
                                if amended and amended.proposed_subtasks:
                                    try:
                                        repaired = adopt_plan(route, amended.proposed_subtasks,
                                                              self.worker_spec_store, self.config.redact_secrets)
                                        start_patch["routing_v1"] = dict(repaired, source="replanned")
                                    except (ValueError, TypeError, KeyError):
                                        pass
                started_cp = await _checkpoint_with(start_patch)
                started_rec = await _update_task_fenced(
                    task_id,
                    status="running",
                    progress_pct=started_pct,
                    current_step=(
                        plan.progress_label()
                        if plan is not None
                        else "正在后台分析与调用工具…"
                    ),
                    checkpoint=started_cp,
                    started_at=started_now,
                )
                if started_rec is None and exec_lease_lost:
                    worker_outcome = "cancelled"
                    return
                if (start_patch.get("routing_v1") or {}).get("team") and (
                    started_rec is None or (started_rec.checkpoint or {}).get("routing_v1") != start_patch["routing_v1"]
                ):
                    raise RuntimeError("分工计划未获持久化确认")
                if started_rec is not None:
                    record.progress_pct = started_rec.progress_pct
                    record.started_at = started_rec.started_at or started_now
                    await self._emit_status(started_rec)

                profile_name = (
                    worker_spec.model.profile_name
                    if worker_spec is not None and worker_spec.model.profile_name
                    else self._resolve_bg_profile_name()
                )
                model_policy = WorkerModelPolicy(
                    config=self.config,
                    llm_router=self.llm_router,
                    mandate=mandate,
                    initial_profile_name=profile_name,
                    worker_spec=worker_spec,
                    checkpoint=context_checkpoint,
                    privacy_local_only=bool(
                        context_checkpoint.get("privacy_local_only")
                    ),
                    redactor=self.config.redact_secrets,
                )
                observation_store = ObservationStore(
                    root_dir=self.artifact_dir / task_id / "observations",
                    redactor=self.config.redact_secrets,
                )
                raw_mandate_dict = record.mandate if isinstance(record.mandate, dict) else {}
                explicit_empty_packs = bool(
                    raw_mandate_dict.get("explicit_empty_packs") is True
                    or raw_mandate_dict.get("strict_packs") is True
                    or (
                        mandate.origin in ("router_dispatch", "router_escalated")
                        and "allowed_packs" in raw_mandate_dict
                        and isinstance(raw_mandate_dict.get("allowed_packs"), list)
                        and len(raw_mandate_dict.get("allowed_packs") or []) == 0
                    )
                )
                strict_packs = (
                    profile_projection is not None
                    or worker_spec is not None
                    or mandate.reasoning_only
                    or explicit_empty_packs
                    or str(getattr(mandate, "origin", "") or "").startswith("event_trigger")
                )
                sub_registry = assemble_worker_registry(
                    sub_registry=self._build_sub_registry(
                        record,
                        mandate=mandate,
                        strict_packs=strict_packs,
                    ),
                    full_registry=self.tool_registry,
                    mandate=mandate,
                    config=self.config,
                    profile_name=profile_name,
                    plan_enabled=bool(self.config.background_tasks.plan_enabled),
                    profile_projection=profile_projection,
                    worker_spec=worker_spec,
                    worktree_path=(
                        str(worktree_handle.worktree_path)
                        if worktree_handle is not None
                        else None
                    ),
                    observation_store=observation_store,
                    result_cache=getattr(self, "tool_result_cache", None),
                )
                pre_lean_names = {tool.name for tool in sub_registry.list_tools()}
                if harness_policy == "lean":
                    apply_lean_tool_policy(sub_registry, mandate.allowed_packs)
                post_lean_names = {tool.name for tool in sub_registry.list_tools()}
                lean_removed = sorted(pre_lean_names - post_lean_names)
                cap_resolution = resolve_task_capabilities(
                    full_registry=self.tool_registry,
                    mandate=mandate,
                    raw_mandate=raw_mandate_dict,
                    worker_spec=worker_spec,
                    profile_projection=profile_projection,
                    mode="production",
                    strict_packs=strict_packs,
                    has_host_callback=(getattr(self, "on_host_capability", None) is not None),
                    has_surface_callback=(getattr(self, "on_surface_action", None) is not None),
                    has_approval_callback=(getattr(self, "on_request_approval", None) is not None),
                    has_ask_user_callback=(getattr(self, "on_ask_user", None) is not None),
                    client_skill_catalog=getattr(self, "client_skill_catalog", None),
                    harness_policy=harness_policy,
                    pre_assembled_registry=sub_registry,
                )
                sub_registry = cap_resolution.registry
                post_audit_names = {tool.name for tool in sub_registry.list_tools()}
                cap_snapshot = cap_resolution.to_snapshot(
                    redactor=self.config.redact_secrets
                )
                await _checkpoint_with(
                    {
                        "harness_visible_tools": sorted(post_audit_names),
                        "harness_active_tools": sorted(
                            tool.name for tool in sub_registry.list_active_tools()
                        ),
                        "harness_deferred_tools": sorted(
                            tool.name for tool in sub_registry.list_deferred_tools()
                        ),
                        "harness_lean_removed_tools": lean_removed,
                        "worker_capabilities_v1": cap_snapshot,
                    }
                )
                await _update_task_fenced(
                    task_id,
                    checkpoint=context_checkpoint,
                    last_heartbeat_at=time.time(),
                )
                if exec_lease_lost:
                    worker_outcome = "cancelled"
                    return
                checkpoint = dict(context_checkpoint)

                step_profile_log: List[Dict[str, Any]] = []
                consumed_profile_log_indices: set[int] = set()

                def _profile_for_step(step_idx: int) -> Optional[str]:
                    if watchdog_replan_step["value"] == step_idx:
                        chosen = self._resolve_worker_phase_profile("replan")
                    elif model_policy is not None and model_policy.mode == "adaptive":
                        chosen = model_policy.active_profile_name
                    else:
                        chosen = profile_name
                    step_profile_log.append(
                        {
                            "step": int(step_idx),
                            "profile_ref": chosen,
                            "usage_idx_before": len(usages),
                        }
                    )
                    return chosen

                def _match_step_profile(usage_obj: LLMUsage) -> tuple[int, Optional[str]]:
                    pos = -1
                    for idx_pos, existing in enumerate(usages):
                        if existing is usage_obj:
                            pos = idx_pos
                            break
                    best_i = -1
                    if pos >= 0:
                        for i_log, entry in enumerate(step_profile_log):
                            if i_log in consumed_profile_log_indices:
                                continue
                            if entry["usage_idx_before"] == pos:
                                best_i = i_log
                                break
                        if best_i < 0:
                            for i_log, entry in enumerate(step_profile_log):
                                if i_log in consumed_profile_log_indices:
                                    continue
                                if entry["usage_idx_before"] <= pos:
                                    best_i = i_log
                    elif step_profile_log:
                        for i_log in range(len(step_profile_log)):
                            if i_log not in consumed_profile_log_indices:
                                best_i = i_log
                                break
                    if best_i >= 0:
                        consumed_profile_log_indices.add(best_i)
                        matched = step_profile_log[best_i]
                        return int(matched["step"]), matched["profile_ref"]
                    fallback_prof = (
                        model_policy.active_profile_name
                        if model_policy is not None and model_policy.mode == "adaptive"
                        else profile_name
                    )
                    return int(live_exec_state.get("step") or 1), fallback_prof

                usage_phase_by_id: Dict[int, str] = {}

                async def _sync_and_flush_exec_usages(
                    extra_usages: Sequence[LLMUsage] = (),
                    *,
                    persist: bool = True,
                ) -> List[LLMUsage]:
                    in_rework = bool(progress_state.get("in_rework"))
                    active_phase = "rework" if in_rework else "execute"
                    rework_slot_name = (
                        "worker_rework"
                        if budget_manager.mode == "adaptive"
                        else "worker_plan"
                    )
                    active_slot = rework_slot_name if in_rework else exec_usage_slot
                    combined: List[LLMUsage] = list(usages)
                    for extra_u in extra_usages or ():
                        if not any(existing is extra_u for existing in combined):
                            combined.append(extra_u)
                    for u_item in combined:
                        if u_item is None:
                            continue
                        if id(u_item) in budget_manager._seen_usage_ids:
                            continue
                        u_step, u_prof_ref = _match_step_profile(u_item)
                        u_prof = None
                        try:
                            u_prof = self.llm_router.get_profile(u_prof_ref)
                        except Exception:
                            u_prof = None
                        if budget_manager.record_usage(
                            u_item,
                            slot=active_slot,
                            profile=u_prof,
                            usage_collector=usages,
                        ):
                            usage_phase_by_id[id(u_item)] = active_phase
                            if model_policy is not None:
                                model_policy.record_actual_usage(
                                    phase=active_phase,
                                    step=u_step,
                                    requested_profile_ref=u_prof_ref,
                                    usage=u_item,
                                )
                    if not persist:
                        return []
                    pending = budget_manager.unpersisted_new_usages()
                    if pending:
                        grouped: Dict[str, List[LLMUsage]] = {}
                        for p_u in pending:
                            p_phase = usage_phase_by_id.get(id(p_u), active_phase)
                            p_slot = (
                                rework_slot_name
                                if p_phase == "rework"
                                else exec_usage_slot
                            )
                            grouped.setdefault(p_slot, []).append(p_u)
                        for p_slot, p_items in grouped.items():
                            await self._record_bg_usage(
                                record.source_session_id,
                                task_id,
                                p_items,
                                slot=p_slot,
                            )
                            budget_manager.mark_persisted(p_items)
                            if p_slot == exec_usage_slot:
                                exec_usages.extend(p_items)
                    return pending

                _flush_exec_usages_ref = _sync_and_flush_exec_usages

                executor = ToolExecutor(
                    self.llm_router,
                    result_cache=getattr(self, "tool_result_cache", None),
                    observation_store=observation_store,
                )
                progress_state = {
                    "pct": int(record.progress_pct or started_pct),
                    "step": 0,
                    "in_rework": False,
                }

                async def _on_status(
                    status: str,
                    tool_name: str,
                    label: str,
                    step: Optional[int],
                    limit: Optional[int],
                ) -> None:
                    if step is not None and int(step) > 0:
                        progress_state["step"] = int(step)
                    effective_step = (
                        int(step)
                        if step is not None and int(step) > 0
                        else (int(progress_state["step"]) or None)
                    )
                    lim_val = max(1, limit or max_steps)
                    plan_obj = WorkerPlan.from_dict(
                        (record.checkpoint or {}).get("plan")
                    )
                    prev_pct = max(
                        int(progress_state["pct"]),
                        int(record.progress_pct or 0),
                    )
                    pct = compute_worker_progress_pct(
                        prev_pct=prev_pct,
                        step=effective_step,
                        limit=lim_val,
                        plan=plan_obj,
                        in_rework=bool(progress_state["in_rework"]),
                    )
                    progress_state["pct"] = pct
                    record.progress_pct = pct
                    step_for_label = effective_step or 1
                    display = label or f"执行 {tool_name} ({step_for_label}/{lim_val})"
                    if plan_obj is not None:
                        plan_label = plan_obj.progress_label()
                        if plan_label and not display.startswith("["):
                            display = f"{plan_label} · {display}"
                    sandbox_checkpoint = None
                    if tool_name == "python_sandbox" and not (
                        record.checkpoint or {}
                    ).get("sandbox_used"):
                        sandbox_checkpoint = await _checkpoint_with(
                            {"sandbox_used": True}
                        )
                    upd = await _update_task_fenced(
                        task_id,
                        status="verifying" if progress_state["in_rework"] else "running",
                        progress_pct=pct,
                        current_step=display,
                        checkpoint=sandbox_checkpoint,
                    )
                    if upd is not None:
                        record.progress_pct = max(int(record.progress_pct or 0), upd.progress_pct)
                        progress_state["pct"] = max(int(progress_state["pct"]), upd.progress_pct)
                        await self._emit_status(upd)

                async def _on_approval(
                    tool_name: str,
                    risk_level: RiskLevel,
                    summary: str,
                    details: Dict[str, Any],
                    wait_sec: int,
                ) -> tuple[bool, bool]:
                    if self.on_request_approval is None:
                        return False, False
                    if not await _ensure_exec_lease_active():
                        return False, False
                    wait_rec = await _update_task_fenced(
                        task_id,
                        status="waiting_approval",
                        current_step=f"等待审批：{summary[:60]}",
                    )
                    if wait_rec is None and exec_lease_lost:
                        return False, False
                    if wait_rec is not None:
                        await self._emit_status(wait_rec)
                    approval_handle = _start_span(
                        phase="execute", component="approval",
                        summary=f"等待工具审批 {tool_name}", input_preview=summary,
                    )
                    try:
                        approved, remember = await self.on_request_approval(
                            task_id, tool_name, risk_level, summary, details, wait_sec
                        )
                        finish_trace_span(
                            self.config, approval_handle,
                            outcome="ok" if approved else "denied",
                            summary=f"工具审批 {tool_name} {'通过' if approved else '拒绝或超时'}",
                            input_preview=summary,
                            pitfall_code=None if approved else "APPROVAL_DENIED",
                            metrics={"remember_for_session": remember},
                        )
                        return approved, remember
                    except BaseException as exc:
                        finish_trace_span(
                            self.config, approval_handle, outcome="denied",
                            summary=f"工具审批 {tool_name} 异常", input_preview=summary,
                            output_preview=f"{type(exc).__name__}: {exc}",
                            pitfall_code="APPROVAL_DENIED",
                        )
                        raise
                    finally:
                        if not exec_lease_lost and await _ensure_exec_lease_active():
                            cur = await self.backend.get_background_task(task_id)
                            if cur is not None and cur.status == "waiting_approval":
                                resumed = await _update_task_fenced(
                                    task_id,
                                    status="running",
                                    current_step=f"已收到审批响应，继续执行 {tool_name}…",
                                )
                                if resumed is not None:
                                    await self._emit_status(resumed)

                async def _on_ask_user(
                    question: str,
                    options: List[str],
                    wait_sec: int,
                ) -> Optional[str]:
                    if self.on_ask_user is None:
                        return None
                    if not await _ensure_exec_lease_active():
                        return None
                    wait_rec = await _update_task_fenced(
                        task_id,
                        status="waiting_input",
                        current_step=f"等待澄清：{question[:60]}",
                    )
                    if wait_rec is None and exec_lease_lost:
                        return None
                    if wait_rec is not None:
                        await self._emit_status(wait_rec)
                    try:
                        return await self.on_ask_user(task_id, question, options, wait_sec)
                    finally:
                        if not exec_lease_lost and await _ensure_exec_lease_active():
                            cur = await self.backend.get_background_task(task_id)
                            if cur is not None and cur.status == "waiting_input":
                                resumed = await _update_task_fenced(
                                    task_id,
                                    status="running",
                                    current_step="已收到用户答复，继续执行…",
                                )
                                if resumed is not None:
                                    await self._emit_status(resumed)

                class _ModelPolicyStop(Exception):
                    def __init__(self, *, reason: str, step: int, explanation: str) -> None:
                        super().__init__(explanation)
                        self.reason = reason
                        self.step = step
                        self.explanation = explanation

                # "Remember for this session" is scoped to this one background
                # task; it must never auto-approve a CONFIRM tool in another task.
                task_approved_tools: set[str] = set()
                # P0-1 (R2): Resolve atomic (scope_ref, scope_version) from a single trusted source,
                # preserving validated user scope updates across restarts.
                init_scope_ref, init_scope_ver, validated_scope_chain = resolve_authoritative_scope(
                    admission,
                    context_checkpoint,
                    task_id=task_id,
                )
                active_scope: Dict[str, str] = {
                    "ref": init_scope_ref,
                    "version": init_scope_ver,
                }
                scope_chain_state: Dict[str, Any] = {
                    "record": dict(validated_scope_chain) if validated_scope_chain is not None else None,
                    "base_ref": str(
                        (validated_scope_chain or {}).get("base_scope_ref")
                        or admission.execution_facts.scope_ref
                        or init_scope_ref
                    ).strip(),
                    "base_version": str(
                        (validated_scope_chain or {}).get("base_scope_version")
                        or admission.execution_facts.scope_version
                        or init_scope_ver
                    ).strip(),
                }
                consumed_scope_grant_ids: set[str] = {
                    str(x).strip()
                    for x in (context_checkpoint.get("continuity_consumed_scope_grant_ids") or ())
                    if str(x).strip()
                }
                consumed_inbox_ids: set[str] = {
                    str(x).strip()
                    for x in (context_checkpoint.get("continuity_consumed_inbox_ids") or ())
                    if str(x).strip()
                }
                scope_conflict_state: Dict[str, bool] = {
                    "pending": bool(context_checkpoint.get("scope_conflict_pending") is True),
                    "resolved_by_auth": False,
                }
                from brain.autonomy_flags import durable_hub_turn_mode

                continuity_guard: Optional[WorkerContinuitySideEffectGuard] = (
                    WorkerContinuitySideEffectGuard(
                        memory=self.backend,
                        task_id=task_id,
                        origin_turn_id=origin_turn_id,
                        initial_receipts=admission.inherited_receipts,
                        scope_ref=active_scope["ref"],
                        active_executor="background",
                        failed_lookup_turn_ids=[
                            str(e.get("turn_id") or "")
                            for e in admission.receipt_lookup_errors
                            if str(e.get("turn_id") or "").strip()
                        ],
                        scope_conflict_locked=scope_conflict_state["pending"],
                        exec_owner_id=exec_lease_owner,
                        exec_epoch=exec_lease_epoch if exec_lease_held else None,
                        check_lease_fn=_ensure_exec_lease_active if exec_lease_held else None,
                    )
                    if (
                        admission.is_handoff
                        or admission.inherited_receipts
                        or admission.has_receipt_lookup_errors
                        or scope_conflict_state["pending"]
                        or durable_hub_turn_mode() == "on"
                        or context_checkpoint.get("enable_side_effect_guard") is True
                    )
                    else None
                )
                _continuity_guard_ref[0] = continuity_guard
                # Watchdog nudge switches exactly the next LLM round to the
                # planner/replan route, then execution returns to the worker.
                watchdog_replan_step = {"value": 0}
                last_route_eval_sig = {"value": ""}
                last_stagnation_hint_sig = {"value": ""}
                live_exec_state: Dict[str, Any] = {"step": 1, "messages": []}
                progress_tracker = WorkerProgressTracker.from_checkpoint(
                    context_checkpoint,
                    original_goal=admission.trusted_goal_prompt or record.goal_prompt,
                    allowed_roots=mandate.writable_paths,
                )
                if admission.has_receipt_lookup_errors:
                    progress_tracker.add_gap(
                        code="receipt_lookup_unavailable",
                        summary="写入回执账本查询暂时失败，已暂停写操作；请先只读核实，恢复账本核验前不可完成",
                        target_ref=origin_turn_id or task_id,
                        redactor=self.config.redact_secrets,
                    )
                if scope_conflict_state["pending"]:
                    progress_tracker.add_gap(
                        code="scope_conflict_pending",
                        summary="存在未确认的目标范围冲突，已暂停写操作；请确认目标范围后再继续交付",
                        target_ref=active_scope["ref"] or task_id,
                        redactor=self.config.redact_secrets,
                    )
                for inh_rec in admission.inherited_receipts:
                    rec_st = str(inh_rec.get("status") or "")
                    rec_tn = str(inh_rec.get("tool_name") or "write")
                    rec_op = str(inh_rec.get("op_id") or "")
                    rec_ref = str(inh_rec.get("result_ref") or "")
                    if rec_st == "succeeded":
                        key_w = rec_op or f"{rec_tn}:{rec_ref}"
                        if key_w and key_w not in progress_tracker._confirmed_write_keys:
                            progress_tracker._confirmed_write_keys.add(key_w)
                            progress_tracker.confirmed_writes.append(
                                {
                                    "key": key_w,
                                    "tool": rec_tn,
                                    "step": 0,
                                    "summary": redact_and_clip(
                                        str(inh_rec.get("result_summary") or rec_ref or "已提交回执"),
                                        self.config.redact_secrets,
                                        limit=120,
                                    ),
                                }
                            )
                    elif rec_st in ("prepared", "uncertain"):
                        progress_tracker.add_gap(
                            code=f"uncertain_write:{rec_op or rec_tn}",
                            summary=f"操作 {rec_tn} 结果不明，待只读核实或确认",
                            target_ref=rec_ref or rec_tn,
                            redactor=self.config.redact_secrets,
                        )

                def _build_routing_evidence_summary(
                    *,
                    plan_obj: Any,
                    inbox_items: Sequence[Any],
                    review_reason: str,
                ) -> str:
                    parts: List[str] = [f"completed_steps={len(trace_steps)}"]
                    if plan_obj is not None:
                        p_label = plan_obj.progress_label()
                        if p_label:
                            parts.append(f"plan={p_label}")
                    recent_steps = trace_steps[-3:]
                    if recent_steps:
                        step_briefs = []
                        for st in recent_steps:
                            s_name = str(getattr(st, "tool_name", "") or "tool")
                            s_status = str(getattr(st, "status", "") or "unknown")
                            s_sum = redact_and_clip(
                                str(getattr(st, "summary", "") or ""),
                                self.config.redact_secrets,
                                limit=100,
                            )
                            step_briefs.append(f"{s_name}:{s_status}({s_sum})")
                        parts.append("recent_steps=" + "; ".join(step_briefs))
                    err_steps = [
                        st
                        for st in trace_steps
                        if str(getattr(st, "status", "") or "") in ("error", "failed", "blocked", "timeout")
                    ]
                    if err_steps:
                        last_err = redact_and_clip(
                            str(getattr(err_steps[-1], "summary", "") or ""),
                            self.config.redact_secrets,
                            limit=140,
                        )
                        parts.append(f"errors={len(err_steps)} latest_error={last_err}")
                    art_files = collect_result_files(trace_steps)
                    if art_files:
                        names = [Path(p).name for p in art_files[:5]]
                        parts.append("artifacts=" + ",".join(names))
                    gaps: List[str] = []
                    if not art_files:
                        gaps.append("no_artifacts_yet")
                    if err_steps:
                        gaps.append("has_tool_errors")
                    if review_reason:
                        gaps.append(review_reason)
                    if gaps:
                        parts.append("gaps=" + ",".join(gaps))
                    if progress_tracker.last_signal is not None:
                        parts.append(
                            f"progress={progress_tracker.last_signal.kind}"
                            f"(new_ev={progress_tracker.last_signal.has_new_evidence})"
                        )
                    if progress_tracker.gaps:
                        parts.append(
                            "open_gaps="
                            + "; ".join(g["summary"] for g in progress_tracker.gaps[:3])
                        )
                    if progress_tracker.conflicts:
                        parts.append(
                            "conflicts="
                            + "; ".join(c["summary"] for c in progress_tracker.conflicts[:2])
                        )
                    if cap_resolution.restricted_tools:
                        parts.append(
                            "restricted="
                            + ",".join(
                                f"{r['tool']}:{r['reason']}"
                                for r in cap_resolution.restricted_tools[:4]
                            )
                        )
                    if inbox_items:
                        notes = [
                            redact_and_clip(
                                f"{getattr(it, 'sender', '')}:{getattr(it, 'content', '')}",
                                self.config.redact_secrets,
                                limit=140,
                            )
                            for it in inbox_items[-2:]
                        ]
                        parts.append("inbox=" + " | ".join(notes))
                    return " ; ".join(parts)

                async def _on_step_start(
                    step_idx: int, working_messages: List[Dict[str, Any]]
                ) -> None:
                    nonlocal continuity_guard
                    # W8.2 (A5): Cancel preemption at every step boundary BEFORE any new model call.
                    if cancel_ev.is_set():
                        if continuity_guard is not None:
                            continuity_guard.revoke_ownership()
                        raise asyncio.CancelledError("Task cancelled at step boundary")
                    cur_live = await self.backend.get_background_task(task_id)
                    if cur_live is not None and cur_live.status == "cancelled":
                        if continuity_guard is not None:
                            continuity_guard.revoke_ownership()
                        raise asyncio.CancelledError("Task cancelled in DB at step boundary")
                    # If watchdog escalated, pause at a clean step boundary
                    # until the user sends a followup. Task wall-clock timeout
                    # still bounds the wait.
                    resume = self._resume_events.get(task_id)
                    if resume is not None and not resume.is_set():
                        if cur_live is not None and cur_live.status == "waiting_input":
                            await resume.wait()
                            if cancel_ev.is_set():
                                raise asyncio.CancelledError("Task cancelled during pause")
                    # W8.2 (A5): Apply live permission revocations & trusted scope updates persisted in DB.
                    live_cp = (
                        dict(cur_live.checkpoint)
                        if cur_live is not None and isinstance(cur_live.checkpoint, dict)
                        else {}
                    )
                    if live_cp:
                        live_revoked_tools = {
                            str(t).strip()
                            for t in (live_cp.get("revoked_tools") or ())
                            if str(t).strip()
                        }
                        if live_revoked_tools:
                            for rt in live_revoked_tools:
                                task_approved_tools.discard(rt)
                                if ctx.allowed_tools is not None:
                                    ctx.allowed_tools.discard(rt)
                                if hasattr(sub_registry, "_tools") and isinstance(
                                    sub_registry._tools, dict
                                ):
                                    sub_registry._tools.pop(rt, None)
                                if hasattr(sub_registry, "_deferred") and isinstance(
                                    sub_registry._deferred, dict
                                ):
                                    sub_registry._deferred.pop(rt, None)
                            working_messages.append(
                                {
                                    "role": "system",
                                    "content": (
                                        "[权限更新] 以下工具已被撤销，不可继续调用："
                                        + ", ".join(sorted(live_revoked_tools))
                                    ),
                                }
                            )
                        scope_update = resolve_scope_change_authorization(
                            live_cp,
                            task_id=task_id,
                            current_scope_ref=active_scope["ref"],
                            current_scope_version=active_scope["version"],
                            consumed_grant_ids=consumed_scope_grant_ids,
                        )
                        if scope_update is not None:
                            new_sref, new_sver = scope_update
                            if new_sref != active_scope["ref"] or (
                                new_sver and new_sver != active_scope["version"]
                            ):
                                raw_grant_obj = live_cp.get("scope_change_authorization")
                                grant_key = (
                                    scope_change_grant_key(raw_grant_obj, task_id=task_id)
                                    if isinstance(raw_grant_obj, dict)
                                    else ""
                                )
                                if grant_key:
                                    consumed_scope_grant_ids.add(grant_key)
                                active_scope["ref"] = new_sref
                                # P0-1: Atomic version update (never keep stale old version on new scope!).
                                active_scope["version"] = new_sver
                                scope_chain_state["record"] = {
                                    "version": 1,
                                    "task_id": task_id,
                                    "approved": True,
                                    "confirmed_by": "user",
                                    "base_scope_ref": scope_chain_state["base_ref"],
                                    "base_scope_version": scope_chain_state["base_version"],
                                    "active_scope_ref": new_sref,
                                    "active_scope_version": new_sver,
                                    "grant_key": grant_key,
                                }
                                context_checkpoint["worker_scope_chain_v1"] = dict(
                                    scope_chain_state["record"]
                                )
                                checkpoint["worker_scope_chain_v1"] = dict(
                                    scope_chain_state["record"]
                                )
                                # Old scope approvals and writes MUST NOT carry over to the new scope.
                                task_approved_tools.clear()
                                scope_conflict_state["pending"] = False
                                scope_conflict_state["resolved_by_auth"] = True
                                context_checkpoint["scope_conflict_pending"] = False
                                checkpoint["scope_conflict_pending"] = False
                                progress_tracker.resolve_gap(code="scope_conflict_pending")
                                if continuity_guard is not None:
                                    continuity_guard.switch_scope(new_sref)
                                    continuity_guard.lock_conflicting_writes(False)
                                working_messages.append(
                                    {
                                        "role": "system",
                                        "content": (
                                            f"[已确认的目标范围变更] 目标已更新为 {new_sref}"
                                            + (f" (version={new_sver})" if new_sver else "")
                                            + "；旧目标的审批与写入成果不再适用于新目标，请按新目标重新确认与执行。"
                                        ),
                                    }
                                )
                        else:
                            live_conflict = bool(live_cp.get("scope_conflict_pending") is True)
                            scope_conflict_state["pending"] = live_conflict
                            if live_conflict:
                                progress_tracker.add_gap(
                                    code="scope_conflict_pending",
                                    summary="存在未确认的目标范围冲突，已暂停写操作；请确认目标范围后再继续交付",
                                    target_ref=active_scope["ref"] or task_id,
                                    redactor=self.config.redact_secrets,
                                )
                            else:
                                progress_tracker.resolve_gap(code="scope_conflict_pending")
                            if live_conflict and continuity_guard is None:
                                continuity_guard = WorkerContinuitySideEffectGuard(
                                    memory=self.backend,
                                    task_id=task_id,
                                    origin_turn_id=origin_turn_id,
                                    scope_ref=active_scope["ref"],
                                    active_executor="background",
                                    scope_conflict_locked=True,
                                )
                                ctx.side_effect_guard = continuity_guard
                                ctx.active_executor = "background"
                            elif continuity_guard is not None:
                                continuity_guard.lock_conflicting_writes(live_conflict)
                        if (
                            continuity_guard is not None
                            and continuity_guard.has_unresolved_receipt_lookup_error
                        ):
                            if await continuity_guard.refresh_failed_receipt_lookups():
                                progress_tracker.resolve_gap(code="receipt_lookup_unavailable")

                    raw_inbox = list(await self.backend.consume_task_inbox(task_id) or ())
                    claim_steers_fn = getattr(self.backend, "claim_pending_steers", None)
                    if callable(claim_steers_fn):
                        for steer_tid in dict.fromkeys(x for x in (origin_turn_id, task_id) if x):
                            try:
                                claimed_steers = await claim_steers_fn(
                                    steer_tid, step_index=step_idx
                                )
                                for st_rec in claimed_steers or ():
                                    raw_inbox.append(st_rec)
                            except Exception:
                                pass
                    inbox, _newly_consumed = dedup_inbox_items(
                        raw_inbox, consumed_ids=consumed_inbox_ids
                    )
                    plan_obj = WorkerPlan.from_dict(
                        (record.checkpoint or {}).get("plan")
                    )
                    if plan_obj is not None:
                        reminder = plan_obj.reminder_text()
                        if reminder:
                            working_messages[:] = [
                                message
                                for message in working_messages
                                if not (
                                    message.get("role") == "system"
                                    and str(message.get("content", "")).startswith(
                                        "[计划提醒]"
                                    )
                                )
                            ]
                            working_messages.append(
                                {"role": "system", "content": reminder}
                            )
                    review_requested = False
                    review_reason = ""
                    for item in inbox:
                        sender_name = str(getattr(item, "sender", "user") or "user")
                        item_content = str(getattr(item, "content", "") or "")
                        if sender_name == "watchdog":
                            watchdog_replan_step["value"] = step_idx
                            review_requested = True
                            review_reason = "watchdog_review_requested"
                        else:
                            progress_tracker.record_user_scope_change(
                                source=sender_name,
                                content=item_content,
                                redactor=self.config.redact_secrets,
                            )
                        working_messages.append(
                            {
                                "role": "system",
                                "content": f"[运行中补充指令/{sender_name}] {item_content}",
                            }
                        )
                    last_sig = progress_tracker.last_signal
                    last_is_perm_or_unconfirmed = (
                        last_sig is not None
                        and last_sig.kind in ("permission_denied", "unconfirmed_write")
                    )
                    if (
                        not review_requested
                        and not last_is_perm_or_unconfirmed
                        and trace_steps
                        and str(getattr(trace_steps[-1], "status", "") or "") in ("error", "failed", "blocked", "timeout")
                    ):
                        review_requested = True
                        review_reason = "previous_step_error"
                    elif (
                        not review_requested
                        and last_sig is not None
                        and last_sig.kind == "stagnant_duplicate"
                    ):
                        review_requested = True
                        review_reason = "stagnant_duplicate_no_new_evidence"
                    enforce_step_budget = (
                        budget_manager.mode == "adaptive"
                        or handoff_budget.has_handoff_budget
                    )
                    if enforce_step_budget and budget_manager.is_time_exhausted():
                        raise asyncio.TimeoutError()
                    if enforce_step_budget:
                        next_step_prof_ref = (
                            self._resolve_worker_phase_profile("replan")
                            if watchdog_replan_step["value"] == step_idx
                            else (
                                model_policy.active_profile_name
                                if model_policy is not None and model_policy.mode == "adaptive"
                                else profile_name
                            )
                        )
                        next_step_prof = None
                        try:
                            next_step_prof = self.llm_router.get_profile(next_step_prof_ref)
                        except Exception:
                            next_step_prof = None
                        step_budget_rej = budget_manager.budget_rejection(
                            profile=next_step_prof,
                            require_step=True,
                        )
                        if step_budget_rej:
                            raise BudgetExhaustedStop(step_budget_rej)
                    if (
                        model_policy is not None
                        and model_policy.mode == "adaptive"
                        and not model_policy.is_fixed
                    ):
                        from brain.context_compactor import estimate_messages_tokens

                        req_ctx_tokens = estimate_messages_tokens(working_messages)
                        has_mm = any(
                            isinstance(m.get("content"), list) for m in working_messages
                        )
                        has_inflight = bool(getattr(ctx, "in_flight_side_effect", None))
                        if review_reason == "watchdog_review_requested":
                            ev_sig = (
                                f"watchdog:step{step_idx}:"
                                f"{progress_tracker.decision_state_fingerprint()}"
                            )
                        else:
                            ev_sig = (
                                f"{review_reason or 'route'}:"
                                f"{progress_tracker.decision_state_fingerprint()}:"
                                f"{cap_resolution.auth_source}:{len(cap_resolution.active_tools)}"
                            )
                        latest_for_route = await self.backend.get_background_task(task_id)
                        live_cp = (
                            latest_for_route.checkpoint
                            if latest_for_route is not None and isinstance(latest_for_route.checkpoint, dict)
                            else context_checkpoint
                        )
                        raw_sugg = live_cp.get("model_routing_suggestion")
                        if isinstance(raw_sugg, dict) and not raw_sugg.get("consumed"):
                            target_ref = str(raw_sugg.get("target_profile") or "").strip()
                            reason_code = str(raw_sugg.get("reason") or "model_suggestion").strip()
                            if target_ref:
                                switched, _ = model_policy.apply_suggestion(
                                    target_ref=target_ref,
                                    reason_code=reason_code,
                                    step=step_idx,
                                    phase="execute",
                                    budget_manager=budget_manager,
                                    required_context_tokens=req_ctx_tokens,
                                    has_multimodal=has_mm,
                                    has_in_flight_side_effect=has_inflight,
                                    evidence_signature=ev_sig,
                                )
                                if switched:
                                    watchdog_replan_step["value"] = 0
                            consumed_sugg = dict(raw_sugg)
                            consumed_sugg["consumed"] = True
                            await _checkpoint_with({"model_routing_suggestion": consumed_sugg})
                        elif (
                            review_requested
                            and getattr(self, "decision_router", None) is not None
                            and ev_sig != last_route_eval_sig["value"]
                        ):
                            async def _record_route_decision_usage(u: LLMUsage, slot: str) -> None:
                                added = budget_manager.record_usage(
                                    u,
                                    slot="decision",
                                    profile=getattr(self.decision_router, "profile", None),
                                    usage_collector=usages,
                                )
                                if added:
                                    await self._record_bg_usage(
                                        record.source_session_id,
                                        task_id,
                                        [u],
                                        slot="decision",
                                    )
                                    budget_manager.mark_persisted([u])

                            evidence_summary = _build_routing_evidence_summary(
                                plan_obj=plan_obj,
                                inbox_items=inbox,
                                review_reason=review_reason,
                            )
                            switched, action_code = await model_policy.evaluate_with_decision_router(
                                step=step_idx,
                                goal_prompt=record.goal_prompt,
                                evidence_summary=evidence_summary,
                                budget_manager=budget_manager,
                                decision_router=self.decision_router,
                                on_usage=_record_route_decision_usage,
                                required_context_tokens=req_ctx_tokens,
                                has_multimodal=has_mm,
                                has_in_flight_side_effect=has_inflight,
                                evidence_signature=ev_sig,
                            )
                            last_route_eval_sig["value"] = ev_sig
                            if action_code == "stop_and_explain":
                                watchdog_replan_step["value"] = 0
                                raise _ModelPolicyStop(
                                    reason="stop_and_explain",
                                    step=step_idx,
                                    explanation=(
                                        f"根据当前执行证据与约束，路由决策选择停止执行并说明原因"
                                        f"（step={step_idx}；{evidence_summary}）。"
                                    ),
                                )
                            elif switched:
                                watchdog_replan_step["value"] = 0
                            elif action_code == "keep_current":
                                watchdog_replan_step["value"] = 0
                            elif action_code == "replan":
                                watchdog_replan_step["value"] = step_idx
                                working_messages.append(
                                    {
                                        "role": "system",
                                        "content": (
                                            "[路由重规划指令] 当前执行路径需要调整；"
                                            "请基于已有证据重新梳理下一步方案，避免重复无效操作。"
                                        ),
                                    }
                                )
                    if (
                        last_sig is not None
                        and last_sig.kind == "stagnant_duplicate"
                        and (
                            model_policy is None
                            or model_policy.mode != "adaptive"
                            or model_policy.is_fixed
                            or len(model_policy.candidates) <= 1
                            or getattr(self, "decision_router", None) is None
                        )
                    ):
                        stag_sig = progress_tracker.evidence_fingerprint()
                        if stag_sig != last_stagnation_hint_sig["value"]:
                            last_stagnation_hint_sig["value"] = stag_sig
                            working_messages.append(
                                {
                                    "role": "system",
                                    "content": (
                                        "[进展观察] 最近一步未获得新的有效证据（内容与既有结果重复）。"
                                        "请勿重复相同查询或空转，优先换用其他已授权工具、调整方案，"
                                        "或基于已有证据如实总结并说明缺口。"
                                    ),
                                }
                            )
                    live_exec_state["step"] = step_idx
                    live_exec_state["messages"] = list(working_messages)
                    for key in held_locks:
                        await self.backend.renew_resource_lock(key, task_id, lease_seconds=120.0)
                    latest = await self.backend.get_background_task(task_id)
                    base_cp = latest.checkpoint if latest is not None else record.checkpoint
                    now = time.time()
                    next_cp = {
                        **base_cp,
                        "step": step_idx,
                        "prompt_tokens_total": sum(u.prompt_tokens for u in usages),
                        "last_heartbeat_at": now,
                    }
                    state = dict(
                        latest.watchdog_state
                        if latest is not None and isinstance(latest.watchdog_state, dict)
                        else record.watchdog_state or {}
                    )
                    # A live LLM/tool call is an intentional long activity. The
                    # rule layer must not treat its quiet period as a stalled
                    # Worker; extra step callbacks clear this marker.
                    state["active_phase"] = "step"
                    state["active_since"] = now
                    record.checkpoint = next_cp
                    record.watchdog_state = state
                    await _update_task_fenced(
                        task_id,
                        status="running",
                        last_heartbeat_at=now,
                        checkpoint=next_cp,
                        watchdog_state=state,
                    )

                async def _on_step_complete(step_idx: int, step: Any) -> None:
                    if not any(existing is step for existing in trace_steps):
                        trace_steps.append(step)
                    budget_manager.record_step_used(step_idx)
                    try:
                        await _sync_and_flush_exec_usages(persist=True)
                    except Exception:
                        logger.debug("Step usage flush skipped", exc_info=True)
                    now = time.time()
                    latest = await self.backend.get_background_task(task_id)
                    base_state = (
                        latest.watchdog_state
                        if latest is not None and isinstance(latest.watchdog_state, dict)
                        else record.watchdog_state or {}
                    )
                    base_cp = (
                        latest.checkpoint
                        if latest is not None and isinstance(latest.checkpoint, dict)
                        else record.checkpoint or {}
                    )
                    state, cp, repeat_loop = compute_step_complete_state(
                        base_state=base_state,
                        base_checkpoint=base_cp,
                        step_idx=step_idx,
                        tool_name=step.tool_name,
                        arguments=step.arguments,
                        status=step.status,
                        now=now,
                        prompt_tokens_total=sum(u.prompt_tokens for u in usages),
                    )
                    if repeat_loop:
                        repeat_handle = _start_span(
                            phase="execute", component="watchdog:repeat",
                            summary=f"工具同参数重复空转 {step.tool_name}",
                            pitfall_code="LOOP_REPEAT",
                        )
                        finish_trace_span(
                            self.config, repeat_handle, outcome="wasted",
                            summary=f"工具同参数重复空转 {step.tool_name}",
                            pitfall_code="LOOP_REPEAT", metrics={"repeat_count": state["repeat_count"]},
                        )
                    progress_tracker.record_step(
                        step_idx,
                        step,
                        artifact_paths=collect_result_files(trace_steps),
                        redactor=self.config.redact_secrets,
                    )
                    cp["worker_progress_v1"] = progress_tracker.to_checkpoint_dict(
                        self.config.redact_secrets
                    )
                    record.watchdog_state = state
                    record.checkpoint = cp
                    if exec_lease_lost or not await _ensure_exec_lease_active():
                        return
                    for key in held_locks:
                        await self.backend.renew_resource_lock(key, task_id, lease_seconds=120.0)
                    step_upd = await _update_task_fenced(
                        task_id,
                        status="running",
                        last_heartbeat_at=now,
                        checkpoint=cp,
                        watchdog_state=state,
                    )
                    if step_upd is None and exec_lease_lost:
                        return
                    if ticket_store is not None and ticket_store.get_ticket(task_id) is not None:
                        commit_sha = ""
                        if (
                            worktree_handle is not None
                            and worktree_handle.is_git_backed
                            and cp.get("has_side_effect")
                            and git_engine is not None
                        ):
                            try:
                                commit_sha = await git_engine.checkpoint_commit(
                                    worktree_handle.worktree_path,
                                    f"checkpoint(step {step_idx}): {step.tool_name}",
                                    trace_context=_trace_context(),
                                )
                            except Exception:
                                logger.debug("Worktree checkpoint commit skipped", exc_info=True)
                        ticket_store.append_event(
                            task_id,
                            "tool_result",
                            {
                                "step": step_idx,
                                "tool": step.tool_name,
                                "status": step.status,
                                "summary": step.summary[:200],
                            },
                            git_commit=commit_sha,
                        )

                on_host_cap = None
                if getattr(self, "on_host_capability", None) is not None:

                    async def _on_host_capability(
                        capability: str,
                        args: Dict[str, Any],
                        timeout_sec: Optional[float] = None,
                    ):
                        return await self.on_host_capability(
                            task_id,
                            capability,
                            args,
                            timeout_sec,
                            cancel_ev,
                        )

                    on_host_cap = _on_host_capability

                on_surface_act = None
                if getattr(self, "on_surface_action", None) is not None:

                    async def _on_surface_action(
                        surface_type: str,
                        action: str,
                        args: Dict[str, Any],
                        timeout_sec: Optional[float] = None,
                    ):
                        return await self.on_surface_action(
                            task_id,
                            surface_type,
                            action,
                            args,
                            timeout_sec,
                            cancel_ev,
                        )

                    on_surface_act = _on_surface_action

                ctx = ToolExecutionContext(
                    turn_id=task_id,
                    session_id=record.worker_session_id or record.source_session_id,
                    config=self.config,
                    llm_router=self.llm_router,
                    memory_backend=self.backend,
                    memory_retriever=getattr(self, "memory_retriever", None),
                    cancel_event=cancel_ev,
                    session_approved_tools=task_approved_tools,
                    on_status=_on_status,
                    on_approval=_on_approval,
                    on_ask_user=_on_ask_user,
                    on_host_capability=on_host_cap,
                    on_surface_action=on_surface_act,
                    usage_collector=usages,
                    task_runner=self,
                    allowed_tools={tool.name for tool in sub_registry.list_tools()},
                    worker_mandate=mandate,
                    worker_record=record,
                    tool_argument_narrowing=(
                        profile_projection.argument_narrowing
                        if profile_projection is not None
                        else None
                    ),
                    on_step_start=_on_step_start,
                    on_step_complete=_on_step_complete,
                    pop_steer_messages=(
                        (lambda: self.pop_steer_messages(task_id))
                        if hasattr(self, "pop_steer_messages")
                        else None
                    ),
                    trace_emitter=trace_emitter,
                    trace_id=trace_id,
                    origin_turn_id=origin_turn_id,
                    ticket_id=task_id,
                    branch=initial_ticket.current_event_branch if initial_ticket else "main",
                    run_mode=run_mode,  # type: ignore[arg-type]
                    injected_skill_ids=[*injected_skill_ids, *injected_external_ids],
                    selected_skill_ids=selected_skill_ids,
                    client_skill_catalog=getattr(self, "client_skill_catalog", None),
                    parent_span_id=worker_span_id,
                    plugin_scope=plugin_scope,
                    plugin_hook_bus=getattr(getattr(self, "plugin_kernel", None), "hook_bus", None),
                    exec_owner_id=exec_lease_owner,
                    exec_epoch=exec_lease_epoch if exec_lease_held else None,
                    on_assert_execution_lease=_ensure_exec_lease_active if exec_lease_held else None,
                )
                ctx.active_executor = "background"
                if continuity_guard is not None:
                    ctx.side_effect_guard = continuity_guard

                # W8.2 (A4): Build verifiable current authority snapshot and revalidate durable resume state.
                current_authority = build_authority_snapshot(
                    mandate=mandate,
                    visible_tools=post_audit_names,
                    injected_skill_ids=[
                        *injected_skill_ids,
                        *injected_external_ids,
                        *(getattr(context_bundle, "injected_client_skill_ids", ()) or ()),
                    ],
                    skill_versions=current_skill_versions,
                    plugin_scope=plugin_scope,
                    scope_ref=active_scope["ref"],
                    scope_version=active_scope["version"],
                    revoked_plugins=revoked_plugins,
                    revoked_skills=revoked_skill_ids,
                )
                restored_plugin_state = restore_durable_checkpoint(context_checkpoint)
                allowed_expanded_tools: List[str] = []
                dropped_expanded_tools: List[str] = []
                if restored_plugin_state is not None:
                    if observation_store is not None:
                        observation_store.restore_seq(restored_plugin_state.observation_next_seq - 1)
                    for exp_t in restored_plugin_state.expanded_tools or ():
                        if sub_registry.get(exp_t) is not None:
                            allowed_expanded_tools.append(exp_t)
                        else:
                            dropped_expanded_tools.append(exp_t)
                    ctx.expanded_tool_names = list(allowed_expanded_tools)
                    ctx.ptc_remaining = restored_plugin_state.ptc_remaining
                    ctx.in_flight_side_effect = dict(restored_plugin_state.in_flight_side_effect)
                    # NEVER overwrite ctx.plugin_scope with stale restored_plugin_state.plugin_scope!
                    if allowed_expanded_tools:
                        sub_registry.expand_tools(allowed_expanded_tools)

                exec_input = prepare_execution_messages(
                    context_checkpoint=context_checkpoint,
                    goal_prompt=admission.trusted_goal_prompt or record.goal_prompt,
                    worktree_path=(
                        str(worktree_handle.worktree_path)
                        if worktree_handle is not None
                        else None
                    ),
                    context_text=context_bundle.text,
                    profile_projection=profile_projection,
                    worker_spec=worker_spec,
                    plan=plan,
                    resumed_with_plan=resumed_with_plan,
                    deferred_tools_prompt=sub_registry.deferred_catalog_prompt(),
                )
                messages = exec_input.messages
                start_step = exec_input.start_step
                authority_rebuilt = False
                authority_rebuild_reasons: List[str] = []
                if exec_input.resumed_from_checkpoint:
                    must_rebuild, rebuild_reasons = detect_authority_narrowing(
                        context_checkpoint.get("worker_authority_v1"),
                        current_authority,
                        dropped_skills=dropped_selected_skills,
                        dropped_expanded_tools=dropped_expanded_tools,
                        restored_plugin_scope_raw=(
                            restored_plugin_state.plugin_scope
                            if restored_plugin_state is not None
                            else None
                        ),
                    )
                    if must_rebuild:
                        authority_rebuilt = True
                        authority_rebuild_reasons = list(rebuild_reasons)
                        # Discard stale working_messages and rebuild strictly from current allowed context!
                        messages = build_worker_initial_messages(
                            goal_prompt=admission.trusted_goal_prompt or record.goal_prompt,
                            worktree_path=(
                                str(worktree_handle.worktree_path)
                                if worktree_handle is not None
                                else None
                            ),
                            context_text=context_bundle.text,
                            profile_id=(
                                profile_projection.profile_id
                                if profile_projection is not None
                                else ""
                            ),
                            profile_instructions=(
                                profile_projection.instructions
                                if profile_projection is not None
                                else ""
                            ),
                            worker_slug=(
                                worker_spec.slug if worker_spec is not None else ""
                            ),
                            worker_instructions=(
                                worker_spec.output.system_instructions
                                if worker_spec is not None
                                else ""
                            ),
                            plan=plan,
                            resumed_with_plan=resumed_with_plan,
                            deferred_tools_prompt=sub_registry.deferred_catalog_prompt(),
                        )
                    else:
                        messages = drop_orphaned_tool_messages(messages)

                from brain.worker_stages import experience
                experience_candidates = []
                if run_mode == "prod" and not exec_input.resumed_from_checkpoint:
                    try:
                        experience_candidates = await experience.recall(
                            self.backend, self.config, record, context_checkpoint
                        )
                        messages = experience.insert_hints(messages, experience_candidates)
                    except Exception:
                        logger.debug("Worker experience recall unavailable", exc_info=True)

                def _delivery_body(summary_text, artifact_paths, *, complete):
                    """Build the same user-facing text for team acceptance and publication."""
                    base_summary_text = clean_result_narration(summary_text)
                    if complete:
                        base_summary_text = fallback_summary_from_deliverables(
                            base_summary_text, artifact_paths
                        )
                    if complete and "execution.json" in verified_outputs:
                        receipt = json.loads(verified_outputs["execution.json"])
                        base_summary_text = (
                            f"系统已隔离运行 {len(receipt['outputs'])} 组 Python 样本，全部匹配。"
                            "逐例结果见 execution.json。\n\n" + base_summary_text
                        )
                    if complete and "boundary.json" in verified_outputs:
                        count = len(json.loads(verified_outputs["boundary.json"])["outputs"])
                        base_summary_text = (
                            f"另有 {count} 组独立边界样本通过，见 boundary.json。\n" + base_summary_text
                        )
                    base_summary_text = with_doc_key_facts(base_summary_text, trace_steps)
                    return base_summary_text

                team_review = None
                review_route = context_checkpoint.get("routing_v1") or {}
                if review_route.get("team") or review_route.get("original_request"):
                    from brain.worker_stages.acceptance import prepare
                    from brain.worker_stages.final_review import audit
                    if any(r.get("status") == "pending" for r in context_checkpoint.get("final_reviews_v1", [])):
                        raise RuntimeError("终验调用缺少回执，停止自动重放")
                    common = dict(runner=self, record=record, checkpoint=context_checkpoint,
                                  budget=budget_manager, usages=usages, lease=_ensure_exec_lease_active,
                                  cancel=cancel_ev, merge=_checkpoint_with, update=_update_task_fenced)
                    design_span = _start_span(phase="router", component="router:acceptance",
                                              summary="按原始需求设计验收标准")
                    standards = None
                    try:
                        standards = await prepare(**common)
                        checkpoint["acceptance_v1"] = standards
                    finally:
                        finish_trace_span(self.config, design_span, outcome="ok" if standards else "error",
                                          summary="已冻结验收标准" if standards else "未能确认验收标准")
                    if review_route.get("team"):
                        from brain.worker_stages.parallel import collaborate

                        team_span = _start_span(
                            phase="execute", component="worker:parallel", summary="并行分工与交叉复核",
                            attributes={"branches": len(context_checkpoint["routing_v1"]["team"]["nodes"])},
                        )
                        verified_team = False
                        try:
                            await collaborate(**common, messages=messages, profile_name=profile_name)
                            verified_team = True
                        finally:
                            finish_trace_span(
                                self.config, team_span, outcome="ok" if verified_team else "error",
                                summary="分支全部通过" if verified_team else "分支未全部通过",
                            )
                        checkpoint["parallel_v1"] = context_checkpoint["parallel_v1"]

                    async def team_review(*, repair=None, **kwargs):
                        if repair:
                            return await collaborate(**common, messages=messages,
                                                     profile_name=profile_name, repair=repair)
                        from brain.worker_verifier import build_artifact_previews

                        paths = kwargs.pop("paths")
                        kwargs["answer"] = self.config.redact_secrets(
                            _delivery_body(kwargs["answer"], paths, complete=True)
                        ).strip()
                        if paths:
                            kwargs["evidence"]["artifact_previews"] = build_artifact_previews(paths)
                        return await audit(**common, **kwargs)

                if (context_checkpoint.get("routing_v1") or {}).get("consultant"):
                    from brain.worker_stages.consult import consult

                    helper = context_checkpoint["routing_v1"]["consultant"]
                    consult_handle = _start_span(
                        phase="execute", component="worker:consult", summary="独立协作复核",
                        attributes={"consultant": helper},
                    )
                    received = False
                    try:
                        await consult(
                            runner=self, record=record, checkpoint=context_checkpoint, messages=messages,
                            profile_name=profile_name, budget=budget_manager, usages=usages,
                            lease=_ensure_exec_lease_active, cancel=cancel_ev, merge=_checkpoint_with,
                            update=_update_task_fenced,
                        )
                        received = True
                    finally:
                        finish_trace_span(
                            self.config, consult_handle, outcome="ok" if received else "error",
                            summary="已接收协作意见" if received else "未取得协作意见",
                        )
                    checkpoint["routing_v1"] = context_checkpoint["routing_v1"]

                if getattr(self, "skill_manager", None) is not None:
                    from brain.worker_stages import reflection
                    try:
                        await reflection.recall(
                            runner=self, record=record, checkpoint=context_checkpoint,
                            messages=messages, budget=budget_manager, usages=usages,
                            lease=_ensure_exec_lease_active, cancel=cancel_ev,
                            merge=_checkpoint_with, update=_update_task_fenced,
                        )
                    except Exception:
                        logger.debug("Scoped method unavailable", exc_info=True)

                context_checkpoint["worker_authority_v1"] = current_authority
                checkpoint["worker_authority_v1"] = current_authority

                cap_notice = format_capability_notice(
                    cap_resolution,
                    has_ask_user=(getattr(self, "on_ask_user", None) is not None),
                )
                if cap_notice and not any(
                    "[当前任务能力边界]" in str(m.get("content") or "")
                    for m in messages
                ):
                    if messages and messages[0].get("role") == "system":
                        messages[0] = {
                            **messages[0],
                            "content": f"{messages[0].get('content') or ''}\n\n{cap_notice}",
                        }
                    else:
                        messages.insert(0, {"role": "system", "content": cap_notice})

                from brain.context_budget import resolve_worker_context_budget

                exec_profile = None
                try:
                    exec_profile = self.llm_router.get_profile(profile_name)
                except Exception:
                    exec_profile = None
                worker_ctx_budget = resolve_worker_context_budget(
                    profile=exec_profile,
                    config=self.config,
                )
                worker_soft_fold_tokens = worker_ctx_budget.soft_fold_tokens
                worker_max_context_tokens = worker_ctx_budget.hard_compact_tokens

                continuity_bundle: ContinuityPromptBundle = build_handoff_continuity_prompt(
                    admission=admission,
                    receipts=admission.inherited_receipts,
                    allowed_roots=mandate.writable_paths,
                    rebuilt_reasons=authority_rebuild_reasons,
                    redactor=self.config.redact_secrets,
                    max_tokens=max(512, int(worker_ctx_budget.effective_limit * 0.25)),
                    active_scope_ref=active_scope["ref"],
                    active_scope_version=active_scope["version"],
                )
                if continuity_bundle.has_unverified_overflow:
                    progress_tracker.add_gap(
                        code="continuity_context_overflow",
                        summary="交接用户约束或待推进事项超出上下文容量，存在未完整核实条款，不可静默放行",
                        target_ref=admission.handoff_id or task_id,
                        redactor=self.config.redact_secrets,
                    )
                # P0-3 (R2): Pre-write protection when hard user_constraints overflow context capacity.
                # Applies across initial execution, resume, and rework (shared ctx.side_effect_guard),
                # while keeping safe read-only verification open and NOT blocking ordinary pending_items.
                if continuity_bundle.has_unverified_constraint_overflow:
                    if continuity_guard is None:
                        continuity_guard = WorkerContinuitySideEffectGuard(
                            memory=self.backend,
                            task_id=task_id,
                            origin_turn_id=origin_turn_id,
                            initial_receipts=admission.inherited_receipts,
                            scope_ref=active_scope["ref"],
                            active_executor="background",
                            constraint_overflow_locked=True,
                            exec_owner_id=exec_lease_owner,
                            exec_epoch=exec_lease_epoch if exec_lease_held else None,
                            check_lease_fn=_ensure_exec_lease_active if exec_lease_held else None,
                        )
                        _continuity_guard_ref[0] = continuity_guard
                        ctx.side_effect_guard = continuity_guard
                        ctx.active_executor = "background"
                    else:
                        continuity_guard.lock_constraint_overflow_writes(True)
                continuity_prompt = continuity_bundle.text
                if continuity_prompt:
                    if messages and messages[0].get("role") == "system":
                        sys_text = str(messages[0].get("content") or "")
                        marker = "[结构化任务连续性事实]"
                        if continuity_prompt not in sys_text:
                            if marker in sys_text:
                                sys_text = sys_text.split(marker, 1)[0].rstrip()
                            messages[0] = {
                                **messages[0],
                                "content": (
                                    f"{sys_text}\n\n{continuity_prompt}"
                                    if sys_text
                                    else continuity_prompt
                                ),
                            }
                    elif not any(
                        continuity_prompt in str(m.get("content") or "")
                        for m in messages
                    ):
                        messages.insert(0, {"role": "system", "content": continuity_prompt})

                from brain.autonomy_flags import prompt_mode, record_model_input_snapshot

                record_model_input_snapshot(
                    entrypoint="background_worker",
                    messages=messages,
                    prompt_version=f"worker:{prompt_mode()}:{getattr(worker_spec, 'pack', 'general')}",
                    visible_tools=[t.name for t in sub_registry.list_active_tools()],
                    deferred_tools=[t.name for t in sub_registry.list_deferred_tools()],
                    budget={
                        "start_step": start_step,
                        "max_steps": getattr(worker_spec, "max_steps", None),
                        "timeout_seconds": getattr(worker_spec, "timeout_seconds", None),
                    },
                    handoff_reason=str(getattr(record, "handoff_reason", "") or ""),
                    metadata={
                        "task_id": task_id,
                        "pack": getattr(worker_spec, "pack", None),
                        "resumed_from_checkpoint": exec_input.resumed_from_checkpoint,
                        "authority_rebuilt": authority_rebuilt,
                    },
                )
                if restored_plugin_state is not None and restored_plugin_state.in_flight_side_effect:
                    messages.append({
                        "role": "system",
                        "content": (
                            "[副作用恢复保护] 上次执行在工具副作用确认前中断。"
                            "禁止自动重放该操作；请先用只读工具核实状态或询问用户。"
                        ),
                    })
                if exec_input.resumed_from_checkpoint:
                    if exec_input.restored_usages and not restored_historical_usages:
                        usages.extend(exec_input.restored_usages)
                    resume_rec = await _update_task_fenced(
                        task_id,
                        status="running",
                        current_step=f"从检查点第 {start_step} 步恢复执行…",
                        last_heartbeat_at=time.time(),
                    )
                    if resume_rec is None and exec_lease_lost:
                        worker_outcome = "cancelled"
                        return
                    if resume_rec is not None:
                        await self._emit_status(resume_rec)

                async def _on_checkpoint(
                    next_step: int,
                    working_messages: List[Dict[str, Any]],
                ) -> None:
                    live_exec_state["step"] = next_step
                    live_exec_state["messages"] = list(working_messages)
                    try:
                        await _sync_and_flush_exec_usages(persist=True)
                    except Exception:
                        logger.debug("Checkpoint usage flush skipped", exc_info=True)
                    snapshot = build_durable_checkpoint_snapshot(
                        next_step=next_step,
                        working_messages=working_messages,
                        usages=usages,
                        worktree_branch=(
                            worktree_handle.branch_name
                            if worktree_handle is not None
                            else str(context_checkpoint.get("branch_name") or "")
                        ),
                        worktree_path=(
                            str(worktree_handle.worktree_path)
                            if worktree_handle is not None
                            else str(context_checkpoint.get("worktree_path") or "")
                        ),
                        plugin_scope=(
                            serialize_scope_set(ctx.plugin_scope)
                            if getattr(ctx, "plugin_scope", None) is not None
                            else []
                        ),
                        expanded_tools=list(getattr(ctx, "expanded_tool_names", ()) or ()),
                        ptc_remaining=getattr(ctx, "ptc_remaining", None),
                        observation_next_seq=(
                            observation_store.next_seq
                            if observation_store is not None
                            else int(context_checkpoint.get("observation_next_seq") or 1)
                        ),
                        in_flight_side_effect=dict(getattr(ctx, "in_flight_side_effect", {}) or {}),
                    )
                    updated_cp = await _checkpoint_with(
                        {
                            "durable_state": snapshot,
                            "worker_authority_v1": current_authority,
                            **(
                                {"worker_scope_chain_v1": dict(scope_chain_state["record"])}
                                if scope_chain_state.get("record") is not None
                                else {}
                            ),
                            **(
                                {
                                    "continuity_consumed_scope_grant_ids": sorted(
                                        consumed_scope_grant_ids
                                    )[-50:]
                                }
                                if consumed_scope_grant_ids
                                else {}
                            ),
                            **(
                                {"continuity_consumed_inbox_ids": sorted(consumed_inbox_ids)[-100:]}
                                if consumed_inbox_ids
                                else {}
                            ),
                            **(
                                {"handoff_budget_baseline_v1": checkpoint["handoff_budget_baseline_v1"]}
                                if "handoff_budget_baseline_v1" in checkpoint
                                else {}
                            ),
                            "worker_policy_v1": {
                                "budget": budget_manager.to_snapshot(phase="execute"),
                                "routing": (
                                    model_policy.to_snapshot()
                                    if model_policy is not None
                                    else {}
                                ),
                            },
                        }
                    )
                    await _update_task_fenced(
                        task_id,
                        checkpoint=updated_cp,
                        last_heartbeat_at=time.time(),
                    )

                logger.info(
                    "Worker context budget resolved: window=%d effective=%d soft_fold=%d hard_compact=%d source=%s",
                    worker_ctx_budget.window,
                    worker_ctx_budget.effective_limit,
                    worker_soft_fold_tokens,
                    worker_max_context_tokens,
                    worker_ctx_budget.source,
                )

                async def _collect_artifact_paths() -> List[str]:
                    paths = collect_result_files(trace_steps)
                    if worktree_handle is not None:
                        try:
                            diff_info = await self.get_ticket_diff(task_id)
                            for change in (diff_info or {}).get("files", []):
                                candidate = worktree_handle.worktree_path / str(change.get("path") or "")
                                if candidate.is_file():
                                    paths.append(str(candidate))
                        except Exception:
                            logger.debug("Worktree artifact collection skipped", exc_info=True)
                    deduped = list(dict.fromkeys(paths))
                    allowed_roots = list(mandate.writable_paths or [])
                    if worktree_handle is not None:
                        wt_str = str(worktree_handle.worktree_path)
                        if wt_str not in allowed_roots:
                            allowed_roots.append(wt_str)
                    if allowed_roots:
                        deduped = [p for p in deduped if path_within(p, allowed_roots)]
                    return deduped

                _collect_artifacts_ref = _collect_artifact_paths

                exec_deadline = time.monotonic() + float(timeout_sec)
                max_recoveries = max(
                    0,
                    int(getattr(self.config.background_tasks, "max_step_recoveries", 2) or 0),
                )
                recovery_attempt = 0
                run_messages = messages
                run_start_step = (
                    max(start_step, budget_manager.used_steps + 1)
                    if budget_manager.mode == "adaptive"
                    else start_step
                )
                live_exec_state["step"] = run_start_step
                live_exec_state["messages"] = list(messages)

                enforce_exec_budget = (
                    budget_manager.mode == "adaptive"
                    or handoff_budget.has_handoff_budget
                )
                if enforce_exec_budget and budget_manager.is_time_exhausted():
                    raise asyncio.TimeoutError()
                pre_exec_budget_rej = (
                    budget_manager.budget_rejection(profile=exec_profile)
                    if enforce_exec_budget
                    else None
                )
                if enforce_exec_budget and budget_manager.remaining_steps() <= 0:
                    loop_res = ToolLoopResult(
                        final_text="",
                        trace_steps=list(trace_steps),
                        usages=[],
                        stopped_reason="max_steps",
                        final_messages=list(run_messages),
                    )
                elif pre_exec_budget_rej is not None:
                    loop_res = ToolLoopResult(
                        final_text="",
                        trace_steps=list(trace_steps),
                        usages=[],
                        stopped_reason="budget_exceeded",
                        final_messages=list(run_messages),
                    )
                else:
                    while True:
                        remaining_sec = (
                            budget_manager.remaining_wall_sec()
                            if budget_manager.mode == "adaptive"
                            else (exec_deadline - time.monotonic())
                        )
                        if remaining_sec <= 1.0:
                            raise asyncio.TimeoutError()
                        try:
                            loop_res = await asyncio.wait_for(
                                executor.run(
                                    messages=run_messages,
                                    registry=sub_registry,
                                    ctx=ctx,
                                    profile_name=(
                                        model_policy.active_profile_name
                                        if model_policy is not None and model_policy.mode == "adaptive"
                                        else profile_name
                                    ),
                                    max_steps=max_steps,
                                    max_context_tokens=worker_max_context_tokens,
                                    soft_compact_tokens=worker_soft_fold_tokens,
                                    profile_name_resolver=_profile_for_step,
                                    thinking_effort=(
                                        worker_spec.model.thinking_effort
                                        if worker_spec is not None
                                        else None
                                    ),
                                    start_step=run_start_step,
                                    on_checkpoint=_on_checkpoint,
                                ),
                                timeout=remaining_sec,
                            )
                            break
                        except _ModelPolicyStop as stop_exc:
                            loop_res = ToolLoopResult(
                                final_text=stop_exc.explanation,
                                trace_steps=list(trace_steps),
                                usages=[],
                                stopped_reason="model_policy_stop",
                                final_messages=list(live_exec_state["messages"]),
                            )
                            break
                        except BudgetExhaustedStop:
                            loop_res = ToolLoopResult(
                                final_text="",
                                trace_steps=list(trace_steps),
                                usages=[],
                                stopped_reason="budget_exceeded",
                                final_messages=list(live_exec_state["messages"]),
                            )
                            break
                        except Exception as exc:
                            if (
                                cancel_ev.is_set()
                                or recovery_attempt >= max_recoveries
                                or not is_recoverable_worker_llm_error(exc)
                            ):
                                raise
                            remaining_after = (
                                budget_manager.remaining_wall_sec()
                                if budget_manager.mode == "adaptive"
                                else (exec_deadline - time.monotonic())
                            )
                            if remaining_after < 10.0:
                                raise
                            recovery_attempt += 1
                            recovery_plan = prepare_step_recovery(
                                exc=exc,  # type: ignore[arg-type]
                                live_step=int(live_exec_state["step"]),
                                live_messages=list(live_exec_state["messages"]),
                                durable_checkpoint=context_checkpoint.get("durable_state"),
                                max_context_tokens=worker_max_context_tokens,
                                executor=executor,
                                attempt=recovery_attempt,
                            )
                            if recovery_plan is None:
                                raise
                            heal_summary = (
                                f"第 {recovery_plan.resume_step} 步自愈续跑"
                                f"（{recovery_attempt}/{max_recoveries}）：{getattr(exc, 'code', type(exc).__name__)}"
                            )
                            heal_preview = ", ".join(recovery_plan.repair_notes[:6]) or str(exc)[:200]
                            heal_handle = _start_span(
                                phase="execute",
                                component="worker:self_heal",
                                summary=heal_summary,
                                output_preview=heal_preview,
                            )
                            finish_trace_span(
                                self.config,
                                heal_handle,
                                outcome="retried",
                                summary=heal_summary,
                                output_preview=heal_preview,
                                metrics={
                                    "resume_step": recovery_plan.resume_step,
                                    "recovery_attempt": recovery_attempt,
                                    "folded_context": recovery_plan.folded_context,
                                    "error_code": str(getattr(exc, "code", "")),
                                },
                            )
                            heal_rec = await _update_task_fenced(
                                task_id,
                                status="running",
                                current_step=(
                                    f"第 {recovery_plan.resume_step} 步遇到上游异常，"
                                    f"正在自动修复上下文并续跑（{recovery_attempt}/{max_recoveries}）…"
                                ),
                                last_heartbeat_at=time.time(),
                            )
                            if heal_rec is None and exec_lease_lost:
                                break
                            if heal_rec is not None:
                                await self._emit_status(heal_rec)
                            run_messages = recovery_plan.messages
                            run_start_step = (
                                max(recovery_plan.resume_step, budget_manager.used_steps + 1)
                                if budget_manager.mode == "adaptive"
                                else recovery_plan.resume_step
                            )

                if recovery_attempt == 0:
                    trace_steps = loop_res.trace_steps
                else:
                    for step_item in loop_res.trace_steps:
                        if not any(existing is step_item for existing in trace_steps):
                            trace_steps.append(step_item)
                await _sync_and_flush_exec_usages(loop_res.usages, persist=False)

                # R4 P0-1/P0-2: If execution lease was lost during/after execution, flush real
                # already-incurred usage and exit immediately BEFORE verification, report/artifact
                # writes, Ticket updates, history archive, or learning!
                if (
                    exec_lease_lost
                    or getattr(loop_res, "stopped_reason", "") == "lease_lost"
                    or not await _ensure_exec_lease_active()
                ):
                    try:
                        await _sync_and_flush_exec_usages(persist=True)
                    except Exception:
                        logger.debug("Usage flush failed after lease loss", exc_info=True)
                    worker_outcome = "cancelled"
                    return

                # W1.1 / W1.2: Classify stop reason BEFORE cleaning durable_state or building summary.
                initial_artifact_paths = await _collect_artifact_paths()
                stop_assessment = classify_execution_stop(
                    stopped_reason=getattr(loop_res, "stopped_reason", "completed"),
                    final_text=loop_res.final_text or "",
                    trace_steps=trace_steps,
                    artifact_paths=initial_artifact_paths,
                    checkpoint=context_checkpoint,
                    redactor=self.config.redact_secrets,
                )

                raw_summary_text = (loop_res.final_text or "").strip()
                verified_outputs: Dict[str, bytes] = {}
                verification_rounds: List[Dict[str, Any]] = []

                if (
                    continuity_guard is not None
                    and continuity_guard.has_unresolved_receipt_lookup_error
                ):
                    if await continuity_guard.refresh_failed_receipt_lookups():
                        progress_tracker.resolve_gap(code="receipt_lookup_unavailable")

                if stop_assessment.can_verify:
                    # A2 / P0-4: Provide complete redacted constraints & pending items to Critic
                    # without mutating the stored record.goal_prompt.
                    verify_goal = format_verify_continuity_goal(
                        admission.trusted_goal_prompt or record.goal_prompt,
                        admission=admission,
                        redactor=self.config.redact_secrets,
                    )
                    verify_record = record
                    if verify_goal != record.goal_prompt:
                        verify_record = copy.copy(record)
                        verify_record.goal_prompt = verify_goal
                    verify_stage = await run_verify_and_rework_stage(
                        team_review=team_review,
                        verified_outputs=verified_outputs,
                        experience_candidates=experience_candidates,
                        record=verify_record,
                        messages=messages,
                        summary_text=raw_summary_text,
                        trace_steps=trace_steps,
                        mandate=mandate,
                        plan=plan,
                        profile_projection=profile_projection,
                        worker_spec=worker_spec,
                        executor=executor,
                        sub_registry=sub_registry,
                        ctx=ctx,
                        usages=usages,
                        progress_state=progress_state,
                        checkpoint=checkpoint,
                        max_steps=max_steps,
                        timeout_sec=timeout_sec,
                        usage_slot=usage_slot,
                        exec_usage_slot=exec_usage_slot,
                        phase_routing_used=phase_routing_used,
                        config=self.config,
                        backend=self.backend,
                        llm_router=self.llm_router,
                        decision_router=getattr(self, "decision_router", None),
                        ticket_store=ticket_store,
                        trace_query_service=getattr(self, "trace_query_service", None),
                        trace_id=trace_id,
                        is_mock=self._worker_is_mock(),
                        resolve_phase_profile=self._resolve_worker_phase_profile,
                        collect_artifact_paths=_collect_artifact_paths,
                        checkpoint_with=_checkpoint_with,
                        emit_status=self._emit_status,
                        record_bg_usage=self._record_bg_usage,
                        start_span=_start_span,
                        trace_context_fn=_trace_context,
                        verify_delivery_fn=verify_delivery,
                        verify_semantic_fn=verify_semantic,
                        max_context_tokens=worker_max_context_tokens,
                        soft_compact_tokens=worker_soft_fold_tokens,
                        warm_messages=loop_res.final_messages or None,
                        exec_profile_name=(
                            model_policy.active_profile_name
                            if model_policy is not None and model_policy.mode == "adaptive"
                            else profile_name
                        ),
                        budget_manager=budget_manager,
                        model_policy=model_policy,
                        progress_tracker=progress_tracker,
                        update_task_fn=_update_task_fenced,
                        check_lease_fn=_ensure_exec_lease_active if exec_lease_held else None,
                    )
                    if (
                        exec_lease_lost
                        or verify_stage.stop_reason == "lease_lost"
                        or not await _ensure_exec_lease_active()
                    ):
                        try:
                            await _sync_and_flush_exec_usages(persist=True)
                        except Exception:
                            logger.debug("Usage flush failed after verify lease loss", exc_info=True)
                        worker_outcome = "cancelled"
                        return
                    if verify_record is not record:
                        record.progress_pct = max(
                            int(record.progress_pct or 0),
                            int(verify_record.progress_pct or 0),
                        )
                    summary_text = verify_stage.summary_text
                    verify_ok = verify_stage.verify_ok
                    verify_issues = list(verify_stage.verify_issues)
                    artifact_paths = list(verify_stage.artifact_paths)
                    rework_done = verify_stage.rework_done
                    rework_usages.extend(verify_stage.rework_usages)
                    phase_routing_used = verify_stage.phase_routing_used
                    exec_usage_slot = verify_stage.exec_usage_slot
                    effective_stop_reason = verify_stage.stop_reason
                    verification_status = verify_stage.verification_status
                    verification_rounds = list(verify_stage.verification_rounds)
                    if isinstance(verify_stage.checkpoint, dict):
                        checkpoint.update(verify_stage.checkpoint)
                    outcome_reason = verify_stage.semantic_error or (
                        verify_issues[0] if verify_issues else ""
                    )
                else:
                    summary_text = raw_summary_text
                    verify_ok = False
                    verify_issues = [stop_assessment.reason] if stop_assessment.reason else []
                    artifact_paths = list(initial_artifact_paths)
                    effective_stop_reason = stop_assessment.stop_reason
                    verification_status = "unverified"
                    outcome_reason = stop_assessment.reason

                # Fetch latest DB state before continuity finalization checks & cancel preemption.
                latest_pre_commit = await self.backend.get_background_task(task_id)
                live_pre_cp = (
                    latest_pre_commit.checkpoint
                    if latest_pre_commit is not None
                    and isinstance(latest_pre_commit.checkpoint, dict)
                    else checkpoint
                )

                # W8.2 (A6 / P0-2): Retry any previously failed receipt lookup once before finalizing.
                # Unresolved lookup failures OR unresolved uncertain writes MUST block false completion
                # and positive learning even if the model claimed success or Critic passed.
                if (
                    continuity_guard is not None
                    and continuity_guard.has_unresolved_receipt_lookup_error
                ):
                    if await continuity_guard.refresh_failed_receipt_lookups():
                        progress_tracker.resolve_gap(code="receipt_lookup_unavailable")

                if (
                    continuity_guard is not None
                    and (
                        continuity_guard.has_unresolved_receipt_lookup_error
                        or continuity_guard.has_unresolved_lookup_blocked_writes
                    )
                ):
                    verify_ok = False
                    if verification_status in ("passed", "not_required"):
                        verification_status = "unverified"
                    lookup_note = (
                        "写入回执账本查询失败导致受影响写入被暂停且尚未确认完成，禁止判定完成"
                        if not continuity_guard.has_unresolved_receipt_lookup_error
                        else "写入回执账本查询失败尚未恢复，无法确认既有写操作状态，已暂停受影响写入并禁止判定完成"
                    )
                    if lookup_note not in verify_issues:
                        verify_issues.append(lookup_note)
                    if not outcome_reason:
                        outcome_reason = lookup_note

                if (
                    continuity_guard is not None
                    and continuity_guard.has_unresolved_uncertain_writes
                ):
                    verify_ok = False
                    if verification_status in ("passed", "not_required"):
                        verification_status = "unverified"
                    uncertain_note = (
                        "存在结果不明的写操作尚未核实确认，已保留当前成果并停止自动重放"
                    )
                    if uncertain_note not in verify_issues:
                        verify_issues.append(uncertain_note)
                    if not outcome_reason:
                        outcome_reason = uncertain_note

                # P0-3 (R3): Unresolved idempotency-key payload/scope conflict MUST override
                # Critic false-pass and block positive learning until actually resolved.
                if (
                    continuity_guard is not None
                    and getattr(continuity_guard, "has_unresolved_idempotency_conflicts", False)
                ):
                    verify_ok = False
                    if verification_status in ("passed", "not_required"):
                        verification_status = "unverified"
                    idemp_conflict_note = (
                        "存在业务操作键参数或作用域冲突且目标写入尚未用新操作键完成核实，禁止判定完成"
                    )
                    if idemp_conflict_note not in verify_issues:
                        verify_issues.append(idemp_conflict_note)
                    if not outcome_reason:
                        outcome_reason = idemp_conflict_note

                # W8.2 (A5/A7 / P0-3): Unresolved scope conflict MUST override Critic false-pass
                # and synchronize status, report, ticket, history, and learning.
                if "scope_conflict_pending" in live_pre_cp:
                    scope_conflict_unresolved = (
                        bool(live_pre_cp.get("scope_conflict_pending") is True)
                        and not scope_conflict_state.get("resolved_by_auth")
                    )
                else:
                    scope_conflict_unresolved = bool(scope_conflict_state.get("pending"))
                if scope_conflict_unresolved:
                    verify_ok = False
                    if verification_status in ("passed", "not_required"):
                        verification_status = "unverified"
                    conflict_note = (
                        "存在未确认的目标范围冲突，相关写入已暂停，确认目标范围并核实交付前不可判定完成"
                    )
                    if conflict_note not in verify_issues:
                        verify_issues.append(conflict_note)
                    if not outcome_reason:
                        outcome_reason = conflict_note

                # W8.1 (A2 / P0-4): Context-capacity overflow on user constraints/pending items
                # MUST NOT silently pass as completed.
                if continuity_bundle.has_unverified_overflow:
                    verify_ok = False
                    if verification_status in ("passed", "not_required"):
                        verification_status = "unverified"
                    overflow_note = (
                        "交接用户约束或待推进事项超出上下文容量，存在未完整核实条款，禁止静默判定完成"
                    )
                    if overflow_note not in verify_issues:
                        verify_issues.append(overflow_note)
                    if not outcome_reason:
                        outcome_reason = overflow_note

                # Only publish the exact team body accepted by this task's latest review.
                accepted_body = None
                if team_review and verify_ok:
                    from brain.worker_stages.final_review import digest

                    accepted_body = self.config.redact_secrets(
                        _delivery_body(summary_text, artifact_paths, complete=True)
                    ).strip()
                    reviews = live_pre_cp.get("final_reviews_v1") or []
                    if (not reviews or reviews[-1].get("status") != "passed"
                            or live_pre_cp.get("acceptance_v1") != standards
                            or reviews[-1].get("standards_sha256") != standards["sha256"]
                            or reviews[-1].get("answer_sha256") != digest(accepted_body)):
                        verify_ok = False
                        verification_status = "unverified"
                        outcome_reason = "最终交付与独立验收回执不符"
                        verify_issues.append(outcome_reason)

                # W1.4 / T11: Check cancel preemption before finalizing outcome.
                preempted_cancelled = cancel_ev.is_set() or (
                    latest_pre_commit is not None
                    and latest_pre_commit.status == "cancelled"
                )
                outcome: WorkerOutcome = build_worker_outcome(
                    stop_reason="cancelled" if preempted_cancelled else effective_stop_reason,
                    verification="unverified" if preempted_cancelled else verification_status,
                    verify_ok=False if preempted_cancelled else verify_ok,
                    trace_steps=trace_steps,
                    artifact_paths=artifact_paths,
                    issues=verify_issues,
                    reason="任务已被用户取消" if preempted_cancelled else outcome_reason,
                    prev_progress_pct=int(record.progress_pct or 0),
                    rework_done=rework_done,
                    cancelled=preempted_cancelled,
                    redactor=self.config.redact_secrets,
                )

                if accepted_body is not None and outcome.task_status == "completed":
                    base_summary_text = accepted_body
                else:
                    base_summary_text = _delivery_body(
                        summary_text, artifact_paths, complete=outcome.task_status == "completed"
                    )
                summary_text = format_outcome_summary(
                    outcome,
                    base_summary_text,
                    artifact_paths,
                    redactor=self.config.redact_secrets,
                )
                artifact_path = write_report_artifact(
                    self.artifact_dir, record, summary_text
                )
                bundle_path = str(Path(artifact_path).parent)
                collected_final = await _collect_artifact_paths()
                result_files = [artifact_path] + copy_task_results(
                    Path(bundle_path), collected_final
                )
                refs = build_result_refs(task_id, artifact_path, trace_steps)

                final_cap_snapshot = dict(cap_snapshot)
                final_cap_snapshot["skill_lifecycle"] = build_skill_usage_summary(
                    injected_skill_ids=injected_skill_ids,
                    injected_external_ids=injected_external_ids,
                    injected_client_ids=list(
                        getattr(context_bundle, "injected_client_skill_ids", ()) or ()
                    ),
                    candidate_tokens=(
                        int(
                            (getattr(context_bundle, "section_tokens", None) or {}).get(
                                "local_skill_candidates", 0
                            )
                            or 0
                        )
                        if "local_skill_candidates"
                        in (getattr(context_bundle, "section_tokens", None) or {})
                        else None
                    ),
                    surfaced_candidate_ids=getattr(
                        context_bundle, "surfaced_candidate_skill_ids", None
                    ),
                    context_text=str(getattr(context_bundle, "text", "") or ""),
                    trace_steps=trace_steps,
                    catalog_available=(
                        getattr(self, "client_skill_catalog", None) is not None
                    ),
                )
                cp_patch: Dict[str, Any] = {
                    "verification": {
                        "status": outcome.verification,
                        "issues": [
                            redact_and_clip(item, self.config.redact_secrets, limit=240)
                            for item in outcome.issues[:10]
                            if str(item).strip()
                        ],
                        "rounds": verification_rounds[-6:],
                    },
                    "worker_outcome": outcome.to_checkpoint_dict(
                        self.config.redact_secrets
                    ),
                    "worker_capabilities_v1": final_cap_snapshot,
                    "worker_progress_v1": progress_tracker.to_checkpoint_dict(
                        self.config.redact_secrets
                    ),
                    "worker_authority_v1": current_authority,
                    "worker_continuity_v1": {
                        **admission.to_snapshot(self.config.redact_secrets),
                        "authority_rebuilt": authority_rebuilt,
                        "authority_rebuild_reasons": list(authority_rebuild_reasons[:8]),
                        "active_scope_ref": redact_and_clip(
                            active_scope["ref"], self.config.redact_secrets, limit=120
                        ),
                        "active_scope_version": redact_and_clip(
                            active_scope["version"], self.config.redact_secrets, limit=64
                        ),
                        "unresolved_uncertain_writes": (
                            len(continuity_guard.unresolved_uncertain_ops)
                            if continuity_guard is not None
                            else 0
                        ),
                        "unresolved_receipt_lookup_errors": (
                            list(continuity_guard.failed_lookup_turn_ids)
                            if continuity_guard is not None
                            else []
                        ),
                        "scope_conflict_pending": bool(scope_conflict_unresolved),
                        "scope_conflict_blocked_writes": (
                            continuity_guard.scope_conflict_blocked_write_count
                            if continuity_guard is not None
                            else 0
                        ),
                        "continuity_overflow": continuity_bundle.to_snapshot(),
                        "blocked_write_replays": (
                            len(continuity_guard.blocked_events)
                            if continuity_guard is not None
                            else 0
                        ),
                    },
                    **(
                        {"worker_scope_chain_v1": dict(scope_chain_state["record"])}
                        if scope_chain_state.get("record") is not None
                        else {}
                    ),
                    **(
                        {
                            "continuity_consumed_scope_grant_ids": sorted(
                                consumed_scope_grant_ids
                            )[-50:]
                        }
                        if consumed_scope_grant_ids
                        else {}
                    ),
                    **(
                        {"continuity_consumed_inbox_ids": sorted(consumed_inbox_ids)[-100:]}
                        if consumed_inbox_ids
                        else {}
                    ),
                    **(
                        {"handoff_budget_baseline_v1": checkpoint["handoff_budget_baseline_v1"]}
                        if "handoff_budget_baseline_v1" in checkpoint
                        else {}
                    ),
                    **(
                        {"handoff_extensions_passthrough": checkpoint["handoff_extensions_passthrough"]}
                        if "handoff_extensions_passthrough" in checkpoint
                        else {}
                    ),
                    **(
                        {
                            "data_presentation_audit": checkpoint["data_presentation_audit"],
                            "data_presentation_obligations": checkpoint.get(
                                "data_presentation_obligations"
                            ),
                        }
                        if "data_presentation_audit" in checkpoint
                        else {}
                    ),
                    "worker_policy_v1": {
                        "budget": budget_manager.to_snapshot(phase="terminal"),
                        "routing": (
                            model_policy.to_snapshot()
                            if model_policy is not None
                            else {}
                        ),
                    },
                }
                checkpoint = await _checkpoint_with(cp_patch)
                if outcome.task_status == "completed" and "durable_state" in checkpoint:
                    checkpoint.pop("durable_state", None)
                    context_checkpoint.pop("durable_state", None)
                    record.checkpoint = checkpoint

                diff_info: Optional[Dict[str, Any]] = None
                if (
                    worktree_handle is not None
                    and worktree_handle.is_git_backed
                    and git_engine is not None
                    and ticket_store is not None
                ):
                    try:
                        final_sha = await git_engine.checkpoint_commit(
                            worktree_handle.worktree_path,
                            f"ticket({task_id}): final delivery",
                            trace_context=_trace_context(),
                        )
                        diff_info = await self.get_ticket_diff(task_id)
                        if diff_info is not None:
                            checkpoint = await _checkpoint_with(
                                {"git_diff": diff_info, "final_commit": final_sha}
                            )
                    except Exception:
                        logger.debug("Final worktree checkpoint/diff skipped", exc_info=True)

                # P1-2: Re-check cancel preemption right before committing terminal state,
                # and synchronize summary, report artifact, and checkpoint if cancelled late.
                latest_at_commit = await self.backend.get_background_task(task_id)
                if not preempted_cancelled and (
                    cancel_ev.is_set()
                    or (latest_at_commit is not None and latest_at_commit.status == "cancelled")
                ):
                    preempted_cancelled = True
                    outcome = build_worker_outcome(
                        stop_reason="cancelled",
                        verification="unverified",
                        verify_ok=False,
                        trace_steps=trace_steps,
                        artifact_paths=collected_final or artifact_paths,
                        issues=verify_issues,
                        reason="任务已被用户取消",
                        prev_progress_pct=int(record.progress_pct or 0),
                        cancelled=True,
                        redactor=self.config.redact_secrets,
                    )
                    summary_text = format_outcome_summary(
                        outcome,
                        base_summary_text,
                        collected_final or artifact_paths,
                        redactor=self.config.redact_secrets,
                    )
                    artifact_path = write_report_artifact(
                        self.artifact_dir, record, summary_text
                    )
                    checkpoint = await _checkpoint_with(
                        {
                            "verification": {
                                "status": outcome.verification,
                                "issues": [],
                                "rounds": verification_rounds[-6:],
                            },
                            "worker_outcome": outcome.to_checkpoint_dict(
                                self.config.redact_secrets
                            ),
                        }
                    )

                # W3.3 / P0-2 / R3-P0-1: Commit terminal state to SQLite with lease fencing
                # and CONFIRM the write BEFORE updating Ticket or triggering learning/wiki.
                if exec_lease_lost:
                    logger.warning(
                        "Skipping terminal commit for task %s: execution lease was lost",
                        task_id,
                    )
                    try:
                        await _sync_and_flush_exec_usages(persist=True)
                    except Exception:
                        pass
                    worker_outcome = "cancelled"
                    return
                final_step = outcome.current_step
                if outcome.task_status == "completed" and verification_rounds:
                    last_round = verification_rounds[-1]
                    replay = last_round.get("sqlite_replay") or last_round.get("delivery_check") or {}
                    if verified_outputs and replay.get("status") == "passed":
                        from brain.worker import artifact_ref
                        for filename, payload in verified_outputs.items():
                            dest = Path(bundle_path) / filename
                            await asyncio.to_thread(_publish_checked_file, dest, payload)
                            result_files.append(str(dest))
                            refs.append(artifact_ref(task_id, str(dest)))
                    label = replay.get("kind", "SQLite")
                    if replay.get("status") == "passed":
                        replay_summary = (
                            f"HTML {len(replay['visual']['observations'])} 个视图通过视觉验收"
                            if replay.get("visual", {}).get("status") == "passed"
                            else f"{label} 隔离回放通过 {len(replay['checks'])} 项"
                        )
                        if replay.get("steps_per_view"):
                            replay_summary += f" · 每视图 {replay['steps_per_view']} 步交互通过"
                        if replay.get("exploration"):
                            replay_summary += f" · {len(replay['exploration']['cases'])} 个探索场景通过"
                        final_step = f"{replay_summary} · 返工 {last_round['rework_count']} 次"
                done_rec = await _update_task_fenced(
                    task_id,
                    status=outcome.task_status,
                    progress_pct=outcome.progress_pct,
                    current_step=final_step,
                    result_summary=result_summary_preview(summary_text),
                    error_message=outcome.error_message,
                    checkpoint=checkpoint,
                    artifact_path=artifact_path,
                    bundle_path=bundle_path,
                    result_files=result_files,
                    result_refs=refs,
                    last_heartbeat_at=time.time(),
                    finished_at=time.time(),
                )
                if done_rec is None and _supports_lease_fence and exec_lease_held:
                    # Fenced out by another execution instance -> verify if lease was lost
                    lease_check_fn = getattr(self.backend, "get_background_task_execution_lease", None)
                    if callable(lease_check_fn):
                        try:
                            cur_lease = await lease_check_fn(task_id)
                            if (
                                cur_lease.get("exec_owner_id")
                                and cur_lease.get("exec_owner_id") != exec_lease_owner
                            ) or (
                                int(cur_lease.get("exec_epoch") or 0) > exec_lease_epoch
                            ):
                                exec_lease_lost = True
                                logger.warning(
                                    "Terminal commit fenced out for task %s (stale owner=%s epoch=%d)",
                                    task_id,
                                    exec_lease_owner,
                                    exec_lease_epoch,
                                )
                                try:
                                    await _sync_and_flush_exec_usages(persist=True)
                                except Exception:
                                    pass
                                worker_outcome = "cancelled"
                                return
                        except Exception:
                            pass
                def _is_valid_terminal_record(rec: Any) -> bool:
                    return (
                        rec is not None
                        and str(getattr(rec, "task_id", "")) == task_id
                        and str(getattr(rec, "status", "")) in ("completed", "failed", "cancelled")
                        and bool(getattr(rec, "finished_at", None))
                    )

                confirmed_rec = done_rec if _is_valid_terminal_record(done_rec) else None
                if confirmed_rec is None:
                    try:
                        latest_after = await self.backend.get_background_task(task_id)
                    except Exception:
                        latest_after = None
                    if _is_valid_terminal_record(latest_after):
                        confirmed_rec = latest_after
                    else:
                        committed_terminal_status = (
                            str(latest_after.status) if latest_after is not None else ""
                        )
                        worker_outcome = "error"
                        logger.warning(
                            "Terminal status commit unconfirmed for task %s (expected=%s db=%s); "
                            "skipping success archive/learning/delivery",
                            task_id,
                            outcome.task_status,
                            committed_terminal_status or "missing",
                        )
                        try:
                            await _sync_and_flush_exec_usages(persist=True)
                        except Exception:
                            logger.debug("Usage recording failed after unconfirmed commit", exc_info=True)
                        finish_trace_span(
                            self.config,
                            worker_handle,
                            outcome="error",
                            summary="终态落库未确认，跳过成功归档与学习",
                            output_preview=f"expected={outcome.task_status}, db={committed_terminal_status or 'missing'}",
                            pitfall_code="TERMINAL_COMMIT_UNCONFIRMED",
                            metrics={
                                "trace_id": trace_id,
                                "outcome_kind": outcome.kind,
                                "stop_reason": outcome.stop_reason,
                                "verification": outcome.verification,
                                "rework_count": int(checkpoint.get("rework_count") or 0),
                            },
                        )
                        worker_handle = None
                        return

                done_rec = confirmed_rec
                terminal_committed = True
                committed_terminal_status = str(done_rec.status)

                # R2-P1: Reconcile outcome, summary, and history when DB returned
                # a conflicting terminal status (e.g. cancelled preempted completed).
                if committed_terminal_status != outcome.task_status:
                    if committed_terminal_status == "cancelled":
                        outcome = build_worker_outcome(
                            stop_reason="cancelled",
                            verification="unverified",
                            verify_ok=False,
                            trace_steps=trace_steps,
                            artifact_paths=collected_final or artifact_paths,
                            issues=verify_issues,
                            reason="任务已被用户取消",
                            prev_progress_pct=int(record.progress_pct or 0),
                            cancelled=True,
                            redactor=self.config.redact_secrets,
                        )
                    else:
                        outcome = build_worker_outcome(
                            stop_reason="state_conflict",
                            verification="unverified",
                            verify_ok=False,
                            trace_steps=trace_steps,
                            artifact_paths=collected_final or artifact_paths,
                            issues=verify_issues,
                            reason=f"终态提交冲突（数据库终态={committed_terminal_status}）",
                            prev_progress_pct=int(record.progress_pct or 0),
                            redactor=self.config.redact_secrets,
                        )
                    summary_text = format_outcome_summary(
                        outcome,
                        base_summary_text,
                        collected_final or artifact_paths,
                        redactor=self.config.redact_secrets,
                    )
                    # R3-P1: Sync the temporary report.md on disk with the confirmed
                    # conflicting terminal status without overwriting authoritative DB state.
                    try:
                        artifact_path = write_report_artifact(
                            self.artifact_dir, record, summary_text
                        )
                    except Exception:
                        logger.debug(
                            "Failed syncing report.md after terminal status conflict",
                            exc_info=True,
                        )

                worker_outcome = (
                    "ok"
                    if committed_terminal_status == "completed"
                    else ("cancelled" if committed_terminal_status == "cancelled" else "error")
                )

                async with self._ticket_transition_lock:
                    if ticket_store is not None and ticket_store.get_ticket(task_id) is not None:
                        try:
                            if committed_terminal_status == "completed":
                                next_ticket_status = (
                                    "ready_for_review"
                                    if (diff_info and diff_info.get("has_changes"))
                                    else "merged"
                                )
                                next_ticket_reason = outcome.ticket_reason
                            elif committed_terminal_status == "cancelled":
                                next_ticket_status = "cancelled"
                                next_ticket_reason = "user_cancelled"
                            else:
                                next_ticket_status = "failed"
                                next_ticket_reason = outcome.ticket_reason
                            ticket_store.update_ticket_status(
                                task_id,
                                next_ticket_status,
                                reason=next_ticket_reason,
                            )
                        except Exception:
                            logger.debug("Ticket terminal status update skipped", exc_info=True)

                # Post-commit side effects: isolated so auxiliary failures never
                # reverse the committed terminal state.
                if done_rec is not None:
                    try:
                        await self._emit_status(done_rec)
                    except Exception:
                        logger.debug("Status emit failed after terminal commit", exc_info=True)

                try:
                    await _sync_and_flush_exec_usages(persist=True)
                except Exception:
                    logger.debug("Usage recording failed after terminal commit", exc_info=True)

                try:
                    await self._archive_work_history(
                        record,
                        summary_text,
                        trace_steps,
                        status=outcome.work_history_status,
                    )
                except Exception:
                    logger.warning(
                        "Work history archive failed after terminal commit for %s",
                        task_id,
                        exc_info=True,
                    )

                is_committed_success = (
                    committed_terminal_status == "completed"
                    and outcome.allow_success_learning
                    and not cancel_ev.is_set()
                )
                if not learning_dispatched:
                    learning_dispatched = True
                    if (run_mode == "prod" and self.config.tools.skills.auto_learn
                            and not cancel_ev.is_set() and (is_committed_success or
                                (committed_terminal_status == "failed" and outcome.verification == "rejected"))):
                        schedule = getattr(getattr(self, "skill_manager", None), "schedule_worker_reflection", None)
                        if callable(schedule):
                            try:
                                schedule(self, task_id, budget_manager, summary_text)
                            except Exception:
                                logger.debug("Worker reflection scheduling failed", exc_info=True)
                    if is_committed_success:
                        if (run_mode == "prod" and self.config.tools.skills.auto_learn
                                and experience.scope(task_id, checkpoint)):
                            try:
                                await self.backend.save_worker_experience(
                                    task_id, redact=self.config.redact_secrets
                                )
                            except Exception:
                                logger.debug("Worker experience projection unavailable", exc_info=True)
                        try:
                            await self._record_injected_skill_feedback(
                                record, success=True
                            )
                        except Exception:
                            logger.debug("Skill feedback failed", exc_info=True)
                        try:
                            await self._record_injected_external_skill_feedback(
                                record,
                                success=True,
                                step_count=len(trace_steps),
                            )
                        except Exception:
                            logger.debug("External skill feedback failed", exc_info=True)
                        self._schedule_skill_learning(
                            record, trace_steps, summary_text
                        )
                        if outcome.allow_pitfall_learning and outcome.pitfall_signal:
                            self._schedule_pitfall_learning(
                                record,
                                trace_steps,
                                summary_text,
                                outcome.pitfall_signal,
                            )
                        organizer = getattr(self, "wiki_organizer", None)
                        if organizer is not None:
                            try:
                                await organizer.enqueue(
                                    event_key=f"worker:{record.task_id}",
                                    kind="worker",
                                    ref_id=record.task_id,
                                    session_id=record.source_session_id,
                                    occurred_at=record.finished_at or time.time(),
                                    run_mode=str((record.checkpoint or {}).get("run_mode") or "prod"),
                                )
                            except Exception:
                                logger.warning(
                                    "Wiki organize enqueue failed for task %s",
                                    record.task_id,
                                    exc_info=True,
                                )
                        else:
                            try:
                                await self._maybe_archive_wiki(
                                    record,
                                    summary_text,
                                    trace_steps,
                                    verify_ok=True,
                                )
                            except Exception:
                                logger.debug("Wiki archive failed", exc_info=True)
                        distiller = getattr(self, "trace_distiller", None)
                        if distiller is not None and trace_id:
                            try:
                                distiller.enqueue(trace_id, task_id)
                            except Exception:
                                logger.debug("Trace distillation enqueue failed", exc_info=True)
                        try:
                            await self._deliver_completion(record, summary_text, artifact_path)
                        except Exception:
                            logger.debug("Completion delivery failed", exc_info=True)
                    else:
                        if outcome.should_blame_skills:
                            try:
                                await self._record_injected_skill_feedback(
                                    record, success=False
                                )
                            except Exception:
                                logger.debug("Negative skill feedback failed", exc_info=True)
                            try:
                                await self._record_injected_external_skill_feedback(
                                    record,
                                    success=False,
                                    step_count=len(trace_steps),
                                )
                            except Exception:
                                logger.debug("Negative external skill feedback failed", exc_info=True)
                        if outcome.allow_pitfall_learning and outcome.pitfall_signal:
                            self._schedule_pitfall_learning(
                                record,
                                trace_steps,
                                summary_text,
                                outcome.pitfall_signal,
                            )

                finish_trace_span(
                    self.config,
                    worker_handle,
                    outcome=outcome.span_outcome,
                    summary=outcome.current_step,
                    output_preview=redact_and_clip(
                        summary_text, self.config.redact_secrets, limit=400
                    ),
                    pitfall_code=outcome.pitfall_code,
                    metrics={
                        "trace_id": trace_id,
                        "outcome_kind": outcome.kind,
                        "stop_reason": outcome.stop_reason,
                        "verification": outcome.verification,
                        "rework_count": int(checkpoint.get("rework_count") or 0),
                    },
                )
                worker_handle = None

        except asyncio.CancelledError:
            try:
                if callable(_flush_exec_usages_ref):
                    await _flush_exec_usages_ref(persist=True)
                elif exec_usages:
                    await self._record_bg_usage(
                        record.source_session_id,
                        task_id,
                        exec_usages,
                        slot=exec_usage_slot,
                    )
            except Exception:
                logger.debug("Usage recording failed on cancel", exc_info=True)
            if exec_lease_lost or not await _ensure_exec_lease_active():
                worker_outcome = "cancelled"
                return
            cur = await self.backend.get_background_task(task_id)
            is_watchdog_failed = cur is not None and cur.status == "failed"
            cancel_artifacts: List[str] = []
            if callable(_collect_artifacts_ref):
                try:
                    cancel_artifacts = await _collect_artifacts_ref()
                except Exception:
                    cancel_artifacts = []
            cancel_outcome = build_worker_outcome(
                stop_reason="cancelled",
                verification="unverified",
                verify_ok=False,
                trace_steps=trace_steps,
                artifact_paths=cancel_artifacts,
                reason=(cur.error_message or "Watchdog 中止") if is_watchdog_failed else "任务已取消",
                prev_progress_pct=int((cur.progress_pct if cur is not None else record.progress_pct) or 0),
                cancelled=True,
                watchdog_abort=is_watchdog_failed,
                redactor=self.config.redact_secrets,
            )
            worker_outcome = "error" if is_watchdog_failed else "cancelled"
            cancel_cp = None
            if callable(_checkpoint_with_ref):
                try:
                    cancel_cp = await _checkpoint_with_ref(
                        {
                            "worker_outcome": cancel_outcome.to_checkpoint_dict(
                                self.config.redact_secrets
                            ),
                            "worker_policy_v1": {
                                "budget": budget_manager.to_snapshot(phase="cancelled"),
                                "routing": (
                                    model_policy.to_snapshot()
                                    if model_policy is not None
                                    else {}
                                ),
                            },
                        }
                    )
                except Exception:
                    cancel_cp = None
            if is_watchdog_failed and not learning_dispatched:
                learning_dispatched = True
                self._schedule_pitfall_learning(
                    record,
                    trace_steps,
                    cur.error_message or "Watchdog 中止",
                    "watchdog_abort",
                )
            if cur is not None and cur.status not in ("cancelled", "failed", "stalled"):
                cancel_kwargs: Dict[str, Any] = {
                    "status": "cancelled",
                    "progress_pct": cancel_outcome.progress_pct,
                    "current_step": "任务已取消",
                    "checkpoint": cancel_cp,
                    "finished_at": time.time(),
                }
                if cancel_artifacts:
                    try:
                        cancel_summary = format_outcome_summary(
                            cancel_outcome,
                            "",
                            cancel_artifacts,
                            redactor=self.config.redact_secrets,
                        )
                        c_artifact = write_report_artifact(
                            self.artifact_dir, record, cancel_summary
                        )
                        c_bundle = str(Path(c_artifact).parent)
                        c_files = [c_artifact] + copy_task_results(
                            Path(c_bundle), cancel_artifacts
                        )
                        c_refs = build_result_refs(task_id, c_artifact, trace_steps)
                        cancel_kwargs.update(
                            {
                                "result_summary": result_summary_preview(cancel_summary),
                                "artifact_path": c_artifact,
                                "bundle_path": c_bundle,
                                "result_files": c_files,
                                "result_refs": c_refs,
                            }
                        )
                    except Exception:
                        logger.debug("Partial artifact preservation failed on cancel", exc_info=True)
                cancelled_rec = await _update_task_fenced(
                    task_id,
                    **cancel_kwargs,
                )
                committed_terminal_status = (
                    str(cancelled_rec.status) if cancelled_rec is not None else ""
                )
                if cancelled_rec is not None:
                    await self._emit_status(cancelled_rec)
                    if ticket_store is not None and ticket_store.get_ticket(task_id) is not None:
                        try:
                            ticket_store.update_ticket_status(
                                task_id, "cancelled", reason="user_cancelled"
                            )
                        except Exception:
                            pass
            elif is_watchdog_failed and not cur.artifact_path:
                partial = build_watchdog_abort_report(
                    cur.error_message or "无解循环", trace_steps
                )
                path = write_report_artifact(self.artifact_dir, record, partial)
                refs = [result_ref(task_id, "report"), artifact_ref(task_id, path)]
                try:
                    await self._archive_work_history(record, partial, trace_steps, status="error")
                except Exception:
                    logger.debug("Watchdog work history archive failed", exc_info=True)
                updated = await _update_task_fenced(
                    task_id,
                    progress_pct=cancel_outcome.progress_pct,
                    artifact_path=path,
                    result_refs=refs,
                    checkpoint=cancel_cp,
                    current_step="Watchdog 已中止并保存现场",
                    last_heartbeat_at=time.time(),
                )
                committed_terminal_status = "failed"
                if updated is not None:
                    await self._emit_status(updated)
            raise
        except asyncio.TimeoutError:
            err_msg = f"后台任务执行超时（任务总时限 {timeout_sec} 秒，单次请求可能提前超时）"
            try:
                if callable(_flush_exec_usages_ref):
                    await _flush_exec_usages_ref(persist=True)
            except Exception:
                logger.debug("Usage flush failed on timeout", exc_info=True)
            if exec_lease_lost or not await _ensure_exec_lease_active():
                worker_outcome = "cancelled"
                return
            timeout_artifacts: List[str] = []
            if callable(_collect_artifacts_ref):
                try:
                    timeout_artifacts = await _collect_artifacts_ref()
                except Exception:
                    timeout_artifacts = []
            timeout_outcome = build_worker_outcome(
                stop_reason="timeout",
                verification="unverified",
                verify_ok=False,
                trace_steps=trace_steps,
                artifact_paths=timeout_artifacts,
                reason=err_msg,
                prev_progress_pct=int(record.progress_pct or 0),
                redactor=self.config.redact_secrets,
            )
            timeout_cp = None
            if callable(_checkpoint_with_ref):
                try:
                    timeout_cp = await _checkpoint_with_ref(
                        {
                            "verification": {"status": "unverified", "issues": [err_msg]},
                            "worker_outcome": timeout_outcome.to_checkpoint_dict(
                                self.config.redact_secrets
                            ),
                            "worker_policy_v1": {
                                "budget": budget_manager.to_snapshot(phase="timeout"),
                                "routing": (
                                    model_policy.to_snapshot()
                                    if model_policy is not None
                                    else {}
                                ),
                            },
                        }
                    )
                except Exception:
                    timeout_cp = None
            friendly = await self._humanize_failure(record, err_msg)
            timeout_update_kwargs: Dict[str, Any] = {
                "status": "failed",
                "progress_pct": timeout_outcome.progress_pct,
                "current_step": timeout_outcome.current_step,
                "result_summary": friendly,
                "error_message": timeout_outcome.error_message,
                "checkpoint": timeout_cp,
                "finished_at": time.time(),
            }
            if timeout_artifacts:
                try:
                    t_summary = format_outcome_summary(
                        timeout_outcome,
                        friendly,
                        timeout_artifacts,
                        redactor=self.config.redact_secrets,
                    )
                    t_artifact = write_report_artifact(
                        self.artifact_dir, record, t_summary
                    )
                    t_bundle = str(Path(t_artifact).parent)
                    t_files = [t_artifact] + copy_task_results(
                        Path(t_bundle), timeout_artifacts
                    )
                    t_refs = build_result_refs(task_id, t_artifact, trace_steps)
                    timeout_update_kwargs.update(
                        {
                            "result_summary": result_summary_preview(t_summary),
                            "artifact_path": t_artifact,
                            "bundle_path": t_bundle,
                            "result_files": t_files,
                            "result_refs": t_refs,
                        }
                    )
                except Exception:
                    logger.debug("Partial artifact preservation failed on timeout", exc_info=True)
            if exec_lease_lost:
                worker_outcome = "cancelled"
                return
            fail_rec = await _update_task_fenced(
                task_id,
                **timeout_update_kwargs,
            )
            if fail_rec is None and exec_lease_lost:
                worker_outcome = "cancelled"
                return
            if fail_rec is not None:
                terminal_committed = True
                committed_terminal_status = str(fail_rec.status)
            worker_outcome = "error"
            if fail_rec is not None:
                try:
                    await self._emit_status(fail_rec)
                except Exception:
                    pass
            if ticket_store is not None and ticket_store.get_ticket(task_id) is not None:
                try:
                    ticket_store.update_ticket_status(task_id, "failed", reason="timeout")
                except Exception:
                    pass
            try:
                if callable(_flush_exec_usages_ref):
                    await _flush_exec_usages_ref(persist=True)
                elif exec_usages:
                    await self._record_bg_usage(
                        record.source_session_id,
                        task_id,
                        exec_usages,
                        slot=exec_usage_slot,
                    )
            except Exception:
                pass
            try:
                await self._archive_work_history(record, err_msg, trace_steps, status="error")
            except Exception:
                pass
            if not learning_dispatched:
                learning_dispatched = True
                if timeout_outcome.allow_pitfall_learning:
                    self._schedule_pitfall_learning(
                        record, trace_steps, err_msg, "task_failure"
                    )
        except Exception as exc:
            safe_err = redact_and_clip(
                f"{type(exc).__name__}: {exc}",
                self.config.redact_secrets,
                limit=500,
            )
            logger.exception("Background task failed task_id=%s", task_id)
            if terminal_committed:
                # W3.3: Never overwrite an already-committed terminal status.
                logger.warning(
                    "Ignoring post-commit exception for task %s (committed=%s): %s",
                    task_id,
                    committed_terminal_status,
                    safe_err,
                )
            else:
                try:
                    if callable(_flush_exec_usages_ref):
                        await _flush_exec_usages_ref(persist=True)
                except Exception:
                    logger.debug("Usage flush failed on exception", exc_info=True)
                if exec_lease_lost or not await _ensure_exec_lease_active():
                    worker_outcome = "cancelled"
                    return
                exc_artifacts: List[str] = []
                if callable(_collect_artifacts_ref):
                    try:
                        exc_artifacts = await _collect_artifacts_ref()
                    except Exception:
                        exc_artifacts = []
                exc_outcome = build_worker_outcome(
                    stop_reason="exception",
                    verification="unverified",
                    verify_ok=False,
                    trace_steps=trace_steps,
                    artifact_paths=exc_artifacts,
                    reason=safe_err,
                    prev_progress_pct=int(record.progress_pct or 0),
                    redactor=self.config.redact_secrets,
                )
                exc_cp = None
                if callable(_checkpoint_with_ref):
                    try:
                        exc_cp = await _checkpoint_with_ref(
                            {
                                "verification": {"status": "unverified", "issues": [safe_err[:240]]},
                                "worker_outcome": exc_outcome.to_checkpoint_dict(
                                    self.config.redact_secrets
                                ),
                                "worker_policy_v1": {
                                    "budget": budget_manager.to_snapshot(phase="exception"),
                                    "routing": (
                                        model_policy.to_snapshot()
                                        if model_policy is not None
                                        else {}
                                    ),
                                },
                            }
                        )
                    except Exception:
                        exc_cp = None
                friendly = await self._humanize_failure(record, safe_err)
                exc_update_kwargs: Dict[str, Any] = {
                    "status": "failed",
                    "progress_pct": exc_outcome.progress_pct,
                    "current_step": exc_outcome.current_step,
                    "result_summary": friendly,
                    "error_message": safe_err[:500],
                    "checkpoint": exc_cp,
                    "finished_at": time.time(),
                }
                if exc_artifacts:
                    try:
                        e_summary = format_outcome_summary(
                            exc_outcome,
                            friendly,
                            exc_artifacts,
                            redactor=self.config.redact_secrets,
                        )
                        e_artifact = write_report_artifact(
                            self.artifact_dir, record, e_summary
                        )
                        e_bundle = str(Path(e_artifact).parent)
                        e_files = [e_artifact] + copy_task_results(
                            Path(e_bundle), exc_artifacts
                        )
                        e_refs = build_result_refs(task_id, e_artifact, trace_steps)
                        exc_update_kwargs.update(
                            {
                                "result_summary": result_summary_preview(e_summary),
                                "artifact_path": e_artifact,
                                "bundle_path": e_bundle,
                                "result_files": e_files,
                                "result_refs": e_refs,
                            }
                        )
                    except Exception:
                        logger.debug("Partial artifact preservation failed on exception", exc_info=True)
                if exec_lease_lost:
                    worker_outcome = "cancelled"
                    return
                try:
                    fail_rec = await _update_task_fenced(
                        task_id,
                        **exc_update_kwargs,
                    )
                    if fail_rec is None and exec_lease_lost:
                        worker_outcome = "cancelled"
                        return
                    if fail_rec is not None:
                        committed_terminal_status = str(fail_rec.status)
                        await self._emit_status(fail_rec)
                except Exception:
                    logger.warning(
                        "Failed persisting failure state for task %s",
                        task_id,
                        exc_info=True,
                    )
                if ticket_store is not None and ticket_store.get_ticket(task_id) is not None:
                    try:
                        ticket_store.update_ticket_status(task_id, "failed", reason="exception")
                    except Exception:
                        pass
                try:
                    if callable(_flush_exec_usages_ref):
                        await _flush_exec_usages_ref(persist=True)
                    elif exec_usages:
                        await self._record_bg_usage(
                            record.source_session_id,
                            task_id,
                            exec_usages,
                            slot=exec_usage_slot,
                        )
                except Exception:
                    pass
                try:
                    await self._archive_work_history(record, safe_err, trace_steps, status="error")
                except Exception:
                    pass
                if not learning_dispatched:
                    learning_dispatched = True
                    if exc_outcome.should_blame_skills:
                        try:
                            await self._record_injected_skill_feedback(record, success=False)
                        except Exception:
                            pass
                        try:
                            await self._record_injected_external_skill_feedback(
                                record, success=False, step_count=len(trace_steps)
                            )
                        except Exception:
                            pass
                    if exc_outcome.allow_pitfall_learning:
                        self._schedule_pitfall_learning(
                            record, trace_steps, safe_err, "task_failure"
                        )
        finally:
            try:
                final_ticket = ticket_store.get_ticket(task_id) if ticket_store is not None else initial_ticket
            except Exception:
                final_ticket = initial_ticket
            finish_trace_span(
                self.config, worker_handle, outcome=worker_outcome,
                summary=f"Worker 执行结束（{worker_outcome}）",
                metrics={
                    "trace_id": trace_id,
                    "branch": final_ticket.current_event_branch if final_ticket else "main",
                    "rework_count": int(checkpoint.get("rework_count") or 0),
                },
            )
            if committed_terminal_status:
                terminal_status = committed_terminal_status
            else:
                try:
                    latest = await self.backend.get_background_task(task_id)
                    terminal_status = str(latest.status) if latest is not None else ""
                except Exception:
                    terminal_status = ""
            try:
                await self._enqueue_trace_consumers(
                    trace_id=trace_id,
                    task_id=task_id,
                    worker_slug=str(checkpoint.get("worker_slug") or ""),
                    run_mode=run_mode,
                    terminal_status=terminal_status,
                )
            except Exception:
                logger.debug("Trace consumer enqueue failed", exc_info=True)
            if not exec_lease_lost and worktree_handle is not None and git_engine is not None and ticket_store is not None:
                ticket = ticket_store.get_ticket(task_id)
                if ticket is None or ticket.status != "ready_for_review":
                    try:
                        await git_engine.cleanup_worktree(
                            worktree_handle.repo_root,
                            worktree_handle.worktree_path,
                            worktree_handle.branch_name,
                            delete_branch=True,
                        )
                    except Exception:
                        logger.debug("Failed cleaning worker worktree for %s", task_id, exc_info=True)
            if not exec_lease_lost:
                try:
                    from brain.browser_runtime import shutdown_runtime

                    await shutdown_runtime(task_id)
                except Exception:
                    logger.debug("Failed closing browser runtime for %s", task_id, exc_info=True)
            if lease_heartbeat_task is not None and not lease_heartbeat_task.done():
                lease_heartbeat_task.cancel()
                try:
                    await lease_heartbeat_task
                except (asyncio.CancelledError, Exception):
                    pass
            if exec_lease_held:
                release_lease_fn = getattr(self.backend, "release_background_task_lease", None)
                if callable(release_lease_fn):
                    try:
                        await release_lease_fn(
                            task_id,
                            owner_id=exec_lease_owner,
                            exec_epoch=exec_lease_epoch,
                        )
                    except Exception:
                        logger.debug(
                            "Failed releasing execution lease for %s", task_id, exc_info=True
                        )
            if not exec_lease_lost:
                for key in held_locks:
                    await self.backend.release_resource_lock(key, task_id)
            cur_task = asyncio.current_task()
            if self._tasks.get(task_id) is cur_task:
                self._tasks.pop(task_id, None)
                self._cancel_events.pop(task_id, None)
                self._resume_events.pop(task_id, None)
                self._steer_queues.pop(task_id, None)
            if deferred_exit and task_id in getattr(self, "_reschedule_requested", set()):
                self._reschedule_requested.discard(task_id)
                ensure_fn = getattr(self, "ensure_task_scheduled", None)
                if callable(ensure_fn):
                    try:
                        asyncio.create_task(ensure_fn(task_id))
                    except Exception:
                        logger.debug(
                            "Failed rescheduling deferred task %s", task_id, exc_info=True
                        )

