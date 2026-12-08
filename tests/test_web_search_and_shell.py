from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import List

import httpx
import pytest

from brain.config import AppConfig, ShellToolConfig, WebSearchToolConfig
from brain.browser_security import resolve_browser_url
from brain.tools.base import ToolExecutionContext
from brain.tools.shell_tool import ShellTool
from brain.tools.web_search import (
    DeepSeekSearchProvider,
    FetchPageResult,
    WebFetchTool,
    WebSearchTool,
    SearchHit,
    _html_to_text,
    direct_fetch,
)


async def test_deepseek_search_and_fetch_with_mock_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tools/search"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Python 3.12 Release Notes",
                            "url": "https://docs.python.org/3.12/whatsnew/3.12.html",
                            "site_name": "python.org",
                            "date": "2026-11-22T00:00:00Z",
                            "summary": "Key features of Python 3.12 plus secret sk-verysecretkey123456",
                        }
                    ]
                },
            )
        if request.url.path.endswith("/tools/fetch"):
            long_md = "HEAD_PART " + ("X" * 500) + " TAIL_PART"
            return httpx.Response(200, json={"title": "Python 3.12 Docs", "content": long_md})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    ws_cfg = WebSearchToolConfig(api_key="sk-verysecretkey123456", max_fetch_chars=180)
    app_cfg = AppConfig()
    app_cfg.tools.web_search = ws_cfg

    provider = DeepSeekSearchProvider(ws_cfg, transport=transport)
    search_tool = WebSearchTool(ws_cfg, provider=provider)
    fetch_tool = WebFetchTool(ws_cfg, provider=provider)
    ctx = ToolExecutionContext(turn_id="t_web", session_id="s1", config=app_cfg)

    s_res = await search_tool.execute({"query": "Python 3.12"}, ctx)
    assert s_res.ok is True
    assert "Python 3.12 Release Notes" in s_res.output
    assert "sk-verysecretkey123456" not in s_res.output
    assert s_res.data["items"][0]["url"] == "https://docs.python.org/3.12/whatsnew/3.12.html"
    assert s_res.data["items"][0]["title"] == "Python 3.12 Release Notes"
    assert "sk-verysecretkey123456" not in s_res.data["items"][0]["summary"]

    f_res = await fetch_tool.execute(
        {"url": "https://docs.python.org/3.12/whatsnew/3.12.html"}, ctx
    )
    assert f_res.ok is True
    assert "HEAD_PART" in f_res.output
    assert "TAIL_PART" in f_res.output
    assert "截断" in f_res.output
    assert f_res.data["url"] == "https://docs.python.org/3.12/whatsnew/3.12.html"
    assert f_res.data["title"] == "Python 3.12 Docs"
    assert "HEAD_PART" in f_res.data["content"] and "TAIL_PART" in f_res.data["content"]


def test_html_to_text_skips_scripts_and_keeps_body() -> None:
    title, text = _html_to_text(
        "<html><head><title>Example Domain</title>"
        "<script>tracker()</script></head>"
        "<body><h1>Example Domain</h1>"
        "<p>This domain is for use in illustrative examples.</p>"
        "</body></html>"
    )
    assert title == "Example Domain"
    assert "illustrative examples" in text
    assert "tracker" not in text


async def test_web_fetch_falls_back_to_direct_http(monkeypatch) -> None:
    class _BrokenProvider:
        async def fetch(self, url: str):
            raise RuntimeError("404 /tools/fetch")

    async def _fake_direct_fetch(url: str, *, timeout_seconds: float = 20.0):
        return FetchPageResult(
            url=url,
            title="Example Domain",
            content="This domain is for use in illustrative examples.",
        )

    monkeypatch.setattr(
        "brain.tools.web_search.direct_fetch", _fake_direct_fetch
    )
    cfg = AppConfig()
    tool = WebFetchTool(
        WebSearchToolConfig(api_key="sk-test"),
        provider=_BrokenProvider(),
    )
    ctx = ToolExecutionContext(turn_id="t_fetch", session_id="s1", config=cfg)
    result = await tool.execute({"url": "https://example.com"}, ctx)
    assert result.ok is True
    assert "illustrative examples" in result.output
    assert "Example Domain" in result.output


def test_shell_tool_three_tier_risk_classification() -> None:
    shell = ShellTool(ShellToolConfig())

    assert shell.classify_risk({"command": "pwd"}) == "safe"
    assert shell.classify_risk({"command": "ls -la"}) == "safe"
    assert shell.classify_risk({"command": "git status"}) == "safe"

    # Writes, piping, chaining, scripts & external CLIs must be CONFIRM
    assert shell.classify_risk({"command": "python3 --version"}) == "confirm"
    assert shell.classify_risk({"command": "pytest -v"}) == "confirm"
    assert shell.classify_risk({"command": "ls && pwd"}) == "confirm"
    assert shell.classify_risk({"command": "echo hi > tmp.txt"}) == "confirm"
    assert shell.classify_risk({"command": "cat a.txt | wc -l"}) == "confirm"

    # Destructive or secret-exfiltrating patterns must be BLOCKED
    assert shell.classify_risk({"command": "rm -rf /"}) == "blocked"
    assert shell.classify_risk({"command": "sudo ls /root"}) == "blocked"
    assert shell.classify_risk({"command": "cat config.yaml"}) == "blocked"
    assert shell.classify_risk({"command": "cat .env"}) == "blocked"
    assert shell.classify_risk({"command": "printenv"}) == "blocked"
    assert shell.classify_risk({"command": "cat ~/.ssh/id_rsa"}) == "blocked"
    assert shell.classify_risk({"command": "git status && rm -rf /"}) == "blocked"


async def test_shell_tool_execution_timeout_and_output_truncation(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.tools.shell = ShellToolConfig(timeout_sec=1, default_cwd=str(tmp_path), max_output_chars=240)
    shell = ShellTool(cfg.tools.shell)
    ctx = ToolExecutionContext(turn_id="t_sh", session_id="s1", config=cfg)

    # Normal execution in tmp_path
    res_ok = await shell.execute({"command": "pwd && python3 -c 'print(\"hello_shell\")'"}, ctx)
    assert res_ok.ok is True
    assert "hello_shell" in res_ok.output

    # Timeout kills child process promptly
    res_to = await shell.execute({"command": "sleep 5"}, ctx)
    assert res_to.ok is False
    assert "超时" in res_to.output

    # Large output triggers head+tail truncation
    res_big = await shell.execute(
        {"command": "python3 -c 'print(\"HEAD_MARKER_\" + \"A\"*600 + \"_TAIL_MARKER\")'"},
        ctx,
    )
    assert res_big.ok is True
    assert "HEAD_MARKER_" in res_big.output
    assert "_TAIL_MARKER" in res_big.output
    assert "截断" in res_big.output

    # Cancellation cleanly aborts subprocess
    task = asyncio.create_task(shell.execute({"command": "sleep 10"}, ctx))
    await asyncio.sleep(0.1)
    task.cancel()
    try:
        await task
        assert False, "Expected CancelledError"
    except asyncio.CancelledError:
        pass


async def test_shell_stdout_capture_is_opt_in_and_separates_stderr(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.tools.shell = ShellToolConfig(default_cwd=str(tmp_path), max_output_chars=1000)
    shell = ShellTool(cfg.tools.shell)
    ctx = ToolExecutionContext(turn_id="t_stdout", session_id="s1", config=cfg)
    command = "python3 -c 'import sys; print(\"stdout_marker\"); print(\"stderr_marker\", file=sys.stderr)'"

    normal = await shell.execute({"command": command}, ctx)
    assert normal.ok is True
    assert "stdout" not in normal.metadata
    assert "stderr_marker" in normal.output

    cfg.experimental.harness_mm_guard = True
    captured = await shell.execute({"command": command, "_harness_capture_stdout": True}, ctx)
    assert captured.ok is True
    assert captured.data["stdout_lines"] == ["stdout_marker"]
    assert captured.data["stdout_truncated"] is False
    assert "stderr_marker" in captured.output
    assert "stderr_marker" not in captured.data["stdout_lines"]
    assert "stdout_marker" not in captured.output


async def test_shell_stdout_capture_marks_truncation_and_requires_flag(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.tools.shell = ShellToolConfig(default_cwd=str(tmp_path), max_output_chars=20)
    shell = ShellTool(cfg.tools.shell)
    ctx = ToolExecutionContext(turn_id="t_stdout_trunc", session_id="s1", config=cfg)
    command = "python3 -c 'print(\"A\" * 100)'"

    disabled = await shell.execute({"command": command, "_harness_capture_stdout": True}, ctx)
    assert disabled.ok is True
    assert "stdout" not in disabled.metadata

    cfg.experimental.harness_mm_guard = True
    captured = await shell.execute({"command": command, "_harness_capture_stdout": True}, ctx)
    assert captured.ok is True
    assert captured.data["stdout_truncated"] is True


async def test_web_search_empty_result_has_structured_data() -> None:
    class _EmptyProvider:
        async def search(self, query: str, *, max_results: int = 5):
            return []

    config = AppConfig()
    tool = WebSearchTool(WebSearchToolConfig(), provider=_EmptyProvider())
    result = await tool.execute(
        {"query": "nothing"},
        ToolExecutionContext(turn_id="empty", session_id="empty", config=config),
    )
    assert result.ok is True
    assert result.data == {"items": []}


async def test_web_fetch_rejects_private_url_before_provider() -> None:
    class _Provider:
        def __init__(self):
            self.calls = 0

        async def fetch(self, url: str):
            self.calls += 1
            return FetchPageResult(url=url, title="unexpected", content="unexpected")

    provider = _Provider()
    config = AppConfig()
    tool = WebFetchTool(WebSearchToolConfig(), provider=provider)
    result = await tool.execute(
        {"url": "http://127.0.0.1/secret"},
        ToolExecutionContext(turn_id="private", session_id="private", config=config),
    )
    assert result.ok is False and result.status == "blocked"
    assert provider.calls == 0


async def test_direct_fetch_rejects_private_redirect_before_second_request() -> None:
    requests: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})

    transport = httpx.MockTransport(handler)
    with pytest.raises(ValueError, match="私网|本地"):
        await direct_fetch("https://8.8.8.8/start", transport=transport)
    assert len(requests) == 1


async def test_direct_fetch_follows_validated_public_redirects() -> None:
    requests: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "8.8.8.8":
            return httpx.Response(302, headers={"location": "https://1.1.1.1/final"})
        return httpx.Response(200, text="final body", headers={"content-type": "text/plain"})

    result = await direct_fetch("https://8.8.8.8/start", transport=httpx.MockTransport(handler))
    assert result.url == "https://1.1.1.1/final"
    assert result.content == "final body"
    assert len(requests) == 2


async def test_direct_fetch_limits_redirect_hops() -> None:
    requests: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"location": "https://8.8.8.8/loop"})

    with pytest.raises(ValueError, match="重定向超过"):
        await direct_fetch("https://8.8.8.8/loop", transport=httpx.MockTransport(handler))
    assert len(requests) == 4


async def test_direct_fetch_pins_resolved_ip_and_preserves_host_sni(monkeypatch) -> None:
    resolver_calls: List[str] = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        resolver_calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]

    monkeypatch.setattr("brain.browser_security.socket.getaddrinfo", fake_getaddrinfo)
    requests: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="pinned body", headers={"content-type": "text/plain"})

    result = await direct_fetch(
        "https://example.com/start?x=1",
        transport=httpx.MockTransport(handler),
    )
    assert result.url == "https://example.com/start?x=1"
    assert resolver_calls == ["example.com"]
    assert len(requests) == 1
    assert requests[0].url.host == "8.8.8.8"
    assert requests[0].url.path == "/start"
    assert requests[0].url.params["x"] == "1"
    assert requests[0].headers["host"] == "example.com"
    assert requests[0].extensions["sni_hostname"] == "example.com"


async def test_direct_fetch_relative_redirect_keeps_original_host(monkeypatch) -> None:
    resolver_calls: List[str] = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        resolver_calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]

    monkeypatch.setattr("brain.browser_security.socket.getaddrinfo", fake_getaddrinfo)
    requests: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/final"})
        return httpx.Response(200, text="final body", headers={"content-type": "text/plain"})

    result = await direct_fetch("https://example.com/start", transport=httpx.MockTransport(handler))
    assert result.url == "https://example.com/final"
    assert resolver_calls == ["example.com", "example.com"]
    assert len(requests) == 2
    assert all(request.url.host == "8.8.8.8" for request in requests)
    assert all(request.headers["host"] == "example.com" for request in requests)
    assert all(request.extensions["sni_hostname"] == "example.com" for request in requests)


def test_resolve_browser_url_rejects_any_private_candidate(monkeypatch) -> None:
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    monkeypatch.setattr("brain.browser_security.socket.getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="私网|本地"):
        resolve_browser_url("https://example.com/")
