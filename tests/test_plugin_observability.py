from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes.health import build_health_router
from brain.telemetry.registry import ComponentManifest, ComponentRegistry


class MemoryKeychain:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def is_available(self) -> bool:
        return True

    def get_secret(self, account: str):
        return self.values.get(account)

    def set_secret(self, account: str, value: str) -> bool:
        self.values[account] = value
        return True

    def delete_secret(self, account: str) -> bool:
        self.values.pop(account, None)
        return True


def manifest(component_id: str, *, display_name: str | None = None) -> ComponentManifest:
    return ComponentManifest(
        component_id=component_id,
        display_name=display_name or component_id,
        suite="plugins",
    )


def test_registration_is_canonical_deterministic_and_guarded() -> None:
    registry = ComponentRegistry()
    second = manifest("plugin.zeta")
    first = manifest("plugin.alpha")
    registry.register(second, lambda: {"status": "healthy"})
    registry.register(first, lambda: {"status": "healthy"})
    assert [item.component_id for item in registry.list_manifests()] == [
        "plugin.alpha", "plugin.zeta",
    ]
    with pytest.raises(ValueError, match="already registered"):
        registry.register(manifest("plugin.alpha"), lambda: {"status": "healthy"})
    assert registry.unregister("plugin.alpha", expected=second) is False
    assert registry.unregister("plugin.alpha", expected=first) is True
    assert [item.component_id for item in registry.list_manifests()] == ["plugin.zeta"]


def test_probe_timeout_and_failure_are_isolated_and_redacted() -> None:
    async def slow_probe() -> dict:
        await asyncio.sleep(0.08)
        return {"status": "healthy"}

    def broken_probe() -> dict:
        raise RuntimeError("token=do-not-expose")

    registry = ComponentRegistry()
    registry.register(manifest("plugin.slow"), slow_probe)
    registry.register(manifest("plugin.broken"), broken_probe)
    registry.register(
        manifest("plugin.ok", display_name="Bearer display-secret"),
        lambda: {
            "status": "healthy",
            "vitals": {
                "queue_depth": 2,
                "result_queue_saturated": True,
                "sandbox_process_running": True,
                "secret": "do-not-expose",
                "nested": {"token": "do-not-expose"},
            },
        },
    )
    started = time.perf_counter()
    snapshot = asyncio.run(registry.snapshot())
    elapsed = time.perf_counter() - started
    assert elapsed < 0.2
    by_id = {item["component_id"]: item for item in snapshot}
    assert by_id["plugin.slow"]["status"] == "down"
    assert by_id["plugin.slow"]["degrade_reason"] == "Health probe timed out"
    assert by_id["plugin.broken"]["status"] == "down"
    assert by_id["plugin.broken"]["degrade_reason"] == "Health probe failed"
    assert by_id["plugin.ok"]["vitals"] == {
        "queue_depth": 2,
        "result_queue_saturated": True,
        "sandbox_process_running": True,
    }
    serialized = yaml.safe_dump(snapshot)
    assert "do-not-expose" not in serialized
    assert "display-secret" not in serialized


def test_hung_sync_probes_have_bounded_admission_and_thread_growth() -> None:
    release = threading.Event()

    def hung_probe() -> dict:
        release.wait()
        return {"status": "healthy"}

    baseline_workers = sum(
        thread.name.startswith("qmx-health-probe-") for thread in threading.enumerate()
    )

    async def exercise() -> tuple[list[dict], float]:
        registry = ComponentRegistry(max_probe_workers=2)
        registry.register(manifest("plugin.hung"), hung_probe)
        results: list[dict] = []
        started = time.perf_counter()
        try:
            for _ in range(12):
                results.extend(await registry.snapshot())
            elapsed = time.perf_counter() - started
            workers = [
                thread for thread in threading.enumerate()
                if thread.name.startswith("qmx-health-probe-")
            ]
            assert len(workers) == baseline_workers + 2
            assert all(thread.is_alive() and thread.daemon for thread in workers)
            return results, elapsed
        finally:
            release.set()

    results, elapsed = asyncio.run(exercise())
    assert elapsed < 1.0
    assert [item["degrade_reason"] for item in results[:2]] == ["Health probe timed out"] * 2
    assert [item["degrade_reason"] for item in results[2:]] == ["Health probe capacity exhausted"] * 10
    assert all(item["status"] == "down" for item in results)


def test_registry_degraded_and_recovered_transitions() -> None:
    registry = ComponentRegistry()
    registry.register(manifest("plugin.demo"), lambda: {"status": "healthy"})
    assert registry.update_status("plugin.demo", "degraded", degrade_reason="circuit open") is True
    assert registry.update_status("plugin.demo", "degraded", degrade_reason="circuit open") is False
    degraded = asyncio.run(registry.snapshot())[0]
    assert degraded["status"] == "degraded"
    assert degraded["degrade_reason"] == "circuit open"
    assert registry.update_status("plugin.demo", "healthy") is True
    recovered = asyncio.run(registry.snapshot())[0]
    assert recovered["status"] == "healthy"
    assert recovered["degrade_reason"] == ""


def write_plugin(root: Path, plugin_id: str = "demo") -> Path:
    root.mkdir(parents=True)
    (root / "qmx-plugin.yaml").write_text(
        yaml.safe_dump({
            "manifest_version": 1,
            "id": plugin_id,
            "version": "1.0.0",
            "trust_tier": "declarative",
            "platforms": [],
            "engines": {"qimingxing": ">=2.4.0"},
            "contributes": {},
        }),
        encoding="utf-8",
    )
    return root


def make_kernel(tmp_path: Path, registry, *, alerts=None, hook_bus=None):
    from brain.plugins.kernel import PluginKernel
    from brain.plugins.secrets import PluginSecrets

    return PluginKernel(
        tmp_path / "plugins",
        staging_root=tmp_path / "staging",
        patch_path=tmp_path / "plugins.patch.yaml",
        secrets=PluginSecrets(backend=MemoryKeychain()),
        host_version="2.4.0",
        hook_bus=hook_bus,
        component_registry=registry,
        component_alert_callback=alerts.append if alerts is not None else None,
    )


async def install(kernel, source: Path) -> dict:
    prepared = await kernel.prepare(source, "tester", permissions={})
    return await kernel.commit(
        prepared.staging_id, prepared.challenge, prepared.digest,
        {}, "2.4.0", "tester",
    )


@pytest.mark.asyncio
async def test_kernel_registers_on_mount_reloads_and_unregisters_on_dispose(tmp_path: Path) -> None:
    registry = ComponentRegistry()
    kernel = make_kernel(tmp_path, registry)
    await install(kernel, write_plugin(tmp_path / "source"))
    assert [item.component_id for item in registry.list_manifests()] == ["plugin.demo"]
    snapshot = (await registry.snapshot())[0]
    assert snapshot["status"] == "healthy"
    assert snapshot["vitals"]["sandbox_process_running"] is True
    assert snapshot["vitals"]["result_queue_saturated"] is False
    assert snapshot["vitals"]["hook_degraded"] is False

    await kernel.reload_plugin("demo")
    assert [item.component_id for item in registry.list_manifests()] == ["plugin.demo"]
    await kernel.uninstall_plugin("demo")
    assert registry.list_manifests() == []


@pytest.mark.asyncio
async def test_kernel_hook_degradation_recovery_and_alert_deduplication(tmp_path: Path) -> None:
    registry = ComponentRegistry()
    alerts: list[str] = []
    kernel = make_kernel(tmp_path, registry, alerts=alerts)
    await install(kernel, write_plugin(tmp_path / "source"))
    await registry.snapshot()
    assert alerts == []

    from brain.plugins.scope import ScopedPluginView

    scope = ScopedPluginView.freeze(
        plugin_id="demo",
        generation_hash="a" * 64,
        config_epoch=1,
        trust_tier="in_process_trusted",
        status="active",
        hook_points=("turn/pre_step",),
    )

    def fail_hook(*_args):
        raise RuntimeError("hook failed")

    kernel.hook_bus.register(scope, "turn/pre_step", fail_hook)
    for _ in range(3):
        await kernel.hook_bus.pre_step({}, "hello", ())
    # The third failure updates the registry and emits an alert synchronously;
    # no /health probe or snapshot polling is required.
    assert alerts == ["Plugin demo degraded"]
    degraded = await registry.snapshot(probe=False)
    assert degraded[0]["status"] == "degraded"
    assert degraded[0]["degrade_reason"] == "Plugin hooks degraded after consecutive failures"
    assert kernel.active_plugin_ids() == {"demo"}

    await kernel.reload_plugin("demo")
    assert alerts[-1] == "Plugin demo recovered"
    recovered = await registry.snapshot(probe=False)
    assert recovered[0]["status"] == "healthy"
    assert recovered[0]["degrade_reason"] == ""
    await kernel.stop()


@pytest.mark.asyncio
async def test_result_queue_saturation_degrades_and_recovers_without_probe(tmp_path: Path) -> None:
    from brain.plugins.hook_bus import PluginHookBus
    from brain.plugins.scope import ScopedPluginView

    registry = ComponentRegistry()
    alerts: list[str] = []
    bus = PluginHookBus(result_queue_size=2)
    kernel = make_kernel(tmp_path, registry, alerts=alerts, hook_bus=bus)
    await install(kernel, write_plugin(tmp_path / "source"))
    scope = ScopedPluginView.freeze(
        plugin_id="demo",
        generation_hash="b" * 64,
        config_epoch=1,
        trust_tier="in_process_trusted",
        status="active",
        hook_points=("tools/result",),
    )
    await bus.observe_result({"step": 1}, {"ok": True}, scope=scope)
    assert alerts == []
    await bus.observe_result({"step": 2}, {"ok": True}, scope=scope)
    assert alerts == ["Plugin demo degraded"]
    degraded = await registry.snapshot(probe=False)
    assert degraded[0]["status"] == "degraded"
    assert degraded[0]["degrade_reason"] == "Plugin result queue saturated"

    assert bus.drain_result_observations(max_items=1) == 1
    assert alerts[-1] == "Plugin demo recovered"
    recovered = await registry.snapshot(probe=False)
    assert recovered[0]["status"] == "healthy"
    assert recovered[0]["degrade_reason"] == ""
    await kernel.stop()


@pytest.mark.asyncio
async def test_health_registration_failure_does_not_break_mount(tmp_path: Path) -> None:
    class BrokenRegistry:
        def register(self, *_args, **_kwargs):
            raise RuntimeError("token=registry-secret")

    kernel = make_kernel(tmp_path, BrokenRegistry())
    view = await install(kernel, write_plugin(tmp_path / "source"))
    assert view["status"] == "active"
    await kernel.stop()


def health_app(registry=None) -> FastAPI:
    app = FastAPI()
    app.include_router(build_health_router(
        server_version="2.4.0",
        llm_router=SimpleNamespace(active_profile="default"),
        hub=SimpleNamespace(privacy_mode=False),
        config=SimpleNamespace(memory=SimpleNamespace(backend="sqlite")),
        embedding_provider=SimpleNamespace(enabled=True),
        model_store_mode="test",
        component_registry=registry,
    ))
    return app


def test_health_includes_components_without_secret_leakage() -> None:
    registry = ComponentRegistry(redactor=lambda value: value.replace("raw-secret", "[redacted]"))
    registry.register(
        manifest("plugin.demo", display_name="raw-secret"),
        lambda: {
            "status": "degraded",
            "degrade_reason": "token=raw-secret",
            "vitals": {"queue_depth": 3, "password": "raw-secret"},
        },
    )
    response = TestClient(health_app(registry)).get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["server_version"] == "2.4.0"
    assert payload["components"]["status"] == "ok"
    component = payload["components"]["components"][0]
    assert component["component_id"] == "plugin.demo"
    assert component["display_name"] == "[redacted]"
    assert component["degrade_reason"] == "token=[redacted]"
    assert component["vitals"] == {"queue_depth": 3}
    assert "raw-secret" not in response.text


def test_health_snapshot_failure_is_fail_soft_and_redacted() -> None:
    class BrokenRegistry:
        async def snapshot(self):
            raise RuntimeError("token=raw-secret")

    response = TestClient(health_app(BrokenRegistry())).get("/health")
    assert response.status_code == 200
    assert response.json()["components"] == {"status": "unavailable", "components": []}
    assert "raw-secret" not in response.text
