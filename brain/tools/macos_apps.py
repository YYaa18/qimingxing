from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from brain.config import DEFAULT_BLOCKED_TITLE_KEYWORDS, AppConfig
from brain.platform.adapters import (
    _JXA_BROWSER_TABS,
    _JXA_CALENDAR_CREATE,
    _JXA_CALENDAR_LIST,
    _JXA_MAIL_DRAFT,
    _JXA_MAIL_SEARCH,
    _JXA_NOTES_CREATE,
    _JXA_NOTES_SEARCH,
    _JXA_REMINDERS_LIST,
    _JXA_REMINDERS_MUTATE,
    HostCapabilityResult,
    OsaScriptRunner,
    format_macos_automation_error as _format_automation_error,
    run_osascript,
)
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.utils import truncate_head_tail
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.macos_apps")

_SENSITIVE_TAB_DOMAINS_AND_KEYWORDS = (
    "1password",
    "bitwarden",
    "lastpass",
    "dashlane",
    "keepass",
    "keychain",
    "icbc",
    "cmbchina",
    "ccb.com",
    "boc.cn",
    "abchina",
    "bankofchina",
    "bank",
    "alipay",
    "paypal",
    "chase.com",
    "citibank",
    "wellsfargo",
    "网银",
    "支付宝",
    "银行",
    "密码",
    "无痕",
    "incognito",
    "inprivate",
    "private browsing",
    "password",
    "vault",
)


def _is_sensitive_browser_tab(
    title: str,
    url: str,
    config: Optional[AppConfig] = None,
) -> bool:
    """Return True if a browser tab matches privacy blacklists (banking, password managers, private browsing)."""
    t_low = (title or "").lower()
    u_low = (url or "").lower()
    host = (urlparse(url or "").hostname or "").lower()
    combined = f"{t_low} {u_low} {host}"

    keywords: List[str] = list(_SENSITIVE_TAB_DOMAINS_AND_KEYWORDS)
    if config is not None:
        keywords.extend(config.privacy.blocked_title_keywords or [])
        keywords.extend(config.privacy.blocked_apps or [])
    else:
        keywords.extend(DEFAULT_BLOCKED_TITLE_KEYWORDS)

    for kw in keywords:
        k = str(kw or "").strip().lower()
        if k and k in combined:
            return True
    return False


def filter_browser_tabs(
    tabs: Sequence[Dict[str, Any]],
    config: Optional[AppConfig] = None,
) -> Tuple[List[Dict[str, str]], int]:
    """Filter out privacy-sensitive browser tabs before returning any tab info to LLM."""
    kept: List[Dict[str, str]] = []
    filtered_count = 0
    for tab in tabs:
        browser = str(tab.get("browser") or "")
        title = str(tab.get("title") or "")
        url = str(tab.get("url") or "")
        if _is_sensitive_browser_tab(title, url, config=config):
            filtered_count += 1
            continue
        kept.append({"browser": browser, "title": title, "url": url})
    return kept, filtered_count


class _MacOSJxaToolBase(Tool):
    def __init__(self, *, runner: Optional[OsaScriptRunner] = None) -> None:
        self._runner = runner

    async def _run_jxa(
        self,
        script: str,
        argv: Sequence[str],
        *,
        app_hint: str,
        timeout_sec: float = 5.0,
    ) -> Tuple[bool, str]:
        rc, out, err = await run_osascript(
            script, argv, timeout_sec=timeout_sec, runner=self._runner
        )
        if rc != 0:
            return False, _format_automation_error(err or out, app_hint)
        return True, out

    async def _invoke_capability(
        self,
        ctx: ToolExecutionContext,
        capability: str,
        args: Dict[str, Any],
        *,
        legacy_script: str,
        legacy_argv: Sequence[str],
        app_hint: str,
        expect_list: bool,
    ) -> HostCapabilityResult:
        """Dispatch via explicit test runner override, else HostCapabilityBroker.

        Always redacts error messages inside brain/ per SECURITY.md and ADR-0001.
        """
        if self._runner is not None:
            ok, raw = await self._run_jxa(
                legacy_script,
                legacy_argv,
                app_hint=app_hint,
            )
            if not ok:
                return HostCapabilityResult(
                    ok=False,
                    error_code="execution_failed",
                    error_message=ctx.config.redact_secrets(raw),
                    source="local",
                )
            try:
                parsed = json.loads(raw or ("[]" if expect_list else "{}"))
            except json.JSONDecodeError:
                parsed = [] if expect_list else {}
            if expect_list:
                items = parsed if isinstance(parsed, list) else []
                return HostCapabilityResult(ok=True, data={"items": items}, source="local")
            data = parsed if isinstance(parsed, dict) else {}
            if data.get("ok") is False:
                err_msg = str(data.get("error") or f"调用「{app_hint}」失败。")
                return HostCapabilityResult(
                    ok=False,
                    data=data,
                    error_code="execution_failed",
                    error_message=ctx.config.redact_secrets(err_msg),
                    source="local",
                )
            return HostCapabilityResult(ok=True, data=data, source="local")

        res = await ctx.invoke_host_capability(capability, args)
        if not res.ok:
            safe_err = ctx.config.redact_secrets(
                res.error_message or f"调用「{app_hint}」失败。"
            )
            return HostCapabilityResult(
                ok=False,
                data=dict(res.data or {}),
                error_code=res.error_code or "execution_failed",
                error_message=safe_err,
                source=res.source,
                host_client_id=res.host_client_id,
            )
        return res

    @staticmethod
    def _error_result(res: HostCapabilityResult, summary: str) -> ToolResult:
        meta: Dict[str, Any] = {}
        if res.error_code:
            meta["error_code"] = res.error_code
        if res.source:
            meta["source"] = res.source
        return ToolResult(
            ok=False,
            output=res.error_message,
            summary=summary,
            status="error",
            metadata=meta,
        )


class MacOSNotesSearchTool(_MacOSJxaToolBase):
    name = "macos_notes_search"
    description = "检索 macOS 备忘录（Apple Notes）中的笔记标题与正文（只读，4000 字符截断脱敏）。"
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "搜索关键词，留空返回近期笔记"},
            "limit": {"type": "integer", "description": "最多返回条数，默认 10"},
        },
    }
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在检索 macOS 备忘录…"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        limit = max(1, min(30, int(arguments.get("limit") or 10)))
        res = await self._invoke_capability(
            ctx,
            "notes.search",
            {"query": query, "limit": limit},
            legacy_script=_JXA_NOTES_SEARCH,
            legacy_argv=[query, str(limit)],
            app_hint="备忘录 (Notes)",
            expect_list=True,
        )
        if not res.ok:
            return self._error_result(res, "备忘录检索失败")
        items = res.data.get("items") if isinstance(res.data.get("items"), list) else []
        if not items:
            return ToolResult(
                ok=True, output="未找到匹配的备忘录。", summary="无匹配备忘录", status="ok"
            )
        lines = []
        for idx, it in enumerate(items, 1):
            lines.append(f"{idx}. **{it.get('name', '无标题')}**\n{it.get('body', '')}")
        text = truncate_head_tail(ctx.config.redact_secrets("\n\n".join(lines)), 4000)
        return ToolResult(
            ok=True,
            output=text,
            summary=f"检索到 {len(items)} 条备忘录",
            status="ok",
            metadata={"count": len(items)},
        )


class MacOSNotesCreateTool(_MacOSJxaToolBase):
    name = "macos_notes_create"
    description = "在 macOS 备忘录（Apple Notes）中新建一条笔记（需经审批确认）。"
    parameters_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "笔记标题"},
            "body": {"type": "string", "description": "笔记正文内容"},
            "folder": {"type": "string", "description": "可选文件夹名称"},
        },
        "required": ["title", "body"],
    }
    default_risk: RiskLevel = "confirm"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "confirm"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在写入备忘录：{str(arguments.get('title') or '')[:30]}…"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        title = str(arguments.get("title") or "未命名笔记").strip()
        return f"新建 macOS 备忘录「{title}」"

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        body = str(arguments.get("body") or "")
        return {
            "app": "Notes",
            "title": str(arguments.get("title") or ""),
            "folder": str(arguments.get("folder") or "默认文件夹"),
            "body_preview": body[:240] + ("..." if len(body) > 240 else ""),
        }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        title = str(arguments.get("title") or "").strip()
        body = str(arguments.get("body") or "")
        folder = str(arguments.get("folder") or "").strip()
        if not title:
            return ToolResult(
                ok=False, output="请提供笔记标题 title。", summary="参数缺失", status="error"
            )
        res = await self._invoke_capability(
            ctx,
            "notes.create",
            {"title": title, "body": body, "folder": folder},
            legacy_script=_JXA_NOTES_CREATE,
            legacy_argv=[title, body, folder],
            app_hint="备忘录 (Notes)",
            expect_list=False,
        )
        if not res.ok:
            return self._error_result(res, "写入备忘录失败")
        return ToolResult(
            ok=True,
            output=f"已在 macOS 备忘录成功创建笔记「{title}」。",
            summary=f"已创建备忘录：{title}",
            status="ok",
        )


class MacOSCalendarListTool(_MacOSJxaToolBase):
    name = "macos_calendar_list"
    description = "查询 macOS 日历（Calendar）未来 N 天内的日程安排（默认 7 天，只读）。"
    parameters_schema = {
        "type": "object",
        "properties": {
            "days": {"type": "integer", "description": "未来天数，默认 7"},
            "calendar_name": {"type": "string", "description": "可选，指定日历名称"},
        },
    }
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在查询 macOS 日历日程…"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        days = max(1, min(30, int(arguments.get("days") or 7)))
        cal_name = str(arguments.get("calendar_name") or "").strip()
        res = await self._invoke_capability(
            ctx,
            "calendar.list",
            {"days": days, "calendar_name": cal_name},
            legacy_script=_JXA_CALENDAR_LIST,
            legacy_argv=[str(days), cal_name],
            app_hint="日历 (Calendar)",
            expect_list=True,
        )
        if not res.ok:
            return self._error_result(res, "日历查询失败")
        items = res.data.get("items") if isinstance(res.data.get("items"), list) else []
        if not items:
            return ToolResult(
                ok=True,
                output=f"未来 {days} 天内暂无日程安排。",
                summary="未来日程为空",
                status="ok",
            )
        lines = [
            f"- [{e.get('calendar', '')}] {e.get('summary', '')} ({e.get('start', '')} ~ {e.get('end', '')})"
            + (f" @ {e.get('location')}" if e.get("location") else "")
            for e in items
        ]
        text = truncate_head_tail(ctx.config.redact_secrets("\n".join(lines)), 4000)
        return ToolResult(
            ok=True,
            output=text,
            summary=f"查到 {len(items)} 条未来日程",
            status="ok",
            metadata={"count": len(items)},
        )


class MacOSCalendarCreateTool(_MacOSJxaToolBase):
    name = "macos_calendar_create"
    description = "在 macOS 日历（Calendar）中新建日程事件（需经审批确认）。"
    parameters_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "日程标题"},
            "start_iso": {"type": "string", "description": "开始时间 ISO-8601（如 2026-11-26T10:00:00+08:00）"},
            "end_iso": {"type": "string", "description": "结束时间 ISO-8601，留空默认 1 小时"},
            "calendar_name": {"type": "string", "description": "可选，目标日历名称"},
            "description": {"type": "string", "description": "可选，日程备注"},
        },
        "required": ["title", "start_iso"],
    }
    default_risk: RiskLevel = "confirm"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "confirm"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在创建日历事件：{str(arguments.get('title') or '')[:30]}…"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        return f"新建日历日程「{arguments.get('title', '')}」（{arguments.get('start_iso', '')}）"

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "app": "Calendar",
            "title": str(arguments.get("title") or ""),
            "start_iso": str(arguments.get("start_iso") or ""),
            "end_iso": str(arguments.get("end_iso") or "默认 +1 小时"),
            "calendar_name": str(arguments.get("calendar_name") or "默认可写日历"),
        }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        title = str(arguments.get("title") or "").strip()
        start_iso = str(arguments.get("start_iso") or "").strip()
        end_iso = str(arguments.get("end_iso") or "").strip()
        cal_name = str(arguments.get("calendar_name") or "").strip()
        desc = str(arguments.get("description") or "").strip()
        if not title or not start_iso:
            return ToolResult(
                ok=False,
                output="请提供日程标题 title 与开始时间 start_iso。",
                summary="参数缺失",
                status="error",
            )
        res = await self._invoke_capability(
            ctx,
            "calendar.create",
            {
                "title": title,
                "start_iso": start_iso,
                "end_iso": end_iso,
                "calendar_name": cal_name,
                "description": desc,
            },
            legacy_script=_JXA_CALENDAR_CREATE,
            legacy_argv=[title, start_iso, end_iso, cal_name, desc],
            app_hint="日历 (Calendar)",
            expect_list=False,
        )
        if not res.ok:
            return self._error_result(res, "创建日程失败")
        return ToolResult(
            ok=True,
            output=f"已在 macOS 日历创建日程「{title}」（开始时间: {start_iso}）。",
            summary=f"已创建日程：{title}",
            status="ok",
        )


class MacOSRemindersListTool(_MacOSJxaToolBase):
    name = "macos_reminders_list"
    description = "列出 macOS 提醒事项（Reminders）中的未完成待办（只读）。"
    parameters_schema = {
        "type": "object",
        "properties": {
            "list_name": {"type": "string", "description": "可选，指定提醒列表名称"},
            "limit": {"type": "integer", "description": "最多返回条数，默认 20"},
        },
    }
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在查询 macOS 提醒事项…"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        list_name = str(arguments.get("list_name") or "").strip()
        limit = max(1, min(50, int(arguments.get("limit") or 20)))
        res = await self._invoke_capability(
            ctx,
            "reminders.list",
            {"list_name": list_name, "limit": limit},
            legacy_script=_JXA_REMINDERS_LIST,
            legacy_argv=[list_name, str(limit)],
            app_hint="提醒事项 (Reminders)",
            expect_list=True,
        )
        if not res.ok:
            return self._error_result(res, "提醒事项查询失败")
        items = res.data.get("items") if isinstance(res.data.get("items"), list) else []
        if not items:
            return ToolResult(
                ok=True, output="当前没有未完成的提醒事项。", summary="待办为空", status="ok"
            )
        lines = [
            f"- [{r.get('list', '')}] {r.get('name', '')}"
            + (f" (截止: {r.get('due')})" if r.get("due") else "")
            for r in items
        ]
        text = truncate_head_tail(ctx.config.redact_secrets("\n".join(lines)), 4000)
        return ToolResult(
            ok=True,
            output=text,
            summary=f"共 {len(items)} 条未完成待办",
            status="ok",
            metadata={"count": len(items)},
        )


class MacOSRemindersCreateTool(_MacOSJxaToolBase):
    name = "macos_reminders_create"
    description = "在 macOS 提醒事项（Reminders）中新建待办或勾选完成已有待办（需经审批确认）。"
    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["create", "complete"],
                "description": "操作类型：create（新建）或 complete（标记完成）",
            },
            "title": {"type": "string", "description": "提醒事项标题"},
            "list_name": {"type": "string", "description": "可选，目标列表名称"},
            "due_iso": {"type": "string", "description": "可选，截止时间 ISO-8601"},
            "notes": {"type": "string", "description": "可选，备注"},
        },
        "required": ["title"],
    }
    default_risk: RiskLevel = "confirm"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "confirm"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在更新提醒事项：{str(arguments.get('title') or '')[:30]}…"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        act = str(arguments.get("action") or "create").lower()
        verb = "勾选完成" if act == "complete" else "新建"
        return f"{verb}提醒事项「{arguments.get('title', '')}」"

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "app": "Reminders",
            "action": str(arguments.get("action") or "create"),
            "title": str(arguments.get("title") or ""),
            "list_name": str(arguments.get("list_name") or "默认列表"),
            "due_iso": str(arguments.get("due_iso") or ""),
        }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        action = str(arguments.get("action") or "create").strip().lower()
        if action not in ("create", "complete"):
            action = "create"
        title = str(arguments.get("title") or "").strip()
        list_name = str(arguments.get("list_name") or "").strip()
        due_iso = str(arguments.get("due_iso") or "").strip()
        notes = str(arguments.get("notes") or "").strip()
        if not title:
            return ToolResult(
                ok=False, output="请提供提醒事项标题 title。", summary="参数缺失", status="error"
            )
        res = await self._invoke_capability(
            ctx,
            "reminders.mutate",
            {
                "action": action,
                "title": title,
                "list_name": list_name,
                "due_iso": due_iso,
                "notes": notes,
            },
            legacy_script=_JXA_REMINDERS_MUTATE,
            legacy_argv=[action, title, list_name, due_iso, notes],
            app_hint="提醒事项 (Reminders)",
            expect_list=False,
        )
        if not res.ok:
            return self._error_result(res, "操作提醒事项失败")
        return ToolResult(
            ok=True,
            output=f"提醒事项「{title}」已执行 {action}。",
            summary=f"提醒事项 {action}: {title}",
            status="ok",
        )


class MacOSBrowserTabsTool(_MacOSJxaToolBase):
    name = "macos_browser_tabs"
    description = (
        "读取当前打开的 Safari / Chrome / Arc 浏览器标签页标题与 URL；"
        "强制过滤网银、密码管理及隐私模式标签页，绝不将隐私页面送入大模型。"
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "browser": {
                "type": "string",
                "enum": ["all", "safari", "chrome", "arc"],
                "description": "目标浏览器，默认 all",
            }
        },
    }
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在读取浏览器标签页（自动隐私过滤）…"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        browser = str(arguments.get("browser") or "all").strip().lower()
        if browser not in ("all", "safari", "chrome", "arc"):
            browser = "all"
        res = await self._invoke_capability(
            ctx,
            "browser.tabs",
            {"browser": browser},
            legacy_script=_JXA_BROWSER_TABS,
            legacy_argv=[browser],
            app_hint="浏览器 (Safari/Chrome/Arc)",
            expect_list=True,
        )
        if not res.ok:
            return self._error_result(res, "读取浏览器标签页失败")
        raw_tabs = res.data.get("items") if isinstance(res.data.get("items"), list) else []

        # Always enforce Brain-side privacy filter regardless of Host vs local execution
        kept, filtered_count = filter_browser_tabs(raw_tabs, config=ctx.config)
        if not kept and filtered_count == 0:
            return ToolResult(
                ok=True,
                output="当前未检测到打开的 Safari / Chrome / Arc 标签页。",
                summary="无打开的标签页",
                status="ok",
                metadata={"count": 0, "filtered_count": 0},
            )
        lines = [
            f"- [{t['browser']}] {t['title']} | {t['url']}" for t in kept
        ]
        if filtered_count > 0:
            lines.append(f"\n（隐私守卫已自动过滤 {filtered_count} 个敏感/隐私标签页）")
        text = truncate_head_tail(ctx.config.redact_secrets("\n".join(lines)), 4000)
        return ToolResult(
            ok=True,
            output=text or f"（仅检测到 {filtered_count} 个敏感标签页，已全部按隐私规则拦截）",
            summary=f"读取 {len(kept)} 个标签页（过滤 {filtered_count} 个隐私项）",
            status="ok",
            metadata={"count": len(kept), "filtered_count": filtered_count},
        )


class MacOSMailSearchTool(_MacOSJxaToolBase):
    name = "macos_mail_search"
    description = "只读检索 macOS 邮件（Mail.app）收件箱近期邮件摘要（4000 字符截断并强制脱敏）。"
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "搜索主题、发件人或正文关键词"},
            "limit": {"type": "integer", "description": "最多返回封数，默认 10"},
        },
    }
    default_risk: RiskLevel = "safe"
    concurrency_safe = True

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "safe"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在检索 macOS 邮件摘要…"

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        limit = max(1, min(20, int(arguments.get("limit") or 10)))
        res = await self._invoke_capability(
            ctx,
            "mail.search",
            {"query": query, "limit": limit},
            legacy_script=_JXA_MAIL_SEARCH,
            legacy_argv=[query, str(limit)],
            app_hint="邮件 (Mail)",
            expect_list=True,
        )
        if not res.ok:
            return self._error_result(res, "邮件检索失败")
        items = res.data.get("items") if isinstance(res.data.get("items"), list) else []
        if not items:
            return ToolResult(
                ok=True, output="收件箱未找到匹配邮件。", summary="无匹配邮件", status="ok"
            )
        lines = [
            f"- 主题: {m.get('subject', '')} | 发件人: {m.get('sender', '')} | 时间: {m.get('date', '')}\n  摘要: {m.get('snippet', '')}"
            for m in items
        ]
        text = truncate_head_tail(ctx.config.redact_secrets("\n".join(lines)), 4000)
        return ToolResult(
            ok=True,
            output=text,
            summary=f"检索到 {len(items)} 封邮件",
            status="ok",
            metadata={"count": len(items)},
        )


class MacOSMailDraftTool(_MacOSJxaToolBase):
    name = "macos_mail_draft"
    description = (
        "在 macOS 邮件（Mail.app）中创建本地可见草稿窗口供用户人工审阅；"
        "严格禁止自动投递外发，需经审批确认。"
    )
    parameters_schema = {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "收件人邮箱"},
            "subject": {"type": "string", "description": "邮件主题"},
            "body": {"type": "string", "description": "邮件正文"},
            "cc": {"type": "string", "description": "可选，抄送邮箱"},
        },
        "required": ["subject", "body"],
    }
    default_risk: RiskLevel = "confirm"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "confirm"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在创建 macOS 邮件本地草稿…"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        return f"创建本地邮件草稿「{arguments.get('subject', '')}」（仅打开草稿窗，不外发）"

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        body = str(arguments.get("body") or "")
        return {
            "app": "Mail",
            "mode": "draft_only",
            "to": str(arguments.get("to") or ""),
            "cc": str(arguments.get("cc") or ""),
            "subject": str(arguments.get("subject") or ""),
            "body_preview": body[:200] + ("..." if len(body) > 200 else ""),
        }

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        to_addr = str(arguments.get("to") or "").strip()
        subject = str(arguments.get("subject") or "").strip()
        body = str(arguments.get("body") or "")
        cc_addr = str(arguments.get("cc") or "").strip()
        if not subject:
            return ToolResult(
                ok=False, output="请提供邮件主题 subject。", summary="参数缺失", status="error"
            )
        res = await self._invoke_capability(
            ctx,
            "mail.draft",
            {"to": to_addr, "subject": subject, "body": body, "cc": cc_addr},
            legacy_script=_JXA_MAIL_DRAFT,
            legacy_argv=[to_addr, subject, body, cc_addr],
            app_hint="邮件 (Mail)",
            expect_list=False,
        )
        if not res.ok:
            return self._error_result(res, "创建邮件草稿失败")
        return ToolResult(
            ok=True,
            output=f"已在 Mail.app 中打开本地草稿窗口「{subject}」（仅保存草稿供人工核对，绝未自动外发）。",
            summary=f"已打开邮件草稿：{subject}",
            status="ok",
        )
