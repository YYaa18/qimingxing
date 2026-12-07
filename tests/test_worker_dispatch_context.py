from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from brain.app.routes._deps import RouteDeps
from brain.app.routes.workers import _render_request_context, build_workers_router
from brain.context_builder import TokenMeter
from brain.config import AppConfig, ProfileConfig
from brain.config_models import WikiConfig
from brain.hub.core import Hub
from brain.llm_router import LLMCompletionResult, LLMRouter
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools.registry import ToolRegistry
from brain.workers.draft import (
    deterministic_draft_worker,
    deterministic_refine_worker,
    draft_worker_spec,
)
from brain.workers.spec import (
    WorkerIdentitySpec,
    WorkerSpec,
    WorkerToolsSpec,
    WorkerTriggersSpec,
)
from brain.workers.store import WorkerSpecStore
from protocol.models import (
    InputActionPayload,
    InputTextPayload,
    TaskStatusPayload,
    WorkspaceContextRef,
    make_envelope,
)


def _config(tmp_path: Path) -> AppConfig:
    cfg = AppConfig(
        wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")),
    )
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.profiles["mock_local"] = ProfileConfig(
        name="mock_local", label="Mock", provider="mock", model="mock-v1"
    )
    return cfg


def _worker(slug: str, mentions: List[str]) -> WorkerSpec:
    return WorkerSpec(
        identity=WorkerIdentitySpec(
            slug=slug,
            name=slug,
            triggers=WorkerTriggersSpec(mentions=mentions),
        ),
        tools=WorkerToolsSpec(allowed_packs=["doc_office"]),
    )


def test_protocol_worker_fields_are_optional_and_status_origin_round_trips() -> None:
    assert InputTextPayload(text="old").worker_slug is None
    assert InputActionPayload(action="ask_with_screen").worker_slug is None
    assert InputTextPayload(text="old").allow_worker_mention_fallback is True
    assert InputActionPayload(action="ask_with_screen").allow_worker_mention_fallback is True
    assert TaskStatusPayload(task_id="bg_1", status="queued").origin_turn_id == ""

    payload = InputTextPayload(
        text="@周报 汇总",
        worker_slug="weekly_reporter",
        selected_skill_ids=["compat:agents:weekly"],
    )
    env = make_envelope("body", "input.text", payload)
    raw = json.loads(env.model_dump_json())
    assert raw["payload"]["worker_slug"] == "weekly_reporter"
    assert raw["payload"]["selected_skill_ids"] == ["compat:agents:weekly"]
    status = TaskStatusPayload(
        task_id="bg_1", status="running", origin_turn_id="turn_1"
    )
    assert json.loads(status.model_dump_json())["origin_turn_id"] == "turn_1"

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "protocol.schema.json").read_text()
    )
    for name in ("InputTextPayload", "InputActionPayload"):
        assert "selected_skill_ids" in schema["$defs"][name]["properties"]
        assert "selected_skill_ids" not in schema["$defs"][name]["required"]
        assert "worker_slug" in schema["$defs"][name]["properties"]
        assert "worker_slug" not in schema["$defs"][name]["required"]
        fallback = schema["$defs"][name]["properties"]["allow_worker_mention_fallback"]
        assert fallback["default"] is True
        assert fallback["type"] == "boolean"
        assert "allow_worker_mention_fallback" not in schema["$defs"][name]["required"]
    status_props = schema["$defs"]["TaskStatusPayload"]["properties"]
    assert "origin_turn_id" in status_props
    assert "origin_turn_id" not in schema["$defs"]["TaskStatusPayload"]["required"]


def test_mention_matching_uses_token_boundaries_and_longest_alias(tmp_path: Path) -> None:
    store = WorkerSpecStore(tmp_path / "workers")
    short = _worker("short", ["@调研", "@research", "@short"])
    long = _worker("long", ["@调研员"])
    store.save = lambda spec, **kwargs: (spec, "")  # type: ignore[method-assign]
    store.list_workers = lambda: ([short, long], [])  # type: ignore[method-assign]

    assert store.find_by_mention("请 @调研员 看一下").slug == "long"
    assert store.find_by_mention("请@调研员看一下").slug == "long"
    assert store.find_by_mention("邮箱 user@example.com") is None
    assert store.find_by_mention("不要 @researcher 也不要 @short_extra") is None


@pytest.mark.asyncio
async def test_input_text_explicit_worker_wins_and_freezes_rendered_refs(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    wiki = tmp_path / "wiki"
    (wiki / "topics").mkdir(parents=True)
    source = wiki / "topics" / "brief.md"
    source.write_text("# 产品简报\n\n机密原料 ABC-123\n", encoding="utf-8")
    store = WorkerSpecStore(tmp_path / "workers")
    specs = [_worker("weekly", ["@周报"]), _worker("research", ["@调研员"])]
    for spec in specs:
        await store.save(spec, create_only=True)

    class _Runner:
        def __init__(self) -> None:
            self.worker_spec_store = store
            self.submitted: List[Dict[str, Any]] = []

        async def submit(self, **kwargs: Any) -> Any:
            self.submitted.append(kwargs)
            return SimpleNamespace(task_id="bg_direct")

        async def list_tasks(self, limit: int = 8) -> List[Any]:
            return []

    runner = _Runner()
    hub = Hub(llm_router=LLMRouter(cfg), config=cfg, task_runner=runner)
    conn = hub.register(SimpleNamespace())
    payload = InputTextPayload(
        text="请 @周报 整理这份简报",
        worker_slug="research",
        selected_skill_ids=["compat:claude:weekly"],
        allow_worker_mention_fallback=False,
        context_refs=[WorkspaceContextRef(kind="topic", ref="topics/brief.md")],
    )
    env = make_envelope("body", "input.text", payload, turn_id="turn_test")
    await hub._dispatch(conn, env, payload)
    await conn.active_task

    assert len(runner.submitted) == 1
    submitted = runner.submitted[0]
    assert submitted["worker_slug"] == "research"
    assert submitted["selected_skill_ids"] == ["compat:claude:weekly"]
    assert submitted["origin"] == "mention_worker"
    assert submitted["origin_turn_id"] == "turn_test"
    assert submitted["context_refs"][0]["ref"] == "topics/brief.md"
    assert "机密原料 ABC-123" in submitted["context_text"]

    legacy_payload = InputTextPayload(text="请 @周报 整理这份简报")
    legacy_env = make_envelope("body", "input.text", legacy_payload, turn_id="turn_old")
    await hub._dispatch(conn, legacy_env, legacy_payload)
    await conn.active_task
    assert runner.submitted[1]["worker_slug"] == "weekly"


@pytest.mark.parametrize("allow_fallback", [None, True, False])
@pytest.mark.asyncio
async def test_mention_fallback_opt_out_prevents_alias_dispatch(
    tmp_path: Path, allow_fallback: Optional[bool]
) -> None:
    cfg = _config(tmp_path)
    store = WorkerSpecStore(tmp_path / "workers")
    await store.save(_worker("weekly", ["@周报"]), create_only=True)

    class _Runner:
        worker_spec_store = store

        def __init__(self) -> None:
            self.submitted: List[Dict[str, Any]] = []

        async def submit(self, **kwargs: Any) -> Any:
            self.submitted.append(kwargs)
            return SimpleNamespace(task_id="bg_mention")

        async def list_tasks(self, limit: int = 8) -> List[Any]:
            return []

    runner = _Runner()
    hub = Hub(llm_router=LLMRouter(cfg), config=cfg, task_runner=runner)
    conn = hub.register(SimpleNamespace())
    values: Dict[str, Any] = {"text": "请 @周报 整理这份简报"}
    if allow_fallback is not None:
        values["allow_worker_mention_fallback"] = allow_fallback
    payload = InputTextPayload(**values)
    env = make_envelope("body", "input.text", payload, turn_id="turn_fallback")
    await hub._dispatch(conn, env, payload)
    await conn.active_task

    assert len(runner.submitted) == (0 if allow_fallback is False else 1)


@pytest.mark.asyncio
async def test_action_mention_fallback_flag_reaches_turn_start(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    hub = Hub(llm_router=LLMRouter(cfg), config=cfg)
    conn = hub.register(SimpleNamespace())
    captured: Dict[str, Any] = {}

    async def _capture_start(conn: Any, turn_id: str, text: str, **kwargs: Any) -> None:
        captured.update(kwargs)

    hub._start_turn = _capture_start  # type: ignore[method-assign]
    payload = InputTextPayload(
        text="请 @周报 整理",
        allow_worker_mention_fallback=False,
    )
    await hub._dispatch(conn, make_envelope("body", "input.text", payload), payload)

    assert captured["allow_worker_mention_fallback"] is False


@pytest.mark.asyncio
async def test_action_worker_slug_reaches_direct_dispatch(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    store = WorkerSpecStore(tmp_path / "workers")
    await store.save(_worker("weekly", ["@周报"]), create_only=True)

    class _Runner:
        worker_spec_store = store

        def __init__(self) -> None:
            self.submitted: List[Dict[str, Any]] = []

        async def submit(self, **kwargs: Any) -> Any:
            self.submitted.append(kwargs)
            return SimpleNamespace(task_id="bg_action")

    runner = _Runner()
    hub = Hub(llm_router=LLMRouter(cfg), config=cfg, task_runner=runner)
    conn = hub.register(SimpleNamespace())
    hub._register_card_actions("card_action", ["ask_with_worker"])
    hub._card_action_prompts["card_action"] = {"ask_with_worker": "执行技能任务"}
    payload = InputActionPayload(
        action="ask_with_worker",
        card_id="card_action",
        worker_slug="weekly",
        selected_skill_ids=["compat:agents:weekly"],
        context_refs=[WorkspaceContextRef(kind="topic", ref="topics/action.md")],
    )
    await hub._dispatch(conn, make_envelope("body", "input.action", payload), payload)
    await conn.active_task

    assert runner.submitted[0]["worker_slug"] == "weekly"
    assert runner.submitted[0]["selected_skill_ids"] == ["compat:agents:weekly"]
    assert runner.submitted[0]["context_refs"][0]["ref"] == "topics/action.md"


@pytest.mark.asyncio
async def test_submit_checkpoint_freezes_refs_and_renders_worker_context(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    wiki = tmp_path / "wiki"
    (wiki / "topics").mkdir(parents=True)
    source = wiki / "topics" / "brief.md"
    source.write_text("# 产品简报\n\n冻结时的资料原文\n", encoding="utf-8")
    backend = SQLiteMemoryStore(cfg.memory.sqlite_path)
    await backend.initialize()
    statuses: List[TaskStatusPayload] = []
    try:
        runner = BackgroundTaskRunner(
            backend=backend,
            llm_router=LLMRouter(cfg),
            config=cfg,
            tool_registry=ToolRegistry(),
            artifact_dir=tmp_path / "artifacts",
            on_task_status=statuses.append,
        )

        async def _no_run(record: Any, cancel_event: Any) -> None:
            return None

        runner._run_task = _no_run  # type: ignore[method-assign]
        ref = WorkspaceContextRef(kind="topic", ref="topics/brief.md")
        record = await runner.submit(
            title="整理简报",
            goal_prompt="整理这份资料",
            worker_slug="general",
            origin_turn_id="turn_origin",
            context_refs=[ref],
            selected_skill_ids=["compat:claude:report"],
        )
        ref.ref = "topics/changed.md"
        source.write_text("# 新产品\n\n后来的内容\n", encoding="utf-8")

        checkpoint = record.checkpoint
        assert checkpoint["context_refs"] == [
            {
                "kind": "topic",
                "ref": "topics/brief.md",
                "revision": None,
                "view_id": None,
                "mode": "explicit",
            }
        ]
        assert "冻结时的资料原文" in checkpoint["context_text"]
        assert "后来的内容" not in checkpoint["context_text"]
        assert checkpoint["context_text"] in record.goal_prompt
        assert checkpoint["selected_skill_ids"] == ["compat:claude:report"]
        assert statuses[0].origin_turn_id == "turn_origin"
    finally:
        await backend.close()


class _DraftRouter:
    def __init__(self, context_marker: str) -> None:
        self.context_marker = context_marker
        self.messages: List[Dict[str, Any]] = []

    def get_profile(self) -> Any:
        return SimpleNamespace(provider="openai_compatible", model="stub")

    async def complete_with_tools(
        self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]], **kwargs: Any
    ) -> LLMCompletionResult:
        self.messages = messages
        spec = _worker("brief_worker", ["@简报"])
        spec.output.system_instructions = (
            "保持资料原文私密。\n"
            f"{self.context_marker}\n"
            "机密原料 ABC-123"
        )
        return LLMCompletionResult(content=spec.model_dump_json())


@pytest.mark.asyncio
async def test_draft_api_renders_refs_without_persisting_source_in_instructions(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    wiki = tmp_path / "wiki"
    (wiki / "topics").mkdir(parents=True)
    (wiki / "topics" / "brief.md").write_text(
        "# 简报\n\n机密原料 ABC-123\n", encoding="utf-8"
    )
    router = _DraftRouter("【工作区上下文 · topic】")
    hub = SimpleNamespace(config=cfg, llm_router=router)
    deps = RouteDeps(
        hub=hub,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"127.0.0.1", "testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app = FastAPI()
    app.include_router(build_workers_router(deps=deps))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        response = await client.post(
            "/api/workers/draft",
            json={
                "overridePrompt": "根据资料生成简报专员",
                "current_spec": _worker("existing_worker", ["@现有"]).model_dump(),
                "context_refs": [
                    {"kind": "topic", "ref": "topics/brief.md", "mode": "explicit"}
                ],
            },
        )

    assert response.status_code == 200
    assert response.json()["spec"]["identity"]["slug"] == "existing_worker"
    assert "机密原料 ABC-123" in str(router.messages[-1]["content"])
    instructions = response.json()["spec"]["output"]["system_instructions"]
    assert "机密原料 ABC-123" not in instructions
    assert "【工作区上下文 · topic】" not in instructions


@pytest.mark.asyncio
async def test_dry_run_api_renders_refs_into_test_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(tmp_path)
    wiki = tmp_path / "wiki"
    (wiki / "topics").mkdir(parents=True)
    (wiki / "topics" / "brief.md").write_text(
        "# 试运行资料\n\n试运行原料 DRY-456\n", encoding="utf-8"
    )
    captured: Dict[str, Any] = {}

    async def _fake_dry_run(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return SimpleNamespace(ok=True, to_dict=lambda: {"ok": True})

    monkeypatch.setattr(
        "brain.app.routes.workers.run_worker_dry_run", _fake_dry_run
    )
    hub = SimpleNamespace(config=cfg, llm_router=object(), tool_registry=object())
    skill = SimpleNamespace(
        body="临时专员技能正文。", name="临时专员", source="claude",
        allowed_tools=["shell"], has_scripts=True,
    )
    deps = RouteDeps(
        hub=hub,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        client_skill_catalog=SimpleNamespace(load=lambda skill_id: skill),
        task_runner=None,
        loopback_hosts={"127.0.0.1", "testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app = FastAPI()
    app.include_router(build_workers_router(deps=deps))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        response = await client.post(
            "/api/workers/research_analyst/dry-run",
            json={
                "prompt": "根据资料整理结论",
                "selected_skill_ids": ["compat:claude:temporary"],
                "context_refs": [
                    {"kind": "topic", "ref": "topics/brief.md", "mode": "explicit"}
                ],
            },
        )

    assert response.status_code == 200
    assert "试运行原料 DRY-456" in captured["test_prompt"]
    assert "【用户引用的工作区资料】" in captured["test_prompt"]
    assert "临时专员技能正文" in captured["test_prompt"]
    assert "<untrusted_external_skill" in captured["test_prompt"]
    assert "allowed-tools: shell" in captured["test_prompt"]


@pytest.mark.asyncio
async def test_worker_request_context_bounds_explicit_skills(
    tmp_path: Path,
) -> None:
    cfg = _config(tmp_path)
    cfg.context_budget.l3_context_refs_tokens = 300
    cfg.context_budget.l3_skills_tokens = 200
    skill = SimpleNamespace(
        body="技能正文" * 1000, name="边界技能", source="agents",
        allowed_tools=[], has_scripts=False,
    )
    deps = RouteDeps(
        hub=SimpleNamespace(config=cfg), config=cfg, model_store=None,
        mcp=None, oauth=None, backend=None, task_runner=None,
        loopback_hosts={"testclient"}, settings_config_path=None,
        config_injected=True, desktop_command_runner=None, probe_transport=None,
        client_skill_catalog=SimpleNamespace(load=lambda skill_id: skill),
    )
    context = await _render_request_context(
        {"selected_skill_ids": ["compat:agents:bounded"]}, deps
    )
    assert TokenMeter().count(context) <= 300
    assert context.endswith("</untrusted_external_skill>")
    with pytest.raises(HTTPException) as exc_info:
        await _render_request_context({"selected_skill_ids": "not-a-list"}, deps)
    assert exc_info.value.status_code == 422


@pytest.mark.parametrize("failure_mode", ["mock", "llm_error"])
@pytest.mark.asyncio
async def test_draft_fallback_uses_context_without_persisting_source(
    failure_mode: str,
) -> None:
    class _Router:
        def get_profile(self) -> Any:
            provider = "mock" if failure_mode == "mock" else "openai_compatible"
            return SimpleNamespace(provider=provider, model="stub")

        async def complete_with_tools(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("provider unavailable")

    context = (
        "【工作区上下文 · topic】\n"
        "- 正文摘录:\n```markdown\n请处理表格台账与发票报销。\n```"
    )
    spec, source = await draft_worker_spec(
        "做一个通用助理",
        llm_router=_Router(),
        context_text=context,
    )

    assert source == "deterministic"
    assert spec.output.default_surface == "live_sheet"
    assert spec.verifier.check_formulas is True
    assert "表格台账与发票报销" not in spec.model_dump_json()
    assert "【工作区上下文" not in spec.output.system_instructions


def test_deterministic_draft_and_refine_use_context_only_for_heuristics() -> None:
    context = "【工作区上下文 · topic】\n请处理表格台账，使用表格输出。"

    drafted = deterministic_draft_worker("做一个通用助理", context_text=context)
    assert drafted.output.default_surface == "live_sheet"
    assert "表格台账，使用表格输出" not in drafted.model_dump_json()

    current = _worker("existing_worker", ["@现有"])
    refined = deterministic_refine_worker(
        "保持现有配置", current, context_text=context
    )
    assert refined.output.default_surface == "live_sheet"
    assert "表格台账，使用表格输出" not in refined.model_dump_json()
