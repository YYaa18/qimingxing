from __future__ import annotations

import json
import secrets
import time
from enum import Enum
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_TRACE_ATTRIBUTES_BYTES = 4096


def _sanitize_attr_value(
    value: Any,
    redact_fn: Optional[Callable[[str], str]] = None,
    *,
    depth: int = 0,
) -> Any:
    if depth >= 4:
        text = str(value)
        if redact_fn is not None:
            text = redact_fn(text)
        return text[:200]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        text = redact_fn(value) if redact_fn is not None else value
        return text[:512]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        out: Dict[str, Any] = {}
        for k in sorted(value.keys(), key=lambda item: str(item))[:64]:
            key_str = str(k)[:64]
            if key_str:
                out[key_str] = _sanitize_attr_value(value[k], redact_fn, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        seq = list(value)[:32]
        return [_sanitize_attr_value(item, redact_fn, depth=depth + 1) for item in seq]
    text = str(value)
    if redact_fn is not None:
        text = redact_fn(text)
    return text[:256]


def sanitize_trace_attributes(
    attributes: Optional[Mapping[str, Any]],
    *,
    redact_fn: Optional[Callable[[str], str]] = None,
    max_bytes: int = MAX_TRACE_ATTRIBUTES_BYTES,
) -> Dict[str, Any]:
    """Redact and deterministically cap structured trace attributes to <= max_bytes UTF-8."""
    if not attributes or not isinstance(attributes, Mapping):
        return {}
    cleaned = _sanitize_attr_value(attributes, redact_fn, depth=0)
    if not isinstance(cleaned, dict):
        return {}
    raw_bytes = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw_bytes) <= max_bytes:
        return cleaned
    bounded: Dict[str, Any] = {}
    reserve = len(b'{"_truncated":true}')
    for key in sorted(cleaned.keys()):
        candidate = dict(bounded)
        candidate[key] = cleaned[key]
        candidate["_truncated"] = True
        encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) <= max_bytes:
            bounded[key] = cleaned[key]
        elif not bounded and max_bytes > reserve:
            # Even the first value exceeded the budget; keep a short preview string.
            preview = str(cleaned[key])[: max(16, (max_bytes - reserve - len(key) - 16) // 2)]
            bounded[key] = preview
            break
    bounded["_truncated"] = True
    return bounded


class PitfallCode(str, Enum):
    """The nine deterministic trace pitfall codes from the observability spec."""

    TOOL_SCHEMA_ERROR = "TOOL_SCHEMA_ERROR"
    PATH_MANDATE_VIOLATION = "PATH_MANDATE_VIOLATION"
    SAFETY_BLOCKED = "SAFETY_BLOCKED"
    APPROVAL_DENIED = "APPROVAL_DENIED"
    LOOP_REPEAT = "LOOP_REPEAT"
    VERIFIER_REJECT = "VERIFIER_REJECT"
    DETOUR_WASTE = "DETOUR_WASTE"
    CONTEXT_OVERFLOW = "CONTEXT_OVERFLOW"
    GIT_CONFLICT = "GIT_CONFLICT"


class TraceSpan(BaseModel):
    """One completed node in a trace tree; the persisted source-of-truth record."""

    model_config = ConfigDict(extra="forbid")

    span_id: str = Field(default_factory=lambda: f"spn_{secrets.token_hex(6)}")
    parent_span_id: str = ""
    trace_id: str
    ticket_id: str = ""
    turn_id: str = ""
    origin_turn_id: str = ""
    session_id: str = ""
    branch: str = "main"
    run_mode: Literal["prod", "dry_run"] = "prod"
    phase: Literal["router", "dispatch", "execute", "verify", "deliver"]
    component: str
    worker_slug: str = ""
    outcome: Literal["ok", "error", "blocked", "denied", "wasted", "retried"] = "ok"
    pitfall_code: Optional[PitfallCode] = None
    started_at: float = Field(default_factory=time.time)
    duration_ms: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    estimated_cost_cny: float = Field(default=0.0, ge=0)
    summary: str = Field(default="", max_length=160)
    input_preview: str = Field(default="", max_length=400)
    output_preview: str = Field(default="", max_length=400)
    artifact_ref: str = ""
    injected_skill_ids: List[str] = Field(default_factory=list)
    resolved: bool = False
    recovery_span_id: str = ""
    is_abandoned: bool = False
    attributes: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("injected_skill_ids")
    @classmethod
    def _clean_skill_ids(cls, value: List[str]) -> List[str]:
        return [str(item) for item in value if str(item)]

    @field_validator("attributes")
    @classmethod
    def _clean_attributes(cls, value: Any) -> Dict[str, Any]:
        if not value:
            return {}
        if not isinstance(value, Mapping):
            return {}
        return sanitize_trace_attributes(value)


class TraceSummary(BaseModel):
    """Compact trace-level aggregates used by persistence/API consumers."""

    trace_id: str = ""
    total_spans: int = 0
    total_duration_ms: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_ratio: float = 0.0
    estimated_cost_cny: float = 0.0
    pitfall_count: int = 0
    unresolved_pitfall_count: int = 0
    abandoned_span_count: int = 0
    top_pitfalls: dict[str, int] = Field(default_factory=dict)

    def model_post_init(self, __context: object) -> None:
        if self.prompt_tokens > 0 and self.cache_hit_ratio == 0.0 and self.cached_tokens > 0:
            self.cache_hit_ratio = round(
                min(1.0, max(0.0, self.cached_tokens / self.prompt_tokens)), 4
            )
