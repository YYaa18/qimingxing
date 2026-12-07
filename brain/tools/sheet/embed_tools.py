from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict

from brain.sheet.base_store import SheetNotFoundError, SheetPathError, SheetStoreError
from brain.sheet.embed_service import (
    is_workbook_path,
    resolve_inline_metric,
    resolve_sheet_embed,
)
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel


class DocInsertSheetEmbedTool(Tool):
    name = "doc_insert_sheet_embed"
    description = (
        "在当前打开的活文档（LiveDoc）中插入实时智能表格块（`:::sheet-embed{...}:::`）"
        "或行内动态指标芯片（`[[metric:...]]`）。会先校验目标表格/视图/单元格是否存在，"
        "再以非破坏性 Inline Diff 推送到文档中由用户一键接受。源表修改后文档内自动刷新。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "doc_path": {"type": "string", "description": "目标活文档路径，例如 docs/weekly.md"},
            "base_revision": {"type": "string", "description": "当前活文档修订号"},
            "embed_kind": {
                "type": "string",
                "enum": ["table", "metric"],
                "description": "table=插入实时表格块，metric=插入行内动态指标芯片",
            },
            "sheet_path": {"type": "string", "description": "源表格路径（.qtable.json 或 .qsheet.json）"},
            "view_id": {"type": "string", "description": "结构化智能表的视图 ID（可选，默认全部）"},
            "sheet_name": {"type": "string", "description": "自由电子表格的工作表名称（可选）"},
            "range": {"type": "string", "description": "自由电子表格的 A1 区域，如 A1:G20（embed_kind=table 时可选）"},
            "cell": {"type": "string", "description": "自由电子表格的目标单元格，如 E18（embed_kind=metric 时必填）"},
            "agg": {
                "type": "string",
                "enum": ["count", "sum", "avg", "min", "max"],
                "description": "结构化表指标聚合方式（embed_kind=metric 时有效，默认 count）",
            },
            "column": {"type": "string", "description": "结构化表指标聚合列名（sum/avg/min/max 时必填）"},
            "height": {"type": "integer", "description": "表格块高度像素，默认 320"},
            "mode": {
                "type": "string",
                "enum": ["append", "insert_after"],
                "description": "插入位置：append=文末追加（默认），insert_after=在 old_text 锚点之后插入",
            },
            "old_text": {"type": "string", "description": "当 mode=insert_after 时必填的原文锚点"},
            "prefix_text": {"type": "string", "description": "可选：在指标芯片或表格块前附带的简短引导语"},
        },
        "required": ["doc_path", "base_revision", "embed_kind", "sheet_path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        kind = str(arguments.get("embed_kind") or "table")
        return "正在向活文档插入动态指标…" if kind == "metric" else "正在向活文档嵌入实时表格…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        doc_path = str(arguments.get("doc_path") or "").strip()
        base_revision = str(arguments.get("base_revision") or "").strip()
        embed_kind = str(arguments.get("embed_kind") or "table").strip().lower()
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        if not doc_path or not base_revision or not sheet_path:
            return ToolResult(ok=False, output="doc_path、base_revision 与 sheet_path 不能为空。", status="error")

        sheets_root = Path(ctx.config.wiki.root_dir).expanduser() / "sheets"
        view_id = str(arguments.get("view_id") or "").strip()
        sheet_name = str(arguments.get("sheet_name") or "").strip()
        range_expr = str(arguments.get("range") or "").strip()
        cell_ref = str(arguments.get("cell") or "").strip()
        agg = str(arguments.get("agg") or "count").strip().lower()
        column = str(arguments.get("column") or "").strip()
        height = max(180, min(640, int(arguments.get("height") or 320)))

        try:
            if embed_kind == "metric":
                meta = resolve_inline_metric(
                    sheets_root,
                    path=sheet_path,
                    view=view_id,
                    column=column,
                    agg=agg,
                    sheet=sheet_name,
                    cell=cell_ref,
                )
                snippet = _build_metric_syntax(
                    sheet_path=sheet_path,
                    view_id=view_id,
                    agg=agg,
                    column=column,
                    sheet_name=sheet_name,
                    cell_ref=cell_ref,
                )
                summary = f"插入动态指标：{meta.get('label')}（当前值 {meta.get('display')}）"
            else:
                meta = resolve_sheet_embed(
                    sheets_root,
                    path=sheet_path,
                    view=view_id,
                    sheet=sheet_name,
                    range_expr=range_expr,
                )
                snippet = _build_embed_syntax(
                    sheet_path=sheet_path,
                    view_id=view_id,
                    sheet_name=sheet_name,
                    range_expr=range_expr,
                    height=height,
                )
                summary = f"嵌入实时表格「{meta.get('title') or sheet_path}」"
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return ToolResult(ok=False, output=f"校验源表格失败：{exc}", status="error")

        prefix = str(arguments.get("prefix_text") or "").strip()
        new_text = f"{prefix}\n\n{snippet}" if (prefix and embed_kind == "table") else (f"{prefix}{snippet}" if prefix else snippet)

        mode = str(arguments.get("mode") or "append").strip().lower()
        if mode not in {"append", "insert_after"}:
            mode = "append"
        old_text = str(arguments.get("old_text") or "")
        if mode == "insert_after" and not old_text.strip():
            mode = "append"

        proposal_id = f"prop_{uuid.uuid4().hex[:10]}"
        res = await ctx.invoke_surface_action(
            "live_doc",
            "doc.propose_diff",
            {
                "proposal_id": proposal_id,
                "doc_path": doc_path,
                "base_revision": base_revision,
                "summary": summary,
                "hunks": [
                    {
                        "hunk_id": "h1",
                        "mode": mode,
                        "old_text": old_text,
                        "new_text": new_text,
                        "reason": summary,
                    }
                ],
            },
        )
        if not res.ok:
            return ToolResult(
                ok=False,
                output=res.error_message or "推送活文档嵌入建议失败。",
                status="error",
                metadata={"error_code": res.error_code, "snippet": snippet},
            )
        return ToolResult(
            ok=True,
            output=f"已向活文档 `{doc_path}` 推送{summary}（`{snippet}`），请在文档中点击「接受」。",
            summary=summary,
            metadata={"proposal_id": proposal_id, "snippet": snippet, "doc_path": doc_path},
        )


def _build_embed_syntax(
    *,
    sheet_path: str,
    view_id: str,
    sheet_name: str,
    range_expr: str,
    height: int,
) -> str:
    attrs = [f'path="{sheet_path}"']
    if is_workbook_path(sheet_path):
        if sheet_name:
            attrs.append(f'sheet="{sheet_name}"')
        if range_expr:
            attrs.append(f'range="{range_expr}"')
    else:
        if view_id:
            attrs.append(f'view="{view_id}"')
        attrs.append('mode="table"')
    attrs.append(f'height="{height}"')
    return f":::sheet-embed{{{' '.join(attrs)}}}:::"


def _build_metric_syntax(
    *,
    sheet_path: str,
    view_id: str,
    agg: str,
    column: str,
    sheet_name: str,
    cell_ref: str,
) -> str:
    params = []
    if is_workbook_path(sheet_path):
        if sheet_name:
            params.append(f"sheet={sheet_name}")
        params.append(f"cell={(cell_ref or 'A1').upper()}")
    else:
        if view_id:
            params.append(f"view={view_id}")
        params.append(f"agg={agg or 'count'}")
        if column:
            params.append(f"col={column}")
    return f"[[metric:{sheet_path}#{'&'.join(params)}]]"


__all__ = ["DocInsertSheetEmbedTool"]
