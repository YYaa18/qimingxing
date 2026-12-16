from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.hub import Hub
from brain.llm_router import LLMRouter
from brain.memory.models import SessionRecord
from brain.plugins.card_actions import (
    CardActionCapabilityError,
    CardActionRegistry,
)
from brain.tools.base import ToolResult
from protocol.models import (
    CardAction,
    InputActionPayload,
    OutputCardPayload,
    make_envelope,
)


class NoLLMRouter(LLMRouter):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.profile_calls = 0
        self.stream_calls = 0

    def get_profile(self, profile_name: str | None = None):
        self.profile_calls += 1
        raise AssertionError("card actions must not resolve a model profile")

    async def stream_chat(self, *args, **kwargs):
        self.stream_calls += 1
        raise AssertionError("card actions must not call an LLM")
        yield ""


class FakeConn:
    def __init__(self) -> None:
        self.client_id = "body-test"
        self.client_type = "test"
        self.role = "body"
        self.session_id = "session"
        self.active_turn_id = None
        self.active_thread_id = "thread-1"
        self.active_task = None
        self.capabilities = SimpleNamespace(mirror_turns=True)
        self.sent = []

    async def send_envelope(self, envelope) -> None:
        self.sent.append(envelope)


class FakeMemory:
    def __init__(self) -> None:
        self.session = SessionRecord(
            session_id="thread-1", started_at=1.0, updated_at=1.0, title="test"
        )

    async def get_or_create_session(self, session_id, *, title="", reactivate=True):
        return self.session

    async def append_message(self, **kwargs):
        return kwargs


def _hub() -> tuple[Hub, NoLLMRouter, CardActionRegistry, FakeConn]:
    config = AppConfig(
        default_profile="mock",
        profiles={"mock": ProfileConfig(name="mock", label="Mock", provider="mock", model="mock-v1")},
    )
    config.audio.enabled = False
    router = NoLLMRouter(config)
    registry = CardActionRegistry()
    hub = Hub(
        llm_router=router,
        config=config,
        memory_backend=FakeMemory(),
        plugin_kernel=SimpleNamespace(card_actions=registry),
    )
    conn = FakeConn()
    return hub, router, registry, conn


def _payload(action: CardAction, *, thread_id: str = "thread-1", data=None) -> InputActionPayload:
    return InputActionPayload(
        action=action.id,
        card_id=action.card_id,
        thread_id=thread_id,
        capability_token=action.capability_token,
        data=data or {},
    )


@pytest.mark.asyncio
async def test_deterministic_action_dispatches_once_without_llm() -> None:
    hub, router, registry, conn = _hub()
    calls = []

    def handler(invocation) -> dict[str, Any]:
        calls.append(invocation)
        return {"text": "archived", "card": {"card_type": "plugin", "title": "Done"}}

    registry.register("jira_assistant", "archive", handler)
    card = registry.card_from_intent(
        {
            "card_id": "card-1",
            "title": "Issue",
            "content_markdown": "QMX-42",
            "actions": [{"id": "archive", "label": "Archive", "handler": "plugin_action", "action_id": "archive"}],
        },
        thread_id="thread-1",
        plugin_id="jira_assistant",
    )
    hub._register_card_actions("card-1", ["archive"])
    envelope = make_envelope("brain", "output.card", card, turn_id="turn-card")
    await hub._send_with_mirrors(conn, envelope)
    issued = conn.sent[-1].payload["actions"][0]
    assert issued["capability_token"]
    assert issued["card_id"] == "card-1"
    assert issued["thread_id"] == "thread-1"
    assert issued["plugin_id"] == "jira_assistant"

    await hub._handle_action(
        conn,
        make_envelope("body", "input.action", {}, turn_id="turn-action"),
        _payload(CardAction.model_validate(issued), data={"selection": "QMX-42"}),
    )

    assert len(calls) == 1
    assert calls[0].plugin_id == "jira_assistant"
    assert calls[0].data == {"selection": "QMX-42"}
    assert router.profile_calls == router.stream_calls == 0
    types = [event.type for event in conn.sent]
    assert types.count("output.turn_end") == 1
    assert types.count("output.turn_start") == 1
    assert any("archived" in event.payload.get("delta", "") for event in conn.sent)


@pytest.mark.asyncio
async def test_capability_replay_is_rejected_without_second_handler_call() -> None:
    hub, router, registry, conn = _hub()
    calls = []
    registry.register("demo", "run", lambda invocation: calls.append(invocation))
    action = registry.issue(
        card_id="card-1", thread_id="thread-1", plugin_id="demo", action_id="run"
    )
    hub._register_card_actions("card-1", ["run"])
    payload = _payload(action)

    await hub._handle_action(conn, make_envelope("body", "input.action", {}), payload)
    await hub._handle_action(conn, make_envelope("body", "input.action", {}), payload)

    assert len(calls) == 1
    assert conn.sent[-1].type == "system.error"
    assert conn.sent[-1].payload["code"] == "invalid_capability"
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
async def test_expired_capability_is_rejected_without_handler_or_llm() -> None:
    hub, router, registry, conn = _hub()
    now = [1_000_000]
    registry._clock_ms = lambda: now[0]
    calls = []
    registry.register("demo", "run", lambda invocation: calls.append(invocation))
    action = registry.issue(
        card_id="card-1", thread_id="thread-1", plugin_id="demo", action_id="run",
        expires_in_ms=10,
    )
    hub._register_card_actions("card-1", ["run"])
    now[0] += 11

    await hub._handle_action(conn, make_envelope("body", "input.action", {}), _payload(action))

    assert calls == []
    assert conn.sent[-1].payload["code"] == "invalid_capability"
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("thread_id", "thread-2", "capability_mismatch"),
        ("card_id", "card-2", "invalid_card_action"),
        ("action", "other", "invalid_card_action"),
        ("data", {"plugin_id": "other"}, "capability_mismatch"),
    ],
)
async def test_wrong_binding_is_rejected_without_handler_or_llm(field, value, code) -> None:
    hub, router, registry, conn = _hub()
    calls = []
    registry.register("demo", "run", lambda invocation: calls.append(invocation))
    action = registry.issue(
        card_id="card-1", thread_id="thread-1", plugin_id="demo", action_id="run"
    )
    hub._register_card_actions("card-1", ["run"])
    payload = _payload(action)
    setattr(payload, field, value)

    await hub._handle_action(conn, make_envelope("body", "input.action", {}), payload)

    assert calls == []
    assert conn.sent[-1].payload["code"] == code
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
async def test_missing_token_never_falls_back_to_prompt() -> None:
    hub, router, registry, conn = _hub()
    registry.register("demo", "run", lambda invocation: pytest.fail("must not dispatch"))
    hub._register_card_actions("card-1", ["run"])
    hub._start_turn = AsyncMock()

    await hub._handle_action(
        conn,
        make_envelope("body", "input.action", {}),
        InputActionPayload(action="run", card_id="card-1", thread_id="thread-1"),
    )

    hub._start_turn.assert_not_called()
    assert conn.sent[-1].payload["code"] == "unsupported_card_action"
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
async def test_legacy_dismiss_and_more_hint_and_prompt_remain_compatible() -> None:
    hub, router, registry, conn = _hub()
    hub._start_turn = AsyncMock()
    hub._register_card_actions("card-1", ["dismiss", "more_hint", "ask"])
    hub._card_action_prompts["card-1"] = {"ask": "Explain this"}

    await hub._handle_action(
        conn, make_envelope("body", "input.action", {}),
        InputActionPayload(action="dismiss", card_id="card-1"),
    )
    assert conn.sent == []

    for expected_calls, (action, expected) in enumerate(
        (("more_hint", "第 2 级提示"), ("ask", "Explain this")), start=1
    ):
        conn.sent.clear()
        await hub._handle_action(
            conn, make_envelope("body", "input.action", {}, turn_id=f"turn-{action}"),
            InputActionPayload(action=action, card_id="card-1", thread_id="thread-1"),
        )
        assert hub._start_turn.await_count == expected_calls
        assert expected in hub._start_turn.await_args.args[2]
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
async def test_unmounted_plugin_capability_is_revoked() -> None:
    hub, router, registry, conn = _hub()
    calls = []
    dispose = registry.register("demo", "run", lambda invocation: calls.append(invocation))
    action = registry.issue(
        card_id="card-1", thread_id="thread-1", plugin_id="demo", action_id="run"
    )
    dispose()
    dispose()  # idempotent
    hub._register_card_actions("card-1", ["run"])

    await hub._handle_action(conn, make_envelope("body", "input.action", {}), _payload(action))

    assert calls == []
    assert conn.sent[-1].payload["code"] == "invalid_capability"
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
async def test_tool_result_card_intent_shape_gets_fresh_server_capability() -> None:
    hub, router, registry, conn = _hub()
    registry.register("demo", "run", lambda invocation: None)
    # ToolResult.card_intent is the transport-neutral input consumed by the
    # emission adapter. Prove the exact payload shape receives a fresh token.
    tool_result = ToolResult(
        ok=True,
        output="card",
        card_intent={
            "card_id": "card-1",
            "card_type": "plugin",
            "title": "Demo",
            "content_markdown": "Run it",
            "props": {"plugin_id": "demo"},
            "actions": [{"id": "run", "label": "Run", "handler": "plugin_action", "action_id": "run"}],
        },
    )
    envelope = make_envelope("brain", "output.card", tool_result.card_intent, turn_id="turn-card")
    await hub._send_with_mirrors(conn, envelope)

    issued = conn.sent[-1].payload["actions"][0]
    assert issued["capability_token"]
    assert issued["plugin_id"] == "demo"
    invocation = registry.consume(
        issued["capability_token"], card_id="card-1", thread_id="thread-1", action_id="run"
    )
    assert invocation.action_id == "run"
    assert router.profile_calls == router.stream_calls == 0


def test_registry_rejects_duplicate_registration_and_blocked_issue() -> None:
    registry = CardActionRegistry()
    registry.register("demo", "run", lambda invocation: None)
    with pytest.raises(ValueError, match="already registered"):
        registry.register("demo", "run", lambda invocation: None)
    registry.register("demo", "blocked", lambda invocation: None, risk="blocked")
    with pytest.raises(CardActionCapabilityError, match="策略"):
        registry.issue(
            card_id="card-1", thread_id="thread-1", plugin_id="demo", action_id="blocked"
        )


def test_protocol_token_is_additive_and_requires_plugin_handler() -> None:
    legacy = CardAction(id="dismiss", label="Dismiss", kind="dismiss")
    assert legacy.capability_token is None
    action = CardAction(
        id="run", label="Run", handler="plugin_action", capability_token="opaque",
        card_id="card-1", thread_id="thread-1", plugin_id="demo", action_id="run",
        expires_at=2_000_000_000_000,
    )
    assert CardAction.model_validate_json(action.model_dump_json()) == action
    with pytest.raises(ValueError):
        CardAction(id="run", label="Run", capability_token="opaque")
