from __future__ import annotations

import asyncio
import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from brain.config import AppConfig
from brain.llm_router import LLMRouter, LLMUsage
from brain.memory.backend import MemoryBackend
from brain.platform import (
    HostCapabilityBroker,
    HostCapabilityResult,
    SurfaceActionResult,
)
from brain.utils import truncate_head_tail
from protocol.models import RiskLevel


@dataclass
class ToolTraceStep:
    step: int
    tool_name: str
    arguments: Dict[str, Any]
    risk_level: RiskLevel
    status: str  # "ok" | "blocked" | "denied" | "error" | "cancelled"
    summary: str = ""
    output_preview: str = ""
    elapsed_ms: int = 0
    media_paths: List[str] = field(default_factory=list)
    media_items: List[Dict[str, Any]] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class ToolResult:
    ok: bool
    output: str
    summary: str = ""
    status: str = "ok"  # "ok" | "blocked" | "denied" | "error" | "cancelled"
    metadata: Dict[str, Any] = field(default_factory=dict)


ApprovalRequester = Callable[
    [str, RiskLevel, str, Dict[str, Any], int], Awaitable[Tuple[bool, bool]]
]
UserQuestionRequester = Callable[
    [str, List[str], int], Awaitable[Optional[str]]
]
StatusEmitter = Callable[
    [str, str, str, Optional[int], Optional[int]], Awaitable[None]
]
UICommandSender = Callable[[str, Dict[str, Any]], Awaitable[Tuple[bool, str]]]
HostCapabilityInvoker = Callable[
    [str, Dict[str, Any], Optional[float]], Awaitable[HostCapabilityResult]
]
SurfaceActionInvoker = Callable[
    [str, str, Dict[str, Any], Optional[float]], Awaitable[SurfaceActionResult]
]


class ToolExecutionContext:
    """Isolated runtime context passed to each tool execution inside a turn."""

    def __init__(
        self,
        *,
        turn_id: str,
        session_id: str,
        config: AppConfig,
        llm_router: Optional[LLMRouter] = None,
        memory_backend: Optional[MemoryBackend] = None,
        context_store: Any = None,
        cancel_event: Optional[asyncio.Event] = None,
        session_approved_tools: Optional[Set[str]] = None,
        on_status: Optional[StatusEmitter] = None,
        on_approval: Optional[ApprovalRequester] = None,
        on_ask_user: Optional[UserQuestionRequester] = None,
        on_ui_command: Optional[UICommandSender] = None,
        on_host_capability: Optional[HostCapabilityInvoker] = None,
        on_surface_action: Optional[SurfaceActionInvoker] = None,
        usage_collector: Optional[List[LLMUsage]] = None,
        task_runner: Any = None,
        allowed_tools: Optional[Set[str]] = None,
        worker_mandate: Any = None,
        worker_record: Any = None,
        tool_argument_narrowing: Optional[Dict[str, Any]] = None,
        on_step_start: Optional[Callable[[int, List[Dict[str, Any]]], Awaitable[None]]] = None,
        on_step_complete: Optional[Callable[[int, ToolTraceStep], Awaitable[None]]] = None,
    ) -> None:
        self.turn_id = turn_id
        self.session_id = session_id
        self.config = config
        self.llm_router = llm_router
        self.memory_backend = memory_backend
        self.context_store = context_store
        self.cancel_event = cancel_event or asyncio.Event()
        self.session_approved_tools: Set[str] = (
            session_approved_tools if session_approved_tools is not None else set()
        )
        self._on_status = on_status
        self._on_approval = on_approval
        self._on_ask_user = on_ask_user
        self._on_ui_command = on_ui_command
        self._on_host_capability = on_host_capability
        self._on_surface_action = on_surface_action
        self._default_host_broker: Optional[HostCapabilityBroker] = None
        self.usage_collector: List[LLMUsage] = (
            usage_collector if usage_collector is not None else []
        )
        self.task_runner = task_runner
        self.allowed_tools = allowed_tools
        self.worker_mandate = worker_mandate
        self.worker_record = worker_record
        self.tool_argument_narrowing = tool_argument_narrowing or {}
        self.on_step_start = on_step_start
        self.on_step_complete = on_step_complete

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def is_session_approved(self, tool_name: str) -> bool:
        return tool_name in self.session_approved_tools

    def mark_session_approved(self, tool_name: str) -> None:
        self.session_approved_tools.add(tool_name)

    async def emit_status(
        self,
        status: str,
        tool: str,
        label: str = "",
        step: Optional[int] = None,
        max_steps: Optional[int] = None,
    ) -> None:
        if self._on_status is not None:
            await self._on_status(status, tool, label, step, max_steps)

    async def request_approval(
        self,
        *,
        tool_name: str,
        risk_level: RiskLevel,
        summary: str,
        details: Optional[Dict[str, Any]] = None,
        timeout_sec: Optional[int] = None,
    ) -> Tuple[bool, bool]:
        if self._on_approval is None:
            return False, False
        wait_sec = (
            timeout_sec if timeout_sec is not None else self.config.tools.approval_timeout_sec
        )
        return await self._on_approval(
            tool_name, risk_level, summary, details or {}, wait_sec
        )

    async def request_ui_command(
        self,
        action: str,
        args: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        if self._on_ui_command is None:
            return False, "ui_unavailable"
        return await self._on_ui_command(action, args or {})

    async def invoke_host_capability(
        self,
        capability: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        timeout_sec: Optional[float] = None,
    ) -> HostCapabilityResult:
        if self._on_host_capability is not None:
            return await self._on_host_capability(capability, args or {}, timeout_sec)
        if self._default_host_broker is None:
            self._default_host_broker = HostCapabilityBroker()
        return await self._default_host_broker.invoke(
            capability,
            args or {},
            turn_id=self.turn_id,
            timeout_sec=timeout_sec,
            cancel_event=self.cancel_event,
        )

    async def invoke_surface_action(
        self,
        surface_type: str,
        action: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        timeout_sec: Optional[float] = None,
    ) -> SurfaceActionResult:
        if self._on_surface_action is not None:
            return await self._on_surface_action(
                surface_type, action, args or {}, timeout_sec
            )
        return SurfaceActionResult(
            ok=False,
            error_code="not_supported",
            error_message=f"当前运行上下文未连接 `{surface_type}` 协同工作台。",
        )

    async def ask_user_clarification(
        self,
        *,
        question: str,
        options: Optional[List[str]] = None,
        timeout_sec: Optional[int] = None,
    ) -> Optional[str]:
        if self._on_ask_user is None:
            return None
        wait_sec = (
            timeout_sec if timeout_sec is not None else self.config.tools.approval_timeout_sec
        )
        return await self._on_ask_user(question, options or [], wait_sec)


class Tool(ABC):
    """Abstract base class for Qimingxing native tools."""

    name: str
    description: str
    parameters_schema: Dict[str, Any]
    default_risk: RiskLevel = "confirm"
    # Tools that only read immutable/independent state may run in the same
    # read-only batch. Shared-state tools (browser page, app locks), writes and
    # interactive tools must keep the default serial barrier.
    concurrency_safe: bool = False

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return self.default_risk

    def is_concurrency_safe(self, arguments: Dict[str, Any]) -> bool:
        """Whether this invocation can run concurrently with other read-only calls.

        Defaults to the static class flag. Tools whose safety depends on the
        payload (shell_exec) override this instead of declaring a blanket True.
        """
        return self.concurrency_safe

    def approval_scope_key(self, arguments: Dict[str, Any]) -> Optional[str]:
        """Return session approval cache key for remember_for_session, or None to forbid caching.

        Default scope is the tool plus a canonical digest of its arguments, so
        remembering one write never silently authorizes a different payload.
        Tools with a narrower scope (shell command prefix) or no cache scope
        (background tasks, MCP writes) override this.
        """
        canonical = json.dumps(
            arguments or {},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        return f"{self.name}:{digest}"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在执行 {self.name}…"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        return f"允许执行工具 `{self.name}`？"

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return dict(arguments)

    def to_openai_schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters_schema,
            },
        }

    @abstractmethod
    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        """Execute the tool and return a structured ToolResult."""
