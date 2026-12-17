from __future__ import annotations

from typing import Any, Dict

from brain.sheet.store import SheetNotFoundError, SheetPathError, SheetStoreError
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.sheet.common import (
    get_sheet_store,
    redact_output,
    render_rows,
    render_schema,
    render_summary,
    sheet_error,
)
from protocol.models import RiskLevel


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
            return ToolResult(ok=False, output=f"不支持的 mode：{mode}", status="error")
        store = get_sheet_store(ctx)
        try:
            if mode == "schema":
                table = store.read_table(path)
                text = render_schema(
                    table,
                    include_views=bool(arguments.get("include_views", True)),
                )
                return ToolResult(
                    ok=True,
                    output=redact_output(ctx, text),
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
                    output=redact_output(ctx, render_summary(summary)),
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
                output=redact_output(ctx, render_rows(payload)),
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
            return sheet_error("读取智能表失败", exc)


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
            payload = get_sheet_store(ctx).query_rows(
                path,
                filters=arguments.get("filters") or None,
                sort=arguments.get("sort") or None,
                limit=int(arguments.get("limit") or 50),
                offset=int(arguments.get("offset") or 0),
                columns=arguments.get("columns") or None,
                search=str(arguments.get("search") or ""),
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return sheet_error("查询智能表失败", exc)
        return ToolResult(
            ok=True,
            output=redact_output(ctx, render_rows(payload)),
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


class SheetAggregateTool(Tool):
    name = "sheet_aggregate"
    description = (
        "对本地 AI 智能表（.qtable.json）的全部匹配行执行可信聚合计算（不按单页截断）："
        "支持计数、去重、合计、均值、最值、分组占比（支持筛选内或全表分母、超限自动归入「其他」）、"
        "缺失值统计、零分母保护与期间对比（差值、增速及百分点变化）。返回可核对的 facts 与原行 row_ids。"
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
            "search": {"type": "string", "description": "跨全部单元格的全文搜索条件"},
            "row_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选，仅对显式选中的 row_id 列表聚合",
            },
            "group_by": {
                "type": "string",
                "description": "可选，按指定列（列名或 column_id）分组统计",
            },
            "metric_column": {
                "type": "string",
                "description": "可选，数值/金额度量列（列名或 column_id）",
            },
            "denominator_scope": {
                "type": "string",
                "enum": ["filtered", "all"],
                "description": "占比分母口径：filtered=当前筛选内（默认），all=全表所有行",
            },
            "period_column": {
                "type": "string",
                "description": "可选，期间/月份列，用于计算环比差值、增速与百分点变化",
            },
            "top_n": {
                "type": "integer",
                "minimum": 1,
                "maximum": 50,
                "description": "可选，分组展示上限（先对全量分组，超出合并为「其他」）",
            },
        },
        "required": ["path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在汇总智能表数据…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        import json

        from brain.sheet.analytics import aggregate_table

        path = str(arguments.get("path") or "").strip()
        if not path:
            return ToolResult(ok=False, output="path 不能为空", status="error")
        try:
            table = get_sheet_store(ctx).read_table(path)
            result = aggregate_table(
                table,
                filters=arguments.get("filters") or None,
                search=str(arguments.get("search") or ""),
                row_ids=arguments.get("row_ids") if isinstance(arguments.get("row_ids"), list) else None,
                group_by=str(arguments.get("group_by") or ""),
                metric_column=str(arguments.get("metric_column") or ""),
                denominator_scope=str(arguments.get("denominator_scope") or "filtered"),
                period_column=str(arguments.get("period_column") or ""),
                top_n=int(arguments["top_n"]) if arguments.get("top_n") is not None else None,
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError, ValueError) as exc:
            return sheet_error("汇总智能表失败", exc)
        # F1.3: Scope each aggregation call (`agg_1`, `agg_2`, ...) so two calls in
        # the same turn never overwrite each other's `scope_sum` / `group_0` facts,
        # and record valid row_ids for this table to reject foreign-table row_ids.
        agg_seq = int(getattr(ctx, "_sheet_agg_seq", 0) or 0) + 1
        setattr(ctx, "_sheet_agg_seq", agg_seq)
        scope_prefix = f"agg_{agg_seq}"
        result["agg_scope_id"] = scope_prefix
        collected = getattr(ctx, "collected_sheet_facts", None)
        if isinstance(collected, list) and isinstance(result.get("facts"), list):
            for fact in result["facts"]:
                if isinstance(fact, dict) and fact.get("id"):
                    scoped_fact = dict(fact, id=f"{scope_prefix}.{fact['id']}", agg_scope_id=scope_prefix)
                    collected.append(scoped_fact)
                    collected.append(dict(fact, agg_scope_id=scope_prefix))
        valid_rids = getattr(ctx, "valid_sheet_row_ids", None)
        if isinstance(valid_rids, set):
            for row in getattr(table, "rows", None) or []:
                if isinstance(row, dict) and str(row.get("row_id") or "").strip():
                    valid_rids.add(str(row["row_id"]).strip())
        rendered = json.dumps(result, ensure_ascii=False, indent=2)
        return ToolResult(
            ok=True,
            output=redact_output(ctx, rendered),
            summary=(
                f"{result['title']} · 全量匹配 {result['matched_rows']}/{result['total_rows']} 行"
            ),
            metadata={
                "path": result["path"],
                "title": result["title"],
                "revision": result["revision"],
                "matched_rows": result["matched_rows"],
                "total_rows": result["total_rows"],
                "zero_denominator": result["zero_denominator"],
                "facts": result["facts"],
            },
        )


__all__ = ["SheetAggregateTool", "SheetQueryTool", "SheetReadTool"]
