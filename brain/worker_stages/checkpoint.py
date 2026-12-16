from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from brain.llm.message_sanitizer import sanitize_messages_for_llm
from brain.llm.models import LLMUsage

CHECKPOINT_VERSION = 2
DEFAULT_MAX_CHECKPOINT_MESSAGES = 60
DEFAULT_MAX_MSG_CHARS = 12_000


@dataclass
class DurableCheckpointState:
    """Restored step-level execution state for exact step-N Worker resume."""

    next_step: int
    working_messages: List[Dict[str, Any]]
    usages: List[LLMUsage] = field(default_factory=list)
    worktree_branch: str = ""
    worktree_path: str = ""
    saved_at: float = 0.0
    plugin_scope: Dict[str, Any] = field(default_factory=dict)
    expanded_tools: List[str] = field(default_factory=list)
    ptc_remaining: Optional[int] = None
    observation_next_seq: int = 1
    in_flight_side_effect: Dict[str, Any] = field(default_factory=dict)


def serialize_usage_ledger(usages: Iterable[Any]) -> List[Dict[str, Any]]:
    """Serialize LLMUsage entries into compact JSON-safe dicts for checkpoint persistence."""
    items: List[Dict[str, Any]] = []
    for u in usages or ():
        if u is None:
            continue
        items.append(
            {
                "prompt_tokens": int(getattr(u, "prompt_tokens", 0) or 0),
                "prompt_cache_hit_tokens": int(getattr(u, "prompt_cache_hit_tokens", 0) or 0),
                "cached_input_tokens": int(getattr(u, "cached_input_tokens", 0) or 0),
                "completion_tokens": int(getattr(u, "completion_tokens", 0) or 0),
                "total_tokens": int(getattr(u, "total_tokens", 0) or 0),
                "reasoning_tokens": int(getattr(u, "reasoning_tokens", 0) or 0),
                "estimated_cost_cny": float(getattr(u, "estimated_cost_cny", 0.0) or 0.0),
                "model": str(getattr(u, "model", "") or ""),
                "profile": str(getattr(u, "profile", "") or ""),
                "provider": str(getattr(u, "provider", "") or ""),
                "slot": str(getattr(u, "slot", "") or ""),
            }
        )
    return items


def deserialize_usage_ledger(raw: Any) -> List[LLMUsage]:
    """Reconstruct LLMUsage objects from a persisted checkpoint ledger."""
    if not isinstance(raw, list):
        return []
    usages: List[LLMUsage] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        usages.append(
            LLMUsage(
                prompt_tokens=int(item.get("prompt_tokens") or 0),
                prompt_cache_hit_tokens=int(item.get("prompt_cache_hit_tokens") or 0),
                cached_input_tokens=int(item.get("cached_input_tokens") or 0),
                completion_tokens=int(item.get("completion_tokens") or 0),
                total_tokens=int(item.get("total_tokens") or 0),
                reasoning_tokens=int(item.get("reasoning_tokens") or 0),
                estimated_cost_cny=float(item.get("estimated_cost_cny") or 0.0),
                model=str(item.get("model") or ""),
                profile=str(item.get("profile") or ""),
                provider=str(item.get("provider") or ""),
                slot=str(item.get("slot") or ""),
            )
        )
    return usages


def _sanitize_messages_for_checkpoint(
    messages: List[Dict[str, Any]],
    *,
    max_messages: int = DEFAULT_MAX_CHECKPOINT_MESSAGES,
    max_msg_chars: int = DEFAULT_MAX_MSG_CHARS,
) -> List[Dict[str, Any]]:
    """Trim oversized message bodies while preserving role/tool_calls structure."""
    if not messages:
        return []
    kept = list(messages)
    if len(kept) > max_messages:
        # Preserve leading system + first user message, plus the tail window.
        head: List[Dict[str, Any]] = []
        idx = 0
        while idx < len(kept) and kept[idx].get("role") == "system":
            head.append(kept[idx])
            idx += 1
        if idx < len(kept) and kept[idx].get("role") == "user":
            head.append(kept[idx])
            idx += 1
        tail_budget = max(4, max_messages - len(head))
        tail = kept[max(idx, len(kept) - tail_budget) :]
        # Never start the tail slice with an orphaned tool result.
        while tail and tail[0].get("role") == "tool":
            tail.pop(0)
        kept = head + tail

    cleaned: List[Dict[str, Any]] = []
    for msg in kept:
        if not isinstance(msg, dict) or not msg.get("role"):
            continue
        item = copy.deepcopy(msg)
        content = item.get("content")
        if isinstance(content, str) and len(content) > max_msg_chars:
            head_len = max_msg_chars // 2
            tail_len = max_msg_chars - head_len
            item["content"] = (
                content[:head_len]
                + "\n…[checkpoint truncated]…\n"
                + content[-tail_len:]
            )
        cleaned.append(item)
    return cleaned


def build_durable_checkpoint_snapshot(
    *,
    next_step: int,
    working_messages: List[Dict[str, Any]],
    usages: Iterable[Any],
    worktree_branch: str = "",
    worktree_path: str = "",
    max_messages: int = DEFAULT_MAX_CHECKPOINT_MESSAGES,
    max_msg_chars: int = DEFAULT_MAX_MSG_CHARS,
    plugin_scope: Optional[Dict[str, Any]] = None,
    expanded_tools: Optional[List[str]] = None,
    ptc_remaining: Optional[int] = None,
    observation_next_seq: int = 1,
    in_flight_side_effect: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build an atomic, JSON-serializable step-N checkpoint payload."""
    return {
        "version": CHECKPOINT_VERSION,
        "next_step": max(1, int(next_step)),
        "working_messages": _sanitize_messages_for_checkpoint(
            working_messages,
            max_messages=max_messages,
            max_msg_chars=max_msg_chars,
        ),
        "usage_ledger": serialize_usage_ledger(usages),
        "worktree_branch": str(worktree_branch or ""),
        "worktree_path": str(worktree_path or ""),
        "plugin_scope": copy.deepcopy(plugin_scope or {}),
        "expanded_tools": sorted({str(name) for name in (expanded_tools or []) if str(name)}),
        "ptc_remaining": ptc_remaining,
        "observation_next_seq": max(1, int(observation_next_seq or 1)),
        "in_flight_side_effect": copy.deepcopy(in_flight_side_effect or {}),
        "saved_at": time.time(),
    }


def restore_durable_checkpoint(
    checkpoint: Optional[Dict[str, Any]],
) -> Optional[DurableCheckpointState]:
    """Restore a validated DurableCheckpointState, or None if missing/corrupt."""
    if not isinstance(checkpoint, dict):
        return None
    raw = checkpoint.get("durable_state")
    if not isinstance(raw, dict):
        return None
    if int(raw.get("version") or 0) not in {1, CHECKPOINT_VERSION}:
        return None
    next_step = int(raw.get("next_step") or 0)
    if next_step < 2:
        # Step 1 has no completed step to skip; start normally.
        return None
    raw_messages = raw.get("working_messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        return None
    messages = [
        copy.deepcopy(m)
        for m in raw_messages
        if isinstance(m, dict) and str(m.get("role") or "").strip()
    ]
    messages, _ = sanitize_messages_for_llm(messages)
    if not messages or not any(m.get("role") == "user" for m in messages):
        return None
    return DurableCheckpointState(
        next_step=next_step,
        working_messages=messages,
        usages=deserialize_usage_ledger(raw.get("usage_ledger")),
        worktree_branch=str(raw.get("worktree_branch") or checkpoint.get("branch_name") or ""),
        worktree_path=str(raw.get("worktree_path") or checkpoint.get("worktree_path") or ""),
        saved_at=float(raw.get("saved_at") or 0.0),
        plugin_scope=copy.deepcopy(raw.get("plugin_scope") or {}),
        expanded_tools=[str(name) for name in (raw.get("expanded_tools") or []) if str(name)],
        ptc_remaining=(int(raw["ptc_remaining"]) if raw.get("ptc_remaining") is not None else None),
        observation_next_seq=max(1, int(raw.get("observation_next_seq") or 1)),
        in_flight_side_effect=copy.deepcopy(raw.get("in_flight_side_effect") or {}),
    )
