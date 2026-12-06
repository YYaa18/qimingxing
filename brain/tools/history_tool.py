from __future__ import annotations

import time
from typing import Any, Dict, List

from brain.memory.embeddings import NullEmbeddingProvider
from brain.memory.retrieval import MemoryRetriever
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel


def _format_date_tag(ts: float) -> str:
    if float(ts or 0.0) >= 1_000_000_000:
        return f"[{time.strftime('%Y-%m-%d', time.localtime(ts))}] "
    return ""


class MemorySearchTool(Tool):
    name = "memory_search"
    description = (
        "按需检索启明星的历史记忆（长期事实、工作情景、历史对话片段）以及近期同类任务摘要。"
        "历史内容不再默认注入上下文：仅当用户明确提及“上次/之前/昨天/我的项目/习惯”"
        "或你确实缺少个人历史背景时调用；实时天气、新闻、股价、汇率等外部信息严禁调用本工具。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "要检索的关键词或历史问题",
            },
            "limit": {
                "type": "integer",
                "description": "返回最大记忆条数（默认 5，最大 10）",
                "minimum": 1,
                "maximum": 10,
            },
            "include_work_history": {
                "type": "boolean",
                "description": "是否同时检索近期匹配的历史任务摘要（默认 true）",
            },
        },
        "required": ["query"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        query = str(arguments.get("query") or "").strip()[:24]
        return f"正在按需检索历史记忆：{query}…" if query else "正在按需检索历史记忆…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolResult(
                ok=False,
                output="query 不能为空。",
                summary="缺少检索关键词",
                status="error",
            )
        if ctx.memory_backend is None and ctx.memory_retriever is None:
            return ToolResult(
                ok=False,
                output="当前未启用记忆库，暂无可检索的历史记忆。",
                summary="未启用记忆库",
                status="error",
            )

        limit = min(10, max(1, int(arguments.get("limit") or 5)))
        include_work_history = bool(arguments.get("include_work_history", True))

        retriever = ctx.memory_retriever
        if retriever is None and ctx.memory_backend is not None:
            retriever = MemoryRetriever(ctx.memory_backend, NullEmbeddingProvider())

        sections: List[str] = []
        hit_count = 0

        if retriever is not None:
            memories, _elapsed_ms = await retriever.search(query[:500], top_k=limit)
            labels = {"fact": "长期事实", "episode": "工作情景", "message": "历史对话"}
            mem_lines: List[str] = []
            seen: set[str] = set()
            for item in memories:
                content = str(getattr(item, "content", "") or "").strip()
                if not content or content in seen:
                    continue
                seen.add(content)
                tag = labels.get(str(getattr(item, "item_type", "")), "历史记忆")
                date_tag = _format_date_tag(float(getattr(item, "updated_at", 0.0) or 0.0))
                mem_lines.append(f"- {date_tag}[{tag}] {content}")
            if mem_lines:
                hit_count += len(mem_lines)
                sections.append("【历史记忆（仅供历史参考，严禁覆盖当前日期）】\n" + "\n".join(mem_lines))

        if include_work_history and ctx.memory_backend is not None:
            rows = await ctx.memory_backend.list_work_history(limit=20)
            needle_terms = [t for t in query.lower().split() if len(t) >= 2]
            matched_lines: List[str] = []
            for row in rows:
                haystack = f"{row.goal} {row.result_summary}".lower()
                if needle_terms:
                    if not any(term in haystack for term in needle_terms):
                        continue
                elif query.lower() not in haystack:
                    continue
                date_tag = _format_date_tag(float(getattr(row, "created_at", 0.0) or 0.0))
                matched_lines.append(
                    f"- {date_tag}[{row.work_id}] 《{row.goal[:60]}》：{row.result_summary[:140]}"
                )
                if len(matched_lines) >= 3:
                    break
            if matched_lines:
                hit_count += len(matched_lines)
                sections.append("【近期相关历史任务】\n" + "\n".join(matched_lines))

        if not sections:
            return ToolResult(
                ok=True,
                output=f"未在历史记忆与过往任务中找到与「{query}」相关的记录。",
                summary="未命中历史记忆",
            )
        return ToolResult(
            ok=True,
            output="\n\n".join(sections),
            summary=f"命中 {hit_count} 条历史记录",
        )


class WorkHistoryInspectTool(Tool):
    name = "work_history_inspect"
    description = (
        "按需翻看启明星过往多步工具任务的归档执行轨迹与步骤细节（work_history）。"
        "仅当用户明确追问“刚才怎么操作的 / 哪一步出错了 / 查看工作记录”时调用。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "work_id": {
                "type": "string",
                "description": "可选，指定工作记录 ID；不传则列出最近几条记录详情",
            },
            "limit": {
                "type": "integer",
                "description": "返回最近条数（默认 3，最大 10）",
                "minimum": 1,
                "maximum": 10,
            },
        },
        "required": [],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在查阅归档工作记录…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        if ctx.memory_backend is None:
            return ToolResult(
                ok=False,
                output="当前未启用 SQLite 记忆库，暂无可翻看的工作历史。",
                summary="未启用工作历史",
                status="error",
            )
        work_id = str(arguments.get("work_id") or "").strip()
        if work_id:
            rec = await ctx.memory_backend.get_work_history(work_id)
            if rec is None:
                return ToolResult(ok=False, output=f"未找到工作记录 {work_id}", summary="未找到记录", status="error")
            date_tag = _format_date_tag(float(getattr(rec, "created_at", 0.0) or 0.0))
            return ToolResult(
                ok=True,
                output=(
                    f"{date_tag}work_id={rec.work_id} status={rec.status} steps={rec.step_count}\n"
                    f"目的: {rec.goal}\n"
                    f"结果: {rec.result_summary}\n"
                    f"轨迹明细 JSON:\n{rec.trace_json}"
                ),
                summary=f"已读取记录 {rec.work_id}",
            )

        limit = min(10, max(1, int(arguments.get("limit") or 3)))
        rows = await ctx.memory_backend.list_work_history(limit=limit)
        if not rows:
            return ToolResult(ok=True, output="暂无归档的多步工作历史记录。", summary="暂无工作历史")
        parts = []
        for r in rows:
            date_tag = _format_date_tag(float(getattr(r, "created_at", 0.0) or 0.0))
            parts.append(
                f"- {date_tag}[{r.work_id}] ({r.status}, {r.step_count} 步) 目的: {r.goal}\n"
                f"  结果: {r.result_summary}\n"
                f"  步骤轨迹: {r.trace_json[:800]}"
            )
        return ToolResult(
            ok=True,
            output="\n".join(parts),
            summary=f"已读取最近 {len(rows)} 条工作历史",
        )
