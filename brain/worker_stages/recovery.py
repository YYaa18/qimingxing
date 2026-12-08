from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from brain.llm.message_sanitizer import sanitize_messages_for_llm
from brain.llm.models import LLMError
from brain.worker_stages.checkpoint import restore_durable_checkpoint

_RECOVERABLE_LLM_CODES = frozenset(
    {
        "LLM_TIMEOUT",
        "LLM_NETWORK_ERROR",
        "UPSTREAM_STREAM_ERROR",
        "UPSTREAM_HTTP_400",
        "UPSTREAM_HTTP_408",
        "UPSTREAM_HTTP_429",
        "UPSTREAM_HTTP_500",
        "UPSTREAM_HTTP_502",
        "UPSTREAM_HTTP_503",
        "UPSTREAM_HTTP_504",
    }
)

_CONTEXT_OVERFLOW_HINTS = (
    "context",
    "token",
    "too long",
    "maximum",
    "length",
    "exceed",
    "limit",
)


@dataclass
class StepRecoveryPlan:
    resume_step: int
    messages: List[Dict[str, Any]]
    repair_notes: List[str] = field(default_factory=list)
    folded_context: bool = False


def is_recoverable_worker_llm_error(exc: BaseException) -> bool:
    """Return True when a mid-run Worker LLMError is safe to self-heal in-flight."""
    if not isinstance(exc, LLMError):
        return False
    return str(exc.code or "") in _RECOVERABLE_LLM_CODES


def _looks_like_context_overflow(exc: LLMError) -> bool:
    if exc.code != "UPSTREAM_HTTP_400":
        return False
    low = str(exc or "").lower()
    return any(hint in low for hint in _CONTEXT_OVERFLOW_HINTS)


def prepare_step_recovery(
    *,
    exc: LLMError,
    live_step: int,
    live_messages: List[Dict[str, Any]],
    durable_checkpoint: Optional[Dict[str, Any]],
    max_context_tokens: int,
    executor: Any,
    attempt: int = 1,
) -> Optional[StepRecoveryPlan]:
    """Build a repaired message history and step index for in-flight Worker recovery."""
    resume_step = max(1, int(live_step or 1))
    base_messages: List[Dict[str, Any]] = []

    if live_messages:
        base_messages = copy.deepcopy(live_messages)
    elif durable_checkpoint:
        restored = restore_durable_checkpoint({"durable_state": durable_checkpoint})
        if restored is not None and restored.working_messages:
            resume_step = restored.next_step
            base_messages = copy.deepcopy(restored.working_messages)

    if not base_messages:
        return None

    repaired, notes = sanitize_messages_for_llm(base_messages)
    folded = False
    is_overflow = _looks_like_context_overflow(exc)
    should_fold = is_overflow or exc.code == "LLM_TIMEOUT" or attempt >= 2
    if should_fold and hasattr(executor, "_fold_old_tool_outputs"):
        cur_tokens = (
            int(executor._message_tokens(repaired))
            if hasattr(executor, "_message_tokens")
            else 0
        )
        half_cap = max(4000, int(max_context_tokens // 2))
        if is_overflow and cur_tokens > 0:
            # Upstream rejected our current prompt size: force folding below
            # current size regardless of nominal context_window metadata.
            target_budget = max(1024, min(half_cap, int(cur_tokens * 0.55)))
            keep_last = 1
        else:
            target_budget = half_cap
            keep_last = 2
        folded_msgs = executor._fold_old_tool_outputs(
            repaired,
            max_tokens=target_budget,
            keep_last=keep_last,
        )
        if folded_msgs != repaired:
            repaired = folded_msgs
            folded = True
            notes.append(f"folded_context_to_{target_budget}")

    return StepRecoveryPlan(
        resume_step=resume_step,
        messages=repaired,
        repair_notes=notes,
        folded_context=folded,
    )
