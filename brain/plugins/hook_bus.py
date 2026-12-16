"""Deterministic plugin hook dispatch with fail-closed security boundaries.

Security hooks (``tools/pre_execute`` and ``tools/guard``) never fail open.
Other hook failures are isolated; three consecutive failures degrade only the
non-security hooks of that plugin. ``tools/result`` is deliberately different:
host/Tier-2 trusted synchronous observers are enqueued without executing plugin
code, then drained explicitly by the host under a strict time budget.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from typing import Any, TypeAlias

from brain.plugins.manifest import HOOK_POINTS, PluginHook
from brain.plugins.scope import HOST_PLUGIN_ID, ScopedPluginView, deep_freeze

logger = logging.getLogger("qimingxing.plugins.hook_bus")

SECURITY_HOOKS = frozenset({"tools/pre_execute", "tools/guard"})
MAX_HOOK_TEXT_CHARS = 1600  # Conservative <=400-token tail budget.
MAX_POST_CONTEXT_CHARS = 16_000


class HookRegistrationError(ValueError):
    """A hook registration violates the point's trust or calling contract."""


@dataclass(frozen=True)
class PreStepEnter:
    extra_l3_blocks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        blocks = _text_tuple(self.extra_l3_blocks, "extra_l3_blocks")
        if sum(map(len, blocks)) > MAX_HOOK_TEXT_CHARS:
            raise ValueError("PreStepEnter exceeds the bounded L3 tail budget")
        object.__setattr__(self, "extra_l3_blocks", blocks)


@dataclass(frozen=True)
class PreStepReject:
    notice: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "notice", _text(self.notice, "notice"))


@dataclass(frozen=True)
class PreToolAllow:
    decision: str = "allow"

    def __post_init__(self) -> None:
        if self.decision != "allow":
            raise ValueError("PreToolAllow decision must be allow")


@dataclass(frozen=True)
class PreToolAsk:
    reason: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", _text(self.reason, "reason"))


@dataclass(frozen=True)
class PreToolDeny:
    reason: str
    pitfall_code: str = "plugin_policy"
    plugin_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", _text(self.reason, "reason"))
        object.__setattr__(self, "pitfall_code", _text(self.pitfall_code, "pitfall_code"))
        if self.plugin_id is not None and (not isinstance(self.plugin_id, str) or not self.plugin_id):
            raise ValueError("plugin_id must be non-empty")


@dataclass(frozen=True)
class PreToolCancel:
    decision: str = "cancel"

    def __post_init__(self) -> None:
        if self.decision != "cancel":
            raise ValueError("PreToolCancel decision must be cancel")


@dataclass(frozen=True)
class GuardDenial:
    reason: str
    pitfall_code: str = "plugin_policy"
    plugin_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", _text(self.reason, "reason"))
        object.__setattr__(self, "pitfall_code", _text(self.pitfall_code, "pitfall_code"))
        if self.plugin_id is not None and (not isinstance(self.plugin_id, str) or not self.plugin_id):
            raise ValueError("plugin_id must be non-empty")


@dataclass(frozen=True)
class PostToolAccept:
    additional_contexts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        contexts = _text_tuple(self.additional_contexts, "additional_contexts")
        if sum(map(len, contexts)) > MAX_POST_CONTEXT_CHARS:
            raise ValueError("PostToolAccept exceeds the context budget")
        object.__setattr__(self, "additional_contexts", contexts)


@dataclass(frozen=True)
class PostToolBlock:
    feedback: str
    pitfall_code: str = "plugin_output"
    plugin_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "feedback", _text(self.feedback, "feedback"))
        object.__setattr__(self, "pitfall_code", _text(self.pitfall_code, "pitfall_code"))
        if self.plugin_id is not None and (not isinstance(self.plugin_id, str) or not self.plugin_id):
            raise ValueError("plugin_id must be non-empty")


@dataclass(frozen=True)
class SteerRequest:
    prompt: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "prompt", _text(self.prompt, "prompt"))


@dataclass(frozen=True)
class ErrorRecoveryHint:
    hint: str
    retry_after_ms: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "hint", _text(self.hint, "hint"))
        if isinstance(self.retry_after_ms, bool) or not isinstance(self.retry_after_ms, int) or not 0 <= self.retry_after_ms <= 300_000:
            raise ValueError("retry_after_ms must be between 0 and 300000")


HookHandler: TypeAlias = Callable[..., Any]
DisposeFn: TypeAlias = Callable[[], None]
PluginScope: TypeAlias = ScopedPluginView | Iterable[ScopedPluginView] | None


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty text")
    if len(value) > MAX_HOOK_TEXT_CHARS or "\x00" in value:
        raise ValueError(f"{label} exceeds the bounded text contract")
    return value


def _text_tuple(value: Any, label: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (tuple, list)):
        raise ValueError(f"{label} must be an array of text")
    result = tuple(_text(item, label) for item in value)
    if len(result) > 64:
        raise ValueError(f"{label} has too many entries")
    return result


_DEFAULT_SECRET_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)(\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"keychain:com\.qimingxing\.plugin-secret:[A-Za-z0-9_.:-]+"),
)


@dataclass(frozen=True)
class _Registration:
    sequence: int
    scope: ScopedPluginView
    point: str
    handler: HookHandler
    priority: int
    timeout_ms: int
    filter_tools: tuple[str, ...]


@dataclass(frozen=True)
class _Outcome:
    value: Any = None
    error: str | None = None
    plugin_id: str = HOST_PLUGIN_ID


class PluginHookBus:
    """Host-owned dispatch boundary for all seven standard hook points."""

    def __init__(
        self,
        *,
        default_timeout_ms: int = 1500,
        result_queue_size: int = 256,
        observer_budget_ms: float = 1.0,
        redactor: Callable[[str], str] | None = None,
        activation_check: Callable[[ScopedPluginView], bool] | None = None,
        health_change_callback: Callable[[str, bool, str], None] | None = None,
    ) -> None:
        if isinstance(default_timeout_ms, bool) or not isinstance(default_timeout_ms, int) or not 1 <= default_timeout_ms <= 30_000:
            raise ValueError("default_timeout_ms must be between 1 and 30000")
        if isinstance(result_queue_size, bool) or not isinstance(result_queue_size, int) or result_queue_size < 1:
            raise ValueError("result_queue_size must be positive")
        if isinstance(observer_budget_ms, bool) or not isinstance(observer_budget_ms, (int, float)) or not 0 < observer_budget_ms <= 1:
            raise ValueError("observer_budget_ms must be in (0, 1]")
        if redactor is not None and not callable(redactor):
            raise TypeError("redactor must be callable")
        if activation_check is not None and not callable(activation_check):
            raise TypeError("activation_check must be callable")
        if health_change_callback is not None and not callable(health_change_callback):
            raise TypeError("health_change_callback must be callable")
        self.default_timeout_ms = default_timeout_ms
        self.result_queue_size = result_queue_size
        self.observer_budget_ms = float(observer_budget_ms)
        self._redactor = redactor
        self._activation_check = activation_check
        self._health_change_callback = health_change_callback
        self._registrations: list[_Registration] = []
        self._sequence = 0
        self._failures: dict[str, int] = {}
        self._degraded: set[str] = set()
        self._hook_degraded: set[str] = set()
        self._queue_degraded: set[str] = set()
        self._degrade_reasons: dict[str, str] = {}
        self._result_queue: deque[tuple[Any, Any, set[str] | None]] = deque()
        self._dropped_results = 0
        self._observer_failures = 0
        self._steered: set[tuple[str, str]] = set()

    def register(
        self,
        scope: ScopedPluginView,
        point: str,
        handler: HookHandler,
        *,
        priority: int = 100,
        timeout_ms: int | None = None,
        filter_tools: Iterable[str] = (),
    ) -> DisposeFn:
        """Register one frozen activation and return an idempotent disposer.

        Tier-1 callers must pass a host-owned sandbox RPC adapter, never plugin
        code. ``tools/result`` additionally rejects Tier-0/Tier-1 and coroutine
        handlers because it is a trusted synchronous observer point.
        """
        if not isinstance(scope, ScopedPluginView) or not scope.active:
            raise HookRegistrationError("registration requires an active frozen scope")
        if point not in HOOK_POINTS:
            raise HookRegistrationError("unknown hook point")
        if point not in scope.hook_points:
            raise HookRegistrationError("hook point is not present in the frozen scope")
        if scope.trust_tier == "declarative":
            raise HookRegistrationError("declarative plugins cannot execute hook handlers")
        if point == "tools/result" and scope.trust_tier != "in_process_trusted":
            raise HookRegistrationError("tools/result is limited to host and Tier-2 trusted observers")
        if not callable(handler):
            raise TypeError("hook handler must be callable")
        if point == "tools/result" and inspect.iscoroutinefunction(handler):
            raise HookRegistrationError("tools/result observers must be synchronous")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise TypeError("priority must be an integer")
        timeout = self.default_timeout_ms if timeout_ms is None else timeout_ms
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 30_000:
            raise ValueError("timeout_ms must be between 1 and 30000")
        if isinstance(filter_tools, str) or not isinstance(filter_tools, Iterable):
            raise TypeError("filter_tools must be an iterable")
        filters = tuple(filter_tools)
        if any(not isinstance(name, str) or not name for name in filters):
            raise ValueError("filter_tools contains an invalid tool name")
        spec = PluginHook(point=point, filter_tools=filters, timeout_ms=timeout)
        self._sequence += 1
        registration = _Registration(
            sequence=self._sequence,
            scope=scope,
            point=point,
            handler=handler,
            priority=priority,
            timeout_ms=spec.timeout_ms,
            filter_tools=spec.filter_tools,
        )
        self._registrations.append(registration)
        disposed = False

        def dispose() -> None:
            nonlocal disposed
            if disposed:
                return
            disposed = True
            self._registrations = [item for item in self._registrations if item is not registration]

        return dispose

    def register_host(
        self,
        point: str,
        handler: HookHandler,
        *,
        priority: int = 100,
        timeout_ms: int | None = None,
        filter_tools: Iterable[str] = (),
    ) -> DisposeFn:
        return self.register(
            ScopedPluginView.host(hook_points=(point,)),
            point,
            handler,
            priority=priority,
            timeout_ms=timeout_ms,
            filter_tools=filter_tools,
        )

    def set_health_change_callback(self, callback: Callable[[str, bool, str], None] | None) -> None:
        """Set the fail-soft observer for actual component health transitions."""
        if callback is not None and not callable(callback):
            raise TypeError("health_change_callback must be callable")
        self._health_change_callback = callback

    def degrade(self, plugin_id: str) -> None:
        """Bypass only this plugin's non-security hooks until :meth:`recover`."""
        self._hook_degraded.add(plugin_id)
        self._refresh_health(plugin_id)

    def recover(self, plugin_id: str) -> None:
        self._hook_degraded.discard(plugin_id)
        self._failures[plugin_id] = 0
        self._refresh_health(plugin_id)

    def _refresh_health(self, plugin_id: str) -> None:
        if plugin_id == HOST_PLUGIN_ID:
            return
        was_degraded = plugin_id in self._degraded
        previous_reason = self._degrade_reasons.get(plugin_id, "")
        if plugin_id in self._queue_degraded:
            degraded, reason = True, "Plugin result queue saturated"
        elif plugin_id in self._hook_degraded:
            degraded, reason = True, "Plugin hooks degraded after consecutive failures"
        else:
            degraded, reason = False, ""
        if degraded:
            self._degraded.add(plugin_id)
        else:
            self._degraded.discard(plugin_id)
        if reason:
            self._degrade_reasons[plugin_id] = reason
        else:
            self._degrade_reasons.pop(plugin_id, None)
        if was_degraded != degraded or previous_reason != reason:
            self._emit_health_change(plugin_id, degraded, reason)

    def _emit_health_change(self, plugin_id: str, degraded: bool, reason: str) -> None:
        callback = self._health_change_callback
        if callback is None:
            return
        try:
            callback(plugin_id, degraded, reason)
        except Exception:
            self._observer_failures += 1

    def _refresh_queue_health(self) -> None:
        saturated = len(self._result_queue) >= self.result_queue_size
        if saturated:
            targets: set[str] = set()
            for _, _, selected in self._result_queue:
                if selected is None:
                    targets.update(
                        item.scope.plugin_id for item in self._registrations
                        if item.point == "tools/result"
                    )
                else:
                    targets.update(selected)
            targets.update(self._queue_degraded)
            self._queue_degraded.update(targets)
        else:
            self._queue_degraded.clear()
        for plugin_id in sorted(set(self._queue_degraded) | set(self._degrade_reasons) | set(self._degraded)):
            self._refresh_health(plugin_id)

    def is_degraded(self, plugin_id: str) -> bool:
        return plugin_id in self._degraded

    def plugin_health(self, plugin_id: str) -> dict[str, Any]:
        return {
            "plugin_id": plugin_id,
            "degraded": plugin_id in self._degraded,
            "consecutive_failures": self._failures.get(plugin_id, 0),
            "degrade_reason": self._degrade_reasons.get(plugin_id, ""),
            "result_queue_depth": len(self._result_queue),
            "result_queue_saturated": plugin_id in self._queue_degraded,
        }

    @property
    def result_queue_depth(self) -> int:
        return len(self._result_queue)

    @property
    def dropped_result_observations(self) -> int:
        return self._dropped_results

    @property
    def observer_failures(self) -> int:
        return self._observer_failures

    async def pre_step(
        self,
        step_ctx: Any,
        user_text: str,
        active_surfaces: Any,
        *,
        scope: PluginScope = None,
    ) -> PreStepEnter | PreStepReject:
        frozen = deep_freeze((step_ctx, user_text, active_surfaces))
        blocks: list[str] = []
        total = 0
        async for outcome in self._run("turn/pre_step", frozen, scope=scope):
            if outcome.error is not None:
                continue
            value = outcome.value
            if isinstance(value, PreStepReject):
                return value
            if not isinstance(value, PreStepEnter):
                self._record_failure(outcome.plugin_id)
                continue
            self._record_success(outcome.plugin_id)
            for block in value.extra_l3_blocks:
                remaining = MAX_HOOK_TEXT_CHARS - total
                if remaining <= 0:
                    break
                blocks.append(block[:remaining])
                total += len(block[:remaining])
        return PreStepEnter(tuple(blocks))

    async def pre_execute(
        self,
        tool_name: str,
        frozen_args: Any,
        risk_level: str,
        exec_meta: Any,
        *,
        scope: PluginScope = None,
    ) -> PreToolAllow | PreToolAsk | PreToolDeny | PreToolCancel:
        frozen = deep_freeze((tool_name, frozen_args, risk_level, exec_meta))
        async for outcome in self._run("tools/pre_execute", frozen, scope=scope, tool_name=tool_name):
            if outcome.error is not None:
                return self._security_denial(outcome.plugin_id, "pre_execute")
            value = outcome.value
            if isinstance(value, (PreToolAsk, PreToolDeny, PreToolCancel)):
                return value
            if not isinstance(value, PreToolAllow):
                return self._security_denial(outcome.plugin_id, "pre_execute")
        return PreToolAllow()

    async def guard(
        self,
        tool_name: str,
        frozen_args: Any,
        exec_meta: Any,
        *,
        scope: PluginScope = None,
    ) -> GuardDenial | None:
        frozen = deep_freeze((tool_name, frozen_args, exec_meta))
        async for outcome in self._run("tools/guard", frozen, scope=scope, tool_name=tool_name):
            if outcome.error is not None:
                return self._security_guard_denial(outcome.plugin_id)
            if isinstance(outcome.value, GuardDenial):
                return outcome.value
            if outcome.value is not None:
                return self._security_guard_denial(outcome.plugin_id)
        return None

    async def post_execute(
        self,
        tool_name: str,
        frozen_args: Any,
        tool_result: Any,
        exec_meta: Any,
        *,
        scope: PluginScope = None,
    ) -> PostToolAccept | PostToolBlock:
        frozen = deep_freeze((tool_name, frozen_args, tool_result, exec_meta))
        contexts: list[str] = []
        total = 0
        async for outcome in self._run("tools/post_execute", frozen, scope=scope, tool_name=tool_name):
            if outcome.error is not None:
                continue
            value = outcome.value
            if isinstance(value, PostToolBlock):
                try:
                    return PostToolBlock(
                        self._redact(value.feedback),
                        value.pitfall_code,
                        value.plugin_id,
                    )
                except Exception:
                    self._record_failure(outcome.plugin_id)
                    continue
            if not isinstance(value, PostToolAccept):
                self._record_failure(outcome.plugin_id)
                continue
            try:
                redacted = tuple(self._redact(item) for item in value.additional_contexts)
            except Exception:
                self._record_failure(outcome.plugin_id)
                continue
            self._record_success(outcome.plugin_id)
            for item in redacted:
                remaining = MAX_POST_CONTEXT_CHARS - total
                if remaining <= 0:
                    break
                contexts.append(item[:remaining])
                total += len(item[:remaining])
        return PostToolAccept(tuple(contexts))

    async def observe_result(self, trace_step: Any, tool_result: Any, *, scope: PluginScope = None) -> None:
        """Enqueue an immutable result notification; never invoke a handler here."""
        snapshot = deep_freeze((trace_step, tool_result))
        selected = self._scope_ids(scope, "tools/result")
        if len(self._result_queue) >= self.result_queue_size:
            self._dropped_results += 1
            self._refresh_queue_health()
            return
        self._result_queue.append((snapshot[0], snapshot[1], selected))
        self._refresh_queue_health()

    def drain_result_observations(self, *, max_items: int | None = None) -> int:
        """Host-only drain of trusted sync observers, bounded by queue and time.

        Returns the number of queue entries processed. Each entry is delivered
        to at most one execution of every eligible observer; an observer that
        exceeds its per-call budget is skipped on subsequent entries in this
        drain so one slow observer cannot scale into an unbounded stall.
        """
        if max_items is not None and (isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 0):
            raise ValueError("max_items must be a non-negative integer")
        count = min(len(self._result_queue), max_items if max_items is not None else len(self._result_queue))
        processed = 0
        for _ in range(count):
            trace_step, tool_result, selected = self._result_queue.popleft()
            processed += 1
            slow: set[str] = set()
            for registration in self._ordered("tools/result"):
                if not self._eligible(registration, scope=selected, tool_name=None)[0]:
                    continue
                plugin_id = registration.scope.plugin_id
                if plugin_id in slow:
                    continue
                started = time.perf_counter_ns()
                try:
                    value = registration.handler(trace_step, tool_result)
                    if inspect.isawaitable(value):
                        if inspect.iscoroutine(value):
                            value.close()
                        raise TypeError("tools/result observers must be synchronous")
                except Exception:
                    self._observer_failures += 1
                    self._record_failure(plugin_id)
                    slow.add(plugin_id)
                    continue
                elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
                if elapsed_ms > self.observer_budget_ms:
                    self._observer_failures += 1
                    self._record_failure(plugin_id)
                    slow.add(plugin_id)
                else:
                    self._record_success(plugin_id)
        self._refresh_queue_health()
        return processed

    async def stopping(
        self,
        stop_ctx: Any,
        final_text_preview: str,
        *,
        turn_id: str,
        stage: str = "turn",
        scope: PluginScope = None,
    ) -> SteerRequest | None:
        if not isinstance(turn_id, str) or not turn_id or not isinstance(stage, str) or not stage:
            raise ValueError("turn_id and stage must be non-empty strings")
        key = (turn_id, stage)
        if key in self._steered:
            return None
        frozen = deep_freeze((stop_ctx, final_text_preview))
        async for outcome in self._run("turn/stopping", frozen, scope=scope):
            if outcome.error is not None:
                continue
            if outcome.value is None:
                self._record_success(outcome.plugin_id)
                continue
            if not isinstance(outcome.value, SteerRequest):
                self._record_failure(outcome.plugin_id)
                continue
            self._record_success(outcome.plugin_id)
            self._steered.add(key)
            return outcome.value
        return None

    async def request_error(
        self,
        error_info: Any,
        attempt: int,
        slot_name: str,
        *,
        scope: PluginScope = None,
    ) -> ErrorRecoveryHint | None:
        frozen = deep_freeze((error_info, attempt, slot_name))
        async for outcome in self._run("llm/request_error", frozen, scope=scope):
            if outcome.error is not None:
                continue
            if outcome.value is None:
                self._record_success(outcome.plugin_id)
                continue
            if not isinstance(outcome.value, ErrorRecoveryHint):
                self._record_failure(outcome.plugin_id)
                continue
            self._record_success(outcome.plugin_id)
            return outcome.value
        return None

    def _ordered(self, point: str) -> list[_Registration]:
        return sorted(
            (item for item in self._registrations if item.point == point),
            key=lambda item: (item.priority, item.scope.plugin_id, item.sequence),
        )

    def _scope_ids(self, scope: PluginScope, point: str) -> set[str] | None:
        if scope is None:
            return None
        if isinstance(scope, ScopedPluginView):
            return {scope.plugin_id} if point in scope.hook_points else set()
        if isinstance(scope, (str, bytes)) or not isinstance(scope, Iterable):
            raise TypeError("scope must be a ScopedPluginView or iterable of views")
        values = tuple(scope)
        if any(not isinstance(item, ScopedPluginView) for item in values):
            raise TypeError("scope must contain only ScopedPluginView values")
        return {item.plugin_id for item in values if point in item.hook_points}

    def _eligible(self, registration: _Registration, *, scope: PluginScope, tool_name: str | None) -> tuple[bool, str | None]:
        selected = self._scope_ids(scope, registration.point)
        if selected is not None and registration.scope.plugin_id not in selected:
            return False, None
        if not registration.scope.active:
            return False, None
        if registration.point != "tools/result" and (
            registration.scope.plugin_id in self._degraded or registration.scope.status == "degraded"
        ):
            return False, None
        if tool_name is not None and registration.filter_tools and tool_name not in registration.filter_tools:
            return False, None
        if self._activation_check is None:
            return True, None
        try:
            return bool(self._activation_check(registration.scope)), None
        except Exception:
            return False, "activation check failed"

    async def _run(
        self,
        point: str,
        frozen_args: tuple[Any, ...],
        *,
        scope: PluginScope,
        tool_name: str | None = None,
    ) -> AsyncIterator[_Outcome]:
        for registration in self._ordered(point):
            eligible, eligibility_error = self._eligible(registration, scope=scope, tool_name=tool_name)
            if not eligible:
                if eligibility_error is not None:
                    if point in SECURITY_HOOKS:
                        yield _Outcome(error=eligibility_error, plugin_id=registration.scope.plugin_id)
                    else:
                        self._record_failure(registration.scope.plugin_id)
                continue
            outcome = await self._invoke(registration, frozen_args)
            if outcome.error is not None and point not in SECURITY_HOOKS:
                self._record_failure(registration.scope.plugin_id)
            # Attach identity without allowing handler-controlled exceptions to
            # alter dispatch or expose sensitive error strings.
            yield _Outcome(value=outcome.value, error=outcome.error, plugin_id=registration.scope.plugin_id)

    async def _invoke(self, registration: _Registration, frozen_args: tuple[Any, ...]) -> _Outcome:
        timeout = registration.timeout_ms / 1000
        started = time.perf_counter()
        try:
            if inspect.iscoroutinefunction(registration.handler):
                value = await asyncio.wait_for(registration.handler(*deep_freeze(frozen_args)), timeout=timeout)
            else:
                value = await asyncio.wait_for(asyncio.to_thread(registration.handler, *deep_freeze(frozen_args)), timeout=timeout)
                if inspect.isawaitable(value):
                    remaining = max(0.001, timeout - (time.perf_counter() - started))
                    value = await asyncio.wait_for(value, timeout=remaining)
            return _Outcome(value=value)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            return _Outcome(error="handler cancelled")
        except (asyncio.TimeoutError, TimeoutError):
            return _Outcome(error="handler timed out")
        except Exception:
            return _Outcome(error="handler failed")

    def _record_failure(self, plugin_id: str) -> None:
        if plugin_id == HOST_PLUGIN_ID:
            return
        count = self._failures.get(plugin_id, 0) + 1
        self._failures[plugin_id] = count
        if count >= 3:
            self._hook_degraded.add(plugin_id)
            self._refresh_health(plugin_id)

    def _record_success(self, plugin_id: str) -> None:
        if plugin_id != HOST_PLUGIN_ID:
            self._failures[plugin_id] = 0

    def _redact(self, text: str) -> str:
        redacted = self._redactor(text) if self._redactor is not None else text
        if not isinstance(redacted, str):
            raise TypeError("redactor must return text")
        for pattern in _DEFAULT_SECRET_PATTERNS:
            redacted = pattern.sub(lambda match: match.group(1) + "[redacted]" if match.lastindex else "[redacted]", redacted)
        return _text(redacted, "redacted hook output")

    @staticmethod
    def _security_denial(plugin_id: str, point: str) -> PreToolDeny:
        return PreToolDeny(
            f"Plugin security hook {point} failed closed",
            "plugin_hook_fail_closed",
            plugin_id,
        )

    @staticmethod
    def _security_guard_denial(plugin_id: str) -> GuardDenial:
        return GuardDenial(
            "Plugin security hook guard failed closed",
            "plugin_hook_fail_closed",
            plugin_id,
        )


__all__ = [
    "ErrorRecoveryHint",
    "GuardDenial",
    "HookHandler",
    "HookRegistrationError",
    "PluginHookBus",
    "PluginScope",
    "PostToolAccept",
    "PostToolBlock",
    "PreStepEnter",
    "PreStepReject",
    "PreToolAllow",
    "PreToolAsk",
    "PreToolCancel",
    "PreToolDeny",
    "SECURITY_HOOKS",
    "SteerRequest",
]
