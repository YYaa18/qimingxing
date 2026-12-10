"""Controlled Phase 4 performance gates, not external-LLM E2E measurements."""
from __future__ import annotations

import asyncio
import json
import statistics
import time
from dataclasses import asdict
from typing import Any

import pytest

from brain.config_models import AppConfig, TelemetryConfig
from brain.context_builder import estimate_tokens
from brain.llm.models import ToolCallRequest
from brain.telemetry.emitter import NullEmitter, TraceEmitter
from brain.telemetry.models import TraceSpan


_SYSTEM_PROMPT = "Use the available tools to answer the user's request accurately."
_USER_PROMPT = "Find the four most recently updated records for each of our six data sources."
_TOOL_NAMES = (
    "calendar.list_events",
    "files.search",
    "notes.search",
    "contacts.search",
    "browser.search_history",
    "mail.search",
)


def _serialized_tokens(value: Any) -> int:
    return estimate_tokens(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _assistant_tool_call(call: ToolCallRequest) -> dict[str, Any]:
    """Representative OpenAI-compatible growth for one model-requested tool call."""
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments_json},
            }
        ],
    }


def _structured_result(index: int) -> dict[str, Any]:
    return {
        "items": [
            {
                "id": f"record_{index}_{item}",
                "title": f"Updated project record {index}-{item}",
                "status": "active" if item % 2 == 0 else "pending",
                "updated_at": f"2026-12-{10 - item:02d}T09:30:00Z",
            }
            for item in range(4)
        ],
        "total": 4,
    }


def _requests(calls: list[ToolCallRequest], results: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    history: list[dict[str, Any]] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _USER_PROMPT},
    ]
    requests = [[dict(message) for message in history]]
    for call, result in zip(calls, results, strict=True):
        history.append(_assistant_tool_call(call))
        history.append(
            {
                "role": "tool",
                "tool_call_id": call.id,
                "name": call.name,
                "content": json.dumps(result, ensure_ascii=False, separators=(",", ":")),
            }
        )
        # Every conventional tool round sends the complete, growing history again.
        requests.append([dict(message) for message in history])
    return requests


def test_24_ptc_calls_use_substantially_less_model_context() -> None:
    """Compare cumulative request context: 24 tool rounds versus one PTC round."""
    calls = [
        ToolCallRequest(
            id=f"call_{index:02d}",
            name=_TOOL_NAMES[index % len(_TOOL_NAMES)],
            arguments_json=json.dumps(
                {"query": f"updated project records batch {index // len(_TOOL_NAMES)}", "limit": 4},
                separators=(",", ":"),
            ),
        )
        for index in range(24)
    ]
    results = [_structured_result(index) for index in range(24)]
    conventional_requests = _requests(calls, results)
    conventional_round_tokens = [_serialized_tokens(request) for request in conventional_requests]

    # The script contains the same 24 names/arguments. Only its compact structured
    # result, not every intermediate result, is added to the main model context.
    script_lines = ["import json", "from qmx_runtime import call_tool", "results = []"]
    for call in calls:
        arguments = json.loads(call.arguments_json)
        script_lines.append(
            f"results.append(call_tool({call.name!r}, {json.dumps(arguments, separators=(',', ':'))}))"
        )
    script_lines.append("print(json.dumps(results, ensure_ascii=False))")
    ptc_call = ToolCallRequest(
        id="ptc_batch_01",
        name="python_sandbox",
        arguments_json=json.dumps({"code": "\n".join(script_lines)}, separators=(",", ":")),
    )
    ptc_prefix = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _USER_PROMPT},
        _assistant_tool_call(ptc_call),
    ]
    ptc_requests = [
        ptc_prefix,
        [
            *ptc_prefix,
            {
                "role": "tool",
                "tool_call_id": ptc_call.id,
                "name": ptc_call.name,
                "content": json.dumps(results, ensure_ascii=False, separators=(",", ":")),
            },
        ],
    ]
    ptc_round_tokens = [_serialized_tokens(request) for request in ptc_requests]

    conventional_total = sum(conventional_round_tokens)
    ptc_total = sum(ptc_round_tokens)
    reduction = (conventional_total - ptc_total) / conventional_total

    # Sanity-check that this models message growth rather than accidentally
    # comparing equal-sized histories or omitting tool-call metadata.
    assert all(
        later > earlier
        for earlier, later in zip(conventional_round_tokens, conventional_round_tokens[1:], strict=False)
    )
    assert len(conventional_requests) == 25  # 24 tool rounds plus final answer request.
    assert len(ptc_requests) == 2  # One script round plus final answer request.
    assert reduction >= 0.50, (conventional_total, ptc_total, reduction)

    print(
        "\nPhase 4 context-token gate (estimate_tokens, controlled messages):\n"
        + json.dumps(
            {
                "structured_calls": len(calls),
                "conventional_model_requests": len(conventional_requests),
                "conventional_context_tokens": conventional_total,
                "conventional_first_request_tokens": conventional_round_tokens[0],
                "conventional_last_request_tokens": conventional_round_tokens[-1],
                "ptc_model_requests": len(ptc_requests),
                "ptc_context_tokens": ptc_total,
                "reduction_percent": round(reduction * 100, 2),
                "minimum_required_reduction_percent": 50,
                "scope": "Controlled context-accounting comparison; no external LLM or provider billing.",
            },
            indent=2,
        )
    )


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(len(ordered) * percentile)))]


async def _unexpected_writer(_: list[TraceSpan]) -> None:
    raise AssertionError("admission benchmark must not start background persistence")


@pytest.mark.parametrize("tool_count", [20, 100], ids=["20-tools", "100-tools"])
async def test_trace_admission_overhead_on_simulated_long_task(tool_count: int) -> None:
    """Measure real admission against a deterministic 5ms simulated provider delay.

    Sleeping for 5ms on macOS adds millisecond-scale scheduler noise, which is
    larger than the trace overhead and makes a <1% wall-clock gate flaky. The
    provider delay is therefore a fixed simulated budget; only trace admission
    is wall-clock measured. No writer loops are started and no network is used.
    """
    provider_latency_ms = 5.0
    repetitions = 5
    enabled = TraceEmitter(
        config=TelemetryConfig(),
        app_config=AppConfig(),
        writer=_unexpected_writer,
    )
    disabled = NullEmitter()
    enabled_samples_ms: list[float] = []
    disabled_samples_ms: list[float] = []
    enabled_task_totals_ms: list[float] = []
    disabled_task_totals_ms: list[float] = []
    tasks_before = asyncio.all_tasks()

    try:
        # Warm imports/caches outside the measured admissions.
        for index in range(5):
            warmup = enabled.start_span(trace_id="warmup", phase="execute", component="tool:warmup")
            warmup.finish()

        for repetition in range(repetitions):
            for emitter, samples, task_totals in (
                (disabled, disabled_samples_ms, disabled_task_totals_ms),
                (enabled, enabled_samples_ms, enabled_task_totals_ms),
            ):
                sample_start = len(samples)
                for index in range(tool_count):
                    started = time.perf_counter_ns()
                    handle = emitter.start_span(
                        trace_id=f"trc_phase4_{tool_count}_{repetition}",
                        phase="execute",
                        component=f"tool:{_TOOL_NAMES[index % len(_TOOL_NAMES)]}",
                        summary="structured query",
                    )
                    # Simulated provider work: a fixed 5ms budget, not sleep.
                    handle.finish(duration_ms=int(provider_latency_ms))
                    samples.append((time.perf_counter_ns() - started) / 1_000_000)
                task_totals.append(
                    statistics.fsum(samples[sample_start:]) + provider_latency_ms * tool_count
                )

        stats = enabled.stats()
        expected_spans = tool_count * repetitions
        assert stats["enqueued"] == expected_spans + 5  # Includes the warmup spans.
        assert stats["dropped"] == 0
        assert stats["errors"] == 0
        assert stats["started"] is False
        assert disabled.stats()["enqueued"] == 0

        enabled_p95_ms = _percentile(enabled_samples_ms, 0.95)
        # Compare central task totals, not aggregate sums where one scheduler
        # outlier can dominate the <1% gate. Every repetition remains visible.
        enabled_simulated_total_ms = statistics.median(enabled_task_totals_ms)
        disabled_simulated_total_ms = statistics.median(disabled_task_totals_ms)
        delay_increment_percent = (
            (enabled_simulated_total_ms - disabled_simulated_total_ms) / disabled_simulated_total_ms * 100
        )
        per_repetition_increment_percent = [
            (enabled_total - disabled_total) / disabled_total * 100
            for enabled_total, disabled_total in zip(
                enabled_task_totals_ms, disabled_task_totals_ms, strict=True
            )
        ]

        # Only the two plan gates are hard timing assertions; no tighter
        # microbenchmark thresholds or cross-machine absolute-speed claims.
        assert enabled_p95_ms < 1.0, enabled_p95_ms
        assert delay_increment_percent < 1.0, delay_increment_percent

        print(
            f"\nPhase 4 trace gate ({tool_count} tools x {repetitions} repetitions):\n"
            + json.dumps(
                {
                    "tools_per_task": tool_count,
                    "repetitions": repetitions,
                    "simulated_provider_latency_ms": provider_latency_ms,
                    "enabled_admission_mean_ms": round(statistics.fmean(enabled_samples_ms), 6),
                    "enabled_admission_p95_ms": round(enabled_p95_ms, 6),
                    "disabled_admission_mean_ms": round(statistics.fmean(disabled_samples_ms), 6),
                    "disabled_admission_p95_ms": round(_percentile(disabled_samples_ms, 0.95), 6),
                    "enabled_simulated_task_samples_ms": [
                        round(total, 6) for total in enabled_task_totals_ms
                    ],
                    "disabled_simulated_task_samples_ms": [
                        round(total, 6) for total in disabled_task_totals_ms
                    ],
                    "per_repetition_delay_increment_percent": [
                        round(value, 6) for value in per_repetition_increment_percent
                    ],
                    "enabled_median_simulated_task_total_ms": round(enabled_simulated_total_ms, 6),
                    "disabled_median_simulated_task_total_ms": round(disabled_simulated_total_ms, 6),
                    "median_total_delay_increment_percent": round(delay_increment_percent, 6),
                    "max_total_delay_increment_percent": 1.0,
                    "queue": {
                        "enqueued": stats["enqueued"],
                        "dropped": stats["dropped"],
                        "started": stats["started"],
                    },
                    "scope": "Real TraceEmitter admission; simulated provider latency; no external-LLM E2E.",
                },
                indent=2,
            )
        )
    finally:
        await enabled.stop(timeout_sec=0.1)
        await disabled.stop(timeout_sec=0.1)

    # stop() must leave no writer/dispatcher tasks behind. The benchmark never
    # starts them, so there is no persistence thread or task to leak.
    assert enabled.stats()["started"] is False
    assert asyncio.all_tasks() == tasks_before
