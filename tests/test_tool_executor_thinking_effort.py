from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig
from brain.llm_router import LLMCompletionResult, ToolCallRequest
from brain.tools.base import ToolExecutionContext
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry


class _ExplicitEffortRouter:
    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        thinking_effort: Optional[str] = None,
    ) -> LLMCompletionResult:
        return LLMCompletionResult()


class _KwargsEffortRouter:
    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        **kwargs: Any,
    ) -> LLMCompletionResult:
        return LLMCompletionResult()


class _LegacyRouter:
    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
    ) -> LLMCompletionResult:
        return LLMCompletionResult()


@pytest.mark.parametrize(
    ("router", "supported"),
    [
        (_ExplicitEffortRouter(), True),
        (_KwargsEffortRouter(), True),
        (_LegacyRouter(), False),
    ],
)
def test_thinking_effort_support_detection(router: Any, supported: bool) -> None:
    assert ToolExecutor(router)._supports_thinking_effort() is supported


@pytest.mark.asyncio
async def test_thinking_effort_survives_tool_step_and_wrap_up() -> None:
    class _Router:
        def __init__(self) -> None:
            self.efforts: List[Optional[str]] = []

        async def complete_with_tools(
            self,
            messages: List[Dict[str, Any]],
            tools: List[Dict[str, Any]],
            **kwargs: Any,
        ) -> LLMCompletionResult:
            self.efforts.append(kwargs.get("thinking_effort"))
            if len(self.efforts) == 1:
                return LLMCompletionResult(
                    tool_calls=[
                        ToolCallRequest(
                            id="call_missing",
                            name="missing_tool",
                            arguments_json="{}",
                        )
                    ]
                )
            return LLMCompletionResult(content="试运行收尾完成")

    router = _Router()
    ctx = ToolExecutionContext(
        turn_id="turn_thinking_effort",
        session_id="session_thinking_effort",
        config=AppConfig(),
    )
    result = await ToolExecutor(router).run(
        messages=[{"role": "user", "content": "测试"}],
        registry=ToolRegistry(),
        ctx=ctx,
        max_steps=1,
        thinking_effort="high",
    )

    assert result.final_text == "试运行收尾完成"
    assert router.efforts == ["high", "high"]
