from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Union

from brain.telemetry.models import TraceSpan

logger = logging.getLogger("qimingxing.trace")

SpanWriter = Callable[[List[TraceSpan]], Awaitable[None]]
EventDispatcher = Callable[[List[Dict[str, Any]]], Awaitable[None]]


class SQLiteSpanWriter:
    """Lazy adapter to the repository's authoritative SQLite memory store."""

    def __init__(self, db_path: Path | str, retention_days: int = 30) -> None:
        self.db_path = Path(db_path)
        self.retention_days = retention_days
        self._store: Any = None

    async def start(self) -> None:
        if self._store is None:
            # Keep sqlite3 isolated in brain.memory.sqlite_store by repository rule.
            from brain.memory.sqlite_store import SQLiteMemoryStore

            self._store = SQLiteMemoryStore(self.db_path)
            await self._store.initialize()
            await self._store.cleanup_trace_spans(self.retention_days)

    async def __call__(self, spans: List[TraceSpan]) -> None:
        if not spans:
            return
        if self._store is None:
            await self.start()
        await self._store.add_trace_spans(spans)

    async def close(self) -> None:
        store, self._store = self._store, None
        if store is not None:
            await store.close()


@dataclass(frozen=True)
class _QueueEntry:
    span: TraceSpan
    size_bytes: int
    has_preview: bool = False
    span_status: str = "done"


def _span_size(span: TraceSpan) -> int:
    return len(span.model_dump_json().encode("utf-8"))


def _priority(span: TraceSpan) -> int:
    if span.phase in {"router", "dispatch", "verify", "deliver"}:
        return 3
    if span.component.startswith("aux:") or span.component in {
        "watchdog", "trace_inspect", "memory", "skill",
    }:
        return 1
    return 2


def _ws_event(span: TraceSpan, span_status: str = "done") -> Dict[str, Any]:
    return {
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "trace_id": span.trace_id,
        "ticket_id": span.ticket_id,
        "turn_id": span.turn_id,
        "origin_turn_id": span.origin_turn_id,
        "session_id": span.session_id,
        "phase": span.phase,
        "component": span.component,
        "span_status": str(span_status or "done"),
        "outcome": span.outcome,
        "pitfall_code": span.pitfall_code.value if span.pitfall_code else "",
        "duration_ms": span.duration_ms,
        "started_at": span.started_at,
        "branch": span.branch,
        "worker_slug": span.worker_slug,
        "summary": span.summary,
        "attributes": dict(span.attributes or {}),
    }


class BoundedTracePipeline:
    """Dual-bounded FIFO with an independent SQLite writer and WS dispatcher."""

    def __init__(
        self,
        config: Union["TelemetryConfig", "AppConfig"],  # noqa: F821
        *,
        writer: Optional[SpanWriter] = None,
        ws_dispatcher: Optional[EventDispatcher] = None,
        db_path: Optional[Path | str] = None,
    ) -> None:
        from brain.config_models import AppConfig, TelemetryConfig

        app_config = config if isinstance(config, AppConfig) else None
        self.config = app_config.tools.telemetry if app_config else config
        if not isinstance(self.config, TelemetryConfig):
            raise TypeError("config must be TelemetryConfig or AppConfig")
        if self.config.max_queue_items <= 0 or self.config.max_queue_bytes <= 0:
            raise ValueError("telemetry queue limits must be positive")
        if self.config.flush_batch_size <= 0 or self.config.flush_interval_ms <= 0:
            raise ValueError("telemetry flush settings must be positive")
        self._writer: SpanWriter = writer or SQLiteSpanWriter(
            db_path or (app_config.memory.sqlite_path if app_config else "data/qimingxing_memory.db"),
            retention_days=self.config.retention_days,
        )
        self._ws_dispatcher = ws_dispatcher
        self._queue: Deque[_QueueEntry] = deque()
        # WS traffic is expendable and gets a separate, smaller memory budget.
        self._ws_queue: Deque[_QueueEntry] = deque()
        self._ws_max_items = min(1000, self.config.max_queue_items)
        self._ws_max_bytes = min(2 * 1024 * 1024, self.config.max_queue_bytes)
        self._queue_bytes = 0
        self._ws_queue_bytes = 0
        self._lock = threading.Lock()
        self._writer_ready = asyncio.Event()
        self._ws_ready = asyncio.Event()
        self._stopping = asyncio.Event()
        self._tasks: List[asyncio.Task[None]] = []
        self._started = False
        self._stopped = False
        self._counts: Dict[str, int] = {
            "enqueued": 0, "written": 0, "dropped": 0,
            "dropped_previews": 0, "dropped_oversize": 0,
            "errors": 0, "writer_errors": 0, "ws_errors": 0,
            "ws_dropped": 0, "ws_dispatched": 0, "stop_timeouts": 0,
        }

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                **self._counts,
                "queue_items": len(self._queue),
                "queue_bytes": self._queue_bytes,
                "ws_queue_items": len(self._ws_queue),
                "ws_queue_bytes": self._ws_queue_bytes,
                "started": self._started,
                "stopped": self._stopped,
            }

    def _bump(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counts[name] = self._counts.get(name, 0) + amount

    def _put_ws(self, entry: _QueueEntry) -> None:
        if self._ws_dispatcher is None:
            return
        while self._ws_queue and (
            len(self._ws_queue) >= self._ws_max_items
            or self._ws_queue_bytes + entry.size_bytes > self._ws_max_bytes
        ):
            old = self._ws_queue.popleft()
            self._ws_queue_bytes -= old.size_bytes
            self._counts["ws_dropped"] += 1
        if (
            entry.size_bytes <= self._ws_max_bytes
            and len(self._ws_queue) < self._ws_max_items
        ):
            self._ws_queue.append(entry)
            self._ws_queue_bytes += entry.size_bytes

    def put_ws_live_nowait(self, span: TraceSpan) -> bool:
        """Emit a transient ``running`` lifecycle event to WS only (never persisted to SQLite)."""
        if self._ws_dispatcher is None:
            return False
        try:
            entry = _QueueEntry(span, _span_size(span), False, span_status="running")
            with self._lock:
                if self._stopped:
                    return False
                self._put_ws(entry)
            self._ws_ready.set()
            return True
        except Exception:
            logger.debug("trace live WS enqueue failed", exc_info=True)
            return False

    def put_nowait(self, span: TraceSpan) -> bool:
        """Synchronous, bounded admission. Never performs disk/network I/O."""
        try:
            entry = _QueueEntry(span, _span_size(span), bool(span.input_preview or span.output_preview))
            priority = _priority(span)
            with self._lock:
                if self._stopped:
                    self._counts["dropped"] += 1
                    return False
                full = bool(self._queue) and (
                    len(self._queue) >= self.config.max_queue_items
                    or self._queue_bytes + entry.size_bytes > self.config.max_queue_bytes
                )
                if entry.has_preview and (full or entry.size_bytes > self.config.max_queue_bytes):
                    stripped = span.model_copy(update={"input_preview": "", "output_preview": ""})
                    entry = _QueueEntry(stripped, _span_size(stripped), False)
                    self._counts["dropped_previews"] += 1
                if entry.size_bytes > self.config.max_queue_bytes:
                    self._counts["dropped"] += 1
                    self._counts["dropped_oversize"] += 1
                    return False
                while self._queue and (
                    len(self._queue) >= self.config.max_queue_items
                    or self._queue_bytes + entry.size_bytes > self.config.max_queue_bytes
                ):
                    lowest = min(
                        range(len(self._queue)),
                        key=lambda i: (
                            0 if self._queue[i].has_preview else _priority(self._queue[i].span),
                            i,
                        ),
                    )
                    queued = self._queue[lowest]
                    queued_priority = 0 if queued.has_preview else _priority(queued.span)
                    if queued_priority >= priority and priority < 3:
                        self._counts["dropped"] += 1
                        return False
                    old = self._queue[lowest]
                    del self._queue[lowest]
                    self._queue_bytes -= old.size_bytes
                    self._counts["dropped"] += 1
                self._queue.append(entry)
                self._queue_bytes += entry.size_bytes
                self._counts["enqueued"] += 1
                self._put_ws(entry)
                batch_ready = len(self._queue) >= self.config.flush_batch_size
            if batch_ready:
                self._writer_ready.set()
            return True
        except Exception:
            logger.debug("trace enqueue failed", exc_info=True)
            try:
                self._bump("errors")
            except Exception:
                pass
            return False

    def _take_writer_batch(self) -> List[_QueueEntry]:
        with self._lock:
            batch = []
            for _ in range(min(self.config.flush_batch_size, len(self._queue))):
                batch.append(self._queue.popleft())
                self._queue_bytes -= batch[-1].size_bytes
            return batch

    def _take_ws_batch(self) -> List[_QueueEntry]:
        with self._lock:
            batch = []
            for _ in range(min(100, len(self._ws_queue))):
                batch.append(self._ws_queue.popleft())
                self._ws_queue_bytes -= batch[-1].size_bytes
            return batch

    async def _writer_loop(self) -> None:
        interval = self.config.flush_interval_ms / 1000
        while not self._stopping.is_set() or self._queue:
            self._writer_ready.clear()
            batch = self._take_writer_batch()
            if not batch:
                try:
                    await asyncio.wait_for(self._writer_ready.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                await self._writer([entry.span for entry in batch])
                self._bump("written", len(batch))
            except asyncio.CancelledError:
                self._bump("dropped", len(batch))
                raise
            except Exception:
                logger.debug("trace writer failed", exc_info=True)
                self._bump("errors")
                self._bump("writer_errors")
                self._bump("dropped", len(batch))
            # Full batches flush immediately; partial batches wait for the timer.
            if len(batch) < self.config.flush_batch_size and not self._stopping.is_set():
                remaining = interval
                while remaining > 0 and not self._writer_ready.is_set():
                    started = time.monotonic()
                    try:
                        await asyncio.wait_for(
                            self._writer_ready.wait(), timeout=remaining
                        )
                    except asyncio.TimeoutError:
                        break
                    remaining -= time.monotonic() - started

    async def _ws_loop(self) -> None:
        interval = self.config.ws_dispatch_interval_ms / 1000
        while not self._stopping.is_set() or self._ws_queue:
            self._ws_ready.clear()
            batch = self._take_ws_batch()
            if not batch:
                try:
                    await asyncio.wait_for(self._ws_ready.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                await self._ws_dispatcher([_ws_event(entry.span, entry.span_status) for entry in batch])  # type: ignore[misc]
                self._bump("ws_dispatched", len(batch))
            except asyncio.CancelledError:
                self._bump("ws_dropped", len(batch))
                raise
            except Exception:
                logger.debug("trace WS dispatch failed", exc_info=True)
                self._bump("errors")
                self._bump("ws_errors")
                self._bump("ws_dropped", len(batch))
            remaining = interval
            while remaining > 0 and not self._ws_ready.is_set() and not self._stopping.is_set():
                started = time.monotonic()
                try:
                    await asyncio.wait_for(self._ws_ready.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                remaining -= time.monotonic() - started

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stopped = False
        self._stopping.clear()
        start_writer = getattr(self._writer, "start", None)
        if callable(start_writer):
            try:
                await start_writer()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("trace writer initialization failed", exc_info=True)
                self._bump("errors")
                self._bump("writer_errors")
        self._tasks = [
            asyncio.create_task(self._writer_loop(), name="trace-sqlite-writer"),
            asyncio.create_task(self._ws_loop(), name="trace-ws-dispatcher"),
        ]

    @staticmethod
    def _consume_task_result(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except Exception:
            pass

    async def stop(self, timeout_sec: float = 2.0) -> None:
        if self._stopped:
            return
        timeout = max(0.0, min(float(timeout_sec), 2.0))
        self._stopped = True
        self._stopping.set()
        self._writer_ready.set()
        self._ws_ready.set()
        deadline = time.monotonic() + timeout
        tasks = self._tasks
        self._tasks = []
        if tasks:
            _, pending = await asyncio.wait(
                tasks, timeout=max(0.0, timeout - 0.05)
            )
            if pending:
                self._bump("stop_timeouts")
                for task in pending:
                    task.add_done_callback(self._consume_task_result)
                    task.cancel()
                # asyncio.wait (unlike wait_for) does not wait for a callback that
                # suppresses cancellation, so this grace period is a hard cap.
                await asyncio.wait(
                    pending, timeout=max(0.0, deadline - time.monotonic())
                )
                with self._lock:
                    self._counts["dropped"] += len(self._queue)
                    self._counts["ws_dropped"] += len(self._ws_queue)
                    self._queue.clear()
                    self._ws_queue.clear()
                    self._queue_bytes = 0
                    self._ws_queue_bytes = 0
        close_writer = getattr(self._writer, "close", None)
        if callable(close_writer):
            try:
                await asyncio.wait_for(close_writer(), max(0.0, deadline - time.monotonic()))
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._bump("stop_timeouts")
            except Exception:
                logger.debug("trace writer close failed", exc_info=True)
                self._bump("errors")
        self._started = False
