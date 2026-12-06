from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from dataclasses import replace
from typing import Any, Dict, List, Optional, Tuple

from brain.llm_router import LLMUsage
from brain.skills.profile_merge import ProfileProjection, apply_tool_policy
from brain.tools.orchestration_tools import (
    SubagentExploreTool,
    build_readonly_subagent_mandate,
    build_readonly_subagent_registry,
)
from brain.tools.registry import ToolRegistry
from brain.tools.shell_tool import ShellTool
from brain.worker import WorkerMandate
from brain.worker_plan import PlanUpdateTool, WorkerPlan
from brain.worker_stages.checkpoint import restore_durable_checkpoint
from brain.worker_stages.deliver import has_side_effect_step
from brain.worker_stages.formatting import build_worker_initial_messages
from brain.worker_stages.mandate import mark_mcp_tools_deferred
from brain.workers.dry_run import apply_worker_spec_tool_policy
from brain.workers.spec import WorkerSpec


def assemble_worker_registry(
    *,
    sub_registry: ToolRegistry,
    full_registry: ToolRegistry,
    mandate: WorkerMandate,
    config: Any,
    profile_name: Optional[str],
    plan_enabled: bool,
    profile_projection: Optional[ProfileProjection] = None,
    worker_spec: Optional[WorkerSpec] = None,
    worktree_path: Optional[str] = None,
) -> ToolRegistry:
    """Apply plan/profile/spec narrowing, worktree shell binding, MCP deferral, and subagent mount."""
    if plan_enabled:
        sub_registry.register(PlanUpdateTool())
    if profile_projection is not None:
        apply_tool_policy(sub_registry, profile_projection, full_registry)
    if worker_spec is not None:
        # The submitted mandate/sub_registry is the authority. A frozen
        # WorkerSpec may narrow it, but must never add new capabilities.
        apply_worker_spec_tool_policy(sub_registry, worker_spec, sub_registry)
    if worktree_path and sub_registry.get("shell_exec") is not None:
        sub_registry.register(
            ShellTool(replace(config.tools.shell, default_cwd=str(worktree_path)))
        )
    mark_mcp_tools_deferred(sub_registry)
    subagent_disabled = bool(
        profile_projection is not None
        and "subagent_explore" in (profile_projection.disabled_tools or [])
    )
    if not subagent_disabled and sub_registry.get("subagent_explore") is None:
        probe_readonly = build_readonly_subagent_registry(
            sub_registry,
            build_readonly_subagent_mandate(mandate),
        )
        if len(probe_readonly) > 0:
            sub_registry.register(
                SubagentExploreTool(
                    parent_registry=sub_registry,
                    profile_name=profile_name,
                )
            )
    return sub_registry


@dataclass
class PreparedExecutionInput:
    messages: List[Dict[str, Any]]
    start_step: int
    resumed_from_checkpoint: bool
    restored_usages: List[LLMUsage]


def prepare_execution_messages(
    *,
    context_checkpoint: Dict[str, Any],
    goal_prompt: str,
    worktree_path: Optional[str],
    context_text: str,
    profile_projection: Optional[ProfileProjection],
    worker_spec: Optional[WorkerSpec],
    plan: Optional[WorkerPlan],
    resumed_with_plan: bool,
    deferred_tools_prompt: str,
) -> PreparedExecutionInput:
    """Restore step-N messages from a durable checkpoint, or build fresh initial messages."""
    restored_cp = restore_durable_checkpoint(context_checkpoint)
    if restored_cp is not None:
        return PreparedExecutionInput(
            messages=restored_cp.working_messages,
            start_step=restored_cp.next_step,
            resumed_from_checkpoint=True,
            restored_usages=list(restored_cp.usages),
        )
    messages = build_worker_initial_messages(
        goal_prompt=goal_prompt,
        worktree_path=worktree_path,
        context_text=context_text,
        profile_id=profile_projection.profile_id if profile_projection is not None else "",
        profile_instructions=(
            profile_projection.instructions if profile_projection is not None else ""
        ),
        worker_slug=worker_spec.slug if worker_spec is not None else "",
        worker_instructions=(
            worker_spec.output.system_instructions if worker_spec is not None else ""
        ),
        plan=plan,
        resumed_with_plan=resumed_with_plan,
        deferred_tools_prompt=deferred_tools_prompt,
    )
    return PreparedExecutionInput(
        messages=messages,
        start_step=1,
        resumed_from_checkpoint=False,
        restored_usages=[],
    )


def compute_step_complete_state(
    *,
    base_state: Dict[str, Any],
    base_checkpoint: Dict[str, Any],
    step_idx: int,
    tool_name: str,
    arguments: Dict[str, Any],
    status: str,
    now: float,
    prompt_tokens_total: int,
) -> Tuple[Dict[str, Any], Dict[str, Any], bool]:
    """Compute updated watchdog state and checkpoint after a tool step completes.

    Returns `(next_watchdog_state, next_checkpoint, repeat_loop_detected)`.
    """
    state = dict(base_state or {})
    signature = hashlib.sha1(
        json.dumps([tool_name, arguments], ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    repeat_loop = False
    if state.get("last_signature") == signature:
        state["repeat_count"] = int(state.get("repeat_count") or 0) + 1
        repeat_loop = state["repeat_count"] >= 2
    else:
        state["repeat_count"] = 1
        state["last_signature"] = signature

    if status == "ok":
        state["error_streak"] = 0
        state["last_progress_at"] = now
        state["last_progress_step"] = step_idx
    else:
        state["error_streak"] = int(state.get("error_streak") or 0) + 1
    state["last_tool"] = tool_name
    state["last_status"] = status
    state.pop("active_phase", None)
    state.pop("active_since", None)

    cp = {
        **(base_checkpoint or {}),
        "step": step_idx,
        "last_tool": tool_name,
        "last_status": status,
        "has_side_effect": bool(
            (base_checkpoint or {}).get("has_side_effect")
            or has_side_effect_step(tool_name, arguments)
        ),
        "prompt_tokens_total": prompt_tokens_total,
        "last_progress_at": state.get("last_progress_at"),
        "last_heartbeat_at": now,
    }
    return state, cp, repeat_loop
