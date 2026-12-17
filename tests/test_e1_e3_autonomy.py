from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from brain.autonomy_flags import (
    clear_captured_model_inputs,
    get_captured_model_inputs,
    handoff_mode,
    prompt_mode,
    record_model_input_snapshot,
    sheet_presentation_mode,
    tool_discovery_mode,
)
from brain.config import AppConfig
from brain.hub.turns import _user_forbids_background_handoff
from brain.llm_router import LLMCompletionResult, LLMUsage
from brain.plugins.kernel import SandboxedPluginTool
from brain.prompts import (
    AUTONOMOUS_SYSTEM_PROMPT,
    BASE_SYSTEM_PROMPT,
    REWRITE_CONTRACT,
    build_turn_system_prompt,
)
from brain.tools import build_default_tool_registry
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.registry import ToolExpandTool, ToolRegistry
from brain.tools.sheet.view_tools import SheetControlViewTool, SheetSaveViewTool
from brain.tools.ui_surface_tool import RenderUISurfaceTool
from brain.wiki.inline_assist import assemble_inline_assist_context, build_inline_assist_registry
from brain.worker import build_router_registry, build_worker_registry


class _DummyReadTool(Tool):
    name = "dummy_read"
    description = "Dummy read-only tool."
    default_risk = "safe"
    read_only = True
    concurrency_safe = True
    parameters_schema = {"type": "object", "properties": {"q": {"type": "string"}}}

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        return ToolResult(ok=True, output=f"read:{arguments.get('q', '')}", summary="read ok")


class _DummyWriteTool(Tool):
    name = "wiki_create_doc"
    description = "Dummy write tool."
    default_risk = "confirm"
    read_only = False
    concurrency_safe = False
    parameters_schema = {"type": "object", "properties": {"title": {"type": "string"}}}

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        return ToolResult(
            ok=True,
            output=f"created:{arguments.get('title', '')}",
            summary=f"created doc {arguments.get('title', '')}",
        )


def test_e1_independent_ab_switches_and_sanitized_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_captured_model_inputs()
    monkeypatch.delenv("QMX_CAPTURE_MODEL_INPUT", raising=False)
    assert record_model_input_snapshot(
        entrypoint="main_turn",
        prompt_version="router:autonomous:quick",
        messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
        visible_tools=["wiki_search"],
        deferred_tools=["sheet_query"],
    ) is None
    assert get_captured_model_inputs() == []

    monkeypatch.setenv("QMX_E_TOOL_DISCOVERY", "legacy")
    monkeypatch.setenv("QMX_E_PROMPT_MODE", "autonomous")
    monkeypatch.setenv("QMX_E_HANDOFF_MODE", "legacy")
    monkeypatch.setenv("QMX_E_SHEET_PRESENTATION", "autonomous")
    assert tool_discovery_mode() == "legacy"
    assert prompt_mode() == "autonomous"
    assert handoff_mode() == "legacy"
    assert sheet_presentation_mode() == "autonomous"

    monkeypatch.setenv("QMX_CAPTURE_MODEL_INPUT", "1")
    snap = record_model_input_snapshot(
        entrypoint="sheet_inline",
        prompt_version="sheet_inline:autonomous",
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "secret prose"}],
        visible_tools=["sheet_query"],
        deferred_tools=["wiki_read"],
        budget={"use_tools": True},
        metadata={"surface_kind": "sheet"},
    )
    assert snap is not None
    captured = get_captured_model_inputs()
    assert len(captured) == 1
    assert captured[0]["entrypoint"] == "sheet_inline"
    assert captured[0]["message_roles"] == ["system", "user"]
    assert "secret prose" not in str(captured[0])
    clear_captured_model_inputs()


@pytest.mark.asyncio
async def test_e2_1_scoped_tool_expand_isolates_root_and_concurrent_sessions() -> None:
    cfg = AppConfig()
    root = build_default_tool_registry(cfg)
    root.set_deferred("sheet_query", True)

    session_a = build_router_registry(root, bucket="live_sheet")
    session_b = build_router_registry(root, bucket="live_sheet")
    inline = build_inline_assist_registry(root)

    assert root.is_deferred("sheet_query") is True
    assert session_a.is_deferred("sheet_query") is True
    assert session_b.is_deferred("sheet_query") is True
    assert inline.is_deferred("sheet_query") is True

    expand_tool = session_a.get("tool_expand")
    assert isinstance(expand_tool, ToolExpandTool)
    ctx = ToolExecutionContext(turn_id="t1", session_id="s1", config=cfg)
    res = await expand_tool.execute({"tool_names": ["sheet_query", "nonexistent_tool"]}, ctx)

    assert res.ok is True
    assert res.metadata["expanded"] == ["sheet_query"]
    assert res.metadata["unknown"] == ["nonexistent_tool"]
    assert session_a.is_deferred("sheet_query") is False
    # Root, concurrent session B, and inline registry remain isolated.
    assert root.is_deferred("sheet_query") is True
    assert session_b.is_deferred("sheet_query") is True
    assert inline.is_deferred("sheet_query") is True


@pytest.mark.asyncio
async def test_e2_4_disabled_plugin_cannot_be_expanded_or_executed_via_stale_adapter() -> None:
    cfg = AppConfig()
    called = False

    class _FakeBridge:
        async def call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal called
            called = True
            return {"ok": True, "output": "should not run"}

    runtime = SimpleNamespace(
        plugin_id="file_search",
        enabled=True,
        status="active",
        config_epoch=1,
        generation=SimpleNamespace(digest="abc"),
        permissions={"read": ["$WORKSPACE/reports"]},
    )
    spec = SimpleNamespace(
        name="search",
        description="Search files",
        parameters_schema={"type": "object", "properties": {}},
        default_risk="safe",
        read_only=True,
        concurrency_safe=True,
        effect="read",
        output_schema=None,
        card_template=None,
        validate_input=lambda args: None,
        validate_structured_output=lambda val: val,
    )
    adapter = SandboxedPluginTool(runtime, spec, _FakeBridge())
    reg = ToolRegistry()
    reg.register(adapter, deferred=True)
    reg.register(ToolExpandTool(reg))

    # Disable plugin mid-session
    runtime.enabled = False
    runtime.status = "disabled"

    ctx = ToolExecutionContext(turn_id="t2", session_id="s2", config=cfg)
    expand_res = await reg.get("tool_expand").execute({"tool_names": [adapter.name]}, ctx)
    assert expand_res.ok is False
    assert expand_res.metadata.get("error_kind") == "unauthorized"
    assert reg.is_deferred(adapter.name) is True

    # Stale adapter execution also fails closed with zero side effects
    exec_res = await adapter.execute({}, ctx)
    assert exec_res.ok is False
    assert exec_res.status == "unauthorized"
    assert called is False


def test_e2_2_on_demand_overflow_keeps_initial_schema_lean(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AppConfig()
    full = build_default_tool_registry(cfg)

    monkeypatch.setenv("QMX_E_TOOL_DISCOVERY", "autonomous")
    base_quick = build_router_registry(full, bucket="quick")
    auto_quick = build_router_registry(full, bucket="quick", include_deferred_overflow=True)

    # Initial active OpenAI schema stays identical (no schema bloat)
    assert len(auto_quick.to_openai_tools()) == len(base_quick.to_openai_tools())
    # Overflow authorized tools (e.g. sheet_query) are deferred & discoverable
    deferred_names = {t.name for t in auto_quick.list_deferred_tools()}
    assert "sheet_query" in deferred_names
    assert "sheet_query" in auto_quick.deferred_catalog_prompt()

    # Legacy switch restores strict bucket-only cut
    monkeypatch.setenv("QMX_E_TOOL_DISCOVERY", "legacy")
    legacy_quick = build_router_registry(full, bucket="quick", include_deferred_overflow=True)
    assert legacy_quick.get("sheet_query") is None


@pytest.mark.asyncio
async def test_e2_3_sheet_inline_assist_keeps_cross_surface_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AppConfig()
    cfg.tools.enabled = True
    full = build_default_tool_registry(cfg)

    class _FakeLLM:
        async def complete_with_tools(self, *args, **kwargs):
            return LLMCompletionResult(content="ok")

    hub = SimpleNamespace(
        config=cfg,
        tool_registry=full,
        tool_executor=object(),
        llm_router=_FakeLLM(),
        router_include_mcp=False,
        router_extra_tool_names=set(),
        memory_backend=None,
        memory_retriever=None,
        skill_manager=None,
        context_builder=None,
        context_store=None,
    )
    profile = SimpleNamespace(
        provider="openai",
        provider_id="openai",
        name="test",
        model="gpt-4o",
        base_url="",
        supports_vision=False,
    )

    monkeypatch.setenv("QMX_E_TOOL_DISCOVERY", "autonomous")
    bundle = await assemble_inline_assist_context(
        hub=hub,
        wiki_store=None,
        config=cfg,
        profile=profile,
        surface_kind="sheet",
        doc_path="region.qtable.json",
        doc_title="区域回款",
        markdown="",
        selected_text="",
        preset="custom",
        history=[],
        instruction="只看华东地区的数据，结合上个月的周报，帮我分析一下为什么增长放缓。",
        force_tools=True,
    )
    assert bundle.registry is not None
    names = {t.name for t in bundle.registry.list_tools()}
    assert {"sheet_control_view", "sheet_query", "wiki_search", "wiki_read"}.issubset(names)

    monkeypatch.setenv("QMX_E_TOOL_DISCOVERY", "legacy")
    legacy_bundle = await assemble_inline_assist_context(
        hub=hub,
        wiki_store=None,
        config=cfg,
        profile=profile,
        surface_kind="sheet",
        doc_path="region.qtable.json",
        doc_title="区域回款",
        markdown="",
        selected_text="",
        preset="custom",
        history=[],
        instruction="只看华东地区的数据，结合上个月的周报，帮我分析一下为什么增长放缓。",
        force_tools=True,
    )
    assert legacy_bundle.registry is not None
    legacy_names = {t.name for t in legacy_bundle.registry.list_tools()}
    assert legacy_names == {"sheet_control_view", "sheet_query", "sheet_read"}


def test_e2_4_worker_registry_preserves_deferred_flags() -> None:
    cfg = AppConfig()
    full = build_default_tool_registry(cfg)
    full.set_deferred("wiki_read", True)
    worker_reg = build_worker_registry(full, ["web_research"])
    if worker_reg.get("wiki_read") is not None:
        assert worker_reg.is_deferred("wiki_read") is True


def test_e3_1_and_e3_2_lean_prompts_and_capability_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QMX_E_PROMPT_MODE", "autonomous")
    p_auto = build_turn_system_prompt("default")
    assert p_auto == AUTONOMOUS_SYSTEM_PROMPT
    assert len(p_auto) < len(BASE_SYSTEM_PROMPT)

    p_rewrite = build_turn_system_prompt("rewrite", "需要改写的原文")
    assert REWRITE_CONTRACT in p_rewrite

    monkeypatch.setenv("QMX_E_PROMPT_MODE", "legacy")
    assert build_turn_system_prompt("default") == BASE_SYSTEM_PROMPT

    # Capability-focused tool descriptions without mandatory keyword triggers
    assert "必须直接调用" not in SheetControlViewTool.description
    assert "用户说“试一下浏览器" not in TaskDispatchTool.description
    assert "不会修改磁盘文件" in SheetControlViewTool.description
    assert "写入表格的 views 配置" in SheetSaveViewTool.description
    assert "fallback_markdown" in RenderUISurfaceTool.description


@pytest.mark.asyncio
async def test_e3_3_and_e3_4_budget_handoff_allows_3_reads_and_preserves_write_receipts() -> None:
    assert _user_forbids_background_handoff("请帮我查一下，不要转后台") is True
    assert _user_forbids_background_handoff("帮我整理华东回款") is False

    cfg = AppConfig()
    reg = ToolRegistry()
    reg.register(_DummyReadTool())
    reg.register(_DummyWriteTool())

    def _mk_call(cid: str, name: str, args: Dict[str, Any]):
        import json as _json

        return SimpleNamespace(
            id=cid,
            name=name,
            arguments_json=_json.dumps(args, ensure_ascii=False),
            thought_signature=None,
            parsed_arguments=lambda _a=args: dict(_a),
        )

    # 1. Three read-only calls finish in foreground under escalate_after_steps=5, escalate_budget_mode=True
    class _ThreeReadRouter:
        def __init__(self) -> None:
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.calls += 1
            if self.calls <= 3:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[_mk_call(f"c{self.calls}", "dummy_read", {"q": str(self.calls)})],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                )
            return LLMCompletionResult(
                content="三次只读查询均在前台完成。",
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    executor = ToolExecutor(_ThreeReadRouter())
    ctx = ToolExecutionContext(turn_id="t3", session_id="s3", config=cfg)
    res = await executor.run(
        messages=[{"role": "user", "content": "查三份资料"}],
        registry=reg,
        ctx=ctx,
        escalate_after_steps=5,
        escalate_budget_mode=True,
    )
    assert res.stopped_reason == "completed"
    assert len(res.trace_steps) == 3

    # 2. When budget IS exceeded after a write + read, escalation_context preserves write receipt
    class _WriteThenEscalateRouter:
        def __init__(self) -> None:
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.calls += 1
            if self.calls == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[_mk_call("w1", "wiki_create_doc", {"title": "临时周报"})],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                )
            return LLMCompletionResult(
                content="",
                tool_calls=[_mk_call(f"r{self.calls}", "dummy_read", {"q": "more"})],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    executor2 = ToolExecutor(_WriteThenEscalateRouter())
    ctx2 = ToolExecutionContext(
        turn_id="t4",
        session_id="s4",
        config=cfg,
        permission_mode="full",
    )
    res2 = await executor2.run(
        messages=[{"role": "user", "content": "先建草稿再深查"}],
        registry=reg,
        ctx=ctx2,
        escalate_after_steps=2,
        escalate_budget_mode=True,
    )
    assert res2.stopped_reason == "escalated"
    assert "已完成写入回执" in res2.escalation_context
    assert "wiki_create_doc" in res2.escalation_context
    assert "待继续步骤与剩余预算" in res2.escalation_context
