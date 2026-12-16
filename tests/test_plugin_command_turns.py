from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.hub import Hub
from brain.hub.builtin_commands import register_builtin_commands
from brain.llm_router import LLMRouter
from brain.memory.models import MessageRecord, SessionRecord


class FakeConn:
    def __init__(self) -> None:
        self.client_id = "body-test"
        self.client_type = "test"
        self.role = "body"
        self.session_id = "legacy-session"
        self.active_turn_id = None
        self.active_thread_id = None
        self.active_task = None
        self.capabilities = SimpleNamespace(mirror_turns=True)
        self.sent = []

    async def send_envelope(self, envelope) -> None:
        self.sent.append(envelope)


class NoProviderRouter(LLMRouter):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.profile_calls = 0
        self.stream_calls = 0

    def get_profile(self, profile_name: str | None = None):
        self.profile_calls += 1
        raise AssertionError("command path must not resolve a provider")

    async def stream_chat(self, *args, **kwargs):
        self.stream_calls += 1
        raise AssertionError("command path must not call an LLM")
        yield ""


class FakeKernel:
    def __init__(self, commands: dict[str, Any] | None = None) -> None:
        self.commands = commands or {}
        self.core = {}
        self.executions = []

    def register_core_command(self, name, handler) -> None:
        self.core[name] = handler

    def resolve_command(self, text: str):
        stripped = text.strip()
        name = stripped[1:].split(" ", 1)[0] if stripped.startswith("/") else ""
        handler = self.commands.get(name)
        if handler is None:
            return None
        return SimpleNamespace(name=name, handler=handler, arguments=tuple(stripped.partition(" ")[2].split()))

    async def execute_command(self, resolved, arguments, context):
        self.executions.append((resolved, arguments, context))
        result = self.core.get(resolved) if isinstance(resolved, str) else None
        if result is None:
            result = resolved.handler
        value = result(arguments, context)
        return await value if hasattr(value, "__await__") else value

    def list_plugins(self):
        return [{"id": "demo", "version": "1.0.0", "status": "active"}]


class FakeMemory:
    def __init__(self) -> None:
        self.session = SessionRecord(
            session_id="resolved-thread",
            started_at=1.0,
            updated_at=1.0,
            title="thread",
        )
        self.messages: list[MessageRecord] = []
        self.next_id = 1
        self.compactions = []

    async def get_or_create_session(self, session_id, *, title="", reactivate=True):
        return self.session

    async def get_session(self, session_id):
        return self.session if session_id == self.session.session_id else None

    async def get_messages(self, session_id, *, after_msg_id=0, limit=50, oldest_first=False):
        return [m for m in self.messages if m.msg_id > after_msg_id][-limit:]

    async def append_message(self, **kwargs):
        record = MessageRecord(msg_id=self.next_id, **kwargs)
        self.next_id += 1
        self.messages.append(record)
        return record

    async def compact_session(self, session_id, *, rolling_summary, compacted_up_to_msg_id):
        self.compactions.append((session_id, rolling_summary, compacted_up_to_msg_id))
        self.session.rolling_summary = rolling_summary
        self.session.compacted_up_to_msg_id = compacted_up_to_msg_id


def _hub(memory=None, kernel=None) -> tuple[Hub, NoProviderRouter]:
    config = AppConfig(
        default_profile="mock",
        profiles={"mock": ProfileConfig(name="mock", label="Mock", provider="mock", model="mock-v1")},
    )
    config.audio.enabled = False
    router = NoProviderRouter(config)
    hub = Hub(llm_router=router, config=config, memory_backend=memory, plugin_kernel=kernel)
    return hub, router


async def _run_command(hub: Hub, conn: FakeConn, text: str, turn_id: str = "turn-command") -> None:
    await hub._start_turn(conn, turn_id, text, thread_id="requested-thread")
    await asyncio.wait_for(conn.active_task, timeout=2)


@pytest.mark.asyncio
async def test_registered_command_is_zero_token_thread_aware_and_exactly_once() -> None:
    memory = FakeMemory()
    kernel = FakeKernel({"ping": lambda args, ctx: {"text": f"pong {' '.join(args)} {ctx['thread_id']}"}})
    hub, router = _hub(memory, kernel)
    conn = FakeConn()
    mirror = FakeConn()
    mirror.client_id = "mirror"
    hub.clients = {conn.client_id: conn, mirror.client_id: mirror}

    await _run_command(hub, conn, "/ping hello")

    assert router.profile_calls == router.stream_calls == 0
    assert kernel.executions[0][1] == ("hello",)
    assert kernel.executions[0][2]["thread_id"] == "resolved-thread"
    for target in (conn, mirror):
        types = [event.type for event in target.sent]
        assert types.count("output.text_delta") == 2  # one answer + one terminal marker
        assert types.count("output.turn_start") == 1
        assert types.count("output.turn_end") == 1
        assert target.sent[-2].payload["thread_id"] == "resolved-thread"
    assert [m.role for m in memory.messages] == ["user", "assistant"]
    assert memory.messages[-1].content == "pong hello resolved-thread"


@pytest.mark.asyncio
async def test_plugins_without_provider_emits_one_card_and_one_text() -> None:
    hub, router = _hub(FakeMemory(), FakeKernel())
    conn = FakeConn()

    await _run_command(hub, conn, "/plugins", "turn-plugins")

    assert router.profile_calls == router.stream_calls == 0
    types = [event.type for event in conn.sent]
    assert types.count("output.card") == 1
    assert types.count("output.text_delta") == 2
    assert types.count("output.turn_end") == 1
    card = next(event.payload for event in conn.sent if event.type == "output.card")
    assert card["card_type"] == "plugin_list"
    assert "demo" in card["content_markdown"]


@pytest.mark.asyncio
async def test_unknown_slash_falls_back_to_model_profile_resolution() -> None:
    kernel = FakeKernel()
    hub, router = _hub(FakeMemory(), kernel)
    conn = FakeConn()

    await _run_command(hub, conn, "/domain-skill", "turn-unknown")

    assert router.profile_calls == 1
    assert router.stream_calls == 0
    assert kernel.executions == []
    assert [event.type for event in conn.sent].count("output.turn_end") == 1


@pytest.mark.asyncio
async def test_command_error_and_cancellation_each_end_exactly_once() -> None:
    async def slow(args, ctx):
        await ctx["cancel_event"].wait()
        return {"text": "unreachable"}

    hub, router = _hub(FakeMemory(), FakeKernel({"slow": slow}))
    conn = FakeConn()
    await hub._start_turn(conn, "turn-cancel", "/slow", thread_id="requested-thread")
    await asyncio.sleep(0)
    await hub._cancel_active_turn(conn, notify=True)
    await asyncio.sleep(0)

    assert router.profile_calls == router.stream_calls == 0
    assert [event.type for event in conn.sent].count("output.turn_end") == 1
    assert conn.sent[-2].payload["finish_reason"] == "cancelled"
    assert conn.sent[-2].payload["thread_id"] == "resolved-thread"


@pytest.mark.asyncio
async def test_start_turn_reserves_active_turn_before_first_await() -> None:
    class PausingHub(Hub):
        async def _cancel_turn_task(self, conn, **kwargs):
            assert conn.active_turn_id == "new-turn"
            raise asyncio.CancelledError

    config = AppConfig()
    config.audio.enabled = False
    hub = PausingHub(llm_router=NoProviderRouter(config), config=config)
    conn = FakeConn()
    with pytest.raises(asyncio.CancelledError):
        await hub._start_turn(conn, "new-turn", "/plugins")
    assert conn.active_turn_id == "new-turn"
    assert "new-turn" in hub._turn_finalizers


@pytest.mark.asyncio
async def test_command_persists_trace_and_is_idempotent(monkeypatch) -> None:
    import brain.hub.turn_finalizer as module

    finished = []
    monkeypatch.setattr(module, "finish_trace_span", lambda config, handle, **kwargs: finished.append((handle, kwargs)))
    memory = FakeMemory()
    hub, _ = _hub(memory, FakeKernel())
    conn = FakeConn()
    await _run_command(hub, conn, "/plugins", "turn-trace")
    assert len(finished) == 1
    assert finished[0][1]["outcome"] == "ok"


@pytest.mark.asyncio
async def test_card_only_command_persists_card_body_without_text_event() -> None:
    from protocol.models import OutputCardPayload

    card = OutputCardPayload(
        card_id="only-card",
        card_type="markdown",
        title="Card only",
        content_markdown="card body for history",
    )
    memory = FakeMemory()
    hub, router = _hub(memory, FakeKernel({"card": lambda args, ctx: {"card": card}}))
    conn = FakeConn()

    await _run_command(hub, conn, "/card", "turn-card-only")

    assert router.profile_calls == router.stream_calls == 0
    assert "output.text_delta" not in [event.type for event in conn.sent]
    assert memory.messages[-1].content == "card body for history"
    assert memory.messages[-1].cards[0]["card_id"] == "only-card"


@pytest.mark.asyncio
async def test_builtin_kernel_registration_uses_kernel_signature() -> None:
    class AsyncListKernel(FakeKernel):
        async def list_plugins(self):
            return [{"id": "async-demo", "version": "2.0.0"}]

    kernel = AsyncListKernel()
    register_builtin_commands(kernel)
    hub, router = _hub(FakeMemory(), kernel)
    result = await kernel.core["plugins"](SimpleNamespace(name="plugins"), (), {"hub": hub, "turn_id": "t"})
    assert "async-demo" in result["card"]["content_markdown"]
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
async def test_command_exception_emits_one_error_and_one_turn_end() -> None:
    async def broken(args, ctx):
        raise RuntimeError("secret command failure")

    memory = FakeMemory()
    hub, router = _hub(memory, FakeKernel({"broken": broken}))
    conn = FakeConn()
    await _run_command(hub, conn, "/broken", "turn-error")

    types = [event.type for event in conn.sent]
    assert types.count("system.error") == 1
    assert types.count("output.turn_end") == 1
    assert conn.sent[-2].payload["finish_reason"] == "error"
    assert "secret command failure" not in str(conn.sent[-2].payload)
    assert memory.messages == []
    assert router.profile_calls == router.stream_calls == 0


@pytest.mark.asyncio
async def test_command_turn_end_precedes_history_persistence() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowMemory(FakeMemory):
        async def append_message(self, **kwargs):
            started.set()
            await release.wait()
            return await super().append_message(**kwargs)

    memory = SlowMemory()
    hub, _ = _hub(memory, FakeKernel())
    conn = FakeConn()
    await hub._start_turn(conn, "turn-shield", "/plugins", thread_id="requested-thread")
    await asyncio.wait_for(started.wait(), timeout=2)
    assert any(event.type == "output.turn_end" for event in conn.sent)
    release.set()
    await asyncio.wait_for(conn.active_task, timeout=2)
    assert len(memory.messages) == 2


@pytest.mark.asyncio
async def test_normal_turn_without_backend_still_persists_in_memory_history() -> None:
    config = AppConfig(
        default_profile="mock",
        profiles={"mock": ProfileConfig(name="mock", label="Mock", provider="mock", model="mock-v1")},
    )
    config.audio.enabled = False
    hub = Hub(llm_router=LLMRouter(config), config=config)
    conn = FakeConn()
    await hub._start_turn(conn, "normal-memory", "hello", thread_id="thread-memory")
    await asyncio.wait_for(conn.active_task, timeout=3)

    history = hub.memory_store.get_messages("body-test:thread-memory")
    assert [message["role"] for message in history] == ["user", "assistant"]
    assert history[0]["content"] == "hello"
    assert history[1]["content"]


@pytest.mark.asyncio
async def test_concurrent_starts_leave_last_reserved_task_active() -> None:
    async def slow(args, ctx):
        await ctx["cancel_event"].wait()
        return {"text": "unreachable"}

    hub, router = _hub(FakeMemory(), FakeKernel({"slow": slow}))
    conn = FakeConn()
    old_task = asyncio.create_task(asyncio.Event().wait())
    conn.active_task = old_task
    conn.active_turn_id = "old-turn"
    hub._turn_task_ids[id(old_task)] = "old-turn"

    await asyncio.gather(
        hub._start_turn(conn, "first", "/slow", thread_id="requested-thread"),
        hub._start_turn(conn, "second", "/plugins", thread_id="requested-thread"),
    )
    await asyncio.wait_for(conn.active_task, timeout=2)

    ends = [event for event in conn.sent if event.type == "output.turn_end"]
    assert [event.payload["finish_reason"] for event in ends].count("cancelled") == 2
    assert [event.payload["finish_reason"] for event in ends].count("completed") == 1
    assert conn.active_turn_id is None
    assert conn.active_task is None
    assert router.profile_calls == router.stream_calls == 0


def test_builtin_command_payloads_include_plugins_chinese_description() -> None:
    from brain.hub.builtin_commands import (
        extract_unknown_slash_command,
        list_builtin_command_payloads,
    )
    from brain.plugins.command_registry import PluginCommandRegistry

    payloads = {item["name"]: item for item in list_builtin_command_payloads()}
    assert payloads["plugins"]["description"] == "查看已安装插件"
    assert payloads["plugins"]["core"] is True
    assert payloads["compact"]["core"] is True

    kernel = SimpleNamespace(commands=PluginCommandRegistry())
    register_builtin_commands(kernel)
    registered = {cmd.name: cmd for cmd in kernel.commands.list_commands()}
    assert registered["plugins"].spec.description == "查看已安装插件"
    assert registered["plugins"].core is True

    assert extract_unknown_slash_command("/nonexistent arg") == "nonexistent"
    assert extract_unknown_slash_command("/Users/alice/report.xlsx") is None


def test_task_live_payloads_carry_verification_status_and_issues() -> None:
    from protocol.models import TaskStateChangedPayload, TaskStatusPayload

    status_payload = TaskStatusPayload(
        task_id="t-1",
        status="completed",
        verification_status="passed",
        verification_issues=[],
    )
    state_payload = TaskStateChangedPayload(
        task_id="t-2",
        status="failed",
        verification_status="failed",
        verification_issues=["请补充三月销售额"],
    )
    assert status_payload.model_dump()["verification_status"] == "passed"
    assert state_payload.model_dump()["verification_status"] == "failed"
    assert state_payload.model_dump()["verification_issues"] == ["请补充三月销售额"]


def test_plugin_patch_preserves_approved_permissions_across_reload(tmp_path) -> None:
    import asyncio
    from brain.plugins.patch_store import PluginPatchStore

    store = PluginPatchStore(tmp_path / "plugins.json")
    perms = {
        "allow_network": False,
        "allowed_domains": [],
        "readable_paths": ["$WORKSPACE/reports"],
        "writable_paths": [],
        "host_capabilities": [],
    }
    asyncio.run(
        store.update(
            "demo_plugin",
            expected_revision=0,
            enabled=True,
            approved_permissions=perms,
        )
    )
    reloaded = PluginPatchStore(tmp_path / "plugins.json").load()
    assert reloaded.plugins["demo_plugin"].approved_permissions == perms


def test_extract_task_verification_reads_nested_worker_checkpoint() -> None:
    from brain.task_runner import extract_task_verification

    rec = SimpleNamespace(
        status="failed",
        current_step="执行结束",
        error_message="",
        watchdog_state={},
        checkpoint={
            "verification": {
                "status": "failed",
                "issues": ["请补充三月销售额"],
            }
        },
    )
    ver_status, ver_issues = extract_task_verification(rec)
    assert ver_status == "failed"
    assert ver_issues == ["请补充三月销售额"]
