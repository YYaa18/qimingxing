from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from brain.worker import WorkerMandate

TicketStatus = Literal[
    "queued",
    "running",
    "waiting_approval",
    "waiting_input",
    "verifying",
    "ready_for_review",
    "merged",
    "failed",
    "cancelled",
]

TERMINAL_TICKET_STATUSES = frozenset({"merged", "failed", "cancelled"})

ShellPolicy = Literal["deny", "confirm", "allow_worktree", "safe_only"]
SurfaceWritePolicy = Literal["read_only", "proposal_only", "auto_apply", "propose_diff", "direct"]
ThinkingEffort = Literal["off", "low", "medium", "high"]

SubscriptionKind = Literal["task_card", "live_doc", "live_sheet", "external_dir"]
SubscriptionMode = Literal["owner", "context"]

EventKind = Literal[
    "ticket_created",
    "user_steer",
    "user_followup",
    "watchdog_nudge",
    "model_turn",
    "tool_call",
    "tool_result",
    "checkpoint_commit",
    "verifier_result",
    "compaction",
    "approval_event",
    "status_change",
]


def new_ticket_id() -> str:
    return f"tkt_{uuid.uuid4().hex[:10]}"


def new_mandate_id() -> str:
    return f"mnd_{uuid.uuid4().hex[:10]}"


def new_event_id() -> str:
    return f"evt_{uuid.uuid4().hex[:12]}"


class TicketMandate(BaseModel):
    """Immutable authorization boundary frozen when a Ticket is accepted.

    Follow-ups or external inputs can never silently expand this mandate; any
    scope expansion requires creating a new approved mandate via Router/user.
    """

    model_config = ConfigDict(frozen=True)

    mandate_id: str = Field(default_factory=new_mandate_id)
    worker_slug: str = "general"
    origin: str = "explicit_user"
    goal: str = ""
    allowed_packs: List[str] = Field(default_factory=list)
    allowed_paths: List[str] = Field(default_factory=list)
    allow_network: bool = True
    shell_policy: ShellPolicy = "confirm"
    surface_write_policy: SurfaceWritePolicy = "proposal_only"
    max_steps: int = Field(default=24, ge=1, le=64)
    max_reworks: int = Field(default=2, ge=0, le=5)
    max_cost_cny: float = Field(default=2.0, ge=0.0)
    thinking_effort: ThinkingEffort = "high"
    created_at: float = Field(default_factory=time.time)

    def to_worker_mandate(self, *, extra_writable_paths: Optional[List[str]] = None) -> WorkerMandate:
        """Bridge into the existing WorkerMandate used by tool enforcement."""
        from brain.worker import WorkerMandate

        paths = list(self.allowed_paths)
        if extra_writable_paths:
            for p in extra_writable_paths:
                if p and p not in paths:
                    paths.append(p)
        risks = ["high", "destructive"]
        if self.shell_policy == "deny":
            risks = ["medium", "high", "destructive"]
        return WorkerMandate(
            origin=self.origin,
            allowed_packs=list(self.allowed_packs),
            writable_paths=paths,
            allow_network=self.allow_network,
            # Legacy Ticket names are accepted on read, but runtime mandate
            # always uses the WorkerSpec vocabulary.
            shell_policy={
                "allow_worktree": "safe_only",
                "safe_only": "safe_only",
                "confirm": "confirm",
                "deny": "deny",
            }[self.shell_policy],
            surface_write_policy={
                "proposal_only": "propose_diff",
                "auto_apply": "direct",
                "read_only": "read_only",
                "propose_diff": "propose_diff",
                "direct": "direct",
            }[self.surface_write_policy],
            max_steps=self.max_steps,
            max_reworks=self.max_reworks,
            max_cost_cny=self.max_cost_cny,
            require_approval_risks=risks,
        )

    @classmethod
    def from_worker_mandate(
        cls,
        wm: WorkerMandate,
        *,
        worker_slug: str = "general",
        goal: str = "",
        thinking_effort: ThinkingEffort = "high",
    ) -> "TicketMandate":
        return cls(
            worker_slug=worker_slug,
            origin=wm.origin,
            goal=goal,
            allowed_packs=list(wm.allowed_packs),
            allowed_paths=list(wm.writable_paths),
            allow_network=wm.allow_network,
            shell_policy=wm.shell_policy,
            surface_write_policy=wm.surface_write_policy,
            max_steps=wm.max_steps,
            max_reworks=wm.max_reworks,
            max_cost_cny=wm.max_cost_cny,
            thinking_effort=thinking_effort,
        )


class SubscriptionRef(BaseModel):
    """Links a Ticket to a workspace surface or conversation thread.

    Only `mode="owner"` grants direct follow-up bypass to the owning Worker;
    `mode="context"` is strictly read-only context and never grants authority.
    """

    kind: SubscriptionKind
    ref: str
    mode: SubscriptionMode = "owner"


class TicketRecord(BaseModel):
    ticket_id: str = Field(default_factory=new_ticket_id)
    title: str
    status: TicketStatus = "queued"
    worker_slug: str = "general"
    mandate_id: str
    origin_session_id: str = ""
    repo_root: str = ""
    branch_name: str = ""
    worktree_path: str = ""
    base_commit: str = ""
    merged_commit: str = ""
    is_git_backed: bool = True
    head_event_id: str = ""
    trace_id: str = ""
    origin_turn_id: str = ""
    run_mode: Literal["prod", "dry_run"] = "prod"
    current_event_branch: str = "main"
    subscriptions: List[SubscriptionRef] = Field(default_factory=list)
    rework_count: int = 0
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_TICKET_STATUSES


class TicketEvent(BaseModel):
    """Append-only tree node persisted in `<ticket_dir>/events.jsonl`."""

    event_id: str = Field(default_factory=new_event_id)
    parent_id: Optional[str] = None
    branch: str = "main"
    kind: EventKind
    payload: Dict[str, Any] = Field(default_factory=dict)
    git_commit: str = ""
    trace_id: str = ""
    span_id: str = ""
    origin_turn_id: str = ""
    phase: Optional[str] = None
    outcome: Optional[str] = None
    pitfall_code: Optional[str] = None
    metrics: Dict[str, Any] = Field(default_factory=dict)
    ts: float = Field(default_factory=time.time)
