from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import FastAPI

from brain.app.routes._deps import RouteDeps
from brain.app.routes.plugins import build_plugins_router
from brain.plugins.kernel import PluginKernel
from brain.plugins.secrets import PluginSecrets


class FakeKeychain:
    def __init__(self) -> None:
        self.available = True
        self.values: dict[str, str] = {}

    def is_available(self) -> bool:
        return self.available

    def get_secret(self, account: str):
        return self.values.get(account)

    def set_secret(self, account: str, secret: str) -> bool:
        self.values[account] = secret
        return True

    def delete_secret(self, account: str) -> bool:
        self.values.pop(account, None)
        return True


class FakeConfig:
    def __init__(self) -> None:
        self._secrets: list[str] = []

    def redact_secrets(self, value: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            value = value.replace(secret, "***REDACTED***")
        return value


def _package(root: Path, version: str) -> Path:
    root.mkdir(parents=True)
    manifest = {
        "manifest_version": 1,
        "id": "demo",
        "version": version,
        "trust_tier": "declarative",
        "engines": {"qimingxing": ">=2.4.0 <3.0.0"},
        "permissions": {
            "allow_network": False,
            "allowed_domains": [],
            "readable_paths": [],
            "writable_paths": [],
            "host_capabilities": [],
        },
        "config_schema": {
            "type": "object",
            "properties": {
                "token": {"type": "string", "x-qmx-secret": True},
                "label": {"type": "string", "default": "demo"},
            },
        },
        "contributes": {
            "commands": [
                {
                    "name": "demo_status",
                    "description": "Show demo status",
                    "template": "Demo {args}",
                }
            ]
        },
    }
    (root / "qmx-plugin.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
    )
    return root


async def _prepare_and_commit(client: httpx.AsyncClient, source: Path):
    response = await client.post(
        "/api/plugins/prepare",
        json={"source": str(source), "owner": "tester"},
    )
    assert response.status_code == 200, response.text
    prepared = response.json()
    response = await client.post(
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
    assert response.status_code == 200, response.text
    return response.json()["plugin"]


@pytest.mark.asyncio
async def test_rest_kernel_install_upgrade_rollback_and_uninstall(tmp_path: Path) -> None:
    config = FakeConfig()
    kernel = PluginKernel(
        plugins_root=tmp_path / "plugins",
        secrets=PluginSecrets(backend=FakeKeychain(), secret_registry=config),
        host_version="2.4.0",
    )
    app = FastAPI()
    deps = RouteDeps(
        hub=None,
        config=config,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"127.0.0.1", "testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
        plugin_kernel=kernel,
    )
    app.include_router(build_plugins_router(deps=deps))

    await kernel.start()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testclient"
        ) as client:
            first = await _prepare_and_commit(client, _package(tmp_path / "one", "1.0.0"))
            assert first["status"] == "active"
            assert first["enabled"] is True
            assert first["permissions"]["allow_network"] is False

            response = await client.patch(
                "/api/plugins/demo",
                json={
                    "expected_revision": first["revision"],
                    "secrets": {"token": "super-secret-token"},
                },
            )
            assert response.status_code == 200, response.text
            first = response.json()["plugin"]
            assert first["config"]["token"] == "********"
            assert "super-secret-token" not in response.text

            second = await _prepare_and_commit(client, _package(tmp_path / "two", "1.1.0"))
            assert second["version"] == "1.1.0"
            assert second["previous_digest"] == first["digest"]

            response = await client.post(
                "/api/plugins/demo/rollback",
                json={"expected_revision": second["revision"]},
            )
            assert response.status_code == 200, response.text
            assert response.json()["plugin"]["version"] == "1.0.0"

            response = await client.patch(
                "/api/plugins/demo",
                json={"expected_revision": response.json()["plugin"]["revision"], "enabled": False},
            )
            assert response.status_code == 200, response.text
            assert response.json()["plugin"]["status"] == "disabled"

            response = await client.delete(
                "/api/plugins/demo",
                params={"expected_revision": response.json()["plugin"]["revision"]},
            )
            assert response.status_code == 200, response.text
            response = await client.get("/api/plugins")
            assert response.status_code == 200
            assert response.json()["plugins"] == []
    finally:
        await kernel.stop()
