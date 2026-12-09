from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict, List

from brain.sheet.base_store import (
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStoreError,
)
from brain.sheet.workbook_layout import inspect_workbook_layout, read_workbook_range
from brain.sheet.workbook_store import WorkbookStore
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.sheet.common import MAX_RENDER_CHARS, redact_output, sheet_error
from brain.utils import truncate_head_tail
from protocol.models import RiskLevel


def get_workbook_store(ctx: ToolExecutionContext) -> WorkbookStore:
    return WorkbookStore(Path(ctx.config.wiki.root_dir).expanduser() / "sheets")


class WorkbookInspectLayoutTool(Tool):
    name = "workbook_inspect_layout"
    description = (
        "分析本地自由电子表格（.qsheet.json）的多工作表结构与语义版式：返回全部工作表、有效数据范围、"
        "标题横幅、合并单元格摘要、子表区域边界、汇总行及公式样例。操作任何复杂报表/合并单元格表格前应先调用此工具。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {
                "type": "string",
                "description": "相对 sheets/ 的自由表格路径，必须以 .qsheet.json 结尾。",
            },
        },
        "required": ["sheet_path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        path = str(arguments.get("sheet_path") or "").strip()
        return f"正在分析电子表格版式「{Path(path).name}」…" if path else "正在分析电子表格版式…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        if not sheet_path:
            return ToolResult(ok=False, output="sheet_path 不能为空", status="error")
        try:
            doc = get_workbook_store(ctx).read_workbook(sheet_path)
            layout = inspect_workbook_layout(doc)
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return sheet_error("分析自由表格版式失败", exc)
        raw_json = json.dumps(layout, ensure_ascii=False, indent=2)
        render_cap = (
            max(60_000, MAX_RENDER_CHARS)
            if getattr(ctx, "worker_mandate", None) is not None
            else MAX_RENDER_CHARS
        )
        rendered = (
            truncate_head_tail(raw_json, render_cap, notice="自由表格版式摘要已按预算截断")
            if len(raw_json) > render_cap
            else raw_json
        )
        return ToolResult(
            ok=True,
            output=redact_output(ctx, rendered),
            summary=f"已分析「{doc.title}」（{doc.sheet_count} 个工作表）",
            metadata={"path": doc.path, "revision": doc.revision, "sheet_count": doc.sheet_count},
        )


class WorkbookReadRangeTool(Tool):
    name = "workbook_read_range"
    description = (
        "按 A1 区域表达式（如 `总预算!A1:G25` 或 `A1:F20`）读取自由电子表格（.qsheet.json）的单元格值、"
        "原始公式、数字格式、样式标记与重叠的合并单元格范围。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {"type": "string", "description": "相对 sheets/ 的 .qsheet.json 路径"},
            "range": {"type": "string", "description": "A1 范围表达式，例如 `A1:G25` 或 `总预算!A1:G25`"},
            "sheet": {"type": "string", "description": "可选工作表名称或 sheet_id（若 range 未包含 `Sheet!` 前缀）"},
        },
        "required": ["sheet_path", "range"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        rng = str(arguments.get("range") or "").strip()
        return f"正在读取电子表格区域 {rng}…" if rng else "正在读取电子表格区域…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        range_expr = str(arguments.get("range") or "").strip()
        sheet_ref = str(arguments.get("sheet") or "").strip() or None
        if not sheet_path or not range_expr:
            return ToolResult(ok=False, output="sheet_path 与 range 不能为空", status="error")
        try:
            doc = get_workbook_store(ctx).read_workbook(sheet_path)
            result = read_workbook_range(doc, range_expr, sheet_ref=sheet_ref)
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return sheet_error("读取自由表格区域失败", exc)
        raw_json = json.dumps(result, ensure_ascii=False, indent=2)
        render_cap = (
            max(60_000, MAX_RENDER_CHARS)
            if getattr(ctx, "worker_mandate", None) is not None
            else MAX_RENDER_CHARS
        )
        rendered = (
            truncate_head_tail(raw_json, render_cap, notice="区域内容已按预算截断")
            if len(raw_json) > render_cap
            else raw_json
        )
        return ToolResult(
            ok=True,
            output=redact_output(ctx, rendered),
            summary=f"已读取 {result['sheet_name']}!{result['range']}",
            metadata={
                "path": doc.path,
                "revision": doc.revision,
                "sheet_name": result["sheet_name"],
                "range": result["range"],
            },
        )


class WorkbookHighlightTool(Tool):
    name = "workbook_highlight"
    description = (
        "直接在桌面端打开的自由电子表格（.qsheet.json）中切换工作表、滚动定位并高亮指定单元格/区域"
        "（例如标出异常数字、公式错误或核对差异），也支持一键清除高亮（action='clear'）。不会修改磁盘数据。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["highlight", "clear"],
                "description": "highlight=高亮指定区域（默认），clear=清除所有 AI 高亮",
            },
            "sheet": {"type": "string", "description": "要切换到的工作表名称或 sheet_id"},
            "ranges": {
                "type": "array",
                "items": {"type": "string"},
                "description": "A1 区域列表，如 `[\"E12\", \"C5:D8\"]`",
            },
            "label": {"type": "string", "description": "工具栏展示的简短说明标签，如「公式核对异常」"},
        },
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        if str(arguments.get("action") or "").strip().lower() == "clear":
            return "正在清除电子表格高亮…"
        return "正在定位并高亮电子表格区域…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        action = str(arguments.get("action") or "highlight").strip().lower()
        if action == "clear":
            res = await ctx.invoke_surface_action("live_sheet", "workbook.clear_highlight", {}, timeout_sec=8.0)
            if not res.ok:
                return ToolResult(ok=False, output=res.error_message or "清除高亮失败", status="error")
            return ToolResult(ok=True, output="已清除当前自由表格中的 AI 高亮标记。", summary="已清除高亮")

        raw_ranges = arguments.get("ranges")
        ranges = [str(item).strip() for item in raw_ranges if str(item).strip()] if isinstance(raw_ranges, list) else []
        if not ranges:
            return ToolResult(ok=False, output="highlight 需要提供非空 ranges 列表。", status="error")

        payload: Dict[str, Any] = {"ranges": ranges}
        sheet = str(arguments.get("sheet") or "").strip()
        if sheet:
            payload["sheet"] = sheet
        label = str(arguments.get("label") or "").strip()
        if label:
            payload["label"] = label

        res = await ctx.invoke_surface_action("live_sheet", "workbook.highlight", payload, timeout_sec=8.0)
        if not res.ok:
            return ToolResult(
                ok=False,
                output=res.error_message or "高亮自由表格区域失败。",
                summary="电子表格高亮失败",
                status="error",
                metadata={"error_code": res.error_code},
            )
        return ToolResult(
            ok=True,
            output=f"已在自由表格中高亮区域：{', '.join(ranges)}。",
            summary=f"已高亮 {len(ranges)} 处区域",
            metadata=payload,
        )


class WorkbookProposeEditsTool(Tool):
    name = "workbook_propose_edits"
    description = (
        "向自由电子表格（.qsheet.json）提交非破坏性修改提案（写入单元格值/公式、合并或取消合并单元格、"
        "插入或删除行列、新增/重命名工作表、设置样式与冻结窗格）。提案会先校验修订号并进入待审阅队列，确认后落盘并保留快照。"
    )
    default_risk: RiskLevel = "confirm"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {"type": "string", "description": "相对 sheets/ 的 .qsheet.json 路径"},
            "base_revision": {"type": "string", "description": "读取表格时获得的 revision"},
            "summary": {"type": "string", "description": "本次修改提案的简短中文说明"},
            "ops": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "操作列表，支持 op: set_cells / merge_cells / unmerge_cells / insert_rows / delete_rows / "
                    "insert_cols / delete_cols / add_sheet / rename_sheet / delete_sheet / set_style / set_frozen"
                ),
            },
        },
        "required": ["sheet_path", "ops"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        summary = str(arguments.get("summary") or "").strip()
        return f"正在生成电子表格修改提案：{summary[:20]}…" if summary else "正在生成电子表格修改提案…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        ops = arguments.get("ops")
        if not sheet_path or not isinstance(ops, list) or not ops:
            return ToolResult(ok=False, output="sheet_path 与非空 ops 不能为空", status="error")
        base_revision = str(arguments.get("base_revision") or "").strip()
        summary = str(arguments.get("summary") or "").strip()

        store = get_workbook_store(ctx)
        try:
            doc = store.read_workbook(sheet_path)
            effective_rev = base_revision or doc.revision
            _, op_summaries = store.apply_ops(doc.path, ops, base_revision=effective_rev)
        except SheetRevisionConflict as exc:
            return ToolResult(
                ok=False,
                output=f"修订号已过期，请先重新读取最新表格（当前 revision={exc.current_revision}）。",
                status="error",
                metadata={"current_revision": exc.current_revision},
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return sheet_error("校验自由表格修改提案失败", exc)

        final_summary = summary or "；".join(op_summaries[:3])
        backend = ctx.memory_backend
        if backend is None or not hasattr(backend, "create_sheet_proposal"):
            return ToolResult(ok=False, output="提案存储不可用。", status="error")

        proposal_id = f"prop_{uuid.uuid4().hex[:12]}"
        await backend.create_sheet_proposal(
            proposal_id=proposal_id,
            sheet_path=doc.path,
            base_revision=effective_rev,
            ops=ops,
            summary=final_summary,
        )
        return ToolResult(
            ok=True,
            output=(
                f"已生成自由表格修改提案 `{proposal_id}`（{final_summary}），"
                f"包含 {len(ops)} 项操作（{'；'.join(op_summaries)}）。"
                "用户可在表格顶部「AI 提案」中审阅并一键应用。"
            ),
            summary=f"已提交提案：{final_summary}",
            metadata={
                "proposal_id": proposal_id,
                "sheet_path": doc.path,
                "base_revision": effective_rev,
                "op_summaries": op_summaries,
            },
        )


__all__ = [
    "WorkbookHighlightTool",
    "WorkbookInspectLayoutTool",
    "WorkbookProposeEditsTool",
    "WorkbookReadRangeTool",
]
