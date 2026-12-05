from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path
from typing import Any

from brain.config_models import AppConfig, TelemetryConfig
from brain.telemetry.emitter import NullEmitter, TraceEmitter


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(len(ordered) * percentile)))
    return ordered[index]


def test_ten_thousand_span_microbenchmark_report() -> None:
    """Measure admission without brittle wall-clock gates; report budget quantities."""
    count = 10_000
    app_config = AppConfig()

    async def unused_writer(spans: list[Any]) -> None:
        raise AssertionError("benchmark must not start background persistence")

    emitter = TraceEmitter(
        config=TelemetryConfig(),
        app_config=app_config,
        writer=unused_writer,
    )
    null = NullEmitter()
    enabled_samples: list[float] = []
    disabled_samples: list[float] = []
    started = time.perf_counter_ns()
    for index in range(count):
        before = time.perf_counter_ns()
        handle = emitter.start_span(
            trace_id=f"trc_benchmark_{index}",
            phase="execute",
            component="tool:shell",
            summary=f"step {index}",
            input_preview="x" * 80,
        )
        handle.finish(output_preview="y" * 80, duration_ms=1)
        enabled_samples.append((time.perf_counter_ns() - before) / 1_000_000)
    enabled_total = (time.perf_counter_ns() - started) / 1_000_000_000
    disabled_total_started = time.perf_counter_ns()
    for index in range(count):
        before = time.perf_counter_ns()
        handle = null.start_span(
            trace_id=f"trc_benchmark_{index}", phase="execute", component="tool:shell"
        )
        handle.finish(output_preview="y" * 80, duration_ms=1)
        disabled_samples.append((time.perf_counter_ns() - before) / 1_000_000)
    disabled_total = (time.perf_counter_ns() - disabled_total_started) / 1_000_000_000

    stats = emitter.stats()
    assert stats["enqueued"] == count
    assert stats["queue_items"] == count
    assert stats["queue_bytes"] <= 8 * 1024 * 1024
    assert stats["dropped"] == 0
    assert null.stats()["enqueued"] == 0
    assert null.stats()["queue_bytes"] == 0

    def summarize(samples: list[float], total: float) -> dict[str, float]:
        return {
            "total_sec": total,
            "mean_ms": statistics.fmean(samples),
            "p50_ms": _percentile(samples, 0.50),
            "p95_ms": _percentile(samples, 0.95),
            "p99_ms": _percentile(samples, 0.99),
        }

    report = {
        "span_count": count,
        "enabled": summarize(enabled_samples, enabled_total),
        "null": summarize(disabled_samples, disabled_total),
        "queue": stats,
        "notes": "Admission-only microbenchmark with hard p95/p99 budgets; real Worker E2E is separate.",
    }
    assert report["enabled"]["p95_ms"] < 1.0, report
    assert report["enabled"]["p99_ms"] < 2.0, report
    assert report["null"]["p95_ms"] < 0.01, report
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(f"\nTelemetry 10k-span microbenchmark:\n{rendered}")
    report_path = os.environ.get("TELEMETRY_PERF_REPORT")
    if report_path:
        target = Path(report_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")
