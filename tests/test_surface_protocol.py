from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.wiki import build_wiki_router
from brain.config import AppConfig
from brain.config_models import WikiConfig
from brain.hub.connection import ClientConnection
from brain.hub.core import Hub
from brain.llm_router import LLMRouter
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.platform import SurfaceActionResult, SurfaceBroker
from brain.tools.base import ToolExecutionContext
from brain.tools.surface_tools import DocProposeDiffTool
from brain.tools.ui_control import OpenQimingxingUITool
from brain.wiki.store import RevisionConflictError, WikiStore, compute_body_revision
from protocol.models import (
    ClientCapabilities,
    PROTOCOL_VERSION,
    SurfaceActionPayload,
    SurfaceActionResultPayload,
    SurfaceContextChangedPayload,
    SystemHelloPayload,
    make_envelope,
    parse_envelope,
    parse_payload,
)


class _FakeWebSocket:
    def __init__(self, *, fail_send: bool = False) -> None:
        self.sent: List[Dict[str, Any]] = []
        self.fail_send = fail_send

    async def send_text(self, text: str) -> None:
        if self.fail_send:
            raise RuntimeError("socket closed")
        self.sent.append(json.loads(text))


def _make_conn(
    client_id: str,
    *,
    role: str = "body",
    client_type: str = "body_macos",
    surfaces: List[str] | None = None,
    native_desktop: bool = True,
    fail_send: bool = False,
) -> tuple[ClientConnection, _FakeWebSocket]:
    ws = _FakeWebSocket(fail_send=fail_send)
    conn = ClientConnection(
        client_id=client_id,
        websocket=ws,  # type: ignore[arg-type]
        role=role,  # type: ignore[arg-type]
        client_type=client_type,
        capabilities=ClientCapabilities(
            native_desktop=native_desktop,
            surfaces=list(surfaces or []),
        ),
    )
    return conn, ws


def test_protocol_v1_surface_models_and_legacy_compat() -> None:
    assert PROTOCOL_VERSION == "1.0"

    legacy = SystemHelloPayload.model_validate(
        {
            "client_name": "legacy-shell",
            "role": "body",
            "capabilities": ["mirror_turns", "native_desktop"],
        }
    )
    assert legacy.capabilities.surfaces == []

    modern = SystemHelloPayload.model_validate(
        {
            "client_name": "macos-shell",
            "role": "body",
            "capabilities": {
                "native_desktop": True,
                "surfaces": ["live_doc", "live_doc", " "],
            },
        }
    )
    assert modern.capabilities.surfaces == ["live_doc"]

    ctx_env = make_envelope(
        "body",
        "surface.context_changed",
        SurfaceContextChangedPayload(
            doc_path="topics/arch.md",
            doc_title="架构",
            doc_revision="abcdef123456",
            heading_path=["架构", "协议"],
            selection={"from": 10, "to": 25, "selected_text": "hello world"},  # type: ignore[arg-type]
            surrounding_excerpt="context excerpt",
        ),
    )
    parsed_ctx = parse_payload(parse_envelope(ctx_env.model_dump_json()))
    assert isinstance(parsed_ctx, SurfaceContextChangedPayload)
    assert parsed_ctx.selection is not None
    assert parsed_ctx.selection.from_pos == 10
    assert parsed_ctx.selection.selected_text == "hello world"

    act_env = make_envelope(
        "brain",
        "surface.action",
        SurfaceActionPayload(
            request_id="sact_1",
            action="doc.propose_diff",
            args={"doc_path": "topics/arch.md"},
        ),
    )
    assert isinstance(parse_payload(parse_envelope(act_env.model_dump_json())), SurfaceActionPayload)

    res_env = make_envelope(
        "body",
        "surface.action_result",
        SurfaceActionResultPayload(
            request_id="sact_1",
            action="doc.propose_diff",
            ok=True,
            status="staged",
            data={"staged_hunks": 1},
        ),
    )
    assert isinstance(parse_payload(parse_envelope(res_env.model_dump_json())), SurfaceActionResultPayload)


def test_compute_body_revision_normalizes_line_endings() -> None:
    r_lf = compute_body_revision("# Title\n\nLine 1\n")
    r_crlf = compute_body_revision("# Title\r\n\r\nLine 1\r\n")
    assert len(r_lf) == 12
    assert r_lf == r_crlf


@pytest.mark.asyncio
async def test_wiki_store_update_page_preserves_frontmatter_and_checks_revision(tmp_path: Path) -> None:
    backend = SQLiteMemoryStore(tmp_path / "memory.sqlite")
    await backend.initialize()
    cfg = WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki"))
    store = WikiStore(cfg, backend, root_dir=cfg.root_dir)
    store.ensure()

    await store.write_page(
        "topics/arch.md",
        "# 架构\n\n初始内容 [[sources/s1.md]]",
        frontmatter={"title": "架构笔记", "tags": ["arch"], "private": True, "custom_key": "keep-me"},
    )
    page = await store.read_page("topics/arch.md")
    rev1 = page["revision"]
    assert len(rev1) == 12
    assert page["frontmatter"]["custom_key"] == "keep-me"

    updated = await store.update_page(
        "topics/arch.md",
        "# 架构\n\n新内容关键词ZXQ [[topics/next.md|下一步]]",
        base_revision=rev1,
        title="架构笔记 v2",
    )
    assert updated["revision"] != rev1
    assert updated["title"] == "架构笔记 v2"
    assert updated["private"] is True
    assert updated["frontmatter"]["custom_key"] == "keep-me"
    assert updated["frontmatter"]["tags"] == ["arch"]

    # FTS & wikilink index updated
    hits = await store.search("关键词ZXQ")
    assert any(h["path"] == "topics/arch.md" for h in hits)
    links = await store.neighbors("topics/arch.md")
    assert any(link["dst_path"] == "topics/next.md" for link in links)

    # Stale base_revision must raise RevisionConflictError
    with pytest.raises(RevisionConflictError) as exc_info:
        await store.update_page(
            "topics/arch.md",
            "# 覆盖尝试",
            base_revision=rev1,
        )
    assert exc_info.value.current_revision == updated["revision"]

    # WikiReadTool must not duplicate H1 when body already starts with "# "
    from brain.tools.wiki_tools import WikiReadTool

    cfg_read = AppConfig()
    cfg_read.wiki = cfg
    read_ctx = ToolExecutionContext(
        turn_id="t_read",
        session_id="s_read",
        config=cfg_read,
        memory_backend=backend,
    )
    read_res = await WikiReadTool().execute({"path": "topics/arch.md"}, read_ctx)
    assert read_res.ok is True
    assert read_res.output.count("# 架构") == 1
    assert updated["revision"] in read_res.output
    await backend.close()


def test_http_put_wiki_page_optimistic_lock(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.wiki = WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki"))
    store = WikiStore(cfg.wiki, None, root_dir=cfg.wiki.root_dir)
    store.ensure()
    asyncio.run(
        store.write_page(
            "topics/demo.md",
            "# Demo\n\nBody v1",
            frontmatter={"title": "Demo", "private": False, "owner": "alice"},
        )
    )

    app = FastAPI()
    deps = RouteDeps(
        hub=None,
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"127.0.0.1", "localhost", "::1", "testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
        wiki_store=store,
    )
    app.include_router(build_wiki_router(deps=deps))

    client = TestClient(app)
    get_res = client.get("/api/wiki/page", params={"path": "topics/demo.md"})
    assert get_res.status_code == 200
    rev1 = get_res.json()["revision"]

    put_ok = client.put(
        "/api/wiki/page",
        json={
            "path": "topics/demo.md",
            "markdown": "# Demo\n\nBody v2",
            "base_revision": rev1,
            "tags": ["live", "doc"],
        },
    )
    assert put_ok.status_code == 200
    body_v2 = put_ok.json()
    assert body_v2["revision"] != rev1
    assert body_v2["frontmatter"]["owner"] == "alice"
    assert body_v2["frontmatter"]["tags"] == ["live", "doc"]

    # Stale base_revision -> HTTP 409 Conflict
    put_conflict = client.put(
        "/api/wiki/page",
        json={
            "path": "topics/demo.md",
            "markdown": "# Demo\n\nStale overwrite",
            "base_revision": rev1,
        },
    )
    assert put_conflict.status_code == 409
    assert put_conflict.json()["current_revision"] == body_v2["revision"]

    # POST /api/wiki/page creates collision-free doc & syncs title from edited H1
    c1 = client.post("/api/wiki/page", json={"title": "", "kind": "topic"})
    assert c1.status_code == 201
    doc1 = c1.json()
    assert doc1["path"].startswith("topics/")
    assert doc1["title"] == "未命名文档"
    assert len(doc1["revision"]) == 12

    c2 = client.post("/api/wiki/page", json={"title": "", "kind": "topic"})
    assert c2.status_code == 201
    assert c2.json()["path"] != doc1["path"]

    # Editing H1 via PUT automatically updates the page title (Notion-style)
    renamed = client.put(
        "/api/wiki/page",
        json={
            "path": doc1["path"],
            "markdown": "# 我的产品路线图\n\n第一阶段目标。",
            "base_revision": doc1["revision"],
        },
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "我的产品路线图"

    # Deleting H1 and leaving only prose derives title from first prose line (not raw timestamp stem)
    prose_only = client.put(
        "/api/wiki/page",
        json={
            "path": doc1["path"],
            "markdown": "从前有一座靠海的古老灯塔，每到雨夜就会亮起。",
            "base_revision": renamed.json()["revision"],
        },
    )
    assert prose_only.status_code == 200
    assert prose_only.json()["title"].startswith("从前有一座靠海的古老灯塔")

    # Journal creation is idempotent for today
    j1 = client.post("/api/wiki/page", json={"kind": "journal"})
    j2 = client.post("/api/wiki/page", json={"kind": "journal"})
    assert j1.status_code == 201
    assert j1.json()["path"] == j2.json()["path"]

    # User Workspace doc kind (`docs/`) + explicit origin tagging (`user` vs `ai`)
    u_doc = client.post("/api/wiki/page", json={"title": "季度规划", "kind": "doc", "origin": "user"})
    assert u_doc.status_code == 201
    u_payload = u_doc.json()
    assert u_payload["path"].startswith("docs/")
    assert u_payload["kind"] == "doc"
    assert u_payload["origin"] == "user"

    ai_doc = client.post(
        "/api/wiki/page",
        json={"title": "调研摘要", "kind": "doc", "origin": "ai", "markdown": "# 调研摘要\n\n要点一"},
    )
    assert ai_doc.status_code == 201
    assert ai_doc.json()["origin"] == "ai"

    docs_index = client.get("/api/wiki/index", params={"kind": "doc"})
    assert docs_index.status_code == 200
    origins_by_path = {item["path"]: item["origin"] for item in docs_index.json()["items"]}
    assert origins_by_path[u_payload["path"]] == "user"
    assert origins_by_path[ai_doc.json()["path"]] == "ai"

    # DELETE /api/wiki/page deletes safely, updates index, rejects protected paths
    bad_del = client.delete("/api/wiki/page", params={"path": "index.md"})
    assert bad_del.status_code == 400
    escape_del = client.delete("/api/wiki/page", params={"path": "../secret.md"})
    assert escape_del.status_code == 400

    ok_del = client.delete("/api/wiki/page", params={"path": u_payload["path"]})
    assert ok_del.status_code == 200
    delete_body = ok_del.json()
    assert delete_body["deleted"] is True
    assert delete_body["path"] == u_payload["path"]
    assert delete_body["trashed_path"].startswith(".trash/")

    # Deleting again returns 404, and index no longer lists deleted doc
    missing_del = client.delete("/api/wiki/page", params={"path": u_payload["path"]})
    assert missing_del.status_code == 404
    after_docs = client.get("/api/wiki/index", params={"kind": "doc"}).json()["items"]
    assert all(item["path"] != u_payload["path"] for item in after_docs)

    # Asset upload (JSON base64 + multipart) & safe loopback streaming
    import base64
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-content"
    up_img = client.post(
        "/api/wiki/asset",
        json={
            "filename": "architecture-demo.png",
            "data_base64": base64.b64encode(png_bytes).decode("ascii"),
        },
    )
    assert up_img.status_code == 201
    img_info = up_img.json()
    assert img_info["media_type"] == "image"
    assert img_info["path"].startswith("assets/")
    assert img_info["url"].startswith("/api/wiki/asset/")

    fetched = client.get(img_info["url"])
    assert fetched.status_code == 200
    assert fetched.content == png_bytes

    # Audio upload via multipart & disallowed extension rejected
    up_audio = client.post(
        "/api/wiki/asset",
        files={"file": ("meeting-note.m4a", b"fake-m4a-audio", "audio/mp4")},
    )
    assert up_audio.status_code == 201
    assert up_audio.json()["media_type"] == "audio"

    bad_ext = client.post(
        "/api/wiki/asset",
        json={"filename": "script.sh", "data_base64": base64.b64encode(b"echo hi").decode("ascii")},
    )
    assert bad_ext.status_code == 400
    bad_path = client.get("/api/wiki/asset/../../etc/passwd")
    assert bad_path.status_code in (400, 404)


def test_wiki_inline_assist_sse_streams_deltas(tmp_path: Path) -> None:
    store = WikiStore(WikiConfig(enabled=True, root_dir=str(tmp_path)))
    store.ensure()
    asyncio.run(
        store.write_page(
            "docs/roadmap.md",
            "# 路线图\n\n第一阶段先落地文档内 AI 协同。",
            frontmatter={"title": "路线图", "origin": "user"},
        )
    )

    class _FakeProfile:
        name = "test_profile"

    class _FakeRouter:
        def get_profile(self):
            return _FakeProfile()

        async def stream_chat(self, messages, *, profile_name=None):
            assert profile_name == "test_profile"
            assert any("路线图" in m["content"] for m in messages)
            yield "建议补充："
            yield "本地离线优先架构。"

    class _FakeHub:
        llm_router = _FakeRouter()

    app = FastAPI()
    deps = RouteDeps(
        hub=_FakeHub(),
        config=AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path))),
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"127.0.0.1", "localhost", "::1", "testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
        wiki_store=store,
    )
    app.include_router(build_wiki_router(deps=deps))
    client = TestClient(app)

    res = client.post(
        "/api/wiki/inline-assist",
        json={
            "doc_path": "docs/roadmap.md",
            "doc_title": "路线图",
            "markdown": "# 路线图\n\n第一阶段先落地文档内 AI 协同。",
            "selected_text": "",
            "instruction": "续写一段",
            "preset": "continue",
            "history": [],
        },
    )
    assert res.status_code == 200
    assert "text/event-stream" in res.headers.get("content-type", "")
    events = [
        json.loads(line[len("data: ") :])
        for line in res.text.splitlines()
        if line.startswith("data: ")
    ]
    deltas = [ev["text"] for ev in events if ev.get("type") == "delta"]
    done = [ev for ev in events if ev.get("type") == "done"]
    assert "".join(deltas) == "建议补充：本地离线优先架构。"
    assert len(done) == 1
    assert done[0]["text"] == "建议补充：本地离线优先架构。"


def test_wiki_inline_assist_full_context_and_tool_loop(tmp_path: Path) -> None:
    from brain.context_builder import ContextBuilder
    from brain.memory.models import MemoryFact, MemorySkill
    from brain.tools.base import Tool, ToolResult
    from brain.tools.executor import ToolLoopResult
    from brain.tools.registry import ToolRegistry
    from brain.wiki.inline_assist import should_enable_inline_tools

    # Pure local writing presets (polish/continue) stay on fast path; research/cross-doc/cite enable tools
    assert should_enable_inline_tools(preset="polish", selected_text="一段原文", instruction="润色") is False
    assert should_enable_inline_tools(preset="continue", selected_text="", instruction="续写") is False
    assert should_enable_inline_tools(preset="custom", selected_text="一段原文", instruction="查一下资料") is True
    assert should_enable_inline_tools(preset="continue", selected_text="", instruction="结合知识库续写") is True

    store = WikiStore(WikiConfig(enabled=True, root_dir=str(tmp_path)))
    store.ensure()
    asyncio.run(
        store.write_page(
            "topics/eventkit-migration.md",
            "# EventKit 权限迁移\n\nmacOS Sequoia 日历授权需要完整权限声明。",
            frontmatter={"title": "EventKit 权限迁移", "origin": "ai"},
        )
    )
    asyncio.run(
        store.write_page(
            "docs/blank-draft.md",
            "# 新建空白文档\n\n",
            frontmatter={"title": "新建空白文档", "origin": "user"},
        )
    )

    class _FakeSession:
        session_id = "sess_main"
        rolling_summary = "刚才在主对话讨论了 EventKit 权限迁移方案。"
        last_summarized_msg_id = 0

    class _FakeMsg:
        def __init__(self, role: str, content: str) -> None:
            self.role = role
            self.content = content

    class _FakeMemoryBackend:
        async def get_or_create_active_session(self):
            return _FakeSession()

        async def get_messages(self, session_id, *, after_msg_id=0, limit=20):
            return [_FakeMsg("user", "我们把日历迁移到 EventKit"), _FakeMsg("assistant", "已记录 EventKit 方案")]

        async def list_facts(self, *, status="active", limit=30):
            return [
                MemoryFact(
                    fact_id="f1",
                    category="preference",
                    content="偏好克制简洁的书面表达",
                )
            ]

        async def list_categories(self):
            return []

    class _FakeRetriever:
        async def search(self, query, *, top_k=5, exclude_fact_ids=None):
            return ([], 1.2)

    class _FakeSkillManager:
        async def recall_skills(self, query):
            return [
                MemorySkill(
                    skill_id="sk1",
                    name="文档写作规范",
                    trigger_intent="编写技术文档",
                    steps_json='["先写结论"]',
                    anti_patterns_json='["避免空话"]',
                )
            ]

    class _FakeWikiSearchTool(Tool):
        name = "wiki_search"
        description = "search wiki"
        parameters_schema = {"type": "object", "properties": {}}

        async def execute(self, args, ctx):
            return ToolResult(ok=True, output="found")

    class _FakeDiffTool(Tool):
        name = "doc_propose_diff"
        description = "propose diff"
        parameters_schema = {"type": "object", "properties": {}}

        async def execute(self, args, ctx):
            return ToolResult(ok=True, output="staged")

    class _FakeExecutor:
        def __init__(self) -> None:
            self.captured_messages = []
            self.captured_tool_names = []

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
            self.captured_messages = messages
            self.captured_tool_names = [t.name for t in registry.list_tools()]
            await ctx.emit_status("running", "wiki_search", "正在检索知识库…", 1, None)
            await ctx.emit_status("completed", "wiki_search", "检索完成", 1, None)
            await ctx.emit_status("completed", "doc_propose_diff", "已生成修订建议", 2, None)
            if on_text_delta is not None:
                await on_text_delta("已结合 EventKit 权限迁移资料完成补充。")
            return ToolLoopResult(final_text="已结合 EventKit 权限迁移资料完成补充。")

    from brain.config_models import ProfileConfig

    class _FakeRouter:
        def get_profile(self):
            return ProfileConfig(
                name="deepseek_chat",
                label="DeepSeek",
                provider="openai_compatible",
                provider_id="deepseek",
                model="deepseek-chat",
            )

    registry = ToolRegistry()
    registry.register(_FakeWikiSearchTool())
    registry.register(_FakeDiffTool())
    executor = _FakeExecutor()

    class _FullHub:
        llm_router = _FakeRouter()
        memory_backend = _FakeMemoryBackend()
        memory_retriever = _FakeRetriever()
        skill_manager = _FakeSkillManager()
        context_builder = ContextBuilder()
        context_store = None
        tool_registry = registry
        tool_executor = executor
        router_include_mcp = False
        router_extra_tool_names = set()
        clients = {}

    cfg = AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path)))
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
        loopback_hosts={"127.0.0.1", "localhost", "::1", "testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
        wiki_store=store,
    )
    app.include_router(build_wiki_router(deps=deps))
    client = TestClient(app)

    res = client.post(
        "/api/wiki/inline-assist",
        json={
            "doc_path": "docs/blank-draft.md",
            "doc_title": "新建空白文档",
            "markdown": "# 新建空白文档\n\n",
            "selected_text": "",
            "instruction": "结合刚才聊的 EventKit 权限迁移帮我起草一节",
            "preset": "custom",
            "history": [],
        },
    )
    assert res.status_code == 200
    events = [
        json.loads(line[len("data: ") :])
        for line in res.text.splitlines()
        if line.startswith("data: ")
    ]
    meta = next(ev for ev in events if ev["type"] == "meta")
    assert meta["facts_count"] == 1
    assert meta["skills_count"] == 1
    assert meta["wiki_count"] >= 1
    assert meta["tools_enabled"] is True

    statuses = [ev for ev in events if ev["type"] == "status"]
    assert any(ev["tool"] == "wiki_search" and ev["status"] == "running" for ev in statuses)

    done = next(ev for ev in events if ev["type"] == "done")
    assert done["diff_staged"] is True
    assert "EventKit" in done["text"]

    # Verify L1 fact, rolling summary, recent main chat, skill, and auto-recalled wiki page all reached LLM
    joined_prompt = "\n".join(str(m.get("content", "")) for m in executor.captured_messages)
    assert "偏好克制简洁的书面表达" in joined_prompt
    assert "EventKit 权限迁移" in joined_prompt
    assert "刚才在主对话讨论了" in joined_prompt
    assert "文档写作规范" in joined_prompt
    assert set(executor.captured_tool_names) == {"wiki_search", "doc_propose_diff"}


@pytest.mark.asyncio
async def test_surface_broker_rpc_sender_validation_outbox_and_disconnect() -> None:
    conn1, ws1 = _make_conn("c1", surfaces=["live_doc"])
    conn2, _ws2 = _make_conn("c2", surfaces=["live_doc"])
    clients = {"c1": conn1, "c2": conn2}
    broker = SurfaceBroker(clients_provider=lambda: clients.values(), default_timeout_sec=2.0)

    # Context update + L3 redaction + active=False clear
    broker.update_context(
        "c1",
        SurfaceContextChangedPayload(
            doc_path="topics/arch.md",
            doc_title="架构",
            doc_revision="rev111222333",
            heading_path=["架构", "安全"],
            selection={"from": 1, "to": 20, "selected_text": "token=sk-secret123"},  # type: ignore[arg-type]
            surrounding_excerpt="正文摘录",
        ),
    )
    l3 = broker.format_l3_context(
        preferred_client_id="c1",
        redact_fn=lambda s: s.replace("sk-secret123", "[REDACTED]"),
    )
    assert "topics/arch.md" in l3
    assert "rev111222333" in l3
    assert "[REDACTED]" in l3
    assert "sk-secret123" not in l3

    # Happy round-trip + reject spoofed client_id without popping
    async def _run_call() -> SurfaceActionResult:
        return await broker.invoke_action(
            "live_doc",
            "doc.propose_diff",
            {"doc_path": "topics/arch.md"},
            preferred_client_id="c1",
        )

    task = asyncio.create_task(_run_call())
    await asyncio.sleep(0.02)
    assert len(ws1.sent) == 1
    req_id = ws1.sent[0]["payload"]["request_id"]

    # Wrong client_id must be ignored and must not clear pending
    spoof = SurfaceActionResultPayload(request_id=req_id, ok=True, status="staged")
    assert broker.handle_result(spoof, client_id="c2") is False
    assert broker.pending_count() == 1

    # Genuine client resolves cleanly
    assert broker.handle_result(spoof, client_id="c1") is True
    res = await task
    assert res.ok is True
    assert res.status == "staged"

    # Mid-flight disconnect immediately settles as host_disconnected and clears context
    task2 = asyncio.create_task(
        broker.invoke_action("live_doc", "doc.open", {"doc_path": "topics/arch.md"}, preferred_client_id="c1")
    )
    await asyncio.sleep(0.02)
    settled = broker.on_client_disconnected("c1")
    assert settled == 1
    res2 = await task2
    assert res2.ok is False
    assert res2.error_code == "host_disconnected"
    assert broker.get_active_context("live_doc", preferred_client_id="c1") is None

    # Disconnected connection must NEVER queue surface.action into outbox
    broken, _ = _make_conn("c3", surfaces=["live_doc"], fail_send=True)
    await broken.send_envelope(
        make_envelope(
            "brain",
            "surface.action",
            SurfaceActionPayload(request_id="sact_dead", action="doc.open"),
        )
    )
    assert broken.disconnected is True
    assert broken.outbox == []


@pytest.mark.asyncio
async def test_doc_propose_diff_tool_and_open_ui_doc_open() -> None:
    calls: List[tuple[str, str, Dict[str, Any]]] = []

    async def _fake_surface_action(
        surface_type: str,
        action: str,
        args: Dict[str, Any],
        timeout_sec: float | None,
    ) -> SurfaceActionResult:
        calls.append((surface_type, action, args))
        if action == "doc.open":
            return SurfaceActionResult(ok=True, status="opened", data={"doc_path": args["doc_path"]})
        if args.get("base_revision") == "stale_rev":
            return SurfaceActionResult(
                ok=False,
                error_code="conflict",
                error_message="版本冲突",
                data={"current_revision": "fresh_rev123"},
            )
        return SurfaceActionResult(ok=True, status="staged", data={"staged_hunks": len(args["hunks"])})

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=AppConfig(),
        on_surface_action=_fake_surface_action,
    )

    diff_tool = DocProposeDiffTool()
    # Validation: replace requires non-empty old_text
    bad = await diff_tool.execute(
        {
            "doc_path": "topics/arch.md",
            "base_revision": "rev123456789",
            "hunks": [{"mode": "replace", "old_text": "", "new_text": "new"}],
        },
        ctx,
    )
    assert bad.ok is False

    # Happy path: replace + append
    ok_res = await diff_tool.execute(
        {
            "doc_path": "topics/arch.md",
            "base_revision": "rev123456789",
            "summary": "润色段落并追加结论",
            "hunks": [
                {"mode": "replace", "old_text": "旧句子", "new_text": "新句子"},
                {"mode": "append", "new_text": "\n## 结论\n已完成。"},
            ],
        },
        ctx,
    )
    assert ok_res.ok is True
    assert ok_res.metadata["staged_hunks"] == 2

    # Conflict path surfaces fresh revision
    conflict_res = await diff_tool.execute(
        {
            "doc_path": "topics/arch.md",
            "base_revision": "stale_rev",
            "hunks": [{"mode": "append", "new_text": "extra"}],
        },
        ctx,
    )
    assert conflict_res.ok is False
    assert "fresh_rev123" in conflict_res.output

    # open_qimingxing_ui(action=open_workspace, doc_path=...) routes via doc.open
    ui_tool = OpenQimingxingUITool()
    open_res = await ui_tool.execute(
        {"action": "open_workspace", "doc_path": "topics/arch.md", "focus_heading": "协议"},
        ctx,
    )
    assert open_res.ok is True
    assert calls[-1][0] == "live_doc"
    assert calls[-1][1] == "doc.open"
    assert calls[-1][2]["doc_path"] == "topics/arch.md"


@pytest.mark.asyncio
async def test_hub_dispatches_surface_events_and_clears_on_unregister() -> None:
    cfg = AppConfig()
    hub = Hub(LLMRouter(cfg), config=cfg)
    ws = _FakeWebSocket()
    conn = hub.register(ws)  # type: ignore[arg-type]

    hello = make_envelope(
        "body",
        "system.hello",
        SystemHelloPayload(
            client_name="macos-live-doc",
            role="body",
            client_type="body_macos",
            capabilities=ClientCapabilities(native_desktop=True, surfaces=["live_doc"]),
        ),
    )
    await hub.handle_raw_message(conn, hello.model_dump_json())

    ctx_env = make_envelope(
        "body",
        "surface.context_changed",
        SurfaceContextChangedPayload(
            doc_path="topics/live.md",
            doc_title="Live Doc",
            doc_revision="abc123def456",
        ),
    )
    await hub.handle_raw_message(conn, ctx_env.model_dump_json())
    assert hub.surface_broker.get_active_context("live_doc") is not None

    # Start an in-flight surface.action then disconnect client
    action_task = asyncio.create_task(
        hub.invoke_surface_action("live_doc", "doc.open", {"doc_path": "topics/live.md"})
    )
    await asyncio.sleep(0.02)
    await hub.unregister(conn)
    res = await action_task
    assert res.ok is False
    assert res.error_code == "host_disconnected"
    assert hub.surface_broker.get_active_context("live_doc") is None
