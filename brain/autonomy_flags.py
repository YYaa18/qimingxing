"""Independent experiment switches and sanitized test-mode inspection for E1–E4.

Each axis (tool discovery, prompt mode, handoff mode, sheet presentation) can be
independently toggled back to ``legacy`` via environment variables for A/B
comparison without modifying user data or replaying writes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

_VALID_MODES = frozenset({"autonomous", "legacy"})


def _read_mode(env_key: str, default: str = "autonomous") -> str:
    raw = str(os.environ.get(env_key, "") or "").strip().lower()
    if raw in _VALID_MODES:
        return raw
    return default


def tool_discovery_mode() -> str:
    """E2 switch: ``autonomous`` (scoped expand + on-demand catalog) vs ``legacy``."""
    return _read_mode("QMX_E_TOOL_DISCOVERY", default="autonomous")


def prompt_mode() -> str:
    """E3.1/E3.2 switch: ``autonomous`` vs ``legacy``."""
    return _read_mode("QMX_E_PROMPT_MODE", default="autonomous")


def handoff_mode() -> str:
    """E3.3/E3.4 switch: ``autonomous`` (budget-aware handoff) vs ``legacy`` (2-step rule)."""
    return _read_mode("QMX_E_HANDOFF_MODE", default="autonomous")


def sheet_presentation_mode() -> str:
    """E4 switch: ``autonomous`` (structured facts + presentation) vs ``legacy``."""
    return _read_mode("QMX_E_SHEET_PRESENTATION", default="autonomous")


def skill_autonomy_mode() -> str:
    """F3.6 switch: ``tools_and_candidates`` | ``tools_only`` | ``legacy``."""
    from brain.skills.observability import skill_autonomy_mode as _mode

    return _mode()


_DURABLE_TURN_MODES = frozenset({"off", "readonly", "on"})


def durable_hub_turn_mode() -> str:
    """Durable Hub Turn rollout switch: ``off`` (default) | ``readonly`` | ``on``.

    Turning the switch ``off`` stops admitting new durable checkpoints/recovery
    while keeping existing pending/active records inspectable and cancellable.
    """
    raw = str(os.environ.get("QMX_DURABLE_HUB_TURN", "") or "").strip().lower()
    if raw in _DURABLE_TURN_MODES:
        return raw
    return "off"


def hub_turn_steering_enabled() -> bool:
    """Independent rollout switch for mid-turn foreground Steering (default False)."""
    return str(os.environ.get("QMX_HUB_TURN_STEERING", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def capture_model_input_enabled() -> bool:
    """E1.2 test-only capture flag. Always False in production unless explicitly enabled."""
    return str(os.environ.get("QMX_CAPTURE_MODEL_INPUT", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


@dataclass(frozen=True)
class ModelInputSnapshot:
    """Sanitized summary of what a model entrypoint actually received (E1.2)."""

    entrypoint: str
    prompt_version: str
    message_roles: tuple[str, ...]
    visible_tools: tuple[str, ...]
    deferred_tools: tuple[str, ...]
    budget: Dict[str, Any] = field(default_factory=dict)
    handoff_reason: str = ""
    flags: Dict[str, str] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entrypoint": self.entrypoint,
            "prompt_version": self.prompt_version,
            "message_roles": list(self.message_roles),
            "visible_tools": list(self.visible_tools),
            "deferred_tools": list(self.deferred_tools),
            "budget": dict(self.budget),
            "handoff_reason": self.handoff_reason,
            "flags": dict(self.flags),
            "metadata": dict(self.metadata),
        }


_CAPTURED_SNAPSHOTS: List[ModelInputSnapshot] = []
_MAX_CAPTURED = 100


def record_model_input_snapshot(
    *,
    entrypoint: str,
    prompt_version: str,
    messages: Sequence[Dict[str, Any]],
    visible_tools: Sequence[str],
    deferred_tools: Sequence[str],
    budget: Optional[Dict[str, Any]] = None,
    handoff_reason: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[ModelInputSnapshot]:
    """Record a sanitized snapshot when ``QMX_CAPTURE_MODEL_INPUT=1`` (never logs private prose/secrets)."""
    if not capture_model_input_enabled():
        return None
    snap = ModelInputSnapshot(
        entrypoint=str(entrypoint),
        prompt_version=str(prompt_version),
        message_roles=tuple(str(m.get("role") or "") for m in messages),
        visible_tools=tuple(sorted(str(t) for t in visible_tools if str(t))),
        deferred_tools=tuple(sorted(str(t) for t in deferred_tools if str(t))),
        budget=dict(budget or {}),
        handoff_reason=str(handoff_reason or ""),
        flags={
            "tool_discovery": tool_discovery_mode(),
            "prompt": prompt_mode(),
            "handoff": handoff_mode(),
            "sheet_presentation": sheet_presentation_mode(),
            "skill_autonomy": skill_autonomy_mode(),
        },
        metadata=dict(metadata or {}),
    )
    _CAPTURED_SNAPSHOTS.append(snap)
    if len(_CAPTURED_SNAPSHOTS) > _MAX_CAPTURED:
        del _CAPTURED_SNAPSHOTS[:-_MAX_CAPTURED]
    return snap


def get_captured_model_inputs() -> List[Dict[str, Any]]:
    return [snap.to_dict() for snap in _CAPTURED_SNAPSHOTS]


def clear_captured_model_inputs() -> None:
    _CAPTURED_SNAPSHOTS.clear()
