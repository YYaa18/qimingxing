from __future__ import annotations

from dataclasses import fields

from brain.config import AppConfig
from brain.memory.skills import _PITFALL_DISTILL_PROMPT, _SKILL_DISTILL_PROMPT
from brain.skills.contract_loader import load_contract, load_prompt
from brain.skills.profile_merge import PROFILE_DOMAINS, ProfileProjection
from brain.tools import build_default_tool_registry
from brain.worker import ROUTER_TOOL_NAMES, WORKER_PACK_TOOLS, WorkerMandate

# Mandate fields that deliberately cannot be patched by a WorkerProfile.
_MANDATE_EXEMPT = {
    "origin",  # provenance, not a capability switch
    "allowed_packs",  # projected by packs_and_tools
    "writable_paths",  # only an explicit user dispatch may grant writes
    "profile_id",  # selection input, not a boundary value
    "reasoning_only",  # immutable dispatch restriction, never profile-selectable
    "allow_network",  # frozen WorkerSpec/user boundary
    "shell_policy",  # executor hard gate, not a profile capability
    "surface_write_policy",  # frozen surface authority
    "max_reworks",  # frozen model budget
    "max_cost_cny",  # frozen model budget
    "trust_tier",  # provenance/security ceiling, never profile-selectable
    "disallow_tools",  # hard deny ceiling; profiles may only add restrictions
    "max_approval_requests",  # frozen approval budget, not a profile capability
    "allowed_plugins",  # event-trigger code-plugin allowlist, never profile-selectable
}

# Router surface is a static KV prefix contract. Adding a tool here is a
# deliberate product decision and must update this frozen list.
_EXPECTED_ROUTER_TOOLS = {
    "ask_user",
    "cancel_task",
    "clipboard_read",
    "doc_inspect",
    "doc_propose_diff",
    "finder_get_selection",
    "generate_image",
    "get_resource_vein_context",
    "list_tasks",
    "macos_calendar_create",
    "macos_calendar_list",
    "macos_notes_create",
    "macos_notes_search",
    "macos_reminders_create",
    "macos_reminders_list",
    "memory_search",
    "mutate_vein_node",
    "open_qimingxing_ui",
    "render_ui_surface",
    "schedule_task",
    "screen_understand",
    "search_veins",
    "sheet_aggregate",
    "sheet_control_view",
    "sheet_propose_diff",
    "sheet_query",
    "sheet_read",
    "sheet_run_script",
    "sheet_save_view",
    "sheet_script_save",
    "task_cancel",
    "task_dispatch",
    "task_followup",
    "task_inspect",
    "tool_expand",
    "trace_inspect",
    "trigger_manage",
    "web_image_search",
    "web_search",
    "wiki_create_doc",
    "wiki_read",
    "wiki_search",
    "wiki_update_doc",
    "work_history_inspect",
}


def test_profile_contracts_match_runtime_domains() -> None:
    contract_domains = {}
    for name in PROFILE_DOMAINS:
        contract = load_contract(name)
        assert contract.metadata.get("domain") == name
        contract_domains[name] = set(contract.metadata.get("fields") or [])
    assert contract_domains == PROFILE_DOMAINS


def test_every_mandate_field_is_projected_or_explicitly_exempt() -> None:
    mandate_fields = {field.name for field in fields(WorkerMandate)}
    covered = set(PROFILE_DOMAINS["mandate"]) | _MANDATE_EXEMPT
    assert mandate_fields == covered


def test_projection_checkpoint_covers_every_projection_field() -> None:
    projection_fields = set(ProfileProjection.__dataclass_fields__)
    checkpoint = ProfileProjection(
        profile_id="p", mandate=WorkerMandate()
    ).to_checkpoint()
    # `mandate` is serialized separately as checkpoint["effective_mandate"];
    # instruction text is represented by its length to keep checkpoints small.
    assert projection_fields - {"mandate", "instructions"} == set(checkpoint) - {
        "instructions_chars"
    }


def test_router_surface_is_frozen_and_excludes_worker_capabilities() -> None:
    assert ROUTER_TOOL_NAMES == _EXPECTED_ROUTER_TOOLS
    for forbidden in (
        "shell_exec",
        "python_sandbox",
        "skill_discover",
        "skill_load",
        "skill_install",
        "skill_manage",
        "browser_act",
    ):
        assert forbidden not in ROUTER_TOOL_NAMES


def test_all_declared_pack_tools_exist_and_worker_registry_isolated() -> None:
    names = {tool.name for tool in build_default_tool_registry(AppConfig()).list_tools()}
    declared = {tool for tools in WORKER_PACK_TOOLS.values() for tool in tools}
    assert declared - names == set()
    assert ROUTER_TOOL_NAMES - names == set()
    # Control-plane tools must never be granted through a pack.
    assert "task_dispatch" not in declared
    assert "bg_task_submit" not in declared
    assert "screen_understand" not in declared


def test_distillation_prompts_are_single_sourced() -> None:
    assert _SKILL_DISTILL_PROMPT == load_prompt("skill_distill")
    assert _PITFALL_DISTILL_PROMPT == load_prompt("pitfall_distill")
    assert "合法 JSON" in _SKILL_DISTILL_PROMPT
    assert "避免下一次重复踩坑" in _PITFALL_DISTILL_PROMPT


def test_tools_layer_isolates_macos_native_commands_to_platform_layer() -> None:
    """macOS subprocess calls (pbpaste / qlmanage / osascript JXA) live under brain/platform/, not brain/tools/."""
    from pathlib import Path

    tools_dir = Path(__file__).resolve().parent.parent / "brain" / "tools"
    for py_file in sorted(tools_dir.glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        assert '"pbpaste"' not in src and "'pbpaste'" not in src, (
            f"{py_file.name} must delegate clipboard reads via HostCapabilityBroker instead of invoking pbpaste directly"
        )
        assert '"qlmanage"' not in src and "'qlmanage'" not in src, (
            f"{py_file.name} must delegate desktop actions via brain.platform.adapters instead of invoking qlmanage directly"
        )
        assert 'create_subprocess_exec(\n            "osascript"' not in src and 'create_subprocess_exec("osascript"' not in src, (
            f"{py_file.name} must delegate osascript execution via brain.platform.adapters"
        )
