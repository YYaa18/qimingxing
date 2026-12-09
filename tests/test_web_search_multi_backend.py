from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from brain.config import AppConfig, WebSearchToolConfig
from brain.tools.web_search import (
    FetchPageResult,
    MultiSearchProvider,
    TavilySearchProvider,
    WebFetchTool,
    _html_to_markdown,
    _looks_like_spa_shell,
    direct_fetch,
)


def test_html_to_markdown_preserves_headings_tables_and_links() -> None:
    sample_html = """
    <html>
      <head><title>API 定价文档</title><script>console.log('noise')</script></head>
      <body>
        <nav><a href="/home">首页导航</a></nav>
        <main>
          <h1>模型定价总览</h1>
          <p>请查看 <a href="/docs/cache">缓存计费说明</a> 了解详情。</p>
          <table>
            <tr><th>模型</th><th>输入 (元/百万)</th><th>输出 (元/百万)</th></tr>
            <tr><td>deepseek-chat</td><td>2.0</td><td>8.0</td></tr>
            <tr><td>qwen-plus</td><td>0.8</td><td>2.0</td></tr>
          </table>
          <ul>
            <li>支持上下文缓存</li>
            <li>按量计费</li>
          </ul>
        </main>
        <footer>Copyright 2026</footer>
      </body>
    </html>
    """
    title, md = _html_to_markdown(sample_html, base_url="https://api.example.com/pricing")
    assert title == "API 定价文档"
    assert "# 模型定价总览" in md
    assert "[缓存计费说明](https://api.example.com/docs/cache)" in md
    assert "| 模型 | 输入 (元/百万) | 输出 (元/百万) |" in md
    assert "| --- | --- | --- |" in md
    assert "| deepseek-chat | 2.0 | 8.0 |" in md
    assert "- 支持上下文缓存" in md
    assert "console.log" not in md
    assert "Copyright 2026" not in md


def test_looks_like_spa_shell_detects_empty_react_root() -> None:
    spa_html = (
        "<html><head><title>Console</title></head>"
        "<body><div id='root'></div>"
        "<script src='/a.js'></script><script src='/b.js'></script><script src='/c.js'></script>"
        "</body></html>"
    )
    _, md = _html_to_markdown(spa_html, base_url="https://console.example.com")
    assert _looks_like_spa_shell(spa_html, md) is True

    rich_html = "<html><body><article><h1>Doc</h1><p>" + ("实质内容文本" * 80) + "</p></article></body></html>"
    _, rich_md = _html_to_markdown(rich_html, base_url="https://docs.example.com")
    assert _looks_like_spa_shell(rich_html, rich_md) is False


@pytest.mark.asyncio
async def test_direct_fetch_spa_triggers_browser_fallback_or_clear_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spa_html = "<html><head><title>App</title></head><body><div id='__next'></div><script>1</script></body></html>"

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=spa_html)

    # Without browser fallback (custom transport), emits clear SPA hint
    res_hint = await direct_fetch(
        "https://example.com/pricing",
        transport=httpx.MockTransport(_handler),
        browser_fallback=False,
    )
    assert res_hint.rendered_by == "static_spa_shell"
    assert "前端动态渲染" in res_hint.content

    # When browser fallback is enabled and succeeds, returns rendered Markdown
    browser_mock = AsyncMock(
        return_value=FetchPageResult(
            url="https://example.com/pricing",
            title="Rendered Pricing",
            content="# Pricing\n\n| Plan | Price |\n| --- | --- |\n| Pro | ¥20 |" + (" detail" * 30),
            rendered_by="playwright",
        )
    )
    monkeypatch.setattr("brain.tools.web_search._browser_render_fetch", browser_mock)
    monkeypatch.setattr("brain.browser_security.validate_browser_url", lambda u: u)

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None):
            return httpx.Response(
                200,
                request=httpx.Request("GET", url),
                headers={"content-type": "text/html"},
                text=spa_html,
            )

    monkeypatch.setattr("brain.tools.web_search.httpx.AsyncClient", _FakeClient)
    res_rendered = await direct_fetch("https://example.com/pricing", browser_fallback=True)
    assert res_rendered.rendered_by == "playwright"
    assert "| Pro | ¥20 |" in res_rendered.content
    assert browser_mock.await_count == 1


@pytest.mark.asyncio
async def test_tavily_search_and_extract_provider() -> None:
    seen_paths: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        assert request.headers.get("authorization") == "Bearer tvly-secret-test"
        if request.url.path == "/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "DeepResearch Bench",
                            "url": "https://github.com/Ayanami0730/deep_research_bench",
                            "content": "RACE and FACT evaluation framework.",
                            "published_date": "2025-06-15",
                        }
                    ]
                },
            )
        if request.url.path == "/extract":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["urls"] == ["https://example.com/report"]
            assert payload["format"] == "markdown"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://example.com/report",
                            "title": "Benchmark Report",
                            "raw_content": "# Benchmark Report\n\n| Model | RACE |\n| --- | --- |\n| Gemini | 48.88 |",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    cfg = WebSearchToolConfig(
        provider="tavily",
        tavily_base_url="https://api.tavily.com",
        tavily_api_key="tvly-secret-test",
    )
    provider = TavilySearchProvider(cfg, transport=httpx.MockTransport(_handler))
    try:
        hits = await provider.search("DeepResearch Bench", max_results=3)
        assert len(hits) == 1
        assert hits[0].title == "DeepResearch Bench"
        assert hits[0].site_name == "github.com"

        page = await provider.fetch("https://example.com/report")
        assert page.rendered_by == "tavily_extract"
        assert "| Gemini | 48.88 |" in page.content
        assert seen_paths == ["/search", "/extract"]
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_multi_search_provider_auto_failover_and_404_skip() -> None:
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        calls.append(f"{host}{path}")
        if host == "api.tavily.com" and path == "/search":
            return httpx.Response(503, text="overloaded")
        if host == "api.deepseek.com" and path == "/v1/tools/search":
            return httpx.Response(
                200,
                json={"results": [{"title": "DS Hit", "url": "https://example.com", "summary": "ok"}]},
            )
        if host == "api.deepseek.com" and path == "/v1/tools/fetch":
            return httpx.Response(403, text="target blocked")
        if host == "api.tavily.com" and path == "/extract":
            return httpx.Response(
                200,
                json={"results": [{"url": "https://example.com", "title": "T", "raw_content": "# OK"}]},
            )
        return httpx.Response(404)

    cfg = WebSearchToolConfig(
        provider="auto",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-ds-test",
        tavily_base_url="https://api.tavily.com",
        tavily_api_key="tvly-test",
    )
    provider = MultiSearchProvider(cfg, transport=httpx.MockTransport(_handler))
    try:
        # auto search: Tavily 503 -> automatically falls back to DeepSeek
        hits = await provider.search("test query")
        assert len(hits) == 1 and hits[0].title == "DS Hit"
        assert calls[:2] == ["api.tavily.com/search", "api.deepseek.com/v1/tools/search"]

        # deepseek mode with Tavily key: fetch prefers Tavily extract first (zero wasted 403/timeout!)
        provider.update_config(
            WebSearchToolConfig(
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                api_key="sk-ds-test",
                tavily_base_url="https://api.tavily.com",
                tavily_api_key="tvly-test",
            )
        )
        calls.clear()
        p1 = await provider.fetch("https://example.com")
        assert p1.content == "# OK"
        assert calls == ["api.tavily.com/extract"]
    finally:
        await provider.aclose()


def test_deepseek_query_truncation_enforces_128_char_limit() -> None:
    from brain.tools.web_search import _truncate_deepseek_query

    long_q = "DeepResearch Bench GAIA BrowseComp SWE-bench OSWorld leaderboard scores 2025 2026 " * 4
    bounded = _truncate_deepseek_query(long_q)
    assert len(bounded) <= 128
    assert bounded.startswith("DeepResearch Bench")


def test_app_config_redacts_tavily_web_search_key() -> None:
    cfg = AppConfig()
    cfg.tools.web_search.tavily_api_key = "tvly-super-secret-999"
    assert "tvly-super-secret-999" not in cfg.redact_secrets("err key=tvly-super-secret-999")
