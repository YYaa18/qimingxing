from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from brain.sheet.scripts import SheetScriptStore
from brain.sheet.store import SheetStore, SheetTable
from brain.tools.base import ToolExecutionContext, ToolResult
from brain.utils import truncate_head_tail

MAX_RENDER_CHARS = 12000
MAX_SCHEMA_COLUMNS = 80


def get_sheet_store(ctx: ToolExecutionContext) -> SheetStore:
    return SheetStore(Path(ctx.config.wiki.root_dir).expanduser() / "sheets")


def get_script_store(ctx: ToolExecutionContext) -> SheetScriptStore:
    return SheetScriptStore(get_sheet_store(ctx).root)


def redact_output(ctx: ToolExecutionContext, text: str) -> str:
    return ctx.config.redact_secrets(text)


def sheet_error(prefix: str, exc: Exception) -> ToolResult:
    return ToolResult(
        ok=False,
        output=f"{prefix}: {exc}",
        summary="智能表操作失败",
        status="error",
    )


def resolve_column_id(columns: list[Dict[str, Any]], requested: str) -> str:
    key = str(requested or "").strip()
    if not key:
        return ""
    for column in columns:
        if not isinstance(column, dict):
            continue
        col_id = str(column.get("column_id") or column.get("id") or "").strip()
        name = str(column.get("name") or column.get("title") or "").strip()
        if key == col_id or (name and key == name):
            return col_id or key
    return key


def column_caption(column: Dict[str, Any]) -> str:
    name = str(column.get("name") or column.get("title") or column.get("column_id") or "").strip()
    column_type = str(column.get("type") or "").strip()
    column_id = str(column.get("column_id") or column.get("id") or "").strip()
    label = name or column_id or "未命名列"
    if column_type:
        label = f"{label} ({column_type})"
    if column_id and name and column_id != name:
        label = f"{label} id={column_id}"
    return label


def render_schema(table: SheetTable, *, include_views: bool) -> str:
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
        for column in table.columns[:MAX_SCHEMA_COLUMNS]:
            lines.append(f"- {column_caption(column)}")
        if len(table.columns) > MAX_SCHEMA_COLUMNS:
            lines.append(
                f"- …（其余 {len(table.columns) - MAX_SCHEMA_COLUMNS} 列已省略）"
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


def render_rows(payload: Dict[str, Any]) -> str:
    header = (
        f"[path: {payload['path']} | revision: {payload['revision']} | "
        f"matched: {payload['matched']} | returned: {payload['returned']}]"
    )
    body = json.dumps(payload["rows"], ensure_ascii=False, indent=2, default=str)
    suffix = "\n（结果已按 limit 截断，可用 offset 翻页。）" if payload.get("truncated") else ""
    return truncate_head_tail(
        f"{header}\n{body}{suffix}",
        MAX_RENDER_CHARS,
        notice="智能表结果已按输出预算截断",
    )


def render_summary(summary: Dict[str, Any]) -> str:
    header = (
        f"[path: {summary['path']} | revision: {summary['revision']} | "
        f"rows: {summary['row_count']} | columns: {summary['column_count']}]"
    )
    body = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
    return truncate_head_tail(
        f"{header}\n{body}",
        MAX_RENDER_CHARS,
        notice="智能表汇总已按输出预算截断",
    )
