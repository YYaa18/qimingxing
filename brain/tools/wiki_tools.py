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


class WikiCreateDocTool(Tool):
    name = "wiki_create_doc"
    description = (
        "在启明星工作区知识库新建一篇智能文档（活文档，存于 docs/，绝不覆盖已有文档）。"
        "当用户要求把总结、方案、分析或排查原因整理/保存到一份智能文档（或新文档）时优先使用。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "智能文档标题（将自动生成唯一 docs/<slug>.md 路径）",
            },
            "markdown": {
                "type": "string",
                "description": "完整的 Markdown 正文内容",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选标签列表",
            },
        },
        "required": ["title", "markdown"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        title = str(arguments.get("title") or "").strip()[:24]
        return f"正在创建智能文档《{title}》…" if title else "正在创建智能文档…"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        title = str(arguments.get("title") or "").strip()
        markdown = str(arguments.get("markdown") or "").strip()
        if not title:
            return ToolResult(
                ok=False,
                output="title 不能为空",
                summary="缺少文档标题",
                status="error",
            )
        if not markdown:
            return ToolResult(
                ok=False,
                output="markdown 不能为空",
                summary="缺少文档正文",
                status="error",
            )
        tags = [
            str(item).strip()
            for item in (arguments.get("tags") or [])
            if str(item).strip()
        ]
        if not markdown.lstrip().startswith("# "):
            markdown = f"# {title}\n\n{markdown}"
        try:
            page = await _store(ctx).create_page(
                title=title,
                kind="doc",
                markdown=markdown,
                tags=tags or None,
                origin="ai",
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"创建智能文档失败: {exc}",
                summary="创建智能文档失败",
                status="error",
            )
        path = str(page.get("path") or "")
        revision = str(page.get("revision") or "")
        file_url = str(page.get("file_url") or "")
        abs_path = str(_store(ctx)._path(path)) if path else ""
        return ToolResult(
            ok=True,
            output=(
                f"已创建智能文档：{path}（标题：{page.get('title') or title}，revision: {revision}）。"
                f"如需在活文档工作台展示给用户，可调用 open_qimingxing_ui(action='open_workspace', doc_path='{path}')。"
            ),
            summary=f"已创建智能文档 {path}",
            status="ok",
            metadata={
                "path": path,
                "doc_path": path,
                "abs_path": abs_path,
                "media_paths": [abs_path] if abs_path else [],
                "title": page.get("title") or title,
                "revision": revision,
                "file_url": file_url,
            },
        )


class WikiUpdateDocTool(Tool):
    name = "wiki_update_doc"
    description = (
        "渐进式更新启明星工作区 docs/ 下已有的智能文档（支持按章节 upsert_section、末尾 append 或整篇 replace）。"
        "长任务推荐先用 wiki_create_doc 建好文档骨架，再随阶段推进调用本工具实时填充各章节；"
        "标记为 private 的用户文档受保护禁止直接覆写。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "目标智能文档相对路径，必须以 docs/ 开头且以 .md 结尾",
            },
            "mode": {
                "type": "string",
                "enum": ["upsert_section", "append", "replace"],
                "description": "更新模式：upsert_section（按 heading 替换或新增章节，推荐）、append（末尾追加）、replace（替换全文）",
            },
            "heading": {
                "type": "string",
                "description": "mode=upsert_section 时必填，目标章节标题（如 '## 二、失败分类'）",
            },
            "markdown": {
                "type": "string",
                "description": "要写入该章节或文档的 Markdown 内容",
            },
        },
        "required": ["path", "markdown"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        heading = str(arguments.get("heading") or "").strip()[:24]
        path = str(arguments.get("path") or "").strip()
        if heading:
            return f"正在更新智能文档章节「{heading}」…"
        return f"正在更新智能文档 {path}…" if path else "正在更新智能文档…"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        path = str(arguments.get("path") or "").strip()
        mode = str(arguments.get("mode") or "upsert_section").strip().lower()
        heading = str(arguments.get("heading") or "").strip()
        markdown = str(arguments.get("markdown") or "").strip()
        if not path:
            return ToolResult(ok=False, output="path 不能为空", summary="缺少文档路径", status="error")
        if not markdown:
            return ToolResult(ok=False, output="markdown 不能为空", summary="缺少更新内容", status="error")
        try:
            res = await _store(ctx).update_doc_section(
                path,
                mode=mode,
                heading=heading,
                markdown=markdown,
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"更新智能文档失败: {exc}",
                summary="更新智能文档失败",
                status="error",
            )
        action_label = {
            "updated": "已更新章节",
            "inserted": "已新增章节",
            "appended": "已追加内容",
            "replaced": "已替换全文",
        }.get(res["action"], "已更新")
        detail = f"（{heading}）" if heading else ""
        abs_path = str(_store(ctx)._path(res["path"])) if res.get("path") else ""
        res_meta = {
            **res,
            "abs_path": abs_path,
            "media_paths": [abs_path] if abs_path else [],
        }
        return ToolResult(
            ok=True,
            output=(
                f"{action_label}：{res['path']}{detail}（revision: {res['revision']}）。"
            ),
            summary=f"{action_label} {res['path']}",
            status="ok",
            metadata=res_meta,
        )
