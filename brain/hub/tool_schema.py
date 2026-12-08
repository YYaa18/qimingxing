from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional

from brain.config import AppConfig
from brain.tools.harness_plan import (
    HARNESS_PLAN_ALLOWED_TOOLS,
    HARNESS_PLAN_COMPACT_TOOL_SCHEMA,
    HARNESS_PLAN_TOOL_SCHEMA,
)

_PLAN_OFF_RE = re.compile(
    r"修复|定位|分析原因|选择|决定|尝试|对比|优化|如果|否则|没有结果|无结果|失败后|视情况|可能|不要|无需|不必",
    re.IGNORECASE,
)
_FILE_LIST_RE = re.compile(r"文件列表|列出.{0,16}文件|变更.{0,8}文件|修改.{0,8}文件|找出.{0,8}文件|find.{0,20}test", re.IGNORECASE)


def select_harness_plan_mode(
    user_text: str,
    active_tool_names: List[str],
    *,
    permission_mode: str = "confirm",
    native_web: bool = False,
) -> str:
    """Select off/compact/full from deterministic intent and visible capabilities."""
    if permission_mode == "plan" or native_web:
        return "off"
    text = str(user_text or "").strip()
    if not text or _PLAN_OFF_RE.search(text):
        return "off"
    tools = set(active_tool_names)
    has_compile = bool(re.search(r"编译|compile|py_compile", text, re.IGNORECASE))
    has_test = bool(re.search(r"测试|pytest|test", text, re.IGNORECASE))
    if "shell_exec" in tools and has_test and (has_compile or _FILE_LIST_RE.search(text)):
        if _FILE_LIST_RE.search(text):
            return "full"
        return "compact"
    has_search = bool(re.search(r"搜索|检索|search", text, re.IGNORECASE))
    has_read = bool(re.search(r"读取|阅读|read", text, re.IGNORECASE))
    if {"wiki_search", "wiki_read"} <= tools and has_search and has_read:
        return "compact"
    has_fetch = bool(re.search(r"抓取|读取正文|阅读网页|fetch", text, re.IGNORECASE))
    if {"web_search", "web_fetch"} <= tools and has_search and (has_fetch or has_read):
        return "compact"
    return "off"


def build_turn_tools_schema(
    registry: Any,
    config: AppConfig,
    profile: Any,
    *,
    use_tools: bool,
    user_text: Optional[str] = None,
    harness_plan_mode: Optional[str] = None,
    permission_mode: str = "confirm",
) -> tuple[List[Dict[str, Any]], bool]:
    """Return (tools schema, native_web_tools_enabled) for one turn."""
    schema = registry.to_openai_tools() if use_tools else []
    active_names = [
        str((tool.get("function") or {}).get("name") or "")
        for tool in schema
    ]
    native_web = bool(
        use_tools
        and config.deepseek.native_web_tools
        and config.tools.web_search.enabled
        and (profile.model or "").lower() == "deepseek-flash"
        and (
            (profile.provider_id or "").lower() == "deepseek"
            or "api.deepseek.com" in (profile.base_url or "").lower()
        )
    )
    if not native_web:
        mode = harness_plan_mode
        if mode is None:
            mode = (
                select_harness_plan_mode(
                    user_text,
                    active_names,
                    permission_mode=permission_mode,
                    native_web=False,
                )
                if user_text is not None
                else "off"
            )
        if mode not in {"off", "compact", "full"}:
            raise ValueError("harness_plan_mode must be off, compact, or full")
        if (
            use_tools
            and config.experimental.harness_mm_guard
            and mode != "off"
            and any(name in HARNESS_PLAN_ALLOWED_TOOLS for name in active_names)
        ):
            schema.append(copy.deepcopy(
                HARNESS_PLAN_COMPACT_TOOL_SCHEMA if mode == "compact" else HARNESS_PLAN_TOOL_SCHEMA
            ))
        return schema, False
    schema = [
        tool
        for tool in schema
        if (tool.get("function") or {}).get("name") not in ("web_search", "web_fetch")
    ]
    schema.extend(
        [
            {"type": "deepseek_web_search"},
            {"type": "deepseek_read_url"},
        ]
    )
    return schema, True
