"""Server-issued, single-use capabilities for deterministic plugin card actions.

The registry is deliberately independent of PluginKernel so Tier-0 templates,
Tier-1 RPC adapters and Tier-2 in-process handlers share the same issuance and
replay boundary. Only opaque tokens are sent to clients; binding metadata is
kept server-side and tokens are stored as SHA-256 digests.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from protocol.models import CardAction, OutputCardPayload


DEFAULT_CAPABILITY_TTL_MS = 5 * 60 * 1000
MAX_CAPABILITIES = 1000


class CardActionError(ValueError):
    """Base error for card capability lifecycle failures."""


class CardActionRegistrationError(CardActionError):
    """An invalid or conflicting handler registration."""


class CardActionCapabilityError(CardActionError):
    """A missing, expired, replayed or mismatched capability."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CardActionInvocation:
    card_id: str
    thread_id: str
    plugin_id: str
    action_id: str
    args: Mapping[str, Any]
    data: Mapping[str, Any]
    expires_at: int


CardActionHandler = Callable[[CardActionInvocation], Any]


@dataclass(frozen=True)
class _Capability:
    token_digest: str
    card_id: str
    thread_id: str
    plugin_id: str
    action_id: str
    args: Mapping[str, Any]
    expires_at: int


class CardActionRegistry:
    """Thread-safe handler registry and atomic one-time capability store."""

    def __init__(
        self,
        *,
        default_ttl_ms: int = DEFAULT_CAPABILITY_TTL_MS,
        max_capabilities: int = MAX_CAPABILITIES,
        clock_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        token_factory: Callable[[], str] = lambda: secrets.token_urlsafe(32),
    ) -> None:
        if isinstance(default_ttl_ms, bool) or default_ttl_ms <= 0:
            raise ValueError("default_ttl_ms must be positive")
        if isinstance(max_capabilities, bool) or max_capabilities <= 0:
            raise ValueError("max_capabilities must be positive")
        self.default_ttl_ms = int(default_ttl_ms)
        self.max_capabilities = int(max_capabilities)
        self._clock_ms = clock_ms
        self._token_factory = token_factory
        self._handlers: dict[tuple[str, str], tuple[CardActionHandler, str]] = {}
        self._capabilities: OrderedDict[str, _Capability] = OrderedDict()
        self._lock = threading.RLock()

    def register(
        self,
        plugin_id: str,
        action_id: str,
        handler: CardActionHandler,
        *,
        risk: str = "safe",
    ) -> Callable[[], None]:
        """Register a deterministic handler and return an idempotent disposer.

        ``risk`` may be safe/confirm/blocked. Blocked actions can never be
        issued; confirm actions are authorized by the user's explicit click on
        the issued card. Replacement is rejected while a handler is mounted.
        """
        plugin_id = self._identifier(plugin_id, "plugin_id")
        action_id = self._identifier(action_id, "action_id")
        if not callable(handler):
            raise CardActionRegistrationError("card action handler must be callable")
        if risk not in {"safe", "confirm", "blocked"}:
            raise CardActionRegistrationError("risk must be safe, confirm or blocked")
        key = (plugin_id, action_id)
        with self._lock:
            if key in self._handlers:
                raise CardActionRegistrationError(
                    f"card action already registered: {plugin_id}:{action_id}"
                )
            self._handlers[key] = (handler, risk)

        disposed = False

        def unregister() -> None:
            nonlocal disposed
            with self._lock:
                if disposed:
                    return
                disposed = True
                current = self._handlers.get(key)
                if current is not None and current[0] is handler:
                    self._handlers.pop(key, None)
                # Unmounting a plugin must immediately revoke its outstanding cards.
                self._capabilities = OrderedDict(
                    (digest, cap)
                    for digest, cap in self._capabilities.items()
                    if cap.plugin_id != plugin_id
                )

        return unregister

    def unregister(self, plugin_id: str, action_id: str) -> None:
        key = (self._identifier(plugin_id, "plugin_id"), self._identifier(action_id, "action_id"))
        with self._lock:
            self._handlers.pop(key, None)
            self._capabilities = OrderedDict(
                (digest, cap)
                for digest, cap in self._capabilities.items()
                if (cap.plugin_id, cap.action_id) != key
            )

    def has_handler(self, plugin_id: str, action_id: str, *, risk: Optional[str] = None) -> bool:
        with self._lock:
            current = self._handlers.get((plugin_id, action_id))
            return current is not None and (risk is None or current[1] == risk)

    def issue(
        self,
        *,
        card_id: str,
        thread_id: str,
        plugin_id: str,
        action_id: str,
        args: Optional[Mapping[str, Any]] = None,
        expires_in_ms: Optional[int] = None,
    ) -> CardAction:
        """Issue an opaque capability bound to all five identity dimensions."""
        card_id = self._identifier(card_id, "card_id")
        thread_id = self._identifier(thread_id, "thread_id")
        plugin_id = self._identifier(plugin_id, "plugin_id")
        action_id = self._identifier(action_id, "action_id")
        if args is not None and not isinstance(args, Mapping):
            raise CardActionError("args must be an object")
        ttl = self.default_ttl_ms if expires_in_ms is None else expires_in_ms
        if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0:
            raise CardActionError("expires_in_ms must be a positive integer")
        now = self._clock_ms()
        with self._lock:
            registration = self._handlers.get((plugin_id, action_id))
            if registration is None:
                raise CardActionCapabilityError("unknown_action", "该卡片动作暂不支持。")
            if registration[1] == "blocked":
                raise CardActionCapabilityError("blocked_action", "该卡片动作已被策略禁止。")
            self._purge_expired_locked(now)
            token = self._token_factory()
            if not isinstance(token, str) or not token:
                raise CardActionError("token factory must return a non-empty string")
            digest = self._digest(token)
            while digest in self._capabilities:
                token = self._token_factory()
                digest = self._digest(token)
            capability = _Capability(
                token_digest=digest,
                card_id=card_id,
                thread_id=thread_id,
                plugin_id=plugin_id,
                action_id=action_id,
                args=dict(args or {}),
                expires_at=now + ttl,
            )
            self._capabilities[digest] = capability
            while len(self._capabilities) > self.max_capabilities:
                self._capabilities.popitem(last=False)
            return CardAction(
                id=action_id,
                label=action_id,
                handler="plugin_action",
                card_id=card_id,
                thread_id=thread_id,
                plugin_id=plugin_id,
                action_id=action_id,
                expires_at=capability.expires_at,
                capability_token=token,
                args=dict(args or {}),
            )

    def consume(
        self,
        capability_token: str,
        *,
        card_id: str,
        thread_id: str,
        plugin_id: Optional[str] = None,
        action_id: Optional[str] = None,
        data: Optional[Mapping[str, Any]] = None,
    ) -> CardActionInvocation:
        """Atomically validate every binding and consume the capability.

        Consumption happens before handler invocation, including when the
        handler raises, so retries and concurrent duplicates cannot replay an
        effect. Mismatched attempts do not consume an otherwise valid token.
        """
        if not isinstance(capability_token, str) or not capability_token:
            raise CardActionCapabilityError("missing_capability", "卡片动作凭证缺失。")
        digest = self._digest(capability_token)
        now = self._clock_ms()
        with self._lock:
            self._purge_expired_locked(now)
            capability = self._capabilities.get(digest)
            if capability is None:
                raise CardActionCapabilityError("invalid_capability", "卡片动作凭证无效。")
            bindings = {
                "card_id": card_id,
                "thread_id": thread_id,
                "plugin_id": plugin_id,
                "action_id": action_id,
            }
            for field_name, actual in bindings.items():
                if actual is not None and actual != getattr(capability, field_name):
                    raise CardActionCapabilityError(
                        "capability_mismatch", "卡片动作与凭证绑定不一致。"
                    )
            if capability.expires_at <= now:
                self._capabilities.pop(digest, None)
                raise CardActionCapabilityError("expired_capability", "卡片动作已过期。")
            handler = self._handlers.get((capability.plugin_id, capability.action_id))
            if handler is None or handler[1] == "blocked":
                self._capabilities.pop(digest, None)
                raise CardActionCapabilityError("unknown_action", "该卡片动作暂不支持。")
            self._capabilities.pop(digest, None)
            return CardActionInvocation(
                card_id=capability.card_id,
                thread_id=capability.thread_id,
                plugin_id=capability.plugin_id,
                action_id=capability.action_id,
                args=capability.args,
                data=dict(data or {}),
                expires_at=capability.expires_at,
            )

    def handler_for(self, plugin_id: str, action_id: str) -> CardActionHandler:
        with self._lock:
            current = self._handlers.get((plugin_id, action_id))
            if current is None or current[1] == "blocked":
                raise CardActionCapabilityError("unknown_action", "该卡片动作暂不支持。")
            return current[0]

    @staticmethod
    def card_from_intent(
        card_intent: Mapping[str, Any],
        *,
        thread_id: str,
        plugin_id: Optional[str] = None,
    ) -> OutputCardPayload:
        """Parse a ToolResult.card_intent before server bindings are issued.

        CardAction's public wire model requires a complete binding. Plugin
        intent is a server-side declaration, so construct the intermediate
        action here and immediately pass it through issue_card_capabilities.
        No unbound plugin action is ever sent to a client.
        """
        if not isinstance(card_intent, Mapping):
            raise CardActionError("card_intent must be an object")
        raw = dict(card_intent)
        raw_actions = raw.get("actions") or []
        if not isinstance(raw_actions, list):
            raise CardActionError("card_intent.actions must be an array")
        actions = []
        for item in raw_actions:
            if isinstance(item, CardAction):
                actions.append(item)
            elif isinstance(item, Mapping):
                action_raw = dict(item)
                if action_raw.get("handler") == "plugin_action":
                    action_raw.setdefault("action_id", action_raw.get("id"))
                    action_raw.setdefault("plugin_id", plugin_id or str(raw.get("plugin_id") or ""))
                    actions.append(CardAction.model_construct(**action_raw))
                else:
                    actions.append(CardAction.model_validate(action_raw))
            else:
                raise CardActionError("card_intent action must be an object")
        props = dict(raw.get("props") or {})
        if plugin_id:
            props.setdefault("plugin_id", plugin_id)
        raw["props"] = props
        raw["actions"] = actions
        for required in ("card_id", "title", "content_markdown"):
            if required not in raw:
                raise CardActionError(f"card_intent.{required} is required")
        return OutputCardPayload.model_construct(**raw)

    def issue_card_capabilities(
        self,
        card: OutputCardPayload | Mapping[str, Any],
        *,
        thread_id: str,
        plugin_id: Optional[str] = None,
    ) -> OutputCardPayload:
        """Replace client-supplied bindings with freshly issued server tokens.

        Accepts card_intent-shaped actions and preserves all legacy prompt,
        copy and dismiss actions byte-for-byte. This is called on every emission
        path, including ToolResult.card_intent and command fast-lane cards.
        """
        if not thread_id:
            raise CardActionError("thread_id is required to issue card capabilities")
        if isinstance(card, Mapping):
            card = self.card_from_intent(card, thread_id=thread_id, plugin_id=plugin_id)
        prepared: list[CardAction] = []
        for action in card.actions:
            if action.handler != "plugin_action":
                prepared.append(action)
                continue
            action_plugin_id = action.plugin_id or plugin_id or str(card.props.get("plugin_id") or "")
            action_id = action.action_id or action.id
            issued = self.issue(
                card_id=card.card_id,
                thread_id=thread_id,
                plugin_id=action_plugin_id,
                action_id=action_id,
                args=action.args,
            )
            # The wire action id is the dispatch key; do not allow a distinct
            # alias to make an otherwise valid capability unusable.
            prepared.append(issued.model_copy(update={"label": action.label}))
        return card.model_copy(update={"actions": prepared})

    def _purge_expired_locked(self, now: int) -> None:
        expired = [digest for digest, cap in self._capabilities.items() if cap.expires_at <= now]
        for digest in expired:
            self._capabilities.pop(digest, None)

    @staticmethod
    def _identifier(value: Any, field_name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise CardActionError(f"{field_name} must be a non-empty string")
        return value.strip()

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()


_REGISTRY: Optional[CardActionRegistry] = None
_REGISTRY_LOCK = threading.Lock()


def get_card_action_registry() -> CardActionRegistry:
    global _REGISTRY
    with _REGISTRY_LOCK:
        if _REGISTRY is None:
            _REGISTRY = CardActionRegistry()
        return _REGISTRY
