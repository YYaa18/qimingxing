from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import httpx
import pytest
from fastapi import FastAPI

from brain.app.routes._deps import RouteDeps
from brain.app.routes.workers import build_workers_router
from brain.config import AppConfig
from brain.git_engine import GitEngine
from brain.llm_router import LLMCompletionResult, ToolCallRequest
from brain.memory.models import BackgroundTaskRecord
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.registry import ToolRegistry
from brain.workers import (
    BUILTIN_WORKERS,
    WorkerIdentitySpec,
    WorkerMandateSpec,
    WorkerModelSpec,
    WorkerOutputSpec,
    WorkerSpec,
    WorkerSpecError,
    WorkerSpecStore,
    WorkerToolsSpec,
    WorkerTriggersSpec,
    WorkerVerifierSpec,
    draft_worker_spec,
    run_worker_dry_run,
    sanitize_dry_run_summary,
)


class _SandboxWriteTool(Tool):
    name = "doc_generate"
    description = "Write a test markdown file inside the isolated worktree."
    default_risk = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "filename": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["filename", "content"],
    }

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        roots = getattr(ctx.worker_mandate, "writable_paths", []) or []
        assert roots, "dry-run must authorize an isolated writable path"
        target = Path(roots[-1]) / str(arguments["filename"])
        target.write_text(str(arguments["content"]), encoding="utf-8")
        return ToolResult(
            ok=True,
            output=f"wrote {target.name}",
            summary=f"已写入 {target.name}",
            status="ok",
        )


class _StubDryRunRouter:
    def __init__(self, responses: List[LLMCompletionResult]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def get_profile(self, _name: Optional[str] = None) -> Any:
        return SimpleNamespace(provider="openai_compatible", model="stub")

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        profile_name: Optional[str] = None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]


def test_worker_spec_6_modules_validation_and_verifier() -> None:
    assert {
        "research_analyst",
        "doc_secretary",
        "sheet_architect",
        "code_craftsman",
        "browser_scout",
    } <= set(BUILTIN_WORKERS.keys())
    for spec in BUILTIN_WORKERS.values():
        spec.validate_references()

    custom = WorkerSpec(
        identity=WorkerIdentitySpec(
            slug="finance_auditor",
            name="财务核对员",
            icon="tablecells.fill",
            description="核对报销台账与公式。",
            triggers=WorkerTriggersSpec(mentions=["@财务"]),
        ),
        model=WorkerModelSpec(thinking_effort="medium", max_steps=12),
        mandate=WorkerMandateSpec(shell_policy="deny"),
        tools=WorkerToolsSpec(
            allowed_packs=["dev_ops", "doc_office"],
            disable_tools=["doc_rename"],
        ),
        output=WorkerOutputSpec(default_surface="live_sheet"),
        verifier=WorkerVerifierSpec(
            require_source_urls=True,
            require_non_empty_sections=["核对结论"],
            required_columns=["金额", "日期"],
            check_formulas=True,
        ),
    )
    custom.validate_references()
    resolved = custom.tools.resolved_tool_names(shell_policy=custom.mandate.shell_policy)
    assert resolved == sorted(resolved)
    assert "shell_exec" not in resolved
    assert "doc_rename" not in resolved
    assert "ask_user" in resolved

    ok_bad, issues_bad = custom.verify_output("核对完成，存在 #REF! 错误")
    assert not ok_bad
    assert any("URL" in item for item in issues_bad)
    assert any("核对结论" in item for item in issues_bad)
    assert any("金额" in item for item in issues_bad)
    assert any("公式" in item for item in issues_bad)

    ok_good, issues_good = custom.verify_output(
        "## 核对结论\n金额与日期已全部核验，来源：https://example.com/report",
        sheet_columns=["日期", "金额", "备注"],
    )
    assert ok_good
    assert issues_good == []

    t_mandate = custom.to_ticket_mandate(goal="核对Q4台账")
    assert t_mandate.worker_slug == "finance_auditor"
    assert t_mandate.max_steps == 12


@pytest.mark.asyncio
async def test_worker_spec_store_yaml_and_git_commits(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)

    store = WorkerSpecStore(
        workspace / "workers",
        git_engine=engine,
        repo_root=workspace,
    )
    custom = WorkerSpec(
        identity=WorkerIdentitySpec(
            slug="weekly_reporter",
            name="周报汇总员",
            description="汇总本周进展。",
            triggers=WorkerTriggersSpec(mentions=["@周报"]),
        ),
        tools=WorkerToolsSpec(allowed_packs=["doc_office"]),
    )
    saved, commit_sha = await store.save(custom, create_only=True)
    assert saved.slug == "weekly_reporter"
    assert commit_sha != ""
    assert (workspace / "workers" / "weekly_reporter" / "worker.yaml").is_file()

    loaded = store.get("weekly_reporter")
    assert loaded.identity.name == "周报汇总员"
    assert loaded.identity.builtin is False

    # Mention matching resolves both builtin and custom
    assert store.find_by_mention("请 @调研员 查一下数据").slug == "research_analyst"
    assert store.find_by_mention("让 @周报 整理一下").slug == "weekly_reporter"

    toggled, toggle_sha = await store.toggle("weekly_reporter", enabled=False)
    assert toggled.identity.enabled is False
    assert toggle_sha != ""
    assert store.find_by_mention("让 @周报 整理一下") is None

    with pytest.raises(WorkerSpecError, match="内置"):
        await store.delete("research_analyst")

    del_sha = await store.delete("weekly_reporter")
    assert del_sha != ""
    assert not (workspace / "workers" / "weekly_reporter").exists()


@pytest.mark.asyncio
async def test_draft_worker_spec_deterministic_and_llm() -> None:
    spec_sheet, src1 = await draft_worker_spec("帮我做一个财务发票和表格汇总专员")
    assert src1 == "deterministic"
    assert "doc_office" in spec_sheet.tools.allowed_packs
    assert spec_sheet.output.default_surface == "live_sheet"
    assert spec_sheet.verifier.check_formulas is True

    spec_code, src2 = await draft_worker_spec("做一个重构代码和写自动化脚本的工程师")
    assert src2 == "deterministic"
    assert "dev_ops" in spec_code.tools.allowed_packs
    assert spec_code.model.thinking_effort == "high"

    llm_payload = {
        "version": 2,
        "identity": {
            "slug": "patent_watcher",
            "name": "专利情报员",
            "icon": "magnifyingglass.circle.fill",
            "accent_color": "indigo",
            "description": "跟踪最新专利公告并整理摘要。",
            "enabled": True,
            "builtin": False,
            "triggers": {
                "mentions": ["@专利"],
                "auto_dispatch_keywords": ["专利"],
                "schedule_cron": "",
            },
        },
        "model": {
            "profile_name": "",
            "thinking_effort": "medium",
            "max_steps": 14,
            "max_reworks": 1,
            "max_wall_seconds": 240,
            "max_cost_cny": 1.5,
        },
        "mandate": {
            "allowed_paths": [],
            "allow_network": True,
            "shell_policy": "deny",
            "surface_write_policy": "propose_diff",
            "browser_mode": "isolated",
            "allowed_domains": [],
            "require_approval_risks": ["high", "destructive"],
        },
        "tools": {
            "allowed_packs": ["web_research"],
            "enable_tools": [],
            "disable_tools": [],
            "pinned_skills": [],
            "mcp_servers": [],
        },
        "output": {
            "default_surface": "live_doc",
            "doc_template": "",
            "sheet_target": "",
            "sheet_schema_columns": [],
            "system_instructions": "附带专利公开号与链接。",
        },
        "verifier": {
            "require_source_urls": True,
            "require_non_empty_sections": [],
            "required_columns": [],
            "check_formulas": False,
            "acceptance_criteria": ["附带来源 URL"],
        },
    }
    stub_router = _StubDryRunRouter(
        [LLMCompletionResult(content=json.dumps(llm_payload, ensure_ascii=False))]
    )
    spec_llm, src3 = await draft_worker_spec("跟踪专利动态", llm_router=stub_router)
    assert src3 == "llm"
    assert spec_llm.slug == "patent_watcher"
    assert spec_llm.verifier.require_source_urls is True


def test_dry_run_summary_strips_internal_advisor_blocks() -> None:
    raw = (
        "[Advisor consultation #1] internal review [End of advisor consultation #1]"
        "已完成采集。\n标题：Example Domain\n来源：https://example.com/"
    )
    assert sanitize_dry_run_summary(raw) == (
        "已完成采集。\n标题：Example Domain\n来源：https://example.com/"
    )


@pytest.mark.asyncio
async def test_dry_run_sandbox_git_worktree_isolation_and_cleanup(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)
    (workspace / "README.md").write_text("# Workspace\n", encoding="utf-8")
    await engine.checkpoint_commit(workspace, "init readme")

    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="doc_tester", name="文档试跑员"),
        mandate=WorkerMandateSpec(surface_write_policy="direct"),
        tools=WorkerToolsSpec(allowed_packs=["doc_office"]),
        verifier=WorkerVerifierSpec(require_source_urls=True),
    )

    registry = ToolRegistry()
    registry.register(_SandboxWriteTool())

    router = _StubDryRunRouter(
        [
            LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="call_1",
                        name="doc_generate",
                        arguments_json=json.dumps({
                            "filename": "dryrun_note.md",
                            "content": "# Dry Run\nOK\n",
                        }),
                    )
                ],
            ),
            LLMCompletionResult(
                content="试运行已完成，参考来源 https://example.com/doc",
                tool_calls=[],
            ),
        ]
    )

    report = await run_worker_dry_run(
        spec=spec,
        test_prompt="生成一个测试文档",
        llm_router=router,
        full_registry=registry,
        config=AppConfig(),
        repo_root=workspace,
        git_engine=engine,
        max_steps=4,
    )
    assert report.ok is True
    assert report.is_git_backed is True
    assert report.verifier_passed is True
    assert len(report.tool_trace) == 1
    assert report.git_diff is not None
    assert report.git_diff["has_changes"] is True
    assert any(f["path"] == "dryrun_note.md" for f in report.git_diff["files"])

    # Main workspace must remain 100% untouched and worktree dir cleaned up
    assert not (workspace / "dryrun_note.md").exists()
    assert not Path(report.isolated_dir).exists()


@pytest.mark.asyncio
async def test_workers_rest_api_crud_stats_draft_dryrun_and_loopback(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)

    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    now = time.time()
    # Seed 2 recent runs for research_analyst (1 completed, 1 failed) + 1 old run (>7d)
    await backend.add_background_task(
        BackgroundTaskRecord(
            task_id="bg_recent_ok",
            title="调研任务1",
            goal_prompt="调研1",
            source_session_id="s1",
            status="completed",
            checkpoint={"worker_slug": "research_analyst"},
            created_at=now - 3600,
            started_at=now - 3600,
            finished_at=now - 3590,
        )
    )
    await backend.add_background_task(
        BackgroundTaskRecord(
            task_id="bg_recent_fail",
            title="调研任务2",
            goal_prompt="调研2",
            source_session_id="s1",
            status="failed",
            checkpoint={"worker_slug": "research_analyst"},
            created_at=now - 1800,
            started_at=now - 1800,
            finished_at=now - 1780,
        )
    )
    await backend.add_background_task(
        BackgroundTaskRecord(
            task_id="bg_old",
            title="旧任务",
            goal_prompt="旧任务",
            source_session_id="s1",
            status="completed",
            checkpoint={"worker_slug": "research_analyst"},
            created_at=now - 10 * 86400,
            started_at=now - 10 * 86400,
            finished_at=now - 10 * 86400 + 5,
        )
    )

    cfg = AppConfig()
    registry = ToolRegistry()
    registry.register(_SandboxWriteTool())
    dry_router = _StubDryRunRouter(
        [LLMCompletionResult(content="试运行结论：https://example.com/ok", tool_calls=[])]
    )
    hub = SimpleNamespace(config=cfg, llm_router=dry_router, tool_registry=registry)
    task_runner = SimpleNamespace(git_engine=engine, ticket_store=None)

    deps = RouteDeps(
        hub=hub,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=backend,
        task_runner=task_runner,
        loopback_hosts={"127.0.0.1", "testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app = FastAPI()
    app.include_router(
        build_workers_router(
            deps=deps,
            workers_root=workspace / "workers",
            repo_root=workspace,
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
    ) as client:
        # Options
        opts = await client.get("/api/workers/options")
        assert opts.status_code == 200
        assert "doc_office" in opts.json()["packs"]
        assert "high" in opts.json()["thinking_efforts"]

        # List + 7-day stats
        listed = await client.get("/api/workers")
        assert listed.status_code == 200
        items = {item["slug"]: item for item in listed.json()["items"]}
        assert "research_analyst" in items
        ra_stats = items["research_analyst"]["stats"]
        assert ra_stats["runs_7d"] == 2
        assert ra_stats["completed_7d"] == 1
        assert ra_stats["failed_7d"] == 1
        assert ra_stats["success_rate_7d"] == 0.5
        assert ra_stats["avg_duration_ms_7d"] == 15000

        # Create
        new_spec = {
            "version": 2,
            "identity": {
                "slug": "ops_helper",
                "name": "运维助手",
                "description": "检查本地目录与日志。",
            },
            "tools": {"allowed_packs": ["dev_ops"]},
        }
        created = await client.post("/api/workers", json={"spec": new_spec})
        assert created.status_code == 201
        assert created.json()["item"]["slug"] == "ops_helper"
        assert created.json()["git_commit"] != ""

        # Duplicate create -> 409
        assert (
            await client.post("/api/workers", json={"spec": new_spec})
        ).status_code == 409

        # Update
        new_spec["identity"]["name"] = "运维小助手"
        updated = await client.put("/api/workers/ops_helper", json={"spec": new_spec})
        assert updated.status_code == 200
        assert updated.json()["item"]["spec"]["identity"]["name"] == "运维小助手"

        # Toggle
        toggled = await client.post(
            "/api/workers/ops_helper/toggle", json={"enabled": False}
        )
        assert toggled.status_code == 200
        assert toggled.json()["enabled"] is False

        # Draft
        drafted = await client.post(
            "/api/workers/draft", json={"prompt": "帮我做竞品调研报告"}
        )
        assert drafted.status_code == 200
        assert "web_research" in drafted.json()["spec"]["tools"]["allowed_packs"]

        # Dry-run
        dr = await client.post(
            "/api/workers/research_analyst/dry-run",
            json={"prompt": "测试调研输出"},
        )
        assert dr.status_code == 200
        assert dr.json()["report"]["ok"] is True
        assert dr.json()["report"]["verifier_passed"] is True

        # Delete builtin -> 409; Delete custom -> 200
        assert (await client.delete("/api/workers/research_analyst")).status_code == 409
        assert (await client.delete("/api/workers/ops_helper")).status_code == 200
        assert (await client.get("/api/workers/ops_helper")).status_code == 404

    # Loopback 403 check
    locked_deps = RouteDeps(
        hub=hub,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=backend,
        task_runner=task_runner,
        loopback_hosts=set(),
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    locked_app = FastAPI()
    locked_app.include_router(
        build_workers_router(
            deps=locked_deps,
            workers_root=workspace / "workers",
            repo_root=workspace,
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=locked_app),
        base_url="http://127.0.0.1",
    ) as locked_client:
        assert (await locked_client.get("/api/workers")).status_code == 403
    await backend.close()


@pytest.mark.asyncio
async def test_task_dispatch_forwards_worker_slug_and_dry_run_forwards_thinking_effort(
    tmp_path: Path,
) -> None:
    from brain.tools.orchestration_tools import TaskDispatchTool

    captured_submit: Dict[str, Any] = {}

    class _StubRunner:
        async def submit(self, **kwargs: Any) -> Any:
            captured_submit.update(kwargs)
            return SimpleNamespace(task_id="bg_test_1", title=kwargs.get("title", ""))

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=AppConfig(),
        task_runner=_StubRunner(),
    )
    tool = TaskDispatchTool()
    res = await tool.execute(
        {
            "goal": "整理本季度知识库竞品报告",
            "packs": ["web_research", "knowledge_wiki"],
            "worker_slug": "research_analyst",
        },
        ctx,
    )
    assert res.ok is True
    assert captured_submit["worker_slug"] == "research_analyst"
    assert "knowledge_wiki" in captured_submit["packs"]

    captured_efforts: List[Any] = []

    class _EffortCaptureRouter(_StubDryRunRouter):
        async def complete_with_tools(
            self,
            messages: List[Dict[str, Any]],
            tools: List[Dict[str, Any]],
            profile_name: Optional[str] = None,
            **kwargs: Any,
        ) -> LLMCompletionResult:
            captured_efforts.append(kwargs.get("thinking_effort"))
            return await super().complete_with_tools(
                messages, tools, profile_name=profile_name, **kwargs
            )

    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="deep_tester", name="深度试跑员"),
        model=WorkerModelSpec(thinking_effort="high"),
        tools=WorkerToolsSpec(allowed_packs=["doc_office"]),
    )
    effort_router = _EffortCaptureRouter(
        [LLMCompletionResult(content="试运行结论完成。", tool_calls=[])]
    )
    report = await run_worker_dry_run(
        spec=spec,
        test_prompt="测试思考强度透传",
        llm_router=effort_router,
        full_registry=ToolRegistry(),
        config=AppConfig(),
        max_steps=2,
    )
    assert report.ok is True
    assert captured_efforts == ["high"]
