from __future__ import annotations

from typing import Any, Dict

from brain.sheet.store import (
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStoreError,
)
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.sheet.common import get_sheet_store, resolve_column_id, sheet_error
from protocol.models import RiskLevel

_FILTER_OP_ENUM = [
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
]
_RENDER_MODES = ("table", "kanban", "gantt", "dashboard", "gallery")


class SheetControlViewTool(Tool):
    name = "sheet_control_view"
    description = (
        "直接操作当前桌面端打开的 AI 智能表界面视图：支持打开指定表格（sheet_path）、按精确行 ID（row_ids）只展示指定数据、"
        "按列条件（filters）筛选、关键词搜索（search）、列排序（sort）、切换已保存视图（view_id）、"
        "切换呈现模式（table/kanban/gantt/dashboard/gallery）、聚焦某一行（focus_row_id）"
        "以及一键清除筛选恢复全部行（action='clear_filter'）。"
        "不会修改磁盘数据；当用户要求「只展示某些数据 / 筛选 / 过滤 / 排序 / 切换看板 / 恢复全部」时，必须直接调用此工具操作左侧表格。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {
                "type": "string",
                "description": "要打开或筛选的智能表文件名；action='open' 时必填。省略时操作当前已打开的智能表。",
            },
            "action": {
                "type": "string",
                "enum": [
                    "open",
                    "filter",
                    "clear_filter",
                    "sort",
                    "set_view",
                    "set_render_mode",
                    "focus_row",
                ],
                "description": "操作类型：open=打开指定智能表，filter=筛选/组合控制，clear_filter=清除筛选显示全部，sort=排序，set_view=切换视图，set_render_mode=切换呈现模式，focus_row=聚焦某行",
            },
            "row_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "仅展示指定 row_id 列表",
            },
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string", "description": "列名或 column_id"},
                        "op": {"type": "string", "enum": _FILTER_OP_ENUM},
                        "value": {},
                    },
                    "required": ["column", "op"],
                },
                "description": "按字段条件筛选当前打开的表格",
            },
            "search": {"type": "string", "description": "在表格搜索框中应用全文关键词过滤"},
            "sort": {
                "type": "object",
                "properties": {
                    "column": {"type": "string", "description": "列名或 column_id"},
                    "direction": {"type": "string", "enum": ["asc", "desc"]},
                },
                "required": ["column"],
                "description": "按指定列排序",
            },
            "view_id": {"type": "string", "description": "切换到表格内已有的视图 ID"},
            "render_mode": {
                "type": "string",
                "enum": list(_RENDER_MODES),
                "description": "切换呈现模式：主表格/看板/甘特/仪表盘/画廊",
            },
            "focus_row_id": {"type": "string", "description": "滚动并高亮聚焦指定 row_id"},
            "label": {
                "type": "string",
                "description": "在表格顶部显示的简短筛选标签，例如「仅看改签数据」",
            },
        },
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        action = str(arguments.get("action") or "filter").strip().lower()
        if action == "open":
            return "正在打开智能表…"
        if action == "clear_filter":
            return "正在恢复显示全部表格数据…"
        if action == "set_render_mode":
            return "正在切换智能表视图模式…"
        if action == "focus_row":
            return "正在定位表格目标行…"
        return "正在更新智能表筛选视图…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        action = str(arguments.get("action") or "filter").strip().lower()
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        if action == "open":
            if not sheet_path:
                return ToolResult(
                    ok=False,
                    output="打开智能表需要提供 sheet_path。",
                    status="error",
                )
            res = await ctx.invoke_surface_action(
                "live_sheet",
                "sheet.open",
                {"sheet_path": sheet_path},
                timeout_sec=8.0,
            )
            if not res.ok:
                return ToolResult(
                    ok=False,
                    output=res.error_message or "打开智能表失败。",
                    summary="打开表格失败",
                    status="error",
                    metadata={"error_code": res.error_code},
                )
            if not any(
                key in arguments
                for key in (
                    "row_ids", "filters", "search", "sort", "view_id",
                    "render_mode", "focus_row_id", "row_id",
                )
            ):
                return ToolResult(
                    ok=True,
                    output=f"已打开智能表「{sheet_path}」。",
                    summary="已打开智能表",
                    metadata={"action": "open", "sheet_path": sheet_path, **(res.data or {})},
                )
        if action == "clear_filter":
            res = await ctx.invoke_surface_action("live_sheet", "sheet.clear_filter", {}, timeout_sec=8.0)
            if not res.ok:
                return ToolResult(
                    ok=False,
                    output=res.error_message or "清除智能表筛选失败。",
                    summary="清除表格筛选失败",
                    status="error",
                    metadata={"error_code": res.error_code},
                )
            return ToolResult(
                ok=True,
                output="已清除当前智能表的筛选条件，界面已恢复显示全部行。",
                summary="已恢复显示全部表格数据",
                metadata={"action": "clear_filter", **(res.data or {})},
            )

        payload = _build_filter_payload(arguments)
        if not payload:
            return ToolResult(
                ok=False,
                output="请至少提供 row_ids、filters、search、sort、view_id、render_mode、focus_row_id 或 action='clear_filter' 之一。",
                status="error",
            )

        direct = _direct_surface_action(action, payload)
        if direct is not None:
            surface_action, action_args, ok_msg, ok_summary = direct
            res = await ctx.invoke_surface_action("live_sheet", surface_action, action_args, timeout_sec=8.0)
            if not res.ok:
                return ToolResult(
                    ok=False,
                    output=res.error_message or "操作智能表视图失败。",
                    status="error",
                    metadata={"error_code": res.error_code},
                )
            return ToolResult(
                ok=True,
                output=ok_msg,
                summary=ok_summary,
                metadata={"action": action, **action_args, **(res.data or {})},
            )

        res = await ctx.invoke_surface_action("live_sheet", "sheet.apply_filter", payload, timeout_sec=8.0)
        if not res.ok:
            return ToolResult(
                ok=False,
                output=res.error_message or "操作当前智能表视图失败。",
                summary="智能表视图控制失败",
                status="error",
                metadata={"error_code": res.error_code},
            )
        desc = _describe_filter_payload(payload)
        return ToolResult(
            ok=True,
            output=f"已在左侧智能表中生效：{desc}。用户可随时点击表格顶部「显示全部 ×」恢复全部数据。",
            summary=f"智能表已更新：{desc}",
            metadata={"action": action, **payload, **(res.data or {})},
        )


def _build_filter_payload(arguments: Dict[str, Any]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    row_ids = arguments.get("row_ids")
    if isinstance(row_ids, list):
        payload["row_ids"] = [str(item).strip() for item in row_ids if str(item).strip()]
    filters = arguments.get("filters")
    if isinstance(filters, list):
        payload["filters"] = filters
    if "search" in arguments and arguments.get("search") is not None:
        payload["search"] = str(arguments.get("search"))
    sort = arguments.get("sort")
    if isinstance(sort, dict) and str(sort.get("column") or "").strip():
        payload["sort"] = {
            "column": str(sort.get("column")).strip(),
            "direction": "desc" if str(sort.get("direction") or "asc").strip().lower() == "desc" else "asc",
        }
    view_id = str(arguments.get("view_id") or "").strip()
    if view_id:
        payload["view_id"] = view_id
    render_mode = str(arguments.get("render_mode") or "").strip().lower()
    if render_mode in _RENDER_MODES:
        payload["render_mode"] = render_mode
    focus_row_id = str(arguments.get("focus_row_id") or arguments.get("row_id") or "").strip()
    if focus_row_id:
        payload["focus_row_id"] = focus_row_id
    label = str(arguments.get("label") or "").strip()
    if label:
        payload["label"] = label
    return payload


def _direct_surface_action(
    action: str,
    payload: Dict[str, Any],
) -> tuple[str, Dict[str, Any], str, str] | None:
    keys = set(payload.keys())
    if action == "set_view" and keys == {"view_id"}:
        vid = payload["view_id"]
        return ("sheet.set_view", {"view_id": vid}, f"已将当前智能表切换至视图「{vid}」。", f"已切换视图：{vid}")
    if action == "set_render_mode" and keys == {"render_mode"}:
        mode = payload["render_mode"]
        return ("sheet.set_render_mode", {"render_mode": mode}, f"已将当前智能表切换至 {mode} 模式。", f"已切换模式：{mode}")
    if action == "focus_row" and keys == {"focus_row_id"}:
        rid = payload["focus_row_id"]
        return ("sheet.focus_row", {"row_id": rid}, f"已在智能表中定位并打开行 `{rid}`。", f"已定位行 {rid}")
    return None


def _describe_filter_payload(payload: Dict[str, Any]) -> str:
    parts: list[str] = []
    if "row_ids" in payload:
        parts.append(f"仅展示 {len(payload['row_ids'])} 条指定行")
    if "filters" in payload:
        parts.append(f"应用 {len(payload['filters'])} 项字段筛选")
    if payload.get("search"):
        parts.append(f"搜索「{payload['search']}」")
    if "sort" in payload:
        direction = "降序" if payload["sort"]["direction"] == "desc" else "升序"
        parts.append(f"按 {payload['sort']['column']} {direction}排序")
    if payload.get("view_id"):
        parts.append(f"切换视图 {payload['view_id']}")
    if payload.get("render_mode"):
        parts.append(f"切换至 {payload['render_mode']} 模式")
    if payload.get("focus_row_id"):
        parts.append(f"聚焦行 {payload['focus_row_id']}")
    return "，".join(parts) or "已更新视图"


class SheetSaveViewTool(Tool):
    name = "sheet_save_view"
    description = (
        "新建、更新或删除本地 AI 智能表（.qtable.json）的持久化筛选视图（如「已改签记录」「高优先级看板」），"
        "写入表格 views 定义并自动在左侧打开的智能表中刷新且切换到该视图。"
        "不会修改任何行数据或列结构，落盘前会自动保留快照。"
        "当用户要求「保存为视图 / 新建一个筛选视图 / 以后方便直接看这些数据 / 删除某个视图」时调用此工具；"
        "仅临时筛选查看时使用 sheet_control_view。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "sheet_path": {"type": "string", "description": "相对 sheets/ 的表格路径"},
            "action": {
                "type": "string",
                "enum": ["save", "delete"],
                "description": "save=新建或更新持久化视图（默认），delete=删除已有视图",
            },
            "view_id": {"type": "string", "description": "视图唯一 ID（新建可省略自动生成）"},
            "name": {"type": "string", "description": "视图显示名称（save 时必填）"},
            "type": {"type": "string", "enum": list(_RENDER_MODES), "description": "视图呈现类型，默认 table"},
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string", "description": "列名或 column_id"},
                        "op": {"type": "string", "enum": _FILTER_OP_ENUM},
                        "value": {},
                    },
                    "required": ["column", "op"],
                },
            },
            "row_ids": {"type": "array", "items": {"type": "string"}},
            "sort": {
                "type": "object",
                "properties": {
                    "column": {"type": "string"},
                    "direction": {"type": "string", "enum": ["asc", "desc"]},
                },
                "required": ["column"],
            },
            "group_by": {"type": "string"},
            "title_column": {"type": "string"},
            "start_column": {"type": "string"},
            "end_column": {"type": "string"},
            "measure_column": {"type": "string"},
            "card_fields": {"type": "array", "items": {"type": "string"}},
            "activate": {"type": "boolean", "description": "保存后是否立即刷新并切换至该视图，默认 true"},
        },
        "required": ["sheet_path"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        action = str(arguments.get("action") or "save").strip().lower()
        name = str(arguments.get("name") or arguments.get("view_id") or "").strip()
        if action == "delete":
            return f"正在删除智能表视图「{name}」…" if name else "正在删除智能表视图…"
        return f"正在保存智能表视图「{name}」…" if name else "正在保存智能表视图…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        if not sheet_path:
            return ToolResult(ok=False, output="sheet_path 不能为空", status="error")
        action = str(arguments.get("action") or "save").strip().lower()
        if action not in {"save", "delete"}:
            return ToolResult(ok=False, output=f"不支持的 action：{action}", status="error")

        store = get_sheet_store(ctx)
        try:
            table = store.read_table(sheet_path)
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            return sheet_error("读取智能表失败", exc)

        activate = bool(arguments.get("activate", True))
        if action == "delete":
            return await _delete_view(store, table, arguments, ctx, activate=activate)
        return await _save_view(store, table, arguments, ctx, activate=activate)


async def _delete_view(
    store: Any,
    table: Any,
    arguments: Dict[str, Any],
    ctx: ToolExecutionContext,
    *,
    activate: bool,
) -> ToolResult:
    view_id = str(arguments.get("view_id") or "").strip()
    if not view_id:
        return ToolResult(ok=False, output="删除视图需要提供 view_id", status="error")
    if len(table.views) <= 1:
        return ToolResult(ok=False, output="表格至少需要保留一个视图", status="error")
    try:
        new_raw, _ = store.apply_ops(
            table.path,
            [{"op": "delete_view", "view_id": view_id}],
            base_revision=table.revision,
        )
        saved = store.save_table(table.path, new_raw, base_revision=table.revision)
    except (SheetRevisionConflict, SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
        return sheet_error("删除智能表视图失败", exc)

    fallback = str(saved.views[0].get("view_id") or "all") if saved.views else "all"
    if activate:
        await ctx.invoke_surface_action(
            "live_sheet",
            "sheet.reload",
            {"sheet_path": saved.path, "view_id": fallback},
            timeout_sec=8.0,
        )
    return ToolResult(
        ok=True,
        output=f"已删除视图 `{view_id}` 并更新表格。",
        summary=f"已删除视图 {view_id}",
        metadata={"action": "delete", "sheet_path": saved.path, "view_id": view_id, "new_revision": saved.revision},
    )


async def _save_view(
    store: Any,
    table: Any,
    arguments: Dict[str, Any],
    ctx: ToolExecutionContext,
    *,
    activate: bool,
) -> ToolResult:
    name = str(arguments.get("name") or "").strip()
    if not name:
        return ToolResult(ok=False, output="新建或更新视图需要提供 name", status="error")

    existing_ids = {str(v.get("view_id") or "") for v in table.views if isinstance(v, dict)}
    view_id = str(arguments.get("view_id") or "").strip()
    if not view_id:
        idx = len(table.views) + 1
        while f"view_{idx}" in existing_ids:
            idx += 1
        view_id = f"view_{idx}"

    view = _build_view_definition(table.columns, view_id, name, arguments)
    try:
        new_raw, _ = store.apply_ops(
            table.path,
            [{"op": "set_view", "view": view}],
            base_revision=table.revision,
        )
        saved = store.save_table(table.path, new_raw, base_revision=table.revision)
    except (SheetRevisionConflict, SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
        return sheet_error("保存智能表视图失败", exc)

    reloaded = False
    if activate:
        res = await ctx.invoke_surface_action(
            "live_sheet",
            "sheet.reload",
            {"sheet_path": saved.path, "view_id": view_id},
            timeout_sec=8.0,
        )
        reloaded = bool(res.ok)

    detail_parts: list[str] = []
    if view.get("filters"):
        detail_parts.append(f"{len(view['filters'])} 条字段筛选")
    if view.get("row_ids"):
        detail_parts.append(f"{len(view['row_ids'])} 条指定行")
    if view.get("sort"):
        detail_parts.append("含排序")
    detail = f"（{'，'.join(detail_parts)}）" if detail_parts else ""
    sync_note = "，并已在左侧表格中刷新切换至该视图" if reloaded else "，已持久化保存到表格文件"
    return ToolResult(
        ok=True,
        output=f"已保存持久化视图「{view['name']}」（view_id={view_id}）{detail}{sync_note}。",
        summary=f"已保存视图「{view['name']}」",
        metadata={
            "action": "save",
            "sheet_path": saved.path,
            "view_id": view_id,
            "name": view["name"],
            "type": view["type"],
            "reloaded": reloaded,
            "new_revision": saved.revision,
        },
    )


def _build_view_definition(
    columns: list[Dict[str, Any]],
    view_id: str,
    name: str,
    arguments: Dict[str, Any],
) -> Dict[str, Any]:
    view_type = str(arguments.get("type") or "table").strip().lower()
    if view_type not in _RENDER_MODES:
        view_type = "table"
    view: Dict[str, Any] = {"view_id": view_id, "name": name[:60], "type": view_type, "filters": []}

    raw_filters = arguments.get("filters")
    if isinstance(raw_filters, list):
        normalized: list[Dict[str, Any]] = []
        for item in raw_filters:
            if not isinstance(item, dict):
                continue
            col = resolve_column_id(columns, str(item.get("column") or ""))
            op = str(item.get("op") or "eq").strip().lower()
            if not col:
                continue
            entry: Dict[str, Any] = {"column": col, "op": op}
            if op not in {"is_empty", "is_not_empty"} and "value" in item:
                entry["value"] = item.get("value")
            normalized.append(entry)
        view["filters"] = normalized

    raw_row_ids = arguments.get("row_ids")
    if isinstance(raw_row_ids, list):
        cleaned = [str(item).strip() for item in raw_row_ids if str(item).strip()]
        if cleaned:
            view["row_ids"] = cleaned

    raw_sort = arguments.get("sort")
    if isinstance(raw_sort, dict) and str(raw_sort.get("column") or "").strip():
        view["sort"] = {
            "column": resolve_column_id(columns, str(raw_sort.get("column") or "")),
            "direction": "desc" if str(raw_sort.get("direction") or "asc").strip().lower() == "desc" else "asc",
        }

    for key in ("group_by", "title_column", "start_column", "end_column", "measure_column"):
        raw_col = str(arguments.get(key) or "").strip()
        if raw_col:
            view[key] = resolve_column_id(columns, raw_col)

    raw_cards = arguments.get("card_fields")
    if isinstance(raw_cards, list):
        resolved = [resolve_column_id(columns, str(item)) for item in raw_cards if str(item).strip()]
        if resolved:
            view["card_fields"] = resolved
    return view


__all__ = ["SheetControlViewTool", "SheetSaveViewTool"]
