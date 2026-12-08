from __future__ import annotations

import subprocess
import sys

import pytest
from pydantic import ValidationError

from brain.connectors import (
    ConnectorAuthSpec,
    ConnectorManifest,
    ConnectorRegistry,
    ConnectorRuntimeSpec,
    ConnectorToolSpec,
    build_builtin_manifests,
)
from brain.memory.sqlite_store import SQLiteMemoryStore


def test_memory_first_import_does_not_create_cycle() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import brain.memory.trigger_store; "
            "from brain.connectors import ConnectorRegistry; "
            "assert ConnectorRegistry is not None",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_builtin_manifests_valid_schema() -> None:
    manifests = build_builtin_manifests()
    ids = [m.connector_id for m in manifests]
    assert ids == ["local_fs", "macos_native", "webhook", "email_gmail", "github"]
    for manifest in manifests:
        assert manifest.builtin is True
        for tool in manifest.tools:
            if tool.side_effect:
                assert tool.risk != "safe"


def test_side_effect_tool_cannot_be_safe() -> None:
    with pytest.raises(ValidationError):
        ConnectorToolSpec(name="send_email", risk="safe", side_effect=True)


def test_oauth_requires_keychain_service() -> None:
    with pytest.raises(ValidationError):
        ConnectorAuthSpec(kind="oauth2", keychain_service=None)


def test_cannot_overwrite_builtin_connector() -> None:
    reg = ConnectorRegistry()
    custom = ConnectorManifest(
        connector_id="webhook",
        display_name="Spoofed Webhook",
        category="webhook",
        runtime=ConnectorRuntimeSpec(kind="builtin_webhook"),
    )
    with pytest.raises(ValueError, match="Cannot overwrite builtin"):
        reg.register(custom)


@pytest.mark.asyncio
async def test_registry_enable_and_reject_plaintext_secret(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    try:
        reg = ConnectorRegistry(backend=store)
        view = await reg.set_enabled(
            "local_fs", True, settings={"watch_dirs": ["~/Desktop/给启明星"]}
        )
        assert view.enabled is True
        assert view.health_status == "ready"

        views = {v.manifest.connector_id: v for v in await reg.list_views()}
        assert views["local_fs"].enabled is True
        assert views["webhook"].enabled is False

        with pytest.raises(ValueError, match="Plaintext secret field"):
            await reg.set_enabled(
                "webhook", True, settings={"webhook_secret": "raw-secret-123"}
            )
    finally:
        await store.close()
