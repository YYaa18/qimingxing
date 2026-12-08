from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.triggers.adapters.base import EventSourceAdapter
from brain.triggers.models import NormalizedTriggerEvent

logger = logging.getLogger("qimingxing.triggers.macos_native")

CalendarFetchCallback = Callable[[float, float], Awaitable[List[Dict[str, Any]]]]


class MacOSNativeEventAdapter(EventSourceAdapter):
    """Cursor-backed upcoming calendar event poller reusing Host Capabilities.

    Degrades gracefully to a zero-op adapter on non-macOS hosts or when no
    Host Capability calendar provider is attached (zero implicit osascript).
    """

    def __init__(
        self,
        engine: Any,
        *,
        fetch_upcoming_events: Optional[CalendarFetchCallback] = None,
        poll_interval_sec: float = 60.0,
        lead_minutes: int = 30,
        platform_name: Optional[str] = None,
    ) -> None:
        self.engine = engine
        self.fetch_upcoming_events = fetch_upcoming_events
        self.poll_interval_sec = max(5.0, float(poll_interval_sec))
        self.lead_minutes = max(5, int(lead_minutes))
        self.platform_name = platform_name or sys.platform
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()

    @property
    def is_supported(self) -> bool:
        return self.platform_name == "darwin" and self.fetch_upcoming_events is not None

    async def start(self) -> None:
        if not self.is_supported:
            logger.info(
                "MacOSNativeEventAdapter running in noop mode (platform=%s)",
                self.platform_name,
            )
            return
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("MacOSNativeEventAdapter poll failed (isolated): %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.poll_interval_sec
                )
            except asyncio.TimeoutError:
                continue

    async def poll_once(self, *, now: Optional[float] = None) -> int:
        if not self.is_supported or self.fetch_upcoming_events is None:
            return 0
        current = now if now is not None else time.time()
        horizon = current + self.lead_minutes * 60.0
        items = await self.fetch_upcoming_events(current, horizon)
        dispatched = 0
        for item in items or []:
            uid = str(item.get("uid") or item.get("id") or item.get("title") or "").strip()
            start_ts = str(item.get("start_at") or item.get("start") or "")
            if not uid:
                continue
            event = NormalizedTriggerEvent(
                connector_id="macos_native",
                event_type="calendar.upcoming",
                dedup_key=f"cal:{uid}:{start_ts}",
                verified_identity="macos_eventkit",
                payload=dict(item),
                trust_tier="local_event",
                received_at=current,
            )
            decisions = await self.engine.ingest(event, now=current)
            dispatched += sum(1 for d in decisions if d.decision == "dispatched")
        return dispatched
