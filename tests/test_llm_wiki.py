from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.wiki import build_wiki_router
from brain.config import AppConfig
from brain.config_models import WikiConfig
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.tools.base import ToolExecutionContext
from brain.tools.wiki_tools import (
    WikiCompileTool,
    WikiNeighborsTool,
    WikiReadTool,
    WikiSearchTool,
)
from brain.wiki.compiler import WikiCompiler
from brain.wiki.store import WikiStore, split_frontmatter


async def _setup(
    tmp_path: Path,
    *,
    redact=None,
) -> tuple[WikiStore, SQLiteMemoryStore]:
    cfg = WikiConfig(root_dir=str(tmp_path / "wiki"))
    backend = SQLiteMemoryStore(tmp_path / "wiki.db")
    await backend.initialize()
    store = WikiStore(cfg, backend, root_dir=cfg.root_dir, redact=redact)
    return store, backend


async def test_wiki_write_read_redact_and_path_safety(tmp_path: Path) -> None:
    store, backend = await _setup(
        tmp_path, redact=lambda text: text.replace("sk-secret", "***")
    )
    try:
        result = await store.write_page(
            "topics/invoice.md",
            "# 发票核对\n\n结论 sk-secret 不应落盘。\n\n[[sources/2026/12/src_a.md]]\n",
            frontmatter={"title": "发票核对", "tags": ["finance"]},
        )
        assert result["path"] == "topics/invoice.md"
        page = await store.read_page("topics/invoice.md")
        assert page["title"] == "发票核对"
        assert "***" in page["markdown"]
        assert "sk-secret" not in page["markdown"]
        assert page["neighbors"]["sources"]

        listing = await store.list_pages(kind="topic", tag="finance")
        assert listing[0]["path"] == "topics/invoice.md"

        with pytest.raises(ValueError):
            await store.write_page("../escape.md", "x")
        with pytest.raises(ValueError):
            await store.read_page("topics/../../escape.md")

        outside = tmp_path / "outside.md"
        outside.write_text("secret", encoding="utf-8")
        link = (store.root / "topics" / "link.md")
        link.symlink_to(outside)
        with pytest.raises(ValueError):
            await store.read_page("topics/link.md")
    finally:
        await backend.close()


async def test_compiler_topic_sources_journal_and_human_notes(
    tmp_path: Path,
) -> None:
    store, backend = await _setup(tmp_path)
    try:
        await store.write_page(
            "topics/invoice.md",
            "# 发票\n\n旧正文\n\n<!-- human-notes -->\n人工备注保留\n",
            frontmatter={"title": "发票核对", "tags": ["finance"]},
        )
        compiler = WikiCompiler(store)
        result = await compiler.compile_topic(
            goal="核对发票并生成汇总",
            summary="共核对 12 张发票，合计 8640 元。",
            task_id="bg_1",
            source_urls=["https://example.com/invoice-policy"],
            target_topic="invoice",
            trace_steps=[],
        )
        assert result["topic_path"] == "topics/invoice.md"
        assert result["source_paths"]
        topic = await store.read_page("topics/invoice.md")
        assert "旧正文" in topic["markdown"]
        assert "8640" in topic["markdown"]
        assert "人工备注保留" in topic["markdown"]
        source = await store.read_page(result["source_paths"][0])
        assert "https://example.com/invoice-policy" in source["markdown"]

        journal = await store.read_page(result["journal_path"])
        assert "[[topics/invoice.md]]" in journal["markdown"]
    finally:
        await backend.close()


async def test_wiki_links_search_and_reindex_from_markdown(tmp_path: Path) -> None:
    store, backend = await _setup(tmp_path)
    try:
        await store.write_page(
            "topics/a.md",
            "# A\n\n关于发票核对。\n\n[[sources/2026/12/src_1.md]]\n",
            frontmatter={"title": "A", "tags": ["finance"]},
        )
        await store.write_page(
            "sources/2026/12/src_1.md",
            "# Source\n\n发票政策来源。\n",
            frontmatter={"title": "Source", "tags": ["source"]},
        )
        links = await backend.wiki_links_for("topics/a.md")
        assert any(link["dst_path"] == "sources/2026/12/src_1.md" for link in links)
        assert await store.search("发票") != []

        await backend.clear_wiki_index()
        assert await store.search("发票") != []  # markdown fallback still works
        # A brand-new SQLite file must be fully rebuilt from Markdown.
        await backend.close()
        backend2 = SQLiteMemoryStore(tmp_path / "wiki2.db")
        await backend2.initialize()
        store2 = WikiStore(
            WikiConfig(root_dir=str(tmp_path / "wiki")),
            backend2,
            root_dir=str(tmp_path / "wiki"),
        )
        count = await store2.reindex()
        assert count >= 2
        assert await backend2.search_wiki("发票", limit=10)
        assert await backend2.wiki_links_for("topics/a.md")
        await backend2.close()
    finally:
        pass


async def test_wiki_tools_search_read_compile(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.wiki = WikiConfig(root_dir=str(tmp_path / "wiki"))
    backend = SQLiteMemoryStore(tmp_path / "tools.db")
    await backend.initialize()
    ctx = ToolExecutionContext(
        turn_id="t", session_id="s", config=cfg, memory_backend=backend
    )
    try:
        compiled = await WikiCompileTool().execute(
            {
                "goal": "发票核对",
                "summary": "共 12 张发票",
                "task_id": "bg_tool",
                "source_urls": ["https://example.com/a"],
            },
            ctx,
        )
        assert compiled.ok is True
        search = await WikiSearchTool().execute({"query": "发票"}, ctx)
        assert search.ok is True and "topics/" in search.output
        assert search.data == {"items": search.metadata["items"]}
        empty = await WikiSearchTool().execute({"query": "no_such_page_qmx_9f31"}, ctx)
        assert empty.ok is True and empty.data == {"items": []}
        read = await WikiReadTool().execute(
            {"path": compiled.metadata["topic_path"]}, ctx
        )
        assert read.ok is True and "12 张发票" in read.output
        assert set(read.data) == {"path", "title", "revision", "markdown", "neighbors"}
        assert "raw" not in read.data and "frontmatter" not in read.data
        neighbors = await WikiNeighborsTool().execute(
            {"path": compiled.metadata["topic_path"]}, ctx
        )
        assert neighbors.ok is True
    finally:
        await backend.close()


def test_wiki_http_routes(tmp_path: Path) -> None:
    store = WikiStore(
        WikiConfig(root_dir=str(tmp_path / "wiki")),
        None,
        root_dir=str(tmp_path / "wiki"),
    )
    app = FastAPI()
    cfg = AppConfig()
    deps = RouteDeps(
        hub=None,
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
        wiki_store=store,
    )
    app.include_router(build_wiki_router(deps=deps))
    client = TestClient(app)
    # Route functions are async; create fixture through the store first.
    import asyncio

    asyncio.run(
        store.write_page(
            "topics/http.md",
            "# HTTP\n\n发票正文。\n",
            frontmatter={"title": "HTTP", "tags": ["finance"]},
        )
    )
    index = client.get("/api/wiki/index?kind=topic")
    assert index.status_code == 200
    assert index.json()["items"][0]["path"] == "topics/http.md"
    page = client.get("/api/wiki/page?path=topics/http.md")
    assert page.status_code == 200
    assert "发票正文" in page.json()["markdown"]
    searched = client.get("/api/wiki/search?q=发票")
    assert searched.status_code == 200
    privacy = client.post(
        "/api/wiki/privacy",
        json={"path": "topics/http.md", "private": True},
    )
    assert privacy.status_code == 200
    assert privacy.json()["private"] is True
    assert client.get("/api/wiki/page?path=../x").status_code == 400


async def test_neighbor_display_titles_and_skill_metadata(tmp_path: Path) -> None:
    from brain.memory.models import MemorySkill

    store, backend = await _setup(tmp_path)
    try:
        await backend.upsert_skill(
            MemorySkill(
                skill_id="skill_invoice",
                name="发票金额核对",
                trigger_intent="当表格里出现含税/未税两列时",
                kind="pitfall",
                anti_patterns_json='["不要直接相加未税金额"]',
                pack_tags_json='["doc_office"]',
            )
        )
        await store.write_page(
            "topics/invoice.md",
            (
                "# 发票核对\n\n"
                "[[topics/other.md]]\n"
                "[[sources/2026/12/src_a.md]]\n"
                "[[skill:skill_invoice]]\n"
            ),
            frontmatter={"title": "发票核对"},
        )
        await store.write_page(
            "topics/other.md",
            "# 另一主题\n\n正文\n",
            frontmatter={"title": "另一主题"},
        )
        page = await store.read_page("topics/invoice.md")
        topic = page["neighbors"]["topics"][0]
        assert topic["title"] == "另一主题"
        pitfall = page["neighbors"]["pitfalls"][0]
        assert pitfall["title"] == "发票金额核对"
        assert pitfall["summary"] == "当表格里出现含税/未税两列时"
        assert pitfall["anti_patterns"] == ["不要直接相加未税金额"]
        assert pitfall["pack_tags"] == ["doc_office"]
    finally:
        await backend.close()


async def test_cjk_doc_slug_and_read_page_summary_tags(tmp_path: Path) -> None:
    from brain.wiki.inline_assist import should_enable_inline_tools

    store, backend = await _setup(tmp_path)
    try:
        created = await store.create_page(
            title="会议纪要 Q4",
            kind="doc",
            markdown="# 会议纪要 Q4\n\n本次评审确认了三栏暖纸规范。\n",
            tags=["design", "q4"],
            origin="user",
        )
        assert created["path"] == "docs/会议纪要-q4.md"
        assert "三栏暖纸规范" in created["summary"]
        assert created["tags"] == ["design", "q4"]

        assert should_enable_inline_tools(preset="continue", selected_text="", instruction="顺着续写一段") is False
        assert should_enable_inline_tools(preset="continue", selected_text="", instruction="搜索最新 Swift 6 规范并续写") is True
        assert should_enable_inline_tools(preset="cite", selected_text="", instruction="补充引用") is True
    finally:
        await backend.close()
