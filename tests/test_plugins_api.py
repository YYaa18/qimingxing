from __future__ import annotations

from dataclasses import dataclass

from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.plugins import build_plugins_router
from brain.plugins.kernel import PluginConflictError, PluginNotFoundError, PluginValidationError
from brain.plugins.staging import StagingError


class FakeConfig:
    def redact_secrets(self, value: str) -> str:
        return value.replace("super-secret", "***REDACTED***")


@dataclass
class FakeRecord:
    staging_id: str = "stg_01"
    plugin_id: str = "demo"
    digest: str = "a" * 64
    total_bytes: int = 10
    permissions: dict = None
    host_version: str = "2.4.0"
    owner: str = "local"
    trust_tier: str = "declarative"
    created_at: float = 1000.0
    expires_at: float = 2000.0

    def __post_init__(self) -> None:
        if self.permissions is None:
            self.permissions = {"allow_network": False}


@dataclass
class FakePreparation:
    record: FakeRecord
    challenge: str = "challenge"


class FakeKernel:
    revision = 3

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.plugins = [{"plugin_id": "demo", "status": "active", "revision": 3}]

    async def list_plugins(self):
        self.calls.append(("list",))
        return self.plugins

    async def prepare(self, source, *, owner, permissions=None):
        self.calls.append(("prepare", source, owner, permissions))
        return FakePreparation(FakeRecord(permissions=permissions or {"allow_network": False}))

    async def commit(self, staging_id, challenge, **kwargs):
        self.calls.append(("commit", staging_id, challenge, kwargs))
        return self.plugins[0]

    async def patch_plugin(self, plugin_id, **kwargs):
        self.calls.append(("patch", plugin_id, kwargs))
        return self.plugins[0]

    async def reload_plugin(self, plugin_id, **kwargs):
        self.calls.append(("reload", plugin_id, kwargs))
        return self.plugins[0]

    async def rollback_plugin(self, plugin_id, **kwargs):
        self.calls.append(("rollback", plugin_id, kwargs))
        return self.plugins[0]

    async def uninstall_plugin(self, plugin_id, **kwargs):
        self.calls.append(("uninstall", plugin_id, kwargs))


def _client(kernel: FakeKernel, *, loopback_hosts=None) -> TestClient:
    app = FastAPI()
    deps = RouteDeps(
        hub=None,
        config=FakeConfig(),
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts=loopback_hosts or {"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
        plugin_kernel=kernel,
    )
    app.include_router(build_plugins_router(deps=deps))
    return TestClient(app)


def test_plugin_routes_cover_full_lifecycle() -> None:
    kernel = FakeKernel()
    client = _client(kernel)

    response = client.get("/api/plugins")
    assert response.status_code == 200
    assert response.json()["plugins"][0]["plugin_id"] == "demo"

    response = client.post(
        "/api/plugins/prepare",
        json={"source": "/tmp/demo.zip", "owner": "local"},
    )
    assert response.status_code == 200
    prepared = response.json()
    assert prepared["challenge"] == "challenge"
    assert prepared["revision"] == 3
    assert prepared["staging"]["pkg_sha256"] == "a" * 64

    response = client.post(
        "/api/plugins/commit",
        json={
            "staging_id": prepared["staging"]["staging_id"],
            "challenge": prepared["challenge"],
            "digest": prepared["staging"]["pkg_sha256"],
            "permissions": prepared["staging"]["permissions"],
            "host_version": prepared["staging"]["host_version"],
            "owner": prepared["staging"]["owner"],
        },
    )
    assert response.status_code == 200
    assert response.json()["plugin"]["plugin_id"] == "demo"

    response = client.patch(
        "/api/plugins/demo",
        json={"expected_revision": 3, "enabled": False, "secrets": {"api_token": "super-secret"}, "clear_secrets": ["old_token"]},
    )
    assert response.status_code == 200
    assert kernel.calls[-1][0] == "patch"

    assert client.post("/api/plugins/demo/reload", json={"expected_revision": 4}).status_code == 200
    assert client.post("/api/plugins/demo/rollback", json={"expected_revision": 5}).status_code == 200
    assert client.delete("/api/plugins/demo?expected_revision=6").status_code == 200


def test_plugin_routes_map_conflicts_validation_and_not_found() -> None:
    kernel = FakeKernel()

    async def conflict(*args, **kwargs):
        raise PluginConflictError("revision conflict")

    async def invalid(*args, **kwargs):
        raise PluginValidationError("bad package super-secret")

    async def missing(*args, **kwargs):
        raise PluginNotFoundError("missing plugin")

    kernel.patch_plugin = conflict
    client = _client(kernel)
    response = client.patch("/api/plugins/demo", json={"expected_revision": 1})
    assert response.status_code == 409

    kernel.prepare = invalid
    response = client.post("/api/plugins/prepare", json={"source": "/tmp/x", "owner": "local"})
    assert response.status_code == 400
    assert "super-secret" not in response.text
    assert "***REDACTED***" in response.text

    kernel.uninstall_plugin = missing
    response = client.delete("/api/plugins/demo")
    assert response.status_code == 404


def test_plugin_routes_reject_non_loopback() -> None:
    client = _client(FakeKernel(), loopback_hosts={"127.0.0.1"})
    assert client.get("/api/plugins").status_code == 403


def test_plugin_routes_surface_staging_errors() -> None:
    kernel = FakeKernel()

    async def expired(*args, **kwargs):
        raise StagingError("staging expired")

    kernel.commit = expired
    response = _client(kernel).post(
        "/api/plugins/commit",
        json={
            "staging_id": "stg_01",
            "challenge": "challenge",
            "digest": "a" * 64,
            "permissions": {},
            "host_version": "2.4.0",
            "owner": "local",
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "staging expired"


def test_plugin_routes_require_kernel() -> None:
    app = FastAPI()
    deps = RouteDeps(
        hub=None,
        config=FakeConfig(),
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app.include_router(build_plugins_router(deps=deps))
    assert TestClient(app).get("/api/plugins").status_code == 503
