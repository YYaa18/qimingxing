from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import pytest

from brain.config import (
    AppConfig,
    ProfileConfig,
    SlotRouteConfig,
)
from brain.config_models import ProviderConfig
from brain.llm_router import (
    LLMCompletionResult,
    LLMRouter,
    LLMUsage,
    ToolCallRequest,
)
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.skills.profile_merge import ProfileProjection
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate
from brain.worker_stages.capabilities import (
    RUNTIME_CONTROL_TOOLS,
    build_skill_usage_summary,
    format_capability_notice,
    resolve_task_capabilities,
)
from brain.workers.dry_run import build_spec_tool_registry, run_worker_dry_run
from brain.workers.spec import (
    BUILTIN_WORKERS,
    WorkerIdentitySpec,
    WorkerMandateSpec,
    WorkerModelSpec,
    WorkerSpec,
    WorkerToolsSpec,
)


class _DummyTool(Tool):
    parameters_schema = {
        "type": "object",
        "properties": {"arg": {"type": "string"}},
    }
    default_risk = "safe"

    def __init__(
        self,
        name: str,
        *,
        plugin_id: Optional[str] = None,
        on_call: Optional[Callable[[Dict[str, Any], ToolExecutionContext], ToolResult]] = None,
    ) -> None:
        self.name = name
        self.description = f"Dummy tool {name}"
        if plugin_id is not None:
            self.plugin_id = plugin_id
        self._on_call = on_call
        self.calls: List[Dict[str, Any]] = []

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        self.calls.append(dict(arguments))
        if self._on_call is not None:
            return self._on_call(arguments, ctx)
        return ToolResult(ok=True, output=f"ok:{self.name}", summary=f"{self.name} ok", status="ok")


class _ScriptedRouter(LLMRouter):
    def __init__(
        self,
        config: AppConfig,
        handler: Callable[[List[Dict[str, Any]], List[Dict[str, Any]], Optional[str], int], LLMCompletionResult],
    ) -> None:
        super().__init__(config)
        self._handler = handler
        self.calls: List[Dict[str, Any]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        idx = len(self.calls) + 1
        tool_names = sorted(
            str((t.get("function") or {}).get("name") or "")
            for t in (tools or [])
            if isinstance(t, dict)
        )
        self.calls.append(
            {
                "call": idx,
                "profile_name": profile_name,
                "tool_names": tool_names,
                "messages": list(messages),
            }
        )
        return self._handler(messages, tools, profile_name, idx)


def _w5_config(tmp_path: Path, *, critic_enabled: bool = False) -> AppConfig:
    cfg = AppConfig(
        default_profile="default_prof",
        profiles={
            "default_prof": ProfileConfig(
                name="default_prof",
                label="Default",
                provider="openai_compatible",
                provider_id="p1",
                model="test-worker",
                api_key="sk-test-secret-xyz",
                base_url="http://127.0.0.1:9999/v1",
            )
        },
        providers={
            "p1": ProviderConfig(
                name="p1",
                label="Test",
                protocol="openai_compatible",
                base_url="http://127.0.0.1:9999/v1",
                api_key="sk-test-secret-xyz",
                auth_required=False,
                models=["test-worker"],
            )
        },
        has_explicit_routing=True,
    )
    cfg.model_routing.worker = SlotRouteConfig("p1", "test-worker")
    cfg.model_routing.chat = SlotRouteConfig("p1", "test-worker")
    cfg.model_routing.worker_critic = SlotRouteConfig("p1", "test-worker")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = critic_enabled
    cfg.background_tasks.watchdog_enabled = False
    cfg.memory.sqlite_path = str(tmp_path / "w5.db")
    cfg.memory.extraction.enabled = False
    cfg.tools.telemetry.enabled = False
    cfg.wiki.enabled = False
    return cfg


def _build_rich_full_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for name in (
        "ask_user",
        "web_search",
        "web_fetch",
        "file_read",
        "file_write",
        "file_edit",
        "doc_generate",
        "sheet_generate",
        "shell_exec",
        "python_sandbox",
        "browser_navigate",
        "browser_open",
        "wiki_search",
        "skill_discover",
        "skill_load",
        "macos_mail_search",
        "macos_calendar_list",
        "live_doc_edit",
        "bg_task_submit",
        "task_dispatch",
        "screen_understand",
    ):
        reg.register(_DummyTool(name))
    for i in range(8):
        reg.register(_DummyTool(f"mcp__crm__op{i}"))
    for i in range(6):
        reg.register(_DummyTool(f"plug_a__op{i}", plugin_id="plug_a"))
    reg.register(_DummyTool("plug_b__run", plugin_id="plug_b"))
    return reg


# ---------------------------------------------------------------------------
# K01: Explicit empty, all-invalid, mixed, duplicate, legacy low-level, ambiguous upstream
# ---------------------------------------------------------------------------
def test_k01_pack_authorization_sources_and_no_fallback_escalation() -> None:
    full = _build_rich_full_registry()

    # 1) Explicit empty packs (strict / router_dispatch) -> ZERO business tools (only ask_user)
    c_empty = resolve_task_capabilities(
        full_registry=full,
        mandate=WorkerMandate(origin="router_dispatch", allowed_packs=[]),
        raw_mandate={"origin": "router_dispatch", "allowed_packs": []},
        mode="production",
    )
    assert c_empty.auth_source == "explicit_empty"
    assert sorted(t.name for t in c_empty.registry.list_tools()) == ["ask_user"]

    # 2) All invalid packs (unknown, bare mcp:, bare plugin:, unknown plugin) -> ZERO business tools!
    c_invalid = resolve_task_capabilities(
        full_registry=full,
        mandate=WorkerMandate(allowed_packs=["no_such_pack", "mcp:", "plugin:", "plugin:ghost"]),
        mode="production",
    )
    assert c_invalid.auth_source == "all_invalid_packs"
    assert sorted(t.name for t in c_invalid.registry.list_tools()) == ["ask_user"]
    assert {p["reason"] for p in c_invalid.invalid_packs} == {
        "unknown_pack",
        "empty_mcp_server",
        "empty_plugin_id",
        "unknown_or_unloaded_plugin",
    }

    # 3) Mixed valid + invalid + duplicate -> keeps ONLY valid packs, deduplicated
    c_mixed = resolve_task_capabilities(
        full_registry=full,
        mandate=WorkerMandate(allowed_packs=["web_research", "web_research", "bogus_pack"]),
        mode="production",
    )
    assert c_mixed.auth_source == "mixed_packs"
    assert c_mixed.valid_packs == ["web_research"]
    assert len(c_mixed.invalid_packs) == 1
    assert c_mixed.registry.get("web_search") is not None
    assert c_mixed.registry.get("shell_exec") is None

    # 4) Legacy low-level submit (no allowed_packs key, not strict, no spec/profile) -> compat labeled
    c_legacy = resolve_task_capabilities(
        full_registry=full,
        mandate=WorkerMandate(allowed_packs=[]),
        raw_mandate={},
        mode="production",
        strict_packs=False,
    )
    assert c_legacy.auth_source == "legacy_low_level_compat"
    assert c_legacy.registry.get("bg_task_submit") is None
    assert c_legacy.registry.get("web_search") is not None

    # 5) Upstream router_dispatch normalized to ["web_research"] without pack_source -> flagged ambiguous
    c_amb = resolve_task_capabilities(
        full_registry=full,
        mandate=WorkerMandate(origin="router_dispatch", allowed_packs=["web_research"]),
        raw_mandate={"origin": "router_dispatch", "allowed_packs": ["web_research"]},
        mode="production",
    )
    assert c_amb.upstream_origin_ambiguous is True


# ---------------------------------------------------------------------------
# K02: Disable beats enable, enable cannot escalate, frozen Spec cannot expand
# ---------------------------------------------------------------------------
def test_k02_disable_wins_enable_cannot_escalate_and_frozen_spec() -> None:
    full = _build_rich_full_registry()
    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="narrow_worker", name="Narrow"),
        tools=WorkerToolsSpec(
            allowed_packs=["web_research"],
            enable_tools=["shell_exec", "web_search"],  # shell_exec is outside web_research!
            disable_tools=["web_fetch"],
            disable_plugins=["plug_a"],
        ),
        mandate=WorkerMandateSpec(shell_policy="deny"),
    )
    prof = ProfileProjection(
        profile_id="p_narrow",
        mandate=spec.to_worker_mandate(),
        disabled_tools=["web_search"],  # conflicts with spec.enable_tools=["web_search"] -> disable wins!
    )
    cap = resolve_task_capabilities(
        full_registry=full,
        mandate=spec.to_worker_mandate(),
        worker_spec=spec,
        profile_projection=prof,
        mode="production",
        strict_packs=True,
    )
    assert cap.registry.get("shell_exec") is None
    assert cap.registry.get("web_fetch") is None
    assert cap.registry.get("web_search") is None  # disable wins over enable!
    assert any(
        m["tool"] == "shell_exec" and m["reason"] == "blocked_by_authorization_ceiling"
        for m in cap.missing_tools
    )
    # Dry-run build_spec_tool_registry must ALSO block shell_exec escalation!
    dry_reg = build_spec_tool_registry(full, spec)
    assert dry_reg.get("shell_exec") is None
    assert dry_reg.get("web_fetch") is None


# ---------------------------------------------------------------------------
# K03: Four built-in Workers (doc_secretary, sheet_architect, code_craftsman, browser_scout)
#      dual-mode (Dry-Run vs Production) tool comparison + sandbox isolation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slug",
    ["doc_secretary", "sheet_architect", "code_craftsman", "browser_scout"],
)
async def test_k03_four_builtin_workers_dry_run_and_production_parity(
    slug: str, tmp_path: Path
) -> None:
    spec = BUILTIN_WORKERS[slug]
    full = _build_rich_full_registry()
    mandate = spec.to_worker_mandate(
        origin="explicit_user",
        extra_writable_paths=[str(tmp_path)],
    )

    prod_cap = resolve_task_capabilities(
        full_registry=full,
        mandate=mandate,
        worker_spec=spec,
        mode="production",
        strict_packs=True,
    )
    dry_cap = resolve_task_capabilities(
        full_registry=full,
        mandate=spec.to_worker_mandate(origin="dry_run", extra_writable_paths=[str(tmp_path)]),
        worker_spec=spec,
        mode="dry_run",
        strict_packs=True,
    )

    # Business tools (excluding runtime control tools) MUST match 100% between production & dry_run!
    prod_biz = {t.name for t in prod_cap.registry.list_tools()} - set(RUNTIME_CONTROL_TOOLS)
    dry_biz = {t.name for t in dry_cap.registry.list_tools()} - set(RUNTIME_CONTROL_TOOLS)
    assert prod_biz == dry_biz, f"Business tool drift for {slug}: prod={prod_biz} dry={dry_biz}"

    # Verify dry_run executes inside isolated sandbox and never writes outside
    cfg = _w5_config(tmp_path)
    router = _ScriptedRouter(
        cfg,
        handler=lambda msgs, tools, prof, idx: LLMCompletionResult(
            content=f"{slug} dry run done",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.01),
        ),
    )
    report = await run_worker_dry_run(
        spec=spec,
        test_prompt=f"测试 {slug}",
        llm_router=router,
        full_registry=full,
        config=cfg,
        max_steps=2,
        timeout_sec=15.0,
    )
    assert report.ok is True
    assert (set(report.resolved_tools) - set(RUNTIME_CONTROL_TOOLS)) == prod_biz


# ---------------------------------------------------------------------------
# K04: Deferred tools (MCP / Plugin), disable_plugins, no cross-plugin restore
# ---------------------------------------------------------------------------
def test_k04_deferred_mcp_plugin_and_disabled_plugin_cannot_be_restored() -> None:
    full = _build_rich_full_registry()
    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="plug_worker", name="Plug"),
        tools=WorkerToolsSpec(
            allowed_packs=["web_research"],
            plugins=["plug_a", "plug_b"],
            mcp_servers=["crm"],
            disable_plugins=["plug_b"],
        ),
    )
    cap = resolve_task_capabilities(
        full_registry=full,
        mandate=spec.to_worker_mandate(),
        worker_spec=spec,
        mode="production",
        strict_packs=True,
    )
    assert "plug_a__op0" in cap.deferred_tools
    assert "mcp__crm__op0" in cap.deferred_tools
    assert cap.registry.get("plug_b__run") is None
    assert any(d["tool"] == "plug_b__run" for d in cap.disabled_tools)
    # Expanding plug_a__op0 only changes visibility for plug_a__op0, cannot resurrect plug_b__run
    cap.registry.expand_tools(["plug_a__op0", "plug_b__run"])
    assert cap.registry.get("plug_a__op0") is not None
    assert not cap.registry.is_deferred("plug_a__op0")
    assert cap.registry.get("plug_b__run") is None


# ---------------------------------------------------------------------------
# K05: Network disabled, shell denied, missing host/surface callbacks reported accurately
# ---------------------------------------------------------------------------
def test_k05_runtime_restrictions_network_shell_and_missing_callbacks() -> None:
    full = _build_rich_full_registry()
    mandate = WorkerMandate(
        allowed_packs=["web_research", "macos_office", "dev_ops"],
        allow_network=False,
        shell_policy="deny",
        writable_paths=[],
    )
    cap = resolve_task_capabilities(
        full_registry=full,
        mandate=mandate,
        mode="production",
        strict_packs=True,
        has_host_callback=False,
        has_surface_callback=False,
        has_approval_callback=False,
        has_ask_user_callback=False,
    )
    assert cap.registry.get("shell_exec") is None
    reasons = {(r["tool"], r["reason"]) for r in cap.restricted_tools}
    assert ("web_search", "network_disabled") in reasons
    assert ("macos_mail_search", "host_callback_unavailable") in reasons
    assert ("ask_user", "ask_user_unavailable") in reasons
    notice = format_capability_notice(cap, has_ask_user=False)
    assert "network_disabled" in notice
    assert "host_callback_unavailable" in notice
    assert "无交互追问通道" in notice


# ---------------------------------------------------------------------------
# K06: F3 skill lifecycle telemetry separates candidates, explicit, discover, load, post-load use
# ---------------------------------------------------------------------------
def test_k06_f3_skill_lifecycle_separates_stages_without_leaking_bodies() -> None:
    steps = [
        SimpleNamespace(tool_name="skill_discover", status="ok"),
        SimpleNamespace(tool_name="skill_load", status="ok"),
        SimpleNamespace(tool_name="doc_generate", status="ok"),
    ]
    summary = build_skill_usage_summary(
        injected_skill_ids=["local_s1"],
        injected_external_ids=["ext_s2"],
        injected_client_ids=["client_s3"],
        candidate_tokens=120,
        trace_steps=steps,
        catalog_available=True,
    )
    assert summary["candidates_surfaced"] is True
    assert summary["explicit_injected_count"] == 3
    assert summary["discovered_ok_count"] == 1
    assert summary["loaded_ok_count"] == 1
    assert summary["post_load_tools"] == ["doc_generate"]
    assert summary["adoption_status"] == "observed_tool_after_load"

    # When loaded but no tool used afterward -> adoption_status is explicitly unknown
    summary_unknown = build_skill_usage_summary(
        trace_steps=[SimpleNamespace(tool_name="skill_load", status="ok")],
        catalog_available=True,
    )
    assert summary_unknown["adoption_status"] == "loaded_adoption_unknown"


# ---------------------------------------------------------------------------
# K07: Missing preferred capability -> model chooses authorized alternative path in real runner
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_k07_model_selects_authorized_alternative_when_preferred_capability_missing(
    tmp_path: Path,
) -> None:
    cfg = _w5_config(tmp_path, critic_enabled=False)
    out_file = tmp_path / "alt_result.txt"
    full = ToolRegistry()
    full.register(_DummyTool("shell_exec"))
    full.register(
        _DummyTool(
            "python_sandbox",
            on_call=lambda args, ctx: (
                out_file.write_text("alt_content", encoding="utf-8"),
                ToolResult(ok=True, output=f"wrote {out_file}", summary=f"wrote {out_file.name}", status="ok"),
            )[1],
        )
    )
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    def _handler(msgs, tools, prof, idx):
        t_names = [(t.get("function") or {}).get("name") for t in tools]
        assert "shell_exec" not in t_names
        assert "python_sandbox" in t_names
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="fw1", name="python_sandbox", arguments_json=json.dumps({"arg": str(out_file)}))],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content=f"shell_exec 不可用，已使用 python_sandbox 落盘 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, handler=_handler)
    runner = BackgroundTaskRunner(backend, router, cfg, full, artifact_dir=tmp_path / "artifacts")
    rec = BackgroundTaskRecord(
        task_id="w5_k07_alt",
        title="K07 替代路径",
        goal_prompt=f"将结果写入 `{out_file}`",
        source_session_id="s_w5",
        worker_session_id="w_w5",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["dev_ops"],
            "shell_policy": "deny",
            "writable_paths": [str(tmp_path)],
            "max_steps": 5,
            "max_cost_cny": 1.0,
        },
        checkpoint={},
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task("w5_k07_alt")
        assert final is not None
        assert out_file.read_text(encoding="utf-8") == "alt_content"
        cap_snap = final.checkpoint["worker_capabilities_v1"]
        assert "shell_exec" not in cap_snap["active_tools"]
        assert any(d["tool"] == "shell_exec" for d in cap_snap["disabled_tools"])
        assert "sk-test-secret-xyz" not in json.dumps(cap_snap, ensure_ascii=False)
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# K08: Concurrent tasks with different authorizations stay isolated; full_registry untouched
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_k08_concurrent_tasks_isolated_and_full_registry_unmutated(
    tmp_path: Path,
) -> None:
    cfg = _w5_config(tmp_path, critic_enabled=False)
    full = _build_rich_full_registry()
    before_full = sorted(t.name for t in full.list_tools())
    before_deferred = {t.name: full.is_deferred(t.name) for t in full.list_tools()}

    seen_tools_by_task: Dict[str, List[str]] = {}

    def _make_router(tid: str) -> _ScriptedRouter:
        def _handler(msgs, tools, prof, idx):
            seen_tools_by_task[tid] = sorted(
                str((t.get("function") or {}).get("name") or "") for t in tools
            )
            return LLMCompletionResult(
                content=f"done {tid}",
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.01),
            )
        return _ScriptedRouter(cfg, handler=_handler)

    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    r1 = BackgroundTaskRunner(backend, _make_router("t_web"), cfg, full, artifact_dir=tmp_path / "a1")
    r2 = BackgroundTaskRunner(backend, _make_router("t_empty"), cfg, full, artifact_dir=tmp_path / "a2")

    rec1 = BackgroundTaskRecord(
        task_id="t_web",
        title="Web task",
        goal_prompt="web task",
        source_session_id="s1",
        worker_session_id="w1",
        mandate={"origin": "explicit_user", "allowed_packs": ["web_research"], "max_steps": 4, "max_cost_cny": 1.0},
        checkpoint={},
    )
    rec2 = BackgroundTaskRecord(
        task_id="t_empty",
        title="Empty task",
        goal_prompt="empty task",
        source_session_id="s2",
        worker_session_id="w2",
        mandate={"origin": "router_dispatch", "allowed_packs": [], "max_steps": 4, "max_cost_cny": 1.0},
        checkpoint={},
    )
    await backend.add_background_task(rec1)
    await backend.add_background_task(rec2)
    try:
        await asyncio.gather(
            r1._run_task(rec1, asyncio.Event()),
            r2._run_task(rec2, asyncio.Event()),
        )
        assert "web_search" in seen_tools_by_task["t_web"]
        assert "web_search" not in seen_tools_by_task["t_empty"]
        assert "shell_exec" not in seen_tools_by_task["t_web"]
        assert "shell_exec" not in seen_tools_by_task["t_empty"]
        # Global full_registry is 100% untouched!
        assert sorted(t.name for t in full.list_tools()) == before_full
        assert {t.name: full.is_deferred(t.name) for t in full.list_tools()} == before_deferred
    finally:
        await r1.shutdown()
        await r2.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R1 P0-1: Dry-Run write authorization is strictly confined to isolated sandbox
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r1_p0_1_dry_run_blocks_production_allowed_paths_and_allows_sandbox(
    tmp_path: Path,
) -> None:
    cfg = _w5_config(tmp_path)
    full = _build_rich_full_registry()
    spec = BUILTIN_WORKERS["code_craftsman"].model_copy(deep=True)
    prod_dir = tmp_path / "production_out"
    prod_dir.mkdir()
    spec.mandate.allowed_paths = [str(prod_dir)]

    fake_writer = _DummyTool("doc_generate")
    full.register(fake_writer)

    # Attempt to write into spec's original production allowed_paths -> MUST be blocked!
    router = _ScriptedRouter(
        cfg,
        handler=lambda msgs, tools, prof, idx: LLMCompletionResult(
            content="" if idx == 1 else "完成",
            tool_calls=(
                [
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(prod_dir / "leak.docx"), "content": "x"}),
                    )
                ]
                if idx == 1
                else []
            ),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.01),
        ),
    )
    report = await run_worker_dry_run(
        spec=spec,
        test_prompt="写入测试文档",
        llm_router=router,
        full_registry=full,
        config=cfg,
        max_steps=2,
        timeout_sec=15.0,
    )
    assert len(fake_writer.calls) == 0
    assert report.tool_trace and report.tool_trace[0]["status"] == "blocked"
    # Frozen spec itself must NOT be mutated
    assert spec.mandate.allowed_paths == [str(prod_dir)]


# ---------------------------------------------------------------------------
# R1 P1-2: Capability snapshot active_tools matches real visible model schema under surface_write_policy
# ---------------------------------------------------------------------------
def test_r1_p1_2_capability_snapshot_separates_registered_active_and_surface_restricted() -> None:
    full = _build_rich_full_registry()
    spec = BUILTIN_WORKERS["doc_secretary"]
    cap = resolve_task_capabilities(
        full_registry=full,
        mandate=spec.to_worker_mandate(),
        worker_spec=spec,
        mode="production",
        strict_packs=True,
    )
    snap = cap.to_snapshot()
    restricted_pairs = {(r["tool"], r["reason"]) for r in snap["restricted_tools"]}
    # doc_secretary uses surface_write_policy="propose_diff" -> persistent write tools restricted & not active
    assert "doc_generate" in snap["registered_tools"]
    assert "doc_generate" not in snap["active_tools"]
    assert ("doc_generate", "surface_write_policy:propose_diff") in restricted_pairs
    assert "python_sandbox" not in snap["active_tools"]
    assert ("python_sandbox", "surface_write_policy:propose_diff") in restricted_pairs


# ---------------------------------------------------------------------------
# R1 P1-3: F3 candidates_surfaced reflects real surfaced section marker vs off/absent
# ---------------------------------------------------------------------------
def test_r1_p1_3_skill_candidates_surfaced_marker_vs_absent() -> None:
    surfaced = build_skill_usage_summary(
        context_text="【本机可选专业技能候选（按需读取，可组合也可跳过）】\n- `compat:demo` (local): 发票核对",
        catalog_available=True,
    )
    assert surfaced["candidates_surfaced"] is True
    assert surfaced["candidates_metadata_source"] == "context_section_entries"

    header_only = build_skill_usage_summary(
        context_text="【本机可选专业技能候选（按需读取，可组合也可跳过）】",
        catalog_available=True,
    )
    assert header_only["candidates_surfaced"] is None
    assert header_only["candidates_metadata_source"] == "header_only_unconfirmed"

    unavailable = build_skill_usage_summary(
        context_text="【本机可选专业技能候选（按需读取，可组合也可跳过）】\n- `compat:demo` (local): 发票核对",
        catalog_available=False,
    )
    assert unavailable["candidates_surfaced"] is False
    assert unavailable["candidates_metadata_source"] == "catalog_unavailable"

    absent = build_skill_usage_summary(
        context_text="普通上下文，无候选区块",
        catalog_available=True,
    )
    assert absent["candidates_surfaced"] is False
    assert absent["candidates_metadata_source"] == "not_surfaced"
