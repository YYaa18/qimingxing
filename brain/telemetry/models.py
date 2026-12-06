from __future__ import annotations

import secrets
import time
from enum import Enum
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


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

    @field_validator("injected_skill_ids")
    @classmethod
    def _clean_skill_ids(cls, value: List[str]) -> List[str]:
        return [str(item) for item in value if str(item)]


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
