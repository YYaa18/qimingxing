from __future__ import annotations

from typing import Literal

from protocol.models import RiskLevel

AgentPermissionMode = Literal["plan", "confirm", "autonomous", "full"]
PermissionDecision = Literal["allow", "confirm", "block"]

# Plan mode is deliberately read/proposal/visual only. Unknown tools fail closed.
_PLAN_ALLOWED_TOOLS = frozenset({
    "ask_user",
    "batch_map",
    "bg_task_inspect",
    "bg_task_list",
    "browser_extract",
    "browser_handoff",
    "browser_open",
    "browser_snapshot",
    "clipboard_read",
    "doc_inspect",
    "doc_insert_sheet_embed",
    "doc_propose_diff",
    "finder_get_selection",
    "get_resource_vein_context",
    "inbox_scan",
    "list_tasks",
    "macos_browser_tabs",
    "macos_calendar_list",
    "macos_mail_search",
    "macos_notes_search",
    "macos_reminders_list",
    "memory_search",
    "observation_read",
    "open_qimingxing_ui",
    "screen_understand",
    "search_veins",
    "sheet_control_view",
    "sheet_propose_diff",
    "local_skill_discover",
    "local_skill_load",
    "sheet_aggregate",
    "sheet_query",
    "sheet_read",
    "workbook_highlight",
    "workbook_inspect_layout",
    "workbook_propose_edits",
    "workbook_read_range",
    "skill_discover",
    "skill_load",
    "task_inspect",
    "trace_inspect",
    "web_fetch",
    "web_image_search",
    "web_search",
    "wiki_neighbors",
    "wiki_read",
    "wiki_search",
    "work_history_inspect",
})

# Autonomous mode may perform ordinary workspace writes without a prompt.
# External side effects, control-plane actions, code execution and unknown MCP
# tools still require explicit confirmation.
_AUTONOMOUS_ALLOW_TOOLS = frozenset({
    "doc_generate",
    "doc_match_rename",
    "doc_rename",
    "mutate_vein_node",
    "pdf_ops",
    "sheet_create_task_board",
    "sheet_link_doc",
    "sheet_propose_diff",
    "sheet_run_row_task",
    "sheet_run_script",
    "sheet_save_view",
    "sheet_script_save",
    "sheet_transform",
    "wiki_create_doc",
    "wiki_update_doc",
    "workbook_convert_mode",
    "workbook_propose_edits",
})


def normalize_permission_mode(value: str | None) -> AgentPermissionMode:
    mode = str(value or "confirm").strip().lower()
    if mode in ("plan", "confirm", "autonomous", "full"):
        return mode  # type: ignore[return-value]
    return "confirm"


def decide_tool_permission(
    tool_name: str,
    risk: RiskLevel,
    mode: str | None,
) -> PermissionDecision:
    """Return the Agent policy decision after hard safety checks have passed."""
    normalized = normalize_permission_mode(mode)
    if risk == "blocked":
        return "block"
    if normalized == "plan":
        return "allow" if tool_name in _PLAN_ALLOWED_TOOLS else "block"
    if normalized == "confirm":
        return "confirm" if risk == "confirm" else "allow"
    if normalized == "autonomous":
        if risk == "safe" or tool_name in _AUTONOMOUS_ALLOW_TOOLS:
            return "allow"
        return "confirm"
    return "allow"
