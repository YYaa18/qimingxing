from __future__ import annotations

import stat
from pathlib import Path
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.hub.core import Hub
from brain.llm_router import LLMCompletionResult, LLMRouter, ToolCallRequest
from brain.tools import Tool, ToolExecutionContext, ToolExecutor, ToolRegistry, ToolResult
from brain.tools.observation_store import ObservationStore


def _config() -> AppConfig:
    return AppConfig(
        default_profile="mock",
        profiles={
            "mock": ProfileConfig(name="mock", label="Mock", provider="mock", model="m")
        },
    )


class _ScriptedRouter(LLMRouter):
    def __init__(self, config: AppConfig, tool_name: str) -> None:
        super().__init__(config)
        self.tool_name = tool_name
        self.recorded_messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(self, messages, tools, **kwargs):
        self.recorded_messages.append([dict(message) for message in messages])
        if len(self.recorded_messages) == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="call-1", name=self.tool_name, arguments_json="{}")
                ],
            )
        return LLMCompletionResult(content="done")


class _StructuredTool(Tool):
    name = "plugin_structured"
    description = "Return a large structured result"
    default_risk = "safe"
    concurrency_safe = True
    parameters_schema = {"type": "object", "properties": {}}

    def __init__(self, output: str) -> None:
        self.output = output

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        return ToolResult(
            ok=True,
            output=self.output,
            summary="structured result",
            structured_value={"rows": [{"id": 1}, {"id": 2}]},
            card_intent={"type": "output.card", "card_id": "card-1"},
        )


class _Allow:
    decision = "allow"


class _Accept:
    additional_contexts = ()


class _Block:
    feedback = "blocked by post_execute"
    pitfall_code = "TEST_POST_BLOCK"


class _Bus:
    def __init__(self) -> None:
        self.post: Any = _Accept()
        self.observed: List[ToolResult] = []

    async def pre_execute(self, tool_name, frozen_args, risk_level, exec_meta, *, scope=None):
        return _Allow()

    async def guard(self, tool_name, frozen_args, exec_meta, *, scope=None):
        return None

    async def post_execute(self, tool_name, frozen_args, tool_result, exec_meta, *, scope=None):
        return self.post

    def observe_result(self, trace_step, tool_result, *, scope=None):
        self.observed.append(tool_result)

    def drain_result_observations(self, max_items=None):
        return None


def _large_output() -> str:
    return (
        "HEAD-UNIQUE\n"
        + ("head filler line\n" * 50)
        + ("MIDDLE-OMITTED filler line with enough text\n" * 700)
        + ("tail filler line\n" * 50)
        + "TAIL-UNIQUE"
    )


def test_token_threshold_and_explicit_character_threshold(tmp_path: Path) -> None:
    token_store = ObservationStore(root_dir=tmp_path / "tokens", threshold_tokens=4000)
    assert not token_store.should_externalize("shell_exec", "x" * 11428)
    assert token_store.should_externalize("shell_exec", "x" * 11429)

    legacy_store = ObservationStore(root_dir=tmp_path / "legacy", threshold_chars=300)
    assert not legacy_store.should_externalize("shell_exec", "x" * 300)
    assert legacy_store.should_externalize("shell_exec", "x" * 301)


def test_foreground_store_cache_is_bounded_lazy_and_reuses_recent_sessions(tmp_path: Path) -> None:
    config = _config()
    hub = object.__new__(Hub)
    hub.observation_root = tmp_path / "sessions"
    hub._observation_store_cache_limit = 2

    first_ctx = ToolExecutionContext(turn_id="turn-1", session_id="session-1", config=config)
    second_ctx = ToolExecutionContext(turn_id="turn-2", session_id="session-2", config=config)
    third_ctx = ToolExecutionContext(turn_id="turn-3", session_id="session-3", config=config)
    first = hub._observation_store_for_context(first_ctx)
    second = hub._observation_store_for_context(second_ctx)

    assert hub._observation_store_for_context(first_ctx) is first
    third = hub._observation_store_for_context(third_ctx)
    assert list(hub._observation_stores) == ["session-1", "session-3"]
    assert len(hub._observation_stores) == 2
    assert not first.root_dir.exists()
    assert not second.root_dir.exists()
    assert not third.root_dir.exists()

    # Eviction only drops the cache's strong reference. An active turn holding
    # the store can still spill safely without affecting the bounded cache.
    second.store("shell_exec", "still usable")
    assert second.root_dir.exists()
    assert list(hub._observation_stores) == ["session-1", "session-3"]


def test_foreground_stores_do_not_leak_observations_across_sessions(tmp_path: Path) -> None:
    config = _config()
    hub = object.__new__(Hub)
    hub.observation_root = tmp_path / "sessions"
    first_ctx = ToolExecutionContext(turn_id="turn-1", session_id="session-1", config=config)
    second_ctx = ToolExecutionContext(turn_id="turn-2", session_id="session-2", config=config)

    first = hub._observation_store_for_context(first_ctx)
    first_ref = first.store("shell_exec", "first-session-only")
    second = hub._observation_store_for_context(second_ctx)

    with pytest.raises(KeyError):
        second.get_ref(first_ref.obs_id)
    assert second.list_refs() == []
    assert not second.root_dir.exists()

    second_ref = second.store("shell_exec", "second-session-only")
    assert second_ref.obs_id == first_ref.obs_id == "obs_001"
    assert first_ref.file_path != second_ref.file_path
    assert first_ref.file_path.read_text(encoding="utf-8") == "first-session-only"
    assert second_ref.file_path.read_text(encoding="utf-8") == "second-session-only"


def test_store_redacts_before_persistence_and_recovers_ids_and_permissions(tmp_path: Path) -> None:
    config = _config()
    config._secrets.append("configured-super-secret")
    root = tmp_path / "observations"
    store = ObservationStore(root_dir=root, redactor=config.redact_secrets)

    first = store.store("shell_exec", "prefix configured-super-secret suffix")
    persisted = first.file_path.read_text(encoding="utf-8")
    assert "configured-super-secret" not in persisted
    assert "***REDACTED***" in persisted
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(first.file_path.stat().st_mode) == 0o600
    assert not list(root.glob(".*-*"))

    resumed = ObservationStore(root_dir=root, redactor=config.redact_secrets)
    second = resumed.store("shell_exec", "second output")
    assert first.obs_id == "obs_001"
    assert second.obs_id == "obs_002"
    assert resumed.get_ref(first.obs_id).file_path == first.file_path


def test_store_bounds_memory_indexes_without_deleting_evidence_or_reusing_ids(tmp_path: Path) -> None:
    store = ObservationStore(root_dir=tmp_path / "observations")
    store._ref_cache_limit = 2
    store._content_hash_cache_limit = 2
    outputs = [("x" * 1200) + str(index) for index in range(3)]

    refs = [store.store("shell_exec", output) for output in outputs]
    assert [ref.obs_id for ref in refs] == ["obs_001", "obs_002", "obs_003"]
    assert list(store._refs) == ["obs_002", "obs_003"]
    assert len(store._content_hashes) == 2
    assert all(ref.file_path.exists() for ref in refs)

    # Reloading an evicted ref is disk-backed and participates in the same LRU.
    reloaded = store.get_ref("obs_001")
    assert reloaded.file_path.read_text(encoding="utf-8") == outputs[0]
    assert list(store._refs) == ["obs_003", "obs_001"]
    assert store.find_duplicate("shell_exec", outputs[2]).obs_id == "obs_003"

    fourth = store.store("shell_exec", "y" * 1200)
    assert fourth.obs_id == "obs_004"
    assert len(store._refs) <= 2
    assert len(store._content_hashes) <= 2
    assert all(ref.file_path.exists() for ref in refs)


def test_stub_preserves_head_and_tail_without_middle(tmp_path: Path) -> None:
    store = ObservationStore(root_dir=tmp_path / "observations")
    output = "HEAD-UNIQUE\n" + ("head filler line\n" * 50) + ("middle-only-content\n" * 700) + ("tail filler line\n" * 50) + "TAIL-UNIQUE"
    ref = store.store("doc_inspect", output)
    stub = store.format_stub(ref, output)

    assert ref.obs_id in stub
    assert "HEAD-UNIQUE" in stub
    assert "TAIL-UNIQUE" in stub
    assert "middle-only-content" not in stub
    assert "observation_read" in stub


@pytest.mark.asyncio
async def test_foreground_factory_and_worker_store_have_identical_spill_behavior(tmp_path: Path) -> None:
    config = _config()
    output = _large_output()
    foreground_bus = _Bus()
    foreground_router = _ScriptedRouter(config, "plugin_structured")
    foreground_ctx = ToolExecutionContext(
        turn_id="turn-1", session_id="session-1", config=config, llm_router=foreground_router
    )

    hub = object.__new__(Hub)
    hub.observation_root = tmp_path / "sessions"
    foreground_executor = ToolExecutor(
        foreground_router,
        observation_store_factory=hub._observation_store_for_context,
        hook_bus=foreground_bus,
    )
    foreground_result = await foreground_executor.run(
        messages=[{"role": "user", "content": "run"}],
        registry=ToolRegistry([_StructuredTool(output)]),
        ctx=foreground_ctx,
    )

    worker_store = ObservationStore(
        root_dir=tmp_path / "artifacts" / "task-1" / "observations",
        redactor=config.redact_secrets,
    )
    worker_bus = _Bus()
    worker_router = _ScriptedRouter(config, "plugin_structured")
    worker_ctx = ToolExecutionContext(
        turn_id="task-1", session_id="session-1", config=config, llm_router=worker_router
    )
    worker_result = await ToolExecutor(
        worker_router, observation_store=worker_store, hook_bus=worker_bus
    ).run(
        messages=[{"role": "user", "content": "run"}],
        registry=ToolRegistry([_StructuredTool(output)]),
        ctx=worker_ctx,
    )

    foreground_tool_message = foreground_router.recorded_messages[1][-1]["content"]
    worker_tool_message = worker_router.recorded_messages[1][-1]["content"]
    assert foreground_result.final_text == worker_result.final_text == "done"
    assert "obs_001" in foreground_tool_message
    assert "obs_001" in worker_tool_message
    assert "HEAD-UNIQUE" in foreground_tool_message and "TAIL-UNIQUE" in foreground_tool_message
    assert "MIDDLE-OMITTED" not in foreground_tool_message
    assert foreground_tool_message == worker_tool_message
    assert foreground_ctx.observation_store is not None
    assert foreground_ctx.observation_store.root_dir == tmp_path / "sessions" / "session-1"
    assert stat.S_IMODE(foreground_ctx.observation_store.root_dir.stat().st_mode) == 0o700
    next_turn_ctx = ToolExecutionContext(
        turn_id="turn-2", session_id="session-1", config=config
    )
    assert hub._observation_store_for_context(next_turn_ctx) is foreground_ctx.observation_store

    # Spill changes only the model-facing tool message. Hook/card consumers keep
    # the complete ToolResult, including plugin structured extensions.
    for bus in (foreground_bus, worker_bus):
        assert len(bus.observed) == 1
        assert bus.observed[0].output == output
        assert bus.observed[0].structured_value == {"rows": [{"id": 1}, {"id": 2}]}
        assert bus.observed[0].card_intent == {"type": "output.card", "card_id": "card-1"}


@pytest.mark.asyncio
async def test_post_execute_blocked_result_is_never_spilled(tmp_path: Path) -> None:
    config = _config()
    store = ObservationStore(root_dir=tmp_path / "observations", redactor=config.redact_secrets)
    bus = _Bus()
    bus.post = _Block()
    router = _ScriptedRouter(config, "plugin_structured")
    ctx = ToolExecutionContext(turn_id="turn-1", session_id="session-1", config=config, llm_router=router)

    result = await ToolExecutor(router, observation_store=store, hook_bus=bus).run(
        messages=[{"role": "user", "content": "run"}],
        registry=ToolRegistry([_StructuredTool(_large_output())]),
        ctx=ctx,
    )

    assert result.trace_steps[0].status == "blocked"
    assert bus.observed[0].status == "blocked"
    assert store.list_refs() == []
    assert list(store.root_dir.glob("obs_*.txt")) == []
