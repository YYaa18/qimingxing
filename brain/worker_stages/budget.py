from __future__ import annotations

import asyncio
from collections import Counter
import hashlib
import json
import math
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Sequence

from brain.llm_router import LLMUsage
from brain.worker import WorkerMandate, usage_cost_cny, worker_budget_rejection
from brain.worker_stages.checkpoint import (
    deserialize_usage_ledger,
    serialize_usage_ledger,
)

PolicyMode = Literal["legacy", "adaptive"]


def resolve_budget_mode(env_value: Optional[str] = None) -> PolicyMode:
    """Resolve QMX_WORKER_BUDGET once per task start; invalid values fall back to legacy."""
    raw = (
        env_value
        if env_value is not None
        else os.environ.get("QMX_WORKER_BUDGET", "legacy")
    )
    cleaned = str(raw or "").strip().lower()
    return "adaptive" if cleaned == "adaptive" else "legacy"


def _is_local_or_mock_profile(profile: Any) -> bool:
    if profile is None:
        return False
    provider = str(getattr(profile, "provider", "") or "").strip().lower()
    if provider == "mock":
        return True
    from brain.config import is_local_provider

    return is_local_provider(
        str(getattr(profile, "provider_id", "") or ""),
        str(getattr(profile, "base_url", "") or ""),
        str(getattr(profile, "protocol", "") or ""),
    )


_TRUSTED_GRANT_SOURCES = frozenset(
    {"user", "human", "hub", "api", "operator", "system", "continuation_api"}
)


def _parse_nonneg_finite_float(val: Any) -> Optional[float]:
    if val is None:
        return 0.0
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    if not math.isfinite(f) or f < 0.0:
        return None
    return f


def _parse_nonneg_int(val: Any) -> Optional[int]:
    if val is None:
        return 0
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    if val < 0:
        return None
    return val


def _grant_fingerprint(
    grant: Dict[str, Any],
    *,
    add_cost: float,
    add_steps: int,
    add_wall: float,
) -> str:
    gid = str(grant.get("grant_id") or "").strip()
    if gid:
        return f"id:{gid}"
    payload = {
        "additional_cost_cny": round(float(add_cost), 6),
        "additional_steps": int(add_steps),
        "additional_wall_seconds": round(float(add_wall), 6),
        "source": str(grant.get("source") or grant.get("granted_by") or "").strip().lower(),
        "granted_at": str(grant.get("granted_at") or "").strip(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "fp:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _usage_reconcile_key(u: LLMUsage) -> tuple[str, str, str, str, int, int, int, float]:
    return (
        str(getattr(u, "slot", "") or "").strip().lower(),
        str(getattr(u, "model", "") or "").strip().lower(),
        str(getattr(u, "provider", "") or "").strip().lower(),
        str(getattr(u, "profile", "") or "").strip().lower(),
        int(getattr(u, "prompt_tokens", 0) or 0),
        int(getattr(u, "completion_tokens", 0) or 0),
        int(getattr(u, "total_tokens", 0) or 0),
        round(float(getattr(u, "estimated_cost_cny", 0.0) or 0.0), 6),
    )


class BudgetExhaustedStop(Exception):
    """Raised at safe step boundaries when TaskBudgetManager blocks further paid calls."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _has_usage_data(u: Any) -> bool:
    if u is None:
        return False
    return (
        int(getattr(u, "prompt_tokens", 0) or 0)
        + int(getattr(u, "completion_tokens", 0) or 0)
        > 0
        or float(getattr(u, "estimated_cost_cny", 0.0) or 0.0) > 0.0
    )


@dataclass
class BudgetReservation:
    reservation_id: str
    amount_cny: float
    label: str = ""
    slot: str = ""
    created_monotonic: float = 0.0


class TaskBudgetManager:
    """Unified per-task budget ledger, monotonic deadline tracker, and concurrency gate.

    - Restores historical usage/steps/elapsed time BEFORE any new billable call.
    - Tracks historical (already persisted) vs newly incurred usages without double-billing.
    - Enforces hard caps on cost, steps, and wall-clock time across plan/exec/self-heal/rework/critic.
    - Supports concurrency-safe reservations for parallel sub-requests within a task.
    """

    def __init__(
        self,
        *,
        mandate: WorkerMandate,
        max_steps: int,
        timeout_sec: int,
        mode: Optional[PolicyMode] = None,
        monotonic_fn: Callable[[], float] = time.monotonic,
        wall_clock_fn: Callable[[], float] = time.time,
    ) -> None:
        self.mandate = mandate
        self.mode: PolicyMode = mode or resolve_budget_mode()
        self._monotonic = monotonic_fn
        self._wall_clock = wall_clock_fn

        self.max_cost_cny: float = max(0.0, float(mandate.max_cost_cny))
        self.max_steps: int = max(1, int(max_steps))
        self.max_wall_seconds: float = max(1.0, float(timeout_sec))
        self._base_max_cost_cny: float = self.max_cost_cny
        self._base_max_steps: int = self.max_steps
        self._base_max_wall_seconds: float = self.max_wall_seconds

        self.prior_elapsed_sec: float = 0.0
        self._grant_monotonic: Optional[float] = None
        self.used_steps: int = 0

        self.historical_usages: List[LLMUsage] = []
        self.new_usages: List[LLMUsage] = []
        self._seen_usage_ids: set[int] = set()
        self._persisted_usage_ids: set[int] = set()
        self._restored_spent_floor_cny: float = 0.0
        self._conflict_unreconciled_gap_cny: float = 0.0
        self.conflict_basis: List[Dict[str, Any]] = []
        self.ledger_conflict: bool = False
        self._restored_once: bool = False
        self.slot_costs: Dict[str, float] = {}
        self.slot_calls: Dict[str, int] = {}

        self.has_unknown_cost: bool = False
        self.unknown_cost_calls: int = 0
        self.unconfirmed_calls: int = 0
        self.cost_overrun_cny: float = 0.0
        self.continuation_grants_applied: int = 0
        self._applied_grant_ids: List[str] = []
        self._granted_cost_cny: float = 0.0
        self._granted_steps: int = 0
        self._granted_wall_seconds: float = 0.0

        self._lock = asyncio.Lock()
        self._active_reservations: Dict[str, BudgetReservation] = {}

    # ------------------------------------------------------------------
    # Clock & deadline (W6.1a, W6.2b)
    # ------------------------------------------------------------------
    def start_execution_clock(self) -> None:
        """Begin counting wall-clock duration from execution grant (idempotent)."""
        if self._grant_monotonic is None:
            self._grant_monotonic = self._monotonic()

    def elapsed_sec(self) -> float:
        live = (
            max(0.0, self._monotonic() - self._grant_monotonic)
            if self._grant_monotonic is not None
            else 0.0
        )
        return self.prior_elapsed_sec + live

    def remaining_wall_sec(self) -> float:
        return max(0.0, self.max_wall_seconds - self.elapsed_sec())

    def is_time_exhausted(self, *, min_required_sec: float = 0.0) -> bool:
        return self.remaining_wall_sec() <= max(0.0, float(min_required_sec))

    def clamp_timeout(
        self, desired_sec: float, *, reserve_sec: float = 0.0
    ) -> float:
        """Clamp any phase timeout strictly to remaining task wall-clock budget."""
        avail = max(0.0, self.remaining_wall_sec() - max(0.0, float(reserve_sec)))
        if avail <= 0.0:
            return 0.0
        return min(float(desired_sec), avail)

    # ------------------------------------------------------------------
    # Steps (W6.2b)
    # ------------------------------------------------------------------
    def remaining_steps(self) -> int:
        return max(0, self.max_steps - self.used_steps)

    def record_step_used(self, step_idx: Optional[int] = None) -> None:
        if step_idx is not None and int(step_idx) > 0:
            self.used_steps = max(self.used_steps, int(step_idx))
        else:
            self.used_steps += 1

    def allocate_rework_steps(self, *, cap: int = 6) -> int:
        """Allocate rework steps from shared remaining step budget (0 means no rework allowed)."""
        rem = self.remaining_steps()
        if rem <= 0:
            return 0
        return min(max(1, int(cap)), rem)

    # ------------------------------------------------------------------
    # Restoration & continuation grants (W6.1b, W6.3a)
    # ------------------------------------------------------------------
    def restore_from_checkpoint(
        self,
        checkpoint: Optional[Dict[str, Any]],
        *,
        usage_collector: Optional[List[LLMUsage]] = None,
    ) -> List[LLMUsage]:
        """Restore prior usage, steps, and elapsed time BEFORE any new billable call.

        Returns the restored historical LLMUsage list (already persisted in prior runs,
        so callers must NOT re-write them to SQLite usage records).
        """
        if not isinstance(checkpoint, dict):
            return []

        policy_state = checkpoint.get("worker_policy_v1")
        budget_snap = (
            policy_state.get("budget")
            if isinstance(policy_state, dict)
            and isinstance(policy_state.get("budget"), dict)
            else {}
        )
        durable = (
            checkpoint.get("durable_state")
            if isinstance(checkpoint.get("durable_state"), dict)
            else {}
        )

        # Reconcile ledgers between durable_state and worker_policy_v1 snapshot.
        # - Identical ledgers: no new divergence (still inherit unresolved prior conflict).
        # - Provable prefix: adopt superset without new divergence.
        # - Divergent ledgers (including same cost & length but different slot/source/tokens):
        #   mark ledger_conflict=True, keep higher known lower bound without blindly summing
        #   into spent_cny, and track the unreconciled non-overlapping gap so potential upper
        #   bound survives repeated restores and tracks new spend without double-counting.
        if not self._restored_once:
            self._restored_once = True
            durable_usages = deserialize_usage_ledger(durable.get("usage_ledger"))
            snap_usages = deserialize_usage_ledger(budget_snap.get("usage_ledger"))
            durable_cost = usage_cost_cny(durable_usages)
            snap_cost = usage_cost_cny(snap_usages)
            snap_spent_wm = _parse_nonneg_finite_float(budget_snap.get("spent_cny")) or 0.0
            prev_conflict = budget_snap.get("ledger_conflict") is True
            prev_conflict_gap = _parse_nonneg_finite_float(
                budget_snap.get("conflict_unreconciled_gap_cny")
            )
            prev_conflict_ub = _parse_nonneg_finite_float(
                budget_snap.get("conflict_upper_bound_cny")
            ) or 0.0
            raw_prev_basis = budget_snap.get("conflict_basis")
            if isinstance(raw_prev_basis, list):
                self.conflict_basis = [
                    dict(item) for item in raw_prev_basis[:6] if isinstance(item, dict)
                ]

            if durable_usages and snap_usages:
                d_keys = [_usage_reconcile_key(u) for u in durable_usages]
                s_keys = [_usage_reconcile_key(u) for u in snap_usages]
                if d_keys == s_keys:
                    chosen = durable_usages
                elif len(d_keys) > len(s_keys) and d_keys[: len(s_keys)] == s_keys:
                    chosen = durable_usages
                elif len(s_keys) > len(d_keys) and s_keys[: len(d_keys)] == d_keys:
                    chosen = snap_usages
                else:
                    self.ledger_conflict = True
                    c_d = Counter(d_keys)
                    c_s = Counter(s_keys)
                    overlap_cost = sum(
                        k[7] * min(c_d[k], c_s[k]) for k in (set(c_d) & set(c_s))
                    )
                    potential_combined = max(
                        0.0, durable_cost + snap_cost - overlap_cost
                    )
                    if durable_cost > snap_cost + 1e-9:
                        chosen = durable_usages
                    elif snap_cost > durable_cost + 1e-9:
                        chosen = snap_usages
                    elif len(durable_usages) >= len(snap_usages):
                        chosen = durable_usages
                    else:
                        chosen = snap_usages
                    chosen_base = max(usage_cost_cny(chosen), snap_spent_wm)
                    new_gap = max(0.0, potential_combined - chosen_base)
                    self._conflict_unreconciled_gap_cny = max(
                        self._conflict_unreconciled_gap_cny, new_gap
                    )
                    self.conflict_basis = [
                        {
                            "durable_cost_cny": round(durable_cost, 6),
                            "durable_entries": len(durable_usages),
                            "durable_slots": sorted({k[0] for k in d_keys}),
                            "snapshot_cost_cny": round(snap_cost, 6),
                            "snapshot_entries": len(snap_usages),
                            "snapshot_slots": sorted({k[0] for k in s_keys}),
                            "overlap_cost_cny": round(overlap_cost, 6),
                            "unreconciled_gap_cny": round(new_gap, 6),
                        }
                    ]
            elif durable_usages:
                chosen = durable_usages
            else:
                chosen = snap_usages

            self._restored_spent_floor_cny = max(
                self._restored_spent_floor_cny,
                durable_cost,
                snap_cost,
                snap_spent_wm,
            )
            # Inherit previously persisted unresolved conflict unless reliably reconciled.
            if prev_conflict:
                self.ledger_conflict = True
                if prev_conflict_gap is not None and prev_conflict_gap > 0.0:
                    inherited_gap = prev_conflict_gap
                else:
                    inherited_gap = max(
                        0.0, prev_conflict_ub - self._restored_spent_floor_cny
                    )
                self._conflict_unreconciled_gap_cny = max(
                    self._conflict_unreconciled_gap_cny, inherited_gap
                )
            for u in chosen:
                uid = id(u)
                if uid in self._seen_usage_ids:
                    continue
                self._seen_usage_ids.add(uid)
                self._persisted_usage_ids.add(uid)
                self.historical_usages.append(u)
                slot_key = str(getattr(u, "slot", "") or "restored")
                cost = float(getattr(u, "estimated_cost_cny", 0.0) or 0.0)
                self.slot_costs[slot_key] = self.slot_costs.get(slot_key, 0.0) + cost
                self.slot_calls[slot_key] = self.slot_calls.get(slot_key, 0) + 1
                if usage_collector is not None and not any(
                    existing is u for existing in usage_collector
                ):
                    usage_collector.append(u)

        # Restore prior steps (never reset on resume).
        next_step = int(durable.get("next_step") or 0)
        durable_used = max(0, next_step - 1) if next_step > 1 else 0
        snap_used = int(budget_snap.get("used_steps") or 0)
        cp_step = int(checkpoint.get("step") or 0)
        self.used_steps = max(self.used_steps, durable_used, snap_used, cp_step)

        # Restore prior elapsed wall-clock seconds (never reset on resume).
        prior_elapsed = _parse_nonneg_finite_float(budget_snap.get("elapsed_sec")) or 0.0
        if prior_elapsed > 0.0:
            self.prior_elapsed_sec = max(self.prior_elapsed_sec, prior_elapsed)

        # Restore unknown-cost / unconfirmed counters.
        if budget_snap.get("has_unknown_cost"):
            self.has_unknown_cost = True
        self.unknown_cost_calls = max(
            self.unknown_cost_calls, int(budget_snap.get("unknown_cost_calls") or 0)
        )
        self.unconfirmed_calls = max(
            self.unconfirmed_calls, int(budget_snap.get("unconfirmed_calls") or 0)
        )

        # Restore previously applied continuation grant IDs so repeated restores
        # never double-apply the same grant, distinguish original vs already-effective
        # mandate ceilings, and preserve user-tightened ceilings.
        prev_grant_ids = budget_snap.get("applied_grant_ids")
        if isinstance(prev_grant_ids, list):
            for gid in prev_grant_ids:
                gid_str = str(gid or "").strip()
                if gid_str and gid_str not in self._applied_grant_ids:
                    self._applied_grant_ids.append(gid_str)
            self.continuation_grants_applied = max(
                self.continuation_grants_applied,
                len(self._applied_grant_ids),
            )
            prev_granted_cost = _parse_nonneg_finite_float(budget_snap.get("granted_cost_cny")) or 0.0
            prev_granted_steps = _parse_nonneg_int(budget_snap.get("granted_steps")) or 0
            prev_granted_wall = _parse_nonneg_finite_float(budget_snap.get("granted_wall_seconds")) or 0.0
            snap_base_cost = _parse_nonneg_finite_float(budget_snap.get("base_max_cost_cny"))
            snap_base_steps = _parse_nonneg_int(budget_snap.get("base_max_steps"))
            snap_base_wall = _parse_nonneg_finite_float(budget_snap.get("base_max_wall_seconds"))
            snap_max_cost = _parse_nonneg_finite_float(budget_snap.get("max_cost_cny"))
            snap_max_steps = _parse_nonneg_int(budget_snap.get("max_steps"))
            snap_max_wall = _parse_nonneg_finite_float(budget_snap.get("max_wall_seconds"))

            if prev_granted_cost > 0.0 or (snap_base_cost is not None and snap_base_cost > 0.0):
                eff_base_c = (
                    snap_base_cost
                    if snap_base_cost is not None and snap_base_cost > 0.0
                    else (
                        max(0.0, snap_max_cost - prev_granted_cost)
                        if snap_max_cost is not None and snap_max_cost > 0.0
                        else None
                    )
                )
                eff_max_c = (
                    snap_max_cost
                    if snap_max_cost is not None and snap_max_cost > 0.0
                    else (
                        eff_base_c + prev_granted_cost
                        if eff_base_c is not None
                        else None
                    )
                )
                if eff_base_c is not None and abs(self.max_cost_cny - eff_base_c) <= 1e-9:
                    # Caller passed the pre-grant baseline -> restore effective ceiling.
                    self._base_max_cost_cny = eff_base_c
                    self._granted_cost_cny = prev_granted_cost
                    self.max_cost_cny = eff_base_c + prev_granted_cost
                    self.mandate.max_cost_cny = self.max_cost_cny
                elif eff_max_c is not None and abs(self.max_cost_cny - eff_max_c) <= 1e-9:
                    # Caller passed the already-effective ceiling -> preserve without re-adding.
                    self._base_max_cost_cny = (
                        eff_base_c if eff_base_c is not None else self.max_cost_cny
                    )
                    self._granted_cost_cny = prev_granted_cost
                else:
                    # User explicitly tightened or changed ceiling -> establish new baseline.
                    self._base_max_cost_cny = self.max_cost_cny
                    self._granted_cost_cny = 0.0

            if prev_granted_steps > 0 or (snap_base_steps is not None and snap_base_steps > 0):
                eff_base_s = (
                    snap_base_steps
                    if snap_base_steps is not None and snap_base_steps > 0
                    else (
                        max(0, snap_max_steps - prev_granted_steps)
                        if snap_max_steps is not None and snap_max_steps > 0
                        else None
                    )
                )
                eff_max_s = (
                    snap_max_steps
                    if snap_max_steps is not None and snap_max_steps > 0
                    else (
                        eff_base_s + prev_granted_steps
                        if eff_base_s is not None
                        else None
                    )
                )
                if eff_base_s is not None and self.max_steps == eff_base_s:
                    self._base_max_steps = eff_base_s
                    self._granted_steps = prev_granted_steps
                    self.max_steps = eff_base_s + prev_granted_steps
                    self.mandate.max_steps = self.max_steps
                elif eff_max_s is not None and self.max_steps == eff_max_s:
                    self._base_max_steps = (
                        eff_base_s if eff_base_s is not None else self.max_steps
                    )
                    self._granted_steps = prev_granted_steps
                else:
                    self._base_max_steps = self.max_steps
                    self._granted_steps = 0

            if prev_granted_wall > 0.0 or (snap_base_wall is not None and snap_base_wall > 0.0):
                eff_base_w = (
                    snap_base_wall
                    if snap_base_wall is not None and snap_base_wall > 0.0
                    else (
                        max(0.0, snap_max_wall - prev_granted_wall)
                        if snap_max_wall is not None and snap_max_wall > 0.0
                        else None
                    )
                )
                eff_max_w = (
                    snap_max_wall
                    if snap_max_wall is not None and snap_max_wall > 0.0
                    else (
                        eff_base_w + prev_granted_wall
                        if eff_base_w is not None
                        else None
                    )
                )
                if eff_base_w is not None and abs(self.max_wall_seconds - eff_base_w) <= 1e-9:
                    self._base_max_wall_seconds = eff_base_w
                    self._granted_wall_seconds = prev_granted_wall
                    self.max_wall_seconds = eff_base_w + prev_granted_wall
                    self.mandate.max_wall_seconds = int(self.max_wall_seconds)
                elif eff_max_w is not None and abs(self.max_wall_seconds - eff_max_w) <= 1e-9:
                    self._base_max_wall_seconds = (
                        eff_base_w if eff_base_w is not None else self.max_wall_seconds
                    )
                    self._granted_wall_seconds = prev_granted_wall
                else:
                    self._base_max_wall_seconds = self.max_wall_seconds
                    self._granted_wall_seconds = 0.0

        # Apply explicit user continuation grant if present and strictly authorized.
        grant = checkpoint.get("continuation_grant")
        if isinstance(grant, dict):
            self.apply_continuation_grant(grant)

        return list(self.historical_usages)

    def apply_continuation_grant(self, grant: Dict[str, Any]) -> bool:
        """Apply an explicit user-authorized incremental budget grant without resetting prior spend."""
        if not isinstance(grant, dict):
            return False
        # Strict boolean True only (reject "false", "true", 1, etc.).
        if grant.get("authorized") is not True:
            return False
        if grant.get("applied") is True:
            return False
        raw_source = grant.get("source") if grant.get("source") is not None else grant.get("granted_by")
        if raw_source is not None:
            if not isinstance(raw_source, str):
                return False
            src_clean = raw_source.strip().lower()
            if src_clean and src_clean not in _TRUSTED_GRANT_SOURCES:
                return False
        add_cost = _parse_nonneg_finite_float(grant.get("additional_cost_cny"))
        add_steps = _parse_nonneg_int(grant.get("additional_steps"))
        add_wall = _parse_nonneg_finite_float(grant.get("additional_wall_seconds"))
        if add_cost is None or add_steps is None or add_wall is None:
            return False
        if add_cost <= 0.0 and add_steps <= 0 and add_wall <= 0.0:
            return False
        fp = _grant_fingerprint(
            grant,
            add_cost=add_cost,
            add_steps=add_steps,
            add_wall=add_wall,
        )
        if fp in self._applied_grant_ids:
            return False
        self._applied_grant_ids.append(fp)
        self._granted_cost_cny += add_cost
        self._granted_steps += add_steps
        self._granted_wall_seconds += add_wall
        self.max_cost_cny += add_cost
        self.max_steps += add_steps
        self.max_wall_seconds += add_wall
        # Keep mandate aligned with the newly authorized ceiling.
        self.mandate.max_cost_cny = self.max_cost_cny
        self.mandate.max_steps = self.max_steps
        self.mandate.max_wall_seconds = int(self.max_wall_seconds)
        self.continuation_grants_applied += 1
        return True

    # ------------------------------------------------------------------
    # Usage ledger & cost accounting (W6.1c, W6.2c)
    # ------------------------------------------------------------------
    @property
    def all_usages(self) -> List[LLMUsage]:
        return [*self.historical_usages, *self.new_usages]

    def mark_persisted(self, usages: Iterable[LLMUsage]) -> None:
        """Mark returned usages as already persisted to SQLite so they are never double-written."""
        for u in usages or ():
            if u is not None:
                self._persisted_usage_ids.add(id(u))

    def unpersisted_new_usages(self) -> List[LLMUsage]:
        """Return newly incurred usages that have not yet been persisted to SQLite."""
        return [u for u in self.new_usages if id(u) not in self._persisted_usage_ids]

    def spent_cny(self) -> float:
        hist = max(usage_cost_cny(self.historical_usages), self._restored_spent_floor_cny)
        return hist + usage_cost_cny(self.new_usages)

    def conflict_upper_bound_cny(self) -> float:
        if not self.ledger_conflict or self._conflict_unreconciled_gap_cny <= 0.0:
            return 0.0
        return self.spent_cny() + self._conflict_unreconciled_gap_cny

    def reserved_cny(self) -> float:
        return sum(r.amount_cny for r in self._active_reservations.values())

    def remaining_cost_cny(self) -> float:
        return max(0.0, self.max_cost_cny - self.spent_cny() - self.reserved_cny())

    def record_usage(
        self,
        usage: Optional[LLMUsage],
        *,
        slot: str = "worker",
        profile: Any = None,
        usage_collector: Optional[List[LLMUsage]] = None,
    ) -> bool:
        """Record a returned LLMUsage once (deduped by object identity, never by token equality).

        Returns True if this usage was newly added to the ledger.
        """
        if not _has_usage_data(usage):
            return False
        assert usage is not None
        uid = id(usage)
        if uid in self._seen_usage_ids:
            return False
        self._seen_usage_ids.add(uid)
        self.new_usages.append(usage)
        if usage_collector is not None and not any(
            existing is usage for existing in usage_collector
        ):
            usage_collector.append(usage)

        cost = float(getattr(usage, "estimated_cost_cny", 0.0) or 0.0)
        tokens = int(getattr(usage, "prompt_tokens", 0) or 0) + int(
            getattr(usage, "completion_tokens", 0) or 0
        )
        slot_key = str(slot or getattr(usage, "slot", "") or "worker")
        self.slot_costs[slot_key] = self.slot_costs.get(slot_key, 0.0) + cost
        self.slot_calls[slot_key] = self.slot_calls.get(slot_key, 0) + 1

        # W6.1c / B09: Unknown pricing on a remote paid provider must NOT be treated as free.
        if tokens > 0 and cost <= 0.0 and profile is not None and not _is_local_or_mock_profile(profile):
            self.has_unknown_cost = True
            self.unknown_cost_calls += 1

        if self.max_cost_cny > 0.0 and self.spent_cny() > self.max_cost_cny:
            self.cost_overrun_cny = max(
                self.cost_overrun_cny, self.spent_cny() - self.max_cost_cny
            )
        return True

    def record_usages(
        self,
        usages: Iterable[LLMUsage],
        *,
        slot: str = "worker",
        profile: Any = None,
        usage_collector: Optional[List[LLMUsage]] = None,
    ) -> List[LLMUsage]:
        added: List[LLMUsage] = []
        for u in usages or ():
            if self.record_usage(
                u, slot=slot, profile=profile, usage_collector=usage_collector
            ):
                added.append(u)
        return added

    def budget_rejection(
        self,
        *,
        profile: Any = None,
        estimated_cost_cny: float = 0.0,
        require_step: bool = False,
        min_wall_sec: float = 0.0,
    ) -> Optional[str]:
        """Unified hard budget check across cost, reservations, steps, and wall-clock time."""
        if require_step and self.remaining_steps() <= 0:
            return f"执行步数已用尽（已用 {self.used_steps} / 上限 {self.max_steps}）"
        if min_wall_sec > 0.0 and self.remaining_wall_sec() < min_wall_sec:
            return f"剩余执行时间不足（剩余 {self.remaining_wall_sec():.1f} 秒）"
        if self.is_time_exhausted():
            return f"任务总时长已用尽（上限 {int(self.max_wall_seconds)} 秒）"

        base_rej = worker_budget_rejection(
            self.mandate, self.all_usages, profile=profile
        )
        if base_rej:
            return base_rej

        est = max(0.0, float(estimated_cost_cny or 0.0))
        if self.max_cost_cny > 0.0:
            if self.spent_cny() + self.reserved_cny() >= self.max_cost_cny - 1e-9:
                return (
                    f"预算已耗尽（已用 ¥{self.spent_cny():.4f} + "
                    f"预留 ¥{self.reserved_cny():.4f} >= 上限 ¥{self.max_cost_cny:.4f}）"
                )
            if (
                self.ledger_conflict
                and self._conflict_unreconciled_gap_cny > 0.0
                and (
                    self.conflict_upper_bound_cny()
                    + self.reserved_cny()
                    + est
                    >= self.max_cost_cny - 1e-9
                )
            ):
                return (
                    f"历史账本存在无法排除超额的冲突（已确认下界 ¥{self.spent_cny():.4f}，"
                    f"潜在累计 ¥{self.conflict_upper_bound_cny():.4f} >= 上限 ¥{self.max_cost_cny:.4f}）"
                )
            projected = self.spent_cny() + self.reserved_cny() + est
            if projected > self.max_cost_cny + 1e-9:
                return (
                    f"预算不足以批准本次调用（已用 ¥{self.spent_cny():.4f} + "
                    f"预留 ¥{self.reserved_cny():.4f} + 预估 ¥{est:.4f} > 上限 ¥{self.max_cost_cny:.4f}）"
                )
        return None

    # ------------------------------------------------------------------
    # Concurrency-safe reservation / settlement (W6.2c, B07)
    # ------------------------------------------------------------------
    async def reserve(
        self,
        amount_cny: float,
        *,
        label: str = "",
        slot: str = "worker",
        profile: Any = None,
    ) -> Optional[BudgetReservation]:
        """Atomically reserve cost quota for a concurrent sub-call; returns None if denied."""
        amt = max(0.0, float(amount_cny or 0.0))
        async with self._lock:
            rej = self.budget_rejection(profile=profile, estimated_cost_cny=amt)
            if rej is not None:
                return None
            res = BudgetReservation(
                reservation_id=f"res_{uuid.uuid4().hex[:10]}",
                amount_cny=amt,
                label=label[:80],
                slot=slot,
                created_monotonic=self._monotonic(),
            )
            self._active_reservations[res.reservation_id] = res
            return res

    async def settle(
        self,
        reservation_id: str,
        *,
        usage: Optional[LLMUsage] = None,
        slot: Optional[str] = None,
        profile: Any = None,
        unknown_outcome: bool = False,
        usage_collector: Optional[List[LLMUsage]] = None,
    ) -> None:
        """Release reservation and settle confirmed usage (never rolling back confirmed spend)."""
        async with self._lock:
            res = self._active_reservations.pop(reservation_id, None)
            eff_slot = slot or (res.slot if res is not None else "worker")
            if usage is not None:
                self.record_usage(
                    usage,
                    slot=eff_slot,
                    profile=profile,
                    usage_collector=usage_collector,
                )
            elif unknown_outcome:
                self.unconfirmed_calls += 1

    async def release(self, reservation_id: str) -> None:
        """Release an unused reservation (e.g. cancelled before response)."""
        async with self._lock:
            self._active_reservations.pop(reservation_id, None)

    # ------------------------------------------------------------------
    # Checkpoint snapshot (W6.1d)
    # ------------------------------------------------------------------
    def to_snapshot(self, *, phase: str = "") -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "phase": phase,
            "max_cost_cny": round(self.max_cost_cny, 6),
            "base_max_cost_cny": round(self._base_max_cost_cny, 6),
            "spent_cny": round(self.spent_cny(), 6),
            "reserved_cny": round(self.reserved_cny(), 6),
            "remaining_cost_cny": round(self.remaining_cost_cny(), 6),
            "has_unknown_cost": self.has_unknown_cost,
            "unknown_cost_calls": self.unknown_cost_calls,
            "unconfirmed_calls": self.unconfirmed_calls,
            "cost_overrun_cny": round(self.cost_overrun_cny, 6),
            "max_steps": self.max_steps,
            "base_max_steps": self._base_max_steps,
            "used_steps": self.used_steps,
            "remaining_steps": self.remaining_steps(),
            "max_wall_seconds": round(self.max_wall_seconds, 2),
            "base_max_wall_seconds": round(self._base_max_wall_seconds, 2),
            "elapsed_sec": round(self.elapsed_sec(), 3),
            "remaining_wall_sec": round(self.remaining_wall_sec(), 3),
            "continuation_grants_applied": self.continuation_grants_applied,
            "applied_grant_ids": list(self._applied_grant_ids),
            "granted_cost_cny": round(self._granted_cost_cny, 6),
            "granted_steps": self._granted_steps,
            "granted_wall_seconds": round(self._granted_wall_seconds, 2),
            "ledger_conflict": self.ledger_conflict,
            "conflict_unreconciled_gap_cny": round(self._conflict_unreconciled_gap_cny, 6),
            "conflict_upper_bound_cny": round(self.conflict_upper_bound_cny(), 6),
            "conflict_basis": list(self.conflict_basis),
            "slot_costs": {k: round(v, 6) for k, v in self.slot_costs.items()},
            "slot_calls": dict(self.slot_calls),
            "usage_ledger": serialize_usage_ledger(self.all_usages),
        }
