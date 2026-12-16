"""Fail-closed, epoch-bound secret access for sandboxed plugins.

The process cache is deliberately independent from provider-key fallback behavior:
a plugin secret is either read from secure OS storage or the operation fails.
Resolved values are registered only with the caller-supplied redaction boundary.
"""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Callable
from typing import Any

from brain.keychain import (
    KeychainBackend,
    MacOSKeychainBackend,
    NoopKeychainBackend,
    WindowsDPAPICredentialBackend,
)

PLUGIN_SECRET_SERVICE = "com.qimingxing.plugin-secret"
_COMPONENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class PluginSecretError(RuntimeError):
    """A deterministic secret error that never includes backend details/values."""


def _validate_component(value: str, *, label: str) -> str:
    if not isinstance(value, str) or not _COMPONENT_RE.fullmatch(value):
        raise PluginSecretError(f"Invalid plugin secret {label}")
    return value


def _build_default_backend() -> KeychainBackend:
    if sys.platform == "darwin":
        return MacOSKeychainBackend(service=PLUGIN_SECRET_SERVICE)
    if sys.platform.startswith("win"):
        return WindowsDPAPICredentialBackend()
    return NoopKeychainBackend()


class PluginSecrets:
    """Async plugin secret accessor with ``(plugin_id, config_epoch)`` caching.

    ``secret_registry`` may be an AppConfig-compatible object exposing a mutable
    ``_secrets`` list. Alternatively, ``redactor`` is called with each resolved
    value so the owner can update its own registry. Neither the backend nor any
    global redactor is mutated by this class.
    """

    def __init__(
        self,
        *,
        backend: KeychainBackend | None = None,
        redactor: Callable[[str], Any] | None = None,
        secret_registry: Any = None,
    ) -> None:
        if redactor is not None and not callable(redactor):
            raise TypeError("redactor must be callable")
        self._backend = backend if backend is not None else _build_default_backend()
        self._redactor = redactor
        self._registry = secret_registry
        if secret_registry is not None and not isinstance(
            getattr(secret_registry, "_secrets", None), list
        ):
            raise TypeError("secret_registry must expose an AppConfig-compatible _secrets list")
        self._cache: dict[tuple[str, int], dict[str, str]] = {}
        self._locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._fields: dict[str, set[str]] = {}
        self._config_epoch = 0

    def __repr__(self) -> str:
        return f"PluginSecrets(service={PLUGIN_SECRET_SERVICE!r}, cached_fields={sum(len(fields) for fields in self._cache.values())})"

    __str__ = __repr__

    @property
    def config_epoch(self) -> int:
        return self._config_epoch

    @config_epoch.setter
    def config_epoch(self, value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise PluginSecretError("Invalid config_epoch")
        if value != self._config_epoch:
            self._config_epoch = value
            self._invalidate()

    @staticmethod
    def account(plugin_id: str, field_name: str) -> str:
        """Return the stable, generation-independent Keychain/DPAPI account."""
        plugin = _validate_component(plugin_id, label="plugin_id")
        field = _validate_component(field_name, label="field_name")
        return f"{plugin}:{field}"

    def _invalidate(self, plugin_id: str | None = None) -> None:
        stale = [key for key in self._cache if plugin_id is None or key[0] == plugin_id]
        for key in stale:
            self._cache.pop(key, None)
        if plugin_id is None:
            self._locks.clear()
        else:
            for key in [key for key in self._locks if key[0] == plugin_id]:
                self._locks.pop(key, None)

    async def _require_available(self) -> None:
        try:
            available = await asyncio.to_thread(self._backend.is_available)
        except Exception:
            raise PluginSecretError("Plugin secret storage is unavailable") from None
        if not available:
            raise PluginSecretError("Plugin secret storage is unavailable")

    def _register(self, secret: str) -> None:
        if len(secret) < 4:
            raise PluginSecretError("Plugin secret is too short for guaranteed redaction")
        try:
            if self._redactor is not None:
                self._redactor(secret)
            elif self._registry is not None:
                if secret not in self._registry._secrets:
                    self._registry._secrets.append(secret)
        except Exception:
            raise PluginSecretError("Plugin secret redaction registration failed") from None

    async def get(
        self,
        plugin_id: str,
        field_name: str,
        *,
        config_epoch: int = 0,
    ) -> str | None:
        account = self.account(plugin_id, field_name)
        if isinstance(config_epoch, bool) or not isinstance(config_epoch, int) or config_epoch < 0:
            raise PluginSecretError("Invalid config_epoch")
        key = (plugin_id, config_epoch)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            fields = self._cache.get(key)
            if fields is not None and field_name in fields:
                return fields[field_name]
            # Retain only the latest epoch for this plugin. An older epoch can
            # be revisited after rollback, but must re-read current secure storage.
            for old_key in [old for old in self._cache if old[0] == plugin_id and old != key]:
                self._cache.pop(old_key, None)
            await self._require_available()
            try:
                value = await asyncio.to_thread(self._backend.get_secret, account)
            except Exception:
                raise PluginSecretError("Plugin secret read failed") from None
            if value is None:
                return None
            if not isinstance(value, str) or len(value) < 4:
                raise PluginSecretError("Plugin secret read failed")
            try:
                self._register(value)
            except PluginSecretError:
                self._cache.pop(key, None)
                raise
            self._cache.setdefault(key, {})[field_name] = value
            return value

    async def set(
        self,
        plugin_id: str,
        field_name: str,
        secret: str,
        *,
        config_epoch: int = 0,
    ) -> None:
        account = self.account(plugin_id, field_name)
        if isinstance(config_epoch, bool) or not isinstance(config_epoch, int) or config_epoch < 0:
            raise PluginSecretError("Invalid config_epoch")
        if not isinstance(secret, str) or len(secret) < 4:
            raise PluginSecretError("Plugin secret must contain at least four characters")
        await self._require_available()
        try:
            stored = await asyncio.to_thread(self._backend.set_secret, account, secret)
        except Exception:
            raise PluginSecretError("Plugin secret write failed") from None
        if stored is not True:
            raise PluginSecretError("Plugin secret write failed")
        self._fields.setdefault(plugin_id, set()).add(field_name)
        self._invalidate(plugin_id)
        self.config_epoch = max(self.config_epoch, config_epoch) + 1
        try:
            self._register(secret)
        except PluginSecretError:
            # The value reached secure storage but cannot safely be consumed.
            # Compensate best-effort and never return it to the caller.
            try:
                await asyncio.to_thread(self._backend.delete_secret, account)
            except Exception:
                pass
            self._invalidate(plugin_id)
            raise

    async def delete(
        self,
        plugin_id: str,
        field_name: str,
        *,
        config_epoch: int = 0,
    ) -> bool:
        account = self.account(plugin_id, field_name)
        if isinstance(config_epoch, bool) or not isinstance(config_epoch, int) or config_epoch < 0:
            raise PluginSecretError("Invalid config_epoch")
        await self._require_available()
        try:
            deleted = await asyncio.to_thread(self._backend.delete_secret, account)
        except Exception:
            raise PluginSecretError("Plugin secret delete failed") from None
        if deleted is not True:
            raise PluginSecretError("Plugin secret delete failed")
        self._invalidate(plugin_id)
        self.config_epoch = max(self.config_epoch, config_epoch) + 1
        return True

    async def clear(self, plugin_id: str, *, config_epoch: int = 0) -> bool:
        """Delete every cached field belonging to *plugin_id*.

        The Keychain protocol has no enumeration operation; callers must register
        declared secret fields via :meth:`remember_field` for uninstall cleanup.
        """
        plugin = _validate_component(plugin_id, label="plugin_id")
        if isinstance(config_epoch, bool) or not isinstance(config_epoch, int) or config_epoch < 0:
            raise PluginSecretError("Invalid config_epoch")
        await self._require_available()
        try:
            results = await asyncio.gather(
                *(
                    asyncio.to_thread(self._backend.delete_secret, self.account(plugin, field))
                    for field in sorted(self._fields.get(plugin, ()))
                )
            )
        except Exception:
            raise PluginSecretError("Plugin secret clear failed") from None
        if any(result is not True for result in results):
            raise PluginSecretError("Plugin secret clear failed")
        self._invalidate(plugin)
        self.config_epoch = max(self.config_epoch, config_epoch) + 1
        return True

    def remember_field(self, plugin_id: str, field_name: str) -> None:
        """Remember a declared field so :meth:`clear` can remove it on uninstall."""
        plugin = _validate_component(plugin_id, label="plugin_id")
        self.account(plugin, field_name)
        self._fields.setdefault(plugin, set()).add(field_name)


# Specification-facing name; both names refer to the same accessor implementation.
PluginSecretAccessor = PluginSecrets
