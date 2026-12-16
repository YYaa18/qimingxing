from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError

import pytest

from brain.plugins.hook_bus import (
    ErrorRecoveryHint,
    GuardDenial,
    HookRegistrationError,
    PluginHookBus,
    PostToolAccept,
    PostToolBlock,
    PreStepEnter,
    PreStepReject,
    PreToolAllow,
    PreToolAsk,
    PreToolCancel,
    PreToolDeny,
    SteerRequest,
)
from brain.plugins.scope import ScopedPluginView


def scope(plugin_id: str = "alpha", *, tier: str = "in_process_trusted", hooks: tuple[str, ...] | None = None, status: str = "active") -> ScopedPluginView:
    return ScopedPluginView.freeze(
        plugin_id=plugin_id,
        generation_hash=(plugin_id.encode().hex() * 64)[:64],
        config_epoch=1,
        trust_tier=tier,
        status=status,
        hook_points=hooks,
    )


def args() -> dict:
    return {"path": "/workspace/file", "nested": {"items": [1, 2]}}


async def test_pre_step_orders_by_priority_then_plugin_id_and_appends_bounded_l3() -> None:
    bus = PluginHookBus()
    calls: list[str] = []

    def handler(name: str, text: str):
        def run(ctx, user_text, surfaces):
            calls.append(name)
            assert ctx["step"] == 1
            assert surfaces == ("chat",)
            return PreStepEnter((text,))
        return run

    bus.register(scope("zeta"), "turn/pre_step", handler("zeta", "last"), priority=10)
    bus.register(scope("beta"), "turn/pre_step", handler("beta", "first"), priority=10)
    bus.register(scope("alpha"), "turn/pre_step", handler("alpha", "earlier"), priority=1)
    result = await bus.pre_step({"step": 1}, "hello", ("chat",))
    assert calls == ["alpha", "beta", "zeta"]
    assert result == PreStepEnter(("earlier", "first", "last"))


async def test_pre_step_reject_is_terminal_and_never_modifies_l0_or_l1() -> None:
    bus = PluginHookBus()
    original = {"system": "unchanged", "step": 1}
    called = False

    def reject(ctx, user_text, surfaces):
        assert ctx["system"] == "unchanged"
        return PreStepReject("not now")

    def later(ctx, user_text, surfaces):
        nonlocal called
        called = True
        return PreStepEnter(("unexpected",))

    bus.register(scope(), "turn/pre_step", reject)
    bus.register(scope("later"), "turn/pre_step", later)
    result = await bus.pre_step(original, "hello", ())
    assert result == PreStepReject("not now")
    assert called is False
    assert original == {"system": "unchanged", "step": 1}


@pytest.mark.parametrize("result", [PreToolAsk("approve?"), PreToolDeny("no", "policy"), PreToolCancel()])
async def test_pre_execute_typed_terminal_results_stop_the_waterfall(result: object) -> None:
    bus = PluginHookBus()
    called = False

    def later(*hook_args):
        nonlocal called
        called = True
        return PreToolAllow()

    bus.register(scope(), "tools/pre_execute", lambda *_: result)
    bus.register(scope("later"), "tools/pre_execute", later)
    assert await bus.pre_execute("read_file", args(), "safe", {"digest": "abc"}) is result
    assert called is False


async def test_pre_execute_freezes_arguments_and_tool_filters_apply() -> None:
    bus = PluginHookBus()
    seen = []
    bus.register(scope(), "tools/pre_execute", lambda *_: PreToolAllow(), filter_tools=("read_file",))
    bus.register(scope("other"), "tools/pre_execute", lambda *_: seen.append("other") or PreToolAllow())

    def inspect_args(name, frozen, risk, meta):
        seen.append(frozen)
        with pytest.raises(TypeError):
            frozen["nested"]["items"] = (3,)  # type: ignore[index]
        return PreToolAllow()

    bus.register(scope("inspector"), "tools/pre_execute", inspect_args)
    original = args()
    assert await bus.pre_execute("read_file", original, "safe", {}) == PreToolAllow()
    original["nested"]["items"].append(3)
    assert seen[0]["nested"]["items"] == (1, 2)
    assert await bus.pre_execute("write_file", args(), "confirm", {}) == PreToolAllow()
    assert seen[1] == "other"


async def test_security_timeout_and_exception_fail_closed_without_degrading_security_hooks() -> None:
    bus = PluginHookBus(default_timeout_ms=10)

    async def slow(*_):
        await asyncio.sleep(1)

    def broken(*_):
        raise RuntimeError("boom")

    bus.register(scope(), "tools/pre_execute", slow)
    denied = await bus.pre_execute("read_file", args(), "safe", {})
    assert isinstance(denied, PreToolDeny)
    assert denied.pitfall_code == "plugin_hook_fail_closed"
    bus.register(scope("guard"), "tools/guard", broken)
    guard = await bus.guard("read_file", args(), {})
    assert isinstance(guard, GuardDenial)
    assert guard.pitfall_code == "plugin_hook_fail_closed"
    for _ in range(3):
        assert isinstance(await bus.guard("read_file", args(), {}), GuardDenial)
    assert bus.is_degraded("guard") is False


async def test_sync_security_handler_timeout_is_bounded() -> None:
    bus = PluginHookBus(default_timeout_ms=10)

    def slow(*_):
        import time
        time.sleep(0.2)
        return PreToolAllow()

    bus.register(scope(), "tools/pre_execute", slow)
    started = asyncio.get_running_loop().time()
    result = await bus.pre_execute("read_file", args(), "safe", {})
    assert isinstance(result, PreToolDeny)
    assert asyncio.get_running_loop().time() - started < 0.15


@pytest.mark.parametrize("malformed", [None, True, "allow", {"decision": "allow"}, PreStepEnter(("wrong hook",))])
async def test_malformed_security_results_fail_closed(malformed: object) -> None:
    bus = PluginHookBus()
    bus.register(scope(), "tools/pre_execute", lambda *_: malformed)
    result = await bus.pre_execute("read_file", args(), "safe", {})
    assert isinstance(result, PreToolDeny)
    assert result.pitfall_code == "plugin_hook_fail_closed"


async def test_guard_is_monotonic_and_has_no_allow_branch() -> None:
    bus = PluginHookBus()
    calls = []

    def deny(*_):
        calls.append("deny")
        return GuardDenial("blocked", "danger")

    def allow(*_):
        calls.append("allow")
        return PreToolAllow()

    bus.register(scope(), "tools/guard", deny)
    bus.register(scope("later"), "tools/guard", allow)
    result = await bus.guard("read_file", args(), {})
    assert result == GuardDenial("blocked", "danger")
    assert calls == ["deny"]


@pytest.mark.parametrize("bad", [PreToolAllow(), True, "deny"])
async def test_malformed_guard_results_fail_closed(bad: object) -> None:
    bus = PluginHookBus()
    bus.register(scope(), "tools/guard", lambda *_: bad)
    assert isinstance(await bus.guard("read_file", args(), {}), GuardDenial)


async def test_nonsecurity_failures_isolate_and_three_consecutive_failures_degrade_only_nonsecurity() -> None:
    bus = PluginHookBus()
    calls = []

    def broken(*_):
        raise ValueError("broken")

    bus.register(scope("broken"), "turn/pre_step", broken)
    bus.register(scope("good"), "turn/pre_step", lambda *_: calls.append("good") or PreStepEnter(("ok",)))
    bus.register(scope("broken"), "tools/pre_execute", lambda *_: PreToolAllow())
    bus.register(scope("broken"), "tools/guard", lambda *_: None)
    for _ in range(2):
        assert await bus.pre_step({}, "hello", ()) == PreStepEnter(("ok",))
        assert bus.is_degraded("broken") is False
    assert await bus.pre_step({}, "hello", ()) == PreStepEnter(("ok",))
    assert bus.is_degraded("broken") is True
    assert await bus.pre_step({}, "hello", ()) == PreStepEnter(("ok",))
    assert calls == ["good", "good", "good", "good"]
    assert await bus.pre_execute("read_file", args(), "safe", {}) == PreToolAllow()
    assert await bus.guard("read_file", args(), {}) is None


async def test_success_and_explicit_recovery_reset_nonsecurity_failure_streak() -> None:
    bus = PluginHookBus()
    fail = True

    def sometimes(*_):
        if fail:
            raise RuntimeError("once")
        return PreStepEnter(("ok",))

    bus.register(scope(), "turn/pre_step", sometimes)
    await bus.pre_step({}, "hello", ())
    fail = False
    await bus.pre_step({}, "hello", ())
    fail = True
    await bus.pre_step({}, "hello", ())
    assert bus.is_degraded("demo") is False
    bus.degrade("demo")
    assert bus.is_degraded("demo") is True
    assert await bus.pre_step({}, "hello", ()) == PreStepEnter(())
    bus.recover("demo")
    assert await bus.pre_step({}, "hello", ()) == PreStepEnter(())


async def test_post_execute_preserves_original_on_failure_and_redacts_outbound_text() -> None:
    redactor = lambda text: text.replace("secret-value", "[redacted]")
    bus = PluginHookBus(redactor=redactor)
    original = {"output": "secret-value"}
    bus.register(scope(), "tools/post_execute", lambda *_: PostToolAccept(("see secret-value",)))
    result = await bus.post_execute("read_file", args(), original, {})
    assert result == PostToolAccept(("see [redacted]",))
    assert original == {"output": "secret-value"}

    def broken(*_):
        raise RuntimeError("secret-value")

    failing_bus = PluginHookBus(redactor=redactor)
    failing_bus.register(scope("broken"), "tools/post_execute", broken)
    assert await failing_bus.post_execute("read_file", args(), original, {}) == PostToolAccept(())


async def test_post_execute_block_is_terminal_and_cannot_be_overridden() -> None:
    bus = PluginHookBus()
    called = False

    def later(*_):
        nonlocal called
        called = True
        return PostToolAccept(("no",))

    bus.register(scope(), "tools/post_execute", lambda *_: PostToolBlock("bad secret", "output_bad"))
    bus.register(scope("later"), "tools/post_execute", later)
    result = await bus.post_execute("read_file", args(), {}, {})
    assert result == PostToolBlock("bad secret", "output_bad")
    assert called is False


async def test_post_execute_malformed_result_is_isolated() -> None:
    bus = PluginHookBus()
    bus.register(scope(), "tools/post_execute", lambda *_: {"additional_contexts": ["not typed"]})
    assert await bus.post_execute("read_file", args(), {}, {}) == PostToolAccept(())


async def test_result_observers_are_queued_without_execution_and_have_bounded_drop_newest() -> None:
    bus = PluginHookBus(result_queue_size=2)
    calls = []
    bus.register(scope(), "tools/result", lambda trace, result: calls.append((trace, result)))
    trace = {"seq": 1}
    result = {"nested": ["original"]}
    assert await bus.observe_result(trace, result) is None
    trace["seq"] = 99
    result["nested"].append("changed")
    await bus.observe_result({"seq": 2}, {"nested": []})
    await bus.observe_result({"seq": 3}, {"nested": []})
    assert calls == []
    assert bus.result_queue_depth == 2
    assert bus.dropped_result_observations == 1
    assert bus.drain_result_observations() == 2
    assert calls[0][0]["seq"] == 1
    assert calls[0][1]["nested"] == ("original",)
    assert bus.drain_result_observations() == 0


async def test_result_observer_rejects_tier0_tier1_and_async_handlers() -> None:
    bus = PluginHookBus()
    with pytest.raises(HookRegistrationError):
        bus.register(scope(tier="declarative"), "tools/result", lambda *_: None)
    with pytest.raises(HookRegistrationError):
        bus.register(scope(tier="sandboxed"), "tools/result", lambda *_: None)

    async def asynchronous(*_):
        return None

    with pytest.raises(HookRegistrationError):
        bus.register(scope(), "tools/result", asynchronous)
    assert await bus.observe_result({}, {}) is None
    assert bus.drain_result_observations() == 1


async def test_result_drain_enforces_trust_sync_and_one_millisecond_gate() -> None:
    bus = PluginHookBus(observer_budget_ms=1)
    calls = []

    def async_handler(*_):
        async def value():
            calls.append("async")
        return value()

    def slow(*_):
        import time
        time.sleep(0.01)
        calls.append("slow")

    bus.register(scope(), "tools/result", lambda *_: calls.append("good"))
    bus.register(scope("slow"), "tools/result", slow)
    bus.register(scope("async"), "tools/result", async_handler)
    await bus.observe_result({}, {})
    assert bus.drain_result_observations() == 1
    assert calls == ["good", "slow"]
    assert bus.observer_failures == 2


async def test_host_observers_can_subscribe_without_an_installed_plugin() -> None:
    bus = PluginHookBus()
    seen = []
    dispose = bus.register_host("tools/result", lambda trace, result: seen.append(trace["seq"]))
    await bus.observe_result({"seq": 7}, {})
    bus.drain_result_observations()
    assert seen == [7]
    dispose()
    await bus.observe_result({"seq": 8}, {})
    bus.drain_result_observations()
    assert seen == [7]


async def test_stopping_returns_at_most_one_steer_per_turn_and_stage() -> None:
    bus = PluginHookBus()
    bus.register(scope(), "turn/stopping", lambda *_: SteerRequest("continue carefully"))
    first = await bus.stopping({}, "preview", turn_id="turn-1")
    assert first == SteerRequest("continue carefully")
    assert await bus.stopping({}, "preview", turn_id="turn-1") is None
    assert await bus.stopping({}, "preview", turn_id="turn-2") == SteerRequest("continue carefully")
    assert await bus.stopping({}, "preview", turn_id="turn-1", stage="finalize") == SteerRequest("continue carefully")


async def test_stopping_none_and_malformed_results_are_isolated() -> None:
    bus = PluginHookBus()
    bus.register(scope(), "turn/stopping", lambda *_: None)
    bus.register(scope("bad"), "turn/stopping", lambda *_: "continue")
    assert await bus.stopping({}, "preview", turn_id="turn") is None


async def test_request_error_collects_hints_and_falls_back_when_handler_fails() -> None:
    bus = PluginHookBus()

    def broken(*_):
        raise RuntimeError("provider error")

    bus.register(scope(), "llm/request_error", broken)
    bus.register(scope("hint"), "llm/request_error", lambda error, attempt, slot: ErrorRecoveryHint("retry", 25))
    assert await bus.request_error({"message": "busy"}, 1, "primary") == ErrorRecoveryHint("retry", 25)


async def test_request_error_rejects_wrong_typed_result_and_returns_none() -> None:
    bus = PluginHookBus()
    bus.register(scope(), "llm/request_error", lambda *_: PreStepEnter(("bad",)))
    assert await bus.request_error({}, 1, "primary") is None


async def test_scope_filters_registration_and_revoked_activation_is_never_invoked() -> None:
    bus = PluginHookBus()
    calls = []
    bus.register(scope(), "turn/pre_step", lambda *_: calls.append("alpha") or PreStepEnter(("a",)))
    bus.register(scope("beta"), "turn/pre_step", lambda *_: calls.append("beta") or PreStepEnter(("b",)))
    assert await bus.pre_step({}, "hello", (), scope=[scope("alpha")]) == PreStepEnter(("a",))
    assert calls == ["alpha"]

    revoked = PluginHookBus(activation_check=lambda _: False)
    revoked.register(scope(), "turn/pre_step", lambda *_: calls.append("revoked") or PreStepEnter(()))
    revoked.register(scope(), "tools/pre_execute", lambda *_: calls.append("security revoked") or PreToolDeny("no", "revoked"))
    assert await revoked.pre_step({}, "hello", ()) == PreStepEnter(())
    assert await revoked.pre_execute("read_file", args(), "safe", {}) == PreToolAllow()
    assert "revoked" not in calls and "security revoked" not in calls


async def test_activation_check_error_fails_closed_for_security_hooks() -> None:
    def broken(_):
        raise RuntimeError("kernel unavailable")

    bus = PluginHookBus(activation_check=broken)
    bus.register(scope(), "tools/pre_execute", lambda *_: PreToolAllow())
    bus.register(scope(), "tools/guard", lambda *_: None)
    assert isinstance(await bus.pre_execute("read_file", args(), "safe", {}), PreToolDeny)
    assert isinstance(await bus.guard("read_file", args(), {}), GuardDenial)


async def test_dispose_removes_only_its_registration() -> None:
    bus = PluginHookBus()
    dispose = bus.register(scope(), "turn/pre_step", lambda *_: PreStepEnter(("removed",)))
    bus.register(scope("other"), "turn/pre_step", lambda *_: PreStepEnter(("kept",)))
    dispose()
    dispose()
    assert await bus.pre_step({}, "hello", ()) == PreStepEnter(("kept",))


async def test_nonsecurity_timeout_counts_toward_degradation() -> None:
    bus = PluginHookBus(default_timeout_ms=5)

    async def slow(*_):
        await asyncio.sleep(1)

    bus.register(scope(), "turn/pre_step", slow)
    for _ in range(3):
        assert await bus.pre_step({}, "hello", ()) == PreStepEnter(())
    assert bus.is_degraded("alpha") is True


async def test_degraded_frozen_scope_still_runs_security_but_not_nonsecurity() -> None:
    bus = PluginHookBus()
    degraded = scope(status="degraded")
    bus.register(degraded, "turn/pre_step", lambda *_: PreStepEnter(("unexpected",)))
    bus.register(degraded, "tools/pre_execute", lambda *_: PreToolAllow())
    assert await bus.pre_step({}, "hello", ()) == PreStepEnter(())
    assert await bus.pre_execute("read_file", args(), "safe", {}) == PreToolAllow()


async def test_narrowed_scope_strips_hook_dispatch_and_result_queue_delivery() -> None:
    bus = PluginHookBus()
    calls = []
    full = scope(hooks=("turn/pre_step", "tools/result"))
    narrowed = full.narrow(hook_points=("turn/pre_step",))
    bus.register(full, "turn/pre_step", lambda *_: calls.append("step") or PreStepEnter(()))
    bus.register(full, "tools/result", lambda *_: calls.append("result"))
    await bus.pre_step({}, "hello", (), scope=narrowed)
    await bus.observe_result({}, {}, scope=narrowed)
    bus.drain_result_observations()
    assert calls == ["step"]


async def test_registration_order_breaks_ties_within_same_plugin() -> None:
    bus = PluginHookBus()
    calls = []
    bus.register(scope(), "turn/pre_step", lambda *_: calls.append("first") or PreStepEnter(()), priority=10)
    bus.register(scope(), "turn/pre_step", lambda *_: calls.append("second") or PreStepEnter(()), priority=10)
    await bus.pre_step({}, "hello", ())
    assert calls == ["first", "second"]


async def test_post_execute_block_feedback_is_redacted() -> None:
    bus = PluginHookBus(redactor=lambda text: text.replace("secret-value", "[redacted]"))
    bus.register(scope(), "tools/post_execute", lambda *_: PostToolBlock("failed: secret-value", "bad_output"))
    result = await bus.post_execute("read_file", args(), {}, {})
    assert result == PostToolBlock("failed: [redacted]", "bad_output")


def test_result_types_are_frozen_and_validate_bounds() -> None:
    with pytest.raises(FrozenInstanceError):
        PreToolAllow().decision = "deny"  # type: ignore[misc]
    with pytest.raises(ValueError):
        PreStepEnter(("x" * 4001,))
    with pytest.raises(ValueError):
        PostToolBlock("", "bad")
    with pytest.raises(ValueError):
        ErrorRecoveryHint("retry", -1)
