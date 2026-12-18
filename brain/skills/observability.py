"""Skill autonomy switches, sanitized telemetry, and Durable-ready state (F3.6).

This module is strictly decoupled from Durable Hub Turn / SQLite checkpointing
and Trace storage internals:
- In production it performs zero synchronous disk writes and never logs private
  prose, host file paths, or secrets.
- In test/capture mode (`QMX_CAPTURE_MODEL_INPUT=1`) it records structured,
  sanitized per-turn skill telemetry for A/B comparison.
- `SkillRuntimeState` provides a pure serializable contract (`to_dict`/`from_dict`)
  so a future Durable Hub Turn layer can persist and re-verify loaded skills on
  resume without coupling to this layer.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

_VALID_SKILL_MODES = frozenset({"legacy", "tools_only", "tools_and_candidates"})


def skill_autonomy_mode() -> str:
    """F3.6 independent A/B switch (`QMX_E_SKILL_AUTONOMY`).

    - ``legacy``: pre-F3 behavior (manual selection and `/slash` remain active)
    - ``tools_only``: expose local read-only discover/load tools, no dynamic candidates
    - ``tools_and_candidates``: expose local tools + 0..4 dynamic task candidates (default)
    """
    raw = str(os.environ.get("QMX_E_SKILL_AUTONOMY", "") or "").strip().lower()
    if raw in _VALID_SKILL_MODES:
        return raw
    return "tools_and_candidates"


def _capture_enabled() -> bool:
    raw = str(os.environ.get("QMX_CAPTURE_MODEL_INPUT", "") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def opaque_skill_token(skill_id: str) -> str:
    """Return a stable opaque identifier for potentially sensitive local skill IDs."""
    raw = str(skill_id or "").strip()
    if not raw:
        return ""
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    prefix = raw.split(":", 1)[0] if ":" in raw else "skill"
    return f"{prefix}:{digest}"


@dataclass(frozen=True)
class LoadedSkillEntry:
    """Serializable receipt for one local skill loaded into a session window."""

    skill_id: str
    source: str
    fingerprint: str
    reference: str = ""
    loaded_at_step: int = 0
    context_epoch: int = 0
    truncated: bool = False
    explicit: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "source": self.source,
            "fingerprint": self.fingerprint,
            "reference": self.reference,
            "loaded_at_step": self.loaded_at_step,
            "context_epoch": self.context_epoch,
            "truncated": self.truncated,
            "explicit": self.explicit,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LoadedSkillEntry":
        return cls(
            skill_id=str(data.get("skill_id") or ""),
            source=str(data.get("source") or ""),
            fingerprint=str(data.get("fingerprint") or ""),
            reference=str(data.get("reference") or ""),
            loaded_at_step=int(data.get("loaded_at_step") or 0),
            context_epoch=int(data.get("context_epoch") or 0),
            truncated=bool(data.get("truncated", False)),
            explicit=bool(data.get("explicit", False)),
        )


@dataclass
class SkillRuntimeState:
    """Pure serializable skill state interface for future Durable Hub Turn integration.

    On resume, callers MUST re-verify authorization, disabled status, and SHA-256
    fingerprint before trusting any previously loaded skill body.
    """

    session_id: str = ""
    turn_id: str = ""
    autonomy_mode: str = "tools_and_candidates"
    explicit_skill_ids: List[str] = field(default_factory=list)
    forbid_skills: bool = False
    context_epoch: int = 0
    loaded_skills: List[LoadedSkillEntry] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "autonomy_mode": self.autonomy_mode,
            "explicit_skill_ids": list(self.explicit_skill_ids),
            "forbid_skills": self.forbid_skills,
            "context_epoch": self.context_epoch,
            "loaded_skills": [entry.to_dict() for entry in self.loaded_skills],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SkillRuntimeState":
        if not isinstance(data, dict):
            return cls()
        raw_loaded = data.get("loaded_skills")
        loaded = [
            LoadedSkillEntry.from_dict(item)
            for item in (raw_loaded if isinstance(raw_loaded, list) else [])
            if isinstance(item, dict) and str(item.get("skill_id") or "").strip()
        ]
        return cls(
            session_id=str(data.get("session_id") or ""),
            turn_id=str(data.get("turn_id") or ""),
            autonomy_mode=str(data.get("autonomy_mode") or skill_autonomy_mode()),
            explicit_skill_ids=[
                str(x).strip()
                for x in (data.get("explicit_skill_ids") or [])
                if str(x).strip()
            ],
            forbid_skills=bool(data.get("forbid_skills", False)),
            context_epoch=int(data.get("context_epoch") or 0),
            loaded_skills=loaded,
        )


@dataclass
class SkillTurnTelemetry:
    """Sanitized skill observability record for one turn/request (F3.6)."""

    turn_id: str
    entrypoint: str
    mode: str
    provider_allows_tools: bool = True
    tools_active: List[str] = field(default_factory=list)
    tools_deferred: List[str] = field(default_factory=list)
    explicit_skill_ids: List[str] = field(default_factory=list)
    forbid_skills: bool = False
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    candidate_tokens: int = 0
    discover_events: List[Dict[str, Any]] = field(default_factory=list)
    load_events: List[Dict[str, Any]] = field(default_factory=list)
    degrade_reason: str = ""
    task_id: str = ""
    origin_turn_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "entrypoint": self.entrypoint,
            "mode": self.mode,
            "provider_allows_tools": self.provider_allows_tools,
            "tools_active": list(self.tools_active),
            "tools_deferred": list(self.tools_deferred),
            "explicit_skill_ids": list(self.explicit_skill_ids),
            "forbid_skills": self.forbid_skills,
            "candidates": list(self.candidates),
            "candidate_tokens": self.candidate_tokens,
            "discover_events": list(self.discover_events),
            "load_events": list(self.load_events),
            "degrade_reason": self.degrade_reason,
            "task_id": self.task_id,
            "origin_turn_id": self.origin_turn_id,
        }


_TELEMETRY_BUFFER: List[SkillTurnTelemetry] = []
_MAX_TELEMETRY = 200


def create_skill_telemetry(
    *,
    turn_id: str,
    entrypoint: str,
    provider_allows_tools: bool = True,
    tools_active: Sequence[str] = (),
    tools_deferred: Sequence[str] = (),
    explicit_skill_ids: Sequence[str] = (),
    forbid_skills: bool = False,
    candidates: Sequence[Dict[str, Any]] = (),
    candidate_tokens: int = 0,
    degrade_reason: str = "",
    task_id: str = "",
    origin_turn_id: str = "",
) -> Optional[SkillTurnTelemetry]:
    """Create and register a sanitized telemetry record when capture is enabled."""
    if not _capture_enabled():
        return None
    record = SkillTurnTelemetry(
        turn_id=str(turn_id or ""),
        entrypoint=str(entrypoint or ""),
        mode=skill_autonomy_mode(),
        provider_allows_tools=bool(provider_allows_tools),
        tools_active=sorted(str(t) for t in tools_active if str(t)),
        tools_deferred=sorted(str(t) for t in tools_deferred if str(t)),
        explicit_skill_ids=[str(s) for s in explicit_skill_ids if str(s)],
        forbid_skills=bool(forbid_skills),
        candidates=[
            {
                "skill_id": str(c.get("skill_id") or ""),
                "opaque_id": opaque_skill_token(str(c.get("skill_id") or "")),
                "rank": int(c.get("rank") or idx + 1),
                "score": float(c.get("score") or 0.0),
                "source": str(c.get("source") or ""),
            }
            for idx, c in enumerate(candidates)
            if isinstance(c, dict)
        ],
        candidate_tokens=max(0, int(candidate_tokens or 0)),
        degrade_reason=str(degrade_reason or ""),
        task_id=str(task_id or ""),
        origin_turn_id=str(origin_turn_id or ""),
    )
    _TELEMETRY_BUFFER.append(record)
    if len(_TELEMETRY_BUFFER) > _MAX_TELEMETRY:
        del _TELEMETRY_BUFFER[:-_MAX_TELEMETRY]
    return record


def record_skill_tool_event(
    ctx: Any,
    kind: str,
    event: Dict[str, Any],
) -> None:
    """Append a sanitized discover/load event to the turn's telemetry record if active."""
    record = getattr(ctx, "skill_telemetry", None)
    if not isinstance(record, SkillTurnTelemetry):
        return
    clean = {k: v for k, v in event.items() if k not in {"path", "body", "raw_query", "secret"}}
    if kind == "discover":
        record.discover_events.append(clean)
    elif kind == "load":
        record.load_events.append(clean)


def get_skill_telemetry() -> List[Dict[str, Any]]:
    return [item.to_dict() for item in _TELEMETRY_BUFFER]


def clear_skill_telemetry() -> None:
    _TELEMETRY_BUFFER.clear()
