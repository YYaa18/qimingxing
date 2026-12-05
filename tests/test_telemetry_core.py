from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from brain.config_models import AppConfig, TelemetryConfig, ToolsConfig
from brain.telemetry.digest import build_model_trace_digest
from brain.telemetry.emitter import NullEmitter, TraceEmitter
from brain.telemetry.models import PitfallCode, TraceSpan


def make_span(**overrides: Any) -> TraceSpan:
    values = {
        "span_id": "spn_0123456789ab",
        "trace_id": "trc_turn_1",
        "phase": "execute",
        "component": "tool:shell",
    }
    values.update(overrides)
    return TraceSpan(**values)


def test_span_contract_and_validation() -> None:
    span = make_span()
    assert span.parent_span_id == ""
    assert span.origin_turn_id == ""
    assert span.branch == "main"
    assert span.run_mode == "prod"
    assert span.outcome == "ok"
    assert span.pitfall_code is None
    assert span.injected_skill_ids == []
    assert span.resolved is False
    assert span.recovery_span_id == ""
    assert span.is_abandoned is False
    assert span.started_at > 0
    assert TraceSpan.model_validate_json(span.model_dump_json()) == span
    with pytest.raises(ValidationError):
        make_span(phase="unknown")
    with pytest.raises(ValidationError):
        make_span(outcome="unknown")
    with pytest.raises(ValidationError):
        make_span(run_mode="test")
    with pytest.raises(ValidationError):
        make_span(prompt_tokens=-1)


def test_all_nine_pitfall_codes_are_exact() -> None:
    assert [code.value for code in PitfallCode] == [
        "TOOL_SCHEMA_ERROR",
        "PATH_MANDATE_VIOLATION",
        "SAFETY_BLOCKED",
        "APPROVAL_DENIED",
        "LOOP_REPEAT",
        "VERIFIER_REJECT",
        "DETOUR_WASTE",
        "CONTEXT_OVERFLOW",
        "GIT_CONFLICT",
    ]
    assert make_span(pitfall_code="GIT_CONFLICT").pitfall_code is PitfallCode.GIT_CONFLICT


def test_telemetry_config_defaults_and_placement() -> None:
    config = TelemetryConfig()
    assert config.enabled is True
    assert config.max_queue_items == 10_000
    assert config.max_queue_bytes == 8 * 1024 * 1024
    assert config.flush_interval_ms == 100
    assert config.flush_batch_size == 100
    assert config.ws_dispatch_interval_ms == 100
    assert config.retention_days == 30
    assert ToolsConfig().telemetry == config
    assert AppConfig().tools.telemetry == config


async def test_null_emitter_is_zero_overhead_singleton() -> None:
    first = NullEmitter()
    assert first is NullEmitter()
    assert first.stats()["queue_items"] == 0
    assert first.stats()["written"] == 0
    handle = first.start_span(trace_id="trc_1", phase="router", component="router")
    handle.finish(summary="ignored")
    await first.start()
    await first.stop()
    assert first.stats()["enqueued"] == 0


async def test_emitter_redacts_truncates_and_maps_usage() -> None:
    batches: list[list[TraceSpan]] = []

    async def writer(spans: list[TraceSpan]) -> None:
        batches.append(spans)

    app_config = AppConfig()
    app_config._secrets.append("super-secret")
    emitter = TraceEmitter(
        config=TelemetryConfig(flush_interval_ms=10),
        app_config=app_config,
        writer=writer,
    )
    await emitter.start()
    handle = emitter.start_span(
        trace_id="trc_1",
        phase="execute",
        component="tool:shell",
        summary="s" * 200 + " super-secret",
        input_preview="i" * 500,
        injected_skill_ids=["skill-1"],
    )
    handle.finish(
        output_preview="super-secret " + "o" * 500,
        usage={
            "prompt_tokens": 10,
            "prompt_cache_hit_tokens": 3,
            "completion_tokens": 5,
            "estimated_cost_cny": 0.25,
        },
        duration_ms=7,
        artifact_ref="/tmp/result",
    )
    await emitter.stop()
    assert len(batches) == 1
    span = batches[0][0]
    assert span.span_id.startswith("spn_")
    assert len(span.span_id) == 16
    assert len(span.summary) <= 160
    assert len(span.input_preview) <= 400
    assert "super-secret" not in span.summary + span.input_preview + span.output_preview
    assert "***REDACTED***" in span.output_preview
    assert span.prompt_tokens == 10
    assert span.cached_tokens == 3
    assert span.completion_tokens == 5
    assert span.estimated_cost_cny == 0.25
    assert span.duration_ms == 7
    assert span.injected_skill_ids == ["skill-1"]
    assert span.artifact_ref == "/tmp/result"
    assert emitter.stats()["written"] == 1
    handle.finish(summary="twice")
    assert emitter.stats()["enqueued"] == 1


async def test_emit_span_one_shot_is_nonblocking() -> None:
    batches: list[list[TraceSpan]] = []

    async def writer(spans: list[TraceSpan]) -> None:
        batches.append(spans)

    emitter = TraceEmitter(config=TelemetryConfig(), writer=writer)
    emitter.emit_span(trace_id="trc_1", phase="deliver", component="git_engine")
    assert emitter.stats()["queue_items"] == 1
    await emitter.start()
    await emitter.stop()
    assert len(batches) == 1


async def test_queue_item_limit_and_drop_priority() -> None:
    dropped: list[TraceSpan] = []

    async def writer(spans: list[TraceSpan]) -> None:
        dropped.extend(spans)

    emitter = TraceEmitter(
        config=TelemetryConfig(max_queue_items=2), writer=writer
    )
    # Fill with a long-preview auxiliary span and an ordinary tool span.
    emitter.emit_span(
        trace_id="trc_1", phase="execute", component="watchdog",
        output_preview="x" * 400,
    )
    emitter.emit_span(trace_id="trc_1", phase="execute", component="tool:shell")
    # A normal incoming span first displaces the queued long-preview auxiliary span.
    emitter.emit_span(trace_id="trc_1", phase="execute", component="tool:read")
    assert emitter.stats()["queue_items"] == 2
    # A critical lifecycle span then evicts the oldest ordinary tool span.
    emitter.emit_span(trace_id="trc_1", phase="deliver", component="git_engine")
    assert emitter.stats()["queue_items"] == 2
    assert emitter.stats()["dropped"] == 2
    await emitter.start()
    await emitter.stop()
    assert [span.component for span in dropped] == ["tool:read", "git_engine"]


async def test_byte_limit_drops_previews_before_whole_span() -> None:
    batches: list[list[TraceSpan]] = []

    async def writer(spans: list[TraceSpan]) -> None:
        batches.append(spans)

    # Determine an independent budget from two ordinary serialized spans.
    normal = make_span()
    budget = len(normal.model_dump_json().encode("utf-8")) * 2
    emitter = TraceEmitter(
        config=TelemetryConfig(max_queue_bytes=budget), writer=writer
    )
    emitter.emit_span(
        trace_id="trc_1", phase="execute", component="tool:shell",
        input_preview="x" * 400, output_preview="y" * 400,
    )
    assert emitter.stats()["queue_items"] == 1
    assert emitter.stats()["queue_bytes"] <= budget
    assert emitter.stats()["dropped_previews"] == 1
    await emitter.start()
    await emitter.stop()
    assert batches[0][0].input_preview == ""
    assert batches[0][0].output_preview == ""


async def test_batch_flush_and_independent_ws_dispatch() -> None:
    batches: list[list[TraceSpan]] = []
    events: list[dict[str, Any]] = []

    async def writer(spans: list[TraceSpan]) -> None:
        batches.append(spans)

    async def dispatch(batch: list[dict[str, Any]]) -> None:
        events.extend(batch)

    emitter = TraceEmitter(
        config=TelemetryConfig(flush_batch_size=3, flush_interval_ms=5000),
        writer=writer,
        ws_dispatcher=dispatch,
    )
    await emitter.start()
    for index in range(3):
        emitter.emit_span(
            trace_id="trc_1", phase="execute", component=f"tool:{index}",
            summary="summary", input_preview="private preview",
        )
    deadline = time.monotonic() + 1
    while not batches and time.monotonic() < deadline:
        await asyncio.sleep(0.005)
    assert len(batches) == 1 and len(batches[0]) == 3
    await emitter.stop()
    assert len(events) == 3
    assert "input_preview" not in events[0]
    assert events[0]["pitfall_code"] == ""
    assert events[0]["trace_id"] == "trc_1"


async def test_slow_ws_does_not_block_sqlite_writer() -> None:
    batches: list[list[TraceSpan]] = []

    async def writer(spans: list[TraceSpan]) -> None:
        batches.append(spans)

    async def slow_dispatch(batch: list[dict[str, Any]]) -> None:
        await asyncio.sleep(10)

    emitter = TraceEmitter(
        config=TelemetryConfig(flush_interval_ms=10),
        writer=writer,
        ws_dispatcher=slow_dispatch,
    )
    await emitter.start()
    emitter.emit_span(trace_id="trc_1", phase="deliver", component="git_engine")
    deadline = time.monotonic() + 1
    while not batches and time.monotonic() < deadline:
        await asyncio.sleep(0.005)
    assert len(batches) == 1
    await emitter.stop(timeout_sec=0.05)
    assert emitter.stats()["ws_dropped"] >= 1


async def test_writer_and_callback_exceptions_are_isolated() -> None:
    calls = 0

    async def broken_writer(spans: list[TraceSpan]) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("disk full")

    async def broken_dispatch(batch: list[dict[str, Any]]) -> None:
        raise RuntimeError("socket closed")

    emitter = TraceEmitter(
        config=TelemetryConfig(flush_interval_ms=10),
        writer=broken_writer,
        ws_dispatcher=broken_dispatch,
    )
    await emitter.start()
    emitter.emit_span(trace_id="trc_1", phase="execute", component="tool:shell")
    await emitter.stop()
    assert calls >= 1
    assert emitter.stats()["writer_errors"] >= 1
    assert emitter.stats()["ws_errors"] >= 1


async def test_stop_is_bounded_with_hung_writer() -> None:
    async def hung_writer(spans: list[TraceSpan]) -> None:
        await asyncio.sleep(60)

    emitter = TraceEmitter(writer=hung_writer)
    await emitter.start()
    emitter.emit_span(trace_id="trc_1", phase="execute", component="tool:shell")
    started = time.monotonic()
    await emitter.stop(timeout_sec=0.05)
    assert time.monotonic() - started < 0.5
    assert emitter.stats()["dropped"] >= 1
    assert emitter.stats()["stopped"] is True


async def test_stop_is_bounded_when_writer_suppresses_cancellation() -> None:
    cancelled = asyncio.Event()

    async def stubborn_writer(spans: list[TraceSpan]) -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            await asyncio.sleep(0.2)

    emitter = TraceEmitter(writer=stubborn_writer)
    await emitter.start()
    emitter.emit_span(trace_id="trc_1", phase="execute", component="tool:shell")
    started = time.monotonic()
    await emitter.stop(timeout_sec=0.05)
    assert time.monotonic() - started < 0.15
    await asyncio.wait_for(cancelled.wait(), timeout=0.1)
    await asyncio.sleep(0.25)


async def test_default_sqlite_writer_persists_complete_spans(tmp_path: Path) -> None:
    db_path = tmp_path / "memory.db"
    emitter = TraceEmitter(db_path=db_path)
    await emitter.start()
    emitter.emit_span(
        trace_id="trc_sqlite", phase="execute", component="tool:shell",
        summary="done", input_preview="input", output_preview="output",
    )
    await emitter.stop()
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT trace_id, summary, input_preview, output_preview FROM trace_spans"
        ).fetchone()
    assert row == ("trc_sqlite", "done", "input", "output")


def test_digest_budget_aggregation_and_branch_comparison() -> None:
    spans = [
        make_span(
            span_id="spn_000000000001", phase="router", component="router",
            outcome="ok", duration_ms=10,
        ),
        make_span(
            span_id="spn_000000000002", component="tool:shell",
            outcome="error", pitfall_code=PitfallCode.TOOL_SCHEMA_ERROR,
            summary="bad json", input_preview="{broken", output_preview="parse error",
            duration_ms=20, branch="main", is_abandoned=True,
        ),
        make_span(
            span_id="spn_000000000003", component="tool:shell",
            outcome="ok", summary="valid json", duration_ms=30,
            prompt_tokens=100, cached_tokens=25, completion_tokens=50,
            recovery_span_id="spn_000000000002",
        ),
    ]
    spans[1].recovery_span_id = "spn_000000000003"
    digest = build_model_trace_digest(spans)
    assert "TOOL_SCHEMA_ERROR" in digest
    assert "tool:shell" in digest
    assert "bad json" in digest
    assert "Branch comparison" in digest
    assert "spn_000000000002" in digest
    for budget in (0, 1, 8, 32, 100, 300):
        from brain.context_builder import estimate_tokens

        assert estimate_tokens(build_model_trace_digest(spans, budget_tokens=budget)) <= budget
    assert build_model_trace_digest([], budget_tokens=0) == ""


def test_telemetry_config_rejects_invalid_budgets() -> None:
    with pytest.raises(ValueError):
        TelemetryConfig(max_queue_items=0)
    with pytest.raises(ValueError):
        TelemetryConfig(max_queue_bytes=0)
    with pytest.raises(ValueError):
        TelemetryConfig(flush_interval_ms=0)
    with pytest.raises(ValueError):
        TelemetryConfig(flush_batch_size=0)
    with pytest.raises(ValueError):
        TelemetryConfig(ws_dispatch_interval_ms=0)
    with pytest.raises(ValueError):
        TelemetryConfig(retention_days=0)
