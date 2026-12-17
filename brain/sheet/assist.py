from __future__ import annotations

import json
from typing import Any, AsyncIterator, Dict, List, Optional

from brain.wiki.inline_assist import stream_inline_assist_events


def _cell_text(value: Any, limit: int = 400) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            text = str(value)
    else:
        text = str(value)
    text = text.strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def build_sheet_assist_context(
    table: Any,
    *,
    selection: Optional[Dict[str, Any]] = None,
    active_view: str = "",
    client_revision: str = "",
    data_scope: Optional[Dict[str, Any]] = None,
    request_id: str = "",
) -> tuple[str, str]:
    """Build a bounded, server-sourced sheet anchor with explicit data scope (E4.1)."""
    from brain.sheet.analytics import filter_table_rows

    selection = selection if isinstance(selection, dict) else {}
    data_scope = data_scope if isinstance(data_scope, dict) else {}

    # E4.1 / F1.2: Do not truncate explicit selection down to 4 rows/cols;
    # if >500 rows are explicitly passed, cap for prompt safety and note it explicitly.
    raw_sel_row_ids = [
        str(item).strip()
        for item in (selection.get("row_ids") or [])
        if str(item).strip()
    ]
    row_ids = raw_sel_row_ids[:500]
    selection_truncated = len(raw_sel_row_ids) > 500
    column_ids = [
        str(item).strip()
        for item in (selection.get("column_ids") or [])
        if str(item).strip()
    ][:60]

    all_rows = [row for row in (getattr(table, "rows", None) or []) if isinstance(row, dict)]
    rows_by_id = {str(row.get("row_id") or ""): row for row in all_rows}
    selected_rows = [rows_by_id[row_id] for row_id in row_ids if row_id in rows_by_id]

    scope_filters = data_scope.get("filters") if isinstance(data_scope.get("filters"), list) else []
    scope_search = str(data_scope.get("search") or "").strip()
    has_explicit_row_whitelist = isinstance(data_scope.get("row_ids"), list)
    raw_scope_row_ids = (
        [str(rid).strip() for rid in data_scope["row_ids"] if str(rid).strip()]
        if has_explicit_row_whitelist
        else []
    )
    scope_row_ids = raw_scope_row_ids[:500]
    scope_row_ids_truncated = len(raw_scope_row_ids) > 500
    scope_sort = data_scope.get("sort") if isinstance(data_scope.get("sort"), (dict, list)) else None
    has_unsaved_edits = bool(data_scope.get("has_unsaved_edits", False))

    filtered_rows = all_rows
    filter_eval_error = ""
    if scope_filters or scope_search or has_explicit_row_whitelist:
        try:
            filtered_rows = filter_table_rows(
                table,
                filters=scope_filters,
                search=scope_search,
                row_ids=scope_row_ids if has_explicit_row_whitelist else None,
            )
        except Exception as exc:
            # F1.2: Never silently widen an invalid filter back to all_rows.
            filter_eval_error = str(exc)
            filtered_rows = []

    filtered_row_id_set = {str(r.get("row_id") or "") for r in filtered_rows}
    selection_in_filter_count = sum(1 for rid in row_ids if rid in filtered_row_id_set)
    has_active_filter = bool(scope_filters or scope_search or has_explicit_row_whitelist)

    if selected_rows:
        scope_mode = "selection"
    elif has_active_filter:
        scope_mode = "filtered"
    else:
        scope_mode = "all"

    # Choose preview rows from the active scope (up to 16 rows so an 8-row selection is fully visible)
    preview_source = selected_rows if selected_rows else (filtered_rows if has_active_filter else all_rows)

    columns: List[Dict[str, Any]] = []
    for column in (getattr(table, "columns", None) or [])[:60]:
        if not isinstance(column, dict):
            continue
        item: Dict[str, Any] = {
            "column_id": str(column.get("column_id") or ""),
            "name": str(column.get("name") or ""),
            "type": str(column.get("type") or "text"),
        }
        options = column.get("options")
        if isinstance(options, list) and options:
            item["options"] = [str(option) for option in options[:30]]
        if column.get("formula"):
            item["formula"] = str(column.get("formula"))[:300]
        columns.append(item)

    sample_rows: List[Dict[str, Any]] = []
    for row in preview_source[:16]:
        sample: Dict[str, Any] = {"row_id": str(row.get("row_id") or "")}
        for column in columns:
            key = column["column_id"]
            if not key:
                continue
            value = _cell_text(row.get(key))
            if value:
                sample[key] = value
        sample_rows.append(sample)

    selected_text = _cell_text(selection.get("selected_text"), limit=4000)
    if not selected_text:
        for row in selected_rows[:1]:
            for column_id in column_ids[:1]:
                selected_text = _cell_text(row.get(column_id), limit=4000)
                if selected_text:
                    break

    views = [
        {
            "view_id": str(item.get("view_id") or ""),
            "name": str(item.get("name") or ""),
            "type": str(item.get("type") or "table"),
        }
        for item in (getattr(table, "views", None) or [])
        if isinstance(item, dict)
    ][:20]

    scope_descriptor: Dict[str, Any] = {
        "mode": scope_mode,
        "request_id": str(request_id or ""),
        "revision": table.revision,
        "total_rows": len(all_rows),
        "filtered_rows": len(filtered_rows),
        "selected_rows": len(selected_rows),
        "has_active_filter": has_active_filter,
        "filters": scope_filters,
        "search": scope_search,
        "sort": scope_sort,
        "has_unsaved_edits": has_unsaved_edits,
    }
    if selected_rows and has_active_filter:
        scope_descriptor["selection_in_filter_count"] = selection_in_filter_count
        if selection_in_filter_count != len(selected_rows):
            scope_descriptor["scope_conflict_note"] = (
                f"当前显式选中 {len(selected_rows)} 行，其中 {selection_in_filter_count} 行在当前筛选条件（{len(filtered_rows)} 行）内；"
                "回答时请明确说明按选区还是按筛选结果计算。"
            )
    if filter_eval_error:
        scope_descriptor["filter_eval_error"] = filter_eval_error
    if selection_truncated or scope_row_ids_truncated:
        scope_descriptor["scope_truncated_note"] = (
            f"行列表超过 500 条上下文预览上限（选区 {len(raw_sel_row_ids)} 条，白名单 {len(raw_scope_row_ids)} 条），"
            "请通过筛选条件调用 `sheet_aggregate` 对全量行精确计算。"
        )
    if has_unsaved_edits:
        scope_descriptor["unsaved_edits_note"] = (
            f"客户端存在未保存修改；服务端工具与聚合当前基于磁盘版本 revision `{table.revision}` 计算，请向用户说明口径。"
        )

    payload: Dict[str, Any] = {
        "sheet_path": table.path,
        "title": table.title,
        "revision": table.revision,
        "row_count": len(all_rows),
        "column_count": len(getattr(table, "columns", None) or []),
        "columns": columns,
        "views": views,
        "active_view": str(active_view or ""),
        "data_scope": scope_descriptor,
        "selection": {
            "row_ids": row_ids,
            "column_ids": column_ids,
            "selected_text": selected_text,
        },
        "sample_rows": sample_rows,
    }
    if client_revision and client_revision != table.revision:
        payload["client_revision_note"] = (
            f"客户端 revision `{client_revision}` 已过期；"
            f"当前磁盘 revision 为 `{table.revision}`，生成提案必须使用后者。"
        )
    context = (
        "以下是当前智能表的只读快照与本轮显式数据范围（data_scope）。"
        "临时筛选/排序/只展示指定行/切换视图使用 `sheet_control_view`；"
        "新建或保存持久化筛选视图使用 `sheet_save_view`；"
        "修改表格数据使用 `sheet_propose_diff`；"
        "全量精确统计/分组占比/期间环比优先调用 `sheet_aggregate`（不按单页截断），明细查询调用 `sheet_read` / `sheet_query`。\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"), indent=2)
    )
    if len(context) > 16000:
        context = context[:16000] + "\n…（表格上下文已截断）"
    return context, selected_text


async def stream_sheet_assist_events(
    *,
    hub: Any,
    wiki_store: Any,
    config: Any,
    sheet_path: str,
    sheet_title: str,
    sheet_revision: str,
    sheet_context: str,
    selected_text: str,
    instruction: str,
    history: List[Dict[str, str]],
    request_id: str = "",
) -> AsyncIterator[str]:
    """Delegate to the shared inline-assist loop with sheet-specific prompting/tool detection."""
    async for event in stream_inline_assist_events(
        hub=hub,
        wiki_store=wiki_store,
        config=config,
        doc_path=sheet_path,
        doc_title=sheet_title,
        markdown=sheet_context,
        selected_text=selected_text,
        instruction=instruction,
        preset="sheet",
        history=history,
        surface_kind="sheet",
        surface_revision=sheet_revision,
        force_tools=True,
        request_id=request_id,
    ):
        yield event
