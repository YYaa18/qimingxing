"""Reversible, LIFO plugin side-effect ownership.

Every contribution is owned by a :class:`PluginFiber`.  Disposal attempts every
reverser, even after failures, and always empties the stack so no old capability
can survive a later reload or uninstall.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

DisposeFn = Callable[[], None | Awaitable[None]]
MountFn = Callable[[], Awaitable[None]]


class PluginFiber:
    """Own one plugin activation's reversible registrations and state."""

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        self.state = "inactive"
        self.errors: list[str] = []
        self._disposers: list[DisposeFn] = []
        self._dispose_lock = asyncio.Lock()

    @property
    def disposer_count(self) -> int:
        return len(self._disposers)

    @property
    def active(self) -> bool:
        return self.state == "active"

    def activate(self) -> None:
        if self.state == "quarantined":
            raise RuntimeError(f"Plugin '{self.plugin_id}' is quarantined")
        self.state = "active"

    def quarantine(self, reason: str) -> None:
        self.state = "quarantined"
        self.errors.append(str(reason))

    def add_disposer(self, disposer: DisposeFn) -> DisposeFn:
        """Register a reverser; duplicate calls remain independently disposable."""
        if not callable(disposer):
            raise TypeError("disposer must be callable")
        if self.state == "quarantined":
            raise RuntimeError(f"Plugin '{self.plugin_id}' is quarantined")
        self._disposers.append(disposer)
        return disposer

    async def run_mount(self, mount: MountFn) -> None:
        """Activate and atomically unwind a partially completed mount on error."""
        if not callable(mount):
            raise TypeError("mount must be callable")
        self.activate()
        try:
            result = mount()
            if inspect.isawaitable(result):
                await result
        except BaseException as exc:
            try:
                await self.dispose()
            except BaseException as cleanup_exc:
                self.errors.append(str(cleanup_exc))
            self.state = "degraded"
            self.errors.append(str(exc))
            raise

    async def dispose(self) -> None:
        """Run all reversers newest-first; continue through individual failures."""
        async with self._dispose_lock:
            # Take ownership before awaiting so cancellation cannot strand entries.
            disposers = list(reversed(self._disposers))
            self._disposers.clear()
            errors: list[BaseException] = []
            for disposer in disposers:
                try:
                    result = disposer()
                    if inspect.isawaitable(result):
                        await result
                except asyncio.CancelledError:
                    # One cancelled cleanup must not skip the remaining cleanup.
                    errors.append(asyncio.CancelledError("plugin disposal cancelled"))
                except Exception as exc:
                    errors.append(exc)
            if errors:
                self.state = "degraded"
                self.errors.extend(str(exc) or type(exc).__name__ for exc in errors)
                first = errors[0]
                if isinstance(first, asyncio.CancelledError):
                    raise asyncio.CancelledError("plugin disposal cancelled") from first
                raise first
            if self.state != "quarantined":
                self.state = "inactive"

    async def __aenter__(self) -> "PluginFiber":
        self.activate()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.dispose()
