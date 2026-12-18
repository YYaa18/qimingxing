"""W8 Foreground-to-Background & Cross-Restart Continuity (A1–A7).

Task-local continuity layer consumed by ``BackgroundTaskRunner`` without
modifying shared Durable/F3/executor modules:
- A1: Validate handoff admission, payload integrity, ``forbid_background_handoff``,
      and authoritative SQLite ``hub_turns`` binding (reject cross-task/thread
      takeovers; defer without writing terminal failure while binding is pending).
- A2: Separate trusted original goal, structured ``ExecutionFacts``, SQLite
      ``turn_side_effects`` receipts, and opaque passthrough ``extensions``.
- A3: Enforce remaining-budget continuity across handoff & repeated resumes
      (cost, steps, wall-clock + explicit unit normalization; distinguish missing,
      zero, positive, and invalid values; never re-bill foreground spend).
- A4: Revalidate current permissions (packs, tools, skills, plugins, writable
      paths, domains, scope) on resume; never resurrect old approvals; rebuild
      sanitized messages from current allowed facts whenever authority narrows
      or prior authority version is unverifiable.
- A5: Process step-boundary cancellation, permission revocation, trusted
      structured scope updates, and replay-safe inbox/steer consumption.
- A6: Execution-layer ``WorkerContinuitySideEffectGuard`` (attached via
      ``ctx.side_effect_guard``) reconciling ``succeeded`` (return receipt, 0
      duplicate writes), ``failed`` (allow authorized retry), and
      ``prepared``/``uncertain`` (hard-block write replay while preserving safe
      read-only verification tools and blocking false completion/learning).
- A7: Preserve ``trace_id`` / ``origin_turn_id`` while keeping ``ctx.turn_id =
      task_id``, emitting redacted continuity snapshots without letting Trace
      own permission or receipt decisions.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from brain.memory.hub_turns_store import (
    ExecutionFacts,
    TurnSideEffectRecord,
    compute_args_digest,
    compute_side_effect_op_id,
)
from brain.tools.base import ToolResult
from brain.tools.side_effect_guard import (
    SideEffectDecision,
    SideEffectGuard,
    is_side_effect_tool,
)
from brain.worker import path_within
from brain.worker_stages.outcome import _FALLBACK_SECRET_RE, redact_and_clip

logger = logging.getLogger("qimingxing.worker.continuity")


def _redact_only(
    text: Any,
    redactor: Optional[Callable[[str], str]] = None,
) -> str:
    """Redact secrets WITHOUT truncating content (preserves full constraints & tails)."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if callable(redactor):
        try:
            raw = str(redactor(raw) or "")
        except Exception:
            pass
    return _FALLBACK_SECRET_RE.sub("[REDACTED]", raw)


def _dedup_str_list(items: Iterable[Any]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for item in items or ():
        s = str(item or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _merge_execution_facts(
    local_facts: ExecutionFacts,
    auth_facts: ExecutionFacts,
) -> ExecutionFacts:
    """Field-by-field authoritative merge (local omissions/stale copies NEVER override DB facts)."""
    merged_ext = copy.deepcopy(auth_facts.extensions) if isinstance(auth_facts.extensions, Mapping) else {}
    if isinstance(local_facts.extensions, Mapping):
        for ns, payload in local_facts.extensions.items():
            if isinstance(payload, Mapping):
                merged_ext[str(ns)] = copy.deepcopy(dict(payload))
    # P0-1 (R2): Read (scope_ref, scope_version) atomically from ONE trusted source.
    # Authoritative hub_turns snapshot ALWAYS takes precedence over stale local checkpoint facts;
    # never stitch scope_ref from one source with scope_version from another!
    auth_ref = str(auth_facts.scope_ref or "").strip()
    auth_ver = str(auth_facts.scope_version or "").strip()
    if auth_ref or auth_ver:
        eff_scope_ref, eff_scope_ver = auth_ref, auth_ver
    else:
        eff_scope_ref = str(local_facts.scope_ref or "").strip()
        eff_scope_ver = str(local_facts.scope_version or "").strip()
    return ExecutionFacts(
        scope_ref=eff_scope_ref,
        scope_version=eff_scope_ver,
        user_constraints=_dedup_str_list(
            list(auth_facts.user_constraints or ()) + list(local_facts.user_constraints or ())
        ),
        forbid_background_handoff=bool(
            local_facts.forbid_background_handoff or auth_facts.forbid_background_handoff
        ),
        completed_actions=[
            copy.deepcopy(a)
            for a in (list(auth_facts.completed_actions or ()) + list(local_facts.completed_actions or ()))
            if isinstance(a, Mapping)
        ],
        pending_items=_dedup_str_list(
            list(auth_facts.pending_items or ()) + list(local_facts.pending_items or ())
        ),
        remaining_budget=copy.deepcopy(dict(local_facts.remaining_budget or {})),
        extensions=merged_ext,
    )


def resolve_authoritative_scope(
    admission: "HandoffAdmission",
    checkpoint: Mapping[str, Any],
    *,
    task_id: str,
) -> Tuple[str, str, Optional[Dict[str, Any]]]:
    """Resolve atomic ``(scope_ref, scope_version, validated_chain)`` without cross-source stitching (P0-1)."""
    ad_ref = str(admission.execution_facts.scope_ref or "").strip()
    ad_ver = str(admission.execution_facts.scope_version or "").strip()
    if ad_ref or ad_ver:
        base_ref, base_ver = ad_ref, ad_ver
    else:
        base_ref = str(checkpoint.get("scope_ref") or "").strip()
        base_ver = str(checkpoint.get("scope_version") or "").strip()

    raw_chain = checkpoint.get("worker_scope_chain_v1")
    if isinstance(raw_chain, Mapping):
        c_tid = str(raw_chain.get("task_id") or "").strip()
        c_by = str(raw_chain.get("confirmed_by") or "").strip().lower()
        c_approved = raw_chain.get("approved") is True
        c_revoked = raw_chain.get("revoked") is True
        c_base_ref = str(raw_chain.get("base_scope_ref") or "").strip()
        c_base_ver = str(raw_chain.get("base_scope_version") or "").strip()
        c_act_ref = str(raw_chain.get("active_scope_ref") or "").strip()
        c_act_ver = str(raw_chain.get("active_scope_version") or "").strip()
        if (
            c_approved
            and not c_revoked
            and c_by == "user"
            and c_act_ref
            and (not task_id or c_tid == task_id)
            and c_base_ref == base_ref
            and c_base_ver == base_ver
        ):
            return c_act_ref, c_act_ver, dict(raw_chain)
    return base_ref, base_ver, None


# ---------------------------------------------------------------------------
# A1 + A2: Handoff Admission & Structured Continuity State
# ---------------------------------------------------------------------------
@dataclass
class HandoffAdmission:
    """Result of validating a task's handoff identity, payload, and binding."""

    is_handoff: bool = False
    allow_execution: bool = True
    defer_without_terminal_fail: bool = False
    stop_reason: str = ""
    reason: str = ""
    handoff_id: str = ""
    origin_turn_id: str = ""
    trace_id: str = ""
    trusted_goal_prompt: str = ""
    goal_was_concatenated: bool = False
    execution_facts: ExecutionFacts = field(default_factory=ExecutionFacts)
    authoritative_remaining_budget: Dict[str, Any] = field(default_factory=dict)
    extensions_passthrough: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    inherited_receipts: List[Dict[str, Any]] = field(default_factory=list)
    receipt_lookup_errors: List[Dict[str, str]] = field(default_factory=list)
    hub_turn_status: str = ""
    hub_turn_executor: str = ""

    @property
    def has_receipt_lookup_errors(self) -> bool:
        return bool(self.receipt_lookup_errors)

    def to_snapshot(self, redactor: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
        return {
            "is_handoff": self.is_handoff,
            "allow_execution": self.allow_execution,
            "defer_without_terminal_fail": self.defer_without_terminal_fail,
            "stop_reason": self.stop_reason,
            "reason": redact_and_clip(self.reason, redactor, limit=240),
            "handoff_id": self.handoff_id,
            "origin_turn_id": self.origin_turn_id,
            "trace_id": self.trace_id,
            "goal_was_concatenated": self.goal_was_concatenated,
            "scope_ref": redact_and_clip(self.execution_facts.scope_ref, redactor, limit=120),
            "scope_version": redact_and_clip(self.execution_facts.scope_version, redactor, limit=64),
            "user_constraints_count": len(self.execution_facts.user_constraints),
            "pending_items_count": len(self.execution_facts.pending_items),
            "inherited_receipts_count": len(self.inherited_receipts),
            "receipt_lookup_errors_count": len(self.receipt_lookup_errors),
            "extensions_namespaces": sorted(self.extensions_passthrough.keys()),
        }


def _validate_raw_execution_facts(raw: Any) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """Validate execution_facts payload structure; reject corrupted or non-mapping values."""
    if raw is None:
        return True, None, ""
    parsed: Any = raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return False, None, "交接执行事实为空字符串，载荷损坏"
        try:
            parsed = json.loads(stripped)
        except Exception:
            return False, None, "交接执行事实 JSON 无法解析，载荷损坏"
    if not isinstance(parsed, Mapping):
        return False, None, f"交接执行事实必须为对象结构，当前类型为 {type(parsed).__name__}"

    if "user_constraints" in parsed and parsed["user_constraints"] is not None:
        if not isinstance(parsed["user_constraints"], list):
            return False, None, "交接事实 user_constraints 字段结构损坏"
    if "pending_items" in parsed and parsed["pending_items"] is not None:
        if not isinstance(parsed["pending_items"], list):
            return False, None, "交接事实 pending_items 字段结构损坏"
    if "forbid_background_handoff" in parsed and parsed["forbid_background_handoff"] is not None:
        if not isinstance(parsed["forbid_background_handoff"], bool):
            return False, None, "交接事实 forbid_background_handoff 须为布尔值"
    if "completed_actions" in parsed and parsed["completed_actions"] is not None:
        ca = parsed["completed_actions"]
        if not isinstance(ca, list) or any(not isinstance(item, Mapping) for item in ca):
            return False, None, "交接事实 completed_actions 字段结构损坏"
    if "remaining_budget" in parsed and parsed["remaining_budget"] is not None:
        if not isinstance(parsed["remaining_budget"], Mapping):
            return False, None, "交接事实 remaining_budget 须为对象结构"
    if "extensions" in parsed and parsed["extensions"] is not None:
        ex = parsed["extensions"]
        if not isinstance(ex, Mapping) or any(not isinstance(v, Mapping) for v in ex.values()):
            return False, None, "交接事实 extensions 字段结构损坏"
    return True, dict(parsed), ""


def _normalize_receipt_entry(
    raw: Mapping[str, Any],
    *,
    source: str,
    default_scope_ref: str = "",
) -> Optional[Dict[str, Any]]:
    tool_name = str(raw.get("tool_name") or raw.get("tool") or "").strip()
    op_id = str(raw.get("op_id") or "").strip()
    args_digest = str(raw.get("args_digest") or "").strip()
    if not tool_name and not op_id:
        return None
    raw_status = str(raw.get("status") or "").strip().lower()
    if raw_status in ("ok", "success", "succeeded", "committed", "done"):
        status = "succeeded"
    elif raw_status in ("failed", "fail", "error", "not_executed", "aborted", "denied"):
        status = "failed"
    elif raw_status in ("prepared", "uncertain", "in_flight", "unknown", "pending"):
        status = "uncertain"
    else:
        status = "uncertain"
    if not args_digest and isinstance(raw.get("arguments"), Mapping) and tool_name:
        args_digest = compute_args_digest(tool_name, raw["arguments"])
    return {
        "op_id": op_id,
        "tool_name": tool_name,
        "args_digest": args_digest,
        "status": status,
        "result_ref": str(raw.get("result_ref") or raw.get("artifact_ref") or "").strip()[:500],
        "result_summary": str(raw.get("result_summary") or raw.get("summary") or "").strip()[:300],
        "idempotency_key": str(raw.get("idempotency_key") or "").strip(),
        "scope_ref": str(raw.get("scope_ref") or default_scope_ref or "").strip(),
        "source": source,
    }


def _merge_receipts(
    *,
    facts_actions: Sequence[Mapping[str, Any]],
    db_side_effects: Sequence[TurnSideEffectRecord],
    in_flight: Optional[Mapping[str, Any]],
    scope_ref: str = "",
) -> List[Dict[str, Any]]:
    """Merge receipts by trusted business op_id (SQLite authoritative over checkpoint facts)."""
    by_key: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    def _put(entry: Optional[Dict[str, Any]], *, prefer_override: bool = False) -> None:
        if entry is None:
            return
        key = (
            f"op:{entry['op_id']}"
            if entry["op_id"]
            else f"ta:{entry['tool_name']}:{entry['args_digest']}:{entry['result_ref']}"
        )
        if key not in by_key:
            by_key[key] = entry
            order.append(key)
        elif prefer_override:
            merged = dict(by_key[key])
            for k, v in entry.items():
                if v:
                    merged[k] = v
            by_key[key] = merged

    for item in facts_actions or ():
        if isinstance(item, Mapping):
            _put(_normalize_receipt_entry(item, source="execution_facts", default_scope_ref=scope_ref))

    # SQLite turn_side_effects is authoritative over checkpoint copies.
    for se in db_side_effects or ():
        _put(
            _normalize_receipt_entry(
                {
                    "op_id": se.op_id,
                    "tool_name": se.tool_name,
                    "args_digest": se.args_digest,
                    "status": se.status,
                    "result_ref": se.result_ref,
                    "result_summary": se.result_summary,
                },
                source="sqlite_side_effects",
                default_scope_ref=scope_ref,
            ),
            prefer_override=True,
        )

    if isinstance(in_flight, Mapping) and in_flight:
        tool_name = str(in_flight.get("tool_name") or in_flight.get("tool") or "").strip()
        op_id = str(in_flight.get("op_id") or "").strip()
        if tool_name or op_id:
            if_entry = _normalize_receipt_entry(
                {
                    "op_id": op_id,
                    "tool_name": tool_name,
                    "args_digest": str(in_flight.get("args_digest") or ""),
                    "arguments": in_flight.get("arguments")
                    if isinstance(in_flight.get("arguments"), Mapping)
                    else None,
                    "status": str(in_flight.get("status") or "uncertain"),
                    "result_summary": str(
                        in_flight.get("summary") or "上次中断前存在未确认副作用"
                    ),
                },
                source="in_flight_side_effect",
                default_scope_ref=scope_ref,
            )
            # Only add if SQLite hasn't already settled the exact op_id to succeeded/failed
            if if_entry is not None:
                k = f"op:{if_entry['op_id']}" if if_entry["op_id"] else ""
                if not (k and k in by_key and by_key[k]["status"] in ("succeeded", "failed")):
                    _put(if_entry, prefer_override=False)

    return [by_key[k] for k in order]


async def load_and_validate_handoff(
    *,
    record: Any,
    checkpoint: Mapping[str, Any],
    backend: Any,
    trace_id: str,
    origin_turn_id: str,
    binding_wait_attempts: int = 3,
    binding_wait_interval_sec: float = 0.04,
) -> HandoffAdmission:
    """Validate handoff identity, payload integrity, forbid flags, and DB binding (A1 & A2).

    Ordinary non-handoff tasks take the zero-overhead fast path.
    """
    task_id = str(getattr(record, "task_id", "") or "")
    source_session_id = str(getattr(record, "source_session_id", "") or "").strip()
    raw_mandate = getattr(record, "mandate", None)
    mandate_dict = raw_mandate if isinstance(raw_mandate, Mapping) else {}

    handoff_id = str(checkpoint.get("handoff_id") or "").strip()
    has_raw_facts = "execution_facts" in checkpoint and checkpoint.get("execution_facts") is not None
    raw_goal = str(getattr(record, "goal_prompt", "") or "")
    explicit_orig_goal = str(
        checkpoint.get("original_goal_prompt")
        or checkpoint.get("trusted_goal_prompt")
        or ""
    ).strip()
    goal_concatenated = bool(
        not explicit_orig_goal
        and (
            "【前台交接上下文" in raw_goal
            or "【用户引用的工作区资料】" in raw_goal
        )
    )
    trusted_goal = explicit_orig_goal or raw_goal

    # Check explicit forbid_background_handoff even on non-handoff checkpoints if set
    explicit_forbid = bool(
        checkpoint.get("forbid_background_handoff") is True
        or mandate_dict.get("forbid_background_handoff") is True
    )

    is_handoff = bool(handoff_id or has_raw_facts)
    if not is_handoff:
        if explicit_forbid:
            return HandoffAdmission(
                is_handoff=False,
                allow_execution=False,
                stop_reason="forbid_background_handoff",
                reason="用户明确禁止转交后台执行，已中止任务",
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
            )
        # Still check task's own SQLite receipts + durable_state.in_flight_side_effect on resume!
        task_se: List[TurnSideEffectRecord] = []
        non_ho_lookup_errors: List[Dict[str, str]] = []
        list_se_fn = getattr(backend, "list_turn_side_effects", None)
        if callable(list_se_fn) and task_id:
            try:
                task_se = list(await list_se_fn(task_id) or ())
            except Exception as exc:
                non_ho_lookup_errors.append(
                    {"turn_id": task_id, "error": f"{type(exc).__name__}: {exc}"}
                )
        durable = checkpoint.get("durable_state")
        in_flight = durable.get("in_flight_side_effect") if isinstance(durable, Mapping) else None
        receipts = _merge_receipts(
            facts_actions=(),
            db_side_effects=task_se,
            in_flight=in_flight if isinstance(in_flight, Mapping) else None,
        )
        return HandoffAdmission(
            is_handoff=False,
            allow_execution=True,
            origin_turn_id=origin_turn_id,
            trace_id=trace_id,
            trusted_goal_prompt=trusted_goal,
            goal_was_concatenated=goal_concatenated,
            inherited_receipts=receipts,
            receipt_lookup_errors=non_ho_lookup_errors,
        )

    # 1) Validate checkpoint ticket/task identity (anti-cross-task / 串单)
    if checkpoint.get("handoff_migration_ambiguous") is True:
        return HandoffAdmission(
            is_handoff=True,
            allow_execution=False,
            stop_reason="handoff_migration_ambiguous",
            reason="历史数据库迁移检测到重复交接任务记录，已保留审计并停止盲目执行",
            handoff_id=handoff_id or str(checkpoint.get("ambiguous_handoff_id") or ""),
            origin_turn_id=origin_turn_id,
            trace_id=trace_id,
            trusted_goal_prompt=trusted_goal,
            goal_was_concatenated=goal_concatenated,
        )
    cp_ticket_id = str(checkpoint.get("ticket_id") or "").strip()
    cp_ho_task_id = str(checkpoint.get("handoff_task_id") or "").strip()
    if cp_ticket_id and task_id and cp_ticket_id != task_id:
        return HandoffAdmission(
            is_handoff=True,
            allow_execution=False,
            stop_reason="handoff_task_mismatch",
            reason=f"交接检查点绑定的任务标识不匹配（checkpoint={cp_ticket_id}, task={task_id}）",
            handoff_id=handoff_id,
            origin_turn_id=origin_turn_id,
            trace_id=trace_id,
            trusted_goal_prompt=trusted_goal,
            goal_was_concatenated=goal_concatenated,
        )
    if cp_ho_task_id and task_id and cp_ho_task_id != task_id:
        return HandoffAdmission(
            is_handoff=True,
            allow_execution=False,
            stop_reason="handoff_task_mismatch",
            reason=f"交接绑定的目标任务不一致（bound={cp_ho_task_id}, task={task_id}）",
            handoff_id=handoff_id,
            origin_turn_id=origin_turn_id,
            trace_id=trace_id,
            trusted_goal_prompt=trusted_goal,
            goal_was_concatenated=goal_concatenated,
        )

    # 2) Validate execution_facts structure strictly (reject corrupted payload!)
    ok_facts, parsed_facts, facts_err = _validate_raw_execution_facts(
        checkpoint.get("execution_facts")
    )
    if not ok_facts:
        return HandoffAdmission(
            is_handoff=True,
            allow_execution=False,
            stop_reason="handoff_corrupted",
            reason=facts_err,
            handoff_id=handoff_id,
            origin_turn_id=origin_turn_id,
            trace_id=trace_id,
            trusted_goal_prompt=trusted_goal,
            goal_was_concatenated=goal_concatenated,
        )
    facts = ExecutionFacts.from_dict(parsed_facts) if parsed_facts is not None else ExecutionFacts()

    # 3) Check forbid_background_handoff before any DB/model/tool activity
    if explicit_forbid or facts.forbid_background_handoff:
        return HandoffAdmission(
            is_handoff=True,
            allow_execution=False,
            stop_reason="forbid_background_handoff",
            reason="用户限制禁止转交后台执行，已中止交接任务",
            handoff_id=handoff_id,
            origin_turn_id=origin_turn_id,
            trace_id=trace_id,
            trusted_goal_prompt=trusted_goal,
            goal_was_concatenated=goal_concatenated,
            execution_facts=facts,
            extensions_passthrough=copy.deepcopy(facts.extensions),
        )

    # 4) Verify authoritative hub_turns binding in SQLite (mandatory when handoff_id or origin_turn_id is declared)
    effective_trace_id = trace_id
    effective_origin_turn_id = origin_turn_id
    authoritative_remaining_budget: Dict[str, Any] = {}
    hub_turn: Any = None
    get_by_ho = getattr(backend, "get_hub_turn_by_handoff", None)
    get_turn = getattr(backend, "get_hub_turn", None)

    def _validate_authoritative_hub_turn(ht: Any) -> Optional[HandoffAdmission]:
        nonlocal effective_origin_turn_id, effective_trace_id, facts, authoritative_remaining_budget
        ht_turn_id = str(getattr(ht, "turn_id", "") or "").strip()
        ht_thread_id = str(getattr(ht, "thread_id", "") or "").strip()
        ht_task_id = str(getattr(ht, "handoff_task_id", "") or "").strip()
        ht_ho_id = str(getattr(ht, "handoff_id", "") or "").strip()
        ht_status = str(getattr(ht, "status", "") or "").strip()
        ht_executor = str(getattr(ht, "active_executor", "") or "").strip()
        ht_trace_id = str(getattr(ht, "trace_id", "") or "").strip()
        ht_facts = getattr(ht, "execution_facts", None)

        if isinstance(ht_facts, ExecutionFacts) and ht_facts.forbid_background_handoff:
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="forbid_background_handoff",
                reason="权威前台 Turn 记录禁止转交后台执行",
                handoff_id=handoff_id or ht_ho_id,
                origin_turn_id=ht_turn_id or origin_turn_id,
                trace_id=ht_trace_id or trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                execution_facts=facts,
                extensions_passthrough=copy.deepcopy(facts.extensions),
                hub_turn_status=ht_status,
                hub_turn_executor=ht_executor,
            )

        if ht_thread_id and source_session_id != ht_thread_id:
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_thread_mismatch",
                reason=f"交接来源线程不匹配（hub_turn={ht_thread_id}, task={source_session_id}）",
                handoff_id=handoff_id or ht_ho_id,
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                hub_turn_status=ht_status,
                hub_turn_executor=ht_executor,
            )

        if origin_turn_id and ht_turn_id and ht_turn_id != origin_turn_id:
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_turn_mismatch",
                reason=f"交接来源 Turn 不匹配（hub_turn={ht_turn_id}, checkpoint={origin_turn_id}）",
                handoff_id=handoff_id or ht_ho_id,
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                hub_turn_status=ht_status,
                hub_turn_executor=ht_executor,
            )

        if handoff_id and ht_ho_id and ht_ho_id != handoff_id:
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_binding_conflict",
                reason=f"交接标识冲突（hub_turn={ht_ho_id}, checkpoint={handoff_id}）",
                handoff_id=handoff_id,
                origin_turn_id=ht_turn_id or origin_turn_id,
                trace_id=ht_trace_id or trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                hub_turn_status=ht_status,
                hub_turn_executor=ht_executor,
            )

        if ht_status != "handed_off" or ht_executor != "background":
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_ownership_invalid",
                reason=f"交接执行权状态无效（status={ht_status}, executor={ht_executor}）",
                handoff_id=handoff_id or ht_ho_id,
                origin_turn_id=ht_turn_id or origin_turn_id,
                trace_id=ht_trace_id or trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                hub_turn_status=ht_status,
                hub_turn_executor=ht_executor,
            )

        if not ht_task_id:
            # A1: Binding not yet confirmed -> wait/defer without overwriting terminal failure!
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                defer_without_terminal_fail=True,
                stop_reason="handoff_binding_pending",
                reason="交接任务绑定尚未在权威账本确认，暂缓执行且不覆写任务终态",
                handoff_id=handoff_id or ht_ho_id,
                origin_turn_id=ht_turn_id or origin_turn_id,
                trace_id=ht_trace_id or trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                execution_facts=facts,
                extensions_passthrough=copy.deepcopy(facts.extensions),
                hub_turn_status=ht_status,
                hub_turn_executor=ht_executor,
            )

        if task_id and ht_task_id != task_id:
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_task_mismatch",
                reason=f"交接已绑定到另一后台任务（bound={ht_task_id}, current={task_id}）",
                handoff_id=handoff_id or ht_ho_id,
                origin_turn_id=ht_turn_id or origin_turn_id,
                trace_id=ht_trace_id or trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                hub_turn_status=ht_status,
                hub_turn_executor=ht_executor,
            )

        effective_origin_turn_id = ht_turn_id or effective_origin_turn_id
        effective_trace_id = ht_trace_id or effective_trace_id
        # A3 / P0-5: Always perform field-by-field authoritative merge so omitted local fields
        # NEVER relax authoritative constraints, pending items, or budget ceilings!
        if isinstance(ht_facts, ExecutionFacts):
            authoritative_remaining_budget = copy.deepcopy(
                dict(ht_facts.remaining_budget or {})
            )
            if parsed_facts is None:
                facts = ExecutionFacts.from_dict(ht_facts.to_dict())
            else:
                facts = _merge_execution_facts(facts, ht_facts)
        return None

    if handoff_id:
        if not callable(get_by_ho):
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_store_unavailable",
                reason="权威交接账本接口不可用，无法验证交接归属，已拒绝执行",
                handoff_id=handoff_id,
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
            )
        attempts = max(1, int(binding_wait_attempts))
        lookup_exc: Optional[Exception] = None
        for attempt in range(attempts):
            try:
                hub_turn = await get_by_ho(handoff_id)
                lookup_exc = None
            except Exception as exc:
                hub_turn = None
                lookup_exc = exc
                break
            if hub_turn is None:
                break
            # If hub_turn exists and binding is confirmed (or wrong), stop waiting
            if str(getattr(hub_turn, "handoff_task_id", "") or "").strip():
                break
            if attempt + 1 < attempts and binding_wait_interval_sec > 0:
                await asyncio.sleep(binding_wait_interval_sec)

        if lookup_exc is not None:
            # Transient DB failure -> defer without overwriting terminal state or other executors
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                defer_without_terminal_fail=True,
                stop_reason="handoff_lookup_error",
                reason=f"查询权威交接记录失败（{type(lookup_exc).__name__}），暂缓执行以保留可恢复状态",
                handoff_id=handoff_id,
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                execution_facts=facts,
                extensions_passthrough=copy.deepcopy(facts.extensions),
            )

        if hub_turn is not None:
            rejection = _validate_authoritative_hub_turn(hub_turn)
            if rejection is not None:
                return rejection
        else:
            # A1 / P0-1: Declared handoff_id NOT found in hub_turns -> NEVER pass as ordinary task!
            if origin_turn_id and callable(get_turn):
                try:
                    origin_rec = await get_turn(origin_turn_id)
                except Exception as exc:
                    return HandoffAdmission(
                        is_handoff=True,
                        allow_execution=False,
                        defer_without_terminal_fail=True,
                        stop_reason="handoff_lookup_error",
                        reason=f"查询来源 Turn 记录失败（{type(exc).__name__}），暂缓执行以保留可恢复状态",
                        handoff_id=handoff_id,
                        origin_turn_id=origin_turn_id,
                        trace_id=trace_id,
                        trusted_goal_prompt=trusted_goal,
                        goal_was_concatenated=goal_concatenated,
                        execution_facts=facts,
                        extensions_passthrough=copy.deepcopy(facts.extensions),
                    )
                if origin_rec is not None:
                    or_ho = str(getattr(origin_rec, "handoff_id", "") or "").strip()
                    or_tid = str(getattr(origin_rec, "handoff_task_id", "") or "").strip()
                    or_thread = str(getattr(origin_rec, "thread_id", "") or "").strip()
                    or_status = str(getattr(origin_rec, "status", "") or "").strip()
                    or_exec = str(getattr(origin_rec, "active_executor", "") or "").strip()
                    if or_thread and source_session_id != or_thread:
                        return HandoffAdmission(
                            is_handoff=True,
                            allow_execution=False,
                            stop_reason="handoff_thread_mismatch",
                            reason=f"来源 Turn 线程与当前任务不一致（turn={or_thread}, task={source_session_id}）",
                            handoff_id=handoff_id,
                            origin_turn_id=origin_turn_id,
                            trace_id=trace_id,
                            trusted_goal_prompt=trusted_goal,
                            goal_was_concatenated=goal_concatenated,
                            hub_turn_status=or_status,
                            hub_turn_executor=or_exec,
                        )
                    if (or_ho and or_ho != handoff_id) or (or_tid and task_id and or_tid != task_id):
                        return HandoffAdmission(
                            is_handoff=True,
                            allow_execution=False,
                            stop_reason="handoff_binding_conflict",
                            reason=f"来源 Turn 交接绑定冲突（turn_handoff={or_ho}, turn_task={or_tid}）",
                            handoff_id=handoff_id,
                            origin_turn_id=origin_turn_id,
                            trace_id=trace_id,
                            trusted_goal_prompt=trusted_goal,
                            goal_was_concatenated=goal_concatenated,
                            hub_turn_status=or_status,
                            hub_turn_executor=or_exec,
                        )
                    return HandoffAdmission(
                        is_handoff=True,
                        allow_execution=False,
                        stop_reason="handoff_unclaimed",
                        reason=(
                            f"来源 Turn（{origin_turn_id}）从未认领交接 {handoff_id}"
                            f"（status={or_status or 'unknown'}, executor={or_exec or 'unknown'}），已拒绝执行"
                        ),
                        handoff_id=handoff_id,
                        origin_turn_id=origin_turn_id,
                        trace_id=trace_id,
                        trusted_goal_prompt=trusted_goal,
                        goal_was_concatenated=goal_concatenated,
                        hub_turn_status=or_status,
                        hub_turn_executor=or_exec,
                    )
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_missing",
                reason=f"权威交接账本中不存在交接记录 {handoff_id}，已拒绝按普通任务执行",
                handoff_id=handoff_id,
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
            )
    elif origin_turn_id and callable(get_turn):
        # execution_facts present with origin_turn_id (no handoff_id) -> still verify authoritative turn!
        try:
            hub_turn = await get_turn(origin_turn_id)
        except Exception as exc:
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                defer_without_terminal_fail=True,
                stop_reason="handoff_lookup_error",
                reason=f"查询来源 Turn 记录失败（{type(exc).__name__}），暂缓执行以保留可恢复状态",
                handoff_id=handoff_id,
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
                execution_facts=facts,
                extensions_passthrough=copy.deepcopy(facts.extensions),
            )
        if hub_turn is None:
            return HandoffAdmission(
                is_handoff=True,
                allow_execution=False,
                stop_reason="handoff_missing",
                reason=f"权威账本中不存在来源 Turn {origin_turn_id}，已拒绝执行",
                handoff_id=handoff_id,
                origin_turn_id=origin_turn_id,
                trace_id=trace_id,
                trusted_goal_prompt=trusted_goal,
                goal_was_concatenated=goal_concatenated,
            )
        rejection = _validate_authoritative_hub_turn(hub_turn)
        if rejection is not None:
            return rejection

    # 5) Collect authoritative SQLite side-effect receipts from origin_turn_id + task_id
    # A6 / P0-2: Strictly distinguish empty receipts from lookup failures!
    db_receipts: List[TurnSideEffectRecord] = []
    receipt_lookup_errors: List[Dict[str, str]] = []
    list_se_fn = getattr(backend, "list_turn_side_effects", None)
    if callable(list_se_fn):
        for tid_q in dict.fromkeys(x for x in (effective_origin_turn_id, task_id) if x):
            try:
                db_receipts.extend(list(await list_se_fn(tid_q) or ()))
            except Exception as exc:
                receipt_lookup_errors.append(
                    {"turn_id": tid_q, "error": f"{type(exc).__name__}: {exc}"}
                )
    durable = checkpoint.get("durable_state")
    in_flight = durable.get("in_flight_side_effect") if isinstance(durable, Mapping) else None
    merged_receipts = _merge_receipts(
        facts_actions=facts.completed_actions,
        db_side_effects=db_receipts,
        in_flight=in_flight if isinstance(in_flight, Mapping) else None,
        scope_ref=facts.scope_ref,
    )

    return HandoffAdmission(
        is_handoff=True,
        allow_execution=True,
        handoff_id=handoff_id,
        origin_turn_id=effective_origin_turn_id,
        trace_id=effective_trace_id,
        trusted_goal_prompt=trusted_goal,
        goal_was_concatenated=goal_concatenated,
        execution_facts=facts,
        authoritative_remaining_budget=authoritative_remaining_budget,
        extensions_passthrough=copy.deepcopy(facts.extensions),
        inherited_receipts=merged_receipts,
        receipt_lookup_errors=receipt_lookup_errors,
        hub_turn_status=str(getattr(hub_turn, "status", "") or ""),
        hub_turn_executor=str(getattr(hub_turn, "active_executor", "") or ""),
    )


# ---------------------------------------------------------------------------
# A3: Remaining-Budget Continuity (Missing vs Zero vs Positive vs Invalid)
# ---------------------------------------------------------------------------
@dataclass
class HandoffBudgetResult:
    """Normalized handoff budget bounds and any hard pre-execution block."""

    has_handoff_budget: bool = False
    valid: bool = True
    effective_max_cost_cny: float = 0.0
    effective_max_steps: int = 1
    effective_timeout_sec: int = 10
    explicit_zero_cost: bool = False
    explicit_zero_steps: bool = False
    explicit_zero_wall: bool = False
    invalid_reason: str = ""
    baseline_record: Optional[Dict[str, Any]] = None


def _parse_budget_dim_float(
    raw_map: Mapping[str, Any],
    *,
    primary_keys: Sequence[str],
    scaled_keys: Sequence[Tuple[str, float]] = (),
) -> Tuple[str, Optional[float], str]:
    """Return (state, value, err) where state in {'missing', 'zero', 'positive', 'invalid'}."""
    found_vals: List[Tuple[str, float]] = []
    for k in primary_keys:
        if k in raw_map and raw_map[k] is not None:
            v = raw_map[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return "invalid", None, f"交接预算字段 {k} 类型非法（{type(v).__name__}）"
            fv = float(v)
            if not math.isfinite(fv) or fv < 0.0:
                return "invalid", None, f"交接预算字段 {k} 数值非法（{v}）"
            found_vals.append((k, fv))
    for k, scale in scaled_keys:
        if k in raw_map and raw_map[k] is not None:
            v = raw_map[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return "invalid", None, f"交接预算字段 {k} 类型非法（{type(v).__name__}）"
            fv = float(v)
            if not math.isfinite(fv) or fv < 0.0:
                return "invalid", None, f"交接预算字段 {k} 数值非法（{v}）"
            found_vals.append((k, fv * scale))
    if not found_vals:
        return "missing", None, ""
    # Conservative minimum if multiple aliases were supplied simultaneously
    eff = min(v for _, v in found_vals)
    if eff == 0.0:
        return "zero", 0.0, ""
    return "positive", eff, ""


def _parse_budget_dim_int(
    raw_map: Mapping[str, Any],
    *,
    primary_keys: Sequence[str],
) -> Tuple[str, Optional[int], str]:
    found_vals: List[int] = []
    for k in primary_keys:
        if k in raw_map and raw_map[k] is not None:
            v = raw_map[k]
            if isinstance(v, bool) or not isinstance(v, int):
                if isinstance(v, float) and math.isfinite(v) and v >= 0.0 and v.is_integer():
                    found_vals.append(int(v))
                else:
                    return "invalid", None, f"交接步数字段 {k} 非法（{v!r}）"
            else:
                if v < 0:
                    return "invalid", None, f"交接步数字段 {k} 为负值（{v}）"
                found_vals.append(v)
    if not found_vals:
        return "missing", None, ""
    eff = min(found_vals)
    return ("zero" if eff == 0 else "positive"), eff, ""


def _combine_budget_dim_float(
    a: Tuple[str, Optional[float], str],
    b: Tuple[str, Optional[float], str],
) -> Tuple[str, Optional[float], str]:
    """Conservatively combine two budget dimension parses (missing never relaxes a limit)."""
    sa, va, ea = a
    sb, vb, eb = b
    if sa == "invalid":
        return sa, None, ea
    if sb == "invalid":
        return sb, None, eb
    if sa == "zero" or sb == "zero":
        return "zero", 0.0, ""
    if sa == "positive" and sb == "positive":
        assert va is not None and vb is not None
        return "positive", min(va, vb), ""
    if sa == "positive":
        return "positive", va, ""
    if sb == "positive":
        return "positive", vb, ""
    return "missing", None, ""


def _combine_budget_dim_int(
    a: Tuple[str, Optional[int], str],
    b: Tuple[str, Optional[int], str],
) -> Tuple[str, Optional[int], str]:
    sa, va, ea = a
    sb, vb, eb = b
    if sa == "invalid":
        return sa, None, ea
    if sb == "invalid":
        return sb, None, eb
    if sa == "zero" or sb == "zero":
        return "zero", 0, ""
    if sa == "positive" and sb == "positive":
        assert va is not None and vb is not None
        return "positive", min(va, vb), ""
    if sa == "positive":
        return "positive", va, ""
    if sb == "positive":
        return "positive", vb, ""
    return "missing", None, ""


def _parse_remaining_budget_map(
    raw_map: Mapping[str, Any],
) -> Tuple[
    Tuple[str, Optional[float], str],
    Tuple[str, Optional[int], str],
    Tuple[str, Optional[float], str],
]:
    if not isinstance(raw_map, Mapping) or not raw_map:
        return ("missing", None, ""), ("missing", None, ""), ("missing", None, "")
    c = _parse_budget_dim_float(
        raw_map,
        primary_keys=("remaining_cost_cny", "cost_cny", "max_cost_cny"),
        scaled_keys=(("remaining_cost_fen", 0.01), ("cost_fen", 0.01)),
    )
    s = _parse_budget_dim_int(
        raw_map,
        primary_keys=("remaining_steps", "steps", "max_steps"),
    )
    w = _parse_budget_dim_float(
        raw_map,
        primary_keys=(
            "remaining_wall_seconds",
            "wall_seconds",
            "remaining_time_sec",
            "max_wall_seconds",
        ),
        scaled_keys=(("remaining_wall_ms", 0.001), ("wall_ms", 0.001)),
    )
    return c, s, w


def _parse_existing_baseline(
    base_map: Mapping[str, Any],
) -> Tuple[
    Tuple[str, Optional[float], str],
    Tuple[str, Optional[int], str],
    Tuple[str, Optional[float], str],
]:
    c_state = str(base_map.get("cost_state") or "missing")
    s_state = str(base_map.get("steps_state") or "missing")
    w_state = str(base_map.get("wall_state") or "missing")
    b_cost = base_map.get("cost_cny")
    b_steps = base_map.get("steps")
    b_wall = base_map.get("wall_seconds")

    if c_state == "zero":
        c_res: Tuple[str, Optional[float], str] = ("zero", 0.0, "")
    elif c_state == "positive" and isinstance(b_cost, (int, float)) and not isinstance(b_cost, bool) and math.isfinite(float(b_cost)) and float(b_cost) > 0.0:
        c_res = ("positive", float(b_cost), "")
    else:
        c_res = ("missing", None, "")

    if s_state == "zero":
        s_res: Tuple[str, Optional[int], str] = ("zero", 0, "")
    elif s_state == "positive" and isinstance(b_steps, int) and not isinstance(b_steps, bool) and b_steps > 0:
        s_res = ("positive", b_steps, "")
    else:
        s_res = ("missing", None, "")

    if w_state == "zero":
        w_res: Tuple[str, Optional[float], str] = ("zero", 0.0, "")
    elif w_state == "positive" and isinstance(b_wall, (int, float)) and not isinstance(b_wall, bool) and math.isfinite(float(b_wall)) and float(b_wall) > 0.0:
        w_res = ("positive", float(b_wall), "")
    else:
        w_res = ("missing", None, "")

    return c_res, s_res, w_res


def resolve_handoff_budget_bounds(
    *,
    admission: HandoffAdmission,
    mandate: Any,
    max_steps: int,
    timeout_sec: int,
    checkpoint: Dict[str, Any],
) -> HandoffBudgetResult:
    """Compute strict, idempotent handoff budget bounds BEFORE TaskBudgetManager creation (A3).

    - Checks BOTH local checkpoint ``execution_facts.remaining_budget`` AND authoritative
      SQLite ``hub_turns.execution_facts.remaining_budget`` field-by-field so missing local
      fields NEVER relax authoritative ceilings (P0-5).
    - On first handoff run, binds ``handoff_budget_baseline_v1`` = min(mandate, merged_remaining).
    - On subsequent resumes, reuses that baseline (NEVER re-granting ``remaining_budget``),
      still reconciling any authoritative DB dimension that was missing in an older baseline,
      while preserving W6 consumed usage and legitimate ``continuation_grant`` increments.
    - Distinguishes missing (inherit mandate), explicit 0 (block), positive, and invalid (fail-closed).
    """
    cur_cost = max(0.0, float(getattr(mandate, "max_cost_cny", 0.0) or 0.0))
    cur_steps = max(1, int(max_steps))
    cur_wall = max(10, int(timeout_sec))

    existing_base = checkpoint.get("handoff_budget_baseline_v1")
    has_existing_base = (
        isinstance(existing_base, Mapping)
        and existing_base.get("applied") is True
        and (
            not admission.handoff_id
            or not existing_base.get("handoff_id")
            or str(existing_base.get("handoff_id")) == admission.handoff_id
        )
    )
    local_rem = admission.execution_facts.remaining_budget if admission.is_handoff else {}
    auth_rem = admission.authoritative_remaining_budget if admission.is_handoff else {}
    if not has_existing_base and not local_rem and not auth_rem:
        return HandoffBudgetResult(
            has_handoff_budget=False,
            valid=True,
            effective_max_cost_cny=cur_cost,
            effective_max_steps=cur_steps,
            effective_timeout_sec=cur_wall,
        )

    auth_c, auth_s, auth_w = _parse_remaining_budget_map(auth_rem)

    if has_existing_base:
        base_map = dict(existing_base)
        base_c, base_s, base_w = _parse_existing_baseline(base_map)
        c_state, c_val, c_err = _combine_budget_dim_float(base_c, auth_c)
        s_state, s_val, s_err = _combine_budget_dim_int(base_s, auth_s)
        w_state, w_val, w_err = _combine_budget_dim_float(base_w, auth_w)
    else:
        loc_c, loc_s, loc_w = _parse_remaining_budget_map(local_rem)
        c_state, c_val, c_err = _combine_budget_dim_float(loc_c, auth_c)
        s_state, s_val, s_err = _combine_budget_dim_int(loc_s, auth_s)
        w_state, w_val, w_err = _combine_budget_dim_float(loc_w, auth_w)

    if c_state == "invalid":
        return HandoffBudgetResult(
            has_handoff_budget=True,
            valid=False,
            effective_max_cost_cny=0.0,
            effective_max_steps=0,
            effective_timeout_sec=0,
            invalid_reason=c_err,
        )
    if s_state == "invalid":
        return HandoffBudgetResult(
            has_handoff_budget=True,
            valid=False,
            effective_max_cost_cny=0.0,
            effective_max_steps=0,
            effective_timeout_sec=0,
            invalid_reason=s_err,
        )
    if w_state == "invalid":
        return HandoffBudgetResult(
            has_handoff_budget=True,
            valid=False,
            effective_max_cost_cny=0.0,
            effective_max_steps=0,
            effective_timeout_sec=0,
            invalid_reason=w_err,
        )

    eff_cost = cur_cost
    if c_state == "zero":
        eff_cost = 0.0
    elif c_state == "positive" and c_val is not None:
        eff_cost = min(cur_cost, c_val) if cur_cost > 0.0 else c_val

    eff_steps = cur_steps
    if s_state == "zero":
        eff_steps = 0
    elif s_state == "positive" and s_val is not None:
        eff_steps = min(cur_steps, s_val)

    eff_wall = cur_wall
    if w_state == "zero":
        eff_wall = 0
    elif w_state == "positive" and w_val is not None:
        eff_wall = min(cur_wall, max(1, int(math.floor(w_val))))

    baseline = {
        "applied": True,
        "handoff_id": admission.handoff_id,
        "cost_state": c_state,
        "cost_cny": eff_cost if c_state in ("zero", "positive") else None,
        "steps_state": s_state,
        "steps": eff_steps if s_state in ("zero", "positive") else None,
        "wall_state": w_state,
        "wall_seconds": float(eff_wall) if w_state in ("zero", "positive") else None,
    }
    return HandoffBudgetResult(
        has_handoff_budget=True,
        valid=True,
        effective_max_cost_cny=eff_cost,
        effective_max_steps=eff_steps,
        effective_timeout_sec=eff_wall,
        explicit_zero_cost=(c_state == "zero"),
        explicit_zero_steps=(s_state == "zero"),
        explicit_zero_wall=(w_state == "zero"),
        baseline_record=baseline,
    )


def has_effective_positive_grant(budget_manager: Any, dim: str) -> bool:
    """Check whether an explicit user continuation_grant added capacity on `dim`."""
    if budget_manager is None:
        return False
    if dim == "cost":
        return float(getattr(budget_manager, "_granted_cost_cny", 0.0) or 0.0) > 0.0
    if dim == "steps":
        return int(getattr(budget_manager, "_granted_steps", 0) or 0) > 0
    if dim == "wall":
        return float(getattr(budget_manager, "_granted_wall_seconds", 0.0) or 0.0) > 0.0
    return False


# ---------------------------------------------------------------------------
# A4: Permission Revalidation & Message Hygiene / Rebuild on Resume
# ---------------------------------------------------------------------------
def _extract_plugin_ids_from_scope(plugin_scope: Any) -> List[str]:
    if plugin_scope is None:
        return []
    ids: Set[str] = set()
    if isinstance(plugin_scope, Mapping):
        for key in ("allowed_plugins", "plugins", "plugin_ids"):
            vals = plugin_scope.get(key)
            if isinstance(vals, (list, tuple, set)):
                for item in vals:
                    if str(item).strip():
                        ids.add(str(item).strip())
        if isinstance(plugin_scope.get("scopes"), list):
            for sc in plugin_scope["scopes"]:
                if isinstance(sc, Mapping):
                    pid = str(sc.get("plugin_id") or sc.get("id") or "").strip()
                    if pid:
                        ids.add(pid)
        return sorted(ids)
    scopes = (plugin_scope,) if hasattr(plugin_scope, "plugin_id") else (
        tuple(plugin_scope) if isinstance(plugin_scope, (list, tuple, set)) else ()
    )
    for sc in scopes:
        pid = str(getattr(sc, "plugin_id", "") or getattr(sc, "id", "") or "").strip()
        if pid:
            ids.add(pid)
    return sorted(ids)


def filter_currently_authorized_skills(
    selected_skill_ids: Sequence[str],
    *,
    skill_manager: Any = None,
    external_skill_store: Any = None,
    client_skill_catalog: Any = None,
    revoked_skill_ids: Sequence[str] = (),
    allowed_skill_tags: Optional[Sequence[str]] = None,
) -> Tuple[List[str], List[str], Dict[str, str]]:
    """Revalidate skill IDs against current stores/revocations; return (kept, dropped, versions)."""
    revoked = {str(s).strip() for s in (revoked_skill_ids or ()) if str(s).strip()}
    allowed_tags = (
        {str(t).strip().lower() for t in allowed_skill_tags if str(t).strip()}
        if allowed_skill_tags is not None
        else None
    )
    kept: List[str] = []
    dropped: List[str] = []
    versions: Dict[str, str] = {}

    for raw_sid in selected_skill_ids or ():
        sid = str(raw_sid or "").strip()
        if not sid:
            continue
        if sid in revoked:
            dropped.append(sid)
            continue

        found_valid = False
        found_version = ""

        # Check local skill_manager
        if skill_manager is not None:
            get_skill = getattr(skill_manager, "get_skill", None) or getattr(skill_manager, "get", None)
            if callable(get_skill):
                try:
                    sk = get_skill(sid)
                except Exception:
                    sk = None
                if sk is not None:
                    if getattr(sk, "enabled", True) is False or getattr(sk, "revoked", False) is True:
                        dropped.append(sid)
                        continue
                    if allowed_tags is not None:
                        sk_tags = {str(t).strip().lower() for t in (getattr(sk, "tags", ()) or ())}
                        if sk_tags and not (sk_tags & allowed_tags):
                            dropped.append(sid)
                            continue
                    found_valid = True
                    found_version = str(
                        getattr(sk, "version", "")
                        or getattr(sk, "content_hash", "")
                        or getattr(sk, "updated_at", "")
                        or "v1"
                    )

        # Check external_skill_store
        if not found_valid and external_skill_store is not None:
            get_ext = getattr(external_skill_store, "get_skill", None) or getattr(external_skill_store, "get", None)
            if callable(get_ext):
                try:
                    sk = get_ext(sid)
                except Exception:
                    sk = None
                if sk is not None:
                    if getattr(sk, "enabled", True) is False or getattr(sk, "revoked", False) is True:
                        dropped.append(sid)
                        continue
                    found_valid = True
                    found_version = str(
                        getattr(sk, "version", "")
                        or getattr(sk, "content_hash", "")
                        or "ext_v1"
                    )

        # Check client_skill_catalog
        if not found_valid and client_skill_catalog is not None:
            lookup_fn = getattr(client_skill_catalog, "get", None) or getattr(
                client_skill_catalog, "get_entry", None
            )
            entry = None
            if callable(lookup_fn):
                try:
                    entry = lookup_fn(sid)
                except Exception:
                    entry = None
            elif hasattr(client_skill_catalog, "entries"):
                raw_entries = getattr(client_skill_catalog, "entries", None)
                if isinstance(raw_entries, Mapping):
                    entry = raw_entries.get(sid)
                elif isinstance(raw_entries, (list, tuple)):
                    entry = next(
                        (e for e in raw_entries if str(getattr(e, "skill_id", getattr(e, "id", "")) or "") == sid),
                        None,
                    )
            if entry is not None:
                if getattr(entry, "enabled", True) is False or getattr(entry, "revoked", False) is True:
                    dropped.append(sid)
                    continue
                found_valid = True
                found_version = str(
                    getattr(entry, "version", "")
                    or getattr(entry, "digest", "")
                    or "client_v1"
                )

        # If any skill store is wired and the skill was not found in any of them, it was deleted/revoked!
        any_store_present = any(
            x is not None for x in (skill_manager, external_skill_store, client_skill_catalog)
        )
        if any_store_present and not found_valid:
            dropped.append(sid)
            continue

        kept.append(sid)
        if found_version:
            versions[sid] = found_version

    return kept, dropped, versions


def build_authority_snapshot(
    *,
    mandate: Any,
    visible_tools: Iterable[str],
    injected_skill_ids: Iterable[str],
    skill_versions: Mapping[str, str],
    plugin_scope: Any,
    scope_ref: str = "",
    scope_version: str = "",
    revoked_plugins: Iterable[str] = (),
    revoked_skills: Iterable[str] = (),
) -> Dict[str, Any]:
    """Capture a verifiable authority snapshot for resume drift detection (A4)."""
    norm_paths: List[str] = []
    for p in getattr(mandate, "writable_paths", ()) or ():
        ps = str(p or "").strip()
        if ps:
            try:
                norm_paths.append(str(Path(ps).expanduser().resolve()))
            except OSError:
                norm_paths.append(ps)
    rev_plugins = {str(x).strip() for x in (revoked_plugins or ()) if str(x).strip()}
    allowed_plugins = sorted(
        {
            str(x).strip()
            for x in (
                *(getattr(mandate, "allowed_plugins", ()) or ()),
                *_extract_plugin_ids_from_scope(plugin_scope),
            )
            if str(x).strip() and str(x).strip() not in rev_plugins
        }
    )
    rev_skills = {str(x).strip() for x in (revoked_skills or ()) if str(x).strip()}
    active_skills = sorted(
        {str(s).strip() for s in (injected_skill_ids or ()) if str(s).strip() and str(s).strip() not in rev_skills}
    )
    payload = {
        "version": 1,
        "allowed_packs": sorted({str(p).strip() for p in (getattr(mandate, "allowed_packs", ()) or ()) if str(p).strip()}),
        "writable_paths": sorted(set(norm_paths)),
        "allowed_domains": sorted({str(d).strip().lower() for d in (getattr(mandate, "allowed_domains", ()) or ()) if str(d).strip()}),
        "allowed_tools": sorted({str(t).strip() for t in (visible_tools or ()) if str(t).strip()}),
        "allowed_plugins": allowed_plugins,
        "allowed_skills": active_skills,
        "skill_versions": {k: str(v) for k, v in sorted((skill_versions or {}).items())},
        "scope_ref": str(scope_ref or "").strip(),
        "scope_version": str(scope_version or "").strip(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    payload["fingerprint"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return payload


def detect_authority_narrowing(
    previous_snapshot: Any,
    current_snapshot: Mapping[str, Any],
    *,
    dropped_skills: Sequence[str] = (),
    dropped_expanded_tools: Sequence[str] = (),
    restored_plugin_scope_raw: Any = None,
) -> Tuple[bool, List[str]]:
    """Determine if resume MUST rebuild messages due to narrowed or unverifiable authority (A4)."""
    reasons: List[str] = []
    if dropped_skills:
        reasons.append(f"skills_revoked:{','.join(sorted(set(dropped_skills)))}")
    if dropped_expanded_tools:
        reasons.append(f"expanded_tools_revoked:{','.join(sorted(set(dropped_expanded_tools)))}")

    # Check if durable_state.plugin_scope contained any plugin not in current allowed_plugins
    cur_plugins = set(current_snapshot.get("allowed_plugins") or ())
    if restored_plugin_scope_raw:
        old_scope_plugins = set(_extract_plugin_ids_from_scope(restored_plugin_scope_raw))
        if old_scope_plugins and not old_scope_plugins.issubset(cur_plugins):
            reasons.append(
                f"plugin_scope_revoked:{','.join(sorted(old_scope_plugins - cur_plugins))}"
            )

    if not isinstance(previous_snapshot, Mapping) or not previous_snapshot.get("fingerprint"):
        reasons.append("previous_authority_unverifiable")
        return True, reasons

    if previous_snapshot.get("version") != current_snapshot.get("version"):
        reasons.append("authority_schema_version_mismatch")

    for field_name in (
        "allowed_packs",
        "writable_paths",
        "allowed_domains",
        "allowed_tools",
        "allowed_plugins",
        "allowed_skills",
    ):
        prev_set = set(previous_snapshot.get(field_name) or ())
        cur_set = set(current_snapshot.get(field_name) or ())
        removed = prev_set - cur_set
        if removed:
            reasons.append(f"{field_name}_narrowed:{','.join(sorted(removed)[:6])}")

    # Any skill version drift invalidates cached skill bodies in old messages
    prev_vers = previous_snapshot.get("skill_versions")
    cur_vers = current_snapshot.get("skill_versions")
    if isinstance(prev_vers, Mapping) and isinstance(cur_vers, Mapping):
        for sk_id, old_v in prev_vers.items():
            if sk_id in cur_vers and str(cur_vers[sk_id]) != str(old_v):
                reasons.append(f"skill_version_changed:{sk_id}")

    prev_scope = str(previous_snapshot.get("scope_ref") or "").strip()
    cur_scope = str(current_snapshot.get("scope_ref") or "").strip()
    if prev_scope and cur_scope and prev_scope != cur_scope:
        reasons.append(f"scope_ref_changed:{prev_scope}->{cur_scope}")
    prev_sv = str(previous_snapshot.get("scope_version") or "").strip()
    cur_sv = str(current_snapshot.get("scope_version") or "").strip()
    if prev_sv and cur_sv and prev_sv != cur_sv:
        reasons.append(f"scope_version_changed:{prev_sv}->{cur_sv}")

    return bool(reasons), reasons


def drop_orphaned_tool_messages(messages: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Ensure every ``role='tool'`` message matches a preceding assistant ``tool_calls`` id."""
    out: List[Dict[str, Any]] = []
    valid_call_ids: Set[str] = set()
    for msg in messages or ():
        if not isinstance(msg, Mapping):
            continue
        role = str(msg.get("role") or "")
        if role == "assistant":
            tcs = msg.get("tool_calls") or []
            if isinstance(tcs, list):
                for tc in tcs:
                    if isinstance(tc, Mapping) and tc.get("id"):
                        valid_call_ids.add(str(tc["id"]))
            out.append(copy.deepcopy(dict(msg)))
        elif role == "tool":
            tcid = str(msg.get("tool_call_id") or "")
            if tcid and tcid in valid_call_ids:
                out.append(copy.deepcopy(dict(msg)))
        else:
            out.append(copy.deepcopy(dict(msg)))
    return out


@dataclass
class ContinuityPromptBundle:
    """Context-budget-aware continuity prompt with explicit overflow tracking (A2 / P0-3 / P0-4)."""

    text: str = ""
    omitted_constraints: List[Dict[str, Any]] = field(default_factory=list)
    omitted_pending_items: List[Dict[str, Any]] = field(default_factory=list)
    truncated_clauses: List[Dict[str, Any]] = field(default_factory=list)
    has_unverified_overflow: bool = False
    has_unverified_constraint_overflow: bool = False

    def to_snapshot(self) -> Dict[str, Any]:
        return {
            "has_unverified_overflow": self.has_unverified_overflow,
            "has_unverified_constraint_overflow": self.has_unverified_constraint_overflow,
            "omitted_constraints_count": len(self.omitted_constraints),
            "omitted_pending_items_count": len(self.omitted_pending_items),
            "truncated_clauses_count": len(self.truncated_clauses),
        }


def _compact_head_tail(text: str, budget_chars: int) -> Tuple[str, bool]:
    """Preserve BOTH head and tail when a single clause exceeds remaining context budget."""
    if len(text) <= budget_chars:
        return text, False
    marker = " …[中段超出上下文容量已省略，须核实完整条款]… "
    if budget_chars <= len(marker) + 16:
        # Extreme tiny budget: keep tail priority? Keep equal minimal head+tail
        half = max(4, (budget_chars - 3) // 2)
        return text[:half].rstrip() + "…" + text[-half:].lstrip(), True
    usable = budget_chars - len(marker)
    head_len = usable // 2
    tail_len = usable - head_len
    return text[:head_len].rstrip() + marker + text[-tail_len:].lstrip(), True


def _render_item_list_with_budget(
    items: Sequence[str],
    *,
    kind: str,
    budget_chars: int,
    redactor: Optional[Callable[[str], str]],
) -> Tuple[List[str], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Render ALL items verbatim when within budget; otherwise preserve head+tail and record overflow."""
    cleaned: List[Tuple[int, str]] = []
    for idx, raw in enumerate(items or (), start=1):
        red = _redact_only(raw, redactor)
        if red:
            cleaned.append((idx, red))
    if not cleaned:
        return [], [], []

    full_lines = [f"  {idx}. {txt}" for idx, txt in cleaned]
    if sum(len(line) + 1 for line in full_lines) <= budget_chars:
        return full_lines, [], []

    # Budget genuinely exceeded: try to fit every item using head+tail compaction before omitting any.
    rendered: List[str] = []
    omitted: List[Dict[str, Any]] = []
    truncated: List[Dict[str, Any]] = []
    n = len(cleaned)
    min_per_item = 48
    if budget_chars >= n * min_per_item:
        # Allocate proportionally, guaranteeing every item (head + tail) is visible!
        per_cap = max(min_per_item, budget_chars // n - 8)
        remaining = budget_chars
        for idx, txt in cleaned:
            prefix = f"  {idx}. "
            avail = max(min_per_item - len(prefix), min(len(txt), per_cap, remaining - len(prefix) - 1))
            if avail < 16:
                omitted.append(
                    {
                        "kind": kind,
                        "index": idx,
                        "digest": hashlib.sha256(txt.encode("utf-8")).hexdigest()[:12],
                    }
                )
                continue
            body, was_trunc = _compact_head_tail(txt, avail)
            line = prefix + body
            rendered.append(line)
            remaining -= len(line) + 1
            if was_trunc:
                truncated.append(
                    {
                        "kind": kind,
                        "index": idx,
                        "original_len": len(txt),
                        "digest": hashlib.sha256(txt.encode("utf-8")).hexdigest()[:12],
                    }
                )
        return rendered, omitted, truncated

    # Even minimal head+tail for every item cannot fit in budget -> keep as many from head & tail as fit,
    # explicitly recording every omitted index so verification CANNOT silently pass!
    used = 0
    keep_indices: List[int] = []
    # Interleave head and tail so neither early nor late constraints are silently discarded
    left, right = 0, n - 1
    turn_left = True
    while left <= right:
        pick = left if turn_left else right
        if turn_left:
            left += 1
        else:
            right -= 1
        turn_left = not turn_left
        idx, txt = cleaned[pick]
        prefix = f"  {idx}. "
        avail = min(len(txt), max(24, min(120, budget_chars - used - len(prefix) - 1)))
        if used + len(prefix) + 24 > budget_chars:
            omitted.append(
                {
                    "kind": kind,
                    "index": idx,
                    "digest": hashlib.sha256(txt.encode("utf-8")).hexdigest()[:12],
                }
            )
            continue
        body, was_trunc = _compact_head_tail(txt, avail)
        line = prefix + body
        used += len(line) + 1
        keep_indices.append(pick)
        if was_trunc:
            truncated.append(
                {
                    "kind": kind,
                    "index": idx,
                    "original_len": len(txt),
                    "digest": hashlib.sha256(txt.encode("utf-8")).hexdigest()[:12],
                }
            )
    # Re-render kept items in original order for readability
    kept_set = set(keep_indices)
    used_re = 0
    for pos, (idx, txt) in enumerate(cleaned):
        if pos not in kept_set:
            continue
        prefix = f"  {idx}. "
        avail = min(len(txt), max(24, min(120, budget_chars - used_re - len(prefix) - 1)))
        body, _ = _compact_head_tail(txt, avail)
        line = prefix + body
        rendered.append(line)
        used_re += len(line) + 1
    return rendered, omitted, truncated


def build_handoff_continuity_prompt(
    *,
    admission: HandoffAdmission,
    receipts: Sequence[Mapping[str, Any]],
    allowed_roots: Sequence[str] = (),
    rebuilt_reasons: Sequence[str] = (),
    redactor: Optional[Callable[[str], str]] = None,
    max_chars: Optional[int] = None,
    max_tokens: Optional[int] = None,
    active_scope_ref: Optional[str] = None,
    active_scope_version: Optional[str] = None,
) -> ContinuityPromptBundle:
    """Render complete, redacted continuity facts bounded by actual model context capacity (A2 / P0-4).

    Never silently drops trailing user constraints or truncates long clause tails.
    When constraints or pending items genuinely exceed context capacity, preserves
    head+tail where possible and marks ``has_unverified_overflow=True`` (and
    ``has_unverified_constraint_overflow=True`` when hard user constraints overflow)
    so pre-write protection and finalization cannot silently bypass them.
    """
    if max_chars is not None and max_chars > 0:
        total_budget = max(256, int(max_chars))
    elif max_tokens is not None and max_tokens > 0:
        # Allocate dynamically from the model's resolved context budget (~3 chars/token)
        total_budget = max(2048, int(max_tokens) * 3)
    else:
        total_budget = 24000

    header_lines: List[str] = []
    facts = admission.execution_facts
    if admission.is_handoff:
        header_lines.append(
            f"- 交接标识：{admission.handoff_id or 'structured_facts'}"
            + (f"（origin_turn_id={admission.origin_turn_id}）" if admission.origin_turn_id else "")
        )
    eff_scope_ref = (
        str(active_scope_ref).strip()
        if active_scope_ref is not None
        else str(facts.scope_ref or "").strip()
    )
    eff_scope_ver = (
        str(active_scope_version).strip()
        if active_scope_version is not None
        else str(facts.scope_version or "").strip()
    )
    if eff_scope_ref:
        sv = f" (version={eff_scope_ver})" if eff_scope_ver else ""
        header_lines.append(
            f"- 当前作用域：{_redact_only(eff_scope_ref, redactor)}{sv}"
        )
    if admission.receipt_lookup_errors:
        failed_tids = ", ".join(
            str(e.get("turn_id") or "?") for e in admission.receipt_lookup_errors
        )
        header_lines.append(
            f"- 写入回执账本读取失败（{failed_tids}）：系统已暂停可能受影响的写操作以防重复或覆盖；"
            "请先使用只读工具核实状态，恢复账本核验前不可声称完成。"
        )

    # Reserve space for header and footer notices, then give priority to user_constraints -> pending_items -> receipts
    used_chars = sum(len(x) + 1 for x in header_lines) + 160
    avail_body = max(128, total_budget - used_chars)

    has_constraints = bool(facts.user_constraints)
    has_pending = bool(facts.pending_items)

    # Measure exact verbatim need first so we never artificially cap constraints or pending items!
    c_need = sum(len(_redact_only(c, redactor)) + 8 for c in (facts.user_constraints or ()))
    p_need = sum(len(_redact_only(p, redactor)) + 8 for p in (facts.pending_items or ()))
    if c_need + p_need <= avail_body:
        c_budget = max(c_need + 32, 0)
        p_budget = max(p_need + 32, 0)
    elif has_constraints and has_pending:
        # Prioritize user constraints (65%) while preserving pending items (35%)
        c_budget = min(c_need + 32, max(128, int(avail_body * 0.65)))
        p_budget = max(64, avail_body - c_budget)
    elif has_constraints:
        c_budget = avail_body
        p_budget = 0
    else:
        c_budget = 0
        p_budget = avail_body

    c_lines, c_omitted, c_trunc = _render_item_list_with_budget(
        facts.user_constraints,
        kind="user_constraint",
        budget_chars=c_budget,
        redactor=redactor,
    )
    p_lines, p_omitted, p_trunc = _render_item_list_with_budget(
        facts.pending_items,
        kind="pending_item",
        budget_chars=p_budget,
        redactor=redactor,
    )

    lines: List[str] = list(header_lines)
    if c_lines:
        lines.append("- 用户约束（必须完整遵守）：")
        lines.extend(c_lines)
    if p_lines:
        lines.append("- 待推进事项（请自主规划执行方式）：")
        lines.extend(p_lines)

    has_constraint_overflow = bool(c_omitted or c_trunc)
    has_overflow = bool(c_omitted or p_omitted or c_trunc or p_trunc)
    if has_overflow:
        ov_parts: List[str] = []
        if c_omitted:
            ov_parts.append(
                f"{len(c_omitted)} 条用户约束超出上下文容量未完整注入（序号：{[x['index'] for x in c_omitted]}）"
            )
        if p_omitted:
            ov_parts.append(
                f"{len(p_omitted)} 条待推进事项超出上下文容量未完整注入（序号：{[x['index'] for x in p_omitted]}）"
            )
        if c_trunc or p_trunc:
            ov_parts.append(
                f"{len(c_trunc) + len(p_trunc)} 条超长条款仅保留首尾片段，中段超出容量待核实"
            )
        lines.append(
            "- [未核实容量溢出] "
            + "；".join(ov_parts)
            + "。未完整核实前禁止静默判定完成"
            + ("，且系统已暂停受影响的写操作，仅允许只读核实。" if has_constraint_overflow else "。")
        )

    succeeded_lines: List[str] = []
    uncertain_lines: List[str] = []
    failed_lines: List[str] = []
    for rec in receipts or ():
        st = str(rec.get("status") or "uncertain")
        tn = str(rec.get("tool_name") or "?")
        oid = str(rec.get("op_id") or "")
        ref = str(rec.get("result_ref") or "")
        if ref.startswith(("path:", "file_path:", "doc_path:", "sheet_path:")) and allowed_roots:
            raw_p = ref.split(":", 1)[1]
            if not path_within(raw_p, allowed_roots):
                ref = "[路径已超出当前授权范围]"
        tag = (
            f"{tn}"
            + (f"[{oid}]" if oid else "")
            + (f" -> {redact_and_clip(ref, redactor, limit=120)}" if ref else "")
        )
        if st == "succeeded":
            succeeded_lines.append(tag)
        elif st == "failed":
            failed_lines.append(tag)
        else:
            uncertain_lines.append(tag)

    if uncertain_lines:
        lines.append(
            "- 结果不明的写操作（系统已拦截自动重放；请先用只读工具核实实际状态，无法确认则保留已有成果并说明缺口）："
            + "；".join(uncertain_lines)
        )
    if succeeded_lines:
        lines.append(
            "- 已确认完成的写操作回执（直接复用成果，无需重复写入）："
            + "；".join(succeeded_lines)
        )
    if failed_lines:
        lines.append(
            "- 已确认未生效的写操作（可在当前授权内重新尝试）："
            + "；".join(failed_lines)
        )
    if rebuilt_reasons:
        lines.append(
            "- 恢复权限重验：检测到当前权限或上下文版本变化，已清除旧会话消息正文并按当前有效授权重建上下文。"
        )
    if not lines:
        return ContinuityPromptBundle()
    return ContinuityPromptBundle(
        text="[结构化任务连续性事实]\n" + "\n".join(lines),
        omitted_constraints=c_omitted,
        omitted_pending_items=p_omitted,
        truncated_clauses=c_trunc + p_trunc,
        has_unverified_overflow=has_overflow,
        has_unverified_constraint_overflow=has_constraint_overflow,
    )


def format_handoff_continuity_prompt(
    *,
    admission: HandoffAdmission,
    receipts: Sequence[Mapping[str, Any]],
    allowed_roots: Sequence[str] = (),
    rebuilt_reasons: Sequence[str] = (),
    redactor: Optional[Callable[[str], str]] = None,
    max_chars: Optional[int] = None,
    max_tokens: Optional[int] = None,
) -> str:
    """Backward-compatible wrapper returning rendered continuity prompt text."""
    return build_handoff_continuity_prompt(
        admission=admission,
        receipts=receipts,
        allowed_roots=allowed_roots,
        rebuilt_reasons=rebuilt_reasons,
        redactor=redactor,
        max_chars=max_chars,
        max_tokens=max_tokens,
    ).text


def format_verify_continuity_goal(
    base_goal: str,
    *,
    admission: HandoffAdmission,
    redactor: Optional[Callable[[str], str]] = None,
) -> str:
    """Attach full redacted handoff constraints & pending items for Critic verification (A2 / P0-4)."""
    if not admission.is_handoff:
        return str(base_goal or "")
    facts = admission.execution_facts
    extras: List[str] = []
    if facts.user_constraints:
        c_lines = [
            f"{idx}. {_redact_only(c, redactor)}"
            for idx, c in enumerate(facts.user_constraints, start=1)
            if _redact_only(c, redactor)
        ]
        if c_lines:
            extras.append("[交接用户约束（必须全部满足）]\n" + "\n".join(c_lines))
    if facts.pending_items:
        p_lines = [
            f"{idx}. {_redact_only(p, redactor)}"
            for idx, p in enumerate(facts.pending_items, start=1)
            if _redact_only(p, redactor)
        ]
        if p_lines:
            extras.append("[交接待推进事项]\n" + "\n".join(p_lines))
    if not extras:
        return str(base_goal or "")
    base = str(base_goal or "").strip()
    return f"{base}\n\n" + "\n\n".join(extras) if base else "\n\n".join(extras)


# ---------------------------------------------------------------------------
# A5: Step-Boundary Scope Change & Replay-Safe Interruption Handling
# ---------------------------------------------------------------------------
def scope_change_grant_key(raw_grant: Mapping[str, Any], *, task_id: str = "") -> str:
    """Compute a deterministic anti-replay identifier for a scope_change_authorization payload."""
    explicit_id = str(raw_grant.get("grant_id") or "").strip()
    if explicit_id:
        return f"id:{explicit_id}"
    payload = {
        "task_id": str(raw_grant.get("task_id") or task_id or "").strip(),
        "from_scope_ref": str(raw_grant.get("from_scope_ref") or "").strip(),
        "from_scope_version": str(raw_grant.get("from_scope_version") or "").strip(),
        "to_scope_ref": str(raw_grant.get("to_scope_ref") or "").strip(),
        "to_scope_version": str(raw_grant.get("to_scope_version") or "").strip(),
        "confirmed_by": str(raw_grant.get("confirmed_by") or "").strip().lower(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "fp:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def resolve_scope_change_authorization(
    checkpoint_data: Mapping[str, Any],
    *,
    task_id: str,
    current_scope_ref: str,
    current_scope_version: str = "",
    consumed_grant_ids: Optional[Set[str]] = None,
) -> Optional[Tuple[str, str]]:
    """Return ``(new_scope_ref, new_scope_version)`` ONLY on trusted, task- & source-bound user confirmation (P0-2)."""
    raw_grant = checkpoint_data.get("scope_change_authorization")
    if not isinstance(raw_grant, Mapping):
        return None
    if raw_grant.get("approved") is not True:
        return None
    if raw_grant.get("revoked") is True:
        return None
    # P0-2: confirmed_by MUST be explicitly present and equal "user" (never omit!).
    cby = raw_grant.get("confirmed_by")
    if not isinstance(cby, str) or cby.strip().lower() != "user":
        return None
    g_tid = raw_grant.get("task_id")
    if task_id and (not isinstance(g_tid, str) or g_tid.strip() != task_id):
        return None
    # P0-2: When current scope is known, from_scope_ref MUST be present and match exactly!
    g_from = raw_grant.get("from_scope_ref")
    cur_ref = str(current_scope_ref or "").strip()
    if cur_ref:
        if not isinstance(g_from, str) or g_from.strip() != cur_ref:
            return None
    elif g_from is not None:
        if not isinstance(g_from, str) or g_from.strip() != "":
            return None
    # P0-2: Whenever from_scope_version is explicitly provided, it MUST match current_scope_version!
    cur_ver = str(current_scope_version or "").strip()
    if "from_scope_version" in raw_grant and raw_grant.get("from_scope_version") is not None:
        g_from_ver = raw_grant.get("from_scope_version")
        if not isinstance(g_from_ver, str) or g_from_ver.strip() != cur_ver:
            return None
    # Anti-replay & anti-revocation check
    g_key = scope_change_grant_key(raw_grant, task_id=task_id)
    if consumed_grant_ids is not None and g_key in consumed_grant_ids:
        return None
    raw_revoked_grants = checkpoint_data.get("revoked_scope_grant_ids")
    if isinstance(raw_revoked_grants, (list, tuple, set)):
        rev_set = {str(x).strip() for x in raw_revoked_grants if str(x).strip()}
        raw_gid = str(raw_grant.get("grant_id") or "").strip()
        if g_key in rev_set or (raw_gid and raw_gid in rev_set):
            return None
    new_ref = raw_grant.get("to_scope_ref")
    if not isinstance(new_ref, str) or not new_ref.strip():
        return None
    new_ver = str(raw_grant.get("to_scope_version") or "").strip()
    if new_ref.strip() == cur_ref and (not new_ver or new_ver == cur_ver):
        return None
    return new_ref.strip(), new_ver


def dedup_inbox_items(
    inbox_items: Sequence[Any],
    *,
    consumed_ids: Set[str],
) -> Tuple[List[Any], List[str]]:
    """Filter out already-consumed inbox/steer messages to prevent replay (A5)."""
    fresh: List[Any] = []
    newly_added: List[str] = []
    for item in inbox_items or ():
        raw_id = str(
            getattr(item, "id", "")
            or getattr(item, "message_id", "")
            or getattr(item, "steer_id", "")
            or ""
        ).strip()
        if not raw_id:
            sender = str(getattr(item, "sender", "user") or "user")
            content = str(getattr(item, "content", "") or "")
            created = str(getattr(item, "created_at", "") or "")
            raw_id = "fp:" + hashlib.sha256(
                f"{sender}|{created}|{content}".encode("utf-8")
            ).hexdigest()[:20]
        if raw_id in consumed_ids:
            continue
        consumed_ids.add(raw_id)
        newly_added.append(raw_id)
        fresh.append(item)
    return fresh, newly_added


# ---------------------------------------------------------------------------
# A6: Task-Local Execution-Layer Side-Effect Guard
# ---------------------------------------------------------------------------
class WorkerContinuitySideEffectGuard:
    """Task-local side-effect guard attached to ``ctx.side_effect_guard`` (A6).

    Enforces write protection directly inside ``ToolExecutor`` (never prompt-only):
    - Read-only/safe tools are ALWAYS allowed so verification paths stay open.
    - ``succeeded`` receipt (matching op_id, or inherited (tool, args_digest) in the
      same scope without a distinct explicit idempotency_key): returns recorded
      receipt directly without executing ``tool.execute(...)`` (0 duplicate writes).
    - ``failed`` receipt: allows authorized retry (does NOT block valid retries).
    - ``prepared`` / ``uncertain`` receipt (including ``in_flight_side_effect``):
      hard-blocks write replay for that operation/tool while keeping read-only
      verification tools open; tracks unresolved uncertain writes so completion &
      positive learning are blocked until confirmed.
    - Delegates new writes to SQLite ``SideEffectGuard`` when available so
      durable ``turn_side_effects`` receipts are persisted.
    """

    def __init__(
        self,
        *,
        memory: Any,
        task_id: str,
        origin_turn_id: str = "",
        initial_receipts: Sequence[Mapping[str, Any]] = (),
        scope_ref: str = "",
        active_executor: str = "background",
        failed_lookup_turn_ids: Iterable[str] = (),
        scope_conflict_locked: bool = False,
        constraint_overflow_locked: bool = False,
        exec_owner_id: str = "",
        exec_epoch: Optional[int] = None,
        check_lease_fn: Any = None,
    ) -> None:
        self._memory = memory
        self._task_id = str(task_id or "")
        self._origin_turn_id = str(origin_turn_id or "")
        self._scope_ref = str(scope_ref or "")
        self._active_executor = str(active_executor or "background")
        self._exec_owner_id = str(exec_owner_id or "")
        self._exec_epoch = exec_epoch
        self._check_lease_fn = check_lease_fn
        self._sql_guard: Optional[SideEffectGuard] = (
            SideEffectGuard(memory)
            if memory is not None and callable(getattr(memory, "prepare_side_effect", None))
            else None
        )
        self._receipts_by_op: Dict[str, Dict[str, Any]] = {}
        self._receipts_by_ta: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        self._uncertain_tools: Set[str] = set()
        self._unresolved_uncertain_ops: Dict[str, Dict[str, Any]] = {}
        self._in_flight_meta: Dict[str, Dict[str, Any]] = {}
        self._blocked_events: List[Dict[str, Any]] = []
        self._superseded_scope_refs: Set[str] = set()
        self._scope_conflict_locked: bool = bool(scope_conflict_locked)
        self._constraint_overflow_locked: bool = bool(constraint_overflow_locked)
        self._failed_lookup_turn_ids: Dict[str, str] = {
            str(tid).strip(): "initial_lookup_failed"
            for tid in (failed_lookup_turn_ids or ())
            if str(tid).strip()
        }
        self._lookup_blocked_writes: Set[Tuple[str, str]] = set()
        self._unresolved_idempotency_conflicts: Dict[Tuple[str, str], Dict[str, Any]] = {}

        for rec in initial_receipts or ():
            self.register_receipt(rec)

    @property
    def unresolved_uncertain_ops(self) -> List[Dict[str, Any]]:
        return list(self._unresolved_uncertain_ops.values())

    @property
    def has_unresolved_uncertain_writes(self) -> bool:
        return bool(self._unresolved_uncertain_ops)

    @property
    def failed_lookup_turn_ids(self) -> List[str]:
        return sorted(self._failed_lookup_turn_ids.keys())

    @property
    def has_unresolved_receipt_lookup_error(self) -> bool:
        return bool(self._failed_lookup_turn_ids)

    @property
    def has_unresolved_lookup_blocked_writes(self) -> bool:
        return bool(self._lookup_blocked_writes)

    @property
    def has_unresolved_idempotency_conflicts(self) -> bool:
        return bool(self._unresolved_idempotency_conflicts)

    @property
    def unresolved_idempotency_conflicts(self) -> List[Dict[str, Any]]:
        return list(self._unresolved_idempotency_conflicts.values())

    @property
    def is_scope_conflict_locked(self) -> bool:
        return bool(self._scope_conflict_locked)

    @property
    def is_constraint_overflow_locked(self) -> bool:
        return bool(self._constraint_overflow_locked)

    @property
    def scope_conflict_blocked_write_count(self) -> int:
        return sum(
            1 for ev in self._blocked_events if ev.get("reason") == "scope_conflict_pending"
        )

    @property
    def constraint_overflow_blocked_write_count(self) -> int:
        return sum(
            1 for ev in self._blocked_events if ev.get("reason") == "constraint_overflow_pending"
        )

    def lock_constraint_overflow_writes(self, locked: bool = True) -> None:
        self._constraint_overflow_locked = bool(locked)

    @property
    def blocked_events(self) -> List[Dict[str, Any]]:
        return list(self._blocked_events)

    async def refresh_failed_receipt_lookups(self) -> bool:
        """Retry previously failed ``list_turn_side_effects`` lookups; return True if all resolved (A6 / P0-2)."""
        if not self._failed_lookup_turn_ids:
            return True
        list_se_fn = getattr(self._memory, "list_turn_side_effects", None)
        if not callable(list_se_fn):
            return False
        for tid_q in list(self._failed_lookup_turn_ids.keys()):
            try:
                rows = list(await list_se_fn(tid_q) or ())
            except Exception as exc:
                self._failed_lookup_turn_ids[tid_q] = f"{type(exc).__name__}: {exc}"
                continue
            for se in rows:
                entry = _normalize_receipt_entry(
                    {
                        "op_id": getattr(se, "op_id", ""),
                        "tool_name": getattr(se, "tool_name", ""),
                        "args_digest": getattr(se, "args_digest", ""),
                        "status": getattr(se, "status", "uncertain"),
                        "result_ref": getattr(se, "result_ref", ""),
                        "result_summary": getattr(se, "result_summary", ""),
                    },
                    source="sqlite_side_effects_recovered",
                    default_scope_ref=self._scope_ref,
                )
                if entry is not None:
                    self.register_receipt(entry)
            self._failed_lookup_turn_ids.pop(tid_q, None)
        return not self._failed_lookup_turn_ids

    def register_receipt(self, rec: Mapping[str, Any]) -> None:
        entry = dict(rec)
        op_id = str(entry.get("op_id") or "").strip()
        tool_name = str(entry.get("tool_name") or "").strip()
        args_digest = str(entry.get("args_digest") or "").strip()
        status = str(entry.get("status") or "uncertain").strip().lower()
        if op_id:
            self._receipts_by_op[op_id] = entry
        if tool_name and args_digest:
            bucket = self._receipts_by_ta.setdefault((tool_name, args_digest), [])
            if not any(b.get("op_id") == op_id and op_id for b in bucket):
                bucket.append(entry)
        if status in ("prepared", "uncertain"):
            key = op_id or f"tool:{tool_name}:{args_digest}"
            self._unresolved_uncertain_ops[key] = entry
            if tool_name:
                self._uncertain_tools.add(tool_name)
        elif status in ("succeeded", "failed"):
            key = op_id or f"tool:{tool_name}:{args_digest}"
            self._unresolved_uncertain_ops.pop(key, None)
            if status == "succeeded" and tool_name and args_digest:
                self._lookup_blocked_writes.discard((tool_name, args_digest))
                self._unresolved_idempotency_conflicts.pop((tool_name, args_digest), None)
            if tool_name and not any(
                v.get("tool_name") == tool_name for v in self._unresolved_uncertain_ops.values()
            ):
                self._uncertain_tools.discard(tool_name)

    def switch_scope(self, new_scope_ref: str) -> None:
        """Invalidate prior scope receipts as completion proof for the new scope (A5)."""
        clean_new = str(new_scope_ref or "").strip()
        if clean_new and clean_new != self._scope_ref:
            if self._scope_ref:
                self._superseded_scope_refs.add(self._scope_ref)
            self._scope_ref = clean_new

    def lock_conflicting_writes(self, locked: bool = True) -> None:
        self._scope_conflict_locked = bool(locked)

    def revoke_ownership(self) -> None:
        self._active_executor = "none"

    def _find_matching_receipt(
        self,
        *,
        tool_name: str,
        args_digest: str,
        explicit_idempotency_key: str,
        explicit_op_id: str,
    ) -> Optional[Dict[str, Any]]:
        # 1) Exact explicit op_id match
        if explicit_op_id and explicit_op_id in self._receipts_by_op:
            return self._receipts_by_op[explicit_op_id]

        # 2) Explicit idempotency_key match across origin_turn_id & task_id
        if explicit_idempotency_key:
            for tid in (self._origin_turn_id, self._task_id):
                if not tid:
                    continue
                cand_op = compute_side_effect_op_id(
                    turn_id=tid,
                    step_index=0,
                    tool_name=tool_name,
                    args={},
                    idempotency_key=explicit_idempotency_key,
                )
                if cand_op in self._receipts_by_op:
                    return self._receipts_by_op[cand_op]
            for entry in self._receipts_by_op.values():
                if (
                    entry.get("tool_name") == tool_name
                    and entry.get("idempotency_key")
                    and entry.get("idempotency_key") == explicit_idempotency_key
                ):
                    return entry
            # Distinct explicit idempotency_key -> do NOT swallow as same operation!
            return None

        # 3) Inherited receipt match on (tool_name, args_digest) within active scope
        candidates = self._receipts_by_ta.get((tool_name, args_digest), ())
        for entry in reversed(candidates):
            e_scope = str(entry.get("scope_ref") or "").strip()
            if e_scope and e_scope in self._superseded_scope_refs:
                continue
            if entry.get("status") in ("prepared", "uncertain", "succeeded"):
                return entry
        return None

    async def before_execute(
        self,
        *,
        turn_id: str,
        thread_id: str,
        step_index: int,
        tool: Any,
        args: Mapping[str, Any],
        idempotency_key: str = "",
        active_executor: str = "background",
        origin_turn_id: str = "",
        expected_state_version: Optional[int] = None,
        expected_exec_owner_id: Optional[str] = None,
        expected_exec_epoch: Optional[int] = None,
    ) -> SideEffectDecision:
        if not is_side_effect_tool(tool, args):
            return SideEffectDecision(allow=True)

        eff_executor = (
            self._active_executor
            if self._active_executor != "background"
            else str(active_executor or self._active_executor)
        )
        if eff_executor not in ("foreground", "background"):
            return SideEffectDecision(
                allow=False,
                blocked_result=ToolResult(
                    ok=False,
                    output="EXECUTION_OWNERSHIP_LOST: 当前执行者已失去写入权，拒绝执行写操作。",
                    summary="无写入执行权",
                    status="blocked",
                ),
            )
        # R4 P0-1: Verify background execution-instance lease before allowing or replaying writes.
        if callable(self._check_lease_fn):
            try:
                lease_ok = await self._check_lease_fn()
            except Exception:
                lease_ok = False
            if not lease_ok:
                self._active_executor = "none"
                return SideEffectDecision(
                    allow=False,
                    blocked_result=ToolResult(
                        ok=False,
                        output="EXECUTION_OWNERSHIP_LOST: 当前执行租约已失效或被新实例接管，拒绝执行写操作。",
                        summary="执行租约已失效",
                        status="blocked",
                        metadata={"ownership_error": "exec_lease_lost"},
                    ),
                )

        tool_name = str(getattr(tool, "name", "") or "unknown_tool")
        if self._scope_conflict_locked:
            self._blocked_events.append(
                {"tool": tool_name, "op_id": "", "reason": "scope_conflict_pending"}
            )
            return SideEffectDecision(
                allow=False,
                blocked_result=ToolResult(
                    ok=False,
                    output="SCOPE_CONFLICT_WRITE_BLOCKED: 当前存在未确认的目标范围冲突，已暂停写入；请先确认目标范围。",
                    summary="目标冲突已停写",
                    status="blocked",
                ),
            )

        # P0-3 (R2): Pre-write protection when hard user constraints overflow context capacity.
        # Safe read-only tools already returned allow=True above; only affected writes are paused.
        if self._constraint_overflow_locked:
            self._blocked_events.append(
                {"tool": tool_name, "op_id": "", "reason": "constraint_overflow_pending"}
            )
            return SideEffectDecision(
                allow=False,
                requires_verification=True,
                blocked_result=ToolResult(
                    ok=False,
                    output=(
                        "CONSTRAINT_OVERFLOW_WRITE_BLOCKED: 用户强约束超出当前上下文容量未能完整呈现，"
                        "为防违反未见约束已暂停写操作；请先使用只读工具核实或分段确认完整约束。"
                    ),
                    summary="强约束未完整呈现（已暂停写入）",
                    status="blocked",
                    metadata={"requires_verification": True, "reason": "constraint_overflow_pending"},
                ),
            )

        # A6 / P0-2: If any authoritative side-effect ledger query failed, retry now.
        # If still unavailable, hard-block side-effect writes while keeping read-only tools open!
        args_digest = compute_args_digest(tool_name, args)
        if self._failed_lookup_turn_ids:
            resolved = await self.refresh_failed_receipt_lookups()
            if not resolved:
                self._lookup_blocked_writes.add((tool_name, args_digest))
                self._blocked_events.append(
                    {"tool": tool_name, "op_id": "", "reason": "receipt_lookup_unavailable"}
                )
                return SideEffectDecision(
                    allow=False,
                    requires_verification=True,
                    blocked_result=ToolResult(
                        ok=False,
                        output=(
                            "SIDE_EFFECT_RECEIPT_LOOKUP_UNAVAILABLE: 写入回执账本查询暂时失败"
                            f"（turn_ids={','.join(self.failed_lookup_turn_ids)}），为防重复或覆盖未确认写入，"
                            "已暂停写操作；请先使用只读工具核实状态，待账本恢复核验后再继续。"
                        ),
                        summary="回执账本暂不可用（已暂停写入）",
                        status="uncertain",
                        metadata={
                            "requires_verification": True,
                            "failed_lookup_turn_ids": self.failed_lookup_turn_ids,
                        },
                    ),
                )
        explicit_op_id = str(
            (args or {}).get("_op_id") or (args or {}).get("op_id") or ""
        ).strip()
        explicit_idemp = str(idempotency_key or "").strip()

        # Check matching receipt (succeeded / uncertain / failed)
        matched = self._find_matching_receipt(
            tool_name=tool_name,
            args_digest=args_digest,
            explicit_idempotency_key=explicit_idemp,
            explicit_op_id=explicit_op_id,
        )
        if matched is not None:
            m_status = str(matched.get("status") or "uncertain")
            m_op_id = str(matched.get("op_id") or "")
            m_tool = str(matched.get("tool_name") or "").strip()
            m_digest = str(matched.get("args_digest") or "").strip()
            m_scope = str(matched.get("scope_ref") or "").strip()
            payload_mismatch = (
                (bool(m_tool) and m_tool != tool_name)
                or not m_digest
                or m_digest != args_digest
            )
            scope_mismatch = bool(
                m_scope
                and (
                    m_scope in self._superseded_scope_refs
                    or (self._scope_ref and m_scope != self._scope_ref)
                )
            )
            if payload_mismatch or scope_mismatch:
                conflict_reason = (
                    "scope_mismatch" if scope_mismatch and not payload_mismatch else "args_digest_mismatch"
                )
                conflict_info = {
                    "tool": tool_name,
                    "op_id": m_op_id,
                    "reason": conflict_reason,
                    "expected_tool_name": m_tool,
                    "expected_args_digest": m_digest,
                    "actual_args_digest": args_digest,
                    "expected_scope_ref": m_scope,
                    "actual_scope_ref": self._scope_ref,
                }
                self._unresolved_idempotency_conflicts[(tool_name, args_digest)] = conflict_info
                self._blocked_events.append(
                    {"tool": tool_name, "op_id": m_op_id, "reason": "idempotency_key_conflict"}
                )
                return SideEffectDecision(
                    allow=False,
                    op_id=m_op_id,
                    args_digest=args_digest,
                    requires_verification=True,
                    blocked_result=ToolResult(
                        ok=False,
                        output=(
                            f"IDEMPOTENCY_KEY_CONFLICT: 业务操作键"
                            + (f" ({m_op_id})" if m_op_id else "")
                            + " 已关联不同参数、工具或作用域的写操作，"
                            "已拒绝复用旧回执且未自动改键重写；请核实目标状态后使用新的独立操作键。"
                        ),
                        summary="业务操作键参数或作用域冲突（已拒绝复用旧回执）",
                        status="blocked",
                        metadata={
                            "op_id": m_op_id,
                            "idempotency_conflict": True,
                            "requires_verification": True,
                            "conflict_reason": conflict_reason,
                            "expected_args_digest": m_digest,
                            "actual_args_digest": args_digest,
                        },
                    ),
                )
            if m_status == "succeeded":
                ref = str(matched.get("result_ref") or "")
                ref_part = f"（引用：{ref}）" if ref else ""
                summary = str(matched.get("result_summary") or "已提交（复用交接回执）")
                self._blocked_events.append(
                    {"tool": tool_name, "op_id": m_op_id, "reason": "already_succeeded"}
                )
                return SideEffectDecision(
                    allow=False,
                    op_id=m_op_id,
                    args_digest=args_digest,
                    blocked_result=ToolResult(
                        ok=True,
                        output=(
                            f"IDEMPOTENT_REPLAY_BLOCKED: 操作 {tool_name}"
                            + (f" ({m_op_id})" if m_op_id else "")
                            + f" 已在先前步骤提交成功{ref_part}，直接复用已有回执，未重复执行。摘要：{summary}"
                        ),
                        summary=summary,
                        status="ok",
                        metadata={
                            "op_id": m_op_id,
                            "replayed": False,
                            "already_committed": True,
                            "result_ref": ref,
                        },
                    ),
                )
            if m_status in ("prepared", "uncertain"):
                self._blocked_events.append(
                    {"tool": tool_name, "op_id": m_op_id, "reason": "uncertain_receipt"}
                )
                return SideEffectDecision(
                    allow=False,
                    op_id=m_op_id,
                    args_digest=args_digest,
                    requires_verification=True,
                    blocked_result=ToolResult(
                        ok=False,
                        output=(
                            f"SIDE_EFFECT_OUTCOME_UNCERTAIN: 操作 {tool_name}"
                            + (f" ({m_op_id})" if m_op_id else "")
                            + " 上次执行结果不明，严禁自动重放写入；请先使用只读工具核实状态，"
                            "无法确认时请保存当前成果并说明待核实缺口。"
                        ),
                        summary="写操作结果不明（已拦截重放）",
                        status="uncertain",
                        metadata={
                            "op_id": m_op_id,
                            "requires_verification": True,
                            "previous_status": m_status,
                        },
                    ),
                )
            # m_status == "failed": confirmed not executed/applied -> allowed to retry!

        # If this write tool has an unresolved uncertain receipt (even without args_digest,
        # e.g. from in_flight_side_effect), block write tool locally while keeping read-only open!
        if tool_name in self._uncertain_tools:
            self._blocked_events.append(
                {"tool": tool_name, "op_id": "", "reason": "uncertain_tool_locked"}
            )
            return SideEffectDecision(
                allow=False,
                args_digest=args_digest,
                requires_verification=True,
                blocked_result=ToolResult(
                    ok=False,
                    output=(
                        f"SIDE_EFFECT_OUTCOME_UNCERTAIN: 工具 {tool_name} 存在未核实的在途写操作，"
                        "已暂停该写工具调用；请先用只读工具核实目标状态。"
                    ),
                    summary="存在未核实写操作（已暂停写入）",
                    status="uncertain",
                    metadata={"requires_verification": True, "tool_name": tool_name},
                ),
            )

        # Persist new write intent to SQLite turn_side_effects if supported
        if self._sql_guard is not None:
            # Ensure fresh op_id on legitimate retry of a previously failed op
            eff_idemp = explicit_idemp
            if not eff_idemp and matched is not None and matched.get("status") == "failed":
                eff_idemp = f"retry:{self._task_id}:{step_index}:{args_digest}:{time.time_ns()}"
            eff_owner = expected_exec_owner_id if expected_exec_owner_id is not None else (self._exec_owner_id or None)
            eff_epoch = expected_exec_epoch if expected_exec_epoch is not None else self._exec_epoch
            decision = await self._sql_guard.before_execute(
                turn_id=str(turn_id or self._task_id),
                thread_id=str(thread_id or ""),
                step_index=int(step_index),
                tool=tool,
                args=args,
                idempotency_key=eff_idemp,
                active_executor=eff_executor,
                origin_turn_id=str(origin_turn_id or self._origin_turn_id),
                expected_state_version=expected_state_version,
                expected_exec_owner_id=eff_owner,
                expected_exec_epoch=eff_epoch,
            )
            if (
                not decision.allow
                and decision.blocked_result is not None
                and isinstance(getattr(decision.blocked_result, "metadata", None), dict)
                and decision.blocked_result.metadata.get("idempotency_conflict")
            ):
                self._unresolved_idempotency_conflicts[(tool_name, args_digest)] = {
                    "tool": tool_name,
                    "op_id": decision.op_id,
                    "reason": "sql_guard_idempotency_conflict",
                    "actual_args_digest": args_digest,
                }
                self._blocked_events.append(
                    {
                        "tool": tool_name,
                        "op_id": decision.op_id,
                        "reason": "idempotency_key_conflict",
                    }
                )
            if decision.allow and decision.op_id:
                self._in_flight_meta[decision.op_id] = {
                    "op_id": decision.op_id,
                    "tool_name": tool_name,
                    "args_digest": decision.args_digest or args_digest,
                    "idempotency_key": explicit_idemp,
                    "scope_ref": self._scope_ref,
                }
            return decision

        op_id = compute_side_effect_op_id(
            turn_id=str(turn_id or self._task_id),
            step_index=int(step_index),
            tool_name=tool_name,
            args=args,
            idempotency_key=explicit_idemp,
        )
        self._in_flight_meta[op_id] = {
            "op_id": op_id,
            "tool_name": tool_name,
            "args_digest": args_digest,
            "idempotency_key": explicit_idemp,
            "scope_ref": self._scope_ref,
        }
        return SideEffectDecision(allow=True, op_id=op_id, args_digest=args_digest)

    async def after_execute(
        self,
        op_id: str,
        *,
        result: Optional[ToolResult] = None,
        exc: Optional[BaseException] = None,
        redact_fn: Any = None,
        next_step_hint: str = "",
    ) -> Optional[TurnSideEffectRecord]:
        rec: Optional[TurnSideEffectRecord] = None
        if self._sql_guard is not None and op_id:
            rec = await self._sql_guard.after_execute(
                op_id,
                result=result,
                exc=exc,
                redact_fn=redact_fn,
                next_step_hint=next_step_hint,
            )
        meta = self._in_flight_meta.pop(op_id, {})
        if rec is not None:
            self.register_receipt(
                {
                    "op_id": rec.op_id,
                    "tool_name": rec.tool_name,
                    "args_digest": rec.args_digest,
                    "status": rec.status,
                    "result_ref": rec.result_ref,
                    "result_summary": rec.result_summary,
                    "idempotency_key": meta.get("idempotency_key", ""),
                    "scope_ref": meta.get("scope_ref", self._scope_ref),
                    "source": "background_worker",
                }
            )
        elif meta:
            st = "uncertain" if exc is not None or result is None else (
                "succeeded" if getattr(result, "ok", False) else "failed"
            )
            self.register_receipt(
                {
                    "op_id": op_id,
                    "tool_name": meta.get("tool_name", ""),
                    "args_digest": meta.get("args_digest", ""),
                    "status": st,
                    "result_ref": "",
                    "result_summary": str(getattr(result, "summary", "") or "")[:300]
                    if result is not None
                    else "",
                    "idempotency_key": meta.get("idempotency_key", ""),
                    "scope_ref": meta.get("scope_ref", self._scope_ref),
                    "source": "background_worker",
                }
            )
        return rec
