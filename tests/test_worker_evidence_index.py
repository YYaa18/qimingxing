"""Critic receives an indexed evidence view and retrieves details with tools."""

from __future__ import annotations

import json
import re

import pytest

from brain.config import AppConfig
from brain.llm.models import LLMCompletionResult, ToolCallRequest
from brain.llm_router import LLMRouter
from brain.tools.base import ToolTraceStep
from brain.tools.observation_store import ObservationStore
from brain.worker_evidence_index import EvidenceIndex
from brain.worker_stages.progress import WorkerProgressTracker
from brain.worker_verifier import verify_semantic

_OK = LLMCompletionResult(content='{"passed":true,"issues":[],"rework_hint":""}')


def _steps(count: int = 12, *, obs_last: bool = True) -> list[ToolTraceStep]:
    steps: list[ToolTraceStep] = []
    for i in range(1, count + 1):
        steps.append(
            ToolTraceStep(
                step=i,
                tool_name="web_fetch",
                arguments={"url": f"https://example.com/spec/{i}"},
                risk_level="safe",
                status="ok",
                summary="抓取完成",
                output_preview=f"第{i}步正文：" + "长内容" * 100,
                sources=[{"url": f"https://example.com/spec/{i}/" + "x" * 140}],
                obs_id=f"obs_{i:03d}" if (obs_last and i == count) else "",
            )
        )
    return steps


def _entries(count: int = 12) -> list[dict]:
    tracker = WorkerProgressTracker(original_goal="调研")
    tracker.add_gap(code="missing_price", summary="价格未核实")
    tracker.add_conflict(summary="价格冲突", sources=["a", "b"])
    return tracker.build_verification_evidence_entries(
        [], trace_steps=_steps(count)
    )


def test_entries_keep_all_steps_and_full_sources() -> None:
    tracker = WorkerProgressTracker(original_goal="调研")
    tracker.add_gap(code="missing_price", summary="价格未核实")
    entries = tracker.build_verification_evidence_entries(
        [], trace_steps=_steps(30)
    )
    step_entries = [e for e in entries if e["kind"] == "step"]
    assert len(step_entries) == 30
    first = next(e for e in step_entries if e["step"] == 1)
    assert first["sources"] == [
        "https://example.com/spec/1/" + "x" * 140
    ]
    assert first["preview"].startswith("第1步正文：")
    assert next(e for e in step_entries if e["step"] == 30)["obs_id"] == "obs_030"
    assert any(e["kind"] == "gap" and e["code"] == "missing_price" for e in entries)


def test_index_view_is_compact_and_tools_retrieve_details() -> None:
    index = EvidenceIndex(_entries())
    view = index.render_view()
    assert "[E01] gap:missing_price" in view
    assert "step:1:web_fetch ok" in view
    assert "src=1" in view
    assert "obs=obs_012" in view
    # Full previews and long source URLs stay out of the prompt.
    assert "第1步正文：" + "长内容" * 100 not in view
    assert "x" * 140 not in view

    search = index.execute_tool("evidence_search", {"query": "spec/7/", "limit": 5})
    assert "命中" in search
    match = re.search(r"\[(E\d+)\] step:7:web_fetch ok", search)
    assert match is not None
    detail = index.execute_tool("evidence_read", {"id": match.group(1)})
    assert "https://example.com/spec/7/" + "x" * 140 in detail
    assert "第7步正文：" in detail
    assert "摘要：抓取完成" in detail

    missing = index.execute_tool(
        "evidence_search", {"query": "不存在的关键字zzz"}
    )
    assert "未在" in missing
    unknown = index.execute_tool("evidence_read", {"id": "E99"})
    assert "未找到" in unknown


def test_evidence_read_searches_and_pages_archived_observation(tmp_path) -> None:
    store = ObservationStore(root_dir=tmp_path / "obs")
    body = "\n".join(f"line {i}: price {i * 10}" for i in range(1, 201))
    ref = store.store("web_fetch", body, summary="big")
    step = ToolTraceStep(
        step=1,
        tool_name="web_fetch",
        arguments={},
        risk_level="safe",
        status="ok",
        summary="抓取",
        output_preview="head preview",
        sources=[{"url": "https://example.com/a"}],
        obs_id=ref.obs_id,
    )
    tracker = WorkerProgressTracker(original_goal="调研")
    entries = tracker.build_verification_evidence_entries(
        [], trace_steps=[step]
    )
    index = EvidenceIndex(entries, observation_store=store)

    hit = index.execute_tool(
        "evidence_read", {"id": "E01", "query": "price 1500"}
    )
    assert "price 1500" in hit

    page = index.execute_tool(
        "evidence_read", {"id": "E01", "start_line": 5, "max_lines": 3}
    )
    assert "line 5: price 50" in page
    assert "line 7: price 70" in page
    assert "line 8: price 80" not in page


@pytest.mark.asyncio
async def test_critic_gets_index_view_and_can_read_evidence_with_tools() -> None:
    model = LLMRouter(AppConfig())
    calls: list[dict] = []

    async def fake_complete_with_tools(messages, tools, **kwargs):
        calls.append({"messages": list(messages), "tools": list(tools), "kwargs": kwargs})
        if len(calls) == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="call_1",
                        name="evidence_read",
                        arguments_json=json.dumps({"id": "E03"}),
                    )
                ],
            )
        return _OK

    model.complete_with_tools = fake_complete_with_tools  # type: ignore[method-assign]
    entries = _entries(12)
    verdict = await verify_semantic(
        goal_prompt="调研并附完整来源链接",
        acceptance_criteria=["附完整来源链接"],
        summary="已完成调研",
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=None,
        evidence_entries=entries,
    )
    assert verdict.passed
    assert len(calls) == 2
    tool_names = {
        (tool.get("function") or {}).get("name")
        for tool in calls[0]["tools"]
    }
    assert tool_names == {"evidence_search", "evidence_read"}

    first_prompt = calls[0]["messages"][0]["content"]
    assert "执行证据索引" in first_prompt
    assert "[E01] gap:missing_price" in first_prompt
    assert "第1步正文：" + "长内容" * 100 not in first_prompt
    assert "x" * 140 not in first_prompt

    # The tool result reaches the next critic round with the full evidence.
    second_messages = calls[1]["messages"]
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in second_messages)
    tool_messages = [m for m in second_messages if m.get("role") == "tool"]
    assert len(tool_messages) == 1
    assert "https://example.com/spec/1/" + "x" * 140 in tool_messages[0]["content"]
    assert "第1步正文：" in tool_messages[0]["content"]


@pytest.mark.asyncio
async def test_evidence_search_tool_call_resolves_unique_step() -> None:
    model = LLMRouter(AppConfig())
    calls: list[dict] = []

    async def fake_complete_with_tools(messages, tools, **kwargs):
        calls.append({"messages": list(messages), "tools": list(tools)})
        if len(calls) == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="call_s",
                        name="evidence_search",
                        arguments_json=json.dumps({"query": "spec/11/"}),
                    )
                ],
            )
        return _OK

    model.complete_with_tools = fake_complete_with_tools  # type: ignore[method-assign]
    verdict = await verify_semantic(
        goal_prompt="调研",
        acceptance_criteria=["完成"],
        summary="完成",
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=None,
        evidence_entries=_entries(12),
    )
    assert verdict.passed
    tool_msg = next(
        m for m in calls[1]["messages"] if m.get("role") == "tool"
    )
    assert "step:11:web_fetch" in tool_msg["content"]
    assert "命中" in tool_msg["content"]


@pytest.mark.asyncio
async def test_decision_prescreen_gets_index_view_not_full_evidence() -> None:
    class _Prescreen:
        available = True
        profile = None

        def __init__(self) -> None:
            self.state = None

        async def decide(self, *, state, questions, timeout_sec):
            self.state = state
            return {}, None, "fast_utility"

    model = LLMRouter(AppConfig())

    async def fake_complete_with_tools(messages, tools, **kwargs):
        return _OK

    model.complete_with_tools = fake_complete_with_tools  # type: ignore[method-assign]
    prescreen = _Prescreen()
    verdict = await verify_semantic(
        goal_prompt="调研并附完整来源链接",
        acceptance_criteria=["附完整来源链接"],
        summary="已完成调研",
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=prescreen,
        evidence_entries=_entries(12),
    )
    assert verdict.passed
    assert prescreen.state is not None
    state_evidence = prescreen.state["execution_evidence"]
    assert "执行证据索引" not in state_evidence
    assert "[E03] step:1:web_fetch" in state_evidence
    assert "第1步正文：" + "长内容" * 100 not in state_evidence
    assert "x" * 140 not in state_evidence


@pytest.mark.asyncio
async def test_verify_stage_passes_evidence_entries_to_semantic_verifier() -> None:
    from brain.config import ProfileConfig
    from brain.memory.models import BackgroundTaskRecord
    from brain.tools.base import ToolExecutionContext
    from brain.tools.executor import ToolExecutor
    from brain.tools.registry import ToolRegistry
    from brain.worker import WorkerMandate
    from brain.worker_stages import run_verify_and_rework_stage
    from brain.worker_verifier import SemanticVerdict

    captured: dict = {}

    async def _capture_semantic(
        *,
        evidence_entries=None,
        observation_store=None,
        execution_evidence="",
        **kwargs,
    ) -> SemanticVerdict:
        captured["evidence_entries"] = evidence_entries
        captured["observation_store"] = observation_store
        captured["execution_evidence"] = execution_evidence
        return SemanticVerdict(passed=True)

    cfg = AppConfig()
    record = BackgroundTaskRecord(
        task_id="bg_ev_index",
        title="证据索引接线",
        goal_prompt="调研 PCIe 5.0 主板并附来源",
        source_session_id="sess_1",
        status="running",
        progress_pct=80,
        current_step="verifying",
        mandate=WorkerMandate().to_dict(),
        checkpoint={},
    )

    class _FakeBackend:
        async def get_background_task(self, tid: str):
            return record

        async def update_background_task(self, tid: str, **fields):
            for key, value in fields.items():
                setattr(record, key, value)
            return record

    profile = ProfileConfig(
        name="critic",
        label="Critic",
        provider="mock",
        model="mock",
    )

    class _Router:
        def get_profile(self, name=None):
            return profile

        async def complete_with_tools(self, messages, tools, **kwargs):
            return LLMCompletionResult(content="ok")

    async def _noop_async(*args, **kwargs) -> None:
        return None

    async def _collect_paths() -> list[str]:
        return []

    async def _cp_with(patch: dict) -> dict:
        checkpoint = dict(record.checkpoint or {})
        checkpoint.update(patch)
        record.checkpoint = checkpoint
        return checkpoint

    mandate = WorkerMandate()
    router = _Router()
    ctx = ToolExecutionContext(
        turn_id=record.task_id,
        session_id="s1",
        config=cfg,
        worker_mandate=mandate,
    )
    result = await run_verify_and_rework_stage(
        record=record,
        messages=[{"role": "user", "content": "调研"}],
        summary_text="调研完成",
        trace_steps=_steps(12),
        mandate=mandate,
        plan=None,
        profile_projection=None,
        worker_spec=None,
        executor=ToolExecutor(router),  # type: ignore[arg-type]
        sub_registry=ToolRegistry(),
        ctx=ctx,
        usages=[],
        progress_state={"pct": 80, "step": 3, "in_rework": False},
        checkpoint={},
        max_steps=8,
        timeout_sec=60,
        usage_slot="worker",
        exec_usage_slot="worker",
        phase_routing_used=False,
        config=cfg,
        backend=_FakeBackend(),
        llm_router=router,
        decision_router=None,
        ticket_store=None,
        trace_query_service=None,
        trace_id="",
        is_mock=False,
        resolve_phase_profile=lambda phase: None,
        collect_artifact_paths=_collect_paths,
        checkpoint_with=_cp_with,
        emit_status=_noop_async,
        record_bg_usage=_noop_async,
        start_span=lambda **kw: None,
        trace_context_fn=lambda: {},
        verify_delivery_fn=lambda **kwargs: (True, []),
        verify_semantic_fn=_capture_semantic,
    )
    assert result.verify_ok is True
    entries = captured["evidence_entries"]
    assert entries is not None
    assert sum(1 for e in entries if e.get("kind") == "step") == 12
    assert captured["observation_store"] is None
    assert "evidence_entries" in captured


@pytest.mark.asyncio
async def test_critic_final_round_leaked_xml_tool_call_recovers_to_json() -> None:
    model = LLMRouter(AppConfig())
    calls: list[dict] = []

    async def fake_complete_with_tools(messages, tools, **kwargs):
        calls.append({"messages": list(messages), "tools": list(tools)})
        call_no = len(calls)
        if call_no <= 6:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"c{call_no}",
                        name="evidence_search",
                        arguments_json=json.dumps({"query": "spec"}),
                    )
                ],
            )
        if call_no == 7:
            # Final no-tools round: StepFun leaks a suffixed XML tool call.
            return LLMCompletionResult(
                content=(
                    "<tool_call_24b82c79>\n"
                    "<function=evidence_read>\n"
                    "<parameter=id>\n"
                    "E01\n"
                    "</parameter>\n"
                    "</function>\n"
                    "</tool_call_24b82c79>"
                )
            )
        return _OK

    model.complete_with_tools = fake_complete_with_tools  # type: ignore[method-assign]
    verdict = await verify_semantic(
        goal_prompt="调研",
        acceptance_criteria=["完成"],
        summary="完成",
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=None,
        evidence_entries=_entries(12),
    )
    assert verdict.passed
    assert len(calls) == 8
    assert calls[0]["tools"]
    assert calls[6]["tools"] == []
    final_reminder = calls[6]["messages"][-1]
    assert final_reminder["role"] == "user"
    assert "请不要再调用任何工具" in final_reminder["content"]
    # The leaked tool call was executed locally and fed back on the recovery round.
    assert calls[7]["tools"] == []
    assert any(
        m.get("role") == "tool" and "gap:missing_price" in str(m.get("content"))
        for m in calls[7]["messages"]
    )


@pytest.mark.asyncio
async def test_short_execution_evidence_stays_inline_without_tools() -> None:
    model = LLMRouter(AppConfig())
    calls: list[dict] = []

    async def fake_complete_with_tools(messages, tools, **kwargs):
        calls.append({"messages": list(messages), "tools": list(tools)})
        return _OK

    model.complete_with_tools = fake_complete_with_tools  # type: ignore[method-assign]
    verdict = await verify_semantic(
        goal_prompt="完成",
        acceptance_criteria=["完成"],
        summary="完成",
        artifact_paths=[],
        router=model,
        profile_name=None,
        decision_router=None,
        execution_evidence="- step:1:web_search (找到 3 条结果)",
    )
    assert verdict.passed
    assert calls[0]["tools"] == []
    prompt = calls[0]["messages"][0]["content"]
    assert "执行证据记录：" in prompt
    assert "- step:1:web_search (找到 3 条结果)" in prompt
