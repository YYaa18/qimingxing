from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMRouter
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.worker import WorkerMandate
from brain.worker_plan import PlanUpdateTool
from brain.worker_harness import (
    apply_lean_tool_policy,
    minimal_tools_for_packs,
    resolve_harness_policy,
)


def _config(*, lean: bool = False) -> AppConfig:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )
    cfg.experimental.lean_harness = lean
    return cfg


def _mandate(packs: list[str], *, profile_id: str = "") -> WorkerMandate:
    return WorkerMandate(
        allowed_packs=packs,
        writable_paths=["/tmp/qmx-lean-test"],
        allow_network=False,
        shell_policy="confirm",
        profile_id=profile_id,
    )


@pytest.mark.parametrize(
    "packs,profile_id,worker_slug,expected",
    [
        (["doc_office"], "", "general", "lean"),
        (["dev_ops"], "", "general", "lean"),
        (["browser_auto"], "", "general", "lean"),
        (["doc_office", "dev_ops"], "", "general", "lean"),
        ([], "", "general", "control"),
        (["knowledge_wiki"], "", "general", "control"),
        (["external_skills"], "", "general", "control"),
        (["doc_office", "knowledge_wiki"], "", "general", "control"),
        (["doc_office"], "fixed_profile", "general", "control"),
        (["doc_office"], "", "custom_worker", "control"),
    ],
)
def test_resolve_harness_policy_is_conservative(
    packs: list[str], profile_id: str, worker_slug: str, expected: str
) -> None:
    assert (
        resolve_harness_policy(
            _config(lean=True),
            _mandate(packs, profile_id=profile_id),
            worker_slug=worker_slug,
        )
        == expected
    )


def test_resolve_harness_policy_defaults_off_and_excludes_mcp() -> None:
    assert resolve_harness_policy(_config(), _mandate(["doc_office"])) == "control"
    cfg = _config(lean=True)
    cfg.mcp_servers = [object()]
    assert resolve_harness_policy(cfg, _mandate(["doc_office"])) == "control"


def test_apply_lean_tool_policy_narrows_registry() -> None:
    cfg = _config(lean=True)
    registry = build_default_tool_registry(cfg)
    registry.register(PlanUpdateTool())
    apply_lean_tool_policy(registry, ["doc_office"])
    assert {tool.name for tool in registry.list_tools()} == minimal_tools_for_packs(
        ["doc_office"]
    )
    assert "shell_exec" not in {tool.name for tool in registry.list_tools()}
    assert "doc_generate" in {tool.name for tool in registry.list_tools()}


@pytest.mark.asyncio
async def test_submit_freezes_harness_policy(tmp_path: Path) -> None:
    cfg = _config(lean=True)
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.extraction.enabled = False
    cfg.background_tasks.watchdog_enabled = False
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    runner = BackgroundTaskRunner(
        backend,
        LLMRouter(cfg),
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts",
    )
    try:
        record = await runner.submit(
            title="lean freeze",
            goal_prompt="完成一个文档任务",
            packs=["doc_office"],
            mandate={"writable_paths": [str(tmp_path)]},
        )
        assert record.checkpoint["harness_policy"] == "lean"
        cfg.experimental.lean_harness = False
        assert record.checkpoint["harness_policy"] == "lean"
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_lean_worker_records_minimal_tools_and_no_skills(tmp_path: Path) -> None:
    cfg = _config(lean=True)
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.extraction.enabled = False
    cfg.background_tasks.watchdog_enabled = False
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    runner = BackgroundTaskRunner(
        backend,
        LLMRouter(cfg),
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts",
        client_skill_catalog=SimpleNamespace(
            load=lambda skill_id: SimpleNamespace(
                body="SHOULD NOT ENTER LEAN", name="Temporary", source="claude",
                allowed_tools=[], has_scripts=False,
            )
        ),
    )
    try:
        record = await runner.submit(
            title="lean execution",
            goal_prompt="生成一个简单的 Markdown 文件",
            selected_skill_ids=["compat:claude:temporary"],
            packs=["doc_office"],
            mandate={"writable_paths": [str(tmp_path)]},
        )
        final = record
        for _ in range(100):
            final = await runner.get_task(record.task_id)
            if final is not None and final.status in {
                "completed",
                "failed",
                "cancelled",
                "interrupted",
                "stalled",
            }:
                break
            await asyncio.sleep(0.05)
        assert final is not None
        assert final.status == "completed", final.error_message
        assert final.checkpoint["harness_policy"] == "lean"
        assert set(final.checkpoint["harness_visible_tools"]) == minimal_tools_for_packs(
            ["doc_office"]
        ) - {"plan_update"}
        assert final.checkpoint.get("injected_skill_ids", []) == []
        assert final.checkpoint.get("injected_client_skill_ids", []) == []
        assert final.checkpoint["selected_skill_ids"] == ["compat:claude:temporary"]
    finally:
        await runner.shutdown()
        await backend.close()


def test_lean_skips_skill_and_pitfall_distillation() -> None:
    class _Manager:
        def __init__(self) -> None:
            self.skill_calls = 0
            self.pitfall_calls = 0

        def schedule_learn_from_trace(self, **kwargs):
            self.skill_calls += 1

        def schedule_learn_pitfall(self, **kwargs):
            self.pitfall_calls += 1

    runner = object.__new__(BackgroundTaskRunner)
    manager = _Manager()
    runner.skill_manager = manager
    record = BackgroundTaskRecord(
        task_id="bg_lean",
        title="lean",
        goal_prompt="任务",
        checkpoint={"harness_policy": "lean"},
    )
    runner._schedule_skill_learning(record, [], "summary")
    runner._schedule_pitfall_learning(record, [], "summary", "signal")
    assert manager.skill_calls == 0
    assert manager.pitfall_calls == 0
