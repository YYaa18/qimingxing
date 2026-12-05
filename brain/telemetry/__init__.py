"""Zero-dependency trace SDK and bounded asynchronous persistence pipeline."""

from brain.telemetry.digest import build_model_trace_digest
from brain.telemetry.emitter import NullEmitter, SpanHandle, TraceEmitter
from brain.telemetry.models import PitfallCode, TraceSpan, TraceSummary
from brain.telemetry.pipeline import BoundedTracePipeline, SQLiteSpanWriter

__all__ = [
    "BoundedTracePipeline",
    "NullEmitter",
    "PitfallCode",
    "SQLiteSpanWriter",
    "SpanHandle",
    "TraceEmitter",
    "TraceSpan",
    "TraceSummary",
    "build_model_trace_digest",
]
