from __future__ import annotations

from brain.tools.registry import ToolExpandTool, ToolRegistry
from brain.worker import WorkerMandate
from brain.workers.spec import WorkerSpec

_SURFACE_POLICY_RANK = {"direct": 0, "propose_diff": 1, "read_only": 2}


def narrow_mandate_for_worker_spec(
    mandate: WorkerMandate,
    worker_spec: WorkerSpec,
) -> WorkerMandate:
    """Strictly narrow a WorkerMandate using a frozen WorkerSpec (never expand)."""
    mandate.max_steps = min(mandate.max_steps, worker_spec.model.max_steps)
    mandate.max_reworks = min(mandate.max_reworks, worker_spec.model.max_reworks)
    mandate.max_cost_cny = min(mandate.max_cost_cny, worker_spec.model.max_cost_cny)
    mandate.max_wall_seconds = min(
        mandate.max_wall_seconds, worker_spec.model.max_wall_seconds
    )
    mandate.allow_network = mandate.allow_network and worker_spec.mandate.allow_network

    if worker_spec.mandate.shell_policy == "deny" or mandate.shell_policy == "deny":
        mandate.shell_policy = "deny"
    elif worker_spec.mandate.shell_policy == "safe_only" or mandate.shell_policy == "safe_only":
        mandate.shell_policy = "safe_only"
    else:
        mandate.shell_policy = "confirm"

    mandate.surface_write_policy = max(
        (mandate.surface_write_policy, worker_spec.mandate.surface_write_policy),
        key=lambda policy: _SURFACE_POLICY_RANK.get(policy, 0),
    )
    return mandate


def mark_mcp_tools_deferred(
    registry: ToolRegistry,
    *,
    threshold: int = 8,
) -> bool:
    """Defer MCP tools behind `tool_expand` when count reaches `threshold`."""
    mcp_tools = [t.name for t in registry.list_tools() if t.name.startswith("mcp__")]
    if len(mcp_tools) < max(1, int(threshold)):
        return False
    for name in mcp_tools:
        registry.set_deferred(name, True)
    if registry.get(ToolExpandTool.name) is None:
        registry.register(ToolExpandTool(registry))
    return True


def mark_plugin_tools_deferred(
    registry: ToolRegistry,
    *,
    threshold: int = 6,
) -> bool:
    """Defer each plugin's tools behind tool_expand at the configured threshold."""
    grouped: dict[str, list[str]] = {}
    for tool in registry.list_tools():
        plugin_id = str(getattr(tool, "plugin_id", "") or "")
        if not plugin_id and "__" in tool.name and not tool.name.startswith("mcp__"):
            plugin_id = tool.name.split("__", 1)[0]
        if plugin_id:
            grouped.setdefault(plugin_id, []).append(tool.name)
    changed = False
    for names in grouped.values():
        if len(names) < max(1, int(threshold)):
            continue
        for name in names:
            changed = registry.set_deferred(name, True) or changed
    if changed and registry.get(ToolExpandTool.name) is None:
        registry.register(ToolExpandTool(registry))
    return changed


_LEGACY_BULK_DEFERRED_PREFIXES = (
    "browser_",
    "macos_",
    "trigger_",
    "skill_",
    "vein_",
)
_LEGACY_BULK_DEFERRED_NAMES = frozenset(
    {
        "pdf_ops",
        "doc_match_rename",
        "doc_rename",
        "generate_image",
        "web_image_search",
        "sheet_create_task_board",
        "sheet_run_script",
        "sheet_script_save",
        "sheet_transform",
        "schedule_task",
        "cancel_task",
        "toggle_task",
        "manage_timer",
        "file_organize",
        "git_ops",
    }
)


def mark_legacy_bulk_tools_deferred(
    registry: ToolRegistry,
    *,
    threshold: int = 36,
) -> bool:
    """Defer bulky specialized tools on legacy packless Workers behind `tool_expand`.

    Keeps core research/file/wiki/doc/task/sheet tools immediately callable while
    trimming ~74-tool prompt schema bloat on escalated/sheet-task Workers.
    """
    active = registry.list_active_tools()
    if len(active) < max(1, int(threshold)):
        return False
    deferred_any = False
    for tool in active:
        name = tool.name
        if name in _LEGACY_BULK_DEFERRED_NAMES or name.startswith(_LEGACY_BULK_DEFERRED_PREFIXES):
            if registry.set_deferred(name, True):
                deferred_any = True
    if deferred_any and registry.get(ToolExpandTool.name) is None:
        registry.register(ToolExpandTool(registry))
    return deferred_any
