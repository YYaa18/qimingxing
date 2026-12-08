from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx
import pytest

from brain.config import AppConfig, ProfileConfig, ProviderConfig, SlotRouteConfig
from brain.llm.models import LLMCompletionResult, LLMError, LLMUsage, ToolCallRequest
from brain.llm_router import LLMRouter
from brain.memory import create_memory_backend
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry


def _base_cfg(tmp_path: Path) -> AppConfig:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.wiki.root_dir = str(tmp_path / "wiki")
    cfg.wiki.enabled = True
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    cfg.background_tasks.watchdog_enabled = False
    return cfg


def _sse_payload(text: str) -> bytes:
    chunk = json.dumps(
        {"choices": [{"delta": {"content": text}, "finish_reason": None}]},
        ensure_ascii=False,
    )
    done = json.dumps(
        {
            "choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        },
        ensure_ascii=False,
    )
    return f"data: {chunk}\n\ndata: {done}\n\ndata: [DONE]\n\n".encode("utf-8")


# ---------------------------------------------------------------------------
# 1. LLM Gateway: Stream TTFT / Idle Timeout Separation
# ---------------------------------------------------------------------------


class _FakeSSEResponse:
    def __init__(self, delays_and_lines: List[tuple[float, str]]) -> None:
        self._items = list(delays_and_lines)

    async def aiter_lines(self) -> AsyncIterator[str]:
        for delay, line in self._items:
            if delay > 0:
                await asyncio.sleep(delay)
            yield line


@pytest.mark.asyncio
async def test_gateway_ttft_timeout_fails_fast_when_no_first_chunk() -> None:
    from brain.llm.gateway import iter_sse_lines_with_timeouts

    resp = _FakeSSEResponse([(1.5, 'data: {"choices":[]}'), (0.0, "data: [DONE]")])
    t0 = time.perf_counter()
    with pytest.raises(httpx.ReadTimeout, match="TTFT"):
        async for _ in iter_sse_lines_with_timeouts(resp, ttft_timeout=0.12, idle_timeout=0.12):
            pass
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.6


@pytest.mark.asyncio
async def test_gateway_streaming_alive_exceeds_ttft_without_timeout() -> None:
    from brain.llm.gateway import iter_sse_lines_with_timeouts

    # 6 chunks spaced 0.06s apart = 0.36s total > 0.15s ttft/idle timeout
    resp = _FakeSSEResponse([(0.06, f"data: chunk-{i}") for i in range(6)])
    lines = [
        line
        async for line in iter_sse_lines_with_timeouts(resp, ttft_timeout=0.15, idle_timeout=0.15)
    ]
    assert len(lines) == 6


@pytest.mark.asyncio
async def test_gateway_idle_chunk_timeout_aborts_stalled_midstream() -> None:
    from brain.llm.gateway import iter_sse_lines_with_timeouts

    resp = _FakeSSEResponse([(0.01, "data: chunk-0"), (1.5, "data: chunk-1")])
    got: List[str] = []
    with pytest.raises(httpx.ReadTimeout, match="idle"):
        async for line in iter_sse_lines_with_timeouts(resp, ttft_timeout=0.25, idle_timeout=0.12):
            got.append(line)
    assert got == ["data: chunk-0"]


# ---------------------------------------------------------------------------
# 2. LLM Gateway: Health Circuit Breaker, Smart Failover & Phase Fast Routing
# ---------------------------------------------------------------------------


def _build_two_provider_cfg() -> AppConfig:
    cfg = AppConfig(
        default_profile="routed_chat",
        has_explicit_routing=True,
        providers={
            "primary_p": ProviderConfig(
                name="primary_p",
                label="Primary",
                protocol="openai_compatible",
                base_url="https://primary.test/v1",
                api_key="sk-primary-key",
            ),
            "backup_p": ProviderConfig(
                name="backup_p",
                label="Backup",
                protocol="openai_compatible",
                base_url="https://backup.test/v1",
                api_key="sk-backup-key",
            ),
        },
    )
    cfg.model_routing.chat = SlotRouteConfig(
        provider="primary_p",
        model="step-router-v1",
        fallback_slots=["fast_utility"],
    )
    cfg.model_routing.fast_utility = SlotRouteConfig(
        provider="backup_p",
        model="step-3.7-flash",
    )
    cfg.model_routing.retry_max_attempts = 1
    cfg.model_routing.retry_base_delay_sec = 0.0
    cfg.model_routing.retry_max_delay_sec = 0.0
    return cfg


@pytest.mark.asyncio
async def test_provider_health_circuit_breaker_skips_broken_primary_on_next_call() -> None:
    cfg = _build_two_provider_cfg()
    hosts_seen: List[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        hosts_seen.append(request.url.host)
        if request.url.host == "primary.test":
            return httpx.Response(503, text="overloaded")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_payload("备选接管成功"),
        )

    router = LLMRouter(cfg, transport=httpx.MockTransport(_handler))
    try:
        # Call #1: primary fails retries -> fails over to backup -> marks primary unhealthy
        res1 = await router.complete_with_tools(
            [{"role": "user", "content": "turn 1"}], [], profile_name="@slot:chat"
        )
        assert res1.content == "备选接管成功"
        assert hosts_seen[-1] == "backup.test"

        # Call #2: primary circuit is open -> goes DIRECTLY to backup with ZERO hits to primary!
        hosts_before = len(hosts_seen)
        res2 = await router.complete_with_tools(
            [{"role": "user", "content": "turn 2"}], [], profile_name="@slot:chat"
        )
        assert res2.content == "备选接管成功"
        assert hosts_seen[hosts_before:] == ["backup.test"]
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_auto_fallback_discovers_credentialed_fast_slot_when_fallback_routes_empty() -> None:
    cfg = _build_two_provider_cfg()
    # Explicitly clear fallback_slots and fallback_routes (matches real user models.db!)
    cfg.model_routing.chat.fallback_slots = []
    cfg.model_routing.fallback_routes = {}
    # Also attach a vision_ocr slot using a real fast chat model (step-3.7-flash)
    cfg.model_routing.fast_utility = SlotRouteConfig(provider="primary_p", model="step-router-v1")
    cfg.model_routing.vision_ocr = SlotRouteConfig(provider="backup_p", model="step-3.7-flash")
    # Decision slot must NOT be selected as a chat fallback
    cfg.model_routing.decision = SlotRouteConfig(provider="backup_p", model="gemini-decision-1")

    hosts_seen: List[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        hosts_seen.append(request.url.host)
        if request.url.host == "primary.test":
            return httpx.Response(504, text="gateway timeout")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_payload("自动发现备选成功"),
        )

    router = LLMRouter(cfg, transport=httpx.MockTransport(_handler))
    try:
        res = await router.complete_with_tools(
            [{"role": "user", "content": "hi"}], [], profile_name="@slot:chat"
        )
        assert res.content == "自动发现备选成功"
        assert "backup.test" in hosts_seen
    finally:
        await router.aclose()


def test_worker_phase_routing_prefers_fast_utility_when_worker_slot_unset(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    cfg.has_explicit_routing = True
    cfg.providers = {
        "stepfun": ProviderConfig(
            name="stepfun",
            label="StepFun",
            protocol="openai_compatible",
            base_url="https://api.stepfun.com/v1",
            api_key="sk-step-test",
        ),
    }
    cfg.model_routing.chat = SlotRouteConfig(provider="stepfun", model="step-router-v1")
    cfg.model_routing.fast_utility = SlotRouteConfig(provider="stepfun", model="step-3.7-flash")
    cfg.model_routing.worker = SlotRouteConfig(provider="", model="")

    backend = create_memory_backend(cfg.memory)
    router = LLMRouter(cfg)
    runner = BackgroundTaskRunner(backend, router, cfg, ToolRegistry())

    # Execution phase picks fast_utility when worker slot is unset and fast_utility is faster/distinct
    assert runner._resolve_worker_phase_profile("execute") == "@slot:fast_utility"
    # Planning/critic still cascade to chat/worker cleanly if unset
    assert runner._resolve_worker_phase_profile("plan") in ("@slot:worker", "@slot:fast_utility")

    # Explicit worker slot always wins
    cfg.model_routing.worker = SlotRouteConfig(provider="stepfun", model="step-custom-worker")
    assert runner._resolve_worker_phase_profile("execute") == "@slot:worker"


# ---------------------------------------------------------------------------
# 3. Protocol 400 Auto-Repair Middleware (Message Sanitizer)
# ---------------------------------------------------------------------------


def test_sanitizer_repairs_missing_tool_responses_orphans_and_trailing_assistant() -> None:
    from brain.llm.message_sanitizer import sanitize_messages_for_llm

    corrupted = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "核对机票行程单"},
        # Orphaned tool message with no preceding assistant tool_calls
        {"role": "tool", "tool_call_id": "orphan_0", "content": "stale"},
        # Assistant emitted 2 tool_calls, but only 1 tool response was recorded!
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "doc_inspect", "arguments": '{"path":"a.pdf"}'}},
                {"id": "call_2", "type": "function", "function": {"name": "doc_inspect", "arguments": "not-json{"}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "ok a.pdf"},
        # Duplicate tool_call_id
        {"role": "tool", "tool_call_id": "call_1", "content": "dup a.pdf"},
        # Trailing assistant message (triggers HTTP 400 prefix: true error)
        {"role": "assistant", "content": "我已经检查了一半"},
    ]

    repaired, notes = sanitize_messages_for_llm(corrupted)
    assert notes, "Expected sanitizer to report repairs"

    # 1. Orphan removed
    assert not any(m.get("tool_call_id") == "orphan_0" for m in repaired)

    # 2. Assistant tool_calls followed immediately by exact matching tool replies for call_1 and call_2
    asst_idx = next(i for i, m in enumerate(repaired) if m.get("tool_calls"))
    tc_ids = [tc["id"] for tc in repaired[asst_idx]["tool_calls"]]
    assert tc_ids == ["call_1", "call_2"]
    # Malformed arguments repaired to valid JSON string
    json.loads(repaired[asst_idx]["tool_calls"][1]["function"]["arguments"])
    following_tools = [repaired[asst_idx + 1], repaired[asst_idx + 2]]
    assert [m["role"] for m in following_tools] == ["tool", "tool"]
    assert [m["tool_call_id"] for m in following_tools] == ["call_1", "call_2"]

    # 3. Last message is no longer a raw assistant message
    assert repaired[-1]["role"] == "user"


def test_sanitizer_is_noop_on_clean_conversation() -> None:
    from brain.llm.message_sanitizer import sanitize_messages_for_llm

    clean = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "wiki_search", "arguments": '{"query":"x"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "hit"},
    ]
    repaired, notes = sanitize_messages_for_llm(clean)
    assert notes == []
    assert repaired == clean


@pytest.mark.asyncio
async def test_openai_request_auto_sanitizes_corrupted_tool_history_before_wire() -> None:
    cfg = _build_two_provider_cfg()
    sent_bodies: List[Dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_payload("正常响应"),
        )

    router = LLMRouter(cfg, transport=httpx.MockTransport(_handler))
    try:
        corrupted = [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "wiki_read", "arguments": "{}"}},
                    {"id": "c2", "type": "function", "function": {"name": "wiki_read", "arguments": "{}"}},
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        ]
        res = await router.complete_with_tools(corrupted, [], profile_name="@slot:chat")
        assert res.content == "正常响应"
        assert len(sent_bodies) == 1
        wire_msgs = sent_bodies[0]["messages"]
        tool_ids = [m["tool_call_id"] for m in wire_msgs if m.get("role") == "tool"]
        assert tool_ids == ["c1", "c2"]
    finally:
        await router.aclose()


# ---------------------------------------------------------------------------
# 4. Read-Only Tool Result Cache Middleware
# ---------------------------------------------------------------------------


def test_tool_result_cache_persistence_write_invalidation_and_mtime(tmp_path: Path) -> None:
    from brain.tools.result_cache import ToolResultCache

    cache_path = tmp_path / "tool_cache.json"
    sample_file = tmp_path / "report.md"
    sample_file.write_text("v1", encoding="utf-8")

    cache1 = ToolResultCache(persist_path=cache_path)
    res_ok = ToolResult(ok=True, output="search result v1", summary="命中 1 条", metadata={"n": 1})
    cache1.put("web_search", {"query": "qimingxing"}, res_ok)

    # Immediate memory hit
    hit1 = cache1.get("web_search", {"query": "qimingxing"})
    assert hit1 is not None
    assert hit1.output == "search result v1"
    assert hit1.metadata.get("cache_hit") is True

    # New instance hits atomic JSON persistence
    cache2 = ToolResultCache(persist_path=cache_path)
    hit2 = cache2.get("web_search", {"query": "qimingxing"})
    assert hit2 is not None
    assert hit2.output == "search result v1"

    # File-backed tool (doc_inspect) invalidates automatically when mtime/size changes
    cache2.put(
        "doc_inspect",
        {"path": str(sample_file)},
        ToolResult(ok=True, output="file v1", summary="v1"),
    )
    assert cache2.get("doc_inspect", {"path": str(sample_file)}) is not None
    sample_file.write_text("v2 updated content", encoding="utf-8")
    os.utime(sample_file, (time.time() + 5, time.time() + 5))
    assert cache2.get("doc_inspect", {"path": str(sample_file)}) is None

    # Write-barrier invalidation clears wiki/sheet cached reads
    cache2.put("wiki_search", {"query": "plan"}, ToolResult(ok=True, output="wiki v1", summary="v1"))
    assert cache2.get("wiki_search", {"query": "plan"}) is not None
    cache2.invalidate_for_write("wiki_create_doc")
    assert cache2.get("wiki_search", {"query": "plan"}) is None

    # Never caches failed results or non-cacheable tools
    cache2.put("web_search", {"query": "err"}, ToolResult(ok=False, output="boom", status="error"))
    assert cache2.get("web_search", {"query": "err"}) is None
    cache2.put("shell_exec", {"command": "ls"}, ToolResult(ok=True, output="a\nb"))
    assert cache2.get("shell_exec", {"command": "ls"}) is None
    cache1.close()
    cache2.close()


@pytest.mark.asyncio
async def test_executor_uses_result_cache_without_breaking_loop_guard(tmp_path: Path) -> None:
    from brain.tools.result_cache import ToolResultCache

    cfg = _base_cfg(tmp_path)
    exec_count = 0

    class _CountingWebSearch(Tool):
        name = "web_search"
        description = "web search"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        }

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            nonlocal exec_count
            exec_count += 1
            return ToolResult(ok=True, output=f"result:{arguments['query']}", summary="命中")

    class _RepeatingLLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            if not tools:
                return LLMCompletionResult(content="已汇总完成")
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id=f"c_{self.calls}", name="web_search", arguments_json='{"query":"same"}')
                ],
                usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
            )

    llm = _RepeatingLLM(cfg)
    cache = ToolResultCache(persist_path=tmp_path / "exec_cache.json")
    try:
        executor = ToolExecutor(llm, result_cache=cache)
        ctx = ToolExecutionContext(turn_id="t_cache", session_id="s", config=cfg, llm_router=llm)
        res = await executor.run(
            messages=[{"role": "user", "content": "查一下"}],
            registry=ToolRegistry([_CountingWebSearch()]),
            ctx=ctx,
            max_steps=10,
        )
        # Executed underlying tool ONCE, cached repeats 2 & 3, and STILL broke the loop cleanly!
        assert exec_count == 1
        assert res.stopped_reason == "circuit_breaker"
        assert "已汇总完成" in res.final_text
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# 5. Worker Self-Healing Step Replay
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_self_heals_from_midrun_llm_error_without_replaying_step1(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    tool_calls_log: List[str] = []

    class _StepReadTool(Tool):
        name = "wiki_read"
        description = "read"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        }

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            p = str(arguments.get("path") or "")
            tool_calls_log.append(p)
            return ToolResult(ok=True, output=f"BODY({p})", summary=f"read {p}")

    class _CrashOnceOnStep2LLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="c1", name="wiki_read", arguments_json='{"path":"docs/a.md"}')],
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
                )
            if self.calls == 2:
                # Simulate transient upstream timeout/400 mid-run on step 2
                raise LLMError("LLM_TIMEOUT", "上游模型请求超时 (step-router-v1)")
            # Recovery call #3 must already contain Step 1's tool result and NOT replay Step 1
            assert any(m.get("role") == "tool" and "BODY(docs/a.md)" in str(m.get("content")) for m in messages)
            return LLMCompletionResult(
                content="自愈续跑后成功完成分析。",
                usage=LLMUsage(prompt_tokens=120, completion_tokens=30),
            )

    router = _CrashOnceOnStep2LLM(cfg)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([_StepReadTool()]),
        artifact_dir=tmp_path / "artifacts",
    )
    try:
        rec = await runner.submit(
            title="自愈续跑测试",
            goal_prompt="读取 docs/a.md 并总结",
            source_session_id="s_heal",
        )
        for _ in range(80):
            cur = await runner.get_task(rec.task_id)
            if cur and cur.status in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

        final = await runner.get_task(rec.task_id)
        assert final is not None
        assert final.status == "completed", f"Expected self-healed completion, got {final.status}: {final.error_message}"
        assert "自愈续跑后成功完成分析" in (final.result_summary or "")
        # Step 1 was NOT replayed!
        assert tool_calls_log == ["docs/a.md"]
        assert router.calls == 3
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_slow_timeout_fails_over_immediately_without_stacking_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _build_two_provider_cfg()
    cfg.model_routing.retry_max_attempts = 2
    hosts_seen: List[str] = []

    # Simulate primary burning 20s before timing out so Gateway must immediately fail over.
    fake_clock = [100.0]

    def _fake_perf_counter() -> float:
        return fake_clock[0]

    monkeypatch.setattr("brain.llm.streaming.time.perf_counter", _fake_perf_counter)

    def _handler(request: httpx.Request) -> httpx.Response:
        hosts_seen.append(request.url.host)
        if request.url.host == "primary.test":
            fake_clock[0] += 20.0
            raise httpx.ReadTimeout("Stream TTFT timeout (20.00s)")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_payload("慢超时立即切备路成功"),
        )

    router = LLMRouter(cfg, transport=httpx.MockTransport(_handler))
    try:
        res = await router.complete_with_tools(
            [{"role": "user", "content": "hi"}], [], profile_name="@slot:chat"
        )
        assert res.content == "慢超时立即切备路成功"
        # Primary hit ONCE, then immediate failover to backup (did NOT stack 2 extra slow retries!)
        assert hosts_seen == ["primary.test", "backup.test"]
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_worker_self_heal_caps_retries_and_preserves_partial_trace(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    cfg.background_tasks.max_step_recoveries = 2
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    class _ReadOnce(Tool):
        name = "wiki_read"
        description = "read"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {"type": "object", "properties": {"path": {"type": "string"}}}

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="BODY", summary="ok")

    class _AlwaysTimeoutStep2LLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="c1", name="wiki_read", arguments_json='{"path":"a.md"}')],
                    usage=LLMUsage(prompt_tokens=80, completion_tokens=20),
                )
            raise LLMError("LLM_TIMEOUT", "上游持续超时")

    router = _AlwaysTimeoutStep2LLM(cfg)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([_ReadOnce()]), artifact_dir=tmp_path / "artifacts"
    )
    try:
        rec = await runner.submit(title="限次自愈", goal_prompt="测试", source_session_id="s_cap")
        for _ in range(80):
            cur = await runner.get_task(rec.task_id)
            if cur and cur.status in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

        final = await runner.get_task(rec.task_id)
        assert final is not None
        assert final.status == "failed"
        # 1 call for step 1 + 1 initial step-2 fail + 2 self-heal attempts = 4 total calls
        assert router.calls == 4
        works = await backend.list_work_history(limit=5)
        match = [w for w in works if w.turn_id == rec.task_id]
        assert match and match[0].step_count >= 1
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_worker_self_heal_folds_context_on_400_context_overflow(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    class _BigRead(Tool):
        name = "doc_inspect"
        description = "big read"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {"type": "object", "properties": {"id": {"type": "string"}}}

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="HUGE_CONTENT_" * 400, summary="big")

    class _OverflowThenOkLLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0
            self.seen_sizes: List[int] = []

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            total_chars = sum(len(str(m.get("content") or "")) for m in messages)
            self.seen_sizes.append(total_chars)
            if self.calls <= 3:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"c{self.calls}",
                            name="doc_inspect",
                            arguments_json=json.dumps({"id": str(self.calls)}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=200, completion_tokens=20),
                )
            if self.calls == 4:
                raise LLMError("UPSTREAM_HTTP_400", "maximum context length exceeded (tokens too long)")
            return LLMCompletionResult(
                content="折叠上下文后自愈完成。",
                usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
            )

    router = _OverflowThenOkLLM(cfg)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([_BigRead()]), artifact_dir=tmp_path / "artifacts"
    )
    try:
        rec = await runner.submit(title="上下文溢出自愈", goal_prompt="读取三份大文档", source_session_id="s_ovf")
        for _ in range(80):
            cur = await runner.get_task(rec.task_id)
            if cur and cur.status in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

        final = await runner.get_task(rec.task_id)
        assert final is not None
        assert final.status == "completed", f"Expected recovery, got {final.status}: {final.error_message}"
        assert "折叠上下文后自愈完成" in (final.result_summary or "")
        # Recovery call #5 had strictly smaller prompt than overflow call #4
        assert router.seen_sizes[-1] < router.seen_sizes[-2]
    finally:
        await runner.shutdown()
        await backend.close()
