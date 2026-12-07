from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict

from brain.sheet.base_store import SheetNotFoundError, SheetPathError, SheetStoreError
from brain.sheet.converter import record_to_workbook, workbook_range_to_record
from brain.sheet.embed_service import is_workbook_path
from brain.sheet.store import SheetStore
from brain.sheet.workbook_store import WorkbookStore, a1_to_rc, cell_key
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel


class WorkbookConvertModeTool(Tool):
    name = "workbook_convert_mode"
    description = (
        "在「自由电子表格（.qsheet.json）」与「结构化智能表（.qtable.json）」之间双向转换："
        "workbook_to_record 将自由表选区自动解合并并提取为结构化台账；"
        "record_to_workbook 将结构化表按报表排版生成带标题合并与汇总公式的自由表。"
    )
    default_risk: RiskLevel = "confirm"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "direction": {
                "type": "string",
                "enum": ["workbook_to_record", "record_to_workbook"],
                "description": "转换方向",
            },
            "source_path": {
                "type": "string",
                "description": "源表格路径（.qsheet.json 或 .qtable.json）",
            },
            "title": {"type": "string", "description": "新生成表格标题（可选）"},
            "sheet": {"type": "string", "description": "workbook_to_record 时的源工作表名称或 ID（可选）"},
            "range": {"type": "string", "description": "workbook_to_record 时的 A1 选区（可选，默认有效区域）"},
            "header_row": {"type": "integer", "description": "workbook_to_record 时选区内表头行偏移，默认 0"},
            "view_id": {"type": "string", "description": "record_to_workbook 时的源视图 ID（可选）"},
            "include_summary_row": {
                "type": "boolean",
                "description": "record_to_workbook 时是否为数值列自动生成 =SUM(...) 合计行，默认 true",
            },
        },
        "required": ["direction", "source_path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        d = str(arguments.get("direction") or "")
        return "正在转换为结构化智能表…" if d == "workbook_to_record" else "正在转换为自由电子表格…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        direction = str(arguments.get("direction") or "").strip().lower()
        source_path = str(arguments.get("source_path") or "").strip()
        if not source_path or direction not in {"workbook_to_record", "record_to_workbook"}:
            return ToolResult(ok=False, output="direction 与 source_path 参数不合法。", status="error")

        sheets_root = Path(ctx.config.wiki.root_dir).expanduser() / "sheets"
        record_store = SheetStore(sheets_root)
        wb_store = WorkbookStore(sheets_root)
        title = str(arguments.get("title") or "").strip()

        try:
            if direction == "workbook_to_record":
                table = workbook_range_to_record(
                    wb_store,
                    record_store,
                    workbook_path=source_path,
                    sheet_ref=str(arguments.get("sheet") or "").strip(),
                    range_expr=str(arguments.get("range") or "").strip(),
                    title=title,
                    header_row=int(arguments.get("header_row") or 0),
                )
                return ToolResult(
                    ok=True,
                    output=f"已将自由表 `{source_path}` 提取为结构化智能表「{table.title}」（`{table.path}`，{table.row_count} 行 × {len(table.columns)} 列）。",
                    summary=f"提取结构化表 {table.title}",
                    metadata={
                        "kind": "record",
                        "sheet_path": table.path,
                        "title": table.title,
                        "row_count": table.row_count,
                        "column_count": len(table.columns),
                    },
                )

            wb = record_to_workbook(
                record_store,
                wb_store,
                table_path=source_path,
                view_id=str(arguments.get("view_id") or "").strip(),
                title=title,
                include_summary_row=bool(arguments.get("include_summary_row", True)),
            )
            return ToolResult(
                ok=True,
                output=f"已将结构化表 `{source_path}` 排版为自由电子表格「{wb.title}」（`{wb.path}`）。",
                summary=f"生成自由表 {wb.title}",
                metadata={
                    "kind": "workbook",
                    "sheet_path": wb.path,
                    "title": wb.title,
                    "sheet_count": wb.sheet_count,
                },
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return ToolResult(ok=False, output=f"表格模式转换失败：{exc}", status="error")


def link_doc_to_sheet(
    wiki_root: Path,
    *,
    sheet_path: str,
    doc_path: str = "",
    doc_title: str = "",
    create_if_missing: bool = False,
    row_id: str = "",
    column_id: str = "",
    sheet_name: str = "",
    cell_ref: str = "",
) -> Dict[str, Any]:
    """Bind an existing or newly created LiveDoc to a record row or workbook cell."""
    sheets_root = wiki_root / "sheets"
    clean_sheet = str(sheet_path or "").strip()
    if not clean_sheet:
        raise SheetStoreError("sheet_path 不能为空")

    clean_doc = str(doc_path or "").strip()
    clean_title = str(doc_title or "").strip()
    created_doc = False

    if not clean_doc:
        if not create_if_missing:
            raise SheetStoreError("未提供 doc_path，且 create_if_missing 为 false")
        slug_base = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", clean_title or "关联文档").strip("-") or "linked-doc"
        docs_dir = wiki_root / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        cand = docs_dir / f"{slug_base}.md"
        idx = 2
        while cand.exists():
            cand = docs_dir / f"{slug_base}-{idx}.md"
            idx += 1
        heading = clean_title or slug_base
        cand.write_text(f"# {heading}\n\n> 关联自表格 `{clean_sheet}`\n", encoding="utf-8")
        clean_doc = cand.relative_to(wiki_root).as_posix()
        clean_title = heading
        created_doc = True
    else:
        if not clean_doc.endswith(".md"):
            clean_doc = f"{clean_doc}.md"
        target_file = wiki_root / clean_doc
        if not target_file.exists():
            if create_if_missing:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                heading = clean_title or target_file.stem
                target_file.write_text(f"# {heading}\n\n> 关联自表格 `{clean_sheet}`\n", encoding="utf-8")
                clean_title = heading
                created_doc = True
            else:
                raise SheetNotFoundError(f"目标活文档不存在：{clean_doc}")
        elif not clean_title:
            clean_title = target_file.stem

    if is_workbook_path(clean_sheet):
        wb_store = WorkbookStore(sheets_root)
        doc = wb_store.read_workbook(clean_sheet)
        target_sheet = doc.get_sheet(sheet_name or None)
        ref = str(cell_ref or "A1").strip().upper()
        r, c = a1_to_rc(ref)
        cells = target_sheet.setdefault("cells", {})
        existing = cells.get(cell_key(r, c)) if isinstance(cells.get(cell_key(r, c)), dict) else {}
        existing = dict(existing)
        if not existing.get("v"):
            existing["v"] = clean_title
        existing["doc_ref"] = {"path": clean_doc, "title": clean_title}
        cells[cell_key(r, c)] = existing
        payload = doc.to_payload()
        linked = list(payload.get("linked_docs") or [])
        if clean_doc not in linked:
            linked.append(clean_doc)
        payload["linked_docs"] = linked
        saved = wb_store.save_workbook(clean_sheet, payload, base_revision=doc.revision)
        return {
            "ok": True,
            "kind": "workbook",
            "sheet_path": saved.path,
            "revision": saved.revision,
            "doc_path": clean_doc,
            "doc_title": clean_title,
            "created_doc": created_doc,
            "location": f"{target_sheet['name']}!{ref}",
        }

    store = SheetStore(sheets_root)
    table = store.read_table(clean_sheet)
    if not row_id:
        raise SheetStoreError("结构化表关联文档必须提供 row_id")

    eff_col_id = str(column_id or "").strip()
    ops: list[dict[str, Any]] = []
    if not eff_col_id:
        existing_doc_col = next(
            (c for c in table.columns if str(c.get("type") or "") in {"wikilink", "doc"}),
            None,
        )
        if existing_doc_col:
            eff_col_id = str(existing_doc_col.get("column_id") or "")
        else:
            eff_col_id = "linked_doc"
            ops.append(
                {
                    "op": "add_column",
                    "column": {
                        "column_id": eff_col_id,
                        "name": "关联文档",
                        "type": "wikilink",
                        "width": 200,
                    },
                }
            )

    wiki_val = f"[[{clean_doc}|{clean_title}]]" if clean_title else f"[[{clean_doc}]]"
    ops.append(
        {
            "op": "update_cells",
            "cells": [{"row_id": row_id, "column_id": eff_col_id, "value": wiki_val}],
        }
    )
    new_raw, _ = store.apply_ops(clean_sheet, ops, base_revision=table.revision)
    saved = store.save_table(clean_sheet, new_raw, base_revision=table.revision)
    return {
        "ok": True,
        "kind": "record",
        "sheet_path": saved.path,
        "revision": saved.revision,
        "doc_path": clean_doc,
        "doc_title": clean_title,
        "created_doc": created_doc,
        "location": f"{row_id}.{eff_col_id}",
    }


class SheetLinkDocTool(Tool):
    name = "sheet_link_doc"
    description = (
        "为结构化智能表的指定行或自由电子表格的指定单元格绑定活文档；"
        "若设置 create_if_missing=true 且文档不存在，会自动在 docs/ 下新建活文档并写入双向关联。"
    )
    default_risk: RiskLevel = "confirm"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {"type": "string", "description": "目标表格路径（.qtable.json 或 .qsheet.json）"},
            "doc_path": {"type": "string", "description": "要关联的活文档路径（如 docs/plan.md）；新建时可留空"},
            "doc_title": {"type": "string", "description": "文档显示标题或新建文档标题"},
            "create_if_missing": {"type": "boolean", "description": "目标文档不存在时是否自动新建，默认 false"},
            "row_id": {"type": "string", "description": "结构化表目标行 ID"},
            "column_id": {"type": "string", "description": "结构化表目标列 ID（留空时自动复用或创建「关联文档」列）"},
            "sheet_name": {"type": "string", "description": "自由表工作表名称（可选）"},
            "cell_ref": {"type": "string", "description": "自由表目标单元格坐标，如 F4"},
        },
        "required": ["sheet_path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在为表格关联活文档…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        wiki_root = Path(ctx.config.wiki.root_dir).expanduser()
        try:
            res = link_doc_to_sheet(
                wiki_root,
                sheet_path=str(arguments.get("sheet_path") or ""),
                doc_path=str(arguments.get("doc_path") or ""),
                doc_title=str(arguments.get("doc_title") or ""),
                create_if_missing=bool(arguments.get("create_if_missing", False)),
                row_id=str(arguments.get("row_id") or ""),
                column_id=str(arguments.get("column_id") or ""),
                sheet_name=str(arguments.get("sheet_name") or ""),
                cell_ref=str(arguments.get("cell_ref") or ""),
            )
            action = "新建并关联" if res["created_doc"] else "关联"
            return ToolResult(
                ok=True,
                output=f"已为 `{res['sheet_path']}`（{res['location']}）{action}活文档「{res['doc_title']}」（`{res['doc_path']}`）。",
                summary=f"{action}活文档 {res['doc_title']}",
                metadata=res,
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return ToolResult(ok=False, output=f"关联活文档失败：{exc}", status="error")


__all__ = ["WorkbookConvertModeTool", "SheetLinkDocTool", "link_doc_to_sheet"]
