from __future__ import annotations

import asyncio
import json
import os
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

from brain.config import AppConfig
from brain.llm_router import LLMCompletionResult, ToolCallRequest
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.telemetry.emitter import NullEmitter, TraceEmitter
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry


class _SlowNoopTool(Tool):
    name = "slow_noop"
    description = "Deterministic 50ms no-op tool."
    default_risk = "safe"
    parameters_schema = {"type": "object", "properties": {}}

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        await asyncio.sleep(0.05)
        return ToolResult(ok=True, output="ok", summary="ok", status="ok")


class _ScriptRouter:
    def __init__(self, rounds: int = 20) -> None:
        self.rounds = rounds
        self.calls = 0

    async def complete_with_tools(self, messages, tools, **kwargs):
        index = self.calls
        self.calls += 1
        if index < self.rounds:
            return LLMCompletionResult(
                tool_calls=[ToolCallRequest(f"call_{index}", "slow_noop", "{}")]
            )
        return LLMCompletionResult(content="done")


async def _run_once(enabled: bool, index: int) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="qmx-trace-perf-") as tmp:
        cfg = AppConfig()
        backend = SQLiteMemoryStore(Path(tmp) / "memory.db")
        await backend.initialize()
        emitter = TraceEmitter(cfg, writer=backend.add_trace_spans) if enabled else NullEmitter()
        await emitter.start()
        ctx = ToolExecutionContext(
            turn_id=f"turn_perf_{index}",
            session_id="perf",
            config=cfg,
            trace_emitter=emitter,
            trace_id=f"trc_perf_{enabled}_{index}",
            origin_turn_id=f"turn_perf_{index}",
        )
        started = time.perf_counter()
        result = await ToolExecutor(_ScriptRouter()).run(
            messages=[{"role": "user", "content": "run 20 tools"}],
            registry=ToolRegistry([_SlowNoopTool()]),
            ctx=ctx,
            max_steps=21,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        await emitter.stop()
        page = await backend.get_trace_spans(ctx.trace_id, include_abandoned=True, limit=200)
        spans = page[0] if isinstance(page, tuple) else page
        await backend.close()
        assert result.final_text == "done"
        return {
            "mode": "enabled" if enabled else "disabled",
            "index": index,
            "elapsed_ms": elapsed_ms,
            "span_count": len(spans),
            "stats": emitter.stats(),
        }


def test_twenty_tool_trace_overhead_stays_below_one_percent() -> None:
    # Warm caches/JIT before measuring, then compare paired runs so shared-runner
    # scheduling noise does not bias one mode's median.
    asyncio.run(_run_once(True, -1))
    asyncio.run(_run_once(False, -1))
    results = []
    for index in range(5):
        for enabled in (True, False):
            results.append(asyncio.run(_run_once(enabled, index)))

    by_mode = {
        mode: {item["index"]: item["elapsed_ms"] for item in results if item["mode"] == mode}
        for mode in ("enabled", "disabled")
    }
    paired_deltas = [
        (by_mode["enabled"][index] / by_mode["disabled"][index] - 1) * 100
        for index in range(5)
    ]
    enabled_median = statistics.median(by_mode["enabled"].values())
    disabled_median = statistics.median(by_mode["disabled"].values())
    delta_pct = statistics.median(paired_deltas)
    report = {
        "tool_count": 20,
        "tool_delay_ms": 50,
        "runs": results,
        "enabled_median_ms": enabled_median,
        "disabled_median_ms": disabled_median,
        "paired_delta_pct": paired_deltas,
        "median_delta_pct": delta_pct,
    }
    assert all(item["span_count"] == 41 for item in results if item["mode"] == "enabled")
    assert all(item["stats"]["dropped"] == 0 for item in results)
    assert abs(delta_pct) < 1.0, report
    report_path = os.environ.get("TELEMETRY_EXECUTOR_PERF_REPORT")
    if report_path:
        target = Path(report_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
