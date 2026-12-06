from __future__ import annotations

import json
from typing import Any, Dict, List

import httpx
import pytest

from brain.config import AppConfig, ProfileConfig, ProviderConfig, SlotRouteConfig
from brain.llm.models import LLMCompletionResult, LLMError, LLMUsage, ToolCallRequest
from brain.llm_router import LLMRouter
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate
from brain.worker_stages.checkpoint import (
    CHECKPOINT_VERSION,
    build_durable_checkpoint_snapshot,
    restore_durable_checkpoint,
)


class _CountingReadTool(Tool):
    name = "wiki_read"
    description = "read wiki page"
    default_risk = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {"page": {"type": "string"}},
    }

    def __init__(self) -> None:
        self.calls: List[str] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        page = str(arguments.get("page") or "")
        self.calls.append(page)
        return ToolResult(ok=True, output=f"CONTENT:{page}", summary=f"read {page}", status="ok")


def test_durable_checkpoint_roundtrip_and_corruption_guards() -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "goal"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "wiki_read", "arguments": '{"page":"a"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "X" * 500},
    ]
    usages = [
        LLMUsage(
            prompt_tokens=200,
            prompt_cache_hit_tokens=50,
            cached_input_tokens=50,
            completion_tokens=40,
            total_tokens=240,
            estimated_cost_cny=0.05,
            model="deepseek-chat",
            provider="deepseek",
            slot="worker",
        )
    ]
    snap = build_durable_checkpoint_snapshot(
        next_step=2,
        working_messages=msgs,
        usages=usages,
        worktree_branch="ticket/t1",
        worktree_path="/tmp/wt/t1",
        max_msg_chars=120,
    )
    assert snap["version"] == CHECKPOINT_VERSION
    assert snap["next_step"] == 2
    assert "[checkpoint truncated]" in snap["working_messages"][-1]["content"]

    restored = restore_durable_checkpoint({"durable_state": snap})
    assert restored is not None
    assert restored.next_step == 2
    assert restored.worktree_branch == "ticket/t1"
    assert restored.worktree_path == "/tmp/wt/t1"
    assert len(restored.usages) == 1
    assert abs(restored.usages[0].estimated_cost_cny - 0.05) < 1e-9

    # Guard cases return None safely.
    assert restore_durable_checkpoint(None) is None
    assert restore_durable_checkpoint({}) is None
    assert restore_durable_checkpoint({"durable_state": {"version": 999, "next_step": 2, "working_messages": msgs}}) is None
    assert restore_durable_checkpoint({"durable_state": {"version": CHECKPOINT_VERSION, "next_step": 1, "working_messages": msgs}}) is None
    assert restore_durable_checkpoint({"durable_state": {"version": CHECKPOINT_VERSION, "next_step": 2, "working_messages": []}}) is None


@pytest.mark.asyncio
async def test_executor_resumes_from_step_n_without_replaying_completed_steps() -> None:
    tool = _CountingReadTool()
    reg = ToolRegistry([tool])
    saved_checkpoints: List[Dict[str, Any]] = []

    class _Run1Router:
        def __init__(self) -> None:
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="c1", name="wiki_read", arguments_json='{"page":"step1"}')],
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=20, estimated_cost_cny=0.02),
                )
            # Simulate crash/interrupt before step 2 executes.
            raise RuntimeError("simulated process crash before step 2")

    usages_run1: List[LLMUsage] = []
    ctx1 = ToolExecutionContext(
        turn_id="task_resume",
        session_id="s1",
        config=AppConfig(),
        usage_collector=usages_run1,
        worker_mandate=WorkerMandate(max_cost_cny=1.0),
    )

    async def _save_cp(next_step: int, working_messages: List[Dict[str, Any]]) -> None:
        saved_checkpoints.append(
            {
                "durable_state": build_durable_checkpoint_snapshot(
                    next_step=next_step,
                    working_messages=working_messages,
                    usages=usages_run1,
                )
            }
        )

    with pytest.raises(RuntimeError, match="simulated process crash"):
        await ToolExecutor(_Run1Router()).run(  # type: ignore[arg-type]
            messages=[{"role": "user", "content": "read step1 then finish"}],
            registry=reg,
            ctx=ctx1,
            max_steps=5,
            on_checkpoint=_save_cp,
        )

    assert tool.calls == ["step1"]
    assert len(saved_checkpoints) == 1

    restored = restore_durable_checkpoint(saved_checkpoints[-1])
    assert restored is not None
    assert restored.next_step == 2

    # Run 2 resumes directly at step 2 with restored working_messages & usage ledger.
    observed_steps: List[int] = []

    class _Run2Router:
        async def complete_with_tools(self, messages, tools, **kwargs):
            # Must already see step 1's tool result in restored messages.
            assert any(m.get("role") == "tool" and "CONTENT:step1" in str(m.get("content")) for m in messages)
            return LLMCompletionResult(
                content="已基于 step1 恢复并完成",
                usage=LLMUsage(prompt_tokens=150, completion_tokens=30, estimated_cost_cny=0.03),
            )

    async def _on_step_start(step_idx: int, working_messages: List[Dict[str, Any]]) -> None:
        observed_steps.append(step_idx)

    usages_run2 = list(restored.usages)
    ctx2 = ToolExecutionContext(
        turn_id="task_resume",
        session_id="s1",
        config=AppConfig(),
        usage_collector=usages_run2,
        worker_mandate=WorkerMandate(max_cost_cny=1.0),
        on_step_start=_on_step_start,
    )
    res2 = await ToolExecutor(_Run2Router()).run(  # type: ignore[arg-type]
        messages=restored.working_messages,
        registry=reg,
        ctx=ctx2,
        max_steps=5,
        start_step=restored.next_step,
    )
    assert res2.final_text == "已基于 step1 恢复并完成"
    assert observed_steps == [2]
    # Step 1 tool was NOT replayed.
    assert tool.calls == ["step1"]
    # Total ledger includes both pre-crash and post-resume spend.
    assert abs(sum(u.estimated_cost_cny for u in usages_run2) - 0.05) < 1e-9


def _sse_chunk(text: str) -> bytes:
    payload = json.dumps(
        {
            "choices": [{"delta": {"content": text}, "finish_reason": None}],
        },
        ensure_ascii=False,
    )
    done = json.dumps(
        {
            "choices": [{"delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
        ensure_ascii=False,
    )
    return f"data: {payload}\n\ndata: {done}\n\ndata: [DONE]\n\n".encode("utf-8")


def _build_failover_config() -> AppConfig:
    cfg = AppConfig(
        default_profile="primary_prof",
        has_explicit_routing=True,
        providers={
            "primary_prov": ProviderConfig(
                name="primary_prov",
                label="Primary",
                protocol="openai_compatible",
                base_url="https://primary.example/v1",
                api_key="sk-primary-test-key",
            ),
            "backup_prov": ProviderConfig(
                name="backup_prov",
                label="Backup",
                protocol="openai_compatible",
                base_url="https://backup.example/v1",
                api_key="sk-backup-test-key",
            ),
        },
    )
    cfg.model_routing.worker = SlotRouteConfig(
        provider="primary_prov",
        model="primary-model",
        fallback_slots=["chat"],
    )
    cfg.model_routing.chat = SlotRouteConfig(
        provider="backup_prov",
        model="backup-model",
    )
    cfg.model_routing.retry_max_attempts = 2
    cfg.model_routing.retry_base_delay_sec = 0.0
    cfg.model_routing.retry_max_delay_sec = 0.0
    return cfg


@pytest.mark.asyncio
async def test_llm_router_retries_429_then_succeeds() -> None:
    cfg = _build_failover_config()
    attempts: List[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url))
        if len(attempts) <= 2:
            return httpx.Response(429, text="rate limit exceeded")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_chunk("重试后成功"),
        )

    router = LLMRouter(cfg, transport=httpx.MockTransport(_handler))
    try:
        res = await router.complete_with_tools(
            [{"role": "user", "content": "hi"}],
            [],
            profile_name="@slot:worker",
        )
        assert res.content == "重试后成功"
        assert len(attempts) == 3
        assert all("primary.example" in url for url in attempts)
    finally:
        await router.aclose()


@pytest.mark.asyncio
async def test_llm_router_failover_to_fallback_slot_and_delta_guard() -> None:
    cfg = _build_failover_config()
    seen_hosts: List[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.host == "primary.example":
            return httpx.Response(503, text="service unavailable")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_chunk("备选槽位接管成功"),
        )

    router = LLMRouter(cfg, transport=httpx.MockTransport(_handler))
    try:
        res = await router.complete_with_tools(
            [{"role": "user", "content": "hi"}],
            [],
            profile_name="@slot:worker",
        )
        assert res.content == "备选槽位接管成功"
        # Primary tried 1 + 2 retries = 3 times, then failed over to backup.
        assert seen_hosts == [
            "primary.example",
            "primary.example",
            "primary.example",
            "backup.example",
        ]
    finally:
        await router.aclose()

    # Partial delta guard: once text tokens were streamed, never retry or fail over.
    call_count = 0

    class _PartialStreamRouter(LLMRouter):
        async def _complete_with_tools_once(self, messages, tools, profile, **kwargs):
            nonlocal call_count
            call_count += 1
            cb = kwargs.get("on_text_delta")
            if cb is not None:
                await cb("部分输出")
            raise LLMError("LLM_NETWORK_ERROR", "stream reset mid-flight")

    guarded_router = _PartialStreamRouter(cfg)
    received: List[str] = []

    async def _on_delta(tok: str) -> None:
        received.append(tok)

    with pytest.raises(LLMError) as exc_info:
        await guarded_router.complete_with_tools(
            [{"role": "user", "content": "hi"}],
            [],
            profile_name="@slot:worker",
            on_text_delta=_on_delta,
        )
    assert exc_info.value.code == "LLM_NETWORK_ERROR"
    assert received == ["部分输出"]
    assert call_count == 1
