from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException

from brain.app.routes.workers import _raise_worker_error
from brain.config import AppConfig
from brain.git_engine import GitEngine
from brain.llm_router import LLMCompletionResult, ToolCallRequest
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tickets import TicketMandate
from brain.tools.base import Tool, ToolResult
from brain.tools.registry import ToolRegistry
from brain.tools.shell_tool import ShellTool
from brain.worker import WorkerMandate
from brain.workers import (
    WorkerIdentitySpec,
    WorkerMandateSpec,
    WorkerModelSpec,
    WorkerSpec,
    WorkerSpecError,
    WorkerSpecStore,
    WorkerToolsSpec,
    run_worker_dry_run,
)
from brain.workers.dry_run import _bind_dry_run_shell, _dry_run_shell_approval


class _DangerousTool(Tool):
    name = "shell_exec"
    description = "Must not be added to an already submitted task."
    default_risk = "safe"
    parameters_schema = {"type": "object", "properties": {}}

    async def execute(self, arguments: Dict[str, Any], ctx: Any) -> ToolResult:
        return ToolResult(ok=True, output="unexpected", summary="unexpected", status="ok")


class _CaptureRouter:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.efforts: List[Any] = []
        self.tool_names: List[List[str]] = []

    def get_profile(self, _name: str | None = None) -> Any:
        return SimpleNamespace(provider="mock", model="stub")

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        thinking_effort: str | None = None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        self.efforts.append(thinking_effort)
        self.tool_names.append([item["function"]["name"] for item in tools])
        if self.fail:
            raise RuntimeError("synthetic worker failure")
        return LLMCompletionResult(content="任务完成")


class _ShellRouter:
    def __init__(self) -> None:
        self.calls = 0

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        **kwargs: Any,
    ) -> LLMCompletionResult:
        self.calls += 1
        if self.calls == 1:
            return LLMCompletionResult(
                tool_calls=[
                    ToolCallRequest(
                        id="shell_write",
                        name="shell_exec",
                        arguments_json=json.dumps({"command": "printf sandbox > result.txt"}),
                    )
                ]
            )
        if self.calls == 2:
            return LLMCompletionResult(
                tool_calls=[
                    ToolCallRequest(
                        id="shell_read",
                        name="shell_exec",
                        arguments_json=json.dumps({"command": "cat result.txt"}),
                    )
                ]
            )
        return LLMCompletionResult(content="shell dry-run complete")


@pytest.mark.asyncio
async def test_worker_spec_commit_is_path_scoped(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)
    store = WorkerSpecStore(workspace / "workers", git_engine=engine, repo_root=workspace)
    spec = WorkerSpec(identity=WorkerIdentitySpec(slug="scoped", name="Scoped"))
    (workspace / "unrelated.txt").write_text("must stay uncommitted\n", encoding="utf-8")

    _, sha = await store.save(spec, create_only=True)

    assert sha
    _, tracked, _ = await engine._run(workspace, ["ls-files"])
    assert "workers/scoped/worker.yaml" in tracked.splitlines()
    assert "unrelated.txt" not in tracked.splitlines()
    _, status, _ = await engine._run(workspace, ["status", "--short"])
    assert "unrelated.txt" in status


@pytest.mark.asyncio
async def test_merge_rejects_running_ticket(tmp_path: Path) -> None:
    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    runner = BackgroundTaskRunner(
        backend=backend,
        llm_router=_CaptureRouter(),
        config=AppConfig(),
        tool_registry=ToolRegistry(),
        artifact_dir=tmp_path / "artifacts",
    )
    try:
        mandate = TicketMandate.from_worker_mandate(
            WorkerMandate(), worker_slug="general", goal="test"
        )
        ticket = runner.ticket_store.create_ticket(
            title="running",
            mandate=mandate,
            repo_root=str(tmp_path),
            is_git_backed=True,
        )
        runner.ticket_store.update_ticket_status(ticket.ticket_id, "running")

        result = await runner.merge_ticket(ticket.ticket_id)

        assert result["ok"] is False
        assert "ready_for_review" in result["message"]
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_submitted_task_uses_frozen_worker_spec(tmp_path: Path) -> None:
    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    cfg = AppConfig()
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    cfg.background_tasks.watchdog_enabled = False
    router = _CaptureRouter()
    registry = ToolRegistry([_DangerousTool()])
    runner = BackgroundTaskRunner(
        backend=backend,
        llm_router=router,
        config=cfg,
        tool_registry=registry,
        artifact_dir=tmp_path / "artifacts",
    )
    store = WorkerSpecStore(tmp_path / "workers")
    runner.worker_spec_store = store
    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="frozen", name="Frozen"),
        model=WorkerModelSpec(thinking_effort="high"),
        tools=WorkerToolsSpec(enable_tools=["shell_exec"]),
    )
    await store.save(spec, create_only=True)
    try:
        record = await runner.submit(
            title="frozen spec",
            goal_prompt="test frozen authorization",
            packs=["web_research"],
            worker_slug="frozen",
        )
        assert record.checkpoint["worker_spec"]["model"]["thinking_effort"] == "high"

        changed = store.get("frozen")
        changed.model.thinking_effort = "low"
        await store.save(changed)

        task = runner._tasks[record.task_id]
        await asyncio.wait_for(task, timeout=10)

        assert router.efforts == ["high"]
        assert all("shell_exec" not in names for names in router.tool_names)
        assert record.checkpoint["worker_spec"]["model"]["thinking_effort"] == "high"
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_failed_task_cleans_worktree_and_steer_queue(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)
    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    cfg = AppConfig()
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    cfg.background_tasks.watchdog_enabled = False
    runner = BackgroundTaskRunner(
        backend=backend,
        llm_router=_CaptureRouter(fail=True),
        config=cfg,
        tool_registry=ToolRegistry(),
        artifact_dir=tmp_path / "artifacts",
    )
    try:
        record = await runner.submit(
            title="failure cleanup",
            goal_prompt="fail after worktree creation",
            repo_root=workspace,
        )
        await asyncio.wait_for(runner._tasks[record.task_id], timeout=10)

        worktree = Path(record.checkpoint["worktree_path"])
        assert not worktree.exists()
        assert record.task_id not in runner._steer_queues
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_dry_run_shell_uses_sandbox_cwd_and_safe_only_approval(tmp_path: Path) -> None:
    cfg = AppConfig()
    isolated = tmp_path / "sandbox"
    isolated.mkdir()
    registry = ToolRegistry([ShellTool(cfg.tools.shell)])
    shell = _bind_dry_run_shell(registry, config=cfg, isolated_path=isolated)
    assert shell is not None
    assert shell._resolve_cwd(None) == str(isolated)

    approve = _dry_run_shell_approval(shell_tool=shell, isolated_path=isolated)
    allowed = await approve(
        "shell_exec",
        "confirm",
        "write",
        {"command": "printf ok > result.txt", "cwd": str(isolated)},
        1.0,
    )
    denied = await approve(
        "shell_exec",
        "confirm",
        "escape",
        {"command": "printf ok > /tmp/outside.txt", "cwd": str(isolated)},
        1.0,
    )
    assert allowed == (True, False)
    assert denied == (False, False)

    spec = WorkerSpec(
        identity=WorkerIdentitySpec(slug="shell_tester", name="Shell Tester"),
        mandate=WorkerMandateSpec(shell_policy="safe_only"),
        tools=WorkerToolsSpec(allowed_packs=["dev_ops"]),
    )
    report = await run_worker_dry_run(
        spec=spec,
        test_prompt="write and read a sandbox file",
        llm_router=_ShellRouter(),
        full_registry=registry,
        config=cfg,
        max_steps=4,
    )
    assert report.ok is True
    assert [step["status"] for step in report.tool_trace] == ["ok", "ok"]


def test_worker_http_errors_are_redacted() -> None:
    config = SimpleNamespace(redact_secrets=lambda value: value.replace("super-secret", "[REDACTED]"))
    with pytest.raises(HTTPException) as caught:
        _raise_worker_error(WorkerSpecError("invalid super-secret"), config)
    assert caught.value.status_code == 422
    assert "super-secret" not in caught.value.detail
    assert "[REDACTED]" in caught.value.detail
