from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Sequence

OutcomeKind = Literal["complete", "partial", "blocked", "failed", "cancelled", "pending"]
VerificationStatus = Literal["passed", "rejected", "unverified", "not_required"]

_META_TOOLS = frozenset({"plan_update", "tool_expand"})

_FALLBACK_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{12,}|Bearer\s+[A-Za-z0-9._\-]{12,}|"
    r"(?:api[_-]?key|token|secret|password)\s*[=:]\s*['\"]?[A-Za-z0-9._\-]{8,}['\"]?)",
    re.IGNORECASE,
)

_KNOWN_STOP_REASONS = frozenset(
    {
        "completed",
        "budget_exceeded",
        "max_steps",
        "circuit_breaker",
        "plugin_rejected",
        "escalated",
        "empty_output",
        "timeout",
        "cancelled",
        "exception",
    }
)

_STOP_REASON_LABELS: Dict[str, str] = {
    "completed": "执行结束",
    "budget_exceeded": "运行预算已用尽",
    "max_steps": "已达到最大执行步数上限",
    "circuit_breaker": "工具连续异常触发断路器保护",
    "plugin_rejected": "插件或权限策略拒绝继续执行",
    "escalated": "执行请求升级交接，未在当前 Worker 完成交付",
    "empty_output": "模型返回空输出，无有效交付成果",
    "timeout": "后台任务执行超时",
    "cancelled": "任务已取消",
    "exception": "执行过程中发生异常",
}

_NON_SKILL_BLAME_STOP_REASONS = frozenset(
    {
        "budget_exceeded",
        "plugin_rejected",
        "escalated",
        "timeout",
        "cancelled",
    }
)


def redact_and_clip(
    text: Any,
    redactor: Optional[Callable[[str], str]] = None,
    *,
    limit: int = 240,
) -> str:
    """Redact secrets and clip text to a bounded single/multi-line summary."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if callable(redactor):
        try:
            raw = str(redactor(raw) or "")
        except Exception:
            pass
    raw = _FALLBACK_SECRET_RE.sub("[REDACTED]", raw)
    if len(raw) > limit:
        return raw[: max(1, limit - 1)].rstrip() + "…"
    return raw


def normalize_stop_reason(raw: Any) -> str:
    """Normalize executor stop reason while preserving sanitized unknown values."""
    text = str(raw or "").strip()
    if not text:
        return "unknown"
    lowered = text.lower()
    if lowered in _KNOWN_STOP_REASONS:
        return lowered
    cleaned = re.sub(r"[^a-z0-9_.\-]", "_", lowered)[:48].strip("_")
    return cleaned or "unknown"


def _is_valid_deliverable_file(raw_path: str) -> bool:
    try:
        path = Path(raw_path).expanduser().resolve()
    except OSError:
        return False
    if not path.is_file():
        return False
    if path.name == "report.md":
        return False
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def collect_credible_evidence(
    trace_steps: Sequence[Any],
    artifact_paths: Iterable[str],
    *,
    redactor: Optional[Callable[[str], str]] = None,
) -> tuple[List[str], List[str], bool]:
    """Identify independent credible evidence (verified files + successful non-meta tool steps).

    Auto-generated report covers, error messages, and bare model self-assertions
    do not count as independent evidence.
    """
    valid_files: List[str] = []
    seen_files: set[str] = set()
    for raw in artifact_paths:
        text = str(raw or "").strip()
        if not text or not _is_valid_deliverable_file(text):
            continue
        try:
            resolved = str(Path(text).expanduser().resolve())
        except OSError:
            continue
        if resolved in seen_files:
            continue
        seen_files.add(resolved)
        valid_files.append(resolved)

    evidence_refs: List[str] = []
    for path_str in valid_files[:10]:
        p = Path(path_str)
        evidence_refs.append(redact_and_clip(f"file:{p.name}", redactor, limit=160))

    ok_tool_steps = 0
    for step in trace_steps:
        if getattr(step, "status", "") != "ok":
            continue
        tool_name = str(getattr(step, "tool_name", "") or "").strip()
        if not tool_name or tool_name in _META_TOOLS:
            continue
        ok_tool_steps += 1
        if len(evidence_refs) < 20:
            step_num = getattr(step, "step", ok_tool_steps)
            step_summary = redact_and_clip(
                getattr(step, "summary", "") or "",
                redactor,
                limit=100,
            )
            ref = f"step:{step_num}:{tool_name}"
            if step_summary:
                ref = f"{ref} ({step_summary})"
            evidence_refs.append(redact_and_clip(ref, redactor, limit=160))

    has_credible_evidence = bool(valid_files) or ok_tool_steps > 0
    return valid_files, evidence_refs, has_credible_evidence


@dataclass
class ExecutionStopAssessment:
    stop_reason: str
    can_verify: bool
    is_abnormal_stop: bool
    has_partial_evidence: bool
    valid_files: List[str] = field(default_factory=list)
    evidence_refs: List[str] = field(default_factory=list)
    reason: str = ""
    has_accepted_handoff: bool = False


def classify_execution_stop(
    *,
    stopped_reason: Any,
    final_text: str,
    trace_steps: Sequence[Any],
    artifact_paths: Iterable[str],
    checkpoint: Optional[Dict[str, Any]] = None,
    redactor: Optional[Callable[[str], str]] = None,
) -> ExecutionStopAssessment:
    """Classify the executor stop reason before cleanup or summary generation."""
    norm_reason = normalize_stop_reason(stopped_reason)
    text = str(final_text or "").strip()
    valid_files, evidence_refs, has_partial = collect_credible_evidence(
        trace_steps, artifact_paths, redactor=redactor
    )
    cp = checkpoint if isinstance(checkpoint, dict) else {}
    has_accepted_handoff = bool(
        cp.get("handoff_task_id") or cp.get("handoff_accepted")
    )

    if norm_reason == "completed":
        if not text and not valid_files:
            return ExecutionStopAssessment(
                stop_reason="empty_output",
                can_verify=False,
                is_abnormal_stop=True,
                has_partial_evidence=has_partial,
                valid_files=valid_files,
                evidence_refs=evidence_refs,
                reason=_STOP_REASON_LABELS["empty_output"],
                has_accepted_handoff=has_accepted_handoff,
            )
        return ExecutionStopAssessment(
            stop_reason="completed",
            can_verify=True,
            is_abnormal_stop=False,
            has_partial_evidence=has_partial,
            valid_files=valid_files,
            evidence_refs=evidence_refs,
            reason=_STOP_REASON_LABELS["completed"],
            has_accepted_handoff=has_accepted_handoff,
        )

    base_label = _STOP_REASON_LABELS.get(
        norm_reason, f"执行因未知原因中止（{norm_reason}）"
    )
    if norm_reason == "budget_exceeded" and text:
        reason = redact_and_clip(text, redactor, limit=240)
    elif norm_reason == "escalated" and has_accepted_handoff:
        reason = "任务已受理交接，等待交接方继续处理"
    else:
        reason = redact_and_clip(base_label, redactor, limit=240)

    return ExecutionStopAssessment(
        stop_reason=norm_reason,
        can_verify=False,
        is_abnormal_stop=True,
        has_partial_evidence=has_partial,
        valid_files=valid_files,
        evidence_refs=evidence_refs,
        reason=reason,
        has_accepted_handoff=has_accepted_handoff,
    )


@dataclass
class WorkerOutcome:
    """Unified terminal outcome consumed by status, history, ticket, trace, and learning."""

    task_status: str  # "completed" | "failed" | "cancelled"
    kind: OutcomeKind
    stop_reason: str
    verification: VerificationStatus
    reason: str = ""
    issues: List[str] = field(default_factory=list)
    evidence_refs: List[str] = field(default_factory=list)
    remaining: List[str] = field(default_factory=list)
    next_action: str = ""
    current_step: str = ""
    error_message: str = ""
    progress_pct: int = 0
    work_history_status: str = "error"
    ticket_status: str = "failed"
    ticket_reason: str = "worker_failed"
    span_outcome: str = "error"
    pitfall_code: Optional[str] = None
    should_blame_skills: bool = False
    allow_success_learning: bool = False
    allow_pitfall_learning: bool = False
    pitfall_signal: str = ""
    version: int = 1

    def to_checkpoint_dict(
        self,
        redactor: Optional[Callable[[str], str]] = None,
    ) -> Dict[str, Any]:
        return {
            "version": self.version,
            "kind": self.kind,
            "stop_reason": self.stop_reason,
            "verification": self.verification,
            "reason": redact_and_clip(self.reason, redactor, limit=240),
            "issues": [
                redact_and_clip(item, redactor, limit=240)
                for item in self.issues[:10]
                if str(item).strip()
            ],
            "evidence_refs": [
                redact_and_clip(item, redactor, limit=200)
                for item in self.evidence_refs[:20]
                if str(item).strip()
            ],
            "remaining": [
                redact_and_clip(item, redactor, limit=240)
                for item in self.remaining[:10]
                if str(item).strip()
            ],
            "next_action": redact_and_clip(self.next_action, redactor, limit=240),
        }


def _default_next_action(
    *,
    kind: OutcomeKind,
    stop_reason: str,
    verification: VerificationStatus,
    valid_files: Sequence[str],
) -> str:
    if kind == "complete":
        return ""
    if kind == "cancelled":
        return "任务已取消；已生成的本地文件与已执行动作已保留，如需调整请重新发起任务。"
    if stop_reason == "budget_exceeded":
        if valid_files:
            return "已保留现有成果文件；如需补齐剩余项，请提高预算后重新发起任务。"
        return "运行预算不足，请提高预算上限或缩小任务范围后重试。"
    if stop_reason == "max_steps":
        return "已达到步数上限；请查看已保留的阶段成果，必要时拆分目标或提高步数上限后重新执行。"
    if stop_reason == "circuit_breaker":
        return "工具连续报错已触发保护；请检查报错详情与环境依赖后重新执行。"
    if stop_reason == "plugin_rejected":
        return "请检查当前任务授权范围或插件策略后重新发起任务。"
    if stop_reason == "escalated":
        return "当前 Worker 无法在现有权限或范围内独立完成，请补充信息或调整授权后重试。"
    if stop_reason == "timeout":
        return "任务执行超时；可缩小单次任务范围或提高超时配置后重新执行。"
    if verification == "unverified":
        return "交付结果尚未完成必要验收；请检查验收服务状态或预算后重新验证。"
    if verification == "rejected":
        return "请根据未通过的验收问题补齐缺失内容或修正产物后重新交付。"
    return "请查看失败原因与已保留证据后重新发起任务。"


def build_worker_outcome(
    *,
    stop_reason: str,
    verification: VerificationStatus,
    verify_ok: bool,
    trace_steps: Sequence[Any],
    artifact_paths: Iterable[str],
    issues: Sequence[str] = (),
    reason: str = "",
    prev_progress_pct: int = 0,
    rework_done: bool = False,
    cancelled: bool = False,
    watchdog_abort: bool = False,
    redactor: Optional[Callable[[str], str]] = None,
) -> WorkerOutcome:
    """Build a unified, backward-compatible WorkerOutcome for any terminal path."""
    norm_stop = normalize_stop_reason(stop_reason)
    valid_files, evidence_refs, has_partial = collect_credible_evidence(
        trace_steps, artifact_paths, redactor=redactor
    )
    clean_issues = [
        redact_and_clip(item, redactor, limit=240)
        for item in issues
        if str(item).strip()
    ]
    bounded_pct = min(99, max(0, int(prev_progress_pct or 0)))

    # 1. Cancelled path
    if cancelled or norm_stop == "cancelled":
        cancel_reason = redact_and_clip(
            reason or _STOP_REASON_LABELS["cancelled"], redactor, limit=240
        )
        return WorkerOutcome(
            task_status="cancelled",
            kind="cancelled",
            stop_reason="cancelled",
            verification="unverified",
            reason=cancel_reason,
            issues=clean_issues,
            evidence_refs=evidence_refs,
            remaining=[],
            next_action=_default_next_action(
                kind="cancelled",
                stop_reason="cancelled",
                verification="unverified",
                valid_files=valid_files,
            ),
            current_step="任务已取消",
            error_message="",
            progress_pct=bounded_pct,
            work_history_status="cancelled",
            ticket_status="cancelled",
            ticket_reason="user_cancelled",
            span_outcome="cancelled",
            pitfall_code=None,
            should_blame_skills=False,
            allow_success_learning=False,
            allow_pitfall_learning=bool(watchdog_abort),
            pitfall_signal="watchdog_abort" if watchdog_abort else "",
        )

    # 2. Complete path: ONLY when stop_reason == "completed" AND verify_ok AND verification in ("passed", "not_required")
    if (
        norm_stop == "completed"
        and verify_ok
        and verification in ("passed", "not_required")
    ):
        failed_steps = any(
            getattr(step, "status", "") in ("error", "denied", "blocked")
            for step in trace_steps
        )
        pitfall_sig = ""
        if rework_done:
            pitfall_sig = "critic_rework"
        elif failed_steps:
            pitfall_sig = "detour_success"
        return WorkerOutcome(
            task_status="completed",
            kind="complete",
            stop_reason="completed",
            verification=verification,
            reason=redact_and_clip(reason or "必要条件已满足并完成交付", redactor, limit=240),
            issues=[],
            evidence_refs=evidence_refs,
            remaining=[],
            next_action="",
            current_step="任务已完成",
            error_message="",
            progress_pct=100,
            work_history_status="completed",
            ticket_status="merged",
            ticket_reason="worker_completed",
            span_outcome="ok",
            pitfall_code=None,
            should_blame_skills=False,
            allow_success_learning=True,
            allow_pitfall_learning=bool(pitfall_sig),
            pitfall_signal=pitfall_sig,
        )

    # 3. Non-complete terminal paths (partial / blocked / failed) -> task_status="failed"
    if norm_stop in ("plugin_rejected", "escalated") and not has_partial:
        kind: OutcomeKind = "blocked"
    elif has_partial:
        kind = "partial"
    else:
        kind = "failed"

    eff_reason = redact_and_clip(
        reason
        or (clean_issues[0] if clean_issues else "")
        or _STOP_REASON_LABELS.get(norm_stop, f"执行未完成（{norm_stop}）"),
        redactor,
        limit=240,
    )

    remaining: List[str] = []
    if clean_issues:
        remaining.extend(clean_issues[:8])
    elif norm_stop == "budget_exceeded":
        remaining.append("运行预算已用尽，剩余目标尚未完成或验证")
    elif norm_stop == "max_steps":
        remaining.append("已达步数上限，剩余目标尚未完成或验证")
    elif verification == "unverified":
        remaining.append("尚未完成必要验收")

    if norm_stop == "budget_exceeded":
        current_step = "运行预算已用尽，任务未完成"
        ticket_reason = "budget_exceeded"
        pitfall_code = "BUDGET_EXCEEDED"
    elif norm_stop == "max_steps":
        current_step = "已达步数上限，任务未完成"
        ticket_reason = "max_steps"
        pitfall_code = "MAX_STEPS"
    elif norm_stop == "circuit_breaker":
        current_step = "触发断路器保护，任务已中止"
        ticket_reason = "circuit_breaker"
        pitfall_code = "CIRCUIT_BREAKER"
    elif norm_stop == "plugin_rejected":
        current_step = "权限或插件策略阻断，任务已中止"
        ticket_reason = "plugin_rejected"
        pitfall_code = "POLICY_BLOCKED"
    elif norm_stop == "escalated":
        current_step = "需人工介入或重新派单，任务未完成"
        ticket_reason = "escalated"
        pitfall_code = "ESCALATED"
    elif norm_stop == "timeout":
        current_step = "执行超时"
        ticket_reason = "timeout"
        pitfall_code = "TIMEOUT"
    elif norm_stop == "exception":
        current_step = "执行失败"
        ticket_reason = "exception"
        pitfall_code = "EXECUTION_ERROR"
    elif norm_stop == "empty_output":
        current_step = "模型返回空输出，任务未完成"
        ticket_reason = "empty_output"
        pitfall_code = "EMPTY_OUTPUT"
    elif verification == "unverified":
        current_step = "未能完成必要验收，任务未标记完成"
        ticket_reason = "unverified"
        pitfall_code = "VERIFIER_UNAVAILABLE"
    elif verification == "rejected":
        current_step = "交付验收未通过，任务已标记失败"
        ticket_reason = "verifier_rejected"
        pitfall_code = "VERIFIER_REJECT"
    else:
        current_step = f"执行中止（{norm_stop}），任务未完成"
        ticket_reason = norm_stop
        pitfall_code = "EXECUTION_STOPPED"

    # W3.2: Do NOT automatically blame skills for budget exhaustion, verifier
    # service outage/disabled, policy blocks, timeouts, or escalation.
    should_blame_skills = (
        norm_stop not in _NON_SKILL_BLAME_STOP_REASONS
        and verification != "unverified"
        and norm_stop in ("completed", "max_steps", "circuit_breaker", "empty_output", "exception")
    )

    next_action = _default_next_action(
        kind=kind,
        stop_reason=norm_stop,
        verification=verification,
        valid_files=valid_files,
    )

    return WorkerOutcome(
        task_status="failed",
        kind=kind,
        stop_reason=norm_stop,
        verification=verification,
        reason=eff_reason,
        issues=clean_issues,
        evidence_refs=evidence_refs,
        remaining=remaining,
        next_action=next_action,
        current_step=current_step,
        error_message=eff_reason[:500],
        progress_pct=bounded_pct,
        work_history_status="error",
        ticket_status="failed",
        ticket_reason=ticket_reason,
        span_outcome="error",
        pitfall_code=pitfall_code,
        should_blame_skills=should_blame_skills,
        allow_success_learning=False,
        allow_pitfall_learning=not watchdog_abort,
        pitfall_signal="watchdog_abort" if watchdog_abort else "task_failure",
    )


def format_outcome_summary(
    outcome: WorkerOutcome,
    raw_summary: str,
    artifact_paths: Sequence[str] = (),
    *,
    redactor: Optional[Callable[[str], str]] = None,
) -> str:
    """Format the final user-facing report without fabricating completion."""
    body = str(raw_summary or "").strip()
    if callable(redactor) and body:
        try:
            body = str(redactor(body) or "").strip()
        except Exception:
            pass

    if outcome.kind == "complete":
        return body

    valid_files = [p for p in artifact_paths if _is_valid_deliverable_file(p)]
    header_lines: List[str] = []
    if outcome.kind == "partial":
        header_lines.append(f"⚠️ 任务未完全完成（部分成果已保留）：{outcome.reason}")
    elif outcome.kind == "blocked":
        header_lines.append(f"⛔ 任务受阻，未能继续推进：{outcome.reason}")
    elif outcome.kind == "cancelled":
        header_lines.append(f"⏹️ 任务已取消：{outcome.reason}")
    else:
        header_lines.append(f"⚠️ 任务未通过完成条件：{outcome.reason}")

    if valid_files:
        names = "、".join(Path(p).name for p in valid_files[:6])
        header_lines.append(f"- 已保留成果文件：{names}")
    if outcome.remaining:
        header_lines.append(
            "- 未完成或待核验项：" + "；".join(outcome.remaining[:5])
        )
    if outcome.next_action:
        header_lines.append(f"- 下一步建议：{outcome.next_action}")

    header = "\n".join(header_lines)
    if body:
        return f"{header}\n\n{body}"
    return header
