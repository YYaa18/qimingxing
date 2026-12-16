from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from protocol.models import (
    AvatarStatePayload,
    OutputCardPayload,
    OutputTextDeltaPayload,
    OutputTurnEndPayload,
    OutputTurnStartPayload,
    SystemErrorPayload,
    make_envelope,
)

from brain.memory.models import normalize_thread_id
from brain.tools.base import finish_trace_span, resolve_trace_emitter


class TurnFinalizer:
    """One-turn output and persistence guard shared by LLM and command paths.

    All terminal operations are idempotent. The owning Hub keeps the instance
    registered until the turn task exits, so cancellation can terminate a turn
    even while session resolution is still awaiting storage.
    """

    def __init__(self, hub: Any, conn: Any, turn_id: str, user_text: str, thread_id: str = "") -> None:
        self.hub = hub
        self.conn = conn
        self.turn_id = turn_id
        self.user_text = user_text
        self.thread_id = normalize_thread_id(thread_id)
        self.started = time.perf_counter()
        self.trace_id = f"trc_{turn_id}"
        self.trace_emitter = resolve_trace_emitter(hub)
        self.trace_handle: Any = None
        self.outcome = "ok"
        self._started_event = False
        self._text_event = False
        self._text_final_event = False
        self._cards: set[str] = set()
        self._end_event = False
        self._history_persisted = False
        self._trace_finished = False

    def bind_thread(self, thread_id: str) -> None:
        self.thread_id = str(thread_id or "")
        if hasattr(self.conn, "active_thread_id"):
            self.conn.active_thread_id = self.thread_id or None

    def bind_trace(self, handle: Any) -> None:
        if self.trace_handle is None:
            self.trace_handle = handle

    async def start(self, *, profile: Any = None, command: bool = False) -> None:
        if self._started_event or self._end_event:
            return
        self._started_event = True
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "output.turn_start",
                OutputTurnStartPayload(
                    profile=(getattr(profile, "name", "") or "command") if command else profile.name,
                    provider="" if command else profile.provider,
                    model="" if command else profile.model,
                    origin_client_id=self.conn.client_id,
                    origin_client_type=self.conn.client_type,
                    user_text=self.user_text,
                    thread_id=self.thread_id,
                ),
                turn_id=self.turn_id,
            ),
        )
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "avatar.state",
                AvatarStatePayload(emotion="thinking", intensity=0.7, activity="thinking"),
                turn_id=self.turn_id,
            ),
        )

    async def emit_text(self, text: str) -> None:
        """Emit a complete deterministic command answer as one text event."""
        if self._text_event or self._end_event:
            return
        self._text_event = True
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "output.text_delta",
                OutputTextDeltaPayload(seq=1, delta=str(text or ""), is_final=False),
                turn_id=self.turn_id,
            ),
        )

    async def finish_text(self, *, seq: int = 2) -> None:
        if self._text_final_event or self._end_event:
            return
        self._text_final_event = True
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "output.text_delta",
                OutputTextDeltaPayload(seq=seq, delta="", is_final=True),
                turn_id=self.turn_id,
            ),
        )

    async def emit_card(self, card: Any) -> None:
        payload = card if isinstance(card, OutputCardPayload) else OutputCardPayload(**dict(card))
        if payload.card_id in self._cards or self._end_event:
            return
        self._cards.add(payload.card_id)
        action_prompts = {
            action.id: action.prompt
            for action in payload.actions
            if getattr(action, "prompt", None)
        }
        self.hub._register_card_actions(payload.card_id, [action.id for action in payload.actions], action_prompts)
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope("brain", "output.card", payload, turn_id=self.turn_id),
        )

    async def complete(self, *, sources: Optional[List[Any]] = None, media: Optional[List[Any]] = None) -> None:
        if self._end_event:
            return
        self._end_event = True
        self.outcome = "ok"
        self.hub._turn_end_sent.add(self.turn_id)
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "output.turn_end",
                OutputTurnEndPayload(
                    finish_reason="completed",
                    elapsed_ms=int((time.perf_counter() - self.started) * 1000),
                    sources=sources or [],
                    media=media or [],
                    thread_id=self.thread_id,
                ),
                turn_id=self.turn_id,
            ),
        )
        await self._idle()

    async def cancel(self) -> None:
        if self._end_event:
            return
        self._end_event = True
        self.outcome = "error"
        self.hub._turn_end_sent.add(self.turn_id)
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "output.turn_end",
                OutputTurnEndPayload(finish_reason="cancelled", thread_id=self.thread_id),
                turn_id=self.turn_id,
            ),
        )
        await self._idle()

    async def fail(self, *, code: str, message: str, recoverable: bool = True) -> None:
        if self._end_event:
            return
        self.outcome = "error"
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "system.error",
                SystemErrorPayload(code=code, message=message, recoverable=recoverable),
                turn_id=self.turn_id,
            ),
        )
        await self.complete_error()

    async def complete_error(self) -> None:
        if self._end_event:
            return
        self._end_event = True
        self.outcome = "error"
        self.hub._turn_end_sent.add(self.turn_id)
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "output.turn_end",
                OutputTurnEndPayload(
                    finish_reason="error",
                    elapsed_ms=int((time.perf_counter() - self.started) * 1000),
                    thread_id=self.thread_id,
                ),
                turn_id=self.turn_id,
            ),
        )
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "avatar.state",
                AvatarStatePayload(emotion="warning", intensity=0.8, activity="idle"),
                turn_id=self.turn_id,
            ),
        )

    async def _idle(self) -> None:
        await self.hub._send_with_mirrors(
            self.conn,
            make_envelope(
                "brain",
                "avatar.state",
                AvatarStatePayload(emotion="neutral", intensity=0.5, activity="idle"),
                turn_id=self.turn_id,
            ),
        )

    async def persist_history(
        self,
        assistant_text: str,
        *,
        card_payloads: Optional[List[Dict[str, Any]]] = None,
        desktop_context_summary: str = "",
        sources: Optional[List[Dict[str, Any]]] = None,
        media: Optional[List[Dict[str, Any]]] = None,
    ) -> tuple[Any, Any]:
        """Persist one user/assistant pair; command callers never record usage."""
        if self._history_persisted:
            return None, None
        self._history_persisted = True
        backend = self.hub.memory_backend
        if backend is not None and self.thread_id:
            user_rec = await backend.append_message(
                session_id=self.thread_id,
                turn_id=self.turn_id,
                role="user",
                content=self.user_text,
                desktop_context_summary=desktop_context_summary,
            )
            assistant_rec = None
            stored_content = assistant_text or "\n\n".join(
                str(card.get("content_markdown") or "") for card in (card_payloads or []) if card.get("content_markdown")
            )
            if stored_content or card_payloads:
                assistant_rec = await backend.append_message(
                    session_id=self.thread_id,
                    turn_id=self.turn_id,
                    role="assistant",
                    content=stored_content,
                    desktop_context_summary=desktop_context_summary,
                    sources=sources or [],
                    media=media or [],
                    cards=card_payloads or [],
                )
            return user_rec, assistant_rec

        key = f"{self.conn.client_id}:{self.thread_id}" if self.thread_id else self.conn.client_id
        self.hub.memory_store.append_turn(key, "user", self.user_text, scene_summary=desktop_context_summary)
        if assistant_text:
            self.hub.memory_store.append_turn(key, "assistant", assistant_text, scene_summary=desktop_context_summary)
        return None, None

    def finish_trace(self) -> None:
        if self.trace_handle is None or self._trace_finished:
            return
        self._trace_finished = True
        finish_trace_span(
            self.hub.config,
            self.trace_handle,
            outcome=self.outcome,
            summary=f"前台对话结束（{self.outcome}）",
            input_preview=self.user_text,
            metrics={"duration_ms": int((time.perf_counter() - self.started) * 1000)},
        )

    def close(self) -> None:
        self.hub._turn_finalizers.pop(self.turn_id, None)
