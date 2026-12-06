from __future__ import annotations

import json
from typing import Any, Dict, List

import httpx
import pytest

from brain.config import AppConfig, ProfileConfig
from brain.context_compactor import compact_messages, estimate_messages_tokens, should_compact
from brain.llm_router import LLMRouter
from brain.providers import resolve_provider_adapter


def _anthropic_profile(request_max_tokens: int = 8192) -> ProfileConfig:
    return ProfileConfig(
        name="claude_main",
        label="Claude",
        provider="anthropic",
        provider_id="anthropic",
        model="claude-sonnet-4-5",
        base_url="https://api.anthropic.com",
        api_key="sk-ant-test",
        request_max_tokens=request_max_tokens,
    )


@pytest.mark.asyncio
async def test_compact_messages_extractive_preserves_tool_pairs_and_prefix() -> None:
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": "You are Qimingxing."},
        {"role": "user", "content": "请分析 /tmp/project/app.py 并修复报错"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "shell_exec", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "Error: exit_code=1 in /tmp/project/app.py\n" + "x" * 2400},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c2", "type": "function", "function": {"name": "wiki_read", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c2", "content": "读取到规范文档 /tmp/project/spec.md\n" + "y" * 2400},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c3", "type": "function", "function": {"name": "shell_exec", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c3", "content": "latest_output_3"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c4", "type": "function", "function": {"name": "shell_exec", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c4", "content": "latest_output_4"},
    ]
    assert should_compact(messages, max_context_tokens=1500, trigger_ratio=0.75) is True

    result = await compact_messages(
        messages,
        max_context_tokens=1500,
        llm_router=None,
        keep_recent_turns=2,
    )
    assert result.compacted is True
    assert result.used_llm is False
    assert result.after_tokens < result.before_tokens
    assert result.dropped_messages == 4
    # Leading system + original user goal stay intact at the front.
    assert result.messages[0]["role"] == "system"
    assert result.messages[1]["role"] == "user"
    # Structured checkpoint sits cleanly after prefix.
    assert "[上下文压缩检查点" in result.messages[2]["content"]
    assert "/tmp/project/app.py" in result.messages[2]["content"]
    assert "## 失败路径与避坑记录" in result.messages[2]["content"]
    # Last 2 complete assistant+tool turns stay intact without orphaning tool results.
    tail_ids = [m["tool_call_id"] for m in result.messages if m.get("role") == "tool"]
    assert tail_ids == ["c3", "c4"]


@pytest.mark.asyncio
async def test_compact_messages_uses_llm_when_available() -> None:
    class _FakeRouter:
        def get_profile(self, name=None):
            return ProfileConfig(
                name="fast", label="Fast", provider="openai_compatible", model="fast-mini"
            )

        async def stream_chat(self, messages, profile_name=None):
            yield "## 目标与约束\n修复 app.py\n## 已验证事实与关键发现\n已完成定位\n## 已修改文件与产物\n无\n## 失败路径与避坑记录\n无\n## 下一步行动\n执行测试"

    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "goal"},
        {"role": "assistant", "content": "step 1 " + "a" * 3000},
        {"role": "assistant", "content": "step 2 " + "b" * 3000},
        {"role": "assistant", "content": "recent 1"},
        {"role": "assistant", "content": "recent 2"},
    ]
    result = await compact_messages(
        messages,
        max_context_tokens=1000,
        llm_router=_FakeRouter(),
        keep_recent_turns=2,
    )
    assert result.compacted is True
    assert result.used_llm is True
    assert "已完成定位" in result.summary_text


def test_anthropic_adapter_tools_cache_control_and_max_tokens() -> None:
    profile = _anthropic_profile(request_max_tokens=8192)
    adapter = resolve_provider_adapter(profile)
    tools = [
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "Search the web",
                "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
            },
        }
    ]
    messages = [
        {"role": "system", "content": "System instructions"},
        {"role": "user", "content": "Find weather"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "toolu_1", "type": "function", "function": {"name": "web_search", "arguments": '{"q":"SG"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": "Sunny 31C"},
        {"role": "user", "content": "Thanks"},
    ]
    req = adapter.build_request(messages, tools, profile, AppConfig())
    assert req.body["max_tokens"] == 8192
    assert isinstance(req.body["system"], list)
    assert req.body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req.body["tools"][0]["name"] == "web_search"
    assert req.body["tools"][0]["cache_control"] == {"type": "ephemeral"}
    # Assistant tool_use + user tool_result converted cleanly.
    assert req.body["messages"][1]["content"][0]["type"] == "tool_use"
    assert req.body["messages"][1]["content"][0]["input"] == {"q": "SG"}
    assert req.body["messages"][2]["role"] == "user"
    assert req.body["messages"][2]["content"][0]["type"] == "tool_result"
    assert req.body["messages"][2]["content"][0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_anthropic_complete_with_tools_parses_streamed_tool_use_and_cache() -> None:
    sse_events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 500, "cache_read_input_tokens": 350}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Checking..."}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "toolu_abc", "name": "web_search", "input": {}}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"q":'}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"Singapore"}'}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 42}},
        {"type": "message_stop"},
    ]
    payload = "\n".join(f"data: {json.dumps(ev)}" for ev in sse_events) + "\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=payload, headers={"content-type": "text/event-stream"})

    profile = _anthropic_profile()
    cfg = AppConfig(profiles={profile.name: profile}, default_profile=profile.name)
    router = LLMRouter(cfg, transport=httpx.MockTransport(handler))
    deltas: List[str] = []

    async def on_delta(tok: str) -> None:
        deltas.append(tok)

    res = await router.complete_with_tools(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}],
        profile_name=profile.name,
        on_text_delta=on_delta,
    )
    await router.aclose()

    assert res.content == "Checking..."
    assert deltas == ["Checking..."]
    assert res.finish_reason == "tool_calls"
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].id == "toolu_abc"
    assert res.tool_calls[0].name == "web_search"
    assert res.tool_calls[0].parsed_arguments() == {"q": "Singapore"}
    assert res.usage.prompt_tokens == 500
    assert res.usage.cached_input_tokens == 350
    assert res.usage.completion_tokens == 42
