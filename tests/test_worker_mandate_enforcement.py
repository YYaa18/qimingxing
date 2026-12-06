from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory.models import BackgroundTaskRecord
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tickets.models import TicketMandate
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor, network_restricted_router
from brain.tools.registry import ToolRegistry
from brain.tools.shell_tool import ShellTool
from brain.worker import WorkerMandate, validate_tool_allowed
from brain.worker_runner import WorkerRunMixin
from brain.workers import (
    WorkerIdentitySpec,
    WorkerMandateSpec,
    WorkerModelSpec,
    WorkerSpec,
    WorkerToolsSpec,
)


class _EchoTool(Tool):
    name = "echo"
    description = "test"
    default_risk = "safe"
    parameters_schema = {"type": "object", "properties": {}}

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls += 1
        return ToolResult(ok=True, output="echo", summary="echo", status="ok")


class _Router:
    def __init__(
        self,
        responses: Optional[List[LLMCompletionResult]] = None,
        *,
        provider: str = "mock",
    ) -> None:
        self.responses = list(responses or [LLMCompletionResult(content="done")])
        self.calls = 0
        self.schemas: List[List[Dict[str, Any]]] = []
        self.provider = provider

    def get_profile(self, _name: Optional[str] = None) -> Any:
        return SimpleNamespace(
            provider=self.provider,
            provider_id="mock" if self.provider == "mock" else "openai",
            base_url="" if self.provider == "mock" else "https://example.invalid/v1",
            protocol="mock" if self.provider == "mock" else "openai_compatible",
        )

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        **kwargs: Any,
    ) -> LLMCompletionResult:
        self.calls += 1
        self.schemas.append(tools)
        return self.responses[min(self.calls - 1, len(self.responses) - 1)]


def _call(name: str, arguments: Optional[Dict[str, Any]] = None) -> LLMCompletionResult:
    return LLMCompletionResult(
        content="",
        tool_calls=[ToolCallRequest(id=f"call_{name}", name=name, arguments_json=json.dumps(arguments or {}))],
    )


def _ctx(router: Any, mandate: WorkerMandate, *, tools: Optional[set[str]] = None) -> ToolExecutionContext:
    return ToolExecutionContext(
        turn_id="t",
        session_id="s",
        config=AppConfig(),
        llm_router=router,
        worker_mandate=mandate,
        allowed_tools=tools,
    )


def test_worker_spec_ticket_runtime_mandate_round_trip_preserves_policy() -> None:
    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="strict", name="Strict"),
        model=WorkerModelSpec(max_reworks=0, max_cost_cny=0.0),
        mandate=WorkerMandateSpec(
            allow_network=False,
            shell_policy="safe_only",
            surface_write_policy="read_only",
        ),
    )
    runtime = spec.to_worker_mandate()
    ticket = spec.to_ticket_mandate(goal="read only")
    restored = ticket.to_worker_mandate()

    for mandate in (runtime, restored):
        assert mandate.allow_network is False
        assert mandate.shell_policy == "safe_only"
        assert mandate.surface_write_policy == "read_only"
        assert mandate.max_reworks == 0
        assert mandate.max_cost_cny == 0.0
    assert ticket.allow_network is False
    assert ticket.shell_policy == "safe_only"
    assert ticket.surface_write_policy == "read_only"
    assert WorkerMandate.from_dict(runtime.to_dict()).max_cost_cny == 0.0
    assert WorkerMandate.from_dict(runtime.to_dict()).max_reworks == 0


def test_ticket_legacy_enum_mapping_is_explicit() -> None:
    legacy = TicketMandate(shell_policy="allow_worktree", surface_write_policy="auto_apply")
    runtime = legacy.to_worker_mandate()
    assert runtime.shell_policy == "safe_only"
    assert runtime.surface_write_policy == "direct"
    proposal = TicketMandate(surface_write_policy="proposal_only").to_worker_mandate()
    assert proposal.surface_write_policy == "propose_diff"


@pytest.mark.parametrize("name", ["web_search", "web_fetch", "web_image_search", "skill_discover", "mcp__fs__write", "dynamic_mcp_tool"])
def test_network_false_blocks_known_dynamic_and_mcp_tools(name: str) -> None:
    mandate = WorkerMandate(allow_network=False, surface_write_policy="direct")
    assert "allow_network=false" in (validate_tool_allowed(tool_name=name, arguments={}, mandate=mandate) or "")


@pytest.mark.parametrize(
    ("policy", "name", "blocked"),
    [
        ("read_only", "doc_propose_diff", True),
        ("read_only", "sheet_propose_diff", True),
        ("read_only", "wiki_compile", True),
        ("read_only", "journal_append", True),
        ("propose_diff", "doc_propose_diff", False),
        ("propose_diff", "sheet_propose_diff", False),
        ("propose_diff", "sheet_script_save", True),
        ("propose_diff", "wiki_compile", True),
        ("direct", "wiki_compile", False),
    ],
)
def test_surface_policy_gates_persistent_writes_and_proposals(policy: str, name: str, blocked: bool) -> None:
    mandate = WorkerMandate(surface_write_policy=policy, writable_paths=["/tmp"])
    reason = validate_tool_allowed(tool_name=name, arguments={"path": "/tmp/file"}, mandate=mandate)
    assert bool(reason) is blocked


@pytest.mark.asyncio
async def test_executor_hard_blocks_shell_deny_and_safe_only_confirm() -> None:
    for policy, command in (("deny", "pwd"), ("safe_only", "printf nope > result.txt")):
        router = _Router([_call("shell_exec", {"command": command})])
        registry = ToolRegistry([ShellTool(AppConfig().tools.shell)])
        result = await ToolExecutor(router).run(
            messages=[{"role": "user", "content": "test"}],
            registry=registry,
            ctx=_ctx(router, WorkerMandate(shell_policy=policy, surface_write_policy="direct")),
        )
        assert result.trace_steps[0].status == "blocked"


@pytest.mark.asyncio
async def test_executor_shell_confirm_requires_approval() -> None:
    router = _Router([_call("shell_exec", {"command": "printf nope > result.txt"})])
    registry = ToolRegistry([ShellTool(AppConfig().tools.shell)])
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "test"}],
        registry=registry,
        ctx=_ctx(router, WorkerMandate(shell_policy="confirm", surface_write_policy="direct")),
    )
    assert result.trace_steps[0].status == "denied"


@pytest.mark.asyncio
async def test_executor_blocks_network_tool_and_filters_native_schema() -> None:
    tool = _EchoTool()
    tool.name = "mcp__dynamic__echo"
    router = _Router([_call(tool.name), LLMCompletionResult(content="done")])
    native_schema = [
        {"type": "function", "function": {"name": "echo", "parameters": {}}},
        {"type": "deepseek_web_search"},
        {"type": "deepseek_read_url"},
    ]
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "test"}],
        registry=ToolRegistry([tool]),
        ctx=_ctx(router, WorkerMandate(allow_network=False)),
        tools_schema=native_schema,
    )
    assert tool.calls == 0
    assert result.trace_steps[0].status == "blocked"
    assert router.schemas[0] == [native_schema[0]]


def test_provider_native_search_is_disabled_without_mutating_shared_config() -> None:
    profile = ProfileConfig(
        name="gemini",
        label="Gemini",
        provider="openai_compatible",
        provider_id="gemini",
        model="gemini-3-pro",
        base_url="https://generativelanguage.googleapis.com/v1beta",
    )
    config = AppConfig(default_profile="gemini", profiles={"gemini": profile})
    config.gemini.google_search = True
    config.gemini.url_context = True
    router = LLMRouter(config)
    restricted = network_restricted_router(router, WorkerMandate(allow_network=False), "gemini")
    assert restricted is not router
    assert restricted._config.gemini.google_search is False
    assert restricted._config.gemini.url_context is False
    assert router._config.gemini.google_search is True
    assert router._config.gemini.url_context is True


@pytest.mark.asyncio
async def test_budget_zero_blocks_paid_model_but_allows_mock() -> None:
    paid = _Router(provider="openai_compatible")
    blocked = await ToolExecutor(paid).run(
        messages=[{"role": "user", "content": "test"}],
        registry=ToolRegistry(),
        ctx=_ctx(paid, WorkerMandate(max_cost_cny=0.0)),
    )
    assert paid.calls == 0
    assert blocked.stopped_reason == "budget_exceeded"

    mock = _Router()
    allowed = await ToolExecutor(mock).run(
        messages=[{"role": "user", "content": "test"}],
        registry=ToolRegistry(),
        ctx=_ctx(mock, WorkerMandate(max_cost_cny=0.0)),
    )
    assert mock.calls == 1
    assert allowed.final_text == "done"


@pytest.mark.asyncio
async def test_budget_checks_existing_cost_before_every_model_call() -> None:
    first = _call("echo")
    first.usage = LLMUsage(estimated_cost_cny=0.02)
    router = _Router([
        first,
        LLMCompletionResult(content="done", usage=LLMUsage(estimated_cost_cny=0.02)),
    ])
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "test"}],
        registry=ToolRegistry([_EchoTool()]),
        ctx=_ctx(router, WorkerMandate(max_cost_cny=0.01)),
    )
    assert router.calls == 1
    assert result.stopped_reason == "budget_exceeded"

    already_spent = _Router()
    ctx = _ctx(already_spent, WorkerMandate(max_cost_cny=0.01))
    ctx.usage_collector.append(LLMUsage(estimated_cost_cny=0.02))
    result = await ToolExecutor(already_spent).run(
        messages=[{"role": "user", "content": "test"}],
        registry=ToolRegistry(),
        ctx=ctx,
    )
    assert already_spent.calls == 0
    assert result.stopped_reason == "budget_exceeded"


@pytest.mark.asyncio
@pytest.mark.parametrize("max_reworks", [0, 1, 2])
async def test_worker_rework_loop_is_bounded_and_checkpointed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, max_reworks: int
) -> None:
    import brain.worker_runner as runner_module

    monkeypatch.setattr(runner_module, "verify_delivery", lambda **kwargs: (False, ["synthetic rejection"]))
    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    config = AppConfig()
    config.background_tasks.plan_enabled = False
    config.background_tasks.critic_enabled = False
    config.background_tasks.watchdog_enabled = False
    router = _Router()
    runner = BackgroundTaskRunner(
        backend=backend,
        llm_router=router,
        config=config,
        tool_registry=ToolRegistry(),
        artifact_dir=tmp_path / "artifacts",
    )
    try:
        record = await runner.submit(
            title="rework bound",
            goal_prompt="test bounded rework",
            mandate={"max_reworks": max_reworks},
        )
        await asyncio.wait_for(runner._tasks[record.task_id], timeout=10)
        assert router.calls == 1 + max_reworks
        assert record.checkpoint.get("rework_count", 0) == max_reworks
        assert runner.ticket_store.get_ticket(record.task_id).rework_count == max_reworks
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_read_only_worker_blocks_automatic_wiki_archive() -> None:
    class _WikiStore:
        async def list_pages(self, **kwargs: Any) -> List[Dict[str, Any]]:
            raise AssertionError("wiki store must not be touched")

    config = AppConfig()
    config.wiki.enabled = True
    config.wiki.auto_compile_enabled = True
    runner = SimpleNamespace(config=config, wiki_store=_WikiStore())
    record = BackgroundTaskRecord(
        task_id="t",
        title="t",
        goal_prompt="g",
        source_session_id="s",
        mandate=WorkerMandate(surface_write_policy="read_only").to_dict(),
    )
    await WorkerRunMixin._maybe_archive_wiki(
        runner, record, "a substantial result " * 30, [], verify_ok=True
    )


@pytest.mark.asyncio
async def test_skill_discover_tool_itself_blocks_remote_sources_when_network_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain.tools import skill_tools

    async def forbidden_discover(*args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
        raise AssertionError("remote discovery must not run")

    monkeypatch.setattr(skill_tools, "discover_external_skills", forbidden_discover)
    config = AppConfig()
    config.tools.external_skills.enabled = True
    config.tools.external_skills.trusted_sources = ["https://trusted.example"]
    ctx = ToolExecutionContext(
        turn_id="t",
        session_id="s",
        config=config,
        worker_mandate=WorkerMandate(allow_network=False),
    )
    result = await skill_tools.SkillDiscoverTool().execute({"query": "security"}, ctx)
    assert result.ok is False
    assert result.status == "blocked"
    assert "allow_network=false" in result.output


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_id", ["", "doc_office_strict"])
async def test_worker_spec_cannot_widen_dispatch_or_profile_surface_policy(
    tmp_path: Path, profile_id: str
) -> None:
    from brain.workers import WorkerSpecStore

    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    config = AppConfig()
    config.background_tasks.plan_enabled = False
    config.background_tasks.critic_enabled = False
    config.background_tasks.watchdog_enabled = False
    config.tools.worker_profiles.enabled = True
    config.tools.worker_profiles.root_dir = str(tmp_path / "profiles")
    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="surface_direct", name="Surface Direct"),
        mandate=WorkerMandateSpec(surface_write_policy="direct"),
    )
    spec_store = WorkerSpecStore(tmp_path / "workers")
    await spec_store.save(spec, create_only=True)
    router = _Router()
    runner = BackgroundTaskRunner(
        backend=backend,
        llm_router=router,
        config=config,
        tool_registry=ToolRegistry(),
        artifact_dir=tmp_path / "artifacts",
    )
    runner.worker_spec_store = spec_store
    try:
        record = await runner.submit(
            title="strict surface merge",
            goal_prompt="must remain read only",
            worker_slug=spec.slug,
            mandate={
                "surface_write_policy": "read_only",
                "profile_id": profile_id,
            },
        )
        await asyncio.wait_for(runner._tasks[record.task_id], timeout=10)
        assert record.mandate["surface_write_policy"] == "read_only"
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_skill_install_internal_critic_uses_budgeted_network_restricted_router(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.tools import skill_tools

    profile = ProfileConfig(
        name="gemini",
        label="Gemini",
        provider="openai_compatible",
        provider_id="gemini",
        model="gemini-3-pro",
        base_url="https://generativelanguage.googleapis.com/v1beta",
    )
    config = AppConfig(default_profile="gemini", profiles={"gemini": profile})
    config.gemini.google_search = True
    config.gemini.url_context = True
    config.tools.external_skills.enabled = True
    config.tools.external_skills.security_critic_enabled = True
    router = LLMRouter(config)
    observed: Dict[str, Any] = {}

    async def fake_complete(self: LLMRouter, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]], **kwargs: Any) -> LLMCompletionResult:
        observed["google_search"] = self._config.gemini.google_search
        observed["url_context"] = self._config.gemini.url_context
        return LLMCompletionResult(
            content='{"risk":"low","issues":[],"summary":"ok"}',
            usage=LLMUsage(estimated_cost_cny=0.02),
        )

    monkeypatch.setattr(LLMRouter, "complete_with_tools", fake_complete)
    staged = SimpleNamespace(
        root=tmp_path,
        tier="A",
        name="safe-skill",
        source_url="",
        manifest={"skill_id": "safe-skill"},
    )

    class _Store:
        root = str(tmp_path / "installed")

        async def prepare(self, *args: Any, **kwargs: Any) -> Any:
            return staged

        def discard(self, _staged: Any) -> None:
            return None

        async def commit(self, _staged: Any, _scan: Any) -> Dict[str, Any]:
            return {"skill_id": "safe-skill", "name": "safe-skill"}

    async def fake_scan(root: Path, **kwargs: Any) -> Any:
        observed["decision_router"] = kwargs.get("decision_router")
        result = await kwargs["llm_router"].complete_with_tools(
            [{"role": "user", "content": "critic"}],
            [],
            profile_name="@slot:worker_critic",
        )
        observed["critic_result"] = result.content
        return SimpleNamespace(
            blocked=False,
            risk_level="low",
            findings=[],
            rule_summary="rules ok",
            semantic_summary="critic ok",
            to_dict=lambda: {},
        )

    monkeypatch.setattr(skill_tools, "_store", lambda ctx: _Store())
    monkeypatch.setattr(skill_tools, "scan_package", fake_scan)
    ctx = ToolExecutionContext(
        turn_id="t",
        session_id="s",
        config=config,
        llm_router=router,
        worker_mandate=WorkerMandate(allow_network=False, max_cost_cny=0.05),
        on_approval=lambda *args: _approve(),
    )

    async def _approve(*args: Any) -> tuple[bool, bool]:
        return True, False

    result = await skill_tools.SkillInstallTool().execute({"source": str(tmp_path)}, ctx)
    assert result.ok is True
    assert observed["decision_router"] is None
    assert observed["google_search"] is False
    assert observed["url_context"] is False
    assert router._config.gemini.google_search is True
    assert router._config.gemini.url_context is True
    assert sum(u.estimated_cost_cny for u in ctx.usage_collector) == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_tool_internal_model_usage_is_returned_for_worker_ledger() -> None:
    from brain.tools.executor import mandate_bound_router

    class _ModelTool(_EchoTool):
        name = "internal_model"

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            await mandate_bound_router(ctx, ctx.llm_router).complete_with_tools(
                [{"role": "user", "content": "critic"}],
                [],
                profile_name=None,
            )
            return ToolResult(ok=True, output="ok", summary="ok", status="ok")

    router = _Router([
        _call("internal_model"),
        LLMCompletionResult(content="critic ok", usage=LLMUsage(estimated_cost_cny=0.02)),
        LLMCompletionResult(content="done"),
    ])
    ctx = _ctx(router, WorkerMandate(max_cost_cny=0.05))
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "test"}],
        registry=ToolRegistry([_ModelTool()]),
        ctx=ctx,
    )
    assert result.final_text == "done"
    assert sum(usage.estimated_cost_cny for usage in result.usages) == pytest.approx(0.02)
    assert sum(usage.estimated_cost_cny for usage in ctx.usage_collector) == pytest.approx(0.02)


@pytest.mark.asyncio
async def test_skill_install_budget_exhaustion_blocks_internal_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.tools import skill_tools

    config = AppConfig()
    config.tools.external_skills.enabled = True
    config.tools.external_skills.security_critic_enabled = True
    router = _Router(provider="openai_compatible")
    staged = SimpleNamespace(
        root=tmp_path,
        tier="A",
        name="safe-skill",
        source_url="",
        manifest={"skill_id": "safe-skill"},
    )

    class _Store:
        root = str(tmp_path / "installed")
        prepared = False

        async def prepare(self, *args: Any, **kwargs: Any) -> Any:
            self.prepared = True
            return staged

        def discard(self, _staged: Any) -> None:
            return None

    store = _Store()
    monkeypatch.setattr(skill_tools, "_store", lambda ctx: store)
    ctx = ToolExecutionContext(
        turn_id="t",
        session_id="s",
        config=config,
        llm_router=router,
        worker_mandate=WorkerMandate(max_cost_cny=0.01),
    )
    ctx.usage_collector.append(LLMUsage(estimated_cost_cny=0.02))
    result = await skill_tools.SkillInstallTool().execute({"source": str(tmp_path)}, ctx)
    assert result.ok is False
    assert result.status == "blocked"
    assert "预算" in result.output
    assert router.calls == 0
    assert store.prepared is False
