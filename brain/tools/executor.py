from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.context_budget import estimate_tools_tokens
from brain.decision_router import preflight_eligible
from brain.context_compactor import (
    ContextTokenTracker,
    compact_messages,
    estimate_messages_tokens,
    fold_referenced_tool_outputs,
)
from brain.llm_router import LLMCompletionResult, LLMError, LLMRouter, LLMUsage, ToolCallRequest, parse_dsml_tool_calls
from brain.tools.base import ToolExecutionContext, ToolResult, ToolTraceStep, finish_trace_span, tool_trace_context, trace_metrics, trace_span_id
from brain.tools.registry import ToolRegistry
from brain.utils import truncate_head_tail
from brain.worker_bundle import collect_result_files, describe_deliverable_disk_state

logger = logging.getLogger("qimingxing.tools.executor")

# Router single-step calls that mutate macOS apps must yield to an exclusive
# Worker mandate holding the same app lock. Read-only list/search calls do not.
_ROUTER_APP_LOCKS = {
    "macos_notes_create": "app:notes",
    "macos_calendar_create": "app:calendar",
    "macos_reminders_create": "app:reminders",
    "macos_mail_draft": "app:mail",
}

# Document writes already covered by the user's task_dispatch approval (an
# explicit-user mandate with writable roots). Re-prompting for every generated
# file would make background work impossible to leave unattended.
_MANDATE_COVERED_WRITE_TOOLS = frozenset(
    {
        "doc_generate",
        "doc_rename",
        "doc_match_rename",
        "pdf_ops",
        "sheet_transform",
        "python_sandbox",
    }
)

# Upper bound for one read-only batch. Keep it small: providers already cap
# per-turn tool fan-out, and this only exists to hide network read latency.
_READONLY_PARALLEL_LIMIT = 4

# Zero-side-effect bookkeeping rounds must not eat the execution budget. A
# small independent cap prevents a model from looping on plan_update forever.
_META_TOOL_NAMES = frozenset({"plan_update", "tool_expand"})
_META_ROUND_EXEMPTION_LIMIT = 6


# Minimum steps between consecutive Stage-0 reference folds when below hard limit
# (prevents thrashing the KV-cache prefix right along the 72% soft boundary).
_STAGE0_COOLDOWN_STEPS = 4

# Task-control tools already represent delegation/inspection and should not
# trigger automatic foreground-to-worker escalation.
_DELEGATION_TOOL_NAMES = frozenset(
    {"task_dispatch", "task_followup", "task_inspect", "task_cancel", "bg_task_submit"}
)


def network_restricted_router(
    router: LLMRouter,
    mandate: Any,
    profile_name: Optional[str],
) -> LLMRouter:
    """Return a per-call router view with provider-native search disabled.

    Some Gemini requests enable server-side grounding independently of the
    function schema. Cloning the lightweight router/config view keeps that
    policy local to this Worker call without mutating shared configuration.
    """
    if (
        mandate is None
        or getattr(mandate, "allow_network", True)
        or type(router) is not LLMRouter
    ):
        return router
    # Disable provider-side retrieval even when the selected profile isn't Gemini.
    restricted = copy.copy(router)
    restricted_config = copy.copy(router._config)
    restricted_config.gemini = replace(
        restricted_config.gemini, google_search=False, url_context=False
    )
    restricted_config.deepseek = replace(
        restricted_config.deepseek, native_web_tools=False
    )
    restricted._config = restricted_config
    return restricted


class _MandateBoundRouter:
    """Router view used by tools for their internal Decision/Critic calls."""

    def __init__(self, ctx: ToolExecutionContext, router: LLMRouter) -> None:
        self.ctx = ctx
        self.router = router

    def __getattr__(self, name: str) -> Any:
        return getattr(self.router, name)

    async def complete_with_tools(self, *args: Any, **kwargs: Any) -> LLMCompletionResult:
        from brain.worker import worker_budget_rejection

        mandate = self.ctx.worker_mandate
        profile_name = kwargs.get("profile_name")
        profile = None
        try:
            profile = self.router.get_profile(profile_name)
        except Exception:
            pass
        reason = worker_budget_rejection(
            mandate, self.ctx.usage_collector, profile=profile
        )
        if reason:
            raise LLMError("WORKER_BUDGET_EXCEEDED", reason)
        result = await network_restricted_router(
            self.router, mandate, profile_name
        ).complete_with_tools(*args, **kwargs)
        usage = getattr(result, "usage", None)
        if usage is not None and all(usage is not item for item in self.ctx.usage_collector):
            self.ctx.usage_collector.append(usage)
        return result


def mandate_bound_router(ctx: ToolExecutionContext, router: Optional[LLMRouter] = None) -> Any:
    """Apply the active Worker budget/native-search policy to tool-owned calls."""
    active = router or ctx.llm_router
    if active is None or ctx.worker_mandate is None:
        return active
    return _MandateBoundRouter(ctx, active)


@dataclass
class ToolLoopResult:
    final_text: str
    trace_steps: List[ToolTraceStep] = field(default_factory=list)
    usages: List[LLMUsage] = field(default_factory=list)
    stopped_reason: str = "completed"  # "completed" | "max_steps" | "circuit_breaker" | "escalated"
    called_tools: List[str] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    escalation_context: str = ""
    final_messages: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class _CallPlan:
    tc: Any
    tool: Any
    arguments: Dict[str, Any]
    handle: Any
    digest: str
    plugin_id: str = ""
    generation_hash: str = ""
    config_epoch: Any = 0
    scope: Any = None
    exec_meta: Dict[str, Any] = field(default_factory=dict)
    risk: RiskLevel = "safe"
    frozen_args: Any = None
    pending_result: Optional[ToolResult] = None
    pitfall: Optional[str] = None
    approval_scope: Optional[str] = None
    needs_approval: bool = False
    ask_user: bool = False
    pre_done: bool = False
    pre_decision: Any = None

    @property
    def tool_name(self) -> str:
        return str(self.tc.name)


@dataclass
class _CallOutcome:
    plan: _CallPlan
    result: ToolResult
    trace_step: ToolTraceStep
    error_key: str
    elapsed_ms: int


async def _analysis_preflight(ctx: ToolExecutionContext, schema: List[Dict[str, Any]]) -> Optional[LLMCompletionResult]:
    """Ask only about self-contained analysis. The normal tool loop retains authority."""
    # When session evidence can differentiate specialists, let the full Router
    # select roles instead of short-circuiting to the general Worker.
    if any(card.get("history") for card in ctx.worker_cards.values()):
        return None
    router = ctx.analysis_router
    request = ctx.dispatch_input
    if (router is None or ctx.worker_mandate is not None or ctx.forbid_background_handoff
            or ctx.permission_mode == "plan" or not request.strip()
            or not any((t.get("function") or {}).get("name") == "task_dispatch" for t in schema)):
        return None
    # This is a latency guard for the extra request, not a delegation rule.
    # Never classify a partial prompt (DecisionRouter fallback has a 6000-char cap).
    if not preflight_eligible(request):
        return None
    try:
        if not router.available:
            return None
        answers, usage, backend = await router.decide(
            state=request,
            questions={"choice": {
                "type": "choice", "options": ["foreground", "independent_analysis"],
                "question": (
                    "仅按本轮判断分工。仅题内数据的多步交叉核算、"
                    "压力测试或规则推演选 independent_analysis。要求对话中展示不限制后台核算。"
                    "有可独立并行的子任务、需要多位助手协作、点名专职助手、执行验证、SQLite 脚本、简单问答、追问、依赖历史或外部资料、交互组件、"
                    "文件操作、禁止后台或不确定选 foreground，由主模型处理或带验收样本派发。"
                ),
            }},
            timeout_sec=4.0,
        )
    except Exception:
        logger.debug("Analysis decision unavailable", exc_info=True)
        return None
    answer = answers.get("choice") if isinstance(answers, dict) else None
    delegated = getattr(answer, "choice", None) == "independent_analysis"
    handle = ctx.start_trace_span(component="analysis_route", summary="独立核算分工",
                                  attributes={"backend": backend, "delegated": delegated})
    finish_trace_span(ctx.config, handle, outcome="ok" if answer else "degraded",
                      summary="独立核算" if delegated else "前台继续", metrics=trace_metrics(usage))
    if not delegated:
        ctx.usage_collector.append(usage)
        return None
    return LLMCompletionResult(usage=usage, tool_calls=[ToolCallRequest(
        id=f"analysis_{ctx.turn_id}", name="task_dispatch",
        arguments_json=json.dumps({
            "goal": "按原文完整交付并独立复核关键结论，保留输入口径与缺失项。",
            "title": request.strip().splitlines()[0][:42], "include_request": True,
            "worker_slug": "general", "packs": [],
        }, ensure_ascii=False),
    )])


class ToolExecutor:
    """Multi-step native Function Calling orchestrator with risk guards and turn cancellation."""

    def __init__(
        self,
        llm_router: LLMRouter,
        *,
        result_cache: Optional[Any] = None,
        observation_store: Optional[Any] = None,
        observation_store_factory: Optional[Callable[[ToolExecutionContext], Any]] = None,
        hook_bus: Optional[Any] = None,
    ) -> None:
        self.llm_router = llm_router
        self.result_cache = result_cache
        self.observation_store = observation_store
        self.observation_store_factory = observation_store_factory
        self.hook_bus = hook_bus

    @staticmethod
    def _wiki_root_for(ctx: ToolExecutionContext) -> Optional[Path]:
        wiki_cfg = getattr(getattr(ctx, "config", None), "wiki", None)
        root_str = str(getattr(wiki_cfg, "root", "") or getattr(wiki_cfg, "root_dir", "") or "").strip()
        if not root_str:
            return None
        try:
            return Path(root_str).expanduser().resolve()
        except Exception:
            return None

    async def run(
        self,
        *,
        messages: List[Dict[str, Any]],
        registry: ToolRegistry,
        ctx: ToolExecutionContext,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_reasoning_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        max_steps: Optional[int] = None,
        max_context_tokens: Optional[int] = None,
        soft_compact_tokens: Optional[int] = None,
        tools_schema: Optional[List[Dict[str, Any]]] = None,
        on_server_tool_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        profile_name_resolver: Optional[Callable[[int], Optional[str]]] = None,
        thinking_effort: Optional[str] = None,
        escalate_after_steps: Optional[int] = None,
        escalate_budget_mode: bool = False,
        start_step: int = 1,
        on_checkpoint: Optional[Callable[[int, List[Dict[str, Any]]], Awaitable[None]]] = None,
    ) -> ToolLoopResult:
        limit = max(1, max_steps if max_steps is not None else ctx.config.tools.max_tool_steps)
        observation_store = self.observation_store
        if observation_store is None and self.observation_store_factory is not None:
            observation_store = self.observation_store_factory(ctx)
        if observation_store is not None:
            # Context-local binding lets the shared foreground registry expose
            # observation_read without leaking one session's store into another.
            ctx.observation_store = observation_store

        def _resolve_active_schema() -> List[Dict[str, Any]]:
            raw_schema = tools_schema if tools_schema is not None else registry.to_openai_tools()
            if ctx.worker_mandate is None:
                from brain.workers.team import bind_roles
                return bind_roles(raw_schema, ctx.worker_cards)
            if ctx.worker_mandate.reasoning_only:
                return []
            from brain.worker import (
                _NETWORK_TOOLS,
                _NATIVE_NETWORK_TOOLS,
                _SURFACE_PROPOSAL_TOOLS,
                _SURFACE_PERSISTENT_WRITE_TOOLS,
            )

            disallowed = set(getattr(ctx.worker_mandate, "disallow_tools", ()) or ())
            return [
                item for item in raw_schema
                if not (
                    ((item.get("function") or {}).get("name") in disallowed)
                    or (not ctx.worker_mandate.allow_network and (
                        (item.get("function") or {}).get("name") in (_NETWORK_TOOLS | _NATIVE_NETWORK_TOOLS)
                        or str((item.get("function") or {}).get("name") or "").startswith("mcp__")
                        or item.get("type") in _NATIVE_NETWORK_TOOLS
                    ))
                    or (ctx.worker_mandate.shell_policy == "deny"
                        and (item.get("function") or {}).get("name") == "shell_exec")
                    or (ctx.worker_mandate.surface_write_policy == "read_only"
                        and (item.get("function") or {}).get("name") in (_SURFACE_PERSISTENT_WRITE_TOOLS | _SURFACE_PROPOSAL_TOOLS))
                    or (ctx.worker_mandate.surface_write_policy == "propose_diff"
                        and (item.get("function") or {}).get("name") in _SURFACE_PERSISTENT_WRITE_TOOLS)
                )
            ]

        schema = _resolve_active_schema()
        base_tools_tokens = estimate_tools_tokens(schema)
        token_tracker = ContextTokenTracker()
        hard_compact_limit = max_context_tokens
        soft_fold_limit = (
            soft_compact_tokens
            if soft_compact_tokens is not None
            else (
                max(1, int(max_context_tokens * 0.78))
                if max_context_tokens is not None
                else None
            )
        )
        working_messages: List[Dict[str, Any]] = [dict(m) for m in messages]

        spoken_parts: List[str] = []
        trace_steps: List[ToolTraceStep] = []
        usages: List[LLMUsage] = []
        called_tools: List[str] = []
        final_sources: List[Dict[str, Any]] = []
        consecutive_errors: Dict[str, int] = {}
        identical_ok_counts: Dict[str, int] = {}
        circuit_break_reason = ""
        convergence_nudged = False
        suppressed_tools: set[str] = set()
        schema_evicted_tools: set[str] = set()
        suppressed_violation_counts: Dict[str, int] = {}
        convergence_forced = False
        last_stage0_step = -999
        model_span_id = ""
        base_parent_span_id = ctx.parent_span_id

        def _error_key(tool_name: str, arguments: Any) -> str:
            try:
                encoded = json.dumps(
                    arguments,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            except (TypeError, ValueError):
                encoded = repr(arguments)
            return f"{tool_name}:{encoded}"

        def _raw_error_key(tool_name: str, raw_arguments: Any) -> str:
            return _error_key(tool_name, {"__invalid_arguments_json__": str(raw_arguments or "")})

        def _record_error(key: str) -> None:
            consecutive_errors[key] = consecutive_errors.get(key, 0) + 1

        def _error_count(key: str) -> int:
            return consecutive_errors.get(key, 0)

        def _reset_tool_errors(tool_name: str) -> None:
            prefix = f"{tool_name}:"
            for key in tuple(consecutive_errors):
                if key.startswith(prefix):
                    consecutive_errors.pop(key, None)

        async def _emit_delta(tok: str) -> None:
            spoken_parts.append(tok)
            if on_text_delta is not None:
                await on_text_delta(tok)

        stopped_reason = "completed"
        circuit_broken = False
        step_idx = max(1, int(start_step))
        meta_exemptions = 0
        approval_request_count = 0

        def _budget_rejection(profile_name: Optional[str]) -> Optional[str]:
            mandate = ctx.worker_mandate
            if mandate is None:
                return None
            from brain.worker import worker_budget_rejection

            profile = None
            try:
                profile = self.llm_router.get_profile(profile_name)
            except Exception:
                pass
            # usage_collector also contains planner/context/critic costs. Do
            # not count the same usage object twice when it is our local list.
            recorded: List[Any] = []
            seen: set[int] = set()
            for usage in [*ctx.usage_collector, *usages]:
                if id(usage) not in seen:
                    seen.add(id(usage))
                    recorded.append(usage)
            return worker_budget_rejection(mandate, recorded, profile=profile)

        def _budget_stop(reason: str) -> ToolLoopResult:
            return ToolLoopResult(
                final_text=f"模型预算限制：{reason}",
                trace_steps=trace_steps,
                usages=usages,
                stopped_reason="budget_exceeded",
                called_tools=called_tools,
                sources=final_sources,
                final_messages=[dict(m) for m in working_messages],
            )

        def _router_for_call(profile_name: Optional[str]) -> LLMRouter:
            return network_restricted_router(self.llm_router, ctx.worker_mandate, profile_name)

        async def _complete_model(
            call_messages: List[Dict[str, Any]],
            call_schema: List[Dict[str, Any]],
            kwargs: Dict[str, Any],
            *,
            summary: str,
            component: str = "model_turn",
        ) -> Any:
            nonlocal model_span_id
            model_handle = ctx.start_trace_span(
                component=component,
                summary=summary,
                input_preview=str(call_messages[-1].get("content", "")) if call_messages else "",
                attributes={
                    "profile": str(kwargs.get("profile_name") or ""),
                    "tool_count": len(call_schema),
                },
                emit_live_start=True,
            )
            started = time.perf_counter()
            model_span_id = trace_span_id(model_handle)
            hook_bus = self._hook_bus_for(ctx)
            router = _router_for_call(kwargs.get("profile_name"))
            supports_error_hook = False
            try:
                parameters = inspect.signature(router.complete_with_tools).parameters
                supports_error_hook = "on_request_error" in parameters or any(
                    item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values()
                )
            except (TypeError, ValueError):
                supports_error_hook = False
            if hook_bus is not None and supports_error_hook:
                async def _on_request_error(error_info: Dict[str, Any], attempt: int, slot_name: str) -> Any:
                    return await hook_bus.request_error(
                        error_info,
                        attempt,
                        slot_name,
                        scope=getattr(ctx, "plugin_scope", None),
                    )

                kwargs["on_request_error"] = _on_request_error
            try:
                completion = await router.complete_with_tools(
                    call_messages, call_schema, **kwargs
                )
            except BaseException as exc:
                finish_trace_span(
                    ctx.config, model_handle,
                    outcome="error",
                    summary=f"{summary}失败",
                    output_preview=f"{type(exc).__name__}: {exc}",
                    metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
                )
                raise
            usage_obj = getattr(completion, "usage", None)
            finish_trace_span(
                ctx.config, model_handle,
                outcome="ok",
                summary=f"{summary}完成",
                output_preview=str(completion.content or "")[:400],
                metrics=trace_metrics(
                    usage_obj,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                ),
                attributes={
                    "provider": str(getattr(usage_obj, "provider", "") or ""),
                    "model": str(getattr(usage_obj, "model", "") or ""),
                    "slot": str(getattr(usage_obj, "slot", "") or ""),
                    "profile": str(getattr(usage_obj, "profile", "") or kwargs.get("profile_name") or ""),
                    "tool_calls": len(getattr(completion, "tool_calls", None) or []),
                },
            )
            return completion

        def _finish_tool(
            handle: Any,
            result: ToolResult,
            *,
            elapsed_ms: int = 0,
            pitfall_code: Optional[str] = None,
        ) -> None:
            finish_trace_span(
                ctx.config, handle,
                outcome=("ok" if result.ok else result.status if result.status in ("blocked", "denied", "wasted", "retried") else "error"),
                pitfall_code=pitfall_code,
                summary=result.summary,
                output_preview=result.output,
                metrics={"duration_ms": elapsed_ms},
            )

        async def _on_search_status(status: str) -> None:
            label = "正在联网检索…" if status == "running" else "联网检索完成"
            await ctx.emit_status(status, "gemini_web_search", label, step_idx, limit)

        while step_idx <= limit:
            ctx.parent_span_id = base_parent_span_id
            setattr(ctx, "durable_step_index", step_idx)
            if ctx.is_cancelled():
                raise asyncio.CancelledError("Turn cancelled before LLM tool step")

            # Phase 3: drain persisted mid-turn steering at safe step boundary.
            turn_runtime = getattr(ctx, "turn_runtime", None)
            if turn_runtime is not None and step_idx > 1:
                try:
                    steers = await turn_runtime.drain_steers_at_boundary(
                        ctx.turn_id,
                        step_index=step_idx,
                    )
                    if steers:
                        steer_block = "\n".join(f"- {s.content}" for s in steers)
                        working_messages.append({
                            "role": "user",
                            "content": (
                                "【用户在执行过程中补充的最新指令（请按此调整后续未执行步骤，"
                                "已发出的动作不可宣称已撤回，新目标需重新核权）】\n"
                                f"{steer_block}"
                            ),
                        })
                        steer_handle = ctx.start_trace_span(
                            component="turn_steer",
                            summary=f"应用 {len(steers)} 条运行中插话",
                            attributes={
                                "step_index": step_idx,
                                "steer_ids": [s.steer_id for s in steers],
                                "count": len(steers),
                            },
                        )
                        finish_trace_span(ctx.config, steer_handle, outcome="ok")
                except Exception:
                    logger.debug("Failed draining steers at step boundary", exc_info=True)

            plugin_kernel = getattr(ctx, "plugin_kernel", None)
            if plugin_kernel is not None and hasattr(plugin_kernel, "catalog_revision"):
                current_catalog_revision = int(plugin_kernel.catalog_revision)
                previous_catalog_revision = getattr(ctx, "_plugin_catalog_revision", None)
                if previous_catalog_revision is None:
                    ctx._plugin_catalog_revision = current_catalog_revision
                elif previous_catalog_revision != current_catalog_revision:
                    working_messages.append({
                        "role": "system",
                        "content": (
                            "<system-reminder>\n插件状态已变更；新工具将在下一轮"
                            "按最新作用域加载，本轮保持原有工具快照。\n</system-reminder>"
                        ),
                    })
                    ctx._plugin_catalog_revision = current_catalog_revision

            hook_bus = self._hook_bus_for(ctx)
            pre_step_fn = getattr(hook_bus, "pre_step", None)
            if callable(pre_step_fn):
                user_preview = next(
                    (str(message.get("content") or "") for message in messages if message.get("role") == "user"),
                    "",
                )
                pre_step = await pre_step_fn(
                    {"step": step_idx, "turn_id": ctx.turn_id, "session_id": ctx.session_id},
                    user_preview,
                    (),
                    scope=getattr(ctx, "plugin_scope", None),
                )
                if pre_step.__class__.__name__ == "PreStepReject" or getattr(pre_step, "decision", None) == "reject":
                    notice = str(getattr(pre_step, "notice", "") or "插件已拒绝本轮执行。")
                    return ToolLoopResult(
                        final_text=notice,
                        trace_steps=trace_steps,
                        usages=usages,
                        stopped_reason="plugin_rejected",
                        called_tools=called_tools,
                        sources=final_sources,
                        final_messages=[dict(m) for m in working_messages],
                    )
                for block in getattr(pre_step, "extra_l3_blocks", ()) or ():
                    working_messages.append({"role": "system", "content": str(block)})

            history_mutated_before_turn = False
            if hard_compact_limit is not None:
                usage_est = token_tracker.estimate(
                    working_messages, tools_tokens=base_tools_tokens
                )
                # Stage-0: lossless zero-token reference folding triggered only at the
                # soft threshold with cooldown (preserves KV-cache prefix on normal turns
                # and avoids thrashing along the soft boundary; always allowed if already
                # above hard_compact_limit as a last-chance lossless save).
                stage0_cooled_down = (
                    (step_idx - last_stage0_step) >= _STAGE0_COOLDOWN_STEPS
                    or usage_est.tokens > hard_compact_limit
                )
                if (
                    soft_fold_limit is not None
                    and usage_est.tokens > soft_fold_limit
                    and stage0_cooled_down
                    and observation_store is not None
                ):
                    before_stage0 = usage_est.tokens
                    before_stage0_raw = estimate_messages_tokens(working_messages)
                    working_messages, folded_refs = fold_referenced_tool_outputs(
                        working_messages,
                        observation_store,
                        keep_recent_turns=2,
                    )
                    if folded_refs > 0:
                        history_mutated_before_turn = True
                        last_stage0_step = step_idx
                        after_est = token_tracker.estimate_after_fold(
                            before_estimate=usage_est,
                            before_raw_tokens=before_stage0_raw,
                            after_messages=working_messages,
                            tools_tokens=base_tools_tokens,
                        )
                        stage0_handle = ctx.start_trace_span(
                            component="context_fold_stage0",
                            summary=f"软阈值无损引用折叠 {folded_refs} 条旧输出",
                        )
                        finish_trace_span(
                            ctx.config,
                            stage0_handle,
                            outcome="ok",
                            summary=(
                                f"已无损折叠 {folded_refs} 条旧输出为 obs_id 引用卡 "
                                f"({before_stage0} -> {after_est.tokens} tokens)"
                            ),
                            metrics={
                                "folded_refs": folded_refs,
                                "before_tokens": before_stage0,
                                "after_tokens": after_est.tokens,
                                "soft_limit": soft_fold_limit,
                                "estimate_source": usage_est.source,
                                "calibration_scale": token_tracker.calibration_scale,
                                "last_cache_hit_tokens": usage_est.last_cache_hit_tokens,
                            },
                        )
                        logger.info(
                            "Stage-0 reference folding collapsed %d old tool output(s) (%d -> %d tokens, source=%s)",
                            folded_refs,
                            before_stage0,
                            after_est.tokens,
                            usage_est.source,
                        )
                        usage_est = after_est

                if usage_est.tokens > hard_compact_limit:
                    compact_handle = ctx.start_trace_span(
                        component="context_compaction",
                        summary="上下文超出预算，执行结构化压缩检查点",
                    )
                    compacted = await compact_messages(
                        working_messages,
                        max_context_tokens=hard_compact_limit,
                        llm_router=_router_for_call(profile_name),
                        profile_name=profile_name,
                        keep_recent_turns=2,
                        current_tokens=usage_est.tokens,
                        calibration_scale=token_tracker.calibration_scale,
                    )
                    if compacted.compacted:
                        working_messages = compacted.messages
                        history_mutated_before_turn = True
                        token_tracker.invalidate_anchor()
                        from brain.skills.local_tools import invalidate_session_skill_cache

                        invalidate_session_skill_cache(ctx)
                        finish_trace_span(
                            ctx.config,
                            compact_handle,
                            outcome="ok",
                            summary=(
                                f"已压缩 {compacted.dropped_messages} 条历史消息 "
                                f"({compacted.before_tokens} -> {compacted.after_tokens} tokens)"
                            ),
                            metrics={
                                "before_tokens": compacted.before_tokens,
                                "after_tokens": compacted.after_tokens,
                                "dropped_messages": compacted.dropped_messages,
                                "used_llm": compacted.used_llm,
                                "estimate_source": usage_est.source,
                                "anchored_prompt_tokens": usage_est.anchored_prompt_tokens,
                                "calibration_scale": token_tracker.calibration_scale,
                                "last_cache_hit_tokens": usage_est.last_cache_hit_tokens,
                            },
                        )
                    else:
                        finish_trace_span(
                            ctx.config,
                            compact_handle,
                            outcome="wasted",
                            summary="无可压缩历史消息，降级折叠旧工具输出",
                            pitfall_code="CONTEXT_OVERFLOW",
                            metrics={
                                "max_tokens": hard_compact_limit,
                                "estimated_tokens": usage_est.tokens,
                                "estimate_source": usage_est.source,
                                "calibration_scale": token_tracker.calibration_scale,
                            },
                        )
                    post_est = token_tracker.estimate(
                        working_messages, tools_tokens=base_tools_tokens
                    )
                    if post_est.tokens > hard_compact_limit:
                        working_messages = self._fold_old_tool_outputs(
                            working_messages,
                            max_tokens=hard_compact_limit,
                            keep_last=2,
                            calibration_scale=token_tracker.calibration_scale,
                            tools_tokens=base_tools_tokens,
                            observation_store=observation_store,
                        )
                        history_mutated_before_turn = True
                        token_tracker.invalidate_anchor()
            if ctx.on_step_start is not None:
                await ctx.on_step_start(step_idx, working_messages)

            step_profile = (
                profile_name_resolver(step_idx)
                if profile_name_resolver is not None
                else profile_name
            )
            budget_reason = _budget_rejection(step_profile)
            if budget_reason:
                return _budget_stop(budget_reason)
            completion_kwargs: Dict[str, Any] = {
                "profile_name": step_profile,
                "on_text_delta": _emit_delta,
            }
            if self._supports_search_status():
                completion_kwargs["on_search_status"] = _on_search_status
            if on_server_tool_event is not None and self._supports_server_events():
                completion_kwargs["on_server_tool_event"] = on_server_tool_event
            if on_reasoning_delta is not None and self._supports_reasoning_delta():
                completion_kwargs["on_reasoning_delta"] = on_reasoning_delta
            if thinking_effort is not None and self._supports_thinking_effort():
                completion_kwargs["thinking_effort"] = thinking_effort
            step_schema = schema
            if ctx.worker_mandate is not None and limit >= 12:
                remaining = max(0, limit - step_idx)
                search_calls = sum(
                    1
                    for st in trace_steps
                    if st.tool_name in ("web_search", "web_fetch")
                )
                if search_calls >= 4 and not collect_result_files(trace_steps):
                    if not convergence_nudged and (
                        search_calls >= 12
                        or step_idx >= max(8, int(limit * 0.65))
                        or remaining <= 6
                    ):
                        convergence_nudged = True
                        # Append as user <system-reminder> at the tail so static
                        # system/tools prefix KV-cache stays 100% intact.
                        working_messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "<system-reminder>\n"
                                    f"【阶段收敛提示】已累计执行 {search_calls} 次联网检索，"
                                    f"当前剩余约 {remaining + 1} 轮预算且工作区尚未落盘任何交付文件。"
                                    "请立即停止扩展检索，基于已获取的证据着手撰写并落盘全部目标文件；"
                                    "未核实的字段请明确标注「无法确认」，不要继续空转搜索。\n"
                                    "</system-reminder>"
                                ),
                            }
                        )
                    if search_calls >= 18 or remaining <= 3:
                        suppressed_tools.update(("web_search", "web_fetch"))
            # KV-Cache protection (Two-Tier Masking): keep `step_schema` intact
            # when a tool is first suppressed (zero Token-0 cache loss). Only if
            # the model ignores `BLOCKED_CONVERGENCE` and repeats calls (>=2x),
            # physically evict it from `step_schema` so weak fallback models
            # cannot burn 30 turns retrying a blocked tool.
            if schema_evicted_tools:
                filtered_schema = [
                    item
                    for item in step_schema
                    if (item.get("function") or {}).get("name") not in schema_evicted_tools
                ]
                if filtered_schema:
                    step_schema = filtered_schema

            # Text deltas are per-round; a previous round's leaked DSML must
            # never become this round's final answer.
            lease_check = getattr(ctx, "on_assert_execution_lease", None)
            if callable(lease_check) and not await lease_check():
                return ToolLoopResult(
                    final_text="",
                    trace_steps=trace_steps,
                    usages=usages,
                    stopped_reason="lease_lost",
                    called_tools=called_tools,
                    sources=[],
                    final_messages=[dict(m) for m in working_messages],
                )
            spoken_parts.clear()
            decision = await _analysis_preflight(ctx, step_schema) if step_idx == 1 else None
            if ctx.is_cancelled():
                raise asyncio.CancelledError("Turn cancelled during routing")
            res = decision or await _complete_model(
                working_messages, step_schema, completion_kwargs,
                summary=f"第 {step_idx} 步模型推理",
            )
            step_tools_tokens = (
                base_tools_tokens
                if step_schema is schema
                else estimate_tools_tokens(step_schema)
            )
            cache_drop = None if decision else token_tracker.observe_turn_usage(
                working_messages,
                tools_tokens=step_tools_tokens,
                usage=res.usage,
                history_mutated=history_mutated_before_turn,
            )
            if cache_drop is not None:
                logger.warning(
                    "Unexpected KV-cache miss spike at step=%d: prev=%.1f%% -> now=%.1f%% (prompt_tokens=%d)",
                    step_idx,
                    cache_drop["prev_cache_hit_ratio"] * 100.0,
                    cache_drop["cache_hit_ratio"] * 100.0,
                    cache_drop["prompt_tokens"],
                )
                drop_handle = ctx.start_trace_span(
                    component="cache_monitor",
                    summary="检测到非预期前缀缓存骤降",
                )
                finish_trace_span(
                    ctx.config,
                    drop_handle,
                    outcome="wasted",
                    summary=(
                        f"前缀缓存命中率骤降 "
                        f"{cache_drop['prev_cache_hit_ratio'] * 100:.0f}% -> "
                        f"{cache_drop['cache_hit_ratio'] * 100:.0f}%"
                    ),
                    pitfall_code="CACHE_MISS_SPIKE",
                    metrics=cache_drop,
                )
            ctx.parent_span_id = model_span_id
            usages.append(res.usage)
            ctx.usage_collector.append(res.usage)

            # R4 P0-1: Re-verify execution lease immediately after model response returns
            # (after honestly recording the already-sent request's usage) so a paused/stale
            # instance never executes tools or starts another round after losing ownership.
            if callable(lease_check) and not await lease_check():
                return ToolLoopResult(
                    final_text="",
                    trace_steps=trace_steps,
                    usages=usages,
                    stopped_reason="lease_lost",
                    called_tools=called_tools,
                    sources=[],
                    final_messages=[dict(m) for m in working_messages],
                )

            if not res.tool_calls:
                raw_text = str(res.content or "") or "".join(spoken_parts)
                cleaned_text, dsml_calls = parse_dsml_tool_calls(raw_text)
                if dsml_calls:
                    # Router-side parsing can miss a leaked block (e.g. the
                    # text only arrived through streaming deltas). Recover it
                    # here instead of writing markup into the final answer.
                    res.tool_calls = dsml_calls
                    res.content = cleaned_text
                    spoken_parts.clear()
                    if cleaned_text:
                        spoken_parts.append(cleaned_text)
                elif "<｜｜DSML" in raw_text:
                    parser_handle = ctx.start_trace_span(
                        component="tool_call_parser",
                        outcome="error",
                        summary="模型返回未解析 DSML 工具调用",
                        pitfall_code="TOOL_SCHEMA_ERROR",
                    )
                    finish_trace_span(
                        ctx.config, parser_handle,
                        outcome="error", summary="模型返回未解析 DSML 工具调用",
                        pitfall_code="TOOL_SCHEMA_ERROR", output_preview=raw_text,
                    )
                    raise LLMError(
                        "UNPARSED_DSML_TOOL_CALL",
                        "模型返回了未解析的工具调用标记（DSML），请重试。",
                    )
                else:
                    final_text = res.content or "".join(spoken_parts)
                    hook_bus = self._hook_bus_for(ctx)
                    stopping_fn = getattr(hook_bus, "stopping", None)
                    steer = None
                    if callable(stopping_fn) and int(getattr(ctx, "_plugin_steer_count", 0) or 0) < 1:
                        steer = await stopping_fn(
                            {"step": step_idx, "turn_id": ctx.turn_id, "session_id": ctx.session_id},
                            final_text,
                            turn_id=ctx.turn_id,
                            stage="turn",
                            scope=getattr(ctx, "plugin_scope", None),
                        )
                    if steer is not None and str(getattr(steer, "prompt", "") or "").strip():
                        working_messages.append({"role": "assistant", "content": final_text})
                        working_messages.append({
                            "role": "system",
                            "content": "[实时纠偏指令/steer] " + str(steer.prompt),
                        })
                        ctx._plugin_steer_count = int(getattr(ctx, "_plugin_steer_count", 0) or 0) + 1
                        step_idx += 1
                        continue
                    return ToolLoopResult(
                        final_text=final_text,
                        trace_steps=trace_steps,
                        usages=usages,
                        stopped_reason="completed",
                        called_tools=called_tools,
                        sources=list(res.annotations),
                        final_messages=[dict(m) for m in working_messages],
                    )

            # Foreground-to-worker escalation gate.
            # E3.3: In budget-aware mode (`escalate_budget_mode=True`), do NOT
            # forcibly escalate lightweight read-only / tool_expand steps after
            # 2 rounds; allow foreground completion up to the step budget, and
            # preserve structured evidence + completed write receipts (E3.4).
            should_escalate = False
            if (
                escalate_after_steps is not None
                and escalate_after_steps > 0
                and step_idx > escalate_after_steps
                and not any(tc.name in _DELEGATION_TOOL_NAMES for tc in res.tool_calls)
                and not any(name in _DELEGATION_TOOL_NAMES for name in called_tools)
            ):
                if not escalate_budget_mode:
                    should_escalate = True
                else:
                    # In budget-aware mode, never count pure meta-discovery
                    # (`tool_expand`) as a trigger to hand off; escalate once
                    # the foreground step budget is genuinely exhausted.
                    only_meta = all(tc.name == "tool_expand" for tc in res.tool_calls)
                    should_escalate = not only_meta

            if should_escalate:
                from brain.worker import _WRITE_TOOLS

                read_lines: List[str] = []
                write_receipts: List[str] = []
                for st in trace_steps:
                    preview = (st.output_preview or st.summary or "").strip().replace("\n", " ")[:220]
                    line = f"- 第 {st.step} 步 `{st.tool_name}` ({st.status}): {preview}"
                    tool_obj = registry.get(st.tool_name)
                    is_write = (
                        st.tool_name in _WRITE_TOOLS
                        or (tool_obj is not None and getattr(tool_obj, "default_risk", "safe") != "safe")
                    )
                    if is_write and st.status == "ok":
                        write_receipts.append(line)
                    else:
                        read_lines.append(line)

                obs_sections: List[str] = []
                if read_lines:
                    obs_sections.append("【已完成证据与观测】\n" + "\n".join(read_lines))
                if write_receipts:
                    obs_sections.append(
                        "【已完成写入回执（严禁重复执行或再次创建）】\n"
                        + "\n".join(write_receipts)
                    )
                next_tools = ", ".join(tc.name for tc in res.tool_calls[:4])
                remaining_budget = max(0, limit - step_idx + 1)
                obs_sections.append(
                    f"【待继续步骤与剩余预算】\n"
                    f"- 第 {step_idx} 步拟继续调用: {next_tools}\n"
                    f"- 前台已执行 {len(trace_steps)} 步，剩余步数预算参考: {remaining_budget}"
                )
                return ToolLoopResult(
                    final_text="",
                    trace_steps=trace_steps,
                    usages=usages,
                    stopped_reason="escalated",
                    called_tools=called_tools,
                    sources=list(res.annotations),
                    escalation_context="\n\n".join(obs_sections),
                    final_messages=[dict(m) for m in working_messages],
                )

            assistant_message: Dict[str, Any] = {
                "role": "assistant",
                "content": res.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": tc.arguments_json or "{}",
                        },
                        **(
                            {"thought_signature": tc.thought_signature}
                            if tc.thought_signature
                            else {}
                        ),
                    }
                    for tc in res.tool_calls
                ],
            }
            # DeepSeek requires the full reasoning_content of every tool-using
            # round to be passed back; omitting it returns HTTP 400.
            if res.reasoning_content:
                assistant_message["reasoning_content"] = res.reasoning_content
            if res.server_tool_calls:
                assistant_message["server_tool_calls"] = res.server_tool_calls
            working_messages.append(assistant_message)

            if res.tool_calls and all(
                tc.name in _META_TOOL_NAMES for tc in res.tool_calls
            ):
                if meta_exemptions < _META_ROUND_EXEMPTION_LIMIT:
                    # This round only maintained bookkeeping; do not charge it
                    # against the real execution budget.
                    limit += 1
                    meta_exemptions += 1

            raw_parallel_groups = self._parallel_group_indices(
                res.tool_calls, registry, ctx
            )
            parallel_groups: Dict[int, List[int]] = {}
            for start_idx, grp in raw_parallel_groups.items():
                allowed_grp = [
                    idx for idx in grp if res.tool_calls[idx].name not in suppressed_tools
                ]
                if len(allowed_grp) >= 2:
                    parallel_groups[allowed_grp[0]] = allowed_grp
            parallel_call_indices = {idx for group in parallel_groups.values() for idx in group}
            parallel_results: Dict[int, tuple[ToolResult, int]] = {}
            dispatch_notice = ""
            steered_messages: List[str] = []
            round_suppressed_violations: set[str] = set()
            forced_convergence_reminder = ""
            for call_idx, tc in enumerate(res.tool_calls):
                if ctx.is_cancelled():
                    raise asyncio.CancelledError("Turn cancelled during tool dispatch")
                if tc.name in suppressed_tools and call_idx not in parallel_results:
                    # One violation per tool per model round: several parallel calls
                    # to the same tool are a single decision, not N attempts to
                    # ignore the block (counted one-by-one they tripped the breaker
                    # on the first stubborn round).
                    if tc.name not in round_suppressed_violations:
                        round_suppressed_violations.add(tc.name)
                        suppressed_violation_counts[tc.name] = (
                            suppressed_violation_counts.get(tc.name, 0) + 1
                        )
                        if suppressed_violation_counts[tc.name] >= 2:
                            schema_evicted_tools.add(tc.name)
                    suppress_msg = (
                        f"BLOCKED_CONVERGENCE: 工具 `{tc.name}` 已在本任务收敛阶段暂停调用"
                        "（避免重复空转）。请直接基于已获取的证据与 obs_id 归档完成目标文件落盘与最终汇报。"
                    )
                    called_tools.append(tc.name)
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx,
                            tool_name=tc.name,
                            arguments=tc.parsed_arguments(),
                            risk_level="blocked",
                            status="blocked",
                            summary=f"收敛保护拦截 {tc.name}",
                            output_preview=suppress_msg[:300],
                        )
                    )
                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": suppress_msg,
                        }
                    )
                    suppressed_handle = ctx.start_trace_span(
                        component=f"tool:{tc.name}",
                        summary=f"收敛保护拦截 {tc.name}",
                        output_preview=suppress_msg,
                    )
                    finish_trace_span(
                        ctx.config,
                        suppressed_handle,
                        outcome="blocked",
                        summary=f"收敛保护拦截 {tc.name}",
                        output_preview=suppress_msg,
                        pitfall_code="LOOP_REPEAT",
                    )
                    if (
                        sum(suppressed_violation_counts.values()) >= 4
                        and not convergence_forced
                    ):
                        # Converge instead of hard-failing: a deep-research task
                        # that ignored the convergence nudge still has evidence and
                        # partial deliverables. Lock every suppressed tool out of
                        # the schema and tell the model to write up what it has.
                        convergence_forced = True
                        logger.warning(
                            "Convergence breaker: evicting suppressed tools and forcing delivery: %s",
                            suppressed_violation_counts,
                        )
                        schema_evicted_tools.update(suppressed_tools)
                        forced_convergence_reminder = (
                            "<system-reminder>\n"
                            "【收敛熔断】检索/抓取工具已暂停但仍在被调用，系统已锁定并移除这些工具。"
                            "请立即停止检索与抓取，基于已收集的证据与 obs_id 归档，"
                            "调用文件写入工具（如 doc_generate / shell_exec）落盘全部目标文件，"
                            "或直接向用户输出最终结论；无法核实的内容请明确标注「无法确认」。\n"
                            "</system-reminder>"
                        )
                    continue
                if (circuit_broken or steered_messages) and call_idx not in parallel_results:
                    skip_reason = (
                        "SKIPPED: 收到实时纠偏指令（Steer），跳过本轮后续工具调用。"
                        if steered_messages
                        else "SKIPPED: 同一轮后续工具调用因熔断未执行。"
                    )
                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": skip_reason,
                        }
                    )
                    skipped_handle = ctx.start_trace_span(
                        component=f"tool:{tc.name}",
                        summary="本轮后续工具调用已跳过",
                        output_preview=skip_reason,
                    )
                    finish_trace_span(
                        ctx.config, skipped_handle,
                        outcome="wasted", summary="本轮后续工具调用已跳过",
                        output_preview=skip_reason,
                        pitfall_code="DETOUR_WASTE" if steered_messages else "LOOP_REPEAT",
                    )
                    continue

                called_tools.append(tc.name)
                if call_idx in parallel_groups:
                    parallel_results.update(
                        await self._run_parallel_group(
                            group=parallel_groups[call_idx], calls=res.tool_calls,
                            registry=registry, ctx=ctx, step_idx=step_idx,
                            limit=limit, parent_span_id=model_span_id,
                        )
                    )
                outcome = parallel_results.pop(call_idx, None)
                if outcome is None:
                    outcome = await self._execute_call(
                        tc, registry=registry, ctx=ctx, step_idx=step_idx,
                        limit=limit, parent_span_id=model_span_id, observe=False,
                    )
                result = outcome.result
                args = outcome.plan.arguments
                tool = outcome.plan.tool
                risk = outcome.plan.risk
                error_key = outcome.error_key
                elapsed_ms = outcome.elapsed_ms
                # Tools may run their own budgeted Critic/Decision calls. Fold
                # those newly recorded usages into this loop's result so the
                # Worker usage ledger persists them as well as enforcing budget.
                known_usage_ids = {id(usage) for usage in usages}
                usages.extend(
                    usage for usage in ctx.usage_collector
                    if id(usage) not in known_usage_ids
                )
                error_key = _error_key(tc.name, args)
                if result.ok:
                    _reset_tool_errors(tc.name)
                else:
                    _record_error(error_key)

                await ctx.emit_status(
                    "completed" if result.ok else "error",
                    tc.name,
                    result.summary or f"{tc.name} 完成",
                    step_idx,
                    limit,
                )
                result_meta = result.metadata if isinstance(result.metadata, dict) else {}
                if (tc.name == "task_dispatch" and len(res.tool_calls) == 1
                        and ctx.worker_mandate is None):
                    receipt = result_meta.get("task_id")
                    if result.ok and receipt and result_meta.get("dispatch_kind") in ("new_subtask", "turn_handoff"):
                        helper = result_meta.get("consultant")
                        note = "已安排另一位助手独立复核，主责助手将汇总结果。" if helper else ""
                        if result_meta.get("subtask_count"):
                            note = f"已拆成 {result_meta['subtask_count']} 项，将并行处理、交叉复核后汇总。"
                        dispatch_notice = f"已交给后台处理（任务 `{receipt}`）。{note}完成后会通知你。"
                    elif result_meta.get("error_kind") == "dispatch_unconfirmed":
                        dispatch_notice = result.output
                    elif result.status in ("denied", "cancelled"):
                        dispatch_notice = "本轮未派发后台任务，审批未通过或已超时。"
                self._finish_tool(ctx, outcome.plan.handle, result, elapsed_ms=elapsed_ms,
                                  pitfall=outcome.plan.pitfall or (
                                      "LOOP_REPEAT" if not result.ok and _error_count(error_key) >= 2 else None))
                outcome.trace_step.elapsed_ms = elapsed_ms
                trace_steps.append(outcome.trace_step)
                dup_ref = (
                    observation_store.find_duplicate(tc.name, result.output)
                    if (observation_store is not None and result.ok)
                    else None
                )
                if dup_ref is not None:
                    tool_output = observation_store.format_duplicate_ref(
                        dup_ref, tc.name
                    )
                elif (
                    observation_store is not None
                    and result.ok
                    and observation_store.should_externalize(tc.name, result.output)
                ):
                    obs_ref = observation_store.store(
                        tc.name,
                        result.output,
                        summary=result.summary,
                    )
                    tool_output = observation_store.format_stub(obs_ref, result.output)
                elif (
                    observation_store is not None
                    and result.ok
                    and observation_store.should_archive_inline_reference(tc.name, result.output)
                ):
                    obs_ref = observation_store.store(
                        tc.name,
                        result.output,
                        summary=result.summary,
                    )
                    tool_output = observation_store.format_inline_with_ref(obs_ref, result.output)
                else:
                    tool_output = truncate_head_tail(
                        result.output,
                        max_chars=24000,
                        notice="单次工具输出超过 24K 字符安全上限已做保护性省略",
                    )
                repeat_ok_count = 0
                if (
                    result.ok
                    and getattr(tool, "concurrency_safe", False)
                    and tc.name not in _META_TOOL_NAMES
                    and tc.name != "ask_user"
                ):
                    out_digest = hashlib.sha1(
                        (result.output or "").encode("utf-8", errors="ignore")
                    ).hexdigest()[:16]
                    ok_sig = f"{error_key}:{out_digest}"
                    repeat_ok_count = identical_ok_counts.get(ok_sig, 0) + 1
                    identical_ok_counts[ok_sig] = repeat_ok_count
                    if repeat_ok_count == 2:
                        tool_output += (
                            "\n\n[系统提示] 本次工具调用与先前完全相同的参数返回了完全一致的结果。"
                            "请勿继续重复同一查询，立即基于已有信息推进下一步或输出最终结论。"
                        )
                working_messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "content": tool_output}
                )
                if ctx.on_step_complete is not None:
                    await ctx.on_step_complete(step_idx, trace_steps[-1])
                await self._observe_result(ctx, outcome.plan, result, outcome.trace_step)
                drain = getattr(self._hook_bus_for(ctx), "drain_result_observations", None)
                if callable(drain):
                    try:
                        drained = drain(max_items=None)
                        if inspect.isawaitable(drained):
                            await drained
                    except Exception:
                        logger.debug("Could not drain result observations", exc_info=True)
                if _error_count(error_key) >= 2:
                    logger.warning(
                        "Circuit breaker tripped for tool=%s after 2 repeated failed calls",
                        tc.name,
                    )
                    circuit_broken = True
                    circuit_break_reason = "repeated_error"
                    stopped_reason = "circuit_breaker"
                elif repeat_ok_count >= 3:
                    if (
                        ctx.worker_mandate is not None
                        and getattr(tool, "concurrency_safe", False)
                        and not collect_result_files(trace_steps)
                    ):
                        logger.warning(
                            "Loop breaker suppressed read-only tool=%s after %d identical calls; forcing deliverable write phase",
                            tc.name,
                            repeat_ok_count,
                        )
                        suppressed_tools.add(tc.name)
                        working_messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "<system-reminder>\n"
                                    f"【只读止损】只读工具 `{tc.name}` 已连续 {repeat_ok_count} 次返回相同结果，"
                                    "本任务已自动锁定该工具。请立即停止重复读取/检索，"
                                    "直接调用文件写入工具（如 doc_generate / shell_exec）把已收集的研究成果与全部目标文件落盘！\n"
                                    "</system-reminder>"
                                ),
                            }
                        )
                    else:
                        logger.warning(
                            "Loop breaker tripped for tool=%s after %d identical no-progress calls",
                            tc.name,
                            repeat_ok_count,
                        )
                        circuit_broken = True
                        circuit_break_reason = "repeated_noop"
                        stopped_reason = "circuit_breaker"
                if not circuit_broken and ctx.pop_steer_messages is not None:
                    incoming_steers = [str(s).strip() for s in (ctx.pop_steer_messages() or []) if str(s).strip()]
                    if incoming_steers:
                        steered_messages.extend(incoming_steers)

            if forced_convergence_reminder:
                working_messages.append(
                    {"role": "user", "content": forced_convergence_reminder}
                )

            if any(tc.name == "tool_expand" for tc in res.tool_calls):
                fresh_schema = _resolve_active_schema() if tools_schema is None else registry.to_openai_tools()
                if tools_schema is None:
                    schema = fresh_schema
                else:
                    existing_names = {
                        str((item.get("function") or {}).get("name") or "")
                        for item in schema
                    }
                    schema = [
                        *schema,
                        *[
                            item for item in fresh_schema
                            if str((item.get("function") or {}).get("name") or "") not in existing_names
                        ],
                    ]
                ctx.expanded_tool_names = [
                    tool.name for tool in registry.list_active_tools()
                ]
                base_tools_tokens = estimate_tools_tokens(schema)
            if steered_messages:
                working_messages.append(
                    {
                        "role": "system",
                        "content": "[实时纠偏指令/steer] " + "\n".join(steered_messages),
                    }
                )
            if circuit_broken:
                break
            if on_checkpoint is not None and not ctx.is_cancelled():
                await on_checkpoint(step_idx + 1, working_messages)
            # A single accepted dispatch already has a server-authored answer.
            # Preserve steering and multi-tool requests; never recompute the
            # background result in a second foreground model call.
            if dispatch_notice and not steered_messages and not ctx.is_cancelled():
                await _emit_delta(("\n\n" if spoken_parts else "") + dispatch_notice)
                return ToolLoopResult(
                    final_text="".join(spoken_parts), trace_steps=trace_steps,
                    usages=usages, called_tools=called_tools, sources=list(res.annotations),
                    final_messages=[*working_messages, {"role": "assistant", "content": dispatch_notice}],
                )
            if step_idx >= limit:
                stopped_reason = "max_steps"
                cap_handle = ctx.start_trace_span(
                    component="watchdog",
                    summary="任务触顶最大执行步数",
                    pitfall_code="DETOUR_WASTE",
                )
                finish_trace_span(
                    ctx.config, cap_handle, outcome="wasted",
                    summary="任务触顶最大执行步数", pitfall_code="DETOUR_WASTE",
                    metrics={"max_steps": limit},
                )
            step_idx += 1

        # Produce a final natural-language wrap-up without tools when cap/circuit breaker stops the loop
        ctx.parent_span_id = base_parent_span_id
        if not ctx.is_cancelled():
            effective_limit = max(1, limit - meta_exemptions)
            guard_note = (
                (
                    "检测到连续多次重复调用同一工具且返回完全相同的结果，已自动止损停止空转。"
                    "请基于目前已经拿到的信息向用户汇总当前进展与最终结论，不要继续调用工具。"
                    if circuit_break_reason == "repeated_noop"
                    else "同一工具调用重复失败两次，已自动止损停止重试。请向用户如实说明当前结果与遇到的问题，不要继续调用工具。"
                )
                if stopped_reason == "circuit_breaker"
                else (
                    f"已达到单轮有效执行步数上限（{effective_limit} 步；"
                    "计划更新不计入）。请基于目前已经拿到的信息"
                    "向用户汇总当前进展与结果。"
                )
            )
            guard_note += "\n\n" + describe_deliverable_disk_state(trace_steps)
            wrap_messages = working_messages + [{"role": "system", "content": guard_note}]
            if hard_compact_limit is not None:
                wrap_est = token_tracker.estimate(wrap_messages, tools_tokens=0)
                if wrap_est.tokens > hard_compact_limit:
                    overflow_handle = ctx.start_trace_span(
                        component="context_fold", summary="收尾上下文折叠或截断",
                        pitfall_code="CONTEXT_OVERFLOW",
                    )
                    finish_trace_span(
                        ctx.config, overflow_handle, outcome="wasted",
                        summary="收尾上下文折叠或截断", pitfall_code="CONTEXT_OVERFLOW",
                        metrics={
                            "max_tokens": hard_compact_limit,
                            "estimated_tokens": wrap_est.tokens,
                            "estimate_source": wrap_est.source,
                            "calibration_scale": token_tracker.calibration_scale,
                        },
                    )
                wrap_messages = self._fold_old_tool_outputs(
                    wrap_messages,
                    max_tokens=hard_compact_limit,
                    keep_last=2,
                    calibration_scale=token_tracker.calibration_scale,
                    tools_tokens=0,
                    observation_store=observation_store,
                )
                wrap_messages = self._truncate_tool_outputs_to_fit(
                    wrap_messages,
                    max_tokens=hard_compact_limit,
                    calibration_scale=token_tracker.calibration_scale,
                )
            spoken_parts.clear()
            wrap_kwargs: Dict[str, Any] = {
                "profile_name": profile_name,
                "on_text_delta": _emit_delta,
            }
            budget_reason = _budget_rejection(profile_name)
            if budget_reason:
                return _budget_stop(budget_reason)
            if self._supports_search_status():
                wrap_kwargs["on_search_status"] = _on_search_status
            if on_server_tool_event is not None and self._supports_server_events():
                wrap_kwargs["on_server_tool_event"] = on_server_tool_event
            if thinking_effort is not None and self._supports_thinking_effort():
                wrap_kwargs["thinking_effort"] = thinking_effort
            final_res = await _complete_model(
                wrap_messages, [], wrap_kwargs,
                summary="收尾模型调用", component="model_turn_wrapup",
            )
            usages.append(final_res.usage)
            ctx.usage_collector.append(final_res.usage)
            final_sources = list(final_res.annotations)
            wrap_text = str(final_res.content or "") or "".join(spoken_parts)
            cleaned_wrap, stray_calls = parse_dsml_tool_calls(wrap_text)
            if stray_calls and not cleaned_wrap.strip():
                # The model still wants to call a tool at the step cap. Retry
                # once with an explicit text-only instruction; otherwise the
                # user would receive markup or a useless placeholder.
                retry_messages = wrap_messages + [
                    {
                        "role": "user",
                        "content": (
                            "不要再调用任何工具，也不要输出工具调用标记或 DSML。"
                            "请直接基于已经拿到的工具结果，用中文输出最终交付内容；"
                            "拿不到的信息如实说明缺失。"
                        ),
                    }
                ]
                spoken_parts.clear()
                budget_reason = _budget_rejection(profile_name)
                if budget_reason:
                    return _budget_stop(budget_reason)
                retry_res = await _complete_model(
                    retry_messages, [], wrap_kwargs,
                    summary="收尾模型重试", component="model_turn_wrapup",
                )
                usages.append(retry_res.usage)
                ctx.usage_collector.append(retry_res.usage)
                retry_text = str(retry_res.content or "") or "".join(spoken_parts)
                cleaned_retry, retry_stray = parse_dsml_tool_calls(retry_text)
                if retry_stray:
                    cleaned_retry = ""
                if "<｜｜DSML" in cleaned_retry:
                    cleaned_retry = ""
                wrap_text = cleaned_retry.strip() or "任务已收尾，但上游连续返回无法解析的工具调用；请重试。"
            elif stray_calls:
                wrap_text = cleaned_wrap
            elif "<｜｜DSML" in wrap_text:
                wrap_text = "任务已收尾，但上游返回了无法解析的工具调用；请重试。"

        return ToolLoopResult(
            final_text=(wrap_text if not ctx.is_cancelled() else "".join(spoken_parts)),
            trace_steps=trace_steps,
            usages=usages,
            stopped_reason=stopped_reason,
            called_tools=called_tools,
            sources=final_sources,
            final_messages=[dict(m) for m in working_messages],
        )

    @staticmethod
    def _freeze(value: Any) -> Any:
        if isinstance(value, dict):
            return MappingProxyType({str(k): ToolExecutor._freeze(v) for k, v in value.items()})
        if isinstance(value, list):
            return tuple(ToolExecutor._freeze(v) for v in value)
        if isinstance(value, set):
            return frozenset(ToolExecutor._freeze(v) for v in value)
        return value

    @staticmethod
    def _thaw(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: ToolExecutor._thaw(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [ToolExecutor._thaw(v) for v in value]
        return value

    @staticmethod
    def _digest(tool_name: str, arguments: Dict[str, Any]) -> str:
        raw = json.dumps({"tool": tool_name, "arguments": arguments}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _error_key(tool_name: str, arguments: Dict[str, Any]) -> str:
        return ToolExecutor._digest(tool_name, arguments)

    def _hook_bus_for(self, ctx: ToolExecutionContext) -> Any:
        return (getattr(ctx, "plugin_hook_bus", None)
                or getattr(getattr(ctx, "plugin_kernel", None), "hook_bus", None)
                or self.hook_bus)

    @staticmethod
    def _plugin_identity(tool: Any) -> tuple[str, str, Any]:
        attrs = ("plugin_effect", "plugin_permissions", "plugin_id", "generation_hash", "config_epoch")
        if not any(hasattr(tool, attr) for attr in attrs):
            return "", "", 0
        return (str(getattr(tool, "plugin_id", "") or ""),
                str(getattr(tool, "generation_hash", "") or ""),
                getattr(tool, "config_epoch", 0))

    @staticmethod
    def _hook_value(result: Any, name: str, default: Any = None) -> Any:
        if isinstance(result, dict):
            return result.get(name, default)
        return getattr(result, name, default)

    async def _hook(self, bus: Any, point: str, *args: Any, scope: Any = None, **kwargs: Any) -> Any:
        if bus is None:
            return None
        fn = getattr(bus, point, None)
        if not callable(fn):
            return None
        try:
            value = fn(*args, scope=scope, **kwargs)
            if inspect.isawaitable(value):
                value = await value
            return value
        except TypeError:
            # Older/test buses may not accept scope. Do not retry arbitrary
            # handler TypeErrors: only adapt the bus call signature.
            try:
                sig = inspect.signature(fn)
            except (TypeError, ValueError):
                raise
            if "scope" not in sig.parameters and not any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                value = fn(*args, **kwargs)
                return await value if inspect.isawaitable(value) else value
            raise

    async def _preflight_call(
        self, tc: Any, registry: ToolRegistry, ctx: ToolExecutionContext,
        step_idx: int, limit: int, parent_span_id: str = "", run_pre_hook: bool = False,
    ) -> "_CallPlan":
        name = str(tc.name)
        try:
            parsed = json.loads(tc.arguments_json) if str(tc.arguments_json or "").strip() else {}
        except (TypeError, ValueError):
            parsed = None
        arguments = parsed if isinstance(parsed, dict) else {}
        tool = registry.get(name)
        handle = ctx.start_trace_span(
            component=f"tool:{name}", parent_span_id=parent_span_id or ctx.parent_span_id,
            summary=f"工具调用 {name}", input_preview=tc.arguments_json,
        )
        plan = _CallPlan(tc=tc, tool=tool, arguments=arguments, handle=handle,
                         digest=self._digest(name, arguments), plugin_id="",
                         generation_hash="", config_epoch=0, scope=None,
                         exec_meta={"tool_call_id": tc.id, "argument_digest": self._digest(name, arguments),
                                    "step": step_idx})
        if not isinstance(parsed, dict):
            return self._block_plan(plan, "Error: invalid JSON arguments for tool '%s'." % name,
                                    "工具参数不是合法 JSON 对象", "TOOL_SCHEMA_ERROR", "error")
        if tool is None:
            return self._block_plan(plan, f"Error: tool '{name}' is not registered.",
                                    "未注册工具", "TOOL_SCHEMA_ERROR", "error")
        # Validate against the exact schema exposed to the model. Native schemas
        # remain backwards-compatible; plugins use strict fail-closed validation.
        try:
            from jsonschema import Draft202012Validator
            Draft202012Validator(tool.parameters_schema).validate(arguments)
        except ImportError:
            if plan.plugin_id:
                return self._block_plan(plan, "BLOCKED: JSON Schema validator unavailable.",
                                        "Schema 校验不可用", "TOOL_SCHEMA_ERROR", "blocked")
        except Exception as exc:
            return self._block_plan(plan, f"Error: invalid arguments for tool '{name}': {exc}",
                                    "工具参数未通过 JSON Schema 校验", "TOOL_SCHEMA_ERROR", "error")

        if ctx.allowed_tools is not None and name not in ctx.allowed_tools:
            return self._block_plan(plan, f"BLOCKED: 工具 `{name}` 不在当前 allowed_tools 白名单内。",
                                    "超出 allowed_tools 白名单", "PATH_MANDATE_VIOLATION", "blocked")
        if ctx.worker_mandate is not None:
            from brain.worker import validate_tool_allowed
            reason = validate_tool_allowed(tool_name=name, arguments=arguments,
                                           mandate=ctx.worker_mandate,
                                           allowed_tools=ctx.allowed_tools, tool=tool)
            if reason:
                return self._block_plan(plan, f"BLOCKED: {reason}", "超出 Worker mandate",
                                        "PATH_MANDATE_VIOLATION", "blocked")

        plan.plugin_id, plan.generation_hash, plan.config_epoch = self._plugin_identity(tool)
        if plan.plugin_id or hasattr(tool, "plugin_effect"):
            from brain.plugins.effects import authorize_tool_effect
            policies = [p for p in (ctx.worker_mandate, getattr(ctx, "event_mandate_policy", None),
                                    getattr(ctx, "session_policy", None)) if p is not None]
            if not policies:
                # An absent mandate is not an implicit grant for plugin effects.
                policies = [getattr(ctx, "worker_mandate", None)]
            decision = authorize_tool_effect(
                getattr(tool, "plugin_effect", {}),
                parameters_schema=tool.parameters_schema, arguments=arguments,
                policies=[p for p in policies if p is not None],
                permissions=getattr(tool, "plugin_permissions", None),
                path_variables=getattr(tool, "plugin_path_variables", None),
            )
            if not decision.allowed:
                return self._block_plan(plan, "BLOCKED: " + "; ".join(decision.reasons),
                                        "插件 ToolEffect 权限交集拒绝", "PATH_MANDATE_VIOLATION", "blocked")
            plan.exec_meta["effect_decision"] = decision

        if ctx.tool_argument_narrowing:
            from brain.skills.profile_merge import check_argument_narrowing
            reason = check_argument_narrowing(name, arguments, ctx.tool_argument_narrowing)
            if reason:
                return self._block_plan(plan, f"BLOCKED: {reason}", "超出 WorkerProfile 参数收窄",
                                        "PATH_MANDATE_VIOLATION", "blocked")
        try:
            risk = tool.classify_risk(arguments)
        except Exception as exc:
            return self._block_plan(plan, f"BLOCKED: risk classification failed: {exc}",
                                    "风险分类失败", "SAFETY_BLOCKED", "blocked")
        plan.risk = risk
        plan.frozen_args = self._freeze(arguments)
        plan.exec_meta.update({"risk_level": risk, "plugin_id": plan.plugin_id,
                               "generation_hash": plan.generation_hash,
                               "config_epoch": plan.config_epoch})
        plan.scope = getattr(ctx, "plugin_scope", None) or getattr(ctx, "scoped_plugin_view", None)
        if plan.scope is not None and plan.plugin_id:
            plan.exec_meta["plugin_scope"] = plan.scope
        if risk == "blocked":
            return self._block_plan(plan, "BLOCKED: 该命令或操作命中系统安全红线，已被硬拦截拒绝执行。",
                                    "命中安全红线已拦截", "SAFETY_BLOCKED", "blocked")
        if (name == "shell_exec" and ctx.worker_mandate is not None
                and ctx.worker_mandate.shell_policy == "safe_only" and risk != "safe"):
            return self._block_plan(plan, "BLOCKED: shell_policy=safe_only 仅允许免确认的只读安全命令。",
                                    "shell safe_only 硬门控", "SAFETY_BLOCKED", "blocked")
        internal_doc = (name == "doc_generate" and ctx.worker_mandate is not None
                        and ctx.worker_mandate.surface_write_policy == "direct"
                        and not str(ctx.worker_mandate.origin or "").startswith("event_trigger")
                        and not str(arguments.get("output_path") or "").strip())
        if risk == "confirm" and (
            (ctx.worker_mandate is not None and ctx.worker_mandate.origin == "explicit_user"
             and name in _MANDATE_COVERED_WRITE_TOOLS and ctx.worker_mandate.writable_paths)
            or internal_doc
        ):
            plan.risk = "safe"
        permission = ctx.tool_permission(name, plan.risk)
        plan.exec_meta["permission_decision"] = permission
        if permission == "block":
            return self._block_plan(plan, "BLOCKED: 当前 Agent 权限模式不允许执行该操作。",
                                    "Agent 权限模式阻断", "SAFETY_BLOCKED", "blocked")
        is_event = bool(ctx.worker_mandate is not None
                        and str(ctx.worker_mandate.origin or "").startswith("event_trigger"))
        plan.approval_scope = None if is_event else tool.approval_scope_key(arguments)
        plan.needs_approval = bool(plan.risk == "confirm" and permission == "confirm"
                                   and not (plan.approval_scope and ctx.is_session_approved(plan.approval_scope)))
        plan.ask_user = name == "ask_user" and getattr(ctx, "_on_ask_user", None) is not None
        if run_pre_hook and not plan.pending_result:
            plan.pre_decision = await self._hook(self._hook_bus_for(ctx), "pre_execute",
                                                 name, plan.frozen_args, plan.risk,
                                                 plan.exec_meta, scope=plan.scope)
            plan.pre_done = True
            action = str(self._hook_value(plan.pre_decision, "decision", self._hook_value(plan.pre_decision, "kind", self._hook_value(plan.pre_decision, "action", ""))) or "").lower()
            pre_type = type(plan.pre_decision).__name__.lower()
            if "ask" in pre_type:
                action = "ask"
            elif "deny" in pre_type:
                action = "deny"
            elif "cancel" in pre_type:
                action = "cancel"
            if action in ("pretoolask", "ask", "pre_tool_ask"):
                plan.needs_approval = True
            elif action in ("deny", "pretooldeny", "pre_tool_deny", "block", "cancel"):
                reason = str(self._hook_value(plan.pre_decision, "reason", "插件拒绝执行"))
                plan.pending_result = ToolResult(ok=False, output=f"BLOCKED: {reason}",
                                                 summary="pre_execute 拒绝", status="blocked")
                plan.pitfall = "PLUGIN_PRE_EXECUTE_DENIED"
            elif plan.pre_decision is not None and not action:
                plan.pending_result = ToolResult(ok=False, output="BLOCKED: pre_execute 返回了无效决策。",
                                                 summary="pre_execute 决策无效", status="blocked")
                plan.pitfall = "PLUGIN_PRE_EXECUTE_DENIED"
        return plan

    def _block_plan(self, plan: "_CallPlan", output: str, summary: str,
                    pitfall: str, status: str) -> "_CallPlan":
        plan.pending_result = ToolResult(ok=False, output=output, summary=summary, status=status)
        plan.pitfall = pitfall
        return plan

    async def _execute_call(
        self, tc: Any, *, registry: ToolRegistry, ctx: ToolExecutionContext,
        step_idx: int, limit: int, parent_span_id: str = "", observe: bool = True,
    ) -> "_CallOutcome":
        plan = await self._preflight_call(tc, registry=registry, ctx=ctx, step_idx=step_idx,
                                         limit=limit, parent_span_id=parent_span_id)
        return await self._execute_plan(plan, registry=registry, ctx=ctx,
                                        step_idx=step_idx, limit=limit, observe=observe)

    async def execute_tool_call(
        self, tc: Any, *, registry: ToolRegistry, ctx: ToolExecutionContext,
        step_idx: int = 1, limit: int = 1, parent_span_id: str = "",
    ) -> ToolResult:
        """Public single-call entry point for subagent, batch and PTC callers.

        Model-loop policy (fan-out, circuit breaking, escalation and checkpoint
        budgeting) deliberately remains in ``run``; this primitive owns exactly
        one tool call and its common finalizer.
        """
        outcome = await self._execute_call(
            tc, registry=registry, ctx=ctx, step_idx=step_idx, limit=limit,
            parent_span_id=parent_span_id, observe=True,
        )
        drain = getattr(self._hook_bus_for(ctx), "drain_result_observations", None)
        if callable(drain):
            try:
                drained = drain(max_items=None)
                if inspect.isawaitable(drained):
                    await drained
            except Exception:
                logger.debug("Could not drain result observations", exc_info=True)
        return outcome.result

    async def _execute_plan(
        self, plan: "_CallPlan", *, registry: ToolRegistry, ctx: ToolExecutionContext,
        step_idx: int, limit: int, observe: bool = False,
    ) -> "_CallOutcome":
        tool = plan.tool
        name = plan.tool_name
        result = plan.pending_result
        started = time.perf_counter()
        cached = False
        cacheable = False
        cache_kwargs: Dict[str, Any] = {}
        try:
            if ctx.is_cancelled():
                raise asyncio.CancelledError("Turn cancelled before tool execution")
            if result is None:
                bus = self._hook_bus_for(ctx)
                pre = plan.pre_decision if plan.pre_done else await self._hook(bus, "pre_execute", name, plan.frozen_args,
                                       plan.risk, plan.exec_meta, scope=plan.scope)
                action = str(self._hook_value(pre, "decision", self._hook_value(pre, "kind", self._hook_value(pre, "action", ""))) or "").lower()
                pre_type = type(pre).__name__.lower()
                if "ask" in pre_type:
                    action = "ask"
                elif "deny" in pre_type:
                    action = "deny"
                elif "cancel" in pre_type:
                    action = "cancel"
                if action in ("pretoolask", "ask", "pre_tool_ask"):
                    plan.needs_approval = True
                elif action in ("deny", "pretooldeny", "pre_tool_deny", "block", "cancel"):
                    result = ToolResult(ok=False, output="BLOCKED: " + str(self._hook_value(pre, "reason", "插件拒绝执行")),
                                        summary="pre_execute 拒绝", status="blocked")
                    plan.pitfall = str(self._hook_value(pre, "pitfall_code", "PLUGIN_PRE_EXECUTE_DENIED") or "PLUGIN_PRE_EXECUTE_DENIED")
                elif pre is not None and not action:
                    # Malformed safety-hook results fail closed.
                    result = ToolResult(ok=False, output="BLOCKED: pre_execute 返回了无效决策。",
                                        summary="pre_execute 决策无效", status="blocked")
                    plan.pitfall = "PLUGIN_PRE_EXECUTE_DENIED"

                if result is None and plan.needs_approval:
                    is_event = bool(ctx.worker_mandate is not None
                                    and str(ctx.worker_mandate.origin or "").startswith("event_trigger"))
                    max_approvals = int(getattr(ctx.worker_mandate, "max_approval_requests", 10)) if ctx.worker_mandate else 10
                    if is_event and getattr(ctx, "_phase2_approval_count", 0) >= max_approvals:
                        result = ToolResult(ok=False, output="DENIED: 事件触发任务已达审批上限。",
                                            summary="超出事件审批请求上限", status="denied")
                        plan.pitfall = "APPROVAL_DENIED"
                    else:
                        if not hasattr(ctx, "_phase2_approval_count"):
                            ctx._phase2_approval_count = 0
                        ctx._phase2_approval_count += 1
                        summary = tool.format_approval_summary(plan.arguments)
                        await ctx.emit_status("running", name, f"等待确认：{summary}", step_idx, limit)
                        approved, remember = await ctx.request_approval(
                            tool_name=name, risk_level=plan.risk, summary=summary,
                            details={**tool.format_approval_details(plan.arguments),
                                     "argument_digest": plan.digest},
                        )
                        if is_event:
                            remember = False
                        if ctx.is_cancelled():
                            raise asyncio.CancelledError("Turn cancelled during approval wait")
                        _post_approval_lease = getattr(ctx, "on_assert_execution_lease", None)
                        if callable(_post_approval_lease) and not await _post_approval_lease():
                            raise asyncio.CancelledError("Execution lease lost during approval wait")
                        if approved and remember and plan.approval_scope:
                            ctx.mark_session_approved(plan.approval_scope)
                        if not approved:
                            result = ToolResult(ok=False, output="DENIED: 用户拒绝或审批超时，未执行该操作。",
                                                summary="用户拒绝或超时", status="denied")
                            plan.pitfall = "APPROVAL_DENIED"

                if result is None:
                    denial = await self._hook(bus, "guard", name, plan.frozen_args,
                                              plan.exec_meta, scope=plan.scope)
                    if denial is not None:
                        result = ToolResult(ok=False, output="BLOCKED: " + str(self._hook_value(denial, "reason", "guard 拒绝")),
                                            summary="guard 拒绝", status="blocked")
                        plan.pitfall = str(self._hook_value(denial, "pitfall_code", "PLUGIN_GUARD_DENIED") or "PLUGIN_GUARD_DENIED")

                if result is None:
                    cache_kwargs = {"wiki_root": self._wiki_root_for(ctx)}
                    if plan.plugin_id:
                        cache_kwargs.update(plugin_id=plan.plugin_id, generation_hash=plan.generation_hash,
                                            config_epoch=plan.config_epoch)
                    cacheable = (self.result_cache is not None
                                 and (not plan.plugin_id or (bool(getattr(tool, "read_only", False))
                                                              and plan.risk == "safe"))
                                 and bool(getattr(tool, "is_concurrency_safe", lambda a: getattr(tool, "concurrency_safe", False))(plan.arguments))
                                 and self.result_cache.is_cacheable(name, **({"plugin_id": plan.plugin_id} if plan.plugin_id else {})))
                    if cacheable:
                        cached_result = self.result_cache.get(name, plan.arguments, **cache_kwargs)
                    else:
                        cached_result = None
                    if cached_result is not None:
                        result = cached_result
                        cached = True
                    else:
                        await ctx.emit_status("running", name, tool.format_status_label(plan.arguments), step_idx, limit)
                        app_lock = None
                        app_key = _ROUTER_APP_LOCKS.get(name)
                        app_busy = False
                        if (app_key and ctx.worker_mandate is None and ctx.memory_backend is not None
                                and hasattr(ctx.memory_backend, "acquire_resource_lock")):
                            owner = f"router:{ctx.turn_id}"
                            acquired = False
                            for attempt in range(5):
                                acquired = await ctx.memory_backend.acquire_resource_lock(
                                    app_key, owner, mode="exclusive", lease_seconds=60.0)
                                if acquired:
                                    break
                                if attempt < 4:
                                    await asyncio.sleep(0.4)
                            if acquired:
                                app_lock = (ctx.memory_backend, app_key, owner)
                            else:
                                app_busy = True
                                result = ToolResult(ok=False, output="SYSTEM_BUSY: 该系统应用正被后台 Worker 独占执行，请稍后重试。",
                                                    summary="应用忙，稍后重试", status="error")
                        if not app_busy:
                            _pre_tool_lease = getattr(ctx, "on_assert_execution_lease", None)
                            if callable(_pre_tool_lease) and not await _pre_tool_lease():
                                result = ToolResult(
                                    ok=False,
                                    output="EXECUTION_OWNERSHIP_LOST: 执行租约已失效或被接管，已阻止工具执行。",
                                    summary="执行租约已失效",
                                    status="blocked",
                                    metadata={"ownership_error": "exec_lease_lost"},
                                )
                        if not app_busy and result is None:
                            from brain.tools.side_effect_guard import resolve_side_effect_guard

                            se_guard = resolve_side_effect_guard(ctx)
                            se_op_id = ""
                            if se_guard is not None:
                                se_step = int(getattr(ctx, "durable_step_index", 0) or step_idx or 0)
                                se_idemp = str(
                                    (plan.arguments or {}).get("_idempotency_key")
                                    or (plan.arguments or {}).get("idempotency_key")
                                    or ""
                                )
                                se_origin = str(getattr(ctx, "origin_turn_id", "") or "")
                                se_expected_ver = getattr(ctx, "durable_state_version", None)
                                se_exec_owner = str(getattr(ctx, "exec_owner_id", "") or "") or None
                                se_exec_epoch = getattr(ctx, "exec_epoch", None)
                                se_kwargs: Dict[str, Any] = {
                                    "turn_id": str(getattr(ctx, "turn_id", "") or ""),
                                    "thread_id": str(getattr(ctx, "session_id", "") or ""),
                                    "step_index": se_step,
                                    "tool": tool,
                                    "args": self._thaw(plan.arguments),
                                    "idempotency_key": se_idemp,
                                    "active_executor": str(
                                        getattr(ctx, "active_executor", "foreground") or "foreground"
                                    ),
                                }
                                try:
                                    se_decision = await se_guard.before_execute(
                                        **se_kwargs,
                                        origin_turn_id=se_origin,
                                        expected_state_version=se_expected_ver,
                                        expected_exec_owner_id=se_exec_owner,
                                        expected_exec_epoch=se_exec_epoch,
                                    )
                                except TypeError:
                                    try:
                                        se_decision = await se_guard.before_execute(
                                            **se_kwargs,
                                            origin_turn_id=se_origin,
                                            expected_state_version=se_expected_ver,
                                        )
                                    except TypeError:
                                        se_decision = await se_guard.before_execute(**se_kwargs)
                                if not se_decision.allow:
                                    result = se_decision.blocked_result
                                else:
                                    se_op_id = se_decision.op_id
                            if result is None:
                                missing = object()
                                previous_ptc_executor = getattr(ctx, "_ptc_executor", missing)
                                previous_ptc_registry = getattr(ctx, "_ptc_registry", missing)
                                ctx._ptc_executor = self
                                ctx._ptc_registry = registry
                                se_exc: Optional[BaseException] = None
                                try:
                                    with tool_trace_context(ctx, parent_span_id=trace_span_id(plan.handle)):
                                        result = await tool.execute(self._thaw(plan.arguments), ctx)
                                except asyncio.CancelledError as cancel_exc:
                                    se_exc = cancel_exc
                                    if se_guard is not None and se_op_id:
                                        try:
                                            await se_guard.after_execute(
                                                se_op_id,
                                                exc=TimeoutError("cancelled_in_flight"),
                                                redact_fn=getattr(ctx.config, "redact_secrets", None),
                                            )
                                        except Exception:
                                            pass
                                    raise
                                except Exception as exc:
                                    se_exc = exc
                                    logger.exception("Tool execution failed unexpectedly: tool=%s", name)
                                    safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
                                    result = ToolResult(ok=False, output=f"工具执行发生异常: {safe_err}",
                                                        summary=f"异常: {type(exc).__name__}", status="error")
                                finally:
                                    if se_guard is not None and se_op_id and not isinstance(se_exc, asyncio.CancelledError):
                                        try:
                                            await se_guard.after_execute(
                                                se_op_id,
                                                result=None if se_exc is not None else result,
                                                exc=se_exc,
                                                redact_fn=getattr(ctx.config, "redact_secrets", None),
                                            )
                                        except Exception:
                                            logger.warning("Failed persisting side-effect receipt for %s", se_op_id, exc_info=True)
                                    if previous_ptc_executor is missing:
                                        ctx.__dict__.pop("_ptc_executor", None)
                                    else:
                                        ctx._ptc_executor = previous_ptc_executor
                                    if previous_ptc_registry is missing:
                                        ctx.__dict__.pop("_ptc_registry", None)
                                    else:
                                        ctx._ptc_registry = previous_ptc_registry
                            if app_lock is not None:
                                backend, key, owner = app_lock
                                try:
                                    await backend.release_resource_lock(key, owner)
                                except Exception:
                                    logger.debug("Failed releasing router app lock %s", key)
                        if self.result_cache is not None and not getattr(tool, "concurrency_safe", False):
                            self.result_cache.invalidate_for_write(name)

                has_result = result is not None
                if result is None:
                    result = ToolResult(ok=False, output="工具未返回有效结果。", summary="空工具结果", status="error")
                if has_result:
                    try:
                        post = await self._hook(bus, "post_execute", name, plan.frozen_args,
                                                result, plan.exec_meta, scope=plan.scope)
                    except Exception:
                        logger.warning("Non-security post_execute failed; preserving result", exc_info=True)
                        post = None
                    post_action = str(self._hook_value(post, "kind", self._hook_value(post, "action", "")) or "").lower()
                    if "block" in type(post).__name__.lower():
                        post_action = "block"
                    elif post is not None and not post_action:
                        post_action = "allow"
                    if post_action in ("posttoolblock", "block", "deny"):
                        result = ToolResult(ok=False, output=str(self._hook_value(post, "feedback", "post_execute 拒绝结果")),
                                            summary="post_execute 拒绝", status="blocked")
                        plan.pitfall = str(self._hook_value(post, "pitfall_code", "PLUGIN_POST_EXECUTE_BLOCKED") or "PLUGIN_POST_EXECUTE_BLOCKED")
                    elif post is not None and not post_action:
                        logger.warning("Ignoring malformed non-security post_execute result for %s", name)
                    contexts = self._hook_value(post, "additional_contexts", ()) or ()
                    if result.ok and isinstance(contexts, (tuple, list)):
                        extra = [str(item) for item in contexts if str(item).strip()]
                        if extra:
                            result.output += "\n\n" + "\n".join(extra)
                    # Cache publication is strictly after post_execute accepts.
                    result.output = ctx.config.redact_secrets(result.output)
                    if cacheable and result.ok and not cached:
                        self.result_cache.put(name, plan.arguments, result, **cache_kwargs)
        except asyncio.CancelledError:
            result = ToolResult(ok=False, output="CANCELLED: 工具调用已取消。", summary="工具调用已取消", status="cancelled")
            elapsed = int((time.perf_counter() - started) * 1000)
            step = self._trace_step(plan, result, step_idx, elapsed)
            self._finish_tool(ctx, plan.handle, result, elapsed_ms=elapsed, pitfall="CANCELLED")
            await self._observe_result(ctx, plan, result, step)
            raise
        except Exception as exc:
            # Hook infrastructure failures in the pre/guard security path deny;
            # unexpected errors are converted into observable tool errors.
            logger.exception("Single-call pipeline failed: tool=%s", name)
            safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            result = ToolResult(ok=False, output=f"BLOCKED: 工具管线安全失败: {safe_err}",
                                summary="工具管线失败", status="blocked")
            plan.pitfall = "PLUGIN_PIPELINE_FAILED"
        elapsed = int((time.perf_counter() - started) * 1000)
        step = self._trace_step(plan, result, step_idx, elapsed, cached=cached)
        if observe:
            self._finish_tool(ctx, plan.handle, result, elapsed_ms=elapsed, pitfall=plan.pitfall)
        await ctx.emit_status("completed" if result.ok else "error", name,
                              result.summary or f"{name} 完成", step_idx, limit)
        if observe:
            await self._observe_result(ctx, plan, result, step)
        return _CallOutcome(plan, result, step, self._error_key(name, plan.arguments), elapsed)

    @staticmethod
    def _trace_step(plan: "_CallPlan", result: ToolResult, step_idx: int,
                    elapsed_ms: int = 0, *, cached: bool = False) -> ToolTraceStep:
        meta = result.metadata if isinstance(result.metadata, dict) else {}
        return ToolTraceStep(
            step=step_idx, tool_name=plan.tool_name, arguments=plan.arguments,
            risk_level=plan.risk or "blocked", status=result.status if not result.ok else "ok",
            summary=result.summary, output_preview=result.output[:300], elapsed_ms=elapsed_ms,
            media_paths=[str(i) for i in (meta.get("media_paths") or []) if str(i).strip()],
            media_items=[dict(i) for i in (meta.get("media_items") or []) if isinstance(i, dict)],
            sources=[dict(i) for i in (meta.get("sources") or []) if isinstance(i, dict)],
        )

    def _finish_tool(self, ctx: ToolExecutionContext, handle: Any, result: ToolResult,
                     *, elapsed_ms: int, pitfall: Optional[str] = None) -> None:
        outcome = ("ok" if result.ok else result.status if result.status in
                   ("blocked", "denied", "wasted", "retried") else "error")
        finish_trace_span(ctx.config, handle, outcome=outcome, pitfall_code=pitfall,
                          summary=result.summary, output_preview=result.output,
                          metrics={"duration_ms": elapsed_ms})

    async def _observe_result(self, ctx: ToolExecutionContext, plan: "_CallPlan",
                        result: ToolResult, step: ToolTraceStep) -> None:
        bus = self._hook_bus_for(ctx)
        if bus is None:
            return
        try:
            fn = getattr(bus, "observe_result", None)
            if not callable(fn):
                return
            value = fn(self._freeze(step), self._freeze(result), scope=plan.scope)
            if inspect.isawaitable(value):
                # PluginHookBus.observe_result only enqueues; handlers are drained
                # separately under their synchronous observer budget.
                await value
        except Exception:
            logger.debug("tools/result observer failed", exc_info=True)

    def _is_parallel_eligible(
        self,
        tc: Any,
        registry: ToolRegistry,
        ctx: ToolExecutionContext,
    ) -> bool:
        """A call may join a read-only batch only if every guard already passes.

        Approval, writes, mandate violations and app locks must stay serial.
        The check is intentionally read-only: it never emits UI events.
        """
        tool = registry.get(tc.name)
        if tool is None:
            return False
        args = tc.parsed_arguments()
        try:
            raw_args = json.loads(tc.arguments_json) if str(tc.arguments_json or "").strip() else {}
        except (TypeError, ValueError):
            return False
        if not isinstance(raw_args, dict):
            return False
        if ctx.allowed_tools is not None and tc.name not in ctx.allowed_tools:
            return False
        if ctx.worker_mandate is not None:
            from brain.worker import validate_tool_allowed

            if validate_tool_allowed(
                tool_name=tc.name,
                arguments=args,
                mandate=ctx.worker_mandate,
                allowed_tools=ctx.allowed_tools,
                tool=tool,
            ):
                return False
        if ctx.tool_argument_narrowing:
            from brain.skills.profile_merge import check_argument_narrowing

            if check_argument_narrowing(
                tc.name, args, ctx.tool_argument_narrowing
            ):
                return False
        if tool.classify_risk(args) != "safe":
            return False
        if tc.name in _ROUTER_APP_LOCKS:
            return False
        checker = getattr(tool, "is_concurrency_safe", None)
        if not callable(checker):
            return False
        try:
            return bool(checker(args))
        except Exception:
            return False

    def _parallel_group_indices(
        self,
        calls: List[Any],
        registry: ToolRegistry,
        ctx: ToolExecutionContext,
    ) -> Dict[int, tuple[int, ...]]:
        """Map each batch start index to its full contiguous index range.

        Groups must be contiguous: a CONFIRM/write call is a hard serial
        barrier, so read calls on either side never overlap with it.
        """
        background = getattr(ctx.config, "background_tasks", None)
        if background is not None and not getattr(
            background, "parallel_readonly_tools", True
        ):
            return {}
        groups: Dict[int, tuple[int, ...]] = {}
        idx = 0
        total = len(calls)
        while idx < total:
            if not self._is_parallel_eligible(calls[idx], registry, ctx):
                idx += 1
                continue
            end = idx + 1
            while end < total and self._is_parallel_eligible(
                calls[end], registry, ctx
            ):
                end += 1
            if end - idx >= 2:
                groups[idx] = tuple(range(idx, end))
            idx = end
        return groups

    async def _run_parallel_group(
        self,
        *,
        group: tuple[int, ...],
        calls: List[Any],
        registry: ToolRegistry,
        ctx: ToolExecutionContext,
        step_idx: int,
        limit: int,
        parent_span_id: str = "",
    ) -> Dict[int, "_CallOutcome"]:
        """Preflight every member, then use the single-call pipeline concurrently."""
        plans = [await self._preflight_call(
            calls[i], registry=registry, ctx=ctx, step_idx=step_idx, limit=limit,
            parent_span_id=parent_span_id or ctx.parent_span_id,
            run_pre_hook=True,
        ) for i in group]
        # Approval and Ask are serial barriers. Early errors are finalized here;
        # an approval/Ask member falls back to the normal serial caller.
        if any(p.needs_approval or p.ask_user for p in plans):
            early: Dict[int, "_CallOutcome"] = {}
            for index, plan in zip(group, plans):
                if plan.pending_result is not None and not plan.needs_approval and not plan.ask_user:
                    result = plan.pending_result
                    step = self._trace_step(plan, result, step_idx)
                    self._finish_tool(ctx, plan.handle, result, elapsed_ms=0, pitfall=plan.pitfall)
                    early[index] = _CallOutcome(plan, result, step,
                                                self._error_key(plan.tool_name, plan.arguments), 0)
            return early
        parallel_handle = ctx.start_trace_span(
            component="tool_batch",
            parent_span_id=parent_span_id or ctx.parent_span_id,
            summary=f"并行只读工具批次（{len(group)} 个）",
            metrics={"tool_calls": len(group)},
        )
        started = time.perf_counter()
        semaphore = asyncio.Semaphore(_READONLY_PARALLEL_LIMIT)

        async def _one(plan: "_CallPlan") -> "_CallOutcome":
            async with semaphore:
                if ctx.is_cancelled():
                    raise asyncio.CancelledError("Turn cancelled during parallel tool batch")
                return await self._execute_plan(plan, registry=registry, ctx=ctx,
                                                 step_idx=step_idx, limit=limit)

        gathered = await asyncio.gather(*(_one(p) for p in plans), return_exceptions=True)
        results: Dict[int, "_CallOutcome"] = {}
        for index, item in zip(group, gathered):
            if isinstance(item, asyncio.CancelledError):
                raise item
            if not isinstance(item, BaseException):
                results[index] = item
                continue
            plan = plans[group.index(index)]
            safe_err = ctx.config.redact_secrets(f"{type(item).__name__}: {item}")
            result = ToolResult(ok=False, output=f"工具执行发生异常: {safe_err}",
                                summary=f"异常: {type(item).__name__}", status="error")
            step = self._trace_step(plan, result, step_idx)
            self._finish_tool(ctx, plan.handle, result, elapsed_ms=0)
            results[index] = _CallOutcome(plan, result, step, self._error_key(plan.tool_name, plan.arguments), 0)
        finish_trace_span(
            ctx.config, parallel_handle,
            outcome="ok" if all(o.result.ok for o in results.values()) else "error",
            summary=f"并行只读工具批次完成（{len(results)} 个）",
            metrics={"duration_ms": int((time.perf_counter() - started) * 1000),
                     "tool_calls": len(results)},
        )
        return results

    def _supports_server_events(self) -> bool:
        try:
            params = inspect.signature(self.llm_router.complete_with_tools).parameters
        except (TypeError, ValueError):
            return False
        return "on_server_tool_event" in params

    def _supports_search_status(self) -> bool:
        try:
            params = inspect.signature(self.llm_router.complete_with_tools).parameters
        except (TypeError, ValueError):
            return False
        return "on_search_status" in params

    def _supports_reasoning_delta(self) -> bool:
        try:
            params = inspect.signature(self.llm_router.complete_with_tools).parameters
        except (TypeError, ValueError):
            return False
        return "on_reasoning_delta" in params

    def _supports_thinking_effort(self) -> bool:
        try:
            params = inspect.signature(self.llm_router.complete_with_tools).parameters
        except (TypeError, ValueError):
            return False
        return "thinking_effort" in params or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
        )

    @staticmethod
    def _message_tokens(messages: List[Dict[str, Any]]) -> int:
        return estimate_messages_tokens(messages)

    def _truncate_tool_outputs_to_fit(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_tokens: int,
        calibration_scale: float = 1.0,
    ) -> List[Dict[str, Any]]:
        """Hard-fit the wrap-up request by head/tail truncating residual tool outputs."""
        if max_tokens <= 0:
            return messages
        scale = max(0.5, min(2.5, float(calibration_scale or 1.0)))
        total = int(round(self._message_tokens(messages) * scale))
        while total > max_tokens:
            candidates = [
                (len(str(m.get("content", ""))), idx)
                for idx, m in enumerate(messages)
                if m.get("role") == "tool" and len(str(m.get("content", ""))) > 240
            ]
            if not candidates:
                logger.warning(
                    "wrap-up still over budget after tool folding: %d > %d tokens",
                    total,
                    max_tokens,
                )
                break
            length, idx = max(candidates)
            content = str(messages[idx].get("content", ""))
            cut = max(200, int(length * 0.55))
            messages[idx] = {
                **messages[idx],
                "content": truncate_head_tail(
                    content,
                    max_chars=cut,
                    notice="工具输出为适配收尾请求已头尾截断",
                ),
            }
            total = int(round(self._message_tokens(messages) * scale))
        return messages

    @staticmethod
    def _brief_tool_args(arguments_json: str) -> str:
        raw = (arguments_json or "").strip()
        if not raw:
            return ""
        try:
            args = json.loads(raw)
        except Exception:
            return raw[:80]
        if not isinstance(args, dict):
            return raw[:80]
        safe: Dict[str, Any] = {}
        for key, value in args.items():
            lower = str(key).lower()
            text = str(value)
            if any(tok in lower for tok in ("key", "token", "secret", "password", "authorization")):
                safe[key] = "***"
            elif "sk-" in text.lower() or "bearer " in text.lower():
                safe[key] = "***"
            else:
                safe[key] = value
        try:
            rendered = json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            rendered = raw
        return rendered[:80]

    def _tool_call_lookup(self, messages: List[Dict[str, Any]]) -> Dict[str, tuple[str, str]]:
        lookup: Dict[str, tuple[str, str]] = {}
        for msg in messages:
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                cid = str(call.get("id") or "")
                fn = call.get("function") or {}
                if cid and isinstance(fn, dict):
                    lookup[cid] = (
                        str(fn.get("name") or "tool"),
                        str(fn.get("arguments") or ""),
                    )
        return lookup

    def _fold_old_tool_outputs(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_tokens: int,
        keep_last: int = 2,
        calibration_scale: float = 1.0,
        tools_tokens: int = 0,
        observation_store: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Replace older long tool observations with a one-line marker.

        Keeps the latest few tool outputs intact so the model can continue the
        current step without an extra summarization LLM call.
        """
        if max_tokens <= 0:
            return messages
        scale = max(0.5, min(2.5, float(calibration_scale or 1.0)))
        extra_tools = max(0, int(tools_tokens))
        total = int(round((self._message_tokens(messages) + extra_tools) * scale))
        if total <= max_tokens:
            return messages

        tool_indices = [
            index for index, message in enumerate(messages)
            if message.get("role") == "tool"
        ]
        call_lookup = self._tool_call_lookup(messages)
        foldable = (
            tool_indices[:-keep_last]
            if keep_last > 0 and len(tool_indices) > keep_last
            else ([] if keep_last > 0 else tool_indices)
        )
        for order, index in enumerate(foldable, start=1):
            message = messages[index]
            content = str(message.get("content", ""))
            if len(content) <= 400:
                continue
            call_id = str(message.get("tool_call_id") or "")
            tool_name, args_json = call_lookup.get(call_id, ("tool", ""))
            brief = self._brief_tool_args(args_json)
            call_text = f"{tool_name}({brief})" if brief else tool_name
            store = observation_store if observation_store is not None else self.observation_store
            if store is not None:
                ref_match = re.search(r"\b(obs_\d{3,})\b", content[:240])
                ref = None
                if ref_match:
                    try:
                        ref = store.get_ref(ref_match.group(1))
                    except KeyError:
                        ref = None
                if ref is None:
                    ref = store.store(
                        tool_name,
                        content,
                        summary=f"第 {order} 步 {call_text}",
                    )
                message["content"] = (
                    f"[第 {order} 步 {call_text} 输出已按引用折叠为 {ref.obs_id}，"
                    f"共 {ref.total_chars} 字符 / {ref.total_lines} 行；"
                    f"请勿重复调用原工具，如需原文请用 observation_read(obs_id=\"{ref.obs_id}\", query=\"关键词\") 精确回查]"
                )
            else:
                message["content"] = (
                    f"[第 {order} 步 {call_text} 输出已折叠，共 {len(content)} 字符；"
                    "如需原文可查 work_history]"
                )
            total = int(round((self._message_tokens(messages) + extra_tools) * scale))
            if total <= max_tokens:
                break
        return messages

