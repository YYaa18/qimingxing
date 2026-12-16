from __future__ import annotations

import asyncio

import pytest

from brain.plugins.fiber import PluginFiber


async def test_fiber_disposes_in_lifo_order_and_clears_all_residuals() -> None:
    fiber = PluginFiber("demo")
    events: list[str] = []

    def sync_dispose(name: str):
        def dispose() -> None:
            events.append(name)

        return dispose

    async def async_dispose() -> None:
        await asyncio.sleep(0)
        events.append("third")

    fiber.activate()
    fiber.add_disposer(sync_dispose("first"))
    fiber.add_disposer(sync_dispose("second"))
    fiber.add_disposer(async_dispose)

    await fiber.dispose()

    assert events == ["third", "second", "first"]
    assert fiber.state == "inactive"
    assert fiber.disposer_count == 0
    await fiber.dispose()
    assert events == ["third", "second", "first"]


async def test_fiber_failed_disposal_continues_and_marks_degraded() -> None:
    fiber = PluginFiber("demo")
    events: list[str] = []

    async def fail() -> None:
        events.append("failed")
        raise RuntimeError("cleanup failed")

    def succeed() -> None:
        events.append("succeeded")

    fiber.add_disposer(succeed)
    fiber.add_disposer(fail)

    with pytest.raises(RuntimeError, match="cleanup failed"):
        await fiber.dispose()

    assert events == ["failed", "succeeded"]
    assert fiber.state == "degraded"
    assert fiber.disposer_count == 0


async def test_fiber_rolls_back_partial_registration_without_residuals() -> None:
    fiber = PluginFiber("demo")
    events: list[str] = []

    async def mount() -> None:
        fiber.add_disposer(lambda: events.append("first"))
        await asyncio.sleep(0)
        fiber.add_disposer(lambda: events.append("second"))
        raise ValueError("bad mount")

    fiber.activate()
    with pytest.raises(ValueError, match="bad mount"):
        await fiber.run_mount(mount)

    assert events == ["second", "first"]
    assert fiber.state == "degraded"
    assert fiber.disposer_count == 0


async def test_fiber_quarantine_is_sticky_until_explicit_reactivation() -> None:
    fiber = PluginFiber("demo")
    fiber.activate()
    fiber.quarantine("integrity mismatch")
    assert fiber.state == "quarantined"
    assert "integrity mismatch" in fiber.errors

    with pytest.raises(RuntimeError, match="quarantined"):
        fiber.activate()
    await fiber.dispose()
    assert fiber.state == "quarantined"
    assert fiber.disposer_count == 0
