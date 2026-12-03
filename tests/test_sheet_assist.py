from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.sheet import build_sheet_router
from brain.config import AppConfig
from brain.config_models import ProfileConfig, WikiConfig
from brain.sheet.assist import build_sheet_assist_context
from brain.sheet.store import SheetStore
from brain.tools.base import Tool, ToolResult
from brain.tools.executor import ToolLoopResult
from brain.tools.registry import ToolRegistry


def _raw() -> dict:
    return {
        "schema_version": 1,
        "title": "项目跟踪",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "status", "name": "状态", "type": "select", "options": ["进行中", "已完成"]},
                {"column_id": "amount", "name": "金额", "type": "currency"},
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [
            {"row_id": "r1", "name": "项目甲", "status": "进行中", "amount": "1200"},
            {"row_id": "r2", "name": "项目乙", "status": "已完成", "amount": "800"},
        ],
    }


def _table(tmp_path: Path):
    store = SheetStore(tmp_path / "wiki" / "sheets")
    table = store.save_table("projects.qtable.json", _raw(), base_revision="")
    return store, table


def _client(tmp_path: Path, *, hub) -> TestClient:
    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))
    app = FastAPI()
    deps = RouteDeps(
        hub=hub,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app.include_router(build_sheet_router(deps=deps))
    return TestClient(app)


def _events(response) -> list[dict]:
    return [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def test_sheet_assist_context_is_server_sourced_and_bounded(tmp_path: Path) -> None:
    _store, table = _table(tmp_path)
    context, selected_text = build_sheet_assist_context(
        table,
        selection={
            "row_ids": ["r1"],
            "column_ids": ["status"],
            "selected_text": "进行中",
        },
        active_view="all",
        client_revision="stale123",
    )
    assert '"row_id":"r1"' in context
    assert '"name":"项目甲"' in context
    assert '"column_id":"status"' in context
    assert "stale123" in context
    assert table.revision in context
    assert "sheet_propose_diff" in context
    assert selected_text == "进行中"


class _FakeProfile:
    name = "test_profile"


class _FakeRouter:
    def __init__(self, revision: str) -> None:
        self.revision = revision

    def get_profile(self):
        return _FakeProfile()

    async def stream_chat(self, messages, *, profile_name=None):
        assert profile_name == "test_profile"
        assert any("AI 智能表" in message["content"] for message in messages)
        assert any(
            self.revision in message.get("content", "")
            for message in messages
            if isinstance(message.get("content"), str)
        )
        yield "建议把"
        yield "项目甲标记为已完成。"


@pytest.mark.asyncio
async def test_sheet_assist_sse_uses_sheet_prompt(tmp_path: Path) -> None:
    _store, table = _table(tmp_path)

    class _FakeHub:
        llm_router = _FakeRouter(table.revision)

    client = _client(tmp_path, hub=_FakeHub())
    response = client.post(
        "/api/sheet/assist",
        json={
            "path": table.path,
            "base_revision": table.revision,
            "prompt": "帮我分析这张表",
            "selection": {"row_ids": ["r1"], "column_ids": ["status"]},
            "active_view": "all",
            "history": [{"role": "user", "content": "先看项目甲"}],
        },
    )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers.get("content-type", "")
    events = _events(response)
    deltas = "".join(event["text"] for event in events if event.get("type") == "delta")
    done = [event for event in events if event.get("type") == "done"]
    assert deltas == "建议把项目甲标记为已完成。"
    assert len(done) == 1


@pytest.mark.asyncio
async def test_sheet_assist_tool_loop_marks_proposal_staged(tmp_path: Path) -> None:
    _store, table = _table(tmp_path)

    class _FakeSheetTool(Tool):
        name = "sheet_propose_diff"
        description = "propose sheet diff"
        parameters_schema = {"type": "object", "properties": {}}

        async def execute(self, args, ctx):
            return ToolResult(ok=True, output="staged")

    class _FakeExecutor:
        def __init__(self) -> None:
            self.messages = []
            self.tool_names = []

        async def run(
            self,
            *,
            messages,
            registry,
            ctx,
            profile_name=None,
            on_text_delta=None,
            max_context_tokens=None,
            tools_schema=None,
            on_server_tool_event=None,
        ):
            self.messages = messages
            self.tool_names = [tool.name for tool in registry.list_tools()]
            await ctx.emit_status("completed", "sheet_propose_diff", "已生成智能表提案", 1, None)
            if on_text_delta is not None:
                await on_text_delta("已生成修改提案，请在提案抽屉审阅。")
            return ToolLoopResult(final_text="已生成修改提案，请在提案抽屉审阅。")

    registry = ToolRegistry()
    registry.register(_FakeSheetTool())
    executor = _FakeExecutor()

    class _FakeRouterWithTools:
        def get_profile(self):
            return ProfileConfig(
                name="deepseek_chat",
                label="DeepSeek",
                provider="openai_compatible",
                provider_id="deepseek",
                model="deepseek-chat",
            )

    class _FullHub:
        llm_router = _FakeRouterWithTools()
        tool_registry = registry
        tool_executor = executor
        router_include_mcp = False
        router_extra_tool_names = set()
        context_builder = None

    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))
    cfg.tools.enabled = True
    app = FastAPI()
    deps = RouteDeps(
        hub=_FullHub(),
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app.include_router(build_sheet_router(deps=deps))
    client = TestClient(app)

    response = client.post(
        "/api/sheet/assist",
        json={
            "path": table.path,
            "base_revision": table.revision,
            "prompt": "把项目甲改为已完成",
            "selection": {"row_ids": ["r1"]},
        },
    )
    assert response.status_code == 200
    events = _events(response)
    done = next(event for event in events if event.get("type") == "done")
    assert done["diff_staged"] is True
    assert "sheet_propose_diff" in executor.tool_names
    assert any(table.revision in message.get("content", "") for message in executor.messages)
    assert any("AI 智能表" in message.get("content", "") for message in executor.messages)
