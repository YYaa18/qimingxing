from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, ToolCallRequest
from brain.tools import Tool, ToolExecutionContext, ToolExecutor, ToolRegistry, ToolResult
from brain.tools.permissions import decide_tool_permission, normalize_permission_mode


class _DummyTool(Tool):
    def __init__(self, name: str, risk: str = "confirm") -> None:
        self.name = name
        self.description = name
        self.parameters_schema = {"type": "object", "properties": {}}
        self.default_risk = risk  # type: ignore[assignment]
        self.calls = 0

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls += 1
        return ToolResult(ok=True, output="ok")


class _Router(LLMRouter):
    def __init__(self, config: AppConfig, tool_name: str) -> None:
        super().__init__(config)
        self.tool_name = tool_name
        self.step = 0

    async def complete_with_tools(self, messages, tools, *, profile_name=None, on_text_delta=None):
        self.step += 1
        if self.step == 1:
            return LLMCompletionResult(
                content="",
                finish_reason="tool_calls",
                tool_calls=[ToolCallRequest(id="c1", name=self.tool_name, arguments_json="{}")],
            )
        return LLMCompletionResult(content="完成", finish_reason="stop")


def _config() -> AppConfig:
    return AppConfig(
        default_profile="mock_local",
        profiles={"mock_local": ProfileConfig(name="mock_local", label="Mock", provider="mock", model="m")},
    )


def test_permission_mode_normalization() -> None:
    assert normalize_permission_mode("plan") == "plan"
    assert normalize_permission_mode("FULL") == "full"
    assert normalize_permission_mode("invalid") == "confirm"
    assert normalize_permission_mode(None) == "confirm"


@pytest.mark.parametrize(
    "tool_name,risk,mode,expected",
    [
        ("screen_understand", "safe", "plan", "allow"),
        ("screen_understand", "safe", "confirm", "allow"),
        ("screen_understand", "safe", "autonomous", "allow"),
        ("screen_understand", "safe", "full", "allow"),
        ("doc_generate", "confirm", "plan", "block"),
        ("doc_generate", "confirm", "confirm", "confirm"),
        ("doc_generate", "confirm", "autonomous", "allow"),
        ("doc_generate", "confirm", "full", "allow"),
        ("shell_exec", "confirm", "plan", "block"),
        ("shell_exec", "confirm", "confirm", "confirm"),
        ("shell_exec", "confirm", "autonomous", "confirm"),
        ("shell_exec", "confirm", "full", "allow"),
        ("mcp__unknown", "confirm", "autonomous", "confirm"),
        ("mcp__unknown", "confirm", "full", "allow"),
        ("shell_exec", "blocked", "full", "block"),
    ],
)
def test_permission_matrix(tool_name: str, risk: str, mode: str, expected: str) -> None:
    assert decide_tool_permission(tool_name, risk, mode) == expected  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_internal_approval_respects_permission_mode() -> None:
    cfg = _config()

    async def callback(*args, **kwargs):
        return True, False

    full = ToolExecutionContext(turn_id="t1", session_id="s1", config=cfg, permission_mode="full", on_approval=callback)
    assert await full.request_approval(tool_name="shell_exec", risk_level="confirm", summary="x") == (True, False)

    autonomous = ToolExecutionContext(turn_id="t2", session_id="s1", config=cfg, permission_mode="autonomous", on_approval=callback)
    assert await autonomous.request_approval(tool_name="doc_generate", risk_level="confirm", summary="x") == (True, False)

    plan = ToolExecutionContext(turn_id="t3", session_id="s1", config=cfg, permission_mode="plan", on_approval=callback)
    assert await plan.request_approval(tool_name="doc_generate", risk_level="confirm", summary="x") == (False, False)


@pytest.mark.asyncio
async def test_hub_injects_permission_mode_into_dynamic_context() -> None:
    from brain.hub.core import Hub

    cfg = _config()

    class CaptureRouter(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.messages = []

        async def complete_with_tools(self, messages, tools, *, profile_name=None, on_text_delta=None):
            self.messages = list(messages)
            return LLMCompletionResult(content="完成", finish_reason="stop")

    class WS:
        async def send_text(self, text: str) -> None:
            return None

    router = CaptureRouter(cfg)
    hub = Hub(llm_router=router, config=cfg)
    conn = hub.register(WS())
    conn.role = "body"
    await hub._run_turn(conn, "t_permission_ctx", "你好", permission_mode="full")
    assert "【当前 Agent 权限模式】full" in str(router.messages[-1].get("content"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,tool_name,expected_calls",
    [
        ("plan", "doc_generate", 0),
        ("autonomous", "doc_generate", 1),
        ("full", "shell_exec", 1),
    ],
)
async def test_executor_applies_permission_mode(mode: str, tool_name: str, expected_calls: int) -> None:
    cfg = _config()
    tool = _DummyTool(tool_name, "confirm")
    router = _Router(cfg, tool_name)

    async def unexpected_approval(*args, **kwargs):
        raise AssertionError("approval should have been skipped or blocked before callback")

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=cfg,
        permission_mode=mode,
        on_approval=unexpected_approval,
    )
    await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "执行"}],
        registry=ToolRegistry([tool]),
        ctx=ctx,
    )
    assert tool.calls == expected_calls
