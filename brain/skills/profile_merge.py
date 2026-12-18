from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from brain.worker import WorkerMandate, WORKER_PACK_TOOLS

PROFILE_DOMAINS: Dict[str, Set[str]] = {
    "instructions": {"append_worker_prompt"},
    "packs_and_tools": {
        "allowed_packs",
        "enable_tools",
        "disable_tools",
        "argument_narrowing",
    },
    "mandate": {
        "max_steps",
        "max_prompt_tokens_total",
        "max_wall_seconds",
        "browser_mode",
        "allowed_domains",
        "allow_downloads",
        "allow_private_browser",
        "max_page_actions",
        "require_approval_risks",
    },
    "skills": {"visibility", "allowed_tags", "pinned_skill_ids"},
    "integrations": {"mcp_servers"},
    "verifier": {"acceptance_criteria"},
}

SKILL_VISIBILITIES = {"strict", "scoped", "inherit"}


class ProfileValidationError(ValueError):
    pass


@dataclass
class ProfileProjection:
    profile_id: str
    mandate: WorkerMandate
    instructions: str = ""
    verifier_criteria: List[str] = field(default_factory=list)
    enabled_tools: List[str] = field(default_factory=list)
    disabled_tools: List[str] = field(default_factory=list)
    argument_narrowing: Dict[str, Any] = field(default_factory=dict)
    skill_visibility: str = "inherit"
    allowed_skill_tags: List[str] = field(default_factory=list)
    pinned_skill_ids: List[str] = field(default_factory=list)
    pinned_skill_modes: Dict[str, str] = field(default_factory=dict)
    mcp_servers: List[str] = field(default_factory=list)

    def to_checkpoint(self) -> Dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "instructions_chars": len(self.instructions),
            "verifier_criteria": list(self.verifier_criteria),
            "enabled_tools": list(self.enabled_tools),
            "disabled_tools": list(self.disabled_tools),
            "argument_narrowing": dict(self.argument_narrowing),
            "skill_visibility": self.skill_visibility,
            "allowed_skill_tags": list(self.allowed_skill_tags),
            "pinned_skill_ids": list(self.pinned_skill_ids),
            "pinned_skill_modes": dict(self.pinned_skill_modes),
            "mcp_servers": list(self.mcp_servers),
        }


def _ensure_str_list(value: Any, label: str) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        raise ProfileValidationError(f"{label} 必须是数组")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ProfileValidationError(f"{label} 每项必须是非空字符串")


def validate_components(components: Any) -> Dict[str, Any]:
    if components is None:
        return {}
    if not isinstance(components, dict):
        raise ProfileValidationError("components 必须是对象")
    clean: Dict[str, Any] = {}
    for domain, raw in components.items():
        name = str(domain).strip()
        if name not in PROFILE_DOMAINS:
            raise ProfileValidationError(f"未知 WorkerProfile 组件域: {name}")
        if raw is None:
            clean[name] = None
            continue
        if not isinstance(raw, dict):
            raise ProfileValidationError(f"组件域 {name} 必须是对象或 null")
        allowed = PROFILE_DOMAINS[name]
        unknown = set(raw) - allowed
        if unknown:
            raise ProfileValidationError(
                f"组件域 {name} 包含越界字段: {', '.join(sorted(unknown))}"
            )
        clean[name] = dict(raw)

    instructions = clean.get("instructions") or {}
    if isinstance(instructions, dict):
        value = instructions.get("append_worker_prompt")
        if value is not None and not isinstance(value, str):
            raise ProfileValidationError(
                "instructions.append_worker_prompt 必须是字符串"
            )

    packs = clean.get("packs_and_tools") or {}
    if isinstance(packs, dict):
        for key in ("allowed_packs", "enable_tools", "disable_tools"):
            _ensure_str_list(packs.get(key), key)
        narrowing = packs.get("argument_narrowing")
        if narrowing is not None and not isinstance(narrowing, dict):
            raise ProfileValidationError("argument_narrowing 必须是对象")
        if isinstance(narrowing, dict):
            for tool_name, rules in narrowing.items():
                if not isinstance(rules, dict):
                    raise ProfileValidationError(
                        f"argument_narrowing.{tool_name} 必须是对象"
                    )
                for arg_name, rule in rules.items():
                    if not isinstance(rule, dict):
                        raise ProfileValidationError(
                            f"argument_narrowing.{tool_name}.{arg_name} 必须是对象"
                        )
                    unknown_rule = set(rule) - {
                        "allowed_values",
                        "allow_prefix",
                        "deny_patterns",
                        "max_chars",
                        "required",
                    }
                    if unknown_rule:
                        raise ProfileValidationError(
                            f"argument_narrowing.{tool_name}.{arg_name} "
                            f"包含未知约束: {', '.join(sorted(unknown_rule))}"
                        )
                    for key in ("allowed_values", "allow_prefix", "deny_patterns"):
                        if key in rule and not isinstance(rule[key], list):
                            raise ProfileValidationError(
                                f"argument_narrowing.{tool_name}.{arg_name}.{key} 必须是数组"
                            )
                    if "max_chars" in rule and (
                        isinstance(rule["max_chars"], bool)
                        or not isinstance(rule["max_chars"], int)
                        or rule["max_chars"] <= 0
                    ):
                        raise ProfileValidationError(
                            f"argument_narrowing.{tool_name}.{arg_name}.max_chars "
                            "必须是正整数"
                        )
                    if "required" in rule and not isinstance(rule["required"], bool):
                        raise ProfileValidationError(
                            f"argument_narrowing.{tool_name}.{arg_name}.required 必须是布尔"
                        )
                    for pattern in rule.get("deny_patterns") or []:
                        try:
                            re.compile(str(pattern))
                        except re.error as exc:
                            raise ProfileValidationError(
                                f"argument_narrowing 正则无效: {pattern}"
                            ) from exc

    mandate = clean.get("mandate") or {}
    if isinstance(mandate, dict):
        for key in ("max_steps", "max_prompt_tokens_total", "max_wall_seconds", "max_page_actions"):
            value = mandate.get(key)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                raise ProfileValidationError(f"mandate.{key} 必须是整数")
        for key in ("allow_downloads", "allow_private_browser"):
            value = mandate.get(key)
            if value is not None and not isinstance(value, bool):
                raise ProfileValidationError(f"mandate.{key} 必须是布尔")
        _ensure_str_list(mandate.get("allowed_domains"), "mandate.allowed_domains")
        _ensure_str_list(
            mandate.get("require_approval_risks"),
            "mandate.require_approval_risks",
        )
        if "browser_mode" in mandate:
            mode = str(mandate.get("browser_mode") or "").lower()
            if mode not in ("isolated", "live"):
                raise ProfileValidationError("browser_mode 只能是 isolated/live")

    skills = clean.get("skills") or {}
    if isinstance(skills, dict):
        visibility = str(skills.get("visibility") or "inherit").lower()
        if visibility not in SKILL_VISIBILITIES:
            raise ProfileValidationError(
                "skills.visibility 只能是 strict/scoped/inherit"
            )
        for key in ("allowed_tags", "pinned_skill_ids"):
            value = skills.get(key)
            if value is not None and not isinstance(value, list):
                raise ProfileValidationError(f"skills.{key} 必须是数组")
        _ensure_str_list(skills.get("allowed_tags"), "skills.allowed_tags")
        for item in skills.get("pinned_skill_ids") or []:
            if isinstance(item, str):
                continue
            if not isinstance(item, dict) or not str(item.get("skill_id") or "").strip():
                raise ProfileValidationError(
                    "skills.pinned_skill_ids 每项必须是字符串或 {skill_id, evolution_mode}"
                )
            unknown_pin = set(item) - {"skill_id", "evolution_mode"}
            if unknown_pin:
                raise ProfileValidationError(
                    "skills.pinned_skill_ids 包含越界字段: "
                    + ", ".join(sorted(unknown_pin))
                )
            mode = str(item.get("evolution_mode") or "pinned").lower()
            if mode not in ("evolve", "pinned"):
                raise ProfileValidationError(
                    "skills.pinned_skill_ids.evolution_mode 只能是 evolve/pinned"
                )

    integrations = clean.get("integrations") or {}
    if isinstance(integrations, dict):
        servers = integrations.get("mcp_servers")
        if servers is not None and not isinstance(servers, list):
            raise ProfileValidationError("integrations.mcp_servers 必须是数组")
        _ensure_str_list(servers, "integrations.mcp_servers")

    verifier = clean.get("verifier") or {}
    if isinstance(verifier, dict):
        criteria = verifier.get("acceptance_criteria")
        if criteria is not None and not isinstance(criteria, list):
            raise ProfileValidationError("verifier.acceptance_criteria 必须是数组")
        _ensure_str_list(criteria, "verifier.acceptance_criteria")

    return clean


def _merge_value(base: Any, patch: Any, default: Any) -> Any:
    """Three-state merge: absent inherits, null resets, value overrides."""
    if patch is None:
        return default
    if isinstance(patch, dict):
        if not isinstance(base, dict):
            base = {}
        default_dict = default if isinstance(default, dict) else {}
        merged: Dict[str, Any] = dict(base)
        for key, value in patch.items():
            merged[key] = _merge_value(
                base.get(key), value, default_dict.get(key)
            )
        return merged
    return patch


def _string_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _pinned_items(value: Any) -> tuple[List[str], Dict[str, str]]:
    ids: List[str] = []
    modes: Dict[str, str] = {}
    if not isinstance(value, list):
        return ids, modes
    for item in value:
        if isinstance(item, str):
            skill_id, mode = item.strip(), "pinned"
        elif isinstance(item, dict):
            skill_id = str(item.get("skill_id") or "").strip()
            mode = str(item.get("evolution_mode") or "pinned").lower()
        else:
            continue
        if not skill_id or skill_id in modes:
            continue
        ids.append(skill_id[:120])
        modes[skill_id[:120]] = mode if mode in ("evolve", "pinned") else "pinned"
    return ids, modes


def project_profile(
    profile_id: str,
    components: Dict[str, Any],
    base_mandate: WorkerMandate,
    *,
    enforce_escalation: bool = True,
) -> ProfileProjection:
    clean = validate_components(components)
    defaults = WorkerMandate().to_dict()
    base_dict = base_mandate.to_dict()
    mandate_patch = clean.get("mandate")
    if "mandate" in clean:
        effective_dict = _merge_value(base_dict, mandate_patch, defaults)
    else:
        effective_dict = dict(base_dict)
    if not isinstance(effective_dict, dict):
        effective_dict = dict(base_dict)
    if base_mandate.reasoning_only:
        effective_dict["reasoning_only"] = True
    effective = WorkerMandate.from_dict(effective_dict)
    # Profiles may tighten an explicit user mandate, never widen a risky
    # capability that the user did not approve at dispatch time.
    if enforce_escalation:
        if effective.browser_mode == "live" and base_mandate.browser_mode != "live":
            raise ProfileValidationError(
                "WorkerProfile 不能把 isolated 浏览器升级为 live"
            )
        if (
            effective.allow_private_browser
            and not base_mandate.allow_private_browser
        ):
            raise ProfileValidationError(
                "WorkerProfile 不能自行打开 private browser"
            )
        if effective.allow_downloads and not base_mandate.allow_downloads:
            raise ProfileValidationError("WorkerProfile 不能自行打开下载授权")
        base_domains = {item.lower() for item in base_mandate.allowed_domains}
        effective_domains = {item.lower() for item in effective.allowed_domains}
        if effective_domains and not effective_domains.issubset(base_domains):
            raise ProfileValidationError(
                "WorkerProfile 不能新增未在派发时批准的 allowed_domains"
            )
    if effective.browser_mode == "live" and not effective.allowed_domains:
        raise ProfileValidationError(
            "browser_mode=live 时必须同时提供非空 allowed_domains"
        )

    packs = clean.get("packs_and_tools") or {}
    allowed_packs = list(effective.allowed_packs)
    if isinstance(packs, dict) and "allowed_packs" in packs:
        allowed_packs = _string_list(packs.get("allowed_packs"))
    integrations = clean.get("integrations") or {}
    mcp_servers = (
        _string_list(integrations.get("mcp_servers"))
        if isinstance(integrations, dict)
        else []
    )
    for server in mcp_servers:
        if f"mcp:{server}" not in allowed_packs:
            allowed_packs.append(f"mcp:{server}")
    for pack in allowed_packs:
        if pack.startswith("mcp:"):
            continue
        if pack not in WORKER_PACK_TOOLS:
            raise ProfileValidationError(f"未知 Worker 能力包: {pack}")
    effective.allowed_packs = allowed_packs
    effective.profile_id = profile_id

    instructions = ""
    instructions_domain = clean.get("instructions") or {}
    if isinstance(instructions_domain, dict):
        instructions = str(
            instructions_domain.get("append_worker_prompt") or ""
        ).strip()

    verifier = clean.get("verifier") or {}
    verifier_criteria = (
        _string_list(verifier.get("acceptance_criteria"))
        if isinstance(verifier, dict)
        else []
    )

    skills = clean.get("skills") or {}
    visibility = "inherit"
    allowed_tags: List[str] = []
    pinned: List[str] = []
    pinned_modes: Dict[str, str] = {}
    if isinstance(skills, dict):
        visibility = str(skills.get("visibility") or "inherit").lower()
        allowed_tags = _string_list(skills.get("allowed_tags"))
        pinned, pinned_modes = _pinned_items(skills.get("pinned_skill_ids"))

    enabled_tools = (
        _string_list(packs.get("enable_tools"))
        if isinstance(packs, dict)
        else []
    )
    disabled_tools = (
        _string_list(packs.get("disable_tools"))
        if isinstance(packs, dict)
        else []
    )
    narrowing = (
        dict(packs.get("argument_narrowing") or {})
        if isinstance(packs, dict)
        and isinstance(packs.get("argument_narrowing"), dict)
        else {}
    )
    known = {tool for tools in WORKER_PACK_TOOLS.values() for tool in tools}
    known.update({"ask_user", "plan_update", "subagent_explore"})
    for name in [*enabled_tools, *disabled_tools, *narrowing.keys()]:
        if name not in known:
            raise ProfileValidationError(f"未知工具: {name}")

    return ProfileProjection(
        profile_id=profile_id,
        mandate=effective,
        instructions=instructions[:4000],
        verifier_criteria=verifier_criteria[:8],
        enabled_tools=enabled_tools,
        disabled_tools=disabled_tools,
        argument_narrowing=narrowing,
        skill_visibility=visibility,
        allowed_skill_tags=allowed_tags,
        pinned_skill_ids=pinned,
        pinned_skill_modes=pinned_modes,
        mcp_servers=mcp_servers,
    )


def apply_tool_policy(
    registry: Any,
    projection: ProfileProjection,
    full_registry: Any,
) -> Any:
    """Apply enable/disable patches to a Worker sub-registry."""
    for name in projection.disabled_tools:
        registry.unregister(name)
    for name in projection.enabled_tools:
        if registry.get(name) is None:
            tool = full_registry.get(name) if full_registry is not None else None
            if tool is not None:
                registry.register(tool)
    return registry


def check_argument_narrowing(
    tool_name: str,
    arguments: Dict[str, Any],
    narrowing: Dict[str, Any],
) -> Optional[str]:
    """Return a block reason when a call falls outside a profile's narrowing."""
    rules = narrowing.get(tool_name) if isinstance(narrowing, dict) else None
    if not isinstance(rules, dict):
        return None
    for arg_name, rule in rules.items():
        if not isinstance(rule, dict):
            continue
        raw = arguments.get(arg_name)
        if raw is None or str(raw) == "":
            if rule.get("required"):
                return f"WorkerProfile 要求参数 `{arg_name}` 不可为空"
            continue
        text = str(raw)
        allowed = [str(item) for item in rule.get("allowed_values") or []]
        if allowed and text not in allowed:
            return f"WorkerProfile 不允许 `{arg_name}` 取值 `{text[:80]}`"
        prefixes = [str(item) for item in rule.get("allow_prefix") or []]
        if prefixes and not any(text.startswith(prefix) for prefix in prefixes):
            return f"WorkerProfile 要求 `{arg_name}` 以 {prefixes} 开头"
        for pattern in rule.get("deny_patterns") or []:
            try:
                if re.search(str(pattern), text):
                    return f"WorkerProfile 拦截 `{arg_name}` 参数模式"
            except re.error:
                return f"WorkerProfile 参数规则无效: {arg_name}"
        max_chars = rule.get("max_chars")
        if isinstance(max_chars, int) and max_chars > 0 and len(text) > max_chars:
            return f"WorkerProfile 要求 `{arg_name}` 不超过 {max_chars} 字符"
    return None
