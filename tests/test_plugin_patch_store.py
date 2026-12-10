from __future__ import annotations

import asyncio
import copy
import os
import stat
from pathlib import Path

import pytest
import yaml

from brain.plugins.manifest import QmxPluginManifest, secret_sentinel
from brain.plugins.patch_store import PluginPatchConflict, PluginPatchError, PluginPatchStore
from brain.plugins.secrets import PluginSecretError, PluginSecrets


class FakeBackend:
    def __init__(self):
        self.available = True
        self.values = {}
        self.get_calls = []
        self.set_calls = []
        self.delete_calls = []
        self.delay = 0.0

    def is_available(self):
        return self.available

    def get_secret(self, account):
        self.get_calls.append(account)
        return self.values.get(account)

    def set_secret(self, account, secret):
        self.set_calls.append((account, secret))
        if not self.available:
            return False
        self.values[account] = secret
        return True

    def delete_secret(self, account):
        self.delete_calls.append(account)
        self.values.pop(account, None)
        return True


def make_manifest(*, required=True, plugin_id="plugin_a", nested=False):
    properties = {
        "endpoint": {"type": "string", "default": "https://example.com"},
        "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
        "api_token": {"type": "string", "x-qmx-secret": True},
    }
    if nested:
        properties["auth"] = {
            "type": "object",
            "properties": {"password": {"type": "string", "x-qmx-secret": True}},
        }
    schema = {"type": "object", "additionalProperties": False, "properties": properties}
    if required:
        schema["required"] = ["api_token"]
    return QmxPluginManifest.model_validate(
        {
            "manifest_version": 1,
            "id": plugin_id,
            "version": "1.0.0",
            "trust_tier": "declarative",
            "engines": {"qimingxing": ">=2.4.0 <3.0.0"},
            "config_schema": schema,
        }
    )


@pytest.fixture
def backend():
    return FakeBackend()


@pytest.fixture
def store(tmp_path, backend):
    return PluginPatchStore(tmp_path / "plugins", secrets=PluginSecrets(backend=backend))


async def test_initial_state_and_metadata_update(store):
    state = store.load()
    assert state.revision == 0 and state.plugins == {}
    assert not store.path.exists()
    result = await store.update("plugin_a", expected_revision=0, enabled=True, approved_sha256="a" * 64)
    assert result.revision == 1
    assert store.load().plugins["plugin_a"].enabled is True
    assert store.approved("plugin_a") == "a" * 64
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.root.stat().st_mode) == 0o700
    assert "a" * 64 in store.path.read_text(encoding="utf-8")
    assert "secret" not in store.path.read_text(encoding="utf-8").lower()


async def test_revision_conflict_and_fresh_load(store):
    first = await store.update("plugin_a", expected_revision=0, enabled=True)
    with pytest.raises(PluginPatchConflict):
        await store.update("plugin_b", expected_revision=0, enabled=True)
    second = await store.update("plugin_b", expected_revision=first.revision, enabled=True)
    assert second.revision == 2
    # Another store sees the current revision, not stale in-memory state.
    other = PluginPatchStore(store.root, secrets=PluginSecrets(backend=FakeBackend()))
    assert other.load().revision == 2
    with pytest.raises(PluginPatchConflict):
        await other.update("plugin_a", expected_revision=1)
    assert other.load().plugins["plugin_b"].enabled is True


async def test_expected_revision_input_validation(store):
    for revision in (-1, True, 1.5, "0"):
        with pytest.raises(PluginPatchError):
            await store.update("plugin_a", expected_revision=revision)
    for plugin_id in ("../bad", "Bad", "plugin:a"):
        with pytest.raises(PluginPatchError):
            await store.update(plugin_id, expected_revision=0)


async def test_secret_update_persists_only_sentinel_and_resolves(store, backend):
    manifest = make_manifest()
    result = await store.update(
        "plugin_a",
        expected_revision=0,
        enabled=True,
        config={"endpoint": "https://private.example.com"},
        secret_values={"api_token": "never-write-this-plaintext"},
        manifest=manifest,
    )
    assert backend.set_calls == [("plugin_a:api_token", "never-write-this-plaintext")]
    assert backend.values["plugin_a:api_token"] == "never-write-this-plaintext"
    text = store.path.read_text(encoding="utf-8")
    assert "never-write-this-plaintext" not in text
    assert secret_sentinel("plugin_a", "api_token") in text
    assert store.load().plugins["plugin_a"].config["api_token"] == secret_sentinel("plugin_a", "api_token")
    assert result.epoch > result.previous_epoch
    config = await store.resolve_config(manifest, epoch=result.epoch)
    assert config == {
        "endpoint": "https://private.example.com",
        "limit": 20,
        "api_token": "never-write-this-plaintext",
    }
    public = store.public_config(manifest)
    assert public["api_token"] == "********"
    assert "never-write-this-plaintext" not in repr(public)


async def test_secret_update_with_explicit_sentinel(store, backend):
    manifest = make_manifest()
    sentinel = secret_sentinel("plugin_a", "api_token")
    await store.update("plugin_a", expected_revision=0, enabled=True, config={"api_token": sentinel}, manifest=manifest)
    assert backend.values == {}
    with pytest.raises(PluginSecretError):
        await store.resolve_config(manifest, epoch=1)
    assert not backend.set_calls


async def test_plaintext_config_secret_rejected_without_touching_storage(store, backend):
    manifest = make_manifest()
    with pytest.raises(PluginPatchError, match="sentinel"):
        await store.update("plugin_a", expected_revision=0, config={"api_token": "never-write-this"}, manifest=manifest)
    assert store.load().revision == 0
    assert backend.values == {} and backend.set_calls == []
    assert not store.path.exists()


async def test_wrong_sentinel_and_undeclared_secret_rejected(store, backend):
    manifest = make_manifest()
    with pytest.raises(PluginPatchError):
        await store.update("plugin_a", expected_revision=0, config={"api_token": secret_sentinel("plugin_b", "api_token")}, manifest=manifest)
    with pytest.raises(PluginPatchError, match="undeclared"):
        await store.update("plugin_a", expected_revision=0, secret_values={"password": "never-write-this"}, manifest=manifest)
    with pytest.raises(PluginPatchError, match="at least four"):
        await store.update("plugin_a", expected_revision=0, secret_values={"api_token": "abc"}, manifest=manifest)
    assert backend.values == {}


async def test_validation_rejects_unknown_fields_and_ranges(store, backend):
    manifest = make_manifest()
    sentinel = secret_sentinel("plugin_a", "api_token")
    for config in ({"api_token": sentinel, "extra": 1}, {"api_token": sentinel, "limit": 0}, {"api_token": sentinel, "limit": 101}):
        with pytest.raises(PluginPatchError, match="schema validation"):
            await store.update("plugin_a", expected_revision=0, config=config, manifest=manifest)
    assert store.load().revision == 0


async def test_secret_clear_removes_binding_and_secure_value(store, backend):
    manifest = make_manifest()
    await store.update("plugin_a", expected_revision=0, enabled=True, secret_values={"api_token": "initial-secret"}, manifest=manifest)
    result = await store.update("plugin_a", expected_revision=1, clear_secrets=("api_token",), manifest=make_manifest(required=False))
    assert backend.delete_calls == ["plugin_a:api_token"]
    assert "api_token" not in store.load().plugins["plugin_a"].config
    assert "initial-secret" not in store.path.read_text(encoding="utf-8")
    # Missing optional secret resolves to no field rather than sentinel/plaintext.
    assert "api_token" not in await store.resolve_config(make_manifest(required=False), epoch=result.epoch)


async def test_secret_rotation_resolves_at_new_epoch(store, backend):
    manifest = make_manifest()
    first = await store.update("plugin_a", expected_revision=0, enabled=True, secret_values={"api_token": "first-secret"}, manifest=manifest)
    assert (await store.resolve_config(manifest, first.epoch))["api_token"] == "first-secret"
    second = await store.update("plugin_a", expected_revision=1, secret_values={"api_token": "second-secret"}, manifest=manifest)
    assert (await store.resolve_config(manifest, second.epoch))["api_token"] == "second-secret"
    # Reusing an old epoch must not return stale cached plaintext.
    assert (await store.resolve_config(manifest, first.epoch))["api_token"] == "second-secret"
    assert backend.get_calls.count("plugin_a:api_token") >= 3


async def test_disabled_plugin_config_can_resolve_before_fiber_dispose(store):
    manifest = make_manifest(required=False)
    await store.update("plugin_a", expected_revision=0, enabled=False)
    # Kernel resolves the final config before disposing a disabled fiber;
    # activation enforcement belongs to the kernel, not config projection.
    assert (await store.resolve_config(manifest, epoch=0))["limit"] == 20


async def test_epoch_validation(store):
    for epoch in (-1, True, 1.2, "1"):
        with pytest.raises(PluginPatchError):
            await store.resolve_config(make_manifest(), epoch=epoch)
        with pytest.raises(PluginPatchError):
            await store.update("plugin_a", expected_revision=0, epoch=epoch)


async def test_unavailable_secret_backend_fails_closed_without_file_or_revision(store, backend):
    backend.available = False
    manifest = make_manifest()
    with pytest.raises(PluginSecretError):
        await store.update("plugin_a", expected_revision=0, enabled=True, secret_values={"api_token": "never-write-this"}, manifest=manifest)
    assert backend.values == {}
    assert store.load().revision == 0
    assert not store.path.exists()
    assert "never-write-this" not in repr(store)


async def test_missing_secret_read_fails_closed(store, backend):
    backend.available = False
    manifest = make_manifest()
    await store.update("plugin_a", expected_revision=0, enabled=True, config={"api_token": secret_sentinel("plugin_a", "api_token")}, manifest=manifest)
    backend.available = False
    with pytest.raises(PluginSecretError):
        await store.resolve_config(manifest, epoch=1)


async def test_nested_secret_fields(store, backend):
    manifest = make_manifest(nested=True)
    await store.update(
        "plugin_a",
        expected_revision=0,
        enabled=True,
        secret_values={"api_token": "first-secret", "auth.password": "second-secret"},
        manifest=manifest,
    )
    text = store.path.read_text(encoding="utf-8")
    assert "first-secret" not in text and "second-secret" not in text
    assert backend.values["plugin_a:auth.password"] == "second-secret"
    config = await store.resolve_config(manifest, epoch=store.epoch)
    assert config["auth"]["password"] == "second-secret"
    assert store.public_config(manifest)["auth"]["password"] == "********"


async def test_delete_plugin_clears_patch_and_secrets(store, backend):
    manifest = make_manifest(nested=True)
    await store.update(
        "plugin_a",
        expected_revision=0,
        enabled=True,
        approved_sha256="b" * 64,
        secret_values={"api_token": "first-secret", "auth.password": "second-secret"},
        manifest=manifest,
    )
    result = await store.delete_plugin("plugin_a", expected_revision=1, manifest=manifest)
    assert result.revision == 2
    assert "plugin_a" not in store.load().plugins
    assert store.approved("plugin_a") is None
    assert backend.values == {}
    assert "plugin_a" not in store.path.read_text(encoding="utf-8")
    assert "secret" not in store.path.read_text(encoding="utf-8").lower()


async def test_delete_plugin_conflict_and_idempotent_revision(store):
    first = await store.update("plugin_a", expected_revision=0, enabled=True)
    with pytest.raises(PluginPatchConflict):
        await store.delete_plugin("plugin_a", expected_revision=0)
    second = await store.delete_plugin("plugin_a", expected_revision=first.revision)
    third = await store.delete_plugin("plugin_a", expected_revision=second.revision)
    assert third.revision == 3
    assert store.load().plugins == {}


async def test_concurrent_updates_have_one_winner(store):
    manifest = make_manifest(required=False)
    results = await asyncio.gather(
        store.update("plugin_a", expected_revision=0, enabled=True, manifest=manifest),
        store.update("plugin_b", expected_revision=0, enabled=True, manifest=make_manifest(required=False, plugin_id="plugin_b")),
        return_exceptions=True,
    )
    winners = [item for item in results if not isinstance(item, Exception)]
    conflicts = [item for item in results if isinstance(item, PluginPatchConflict)]
    assert len(winners) == 1 and len(conflicts) == 1
    assert store.load().revision == 1


async def test_sync_file_work_does_not_hold_secret_plaintext_in_repr(store):
    manifest = make_manifest()
    await store.update("plugin_a", expected_revision=0, enabled=True, secret_values={"api_token": "sensitive-value"}, manifest=manifest)
    assert "sensitive-value" not in repr(store)
    assert "sensitive-value" not in str(store)
    assert "sensitive-value" not in repr(store.load())


def test_load_rejects_duplicate_yaml_keys(store):
    store.path.write_text("revision: 1\nrevision: 2\nplugins: {}\n", encoding="utf-8")
    with pytest.raises(PluginPatchError):
        store.load()


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "revision: -1\nplugins: {}",
        "revision: true\nplugins: {}",
        "revision: 1\nplugins: {}\nunknown: true",
        "revision: 1\nplugins:\n  '../bad':\n    enabled: true",
        "revision: 1\nplugins:\n  plugin_a:\n    enabled: yes\n    unknown: true",
        "revision: 1\nplugins:\n  plugin_a:\n    approved_sha256: BAD",
        "revision: 1\nplugins:\n  plugin_a:\n    config:\n      api_token: keychain:com.qimingxing.plugin-secret:plugin_b:api_token",
        "revision: 1\nplugins: !!python/object/apply:os.system ['echo unsafe']",
        "revision: 1\nplugins: &recursive\n  self: *recursive",
    ],
)
def test_load_rejects_invalid_patch_documents(store, payload):
    store.path.write_text(payload, encoding="utf-8")
    with pytest.raises(PluginPatchError):
        store.load()


def test_load_enforces_owner_only_mode_and_size(store):
    state = store.load()
    store.path.write_text("revision: 0\nplugins: {}\n", encoding="utf-8")
    os.chmod(store.path, 0o644)
    assert store.load() == state
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    store.path.write_bytes(b" " * (4 * 1024 * 1024 + 1))
    with pytest.raises(PluginPatchError, match="size"):
        store.load()


def test_symlink_patch_file_rejected(tmp_path, backend):
    root = tmp_path / "plugins"
    root.mkdir()
    target = tmp_path / "target.yaml"
    target.write_text("revision: 0\nplugins: {}\n", encoding="utf-8")
    (root / "plugins.patch.yaml").symlink_to(target)
    store = PluginPatchStore(root, secrets=PluginSecrets(backend=backend))
    with pytest.raises(PluginPatchError):
        store.load()


async def test_persistence_failure_compensates_secret(store, backend, monkeypatch):
    manifest = make_manifest()

    def fail_write(state):
        raise OSError("disk full")

    monkeypatch.setattr(store, "_write_unlocked", fail_write)
    with pytest.raises(PluginPatchError, match="atomically"):
        await store.update("plugin_a", expected_revision=0, enabled=True, secret_values={"api_token": "compensate-me"}, manifest=manifest)
    assert backend.values == {}
    assert store.load().revision == 0


async def test_atomic_write_failure_preserves_previous_document(store, backend, monkeypatch):
    manifest = make_manifest(required=False)
    await store.update("plugin_a", expected_revision=0, enabled=True, manifest=manifest)
    before = store.path.read_bytes()

    def fail_replace(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(PluginPatchError):
        await store.update("plugin_a", expected_revision=1, enabled=False, manifest=manifest)
    assert store.path.read_bytes() == before
    assert store.load().plugins["plugin_a"].enabled is True


async def test_secret_values_mapping_and_config_are_not_mutated(store):
    manifest = make_manifest()
    config = {"endpoint": "https://example.com"}
    secret_values = {"api_token": "never-write-this"}
    before_config = copy.deepcopy(config)
    before_secrets = dict(secret_values)
    await store.update("plugin_a", expected_revision=0, config=config, secret_values=secret_values, manifest=manifest)
    assert config == before_config
    assert secret_values == before_secrets


async def test_load_state_cannot_mutate_store(store):
    await store.update("plugin_a", expected_revision=0, config={"limit": 10})
    state = store.load()
    state.plugins["plugin_a"].config["limit"] = 999
    assert store.load().plugins["plugin_a"].config["limit"] == 10
