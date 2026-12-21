from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Set, Tuple

from brain.config import AppConfig
from brain.llm_router import LLMRouter, LLMUsage
from brain.memory.backend import MemoryBackend
from brain.platform import (
    HostCapabilityBroker,
    HostCapabilityResult,
    SurfaceActionResult,
)
from brain.tools.permissions import decide_tool_permission, normalize_permission_mode
from brain.utils import truncate_head_tail
from protocol.models import RiskLevel


logger = logging.getLogger("qimingxing.trace")
_active_tool_trace: ContextVar[Dict[str, Any]] = ContextVar("active_tool_trace", default={})


def current_tool_trace() -> Dict[str, Any]:
    """Inherit Router context in dispatch tools that cannot accept new params."""
    return dict(_active_tool_trace.get())


@contextmanager
def tool_trace_context(ctx: "ToolExecutionContext", *, parent_span_id: str = "") -> Any:
    token = _active_tool_trace.set({
        "trace_id": ctx.trace_id,
        "origin_turn_id": ctx.origin_turn_id,
        "run_mode": ctx.run_mode,
        "parent_span_id": parent_span_id or ctx.parent_span_id,
        "trace_emitter": ctx.trace_emitter,
    })
    try:
        yield
    finally:
        _active_tool_trace.reset(token)


def resolve_trace_emitter(owner: Any = None) -> Any:
    """Find an injected emitter without making telemetry a runtime dependency."""
    candidates = [
        getattr(owner, "trace_emitter", None),
        getattr(getattr(owner, "config", None), "trace_emitter", None),
        getattr(getattr(owner, "config", None), "telemetry", None),
        getattr(getattr(getattr(owner, "config", None), "telemetry", None), "emitter", None),
    ]
    telemetry = getattr(owner, "telemetry", None)
    candidates.extend([getattr(telemetry, "emitter", None), telemetry])
    for candidate in candidates:
        if candidate is not None and callable(getattr(candidate, "start_span", None)):
            return candidate
    try:
        from brain.telemetry.emitter import NullEmitter

        return NullEmitter()
    except ImportError:
        # Allows the execution chain to boot before the telemetry package lands.
        return None


def safe_trace_text(config: Any, value: Any, limit: int) -> str:
    """Redact before truncating so a cut credential cannot escape partially."""
    try:
        text = str(value or "")
        redact = getattr(config, "redact_secrets", None)
        if callable(redact):
            text = redact(text)
        return text[:limit]
    except Exception:
        return ""


def trace_span_id(handle: Any) -> str:
    if handle is None:
        return ""
    try:
        return str(getattr(handle, "span_id", "") or getattr(getattr(handle, "_span", None), "span_id", "") or "")
    except Exception:
        return ""


_CALLABLE_PARAM_CACHE: Dict[Any, Optional[frozenset[str]]] = {}


def _accepted_kwarg_names(fn: Any) -> Optional[frozenset[str]]:
    """Return accepted keyword param names, or None if callable accepts **kwargs."""
    cache_key = getattr(fn, "__func__", fn)
    if cache_key in _CALLABLE_PARAM_CACHE:
        return _CALLABLE_PARAM_CACHE[cache_key]
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            _CALLABLE_PARAM_CACHE[cache_key] = None
            return None
    names = frozenset(
        name
        for name, param in sig.parameters.items()
        if param.kind
        in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    )
    _CALLABLE_PARAM_CACHE[cache_key] = names
    return names


def _filter_supported_kwargs(fn: Any, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    accepted = _accepted_kwarg_names(fn)
    if accepted is None:
        return kwargs
    return {k: v for k, v in kwargs.items() if k in accepted}


def _sanitize_trace_attributes(config: Any, attrs: Any) -> Any:
    if not isinstance(attrs, dict):
        return attrs
    out: Dict[str, Any] = {}
    for k, v in attrs.items():
        if isinstance(v, str):
            out[str(k)] = safe_trace_text(config, v, 240)
        else:
            out[str(k)] = v
    return out


def start_trace_span(emitter: Any, config: Any, **kwargs: Any) -> Any:
    """Synchronous, failure-isolated span creation; Trace never owns task fate."""
    if emitter is None:
        return None
    try:
        for key, limit in (("summary", 160), ("input_preview", 400), ("output_preview", 400)):
            if key in kwargs:
                kwargs[key] = safe_trace_text(config, kwargs[key], limit)
        if "attributes" in kwargs:
            kwargs["attributes"] = _sanitize_trace_attributes(config, kwargs["attributes"])
        kwargs.pop("outcome", None)
        kwargs.pop("pitfall_code", None)
        start_fn = emitter.start_span
        handle = start_fn(**_filter_supported_kwargs(start_fn, kwargs))
        # Some emitter implementations expose the id on the handle, others only
        # through finish. Never infer causality from process-global state.
        return handle
    except Exception:
        logger.debug("Trace start_span failed", exc_info=True)
        return None


def finish_trace_span(config: Any, handle: Any, **kwargs: Any) -> None:
    """Synchronous, failure-isolated completion. Deliberately never awaited (idempotent)."""
    if handle is None:
        return
    if getattr(handle, "_qmx_trace_finished", False):
        return
    try:
        metrics = kwargs.pop("metrics", None) or {}
        kwargs.pop("input_preview", None)  # input_preview belongs to start_span.
        if "attributes" in kwargs:
            kwargs["attributes"] = _sanitize_trace_attributes(config, kwargs["attributes"])
        pitfall_code = kwargs.get("pitfall_code")
        if isinstance(pitfall_code, str) and pitfall_code:
            try:
                from brain.telemetry.models import PitfallCode

                kwargs["pitfall_code"] = PitfallCode(pitfall_code)
            except (ImportError, ValueError):
                kwargs.pop("pitfall_code", None)
        duration_ms = kwargs.get("duration_ms", metrics.get("duration_ms"))
        if duration_ms is not None:
            kwargs["duration_ms"] = duration_ms
        if "usage" not in kwargs and any(
            key in metrics for key in (
                "prompt_tokens", "cached_tokens", "completion_tokens",
                "prompt_cache_hit_tokens", "estimated_cost_cny",
            )
        ):
            kwargs["usage"] = metrics
        for key, limit in (("summary", 160), ("output_preview", 400)):
            if key in kwargs:
                kwargs[key] = safe_trace_text(config, kwargs[key], limit)
        finish_fn = handle.finish
        try:
            setattr(handle, "_qmx_trace_finished", True)
        except Exception:
            pass
        finish_fn(**_filter_supported_kwargs(finish_fn, kwargs))
    except Exception:
        logger.debug("Trace span finish failed", exc_info=True)


def trace_metrics(usage: Any = None, **extra: Any) -> Dict[str, Any]:
    metrics: Dict[str, Any] = dict(extra)
    if usage is not None:
        for key in (
            "prompt_tokens", "cached_tokens", "prompt_cache_hit_tokens", "completion_tokens",
            "estimated_cost_cny", "cost_cny",
        ):
            value = getattr(usage, key, None)
            if value is not None:
                metrics[key] = value
    return metrics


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
    obs_id: str = ""


@dataclass
class ToolResult:
    ok: bool
    output: str
    summary: str = ""
    status: str = "ok"  # "ok" | "blocked" | "denied" | "error" | "cancelled"
    metadata: Dict[str, Any] = field(default_factory=dict)
    # Optional plugin extensions must remain last for positional compatibility.
    structured_value: Optional[Any] = None
    card_intent: Optional[Dict[str, Any]] = None


ScreenUnderstandInvoker = Callable[[str], Awaitable[ToolResult]]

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
        memory_retriever: Optional[Any] = None,
        context_store: Any = None,
        cancel_event: Optional[asyncio.Event] = None,
        session_approved_tools: Optional[Set[str]] = None,
        on_status: Optional[StatusEmitter] = None,
        on_approval: Optional[ApprovalRequester] = None,
        on_ask_user: Optional[UserQuestionRequester] = None,
        on_ui_command: Optional[UICommandSender] = None,
        on_host_capability: Optional[HostCapabilityInvoker] = None,
        on_surface_action: Optional[SurfaceActionInvoker] = None,
        on_emit_card: Optional[Callable[[Any], Awaitable[None]]] = None,
        on_screen_understand: Optional[ScreenUnderstandInvoker] = None,
        permission_mode: str = "confirm",
        usage_collector: Optional[List[LLMUsage]] = None,
        task_runner: Any = None,
        allowed_tools: Optional[Set[str]] = None,
        worker_mandate: Any = None,
        worker_record: Any = None,
        tool_argument_narrowing: Optional[Dict[str, Any]] = None,
        on_step_start: Optional[Callable[[int, List[Dict[str, Any]]], Awaitable[None]]] = None,
        on_step_complete: Optional[Callable[[int, ToolTraceStep], Awaitable[None]]] = None,
        pop_steer_messages: Optional[Callable[[], List[str]]] = None,
        trace_emitter: Any = None,
        trace_id: str = "",
        origin_turn_id: str = "",
        ticket_id: str = "",
        branch: str = "main",
        run_mode: Literal["prod", "dry_run"] = "prod",
        injected_skill_ids: Optional[List[str]] = None,
        selected_skill_ids: Optional[List[str]] = None,
        client_skill_catalog: Optional[Any] = None,
        parent_span_id: str = "",
        subagent_depth: int = 0,
        plugin_hook_bus: Any = None,
        plugin_kernel: Any = None,
        plugin_scope: Any = None,
        scoped_plugin_view: Any = None,
        forbid_background_handoff: bool = False,
        dispatch_input: str = "",
        exec_owner_id: str = "",
        exec_epoch: Optional[int] = None,
        on_assert_execution_lease: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> None:
        self.dispatch_input = dispatch_input
        self.sqlite_replay_required = False
        self.delivery_check_required = False
        self.draft_profile: Optional[str] = None
        self.draft_inputs: Optional[list] = None
        self.interactions_required = False
        self.analysis_router: Any = None
        self.worker_cards: Dict[str, Any] = {}
        self.turn_id = turn_id  # Existing runtime semantics: background turn_id == task_id.
        self.session_id = session_id
        self.config = config
        self.llm_router = llm_router
        self.memory_backend = memory_backend
        self.memory_retriever = memory_retriever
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
        self._on_emit_card = on_emit_card
        self._on_screen_understand = on_screen_understand
        self.permission_mode = normalize_permission_mode(permission_mode)
        self.forbid_background_handoff = bool(forbid_background_handoff)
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
        self.pop_steer_messages = pop_steer_messages
        self.trace_emitter = trace_emitter
        self.trace_id = trace_id
        self.origin_turn_id = origin_turn_id or turn_id
        self.ticket_id = ticket_id
        self.branch = branch
        self.run_mode = run_mode
        self.injected_skill_ids = list(injected_skill_ids or [])
        self.selected_skill_ids = list(selected_skill_ids or [])
        self.client_skill_catalog = client_skill_catalog
        self.parent_span_id = parent_span_id
        self.subagent_depth = max(0, int(subagent_depth))
        self.plugin_hook_bus = plugin_hook_bus
        self.plugin_kernel = plugin_kernel
        self.plugin_scope = plugin_scope if plugin_scope is not None else scoped_plugin_view
        self.scoped_plugin_view = scoped_plugin_view if scoped_plugin_view is not None else plugin_scope
        self.exec_owner_id = str(exec_owner_id or "")
        self.exec_epoch = exec_epoch
        self.on_assert_execution_lease = on_assert_execution_lease

    def start_trace_span(self, *, component: str, phase: str = "execute", parent_span_id: Optional[str] = None, **kwargs: Any) -> Any:
        try:
            return start_trace_span(
                self.trace_emitter,
                self.config,
                trace_id=self.trace_id,
                parent_span_id=parent_span_id if parent_span_id is not None else self.parent_span_id,
                ticket_id=self.ticket_id,
                turn_id=self.turn_id,
                origin_turn_id=self.origin_turn_id,
                session_id=self.session_id,
                branch=self.branch,
                run_mode=self.run_mode,
                worker_slug=str(
                    getattr(self.worker_record, "worker_slug", "")
                    or (getattr(self.worker_record, "checkpoint", None) or {}).get("worker_slug", "")
                    or ""
                ),
                injected_skill_ids=list(self.injected_skill_ids),
                component=component,
                phase=phase,
                **kwargs,
            )
        except Exception:
            logger.debug("Trace context preparation failed", exc_info=True)
            return None

    def finish_trace_span(self, handle: Any, **kwargs: Any) -> None:
        finish_trace_span(self.config, handle, **kwargs)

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

    def tool_permission(self, tool_name: str, risk_level: RiskLevel) -> str:
        return decide_tool_permission(tool_name, risk_level, self.permission_mode)

    async def request_approval(
        self,
        *,
        tool_name: str,
        risk_level: RiskLevel,
        summary: str,
        details: Optional[Dict[str, Any]] = None,
        timeout_sec: Optional[int] = None,
    ) -> Tuple[bool, bool]:
        decision = self.tool_permission(tool_name, "confirm")
        if decision == "allow":
            return True, False
        if decision == "block":
            return False, False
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

    async def invoke_screen_understand(self, question: str = "") -> ToolResult:
        if self._on_screen_understand is None:
            return ToolResult(
                ok=False,
                output="当前会话没有可用的屏幕理解能力。",
                summary="屏幕理解能力不可用",
                status="error",
            )
        return await self._on_screen_understand(question)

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
    # Explicit read-only declaration for plugin/subagent admission. Native tools
    # retain their existing concurrency-based behavior unless they opt in.
    read_only: bool = False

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
