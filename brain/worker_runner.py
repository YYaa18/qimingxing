from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import re
import time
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
from brain.tools.executor import ToolExecutor, network_restricted_router
from brain.tools.observation_store import ObservationStore
from brain.tools.shell_tool import ShellTool
from brain.worker import WorkerMandate, artifact_ref, result_ref, verify_delivery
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
from brain.plugins.scope import serialize_scope_set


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
    ) -> None:
        task_id = record.task_id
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
                failed = await self.backend.update_background_task(
                    task_id,
                    status="failed",
                    current_step="WorkerProfile 校验失败，任务已安全中止",
                    error_message=f"WorkerProfile 加载失败: {exc}",
                )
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
        usage_slot = "worker" if mandate.allowed_packs else "bg_task"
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
            async with self._semaphore:
                if cancel_ev.is_set():
                    raise asyncio.CancelledError("Task cancelled before execution")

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
                        await self.backend.update_background_task(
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

                prep_rec = await self.backend.update_background_task(
                    task_id,
                    status="running",
                    progress_pct=5,
                    current_step="正在召回相关记忆、技能与近期任务…",
                    started_at=time.time(),
                )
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
                selected_skill_ids = [
                    str(item) for item in (checkpoint.get("selected_skill_ids") or [])
                    if str(item).strip()
                ]
                if harness_policy == "lean":
                    selected_skill_ids = []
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
                    decision_router=getattr(self, "decision_router", None),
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
                    usages.extend(context_bundle.decision_usages)
                    await self._record_bg_usage(
                        record.source_session_id,
                        task_id,
                        context_bundle.decision_usages,
                        slot="decision",
                    )
                injected_skill_ids = list(context_bundle.injected_skill_ids)
                injected_external_ids = list(
                    context_bundle.injected_external_skill_ids
                )
                context_checkpoint = dict(record.checkpoint or {})
                plugin_scope = None
                raw_plugin_scope = context_checkpoint.get("plugin_scope")
                if raw_plugin_scope:
                    try:
                        from brain.plugins.scope import deserialize_scope_set

                        plugin_scope = deserialize_scope_set(raw_plugin_scope)
                    except Exception:
                        plugin_scope = None
                if plugin_scope is None and getattr(self, "plugin_kernel", None) is not None:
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

                plan = WorkerPlan.from_dict(context_checkpoint.get("plan"))
                resumed_with_plan = plan is not None
                should_plan = (
                    plan is None
                    and self.config.background_tasks.plan_enabled
                    and max_steps >= 6
                    and not self._worker_is_mock()
                )
                if should_plan:
                    planning_rec = await self.backend.update_background_task(
                        task_id,
                        status="planning",
                        progress_pct=7,
                        current_step="正在制定执行计划…",
                    )
                    if planning_rec is not None:
                        await self._emit_status(planning_rec)
                    plan, planner_usage = await self._create_worker_plan(
                        record,
                        context_bundle.text,
                        max_steps=max_steps,
                        usages=usages,
                        mandate=mandate,
                    )
                    if plan is not None:
                        context_checkpoint["plan"] = plan.to_dict()
                        record.checkpoint = context_checkpoint
                        phase_routing_used = True
                        if planner_usage is not None:
                            planner_usages.append(planner_usage)
                            usages.append(planner_usage)
                            await self._record_bg_usage(
                                record.source_session_id,
                                task_id,
                                planner_usages,
                                slot="worker_plan",
                            )
                elif plan is not None:
                    phase_routing_used = True
                if phase_routing_used and usage_slot == "worker":
                    exec_usage_slot = "worker_exec"

                started_pct = max(int(record.progress_pct or 0), 10)
                started_rec = await self.backend.update_background_task(
                    task_id,
                    status="running",
                    progress_pct=started_pct,
                    current_step=(
                        plan.progress_label()
                        if plan is not None
                        else "正在后台分析与调用工具…"
                    ),
                    checkpoint=context_checkpoint,
                    started_at=time.time(),
                )
                if started_rec is not None:
                    record.progress_pct = started_rec.progress_pct
                    await self._emit_status(started_rec)

                profile_name = (
                    worker_spec.model.profile_name
                    if worker_spec is not None and worker_spec.model.profile_name
                    else self._resolve_bg_profile_name()
                )
                observation_store = ObservationStore(
                    root_dir=self.artifact_dir / task_id / "observations",
                    redactor=self.config.redact_secrets,
                )
                sub_registry = assemble_worker_registry(
                    sub_registry=self._build_sub_registry(
                        record,
                        mandate=mandate,
                        strict_packs=(
                            profile_projection is not None
                            or str(getattr(mandate, "origin", "") or "").startswith("event_trigger")
                        ),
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
                await _checkpoint_with(
                    {
                        "harness_visible_tools": sorted(post_lean_names),
                        "harness_active_tools": sorted(
                            tool.name for tool in sub_registry.list_active_tools()
                        ),
                        "harness_deferred_tools": sorted(
                            tool.name for tool in sub_registry.list_deferred_tools()
                        ),
                        "harness_lean_removed_tools": lean_removed,
                    }
                )
                await self.backend.update_background_task(
                    task_id,
                    checkpoint=context_checkpoint,
                    last_heartbeat_at=time.time(),
                )
                checkpoint = dict(context_checkpoint)

                def _profile_for_step(step_idx: int) -> Optional[str]:
                    if watchdog_replan_step["value"] == step_idx:
                        return self._resolve_worker_phase_profile("replan")
                    return profile_name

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
                    upd = await self.backend.update_background_task(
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
                    wait_rec = await self.backend.update_background_task(
                        task_id,
                        status="waiting_approval",
                        current_step=f"等待审批：{summary[:60]}",
                    )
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
                        cur = await self.backend.get_background_task(task_id)
                        if cur is not None and cur.status == "waiting_approval":
                            resumed = await self.backend.update_background_task(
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
                    wait_rec = await self.backend.update_background_task(
                        task_id,
                        status="waiting_input",
                        current_step=f"等待澄清：{question[:60]}",
                    )
                    if wait_rec is not None:
                        await self._emit_status(wait_rec)
                    try:
                        return await self.on_ask_user(task_id, question, options, wait_sec)
                    finally:
                        cur = await self.backend.get_background_task(task_id)
                        if cur is not None and cur.status == "waiting_input":
                            resumed = await self.backend.update_background_task(
                                task_id,
                                status="running",
                                current_step="已收到用户答复，继续执行…",
                            )
                            if resumed is not None:
                                await self._emit_status(resumed)

                # "Remember for this session" is scoped to this one background
                # task; it must never auto-approve a CONFIRM tool in another task.
                task_approved_tools: set[str] = set()
                # Watchdog nudge switches exactly the next LLM round to the
                # planner/replan route, then execution returns to the worker.
                watchdog_replan_step = {"value": 0}
                live_exec_state: Dict[str, Any] = {"step": 1, "messages": []}
                async def _on_step_start(
                    step_idx: int, working_messages: List[Dict[str, Any]]
                ) -> None:
                    # If watchdog escalated, pause at a clean step boundary
                    # until the user sends a followup. Task wall-clock timeout
                    # still bounds the wait.
                    resume = self._resume_events.get(task_id)
                    if resume is not None and not resume.is_set():
                        cur = await self.backend.get_background_task(task_id)
                        if cur is not None and cur.status == "waiting_input":
                            await resume.wait()
                    inbox = await self.backend.consume_task_inbox(task_id)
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
                    for item in inbox:
                        if item.sender == "watchdog":
                            watchdog_replan_step["value"] = step_idx
                        working_messages.append(
                            {
                                "role": "system",
                                "content": f"[运行中补充指令/{item.sender}] {item.content}",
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
                    await self.backend.update_background_task(
                        task_id,
                        status="running",
                        last_heartbeat_at=now,
                        checkpoint=next_cp,
                        watchdog_state=state,
                    )

                async def _on_step_complete(step_idx: int, step: Any) -> None:
                    if not any(existing is step for existing in trace_steps):
                        trace_steps.append(step)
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
                    record.watchdog_state = state
                    record.checkpoint = cp
                    for key in held_locks:
                        await self.backend.renew_resource_lock(key, task_id, lease_seconds=120.0)
                    await self.backend.update_background_task(
                        task_id,
                        status="running",
                        last_heartbeat_at=now,
                        checkpoint=cp,
                        watchdog_state=state,
                    )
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
                )

                exec_input = prepare_execution_messages(
                    context_checkpoint=context_checkpoint,
                    goal_prompt=record.goal_prompt,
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
                    },
                )
                restored_plugin_state = restore_durable_checkpoint(context_checkpoint)
                if restored_plugin_state is not None:
                    if observation_store is not None:
                        observation_store.restore_seq(restored_plugin_state.observation_next_seq - 1)
                    ctx.expanded_tool_names = list(restored_plugin_state.expanded_tools)
                    ctx.ptc_remaining = restored_plugin_state.ptc_remaining
                    ctx.in_flight_side_effect = dict(restored_plugin_state.in_flight_side_effect)
                    if restored_plugin_state.plugin_scope:
                        try:
                            from brain.plugins.scope import deserialize_scope_set

                            ctx.plugin_scope = deserialize_scope_set(restored_plugin_state.plugin_scope)
                        except Exception:
                            ctx.plugin_scope = restored_plugin_state.plugin_scope
                    if restored_plugin_state.expanded_tools:
                        sub_registry.expand_tools(restored_plugin_state.expanded_tools)
                    if restored_plugin_state.in_flight_side_effect:
                        messages.append({
                            "role": "system",
                            "content": (
                                "[副作用恢复保护] 上次执行在工具副作用确认前中断。"
                                "禁止自动重放该操作；请先用只读工具核实状态或询问用户。"
                            ),
                        })
                if exec_input.resumed_from_checkpoint:
                    if exec_input.restored_usages:
                        usages.extend(exec_input.restored_usages)
                    resume_rec = await self.backend.update_background_task(
                        task_id,
                        status="running",
                        current_step=f"从检查点第 {start_step} 步恢复执行…",
                        last_heartbeat_at=time.time(),
                    )
                    if resume_rec is not None:
                        await self._emit_status(resume_rec)

                async def _on_checkpoint(
                    next_step: int,
                    working_messages: List[Dict[str, Any]],
                ) -> None:
                    live_exec_state["step"] = next_step
                    live_exec_state["messages"] = list(working_messages)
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
                    updated_cp = await _checkpoint_with({"durable_state": snapshot})
                    await self.backend.update_background_task(
                        task_id,
                        checkpoint=updated_cp,
                        last_heartbeat_at=time.time(),
                    )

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
                logger.info(
                    "Worker context budget resolved: window=%d effective=%d soft_fold=%d hard_compact=%d source=%s",
                    worker_ctx_budget.window,
                    worker_ctx_budget.effective_limit,
                    worker_soft_fold_tokens,
                    worker_max_context_tokens,
                    worker_ctx_budget.source,
                )

                exec_deadline = time.monotonic() + float(timeout_sec)
                max_recoveries = max(
                    0,
                    int(getattr(self.config.background_tasks, "max_step_recoveries", 2) or 0),
                )
                recovery_attempt = 0
                run_messages = messages
                run_start_step = start_step
                live_exec_state["step"] = start_step
                live_exec_state["messages"] = list(messages)

                while True:
                    remaining_sec = exec_deadline - time.monotonic()
                    if remaining_sec <= 1.0:
                        raise asyncio.TimeoutError()
                    try:
                        loop_res = await asyncio.wait_for(
                            executor.run(
                                messages=run_messages,
                                registry=sub_registry,
                                ctx=ctx,
                                profile_name=profile_name,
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
                    except Exception as exc:
                        if (
                            cancel_ev.is_set()
                            or recovery_attempt >= max_recoveries
                            or not is_recoverable_worker_llm_error(exc)
                        ):
                            raise
                        remaining_after = exec_deadline - time.monotonic()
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
                        heal_rec = await self.backend.update_background_task(
                            task_id,
                            status="running",
                            current_step=(
                                f"第 {recovery_plan.resume_step} 步遇到上游异常，"
                                f"正在自动修复上下文并续跑（{recovery_attempt}/{max_recoveries}）…"
                            ),
                            last_heartbeat_at=time.time(),
                        )
                        if heal_rec is not None:
                            await self._emit_status(heal_rec)
                        run_messages = recovery_plan.messages
                        run_start_step = recovery_plan.resume_step

                if "durable_state" in context_checkpoint:
                    cleaned_cp = await _checkpoint_with({"durable_state": None})
                    cleaned_cp.pop("durable_state", None)
                    context_checkpoint.pop("durable_state", None)
                    record.checkpoint = cleaned_cp
                    await self.backend.update_background_task(
                        task_id,
                        checkpoint=cleaned_cp,
                        last_heartbeat_at=time.time(),
                    )
                if recovery_attempt == 0:
                    trace_steps = loop_res.trace_steps
                else:
                    for step_item in loop_res.trace_steps:
                        if not any(existing is step_item for existing in trace_steps):
                            trace_steps.append(step_item)
                exec_usages.extend(loop_res.usages)
                if not usages:
                    usages.extend(loop_res.usages)

                summary_text = (loop_res.final_text or "").strip() or "后台任务已完成。"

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
                    return list(dict.fromkeys(paths))

                verify_stage = await run_verify_and_rework_stage(
                    record=record,
                    messages=messages,
                    summary_text=summary_text,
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
                    exec_profile_name=profile_name,
                )
                summary_text = verify_stage.summary_text
                verify_ok = verify_stage.verify_ok
                verify_issues = verify_stage.verify_issues
                artifact_paths = verify_stage.artifact_paths
                rework_done = verify_stage.rework_done
                rework_usages.extend(verify_stage.rework_usages)
                phase_routing_used = verify_stage.phase_routing_used
                exec_usage_slot = verify_stage.exec_usage_slot
                checkpoint = await _checkpoint_with(
                    {
                        "verification": {
                            "status": "passed" if verify_ok else "failed",
                            "issues": [str(item) for item in (verify_issues or []) if str(item).strip()],
                        }
                    }
                )
                summary_text = clean_result_narration(summary_text)
                if verify_ok:
                    summary_text = fallback_summary_from_deliverables(
                        summary_text, artifact_paths
                    )
                summary_text = with_doc_key_facts(summary_text, trace_steps)
                artifact_path = write_report_artifact(
                    self.artifact_dir, record, summary_text
                )
                bundle_path = str(Path(artifact_path).parent)
                result_files = [artifact_path] + copy_task_results(
                    Path(bundle_path), await _collect_artifact_paths()
                )
                refs = build_result_refs(task_id, artifact_path, trace_steps)

                await self._record_bg_usage(
                record.source_session_id,
                task_id,
                exec_usages,
                slot=exec_usage_slot,
            )
                await self._archive_work_history(record, summary_text, trace_steps, status="completed")
                await self._record_injected_skill_feedback(
                    record, success=verify_ok
                )
                await self._record_injected_external_skill_feedback(
                    record,
                    success=verify_ok,
                    step_count=len(trace_steps),
                )
                if verify_ok:
                    self._schedule_skill_learning(
                        record, trace_steps, summary_text
                    )
                failed_steps = any(
                    step.status in ("error", "denied", "blocked")
                    for step in trace_steps
                )
                if verify_ok and (rework_done or failed_steps):
                    self._schedule_pitfall_learning(
                        record,
                        trace_steps,
                        summary_text,
                        "critic_rework" if rework_done else "detour_success",
                    )
                elif not verify_ok:
                    self._schedule_pitfall_learning(
                        record,
                        trace_steps,
                        summary_text,
                        "task_failure",
                    )
                organizer = getattr(self, "wiki_organizer", None)
                if organizer is not None:
                    if verify_ok:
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
                            logger.warning("Wiki organize enqueue failed for task %s", record.task_id, exc_info=True)
                else:
                    await self._maybe_archive_wiki(
                        record,
                        summary_text,
                        trace_steps,
                        verify_ok=verify_ok,
                    )

                async with self._ticket_transition_lock:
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
                                await _checkpoint_with({"git_diff": diff_info, "final_commit": final_sha})
                            ticket_store.update_ticket_status(
                                task_id,
                                (
                                    "ready_for_review" if (diff_info and diff_info.get("has_changes")) else "merged"
                                ) if verify_ok else "failed",
                                reason="worker_completed" if verify_ok else "verifier_rejected",
                            )
                        except Exception:
                            logger.debug("Final worktree checkpoint/diff skipped", exc_info=True)
                    elif ticket_store is not None and ticket_store.get_ticket(task_id) is not None:
                        ticket_store.update_ticket_status(
                            task_id, "merged" if verify_ok else "failed",
                            reason="worker_completed" if verify_ok else "verifier_rejected",
                        )

                done_rec = await self.backend.update_background_task(
                    task_id,
                    status="completed" if verify_ok else "failed",
                    progress_pct=100 if verify_ok else min(99, int(record.progress_pct or 0)),
                    current_step="任务已完成" if verify_ok else "交付验收未通过，任务已标记失败",
                    result_summary=result_summary_preview(summary_text),
                    artifact_path=artifact_path,
                    bundle_path=bundle_path,
                    result_files=result_files,
                    result_refs=refs,
                    last_heartbeat_at=time.time(),
                    finished_at=time.time(),
                )
                if done_rec is not None:
                    await self._emit_status(done_rec)

                worker_outcome = "ok" if verify_ok else "error"
                if verify_ok:
                    distiller = getattr(self, "trace_distiller", None)
                    if distiller is not None and trace_id:
                        try:
                            distiller.enqueue(trace_id, task_id)
                        except Exception:
                            logger.debug("Trace distillation enqueue failed", exc_info=True)
                    await self._deliver_completion(record, summary_text, artifact_path)
                else:
                    finish_trace_span(
                        self.config, worker_handle, outcome="error",
                        summary="Worker 验收失败", output_preview=summary_text,
                        pitfall_code="VERIFIER_REJECT",
                    )
                    worker_handle = None

        except asyncio.CancelledError:
            await self._record_bg_usage(
                record.source_session_id,
                task_id,
                exec_usages,
                slot=exec_usage_slot,
            )
            cur = await self.backend.get_background_task(task_id)
            if cur is not None and cur.status == "failed":
                self._schedule_pitfall_learning(
                    record,
                    trace_steps,
                    cur.error_message or "Watchdog 中止",
                    "watchdog_abort",
                )
            if cur is not None and cur.status not in ("cancelled", "failed", "stalled"):
                cancelled_rec = await self.backend.update_background_task(
                    task_id,
                    status="cancelled",
                    current_step="任务已取消",
                    finished_at=time.time(),
                )
                if cancelled_rec is not None:
                    await self._emit_status(cancelled_rec)
            elif cur is not None and cur.status == "failed" and not cur.artifact_path:
                # Watchdog abort: preserve the scene and partial trace so the
                # owner can inspect why the Worker was stopped.
                partial = build_watchdog_abort_report(
                    cur.error_message or "无解循环", trace_steps
                )
                path = write_report_artifact(self.artifact_dir, record, partial)
                refs = [result_ref(task_id, "report"), artifact_ref(task_id, path)]
                await self._archive_work_history(record, partial, trace_steps, status="error")
                updated = await self.backend.update_background_task(
                    task_id,
                    artifact_path=path,
                    result_refs=refs,
                    current_step="Watchdog 已中止并保存现场",
                    last_heartbeat_at=time.time(),
                )
                if updated is not None:
                    await self._emit_status(updated)
            raise
        except asyncio.TimeoutError:
            err_msg = f"后台任务执行超时（超过 {timeout_sec} 秒）"
            await self._record_bg_usage(
                record.source_session_id,
                task_id,
                exec_usages,
                slot=exec_usage_slot,
            )
            await self._archive_work_history(record, err_msg, trace_steps, status="error")
            await self._record_injected_skill_feedback(record, success=False)
            await self._record_injected_external_skill_feedback(
                record, success=False, step_count=len(trace_steps)
            )
            self._schedule_pitfall_learning(
                record, trace_steps, err_msg, "task_failure"
            )
            friendly = await self._humanize_failure(record, err_msg)
            fail_rec = await self.backend.update_background_task(
                task_id,
                status="failed",
                current_step="执行超时",
                result_summary=friendly,
                error_message=err_msg,
                finished_at=time.time(),
            )
            if fail_rec is not None:
                await self._emit_status(fail_rec)
        except Exception as exc:
            safe_err = self.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            logger.exception("Background task failed task_id=%s", task_id)
            await self._record_bg_usage(
                record.source_session_id,
                task_id,
                exec_usages,
                slot=exec_usage_slot,
            )
            await self._archive_work_history(record, safe_err, trace_steps, status="error")
            await self._record_injected_skill_feedback(record, success=False)
            await self._record_injected_external_skill_feedback(
                record, success=False, step_count=len(trace_steps)
            )
            self._schedule_pitfall_learning(
                record, trace_steps, safe_err, "task_failure"
            )
            friendly = await self._humanize_failure(record, safe_err)
            fail_rec = await self.backend.update_background_task(
                task_id,
                status="failed",
                current_step="执行失败",
                result_summary=friendly,
                error_message=safe_err[:500],
                finished_at=time.time(),
            )
            if fail_rec is not None:
                await self._emit_status(fail_rec)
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
            if worktree_handle is not None and git_engine is not None and ticket_store is not None:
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
            try:
                from brain.browser_runtime import shutdown_runtime

                await shutdown_runtime(task_id)
            except Exception:
                logger.debug("Failed closing browser runtime for %s", task_id, exc_info=True)
            for key in held_locks:
                await self.backend.release_resource_lock(key, task_id)
            self._tasks.pop(task_id, None)
            self._cancel_events.pop(task_id, None)
            self._resume_events.pop(task_id, None)
            self._steer_queues.pop(task_id, None)

