from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from brain.triggers.adapters.base import EventSourceAdapter
from brain.triggers.guard import is_blocked_credential_path
from brain.triggers.models import NormalizedTriggerEvent

logger = logging.getLogger("qimingxing.triggers.file_watch")


class FileWatchAdapter(EventSourceAdapter):
    """Debounced directory watcher honoring SECURITY.md credential deny-list.

    Uses `watchfiles` (macOS FSEvents) when available and falls back to a
    lightweight stat snapshot poller so unit tests and minimal environments work
    deterministically without extra native dependencies.
    """

    def __init__(
        self,
        engine: Any,
        *,
        default_dirs: Optional[List[str]] = None,
        debounce_sec: float = 1.5,
        poll_interval_sec: float = 2.0,
    ) -> None:
        self.engine = engine
        self.default_dirs = list(default_dirs or ["~/Desktop/给启明星"])
        self.debounce_sec = max(0.05, float(debounce_sec))
        self.poll_interval_sec = max(0.2, float(poll_interval_sec))
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()
        self._pending: Dict[str, Tuple[str, float]] = {}
        self._debounce_tasks: Dict[str, asyncio.Task[None]] = {}
        self._watch_roots: List[Path] = []
        self._snapshot: Dict[str, float] = {}

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        await self.reload_rules()
        self._task = asyncio.create_task(self._watch_loop())
        logger.info("FileWatchAdapter started (roots=%d)", len(self._watch_roots))

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for task in list(self._debounce_tasks.values()):
            task.cancel()
        if self._debounce_tasks:
            await asyncio.gather(*self._debounce_tasks.values(), return_exceptions=True)
        self._debounce_tasks.clear()
        self._pending.clear()

    async def reload_rules(self) -> None:
        roots: Set[Path] = set()
        for d in self.default_dirs:
            p = Path(d).expanduser().resolve()
            if p.exists() and p.is_dir():
                roots.add(p)
        backend = getattr(self.engine, "backend", None)
        if backend is not None and hasattr(backend, "list_trigger_rules"):
            rules = await backend.list_trigger_rules(
                connector_id="local_fs", status="active"
            )
            for rule in rules:
                for raw_dir in (rule.source_config or {}).get("paths") or []:
                    p = Path(str(raw_dir)).expanduser().resolve()
                    if p.exists() and p.is_dir():
                        roots.add(p)
        self._watch_roots = sorted(roots)
        self._snapshot = self._scan_snapshot()

    def _scan_snapshot(self) -> Dict[str, float]:
        snap: Dict[str, float] = {}
        for root in self._watch_roots:
            if not root.exists():
                continue
            try:
                for entry in root.iterdir():
                    if not entry.is_file():
                        continue
                    path_str = str(entry.resolve())
                    if is_blocked_credential_path(path_str):
                        continue
                    try:
                        snap[path_str] = entry.stat().st_mtime
                    except OSError:
                        continue
            except OSError:
                continue
        return snap

    async def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("FileWatchAdapter poll error (isolated): %s", exc)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.poll_interval_sec
                )
            except asyncio.TimeoutError:
                continue

    async def poll_once(self) -> List[str]:
        """Diff watched directories and feed new/modified files into the debounce window."""
        current = self._scan_snapshot()
        triggered: List[str] = []
        for path_str, mtime in current.items():
            prev = self._snapshot.get(path_str)
            if prev is None:
                self.notify_fs_change(path_str, event_type="file.created", mtime=mtime)
                triggered.append(path_str)
            elif mtime > prev + 1e-6:
                self.notify_fs_change(path_str, event_type="file.modified", mtime=mtime)
                triggered.append(path_str)
        self._snapshot = current
        return triggered

    def notify_fs_change(
        self,
        path: str,
        *,
        event_type: str = "file.created",
        mtime: Optional[float] = None,
    ) -> bool:
        """Schedule a debounced event for `path`. Returns False if hard-blocked."""
        resolved = os.path.realpath(os.path.expanduser(str(path)))
        if is_blocked_credential_path(resolved):
            return False
        ts = mtime if mtime is not None else time.time()
        self._pending[resolved] = (event_type, ts)
        existing = self._debounce_tasks.get(resolved)
        if existing is not None and not existing.done():
            existing.cancel()
        self._debounce_tasks[resolved] = asyncio.create_task(
            self._flush_after_debounce(resolved)
        )
        return True

    async def _flush_after_debounce(self, resolved_path: str) -> None:
        try:
            await asyncio.sleep(self.debounce_sec)
        except asyncio.CancelledError:
            return
        item = self._pending.pop(resolved_path, None)
        self._debounce_tasks.pop(resolved_path, None)
        if item is None:
            return
        event_type, mtime = item
        if is_blocked_credential_path(resolved_path):
            return
        try:
            size_bytes = os.path.getsize(resolved_path)
        except OSError:
            size_bytes = 0
        mtime_bucket = int(mtime // max(1.0, self.debounce_sec))
        event = NormalizedTriggerEvent(
            connector_id="local_fs",
            event_type=event_type,
            dedup_key=f"fs:{resolved_path}:{event_type}:{mtime_bucket}",
            verified_identity="local_fs",
            payload={
                "path": resolved_path,
                "filename": os.path.basename(resolved_path),
                "size_bytes": size_bytes,
                "mtime": mtime,
            },
            trust_tier="local_event",
        )
        await self.engine.ingest(event)

    async def flush_pending_now(self) -> None:
        """Wait for all active debounce timers to complete (test helper)."""
        tasks = list(self._debounce_tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
