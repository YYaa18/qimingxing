from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional

from brain.llm.gateway import resolve_fast_worker_slot
from brain.prompts import current_local_time_anchor
from brain.tools.base import (
    Tool,
    ToolExecutionContext,
    ToolResult,
    current_tool_trace,
    finish_trace_span,
    trace_span_id,
)
from brain.tools.orchestration_tools import (
    MAX_SUBAGENT_DEPTH,
    build_readonly_subagent_mandate,
    build_readonly_subagent_registry,
)
from brain.tools.registry import ToolRegistry
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.batch_map")

MAX_BATCH_MAP_ITEMS = 20
MAX_BATCH_MAP_CONCURRENCY = 6
DEFAULT_BATCH_MAP_CONCURRENCY = 4
MAX_STEPS_PER_ITEM = 5
DEFAULT_STEPS_PER_ITEM = 3
DEFAULT_ITEM_TIMEOUT_SEC = 90.0
_PER_ITEM_OUTPUT_CAP = 1200

_BATCH_MAP_SYSTEM_PROMPT = (
    "你是启明星并行扇出（batch_map）子执行器，只负责处理分配给你的单个条目。\n"
    "硬约束：\n"
    "1. 你仅拥有只读检索/读取工具，禁止尝试修改文件或调用不存在的工具；\n"
    "2. 紧扣指令处理当前这 1 个条目，直接输出精炼、结构化的结论，严禁寒暄或复述过程；\n"
    "3. 信息缺失或工具失败时如实标注缺失原因，严禁编造。"
)


def _format_item_input(item: Any, idx: int) -> tuple[str, str]:
    """Return `(short_label, rendered_payload)` for a map item."""
    if isinstance(item, dict):
        label = str(
            item.get("label")
            or item.get("title")
            or item.get("name")
            or item.get("path")
            or item.get("url")
            or f"item-{idx}"
        ).strip()[:60]
        body = json.dumps(item, ensure_ascii=False, indent=2)
        return label, body
    text = str(item or "").strip()
    label = (text.splitlines()[0] if text else f"item-{idx}")[:60]
    return label, text


class BatchMapTool(Tool):
    """Read-only Map-Reduce fan-out engine for processing 2..20 independent items in parallel."""

    name = "batch_map"
    description = (
        "对多个独立条目（如多份文档/PDF/网页/子主题）进行只读并发扇出处理（Map-Reduce）。"
        "每个条目在独立轻量上下文中并行执行并汇总结果，显著加速大批量调研与多文件提取。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "instruction": {
                "type": "string",
                "description": "应用到每个条目的统一处理指令（清晰描述需要提取或分析的字段）",
            },
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_BATCH_MAP_ITEMS,
                "items": {},
                "description": "待并行处理的独立条目列表（字符串或对象，最多 20 项）",
            },
            "output_format": {
                "type": "string",
                "description": "可选，每个条目的输出格式约束（如简洁要点或 JSON 字段列表）",
            },
            "max_concurrency": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_BATCH_MAP_CONCURRENCY,
                "description": f"最大并发路数，默认 {DEFAULT_BATCH_MAP_CONCURRENCY}，最高 {MAX_BATCH_MAP_CONCURRENCY}",
            },
            "max_steps_per_item": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_STEPS_PER_ITEM,
                "description": f"单条目最大工具步数，默认 {DEFAULT_STEPS_PER_ITEM}，最高 {MAX_STEPS_PER_ITEM}",
            },
        },
        "required": ["instruction", "items"],
    }

    def __init__(
        self,
        *,
        parent_registry: ToolRegistry,
        profile_name: Optional[str] = None,
        result_cache: Optional[Any] = None,
    ) -> None:
        self._parent_registry = parent_registry
        self._profile_name = profile_name
        self._result_cache = result_cache

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        raw_items = arguments.get("items")
        count = len(raw_items) if isinstance(raw_items, list) else 0
        return f"正在并行扇出处理 {count} 个条目…" if count else "正在并行扇出处理…"

    def _resolve_sub_profile(self, ctx: ToolExecutionContext) -> Optional[str]:
        fast_slot = resolve_fast_worker_slot(ctx.config) if ctx.config is not None else None
        if fast_slot:
            return fast_slot
        return self._profile_name

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        if ctx.worker_mandate is None:
            return ToolResult(
                ok=False,
                output="batch_map 仅允许在后台 Worker 隔离任务中使用，前台对话请改用 task_dispatch。",
                summary="仅限后台 Worker 使用",
                status="error",
            )
        if int(getattr(ctx, "subagent_depth", 0)) >= MAX_SUBAGENT_DEPTH:
            return ToolResult(
                ok=False,
                output="已达并行子代理最大嵌套深度（1 层），禁止递归扇出。",
                summary="禁止递归扇出",
                status="error",
            )
        instruction = str(arguments.get("instruction") or "").strip()
        if not instruction:
            return ToolResult(
                ok=False,
                output="instruction 不能为空。",
                summary="缺少处理指令",
                status="error",
            )
        raw_items = arguments.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            return ToolResult(
                ok=False,
                output="items 必须是非空数组。",
                summary="缺少待处理条目",
                status="error",
            )
        if len(raw_items) > MAX_BATCH_MAP_ITEMS:
            return ToolResult(
                ok=False,
                output=(
                    f"单次 batch_map 条目数超过上限（收到 {len(raw_items)} 项，最多 {MAX_BATCH_MAP_ITEMS} 项），"
                    "请分批调用。"
                ),
                summary="超出批量上限",
                status="error",
            )
        if ctx.llm_router is None:
            return ToolResult(
                ok=False,
                output="LLM Router 未挂载，无法启动并行扇出。",
                summary="Router 未就绪",
                status="error",
            )

        output_format = str(arguments.get("output_format") or "").strip()
        try:
            max_conc = int(arguments.get("max_concurrency") or DEFAULT_BATCH_MAP_CONCURRENCY)
        except (TypeError, ValueError):
            max_conc = DEFAULT_BATCH_MAP_CONCURRENCY
        max_conc = max(1, min(MAX_BATCH_MAP_CONCURRENCY, max_conc))

        try:
            steps_per_item = int(arguments.get("max_steps_per_item") or DEFAULT_STEPS_PER_ITEM)
        except (TypeError, ValueError):
            steps_per_item = DEFAULT_STEPS_PER_ITEM
        steps_per_item = max(1, min(MAX_STEPS_PER_ITEM, steps_per_item))

        from brain.tools.executor import ToolExecutor

        sub_profile = self._resolve_sub_profile(ctx)
        parent_span = current_tool_trace().get("parent_span_id") or ctx.parent_span_id
        semaphore = asyncio.Semaphore(max_conc)
        total = len(raw_items)
        completed_counter = 0
        counter_lock = asyncio.Lock()

        async def _run_item(idx: int, raw_item: Any) -> Dict[str, Any]:
            nonlocal completed_counter
            label, payload = _format_item_input(raw_item, idx)
            sub_mandate = build_readonly_subagent_mandate(
                ctx.worker_mandate,
                max_steps=steps_per_item,
            )
            sub_registry = build_readonly_subagent_registry(
                self._parent_registry,
                sub_mandate,
            )
            item_timeout = min(DEFAULT_ITEM_TIMEOUT_SEC, float(sub_mandate.max_wall_seconds))
            started = time.perf_counter()

            async with semaphore:
                if ctx.is_cancelled():
                    raise asyncio.CancelledError("Parent task cancelled during batch_map")
                sub_ctx = ToolExecutionContext(
                    turn_id=f"{ctx.turn_id}:map{idx}",
                    session_id=ctx.session_id,
                    config=ctx.config,
                    llm_router=ctx.llm_router,
                    memory_backend=ctx.memory_backend,
                    context_store=ctx.context_store,
                    cancel_event=ctx.cancel_event,
                    session_approved_tools=set(),
                    on_status=None,
                    on_approval=None,
                    on_ask_user=None,
                    on_ui_command=None,
                    on_host_capability=ctx._on_host_capability,
                    on_surface_action=None,
                    usage_collector=ctx.usage_collector,
                    task_runner=None,
                    allowed_tools={t.name for t in sub_registry.list_tools()},
                    worker_mandate=sub_mandate,
                    worker_record=ctx.worker_record,
                    tool_argument_narrowing=ctx.tool_argument_narrowing,
                    trace_emitter=ctx.trace_emitter,
                    trace_id=ctx.trace_id,
                    origin_turn_id=ctx.origin_turn_id,
                    ticket_id=ctx.ticket_id,
                    branch=ctx.branch,
                    run_mode=ctx.run_mode,
                    injected_skill_ids=list(ctx.injected_skill_ids),
                    parent_span_id=parent_span,
                    subagent_depth=int(getattr(ctx, "subagent_depth", 0)) + 1,
                    plugin_scope=getattr(ctx, "plugin_scope", None),
                    plugin_hook_bus=getattr(ctx, "plugin_hook_bus", None),
                )
                user_prompt = (
                    f"【处理指令】\n{instruction}\n\n"
                    f"【当前条目 #{idx}/{total}】\n{payload}"
                )
                if output_format:
                    user_prompt += f"\n\n【输出格式要求】\n{output_format}"
                sub_messages = [
                    {
                        "role": "system",
                        "content": f"{_BATCH_MAP_SYSTEM_PROMPT}\n\n{current_local_time_anchor()}",
                    },
                    {"role": "user", "content": user_prompt},
                ]
                sub_executor = ToolExecutor(
                    ctx.llm_router,
                    result_cache=self._result_cache,
                )
                outcome: Dict[str, Any]
                try:
                    loop_res = await asyncio.wait_for(
                        sub_executor.run(
                            messages=sub_messages,
                            registry=sub_registry,
                            ctx=sub_ctx,
                            profile_name=sub_profile,
                            max_steps=sub_mandate.max_steps,
                            max_context_tokens=12000,
                        ),
                        timeout=item_timeout,
                    )
                    ok = loop_res.stopped_reason not in ("budget_exceeded", "circuit_breaker")
                    outcome = {
                        "index": idx,
                        "label": label,
                        "ok": ok,
                        "stopped_reason": loop_res.stopped_reason,
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                        "output": str(loop_res.final_text or "").strip()[:_PER_ITEM_OUTPUT_CAP],
                    }
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    outcome = {
                        "index": idx,
                        "label": label,
                        "ok": False,
                        "stopped_reason": "timeout",
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                        "output": f"子条目超时（>{int(item_timeout)}s）",
                    }
                except Exception as exc:
                    safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
                    logger.debug("batch_map item #%d (%s) failed: %s", idx, label, safe_err)
                    outcome = {
                        "index": idx,
                        "label": label,
                        "ok": False,
                        "stopped_reason": "error",
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                        "output": f"执行异常: {safe_err}",
                    }

            async with counter_lock:
                completed_counter += 1
                done_now = completed_counter
            try:
                await ctx.emit_status(
                    "running",
                    self.name,
                    f"并行扇出：已完成 {done_now}/{total} 项…",
                    None,
                    None,
                )
            except Exception:
                pass
            return outcome

        batch_started = time.perf_counter()
        batch_handle = ctx.start_trace_span(
            component="subagent:batch_map",
            phase="execute",
            parent_span_id=parent_span,
            summary=f"并行扇出 {total} 项（并发 {max_conc}）",
            metrics={"total_items": total, "max_concurrency": max_conc},
        )
        try:
            results = await asyncio.gather(
                *(_run_item(i, item) for i, item in enumerate(raw_items, start=1))
            )
        except asyncio.CancelledError:
            finish_trace_span(
                ctx.config,
                batch_handle,
                outcome="error",
                summary=f"并行扇出已取消（{completed_counter}/{total}）",
                metrics={"duration_ms": int((time.perf_counter() - batch_started) * 1000)},
            )
            raise

        results.sort(key=lambda r: int(r["index"]))
        succeeded = sum(1 for r in results if r["ok"])
        failed = total - succeeded
        elapsed_ms = int((time.perf_counter() - batch_started) * 1000)
        finish_trace_span(
            ctx.config,
            batch_handle,
            outcome="ok" if succeeded > 0 else "error",
            summary=f"并行扇出完成：成功 {succeeded}/{total}，失败 {failed}",
            metrics={
                "duration_ms": elapsed_ms,
                "total_items": total,
                "succeeded": succeeded,
                "failed": failed,
            },
        )

        lines = [
            f"并行扇出完成（成功 {succeeded} / 失败 {failed} / 共 {total} 项，耗时 {elapsed_ms / 1000:.1f}s）："
        ]
        for item in results:
            tag = "OK" if item["ok"] else f"FAILED:{item['stopped_reason']}"
            lines.append(f"\n### [{item['index']}] {item['label']} ({tag})\n{item['output']}")

        return ToolResult(
            ok=succeeded > 0,
            output="\n".join(lines),
            summary=f"并行扇出 {succeeded}/{total} 成功",
            status="ok" if succeeded > 0 else "error",
            metadata={
                "total": total,
                "succeeded": succeeded,
                "failed": failed,
                "elapsed_ms": elapsed_ms,
                "items": results,
            },
        )
