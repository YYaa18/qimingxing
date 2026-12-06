from __future__ import annotations

from typing import Any, Dict

from brain.context_builder import estimate_tokens, truncate_to_tokens
from brain.telemetry.digest import build_model_trace_digest
from brain.tools.base import Tool, ToolExecutionContext, ToolResult


class TraceInspectTool(Tool):
    name = "trace_inspect"
    description = (
        "只读查询当前或指定任务的踩坑摘要，或指定 Worker 近 7 天高频踩坑；"
        "用于返工、排障和失败恢复，单任务最多调用 2 次。"
    )
    default_risk = "safe"
    parameters_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["task_pitfalls", "worker_top_pitfalls"],
            },
            "trace_id": {"type": "string", "maxLength": 80},
            "task_id": {"type": "string", "maxLength": 80},
            "worker_slug": {"type": "string", "maxLength": 64},
            "window": {"type": "string", "enum": ["24h", "7d"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        "required": ["mode"],
    }

    def __init__(self) -> None:
        self._query_service: Any = None
        self._counts: Dict[str, int] = {}

    def set_query_service(self, query_service: Any) -> None:
        self._query_service = query_service

    def _reserve(self, key: str) -> bool:
        count = self._counts.get(key, 0)
        if count >= 2:
            return False
        self._counts[key] = count + 1
        return True

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        if self._query_service is None:
            return ToolResult(ok=False, output="Trace 查询服务不可用", summary="Trace 不可用", status="error")
        key = str(
            getattr(ctx, "trace_id", "")
            or getattr(ctx.worker_record, "task_id", "")
            or ctx.turn_id
        )
        if not self._reserve(key):
            return ToolResult(
                ok=False,
                output="BLOCKED: 当前任务已用完 2 次 trace_inspect 配额。",
                summary="Trace 查询超限",
                status="blocked",
            )
        mode = str(arguments.get("mode") or "")
        if mode == "task_pitfalls":
            trace_id = str(arguments.get("trace_id") or "").strip()
            task_id = str(arguments.get("task_id") or "").strip()
            if not trace_id and task_id:
                resolver = getattr(self._query_service, "resolve_trace_id_by_task", None)
                if callable(resolver):
                    trace_id = str(await resolver(task_id) or "").strip()
                else:
                    resolved = await self._query_service.get_by_task(task_id)
                    if isinstance(resolved, dict):
                        trace_id = str(resolved.get("trace_id") or "").strip()
                    else:
                        trace_id = str(resolved or "").strip()
            if not trace_id:
                return ToolResult(ok=False, output="缺少 trace_id 或有效 task_id", summary="参数不足", status="error")
            trace = await self._query_service.get_trace(trace_id, include_abandoned=True, limit=200)
            text = build_model_trace_digest(
                trace.get("spans") or [], budget_tokens=1500, focus="pitfalls"
            )
        elif mode == "worker_top_pitfalls":
            slug = str(arguments.get("worker_slug") or "").strip()
            if not slug:
                return ToolResult(ok=False, output="缺少 worker_slug", summary="参数不足", status="error")
            days = 1 if arguments.get("window") == "24h" else 7
            analytics = await self._query_service.analytics(window_days=days, worker_slug=slug)
            text = json_dumps_compact(analytics)
            text = truncate_to_tokens(text, 1500, estimate_tokens)
        else:
            return ToolResult(ok=False, output="未知 mode", summary="参数错误", status="error")
        return ToolResult(
            ok=True,
            output=text,
            summary="已返回脱敏 Trace 摘要",
            status="ok",
            metadata={"trace_inspect": True},
        )


def json_dumps_compact(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)
