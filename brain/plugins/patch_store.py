"""Optimistic, atomic persistence for per-plugin activation and user config.

The YAML file contains metadata, ordinary config and keychain sentinels only.
Secret values are written through :class:`PluginSecrets`; there is no plaintext
fallback and no secret is included in exceptions or public representations.
"""

from __future__ import annotations

import asyncio
import copy
import fcntl
import os
import re
import stat
import tempfile
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from brain.plugins.manifest import (
    PLUGIN_ID_PATTERN,
    SECRET_SENTINEL_PREFIX,
    QmxPluginManifest,
    PluginManifestError,
    UniqueKeyLoader,
    _delete_path,
    _get_path,
    _set_path,
    _strict_json,
    secret_sentinel,
)
from brain.plugins.secrets import PluginSecretError, PluginSecrets

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
UNSET = object()
MAX_PATCH_BYTES = 4 * 1024 * 1024


class PluginPatchError(RuntimeError):
    """A patch transaction was rejected or could not be persisted."""


class PluginPatchConflict(PluginPatchError):
    """The caller's expected revision is stale (HTTP 409 at the API layer)."""


class PluginPatch(BaseModel):
    """One plugin's persisted activation/config state."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    enabled: bool = False
    approved_sha256: str | None = None
    approved_permissions: dict[str, Any] | None = None
    config: dict[str, Any] = Field(default_factory=dict)

    @field_validator("approved_sha256")
    @classmethod
    def validate_digest(cls, value: str | None) -> str | None:
        if value is not None and not _DIGEST_RE.fullmatch(value):
            raise ValueError("approved_sha256 must be a lowercase SHA-256 digest")
        return value

    @field_validator("approved_permissions")
    @classmethod
    def validate_permissions_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        clean = _strict_json(value, label="plugin patch approved_permissions")
        if not isinstance(clean, dict):
            raise ValueError("plugin patch approved_permissions must be an object")
        return clean

    @field_validator("config")
    @classmethod
    def validate_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        clean = _strict_json(value, label="plugin patch config")
        if not isinstance(clean, dict):
            raise ValueError("plugin patch config must be an object")
        return clean


class PluginPatchState(BaseModel):
    """Revisioned snapshot returned by :meth:`PluginPatchStore.load`."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    revision: int = Field(ge=0)
    plugins: dict[str, PluginPatch] = Field(default_factory=dict)


@dataclass
class PluginPatchUpdate:
    """Successful transaction result; use ``state`` for the new revision."""

    state: PluginPatchState
    plugin: PluginPatch
    previous_epoch: int
    epoch: int

    @property
    def revision(self) -> int:
        return self.state.revision

    def __repr__(self) -> str:
        return f"PluginPatchUpdate(revision={self.revision}, epoch={self.epoch})"


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _empty_state() -> PluginPatchState:
    return PluginPatchState(revision=0, plugins={})


class PluginPatchStore:
    """Persist ``plugins.patch.yaml`` under an app-private plugin directory.

    All synchronous filesystem work is intentionally kept in the synchronous
    mutation API. The kernel should call ``update`` via ``asyncio.to_thread``
    when it must not block its event loop. Secret backends are asynchronous and
    are awaited before the atomic file replacement.
    """

    def __init__(self, root: str | Path, *, secrets: PluginSecrets | None = None) -> None:
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self.path = self.root / "plugins.patch.yaml"
        self._lock_path = self.root / ".plugins.patch.lock"
        self._secrets = secrets if secrets is not None else PluginSecrets()
        self._thread_lock = threading.RLock()
        self._async_lock = asyncio.Lock()
        self._secret_fields: dict[str, set[str]] = {}
        self._epoch = 0
        # Create a private lock file without truncating an existing one.
        fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)

    @property
    def epoch(self) -> int:
        return self._epoch

    @property
    def revision(self) -> int:
        """Fresh revision for REST/kernel optimistic-lock callers."""
        return self.load().revision

    def __repr__(self) -> str:
        return f"PluginPatchStore(path={str(self.path)!r}, epoch={self._epoch})"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize same-host readers/writers; flock protects other processes."""
        with self._thread_lock:
            fd = os.open(self._lock_path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    @staticmethod
    def _decode(raw: bytes) -> PluginPatchState:
        try:
            value = yaml.load(raw.decode("utf-8"), Loader=UniqueKeyLoader)
        except (UnicodeDecodeError, yaml.YAMLError, PluginManifestError):
            raise PluginPatchError("Plugin patch file is malformed") from None
        if value is None:
            return _empty_state()
        try:
            state = PluginPatchState.model_validate(_strict_json(value, label="plugin patch"))
        except (ValidationError, PluginManifestError):
            raise PluginPatchError("Plugin patch file has invalid metadata") from None
        if not isinstance(state.plugins, dict):
            raise PluginPatchError("Plugin patch plugins must be an object")
        for plugin_id in state.plugins:
            if not re.fullmatch(PLUGIN_ID_PATTERN, plugin_id):
                raise PluginPatchError("Plugin patch contains an invalid plugin id")
        return state

    def _read_unlocked(self) -> PluginPatchState:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags)
        except FileNotFoundError:
            return _empty_state()
        except OSError:
            raise PluginPatchError("Plugin patch path is unreadable or unsafe") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise PluginPatchError("Plugin patch path must be a regular file")
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(MAX_PATCH_BYTES + 1)
            if len(raw) > MAX_PATCH_BYTES:
                raise PluginPatchError("Plugin patch file exceeds the size limit")
        finally:
            os.close(fd)
        state = self._decode(raw)
        for plugin_id, patch in state.plugins.items():
            for path, value in _sentinel_fields(patch.config).items():
                try:
                    expected = secret_sentinel(plugin_id, path)
                except PluginManifestError:
                    raise PluginPatchError("Plugin patch contains an invalid secret field") from None
                if value != expected:
                    raise PluginPatchError("Plugin patch contains a sentinel with the wrong identity")
                self._secret_fields.setdefault(plugin_id, set()).add(path)
        return state

    def load(self) -> PluginPatchState:
        """Read a fresh, validated snapshot (never a cached revision)."""
        with self._locked():
            return self._read_unlocked()

    @staticmethod
    def _encode(state: PluginPatchState) -> bytes:
        # JSON is a YAML subset; safe_dump preserves explicit YAML readability.
        value = state.model_dump(mode="json")
        payload = yaml.safe_dump(value, sort_keys=True, allow_unicode=True).encode("utf-8")
        if len(payload) > MAX_PATCH_BYTES:
            raise PluginPatchError("Plugin patch exceeds the size limit")
        return payload

    def _write_unlocked(self, state: PluginPatchState) -> None:
        payload = self._encode(state)
        fd, name = tempfile.mkstemp(prefix=".plugins.patch-", dir=self.root)
        temporary = Path(name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(fd)
            os.replace(temporary, self.path)
            _fsync_directory(self.root)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            temporary.unlink(missing_ok=True)
            raise

    def approved(self, plugin_id: str) -> str | None:
        """Return the user-approved package digest, if one is recorded."""
        _validate_plugin_id(plugin_id)
        return self.load().plugins.get(plugin_id, PluginPatch()).approved_sha256

    def public_config(self, manifest: QmxPluginManifest) -> dict[str, Any]:
        """Return defaults + patch with secret values replaced by ``********``."""
        patch = self.load().plugins.get(manifest.id, PluginPatch())
        return manifest.masked_config(patch.config)

    async def update(
        self,
        plugin_id: str,
        *,
        expected_revision: int,
        enabled: bool | None = None,
        approved_sha256: str | None | object = UNSET,
        approved_permissions: Mapping[str, Any] | None | object = UNSET,
        config: Mapping[str, Any] | None = None,
        secret_values: Mapping[str, str] | None = None,
        clear_secrets: tuple[str, ...] = (),
        manifest: QmxPluginManifest | None = None,
        epoch: int | None = None,
    ) -> PluginPatchUpdate:
        """Atomically update metadata/config and corresponding secure secrets.

        ``config`` replaces the non-secret user layer. A secret field may be
        supplied as its canonical sentinel to bind an existing keychain value;
        actual plaintext must be passed through ``secret_values``. ``None``
        leaves the field untouched. ``clear_secrets`` removes both the sentinel
        and the stored value. No manifest is needed for metadata-only updates,
        but supplying it enables schema validation and complete uninstall cleanup.
        """
        _validate_plugin_id(plugin_id)
        _validate_epoch(epoch)
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 0:
            raise PluginPatchError("expected_revision must be a non-negative integer")
        if enabled is not None and not isinstance(enabled, bool):
            raise PluginPatchError("enabled must be boolean")
        if approved_sha256 is not UNSET and approved_sha256 is not None and (not isinstance(approved_sha256, str) or not _DIGEST_RE.fullmatch(approved_sha256)):
            raise PluginPatchError("approved_sha256 must be a lowercase SHA-256 digest")
        if config is not None and not isinstance(config, Mapping):
            raise PluginPatchError("config must be an object")
        if secret_values is not None and not isinstance(secret_values, Mapping):
            raise PluginPatchError("secret_values must be an object")
        if not isinstance(clear_secrets, tuple) or any(not isinstance(item, str) for item in clear_secrets):
            raise PluginPatchError("clear_secrets must be a tuple of field paths")
        if len(set(clear_secrets)) != len(clear_secrets):
            raise PluginPatchError("clear_secrets contains duplicates")
        if config is not None:
            config = _strict_json(config, label="plugin patch config")
        secrets_input = _strict_json(secret_values or {}, label="secret_values")
        if any(not isinstance(value, str) or len(value) < 4 for value in secrets_input.values()):
            raise PluginPatchError("Secret values must contain at least four characters")

        if manifest is not None:
            if manifest.id != plugin_id:
                raise PluginPatchError("Manifest id does not match the patch target")
            declared = set(manifest.secret_fields)
            unknown = (set(secrets_input) | set(clear_secrets)) - declared
            if unknown:
                raise PluginPatchError("Secret update names an undeclared field")
            for path in manifest.secret_fields:
                self._secrets.remember_field(plugin_id, path)
        else:
            declared = set(self._secret_fields.get(plugin_id, ()))

        async with self._async_lock:
            with self._locked():
                before = self._read_unlocked()
                if before.revision != expected_revision:
                    raise PluginPatchConflict(f"Plugin patch revision conflict: expected {expected_revision}, current {before.revision}")
                previous = before.plugins.get(plugin_id, PluginPatch())
                # This lock is intentionally held while awaiting a backend call;
                # no other in-process writer can interleave a revision. Backend
                # latency is bounded by PluginSecrets and never occurs per call.
                new_config = copy.deepcopy(previous.config) if config is None else copy.deepcopy(dict(config))
                cleared = set(clear_secrets)
                bound = set(secrets_input) | cleared
                for path in declared:
                    present, value = _get_path(new_config, path)
                    if present and value is not None:
                        if not isinstance(value, str) or not value.startswith(SECRET_SENTINEL_PREFIX):
                            raise PluginPatchError("Secret fields must use keychain sentinels")
                        if value != secret_sentinel(plugin_id, path):
                            raise PluginPatchError("Secret field sentinel has the wrong identity")
                        bound.add(path)
                for path in secrets_input:
                    if _get_path(new_config, path)[0]:
                        existing = _get_path(new_config, path)[1]
                        if existing != secret_sentinel(plugin_id, path):
                            raise PluginPatchError("Secret update requires a canonical keychain sentinel")
                    _set_path(new_config, path, secret_sentinel(plugin_id, path))
                for path in cleared:
                    if path in secrets_input:
                        raise PluginPatchError("A secret cannot be set and cleared in one update")
                    _delete_path(new_config, path)

                if manifest is not None:
                    # Validate the complete user layer plus defaults without ever
                    # substituting the actual secret into persistent data.
                    try:
                        manifest.compose_config(new_config)
                    except PluginManifestError:
                        raise PluginPatchError("Plugin config failed schema validation") from None
                new_patch = previous.model_copy(update={
                    "enabled": previous.enabled if enabled is None else enabled,
                    "approved_sha256": previous.approved_sha256 if approved_sha256 is UNSET else approved_sha256,
                    "approved_permissions": (
                        previous.approved_permissions
                        if approved_permissions is UNSET
                        else (dict(approved_permissions) if isinstance(approved_permissions, Mapping) else None)
                    ),
                    "config": new_config,
                })
                try:
                    new_patch = PluginPatch.model_validate(new_patch.model_dump())
                except ValidationError:
                    raise PluginPatchError("Invalid plugin patch update") from None

                previous_epoch = self._secrets.config_epoch
                operation_epoch = max(previous_epoch, self._epoch, epoch or 0)
                # Snapshot old values for best-effort compensation if persistence fails.
                old_values: dict[str, str | None] = {}
                touched = sorted(set(secrets_input) | cleared | {path for path in declared if _get_path(previous.config, path)[0] and not _get_path(new_config, path)[0]})
                for path in touched:
                    old_values[path] = await self._secrets.get(plugin_id, path, config_epoch=operation_epoch)
                try:
                    for path, value in secrets_input.items():
                        await self._secrets.set(plugin_id, path, value, config_epoch=operation_epoch)
                    for path in sorted(cleared):
                        await self._secrets.delete(plugin_id, path, config_epoch=operation_epoch)
                    state = before.model_copy(update={
                        "revision": before.revision + 1,
                        "plugins": {**before.plugins, plugin_id: new_patch},
                    })
                    self._write_unlocked(state)
                except PluginSecretError:
                    await self._compensate(plugin_id, old_values)
                    raise
                except PluginPatchError:
                    await self._compensate(plugin_id, old_values)
                    raise
                except OSError:
                    await self._compensate(plugin_id, old_values)
                    raise PluginPatchError("Plugin patch could not be persisted atomically") from None
                self._epoch = self._secrets.config_epoch
                self._secret_fields.setdefault(plugin_id, set()).update(declared | bound)
                return PluginPatchUpdate(state=state, plugin=new_patch, previous_epoch=previous_epoch, epoch=self._epoch)

    async def _compensate(self, plugin_id: str, old_values: Mapping[str, str | None]) -> None:
        for path, old in old_values.items():
            try:
                if old is None:
                    await self._secrets.delete(plugin_id, path, config_epoch=self._epoch)
                else:
                    await self._secrets.set(plugin_id, path, old, config_epoch=self._epoch)
            except PluginSecretError:
                # Persistence was not acknowledged; expose the original failure.
                # The next epoch never reuses stale secret cache entries.
                break

    async def delete_plugin(self, plugin_id: str, *, expected_revision: int, manifest: QmxPluginManifest | None = None) -> PluginPatchUpdate:
        """Remove persisted state and clear declared/keychain-bound secrets."""
        _validate_plugin_id(plugin_id)
        if manifest is not None and manifest.id != plugin_id:
            raise PluginPatchError("Manifest id does not match the patch target")
        async with self._async_lock:
            with self._locked():
                before = self._read_unlocked()
                if before.revision != expected_revision:
                    raise PluginPatchConflict(f"Plugin patch revision conflict: expected {expected_revision}, current {before.revision}")
                if plugin_id not in before.plugins and not self._secret_fields.get(plugin_id):
                    # Still advance the revision so a stale caller cannot replay
                    # a delete against a future incarnation of the same id.
                    state = before.model_copy(update={"revision": before.revision + 1})
                    self._write_unlocked(state)
                    return PluginPatchUpdate(state, PluginPatch(), self._secrets.config_epoch, self._secrets.config_epoch)
                previous = before.plugins.get(plugin_id, PluginPatch())
                fields = set(self._secret_fields.get(plugin_id, ()))
                fields.update(path for path, _ in _sentinel_fields(previous.config).items())
                if manifest is not None:
                    fields.update(manifest.secret_fields)
                for path in fields:
                    self._secrets.remember_field(plugin_id, path)
                old_values = {
                    path: await self._secrets.get(plugin_id, path, config_epoch=max(self._secrets.config_epoch, self._epoch))
                    for path in sorted(fields)
                }
                try:
                    await self._secrets.clear(plugin_id, config_epoch=max(self._secrets.config_epoch, self._epoch))
                except PluginSecretError:
                    await self._compensate(plugin_id, old_values)
                    raise
                try:
                    plugins = dict(before.plugins)
                    plugins.pop(plugin_id, None)
                    state = before.model_copy(update={"revision": before.revision + 1, "plugins": plugins})
                    self._write_unlocked(state)
                except (OSError, PluginPatchError) as exc:
                    await self._compensate(plugin_id, old_values)
                    if isinstance(exc, PluginPatchError):
                        raise
                    raise PluginPatchError("Plugin patch could not be persisted atomically") from None
                self._epoch = self._secrets.config_epoch
                self._secret_fields.pop(plugin_id, None)
                return PluginPatchUpdate(state, PluginPatch(), self._secrets.config_epoch, self._epoch)

    async def resolve_config(self, manifest: QmxPluginManifest, epoch: int) -> dict[str, Any]:
        """Resolve Layer-1/2 config and secrets at an explicit frozen epoch.

        Missing secure values fail closed: no default, plaintext fallback or
        sentinel string is ever returned as a usable secret.
        """
        _validate_epoch(epoch)
        patch = self.load().plugins.get(manifest.id)
        # Kernel disable resolves the final config before disposing the fiber;
        # activation state is enforced by the kernel, not by config projection.
        values = copy.deepcopy(patch.config) if patch is not None else {}
        try:
            composed = manifest.compose_config(values)
        except PluginManifestError:
            raise PluginPatchError("Stored plugin config is invalid for this manifest") from None
        self._secrets.config_epoch = epoch
        for path in manifest.secret_fields:
            present, _ = _get_path(composed, path)
            if not present:
                continue
            self._secrets.remember_field(manifest.id, path)
            value = await self._secrets.get(manifest.id, path, config_epoch=epoch)
            if value is None:
                raise PluginSecretError("A required plugin secret is missing from secure storage")
            _set_path(composed, path, value)
        # Validate again after resolving secrets, excluding secret validation by
        # replacing them with their canonical sentinels for the schema pass.
        safe = copy.deepcopy(composed)
        for path in manifest.secret_fields:
            if _get_path(safe, path)[0]:
                _set_path(safe, path, secret_sentinel(manifest.id, path))
        try:
            manifest.validate_config(safe)
        except PluginManifestError:
            raise PluginPatchError("Resolved plugin config is invalid") from None
        return composed


def _validate_plugin_id(plugin_id: str) -> None:
    if not isinstance(plugin_id, str) or not re.fullmatch(PLUGIN_ID_PATTERN, plugin_id):
        raise PluginPatchError("Invalid plugin id")


def _validate_epoch(epoch: int | None) -> None:
    if epoch is not None and (isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0):
        raise PluginPatchError("epoch must be a non-negative integer")


def _sentinel_fields(values: Mapping[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}

    def walk(node: Any, prefix: str) -> None:
        if isinstance(node, Mapping):
            for key, value in node.items():
                path = f"{prefix}.{key}" if prefix else key
                if isinstance(value, str) and value.startswith(SECRET_SENTINEL_PREFIX):
                    result[path] = value
                elif isinstance(value, Mapping):
                    walk(value, path)

    walk(values, "")
    return result


__all__ = [
    "PluginPatch",
    "PluginPatchConflict",
    "PluginPatchError",
    "PluginPatchState",
    "PluginPatchStore",
    "PluginPatchUpdate",
    "SECRET_SENTINEL_PREFIX",
]
