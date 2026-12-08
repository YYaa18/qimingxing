from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel
from brain.wiki.compiler import WikiCompiler
from brain.wiki.store import WikiStore


def _store(ctx: ToolExecutionContext) -> WikiStore:
    return WikiStore(
        ctx.config.wiki,
        ctx.memory_backend,
        redact=ctx.config.redact_secrets,
    )


class WikiSearchTool(Tool):
    name = "wiki_search"
    description = "检索本地 Markdown Wiki 的主题页、日记与来源胶囊。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "检索关键词"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        "required": ["query"],
    }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolResult(
                ok=False, output="query 不能为空", status="error"
            )
        limit = max(1, min(50, int(arguments.get("limit") or 20)))
        items = await _store(ctx).search(query, limit=limit)
        if not items:
            return ToolResult(
                ok=True,
                output="Wiki 中没有匹配页面。",
                summary="无 Wiki 命中",
                metadata={"items": []},
                data={"items": []},
            )
        lines = [f"Wiki 命中 {len(items)} 条："]
        for item in items:
            lines.append(
                f"- [[{item['path']}]] {item['title']} — {item['summary']}"
            )
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            summary=f"Wiki 命中 {len(items)} 条",
            metadata={"items": items},
            data={"items": items},
        )


class WikiReadTool(Tool):
    name = "wiki_read"
    description = "按路径读取本地 Wiki 页面的 Markdown 正文与邻居信息。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        path = str(arguments.get("path") or "").strip()
        try:
            page = await _store(ctx).read_page(path)
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"读取 Wiki 页面失败: {exc}",
                summary="Wiki 读取失败",
                status="error",
            )
        body = str(page.get("markdown") or "")
        revision = str(page.get("revision") or "")
        rev_header = f"[path: {page.get('path')} | revision: {revision}]\n\n" if revision else ""
        # Avoid duplicating H1 when the Markdown body already starts with a top-level heading.
        if body.lstrip().startswith("# "):
            rendered = f"{rev_header}{body}"
        else:
            rendered = f"{rev_header}# {page.get('title')}\n\n{body}"
        return ToolResult(
            ok=True,
            output=rendered,
            summary=f"已读取 Wiki 页面 {page.get('path')}",
            metadata={
                "path": page.get("path"),
                "title": page.get("title"),
                "revision": revision,
                "neighbors": page.get("neighbors") or {},
            },
            data={
                "path": page.get("path"),
                "title": page.get("title"),
                "revision": revision,
                "markdown": body,
                "neighbors": page.get("neighbors") or {},
            },
        )


class WikiNeighborsTool(Tool):
    name = "wiki_neighbors"
    description = "读取 Wiki 页面的一跳关联（主题、来源、避坑技能）。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        path = str(arguments.get("path") or "").strip()
        try:
            links = await _store(ctx).neighbors(path)
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"读取 Wiki 关联失败: {exc}",
                summary="Wiki 关联读取失败",
                status="error",
            )
        if not links:
            return ToolResult(
                ok=True,
                output="该 Wiki 页面没有一跳关联。",
                summary="无关联",
                metadata={"links": []},
            )
        lines = ["一跳关联："]
        for link in links:
            lines.append(
                f"- {link['src_path']} --[{link['relation']}]--> {link['dst_path']}"
            )
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            summary=f"关联 {len(links)} 条",
            metadata={"links": links},
        )


class JournalAppendTool(Tool):
    name = "journal_append"
    description = "向本地 Wiki 当日日记追加摘要条目。"
    default_risk: RiskLevel = "confirm"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD，留空今天"},
            "lines": {"type": "array", "items": {"type": "string"}},
            "links": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["lines"],
    }

    def approval_scope_key(self, arguments: Dict[str, Any]) -> Optional[str]:
        return None

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        date = str(arguments.get("date") or "").strip() or time.strftime(
            "%Y-%m-%d"
        )
        lines = [
            str(item).strip()
            for item in (arguments.get("lines") or [])
            if str(item).strip()
        ]
        if not lines:
            return ToolResult(
                ok=False, output="lines 不能为空", status="error"
            )
        try:
            result = await _store(ctx).append_journal(
                date=date,
                lines=lines,
                links=[
                    str(item).strip()
                    for item in (arguments.get("links") or [])
                    if str(item).strip()
                ],
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"日记写入失败: {exc}",
                summary="日记写入失败",
                status="error",
            )
        return ToolResult(
            ok=True,
            output=f"已追加日记：{result['path']}",
            summary=f"日记 +{result['appended']}",
            metadata=result,
        )


class WikiCompileTool(Tool):
    name = "wiki_compile"
    description = "将任务结论编译合并进本地 Wiki 主题页，并生成来源胶囊与日记链接。"
    default_risk: RiskLevel = "confirm"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "goal": {"type": "string"},
            "summary": {"type": "string"},
            "task_id": {"type": "string"},
            "source_urls": {"type": "array", "items": {"type": "string"}},
            "target_topic": {
                "type": "string",
                "description": "__new_topic__ 或已有主题 slug",
            },
        },
        "required": ["goal", "summary"],
    }

    def approval_scope_key(self, arguments: Dict[str, Any]) -> Optional[str]:
        return None

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        goal = str(arguments.get("goal") or "").strip()
        summary = str(arguments.get("summary") or "").strip()
        if not goal or not summary:
            return ToolResult(
                ok=False,
                output="goal 和 summary 不能为空",
                status="error",
            )
        store = _store(ctx)
        compiler = WikiCompiler(store, ctx.llm_router)
        try:
            result = await compiler.compile_topic(
                goal=goal,
                summary=summary,
                task_id=str(arguments.get("task_id") or ""),
                source_urls=[
                    str(item)
                    for item in (arguments.get("source_urls") or [])
                    if str(item).strip()
                ],
                target_topic=str(arguments.get("target_topic") or ""),
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"Wiki 编译失败: {exc}",
                summary="Wiki 编译失败",
                status="error",
            )
        return ToolResult(
            ok=True,
            output=(
                f"已编译至 {result['topic_path']}：{result['title']}"
            ),
            summary="Wiki 已编译",
            metadata=result,
        )
