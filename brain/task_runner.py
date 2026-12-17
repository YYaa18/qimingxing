from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.config import AppConfig
from brain.decision_router import DecisionRouter
from brain.git_engine import GitEngine
from brain.workers.store import WorkerSpecStore
from brain.tickets import (
    SubscriptionRef,
    TicketMandate,
    TicketRecord,
    TicketStore,
)
from brain.llm_router import LLMRouter, LLMUsage, parse_dsml_tool_calls
from brain.memory.backend import MemoryBackend
from brain.rich_content import collect_media
from brain.memory.models import (
    BackgroundTaskRecord,
    BackgroundTaskStatus,
    UsageLedgerRecord,
    WorkHistoryRecord,
    new_bg_task_id,
    new_notice_id,
    new_session_id,
    new_work_id,
)
from brain.platform import HostCapabilityResult, SurfaceActionResult
from brain.tools.base import ToolExecutionContext, current_tool_trace, finish_trace_span, resolve_trace_emitter, start_trace_span
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.tools.result_cache import ToolResultCache
from brain.watchdog import SemanticWatchdog, WatchdogDecision
from brain.workspace_context import WorkspaceContextAssembler
from brain.worker import (
    WorkerMandate,
    artifact_ref,
    build_worker_registry,
    result_ref,
    task_requests_visual_media,
    verify_delivery,
)
from brain.worker_harness import resolve_harness_policy
from brain.worker_bundle import (
    collect_result_files,
    copy_task_results,
    write_report_artifact,
)
from brain.worker_runner import (
    WorkerRunMixin,
    clean_result_narration,
    result_summary_preview,
    with_doc_key_facts,
)
from brain.worker_watchdog import WatchdogMixin
from protocol.models import (
    MediaItem,
    OutputArtifactCapsulePayload,
    OutputProactiveNoticePayload,
    RiskLevel,
    TaskFollowupAckedPayload,
    TaskStateChangedPayload,
    TaskStatusPayload,
    TaskWatchdogAlertPayload,
)

logger = logging.getLogger("qimingxing.task_runner")

# Worker resource-lock lease window. A conflicting writer keeps the task
# queued and retries at a human-scale cadence instead of failing instantly.
_TERMINAL_TASK_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted", "stalled"}
)

TaskStatusCallback = Callable[[TaskStatusPayload], Awaitable[None]]
NoticeCallback = Callable[[OutputProactiveNoticePayload], Awaitable[None]]
ArtifactCapsuleCallback = Callable[[OutputArtifactCapsulePayload], Awaitable[None]]
SoftAlertCallback = Callable[[str], Awaitable[None]]
TaskStateCallback = Callable[[TaskStateChangedPayload], Awaitable[None]]
TaskFollowupCallback = Callable[[TaskFollowupAckedPayload], Awaitable[None]]
WatchdogAlertCallback = Callable[[TaskWatchdogAlertPayload], Awaitable[None]]
ApprovalCallback = Callable[
    [str, str, RiskLevel, str, Dict[str, Any], int], Awaitable[tuple[bool, bool]]
]
AskUserCallback = Callable[[str, str, List[str], int], Awaitable[Optional[str]]]
HostCapabilityCallback = Callable[
    [str, str, Dict[str, Any], Optional[float], Optional[asyncio.Event]],
    Awaitable[HostCapabilityResult],
]
SurfaceActionCallback = Callable[
    [str, str, str, Dict[str, Any], Optional[float], Optional[asyncio.Event]],
    Awaitable[SurfaceActionResult],
]

def friendly_failure_fallback(raw_error: str) -> str:
    """Never show raw provider errors or stack traces to the user."""
    lower = (raw_error or "").lower()
    fallback = "任务执行中断，详情可在工作区查看。"
    if "timeout" in lower or "超时" in lower:
        fallback = "任务超时已停止，可以稍后重试。"
    elif "dsml" in lower or "tool_call" in lower:
        fallback = "模型接口这次没有正常返回，任务已停止，可以直接重试。"
    elif "approval" in lower or "审批" in lower:
        fallback = "等待授权没有完成，任务已停止。"
    elif "http" in lower or "api" in lower or "llm" in lower:
        fallback = "模型服务暂时不可用，任务已停止，稍后重试即可。"
    return fallback


def _serialize_plugin_scope(value: Any) -> list[dict[str, Any]]:
    """Normalize typed or already-serialized scopes for durable checkpoints."""
    if value is None:
        return []
    if isinstance(value, Mapping):
        return [dict(value)]
    if callable(getattr(value, "to_dict", None)):
        return [value.to_dict()]
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TypeError("plugin_scope must be a scope or an iterable of scopes")
    serialized: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, Mapping):
            serialized.append(dict(item))
        elif callable(getattr(item, "to_dict", None)):
            serialized.append(item.to_dict())
        else:
            raise TypeError("plugin_scope entries must be scopes or scope snapshots")
    return serialized


def extract_task_verification(rec: Any) -> tuple[str, list[str]]:
    """Single source of truth for task verification status & issues shared by
    live WS events (`_emit_status`) and HTTP task list (`_task_payload`)."""
    checkpoint = rec.checkpoint if isinstance(getattr(rec, "checkpoint", None), dict) else {}
    watchdog = rec.watchdog_state if isinstance(getattr(rec, "watchdog_state", None), dict) else {}
    verification = checkpoint.get("verification") if isinstance(checkpoint.get("verification"), dict) else {}

    ver_status = str(
        verification.get("status")
        or checkpoint.get("verification_status")
        or ""
    ).strip().lower()
    raw_issues = verification.get("issues")
    if not isinstance(raw_issues, list):
        raw_issues = checkpoint.get("verification_issues")
    ver_issues: list[str] = (
        [str(item).strip() for item in raw_issues if str(item).strip()]
        if isinstance(raw_issues, list)
        else []
    )
    if not ver_status:
        step_text = str(getattr(rec, "current_step", "") or "")
        err_text = str(getattr(rec, "error_message", "") or "")
        if (
            "验收未通过" in step_text
            or "验收未通过" in err_text
            or "verifier_rejected" in str(watchdog.get("last_reason") or "")
        ):
            ver_status = "failed"
        elif str(getattr(rec, "status", "") or "") == "completed":
            ver_status = "passed"
    return ver_status, ver_issues


class BackgroundTaskRunner(WorkerRunMixin, WatchdogMixin):
    """Lightweight asyncio pool for non-blocking, isolated multi-step background tasks."""

    def __init__(
        self,
        backend: MemoryBackend,
        llm_router: LLMRouter,
        config: AppConfig,
        tool_registry: ToolRegistry,
        *,
        artifact_dir: Optional[Path] = None,
        on_task_status: Optional[TaskStatusCallback] = None,
        on_notice: Optional[NoticeCallback] = None,
        on_artifact_capsule: Optional[ArtifactCapsuleCallback] = None,
        on_soft_alert: Optional[SoftAlertCallback] = None,
        on_request_approval: Optional[ApprovalCallback] = None,
        on_ask_user: Optional[AskUserCallback] = None,
        on_host_capability: Optional[HostCapabilityCallback] = None,
        on_surface_action: Optional[SurfaceActionCallback] = None,
        on_task_state_changed: Optional[TaskStateCallback] = None,
        on_followup_acked: Optional[TaskFollowupCallback] = None,
        on_watchdog_alert: Optional[WatchdogAlertCallback] = None,
        memory_retriever: Optional[Any] = None,
        skill_manager: Optional[Any] = None,
        context_builder: Optional[Any] = None,
        decision_router: Optional[DecisionRouter] = None,
        wiki_store: Optional[Any] = None,
        external_skill_store: Optional[Any] = None,
        client_skill_catalog: Optional[Any] = None,
        wiki_organizer: Optional[Any] = None,
    ) -> None:
        self.backend = backend
        self.llm_router = llm_router
        self.config = config
        self.tool_registry = tool_registry
        # Optional recall/learning collaborators. Kept duck-typed so tests and
        # lightweight harnesses can construct the runner without a memory stack.
        self.memory_retriever = memory_retriever
        self.skill_manager = skill_manager
        self.context_builder = context_builder
        self.decision_router = decision_router or DecisionRouter(config, llm_router)
        self.wiki_store = wiki_store
        self.external_skill_store = external_skill_store
        self.client_skill_catalog = client_skill_catalog
        self.wiki_organizer = wiki_organizer
        self.artifact_dir = Path(
            artifact_dir
            if artifact_dir is not None
            else Path(config.memory.sqlite_path).expanduser().resolve().parent / "artifacts"
        )
        self.on_task_status = on_task_status
        self.on_notice = on_notice
        self.on_artifact_capsule = on_artifact_capsule
        self.on_soft_alert = on_soft_alert
        self.on_request_approval = on_request_approval
        self.on_ask_user = on_ask_user
        self.on_host_capability = on_host_capability
        self.on_surface_action = on_surface_action
        self.on_task_state_changed = on_task_state_changed
        self.on_followup_acked = on_followup_acked
        self.on_watchdog_alert = on_watchdog_alert

        max_conc = max(1, int(config.background_tasks.max_concurrency))
        self._semaphore = asyncio.Semaphore(max_conc)
        # Dedicated +1 human-priority slot so human follow-ups/resumes never
        # starve behind a saturated background queue.
        self._human_priority_semaphore = asyncio.Semaphore(1)
        self._tasks: Dict[str, asyncio.Task[None]] = {}
        self._cancel_events: Dict[str, asyncio.Event] = {}
        self._resume_events: Dict[str, asyncio.Event] = {}
        self._steer_queues: Dict[str, List[str]] = {}
        self.on_trigger_approval_outcome: Optional[Callable[[str, bool], Awaitable[Any]]] = None
        self._ticket_transition_lock = asyncio.Lock()
        self.git_engine = GitEngine()
        self.ticket_store = TicketStore(self.artifact_dir.parent / ".qmx_tickets")
        wiki_root_str = getattr(getattr(config, "wiki", None), "root_dir", "")
        workers_dir = (
            Path(wiki_root_str).expanduser().resolve().parent / "workers"
            if wiki_root_str
            else self.artifact_dir.parent / "workers"
        )
        repo_candidate = workers_dir.parent if (workers_dir.parent / ".git").exists() else None
        self.worker_spec_store = WorkerSpecStore(
            workers_dir, git_engine=self.git_engine, repo_root=repo_candidate
        )
        self._watchdog_task: Optional[asyncio.Task[None]] = None
        self._watchdog_stop = asyncio.Event()
        self.watchdog = SemanticWatchdog(
            self.config.background_tasks,
            semantic_classifier=self._semantic_watchdog_verdict,
        )
        self.tool_result_cache = ToolResultCache(
            persist_path=self.artifact_dir.parent / "tool_result_cache.json"
        )

    async def initialize(self) -> int:
        """Recover interrupted Workers according to auto_resume_on_restart."""
        auto = bool(self.config.background_tasks.auto_resume_on_restart)
        active = [
            t for t in await self.backend.list_background_tasks(limit=200)
            if t.status in (
                "queued", "planning", "running", "waiting_input",
                "waiting_approval", "verifying",
            )
        ]
        if not active:
            return 0
        if not auto:
            count = await self.backend.mark_unfinished_background_tasks_interrupted()
            logger.warning("Marked %d unfinished background tasks as interrupted (auto_resume=false)", count)
            return count

        resumed = 0
        recovered = 0
        for record in active:
            # Legacy tasks created before the Worker state machine have no
            # isolated session or checkpoint. Never auto-replay them.
            if not record.worker_session_id and not record.checkpoint:
                await self.backend.update_background_task(
                    record.task_id,
                    status="interrupted",
                    current_step="旧版任务无检查点，等待手动重试",
                )
                recovered += 1
                continue
            checkpoint = record.checkpoint if isinstance(record.checkpoint, dict) else {}
            if record.status in ("waiting_approval", "waiting_input"):
                # An approval or clarification request cannot survive a process
                # restart; keep the task parked for an explicit user decision.
                await self.backend.update_background_task(
                    record.task_id,
                    status=record.status,
                    current_step="重启后等待主人确认，未自动重放",
                    last_heartbeat_at=time.time(),
                )
                recovered += 1
                continue
            if checkpoint.get("has_side_effect"):
                await self.backend.update_background_task(
                    record.task_id,
                    status="waiting_approval",
                    current_step="上次中断发生在写操作，是否继续重试？",
                )
                recovered += 1
                continue
            await self.backend.update_background_task(
                record.task_id,
                status="queued",
                current_step="检测到未完成任务，正在从检查点恢复…",
            )
            cancel_ev = asyncio.Event()
            self._cancel_events[record.task_id] = cancel_ev
            self._tasks[record.task_id] = asyncio.create_task(
                self._run_task(record, cancel_ev)
            )
            resumed += 1
            recovered += 1
        logger.info("Recovered %d background tasks (auto_resume=true)", resumed)
        return recovered

    async def shutdown(self) -> None:
        """Cancel all in-flight background tasks cleanly on process shutdown."""
        await self.stop_watchdog()
        for ev in self._cancel_events.values():
            ev.set()
        pending = [t for t in self._tasks.values() if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()
        self._cancel_events.clear()
        self._resume_events.clear()
        self.tool_result_cache.close()

    def active_count(self) -> int:
        return sum(1 for t in self._tasks.values() if not t.done())

    async def submit(
        self,
        *,
        title: str,
        goal_prompt: str,
        source_session_id: str = "",
        packs: Optional[List[str]] = None,
        mandate: Optional[Dict[str, Any]] = None,
        origin: str = "explicit_user",
        worker_slug: str = "general",
        context_refs: Optional[List[Any]] = None,
        selected_skill_ids: Optional[List[str]] = None,
        context_text: str = "",
        subscriptions: Optional[List[SubscriptionRef]] = None,
        repo_root: Optional[Path] = None,
        trace_id: str = "",
        origin_turn_id: str = "",
        run_mode: str = "prod",
        trace_emitter: Any = None,
        parent_span_id: str = "",
        plugin_scope: Any = None,
    ) -> BackgroundTaskRecord:
        task_id = new_bg_task_id()
        inherited = current_tool_trace()
        parent_span_id = parent_span_id or inherited.get("parent_span_id", "")
        trace_id = trace_id or inherited.get("trace_id", "") or f"trc_{task_id}"
        origin_turn_id = origin_turn_id or inherited.get("origin_turn_id", "")
        run_mode = run_mode if run_mode in ("prod", "dry_run") else inherited.get("run_mode", "prod")
        trace_emitter = trace_emitter or inherited.get("trace_emitter") or resolve_trace_emitter(self)
        now = time.time()
        clean_title = (title or "后台分析任务").strip()[:120]
        clean_goal = goal_prompt.strip()
        frozen_refs = WorkspaceContextAssembler(self.config, self.backend).normalize_refs(
            context_refs
        )
        rendered_context = str(context_text or "").strip()
        if frozen_refs and not rendered_context:
            rendered_context = await WorkspaceContextAssembler(
                self.config, self.backend
            ).build(frozen_refs)
        if rendered_context:
            # worker_runner already plans and executes from goal_prompt. Keeping
            # the bounded snapshot here makes it consumable without changing the
            # runner entrypoint, while checkpoint retains the typed provenance.
            clean_goal = (
                f"{clean_goal}\n\n【用户引用的工作区资料】\n{rendered_context}"
            )
        raw_mandate = dict(mandate or {})
        if packs is not None:
            raw_mandate["allowed_packs"] = list(packs)
        raw_mandate.setdefault("origin", origin)
        mandate_obj = WorkerMandate.from_dict(raw_mandate)
        ticket_mandate = TicketMandate.from_worker_mandate(
            mandate_obj,
            worker_slug=worker_slug or "general",
            goal=clean_goal,
        )
        ticket_subs = list(subscriptions or [])
        if not any(s.kind == "task_card" and s.ref == task_id for s in ticket_subs):
            ticket_subs.insert(0, SubscriptionRef(kind="task_card", ref=task_id, mode="owner"))
        repo_str = str(Path(repo_root).expanduser().resolve()) if repo_root is not None else ""
        try:
            self.ticket_store.create_ticket(
                ticket_id=task_id,
                title=clean_title,
                mandate=ticket_mandate,
                origin_session_id=source_session_id,
                repo_root=repo_str,
                is_git_backed=bool(repo_str),
                subscriptions=ticket_subs,
                trace_id=trace_id,
                origin_turn_id=origin_turn_id,
                run_mode=run_mode,  # type: ignore[arg-type]
            )
        except Exception:
            logger.debug("Failed creating ticket record for %s", task_id, exc_info=True)
        checkpoint: Dict[str, Any] = {
            "ticket_id": task_id,
            "worker_slug": worker_slug or "general",
            "trace_id": trace_id,
            "origin_turn_id": origin_turn_id,
            "run_mode": run_mode,
            "parent_span_id": parent_span_id,
            "plugin_scope": _serialize_plugin_scope(plugin_scope),
            "harness_policy": resolve_harness_policy(
                self.config,
                mandate_obj,
                worker_slug=worker_slug or "general",
            ),
        }
        if frozen_refs:
            checkpoint["context_refs"] = [
                ref.model_dump(mode="json") for ref in frozen_refs
            ]
        checkpoint["selected_skill_ids"] = list(dict.fromkeys(
            str(item).strip() for item in (selected_skill_ids or []) if str(item).strip()
        ))
        if rendered_context:
            checkpoint["context_text"] = rendered_context
        dispatch_handle = start_trace_span(
            trace_emitter, self.config,
            trace_id=trace_id, parent_span_id=parent_span_id, ticket_id=task_id,
            turn_id=task_id, origin_turn_id=origin_turn_id,
            session_id=source_session_id, branch="main", run_mode=run_mode,
            phase="dispatch", component="task_runner",
            worker_slug=worker_slug or "general",
            summary=f"创建后台任务 {clean_title}",
        )
        finish_trace_span(
            self.config, dispatch_handle, outcome="ok",
            summary=f"创建后台任务 {clean_title}",
            metrics={"queued": True},
        )
        if repo_str:
            checkpoint["repo_root"] = repo_str
        clean_worker_slug = str(worker_slug or "general").strip().lower()
        if clean_worker_slug != "general":
            try:
                checkpoint["worker_spec"] = self.worker_spec_store.get(
                    clean_worker_slug
                ).to_yaml_dict()
            except Exception:
                logger.debug("WorkerSpec snapshot unavailable for %s", clean_worker_slug, exc_info=True)
        record = BackgroundTaskRecord(
            task_id=task_id,
            title=clean_title,
            goal_prompt=clean_goal,
            source_session_id=source_session_id,
            status="queued",
            progress_pct=0,
            current_step="已加入后台队列，等待执行…",
            slot_used="worker" if mandate_obj.allowed_packs else "bg_task",
            worker_session_id=new_session_id(),
            origin=origin,
            mandate=mandate_obj.to_dict(),
            checkpoint=checkpoint,
            result_refs=[],
            watchdog_state={},
            last_heartbeat_at=now,
            created_at=now,
        )
        await self.backend.add_background_task(record)
        cancel_ev = asyncio.Event()
        self._cancel_events[task_id] = cancel_ev
        self._steer_queues[task_id] = []
        bg_task = asyncio.create_task(self._run_task(record, cancel_ev))
        self._tasks[task_id] = bg_task
        await self._emit_status(record)
        return record

    def _ticket_trace_context(self, ticket: TicketRecord, checkpoint: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cp = checkpoint if checkpoint is not None else {}
        return {
            "trace_emitter": resolve_trace_emitter(self),
            "config": self.config,
            "trace_id": cp.get("trace_id", ticket.trace_id),
            "ticket_id": ticket.ticket_id,
            "turn_id": ticket.ticket_id,
            "origin_turn_id": cp.get("origin_turn_id", ticket.origin_turn_id),
            "session_id": ticket.origin_session_id,
            "branch": ticket.current_event_branch,
            "run_mode": cp.get("run_mode", ticket.run_mode),
            "parent_span_id": cp.get("parent_span_id", ""),
            "worker_slug": ticket.worker_slug,
        }

    def pop_steer_messages(self, task_id: str) -> List[str]:
        queue = self._steer_queues.get(task_id)
        if not queue:
            return []
        items = list(queue)
        queue.clear()
        return items

    async def steer(
        self,
        task_id: str,
        instruction: str,
        *,
        sender: str = "user_steer",
    ) -> tuple[bool, str]:
        """Inject a Pi-style mid-flight steer message into a running Worker."""
        rec = await self.backend.get_background_task(task_id)
        if rec is None:
            return False, f"未找到后台任务 `{task_id}`。"
        if rec.status in _TERMINAL_TASK_STATUSES:
            return False, f"后台任务 `{task_id}` 当前状态为 {rec.status}，无法接收实时纠偏。"
        clean = (instruction or "").strip()
        if not clean:
            return False, "纠偏指令不能为空。"
        self._steer_queues.setdefault(task_id, []).append(clean)
        if self.ticket_store.get_ticket(task_id) is not None:
            ev_kind = "watchdog_nudge" if sender == "watchdog" else "user_steer"
            ticket = self.ticket_store.get_ticket(task_id)
            self.ticket_store.append_event(
                task_id,
                ev_kind,
                {"sender": sender, "content": clean},
                trace_id=rec.checkpoint.get("trace_id", "") if rec.checkpoint else "",
                origin_turn_id=rec.checkpoint.get("origin_turn_id", "") if rec.checkpoint else "",
            )
            steer_handle = start_trace_span(
                resolve_trace_emitter(self), self.config,
                trace_id=(rec.checkpoint or {}).get("trace_id", ticket.trace_id if ticket else ""),
                ticket_id=task_id, turn_id=task_id,
                origin_turn_id=(rec.checkpoint or {}).get("origin_turn_id", ""),
                branch=ticket.current_event_branch if ticket else "main",
                run_mode=(rec.checkpoint or {}).get("run_mode", "prod"),
                phase="execute", component="steer", summary="收到实时纠偏指令",
                input_preview=clean,
            )
            finish_trace_span(
                self.config, steer_handle, outcome="ok", summary="收到实时纠偏指令",
                input_preview=clean, metrics={"skips_remaining_tools": True},
            )
        resume = self._resume_events.get(task_id)
        if resume is not None:
            resume.set()
        return True, f"已向任务 `{task_id}` 注入实时纠偏指令。"

    def find_owner_ticket_for_refs(self, context_refs: Optional[List[Any]]) -> Optional[TicketRecord]:
        """Resolve whether any explicit workspace ref is owned by an active Ticket."""
        for item in context_refs or []:
            kind = str(
                getattr(item, "kind", "")
                or (item.get("kind") if isinstance(item, dict) else "")
            ).strip()
            ref = str(
                getattr(item, "ref", "")
                or (item.get("ref") if isinstance(item, dict) else "")
            ).strip()
            if kind in ("live_doc", "live_sheet", "task_card", "external_dir") and ref:
                owner = self.ticket_store.find_owner_ticket(kind, ref)  # type: ignore[arg-type]
                if owner is not None:
                    return owner
        return None

    def get_ticket_git_state(self, task_id: str) -> Dict[str, Any]:
        ticket = self.ticket_store.get_ticket(task_id)
        if ticket is None:
            return {"merged_commit": "", "reverted_commit": "", "can_revert": False}
        reverted_commit = ""
        for event in reversed(self.ticket_store.load_events(task_id)):
            if event.kind == "status_change" and event.payload.get("action") == "reverted":
                reverted_commit = event.git_commit
                break
        return {
            "merged_commit": "" if reverted_commit else ticket.merged_commit,
            "reverted_commit": reverted_commit,
            "can_revert": bool(ticket.merged_commit and not reverted_commit),
        }

    async def get_ticket_diff(self, task_id: str) -> Optional[Dict[str, Any]]:
        ticket = self.ticket_store.get_ticket(task_id)
        if ticket is None or not ticket.is_git_backed or not ticket.repo_root or not ticket.branch_name:
            return None
        summary = await self.git_engine.diff_summary(
            Path(ticket.repo_root), ticket.base_commit, ticket.branch_name
        )
        return {
            "ticket_id": ticket.ticket_id,
            "branch_name": ticket.branch_name,
            "base_commit": summary.base_commit,
            "has_changes": summary.has_changes,
            "total_insertions": summary.total_insertions,
            "total_deletions": summary.total_deletions,
            "files": [
                {
                    "status": f.status,
                    "path": f.path,
                    "insertions": f.insertions,
                    "deletions": f.deletions,
                }
                for f in summary.files
            ],
        }

    async def merge_ticket(self, task_id: str) -> Dict[str, Any]:
        async with self._ticket_transition_lock:
            ticket = self.ticket_store.get_ticket(task_id)
            if ticket is None:
                return {"ok": False, "message": f"未找到 Ticket `{task_id}`"}
            if ticket.status != "ready_for_review":
                return {
                    "ok": False,
                    "message": f"任务当前状态为 `{ticket.status}`，仅 `ready_for_review` 可合并",
                }
            if not ticket.is_git_backed or not ticket.repo_root or not ticket.branch_name:
                return {"ok": False, "message": "该任务未绑定 Git Worktree 分支"}
            res = await self.git_engine.merge_ticket(
                Path(ticket.repo_root),
                ticket.branch_name,
                message=f"merge: apply ticket {ticket.ticket_id} ({ticket.title})",
                trace_context=self._ticket_trace_context(ticket),
            )
            if res.ok:
                self.ticket_store.update_ticket_status(
                    task_id,
                    "merged",
                    merged_commit=res.merged_commit,
                    reason="user_merged",
                )
                if ticket.worktree_path:
                    await self.git_engine.cleanup_worktree(
                        Path(ticket.repo_root),
                        Path(ticket.worktree_path),
                        ticket.branch_name,
                        delete_branch=True,
                    )
            return {
                "ok": res.ok,
                "merged_commit": res.merged_commit,
                "has_conflict": res.has_conflict,
                "conflict_files": list(res.conflict_files),
                "message": res.message,
            }

    async def revert_ticket(self, task_id: str) -> Dict[str, Any]:
        ticket = self.ticket_store.get_ticket(task_id)
        if ticket is None:
            return {"ok": False, "message": f"未找到 Ticket `{task_id}`"}
        if not ticket.merged_commit or not ticket.repo_root:
            return {"ok": False, "message": "该任务尚未合并或无回滚锚点"}
        res = await self.git_engine.revert_ticket(
            Path(ticket.repo_root), ticket.merged_commit,
            trace_context=self._ticket_trace_context(ticket),
        )
        if res.ok:
            self.ticket_store.append_event(
                task_id,
                "status_change",
                {"action": "reverted", "reverted_from": ticket.merged_commit},
                git_commit=res.merged_commit,
            )
        return {
            "ok": res.ok,
            "reverted_commit": res.merged_commit,
            "has_conflict": res.has_conflict,
            "conflict_files": list(res.conflict_files),
            "message": res.message,
        }

    async def followup(self, task_id: str, instruction: str) -> tuple[bool, str]:
        rec = await self.backend.get_background_task(task_id)
        if rec is None:
            return False, f"未找到后台任务 `{task_id}`。"
        if rec.status in ("completed", "failed", "cancelled", "interrupted", "stalled"):
            return False, f"后台任务 `{task_id}` 当前状态为 {rec.status}，无法接收新指令。"
        clean = (instruction or "").strip()
        if not clean:
            return False, "补充指令不能为空。"
        await self.backend.add_task_inbox(task_id, sender="user_followup", content=clean)
        if self.ticket_store.get_ticket(task_id) is not None:
            ticket = self.ticket_store.get_ticket(task_id)
            self.ticket_store.append_event(
                task_id,
                "user_followup",
                {"sender": "user_followup", "content": clean},
                trace_id=(rec.checkpoint or {}).get("trace_id", ticket.trace_id if ticket else ""),
                origin_turn_id=(rec.checkpoint or {}).get("origin_turn_id", ""),
            )
            followup_handle = start_trace_span(
                resolve_trace_emitter(self), self.config,
                trace_id=(rec.checkpoint or {}).get("trace_id", ticket.trace_id if ticket else ""),
                ticket_id=task_id, turn_id=task_id,
                origin_turn_id=(rec.checkpoint or {}).get("origin_turn_id", ""),
                branch=ticket.current_event_branch if ticket else "main",
                run_mode=(rec.checkpoint or {}).get("run_mode", "prod"),
                phase="execute", component="followup", summary="收到任务补充指令",
                input_preview=clean,
            )
            finish_trace_span(
                self.config, followup_handle, outcome="ok", summary="收到任务补充指令",
                input_preview=clean,
            )
        resume = self._resume_events.get(task_id)
        if resume is not None:
            resume.set()
        if rec.status in ("waiting_input", "queued", "waiting_approval"):
            state = dict(rec.watchdog_state or {})
            state["escalated"] = False
            state["block_reason"] = ""
            state["cooldown_until"] = time.time() + 30
            await self.backend.update_background_task(
                task_id,
                status="running",
                current_step="已收到补充指令，继续执行…",
                watchdog_state=state,
            )
        message = f"已把补充要求转告给任务 `{task_id}`。"
        if self.on_followup_acked is not None:
            try:
                await self.on_followup_acked(
                    TaskFollowupAckedPayload(
                        task_id=task_id, accepted=True, message=message
                    )
                )
            except Exception:
                logger.debug("Failed emitting followup ack for %s", task_id)
        return True, message

    async def attach_trigger_provenance(
        self, task_id: str, provenance: Dict[str, Any]
    ) -> Optional[BackgroundTaskRecord]:
        rec = await self.backend.get_background_task(task_id)
        if rec is None:
            return None
        cp = dict(rec.checkpoint or {})
        cp["trigger_provenance"] = dict(provenance)
        return await self.backend.update_background_task(task_id, checkpoint=cp)

    async def park_approval(
        self,
        task_id: str,
        *,
        tool_name: str,
        canonical_args: Dict[str, Any],
        risk_reason: str,
        egress_preview: str = "",
        ttl_sec: Optional[int] = None,
        now: Optional[float] = None,
    ) -> Optional[BackgroundTaskRecord]:
        """Persist an async parked approval for event-triggered Workers (zero caching)."""
        rec = await self.backend.get_background_task(task_id)
        if rec is None:
            return None
        current = now if now is not None else time.time()
        cp = dict(rec.checkpoint or {})
        prov = cp.get("trigger_provenance") if isinstance(cp.get("trigger_provenance"), dict) else {}
        effective_ttl = max(
            60,
            int(ttl_sec if ttl_sec is not None else prov.get("approval_ttl_sec") or 86400),
        )
        cp["pending_approval"] = {
            "tool_name": str(tool_name),
            "canonical_args": dict(canonical_args),
            "risk_reason": str(risk_reason),
            "egress_preview": str(egress_preview)[:200],
            "created_at": current,
            "expires_at": current + effective_ttl,
            "allow_remember": False,
        }
        updated = await self.backend.update_background_task(
            task_id,
            status="waiting_approval",
            current_step=f"等待审批：{tool_name}（{risk_reason}）",
            checkpoint=cp,
            last_heartbeat_at=current,
        )
        if updated is not None:
            await self._emit_status(updated)
            if self.on_notice is not None:
                try:
                    await self.on_notice(
                        OutputProactiveNoticePayload(
                            notice_id=new_notice_id(),
                            task_id=task_id,
                            kind="reminder",
                            title=f"事件任务等待审批：{rec.title}",
                            content=(
                                f"工具 `{tool_name}` 需要确认（{risk_reason}）。"
                                + (f" 外发预览：{egress_preview[:120]}" if egress_preview else "")
                            ),
                            created_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                        )
                    )
                except Exception:
                    logger.debug("Failed emitting parked approval notice for %s", task_id)
        return updated

    async def resolve_approval(
        self,
        task_id: str,
        *,
        approved: bool,
        actor: str = "user",
        now: Optional[float] = None,
    ) -> tuple[bool, str]:
        """Resolve an async parked approval. Rejected or expired actions never retry."""
        rec = await self.backend.get_background_task(task_id)
        if rec is None:
            return False, f"未找到后台任务 `{task_id}`。"
        if rec.status != "waiting_approval":
            return False, f"任务 `{task_id}` 当前状态为 {rec.status}，不在等待审批状态。"
        current = now if now is not None else time.time()
        cp = dict(rec.checkpoint or {})
        pending = cp.get("pending_approval") if isinstance(cp.get("pending_approval"), dict) else {}
        expires_at = float(pending.get("expires_at") or 0.0)
        prov = cp.get("trigger_provenance") if isinstance(cp.get("trigger_provenance"), dict) else {}
        trigger_id = str(prov.get("trigger_id") or "")

        if expires_at > 0 and current > expires_at:
            cp.pop("pending_approval", None)
            cp["approval_resolution"] = {
                "decision": "expired",
                "resolved_at": current,
                "actor": "system",
            }
            updated = await self.backend.update_background_task(
                task_id,
                status="cancelled",
                current_step="审批已超时失效（approval_expired），未执行高危操作",
                checkpoint=cp,
                finished_at=current,
            )
            if updated is not None:
                await self._emit_status(updated)
            return False, "审批已超时失效，任务已自动取消。"

        cp.pop("pending_approval", None)
        cp["approval_resolution"] = {
            "decision": "approved" if approved else "rejected",
            "resolved_at": current,
            "actor": actor,
        }
        if not approved:
            updated = await self.backend.update_background_task(
                task_id,
                status="cancelled",
                current_step="用户已拒绝高危操作，任务已中止（不会重试）",
                checkpoint=cp,
                finished_at=current,
            )
            if updated is not None:
                await self._emit_status(updated)
            if trigger_id and self.on_trigger_approval_outcome is not None:
                await self.on_trigger_approval_outcome(trigger_id, False)
            return True, f"已拒绝任务 `{task_id}` 的待审批操作并中止任务。"

        updated = await self.backend.update_background_task(
            task_id,
            status="running",
            current_step="审批已通过，继续执行…",
            checkpoint=cp,
            last_heartbeat_at=current,
        )
        if updated is not None:
            await self._emit_status(updated)
        resume = self._resume_events.get(task_id)
        if resume is not None:
            resume.set()
        if trigger_id and self.on_trigger_approval_outcome is not None:
            await self.on_trigger_approval_outcome(trigger_id, True)
        return True, f"已批准任务 `{task_id}` 的待审批操作。"

    async def expire_stale_approvals(self, *, now: Optional[float] = None) -> int:
        """Cancel any waiting_approval task whose parked approval TTL has elapsed."""
        current = now if now is not None else time.time()
        waiting = await self.backend.list_background_tasks(
            status="waiting_approval", limit=200
        )
        expired_count = 0
        for rec in waiting:
            cp = dict(rec.checkpoint or {})
            pending = cp.get("pending_approval")
            if not isinstance(pending, dict):
                continue
            expires_at = float(pending.get("expires_at") or 0.0)
            if expires_at > 0 and current > expires_at:
                cp.pop("pending_approval", None)
                cp["approval_resolution"] = {
                    "decision": "expired",
                    "resolved_at": current,
                    "actor": "system",
                }
                updated = await self.backend.update_background_task(
                    rec.task_id,
                    status="cancelled",
                    current_step="审批已超时失效（approval_expired），未执行高危操作",
                    checkpoint=cp,
                    finished_at=current,
                )
                if updated is not None:
                    await self._emit_status(updated)
                expired_count += 1
        return expired_count

    async def cancel(self, task_id: str) -> tuple[bool, str]:
        rec = await self.backend.get_background_task(task_id)
        if rec is None:
            return False, f"未找到后台任务 `{task_id}`。"
        if rec.status in ("completed", "failed", "cancelled", "interrupted"):
            return False, f"后台任务 `{task_id}` 当前状态为 {rec.status}，无需取消。"

        ev = self._cancel_events.get(task_id)
        if ev is not None:
            ev.set()
        resume = self._resume_events.get(task_id)
        if resume is not None:
            resume.set()
        task = self._tasks.get(task_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        updated = await self.backend.update_background_task(
            task_id,
            status="cancelled",
            current_step="用户已取消",
            finished_at=time.time(),
        )
        if updated is not None:
            await self._emit_status(updated)
        return True, f"已取消后台任务 `{task_id}`。"

    async def get_task(self, task_id: str) -> Optional[BackgroundTaskRecord]:
        return await self.backend.get_background_task(task_id)

    async def list_tasks(
        self,
        *,
        status: Optional[BackgroundTaskStatus] = None,
        limit: int = 20,
    ) -> List[BackgroundTaskRecord]:
        return await self.backend.list_background_tasks(status=status, limit=limit)

    async def _emit_status(self, rec: BackgroundTaskRecord) -> None:
        # Parsing Office previews is expensive; only build attachment media on
        # terminal states where the shell actually renders them.
        result_media = (
            [MediaItem(**item) for item in collect_media(rec.result_files)]
            if rec.status in _TERMINAL_TASK_STATUSES
            else []
        )
        checkpoint = rec.checkpoint if isinstance(rec.checkpoint, dict) else {}
        wiki_topic_path = str(checkpoint.get("wiki_topic_path") or "")
        wiki_topic_title = str(checkpoint.get("wiki_topic_title") or "")
        rework_count = max(0, int(checkpoint.get("rework_count") or 0))
        sandbox_used = bool(checkpoint.get("sandbox_used"))
        ver_status, ver_issues = extract_task_verification(rec)
        if self.on_task_status is not None:
            payload = TaskStatusPayload(
                task_id=rec.task_id,
                origin_turn_id=str(checkpoint.get("origin_turn_id") or ""),
                title=rec.title,
                status=rec.status,
                progress_pct=rec.progress_pct,
                current_step=rec.current_step,
                active_count=self.active_count(),
                result_summary=rec.result_summary,
                artifact_path=rec.artifact_path,
                bundle_path=rec.bundle_path,
                result_files=list(rec.result_files),
                result_media=result_media,
                wiki_topic_path=wiki_topic_path,
                wiki_topic_title=wiki_topic_title,
                rework_count=rework_count,
                sandbox_used=sandbox_used,
                error_message=rec.error_message,
                verification_status=ver_status,
                verification_issues=ver_issues,
            )
            try:
                await self.on_task_status(payload)
            except Exception:
                logger.debug("Failed emitting task.status for %s", rec.task_id)
        if self.on_task_state_changed is not None:
            state = rec.watchdog_state if isinstance(rec.watchdog_state, dict) else {}
            try:
                await self.on_task_state_changed(
                    TaskStateChangedPayload(
                        task_id=rec.task_id,
                        title=rec.title,
                        status=rec.status,
                        current_step=rec.current_step,
                        progress_pct=rec.progress_pct,
                        block_reason=str(
                            state.get("block_reason")
                            or (
                                rec.current_step
                                if rec.status in ("waiting_approval", "waiting_input")
                                else ""
                            )
                            or rec.error_message
                            or ""
                        ),
                        watchdog_reason=str(state.get("last_reason") or ""),
                        rework_count=rework_count,
                        sandbox_used=sandbox_used,
                        result_refs=list(rec.result_refs),
                        bundle_path=rec.bundle_path,
                        result_files=list(rec.result_files),
                        result_media=result_media,
                        wiki_topic_path=wiki_topic_path,
                        wiki_topic_title=wiki_topic_title,
                        verification_status=ver_status,
                        verification_issues=ver_issues,
                    )
                )
            except Exception:
                logger.debug("Failed emitting task.state_changed for %s", rec.task_id)

    def _build_sub_registry(
        self,
        record: Optional[BackgroundTaskRecord] = None,
        *,
        mandate: Optional[WorkerMandate] = None,
        strict_packs: bool = False,
    ) -> ToolRegistry:
        mandate = mandate or WorkerMandate.from_dict(
            record.mandate if record is not None else {}
        )
        if not mandate.allowed_packs and not strict_packs:
            # Legacy/low-level submits keep the pre-orchestration full worker
            # surface; Router dispatch always supplies explicit packs. A
            # WorkerProfile that deliberately clears packs must never fall
            # through to this legacy full surface.
            sub = ToolRegistry()
            for tool in self.tool_registry.list_tools():
                if tool.name in ("bg_task_submit", "task_dispatch", "screen_understand"):
                    continue
                sub.register(tool, deferred=self.tool_registry.is_deferred(tool.name))
        else:
            sub = build_worker_registry(self.tool_registry, mandate.allowed_packs)
        if (
            record is not None
            and "media_studio" not in mandate.allowed_packs
            and sub.get("web_image_search") is not None
            and not task_requests_visual_media(record.goal_prompt, record.title)
        ):
            # Factual web_research tasks (weather, news, reports) must not
            # expose web_image_search, preventing preview models from emitting
            # probe/stray image downloads that pollute task artifacts.
            sub.unregister("web_image_search")
        return sub

    def _resolve_bg_profile_name(self) -> Optional[str]:
        try:
            cur = self.llm_router.get_profile()
            if cur.provider == "mock":
                return None
        except Exception:
            pass
        if self.config.has_explicit_routing:
            from brain.llm.gateway import resolve_fast_worker_slot

            fast_slot = resolve_fast_worker_slot(self.config)
            if fast_slot:
                return fast_slot
            return "@slot:worker"
        return None

    def _resolve_worker_phase_profile(self, phase: str) -> Optional[str]:
        """Pick a model per cognitive phase, with a worker -> chat cascade.

        `plan`/`replan` may use a stronger reasoner; `execute` prefers fast
        worker/fast_utility execution; `critic` uses the review route.
        """
        phase_clean = (phase or "execute").strip().lower()
        slot = {
            "plan": "worker_planner",
            "replan": "worker_planner",
            "critic": "worker_critic",
        }.get(phase_clean)
        if slot is None:
            return self._resolve_bg_profile_name()
        if not self.config.has_explicit_routing:
            return self._resolve_bg_profile_name()
        route = getattr(self.config.model_routing, slot, None)
        if route is None or not route.provider or not route.model:
            return "@slot:worker"
        return f"@slot:{slot}"

    async def _humanize_failure(
        self, record: BackgroundTaskRecord, raw_error: str
    ) -> str:
        """One short, user-facing reason. Raw errors stay in error_message."""
        lower = (raw_error or "").lower()
        fallback = friendly_failure_fallback(raw_error)
        try:
            cur = self.llm_router.get_profile()
            if cur.provider == "mock" or not self.config.has_explicit_routing:
                return fallback
            prompt = (
                "用一句中文告诉用户后台任务为什么没完成，最多 40 字；"
                "不要出现错误码、堆栈、文件路径或英文技术名词。\n"
                f"任务：{record.title}\n原始错误：{str(raw_error)[:800]}"
            )

            async def _ask() -> str:
                chunks: List[str] = []
                async for token in self.llm_router.stream_chat(
                    [{"role": "user", "content": prompt}],
                    profile_name="@slot:fast_utility",
                ):
                    chunks.append(token)
                    if sum(len(c) for c in chunks) > 160:
                        break
                return " ".join("".join(chunks).split())

            text = await asyncio.wait_for(_ask(), timeout=6.0)
            if text:
                return text[:80]
        except Exception:
            logger.debug("Failure humanization skipped", exc_info=True)
        return fallback

    @staticmethod
    def _collect_result_files(trace_steps: list) -> List[str]:
        """Backward-compatible alias; implementation lives in brain.worker_bundle."""
        return collect_result_files(trace_steps)

    async def _record_bg_usage(
        self,
        session_id: str,
        task_id: str,
        usages: List[LLMUsage],
        *,
        slot: str = "bg_task",
    ) -> None:
        if not usages:
            return
        total_tokens = 0
        for u in usages:
            if (
                u.total_tokens <= 0
                and u.prompt_tokens <= 0
                and u.completion_tokens <= 0
                and u.estimated_cost_cny <= 0
            ):
                continue
            total_tokens += u.total_tokens or (u.prompt_tokens + u.completion_tokens)
            await self.backend.add_usage_record(
                UsageLedgerRecord(
                    session_id=session_id,
                    turn_id=task_id,
                    profile=u.profile,
                    provider=u.provider,
                    slot=slot,
                    model=u.model,
                    prompt_tokens=u.prompt_tokens,
                    prompt_cache_hit_tokens=u.prompt_cache_hit_tokens,
                    cached_input_tokens=u.cached_input_tokens or u.prompt_cache_hit_tokens,
                    completion_tokens=u.completion_tokens,
                    estimated_cost_cny=u.estimated_cost_cny,
                )
            )
        alert_cfg = self.config.tools.usage_alert
        if not alert_cfg.enabled or self.on_soft_alert is None or total_tokens <= 0:
            return
        lt = time.localtime()
        day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        summary = await self.backend.get_usage_summary(since_ts=day_start)
        reasons: List[str] = []
        if alert_cfg.turn_warn_tokens > 0 and total_tokens >= alert_cfg.turn_warn_tokens:
            reasons.append(f"后台任务消耗 {total_tokens} tokens（提醒阈值 {alert_cfg.turn_warn_tokens}）")
        if alert_cfg.daily_warn_cny > 0 and summary.total_cost_cny >= alert_cfg.daily_warn_cny:
            reasons.append(
                f"今日累计估算 ¥{summary.total_cost_cny:.4f}（提醒阈值 ¥{alert_cfg.daily_warn_cny:.2f}）"
            )
        if reasons:
            try:
                await self.on_soft_alert(f"后台任务用量软提醒：{'；'.join(reasons)}。")
            except Exception:
                pass

    async def _archive_work_history(
        self,
        record: BackgroundTaskRecord,
        summary_text: str,
        trace_steps: list,
        *,
        status: str,
    ) -> None:
        trace_payload = [
            {
                "step": s.step,
                "tool": s.tool_name,
                "args": s.arguments,
                "risk": s.risk_level,
                "status": s.status,
                "summary": s.summary,
                "elapsed_ms": s.elapsed_ms,
                "media_paths": list(getattr(s, "media_paths", []) or []),
            }
            for s in trace_steps
        ]
        await self.backend.add_work_history(
            WorkHistoryRecord(
                work_id=new_work_id(),
                session_id=record.source_session_id,
                turn_id=record.task_id,
                goal=record.title[:200],
                result_summary=summary_text[:300],
                trace_json=json.dumps(trace_payload, ensure_ascii=False),
                step_count=len(trace_steps),
                status=status,
            )
        )

    async def _deliver_completion(
        self,
        record: BackgroundTaskRecord,
        summary_text: str,
        artifact_path: str,
    ) -> None:
        cp = dict(record.checkpoint or {})
        ticket = self.ticket_store.get_ticket(record.task_id)
        deliver_handle = start_trace_span(
            resolve_trace_emitter(self), self.config,
            trace_id=cp.get("trace_id", ticket.trace_id if ticket else ""),
            ticket_id=record.task_id, turn_id=record.task_id,
            origin_turn_id=cp.get("origin_turn_id", ""),
            session_id=record.source_session_id,
            branch=ticket.current_event_branch if ticket else "main",
            run_mode=cp.get("run_mode", "prod"),
            phase="deliver", component="task_runner",
            worker_slug=cp.get("worker_slug", ""),
            summary=f"交付后台任务 {record.title}", output_preview=summary_text,
        )
        if self.on_notice is not None:
            notice = OutputProactiveNoticePayload(
                notice_id=new_notice_id(),
                task_id=record.task_id,
                kind="llm_summary",
                title=f"后台任务完成：{record.title}",
                content=summary_text[:300],
                created_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            try:
                await self.on_notice(notice)
            except Exception:
                logger.debug("Failed sending proactive notice for %s", record.task_id)

        if self.on_artifact_capsule is not None and artifact_path:
            capsule = OutputArtifactCapsulePayload(
                turn_id=record.task_id,
                title=f"{record.title}.md",
                path=artifact_path,
                media_type="text",
                actions=["quick_look", "copy_file", "reveal"],
            )
            try:
                await self.on_artifact_capsule(capsule)
            except Exception:
                logger.debug("Failed sending artifact capsule for %s", record.task_id)
        finish_trace_span(
            self.config, deliver_handle, outcome="ok",
            summary=f"交付后台任务 {record.title}", output_preview=summary_text,
            artifact_ref=artifact_path,
        )
