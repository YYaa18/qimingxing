from __future__ import annotations

from typing import Any, Dict

from brain.tools.base import Tool, ToolExecutionContext, ToolResult


class _ConfirmTool(Tool):
    name = "confirm_op"
    description = "test tool"
    parameters_schema = {"type": "object", "properties": {}}
    default_risk = "confirm"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        return ToolResult(ok=True, output="ok")


def test_default_scope_is_tool_plus_canonical_arguments() -> None:
    tool = _ConfirmTool()
    first = tool.approval_scope_key({"path": "/tmp/a", "mode": "write"})
    reordered = tool.approval_scope_key({"mode": "write", "path": "/tmp/a"})
    different = tool.approval_scope_key({"path": "/tmp/b", "mode": "write"})

    assert first is not None
    assert first.startswith("confirm_op:")
    assert first == reordered
    assert first != different


def test_empty_arguments_still_get_a_stable_scope() -> None:
    tool = _ConfirmTool()

    assert tool.approval_scope_key({}) == tool.approval_scope_key({})
    assert tool.approval_scope_key({}) != tool.approval_scope_key({"x": 1})
