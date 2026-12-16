from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from brain.context_compactor import extractive_compaction


CORE_COMMAND_NAMES = frozenset({"compact", "plugins"})
_SLASH_COMMAND_TOKEN_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_-]{0,63})(?:\s|$)")

BUILTIN_COMMAND_SPECS: Dict[str, Dict[str, str]] = {
    "plugins": {
        "name": "plugins",
        "description": "查看已安装插件",
        "input_hint": "",
        "risk": "safe",
    },
    "compact": {
        "name": "compact",
        "description": "压缩当前对话历史（0 Token）",
        "input_hint": "",
        "risk": "safe",
    },
}


@dataclass(frozen=True)
class BuiltinCommand:
    name: str
    arguments: str


def list_builtin_command_payloads() -> List[Dict[str, Any]]:
    """Return canonical metadata for all host-owned built-in slash commands."""
    payloads: List[Dict[str, Any]] = []
    for name in sorted(CORE_COMMAND_NAMES):
        spec = BUILTIN_COMMAND_SPECS.get(name, {})
        payloads.append(
            {
                "name": name,
                "description": str(spec.get("description") or ""),
                "input_hint": str(spec.get("input_hint") or ""),
                "risk": str(spec.get("risk") or "safe"),
                "plugin_id": None,
                "core": True,
            }
        )
    return payloads


def extract_unknown_slash_command(text: str) -> Optional[str]:
    """Return the slash command name if text starts with a single-line `/cmd` token.

    Paths with additional slashes (e.g. `/Users/alice/report.xlsx`) do not match
    so file paths are never mistaken for unknown commands.
    """
    raw = str(text or "").strip()
    if not raw.startswith("/") or "\n" in raw:
        return None
    match = _SLASH_COMMAND_TOKEN_RE.match(raw)
    if not match:
        return None
    return match.group(1).lower()


def resolve_builtin_command(text: str) -> Optional[BuiltinCommand]:
    """Resolve only host-owned command names; unknown slash input is not consumed."""
    raw = str(text or "").strip()
    if not raw.startswith("/") or "\n" in raw:
        return None
    name, _, arguments = raw[1:].partition(" ")
    name = name.strip().lower()
    if name not in CORE_COMMAND_NAMES:
        return None
    return BuiltinCommand(name=name, arguments=arguments.strip())


async def _compact(context: Mapping[str, Any]) -> Dict[str, Any]:
    backend = context.get("memory_backend")
    session_id = str(context.get("thread_id") or "")
    if backend is None or not session_id:
        return {"text": "没有可压缩的会话历史。"}

    session = await backend.get_session(session_id)
    if session is None:
        return {"text": "没有可压缩的会话历史。"}
    cursor = int(getattr(session, "compacted_up_to_msg_id", 0) or 0)
    records = await backend.get_messages(session_id, after_msg_id=cursor, limit=1_000_000)
    if not records:
        return {
            "text": f"没有新的历史消息需要压缩（当前水位：{cursor}）。",
            "compacted_up_to_msg_id": cursor,
            "compacted_message_count": 0,
        }

    summary = extractive_compaction(
        [{"role": record.role, "content": record.content} for record in records]
    )
    previous_summary = str(getattr(session, "rolling_summary", "") or "").strip()
    if previous_summary:
        summary = f"{previous_summary}\n\n{summary}"
    next_cursor = max(int(getattr(record, "msg_id", 0) or 0) for record in records)
    await backend.compact_session(
        session_id,
        rolling_summary=summary,
        compacted_up_to_msg_id=next_cursor,
    )
    # L1 is the stable user-profile prefix. Only the L2 recent-window watermark
    # changes when old SQLite history is folded into the rolling summary.
    builder = context.get("context_builder")
    if builder is not None:
        builder.reset_l2_anchor(session_id)
    return {
        "text": (
            f"已确定性压缩 {len(records)} 条历史消息（0 Token），"
            f"压缩水位推进至消息 {next_cursor}。"
        ),
        "rolling_summary": summary,
        "compacted_up_to_msg_id": next_cursor,
        "compacted_message_count": len(records),
    }


def _plugin_label(plugin: Any) -> str:
    if isinstance(plugin, Mapping):
        name = plugin.get("name") or plugin.get("plugin_id") or plugin.get("id") or "unknown"
        version = plugin.get("version") or ""
        status = plugin.get("status") or plugin.get("state") or ""
    else:
        name = getattr(plugin, "name", None) or getattr(plugin, "plugin_id", None) or getattr(plugin, "id", None) or "unknown"
        version = getattr(plugin, "version", "")
        status = getattr(plugin, "status", "")
    suffix = " ".join(str(part) for part in (version, status) if part)
    return f"- {name}（{suffix}）" if suffix else f"- {name}"


async def _plugins(context: Mapping[str, Any]) -> Dict[str, Any]:
    kernel = context.get("hub").plugin_kernel
    plugins = kernel.list_plugins() if kernel is not None else []
    if inspect.isawaitable(plugins):
        plugins = await plugins
    plugins = list(plugins)
    if not plugins:
        return {
            "text": "当前没有已安装的插件。",
            "card": {
                "card_id": f"plugins_{context.get('turn_id') or 'list'}",
                "card_type": "plugin_list",
                "title": "插件列表",
                "content_markdown": "当前尚未安装插件。可前往「设置 → 插件」浏览在线商店或安装本地插件。",
                "actions": [
                    {"id": "open_plugins", "label": "管理插件"},
                    {"id": "dismiss", "label": "知道了，收起"},
                ],
            },
        }
    markdown = "## 已安装插件\n\n" + "\n".join(_plugin_label(plugin) for plugin in plugins)
    return {
        "text": f"已安装 {len(plugins)} 个插件。",
        "card": {
            "card_id": f"plugins_{context.get('turn_id') or 'list'}",
            "card_type": "plugin_list",
            "title": "插件列表",
            "content_markdown": markdown,
            "actions": [
                {"id": "open_plugins", "label": "管理插件"},
                {"id": "dismiss", "label": "知道了，收起"},
            ],
        },
    }


_HANDLERS = {"compact": _compact, "plugins": _plugins}


async def execute_builtin_command(
    command: BuiltinCommand, context: Mapping[str, Any]
) -> Dict[str, Any]:
    return await _HANDLERS[command.name](context)


def register_builtin_commands(kernel: Any) -> None:
    """Register host-owned commands with a PluginKernel (reserved names win)."""
    from brain.plugins.command_registry import SlashCommandSpec

    registry = getattr(kernel, "commands", None)
    for name in sorted(CORE_COMMAND_NAMES):
        def _handler(resolved, arguments, context, *, _name=name):
            return execute_builtin_command(BuiltinCommand(_name, str(arguments or "")), context)

        spec_meta = BUILTIN_COMMAND_SPECS.get(name, {})
        if registry is not None and callable(getattr(registry, "register", None)):
            spec = SlashCommandSpec(
                name=name,
                description=str(spec_meta.get("description") or ""),
                input_hint=str(spec_meta.get("input_hint") or ""),
                risk=str(spec_meta.get("risk") or "safe"),
            )
            registry.register(spec, _handler, plugin_id=None)
        else:
            kernel.register_core_command(name, _handler)
