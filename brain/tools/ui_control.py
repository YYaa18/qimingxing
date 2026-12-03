from __future__ import annotations

from typing import Any, Dict, Optional

from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel

_ACTIONS = {
    "open_workspace": ("打开工作区", "已打开工作区。"),
    "open_settings": ("打开设置", "已打开设置。"),
    "open_quick_entry": ("唤起快速输入框", "已唤起快速输入框。"),
    "detach_workspace": ("拆分工作区", "已把工作区拆到独立窗口。"),
    "close_workspace": ("收起工作区", "已收起工作区。"),
}


class OpenQimingxingUITool(Tool):
    """Lets the assistant drive its own native shell instead of guessing filesystem paths."""

    name = "open_qimingxing_ui"
    description = (
        "打开或切换启明星自己的界面组件。用户说“打开工作区 / 看看我的工作区 / "
        "打开某篇知识库文档 / 打开设置 / 唤起输入框”时，必须调用本工具；不要用 shell、Finder、文件系统或 "
        "其他应用去推断工作区路径。action 取值：open_workspace（打开工作区，可选传 doc_path 直接在活文档工作台打开指定 Wiki 页，"
        "或传 sheet_path 直接打开指定智能表）、"
        "detach_workspace（把工作区拆分为独立窗口）、close_workspace（收起侧翼）、"
        "open_settings（设置，可选 tab）、"
        "open_quick_entry（快速输入框）。"
    )
    default_risk: RiskLevel = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "open_workspace",
                    "open_settings",
                    "open_quick_entry",
                    "detach_workspace",
                    "close_workspace",
                ],
                "description": "要打开的启明星界面组件。",
            },
            "tab": {
                "type": "string",
                "description": "可选，仅 open_settings 使用，例如 general / routing。",
            },
            "doc_path": {
                "type": "string",
                "description": "可选，仅 open_workspace 使用；传入 Wiki 相对路径（如 topics/foo.md）可直接打开对应活文档。",
            },
            "sheet_path": {
                "type": "string",
                "description": "可选，仅 open_workspace 使用；传入表格相对路径（如 projects.qtable.json）可直接打开对应智能表。",
            },
            "focus_heading": {
                "type": "string",
                "description": "可选，配合 doc_path 定位到文档内的指定章节标题。",
            },
        },
        "required": ["action"],
    }

    def approval_scope_key(self, arguments: Dict[str, Any]) -> Optional[str]:
        return None

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        action = str(arguments.get("action") or "")
        label = _ACTIONS.get(action, ("打开界面", ""))[0]
        return f"正在{label}…"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        action = str(arguments.get("action") or "")
        return _ACTIONS.get(action, ("打开界面", ""))[0]

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        action = str(arguments.get("action") or "").strip()
        if action not in _ACTIONS:
            return ToolResult(
                ok=False,
                output=f"不支持的 action：{action}",
                summary="界面操作无效",
                status="error",
            )

        doc_path = str(arguments.get("doc_path") or "").strip()
        sheet_path = str(arguments.get("sheet_path") or "").strip()
        focus_heading = str(arguments.get("focus_heading") or "").strip()
        if action == "open_workspace" and doc_path and sheet_path:
            return ToolResult(
                ok=False,
                output="doc_path 与 sheet_path 不能同时使用。",
                summary="界面参数无效",
                status="error",
            )
        if action == "open_workspace" and sheet_path:
            surface_res = await ctx.invoke_surface_action(
                "live_sheet",
                "sheet.open",
                {"sheet_path": sheet_path},
            )
            if surface_res.ok:
                return ToolResult(
                    ok=True,
                    output=f"已在智能表格工作台打开 `{sheet_path}`。",
                    summary=f"已打开智能表 {sheet_path}",
                    metadata={
                        "action": action,
                        "sheet_path": sheet_path,
                        "surface_status": surface_res.status or "opened",
                    },
                )
            if surface_res.error_code != "not_supported":
                err = ctx.config.redact_secrets(
                    surface_res.error_message or surface_res.error_code or "打开智能表失败"
                )
                return ToolResult(
                    ok=False,
                    output=f"打开智能表 `{sheet_path}` 失败：{err}",
                    summary="打开智能表失败",
                    status="error",
                    metadata={
                        "action": action,
                        "sheet_path": sheet_path,
                        "error_code": surface_res.error_code,
                    },
                )
        if action == "open_workspace" and doc_path:
            surface_res = await ctx.invoke_surface_action(
                "live_doc",
                "doc.open",
                {"doc_path": doc_path, "focus_heading": focus_heading},
            )
            if surface_res.ok:
                return ToolResult(
                    ok=True,
                    output=f"已在活文档工作台打开 `{doc_path}`。",
                    summary=f"已打开活文档 {doc_path}",
                    metadata={
                        "action": action,
                        "doc_path": doc_path,
                        "surface_status": surface_res.status or "opened",
                    },
                )
            if surface_res.error_code != "not_supported":
                err = ctx.config.redact_secrets(
                    surface_res.error_message or surface_res.error_code or "打开文档失败"
                )
                return ToolResult(
                    ok=False,
                    output=f"打开活文档 `{doc_path}` 失败：{err}",
                    summary="打开活文档失败",
                    status="error",
                    metadata={
                        "action": action,
                        "doc_path": doc_path,
                        "error_code": surface_res.error_code,
                    },
                )

        args: Dict[str, Any] = {}
        tab = str(arguments.get("tab") or "").strip()
        if action == "open_settings" and tab:
            args["tab"] = tab
        if action == "open_workspace":
            if doc_path:
                args["doc_path"] = doc_path
            if sheet_path:
                args["sheet_path"] = sheet_path
            if focus_heading:
                args["focus_heading"] = focus_heading

        ok, error = await ctx.request_ui_command(action, args)
        label, success_output = _ACTIONS[action]
        if ok:
            return ToolResult(
                ok=True,
                output=success_output,
                summary=label,
                metadata={"action": action},
            )
        return ToolResult(
            ok=False,
            output=f"{label}失败：{error or '界面不可用'}",
            summary=f"{label}失败",
            status="error",
            metadata={"action": action, "error": error},
        )
