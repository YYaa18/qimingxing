from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, ToolCallRequest
from brain.screen_router import OCRProvider, ScreenUnderstandingRouter
from brain.tools import ToolExecutionContext, ToolExecutor, ToolRegistry, ToolResult, build_default_tool_registry
from brain.tools.screen_tool import ScreenUnderstandTool
from brain.worker import ROUTER_BUCKET_QUICK, ROUTER_TOOL_NAMES, WORKER_PACK_TOOLS, build_router_registry
from protocol.models import ContextScreenRefPayload, InputTextPayload


class _ScriptedRouter(LLMRouter):
    def __init__(self, config: AppConfig, steps: List[LLMCompletionResult]) -> None:
        super().__init__(config)
        self.steps = list(steps)
        self.recorded_messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> LLMCompletionResult:
        self.recorded_messages.append([dict(m) for m in messages])
        result = self.steps.pop(0) if self.steps else LLMCompletionResult(content="完成", finish_reason="stop")
        if result.content and on_text_delta is not None:
            await on_text_delta(result.content)
        return result


def _config() -> AppConfig:
    return AppConfig(
        default_profile="mock_local",
        profiles={"mock_local": ProfileConfig(name="mock_local", label="Mock", provider="mock", model="m")},
    )


def _tool_call(call_id: str) -> LLMCompletionResult:
    return LLMCompletionResult(
        content="",
        finish_reason="tool_calls",
        tool_calls=[ToolCallRequest(id=call_id, name="screen_understand", arguments_json="{}")],
    )


def test_input_text_carries_agent_permission_mode() -> None:
    assert InputTextPayload(text="你好").permission_mode == "confirm"
    assert InputTextPayload(text="看看桌面", permission_mode="full").permission_mode == "full"


def test_screen_tool_is_a_default_safe_visual_capability() -> None:
    tool = ScreenUnderstandTool()
    assert tool.name == "screen_understand"
    assert tool.default_risk == "safe"
    assert tool.concurrency_safe is False
    assert tool.approval_scope_key({}).startswith("screen_understand:")


def test_screen_tool_is_foreground_only_and_visible_in_quick_bucket() -> None:
    registry = build_default_tool_registry(_config())
    assert registry.get("screen_understand") is not None
    assert "screen_understand" in ROUTER_TOOL_NAMES
    assert "screen_understand" in ROUTER_BUCKET_QUICK
    assert all("screen_understand" not in tools for tools in WORKER_PACK_TOOLS.values())
    quick = build_router_registry(registry, bucket="quick")
    assert quick.get("screen_understand") is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["plan", "confirm", "autonomous", "full"])
async def test_screen_tool_is_available_in_every_permission_mode(mode: str) -> None:
    cfg = _config()
    router = _ScriptedRouter(cfg, [_tool_call("c1"), LLMCompletionResult(content="看到了")])
    capture_calls: List[str] = []

    async def capture(question: str) -> ToolResult:
        capture_calls.append(question)
        return ToolResult(ok=True, output="屏幕观察")

    async def unexpected_approval(*args, **kwargs):
        raise AssertionError("visual capability must not require Agent permission approval")

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=cfg,
        on_approval=unexpected_approval,
        on_screen_understand=capture,
        permission_mode=mode,
    )
    await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "看看我桌面有什么内容"}],
        registry=ToolRegistry([ScreenUnderstandTool()]),
        ctx=ctx,
    )
    assert capture_calls == [""]


@pytest.mark.asyncio
async def test_screen_tool_without_runtime_callback_returns_error() -> None:
    ctx = ToolExecutionContext(turn_id="t1", session_id="s1", config=_config())
    result = await ScreenUnderstandTool().execute({}, ctx)
    assert result.ok is False
    assert result.status == "error"


class _FakeOCR(OCRProvider):
    async def extract_text(self, image_bytes: bytes, content_type: str = "image/jpeg") -> str:
        return "可见 API Key: sk-testsecret123456789\n当前窗口：测试页面"


@pytest.mark.asyncio
async def test_prepare_observation_returns_redacted_text_and_usage() -> None:
    cfg = _config()
    router = ScreenUnderstandingRouter(_FakeOCR(), config=cfg)
    text, path, usage = await router.prepare_observation(
        image_bytes=b"fakejpeg",
        content_type="image/jpeg",
        screen_ref=ContextScreenRefPayload(
            request_id="r1",
            turn_id="t1",
            status="ok",
            artifact_id="a1",
            target_app="TestApp",
            target_title="Test Window",
        ),
    )
    assert path == "ocr"
    assert "sk-testsecret123456789" not in text
    assert "***REDACTED***" in text
    assert usage is not None and usage.slot == "vision_ocr"
