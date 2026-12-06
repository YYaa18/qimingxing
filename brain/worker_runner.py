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


_BG_TASK_SYSTEM_PROMPT = (
    "你是启明星（Qimingxing）后台异步长任务执行引擎。\n"
    "当前运行在独立隔离上下文中，主对话不受阻塞。\n"
    "请严谨调用可用工具收集与核实信息，禁止编造未观测的结果或路径；\n"
    "如果遇到需要用户确认的操作，请正常发起工具调用以触发原生审批弹窗。\n"
    "最终输出必须结果优先：先用 1-3 句给出结论与关键数字，再说明未完成/异常。"
    "产物文件由系统以附件卡片自动呈现，正文不要罗列绝对路径或文件清单；"
    "只生成用户要求的最终交付物，不要在输出目录制造校验/中间/临时文件；"
    "办公文件的表格键值匹配重命名（如按序号/票号改名 PDF）优先用 doc_match_rename 一步完成，"
    "它已产出副本与核对报告，不要拆成 sheet_transform + doc_rename 多步；"
    "除非任务目标明确要求配图、找图或下载照片，禁止调用 web_image_search 或附带无关图片；"
    "禁止复述工具调用步骤、内心独白、‘我将/我会先…’等过程性叙述。"
)


def compute_worker_progress_pct(
    *,
    prev_pct: int,
    step: Optional[int],
    limit: int,
    plan: Optional[WorkerPlan] = None,
    in_rework: bool = False,
) -> int:
    """Compute a strictly monotonic, milestone-aware progress percentage.

    Normal execution occupies [10, 88]; Critic verification starts at 90;
    rework occupies [93, 97]; completion is 100. Missing `step` values
    (e.g. server-side search callbacks or `ask_user`) never reset progress
    back to step 1.
    """
    floor = max(0, min(99, int(prev_pct or 0)))
    lim_val = max(1, int(limit or 1))
    if in_rework:
        step_val = max(1, int(step or 1))
        rework_pct = min(97, 93 + int(4 * step_val / lim_val))
        return max(floor, rework_pct)

    if step is not None and int(step) > 0:
        step_pct = min(85, 10 + int(75 * int(step) / lim_val))
    else:
        step_pct = floor

    plan_pct = 0
    if plan is not None and plan.milestones:
        total = len(plan.milestones)
        done = sum(1 for m in plan.milestones if m.status == "done")
        has_active = any(m.status == "in_progress" for m in plan.milestones)
        if done >= total:
            plan_pct = 86
        else:
            slice_span = 74.0 / total
            raw = 12.0 + done * slice_span
            if has_active:
                raw += 0.25 * slice_span
            plan_pct = min(85, int(raw))

    candidate = max(plan_pct, step_pct)
    return min(88, max(floor, candidate))

_RESULT_HEADING_RE = re.compile(
    r"^\s*(?:#{1,4}\s*)?(?:结论|结果|交付结果|核对结果|最终结果|交付物)\s*[:：]?\s*$",
    re.MULTILINE,
)
_PROCESS_LEAD_RE = re.compile(
    r"^\s*(?:"
    r"我(?:先|会|将|已经|已|来|再)|"
    r"首先|接下来|现在|第一步|让我|下面我|先(?:列出|读取|查看|检查|扫描|枚举)"
    r")[^\n]{0,160}[。\n]",
)


def clean_result_narration(text: str) -> str:
    """Drop a process preface before the real result section.

    Workers occasionally open with "我先列出目录…" before the actual
    conclusion. Prefer an explicit result heading; otherwise strip one
    leading process sentence so summaries start with the deliverable.
    """
    cleaned = str(text or "").strip()
    if not cleaned:
        return cleaned
    cleaned, dsml_calls = parse_dsml_tool_calls(cleaned)
    if dsml_calls and not cleaned:
        cleaned = "任务已完成，但上游返回了无法解析的工具调用；建议重试。"
    elif "<｜｜DSML" in cleaned:
        cleaned = re.sub(r"<[^>]*DSML[^>]*>.*?</[^>]*DSML[^>]*>", "", cleaned, flags=re.DOTALL)
        cleaned = re.sub(r"<[^>]*DSML[^>]*>", "", cleaned).strip()
        if not cleaned:
            cleaned = "任务已完成，但上游返回了无法解析的工具调用；建议重试。"
    cleaned = re.sub(r"^\*{1,3}\s+", "", cleaned)
    match = _RESULT_HEADING_RE.search(cleaned, 0, min(len(cleaned), 400))
    if match and match.start() > 0:
        cleaned = cleaned[match.start():].lstrip()
        cleaned = re.sub(r"^#{1,4}\s*", "", cleaned, count=1).lstrip()
        heading_end = cleaned.find("\n")
        if heading_end >= 0:
            cleaned = cleaned[heading_end + 1:].lstrip()
    for _ in range(2):
        stripped = _PROCESS_LEAD_RE.sub("", cleaned, count=1)
        if stripped == cleaned:
            break
        stripped = stripped.lstrip()
        if not stripped:
            break
        cleaned = stripped
    return cleaned.strip()


def result_summary_preview(text: str, limit: int = 500) -> str:
    """Truncate for the live card at a sentence boundary, not mid-word."""
    cleaned = str(text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    head = cleaned[: max(1, limit - 2)]
    cut = max(
        head.rfind("\n"),
        head.rfind("。"),
        head.rfind("；"),
        head.rfind("！"),
        head.rfind("？"),
    )
    if cut >= int(limit * 0.55):
        return (head[: cut + 1].rstrip() + "\n…")[:limit]
    return (head.rstrip() + "…")[:limit]


def build_rework_messages(
    messages: List[Dict[str, Any]],
    summary_text: str,
    instruction: str,
) -> List[Dict[str, Any]]:
    """Add a rework turn without breaking strict user/assistant alternation.

    The previous draft is inserted as an assistant message so the model can
    point at exactly what the Critic rejected. Appending a second user message
    directly after the goal is rejected by strict providers (DeepSeek 400).
    """
    draft = (summary_text or "").strip()[:12000] or "（上一版交付草稿为空）"
    return list(messages) + [
        {"role": "assistant", "content": draft},
        {"role": "user", "content": instruction},
    ]


def with_doc_key_facts(summary_text: str, trace_steps: list) -> str:
    """Guarantee the invoice workflow leads with its deterministic numbers."""
    match_fact = next(
        (
            step.summary
            for step in reversed(trace_steps)
            if getattr(step, "tool_name", "") == "doc_match_rename"
            and getattr(step, "status", "") == "ok"
            and getattr(step, "summary", "")
        ),
        "",
    )
    if match_fact and "关键数字" not in summary_text[:80]:
        return f"关键数字：{match_fact}\n\n{summary_text}"
    return summary_text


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
        mandate = WorkerMandate.from_dict(record.mandate)
        if mandate.surface_write_policy != "direct":
            # Archiving is a persistent Wiki write even though it is not a
            # tool call. Read-only/proposal-only Workers must never trigger it.
            return
        store = getattr(self, "wiki_store", None)
        if store is None or not self.config.wiki.enabled or not verify_ok:
            return
        if not self.config.wiki.auto_compile_enabled:
            return
        from brain.wiki.compiler import WikiCompiler

        summary = (summary_text or "").strip()
        if not summary:
            return
        urls = list(
            dict.fromkeys(
                re.findall(r"https?://[^\s)\]>]+", summary)
            )
        )[:5]
        # No decision backend: be conservative and only archive substantial
        # results or results with external sources.
        worth = len(summary) >= 200 or bool(urls)
        append_journal = True
        target_topic = "__new_topic__"
        decision_router = getattr(self, "decision_router", None)
        if decision_router is not None and getattr(
            decision_router, "available", False
        ):
            try:
                topics = await store.list_pages(kind="topic", limit=30)
                options = ["__new_topic__"] + [
                    page["path"][len("topics/") : -3]
                    for page in topics
                    if page["path"].startswith("topics/")
                    and page["path"].endswith(".md")
                ][:20]
                answers, decision_usage, backend = await decision_router.decide(
                    state={
                        "goal": record.goal_prompt[:1500],
                        "summary": summary[:2500],
                        "topics": [
                            {
                                "slug": page["path"][
                                    len("topics/") : -3
                                ],
                                "title": page["title"],
                                "summary": page["summary"],
                            }
                            for page in topics[:20]
                        ],
                    },
                    questions={
                        "worth_archiving": {
                            "type": "noul",
                            "question": (
                                "Is this task result worth compiling into "
                                "the long-term wiki?"
                            ),
                        },
                        "target_topic": {
                            "type": "choice",
                            "question": (
                                "Choose the most relevant existing topic, "
                                "or __new_topic__ if none fits."
                            ),
                            "options": options,
                        },
                        "append_journal": {
                            "type": "noul",
                            "question": (
                                "Should this task be appended to today's "
                                "journal?"
                            ),
                        },
                    },
                    timeout_sec=min(2.0, self.config.decision.timeout_sec),
                )
                if decision_usage is not None and (
                    int(decision_usage.prompt_tokens or 0)
                    + int(decision_usage.completion_tokens or 0)
                    > 0
                    or float(decision_usage.estimated_cost_cny or 0.0) > 0.0
                ):
                    await self._record_bg_usage(
                        record.source_session_id,
                        record.task_id,
                        [decision_usage],
                        slot="decision",
                    )
                if backend != "fast_utility" and answers:
                    worth_answer = answers.get("worth_archiving")
                    worth = bool(
                        worth_answer
                        and (worth_answer.noul or 0.0)
                        >= self.config.wiki.write_min_noul
                    )
                    journal_answer = answers.get("append_journal")
                    append_journal = bool(
                        journal_answer
                        and (journal_answer.noul or 0.0)
                        >= self.config.wiki.journal_min_noul
                    )
                    target_answer = answers.get("target_topic")
                    if (
                        target_answer is not None
                        and target_answer.choice
                    ):
                        target_topic = target_answer.choice
            except Exception:
                logger.debug("Wiki write gate degraded", exc_info=True)
        if not worth and not append_journal:
            return
        try:
            if worth:
                compiler = WikiCompiler(store, self.llm_router)
                result = await compiler.compile_topic(
                    goal=record.goal_prompt,
                    summary=summary,
                    task_id=record.task_id,
                    source_urls=urls,
                    target_topic=target_topic,
                    trace_steps=trace_steps,
                    append_journal=append_journal,
                )
                checkpoint = dict(record.checkpoint or {})
                checkpoint["wiki_topic_path"] = result.get("topic_path", "")
                checkpoint["wiki_topic_title"] = result.get("title", "")
                record.checkpoint = checkpoint
                updated = await self.backend.update_background_task(
                    record.task_id,
                    checkpoint=checkpoint,
                    last_heartbeat_at=time.time(),
                )
                if updated is not None:
                    await self._emit_status(updated)
            elif append_journal:
                await store.append_journal(
                    date=time.strftime("%Y-%m-%d"),
                    lines=[f"《{record.title[:80]}》：{summary[:220]}"],
                )
        except Exception:
            logger.warning(
                "Wiki auto-compile failed for %s", record.task_id, exc_info=True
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
        if not self.config.background_tasks.plan_enabled:
            return None, None
        if max_steps < 6 or self._worker_is_mock():
            return None, None
        profile_name = self._resolve_worker_phase_profile("plan")
        from brain.worker import worker_budget_rejection

        budget_reason = worker_budget_rejection(
            mandate or WorkerMandate.from_dict(record.mandate),
            usages or [],
            profile=self.llm_router.get_profile(profile_name),
        )
        if budget_reason:
            logger.info("Worker planning skipped for %s: %s", record.task_id, budget_reason)
            return None, None
        try:
            result = await asyncio.wait_for(
                network_restricted_router(
                    self.llm_router,
                    mandate or WorkerMandate.from_dict(record.mandate),
                    profile_name,
                ).complete_with_tools(
                    build_plan_messages(record.goal_prompt, context_text),
                    [],
                    profile_name=profile_name,
                ),
                timeout=45.0,
            )
        except Exception:
            logger.warning("Worker planning call failed; continuing without a plan", exc_info=True)
            return None, None
        plan = parse_worker_plan(result.content or "", record.goal_prompt)
        if plan is None:
            logger.info("Worker planner returned no parseable plan; continuing without one")
        return plan, result.usage

    async def apply_plan_update(
        self,
        task_id: str,
        arguments: Dict[str, Any],
        *,
        record: Optional[BackgroundTaskRecord] = None,
    ) -> ToolResult:
        """Apply a `plan_update` tool call and surface milestone progress."""
        latest = record
        if latest is None:
            latest = await self.backend.get_background_task(task_id)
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
        latest.checkpoint = checkpoint
        label = plan.progress_label() or "执行计划已更新"
        mandate_limit = max(
            1,
            int((latest.mandate or {}).get("max_steps") or 24),
        )
        cp_step = int(checkpoint.get("step") or 0) or None
        plan_pct = compute_worker_progress_pct(
            prev_pct=int(latest.progress_pct or 0),
            step=cp_step,
            limit=mandate_limit,
            plan=plan,
        )
        updated = await self.backend.update_background_task(
            task_id,
            status="running",
            progress_pct=plan_pct,
            current_step=label,
            checkpoint=checkpoint,
            last_heartbeat_at=time.time(),
        )
        if updated is not None:
            latest.progress_pct = updated.progress_pct
            await self._emit_status(updated)
        return ToolResult(
            ok=True,
            output=plan.reminder_text(),
            summary=label,
            status="ok",
            metadata={"plan_revision": plan.revision},
        )

    async def _run_task(
        self,
        record: BackgroundTaskRecord,
        cancel_ev: asyncio.Event,
    ) -> None:
        task_id = record.task_id
        base_mandate = WorkerMandate.from_dict(record.mandate)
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
                mandate.max_steps = min(mandate.max_steps, worker_spec.model.max_steps)
                mandate.max_reworks = min(mandate.max_reworks, worker_spec.model.max_reworks)
                mandate.max_cost_cny = min(mandate.max_cost_cny, worker_spec.model.max_cost_cny)
                mandate.max_wall_seconds = min(
                    mandate.max_wall_seconds, worker_spec.model.max_wall_seconds
                )
                mandate.allow_network = mandate.allow_network and worker_spec.mandate.allow_network
                if worker_spec.mandate.shell_policy == "deny" or mandate.shell_policy == "deny":
                    mandate.shell_policy = "deny"
                elif worker_spec.mandate.shell_policy == "safe_only" or mandate.shell_policy == "safe_only":
                    mandate.shell_policy = "safe_only"
                else:
                    mandate.shell_policy = "confirm"
                surface_rank = {"direct": 0, "propose_diff": 1, "read_only": 2}
                mandate.surface_write_policy = max(
                    (mandate.surface_write_policy, worker_spec.mandate.surface_write_policy),
                    key=lambda policy: surface_rank.get(policy, 0),
                )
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
        trace_id = str(checkpoint.get("trace_id") or (initial_ticket.trace_id if initial_ticket else "") or "")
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
                    skill_visibility=(
                        profile_projection.skill_visibility
                        if profile_projection is not None
                        else "inherit"
                    ),
                    allowed_skill_tags=(
                        profile_projection.allowed_skill_tags
                        if profile_projection is not None
                        else None
                    ),
                    pinned_skill_ids=(
                        profile_projection.pinned_skill_ids
                        if profile_projection is not None
                        else None
                    ),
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

                sub_registry = self._build_sub_registry(
                    record,
                    mandate=mandate,
                    strict_packs=profile_projection is not None,
                )
                if self.config.background_tasks.plan_enabled:
                    sub_registry.register(PlanUpdateTool())
                if profile_projection is not None:
                    apply_tool_policy(
                        sub_registry, profile_projection, self.tool_registry
                    )
                if worker_spec is not None:
                    # The submitted mandate/sub_registry is the authority. A frozen
                    # WorkerSpec may narrow it, but must never add new capabilities.
                    apply_worker_spec_tool_policy(
                        sub_registry, worker_spec, sub_registry
                    )
                if worktree_handle is not None and sub_registry.get("shell_exec") is not None:
                    sub_registry.register(
                        ShellTool(
                            replace(
                                self.config.tools.shell,
                                default_cwd=str(worktree_handle.worktree_path),
                            )
                        )
                    )
                profile_name = (
                    worker_spec.model.profile_name
                    if worker_spec is not None and worker_spec.model.profile_name
                    else self._resolve_bg_profile_name()
                )

                def _profile_for_step(step_idx: int) -> Optional[str]:
                    if watchdog_replan_step["value"] == step_idx:
                        return self._resolve_worker_phase_profile("replan")
                    return profile_name

                executor = ToolExecutor(self.llm_router)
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
                    now = time.time()
                    latest = await self.backend.get_background_task(task_id)
                    state = dict(
                        latest.watchdog_state
                        if latest is not None and isinstance(latest.watchdog_state, dict)
                        else record.watchdog_state or {}
                    )
                    base_cp = (
                        latest.checkpoint
                        if latest is not None and isinstance(latest.checkpoint, dict)
                        else record.checkpoint
                    )
                    signature = hashlib.sha1(
                        json.dumps(
                            [step.tool_name, step.arguments],
                            ensure_ascii=False,
                            sort_keys=True,
                        ).encode("utf-8")
                    ).hexdigest()
                    if state.get("last_signature") == signature:
                        state["repeat_count"] = int(state.get("repeat_count") or 0) + 1
                        if state["repeat_count"] >= 2:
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
                    else:
                        state["repeat_count"] = 1
                        state["last_signature"] = signature
                    if step.status == "ok":
                        state["error_streak"] = 0
                        state["last_progress_at"] = now
                        state["last_progress_step"] = step_idx
                    else:
                        state["error_streak"] = int(state.get("error_streak") or 0) + 1
                    state["last_tool"] = step.tool_name
                    state["last_status"] = step.status
                    state.pop("active_phase", None)
                    state.pop("active_since", None)
                    record.watchdog_state = state

                    cp = {
                        **base_cp,
                        "step": step_idx,
                        "last_tool": step.tool_name,
                        "last_status": step.status,
                        "has_side_effect": bool(
                            base_cp.get("has_side_effect")
                            or step.tool_name in (
                                "shell_exec",
                                "macos_notes_create",
                                "macos_calendar_create",
                                "macos_reminders_create",
                                "macos_mail_draft",
                                "sheet_transform",
                                "pdf_ops",
                                "doc_generate",
                            )
                            or (
                                step.tool_name == "browser_act"
                                and str((step.arguments or {}).get("action") or "")
                                in ("click", "fill", "select", "press")
                            )
                        ),
                        "prompt_tokens_total": sum(u.prompt_tokens for u in usages),
                        "last_progress_at": state.get("last_progress_at"),
                        "last_heartbeat_at": now,
                    }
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
                    parent_span_id=worker_span_id,
                )

                messages: List[Dict[str, Any]] = [
                    {"role": "system", "content": _BG_TASK_SYSTEM_PROMPT},
                ]
                if worktree_handle is not None:
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                f"隔离工作目录：{worktree_handle.worktree_path}。"
                                "所有文件写入、测试和 shell_exec 都必须在此目录内；"
                                "shell_exec 的 cwd 已默认绑定到此目录，不要覆盖为其他路径。"
                            ),
                        }
                    )
                if context_bundle.text:
                    messages.append(
                        {"role": "system", "content": context_bundle.text}
                    )
                if profile_projection is not None and profile_projection.instructions:
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                f"[WorkerProfile:{profile_projection.profile_id} 执行约束]\n"
                                + profile_projection.instructions
                            ),
                        }
                    )
                if worker_spec is not None and worker_spec.output.system_instructions:
                    messages.append(
                        {
                            "role": "system",
                            "content": (
                                f"[WorkerSpec:{worker_spec.slug} 专职约束]\n"
                                + worker_spec.output.system_instructions
                            ),
                        }
                    )
                if plan is not None:
                    messages.append(
                        {"role": "system", "content": plan.render_for_prompt()}
                    )
                if resumed_with_plan and plan is not None:
                    messages.append(
                        {"role": "system", "content": plan.resume_hint()}
                    )
                messages.append({"role": "user", "content": record.goal_prompt})

                loop_res = await asyncio.wait_for(
                    executor.run(
                        messages=messages,
                        registry=sub_registry,
                        ctx=ctx,
                        profile_name=profile_name,
                        max_steps=max_steps,
                        profile_name_resolver=_profile_for_step,
                        thinking_effort=(
                            worker_spec.model.thinking_effort
                            if worker_spec is not None
                            else None
                        ),
                    ),
                    timeout=timeout_sec,
                )
                trace_steps = loop_res.trace_steps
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

                # Two-layer pre-delivery verification: deterministic structure
                # first, then an independent semantic Critic. One bounded rework
                # pass is allowed; we never silently claim a missing file.
                artifact_paths = await _collect_artifact_paths()
                pre_rework_state = artifact_state(artifact_paths)
                verify_ok, verify_issues = verify_delivery(
                    summary=summary_text,
                    artifact_paths=artifact_paths,
                    mandate=mandate,
                )
                acceptance_criteria = (
                    list(plan.acceptance_criteria) if plan is not None else []
                )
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

                def _emit_verifier(passed: bool, issues: List[str], *, component: str = "verifier:deterministic", usage: Any = None) -> None:
                    handle = _start_span(
                        phase="verify", component=component,
                        summary="交付验收通过" if passed else "交付验收未通过",
                        output_preview="; ".join(issues[:5]),
                    )
                    finish_trace_span(
                        self.config, handle,
                        outcome="ok" if passed else "error",
                        summary="交付验收通过" if passed else "交付验收未通过",
                        output_preview="; ".join(issues[:5]),
                        pitfall_code=None if passed else "VERIFIER_REJECT",
                        metrics=trace_metrics(usage, rework_count=int(checkpoint.get("rework_count") or 0)),
                    )

                _emit_verifier(verify_ok, verify_issues)

                async def _critic_pass(
                    paths: List[str],
                    *,
                    step_count: int,
                ) -> Optional[SemanticVerdict]:
                    nonlocal phase_routing_used, exec_usage_slot
                    if (
                        not self.config.background_tasks.critic_enabled
                        or self._worker_is_mock()
                        or (step_count < 3 and not paths)
                    ):
                        return None
                    from brain.worker import worker_budget_rejection

                    budget_reason = worker_budget_rejection(
                        mandate,
                        usages,
                        profile=self.llm_router.get_profile(
                            self._resolve_worker_phase_profile("critic")
                        ),
                    )
                    if budget_reason:
                        logger.info("Semantic Critic skipped for %s: %s", task_id, budget_reason)
                        return None
                    verify_pct = max(int(progress_state["pct"]), int(record.progress_pct or 0), 90)
                    progress_state["pct"] = verify_pct
                    record.progress_pct = verify_pct
                    verifying_rec = await self.backend.update_background_task(
                        task_id,
                        status="verifying",
                        progress_pct=verify_pct,
                        current_step="正在进行独立语义验收…",
                    )
                    if verifying_rec is not None:
                        await self._emit_status(verifying_rec)
                    verdict = await verify_semantic(
                        goal_prompt=record.goal_prompt,
                        acceptance_criteria=acceptance_criteria,
                        summary=summary_text,
                        artifact_paths=paths,
                        router=network_restricted_router(
                            self.llm_router,
                            mandate,
                            self._resolve_worker_phase_profile("critic"),
                        ),
                        profile_name=self._resolve_worker_phase_profile("critic"),
                        decision_router=getattr(self, "decision_router", None),
                        fastpass_noul=self.config.decision.critic_fastpass_noul,
                fastpass_score=self.config.decision.critic_fastpass_score,
                trace_context=_trace_context(),
            )
                    if (
                        int(verdict.usage.prompt_tokens or 0)
                        + int(verdict.usage.completion_tokens or 0)
                        > 0
                    ):
                        usages.append(verdict.usage)
                        # Record only this call. Passing the aggregate bucket
                        # would re-write the first Critic pass on rework.
                        await self._record_bg_usage(
                            record.source_session_id,
                            task_id,
                            [verdict.usage],
                            slot=(
                                "decision"
                                if verdict.usage.slot == "decision"
                                else "worker_critic"
                            ),
                        )
                        phase_routing_used = True
                        if usage_slot == "worker":
                            exec_usage_slot = "worker_exec"
                    if verdict.error:
                        logger.info(
                            "Semantic Critic degraded for %s: %s",
                            task_id,
                            verdict.error,
                        )
                    return verdict

                semantic = await _critic_pass(
                    artifact_paths, step_count=len(trace_steps)
                )
                if semantic is not None and not semantic.passed:
                    verify_ok = False
                    verify_issues.extend(
                        semantic.issues or ["独立验收 Critic 未通过"]
                    )
                while not verify_ok:
                    rework_checkpoint = await _checkpoint_with({})
                    rework_count = int(rework_checkpoint.get("rework_count") or 0)
                    max_reworks = max(0, min(5, int(mandate.max_reworks)))
                    if rework_count >= max_reworks:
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
                            phase="verify", outcome="error", pitfall_code="VERIFIER_REJECT",
                            metrics={"rework_count": rework_count},
                        )
                        if healthy_parent:
                            new_branch = f"rework-{rework_count}"
                            fork_handle = _start_span(
                                phase="verify", component="ticket:fork",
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
                                self.config, fork_handle, outcome="retried",
                                summary=f"Verifier 打回，切换到分支 {new_branch}",
                                output_preview="; ".join(verify_issues[:2]),
                                pitfall_code="DETOUR_WASTE",
                                metrics={"rework_count": rework_count},
                            )
                    progress_state["in_rework"] = True
                    rework_pct = max(int(progress_state["pct"]), int(record.progress_pct or 0), 93)
                    progress_state["pct"] = rework_pct
                    record.progress_pct = rework_pct
                    rework_rec = await self.backend.update_background_task(
                        task_id,
                        status="verifying",
                        progress_pct=rework_pct,
                        current_step=f"交付自检未通过，正在返工（{rework_count}/{max_reworks}）…",
                        checkpoint=rework_checkpoint,
                    )
                    if rework_rec is not None:
                        await self._emit_status(rework_rec)
                    rework_instruction = (
                        "交付验收发现以下问题，请仅修正它们并重新给出最终结论，"
                        "不要编造或声称未真实生成的文件；上一版草稿中的过程叙述不要重复：\n- "
                        + "\n- ".join(verify_issues[:5])
                    )
                    if semantic is not None and semantic.rework_hint:
                        rework_instruction += (
                            "\n定向返工提示：" + semantic.rework_hint[:300]
                        )
                    rework_instruction += (
                        "\n\n" + describe_deliverable_disk_state(trace_steps)
                    )
                    rework_messages = build_rework_messages(
                        messages, summary_text, rework_instruction
                    )
                    if trace_id:
                        try:
                            from brain.telemetry.digest import build_model_trace_digest

                            query_service = getattr(self, "trace_query_service", None)
                            if query_service is not None:
                                trace = query_service.get_trace(trace_id, limit=200)
                                if inspect.isawaitable(trace):
                                    trace = await trace
                                digest = build_model_trace_digest(
                                    trace, budget_tokens=800, focus="pitfalls"
                                )
                                if digest:
                                    rework_messages.append({
                                        "role": "system",
                                        "content": f"【刚发生的踩坑简报】\n{digest}",
                                    })
                        except Exception:
                            logger.debug("Trace rework digest unavailable", exc_info=True)
                    # Replan/rework is a cognition phase: use the planner route
                    # and book its cost separately from normal execution.
                    pre_rework_state = artifact_state(artifact_paths)
                    rework_done = True
                    replan_profile = self._resolve_worker_phase_profile("replan")
                    rework = await asyncio.wait_for(
                        executor.run(
                            messages=rework_messages,
                            registry=sub_registry,
                            ctx=ctx,
                            profile_name=replan_profile,
                            max_steps=min(3, max_steps),
                        ),
                        timeout=min(120.0, float(timeout_sec)),
                    )
                    trace_steps.extend(rework.trace_steps)
                    new_rework_usages = list(rework.usages)
                    rework_usages.extend(new_rework_usages)
                    if new_rework_usages:
                        phase_routing_used = True
                        if usage_slot == "worker":
                            exec_usage_slot = "worker_exec"
                        await self._record_bg_usage(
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
                    artifact_paths = await _collect_artifact_paths()
                    disk_ok, disk_issue = verify_rework_disk_change(
                        pre_rework_state,
                        artifact_paths,
                        rework.final_text or "",
                    )
                    verify_ok, verify_issues = verify_delivery(
                        summary=summary_text,
                        artifact_paths=artifact_paths,
                        mandate=mandate,
                    )
                    if worker_spec is not None:
                        spec_ok, spec_issues = worker_spec.verify_output(summary_text)
                        if not spec_ok:
                            verify_ok = False
                            verify_issues.extend(spec_issues)
                    if not disk_ok:
                        verify_ok = False
                        verify_issues.append(disk_issue)
                    semantic = await _critic_pass(
                        artifact_paths, step_count=len(trace_steps)
                    )
                    if semantic is not None and not semantic.passed:
                        verify_ok = False
                        verify_issues.extend(
                            semantic.issues or ["独立验收 Critic 未通过"]
                        )

                if not verify_ok:
                    summary_text = (
                        "⚠️ 交付自检未通过："
                        + "；".join(verify_issues[:3])
                        + "\n\n"
                        + summary_text
                    )


                _emit_verifier(verify_ok, verify_issues, component="verifier:rework")
                summary_text = clean_result_narration(summary_text)
                summary_text = with_doc_key_facts(summary_text, trace_steps)
                artifact_path = write_report_artifact(
                    self.artifact_dir, record, summary_text
                )
                bundle_path = str(Path(artifact_path).parent)
                result_files = [artifact_path] + copy_task_results(
                    Path(bundle_path), await _collect_artifact_paths()
                )
                refs = [result_ref(task_id, "report"), artifact_ref(task_id, artifact_path)]
                seen_steps = set()
                for trace_step in trace_steps[-10:]:
                    step_no = int(getattr(trace_step, "step", 0) or 0)
                    if step_no <= 0 or step_no in seen_steps:
                        continue
                    seen_steps.add(step_no)
                    refs.append(result_ref(task_id, f"step_{step_no}"))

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
                lines = [
                    "任务被 Watchdog 中止，已保存中止前的执行现场。",
                    f"原因: {cur.error_message or '无解循环'}",
                    "",
                    "最近步骤:",
                ]
                for step in trace_steps[-8:]:
                    lines.append(
                        f"- step {step.step}: {step.tool_name} -> {step.status}: {step.summary[:120]}"
                    )
                partial = "\n".join(lines)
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

