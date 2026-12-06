from __future__ import annotations

from typing import Any, Dict

from brain.tools.base import Tool, ToolExecutionContext, ToolResult


class ScreenUnderstandTool(Tool):
    name = "screen_understand"
    description = (
        "Actively inspect the current desktop screen and return a dated, privacy-filtered "
        "text observation. Call this only when the user asks about the current desktop, "
        "window, UI, visible error, chart, or when you need to verify an on-screen result. "
        "Do not call for general chat, pure web research, or when a screenshot/region "
        "attachment is already provided. Visual inspection is a default capability; "
        "privacy mode and sensitive-window guards still apply."
    )
    parameters_schema: Dict[str, Any] = {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "Optional focus for the visual observation, e.g. what to read or verify.",
            }
        },
        "additionalProperties": False,
    }
    default_risk = "safe"
    concurrency_safe = False

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在请求查看当前屏幕…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        question = str(arguments.get("question") or "").strip()
        return await ctx.invoke_screen_understand(question)
