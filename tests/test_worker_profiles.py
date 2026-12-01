from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.config_models import WorkerProfilesConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage
from brain.memory import create_memory_backend
from brain.memory.cli import cmd_worker_profiles
from brain.skills.profile_merge import (
    ProfileValidationError,
    apply_tool_policy,
    check_argument_narrowing,
    project_profile,
)
from brain.skills.profile_store import WorkerProfileStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.tools.base import ToolExecutionContext
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.worker import WorkerMandate


def _store(tmp_path: Path, **kwargs: Any) -> WorkerProfileStore:
    return WorkerProfileStore(
        WorkerProfilesConfig(root_dir=str(tmp_path / "profiles"), **kwargs)
    )


def _write_profile(root: Path, profile_id: str, components: Dict[str, Any]) -> None:
    directory = root / profile_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "profile.json").write_text(
        json.dumps(
            {
                "profile_id": profile_id,
                "name": profile_id,
                "components": components,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


class _DispatchRunner:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def submit(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return SimpleNamespace(task_id="bg_profile", title=kwargs.get("title", ""))


def test_task_dispatch_carries_profile_id() -> None:
    runner = _DispatchRunner()
    ctx = ToolExecutionContext(
        turn_id="t", session_id="s", config=AppConfig(), task_runner=runner
    )
    result = asyncio.run(
        TaskDispatchTool().execute(
            {
                "goal": "核对发票并输出报告",
                "packs": ["doc_office"],
                "profile_id": "doc_office_strict",
            },
            ctx,
        )
    )
    assert result.ok is True
    assert runner.calls[0]["mandate"]["profile_id"] == "doc_office_strict"


def test_three_state_merge_absent_null_override_and_array_replace() -> None:
    base = WorkerMandate(
        allowed_packs=["doc_office"],
        max_steps=9,
        max_page_actions=30,
        allowed_domains=["example.com"],
    )
    inherited = project_profile("p", {"packs_and_tools": {}}, base)
    assert inherited.mandate.max_steps == 9
    assert inherited.mandate.allowed_packs == ["doc_office"]

    reset = project_profile("p", {"mandate": {"max_steps": None}}, base)
    assert reset.mandate.max_steps == 24
    assert reset.mandate.max_page_actions == 30

    override = project_profile(
        "p",
        {
            "mandate": {
                "max_steps": 5,
                "require_approval_risks": ["high"],
            }
        },
        base,
    )
    assert override.mandate.max_steps == 5
    assert override.mandate.require_approval_risks == ["high"]


def test_projection_validates_domains_and_unknown_tools() -> None:
    with pytest.raises(ProfileValidationError):
        project_profile("p", {"instructions": {"override": "x"}}, WorkerMandate())
    with pytest.raises(ProfileValidationError):
        project_profile(
            "p",
            {"packs_and_tools": {"disable_tools": ["task_dispatch"]}},
            WorkerMandate(),
        )
    with pytest.raises(ProfileValidationError):
        project_profile(
            "p",
            {
                "packs_and_tools": {
                    "argument_narrowing": {
                        "shell_exec": {"command": {"deny_patterns": ["("]}}
                    }
                }
            },
            WorkerMandate(),
        )
    with pytest.raises(ProfileValidationError):
        project_profile(
            "p", {"mandate": {"browser_mode": "live"}}, WorkerMandate()
        )
    with pytest.raises(ProfileValidationError):
        project_profile(
            "p",
            {"mandate": {"allow_private_browser": True}},
            WorkerMandate(allow_private_browser=False),
        )
    with pytest.raises(ProfileValidationError):
        project_profile(
            "p",
            {"mandate": {"allowed_domains": ["new.example.com"]}},
            WorkerMandate(browser_mode="live", allowed_domains=["old.example.com"]),
        )
    narrowed = project_profile(
        "p",
        {"mandate": {"allowed_domains": ["old.example.com"]}},
        WorkerMandate(browser_mode="live", allowed_domains=["old.example.com"]),
    )
    assert narrowed.mandate.browser_mode == "live"


def test_pinned_skill_modes_and_integrations() -> None:
    projection = project_profile(
        "p",
        {
            "skills": {
                "visibility": "scoped",
                "allowed_tags": ["doc_office"],
                "pinned_skill_ids": [
                    "skill_a",
                    {"skill_id": "skill_b", "evolution_mode": "evolve"},
                ],
            },
            "integrations": {"mcp_servers": ["filesystem"]},
        },
        WorkerMandate(allowed_packs=["doc_office"]),
    )
    assert projection.pinned_skill_ids == ["skill_a", "skill_b"]
    assert projection.pinned_skill_modes["skill_b"] == "evolve"
    assert projection.skill_visibility == "scoped"
    assert "mcp:filesystem" in projection.mandate.allowed_packs


def test_profile_store_path_safety_and_seed_preservation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.ensure()
    seeded = store.load("doc_office_strict")
    assert seeded.seed is True
    assert seeded.path.endswith("profile.json")

    with pytest.raises(ProfileValidationError):
        store.load("../escape")
    with pytest.raises(ProfileValidationError):
        store.load("does_not_exist")

    # A user edit to a seeded profile must survive the next ensure() seed pass.
    target = Path(seeded.path)
    doc = json.loads(target.read_text(encoding="utf-8"))
    doc["components"]["instructions"]["append_worker_prompt"] = "用户自定义约束"
    target.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    store.ensure()
    assert store.load("doc_office_strict").components["instructions"][
        "append_worker_prompt"
    ] == "用户自定义约束"


def test_profile_store_rejects_symlink_escape(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.ensure()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "profile.json").write_text(
        json.dumps({"profile_id": "linked", "components": {}}), encoding="utf-8"
    )
    (store.root / "linked").symlink_to(outside)
    with pytest.raises(ProfileValidationError):
        store.load("linked")


class _NamedTool:
    def __init__(self, name: str) -> None:
        self.name = name


class _Registry:
    def __init__(self, names: List[str]) -> None:
        self._tools = {name: _NamedTool(name) for name in names}

    def register(self, tool: Any) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Any:
        return self._tools.get(name)

    def list_tools(self) -> List[Any]:
        return list(self._tools.values())


def test_profile_empty_packs_never_fall_back_to_full_worker_surface() -> None:
    runner = object.__new__(BackgroundTaskRunner)
    runner.tool_registry = build_default_tool_registry(AppConfig())
    record = SimpleNamespace(mandate={"allowed_packs": []})
    names = {
        tool.name
        for tool in runner._build_sub_registry(record, strict_packs=True).list_tools()
    }
    assert names == {"ask_user"}


def test_tool_policy_is_registry_local_and_narrowing_blocks() -> None:
    projection = project_profile(
        "p",
        {
            "packs_and_tools": {
                "disable_tools": ["shell_exec"],
                "enable_tools": ["python_sandbox"],
                "argument_narrowing": {
                    "python_sandbox": {
                        "code": {
                            "deny_patterns": ["open\\s*\\("],
                            "max_chars": 40,
                        }
                    }
                },
            }
        },
        WorkerMandate(allowed_packs=["doc_office"]),
    )
    full = _Registry(["shell_exec", "python_sandbox"])
    registry = _Registry(["shell_exec"])
    apply_tool_policy(registry, projection, full)
    assert registry.get("shell_exec") is None
    assert registry.get("python_sandbox") is not None
    # The source registry is untouched, so the next task cannot inherit the
    # previous profile's tool narrowing state.
    assert full.get("shell_exec") is not None

    assert check_argument_narrowing(
        "python_sandbox",
        {"code": "open('/tmp/x', 'w').write('x')"},
        projection.argument_narrowing,
    )
    assert check_argument_narrowing(
        "python_sandbox",
        {"code": "print(1)"},
        projection.argument_narrowing,
    ) is None


class _CaptureRouter(LLMRouter):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
    ) -> LLMCompletionResult:
        self.messages.append([dict(message) for message in messages])
        return LLMCompletionResult(
            content="已完成只读核对。",
            tool_calls=[],
            usage=LLMUsage(
                prompt_tokens=100,
                completion_tokens=20,
                total_tokens=120,
                model="mock",
                profile="mock_local",
                provider="mock",
            ),
        )


async def test_worker_profile_cli_export_validate_import(
    tmp_path: Path, capsys: Any
) -> None:
    cfg = AppConfig()
    cfg.tools.worker_profiles.root_dir = str(tmp_path / "cli_profiles")
    cfg.tools.worker_profiles.allow_shared_import = True
    assert await cmd_worker_profiles(cfg, action="list") == 0
    assert "doc_office_strict" in capsys.readouterr().out

    exported = tmp_path / "exported.json"
    assert (
        await cmd_worker_profiles(
            cfg, action="export", profile_id="doc_office_strict", path=str(exported)
        )
        == 0
    )
    assert exported.is_file()
    assert await cmd_worker_profiles(
        cfg, action="validate", profile_id="doc_office_strict"
    ) == 0

    payload = json.loads(exported.read_text(encoding="utf-8"))
    payload["profile_id"] = "imported_strict"
    target = tmp_path / "imported.json"
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert await cmd_worker_profiles(cfg, action="import", path=str(target)) == 0
    assert WorkerProfileStore(cfg.tools.worker_profiles).load(
        "imported_strict"
    ).profile_id == "imported_strict"


async def test_worker_runtime_applies_profile_checkpoint_and_prompt(tmp_path: Path) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / "profiles_runtime.db")
    cfg.tools.worker_profiles.root_dir = str(tmp_path / "profiles")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    _write_profile(
        tmp_path / "profiles",
        "strict_readonly",
        {
            "packs_and_tools": {"allowed_packs": ["doc_office"]},
            "mandate": {"max_steps": 4},
            "instructions": {"append_worker_prompt": "只读核对，不修改源文件。"},
            "verifier": {"acceptance_criteria": ["给出每个文件的核对结论"]},
        },
    )
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _CaptureRouter(cfg)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts",
    )
    try:
        record = await runner.submit(
            title="只读核对",
            goal_prompt="核对目录中的文件",
            source_session_id="s1",
            packs=["doc_office"],
            mandate={"profile_id": "strict_readonly"},
        )
        for _ in range(80):
            task = await runner.get_task(record.task_id)
            if task is not None and task.status in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)
        task = await runner.get_task(record.task_id)
        assert task is not None
        assert task.status == "completed", task.error_message
        assert task.checkpoint["worker_profile"]["profile_id"] == "strict_readonly"
        assert task.checkpoint["effective_mandate"]["max_steps"] == 4
        assert any(
            "[WorkerProfile:strict_readonly 执行约束]" in str(message.get("content"))
            for message in router.messages[0]
        )
    finally:
        await runner.shutdown()
        await backend.close()


async def test_invalid_profile_fails_task_closed(tmp_path: Path) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / "profiles_invalid.db")
    cfg.tools.worker_profiles.root_dir = str(tmp_path / "profiles")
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
            title="坏配置",
            goal_prompt="执行",
            packs=["doc_office"],
            mandate={"profile_id": "missing_profile"},
        )
        for _ in range(80):
            task = await runner.get_task(record.task_id)
            if task is not None and task.status == "failed":
                break
            await asyncio.sleep(0.05)
        task = await runner.get_task(record.task_id)
        assert task is not None
        assert task.status == "failed"
        assert "WorkerProfile" in (task.error_message or "")
    finally:
        await runner.shutdown()
        await backend.close()
