"""G-series regression cases. No provider access or real business data."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from brain.config import AppConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, ToolCallRequest
from brain.tools.base import ToolExecutionContext
from brain.tools.executor import ToolExecutor
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate, validate_tool_allowed
from brain.worker_stages.capabilities import resolve_task_capabilities


def context():
    record = SimpleNamespace(task_id="bg_review", title="核算", source_session_id="s")
    runner = SimpleNamespace(submit=AsyncMock(return_value=record), get_task=AsyncMock(return_value=record))
    return ToolExecutionContext(turn_id="t", session_id="s", config=AppConfig(), task_runner=runner,
                                dispatch_input="西区 8/200→8/199。空窗不计，末尾限制：不联网。")


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{}, {"packs": []}])
async def test_pure_dispatch_survives_restore_and_profile_expansion(options):
    ctx = context()
    result = await TaskDispatchTool().execute(dict(goal="核算", include_request=True, **options), ctx)
    assert result.ok
    call = ctx.task_runner.submit.await_args.kwargs
    assert call["goal_prompt"].endswith(ctx.dispatch_input)
    m = WorkerMandate.from_dict(call["mandate"])
    restored = WorkerMandate.from_dict(dict(m.to_dict(), allowed_packs=["web_research"], allow_network=True))
    assert restored.reasoning_only and not restored.allow_network and not restored.allowed_packs
    assert restored.shell_policy == "deny" and not restored.writable_paths
    reg = ToolRegistry([TaskDispatchTool()])
    for mode in ["production", "dry_run"]:
        resolution = resolve_task_capabilities(full_registry=reg, mandate=restored, mode=mode,
                                               pre_assembled_registry=reg)
        assert resolution.auth_source == "reasoning_only"
        assert not resolution.registry.list_tools()
        assert reg.get("task_dispatch")
    for name in ["web_search", "shell_exec", "task_dispatch", "mcp__any__tool"]:
        assert validate_tool_allowed(tool_name=name, arguments={}, mandate=restored)


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    {"packs": ["unknown"]}, {"packs": "dev_ops"}, {"packs": [], "worker_slug": "research_analyst"},
    {"writable_paths": ["/tmp"]}, {"packs": ["web_research"], "include_request": True},
])
async def test_incompatible_capabilities_do_not_start_a_task(options):
    ctx = context()
    result = await TaskDispatchTool().execute({"goal": "核算", **options}, ctx)
    assert not result.ok
    ctx.task_runner.submit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [None, SimpleNamespace(task_id="wrong"),
    SimpleNamespace(task_id="bg_review", source_session_id="other"), RuntimeError("db unavailable")])
async def test_unconfirmed_dispatch_does_not_claim_success(receipt):
    ctx = context()
    ctx.task_runner.get_task.side_effect = [receipt]
    result = await TaskDispatchTool().execute({"goal": "独立核算"}, ctx)
    assert not result.ok and result.metadata["error_kind"] == "dispatch_unconfirmed"
    ctx.task_runner.submit.assert_awaited_once()


@pytest.mark.asyncio
async def test_single_dispatch_ack_uses_receipt_without_second_chat_call():
    ctx = context()
    model = LLMRouter(ctx.config)
    model.complete_with_tools = AsyncMock(return_value=LLMCompletionResult(tool_calls=[
        ToolCallRequest(id="call1", name="task_dispatch", arguments_json=json.dumps(
            {"goal": "核算", "packs": [], "include_request": True}))
    ]))
    delta = AsyncMock()
    out = await ToolExecutor(model).run(messages=[{"role": "user", "content": ctx.dispatch_input}],
        registry=ToolRegistry([TaskDispatchTool()]), ctx=ctx, on_text_delta=delta)
    model.complete_with_tools.assert_awaited_once()
    assert "bg_review" in out.final_text
    delta.assert_awaited_once_with(out.final_text)
    assert len(out.trace_steps) == len(out.usages) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["independent_analysis", "foreground", "unknown", None])
async def test_model_preflight_preserves_input_and_usage(choice):
    from brain.llm_router import LLMUsage

    ctx = context()
    ctx.dispatch_input = "按同口径复核所有渠道。"*15 + "末尾约束：不联网"
    usage = LLMUsage(slot="decision", total_tokens=25)
    ctx.analysis_router = SimpleNamespace(available=True, decide=AsyncMock(
        return_value=({"choice": SimpleNamespace(choice=choice)} if choice else {}, usage, "fast_utility")))
    model = LLMRouter(ctx.config)
    model.complete_with_tools = AsyncMock(return_value=LLMCompletionResult(content="前台处理"))
    result = await ToolExecutor(model).run(messages=[{"role": "user", "content": ctx.dispatch_input}],
        registry=ToolRegistry([TaskDispatchTool()]), ctx=ctx)
    assert sum(x is usage for x in ctx.usage_collector) == 1
    assert ctx.analysis_router.decide.await_args.kwargs["state"] == ctx.dispatch_input
    if choice == "independent_analysis":
        model.complete_with_tools.assert_not_awaited()
        assert ctx.task_runner.submit.await_args.kwargs["goal_prompt"].endswith(ctx.dispatch_input)
        assert "bg_review" in result.final_text
    else:
        ctx.task_runner.submit.assert_not_awaited()
        model.complete_with_tools.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("text,blocked", [("只给总数", False), ("资料"*4000, False), ("只能前台"*100, True)])
async def test_no_auxiliary_request_for_short_partial_or_forbidden(text, blocked):
    from brain.tools.executor import _analysis_preflight
    ctx = context()
    ctx.dispatch_input = text
    ctx.forbid_background_handoff = blocked
    ctx.analysis_router = SimpleNamespace(available=True, decide=AsyncMock())
    assert await _analysis_preflight(ctx, ToolRegistry([TaskDispatchTool()]).to_openai_tools()) is None
    ctx.analysis_router.decide.assert_not_awaited()


@pytest.mark.asyncio
async def test_critic_sees_entire_text_including_corrected_tail():
    from brain.worker_verifier import verify_semantic
    model = LLMRouter(AppConfig())
    model.complete_with_tools = AsyncMock(return_value=LLMCompletionResult(
        content='{"passed":true,"issues":[],"rework_hint":""}'))
    pre = SimpleNamespace(available=True, decide=AsyncMock())
    verdict = await verify_semantic(goal_prompt="复核更正后的样本门槛", acceptance_criteria=["末尾更正"],
        summary="数据"*1800 + "修订为199，撤销停发", artifact_paths=[], router=model,
        profile_name=None, full_text_delivery=True, decision_router=pre)
    assert verdict.passed
    assert "修订为199，撤销停发" in str(model.complete_with_tools.await_args)
    pre.decide.assert_not_awaited()


@pytest.mark.asyncio
async def test_analysis_preflight_respects_plan_mode():
    from brain.tools.executor import _analysis_preflight
    ctx = context()
    ctx.permission_mode = "plan"
    ctx.dispatch_input = "多组数据比较并独立复算。" * 30
    ctx.analysis_router = SimpleNamespace(available=True, decide=AsyncMock())
    assert await _analysis_preflight(ctx, ToolRegistry([TaskDispatchTool()]).to_openai_tools()) is None
    ctx.analysis_router.decide.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["receipt_only", "answer", "unknown", None])
async def test_unavailable_tools_receipt_scope_is_explicit(choice):
    from brain.hub.turns import _receipt_only_request
    from brain.llm_router import LLMUsage

    usage = LLMUsage(slot="decision", total_tokens=20)
    router = SimpleNamespace(available=True, decide=AsyncMock(return_value=(
        {"choice": SimpleNamespace(choice=choice)} if choice else {}, usage, "fast_utility"
    )))
    usages = []
    assert not await _receipt_only_request(router, "上次任务怎么样了？", usages)
    assert not await _receipt_only_request(router, "数据" * 3100, usages)
    router.decide.assert_not_awaited()
    request = "本轮只请告知是否交给后台。" + "样本，" * 160
    assert await _receipt_only_request(router, request, usages) is (choice == "receipt_only")
    assert usages == [usage]
    assert router.decide.await_args.kwargs["state"] == request
