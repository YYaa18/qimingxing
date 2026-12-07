from __future__ import annotations

from typing import TYPE_CHECKING, Iterable, Literal

from brain.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from brain.config import AppConfig
    from brain.worker import WorkerMandate

HarnessPolicy = Literal["control", "lean"]

LEAN_ELIGIBLE_PACKS = frozenset({"doc_office", "dev_ops", "browser_auto"})
MINIMAL_TOOLS_BY_PACK: dict[str, frozenset[str]] = {
    "doc_office": frozenset(
        {
            "doc_inspect",
            "sheet_read",
            "sheet_run_script",
            "pdf_ops",
            "doc_generate",
            "python_sandbox",
        }
    ),
    "dev_ops": frozenset({"shell_exec", "python_sandbox"}),
    "browser_auto": frozenset(
        {
            "browser_open",
            "browser_snapshot",
            "browser_act",
            "browser_extract",
            "doc_generate",
            "python_sandbox",
        }
    ),
}
ALWAYS_KEEP_TOOLS = frozenset({"ask_user", "memory_search", "plan_update"})


def resolve_harness_policy(
    config: "AppConfig",
    mandate: "WorkerMandate",
    *,
    worker_slug: str = "general",
) -> HarnessPolicy:
    """Resolve and freeze the policy for one background task.

    Lean is deliberately conservative: unknown packs, profiles, custom Workers,
    MCP and knowledge/external-skill tasks stay on the control path.
    """
    if not getattr(getattr(config, "experimental", None), "lean_harness", False):
        return "control"
    packs = {str(pack).strip() for pack in (mandate.allowed_packs or []) if str(pack).strip()}
    if not packs or not packs <= LEAN_ELIGIBLE_PACKS:
        return "control"
    if str(getattr(mandate, "profile_id", "") or "").strip():
        return "control"
    if str(worker_slug or "general").strip().lower() != "general":
        return "control"
    if getattr(config, "mcp_servers", None):
        return "control"
    return "lean"


def minimal_tools_for_packs(packs: Iterable[str]) -> set[str]:
    selected = set(ALWAYS_KEEP_TOOLS)
    for pack in packs:
        pack_tools = MINIMAL_TOOLS_BY_PACK.get(str(pack))
        if pack_tools is None:
            raise ValueError(f"No Lean Harness tool policy for pack: {pack}")
        selected.update(pack_tools)
    return selected


def apply_lean_tool_policy(registry: ToolRegistry, packs: Iterable[str]) -> ToolRegistry:
    """Narrow an already mandate/profile-filtered Worker registry."""
    keep = minimal_tools_for_packs(packs)
    for tool in list(registry.list_tools()):
        if tool.name not in keep:
            registry.unregister(tool.name)
    return registry
