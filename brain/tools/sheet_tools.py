from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict

from brain.sheet.store import (
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStore,
    SheetStoreError,
    SheetTable,
)
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.utils import truncate_head_tail
from protocol.models import RiskLevel

_MAX_RENDER_CHARS = 12000
_MAX_SCHEMA_COLUMNS = 80


def _store(ctx: ToolExecutionContext) -> SheetStore:
    return SheetStore(Path(ctx.config.wiki.root_dir).expanduser() / "sheets")


def _redact(ctx: ToolExecutionContext, text: str) -> str:
    return ctx.config.redact_secrets(text)


def _error(prefix: str, exc: Exception) -> ToolResult:
    return ToolResult(
        ok=False,
        output=f"{prefix}: {exc}",
        summary="智能表读取失败",
        status="error",
    )


def _column_caption(column: Dict[str, Any]) -> str:
    name = str(column.get("name") or column.get("title") or column.get("column_id") or "").strip()
    column_type = str(column.get("type") or "").strip()
    column_id = str(column.get("column_id") or column.get("id") or "").strip()
    label = name or column_id or "未命名列"
    if column_type:
        label = f"{label} ({column_type})"
    if column_id and name and column_id != name:
        label = f"{label} id={column_id}"
    return label


def _render_schema(table: SheetTable, *, include_views: bool) -> str:
    status = "已保存" if not table.revision_stale else "磁盘修订号不一致，读取时已重新计算"
    lines = [
        f"[path: {table.path} | revision: {table.revision} | state: {status}]",
        f"# {table.title}",
        f"共 {table.row_count} 行，{len(table.columns)} 列。",
    ]
    if table.stored_revision and table.stored_revision != table.revision:
        lines.append(
            f"注意：文件内 revision={table.stored_revision}，按内容重算为 {table.revision}。"
        )
    lines.append("")
    lines.append(f"## 列 ({len(table.columns)})")
    if table.columns:
        for column in table.columns[:_MAX_SCHEMA_COLUMNS]:
            lines.append(f"- {_column_caption(column)}")
        if len(table.columns) > _MAX_SCHEMA_COLUMNS:
            lines.append(
                f"- …（其余 {len(table.columns) - _MAX_SCHEMA_COLUMNS} 列已省略）"
            )
    else:
        lines.append("- （未声明列；行数据以 JSON 键为准）")
    if include_views:
        lines.append("")
        lines.append(f"## 视图 ({len(table.views)})")
        if table.views:
            for view in table.views:
                name = str(view.get("name") or view.get("title") or view.get("view_id") or "").strip()
                view_type = str(view.get("type") or "").strip()
                label = name or "未命名视图"
                if view_type:
                    label = f"{label} ({view_type})"
                lines.append(f"- {label}")
        else:
            lines.append("- （未声明视图）")
    return "\n".join(lines)


def _render_rows(payload: Dict[str, Any]) -> str:
    header = (
        f"[path: {payload['path']} | revision: {payload['revision']} | "
        f"matched: {payload['matched']} | returned: {payload['returned']}]"
    )
    body = json.dumps(payload["rows"], ensure_ascii=False, indent=2, default=str)
    suffix = "\n（结果已按 limit 截断，可用 offset 翻页。）" if payload.get("truncated") else ""
    return truncate_head_tail(
        f"{header}\n{body}{suffix}",
        _MAX_RENDER_CHARS,
        notice="智能表结果已按输出预算截断",
    )


def _render_summary(summary: Dict[str, Any]) -> str:
    header = (
        f"[path: {summary['path']} | revision: {summary['revision']} | "
        f"rows: {summary['row_count']} | columns: {summary['column_count']}]"
    )
    body = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
    return truncate_head_tail(
        f"{header}\n{body}",
        _MAX_RENDER_CHARS,
        notice="智能表汇总已按输出预算截断",
    )


class SheetReadTool(Tool):
    name = "sheet_read"
    description = (
        "读取本地 AI 智能表（.qtable.json）的 schema、行预览或汇总统计。"
        "只读磁盘内容，不包含表格编辑器内尚未保存的修改；"
        "需要筛选、排序或分页查询时改用 sheet_query。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "相对 sheets/ 的表格路径，例如 projects.qtable.json",
            },
            "mode": {
                "type": "string",
                "enum": ["schema", "rows", "summary"],
                "description": "schema=列/视图结构；rows=行预览；summary=列统计",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "offset": {"type": "integer", "minimum": 0},
            "columns": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选，仅返回指定列（列名或 column_id）",
            },
            "include_views": {"type": "boolean"},
        },
        "required": ["path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在读取智能表…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        path = str(arguments.get("path") or "").strip()
        if not path:
            return ToolResult(ok=False, output="path 不能为空", status="error")
        mode = str(arguments.get("mode") or "schema").strip().lower()
        if mode not in {"schema", "rows", "summary"}:
            return ToolResult(
                ok=False,
                output=f"不支持的 mode：{mode}",
                status="error",
            )
        store = _store(ctx)
        try:
            if mode == "schema":
                table = store.read_table(path)
                text = _render_schema(
                    table,
                    include_views=bool(arguments.get("include_views", True)),
                )
                return ToolResult(
                    ok=True,
                    output=_redact(ctx, text),
                    summary=f"已读取智能表结构 {table.path}",
                    metadata={
                        "path": table.path,
                        "title": table.title,
                        "revision": table.revision,
                        "row_count": table.row_count,
                        "column_count": len(table.columns),
                        "view_count": len(table.views),
                        "mode": mode,
                    },
                )

            if mode == "summary":
                summary = store.summary(path)
                return ToolResult(
                    ok=True,
                    output=_redact(ctx, _render_summary(summary)),
                    summary=f"已汇总智能表 {summary['path']}",
                    metadata={
                        "path": summary["path"],
                        "title": summary["title"],
                        "revision": summary["revision"],
                        "row_count": summary["row_count"],
                        "column_count": summary["column_count"],
                        "mode": mode,
                    },
                )

            payload = store.query_rows(
                path,
                limit=int(arguments.get("limit") or 50),
                offset=int(arguments.get("offset") or 0),
                columns=arguments.get("columns") or None,
            )
            return ToolResult(
                ok=True,
                output=_redact(ctx, _render_rows(payload)),
                summary=f"已读取智能表 {payload['path']} 的 {payload['returned']} 行",
                metadata={
                    "path": payload["path"],
                    "title": payload["title"],
                    "revision": payload["revision"],
                    "matched": payload["matched"],
                    "returned": payload["returned"],
                    "truncated": payload["truncated"],
                    "mode": mode,
                },
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return _error("读取智能表失败", exc)


class SheetQueryTool(Tool):
    name = "sheet_query"
    description = (
        "按条件查询本地 AI 智能表（.qtable.json）：支持字段筛选、排序、全文搜索与分页。"
        "只读磁盘内容；需要 schema 或简单预览时用 sheet_read。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "相对 sheets/ 的表格路径，例如 projects.qtable.json",
            },
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string"},
                        "op": {
                            "type": "string",
                            "enum": [
                                "eq",
                                "ne",
                                "contains",
                                "not_contains",
                                "in",
                                "not_in",
                                "gt",
                                "gte",
                                "lt",
                                "lte",
                                "is_empty",
                                "is_not_empty",
                            ],
                        },
                        "value": {},
                    },
                    "required": ["column", "op"],
                },
            },
            "sort": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string"},
                        "direction": {"type": "string", "enum": ["asc", "desc"]},
                    },
                    "required": ["column"],
                },
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "offset": {"type": "integer", "minimum": 0},
            "columns": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选，仅返回指定列（列名或 column_id）",
            },
            "search": {"type": "string", "description": "跨全部单元格的全文搜索"},
        },
        "required": ["path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在查询智能表…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        path = str(arguments.get("path") or "").strip()
        if not path:
            return ToolResult(ok=False, output="path 不能为空", status="error")
        try:
            payload = _store(ctx).query_rows(
                path,
                filters=arguments.get("filters") or None,
                sort=arguments.get("sort") or None,
                limit=int(arguments.get("limit") or 50),
                offset=int(arguments.get("offset") or 0),
                columns=arguments.get("columns") or None,
                search=str(arguments.get("search") or ""),
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return _error("查询智能表失败", exc)
        return ToolResult(
            ok=True,
            output=_redact(ctx, _render_rows(payload)),
            summary=(
                f"智能表 {payload['path']} 命中 {payload['matched']} 行，"
                f"返回 {payload['returned']} 行"
            ),
            metadata={
                "path": payload["path"],
                "title": payload["title"],
                "revision": payload["revision"],
                "matched": payload["matched"],
                "returned": payload["returned"],
                "truncated": payload["truncated"],
                "columns": payload["columns"],
            },
        )


class SheetProposeDiffTool(Tool):
    name = "sheet_propose_diff"
    description = (
        "为本地 AI 智能表生成非破坏性修改提案：支持列/行/单元格/视图变更。"
        "提案不会直接写盘；会进入待审阅队列，用户确认后再通过 PUT /api/sheet 落盘。"
        "必须携带当前 base_revision，过期会返回 conflict。"
    )
    default_risk: RiskLevel = "confirm"
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {
                "type": "string",
                "description": "相对 sheets/ 的表格路径，例如 projects.qtable.json",
            },
            "base_revision": {
                "type": "string",
                "description": "当前表格修订号（来自 sheet_read / surface context）",
            },
            "summary": {
                "type": "string",
                "description": "给用户看的一句话提案摘要",
            },
            "ops": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "操作数组：add_column / update_column / delete_column / "
                    "update_cells / insert_rows / delete_rows / set_view / annotate_cells"
                ),
            },
        },
        "required": ["sheet_path", "base_revision", "ops"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在生成智能表修改提案…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        base_revision = str(arguments.get("base_revision") or "").strip()
        ops = arguments.get("ops")
        summary = str(arguments.get("summary") or "").strip()
        if not sheet_path:
            return ToolResult(ok=False, output="sheet_path 不能为空", status="error")
        if not base_revision:
            return ToolResult(ok=False, output="base_revision 不能为空", status="error")
        if not isinstance(ops, list) or not ops:
            return ToolResult(ok=False, output="ops 必须是非空数组", status="error")

        store = _store(ctx)
        try:
            new_raw, summaries = store.apply_ops(
                sheet_path,
                ops,
                base_revision=base_revision,
            )
        except SheetRevisionConflict as exc:
            return ToolResult(
                ok=False,
                output=(
                    f"智能表修订号冲突：当前为 {exc.current_revision}，"
                    "请先重新读取表格再生成提案。"
                ),
                summary="智能表修订号冲突",
                status="error",
                metadata={
                    "error_code": "conflict",
                    "current_revision": exc.current_revision,
                },
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return ToolResult(
                ok=False,
                output=f"生成智能表提案失败: {exc}",
                summary="智能表提案失败",
                status="error",
            )

        proposal_id = f"prop_{uuid.uuid4().hex[:12]}"
        backend = ctx.memory_backend
        if backend is None or not hasattr(backend, "create_sheet_proposal"):
            return ToolResult(
                ok=False,
                output="当前运行环境没有可用的提案存储。",
                summary="提案存储不可用",
                status="error",
            )
        await backend.create_sheet_proposal(
            proposal_id=proposal_id,
            sheet_path=sheet_path,
            base_revision=base_revision,
            ops=ops,
            summary=summary or f"修改 {len(ops)} 处智能表内容",
        )
        new_revision = str(new_raw.get("revision") or "")
        return ToolResult(
            ok=True,
            output=(
                f"已生成智能表修改提案（{len(ops)} 项操作，proposal_id={proposal_id}）。"
                "打开对应表格后可审阅并接受；提案不会自动写盘。"
            ),
            summary=f"已生成智能表提案：{', '.join(summaries[:3])}",
            metadata={
                "proposal_id": proposal_id,
                "sheet_path": sheet_path,
                "base_revision": base_revision,
                "new_revision": new_revision,
                "ops_count": len(ops),
                "summaries": summaries,
                "status": "pending",
            },
        )


__all__ = ["SheetProposeDiffTool", "SheetQueryTool", "SheetReadTool"]
