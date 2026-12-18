"""Pre-execution durable side-effect guard and replay interceptor.

Enforces the P0 contract at the actual tool execution layer (never via prompts):
1. Before invoking any non-read-only tool, persist a ``prepared`` intent keyed
   by a stable business ``op_id`` (independent of model-generated tool_call_id).
   If persistence fails, refuse to execute (fail-closed).
2. If ``op_id`` already exists:
   - ``succeeded``: return the recorded receipt without re-executing (0 duplicate writes).
   - ``prepared`` / ``uncertain``: block replay and require read-only verification
     or explicit user confirmation (never report success).
   - ``failed``: block blind replay unless caller supplies a fresh idempotency key.
3. After execution, persist verifiable receipt (``result_ref``, ``result_summary``,
   ``status``). On disconnect / timeout / unexpected interruption, record
   ``uncertain`` so recovery never blindly replays.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from brain.autonomy_flags import durable_hub_turn_mode
from brain.memory.hub_turns_store import (
    ExecutionOwnershipError,
    TurnSideEffectRecord,
    compute_args_digest,
    compute_side_effect_op_id,
)
from brain.tools.base import ToolResult

logger = logging.getLogger("qimingxing.tools.side_effect_guard")

_UNCERTAIN_ERROR_TOKENS = (
    "timeout",
    "timed out",
    "disconnect",
    "connection reset",
    "broken pipe",
    "connection closed",
    "eof",
    "unavailable",
)


def is_side_effect_tool(tool: Any, args: Optional[Mapping[str, Any]] = None) -> bool:
    """Determine whether a tool invocation performs non-read-only side effects."""
    if tool is None:
        return False
    if bool(getattr(tool, "side_effect", False)):
        return True
    classify = getattr(tool, "classify_risk", None)
    if callable(classify):
        try:
            risk = str(classify(dict(args or {})) or "safe").strip().lower()
            return risk != "safe"
        except Exception:
            return True
    risk = str(
        getattr(tool, "risk_level", None)
        or getattr(tool, "default_risk", "safe")
        or "safe"
    ).strip().lower()
    return risk != "safe"


def _looks_uncertain_exception(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
        return True
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(tok in msg for tok in _UNCERTAIN_ERROR_TOKENS)


def _extract_result_ref(result: ToolResult) -> str:
    meta = getattr(result, "metadata", None)
    if isinstance(meta, Mapping):
        for key in ("artifact_ref", "path", "file_path", "doc_path", "sheet_path", "id", "task_id", "message_id", "op_ref"):
            val = meta.get(key)
            if val:
                return f"{key}:{val}"[:500]
    return ""


@dataclass
class SideEffectDecision:
    allow: bool
    op_id: str = ""
    args_digest: str = ""
    blocked_result: Optional[ToolResult] = None
    existing_record: Optional[TurnSideEffectRecord] = None
    requires_verification: bool = False


class SideEffectGuard:
    """Execution-layer write-intent ledger & replay blocker."""

    def __init__(self, memory: Any) -> None:
        self._memory = memory

    async def before_execute(
        self,
        *,
        turn_id: str,
        thread_id: str,
        step_index: int,
        tool: Any,
        args: Mapping[str, Any],
        idempotency_key: str = "",
        active_executor: str = "foreground",
        origin_turn_id: str = "",
        expected_state_version: Optional[int] = None,
        expected_exec_owner_id: Optional[str] = None,
        expected_exec_epoch: Optional[int] = None,
    ) -> SideEffectDecision:
        if not is_side_effect_tool(tool, args):
            return SideEffectDecision(allow=True)

        if active_executor not in ("foreground", "background"):
            return SideEffectDecision(
                allow=False,
                blocked_result=ToolResult(
                    ok=False,
                    output="EXECUTION_OWNERSHIP_LOST: 当前执行者已失去写入权，拒绝执行写操作。",
                    summary="无写入执行权",
                    status="blocked",
                ),
            )

        prepare_fn = getattr(self._memory, "prepare_side_effect", None)
        if not callable(prepare_fn):
            # Fail-closed when guard is explicitly invoked without backing store.
            return SideEffectDecision(
                allow=False,
                blocked_result=ToolResult(
                    ok=False,
                    output="SIDE_EFFECT_PERSISTENCE_UNAVAILABLE: 写前持久化存储不可用，已拒绝执行以防重复写入。",
                    summary="写前持久化不可用",
                    status="error",
                ),
            )

        tool_name = str(getattr(tool, "name", "") or "unknown_tool")
        args_digest = compute_args_digest(tool_name, args)
        clean_origin = str(origin_turn_id or "").strip()
        op_id = compute_side_effect_op_id(
            turn_id=str(turn_id),
            step_index=int(step_index),
            tool_name=tool_name,
            args=args,
            idempotency_key=str(idempotency_key or ""),
            origin_turn_id=clean_origin,
        )

        # Cross-handoff check when step_index resets without an explicit idempotency_key:
        # if origin_turn_id already recorded a succeeded/prepared/uncertain receipt for the
        # exact same (tool_name, args_digest), reconcile that receipt rather than re-executing!
        if clean_origin and clean_origin != str(turn_id) and not str(idempotency_key or "").strip():
            list_se_fn = getattr(self._memory, "list_turn_side_effects", None)
            if callable(list_se_fn):
                try:
                    prior_rows = list(await list_se_fn(clean_origin) or ())
                except Exception as exc:
                    return SideEffectDecision(
                        allow=False,
                        op_id=op_id,
                        args_digest=args_digest,
                        requires_verification=True,
                        blocked_result=ToolResult(
                            ok=False,
                            output=(
                                f"SIDE_EFFECT_LOOKUP_FAILED: 无法核对来源 Turn ({clean_origin}) "
                                f"的历史回执（{type(exc).__name__}），已暂停写入。"
                            ),
                            summary="来源回执查询失败",
                            status="uncertain",
                        ),
                    )
                for prev in reversed(prior_rows):
                    if (
                        prev.tool_name == tool_name
                        and prev.args_digest == args_digest
                        and prev.status in ("succeeded", "prepared", "uncertain")
                    ):
                        op_id = prev.op_id
                        break

        try:
            prep_kwargs: Dict[str, Any] = {
                "op_id": op_id,
                "turn_id": str(turn_id),
                "thread_id": str(thread_id),
                "step_index": int(step_index),
                "tool_name": tool_name,
                "args_digest": args_digest,
                "origin_turn_id": clean_origin,
                "active_executor": str(active_executor),
                "expected_state_version": expected_state_version,
            }
            if expected_exec_owner_id is not None:
                prep_kwargs["expected_exec_owner_id"] = expected_exec_owner_id
            if expected_exec_epoch is not None:
                prep_kwargs["expected_exec_epoch"] = expected_exec_epoch
            try:
                inserted, record = await prepare_fn(**prep_kwargs)
            except TypeError:
                prep_kwargs.pop("expected_exec_owner_id", None)
                prep_kwargs.pop("expected_exec_epoch", None)
                inserted, record = await prepare_fn(**prep_kwargs)
        except ExecutionOwnershipError as own_exc:
            logger.warning("Execution ownership rejected write for %s: %s", tool_name, own_exc)
            return SideEffectDecision(
                allow=False,
                op_id=op_id,
                args_digest=args_digest,
                blocked_result=ToolResult(
                    ok=False,
                    output=f"EXECUTION_OWNERSHIP_LOST: 当前执行权已失效（{own_exc}），拒绝执行写操作。",
                    summary="执行权已失效",
                    status="blocked",
                    metadata={"ownership_error": str(own_exc)},
                ),
            )
        except Exception as exc:
            logger.warning("Pre-execution side-effect commit failed for %s: %s", tool_name, exc)
            return SideEffectDecision(
                allow=False,
                op_id=op_id,
                args_digest=args_digest,
                blocked_result=ToolResult(
                    ok=False,
                    output="SIDE_EFFECT_COMMIT_FAILED: 写前操作记录落盘失败，已中止执行，未产生副作用。",
                    summary="写前落盘失败已中止",
                    status="error",
                ),
            )

        if inserted:
            return SideEffectDecision(allow=True, op_id=op_id, args_digest=args_digest)

        # P0-3 (R3): Existing op_id/idempotency_key MUST match tool_name and args_digest.
        # Reject receipt reuse when target, content, or tool changed; never return ok=True
        # and never silently mint a new key to rewrite.
        rec_tool = str(getattr(record, "tool_name", "") or "").strip()
        rec_digest = str(getattr(record, "args_digest", "") or "").strip()
        if (rec_tool and rec_tool != tool_name) or not rec_digest or rec_digest != args_digest:
            return SideEffectDecision(
                allow=False,
                op_id=op_id,
                args_digest=args_digest,
                existing_record=record,
                requires_verification=True,
                blocked_result=ToolResult(
                    ok=False,
                    output=(
                        f"IDEMPOTENCY_KEY_CONFLICT: 业务操作键 ({op_id}) 已关联不同参数或工具的写操作"
                        f"（原工具={rec_tool or 'unknown'}，原摘要={rec_digest or 'missing'}，"
                        f"当前工具={tool_name}，当前摘要={args_digest}）。"
                        "已拒绝复用旧回执且未自动改键重写；请核实目标状态后使用新的独立操作键。"
                    ),
                    summary="业务操作键参数冲突（已拒绝复用旧回执）",
                    status="blocked",
                    metadata={
                        "op_id": op_id,
                        "idempotency_conflict": True,
                        "requires_verification": True,
                        "expected_tool_name": rec_tool,
                        "actual_tool_name": tool_name,
                        "expected_args_digest": rec_digest,
                        "actual_args_digest": args_digest,
                        "previous_status": str(getattr(record, "status", "") or ""),
                    },
                ),
            )

        # Already recorded with matching tool & args_digest -> intercept replay strictly.
        if record.status == "succeeded":
            ref_part = f"（引用：{record.result_ref}）" if record.result_ref else ""
            return SideEffectDecision(
                allow=False,
                op_id=op_id,
                args_digest=args_digest,
                existing_record=record,
                blocked_result=ToolResult(
                    ok=True,
                    output=(
                        f"IDEMPOTENT_REPLAY_BLOCKED: 操作 {tool_name} ({op_id}) 已在先前步骤提交成功"
                        f"{ref_part}，已返回已提交回执而未重复执行。摘要：{record.result_summary}"
                    ),
                    summary=record.result_summary or "已提交（防重放命中）",
                    status="ok",
                    metadata={
                        "op_id": op_id,
                        "replayed": False,
                        "already_committed": True,
                        "result_ref": record.result_ref,
                    },
                ),
            )

        if record.status in ("prepared", "uncertain"):
            return SideEffectDecision(
                allow=False,
                op_id=op_id,
                args_digest=args_digest,
                existing_record=record,
                requires_verification=True,
                blocked_result=ToolResult(
                    ok=False,
                    output=(
                        f"SIDE_EFFECT_OUTCOME_UNCERTAIN: 操作 {tool_name} ({op_id}) 在中断前已发出，"
                        "但回执未确认。严禁自动重放；请先只读核实目标状态，无法判断时请向用户确认。"
                    ),
                    summary="写操作结果待核实（已拦截重放）",
                    status="uncertain",
                    metadata={
                        "op_id": op_id,
                        "requires_verification": True,
                        "previous_status": record.status,
                    },
                ),
            )

        return SideEffectDecision(
            allow=False,
            op_id=op_id,
            args_digest=args_digest,
            existing_record=record,
            blocked_result=ToolResult(
                ok=False,
                output=(
                    f"SIDE_EFFECT_PREVIOUSLY_FAILED: 操作 {tool_name} ({op_id}) 上次执行已失败，"
                    "为避免意外重复副作用已拦截自动重放。请核实后以新的意图重试。"
                ),
                summary="上次写操作失败（已拦截重放）",
                status="error",
                metadata={"op_id": op_id, "previous_status": record.status},
            ),
        )

    async def after_execute(
        self,
        op_id: str,
        *,
        result: Optional[ToolResult] = None,
        exc: Optional[BaseException] = None,
        redact_fn: Any = None,
        next_step_hint: str = "",
    ) -> Optional[TurnSideEffectRecord]:
        if not op_id:
            return None
        complete_fn = getattr(self._memory, "complete_side_effect", None)
        if not callable(complete_fn):
            return None

        if exc is not None:
            status = "uncertain" if _looks_uncertain_exception(exc) else "failed"
            summary = f"{type(exc).__name__}: {exc}"
            if callable(redact_fn):
                summary = redact_fn(summary)
            return await complete_fn(
                op_id,
                status=status,
                result_ref="",
                result_summary=summary[:400],
                next_step_hint=next_step_hint,
            )

        if result is None:
            return await complete_fn(
                op_id,
                status="uncertain",
                result_summary="empty_result",
                next_step_hint=next_step_hint,
            )

        raw_status = str(getattr(result, "status", "") or "").lower()
        if raw_status == "uncertain":
            se_status = "uncertain"
        elif result.ok:
            se_status = "succeeded"
        else:
            out_lower = str(getattr(result, "output", "") or "").lower()
            se_status = (
                "uncertain"
                if any(tok in out_lower for tok in _UNCERTAIN_ERROR_TOKENS)
                else "failed"
            )
        summary = str(getattr(result, "summary", "") or getattr(result, "output", "") or "")
        if callable(redact_fn):
            summary = redact_fn(summary)
        return await complete_fn(
            op_id,
            status=se_status,  # type: ignore[arg-type]
            result_ref=_extract_result_ref(result),
            result_summary=summary[:400],
            next_step_hint=next_step_hint,
        )


def resolve_side_effect_guard(ctx: Any) -> Optional[SideEffectGuard]:
    """Resolve an active SideEffectGuard when durable write protection is enabled."""
    explicit = getattr(ctx, "side_effect_guard", None)
    if explicit is not None:
        return explicit
    if durable_hub_turn_mode() != "on":
        return None
    memory = getattr(ctx, "memory_backend", None)
    if memory is not None and callable(getattr(memory, "prepare_side_effect", None)):
        return SideEffectGuard(memory)
    return None
