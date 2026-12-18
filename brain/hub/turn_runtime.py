"""Cross-platform Durable Hub Turn runtime (Phase 1-3).

Zero platform/UI coupling: operates strictly on Protocol v1.0 envelopes,
SQLite WAL persistence (via ``HubTurnsStoreMixin``), and declarative JSON
projections consumable by macOS, Windows, Web, or CLI clients.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from brain.autonomy_flags import durable_hub_turn_mode, hub_turn_steering_enabled
from brain.memory.hub_turns_store import (
    ACTIVE_HUB_TURN_STATUSES,
    TERMINAL_HUB_TURN_STATUSES,
    ExecutionFacts,
    HubTurnRecord,
    HubTurnStatus,
    TurnExtensionState,
    TurnSteerRecord,
    TurnWaitCondition,
)

DEFAULT_RING_MAX_ITEMS = 256
DEFAULT_RING_MAX_BYTES = 256 * 1024  # 256 KiB


class PermissionRevalidator(Protocol):
    """Optional upper-layer hook invoked on recovery or handoff to revalidate authority.

    Upper layers (such as F3 skill autonomy or plugin scopes) may register a
    revalidator to filter ``expanded_tools`` and validate opaque ``extensions``
    against the *current* permission set without coupling the runtime to domain logic.
    """

    def revalidate(
        self,
        *,
        thread_id: str,
        requested_tools: Sequence[str],
        authorized_tools: Sequence[str],
        extensions: Mapping[str, Dict[str, Any]],
    ) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
        ...


@dataclass(frozen=True)
class TurnEventCursor:
    """Unified cursor across reconnects and restarts."""

    turn_id: str
    run_epoch: int
    seq: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "run_epoch": self.run_epoch,
            "seq": self.seq,
        }


@dataclass(frozen=True)
class _RingEvent:
    seq: int
    size_bytes: int
    envelope: Dict[str, Any]


class BoundedTurnEventRing:
    """Dual-bounded (item count + byte size) per-turn event ring."""

    def __init__(
        self,
        *,
        max_items: int = DEFAULT_RING_MAX_ITEMS,
        max_bytes: int = DEFAULT_RING_MAX_BYTES,
    ) -> None:
        self.max_items = max(1, int(max_items))
        self.max_bytes = max(1024, int(max_bytes))
        self._items: Deque[_RingEvent] = deque()
        self._total_bytes = 0
        self._last_seq = 0
        self._evicted_count = 0

    @property
    def last_seq(self) -> int:
        return self._last_seq

    @property
    def oldest_seq(self) -> Optional[int]:
        return self._items[0].seq if self._items else None

    @property
    def total_bytes(self) -> int:
        return self._total_bytes

    @property
    def evicted_count(self) -> int:
        return self._evicted_count

    def append(self, envelope: Mapping[str, Any]) -> int:
        self._last_seq += 1
        seq = self._last_seq
        payload = dict(envelope)
        payload["turn_seq"] = seq
        size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        # If a single event exceeds max_bytes, keep a minimal tombstone so seq stays monotonic.
        if size > self.max_bytes:
            payload = {
                "type": str(payload.get("type") or "output.truncated"),
                "turn_id": str(payload.get("turn_id") or ""),
                "turn_seq": seq,
                "truncated": True,
            }
            size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        while self._items and (
            len(self._items) >= self.max_items or self._total_bytes + size > self.max_bytes
        ):
            old = self._items.popleft()
            self._total_bytes -= old.size_bytes
            self._evicted_count += 1

        self._items.append(_RingEvent(seq=seq, size_bytes=size, envelope=payload))
        self._total_bytes += size
        return seq

    def replay_after(self, last_seq: int) -> Tuple[bool, List[Dict[str, Any]]]:
        """Return ``(ok, events)``. ``ok=False`` means the cursor fell behind eviction."""
        target = max(0, int(last_seq))
        if target >= self._last_seq:
            return True, []
        if not self._items:
            return False, []
        oldest = self._items[0].seq
        if target < oldest - 1:
            return False, []
        return True, [item.envelope for item in self._items if item.seq > target]


@dataclass
class TurnRun:
    """In-memory handle for an active or recently finished foreground Hub Turn."""

    turn_id: str
    thread_id: str
    trace_id: str
    status: HubTurnStatus = "queued"
    state_version: int = 1
    run_epoch: int = 1
    active_executor: str = "foreground"
    step_index: int = 0
    persisted: bool = False
    durable_enabled: bool = False
    execution_facts: ExecutionFacts = field(default_factory=ExecutionFacts)
    wait_condition: Optional[TurnWaitCondition] = None
    handoff_id: str = ""
    handoff_task_id: str = ""
    final_answer_preview: str = ""
    error_message: str = ""
    ring: BoundedTurnEventRing = field(default_factory=BoundedTurnEventRing)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)

    def cursor(self) -> TurnEventCursor:
        return TurnEventCursor(
            turn_id=self.turn_id,
            run_epoch=self.run_epoch,
            seq=self.ring.last_seq,
        )

    def to_projection(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "thread_id": self.thread_id,
            "trace_id": self.trace_id,
            "status": self.status,
            "state_version": self.state_version,
            "run_epoch": self.run_epoch,
            "active_executor": self.active_executor,
            "step_index": self.step_index,
            "has_checkpoint": self.persisted and self.status not in ("completed", "cancelled"),
            "wait_condition": self.wait_condition.to_dict() if self.wait_condition else None,
            "handoff_id": self.handoff_id,
            "handoff_task_id": self.handoff_task_id,
            "last_committed_seq": self.ring.last_seq,
            "final_answer_preview": self.final_answer_preview,
            "error_message": self.error_message,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class HubTurnRuntime:
    """Platform-agnostic runtime managing Durable Hub Turns across reconnects/restarts."""

    def __init__(
        self,
        memory: Any = None,
        *,
        ring_max_items: int = DEFAULT_RING_MAX_ITEMS,
        ring_max_bytes: int = DEFAULT_RING_MAX_BYTES,
        max_recent_turns: int = 128,
    ) -> None:
        self._memory = memory
        self._ring_max_items = ring_max_items
        self._ring_max_bytes = ring_max_bytes
        self._max_recent_turns = max(16, int(max_recent_turns))
        self._runs: Dict[str, TurnRun] = {}
        self._revalidators: List[PermissionRevalidator] = []
        self._lock = asyncio.Lock()

    def register_permission_revalidator(self, revalidator: PermissionRevalidator) -> None:
        """Register an upper-layer permission revalidator (e.g. for F3 skills/plugins)."""
        if revalidator not in self._revalidators:
            self._revalidators.append(revalidator)

    def revalidate_for_recovery(
        self,
        *,
        thread_id: str,
        requested_tools: Sequence[str],
        authorized_tools: Sequence[str],
        extensions: Optional[Mapping[str, Dict[str, Any]]] = None,
    ) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
        """Fail-closed intersection against current authorization + registered revalidators."""
        auth_set = {str(t) for t in authorized_tools if str(t)}
        tools = [str(t) for t in requested_tools if str(t) in auth_set]
        ext_map: Dict[str, Dict[str, Any]] = {
            str(k): dict(v) for k, v in (extensions or {}).items() if isinstance(v, Mapping)
        }
        for rv in self._revalidators:
            tools, ext_map = rv.revalidate(
                thread_id=thread_id,
                requested_tools=tools,
                authorized_tools=sorted(auth_set),
                extensions=ext_map,
            )
            # Enforce fail-closed monotonicity even if a revalidator tries to expand.
            tools = [str(t) for t in tools if str(t) in auth_set]
        return sorted(set(tools)), ext_map

    def get_run(self, turn_id: str) -> Optional[TurnRun]:
        return self._runs.get(str(turn_id))

    def _evict_old_runs_locked(self) -> None:
        if len(self._runs) <= self._max_recent_turns:
            return
        terminal = [
            (r.updated_at, tid)
            for tid, r in self._runs.items()
            if r.status in TERMINAL_HUB_TURN_STATUSES
        ]
        terminal.sort()
        while len(self._runs) > self._max_recent_turns and terminal:
            _, tid = terminal.pop(0)
            self._runs.pop(tid, None)

    async def start_turn(
        self,
        *,
        turn_id: str,
        thread_id: str,
        trace_id: str = "",
        forbid_background_handoff: bool = False,
        user_constraints: Optional[Sequence[str]] = None,
        scope_ref: str = "",
        scope_version: str = "",
    ) -> TurnRun:
        """Create an in-memory TurnRun (zero SQLite I/O on the plain-chat hot path)."""
        mode = durable_hub_turn_mode()
        facts = ExecutionFacts(
            user_constraints=[str(x) for x in (user_constraints or []) if str(x)],
            forbid_background_handoff=bool(forbid_background_handoff),
            scope_ref=str(scope_ref or ""),
            scope_version=str(scope_version or ""),
        )
        run = TurnRun(
            turn_id=str(turn_id),
            thread_id=str(thread_id),
            trace_id=str(trace_id or f"trc_{turn_id}"),
            status="running",
            state_version=1,
            run_epoch=1,
            active_executor="foreground",
            durable_enabled=(mode != "off"),
            execution_facts=facts,
            ring=BoundedTurnEventRing(
                max_items=self._ring_max_items,
                max_bytes=self._ring_max_bytes,
            ),
        )
        async with self._lock:
            self._runs[run.turn_id] = run
            self._evict_old_runs_locked()
        return run

    def record_event(self, turn_id: str, envelope: Mapping[str, Any]) -> Optional[int]:
        """Append an emitted envelope to the turn's dual-bounded event ring."""
        run = self._runs.get(str(turn_id))
        if run is None:
            return None
        run.updated_at = time.time()
        return run.ring.append(envelope)

    async def _ensure_persisted(self, run: TurnRun) -> bool:
        if run.persisted:
            return True
        create_fn = getattr(self._memory, "create_hub_turn", None)
        if not callable(create_fn):
            return False
        record = HubTurnRecord(
            turn_id=run.turn_id,
            thread_id=run.thread_id,
            trace_id=run.trace_id,
            status=run.status,
            state_version=run.state_version,
            run_epoch=run.run_epoch,
            active_executor=run.active_executor,  # type: ignore[arg-type]
            step_index=run.step_index,
            execution_facts=run.execution_facts,
            wait_condition=run.wait_condition,
            handoff_id=run.handoff_id or None,
            handoff_task_id=run.handoff_task_id,
            last_committed_seq=run.ring.last_seq,
            final_answer_preview=run.final_answer_preview,
            error_message=run.error_message,
            created_at=run.created_at,
            updated_at=run.updated_at,
        )
        await create_fn(record)
        run.persisted = True
        return True

    async def save_step_checkpoint(
        self,
        turn_id: str,
        *,
        step_index: int,
        checkpoint_payload: Mapping[str, Any],
        execution_facts: Optional[ExecutionFacts] = None,
        extension_states: Optional[Sequence[TurnExtensionState]] = None,
    ) -> bool:
        """Persist a tool-step checkpoint (skipped when durable mode is off)."""
        run = self._runs.get(str(turn_id))
        if run is None or not run.durable_enabled:
            return False
        if run.active_executor != "foreground" or run.status in TERMINAL_HUB_TURN_STATUSES:
            return False
        if execution_facts is not None:
            run.execution_facts = execution_facts
        if extension_states:
            for ext in extension_states:
                run.execution_facts.set_extension(ext)
        run.step_index = int(step_index)
        run.updated_at = time.time()
        if not await self._ensure_persisted(run):
            return False
        transition_fn = getattr(self._memory, "transition_hub_turn", None)
        if not callable(transition_fn):
            return False
        ok, updated = await transition_fn(
            run.turn_id,
            expected_version=run.state_version,
            step_index=run.step_index,
            checkpoint_json=json.dumps(dict(checkpoint_payload), ensure_ascii=False),
            execution_facts=run.execution_facts,
            last_committed_seq=run.ring.last_seq,
            require_foreground=True,
        )
        if ok and updated is not None:
            run.state_version = updated.state_version
        return bool(ok)

    async def enter_wait(
        self,
        turn_id: str,
        *,
        request_id: str,
        kind: str,
        target: str,
        args_digest: str,
        prompt_summary: str = "",
        timeout_sec: float = 300.0,
        checkpoint_payload: Optional[Mapping[str, Any]] = None,
    ) -> Tuple[bool, Optional[TurnWaitCondition]]:
        """Persistently pause a turn waiting for approval / ask_user / side-effect confirm."""
        run = self._runs.get(str(turn_id))
        if run is None or run.active_executor != "foreground":
            return False, None
        now = time.time()
        status: HubTurnStatus = "waiting_approval" if kind == "approval" else "waiting_user"
        wc = TurnWaitCondition(
            request_id=str(request_id),
            kind=kind,  # type: ignore[arg-type]
            target=str(target),
            args_digest=str(args_digest),
            state_version=run.state_version + 1,
            prompt_summary=str(prompt_summary or "")[:200],
            expires_at=(now + max(1.0, float(timeout_sec))) if timeout_sec > 0 else 0.0,
            created_at=now,
        )
        run.status = status
        run.wait_condition = wc
        run.updated_at = now
        if not run.durable_enabled:
            run.state_version += 1
            return True, wc
        if not await self._ensure_persisted(run):
            run.state_version += 1
            return True, wc
        transition_fn = getattr(self._memory, "transition_hub_turn", None)
        if not callable(transition_fn):
            return False, None
        ckpt_json = (
            json.dumps(dict(checkpoint_payload), ensure_ascii=False)
            if checkpoint_payload is not None
            else ...
        )
        ok, updated = await transition_fn(
            run.turn_id,
            expected_version=run.state_version,
            status=status,
            wait_condition=wc,
            checkpoint_json=ckpt_json,
            execution_facts=run.execution_facts,
            last_committed_seq=run.ring.last_seq,
            require_foreground=True,
        )
        if ok and updated is not None:
            run.state_version = updated.state_version
            if updated.wait_condition is not None:
                run.wait_condition = updated.wait_condition
            return True, run.wait_condition
        return False, None

    async def resolve_wait(
        self,
        turn_id: str,
        *,
        request_id: str,
        expected_version: Optional[int] = None,
        expected_args_digest: Optional[str] = None,
        next_status: HubTurnStatus = "running",
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Atomically resolve a pending wait; first valid client wins."""
        run = self._runs.get(str(turn_id))
        resolve_fn = getattr(self._memory, "resolve_hub_turn_wait_condition", None)
        if callable(resolve_fn) and (run is None or run.persisted):
            ok, reason, updated = await resolve_fn(
                turn_id,
                request_id=request_id,
                expected_version=expected_version,
                expected_args_digest=expected_args_digest,
                next_status=next_status,
            )
            if ok and updated is not None and run is not None:
                run.status = updated.status
                run.state_version = updated.state_version
                run.wait_condition = None
                run.updated_at = updated.updated_at
            return ok, reason, (updated.to_projection() if updated else None)

        if run is None:
            return False, "turn_not_found", None
        if run.status not in ("waiting_approval", "waiting_user"):
            return False, f"invalid_status:{run.status}", run.to_projection()
        wc = run.wait_condition
        if wc is None or wc.request_id != str(request_id):
            return False, "request_mismatch", run.to_projection()
        if expected_version is not None and run.state_version != int(expected_version):
            return False, "version_conflict", run.to_projection()
        if expected_args_digest and wc.args_digest and wc.args_digest != str(expected_args_digest):
            return False, "args_digest_mismatch", run.to_projection()
        if wc.expires_at > 0 and time.time() > wc.expires_at:
            return False, "wait_expired", run.to_projection()
        run.status = next_status
        run.state_version += 1
        run.wait_condition = None
        run.updated_at = time.time()
        return True, "ok", run.to_projection()

    async def complete_turn(
        self,
        turn_id: str,
        *,
        status: HubTurnStatus = "completed",
        final_answer_preview: str = "",
        error_message: str = "",
    ) -> bool:
        """Finalize a foreground turn; rejects late commits if ownership moved to background."""
        run = self._runs.get(str(turn_id))
        if run is None:
            return False
        if run.active_executor != "foreground" and status in ("completed", "failed"):
            return False
        run.status = status
        run.active_executor = "none"
        run.wait_condition = None
        run.final_answer_preview = str(final_answer_preview or "")[:240]
        run.error_message = str(error_message or "")[:400]
        run.updated_at = time.time()
        mark_missed = getattr(self._memory, "mark_pending_steers_missed", None)
        if callable(mark_missed):
            try:
                await mark_missed(run.turn_id)
            except Exception:
                pass
        if not run.persisted:
            run.state_version += 1
            return True
        transition_fn = getattr(self._memory, "transition_hub_turn", None)
        if not callable(transition_fn):
            return True
        ok, updated = await transition_fn(
            run.turn_id,
            expected_version=run.state_version,
            status=status,
            active_executor="none",
            wait_condition=None,
            last_committed_seq=run.ring.last_seq,
            final_answer_preview=run.final_answer_preview,
            error_message=run.error_message,
            require_foreground=(status in ("completed", "failed")),
        )
        if ok and updated is not None:
            run.state_version = updated.state_version
        return bool(ok)

    async def cancel_turn(self, turn_id: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Cancel an active or persisted turn (works even when durable switch is off)."""
        run = self._runs.get(str(turn_id))
        if run is not None:
            if run.status in TERMINAL_HUB_TURN_STATUSES:
                return False, f"already_terminal:{run.status}", run.to_projection()
            run.cancel_event.set()
            ok = await self.complete_turn(turn_id, status="cancelled")
            return ok, ("cancelled" if ok else "conflict"), run.to_projection()

        get_fn = getattr(self._memory, "get_hub_turn", None)
        transition_fn = getattr(self._memory, "transition_hub_turn", None)
        if not callable(get_fn) or not callable(transition_fn):
            return False, "turn_not_found", None
        rec = await get_fn(turn_id)
        if rec is None:
            return False, "turn_not_found", None
        if rec.status in TERMINAL_HUB_TURN_STATUSES:
            return False, f"already_terminal:{rec.status}", rec.to_projection()
        ok, updated = await transition_fn(
            turn_id,
            expected_version=rec.state_version,
            status="cancelled",
            active_executor="none",
            wait_condition=None,
        )
        mark_missed = getattr(self._memory, "mark_pending_steers_missed", None)
        if callable(mark_missed):
            try:
                await mark_missed(turn_id)
            except Exception:
                pass
        return ok, ("cancelled" if ok else "version_conflict"), (
            updated.to_projection() if updated else rec.to_projection()
        )

    async def replay_or_snapshot(
        self,
        *,
        turn_id: str,
        thread_id: str,
        client_epoch: Optional[int] = None,
        last_seq: int = 0,
    ) -> Dict[str, Any]:
        """Reconnect contract: replay ring events or return authoritative snapshot reset."""
        run = self._runs.get(str(turn_id))
        if run is not None:
            if thread_id and run.thread_id != str(thread_id):
                return {"ok": False, "error": "thread_mismatch"}
            epoch_matches = client_epoch is None or int(client_epoch) == run.run_epoch
            if epoch_matches:
                can_replay, events = run.ring.replay_after(last_seq)
                if can_replay:
                    return {
                        "ok": True,
                        "snapshot_reset": False,
                        "cursor": run.cursor().to_dict(),
                        "turn": run.to_projection(),
                        "events": events,
                        "lost_ephemeral_stream": False,
                    }
            # Cursor fell behind eviction or epoch changed -> authoritative snapshot reset.
            return {
                "ok": True,
                "snapshot_reset": True,
                "reset_reason": "epoch_changed" if not epoch_matches else "cursor_evicted",
                "cursor": run.cursor().to_dict(),
                "turn": run.to_projection(),
                "events": [],
                "lost_ephemeral_stream": run.status in ACTIVE_HUB_TURN_STATUSES,
            }

        # Not in memory (e.g. after Brain restart) -> fall back to SQLite snapshot.
        get_fn = getattr(self._memory, "get_hub_turn", None)
        if not callable(get_fn):
            return {"ok": False, "error": "turn_not_found"}
        rec = await get_fn(turn_id)
        if rec is None:
            return {"ok": False, "error": "turn_not_found"}
        if thread_id and rec.thread_id != str(thread_id):
            return {"ok": False, "error": "thread_mismatch"}
        return {
            "ok": True,
            "snapshot_reset": True,
            "reset_reason": "process_restarted",
            "cursor": TurnEventCursor(
                turn_id=rec.turn_id,
                run_epoch=rec.run_epoch,
                seq=rec.last_committed_seq,
            ).to_dict(),
            "turn": rec.to_projection(),
            "events": [],
            "lost_ephemeral_stream": rec.status in ACTIVE_HUB_TURN_STATUSES,
        }

    async def list_active_projections(
        self,
        *,
        thread_id: Optional[str] = None,
        include_handed_off: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Merge persisted active turns with in-memory active turns (restricted projection)."""
        by_id: Dict[str, Dict[str, Any]] = {}
        list_fn = getattr(self._memory, "list_active_hub_turns", None)
        if callable(list_fn):
            records = await list_fn(
                thread_id=thread_id,
                include_handed_off=include_handed_off,
                limit=limit,
            )
            for rec in records:
                by_id[rec.turn_id] = rec.to_projection()

        allowed = set(ACTIVE_HUB_TURN_STATUSES)
        if include_handed_off:
            allowed.add("handed_off")
        for run in self._runs.values():
            if run.status not in allowed:
                continue
            if thread_id and run.thread_id != str(thread_id):
                continue
            by_id[run.turn_id] = run.to_projection()

        items = sorted(
            by_id.values(),
            key=lambda item: (-float(item.get("updated_at") or 0.0), str(item.get("turn_id") or "")),
        )
        return items[: max(1, min(200, int(limit)))]

    # -- Phase 3: Persistent Safe-Boundary Steering -------------------------

    async def submit_steer(
        self,
        *,
        turn_id: str,
        thread_id: str,
        content: str,
        steer_id: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Persist a steering instruction before acknowledging receipt."""
        if not hub_turn_steering_enabled():
            return False, "steering_disabled", None
        text = str(content or "").strip()
        if not text:
            return False, "empty_content", None

        run = self._runs.get(str(turn_id))
        target_thread = str(thread_id or "")
        if run is not None:
            if target_thread and run.thread_id != target_thread:
                return False, "thread_mismatch", None
            target_thread = run.thread_id
            if run.status in TERMINAL_HUB_TURN_STATUSES:
                return False, f"turn_terminal:{run.status}", None
            if run.active_executor != "foreground":
                return False, f"not_foreground:{run.active_executor}", None
            await self._ensure_persisted(run)
        else:
            get_fn = getattr(self._memory, "get_hub_turn", None)
            if not callable(get_fn):
                return False, "turn_not_found", None
            rec = await get_fn(turn_id)
            if rec is None:
                return False, "turn_not_found", None
            if target_thread and rec.thread_id != target_thread:
                return False, "thread_mismatch", None
            target_thread = rec.thread_id
            if rec.status in TERMINAL_HUB_TURN_STATUSES:
                return False, f"turn_terminal:{rec.status}", None
            if rec.active_executor != "foreground":
                return False, f"not_foreground:{rec.active_executor}", None

        record_fn = getattr(self._memory, "record_turn_steer", None)
        if not callable(record_fn):
            return False, "store_unavailable", None
        steer: TurnSteerRecord = await record_fn(
            turn_id=str(turn_id),
            thread_id=target_thread,
            content=text,
            steer_id=steer_id,
        )
        return True, "received", steer.to_dict()

    async def drain_steers_at_boundary(
        self,
        turn_id: str,
        *,
        step_index: int,
    ) -> List[TurnSteerRecord]:
        """Claim persisted steers at a safe reasoning/tool boundary."""
        claim_fn = getattr(self._memory, "claim_pending_steers", None)
        if not callable(claim_fn):
            return []
        return await claim_fn(str(turn_id), step_index=int(step_index))

    async def resolve_wait_by_request_id(
        self,
        request_id: str,
        *,
        turn_id: str = "",
        expected_version: Optional[int] = None,
        expected_args_digest: Optional[str] = None,
        next_status: HubTurnStatus = "running",
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Resolve a persisted wait condition by ``request_id`` (works across restarts)."""
        clean_req = str(request_id or "").strip()
        if not clean_req:
            return False, "missing_request_id", None
        target_tid = str(turn_id or "").strip()
        if not target_tid:
            for run in self._runs.values():
                if run.wait_condition and run.wait_condition.request_id == clean_req:
                    target_tid = run.turn_id
                    break
        if not target_tid:
            list_fn = getattr(self._memory, "list_active_hub_turns", None)
            if callable(list_fn):
                for rec in await list_fn(include_handed_off=False, limit=100):
                    if rec.wait_condition and rec.wait_condition.request_id == clean_req:
                        target_tid = rec.turn_id
                        break
        if not target_tid:
            return False, "request_not_found", None
        return await self.resolve_wait(
            target_tid,
            request_id=clean_req,
            expected_version=expected_version,
            expected_args_digest=expected_args_digest,
            next_status=next_status,
        )

    async def recover_pending_after_restart(
        self,
        *,
        authorized_tools_provider: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Inspect persisted non-terminal turns after Brain restart.

        - Revalidates persisted expanded_tools and opaque extensions (e.g. F3 skills)
          against current authorization, stripping revoked tools/skills and stale bodies.
        - ``waiting_approval`` / ``waiting_user``: remain recoverable until expiry, unless
          the waited tool was revoked during restart (in which case the wait is cancelled).
        - ``running`` / ``queued``: increment ``run_epoch`` and mark as requiring
          explicit recovery or user confirmation (never blindly replay writes).
        """
        list_fn = getattr(self._memory, "list_active_hub_turns", None)
        transition_fn = getattr(self._memory, "transition_hub_turn", None)
        if not callable(list_fn) or not callable(transition_fn):
            return []
        records = await list_fn(include_handed_off=False, limit=100)
        now = time.time()
        recovered: List[Dict[str, Any]] = []
        for rec in records:
            # Revalidate persisted checkpoint tools & extensions fail-closed on restart (D3 / B05).
            reval_facts = rec.execution_facts
            reval_ckpt_json: Any = ...
            authorized_tools: Optional[List[str]] = None
            if callable(authorized_tools_provider):
                try:
                    authorized_tools = [str(t) for t in (authorized_tools_provider(rec.thread_id) or ()) if str(t)]
                except Exception:
                    authorized_tools = None
            raw_ckpt: Optional[Dict[str, Any]] = None
            if rec.checkpoint_json:
                try:
                    parsed_ck = json.loads(rec.checkpoint_json)
                    if isinstance(parsed_ck, dict):
                        raw_ckpt = parsed_ck
                except Exception:
                    raw_ckpt = None
            req_tools = list((raw_ckpt or {}).get("expanded_tools") or ())
            if self._revalidators or authorized_tools is not None:
                eff_auth = authorized_tools if authorized_tools is not None else req_tools
                kept_tools, kept_exts = self.revalidate_for_recovery(
                    thread_id=rec.thread_id,
                    requested_tools=req_tools,
                    authorized_tools=eff_auth,
                    extensions=rec.execution_facts.extensions,
                )
                narrowed = (set(kept_tools) != set(req_tools)) or (kept_exts != rec.execution_facts.extensions)
                if narrowed:
                    reval_facts = ExecutionFacts.from_dict(rec.execution_facts.to_dict())
                    reval_facts.extensions = kept_exts
                    if raw_ckpt is not None:
                        sanitized_ck = dict(raw_ckpt)
                        sanitized_ck["expanded_tools"] = kept_tools
                        # Never carry over stale messages / cached skill bodies or old approvals after narrowing!
                        sanitized_ck.pop("working_messages", None)
                        sanitized_ck.pop("messages", None)
                        sanitized_ck.pop("cached_skill_bodies", None)
                        sanitized_ck.pop("approved_tools", None)
                        sanitized_ck["authority_revalidated_on_restart"] = True
                        reval_ckpt_json = json.dumps(sanitized_ck, ensure_ascii=False)

            if rec.status in ("waiting_approval", "waiting_user"):
                target_revoked = bool(
                    rec.wait_condition
                    and rec.wait_condition.kind == "approval"
                    and authorized_tools is not None
                    and rec.wait_condition.target
                    and rec.wait_condition.target not in set(authorized_tools)
                )
                if rec.wait_condition and rec.wait_condition.expires_at > 0 and now > rec.wait_condition.expires_at:
                    await transition_fn(
                        rec.turn_id,
                        expected_version=rec.state_version,
                        status="cancelled",
                        active_executor="none",
                        wait_condition=None,
                        execution_facts=reval_facts,
                        checkpoint_json=reval_ckpt_json,
                        error_message="wait_expired_during_restart",
                    )
                elif target_revoked:
                    await transition_fn(
                        rec.turn_id,
                        expected_version=rec.state_version,
                        status="cancelled",
                        active_executor="none",
                        wait_condition=None,
                        execution_facts=reval_facts,
                        checkpoint_json=reval_ckpt_json,
                        error_message="approval_tool_revoked_during_restart",
                    )
                else:
                    ok, updated = await transition_fn(
                        rec.turn_id,
                        expected_version=rec.state_version,
                        increment_epoch=True,
                        execution_facts=reval_facts,
                        checkpoint_json=reval_ckpt_json,
                    )
                    recovered.append((updated or rec).to_projection())
            elif rec.status in ("running", "queued"):
                # Check whether any side-effect was left prepared/uncertain.
                list_se = getattr(self._memory, "list_turn_side_effects", None)
                side_effects = await list_se(rec.turn_id) if callable(list_se) else []
                uncertain = [se for se in side_effects if se.status in ("prepared", "uncertain")]
                if uncertain:
                    first = uncertain[0]
                    wc = TurnWaitCondition(
                        request_id=f"rec_{uuid.uuid4().hex[:10]}",
                        kind="side_effect_confirm",
                        target=first.tool_name,
                        args_digest=first.args_digest,
                        state_version=rec.state_version + 1,
                        prompt_summary=f"操作 {first.tool_name} 在中断前已发出但结果未确认，请核实后决定继续或取消。",
                        expires_at=now + 3600.0,
                    )
                    ok, updated = await transition_fn(
                        rec.turn_id,
                        expected_version=rec.state_version,
                        status="waiting_user",
                        wait_condition=wc,
                        execution_facts=reval_facts,
                        checkpoint_json=reval_ckpt_json,
                        increment_epoch=True,
                        error_message="interrupted_during_side_effect",
                    )
                    recovered.append((updated or rec).to_projection())
                else:
                    ok, updated = await transition_fn(
                        rec.turn_id,
                        expected_version=rec.state_version,
                        execution_facts=reval_facts,
                        checkpoint_json=reval_ckpt_json,
                        increment_epoch=True,
                    )
                    recovered.append((updated or rec).to_projection())
        return recovered
