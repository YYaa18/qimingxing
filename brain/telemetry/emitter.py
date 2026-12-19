from __future__ import annotations

import logging
import time
from typing import Any, Dict, Mapping, Optional, Union

from brain.config_models import AppConfig, TelemetryConfig
from brain.telemetry.models import PitfallCode, TraceSpan, sanitize_trace_attributes
from brain.telemetry.pipeline import BoundedTracePipeline, EventDispatcher, SpanWriter

logger = logging.getLogger("qimingxing.trace")

_ZERO_STATS: Dict[str, Any] = {
    "enqueued": 0, "written": 0, "dropped": 0,
    "dropped_previews": 0, "dropped_oversize": 0,
    "errors": 0, "writer_errors": 0, "ws_errors": 0,
    "ws_dropped": 0, "ws_dispatched": 0, "stop_timeouts": 0,
    "queue_items": 0, "queue_bytes": 0, "ws_queue_items": 0,
    "ws_queue_bytes": 0, "started": False, "stopped": False,
}


class _NullSpanHandle:
    __slots__ = ()

    @property
    def span_id(self) -> str:
        return ""

    def finish(self, **_: Any) -> None:
        return None


_NULL_HANDLE = _NullSpanHandle()


class SpanHandle:
    """In-memory span builder. finish() only sanitizes and performs bounded enqueue."""

    __slots__ = ("_emitter", "_span", "_finished", "_started_monotonic")

    def __init__(self, emitter: "TraceEmitter", span: TraceSpan) -> None:
        self._emitter = emitter
        self._span = span
        self._finished = False
        self._started_monotonic = time.perf_counter()

    @property
    def span_id(self) -> str:
        return self._span.span_id

    def finish(
        self,
        *,
        outcome: str = "ok",
        pitfall_code: Optional[PitfallCode] = None,
        summary: str = "",
        output_preview: str = "",
        duration_ms: Optional[int] = None,
        usage: Optional[Any] = None,
        artifact_ref: str = "",
        attributes: Optional[Mapping[str, Any]] = None,
    ) -> None:
        if self._finished:
            return
        self._finished = True
        try:
            span = self._span
            span.outcome = outcome  # type: ignore[assignment]
            span.pitfall_code = pitfall_code
            if summary:
                span.summary = self._emitter._safe_text(summary, 160)
            span.output_preview = self._emitter._safe_text(output_preview, 400)
            span.duration_ms = (
                max(0, int(duration_ms))
                if duration_ms is not None
                else max(0, int((time.perf_counter() - self._started_monotonic) * 1000))
            )
            span.estimated_cost_cny = max(0.0, float(getattr(usage, "estimated_cost_cny", 0.0) or 0.0))
            if usage is not None:
                values = usage if isinstance(usage, Mapping) else vars(usage)
                span.prompt_tokens = max(0, int(values.get("prompt_tokens", 0) or 0))
                cached = values.get("prompt_cache_hit_tokens", 0) or values.get("cached_tokens", 0) or 0
                span.cached_tokens = max(0, int(cached))
                span.completion_tokens = max(0, int(values.get("completion_tokens", 0) or 0))
                if "estimated_cost_cny" in values:
                    span.estimated_cost_cny = max(0.0, float(values["estimated_cost_cny"] or 0.0))
            if artifact_ref:
                span.artifact_ref = self._emitter._safe_text(artifact_ref, 1000)
            if attributes:
                merged = dict(span.attributes or {})
                merged.update(dict(attributes))
                span.attributes = self._emitter._safe_attributes(merged)
            # Validate the final fields without serializing an already typed span.
            span = TraceSpan.model_validate(vars(span))
            self._span = span
            self._emitter._pipeline.put_nowait(span)  # type: ignore[union-attr]
        except Exception:
            logger.debug("trace span finish failed", exc_info=True)


class TraceEmitter:
    """Lightweight trace SDK: synchronous admission, asynchronous persistence."""

    def __init__(
        self,
        config: Optional[Union[TelemetryConfig, AppConfig]] = None,
        *,
        app_config: Optional[AppConfig] = None,
        writer: Optional[SpanWriter] = None,
        ws_dispatcher: Optional[EventDispatcher] = None,
        db_path: Optional[Any] = None,
    ) -> None:
        app_config = app_config or (config if isinstance(config, AppConfig) else None)
        self.config = (
            app_config.tools.telemetry if app_config else (config or TelemetryConfig())
        )
        self._app_config = app_config or AppConfig()
        self._pipeline: Optional[BoundedTracePipeline] = None
        if self.config.enabled:
            self._pipeline = BoundedTracePipeline(
                self.config,
                writer=writer,
                ws_dispatcher=ws_dispatcher,
                db_path=db_path,
            )

    def _safe_text(self, value: Any, limit: int) -> str:
        if value is None or (isinstance(value, str) and not value):
            return ""
        try:
            text = str(value or "")
            text = self._app_config.redact_secrets(text)
            return text[:limit]
        except Exception:
            # Fail closed: never emit potentially unredacted text on an error path.
            logger.debug("trace redaction failed", exc_info=True)
            return ""

    def _safe_attributes(self, attributes: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        if not attributes:
            return {}
        try:
            return sanitize_trace_attributes(
                attributes,
                redact_fn=self._app_config.redact_secrets,
            )
        except Exception:
            logger.debug("trace attribute sanitization failed", exc_info=True)
            return {}

    def start_span(
        self,
        *,
        trace_id: str,
        phase: str,
        component: str,
        parent_span_id: str = "",
        ticket_id: str = "",
        turn_id: str = "",
        origin_turn_id: str = "",
        session_id: str = "",
        branch: str = "main",
        run_mode: str = "prod",
        worker_slug: str = "",
        summary: str = "",
        input_preview: str = "",
        artifact_ref: str = "",
        injected_skill_ids: Optional[list[str]] = None,
        attributes: Optional[Mapping[str, Any]] = None,
        emit_live_start: bool = False,
    ) -> SpanHandle:
        if self._pipeline is None:
            return _NULL_HANDLE  # type: ignore[return-value]
        try:
            span = TraceSpan(
                trace_id=str(trace_id),
                phase=phase,  # type: ignore[arg-type]
                component=str(component),
                parent_span_id=str(parent_span_id or ""),
                ticket_id=str(ticket_id or ""),
                turn_id=str(turn_id or ""),
                origin_turn_id=str(origin_turn_id or ""),
                session_id=str(session_id or ""),
                branch=str(branch or "main"),
                run_mode=run_mode,  # type: ignore[arg-type]
                worker_slug=str(worker_slug or ""),
                summary=self._safe_text(summary, 160),
                input_preview=self._safe_text(input_preview, 400),
                artifact_ref=self._safe_text(artifact_ref, 1000),
                injected_skill_ids=list(injected_skill_ids or []),
                attributes=self._safe_attributes(attributes) if attributes else {},
            )
            if emit_live_start and self._pipeline._ws_dispatcher is not None:
                self._pipeline.put_ws_live_nowait(span)
            return SpanHandle(self, span)
        except Exception:
            logger.debug("trace span creation failed", exc_info=True)
            return _NULL_HANDLE  # type: ignore[return-value]

    def emit_span(
        self,
        *,
        trace_id: str,
        phase: str,
        component: str,
        parent_span_id: str = "",
        ticket_id: str = "",
        turn_id: str = "",
        origin_turn_id: str = "",
        session_id: str = "",
        branch: str = "main",
        run_mode: str = "prod",
        worker_slug: str = "",
        summary: str = "",
        input_preview: str = "",
        artifact_ref: str = "",
        injected_skill_ids: Optional[list[str]] = None,
        outcome: str = "ok",
        pitfall_code: Optional[PitfallCode] = None,
        output_preview: str = "",
        duration_ms: Optional[int] = None,
        usage: Optional[Any] = None,
        attributes: Optional[Mapping[str, Any]] = None,
    ) -> None:
        handle = self.start_span(
            trace_id=trace_id, phase=phase, component=component,
            parent_span_id=parent_span_id, ticket_id=ticket_id, turn_id=turn_id,
            origin_turn_id=origin_turn_id, session_id=session_id, branch=branch,
            run_mode=run_mode, worker_slug=worker_slug, summary=summary,
            input_preview=input_preview, artifact_ref=artifact_ref,
            injected_skill_ids=injected_skill_ids,
            attributes=attributes,
        )
        handle.finish(
            outcome=outcome, pitfall_code=pitfall_code,
            output_preview=output_preview, duration_ms=duration_ms,
            usage=usage, artifact_ref=artifact_ref,
        )

    def stats(self) -> Dict[str, Any]:
        if self._pipeline is None:
            return dict(_ZERO_STATS)
        return self._pipeline.stats()

    async def start(self) -> None:
        if self._pipeline is not None:
            await self._pipeline.start()

    async def stop(self, timeout_sec: float = 2.0) -> None:
        if self._pipeline is not None:
            await self._pipeline.stop(timeout_sec=timeout_sec)


class NullEmitter:
    """Process-wide no-op singleton used when trace collection is disabled."""

    _instance: Optional["NullEmitter"] = None

    def __new__(cls) -> "NullEmitter":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def start_span(self, **_: Any) -> _NullSpanHandle:
        return _NULL_HANDLE

    def emit_span(self, **_: Any) -> None:
        return None

    def stats(self) -> Dict[str, Any]:
        return dict(_ZERO_STATS)

    async def start(self) -> None:
        return None

    async def stop(self, timeout_sec: float = 2.0) -> None:
        return None
