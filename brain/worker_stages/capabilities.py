from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Sequence, Set, Tuple

from brain.tools.registry import ToolRegistry
from brain.worker import (
    WORKER_PACK_TOOLS,
    WorkerMandate,
    _NATIVE_NETWORK_TOOLS,
    _NETWORK_TOOLS as _MANDATE_NETWORK_TOOLS,
    _SURFACE_PERSISTENT_WRITE_TOOLS,
    _SURFACE_PROPOSAL_TOOLS,
)
from brain.worker_stages.mandate import (
    mark_legacy_bulk_tools_deferred,
    mark_mcp_tools_deferred,
    mark_plugin_tools_deferred,
)
from brain.worker_stages.outcome import redact_and_clip
from brain.workers.spec import WorkerSpec

RUNTIME_CONTROL_TOOLS: frozenset[str] = frozenset(
    {
        "ask_user",
        "plan_update",
        "tool_expand",
        "read_observation", "observation_read",
        "subagent_explore",
        "batch_map",
    }
)

_LEGACY_EXCLUDED_TOOLS: frozenset[str] = frozenset(
    {"bg_task_submit", "task_dispatch", "screen_understand"}
)

_NETWORK_TOOLS: frozenset[str] = frozenset(
    {"web_search", "web_fetch", "web_image_search", "browser_navigate", "browser_open"}
)

_HOST_DEPENDENT_PREFIXES: tuple[str, ...] = ("macos_",)
_HOST_DEPENDENT_TOOLS: frozenset[str] = frozenset(
    {
        "finder_get_selection",
        "screen_capture",
        "cua_action",
    }
)

_SURFACE_TOOLS: frozenset[str] = frozenset(
    {"live_doc_edit", "live_sheet_edit", "surface_action"}
)

_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "file_write",
        "file_edit",
        "doc_generate",
        "sheet_generate",
        "code_edit",
        "shell_exec",
    }
)

_SKILL_TOOLS: frozenset[str] = frozenset(
    {"skill_discover", "skill_load", "local_skill_discover", "local_skill_load"}
)


def _validate_packs(
    raw_packs: Sequence[str],
    full_registry: ToolRegistry,
) -> Tuple[List[str], List[Dict[str, str]], Set[str]]:
    """Validate packs without wildcarding unknown plugins/empty MCP servers or falling back."""
    valid_packs: List[str] = []
    invalid_packs: List[Dict[str, str]] = []
    allowed_tools: Set[str] = set()
    all_tools = full_registry.list_tools()

    for raw in raw_packs or ():
        pack = str(raw or "").strip()
        if not pack:
            invalid_packs.append({"pack": str(raw), "reason": "empty_pack"})
            continue
        if pack.startswith("mcp:"):
            server = pack[4:].strip()
            if not server:
                invalid_packs.append({"pack": pack, "reason": "empty_mcp_server"})
                continue
            matched = [t.name for t in all_tools if t.name.startswith(f"mcp__{server}__")]
            if pack not in valid_packs:
                valid_packs.append(pack)
            allowed_tools.update(matched)
            continue
        if pack.startswith("plugin:"):
            plugin_id = pack[7:].strip()
            if not plugin_id:
                invalid_packs.append({"pack": pack, "reason": "empty_plugin_id"})
                continue
            matched = [
                t.name
                for t in all_tools
                if getattr(t, "plugin_id", None) == plugin_id
                or t.name.startswith(f"{plugin_id}__")
            ]
            if not matched:
                invalid_packs.append({"pack": pack, "reason": "unknown_or_unloaded_plugin"})
                continue
            if pack not in valid_packs:
                valid_packs.append(pack)
            allowed_tools.update(matched)
            continue
        if pack in WORKER_PACK_TOOLS:
            if pack not in valid_packs:
                valid_packs.append(pack)
            allowed_tools.update(WORKER_PACK_TOOLS[pack])
        else:
            invalid_packs.append({"pack": pack, "reason": "unknown_pack"})

    return valid_packs, invalid_packs, allowed_tools


@dataclass
class CapabilityResolutionResult:
    registry: ToolRegistry
    mode: Literal["production", "dry_run"]
    auth_source: str
    valid_packs: List[str] = field(default_factory=list)
    invalid_packs: List[Dict[str, str]] = field(default_factory=list)
    authorized_tools: List[str] = field(default_factory=list)
    registered_tools: List[str] = field(default_factory=list)
    active_tools: List[str] = field(default_factory=list)
    deferred_tools: List[str] = field(default_factory=list)
    restricted_tools: List[Dict[str, str]] = field(default_factory=list)
    missing_tools: List[Dict[str, str]] = field(default_factory=list)
    disabled_tools: List[Dict[str, str]] = field(default_factory=list)
    runtime_control_tools: List[str] = field(default_factory=list)
    upstream_origin_ambiguous: bool = False
    truncated: bool = False

    def to_snapshot(
        self,
        *,
        redactor: Optional[Callable[[str], str]] = None,
        max_items: int = 40,
    ) -> Dict[str, Any]:
        """Bounded, redacted worker_capabilities_v1 summary (no skill bodies/secrets/raw args)."""
        trunc = self.truncated
        def _clip_list(items: Sequence[str]) -> List[str]:
            nonlocal trunc
            if len(items) > max_items:
                trunc = True
            return [redact_and_clip(str(x), redactor, limit=80) for x in items[:max_items]]

        def _clip_dicts(items: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
            nonlocal trunc
            if len(items) > max_items:
                trunc = True
            out: List[Dict[str, str]] = []
            for d in items[:max_items]:
                out.append(
                    {
                        str(k): redact_and_clip(str(v), redactor, limit=120)
                        for k, v in d.items()
                    }
                )
            return out

        snap = {
            "version": 1,
            "mode": self.mode,
            "auth_source": self.auth_source,
            "upstream_origin_ambiguous": self.upstream_origin_ambiguous,
            "valid_packs": _clip_list(self.valid_packs),
            "invalid_packs": _clip_dicts(self.invalid_packs),
            "authorized_tools": _clip_list(self.authorized_tools),
            "registered_tools": _clip_list(self.registered_tools),
            "active_tools": _clip_list(self.active_tools),
            "deferred_tools": _clip_list(self.deferred_tools),
            "restricted_tools": _clip_dicts(self.restricted_tools),
            "missing_tools": _clip_dicts(self.missing_tools),
            "disabled_tools": _clip_dicts(self.disabled_tools),
            "runtime_control_tools": _clip_list(self.runtime_control_tools),
            "truncated": False,
        }
        snap["truncated"] = trunc
        return snap


def resolve_task_capabilities(
    *,
    full_registry: ToolRegistry,
    mandate: WorkerMandate,
    raw_mandate: Optional[Dict[str, Any]] = None,
    worker_spec: Optional[WorkerSpec] = None,
    profile_projection: Any = None,
    mode: Literal["production", "dry_run"] = "production",
    strict_packs: bool = False,
    has_host_callback: bool = False,
    has_surface_callback: bool = False,
    has_approval_callback: bool = False,
    has_ask_user_callback: bool = True,
    client_skill_catalog: Any = None,
    harness_policy: str = "",
    pre_assembled_registry: Optional[ToolRegistry] = None,
) -> CapabilityResolutionResult:
    """Resolve and audit a task-scoped ToolRegistry without mutating full_registry.

    Enforces:
    - Explicit empty packs or all-invalid packs NEVER fall back to web_research or full surface.
    - WorkerSpec / Profile enable_tools can ONLY select within the authorized ceiling.
    - disable_tools / disable_plugins / disallow_tools / shell_policy='deny' always win.
    - Production and Dry-Run share identical business-tool authorization semantics.
    """
    if mandate.reasoning_only:
        # Do not mutate or inherit a preassembled registry, even its control tools.
        return CapabilityResolutionResult(registry=ToolRegistry(), mode=mode, auth_source="reasoning_only")
    raw_m = raw_mandate if isinstance(raw_mandate, dict) else {}
    explicit_empty_in_raw = bool(
        raw_m.get("explicit_empty_packs") is True
        or raw_m.get("strict_packs") is True
        or (
            mandate.origin in ("router_dispatch", "router_escalated")
            and "allowed_packs" in raw_m
            and isinstance(raw_m.get("allowed_packs"), list)
            and len(raw_m.get("allowed_packs") or []) == 0
        )
    )

    effective_packs: List[str] = list(mandate.allowed_packs or [])
    if mode == "dry_run" and worker_spec is not None and not effective_packs:
        effective_packs = list(worker_spec.tools.allowed_packs) + [
            f"plugin:{pid}" for pid in worker_spec.tools.plugins
        ] + [
            f"mcp:{srv}" for srv in worker_spec.tools.mcp_servers
        ]

    valid_packs: List[str] = []
    invalid_packs: List[Dict[str, str]] = []
    authorized_set: Set[str] = set()
    auth_source = "explicit_packs"

    if effective_packs:
        valid_packs, invalid_packs, authorized_set = _validate_packs(
            effective_packs, full_registry
        )
        if not valid_packs and invalid_packs:
            auth_source = "all_invalid_packs"
        elif invalid_packs:
            auth_source = "mixed_packs"
    elif (
        strict_packs
        or explicit_empty_in_raw
        or worker_spec is not None
        or profile_projection is not None
        or mode == "dry_run"
    ):
        auth_source = "explicit_empty"
    else:
        auth_source = "legacy_low_level_compat"
        for tool in full_registry.list_tools():
            if tool.name not in _LEGACY_EXCLUDED_TOOLS:
                authorized_set.add(tool.name)

    # ask_user is a control-plane action, kept available when registered
    if full_registry.get("ask_user") is not None:
        authorized_set.add("ask_user")

    upstream_ambiguous = bool(
        mandate.origin in ("router_dispatch", "router_escalated")
        and effective_packs == ["web_research"]
        and not raw_m.get("pack_source")
    )

    # Build or audit the task-scoped registry
    if pre_assembled_registry is not None:
        sub = pre_assembled_registry
    else:
        sub = ToolRegistry()
        for tool in full_registry.list_tools():
            if tool.name in authorized_set:
                sub.register(tool, deferred=full_registry.is_deferred(tool.name))

    disabled_reasons: Dict[str, str] = {}
    missing_reasons: Dict[str, str] = {}

    # Track enable_tools requests that exceed authorization ceiling or are missing at runtime
    requested_enables: List[str] = []
    if worker_spec is not None:
        requested_enables.extend(worker_spec.tools.enable_tools or [])
    if profile_projection is not None:
        requested_enables.extend(getattr(profile_projection, "enabled_tools", None) or [])

    for name in requested_enables:
        cleaned = str(name or "").strip()
        if not cleaned:
            continue
        if cleaned not in authorized_set:
            missing_reasons[cleaned] = "blocked_by_authorization_ceiling"
        elif full_registry.get(cleaned) is None:
            missing_reasons[cleaned] = "not_registered_at_runtime"
        elif sub.get(cleaned) is None:
            tool_obj = full_registry.get(cleaned)
            if tool_obj is not None:
                sub.register(tool_obj, deferred=full_registry.is_deferred(cleaned))

    # Enforce hard denials (disable always beats enable!)
    if mandate.disallow_tools:
        for name in mandate.disallow_tools:
            if sub.get(name) is not None or name in authorized_set:
                disabled_reasons[name] = "mandate_disallow"
            sub.unregister(name)

    if profile_projection is not None:
        for name in getattr(profile_projection, "disabled_tools", None) or []:
            if sub.get(name) is not None or name in authorized_set:
                disabled_reasons[name] = "profile_disable"
            sub.unregister(name)

    if worker_spec is not None:
        for name in worker_spec.tools.disable_tools or []:
            if sub.get(name) is not None or name in authorized_set:
                disabled_reasons[name] = "spec_disable_tool"
            sub.unregister(name)
        for plugin_id in worker_spec.tools.disable_plugins or []:
            for tool in list(sub.list_tools()):
                if getattr(tool, "plugin_id", None) == plugin_id or tool.name.startswith(
                    f"{plugin_id}__"
                ):
                    disabled_reasons[tool.name] = f"spec_disable_plugin:{plugin_id}"
                    sub.unregister(tool.name)
        if worker_spec.mandate.shell_policy == "deny":
            if sub.get("shell_exec") is not None or "shell_exec" in authorized_set:
                disabled_reasons["shell_exec"] = "spec_shell_deny"
            sub.unregister("shell_exec")

    if mandate.shell_policy == "deny":
        if sub.get("shell_exec") is not None or "shell_exec" in authorized_set:
            disabled_reasons["shell_exec"] = "mandate_shell_deny"
        sub.unregister("shell_exec")

    # Enforce hard ceiling on pre-assembled registries: no unauthorized business tool may leak in
    for tool in list(sub.list_tools()):
        if tool.name in RUNTIME_CONTROL_TOOLS:
            continue
        if tool.name not in authorized_set:
            disabled_reasons[tool.name] = "outside_authorization_ceiling"
            sub.unregister(tool.name)

    # Consistent deferral for MCP / Plugin / legacy bulk tools in both modes
    mark_mcp_tools_deferred(sub)
    mark_plugin_tools_deferred(sub)
    if auth_source == "legacy_low_level_compat":
        mark_legacy_bulk_tools_deferred(sub)

    # Audit runtime availability & restrictions (W5.2a, P1-2)
    # Mirror ToolExecutor._resolve_active_schema() visibility filtering so
    # active_tools reflects tools actually exposed in model requests while
    # registered_tools and restricted_tools record policy-hidden tools clearly.
    restricted_list: List[Dict[str, str]] = []
    hidden_by_policy: Set[str] = set()
    registered_active = sorted(t.name for t in sub.list_active_tools())
    deferred_names = sorted(t.name for t in sub.list_deferred_tools())
    all_final_names = sorted(t.name for t in sub.list_tools())
    runtime_ctrl = [n for n in all_final_names if n in RUNTIME_CONTROL_TOOLS]

    for name in all_final_names:
        if not mandate.allow_network and (
            name in _NETWORK_TOOLS
            or name in _MANDATE_NETWORK_TOOLS
            or name in _NATIVE_NETWORK_TOOLS
            or name.startswith("mcp__")
        ):
            restricted_list.append({"tool": name, "reason": "network_disabled"})
            hidden_by_policy.add(name)
        if (
            mandate.surface_write_policy == "read_only"
            and name in (_SURFACE_PERSISTENT_WRITE_TOOLS | _SURFACE_PROPOSAL_TOOLS)
        ):
            restricted_list.append({"tool": name, "reason": "surface_write_policy:read_only"})
            hidden_by_policy.add(name)
        elif (
            mandate.surface_write_policy == "propose_diff"
            and name in _SURFACE_PERSISTENT_WRITE_TOOLS
        ):
            restricted_list.append({"tool": name, "reason": "surface_write_policy:propose_diff"})
            hidden_by_policy.add(name)
        if (
            name in _HOST_DEPENDENT_TOOLS or name.startswith(_HOST_DEPENDENT_PREFIXES)
        ) and not has_host_callback:
            restricted_list.append({"tool": name, "reason": "host_callback_unavailable"})
        if name in _SURFACE_TOOLS and not has_surface_callback:
            restricted_list.append({"tool": name, "reason": "surface_callback_unavailable"})
        if name == "ask_user" and not has_ask_user_callback:
            restricted_list.append({"tool": name, "reason": "ask_user_unavailable"})
        if name in _SKILL_TOOLS and client_skill_catalog is None:
            restricted_list.append({"tool": name, "reason": "skill_catalog_unavailable"})
        if name == "shell_exec" and mandate.shell_policy == "confirm" and not has_approval_callback:
            restricted_list.append({"tool": name, "reason": "approval_callback_unavailable"})
        if name in _WRITE_TOOLS and not mandate.writable_paths and mode == "production":
            restricted_list.append({"tool": name, "reason": "writable_paths_unconfigured"})

    active_names = [n for n in registered_active if n not in hidden_by_policy]

    # Check pack-declared tools missing from full_registry
    for pack in valid_packs:
        if pack in WORKER_PACK_TOOLS:
            for tname in sorted(WORKER_PACK_TOOLS[pack]):
                if tname not in disabled_reasons and full_registry.get(tname) is None:
                    missing_reasons.setdefault(tname, f"missing_in_runtime_registry:{pack}")

    return CapabilityResolutionResult(
        registry=sub,
        mode=mode,
        auth_source=auth_source,
        valid_packs=valid_packs,
        invalid_packs=invalid_packs,
        authorized_tools=sorted(authorized_set),
        registered_tools=all_final_names,
        active_tools=active_names,
        deferred_tools=deferred_names,
        restricted_tools=restricted_list,
        missing_tools=[
            {"tool": k, "reason": v} for k, v in sorted(missing_reasons.items())
        ],
        disabled_tools=[
            {"tool": k, "reason": v} for k, v in sorted(disabled_reasons.items())
        ],
        runtime_control_tools=runtime_ctrl,
        upstream_origin_ambiguous=upstream_ambiguous,
    )


_F3_CANDIDATE_SECTION_MARKER = "【本机可选专业技能候选（按需读取，可组合也可跳过）】"


def build_skill_usage_summary(
    *,
    injected_skill_ids: Sequence[str] = (),
    injected_external_ids: Sequence[str] = (),
    injected_client_ids: Sequence[str] = (),
    candidate_tokens: Optional[int] = None,
    surfaced_candidate_ids: Optional[Sequence[str]] = None,
    context_text: str = "",
    trace_steps: Sequence[Any] = (),
    catalog_available: bool = False,
) -> Dict[str, Any]:
    """Separately track skill candidates, explicit injection, discovery, load, and post-load tool use."""
    discovered_ok = 0
    loaded_ok = 0
    last_load_idx = -1
    for idx, st in enumerate(trace_steps or ()):
        tname = str(getattr(st, "tool_name", "") or "")
        status = str(getattr(st, "status", "") or "")
        if tname in ("skill_discover", "local_skill_discover") and status == "ok":
            discovered_ok += 1
        elif tname in ("skill_load", "local_skill_load") and status == "ok":
            loaded_ok += 1
            last_load_idx = idx

    post_load_tools: List[str] = []
    if last_load_idx >= 0:
        for st in list(trace_steps)[last_load_idx + 1 :]:
            tname = str(getattr(st, "tool_name", "") or "")
            if tname and tname not in RUNTIME_CONTROL_TOOLS and tname not in _SKILL_TOOLS:
                if tname not in post_load_tools:
                    post_load_tools.append(tname)

    # P1-3 / P1-4: Prefer structured bundle metadata; when unavailable, require
    # catalog_available AND both F3's exact section header AND at least one candidate
    # entry line (`- `...``) after the header (never treating a header-only fragment
    # or unavailable catalog as surfaced!).
    if surfaced_candidate_ids is not None:
        candidates_surfaced: Optional[bool] = len(surfaced_candidate_ids) > 0
        candidates_source = "structured_bundle_ids"
    elif not catalog_available:
        candidates_surfaced = False
        candidates_source = "catalog_unavailable"
    elif candidate_tokens is not None and candidate_tokens > 0:
        candidates_surfaced = True
        candidates_source = "structured_bundle_tokens"
    elif _F3_CANDIDATE_SECTION_MARKER in (context_text or ""):
        after_header = (context_text or "").split(_F3_CANDIDATE_SECTION_MARKER, 1)[1]
        has_candidate_entry = any(
            line.strip().startswith("- `") for line in after_header.splitlines()
        )
        if has_candidate_entry:
            candidates_surfaced = True
            candidates_source = "context_section_entries"
        else:
            candidates_surfaced = None
            candidates_source = "header_only_unconfirmed"
    else:
        candidates_surfaced = False
        candidates_source = "not_surfaced"

    adoption_status = (
        "observed_tool_after_load"
        if post_load_tools
        else ("loaded_adoption_unknown" if loaded_ok > 0 else "not_loaded")
    )
    return {
        "catalog_available": bool(catalog_available),
        "candidates_surfaced": candidates_surfaced,
        "candidates_metadata_source": candidates_source,
        "explicit_injected_count": (
            len(injected_skill_ids) + len(injected_external_ids) + len(injected_client_ids)
        ),
        "injected_local_ids": list(injected_skill_ids)[:12],
        "injected_external_ids": list(injected_external_ids)[:12],
        "injected_client_ids": list(injected_client_ids)[:12],
        "discovered_ok_count": discovered_ok,
        "loaded_ok_count": loaded_ok,
        "post_load_tools": post_load_tools[:12],
        "adoption_status": adoption_status,
    }


def format_capability_notice(
    cap: CapabilityResolutionResult,
    *,
    has_ask_user: bool = True,
) -> str:
    """Concise, deduplicated capability notice ONLY when restrictions/gaps/deferred tools exist."""
    lines: List[str] = []
    if cap.restricted_tools:
        items = ", ".join(
            f"{r['tool']}({r['reason']})" for r in cap.restricted_tools[:8]
        )
        lines.append(f"- 受限能力（不可假设直接生效）：{items}")
    blocked_or_missing = [
        m
        for m in cap.missing_tools
        if m.get("reason") == "blocked_by_authorization_ceiling"
        or m.get("reason") == "not_registered_at_runtime"
    ]
    if blocked_or_missing:
        items = ", ".join(
            f"{m['tool']}({m['reason']})" for m in blocked_or_missing[:8]
        )
        lines.append(f"- 未获授权或当前缺失：{items}")
    if cap.invalid_packs:
        items = ", ".join(
            f"{p['pack']}({p['reason']})" for p in cap.invalid_packs[:6]
        )
        lines.append(f"- 无效能力包（已忽略）：{items}")
    if cap.deferred_tools:
        items = ", ".join(cap.deferred_tools[:10])
        lines.append(f"- 延迟可展开工具（需先调用 tool_expand 展开）：{items}")
    if not lines:
        return ""
    guidance = (
        "如首选能力受限或缺失，请优先使用当前已获授权的替代工具完成可交付部分；"
        + (
            "若存在关键缺口，可通过 ask_user 追问 1 个最关键问题（追问不自动授权）；"
            if has_ask_user
            else "当前无交互追问通道，请诚实保留已完成部分并说明缺口；"
        )
        + "禁止编造未执行的工具结果。"
    )
    return "[当前任务能力边界]\n" + "\n".join(lines) + "\n" + guidance
