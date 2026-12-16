"""Minimal Meridian component health registry.

This is intentionally a small, synchronous metadata registry with an async
snapshot boundary.  Probes must be side-effect-free and cheap; the snapshot
boundary isolates a broken or slow probe so ``/health`` remains available.
"""

from __future__ import annotations

import asyncio
import inspect
import math
import queue
import re
import threading
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

HealthProbe = Callable[[], Mapping[str, Any] | Awaitable[Mapping[str, Any]]]
Redactor = Callable[[str], str]

_COMPONENT_ID = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9][a-z0-9_-]*)+$")
_STATUSES = frozenset({"healthy", "busy", "degraded", "down"})
_VITAL_KEYS = frozenset({
    "sandbox_process_running", "queue_depth", "result_queue_saturated", "hook_degraded",
    "hook_consecutive_failures", "active_concurrency", "latency_ms",
})
_DEFAULT_SECRET_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)(\s*[:=]\s*)[^\s,;]+"),
)


def _default_redact(value: str) -> str:
    for pattern in _DEFAULT_SECRET_PATTERNS:
        value = pattern.sub(lambda match: match.group(1) + "[redacted]" if match.lastindex else "[redacted]", value)
    return value


@dataclass(frozen=True, slots=True)
class ComponentManifest:
    """Static, non-secret component metadata safe for a health snapshot."""

    component_id: str
    display_name: str
    suite: str = "plugins"
    owner_module: str = "brain.plugins.kernel"
    version: str = ""
    trust_tier: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.component_id, str) or not _COMPONENT_ID.fullmatch(self.component_id):
            raise ValueError("component_id must be a canonical dot-separated identifier")
        for name in ("display_name", "suite", "owner_module", "version", "trust_tier"):
            value = getattr(self, name)
            if not isinstance(value, str) or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{name} must be bounded text")


@dataclass(slots=True)
class _Registration:
    manifest: ComponentManifest
    probe: HealthProbe
    status: str = "healthy"
    degrade_reason: str = ""


class _ProbeCapacityError(RuntimeError):
    """The dedicated probe pool has no admitted worker available."""


class _BoundedProbeExecutor:
    """Small daemon-thread pool with non-blocking admission.

    Unlike ``asyncio.to_thread``, hung probes cannot occupy the event loop's
    shared executor or accumulate queued work. Timed-out probes remain isolated
    in at most ``max_workers`` daemon threads.
    """

    def __init__(self, max_workers: int) -> None:
        self._max_workers = max_workers
        self._jobs: queue.Queue[Callable[[], None]] = queue.Queue(maxsize=max_workers)
        self._admission = threading.BoundedSemaphore(max_workers)
        self._lock = threading.Lock()
        self._workers = 0
        self._name_prefix = f"qmx-health-probe-{id(self)}-"

    def submit(self, probe: Callable[[], Any]) -> Future[Any]:
        if not self._admission.acquire(blocking=False):
            raise _ProbeCapacityError("Health probe capacity exhausted")
        future: Future[Any] = Future()

        def run() -> None:
            try:
                if not future.set_running_or_notify_cancel():
                    return
                future.set_result(probe())
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                self._admission.release()

        with self._lock:
            if self._workers < self._max_workers:
                self._workers += 1
                try:
                    threading.Thread(
                        target=self._worker_loop,
                        name=f"{self._name_prefix}{self._workers}",
                        daemon=True,
                    ).start()
                except BaseException:
                    self._workers -= 1
                    self._admission.release()
                    raise
        try:
            self._jobs.put_nowait(run)
        except queue.Full:
            self._admission.release()
            raise _ProbeCapacityError("Health probe capacity exhausted") from None
        return future

    def _worker_loop(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                job()
            except BaseException:
                # ``run`` records probe failures on its future. Keep the worker
                # alive even if an unexpected executor-level error occurs.
                pass


class ComponentRegistry:
    """Own component declarations and bounded, redacted health snapshots."""

    def __init__(
        self,
        *,
        probe_timeout_ms: float = 20.0,
        max_probe_workers: int = 4,
        redactor: Redactor | None = None,
    ) -> None:
        if isinstance(probe_timeout_ms, bool) or not isinstance(probe_timeout_ms, (int, float)) or not 0 < probe_timeout_ms <= 20:
            raise ValueError("probe_timeout_ms must be in (0, 20]")
        if isinstance(max_probe_workers, bool) or not isinstance(max_probe_workers, int) or not 1 <= max_probe_workers <= 32:
            raise ValueError("max_probe_workers must be between 1 and 32")
        if redactor is not None and not callable(redactor):
            raise TypeError("redactor must be callable")
        self.probe_timeout_ms = float(probe_timeout_ms)
        self._redactor = redactor or _default_redact
        self._probe_executor = _BoundedProbeExecutor(max_probe_workers)
        self._lock = threading.RLock()
        self._components: dict[str, _Registration] = {}

    def register(self, manifest: ComponentManifest, health_probe: HealthProbe) -> None:
        """Register one component; duplicate IDs fail rather than hide drift."""
        if not isinstance(manifest, ComponentManifest):
            raise TypeError("manifest must be a ComponentManifest")
        if not callable(health_probe):
            raise TypeError("health_probe must be callable")
        with self._lock:
            if manifest.component_id in self._components:
                raise ValueError(f"Component already registered: {manifest.component_id}")
            self._components[manifest.component_id] = _Registration(manifest, health_probe)

    def unregister(self, component_id: str, *, expected: ComponentManifest | None = None) -> bool:
        """Remove a component, optionally guarding against a stale generation."""
        with self._lock:
            current = self._components.get(component_id)
            if current is None or (expected is not None and current.manifest != expected):
                return False
            del self._components[component_id]
            return True

    def update_status(
        self,
        component_id: str,
        status: str,
        *,
        degrade_reason: str = "",
        expected: ComponentManifest | None = None,
    ) -> bool:
        """Set lifecycle status and return whether the snapshot changed."""
        if status not in _STATUSES:
            raise ValueError(f"Unsupported component status: {status}")
        if not isinstance(degrade_reason, str):
            raise TypeError("degrade_reason must be text")
        with self._lock:
            current = self._components.get(component_id)
            if current is None or (expected is not None and current.manifest != expected):
                return False
            if current.status == status and current.degrade_reason == degrade_reason:
                return False
            current.status = status
            current.degrade_reason = degrade_reason[:400]
            return True

    def list_manifests(self) -> list[ComponentManifest]:
        """Return static declarations in canonical component-ID order."""
        with self._lock:
            return [self._components[key].manifest for key in sorted(self._components)]

    async def snapshot(self, *, probe: bool = True) -> list[dict[str, Any]]:
        """Probe components concurrently and return only redacted public fields."""
        with self._lock:
            registrations = [
                (registration.manifest, registration.probe, registration.status, registration.degrade_reason)
                for _, registration in sorted(self._components.items())
            ]
        if not registrations:
            return []
        if not probe:
            return [
                self._snapshot(manifest, status, reason, {})
                for manifest, _, status, reason in registrations
            ]
        results = await asyncio.gather(
            *(self._bounded_probe(probe_fn, status, reason)
              for _, probe_fn, status, reason in registrations)
        )
        return [
            self._snapshot(manifest, status, reason, vitals)
            for (manifest, _, _, _), (status, reason, vitals) in zip(registrations, results)
        ]

    @staticmethod
    def _probe_vitals(raw: Mapping[str, Any]) -> dict[str, bool | int | float]:
        source = raw.get("vitals")
        if not isinstance(source, Mapping):
            return {}
        vitals: dict[str, bool | int | float] = {}
        for key in sorted(_VITAL_KEYS):
            value = source.get(key)
            if isinstance(value, bool):
                vitals[key] = value
            elif isinstance(value, int) and 0 <= value <= 2**53 - 1:
                vitals[key] = value
            elif isinstance(value, float) and math.isfinite(value) and 0 <= value <= 2**53 - 1:
                vitals[key] = value
        return vitals

    def _snapshot(
        self,
        manifest: ComponentManifest,
        status: str,
        reason: str,
        vitals: Mapping[str, bool | int | float],
    ) -> dict[str, Any]:
        def text(value: str) -> str:
            try:
                redacted = self._redactor(value)
            except Exception:
                return "[redacted]"
            return redacted if isinstance(redacted, str) else "[redacted]"

        return {
            "component_id": manifest.component_id,
            "display_name": text(manifest.display_name),
            "suite": text(manifest.suite),
            "owner_module": text(manifest.owner_module),
            "version": text(manifest.version),
            "trust_tier": text(manifest.trust_tier),
            "status": status,
            "degrade_reason": text(reason),
            "vitals": dict(vitals),
        }

    async def _bounded_probe(
        self,
        probe: HealthProbe,
        status: str,
        reason: str,
    ) -> tuple[str, str, dict[str, bool | int | float]]:
        timeout = self.probe_timeout_ms / 1000
        try:
            if inspect.iscoroutinefunction(probe):
                raw = await asyncio.wait_for(probe(), timeout=timeout)
            else:
                pending = self._probe_executor.submit(probe)
                raw = await asyncio.wait_for(asyncio.wrap_future(pending), timeout=timeout)
            if not isinstance(raw, Mapping):
                return "down", "Health probe returned an invalid result", {}
            probe_status = str(raw.get("status") or "healthy")
            if probe_status not in _STATUSES:
                return "down", "Health probe returned an invalid status", {}
            # Lifecycle degradation is authoritative until recovery is explicit.
            if status == "degraded" and probe_status == "healthy":
                probe_status, probe_reason = status, reason
            else:
                probe_reason = str(raw.get("degrade_reason") or reason)[:400]
            return probe_status, probe_reason, self._probe_vitals(raw)
        except asyncio.TimeoutError:
            return "down", "Health probe timed out", {}
        except _ProbeCapacityError:
            return "down", "Health probe capacity exhausted", {}
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never expose exception text: probe errors may contain secrets.
            return "down", "Health probe failed", {}


__all__ = ["ComponentManifest", "ComponentRegistry", "HealthProbe"]
