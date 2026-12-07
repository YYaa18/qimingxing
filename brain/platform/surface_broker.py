from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from protocol.models import (
    SheetSelection,
    SurfaceActionPayload,
    SurfaceActionResultPayload,
    SurfaceContextChangedPayload,
    make_envelope,
)

logger = logging.getLogger("qimingxing.platform.surface_broker")

_MAX_SELECTED_TEXT_CHARS = 2000
_MAX_EXCERPT_CHARS = 1500
_MAX_HEADINGS = 8
_MAX_SAMPLE_ROWS = 8
_MAX_SCHEMA_COLUMNS = 60
_MAX_CELL_CHARS = 500
_MAX_BOUND_SCRIPTS = 12


def _truncate_text(text: str, limit: int) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[:limit] + "…(truncated)"


def _bounded_cell(value: Any) -> Any:
    if isinstance(value, str):
        return _truncate_text(value, _MAX_CELL_CHARS)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    try:
        rendered = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        rendered = str(value)
    return _truncate_text(rendered, _MAX_CELL_CHARS)


def _bounded_schema(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    schema = dict(raw)
    columns = schema.get("columns")
    if isinstance(columns, list) and len(columns) > _MAX_SCHEMA_COLUMNS:
        schema["columns"] = columns[:_MAX_SCHEMA_COLUMNS]
    return schema


def _bounded_sample_rows(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in raw[:_MAX_SAMPLE_ROWS]:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                str(key): _bounded_cell(value)
                for key, value in item.items()
            }
        )
    return rows


def _bounded_bound_scripts(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    scripts: List[Dict[str, Any]] = []
    for item in raw[:_MAX_BOUND_SCRIPTS]:
        if not isinstance(item, dict):
            continue
        scripts.append(
            {
                str(key): _bounded_cell(value)
                for key, value in item.items()
            }
        )
    return scripts


@dataclass
class SurfaceActionResult:
    ok: bool
    status: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""


@dataclass
class ActiveSurfaceSnapshot:
    client_id: str
    surface_id: str
    surface_type: str
    doc_path: str = ""
    doc_title: str = ""
    doc_revision: str = ""
    dirty: bool = False
    heading_path: List[str] = field(default_factory=list)
    selected_text: str = ""
    selection_from: int = 0
    selection_to: int = 0
    surrounding_excerpt: str = ""
    sheet_path: str = ""
    sheet_title: str = ""
    sheet_revision: str = ""
    active_view: str = ""
    sheet_schema: Dict[str, Any] = field(default_factory=dict)
    sheet_selection: Optional[SheetSelection] = None
    sample_rows: List[Dict[str, Any]] = field(default_factory=list)
    bound_scripts: List[Dict[str, Any]] = field(default_factory=list)
    updated_at: float = field(default_factory=time.monotonic)

    @property
    def resource_path(self) -> str:
        return self.sheet_path or self.doc_path

    @property
    def resource_title(self) -> str:
        return self.sheet_title or self.doc_title

    @property
    def resource_revision(self) -> str:
        return self.sheet_revision or self.doc_revision

    @property
    def is_sheet(self) -> bool:
        return self.surface_type == "live_sheet"


@dataclass
class _PendingSurfaceAction:
    client_id: str
    surface_type: str
    action: str
    future: asyncio.Future[SurfaceActionResultPayload]


class SurfaceBroker:
    """Manages active Surface Context snapshots and fail-fast `surface.action` RPCs.

    Follows ADR-0002:
    - Context snapshots are cached in memory per connected Host and injected
      strictly into a turn's L3 dynamic tail (never L0/L1 KV prefix).
    - `surface.action` RPCs never queue into disconnect outboxes, validate
      `client_id` on result, and settle immediately on disconnect.
    """

    def __init__(
        self,
        *,
        clients_provider: Optional[Callable[[], Iterable[Any]]] = None,
        default_timeout_sec: float = 8.0,
    ) -> None:
        self._clients_provider = clients_provider
        self.default_timeout_sec = max(0.1, float(default_timeout_sec))
        self._contexts: Dict[Tuple[str, str], ActiveSurfaceSnapshot] = {}
        self._pending: Dict[str, _PendingSurfaceAction] = {}

    def pending_count(self) -> int:
        return len(self._pending)

    def _iter_online_clients(self) -> List[Any]:
        if self._clients_provider is None:
            return []
        return [
            c
            for c in list(self._clients_provider())
            if not getattr(c, "disconnected", False)
        ]

    @staticmethod
    def _client_declares_surface(client: Any, surface_type: str) -> bool:
        caps = getattr(client, "capabilities", None)
        if caps is None:
            return False
        declared = getattr(caps, "surfaces", None)
        if not declared:
            return False
        return surface_type in declared

    def update_context(
        self,
        client_id: str,
        payload: SurfaceContextChangedPayload,
    ) -> Optional[ActiveSurfaceSnapshot]:
        """Update or clear the active Surface Context for a connected client.

        `live_doc` and `live_sheet` share one flat additive payload; the broker
        keys snapshots by `(client_id, surface_type)` so both surfaces can be
        active at the same time on the same host.
        """
        surface_type = str(payload.surface_type or "live_doc").strip() or "live_doc"
        is_sheet = surface_type == "live_sheet"
        key = (client_id, surface_type)
        doc_path = str(payload.doc_path or "").strip()
        sheet_path = str(payload.sheet_path or "").strip()
        resource_path = (sheet_path or doc_path) if is_sheet else doc_path
        if not payload.active or not resource_path:
            self._contexts.pop(key, None)
            return None

        if is_sheet:
            raw_selection = payload.sheet_selection
            selected_text = _truncate_text(
                str(raw_selection.selected_text if raw_selection else "").strip(),
                _MAX_SELECTED_TEXT_CHARS,
            )
            sheet_selection = (
                SheetSelection(
                    row_ids=[str(item) for item in (raw_selection.row_ids or [])][:200],
                    column_ids=[
                        str(item) for item in (raw_selection.column_ids or [])
                    ][:200],
                    cell_range=str(raw_selection.cell_range or "").strip(),
                    selected_text=selected_text,
                )
                if raw_selection is not None
                else None
            )
            snapshot = ActiveSurfaceSnapshot(
                client_id=client_id,
                surface_id=str(payload.surface_id or "workspace_live_sheet").strip()
                or "workspace_live_sheet",
                surface_type=surface_type,
                sheet_path=resource_path,
                sheet_title=str(payload.sheet_title or "").strip(),
                sheet_revision=str(payload.sheet_revision or "").strip(),
                active_view=str(payload.active_view or "").strip(),
                sheet_schema=_bounded_schema(payload.sheet_schema),
                sheet_selection=sheet_selection,
                sample_rows=_bounded_sample_rows(payload.sample_rows),
                bound_scripts=_bounded_bound_scripts(payload.bound_scripts),
                dirty=bool(payload.dirty),
                selected_text=selected_text,
            )
            self._contexts[key] = snapshot
            return snapshot

        sel = payload.selection
        selected_text = _truncate_text(
            str(sel.selected_text if sel else "").strip(),
            _MAX_SELECTED_TEXT_CHARS,
        )
        excerpt = _truncate_text(
            str(payload.surrounding_excerpt or "").strip(),
            _MAX_EXCERPT_CHARS,
        )
        headings = [
            str(h).strip()
            for h in (payload.heading_path or [])
            if str(h).strip()
        ][:_MAX_HEADINGS]

        snapshot = ActiveSurfaceSnapshot(
            client_id=client_id,
            surface_id=str(payload.surface_id or "workspace_live_doc").strip()
            or "workspace_live_doc",
            surface_type=surface_type,
            doc_path=doc_path,
            doc_title=str(payload.doc_title or "").strip(),
            doc_revision=str(payload.doc_revision or "").strip(),
            dirty=bool(payload.dirty),
            heading_path=headings,
            selected_text=selected_text,
            selection_from=int(sel.from_pos) if sel else 0,
            selection_to=int(sel.to_pos) if sel else 0,
            surrounding_excerpt=excerpt,
        )
        self._contexts[key] = snapshot
        return snapshot

    def get_active_context(
        self,
        surface_type: str = "live_doc",
        *,
        preferred_client_id: Optional[str] = None,
    ) -> Optional[ActiveSurfaceSnapshot]:
        online_ids = {
            str(getattr(c, "client_id", ""))
            for c in self._iter_online_clients()
        }
        if preferred_client_id and (preferred_client_id, surface_type) in self._contexts:
            if not online_ids or preferred_client_id in online_ids:
                return self._contexts[(preferred_client_id, surface_type)]

        candidates = [
            snap
            for (cid, stype), snap in self._contexts.items()
            if stype == surface_type and (not online_ids or cid in online_ids)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda s: s.updated_at, reverse=True)
        return candidates[0]

    def format_l3_context(
        self,
        *,
        surface_type: str = "live_doc",
        preferred_client_id: Optional[str] = None,
        redact_fn: Optional[Callable[[str], str]] = None,
    ) -> str:
        """Render a bounded, redacted L3 dynamic tail block for the active Live Document."""
        snap = self.get_active_context(
            surface_type, preferred_client_id=preferred_client_id
        )
        if snap is None:
            return ""

        def _clean(text: str) -> str:
            return redact_fn(text) if redact_fn is not None else text

        if snap.is_sheet:
            return self._format_sheet_l3_context(snap, _clean)

        status_label = "有未保存修改" if snap.dirty else "已保存"
        lines = [
            "【当前打开的活文档（Live Document Surface）】",
            f"- 文档路径: {snap.doc_path}",
        ]
        if snap.doc_title:
            lines.append(f"- 标题: {_clean(snap.doc_title)}")
        if snap.doc_revision:
            lines.append(
                f"- 当前修订号 (base_revision): {snap.doc_revision}（状态：{status_label}）"
            )
        if snap.heading_path:
            lines.append(f"- 所在章节: {' > '.join(_clean(h) for h in snap.heading_path)}")
        if snap.selected_text:
            lines.append("- 用户当前选中文本:")
            lines.append(f"```text\n{_clean(snap.selected_text)}\n```")
        if snap.surrounding_excerpt:
            lines.append("- 光标附近上下文摘录:")
            lines.append(f"```text\n{_clean(snap.surrounding_excerpt)}\n```")
        lines.append(
            "（当用户要求改写、润色、补充或修改上述文档时，应优先调用 `doc_propose_diff` 并携带上面的 `doc_path` 与 `base_revision`，变更会以 Inline Diff 审阅层呈现在文档内由用户确认。）"
        )
        return "\n".join(lines)

    @staticmethod
    def _format_sheet_l3_context(
        snap: ActiveSurfaceSnapshot,
        clean: Callable[[str], str],
    ) -> str:
        status_label = "有未保存修改" if snap.dirty else "已保存"
        lines = [
            "【当前打开的智能表（Live Sheet Surface）】",
            f"- 表格路径: {snap.sheet_path}",
        ]
        if snap.sheet_title:
            lines.append(f"- 标题: {clean(snap.sheet_title)}")
        if snap.sheet_revision:
            lines.append(
                f"- 当前修订号 (base_revision): {snap.sheet_revision}（状态：{status_label}）"
            )
        if snap.active_view:
            lines.append(f"- 当前视图: {clean(snap.active_view)}")

        columns = snap.sheet_schema.get("columns")
        if isinstance(columns, list) and columns:
            rendered_columns: List[str] = []
            for column in columns[:30]:
                if not isinstance(column, dict):
                    continue
                name = str(
                    column.get("name")
                    or column.get("title")
                    or column.get("column_id")
                    or ""
                ).strip()
                column_type = str(column.get("type") or "").strip()
                if not name:
                    continue
                rendered_columns.append(
                    f"{clean(name)} ({clean(column_type)})" if column_type else clean(name)
                )
            if rendered_columns:
                lines.append(
                    f"- 列 ({len(columns)}): " + "、".join(rendered_columns)
                )

        selection = snap.sheet_selection
        if selection is not None:
            selected_parts: List[str] = []
            if selection.cell_range:
                selected_parts.append(f"范围={clean(selection.cell_range)}")
            if selection.row_ids:
                selected_parts.append(
                    "rows=" + ", ".join(clean(item) for item in selection.row_ids[:10])
                )
            if selection.column_ids:
                selected_parts.append(
                    "columns="
                    + ", ".join(clean(item) for item in selection.column_ids[:10])
                )
            if selected_parts:
                lines.append("- 用户当前选中: " + "；".join(selected_parts))
            if selection.selected_text:
                lines.append("- 选中文本:")
                lines.append(f"```text\n{clean(selection.selected_text)}\n```")

        if snap.sample_rows:
            lines.append("- 样例行（最多 8 行，已截断）:")
            lines.append(
                "```json\n"
                + clean(json.dumps(snap.sample_rows, ensure_ascii=False, indent=2))
                + "\n```"
            )

        if snap.bound_scripts:
            script_names = [
                str(item.get("name") or item.get("script_id") or "").strip()
                for item in snap.bound_scripts
                if isinstance(item, dict)
            ]
            script_names = [name for name in script_names if name]
            if script_names:
                lines.append(
                    "- 已绑定脚本: " + "、".join(clean(name) for name in script_names[:10])
                )

        if snap.sheet_path.lower().endswith(".qsheet.json"):
            lines.append(
                "（当前打开的是**自由电子表格 `.qsheet.json`**，支持合并单元格、多工作表与 A1 坐标公式。操作指引：1）先用 `workbook_inspect_layout` 理解版式与合并表头，再用 `workbook_read_range` 按 A1 区域读取明细；2）需要定位/标出异常单元格时调用 `workbook_highlight`；3）需要修改单元格/公式、合并或拆分单元格、增删行列或新增 Sheet 时，调用 `workbook_propose_edits` 提交待审阅提案。）"
            )
        else:
            lines.append(
                "（操作指引：1）当用户要求临时只展示指定数据、筛选、过滤、排序、切换视图/看板/甘特/仪表盘、聚焦某行或恢复全部数据时，先用 `sheet_query` 查清目标行（含 `row_id`），再调用 `sheet_control_view` 直接操作左侧表格界面（无需在聊天里粘贴大段 Markdown 表格）；2）当用户要求新建/保存持久化筛选视图（方便后续重复查看）或删除已有视图时，调用 `sheet_save_view` 落盘并自动切换；3）当用户要求修改、补充、批量填充或清洗单元格/列数据时，调用 `sheet_propose_diff` 并携带上面的 `sheet_path` 与 `base_revision`，变更会以 Inline Diff 审阅层呈现在表格内由用户确认。）"
            )
        return "\n".join(lines)

    def select_host(
        self,
        surface_type: str = "live_doc",
        *,
        preferred_client_id: Optional[str] = None,
    ) -> Optional[Any]:
        """Select the highest-priority online Host declaring `surface_type`."""
        candidates = [
            c
            for c in self._iter_online_clients()
            if self._client_declares_surface(c, surface_type)
        ]
        if not candidates:
            return None

        if preferred_client_id:
            for c in candidates:
                if getattr(c, "client_id", None) == preferred_client_id:
                    return c

        # Prefer a host that currently has an active context on this surface.
        active_client_ids = {
            cid for (cid, stype) in self._contexts.keys() if stype == surface_type
        }
        for c in candidates:
            if getattr(c, "client_id", None) in active_client_ids:
                return c

        for c in candidates:
            caps = getattr(c, "capabilities", None)
            if (
                getattr(c, "role", None) == "body"
                and getattr(c, "client_type", None) != "body_godot"
                and bool(getattr(caps, "native_desktop", False))
            ):
                return c

        for c in candidates:
            if getattr(c, "role", None) == "body":
                return c

        return candidates[0]

    def handle_result(
        self,
        payload: SurfaceActionResultPayload,
        *,
        client_id: Optional[str] = None,
    ) -> bool:
        """Resolve an in-flight `surface.action` future from a Host's `surface.action_result`."""
        entry = self._pending.get(payload.request_id)
        if entry is None:
            return False
        if client_id is not None and entry.client_id and client_id != entry.client_id:
            logger.warning(
                "Ignoring surface.action_result request_id=%s from unexpected client=%s (expected=%s)",
                payload.request_id,
                client_id,
                entry.client_id,
            )
            return False
        self._pending.pop(payload.request_id, None)
        if not entry.future.done():
            entry.future.set_result(payload)
        return True

    def on_client_disconnected(self, client_id: str) -> int:
        """Clear Surface Contexts and immediately fail all in-flight RPCs for a disconnected Host."""
        for key in list(self._contexts.keys()):
            if key[0] == client_id:
                self._contexts.pop(key, None)

        settled = 0
        for req_id, entry in list(self._pending.items()):
            if entry.client_id != client_id:
                continue
            self._pending.pop(req_id, None)
            if not entry.future.done():
                entry.future.set_result(
                    SurfaceActionResultPayload(
                        request_id=req_id,
                        surface_type=entry.surface_type,
                        action=entry.action,
                        ok=False,
                        error_code="host_disconnected",
                        error_message=f"宿主连接已断开，未能完成 `{entry.action}`。",
                    )
                )
            settled += 1
        return settled

    async def invoke_action(
        self,
        surface_type: str,
        action: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        surface_id: str = "workspace_live_doc",
        turn_id: Optional[str] = None,
        preferred_client_id: Optional[str] = None,
        timeout_sec: Optional[float] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> SurfaceActionResult:
        effective_timeout = (
            max(0.1, float(timeout_sec))
            if timeout_sec is not None
            else self.default_timeout_sec
        )
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError(
                f"Surface action `{action}` cancelled before dispatch"
            )

        target = self.select_host(
            surface_type, preferred_client_id=preferred_client_id
        )
        if target is None:
            return SurfaceActionResult(
                ok=False,
                error_code="not_supported",
                error_message=f"当前没有在线客户端支持 `{surface_type}` 协同工作台，无法执行 `{action}`。",
            )

        request_id = f"sact_{uuid.uuid4().hex[:12]}"
        client_id = str(getattr(target, "client_id", ""))
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[SurfaceActionResultPayload] = loop.create_future()
        self._pending[request_id] = _PendingSurfaceAction(
            client_id=client_id,
            surface_type=surface_type,
            action=action,
            future=fut,
        )

        payload = SurfaceActionPayload(
            request_id=request_id,
            surface_type=surface_type,
            surface_id=surface_id,
            action=action,
            args=dict(args or {}),
            timeout_ms=max(100, min(120000, int(effective_timeout * 1000))),
        )
        env = make_envelope("brain", "surface.action", payload, turn_id=turn_id)

        try:
            await target.send_envelope(env, queue_on_disconnect=False)
            if getattr(target, "disconnected", False):
                self._pending.pop(request_id, None)
                return SurfaceActionResult(
                    ok=False,
                    error_code="host_disconnected",
                    error_message=f"向宿主发送 `{action}` 时连接已断开。",
                )

            if cancel_event is None:
                res_payload = await asyncio.wait_for(fut, timeout=effective_timeout)
            else:
                cancel_task = asyncio.create_task(cancel_event.wait())
                try:
                    done, _ = await asyncio.wait(
                        {fut, cancel_task},
                        timeout=effective_timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if cancel_task in done and not fut.done():
                        raise asyncio.CancelledError(
                            f"Surface action `{action}` cancelled while awaiting Host"
                        )
                    if not fut.done():
                        raise asyncio.TimeoutError()
                    res_payload = fut.result()
                finally:
                    if not cancel_task.done():
                        cancel_task.cancel()
        except asyncio.TimeoutError:
            self._pending.pop(request_id, None)
            logger.warning(
                "Surface action `%s` timed out after %.1fs (client=%s)",
                action,
                effective_timeout,
                client_id,
            )
            return SurfaceActionResult(
                ok=False,
                error_code="timeout",
                error_message=f"等待桌面活文档响应 `{action}` 超时（{effective_timeout:.1f}s）。",
            )
        except asyncio.CancelledError:
            self._pending.pop(request_id, None)
            raise
        except Exception as exc:
            self._pending.pop(request_id, None)
            logger.warning("Surface action `%s` dispatch failed: %s", action, exc)
            return SurfaceActionResult(
                ok=False,
                error_code="execution_failed",
                error_message=f"派发 `{action}` 失败: {exc}",
            )

        return SurfaceActionResult(
            ok=bool(res_payload.ok),
            status=str(res_payload.status or ""),
            data=dict(res_payload.data or {}),
            error_code=str(res_payload.error_code or ""),
            error_message=str(res_payload.error_message or ""),
        )
