"""Zero-dependency trace SDK and bounded asynchronous persistence pipeline."""

from brain.telemetry.digest import build_model_trace_digest
from brain.telemetry.emitter import NullEmitter, SpanHandle, TraceEmitter
from brain.telemetry.eval_export import (
    RegressionGateResult,
    collect_worker_pitfall_cases,
    evaluate_candidate_regression_gate,
    export_pitfall_trace_to_l2_case,
    export_traces_to_l2_yaml,
    sanitize_trace_text,
)
from brain.telemetry.models import PitfallCode, TraceSpan, TraceSummary
from brain.telemetry.pipeline import BoundedTracePipeline, SQLiteSpanWriter

__all__ = [
    "BoundedTracePipeline",
    "NullEmitter",
    "PitfallCode",
    "RegressionGateResult",
    "SQLiteSpanWriter",
    "SpanHandle",
    "TraceEmitter",
    "TraceSpan",
    "TraceSummary",
    "build_model_trace_digest",
    "collect_worker_pitfall_cases",
    "evaluate_candidate_regression_gate",
    "export_pitfall_trace_to_l2_case",
    "export_traces_to_l2_yaml",
    "sanitize_trace_text",
]
