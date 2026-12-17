from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel


def _canonicalize(value):
    if isinstance(value, dict):
        return {key: _canonicalize(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_canonicalize(item) for item in value]
    return value


def _is_tool_runtime_available(tool: Optional[Tool]) -> bool:
    """Return False if a plugin-backed tool has been disabled or had its epoch revoked."""
    if tool is None:
        return False
    runtime = getattr(tool, "_runtime", None)
    if runtime is None:
        return True
    if not getattr(runtime, "enabled", False):
        return False
    if getattr(runtime, "status", "") != "active":
        return False
    expected_epoch = getattr(tool, "config_epoch", None)
    current_epoch = getattr(runtime, "config_epoch", expected_epoch)
    if expected_epoch is not None and current_epoch != expected_epoch:
        return False
    return True


class ToolRegistry:
    """Deterministic tool registry with optional Progressive Tool Discovery.

    Active tool schemas are exported sorted by name for KV Prefix-Cache
    stability. Tools registered with `deferred=True` stay out of the active
    OpenAI schema list until expanded via `expand_tools(...)` (or `tool_expand`).
    """

    def __init__(self, tools: Optional[Iterable[Tool]] = None) -> None:
        self._tools: Dict[str, Tool] = {}
        self._deferred: Set[str] = set()
        if tools is not None:
            for t in tools:
                self.register(t)

    def register(self, tool: Tool, *, deferred: bool = False) -> None:
        # E2.1: Always bind ToolExpandTool to THIS local registry so expanding
        # deferred tools inside a turn/worker/inline copy never mutates the root
        # registry or leaks across concurrent sessions.
        if isinstance(tool, ToolExpandTool) and tool._registry is not self:
            tool = ToolExpandTool(self)
        self._tools[tool.name] = tool
        if deferred:
            self._deferred.add(tool.name)
        else:
            self._deferred.discard(tool.name)

    def unregister(self, name: str) -> Optional[Tool]:
        self._deferred.discard(name)
        return self._tools.pop(name, None)

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def is_deferred(self, name: str) -> bool:
        return name in self._deferred and name in self._tools

    def set_deferred(self, name: str, deferred: bool = True) -> bool:
        if name not in self._tools:
            return False
        if deferred:
            self._deferred.add(name)
        else:
            self._deferred.discard(name)
        return True

    def expand_tools(self, names: Iterable[str]) -> List[str]:
        """Promote deferred tools into the active schema set; return newly expanded names."""
        expanded: List[str] = []
        for raw in names:
            name = str(raw or "").strip()
            if name in self._deferred and name in self._tools:
                tool = self._tools[name]
                if not _is_tool_runtime_available(tool):
                    continue
                self._deferred.remove(name)
                expanded.append(name)
        return sorted(expanded)

    def list_tools(self) -> List[Tool]:
        return [self._tools[name] for name in sorted(self._tools.keys())]

    def list_active_tools(self) -> List[Tool]:
        return [
            self._tools[name]
            for name in sorted(self._tools.keys())
            if name not in self._deferred
        ]

    def list_deferred_tools(self) -> List[Tool]:
        return [
            self._tools[name]
            for name in sorted(self._tools.keys())
            if name in self._deferred
        ]

    def deferred_catalog_prompt(self, max_desc_chars: int = 90) -> str:
        """Compact index of deferred tools for system-prompt progressive discovery."""
        deferred = self.list_deferred_tools()
        if not deferred:
            return ""
        lines = [
            "【可按需展开的延迟工具目录】",
            "以下工具尚未加载完整参数定义；如需调用，请先调用 `tool_expand(tool_names=[...])` 展开：",
        ]
        for tool in deferred:
            desc = " ".join(str(tool.description or "").split())[:max_desc_chars]
            lines.append(f"- `{tool.name}`: {desc}" if desc else f"- `{tool.name}`")
        return "\n".join(lines)

    def to_openai_tools(self, *, include_deferred: bool = False) -> List[Dict[str, object]]:
        """Export schemas sorted by tool name with deterministic JSON key order."""
        names = sorted(self._tools.keys())
        if not include_deferred:
            names = [name for name in names if name not in self._deferred]
        return [
            _canonicalize(self._tools[name].to_openai_schema())
            for name in names
        ]

    def __len__(self) -> int:
        return len(self._tools)


class ToolExpandTool(Tool):
    """Meta-tool enabling Progressive Tool Discovery without burning execution budget."""

    name = "tool_expand"
    description = (
        "按名称展开延迟加载的工具完整参数定义（如低频工具或 MCP 工具），"
        "展开后即可在下一步直接调用。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "tool_names": {
                "type": "array",
                "items": {"type": "string"},
                "description": "要展开的延迟工具精确名称列表",
            }
        },
        "required": ["tool_names"],
    }

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        names = arguments.get("tool_names") or []
        preview = ", ".join(str(n) for n in names[:3])
        return f"正在按需展开工具：{preview}" if preview else "正在按需展开工具…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        raw_names = arguments.get("tool_names")
        if not isinstance(raw_names, list) or not raw_names:
            return ToolResult(
                ok=False,
                output="tool_names 必须为非空字符串数组。",
                summary="缺少工具名",
                status="error",
            )
        requested = [str(n).strip() for n in raw_names if str(n).strip()]
        expanded = self._registry.expand_tools(requested)
        unavailable = [
            n for n in requested
            if n not in expanded
            and self._registry.get(n) is not None
            and not _is_tool_runtime_available(self._registry.get(n))
        ]
        already_active = [
            n for n in requested
            if n not in expanded
            and n not in unavailable
            and self._registry.get(n) is not None
            and not self._registry.is_deferred(n)
        ]
        unknown = [n for n in requested if self._registry.get(n) is None]

        parts: List[str] = []
        if expanded:
            parts.append(f"已展开工具：{', '.join(expanded)}（下一步可直接调用）。")
        if already_active:
            parts.append(f"以下工具已处于激活状态：{', '.join(already_active)}。")
        if unavailable:
            parts.append(f"以下工具已停用或授权已变更，无法展开：{', '.join(unavailable)}。")
        if unknown:
            parts.append(f"未找到或当前会话无权访问以下工具：{', '.join(unknown)}。")
        ok = bool(expanded or already_active)
        error_kind = ""
        if not ok:
            error_kind = "unauthorized" if unavailable else "unavailable"
        return ToolResult(
            ok=ok,
            output="\n".join(parts) or "未展开任何工具。",
            summary=f"已展开 {len(expanded)} 个工具" if expanded else ("工具暂不可用" if not ok else "工具无需展开"),
            status="ok" if ok else ("unauthorized" if error_kind == "unauthorized" else "error"),
            metadata={
                "expanded": expanded,
                "already_active": already_active,
                "unavailable": unavailable,
                "unknown": unknown,
                **({"error_kind": error_kind} if error_kind else {}),
            },
        )
