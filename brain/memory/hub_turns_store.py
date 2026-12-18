"""Cross-platform SQLite WAL persistence mixin for Durable Hub Turns.

Owns three tables isolated inside ``brain.memory.sqlite_store``:
- ``hub_turns``: Durable turn state machine, optimistic concurrency version,
  active executor ownership, structured execution facts, wait condition, and
  optional step checkpoint.
- ``turn_side_effects``: Pre-execution durable write-intent ledger keyed by a
  stable business ``op_id`` (never a model-generated ``tool_call_id``).
- ``turn_steers``: Persisted mid-turn steering instructions with explicit
  delivery lifecycle (``received`` -> ``applied`` | ``missed_boundary`` | ``cancelled``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple

HubTurnStatus = Literal[
    "queued",
    "running",
    "waiting_approval",
    "waiting_user",
    "handed_off",
    "completed",
    "cancelled",
    "failed",
]

ActiveExecutor = Literal["foreground", "background", "none"]
SideEffectStatus = Literal["prepared", "succeeded", "failed", "uncertain"]
SteerStatus = Literal["received", "applied", "missed_boundary", "cancelled"]

ACTIVE_HUB_TURN_STATUSES = frozenset(
    {"queued", "running", "waiting_approval", "waiting_user"}
)
TERMINAL_HUB_TURN_STATUSES = frozenset(
    {"handed_off", "completed", "cancelled", "failed"}
)


def compute_args_digest(tool_name: str, args: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest for a tool call's canonical payload."""
    canonical = json.dumps(
        {"tool": str(tool_name or ""), "args": _normalize_json_value(dict(args or {}))},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


class ExecutionOwnershipError(PermissionError):
    """Raised when a stale or unauthorized executor attempts a transactional side-effect write."""


def compute_side_effect_op_id(
    *,
    turn_id: str,
    step_index: int,
    tool_name: str,
    args: Mapping[str, Any],
    idempotency_key: str = "",
    origin_turn_id: str = "",
) -> str:
    """Derive a stable business operation ID independent of model tool_call_id.

    Uses ``origin_turn_id or turn_id`` as the root logical turn identity so a
    foreground-to-background handoff preserves the same business ``op_id`` even
    though background execution keeps ``ctx.turn_id = task_id``.
    """
    root_turn = str(origin_turn_id or turn_id or "").strip()
    if idempotency_key:
        raw = f"{root_turn}:{tool_name}:{idempotency_key}"
    else:
        digest = compute_args_digest(tool_name, args)
        raw = f"{root_turn}:{int(step_index)}:{tool_name}:{digest}"
    return f"op_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]}"


def _normalize_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _normalize_json_value(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_normalize_json_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if not raw:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(str(raw))
        if default is None:
            return parsed
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError):
        return default


@dataclass
class TurnExtensionState:
    """Versioned opaque extension slot for upper-layer capabilities (e.g. F3 skills).

    The runtime stores and restores this payload without interpreting domain
    semantics; upper layers own generation, validation, and permission checks.
    """

    namespace: str
    version: int = 1
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "namespace": str(self.namespace),
            "version": int(self.version),
            "data": dict(self.data or {}),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "TurnExtensionState":
        return cls(
            namespace=str(raw.get("namespace") or ""),
            version=int(raw.get("version") or 1),
            data=dict(raw.get("data") or {}) if isinstance(raw.get("data"), Mapping) else {},
        )


@dataclass
class ExecutionFacts:
    """Structured execution facts persisted independently of raw message truncation."""

    user_constraints: List[str] = field(default_factory=list)
    forbid_background_handoff: bool = False
    scope_ref: str = ""
    scope_version: str = ""
    completed_actions: List[Dict[str, Any]] = field(default_factory=list)
    remaining_budget: Dict[str, Any] = field(default_factory=dict)
    pending_items: List[str] = field(default_factory=list)
    extensions: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def set_extension(self, state: TurnExtensionState) -> None:
        if state.namespace:
            self.extensions[state.namespace] = state.to_dict()

    def get_extension(self, namespace: str) -> Optional[TurnExtensionState]:
        raw = self.extensions.get(str(namespace))
        if isinstance(raw, Mapping):
            return TurnExtensionState.from_dict(raw)
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_constraints": list(self.user_constraints),
            "forbid_background_handoff": bool(self.forbid_background_handoff),
            "scope_ref": str(self.scope_ref or ""),
            "scope_version": str(self.scope_version or ""),
            "completed_actions": list(self.completed_actions),
            "remaining_budget": dict(self.remaining_budget),
            "pending_items": list(self.pending_items),
            "extensions": dict(self.extensions),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "ExecutionFacts":
        if not isinstance(raw, Mapping):
            return cls()
        return cls(
            user_constraints=[str(x) for x in (raw.get("user_constraints") or []) if str(x)],
            forbid_background_handoff=bool(raw.get("forbid_background_handoff", False)),
            scope_ref=str(raw.get("scope_ref") or ""),
            scope_version=str(raw.get("scope_version") or ""),
            completed_actions=[
                dict(x) for x in (raw.get("completed_actions") or []) if isinstance(x, Mapping)
            ],
            remaining_budget=dict(raw.get("remaining_budget") or {})
            if isinstance(raw.get("remaining_budget"), Mapping)
            else {},
            pending_items=[str(x) for x in (raw.get("pending_items") or []) if str(x)],
            extensions={
                str(k): dict(v)
                for k, v in (raw.get("extensions") or {}).items()
                if isinstance(v, Mapping)
            }
            if isinstance(raw.get("extensions"), Mapping)
            else {},
        )


@dataclass
class TurnWaitCondition:
    """Declarative pause condition for approval or ask_user recovery."""

    request_id: str
    kind: Literal["approval", "ask_user", "side_effect_confirm"]
    target: str
    args_digest: str
    state_version: int
    prompt_summary: str = ""
    expires_at: float = 0.0
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": str(self.request_id),
            "kind": str(self.kind),
            "target": str(self.target),
            "args_digest": str(self.args_digest),
            "state_version": int(self.state_version),
            "prompt_summary": str(self.prompt_summary or "")[:200],
            "expires_at": float(self.expires_at or 0.0),
            "created_at": float(self.created_at or 0.0),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["TurnWaitCondition"]:
        if not isinstance(raw, Mapping) or not raw.get("request_id"):
            return None
        kind = str(raw.get("kind") or "approval")
        if kind not in ("approval", "ask_user", "side_effect_confirm"):
            kind = "approval"
        return cls(
            request_id=str(raw["request_id"]),
            kind=kind,  # type: ignore[arg-type]
            target=str(raw.get("target") or ""),
            args_digest=str(raw.get("args_digest") or ""),
            state_version=int(raw.get("state_version") or 1),
            prompt_summary=str(raw.get("prompt_summary") or ""),
            expires_at=float(raw.get("expires_at") or 0.0),
            created_at=float(raw.get("created_at") or 0.0),
        )


@dataclass
class HubTurnRecord:
    """Persisted cross-platform representation of a foreground Hub Turn."""

    turn_id: str
    thread_id: str
    trace_id: str = ""
    status: HubTurnStatus = "queued"
    state_version: int = 1
    run_epoch: int = 1
    active_executor: ActiveExecutor = "foreground"
    step_index: int = 0
    checkpoint_json: Optional[str] = None
    execution_facts: ExecutionFacts = field(default_factory=ExecutionFacts)
    wait_condition: Optional[TurnWaitCondition] = None
    handoff_id: Optional[str] = None
    handoff_task_id: str = ""
    last_committed_seq: int = 0
    final_answer_preview: str = ""
    error_message: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    expires_at: Optional[float] = None

    def to_projection(self) -> Dict[str, Any]:
        """Restricted cross-platform client projection.

        Deliberately excludes raw ``user_text``, ``checkpoint_json``, and skill
        bodies per security & data-minimization contract.
        """
        return {
            "turn_id": self.turn_id,
            "thread_id": self.thread_id,
            "trace_id": self.trace_id,
            "status": self.status,
            "state_version": self.state_version,
            "run_epoch": self.run_epoch,
            "active_executor": self.active_executor,
            "step_index": self.step_index,
            "has_checkpoint": bool(self.checkpoint_json),
            "wait_condition": self.wait_condition.to_dict() if self.wait_condition else None,
            "handoff_id": self.handoff_id or "",
            "handoff_task_id": self.handoff_task_id,
            "last_committed_seq": self.last_committed_seq,
            "final_answer_preview": self.final_answer_preview,
            "error_message": self.error_message,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
        }


@dataclass
class TurnSideEffectRecord:
    op_id: str
    turn_id: str
    thread_id: str
    step_index: int
    tool_name: str
    args_digest: str
    status: SideEffectStatus
    result_ref: str = ""
    result_summary: str = ""
    next_step_hint: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "op_id": self.op_id,
            "turn_id": self.turn_id,
            "thread_id": self.thread_id,
            "step_index": self.step_index,
            "tool_name": self.tool_name,
            "args_digest": self.args_digest,
            "status": self.status,
            "result_ref": self.result_ref,
            "result_summary": self.result_summary,
            "next_step_hint": self.next_step_hint,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class TurnSteerRecord:
    steer_id: str
    turn_id: str
    thread_id: str
    content: str
    status: SteerStatus = "received"
    applied_at_step: Optional[int] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "steer_id": self.steer_id,
            "turn_id": self.turn_id,
            "thread_id": self.thread_id,
            "content": self.content,
            "status": self.status,
            "applied_at_step": self.applied_at_step,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _row_to_hub_turn(row: Any) -> HubTurnRecord:
    facts_raw = _safe_json_loads(row["execution_facts_json"], {})
    wait_raw = _safe_json_loads(row["wait_condition_json"], None)
    return HubTurnRecord(
        turn_id=str(row["turn_id"]),
        thread_id=str(row["thread_id"]),
        trace_id=str(row["trace_id"] or ""),
        status=str(row["status"]),  # type: ignore[arg-type]
        state_version=int(row["state_version"] or 1),
        run_epoch=int(row["run_epoch"] or 1),
        active_executor=str(row["active_executor"] or "foreground"),  # type: ignore[arg-type]
        step_index=int(row["step_index"] or 0),
        checkpoint_json=row["checkpoint_json"],
        execution_facts=ExecutionFacts.from_dict(facts_raw),
        wait_condition=TurnWaitCondition.from_dict(wait_raw),
        handoff_id=row["handoff_id"],
        handoff_task_id=str(row["handoff_task_id"] or ""),
        last_committed_seq=int(row["last_committed_seq"] or 0),
        final_answer_preview=str(row["final_answer_preview"] or ""),
        error_message=str(row["error_message"] or ""),
        created_at=float(row["created_at"] or 0.0),
        updated_at=float(row["updated_at"] or 0.0),
        expires_at=float(row["expires_at"]) if row["expires_at"] is not None else None,
    )


def _row_to_side_effect(row: Any) -> TurnSideEffectRecord:
    return TurnSideEffectRecord(
        op_id=str(row["op_id"]),
        turn_id=str(row["turn_id"]),
        thread_id=str(row["thread_id"]),
        step_index=int(row["step_index"] or 0),
        tool_name=str(row["tool_name"]),
        args_digest=str(row["args_digest"]),
        status=str(row["status"]),  # type: ignore[arg-type]
        result_ref=str(row["result_ref"] or ""),
        result_summary=str(row["result_summary"] or ""),
        next_step_hint=str(row["next_step_hint"] or ""),
        created_at=float(row["created_at"] or 0.0),
        updated_at=float(row["updated_at"] or 0.0),
    )


def _row_to_steer(row: Any) -> TurnSteerRecord:
    return TurnSteerRecord(
        steer_id=str(row["steer_id"]),
        turn_id=str(row["turn_id"]),
        thread_id=str(row["thread_id"]),
        content=str(row["content"]),
        status=str(row["status"]),  # type: ignore[arg-type]
        applied_at_step=int(row["applied_at_step"]) if row["applied_at_step"] is not None else None,
        created_at=float(row["created_at"] or 0.0),
        updated_at=float(row["updated_at"] or 0.0),
    )


class HubTurnsStoreMixin:
    """Async SQLite WAL CRUD mixin for Durable Hub Turns, side-effects, and steers."""

    # -- Hub Turns ----------------------------------------------------------

    async def create_hub_turn(self, record: HubTurnRecord) -> HubTurnRecord:
        now = time.time()
        record.created_at = record.created_at or now
        record.updated_at = now
        facts_json = json.dumps(record.execution_facts.to_dict(), ensure_ascii=False)
        wait_json = (
            json.dumps(record.wait_condition.to_dict(), ensure_ascii=False)
            if record.wait_condition is not None
            else None
        )
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO hub_turns (
                        turn_id, thread_id, trace_id, status, state_version,
                        run_epoch, active_executor, step_index, checkpoint_json,
                        execution_facts_json, wait_condition_json, handoff_id,
                        handoff_task_id, last_committed_seq, final_answer_preview,
                        error_message, created_at, updated_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.turn_id,
                        record.thread_id,
                        record.trace_id,
                        record.status,
                        int(record.state_version),
                        int(record.run_epoch),
                        record.active_executor,
                        int(record.step_index),
                        record.checkpoint_json,
                        facts_json,
                        wait_json,
                        record.handoff_id,
                        record.handoff_task_id,
                        int(record.last_committed_seq),
                        record.final_answer_preview[:240],
                        record.error_message[:400],
                        record.created_at,
                        record.updated_at,
                        record.expires_at,
                    ),
                )
        return record

    async def get_hub_turn(self, turn_id: str) -> Optional[HubTurnRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM hub_turns WHERE turn_id = ?",
                (str(turn_id),),
            ).fetchone()
        return _row_to_hub_turn(row) if row is not None else None

    async def get_hub_turn_by_handoff(self, handoff_id: str) -> Optional[HubTurnRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM hub_turns WHERE handoff_id = ?",
                (str(handoff_id),),
            ).fetchone()
        return _row_to_hub_turn(row) if row is not None else None

    async def transition_hub_turn(
        self,
        turn_id: str,
        *,
        expected_version: Optional[int] = None,
        status: Optional[HubTurnStatus] = None,
        active_executor: Optional[ActiveExecutor] = None,
        step_index: Optional[int] = None,
        checkpoint_json: Any = ...,
        execution_facts: Optional[ExecutionFacts] = None,
        wait_condition: Any = ...,
        last_committed_seq: Optional[int] = None,
        final_answer_preview: Optional[str] = None,
        error_message: Optional[str] = None,
        increment_epoch: bool = False,
        require_foreground: bool = False,
    ) -> Tuple[bool, Optional[HubTurnRecord]]:
        """Atomically transition a hub_turn with optimistic version check."""
        now = time.time()
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM hub_turns WHERE turn_id = ?",
                (str(turn_id),),
            ).fetchone()
            if row is None:
                return False, None
            current = _row_to_hub_turn(row)
            if expected_version is not None and current.state_version != int(expected_version):
                return False, current
            if require_foreground and current.active_executor != "foreground":
                return False, current
            new_version = current.state_version + 1
            new_epoch = current.run_epoch + (1 if increment_epoch else 0)
            new_status = status if status is not None else current.status
            new_exec = active_executor if active_executor is not None else current.active_executor
            new_step = int(step_index) if step_index is not None else current.step_index
            new_ckpt = current.checkpoint_json if checkpoint_json is ... else checkpoint_json
            new_facts = execution_facts if execution_facts is not None else current.execution_facts
            new_wait = current.wait_condition if wait_condition is ... else wait_condition
            new_seq = (
                int(last_committed_seq)
                if last_committed_seq is not None
                else current.last_committed_seq
            )
            new_preview = (
                str(final_answer_preview)[:240]
                if final_answer_preview is not None
                else current.final_answer_preview
            )
            new_error = (
                str(error_message)[:400]
                if error_message is not None
                else current.error_message
            )
            # Clear checkpoint_json automatically upon normal terminal completion/cancel
            if new_status in ("completed", "cancelled") and checkpoint_json is ...:
                new_ckpt = None
            if new_status in TERMINAL_HUB_TURN_STATUSES and wait_condition is ...:
                new_wait = None
            with conn:
                cur = conn.execute(
                    """
                    UPDATE hub_turns
                    SET status = ?,
                        state_version = ?,
                        run_epoch = ?,
                        active_executor = ?,
                        step_index = ?,
                        checkpoint_json = ?,
                        execution_facts_json = ?,
                        wait_condition_json = ?,
                        last_committed_seq = ?,
                        final_answer_preview = ?,
                        error_message = ?,
                        updated_at = ?
                    WHERE turn_id = ? AND state_version = ?
                    """,
                    (
                        new_status,
                        new_version,
                        new_epoch,
                        new_exec,
                        new_step,
                        new_ckpt,
                        json.dumps(new_facts.to_dict(), ensure_ascii=False),
                        json.dumps(new_wait.to_dict(), ensure_ascii=False) if new_wait else None,
                        new_seq,
                        new_preview,
                        new_error,
                        now,
                        str(turn_id),
                        current.state_version,
                    ),
                )
            if cur.rowcount != 1:
                latest = conn.execute(
                    "SELECT * FROM hub_turns WHERE turn_id = ?",
                    (str(turn_id),),
                ).fetchone()
                return False, (_row_to_hub_turn(latest) if latest else None)
            updated = conn.execute(
                "SELECT * FROM hub_turns WHERE turn_id = ?",
                (str(turn_id),),
            ).fetchone()
            return True, (_row_to_hub_turn(updated) if updated else None)

    async def resolve_hub_turn_wait_condition(
        self,
        turn_id: str,
        *,
        request_id: str,
        expected_version: Optional[int] = None,
        expected_args_digest: Optional[str] = None,
        next_status: HubTurnStatus = "running",
    ) -> Tuple[bool, str, Optional[HubTurnRecord]]:
        """Atomically consume a wait_condition; first valid responder wins.

        Rejects stale versions, expired waits, cancelled turns, and arg drift.
        """
        now = time.time()
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM hub_turns WHERE turn_id = ?",
                (str(turn_id),),
            ).fetchone()
            if row is None:
                return False, "turn_not_found", None
            current = _row_to_hub_turn(row)
            if current.status not in ("waiting_approval", "waiting_user"):
                return False, f"invalid_status:{current.status}", current
            wc = current.wait_condition
            if wc is None or wc.request_id != str(request_id):
                return False, "request_mismatch", current
            if expected_version is not None and current.state_version != int(expected_version):
                return False, "version_conflict", current
            if expected_args_digest and wc.args_digest and wc.args_digest != str(expected_args_digest):
                return False, "args_digest_mismatch", current
            if wc.expires_at > 0 and now > wc.expires_at:
                return False, "wait_expired", current
            new_version = current.state_version + 1
            with conn:
                cur = conn.execute(
                    """
                    UPDATE hub_turns
                    SET status = ?,
                        state_version = ?,
                        wait_condition_json = NULL,
                        updated_at = ?
                    WHERE turn_id = ? AND state_version = ?
                    """,
                    (next_status, new_version, now, str(turn_id), current.state_version),
                )
            if cur.rowcount != 1:
                latest = conn.execute(
                    "SELECT * FROM hub_turns WHERE turn_id = ?",
                    (str(turn_id),),
                ).fetchone()
                return False, "concurrent_resolution", (_row_to_hub_turn(latest) if latest else None)
            updated = conn.execute(
                "SELECT * FROM hub_turns WHERE turn_id = ?",
                (str(turn_id),),
            ).fetchone()
            return True, "ok", (_row_to_hub_turn(updated) if updated else None)

    async def claim_handoff_intent(
        self,
        *,
        turn_id: str,
        handoff_id: str,
        execution_facts: ExecutionFacts,
        checkpoint_json: Optional[str] = None,
        thread_id: str = "",
    ) -> Tuple[bool, str, Optional[HubTurnRecord]]:
        """Atomically transfer execution ownership from foreground to background.

        Idempotent on ``handoff_id`` ONLY when the caller's ``turn_id`` (and
        ``thread_id`` when provided) matches the original owner turn. Reusing an
        existing ``handoff_id`` from a different turn or thread is rejected
        without leaking the existing record or mutating state (P0-4).
        """
        now = time.time()
        clean_turn = str(turn_id or "").strip()
        clean_thread = str(thread_id or "").strip()
        async with self._lock:
            conn = self._ensure_conn()
            existing_by_ho = conn.execute(
                "SELECT * FROM hub_turns WHERE handoff_id = ?",
                (str(handoff_id),),
            ).fetchone()
            if existing_by_ho is not None:
                existing = _row_to_hub_turn(existing_by_ho)
                if existing.turn_id != clean_turn:
                    return False, "handoff_turn_mismatch", None
                if clean_thread and existing.thread_id and existing.thread_id != clean_thread:
                    return False, "handoff_thread_mismatch", None
                return True, "already_claimed", existing

            row = conn.execute(
                "SELECT * FROM hub_turns WHERE turn_id = ?",
                (clean_turn,),
            ).fetchone()
            if row is None:
                return False, "turn_not_found", None
            current = _row_to_hub_turn(row)
            if clean_thread and current.thread_id and current.thread_id != clean_thread:
                return False, "handoff_thread_mismatch", None
            if current.handoff_id == handoff_id:
                return True, "already_claimed", current
            if current.active_executor != "foreground" or current.status in TERMINAL_HUB_TURN_STATUSES:
                return False, f"ownership_unavailable:{current.active_executor}:{current.status}", current

            new_version = current.state_version + 1
            with conn:
                cur = conn.execute(
                    """
                    UPDATE hub_turns
                    SET status = 'handed_off',
                        active_executor = 'background',
                        state_version = ?,
                        handoff_id = ?,
                        checkpoint_json = COALESCE(?, checkpoint_json),
                        execution_facts_json = ?,
                        wait_condition_json = NULL,
                        updated_at = ?
                    WHERE turn_id = ?
                      AND state_version = ?
                      AND active_executor = 'foreground'
                    """,
                    (
                        new_version,
                        str(handoff_id),
                        checkpoint_json,
                        json.dumps(execution_facts.to_dict(), ensure_ascii=False),
                        now,
                        str(turn_id),
                        current.state_version,
                    ),
                )
            if cur.rowcount != 1:
                latest = conn.execute(
                    "SELECT * FROM hub_turns WHERE turn_id = ?",
                    (str(turn_id),),
                ).fetchone()
                return False, "concurrent_handoff", (_row_to_hub_turn(latest) if latest else None)
            updated = conn.execute(
                "SELECT * FROM hub_turns WHERE turn_id = ?",
                (str(turn_id),),
            ).fetchone()
            return True, "claimed", (_row_to_hub_turn(updated) if updated else None)

    async def bind_handoff_task(
        self,
        *,
        handoff_id: str,
        task_id: str,
    ) -> Optional[HubTurnRecord]:
        now = time.time()
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute(
                    """
                    UPDATE hub_turns
                    SET handoff_task_id = CASE
                            WHEN handoff_task_id = '' THEN ?
                            ELSE handoff_task_id
                        END,
                        updated_at = ?
                    WHERE handoff_id = ?
                    """,
                    (str(task_id), now, str(handoff_id)),
                )
            row = conn.execute(
                "SELECT * FROM hub_turns WHERE handoff_id = ?",
                (str(handoff_id),),
            ).fetchone()
        return _row_to_hub_turn(row) if row is not None else None

    async def list_active_hub_turns(
        self,
        *,
        thread_id: Optional[str] = None,
        include_handed_off: bool = False,
        limit: int = 50,
    ) -> List[HubTurnRecord]:
        limit = max(1, min(200, int(limit)))
        statuses = list(ACTIVE_HUB_TURN_STATUSES)
        if include_handed_off:
            statuses.append("handed_off")
        placeholders = ",".join("?" for _ in statuses)
        params: List[Any] = list(statuses)
        where = f"status IN ({placeholders})"
        if thread_id:
            where += " AND thread_id = ?"
            params.append(str(thread_id))
        params.append(limit)
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                f"""
                SELECT * FROM hub_turns
                WHERE {where}
                ORDER BY updated_at DESC, turn_id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [_row_to_hub_turn(r) for r in rows]

    async def prune_terminal_hub_turn_checkpoints(self, older_than_days: int = 7) -> int:
        cutoff = time.time() - max(1, int(older_than_days)) * 86400.0
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                cur = conn.execute(
                    """
                    UPDATE hub_turns
                    SET checkpoint_json = NULL
                    WHERE status IN ('completed', 'cancelled', 'failed', 'handed_off')
                      AND checkpoint_json IS NOT NULL
                      AND updated_at < ?
                    """,
                    (cutoff,),
                )
            return int(cur.rowcount or 0)

    # -- Side Effects (Pre-Execution Durable Ledger) ------------------------

    async def prepare_side_effect(
        self,
        *,
        op_id: str,
        turn_id: str,
        thread_id: str,
        step_index: int,
        tool_name: str,
        args_digest: str,
        origin_turn_id: str = "",
        active_executor: str = "",
        expected_state_version: Optional[int] = None,
        expected_exec_owner_id: Optional[str] = None,
        expected_exec_epoch: Optional[int] = None,
    ) -> Tuple[bool, TurnSideEffectRecord]:
        """Atomically verify execution ownership and persist a ``prepared`` write intent.

        Uses ``BEGIN IMMEDIATE`` for cross-connection / cross-process fencing:
        - When ``active_executor`` is provided and an authoritative ``hub_turns`` row
          exists for ``origin_turn_id or turn_id``, verifies current owner, status,
          task binding, and optional ``expected_state_version`` BEFORE writing.
        - Returns ``(True, record)`` if newly inserted and safe to execute, or
          ``(False, existing_record)`` if ``op_id`` was already recorded.
        - Raises ``ExecutionOwnershipError`` if a stale/revoked executor attempts a write.
        """
        owner_turn_id = str(origin_turn_id or turn_id or "").strip()
        eff_exec = str(active_executor or "").strip().lower()
        for attempt in range(5):
            now = time.time()
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 4:
                        await asyncio.sleep(0.02 * (attempt + 1))
                        continue
                    raise
                try:
                    # 1) Authoritative transactional ownership fencing (D2 / B02 / B04 / B05)
                    if eff_exec and owner_turn_id:
                        ht_row = conn.execute(
                            "SELECT status, state_version, active_executor, handoff_task_id "
                            "FROM hub_turns WHERE turn_id = ?",
                            (owner_turn_id,),
                        ).fetchone()
                        if ht_row is not None:
                            ht_status = str(ht_row["status"] or "")
                            ht_ver = int(ht_row["state_version"] or 0)
                            ht_exec = str(ht_row["active_executor"] or "")
                            ht_tid = str(ht_row["handoff_task_id"] or "")
                            if eff_exec == "foreground":
                                if ht_exec != "foreground" or ht_status in TERMINAL_HUB_TURN_STATUSES:
                                    conn.rollback()
                                    raise ExecutionOwnershipError(
                                        f"foreground_ownership_revoked:status={ht_status},owner={ht_exec}"
                                    )
                                if expected_state_version is not None and ht_ver != int(expected_state_version):
                                    conn.rollback()
                                    raise ExecutionOwnershipError(
                                        f"state_version_stale:expected={expected_state_version},actual={ht_ver}"
                                    )
                            elif eff_exec == "background":
                                if ht_exec != "background" or ht_status != "handed_off":
                                    conn.rollback()
                                    raise ExecutionOwnershipError(
                                        f"background_ownership_invalid:status={ht_status},owner={ht_exec}"
                                    )
                                if not ht_tid or (turn_id and ht_tid != str(turn_id)):
                                    conn.rollback()
                                    raise ExecutionOwnershipError(
                                        f"background_task_mismatch:bound={ht_tid},caller={turn_id}"
                                    )
                            else:
                                conn.rollback()
                                raise ExecutionOwnershipError(f"invalid_executor:{eff_exec}")
                    if eff_exec == "background" and turn_id:
                        bg_row = conn.execute(
                            "SELECT status, exec_owner_id, exec_lease_until, exec_epoch "
                            "FROM background_tasks WHERE task_id = ?",
                            (str(turn_id),),
                        ).fetchone()
                        if bg_row is not None:
                            bg_status = str(bg_row["status"] or "")
                            if bg_status in ("cancelled", "completed", "failed"):
                                conn.rollback()
                                raise ExecutionOwnershipError(
                                    f"background_task_terminal:{bg_status}"
                                )
                            if expected_exec_owner_id is not None or expected_exec_epoch is not None:
                                cur_owner = str(bg_row["exec_owner_id"] or "").strip()
                                cur_until = float(bg_row["exec_lease_until"] or 0.0)
                                cur_epoch = int(bg_row["exec_epoch"] or 0)
                                if (
                                    expected_exec_owner_id is not None
                                    and cur_owner != str(expected_exec_owner_id)
                                ):
                                    conn.rollback()
                                    raise ExecutionOwnershipError(
                                        f"background_exec_owner_mismatch:expected={expected_exec_owner_id},actual={cur_owner}"
                                    )
                                if (
                                    expected_exec_epoch is not None
                                    and cur_epoch != int(expected_exec_epoch)
                                ):
                                    conn.rollback()
                                    raise ExecutionOwnershipError(
                                        f"background_exec_epoch_stale:expected={expected_exec_epoch},actual={cur_epoch}"
                                    )
                                if cur_until <= now:
                                    conn.rollback()
                                    raise ExecutionOwnershipError(
                                        f"background_exec_lease_expired:until={cur_until},now={now}"
                                    )

                    # 2) Idempotent side-effect intent lookup / insert
                    existing = conn.execute(
                        "SELECT * FROM turn_side_effects WHERE op_id = ?",
                        (str(op_id),),
                    ).fetchone()
                    if existing is not None:
                        conn.commit()
                        return False, _row_to_side_effect(existing)
                    conn.execute(
                        """
                        INSERT INTO turn_side_effects (
                            op_id, turn_id, thread_id, step_index, tool_name,
                            args_digest, status, result_ref, result_summary,
                            next_step_hint, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'prepared', '', '', '', ?, ?)
                        """,
                        (
                            str(op_id),
                            str(turn_id),
                            str(thread_id),
                            int(step_index),
                            str(tool_name),
                            str(args_digest),
                            now,
                            now,
                        ),
                    )
                    row = conn.execute(
                        "SELECT * FROM turn_side_effects WHERE op_id = ?",
                        (str(op_id),),
                    ).fetchone()
                    conn.commit()
                    return True, _row_to_side_effect(row)
                except ExecutionOwnershipError:
                    raise
                except sqlite3.IntegrityError:
                    conn.rollback()
                    winner = conn.execute(
                        "SELECT * FROM turn_side_effects WHERE op_id = ?",
                        (str(op_id),),
                    ).fetchone()
                    if winner is not None:
                        return False, _row_to_side_effect(winner)
                    raise
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 4:
                        await asyncio.sleep(0.02 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        raise RuntimeError(f"Failed preparing side effect {op_id}")

    async def complete_side_effect(
        self,
        op_id: str,
        *,
        status: SideEffectStatus,
        result_ref: str = "",
        result_summary: str = "",
        next_step_hint: str = "",
    ) -> Optional[TurnSideEffectRecord]:
        now = time.time()
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute(
                    """
                    UPDATE turn_side_effects
                    SET status = ?,
                        result_ref = ?,
                        result_summary = ?,
                        next_step_hint = ?,
                        updated_at = ?
                    WHERE op_id = ?
                    """,
                    (
                        str(status),
                        str(result_ref or "")[:500],
                        str(result_summary or "")[:400],
                        str(next_step_hint or "")[:200],
                        now,
                        str(op_id),
                    ),
                )
            row = conn.execute(
                "SELECT * FROM turn_side_effects WHERE op_id = ?",
                (str(op_id),),
            ).fetchone()
        return _row_to_side_effect(row) if row is not None else None

    async def get_side_effect(self, op_id: str) -> Optional[TurnSideEffectRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM turn_side_effects WHERE op_id = ?",
                (str(op_id),),
            ).fetchone()
        return _row_to_side_effect(row) if row is not None else None

    async def list_turn_side_effects(self, turn_id: str) -> List[TurnSideEffectRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT * FROM turn_side_effects
                WHERE turn_id = ?
                ORDER BY created_at ASC, op_id ASC
                """,
                (str(turn_id),),
            ).fetchall()
        return [_row_to_side_effect(r) for r in rows]

    # -- Mid-Turn Steering --------------------------------------------------

    async def record_turn_steer(
        self,
        *,
        turn_id: str,
        thread_id: str,
        content: str,
        steer_id: Optional[str] = None,
    ) -> TurnSteerRecord:
        now = time.time()
        sid = str(steer_id or f"str_{uuid.uuid4().hex[:12]}")
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO turn_steers (
                        steer_id, turn_id, thread_id, content, status,
                        applied_at_step, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'received', NULL, ?, ?)
                    """,
                    (sid, str(turn_id), str(thread_id), str(content), now, now),
                )
            row = conn.execute(
                "SELECT * FROM turn_steers WHERE steer_id = ?",
                (sid,),
            ).fetchone()
        return _row_to_steer(row)

    async def claim_pending_steers(
        self,
        turn_id: str,
        *,
        step_index: int,
    ) -> List[TurnSteerRecord]:
        """Atomically claim all ``received`` steers at a safe reasoning boundary."""
        now = time.time()
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT * FROM turn_steers
                WHERE turn_id = ? AND status = 'received'
                ORDER BY created_at ASC, steer_id ASC
                """,
                (str(turn_id),),
            ).fetchall()
            if not rows:
                return []
            ids = [str(r["steer_id"]) for r in rows]
            placeholders = ",".join("?" for _ in ids)
            with conn:
                conn.execute(
                    f"""
                    UPDATE turn_steers
                    SET status = 'applied', applied_at_step = ?, updated_at = ?
                    WHERE steer_id IN ({placeholders}) AND status = 'received'
                    """,
                    [int(step_index), now, *ids],
                )
            updated = conn.execute(
                f"""
                SELECT * FROM turn_steers
                WHERE steer_id IN ({placeholders})
                ORDER BY created_at ASC, steer_id ASC
                """,
                ids,
            ).fetchall()
        return [_row_to_steer(r) for r in updated]

    async def mark_pending_steers_missed(self, turn_id: str) -> int:
        """Mark remaining unapplied steers as ``missed_boundary`` when turn ends."""
        now = time.time()
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                cur = conn.execute(
                    """
                    UPDATE turn_steers
                    SET status = 'missed_boundary', updated_at = ?
                    WHERE turn_id = ? AND status = 'received'
                    """,
                    (now, str(turn_id)),
                )
            return int(cur.rowcount or 0)

    async def list_turn_steers(self, turn_id: str) -> List[TurnSteerRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT * FROM turn_steers
                WHERE turn_id = ?
                ORDER BY created_at ASC, steer_id ASC
                """,
                (str(turn_id),),
            ).fetchall()
        return [_row_to_steer(r) for r in rows]
