"""Idempotent foreground-to-background handoff with single-executor ownership.

Addresses P0 handoff risks:
- Stable ``handoff_id`` ensures crashes/retries/dual-client submissions never
  create duplicate background tasks.
- Ownership transfers atomically from ``foreground`` -> ``background`` via
  ``HubTurnsStoreMixin.claim_handoff_intent`` before the Worker starts.
- Foreground loses commit rights immediately after transfer; late foreground
  writes are rejected.
- Structured ``ExecutionFacts`` (user constraints, scope/version, completed
  receipts, remaining budget, pending items, and versioned ``extensions``) are
  persisted independently of raw message truncation.
- User ``forbid_background_handoff`` is enforced on every dispatch path.
"""

from __future__ import annotations

import inspect
import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

from brain.hub.turn_runtime import HubTurnRuntime
from brain.memory.hub_turns_store import ExecutionFacts, TurnExtensionState

logger = logging.getLogger("qimingxing.hub.handoff")


@dataclass(frozen=True)
class HandoffResult:
    ok: bool
    reason: str
    handoff_id: str
    task_id: str = ""
    trace_id: str = ""
    origin_turn_id: str = ""
    already_existed: bool = False
    task_record: Any = None


def make_stable_handoff_id(turn_id: str, step_index: int = 0) -> str:
    """Deterministic handoff key scoped to a foreground turn and step boundary."""
    return f"ho_{str(turn_id).strip()}_{max(0, int(step_index))}"


async def execute_durable_handoff(
    *,
    runtime: HubTurnRuntime,
    memory: Any,
    task_runner: Any,
    turn_id: str,
    thread_id: str,
    title: str,
    goal_prompt: str,
    step_index: int = 0,
    handoff_id: str = "",
    trace_id: str = "",
    parent_span_id: str = "",
    worker_slug: str = "general",
    packs: Optional[List[str]] = None,
    mandate: Optional[Dict[str, Any]] = None,
    origin: str = "auto_escalate",
    context_refs: Optional[List[Any]] = None,
    selected_skill_ids: Optional[List[str]] = None,
    context_text: str = "",
    execution_facts: Optional[ExecutionFacts] = None,
    extension_states: Optional[Sequence[TurnExtensionState]] = None,
    checkpoint_payload: Optional[Mapping[str, Any]] = None,
    requested_expanded_tools: Sequence[str] = (),
    authorized_worker_tools: Sequence[str] = (),
    forbid_background_handoff: bool = False,
    trace_emitter: Any = None,
    plugin_scope: Any = None,
) -> HandoffResult:
    """Atomically transfer execution from foreground turn to a single background Worker."""
    stable_ho_id = str(handoff_id or make_stable_handoff_id(turn_id, step_index))
    facts = execution_facts or ExecutionFacts()
    if forbid_background_handoff or facts.forbid_background_handoff:
        return HandoffResult(
            ok=False,
            reason="forbid_background_handoff",
            handoff_id=stable_ho_id,
            trace_id=trace_id,
            origin_turn_id=turn_id,
        )

    if extension_states:
        for ext in extension_states:
            facts.set_extension(ext)

    # Revalidate expanded tools and opaque extensions against *current* worker authority.
    revalidated_tools, revalidated_exts = runtime.revalidate_for_recovery(
        thread_id=thread_id,
        requested_tools=requested_expanded_tools,
        authorized_tools=authorized_worker_tools,
        extensions=facts.extensions,
    )
    facts.extensions = revalidated_exts

    # Ensure hub_turn exists before claiming handoff ownership.
    run = runtime.get_run(turn_id)
    if run is not None:
        if run.execution_facts.forbid_background_handoff:
            return HandoffResult(
                ok=False,
                reason="forbid_background_handoff",
                handoff_id=stable_ho_id,
                trace_id=run.trace_id or trace_id,
                origin_turn_id=turn_id,
            )
        await runtime._ensure_persisted(run)
        effective_trace_id = trace_id or run.trace_id
    else:
        effective_trace_id = trace_id or f"trc_{turn_id}"

    ckpt_json: Optional[str] = None
    if checkpoint_payload is not None:
        sanitized_ckpt = dict(checkpoint_payload)
        sanitized_ckpt["expanded_tools"] = list(revalidated_tools)
        ckpt_json = json.dumps(sanitized_ckpt, ensure_ascii=False)

    # 1. Atomically claim handoff ownership in SQLite (idempotent on handoff_id
    # ONLY for matching turn_id + thread_id; cross-turn/cross-thread reuse is rejected).
    clean_turn_id = str(turn_id or "").strip()
    clean_thread_id = str(thread_id or "").strip()

    def _bg_matches_origin(bg_rec: Any) -> bool:
        if bg_rec is None:
            return True
        bg_session = str(getattr(bg_rec, "source_session_id", "") or "").strip()
        if bg_session and clean_thread_id and bg_session != clean_thread_id:
            return False
        bg_cp = getattr(bg_rec, "checkpoint", None)
        if isinstance(bg_cp, Mapping):
            bg_origin = str(bg_cp.get("origin_turn_id") or "").strip()
            if bg_origin and clean_turn_id and bg_origin != clean_turn_id:
                return False
        return True

    claim_fn = getattr(memory, "claim_handoff_intent", None)
    if callable(claim_fn):
        claim_kwargs: Dict[str, Any] = {
            "turn_id": turn_id,
            "handoff_id": stable_ho_id,
            "execution_facts": facts,
            "checkpoint_json": ckpt_json,
        }
        try:
            if "thread_id" in inspect.signature(claim_fn).parameters:
                claim_kwargs["thread_id"] = thread_id
        except Exception:
            pass
        claimed, reason, record = await claim_fn(**claim_kwargs)
        if not claimed:
            return HandoffResult(
                ok=False,
                reason=reason,
                handoff_id=stable_ho_id,
                task_id="",
                trace_id=effective_trace_id,
                origin_turn_id=turn_id,
                task_record=None,
            )
        # P0-4 (R3): Independent origin identity verification on returned hub_turn record.
        if record is not None:
            rec_turn = str(getattr(record, "turn_id", "") or "").strip()
            rec_thread = str(getattr(record, "thread_id", "") or "").strip()
            if rec_turn and clean_turn_id and rec_turn != clean_turn_id:
                return HandoffResult(
                    ok=False,
                    reason="handoff_turn_mismatch",
                    handoff_id=stable_ho_id,
                    task_id="",
                    trace_id=effective_trace_id,
                    origin_turn_id=turn_id,
                    task_record=None,
                )
            if rec_thread and clean_thread_id and rec_thread != clean_thread_id:
                return HandoffResult(
                    ok=False,
                    reason="handoff_thread_mismatch",
                    handoff_id=stable_ho_id,
                    task_id="",
                    trace_id=effective_trace_id,
                    origin_turn_id=turn_id,
                    task_record=None,
                )
        # Immediately revoke foreground ownership in memory so late commits are rejected.
        if run is not None:
            run.status = "handed_off"
            run.active_executor = "background"
            run.handoff_id = stable_ho_id
            if record is not None:
                run.state_version = record.state_version
        if reason == "already_claimed" and record is not None:
            ensure_fn = getattr(task_runner, "ensure_task_scheduled", None)
            if record.handoff_task_id:
                existing_rec = None
                get_task = getattr(memory, "get_background_task", None)
                if callable(get_task):
                    try:
                        existing_rec = await get_task(record.handoff_task_id)
                    except Exception:
                        existing_rec = None
                if existing_rec is not None and not _bg_matches_origin(existing_rec):
                    return HandoffResult(
                        ok=False,
                        reason="handoff_task_origin_mismatch",
                        handoff_id=stable_ho_id,
                        task_id="",
                        trace_id=effective_trace_id,
                        origin_turn_id=turn_id,
                        task_record=None,
                    )
                # P0-2 (R3): Ensure queued task is scheduled via unified public entry
                # (never restarts completed/failed/cancelled/waiting tasks).
                if callable(ensure_fn):
                    try:
                        await ensure_fn(record.handoff_task_id)
                    except Exception:
                        logger.debug(
                            "ensure_task_scheduled failed for bound task %s",
                            record.handoff_task_id,
                            exc_info=True,
                        )
                return HandoffResult(
                    ok=True,
                    reason="already_claimed",
                    handoff_id=stable_ho_id,
                    task_id=record.handoff_task_id,
                    trace_id=record.trace_id or effective_trace_id,
                    origin_turn_id=turn_id,
                    already_existed=True,
                    task_record=existing_rec,
                )
            # P0-4 (B03) + P0-2 (R3): Crash window between submit() and bind_handoff_task() ->
            # verify origin identity, reclaim the persisted background_tasks row by handoff_id,
            # finish binding, and schedule it via public ensure_task_scheduled!
            get_bg_by_ho = getattr(memory, "get_background_task_by_handoff", None)
            if callable(get_bg_by_ho):
                existing_bg = await get_bg_by_ho(stable_ho_id)
                if existing_bg is not None:
                    if not _bg_matches_origin(existing_bg):
                        return HandoffResult(
                            ok=False,
                            reason="handoff_task_origin_mismatch",
                            handoff_id=stable_ho_id,
                            task_id="",
                            trace_id=effective_trace_id,
                            origin_turn_id=turn_id,
                            task_record=None,
                        )
                    bind_fn = getattr(memory, "bind_handoff_task", None)
                    bound_tid = existing_bg.task_id
                    if callable(bind_fn) and bound_tid:
                        bound = await bind_fn(handoff_id=stable_ho_id, task_id=bound_tid)
                        if bound is not None and bound.handoff_task_id:
                            bound_tid = bound.handoff_task_id
                    if run is not None and bound_tid:
                        run.handoff_task_id = bound_tid
                    if callable(ensure_fn) and bound_tid:
                        try:
                            await ensure_fn(bound_tid)
                        except Exception:
                            logger.debug(
                                "ensure_task_scheduled failed for reclaimed task %s",
                                bound_tid,
                                exc_info=True,
                            )
                    return HandoffResult(
                        ok=True,
                        reason="already_claimed",
                        handoff_id=stable_ho_id,
                        task_id=bound_tid,
                        trace_id=record.trace_id or effective_trace_id,
                        origin_turn_id=turn_id,
                        already_existed=True,
                        task_record=existing_bg,
                    )

    # 2. Submit to BackgroundTaskRunner idempotently using the same handoff_id.
    enriched_context = _render_handoff_facts_block(facts, context_text)
    submit_kwargs: Dict[str, Any] = {
        "title": title,
        "goal_prompt": goal_prompt,
        "source_session_id": thread_id,
        "packs": packs,
        "mandate": mandate,
        "origin": origin,
        "worker_slug": worker_slug,
        "context_refs": context_refs,
        "selected_skill_ids": selected_skill_ids,
        "context_text": enriched_context,
        "trace_id": effective_trace_id,
        "origin_turn_id": turn_id,
        "trace_emitter": trace_emitter,
        "parent_span_id": parent_span_id,
        "handoff_id": stable_ho_id,
        "execution_facts": facts.to_dict(),
    }
    if plugin_scope is not None:
        submit_kwargs["plugin_scope"] = plugin_scope
    task_record = await task_runner.submit(**submit_kwargs)
    task_id = str(getattr(task_record, "task_id", "") or "")

    # 3. Bind the created task_id back onto hub_turns (idempotent).
    bind_fn = getattr(memory, "bind_handoff_task", None)
    if callable(bind_fn) and task_id:
        bound = await bind_fn(handoff_id=stable_ho_id, task_id=task_id)
        if bound is not None and bound.handoff_task_id:
            task_id = bound.handoff_task_id
    if run is not None and task_id:
        run.handoff_task_id = task_id

    return HandoffResult(
        ok=True,
        reason="handed_off",
        handoff_id=stable_ho_id,
        task_id=task_id,
        trace_id=effective_trace_id,
        origin_turn_id=turn_id,
        already_existed=False,
        task_record=task_record,
    )


def _render_handoff_facts_block(facts: ExecutionFacts, base_context: str) -> str:
    parts: List[str] = []
    if base_context and base_context.strip():
        parts.append(base_context.strip())
    summary_lines: List[str] = []
    if facts.user_constraints:
        summary_lines.append("用户限制: " + "；".join(facts.user_constraints[:8]))
    if facts.scope_ref:
        ver = f" (v={facts.scope_version})" if facts.scope_version else ""
        summary_lines.append(f"作用域: {facts.scope_ref}{ver}")
    if facts.completed_actions:
        receipts = [
            f"{a.get('tool_name', '?')}[{a.get('op_id', '')}]={a.get('status', '?')}"
            for a in facts.completed_actions[:12]
        ]
        summary_lines.append("已完成动作回执: " + ", ".join(receipts))
    if facts.pending_items:
        summary_lines.append("待完成项: " + "；".join(facts.pending_items[:8]))
    if summary_lines:
        parts.append("【结构化交接事实】\n" + "\n".join(summary_lines))
    return "\n\n".join(parts)
