from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set

if TYPE_CHECKING:
    from brain.tools.registry import ToolRegistry

# Fixed Router surface. Keep this list sorted/deterministic; it is part of the
# KV prefix contract. Heavy execution tools are physically absent here.
ROUTER_TOOL_NAMES: Set[str] = {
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
    "sheet_control_view",
    "sheet_propose_diff",
    "sheet_aggregate",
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

# Static ordered Router tool buckets: each bucket has a fixed, deterministic
# tool set so KV / Prefix Cache stays intact per bucket while cutting Schema
# tokens and tool-selection entropy on lightweight or single-surface turns.
ROUTER_BUCKET_QUICK: Set[str] = {
    "ask_user",
    "clipboard_read",
    "finder_get_selection",
    "get_resource_vein_context",
    "memory_search",
    "open_qimingxing_ui",
    "render_ui_surface",
    "screen_understand",
    "search_veins",
    "task_cancel",
    "task_dispatch",
    "task_followup",
    "task_inspect",
    "tool_expand",
    "web_search",
    "wiki_read",
    "wiki_search",
}

ROUTER_BUCKET_LIVE_DOC: Set[str] = ROUTER_BUCKET_QUICK | {
    "doc_inspect",
    "doc_propose_diff",
    "wiki_create_doc",
    "wiki_update_doc",
}

ROUTER_BUCKET_LIVE_SHEET: Set[str] = ROUTER_BUCKET_QUICK | {
    "sheet_control_view",
    "sheet_propose_diff",
    "sheet_aggregate",
    "sheet_query",
    "sheet_read",
    "sheet_run_script",
    "sheet_save_view",
    "sheet_script_save",
}

ROUTER_BUCKET_VEINS: Set[str] = ROUTER_BUCKET_QUICK | {
    "mutate_vein_node",
}

ROUTER_TOOL_BUCKETS: Dict[str, Set[str]] = {
    "quick": ROUTER_BUCKET_QUICK,
    "live_doc": ROUTER_BUCKET_LIVE_DOC,
    "live_sheet": ROUTER_BUCKET_LIVE_SHEET,
    "veins": ROUTER_BUCKET_VEINS,
    "full": ROUTER_TOOL_NAMES,
}

_FULL_BUCKET_RE = re.compile(
    r"(日历|日程|提醒|待办|备忘录|笔记|定时|闹钟|每天|每周|每月|取消任务|任务列表"
    r"|画一张|画一幅|生成图|生图|找图|搜图|配图|壁纸|照片|实拍|外观图"
    r"|打开工作区|打开设置|唤起输入框|设置页|偏好设置|排障|返工|踩坑|trace|触发器|自动化规则|连接器|webhook|trigger"
    r"|失败|报错|错误|后台任务|历史任务|异常原因"
    r"|calendar|reminder|notes?|schedule|generate_image|web_image_search"
    r"|\.xlsx|\.xls|\.csv|\.pdf|\.docx)",
    re.IGNORECASE,
)
_SHEET_BUCKET_RE = re.compile(
    r"(智能表|表格|工作表|透视|汇总表|看板|甘特|公式|字段|脚本|sheet_|\.qtable)",
    re.IGNORECASE,
)
_DOC_BUCKET_RE = re.compile(
    r"(活文档|文档|修订|diff|改稿|润色|段落|全文|doc_inspect|doc_propose)",
    re.IGNORECASE,
)
_VEIN_BUCKET_RE = re.compile(
    r"(脉络|分支节点|组合节点|空白节点|自由节点|节点备注|vein|mutate_vein)",
    re.IGNORECASE,
)


def select_router_bucket(
    user_text: str,
    *,
    active_surfaces: Iterable[str] = (),
    attachments: Iterable[str] = (),
    context_refs: Iterable[Any] = (),
) -> str:
    """Deterministically select a static Router tool bucket from UI state + rules."""
    text = str(user_text or "").strip()
    surfaces = {str(s).strip() for s in (active_surfaces or ()) if str(s).strip()}
    if list(attachments or ()):
        return "full"
    if _FULL_BUCKET_RE.search(text):
        return "full"

    ref_kinds = {
        str(getattr(ref, "kind", "") or (ref.get("kind") if isinstance(ref, dict) else "")).strip().lower()
        for ref in (context_refs or ())
    }
    has_sheet = "live_sheet" in surfaces or "sheet" in ref_kinds or bool(_SHEET_BUCKET_RE.search(text))
    has_doc = "live_doc" in surfaces or "wiki" in ref_kinds or "doc" in ref_kinds or bool(_DOC_BUCKET_RE.search(text))
    has_vein = "veins" in surfaces or "vein" in ref_kinds or "vein_node" in ref_kinds or bool(_VEIN_BUCKET_RE.search(text))

    if (has_sheet and has_doc) or (has_vein and (has_sheet or has_doc)):
        return "full"
    if has_vein:
        return "veins"
    if has_sheet:
        return "live_sheet"
    if has_doc:
        return "live_doc"
    return "quick"


WORKER_PACK_TOOLS: Dict[str, Set[str]] = {
    "web_research": {
        "web_search",
        "web_fetch",
        "web_image_search",
        "memory_search",
        "wiki_search",
        "wiki_read",
        "wiki_neighbors",
        "search_veins",
        "get_resource_vein_context",
    },
    "dev_ops": {
        "shell_exec",
        "python_sandbox",
        "task_inspect",
        "trace_inspect",
        "memory_search",
        "work_history_inspect",
        "inbox_scan",
        "finder_get_selection",
        "wiki_search",
        "wiki_read",
        "wiki_neighbors",
        "wiki_create_doc",
        "wiki_update_doc",
    },
    "macos_office": {
        "macos_notes_search",
        "macos_notes_create",
        "macos_calendar_list",
        "macos_calendar_create",
        "macos_reminders_list",
        "macos_reminders_create",
        "macos_mail_search",
        "macos_mail_draft",
        "macos_browser_tabs",
        "memory_search",
    },
    "media_studio": {"finder_get_selection", "web_image_search", "generate_image"},
    "doc_office": {
        "doc_inspect",
        "sheet_control_view",
        "sheet_propose_diff",
        "sheet_aggregate",
    "sheet_query",
        "sheet_read",
        "sheet_run_script",
        "sheet_save_view",
        "sheet_script_save",
        "sheet_transform",
        "pdf_ops",
        "doc_generate",
        "doc_rename",
        "doc_match_rename",
        "python_sandbox",
        "memory_search",
        "wiki_search",
        "wiki_read",
        "wiki_neighbors",
        "wiki_create_doc",
        "wiki_update_doc",
        "search_veins",
        "get_resource_vein_context",
    },
    "knowledge_wiki": {
        "memory_search",
        "wiki_search",
        "wiki_read",
        "wiki_neighbors",
        "wiki_create_doc",
        "wiki_update_doc",
        "search_veins",
        "get_resource_vein_context",
        "mutate_vein_node",
        "journal_append",
        "wiki_compile",
        "doc_propose_diff",
        "sheet_control_view",
        "sheet_propose_diff",
        "sheet_aggregate",
    "sheet_query",
        "sheet_read",
        "sheet_run_script",
        "sheet_save_view",
        "sheet_script_save",
        "local_skill_discover",
        "local_skill_load",
        "skill_discover",
        "skill_load",
    },
    "external_skills": {
        "local_skill_discover",
        "local_skill_load",
        "skill_discover",
        "skill_load",
        "skill_install",
        "skill_manage",
        "python_sandbox",
    },
    "browser_auto": {
        "browser_open",
        "browser_snapshot",
        "browser_act",
        "browser_extract",
        "browser_handoff",
    },
}

_WRITE_PATH_KEYS = (
    "path",
    "output_path",
    "dest",
    "destination",
    "artifact_path",
    "target_path",
    "output_dir",
    "sheet_path",
    "doc_path",
)
_WRITE_TOOLS = {
    "shell_exec",
    "python_sandbox",
    "macos_notes_create",
    "macos_calendar_create",
    "macos_reminders_create",
    "macos_mail_draft",
    "sheet_transform",
    "sheet_script_save",
    "sheet_run_script",
    "pdf_ops",
    "doc_generate",
    "doc_rename",
    "doc_match_rename",
    "journal_append",
    "wiki_compile",
    "wiki_create_doc",
    "wiki_update_doc",
    "skill_install",
    "skill_manage",
    "browser_act",
}
_SURFACE_PROPOSAL_TOOLS = frozenset({"doc_propose_diff", "sheet_propose_diff"})
_SURFACE_PERSISTENT_WRITE_TOOLS = _WRITE_TOOLS - {"shell_exec"}
# Wiki-internal writers enforce their own `wiki/` sandbox and never touch
# arbitrary host filesystem paths, so they do not require host `writable_paths`.
_WIKI_INTERNAL_WRITE_TOOLS = frozenset(
    {"wiki_create_doc", "wiki_update_doc", "wiki_compile", "journal_append"}
)
_NETWORK_TOOLS = frozenset(
    {
        "web_search",
        "web_fetch",
        "web_image_search",
        "skill_discover",
        "generate_image",
        "browser_open",
        "browser_snapshot",
        "browser_act",
        "browser_extract",
        "browser_handoff",
        "skill_install",
        "skill_manage",
    }
)
_NATIVE_NETWORK_TOOLS = frozenset(
    {"deepseek_web_search", "deepseek_read_url", "googleSearch", "urlContext"}
)
_SHELL_POLICIES = frozenset({"deny", "safe_only", "confirm"})
_SURFACE_WRITE_POLICIES = frozenset({"read_only", "propose_diff", "direct"})



def build_router_registry(
    full: ToolRegistry,
    *,
    include_mcp: bool = False,
    extra_tool_names: Optional[Iterable[str]] = None,
    bucket: Optional[str] = None,
    include_deferred_overflow: bool = False,
) -> ToolRegistry:
    """Fixed production surface: only the selected static Router bucket is active.

    Unknown tools are excluded by default. `bucket` selects one of the static
    Prefix-Cache-friendly tool buckets (`quick`, `live_doc`, `live_sheet`, `full`);
    omitting `bucket` preserves the full `ROUTER_TOOL_NAMES` allow-list.
    When `include_deferred_overflow=True` (and `tool_discovery_mode() == "autonomous"`),
    remaining authorized tools in `ROUTER_TOOL_NAMES` are registered as `deferred=True`
    so they stay out of the initial OpenAI schema while remaining discoverable via
    `deferred_catalog_prompt()` and `tool_expand`.
    """
    from brain.autonomy_flags import tool_discovery_mode
    from brain.tools.registry import ToolRegistry

    base_names = ROUTER_TOOL_BUCKETS.get(str(bucket or "full"), ROUTER_TOOL_NAMES)
    allowed_initial = set(base_names)
    if extra_tool_names:
        allowed_initial.update(str(name) for name in extra_tool_names if str(name).strip())

    # E2.2: Distinguish initial visible bucket from full authorized Router set.
    # Authorized tools outside the initial bucket remain discoverable on-demand
    # as deferred tools via `tool_expand`, without bloating the initial schema.
    allow_on_demand = bool(include_deferred_overflow and tool_discovery_mode() == "autonomous")
    authorized_pool = set(ROUTER_TOOL_NAMES) | allowed_initial if allow_on_demand else allowed_initial

    registry = ToolRegistry()
    for tool in full.list_tools():
        name = tool.name
        if name in allowed_initial:
            registry.register(tool, deferred=full.is_deferred(name))
        elif allow_on_demand and name in authorized_pool:
            registry.register(tool, deferred=True)
        elif include_mcp and name.startswith("mcp__"):
            registry.register(tool, deferred=full.is_deferred(name))
    return registry


_VISUAL_MEDIA_ZH_KEYWORDS = (
    "图片",
    "配图",
    "找图",
    "搜图",
    "找几张图",
    "看图",
    "照片",
    "壁纸",
    "实拍",
    "海报",
    "封面图",
    "插图",
    "头像",
    "美图",
    "图集",
    "风景图",
    "长什么样",
    "长啥样",
    "外观图",
    "参考图",
    "素材图",
    "画一张",
    "画一幅",
    "生成图",
    "生图",
)
_VISUAL_MEDIA_EN_RE = re.compile(
    r"\b(?:images?|photos?|pictures?|wallpapers?|illustrations?|posters?|thumbnails?|visuals?|web_image_search|generate_image)\b",
    re.IGNORECASE,
)


def task_requests_visual_media(goal_prompt: str, title: str = "") -> bool:
    """Return True only when the task explicitly asks for photos/visual assets."""
    combined = f"{title or ''}\n{goal_prompt or ''}".strip()
    if not combined:
        return False
    if any(kw in combined for kw in _VISUAL_MEDIA_ZH_KEYWORDS):
        return True
    return bool(_VISUAL_MEDIA_EN_RE.search(combined))


def build_worker_registry(
    full: ToolRegistry,
    allowed_packs: Iterable[str],
) -> ToolRegistry:
    from brain.tools.registry import ToolRegistry

    # Clarification is a control-plane action, not a capability pack: a Worker
    # that cannot ask must either guess or burn steps. Keep it available to
    # every packed task.
    allowed: Set[str] = {"ask_user"}
    for pack in allowed_packs or []:
        pack_name = str(pack or "").strip()
        if pack_name.startswith("mcp:"):
            server = pack_name[4:].strip()
            if server:
                allowed.update(
                    tool.name
                    for tool in full.list_tools()
                    if tool.name.startswith(f"mcp__{server}__")
                )
            continue
        if pack_name.startswith("plugin:"):
            plugin_id = pack_name[7:].strip()
            if plugin_id:
                allowed.update(
                    tool.name
                    for tool in full.list_tools()
                    if getattr(tool, "plugin_id", None) == plugin_id
                    or tool.name.startswith(f"{plugin_id}__")
                )
            continue
        allowed.update(WORKER_PACK_TOOLS.get(pack_name, set()))
    registry = ToolRegistry()
    for tool in full.list_tools():
        if tool.name in allowed:
            registry.register(tool, deferred=full.is_deferred(tool.name))
    return registry


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def path_within(path: str, roots: Iterable[str]) -> bool:
    target = _real(path)
    for root in roots:
        base = _real(root)
        if target == base or target.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


@dataclass
class WorkerMandate:
    origin: str = "explicit_user"
    trust_tier: str = "explicit_user"
    allowed_packs: List[str] = field(default_factory=list)
    writable_paths: List[str] = field(default_factory=list)
    allow_network: bool = True
    shell_policy: str = "confirm"
    surface_write_policy: str = "direct"
    max_steps: int = 24
    max_reworks: int = 2
    max_cost_cny: float = 2.0
    max_prompt_tokens_total: int = 180_000
    max_wall_seconds: int = 600
    browser_mode: str = "isolated"
    allowed_domains: List[str] = field(default_factory=list)
    allow_downloads: bool = False
    allow_private_browser: bool = False
    max_page_actions: int = 40
    profile_id: str = ""
    require_approval_risks: List[str] = field(default_factory=lambda: ["high", "destructive"])
    disallow_tools: List[str] = field(default_factory=list)
    max_approval_requests: int = 10
    allowed_plugins: List[str] = field(default_factory=list)
    reasoning_only: bool = False

    def __post_init__(self) -> None:
        if self.reasoning_only:
            self.allowed_packs = []
            self.writable_paths = []
            self.allowed_plugins = []
            self.allow_network = self.allow_downloads = self.allow_private_browser = False
            self.shell_policy = "deny"
            self.surface_write_policy = "read_only"

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "WorkerMandate":
        data = raw if isinstance(raw, dict) else {}
        def _strs(key: str) -> List[str]:
            value = data.get(key)
            return [str(v) for v in value if str(v).strip()] if isinstance(value, list) else []
        return cls(
            origin=str(data.get("origin") or "explicit_user"),
            trust_tier=str(data.get("trust_tier") or "explicit_user"),
            reasoning_only=data.get("reasoning_only") is True,
            allowed_packs=_strs("allowed_packs"),
            writable_paths=_strs("writable_paths"),
            allow_network=bool(data.get("allow_network", True)),
            shell_policy=(
                str(data.get("shell_policy") or "confirm")
                if str(data.get("shell_policy") or "confirm") in _SHELL_POLICIES
                else "confirm"
            ),
            surface_write_policy=(
                str(data.get("surface_write_policy") or "direct")
                if str(data.get("surface_write_policy") or "direct") in _SURFACE_WRITE_POLICIES
                else "direct"
            ),
            max_steps=max(1, min(64, int(data.get("max_steps") or 24))),
            max_reworks=max(0, min(5, int(data.get("max_reworks", 2)))),
            max_cost_cny=max(0.0, float(data.get("max_cost_cny", 2.0))),
            max_prompt_tokens_total=max(10_000, int(data.get("max_prompt_tokens_total") or 180_000)),
            max_wall_seconds=max(30, min(3600, int(data.get("max_wall_seconds") or 600))),
            browser_mode=(
                str(data.get("browser_mode") or "isolated").lower()
                if str(data.get("browser_mode") or "isolated").lower() in ("isolated", "live")
                else "isolated"
            ),
            allowed_domains=_strs("allowed_domains"),
            allow_downloads=bool(data.get("allow_downloads", False)),
            allow_private_browser=bool(
                data.get("allow_private_browser", False)
            ),
            max_page_actions=max(1, min(200, int(data.get("max_page_actions") or 40))),
            profile_id=str(data.get("profile_id") or "").strip()[:80],
            require_approval_risks=_strs("require_approval_risks") or ["high", "destructive"],
            disallow_tools=_strs("disallow_tools"),
            max_approval_requests=max(0, min(50, int(data.get("max_approval_requests") or 10))),
            allowed_plugins=_strs("allowed_plugins"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "origin": self.origin,
            "trust_tier": self.trust_tier,
            "reasoning_only": self.reasoning_only,
            "allowed_packs": list(self.allowed_packs),
            "writable_paths": list(self.writable_paths),
            "allow_network": self.allow_network,
            "shell_policy": self.shell_policy,
            "surface_write_policy": self.surface_write_policy,
            "max_steps": self.max_steps,
            "max_reworks": self.max_reworks,
            "max_cost_cny": self.max_cost_cny,
            "max_prompt_tokens_total": self.max_prompt_tokens_total,
            "max_wall_seconds": self.max_wall_seconds,
            "browser_mode": self.browser_mode,
            "allowed_domains": list(self.allowed_domains),
            "allow_downloads": self.allow_downloads,
            "allow_private_browser": self.allow_private_browser,
            "max_page_actions": self.max_page_actions,
            "profile_id": self.profile_id,
            "require_approval_risks": list(self.require_approval_risks),
            "disallow_tools": list(self.disallow_tools),
            "max_approval_requests": self.max_approval_requests,
            "allowed_plugins": list(self.allowed_plugins),
        }

    def resource_keys(self) -> List[str]:
        keys = [f"path:{_real(p)}" for p in self.writable_paths]
        if "macos_office" in self.allowed_packs:
            keys.extend(["app:notes", "app:calendar", "app:reminders", "app:mail"])
        if "browser_auto" in self.allowed_packs:
            if self.browser_mode == "live":
                keys.append("browser:live_session")
            else:
                keys.append("browser:isolated_profile")
        return sorted(set(keys))


def usage_cost_cny(usages: Iterable[Any]) -> float:
    return sum(max(0.0, float(getattr(u, "estimated_cost_cny", 0.0) or 0.0)) for u in usages)


def worker_budget_rejection(
    mandate: WorkerMandate,
    usages: Iterable[Any],
    *,
    profile: Any = None,
) -> Optional[str]:
    """Check the frozen budget before any potentially billable model call."""
    limit = max(0.0, float(mandate.max_cost_cny))
    spent = usage_cost_cny(usages)
    if limit == 0.0 and profile is not None:
        from brain.config import is_local_provider

        provider = str(getattr(profile, "provider", "") or "")
        provider_id = str(getattr(profile, "provider_id", "") or "")
        base_url = str(getattr(profile, "base_url", "") or "")
        protocol = str(getattr(profile, "protocol", "") or "")
        if provider != "mock" and not is_local_provider(provider_id, base_url, protocol):
            return "max_cost_cny=0 已禁止付费模型调用"
    if spent >= limit and not (limit == 0.0 and spent == 0.0):
        return (
            f"模型预算已用尽（累计 ¥{spent:.4f} / 上限 ¥{limit:.4f}），"
            "已禁止后续模型调用"
        )
    return None


def validate_tool_allowed(
    *,
    tool_name: str,
    arguments: Dict[str, Any],
    mandate: WorkerMandate,
    allowed_tools: Optional[Set[str]] = None,
    tool: Any = None,
) -> Optional[str]:
    """Return a hard-rejection reason, or None when the call is within mandate."""
    if mandate.reasoning_only:
        return "纯推理任务不执行工具"
    if tool_name in set(mandate.disallow_tools):
        return f"工具 `{tool_name}` 已被 mandate.disallow_tools 硬禁止"
    if allowed_tools is not None and tool_name not in allowed_tools:
        return f"工具 `{tool_name}` 不在当前 Worker Capability Pack 内"
    dynamic_or_mcp = (
        tool_name.startswith("mcp__")
        or "mcp" in tool_name.lower()
        or bool(getattr(tool, "dynamic", False))
        or bool(getattr(tool, "is_dynamic", False))
    )
    if not mandate.allow_network and (
        tool_name in _NETWORK_TOOLS
        or tool_name in _NATIVE_NETWORK_TOOLS
        or dynamic_or_mcp
    ):
        return f"工具 `{tool_name}` 被 allow_network=false 硬阻断"
    if tool_name == "shell_exec" and mandate.shell_policy == "deny":
        return "shell_policy=deny 已硬阻断 shell_exec"
    safe_shell = False
    if tool_name == "shell_exec" and tool is not None:
        try:
            safe_shell = tool.classify_risk(arguments) == "safe"
        except Exception:
            safe_shell = False
    persistent_write = (
        tool_name in _SURFACE_PERSISTENT_WRITE_TOOLS
        or (tool_name == "shell_exec" and not safe_shell)
        or dynamic_or_mcp
    )
    proposal = tool_name in _SURFACE_PROPOSAL_TOOLS
    if mandate.surface_write_policy == "read_only" and (persistent_write or proposal):
        return f"surface_write_policy=read_only 已阻断写入/提案工具 `{tool_name}`"
    if mandate.surface_write_policy == "propose_diff" and persistent_write:
        return f"surface_write_policy=propose_diff 仅允许提案，已阻断持久写工具 `{tool_name}`"
    if (persistent_write or proposal) and tool_name not in _WIKI_INTERNAL_WRITE_TOOLS:
        roots = mandate.writable_paths
        supplied = [
            str(arguments.get(key) or "").strip()
            for key in _WRITE_PATH_KEYS
            if str(arguments.get(key) or "").strip()
        ]
        if supplied and roots and any(not path_within(p, roots) for p in supplied):
            return "写入路径超出 mandate.writable_paths"
        if persistent_write and supplied and not roots:
            return "当前任务没有写入授权"
    return None


_CLAIMED_PATH_RE = re.compile(
    r"(?<![\w:/])(?!//)(/[^\s`\"'<>|]+?\.(?:md|markdown|txt|json|csv|tsv|xlsx|xlsm|docx|pptx|png|jpe?g|webp|gif|pdf|mp3|wav|m4a|mp4|mov|html?))",
    re.IGNORECASE,
)
_OUTPUT_INTENT_RE = re.compile(
    r"(?:输出|保存|写入|生成|沉淀|产出|交付|落盘|创建|导出|write|save|output|create|generate|export)",
    re.IGNORECASE,
)
_INPUT_INTENT_RE = re.compile(
    r"(?:读取|读入|对比|核对|分析|源(?:文件|表|码)?|原始|不要修改|严禁修改|input|read|source)",
    re.IGNORECASE,
)


def extract_required_output_paths(
    goal_prompt: str,
    writable_paths: Sequence[str],
) -> List[str]:
    """Extract explicit absolute deliverable paths requested in goal_prompt inside writable roots."""
    text = str(goal_prompt or "")
    roots = [
        Path(str(r)).expanduser().resolve()
        for r in (writable_paths or [])
        if str(r or "").strip()
    ]
    if not text or not roots:
        return []

    required: List[str] = []
    seen: set[str] = set()
    for match in _CLAIMED_PATH_RE.finditer(text):
        raw = match.group(1).strip().rstrip(".,;:，。；：")
        if not raw or raw in seen:
            continue
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError:
            continue
        if not any(
            resolved == root or root in resolved.parents
            for root in roots
        ):
            continue
        # Check local line/window around the path to distinguish requested outputs
        # from existing read-only input fixtures.
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        if line_end < 0:
            line_end = len(text)
        line = text[line_start:line_end]
        before = text[max(0, match.start() - 48) : match.start()]
        has_output_cue = bool(_OUTPUT_INTENT_RE.search(before) or _OUTPUT_INTENT_RE.search(line))
        has_input_cue = bool(_INPUT_INTENT_RE.search(before)) and not has_output_cue
        if has_input_cue:
            continue
        # If neither line nor nearby text explicitly says output, check preceding 2 lines
        # (handles numbered lists like "输出两份产物：\n1. `/ws/a.md`\n2. `/ws/b.xlsx`").
        if not has_output_cue:
            ctx_before = text[max(0, line_start - 120) : line_start]
            if not _OUTPUT_INTENT_RE.search(ctx_before):
                continue
        seen.add(raw)
        required.append(str(resolved))
    return required


def verify_delivery(
    *,
    summary: str,
    artifact_paths: Iterable[str],
    mandate: Optional[WorkerMandate] = None,
    goal_prompt: str = "",
) -> tuple[bool, List[str]]:
    """Deterministic pre-delivery check for files claimed or explicitly required.

    Delegates to `worker_verifier` so claimed paths, explicitly requested
    output paths inside writable roots, and structured artifacts all receive
    Layer-1 existence + suffix deep checks.
    """
    from brain.worker_verifier import verify_file_paths

    required_from_goal = (
        extract_required_output_paths(goal_prompt, mandate.writable_paths)
        if goal_prompt and mandate is not None and mandate.writable_paths
        else []
    )
    claimed = list(artifact_paths) + _CLAIMED_PATH_RE.findall(summary or "") + required_from_goal
    return verify_file_paths(claimed)


def result_ref(task_id: str, kind: str = "report") -> str:
    safe = "".join(ch for ch in kind if ch.isalnum() or ch in ("-", "_")) or "report"
    return f"ref:{task_id}:{safe}"


def artifact_ref(task_id: str, path: str) -> str:
    suffix = Path(path).suffix.lstrip(".") or "file"
    return result_ref(task_id, suffix)
