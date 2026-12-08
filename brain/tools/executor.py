from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.context_builder import estimate_tokens
from brain.llm_router import LLMCompletionResult, LLMError, LLMRouter, LLMUsage, ToolCallRequest, parse_dsml_tool_calls
from brain.tools.base import ToolExecutionContext, ToolResult, ToolTraceStep, finish_trace_span, tool_trace_context, trace_metrics, trace_span_id
from brain.tools.harness_guard import guarded_pytest_completion
from brain.tools.harness_plan import (
    HARNESS_PLAN_ALLOWED_TOOLS,
    HARNESS_PLAN_TOOL_NAME,
    HarnessPlan,
    format_plan_completion,
    format_plan_record,
    parse_harness_plan,
    plan_accepted_message,
    render_harness_step,
)
from brain.tools.registry import ToolRegistry
from brain.utils import truncate_head_tail
from brain.worker_bundle import describe_deliverable_disk_state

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
    from brain.gemini_native import gemini_search_enabled

    try:
        native_search = gemini_search_enabled(router.get_profile(profile_name), router._config)
    except Exception:
        native_search = False
    if not native_search:
        return router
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


class ToolExecutor:
    """Multi-step native Function Calling orchestrator with risk guards and turn cancellation."""

    def __init__(self, llm_router: LLMRouter) -> None:
        self.llm_router = llm_router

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
        tools_schema: Optional[List[Dict[str, Any]]] = None,
        on_server_tool_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        profile_name_resolver: Optional[Callable[[int], Optional[str]]] = None,
        thinking_effort: Optional[str] = None,
        escalate_after_steps: Optional[int] = None,
        start_step: int = 1,
        on_checkpoint: Optional[Callable[[int, List[Dict[str, Any]]], Awaitable[None]]] = None,
    ) -> ToolLoopResult:
        limit = max(1, max_steps if max_steps is not None else ctx.config.tools.max_tool_steps)

        def _resolve_active_schema() -> List[Dict[str, Any]]:
            raw_schema = tools_schema if tools_schema is not None else registry.to_openai_tools()
            if ctx.worker_mandate is None:
                return raw_schema
            from brain.worker import (
                _NETWORK_TOOLS,
                _NATIVE_NETWORK_TOOLS,
                _SURFACE_PROPOSAL_TOOLS,
                _SURFACE_PERSISTENT_WRITE_TOOLS,
            )

            return [
                item for item in raw_schema
                if (item.get("function") or {}).get("name") != HARNESS_PLAN_TOOL_NAME
                and not (
                    (not ctx.worker_mandate.allow_network and (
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
        working_messages: List[Dict[str, Any]] = [dict(m) for m in messages]

        spoken_parts: List[str] = []
        trace_steps: List[ToolTraceStep] = []
        usages: List[LLMUsage] = []
        called_tools: List[str] = []
        final_sources: List[Dict[str, Any]] = []
        consecutive_errors: Dict[str, int] = {}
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
        queued_steps: List[Dict[str, Any]] = []
        plan_state: Optional[Dict[str, Any]] = None

        def _fold_plan_history(reason: str) -> None:
            nonlocal plan_state
            if plan_state is None:
                return
            del working_messages[plan_state["history_start"]:]
            if plan_state.get("steer_messages"):
                working_messages.append(
                    {
                        "role": "system",
                        "content": "[实时纠偏指令/steer] " + "\n".join(plan_state["steer_messages"]),
                    }
                )
            working_messages.append(
                {
                    "role": "system",
                    "content": format_plan_record(
                        plan_state["plan"],
                        trace_steps[plan_state["trace_start"]:],
                        plan_call_id=plan_state["call_id"],
                        reason=reason,
                    ),
                }
            )
            queued_steps.clear()
            plan_state = None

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
            )
            started = time.perf_counter()
            model_span_id = trace_span_id(model_handle)
            try:
                completion = await _router_for_call(kwargs.get("profile_name")).complete_with_tools(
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
            finish_trace_span(
                ctx.config, model_handle,
                outcome="ok",
                summary=f"{summary}完成",
                output_preview=str(completion.content or "")[:400],
                metrics=trace_metrics(
                    completion.usage,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                ),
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
            if ctx.is_cancelled():
                raise asyncio.CancelledError("Turn cancelled before LLM tool step")
            planned_step = queued_steps[0] if queued_steps else None

            if max_context_tokens is not None and planned_step is None and self._message_tokens(working_messages) > max_context_tokens:
                from brain.context_compactor import compact_messages

                compact_handle = ctx.start_trace_span(
                    component="context_compaction",
                    summary="上下文超出预算，执行结构化压缩检查点",
                )
                compacted = await compact_messages(
                    working_messages,
                    max_context_tokens=max_context_tokens,
                    llm_router=_router_for_call(profile_name),
                    profile_name=profile_name,
                    keep_recent_turns=2,
                )
                if compacted.compacted:
                    working_messages = compacted.messages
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
                        },
                    )
                else:
                    finish_trace_span(
                        ctx.config,
                        compact_handle,
                        outcome="wasted",
                        summary="无可压缩历史消息，降级折叠旧工具输出",
                        pitfall_code="CONTEXT_OVERFLOW",
                        metrics={"max_tokens": max_context_tokens},
                    )
                if self._message_tokens(working_messages) > max_context_tokens:
                    working_messages = self._fold_old_tool_outputs(
                        working_messages,
                        max_tokens=max_context_tokens,
                        keep_last=2,
                    )
            if ctx.on_step_start is not None:
                await ctx.on_step_start(step_idx, working_messages)

            # Text deltas are per-round; a previous round's leaked DSML must
            # never become this round's final answer.
            spoken_parts.clear()
            res: Optional[Any] = None
            if planned_step is not None:
                queued_steps.pop(0)
                assert plan_state is not None
                rendered_arguments, render_error = render_harness_step(
                    planned_step["step"],
                    plan_state["results"],
                    plan_state["plan"].cwd,
                )
                if render_error:
                    _fold_plan_history(f"步骤参数渲染失败：{render_error}")
                    if on_checkpoint is not None and not ctx.is_cancelled():
                        await on_checkpoint(step_idx + 1, working_messages)
                    step_idx += 1
                    continue
                if planned_step.get("capture_stdout"):
                    rendered_arguments["_harness_capture_stdout"] = True
                planned_step["call"].arguments_json = json.dumps(rendered_arguments, ensure_ascii=False)
                round_calls = [planned_step["call"]]
                round_content = ""
                round_reasoning = ""
                round_server_calls: List[Dict[str, Any]] = []
                round_annotations = list(plan_state["annotations"]) if plan_state else []
                ctx.parent_span_id = plan_state["span_id"] if plan_state else base_parent_span_id
            else:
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
                res = await _complete_model(
                    working_messages, schema, completion_kwargs,
                    summary=f"第 {step_idx} 步模型推理",
                )
                ctx.parent_span_id = model_span_id
                usages.append(res.usage)
                ctx.usage_collector.append(res.usage)
                round_calls = res.tool_calls
                round_content = res.content or ""
                round_reasoning = res.reasoning_content
                round_server_calls = res.server_tool_calls
                round_annotations = list(res.annotations)

            if res is not None and not round_calls:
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
                    return ToolLoopResult(
                    final_text=(res.content or "".join(spoken_parts)),
                    trace_steps=trace_steps,
                    usages=usages,
                    stopped_reason="completed",
                    called_tools=called_tools,
                    sources=list(res.annotations),
                )

            if res is not None:
                round_calls = res.tool_calls
                round_content = res.content or ""
                round_reasoning = res.reasoning_content
                round_server_calls = res.server_tool_calls
                round_annotations = list(res.annotations)

            # Structural foreground-to-worker escalation gate: if the Router
            # has already completed `escalate_after_steps` tool rounds and the
            # model still requests another non-delegation tool call, hand off
            # cleanly to a background Worker Ticket instead of blocking chat.
            if (
                planned_step is None
                and escalate_after_steps is not None
                and escalate_after_steps > 0
                and step_idx > escalate_after_steps
                and not any(tc.name == HARNESS_PLAN_TOOL_NAME for tc in round_calls)
                and not any(tc.name in _DELEGATION_TOOL_NAMES for tc in round_calls)
                and not any(name in _DELEGATION_TOOL_NAMES for name in called_tools)
            ):
                obs_lines: List[str] = []
                for st in trace_steps:
                    preview = (st.output_preview or st.summary or "").strip().replace("\n", " ")[:220]
                    obs_lines.append(f"- 第 {st.step} `{st.tool_name}` ({st.status}): {preview}")
                next_tools = ", ".join(tc.name for tc in round_calls[:4])
                obs_lines.append(f"- 第 {step_idx} 步模型拟继续调用: {next_tools}")
                return ToolLoopResult(
                    final_text="",
                    trace_steps=trace_steps,
                    usages=usages,
                    stopped_reason="escalated",
                    called_tools=called_tools,
                    sources=round_annotations,
                    escalation_context="\n".join(obs_lines),
                )

            assistant_message: Dict[str, Any] = {
                "role": "assistant",
                "content": round_content,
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
                    for tc in round_calls
                ],
            }
            # DeepSeek requires the full reasoning_content of every tool-using
            # round to be passed back; omitting it returns HTTP 400.
            if round_reasoning:
                assistant_message["reasoning_content"] = round_reasoning
            if round_server_calls:
                assistant_message["server_tool_calls"] = round_server_calls
            working_messages.append(assistant_message)

            if (
                planned_step is None
                and ctx.worker_mandate is None
                and tools_schema is not None
                and any(tc.name == HARNESS_PLAN_TOOL_NAME for tc in round_calls)
            ):
                plan_error = ""
                parsed_plan: Optional[HarnessPlan] = None
                plan_call = round_calls[0]
                plan_visible = any(
                    (tool.get("function") or {}).get("name") == HARNESS_PLAN_TOOL_NAME
                    for tool in schema
                )
                if not plan_visible:
                    plan_error = "harness_plan 未在本轮 schema 中暴露，请直接调用当前可见工具。"
                elif len(round_calls) != 1:
                    plan_error = "harness_plan 必须独占一个模型工具轮，不能与其他调用混合。"
                else:
                    parsed_plan, plan_error = parse_harness_plan(plan_call.parsed_arguments())
                    if parsed_plan is not None:
                        missing_tools = [
                            step.tool for step in parsed_plan.steps
                            if step.tool not in HARNESS_PLAN_ALLOWED_TOOLS or registry.get(step.tool) is None
                        ]
                        if missing_tools:
                            plan_error = f"计划工具不可用：{', '.join(sorted(set(missing_tools)))}。"
                            parsed_plan = None
                    if parsed_plan is not None and len(parsed_plan.steps) > limit - step_idx:
                        plan_error = "计划步骤超过剩余执行步数，未执行任何工具。"
                        parsed_plan = None
                if parsed_plan is None:
                    called_tools.extend(tc.name for tc in round_calls)
                    for tc in round_calls:
                        is_plan = tc.name == HARNESS_PLAN_TOOL_NAME
                        message = (
                            f"PLAN_REJECTED: {plan_error}"
                            if is_plan
                            else "SKIPPED: 本轮因 harness_plan 非法或混合调用而整体拒绝。"
                        )
                        working_messages.append(
                            {"role": "tool", "tool_call_id": tc.id, "content": message}
                        )
                        trace_steps.append(
                            ToolTraceStep(
                                step=step_idx,
                                tool_name=tc.name,
                                arguments=tc.parsed_arguments(),
                                risk_level="safe",
                                status="error" if is_plan else "blocked",
                                summary="计划被拒绝" if is_plan else "混合计划调用被跳过",
                                output_preview=message,
                            )
                        )
                    if on_checkpoint is not None and not ctx.is_cancelled():
                        await on_checkpoint(step_idx + 1, working_messages)
                    step_idx += 1
                    continue

                assert parsed_plan is not None
                called_tools.append(HARNESS_PLAN_TOOL_NAME)
                ack = plan_accepted_message(parsed_plan)
                plan_handle = ctx.start_trace_span(
                    component=HARNESS_PLAN_TOOL_NAME,
                    summary=f"接纳 {len(parsed_plan.steps)} 步确定性计划",
                    input_preview=plan_call.arguments_json,
                )
                plan_span_id = trace_span_id(plan_handle)
                finish_trace_span(
                    ctx.config,
                    plan_handle,
                    outcome="ok",
                    metrics={"planned_steps": len(parsed_plan.steps)},
                )
                trace_steps.append(
                    ToolTraceStep(
                        step=step_idx,
                        tool_name=HARNESS_PLAN_TOOL_NAME,
                        arguments=plan_call.parsed_arguments(),
                        risk_level="safe",
                        status="ok",
                        summary=f"接纳 {len(parsed_plan.steps)} 步计划",
                        output_preview=ack,
                    )
                )
                working_messages.append(
                    {"role": "tool", "tool_call_id": plan_call.id, "content": ack}
                )
                source_indices = {
                    step.files_from_step
                    for step in parsed_plan.steps
                    if step.files_from_step
                }
                for index, step in enumerate(parsed_plan.steps, start=1):
                    arguments: Dict[str, Any] = dict(step.arguments)
                    if step.tool == "shell_exec" and parsed_plan.cwd:
                        arguments["cwd"] = parsed_plan.cwd
                    if index in source_indices:
                        arguments["_harness_capture_stdout"] = True
                    queued_steps.append(
                        {
                            "step": step,
                            "index": index,
                            "capture_stdout": index in source_indices,
                            "call": ToolCallRequest(
                                id=f"{plan_call.id}_step_{index}",
                                name=step.tool,
                                arguments_json=json.dumps(arguments, ensure_ascii=False),
                            )
                        }
                    )
                plan_state = {
                    "plan": parsed_plan,
                    "call_id": plan_call.id,
                    "span_id": plan_span_id,
                    "history_start": len(working_messages),
                    "trace_start": len(trace_steps),
                    "annotations": round_annotations,
                    "steer_messages": [],
                    "outputs": [],
                    "results": [],
                }
                if on_checkpoint is not None and not ctx.is_cancelled():
                    await on_checkpoint(step_idx + 1, working_messages)
                step_idx += 1
                continue

            if round_calls and all(
                tc.name in _META_TOOL_NAMES for tc in round_calls
            ):

                if meta_exemptions < _META_ROUND_EXEMPTION_LIMIT:
                    # This round only maintained bookkeeping; do not charge it
                    # against the real execution budget.
                    limit += 1
                    meta_exemptions += 1

            parallel_groups = self._parallel_group_indices(
                round_calls, registry, ctx
            )
            parallel_call_indices = {idx for group in parallel_groups.values() for idx in group}
            parallel_results: Dict[int, tuple[ToolResult, int]] = {}
            steered_messages: List[str] = []
            guard_candidate: Optional[tuple[str, Dict[str, Any], ToolResult]] = None
            planned_result: Optional[ToolResult] = None
            for call_idx, tc in enumerate(round_calls):
                if ctx.is_cancelled():
                    raise asyncio.CancelledError("Turn cancelled during tool dispatch")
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

                tool_handle = None if call_idx in parallel_call_indices else ctx.start_trace_span(
                    component=f"tool:{tc.name}",
                    summary=f"工具调用 {tc.name}",
                    input_preview=tc.arguments_json,
                )
                called_tools.append(tc.name)
                args = tc.parsed_arguments()
                try:
                    parsed_args = json.loads(tc.arguments_json) if str(tc.arguments_json or "").strip() else {}
                except (TypeError, ValueError):
                    parsed_args = None
                if not isinstance(parsed_args, dict):
                    err_msg = f"Error: invalid JSON arguments for tool '{tc.name}'."
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx, tool_name=tc.name, arguments={}, risk_level="blocked",
                            status="error", summary="工具参数不是合法 JSON 对象", output_preview=err_msg,
                        )
                    )
                    error_key = _raw_error_key(tc.name, tc.arguments_json)
                    _record_error(error_key)
                    working_messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": err_msg}
                    )
                    _finish_tool(
                        tool_handle,
                        ToolResult(ok=False, output=err_msg, summary="工具参数 JSON 非法", status="error"),
                        pitfall_code="TOOL_SCHEMA_ERROR",
                    )
                    if _error_count(error_key) >= 2:
                        circuit_broken = True
                        stopped_reason = "circuit_breaker"
                    continue
                args = parsed_args
                tool = registry.get(tc.name)
                if tool is None:
                    err_msg = f"Error: tool '{tc.name}' is not registered."
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx,
                            tool_name=tc.name,
                            arguments=args,
                            risk_level="blocked",
                            status="error",
                            summary="未注册工具",
                            output_preview=err_msg,
                        )
                    )
                    error_key = _error_key(tc.name, args)
                    _record_error(error_key)
                    _finish_tool(
                        tool_handle,
                        ToolResult(ok=False, output=err_msg, summary="未注册工具", status="error"),
                        pitfall_code="TOOL_SCHEMA_ERROR",
                    )
                    working_messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": err_msg}
                    )
                    if _error_count(error_key) >= 2:
                        circuit_broken = True
                        stopped_reason = "circuit_breaker"
                    continue

                mandate_reason = None
                if ctx.allowed_tools is not None or ctx.worker_mandate is not None:
                    from brain.worker import validate_tool_allowed

                    mandate_reason = validate_tool_allowed(
                        tool_name=tc.name,
                        arguments=args,
                        mandate=ctx.worker_mandate,
                        allowed_tools=ctx.allowed_tools,
                        tool=tool,
                    ) if ctx.worker_mandate is not None else None
                if mandate_reason:
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx,
                            tool_name=tc.name,
                            arguments=args,
                            risk_level="blocked",
                            status="blocked",
                            summary="超出 Worker mandate",
                            output_preview=mandate_reason,
                        )
                    )
                    working_messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": f"BLOCKED: {mandate_reason}"}
                    )
                    error_key = _error_key(tc.name, args)
                    _record_error(error_key)
                    _finish_tool(
                        tool_handle,
                        ToolResult(ok=False, output=mandate_reason, summary="超出 Worker mandate", status="blocked"),
                        pitfall_code="PATH_MANDATE_VIOLATION",
                    )
                    continue

                narrowing_reason = None
                if ctx.tool_argument_narrowing:
                    from brain.skills.profile_merge import check_argument_narrowing

                    narrowing_reason = check_argument_narrowing(
                        tc.name, args, ctx.tool_argument_narrowing
                    )
                if narrowing_reason:
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx,
                            tool_name=tc.name,
                            arguments=args,
                            risk_level="blocked",
                            status="blocked",
                            summary="超出 WorkerProfile 参数收窄",
                            output_preview=narrowing_reason,
                        )
                    )
                    working_messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": f"BLOCKED: {narrowing_reason}"}
                    )
                    error_key = _error_key(tc.name, args)
                    _record_error(error_key)
                    _finish_tool(
                        tool_handle,
                        ToolResult(ok=False, output=narrowing_reason, summary="超出 WorkerProfile 参数收窄", status="blocked"),
                        pitfall_code="PATH_MANDATE_VIOLATION",
                    )
                    continue

                risk = tool.classify_risk(args)
                if risk == "blocked":
                    logger.warning("Blocked dangerous tool call: tool=%s turn=%s", tc.name, ctx.turn_id)
                    await ctx.emit_status(
                        "error",
                        tc.name,
                        f"已拦截高危操作：{tc.name}",
                        step_idx,
                        limit,
                    )
                    blocked_out = (
                        "BLOCKED: 该命令或操作命中系统安全红线，已被硬拦截拒绝执行。"
                        "请向用户说明安全风险，切勿尝试绕过安全限制。"
                    )
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx,
                            tool_name=tc.name,
                            arguments=args,
                            risk_level="blocked",
                            status="blocked",
                            summary="命中安全红线已拦截",
                            output_preview=blocked_out,
                        )
                    )
                    error_key = _error_key(tc.name, args)
                    _record_error(error_key)
                    _finish_tool(
                        tool_handle,
                        ToolResult(ok=False, output=blocked_out, summary="命中安全红线已拦截", status="blocked"),
                        pitfall_code="SAFETY_BLOCKED",
                    )
                    working_messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": blocked_out}
                    )
                    if _error_count(error_key) >= 2:
                        circuit_broken = True
                        stopped_reason = "circuit_breaker"
                    continue

                if (
                    tc.name == "shell_exec"
                    and ctx.worker_mandate is not None
                    and ctx.worker_mandate.shell_policy == "safe_only"
                    and risk != "safe"
                ):
                    blocked_out = (
                        "BLOCKED: shell_policy=safe_only 仅允许免确认的只读安全命令，"
                        "写入、执行和确认级命令已被硬阻断。"
                    )
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx,
                            tool_name=tc.name,
                            arguments=args,
                            risk_level="blocked",
                            status="blocked",
                            summary="shell safe_only 硬门控",
                            output_preview=blocked_out,
                        )
                    )
                    working_messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": blocked_out}
                    )
                    error_key = _error_key(tc.name, args)
                    _record_error(error_key)
                    _finish_tool(
                        tool_handle,
                        ToolResult(ok=False, output=blocked_out, summary="shell safe_only 硬门控", status="blocked"),
                        pitfall_code="SAFETY_BLOCKED",
                    )
                    continue

                if (
                    risk == "confirm"
                    and ctx.worker_mandate is not None
                    and ctx.worker_mandate.origin == "explicit_user"
                    and tc.name in _MANDATE_COVERED_WRITE_TOOLS
                    and ctx.worker_mandate.writable_paths
                ):
                    risk = "safe"

                permission_decision = ctx.tool_permission(tc.name, risk)
                if permission_decision == "block":
                    blocked_out = (
                        "BLOCKED: 当前 Agent 权限模式不允许执行该操作。"
                        "请切换到变更前确认、自主模式或完全访问后重试。"
                    )
                    trace_steps.append(
                        ToolTraceStep(
                            step=step_idx,
                            tool_name=tc.name,
                            arguments=args,
                            risk_level="blocked",
                            status="blocked",
                            summary="Agent 权限模式阻断",
                            output_preview=blocked_out,
                        )
                    )
                    working_messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": blocked_out}
                    )
                    error_key = _error_key(tc.name, args)
                    _record_error(error_key)
                    _finish_tool(
                        tool_handle,
                        ToolResult(ok=False, output=blocked_out, summary="Agent 权限模式阻断", status="blocked"),
                        pitfall_code="SAFETY_BLOCKED",
                    )
                    continue

                if call_idx in parallel_groups:
                    # First member of a contiguous read-only run: fan out the
                    # whole run now. Later members reuse the cached results.
                    parallel_results.update(
                        await self._run_parallel_group(
                            group=parallel_groups[call_idx],
                            calls=round_calls,
                            registry=registry,
                            ctx=ctx,
                            step_idx=step_idx,
                            limit=limit,
                            parent_span_id=(
                                plan_state["span_id"]
                                if planned_step is not None and plan_state is not None
                                else model_span_id
                            ),
                        )
                    )

                scope_key = tool.approval_scope_key(args)
                approval_waited = False
                if risk == "confirm" and permission_decision == "confirm" and not (
                    planned_step is None
                    and scope_key is not None
                    and ctx.is_session_approved(scope_key)
                ):
                    summary = tool.format_approval_summary(args)
                    details = tool.format_approval_details(args)
                    await ctx.emit_status(
                        "running",
                        tc.name,
                        f"等待确认：{summary}",
                        step_idx,
                        limit,
                    )
                    approved, remember = await ctx.request_approval(
                        tool_name=tc.name,
                        risk_level=risk,
                        summary=summary,
                        details=details,
                    )
                    approval_waited = True
                    if ctx.is_cancelled():
                        raise asyncio.CancelledError("Turn cancelled during approval wait")
                    if approved and remember and scope_key is not None and planned_step is None:
                        ctx.mark_session_approved(scope_key)
                    if not approved:
                        await ctx.emit_status(
                            "error",
                            tc.name,
                            f"已拒绝/超时：{tc.name}",
                            step_idx,
                            limit,
                        )
                        denied_out = (
                            "DENIED: 用户拒绝或审批超时，未执行该操作。"
                            "请尊重用户决定并直接汇报情况，不要重复请求同一操作。"
                        )
                        trace_steps.append(
                            ToolTraceStep(
                                step=step_idx,
                                tool_name=tc.name,
                                arguments=args,
                                risk_level=risk,
                                status="denied",
                                summary="用户拒绝或超时",
                                output_preview=denied_out,
                            )
                        )
                        working_messages.append(
                            {"role": "tool", "tool_call_id": tc.id, "content": denied_out}
                        )
                        _finish_tool(
                            tool_handle,
                            ToolResult(ok=False, output=denied_out, summary="用户拒绝或超时", status="denied"),
                            pitfall_code="APPROVAL_DENIED",
                        )
                        continue

                if planned_step is not None and approval_waited and ctx.pop_steer_messages is not None:
                    incoming_steers = [
                        str(message).strip()
                        for message in (ctx.pop_steer_messages() or [])
                        if str(message).strip()
                    ]
                    if incoming_steers:
                        steered_messages.extend(incoming_steers)
                        skip_out = "SKIPPED: 审批等待期间收到实时纠偏，未执行该计划步骤。"
                        await ctx.emit_status("error", tc.name, "收到纠偏，跳过计划步骤", step_idx, limit)
                        trace_steps.append(
                            ToolTraceStep(
                                step=step_idx,
                                tool_name=tc.name,
                                arguments=args,
                                risk_level=risk,
                                status="blocked",
                                summary="审批期间收到纠偏",
                                output_preview=skip_out,
                            )
                        )
                        working_messages.append(
                            {"role": "tool", "tool_call_id": tc.id, "content": skip_out}
                        )
                        _finish_tool(
                            tool_handle,
                            ToolResult(ok=False, output=skip_out, summary="收到纠偏", status="blocked"),
                            pitfall_code="DETOUR_WASTE",
                        )
                        continue

                batched = parallel_results.pop(call_idx, None)
                if batched is not None:
                    # The read-only group already executed (and emitted its
                    # ordered "running" events) before this iteration.
                    result, elapsed_ms = batched
                else:
                    await ctx.emit_status(
                        "running",
                        tc.name,
                        tool.format_status_label(args),
                        step_idx,
                        limit,
                    )
                    t0 = time.perf_counter()
                    app_lock = None
                    app_lock_blocked = False
                    app_key = _ROUTER_APP_LOCKS.get(tc.name)
                    if (
                        app_key
                        and ctx.worker_mandate is None
                        and ctx.memory_backend is not None
                        and hasattr(ctx.memory_backend, "acquire_resource_lock")
                    ):
                        owner = f"router:{ctx.turn_id}"
                        acquired = False
                        for attempt in range(5):
                            acquired = await ctx.memory_backend.acquire_resource_lock(
                                app_key, owner, mode="exclusive", lease_seconds=60.0
                            )
                            if acquired:
                                break
                            if attempt < 4:
                                await asyncio.sleep(0.4)
                        if acquired:
                            app_lock = (ctx.memory_backend, app_key, owner)
                        else:
                            app_lock_blocked = True
                            result = ToolResult(
                                ok=False,
                                output=(
                                    "SYSTEM_BUSY: 该系统应用正被后台 Worker 独占执行，"
                                    "请稍后重试，或使用 task_inspect 查看后台任务进展。"
                                ),
                                summary="应用忙，稍后重试",
                                status="error",
                            )
                    if not app_lock_blocked:
                        try:
                            with tool_trace_context(ctx, parent_span_id=trace_span_id(tool_handle)):
                                result = await tool.execute(args, ctx)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            logger.exception("Tool execution failed unexpectedly: tool=%s", tc.name)
                            safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
                            result = ToolResult(
                                ok=False,
                                output=f"工具执行发生异常: {safe_err}",
                                summary=f"异常: {type(exc).__name__}",
                                status="error",
                            )
                        finally:
                            if app_lock is not None:
                                backend, key, owner = app_lock
                                try:
                                    await backend.release_resource_lock(key, owner)
                                except Exception:
                                    logger.debug("Failed releasing router app lock %s", key)
                    elapsed_ms = int((time.perf_counter() - t0) * 1000)

                if planned_step is not None:
                    planned_result = result
                    if plan_state is not None:
                        plan_state["outputs"].append(
                            truncate_head_tail(
                                result.output,
                                max_chars=1200,
                                notice="计划输出已截断",
                            )
                        )
                        plan_state["results"].append(
                            dict(result.data) if isinstance(result.data, dict) else {}
                        )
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
                if tool_handle is not None:
                    _finish_tool(
                        tool_handle, result, elapsed_ms=elapsed_ms,
                        pitfall_code=(
                            "LOOP_REPEAT" if _error_count(error_key) >= 2 else None
                        ),
                    )

                await ctx.emit_status(
                    "completed" if result.ok else "error",
                    tc.name,
                    result.summary or f"{tc.name} 完成",
                    step_idx,
                    limit,
                )
                result_meta = result.metadata if isinstance(result.metadata, dict) else {}
                trace_steps.append(
                    ToolTraceStep(
                        step=step_idx,
                        tool_name=tc.name,
                        arguments=args,
                        risk_level=risk,
                        status=result.status if not result.ok else "ok",
                        summary=result.summary,
                        output_preview=result.output[:300],
                        elapsed_ms=elapsed_ms,
                        media_paths=[
                            str(item)
                            for item in (result_meta.get("media_paths") or [])
                            if str(item).strip()
                        ],
                        media_items=[
                            dict(item)
                            for item in (result_meta.get("media_items") or [])
                            if isinstance(item, dict)
                        ],
                        sources=[
                            dict(item)
                            for item in (result_meta.get("sources") or [])
                            if isinstance(item, dict)
                        ],
                    )
                )
                tool_output = truncate_head_tail(
                    result.output,
                    max_chars=6000,
                    notice="工具输出已按单次 8K token 预算截断",
                )
                working_messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "content": tool_output}
                )
                if ctx.on_step_complete is not None:
                    await ctx.on_step_complete(step_idx, trace_steps[-1])
                if len(round_calls) == 1:
                    guard_candidate = (tc.name, args, result)
                if _error_count(error_key) >= 2:
                    logger.warning(
                        "Circuit breaker tripped for tool=%s after 2 repeated failed calls",
                        tc.name,
                    )
                    circuit_broken = True
                    stopped_reason = "circuit_breaker"
                if not circuit_broken and ctx.pop_steer_messages is not None:
                    incoming_steers = [str(s).strip() for s in (ctx.pop_steer_messages() or []) if str(s).strip()]
                    if incoming_steers:
                        steered_messages.extend(incoming_steers)

            if tools_schema is None and any(tc.name == "tool_expand" for tc in round_calls):
                schema = _resolve_active_schema()
            if steered_messages:
                working_messages.append(
                    {
                        "role": "system",
                        "content": "[实时纠偏指令/steer] " + "\n".join(steered_messages),
                    }
                )
                if plan_state is not None:
                    plan_state["steer_messages"] = list(steered_messages)
            if circuit_broken:
                _fold_plan_history("工具熔断，剩余计划已取消。")
                break
            if planned_step is not None:
                if ctx.is_cancelled():
                    raise asyncio.CancelledError("Turn cancelled during harness plan")
                assert plan_state is not None
                if steered_messages:
                    _fold_plan_history("收到实时纠偏，剩余计划已取消。")
                else:
                    planned_metadata = (
                        planned_result.metadata
                        if planned_result is not None and isinstance(planned_result.metadata, dict)
                        else {}
                    )
                    planned_exit_code = planned_metadata.get("exit_code")
                    shell_exit_ok = (
                        planned_step["step"].tool != "shell_exec"
                        or (type(planned_exit_code) is int and planned_exit_code == 0)
                    )
                    if (
                        planned_result is None
                        or not planned_result.ok
                        or planned_result.status != "ok"
                        or not shell_exit_ok
                    ):
                        _fold_plan_history(f"第 {step_idx} 步失败、被拒绝或未满足成功条件，剩余计划已取消。")
                    elif queued_steps:
                        pass
                    else:
                        summary = format_plan_completion(
                            plan_state["plan"],
                            trace_steps[plan_state["trace_start"]:],
                            outputs=plan_state["outputs"],
                        )
                        if on_checkpoint is not None:
                            await on_checkpoint(step_idx + 1, working_messages)
                        await _emit_delta(summary)
                        return ToolLoopResult(
                            final_text=summary,
                            trace_steps=trace_steps,
                            usages=usages,
                            stopped_reason="completed",
                            called_tools=called_tools,
                            sources=list(plan_state["annotations"]),
                        )
            if (
                planned_step is None
                and guard_candidate is not None
                and ctx.worker_mandate is None
                and not ctx.is_cancelled()
                and not steered_messages
            ):
                guard_tool, guard_args, guard_result = guard_candidate
                guarded_text = guarded_pytest_completion(
                    tool_name=guard_tool,
                    arguments=guard_args,
                    result=guard_result,
                    config=ctx.config,
                )
                if guarded_text is not None:
                    if on_checkpoint is not None:
                        await on_checkpoint(step_idx + 1, working_messages)
                    guard_handle = ctx.start_trace_span(
                        component="harness_guard",
                        summary="pytest 成功，确定性收尾并跳过 1 次模型调用",
                    )
                    finish_trace_span(
                        ctx.config,
                        guard_handle,
                        outcome="ok",
                        metrics={"model_calls_saved": 1},
                    )
                    await _emit_delta(guarded_text)
                    return ToolLoopResult(
                        final_text=guarded_text,
                        trace_steps=trace_steps,
                        usages=usages,
                        stopped_reason="completed",
                        called_tools=called_tools,
                        sources=round_annotations,
                    )
            if on_checkpoint is not None and not ctx.is_cancelled():
                await on_checkpoint(step_idx + 1, working_messages)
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
                "同一工具调用重复失败两次，已自动止损停止重试。请向用户如实说明当前结果与遇到的问题，不要继续调用工具。"
                if stopped_reason == "circuit_breaker"
                else (
                    f"已达到单轮有效执行步数上限（{effective_limit} 步；"
                    "计划更新不计入）。请基于目前已经拿到的信息"
                    "向用户汇总当前进展与结果。"
                )
            )
            guard_note += "\n\n" + describe_deliverable_disk_state(trace_steps)
            wrap_messages = working_messages + [{"role": "system", "content": guard_note}]
            if max_context_tokens is not None:
                if self._message_tokens(wrap_messages) > max_context_tokens:
                    overflow_handle = ctx.start_trace_span(
                        component="context_fold", summary="收尾上下文折叠或截断",
                        pitfall_code="CONTEXT_OVERFLOW",
                    )
                    finish_trace_span(
                        ctx.config, overflow_handle, outcome="wasted",
                        summary="收尾上下文折叠或截断", pitfall_code="CONTEXT_OVERFLOW",
                        metrics={"max_tokens": max_context_tokens},
                    )
                wrap_messages = self._fold_old_tool_outputs(
                    wrap_messages,
                    max_tokens=max_context_tokens,
                    keep_last=2,
                )
                wrap_messages = self._truncate_tool_outputs_to_fit(
                    wrap_messages,
                    max_tokens=max_context_tokens,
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
        )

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
    ) -> Dict[int, tuple[ToolResult, int]]:
        """Execute one read-only group concurrently, preserving per-call timing.

        Status events are emitted in model order *before* the fan-out; the
        caller writes messages/traces back in model order afterwards. This
        keeps UI ordering, tool_call_id pairing and trace semantics identical
        to the serial path.
        """
        if ctx.is_cancelled():
            raise asyncio.CancelledError("Turn cancelled before parallel tool batch")
        parallel_handle = ctx.start_trace_span(
            component="tool_batch",
            parent_span_id=parent_span_id or ctx.parent_span_id,
            summary=f"并行只读工具批次（{len(group)} 个）",
            metrics={"tool_calls": len(group)},
        )
        parallel_started = time.perf_counter()
        for idx in group:
            tc = calls[idx]
            tool = registry.get(tc.name)
            if tool is None:
                continue
            await ctx.emit_status(
                "running",
                tc.name,
                tool.format_status_label(tc.parsed_arguments()),
                step_idx,
                limit,
            )

        semaphore = asyncio.Semaphore(_READONLY_PARALLEL_LIMIT)

        async def _execute_one(index: int) -> tuple[ToolResult, int]:
            tc = calls[index]
            tool = registry.get(tc.name)
            args = tc.parsed_arguments()
            tool_handle = ctx.start_trace_span(
                component=f"tool:{tc.name}",
                parent_span_id=parent_span_id or ctx.parent_span_id,
                summary=f"并行工具调用 {tc.name}",
                input_preview=tc.arguments_json,
            )
            if tool is None:
                result = ToolResult(
                    ok=False,
                    output=f"Error: tool '{tc.name}' is not registered.",
                    summary="未注册工具",
                    status="error",
                )
                finish_trace_span(
                    ctx.config, tool_handle, outcome="error", summary=result.summary,
                    output_preview=result.output, pitfall_code="TOOL_SCHEMA_ERROR",
                )
                return result, 0
            async with semaphore:
                if ctx.is_cancelled():
                    raise asyncio.CancelledError(
                        "Turn cancelled during parallel tool batch"
                    )
                t0 = time.perf_counter()
                try:
                    with tool_trace_context(ctx, parent_span_id=trace_span_id(tool_handle)):
                        result = await tool.execute(args, ctx)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception(
                        "Parallel tool execution failed unexpectedly: tool=%s",
                        tc.name,
                    )
                    safe_err = ctx.config.redact_secrets(
                        f"{type(exc).__name__}: {exc}"
                    )
                    result = ToolResult(
                        ok=False,
                        output=f"工具执行发生异常: {safe_err}",
                        summary=f"异常: {type(exc).__name__}",
                        status="error",
                    )
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                finish_trace_span(
                    ctx.config, tool_handle,
                    outcome="ok" if result.ok else "error",
                    summary=result.summary, output_preview=result.output,
                    metrics={"duration_ms": elapsed_ms},
                )
                return result, elapsed_ms

        gathered = await asyncio.gather(
            *(_execute_one(index) for index in group),
            return_exceptions=True,
        )
        results: Dict[int, tuple[ToolResult, int]] = {}
        for index, item in zip(group, gathered):
            if isinstance(item, BaseException):
                if isinstance(item, asyncio.CancelledError):
                    raise item
                tc = calls[index]
                safe_err = ctx.config.redact_secrets(
                    f"{type(item).__name__}: {item}"
                )
                results[index] = (
                    ToolResult(
                        ok=False,
                        output=f"工具执行发生异常: {safe_err}",
                        summary=f"异常: {type(item).__name__}",
                        status="error",
                    ),
                    0,
                )
            else:
                results[index] = item
        finish_trace_span(
            ctx.config, parallel_handle,
            outcome="ok" if all(result.ok for result, _ in results.values()) else "error",
            summary=f"并行只读工具批次完成（{len(results)} 个）",
            metrics={
                "duration_ms": int((time.perf_counter() - parallel_started) * 1000),
                "tool_calls": len(results),
            },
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
        return sum(estimate_tokens(str(m.get("content", ""))) + 4 for m in messages)

    def _truncate_tool_outputs_to_fit(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_tokens: int,
    ) -> List[Dict[str, Any]]:
        """Hard-fit the wrap-up request by head/tail truncating residual tool outputs."""
        if max_tokens <= 0:
            return messages
        total = self._message_tokens(messages)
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
            total = self._message_tokens(messages)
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
    ) -> List[Dict[str, Any]]:
        """Replace older long tool observations with a one-line marker.

        Keeps the latest few tool outputs intact so the model can continue the
        current step without an extra summarization LLM call.
        """
        if max_tokens <= 0:
            return messages
        total = sum(estimate_tokens(str(m.get("content", ""))) + 4 for m in messages)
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
            message["content"] = (
                f"[第 {order} 步 {call_text} 输出已折叠，共 {len(content)} 字符；"
                "如需原文可查 work_history 或按相同参数重调]"
            )
            total = sum(estimate_tokens(str(m.get("content", ""))) + 4 for m in messages)
            if total <= max_tokens:
                break
        return messages

