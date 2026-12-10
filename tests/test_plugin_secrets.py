from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field

import pytest

from brain.keychain import KeychainBackend
from brain.plugins.secrets import (
    PLUGIN_SECRET_SERVICE,
    PluginSecretError,
    PluginSecrets,
)


class FakeKeychainBackend:
    def __init__(self) -> None:
        self.available = True
        self.values: dict[str, str] = {}
        self.get_calls: list[str] = []
        self.set_calls: list[tuple[str, str]] = []
        self.delete_calls: list[str] = []
        self.get_error: Exception | None = None
        self.set_result = True
        self.delete_result = True
        self.delay = 0.0

    def is_available(self) -> bool:
        return self.available

    def get_secret(self, account: str) -> str | None:
        self.get_calls.append(account)
        if self.delay:
            threading.Event().wait(self.delay)
        if self.get_error:
            raise self.get_error
        return self.values.get(account)

    def set_secret(self, account: str, secret: str) -> bool:
        self.set_calls.append((account, secret))
        if not self.set_result:
            return False
        self.values[account] = secret
        return True

    def delete_secret(self, account: str) -> bool:
        self.delete_calls.append(account)
        if self.delete_result:
            self.values.pop(account, None)
        return self.delete_result


@dataclass
class FakeAppConfig:
    _secrets: list[str] = field(default_factory=list)

    def redact_secrets(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, "***REDACTED***")
        return text


async def test_stable_account_and_epoch_cache() -> None:
    backend = FakeKeychainBackend()
    backend.values["plugin_a:api_token"] = "resolved-token"
    secrets = PluginSecrets(backend=backend)

    assert await secrets.get("plugin_a", "api_token", config_epoch=3) == "resolved-token"
    assert await secrets.get("plugin_a", "api_token", config_epoch=3) == "resolved-token"
    assert backend.get_calls == ["plugin_a:api_token"]
    assert PLUGIN_SECRET_SERVICE == "com.qimingxing.plugin-secret"

    # Same plugin at another epoch must cold-read, not reuse a stale value.
    backend.values["plugin_a:api_token"] = "rotated-token"
    assert await secrets.get("plugin_a", "api_token", config_epoch=4) == "rotated-token"
    assert backend.get_calls == ["plugin_a:api_token", "plugin_a:api_token"]

    # Revisiting an older epoch must cold-read current Keychain, never stale cache.
    assert await secrets.get("plugin_a", "api_token", config_epoch=3) == "rotated-token"
    assert len(backend.get_calls) == 3


async def test_set_delete_clear_invalidate_and_register_with_app_config() -> None:
    backend = FakeKeychainBackend()
    config = FakeAppConfig()
    secrets = PluginSecrets(backend=backend, secret_registry=config)
    secrets.remember_field("plugin_a", "api_token")

    await secrets.set("plugin_a", "api_token", "first-token", config_epoch=0)
    assert backend.set_calls == [("plugin_a:api_token", "first-token")]
    assert "first-token" in config._secrets
    assert config.redact_secrets("token=first-token") == "token=***REDACTED***"
    assert await secrets.get("plugin_a", "api_token", config_epoch=1) == "first-token"

    await secrets.set("plugin_a", "api_token", "second-token", config_epoch=1)
    assert "second-token" in config._secrets
    assert await secrets.get("plugin_a", "api_token", config_epoch=2) == "second-token"
    # Repeated cold reads register once; old rotated values remain redactable.
    secrets.config_epoch = 2
    assert await secrets.get("plugin_a", "api_token", config_epoch=2) == "second-token"
    assert config._secrets.count("second-token") == 1
    assert "first-token" in config._secrets

    assert await secrets.delete("plugin_a", "api_token", config_epoch=2) is True
    assert await secrets.get("plugin_a", "api_token", config_epoch=3) is None

    await secrets.set("plugin_a", "other", "other-token", config_epoch=3)
    assert await secrets.clear("plugin_a", config_epoch=4) is True
    assert "plugin_a:other" not in backend.values
    assert await secrets.get("plugin_a", "api_token", config_epoch=5) is None


async def test_explicit_epoch_invalidation_and_callback_registration() -> None:
    backend = FakeKeychainBackend()
    backend.values["plugin_a:token"] = "callback-token"
    registered: list[str] = []
    secrets = PluginSecrets(backend=backend, redactor=lambda value: registered.append(value))

    assert await secrets.get("plugin_a", "token", config_epoch=0) == "callback-token"
    assert registered == ["callback-token"]
    secrets.config_epoch = 9
    assert await secrets.get("plugin_a", "token", config_epoch=9) == "callback-token"
    assert len(backend.get_calls) == 2


async def test_unavailable_backend_fails_closed_without_plaintext_fallback() -> None:
    backend = FakeKeychainBackend()
    backend.available = False
    secrets = PluginSecrets(backend=backend)

    with pytest.raises(PluginSecretError):
        await secrets.set("plugin_a", "token", "never-persist-this")
    with pytest.raises(PluginSecretError):
        await secrets.get("plugin_a", "token", config_epoch=0)
    with pytest.raises(PluginSecretError):
        await secrets.delete("plugin_a", "token", config_epoch=0)
    assert backend.set_calls == []
    assert backend.get_calls == []
    assert backend.delete_calls == []


async def test_backend_failures_and_missing_values_fail_closed() -> None:
    backend = FakeKeychainBackend()
    secrets = PluginSecrets(backend=backend)
    assert await secrets.get("plugin_a", "missing", config_epoch=0) is None

    backend.set_result = False
    with pytest.raises(PluginSecretError):
        await secrets.set("plugin_a", "token", "write-failure-value", config_epoch=0)
    assert "write-failure-value" not in repr(secrets)

    backend.delete_result = False
    with pytest.raises(PluginSecretError):
        await secrets.delete("plugin_a", "token", config_epoch=0)

    backend.get_error = RuntimeError("backend said sensitive-error-detail")
    with pytest.raises(PluginSecretError) as caught:
        await secrets.get("plugin_a", "token", config_epoch=0)
    assert "sensitive-error-detail" not in str(caught.value)
    assert "sensitive-error-detail" not in repr(secrets)


@pytest.mark.parametrize(
    ("plugin_id", "field_name"),
    [
        ("", "token"),
        ("plugin:a", "token"),
        ("plugin_a", ""),
        ("plugin_a", "token:other"),
        ("plugin_a", "../token"),
        ("plugin_a", "token\nother"),
    ],
)
async def test_invalid_account_components_are_rejected(plugin_id: str, field_name: str) -> None:
    backend = FakeKeychainBackend()
    secrets = PluginSecrets(backend=backend)
    with pytest.raises(PluginSecretError):
        await secrets.get(plugin_id, field_name, config_epoch=0)
    assert backend.get_calls == []


async def test_empty_secret_and_epoch_are_rejected() -> None:
    backend = FakeKeychainBackend()
    secrets = PluginSecrets(backend=backend)
    with pytest.raises(PluginSecretError):
        await secrets.set("plugin_a", "token", "", config_epoch=0)
    with pytest.raises(PluginSecretError):
        await secrets.get("plugin_a", "token", config_epoch=-1)
    with pytest.raises(PluginSecretError):
        await secrets.get("plugin_a", "token", config_epoch=True)
    assert backend.set_calls == []


async def test_cold_read_does_not_block_event_loop() -> None:
    backend = FakeKeychainBackend()
    backend.values["plugin_a:token"] = "slow-token"
    backend.delay = 0.15
    secrets = PluginSecrets(backend=backend)

    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        for _ in range(4):
            await asyncio.sleep(0.02)
            ticks += 1

    value, _ = await asyncio.wait_for(
        asyncio.gather(
            secrets.get("plugin_a", "token", config_epoch=0),
            ticker(),
        ),
        timeout=1.0,
    )
    assert value == "slow-token"
    assert ticks == 4


async def test_concurrent_cold_reads_share_one_backend_call() -> None:
    backend = FakeKeychainBackend()
    backend.values["plugin_a:token"] = "shared-token"
    backend.delay = 0.05
    secrets = PluginSecrets(backend=backend)
    values = await asyncio.gather(
        *(secrets.get("plugin_a", "token", config_epoch=2) for _ in range(5))
    )
    assert values == ["shared-token"] * 5
    assert backend.get_calls == ["plugin_a:token"]


async def test_explicit_epoch_change_invalidates_cached_values() -> None:
    backend = FakeKeychainBackend()
    backend.values["plugin_a:token"] = "epoch-token"
    secrets = PluginSecrets(backend=backend)
    assert await secrets.get("plugin_a", "token", config_epoch=0) == "epoch-token"
    secrets.config_epoch = 1
    assert await secrets.get("plugin_a", "token", config_epoch=1) == "epoch-token"
    assert len(backend.get_calls) == 2


async def test_registration_failure_fails_closed_and_compensates_set() -> None:
    backend = FakeKeychainBackend()

    def broken_redactor(value: str) -> None:
        raise RuntimeError(f"callback failed with {value}")

    secrets = PluginSecrets(backend=backend, redactor=broken_redactor)
    with pytest.raises(PluginSecretError) as caught:
        await secrets.set("plugin_a", "token", "must-not-escape", config_epoch=0)
    assert "must-not-escape" not in str(caught.value)
    assert "must-not-escape" not in backend.values.values()
    assert backend.delete_calls == ["plugin_a:token"]

    # A backend value is likewise unusable when it cannot be registered.
    backend.values["plugin_a:token"] = "cannot-register-this"
    with pytest.raises(PluginSecretError) as caught:
        await secrets.get("plugin_a", "token", config_epoch=1)
    assert "cannot-register-this" not in str(caught.value)
    with pytest.raises(PluginSecretError):
        await secrets.get("plugin_a", "token", config_epoch=1)
    assert len(backend.get_calls) == 2  # failed registration was not cached


async def test_short_secrets_are_rejected_instead_of_skipping_redaction() -> None:
    backend = FakeKeychainBackend()
    secrets = PluginSecrets(backend=backend)
    with pytest.raises(PluginSecretError):
        await secrets.set("plugin_a", "token", "abc", config_epoch=0)
    assert backend.set_calls == []

    backend.values["plugin_a:token"] = "abc"
    with pytest.raises(PluginSecretError):
        await secrets.get("plugin_a", "token", config_epoch=0)


async def test_repr_does_not_include_resolved_secret() -> None:
    backend = FakeKeychainBackend()
    backend.values["plugin_a:token"] = "super-sensitive-value"
    secrets = PluginSecrets(backend=backend)
    await secrets.get("plugin_a", "token", config_epoch=0)
    assert "super-sensitive-value" not in repr(secrets)
    assert "super-sensitive-value" not in str(secrets)


def test_backend_protocol_shape() -> None:
    # Compile-time-friendly assertion that the fake matches the injected seam.
    backend: KeychainBackend = FakeKeychainBackend()
    assert backend.is_available()
