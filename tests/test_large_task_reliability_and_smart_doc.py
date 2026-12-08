"""Regression tests for large-task timeouts, parallel loops, Smart Doc creation, and failure inspection."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm.models import LLMCompletionResult, LLMUsage, ToolCallRequest
from brain.llm_router import LLMRouter
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.providers import StepFunAdapter, resolve_provider_adapter
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from brain.watchdog import SemanticWatchdog
from brain.wiki.store import WikiStore
from brain.worker import (
    ROUTER_BUCKET_LIVE_DOC,
    ROUTER_TOOL_NAMES,
    WORKER_PACK_TOOLS,
    WorkerMandate,
    build_router_registry,
    select_router_bucket,
)
from brain.worker_stages.execute import compute_step_complete_state
from brain.worker_stages.formatting import clean_result_narration


def _base_cfg(tmp_path: Path) -> AppConfig:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.wiki.enabled = True
    cfg.wiki.root_dir = str(tmp_path / "wiki")
    cfg.audio.enabled = False
    cfg.scheduler.enabled = False
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    return cfg


# ---------------------------------------------------------------------------
# 1. StepFun timeout + advisor consultation sanitization
# ---------------------------------------------------------------------------


def test_stepfun_adapter_has_reasoning_grade_timeout() -> None:
    profile = ProfileConfig(
        name="step_chat",
        label="step-router-v1",
        provider="openai_compatible",
        provider_id="stepfun",
        base_url="https://api.stepfun.com/step_plan/v1",
        api_key="sk-test",
        model="step-router-v1",
    )
    adapter = resolve_provider_adapter(profile)
    assert isinstance(adapter, StepFunAdapter)
    assert adapter.timeout_seconds(profile) >= 120.0


@pytest.mark.asyncio
async def test_openai_stream_strips_stepfun_advisor_consultation_from_text_deltas() -> None:
    import httpx

    sse_payload = "".join(
        [
            'data: {"choices":[{"delta":{"content":"[Advisor consultation #1]\\n[Advisor review]\\n"}}]}\n\n',
            'data: {"choices":[{"delta":{"content":"内部建议不要泄露给用户。\\n[End of advisor consultation #1]\\n\\n"}}]}\n\n',
            'data: {"choices":[{"delta":{"content":"正式回复给用户。"},"finish_reason":"stop"}]}\n\n',
            "data: [DONE]\n\n",
        ]
    )

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse_payload, headers={"content-type": "text/event-stream"})

    cfg = AppConfig()
    profile = ProfileConfig(
        name="step_stream",
        label="step-router-v1",
        provider="openai_compatible",
        provider_id="stepfun",
        base_url="https://api.stepfun.com/step_plan/v1",
        api_key="sk-test",
        model="step-router-v1",
    )
    cfg.profiles["step_stream"] = profile
    cfg.default_profile = "step_stream"
    router = LLMRouter(cfg, transport=httpx.MockTransport(_handler))

    visible_deltas: List[str] = []
    reasoning_deltas: List[str] = []

    async def _on_text(tok: str) -> None:
        visible_deltas.append(tok)

    async def _on_reason(tok: str) -> None:
        reasoning_deltas.append(tok)

    res = await router.complete_with_tools(
        [{"role": "user", "content": "测试"}],
        [],
        profile_name="step_stream",
        on_text_delta=_on_text,
        on_reasoning_delta=_on_reason,
    )
    joined_visible = "".join(visible_deltas)
    assert "[Advisor consultation" not in joined_visible
    assert "内部建议不要泄露" not in joined_visible
    assert "正式回复给用户" in joined_visible
    assert "[Advisor consultation" not in res.content
    assert "正式回复给用户" in res.content
    assert "内部建议不要泄露" in "".join(reasoning_deltas)


def test_clean_result_narration_strips_advisor_blocks() -> None:
    raw = (
        "[Advisor consultation #1]\n[Advisor review]\n内部思考\n"
        "[End of advisor consultation #1]\n\n最终结论：任务已完成。"
    )
    cleaned = clean_result_narration(raw)
    assert "[Advisor" not in cleaned
    assert "最终结论：任务已完成。" in cleaned


# ---------------------------------------------------------------------------
# 2. Parallel / alternating read-only loop detection & ToolExecutor breaker
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_parallel_alternating_loop_detected_by_state_and_watchdog(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    state: Dict[str, Any] = {}
    cp: Dict[str, Any] = {}
    repeat_flags: List[bool] = []
    now = 1000.0
    for step in range(1, 5):
        for q in ("改签 数据 查询", "项目 数据 指标"):
            now += 1.0
            state, cp, rep = compute_step_complete_state(
                base_state=state,
                base_checkpoint=cp,
                step_idx=step,
                tool_name="wiki_search",
                arguments={"limit": 50, "query": q},
                status="ok",
                now=now,
                prompt_tokens_total=20000,
            )
            repeat_flags.append(rep)

    assert any(repeat_flags), "Alternating parallel loop must trigger repeat_loop_detected"
    assert int(state.get("repeat_count") or 0) >= 3

    rec = BackgroundTaskRecord(
        task_id="bg_loop_test",
        title="loop",
        goal_prompt="测试",
        status="running",
        mandate=WorkerMandate().to_dict(),
        checkpoint={**cp, "step": 4},
        watchdog_state=state,
        started_at=990.0,
        last_heartbeat_at=now,
    )
    decision = await SemanticWatchdog(cfg.background_tasks).evaluate(rec, now=now + 1.0)
    assert decision.action != "continue"


@pytest.mark.asyncio
async def test_tool_executor_breaks_identical_ok_parallel_search_loop(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)

    class _StaticSearchTool(Tool):
        name = "wiki_search"
        description = "static search"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        }

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="Wiki 命中 6 条：同一批文档", summary="Wiki 命中 6 条")

    class _LoopingLLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.calls += 1
            if not tools:
                return LLMCompletionResult(
                    content="已根据现有资料汇总完成。",
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
                )
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id=f"c1_{self.calls}", name="wiki_search", arguments_json='{"query":"A"}'),
                    ToolCallRequest(id=f"c2_{self.calls}", name="wiki_search", arguments_json='{"query":"B"}'),
                ],
                finish_reason="tool_calls",
                usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
            )

    llm = _LoopingLLM(cfg)
    reg = ToolRegistry([_StaticSearchTool()])
    ctx = ToolExecutionContext(turn_id="bg_loop", session_id="s", config=cfg, llm_router=llm)
    res = await ToolExecutor(llm).run(
        messages=[{"role": "user", "content": "整理报告"}],
        registry=reg,
        ctx=ctx,
        max_steps=20,
    )
    assert res.stopped_reason == "circuit_breaker"
    assert llm.calls <= 6, f"Expected loop breaker well before 20 steps, got {llm.calls} LLM calls"
    assert "汇总完成" in res.final_text


# ---------------------------------------------------------------------------
# 3. Worker reliability: trace_id, partial trace_steps on failure, timeout budget, internal doc_generate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_preserves_trace_steps_and_generates_trace_id_on_failure(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    backend = create_memory_backend(cfg.memory)

    class _PingTool(Tool):
        name = "wiki_search"
        description = "ping"
        default_risk = "safe"
        concurrency_safe = True
        parameters_schema = {"type": "object", "properties": {"query": {"type": "string"}}}

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            return ToolResult(ok=True, output="found item", summary="命中 1 条")

    class _FailOnStep2LLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.calls += 1
            if self.calls == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="c1", name="wiki_search", arguments_json='{"query":"test"}')],
                    finish_reason="tool_calls",
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
                )
            raise RuntimeError("simulated upstream crash on step 2")

    router = _FailOnStep2LLM(cfg)
    reg = ToolRegistry([_PingTool()])
    runner = BackgroundTaskRunner(backend, router, cfg, reg)
    rec = await runner.submit(
        title="模拟失败任务",
        goal_prompt="执行测试",
        source_session_id="sheet_task:test:row_1",
        origin="sheet_task_manual",
    )
    assert rec.checkpoint.get("trace_id"), "submit() must always assign a non-empty trace_id"

    # Wait for background task to reach failed state
    for _ in range(40):
        cur = await runner.get_task(rec.task_id)
        if cur and cur.status == "failed":
            break
        await asyncio.sleep(0.05)

    works = await backend.list_work_history(limit=5)
    matching = [w for w in works if w.turn_id == rec.task_id]
    assert matching, "Failed worker must archive a work_history record"
    assert matching[0].step_count >= 1, "Failed worker must preserve completed trace_steps instead of step_count=0"
    assert "wiki_search" in matching[0].trace_json


@pytest.mark.asyncio
async def test_worker_internal_doc_generate_does_not_block_on_approval(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    full_reg = build_default_tool_registry(cfg)

    class _DocGenLLM(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.calls += 1
            if self.calls == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="c1",
                            name="doc_generate",
                            arguments_json=json.dumps(
                                {
                                    "format": "md",
                                    "title": "内部产物简报",
                                    "sections": [{"heading": "结论", "content": "测试内容"}],
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    finish_reason="tool_calls",
                    usage=LLMUsage(prompt_tokens=100, completion_tokens=20),
                )
            return LLMCompletionResult(content="已完成", usage=LLMUsage(prompt_tokens=100, completion_tokens=10))

    approval_called = False

    async def _fail_approval(*_args: Any, **_kwargs: Any):
        nonlocal approval_called
        approval_called = True
        return (False, False)

    llm = _DocGenLLM(cfg)
    ctx = ToolExecutionContext(
        turn_id="bg_doc_internal",
        session_id="s",
        config=cfg,
        llm_router=llm,
        worker_mandate=WorkerMandate(origin="sheet_task_manual", writable_paths=[]),
        on_approval=_fail_approval,
    )
    res = await ToolExecutor(llm).run(
        messages=[{"role": "user", "content": "生成简报"}],
        registry=full_reg,
        ctx=ctx,
        max_steps=3,
    )
    assert not approval_called, "doc_generate writing only to internal artifact dir must not hang on approval"
    assert res.trace_steps and res.trace_steps[0].status == "ok"


def test_background_task_default_timeout_aligns_with_mandate() -> None:
    cfg = AppConfig()
    assert cfg.background_tasks.timeout_sec >= 600


# ---------------------------------------------------------------------------
# 4. Smart Document creation + Failure inspection + Wiki search precision
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_smart_doc_create_and_failed_task_inspection_end_to_end(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    backend = create_memory_backend(cfg.memory)
    router = LLMRouter(cfg)
    full_reg = build_default_tool_registry(cfg)

    # 1. Verify wiki_create_doc exists in full, router (live_doc & full), and worker packs
    assert full_reg.get("wiki_create_doc") is not None
    assert "wiki_create_doc" in ROUTER_TOOL_NAMES
    assert "wiki_create_doc" in ROUTER_BUCKET_LIVE_DOC
    assert "wiki_create_doc" in WORKER_PACK_TOOLS["knowledge_wiki"]
    assert "wiki_create_doc" in WORKER_PACK_TOOLS["doc_office"]

    # 2. Verify router bucket selects tools capable of inspecting failed tasks and creating smart docs
    bucket = select_router_bucket("帮我把最近后台任务失败的原因整理到智能文档里")
    bucket_reg = build_router_registry(full_reg, bucket=bucket)
    bucket_names = {t.name for t in bucket_reg.list_tools()}
    assert "task_inspect" in bucket_names
    assert "wiki_create_doc" in bucket_names
    assert "work_history_inspect" in bucket_names

    # 3. Seed a failed background task and verify task_inspect without task_id returns it WITH error_message
    runner = BackgroundTaskRunner(backend, router, cfg, full_reg)
    failed_rec = BackgroundTaskRecord(
        task_id="bg_failed_demo",
        title="整理本周灵感与待办清单",
        goal_prompt="整理灵感",
        source_session_id="sess_1",
        status="failed",
        progress_pct=85,
        current_step="执行失败",
        error_message="LLMError: 上游模型请求超时 (step-router-v1)",
    )
    await backend.add_background_task(failed_rec)

    ctx = ToolExecutionContext(
        turn_id="turn_fail_doc",
        session_id="sess_1",
        config=cfg,
        llm_router=router,
        memory_backend=backend,
        task_runner=runner,
    )
    inspect_tool = full_reg.get("task_inspect")
    assert inspect_tool is not None
    list_res = await inspect_tool.execute({"status": "failed", "limit": 5}, ctx)
    assert list_res.ok
    assert "bg_failed_demo" in list_res.output
    assert "上游模型请求超时" in list_res.output

    # 4. Create a Smart Document (Live Document in wiki/docs/) via wiki_create_doc
    create_tool = full_reg.get("wiki_create_doc")
    assert create_tool is not None
    create_res = await create_tool.execute(
        {
            "title": "近期后台任务失败原因分析",
            "markdown": "# 近期后台任务失败原因分析\n\n- `bg_failed_demo`: 上游模型请求超时",
            "tags": ["故障排查"],
        },
        ctx,
    )
    assert create_res.ok, f"wiki_create_doc failed: {create_res.output}"
    created_path = str(create_res.metadata.get("path") or "")
    assert created_path.startswith("docs/")
    wiki_store = WikiStore(cfg.wiki, backend)
    page = await wiki_store.read_page(created_path)
    assert "bg_failed_demo" in page["markdown"]
    assert "上游模型请求超时" in page["markdown"]

    # 5. Verify read_only WorkerMandate still blocks wiki_create_doc
    from brain.worker import validate_tool_allowed

    ro_reason = validate_tool_allowed(
        tool_name="wiki_create_doc",
        arguments={"title": "x", "markdown": "y"},
        mandate=WorkerMandate(surface_write_policy="read_only"),
        tool=create_tool,
    )
    assert ro_reason is not None


@pytest.mark.asyncio
async def test_wiki_search_rejects_unrelated_noise_queries(tmp_path: Path) -> None:
    cfg = _base_cfg(tmp_path)
    backend = create_memory_backend(cfg.memory)
    store = WikiStore(cfg.wiki, backend)
    await store.create_page(
        title="发票对账检查清单",
        kind="topic",
        markdown="# 发票对账检查清单\n\n核对抬头、金额、税号和入库单，不需要额外手工录入，不存在缺失字段。",
    )
    await store.create_page(
        title="2026-12-08 日记",
        kind="journal",
        markdown="# 2026-12-08 日记\n\n完成了工作区进展简报，一切正常。",
    )

    # Relevant query must still hit
    good_hits = await store.search("发票对账", limit=10)
    assert any("发票对账检查清单" in h["path"] for h in good_hits)

    # Completely unrelated query must NOT match existing pages via single-char OR noise
    noise_hits = await store.search("完全不存在的火星关键词xyz999", limit=10)
    assert noise_hits == [], f"Unrelated query falsely matched: {noise_hits}"
