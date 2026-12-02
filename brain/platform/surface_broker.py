from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from protocol.models import (
    SurfaceActionPayload,
    SurfaceActionResultPayload,
    SurfaceContextChangedPayload,
    make_envelope,
)

logger = logging.getLogger("qimingxing.platform.surface_broker")

_MAX_SELECTED_TEXT_CHARS = 2000
_MAX_EXCERPT_CHARS = 1500
_MAX_HEADINGS = 8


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
    doc_path: str
    doc_title: str
    doc_revision: str
    dirty: bool = False
    heading_path: List[str] = field(default_factory=list)
    selected_text: str = ""
    selection_from: int = 0
    selection_to: int = 0
    surrounding_excerpt: str = ""
    updated_at: float = field(default_factory=time.monotonic)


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
        """Update or clear the active Surface Context for a connected client."""
        surface_type = str(payload.surface_type or "live_doc").strip() or "live_doc"
        key = (client_id, surface_type)
        doc_path = str(payload.doc_path or "").strip()
        if not payload.active or not doc_path:
            self._contexts.pop(key, None)
            return None

        sel = payload.selection
        selected_text = str(sel.selected_text if sel else "").strip()
        if len(selected_text) > _MAX_SELECTED_TEXT_CHARS:
            selected_text = selected_text[:_MAX_SELECTED_TEXT_CHARS] + "…(truncated)"

        excerpt = str(payload.surrounding_excerpt or "").strip()
        if len(excerpt) > _MAX_EXCERPT_CHARS:
            excerpt = excerpt[:_MAX_EXCERPT_CHARS] + "…(truncated)"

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
