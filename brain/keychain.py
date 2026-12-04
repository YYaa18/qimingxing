"""macOS Keychain storage for provider API keys with graceful SQLite fallback.

When active on macOS (outside pytest / headless CI), API keys are stored in
the user's login Keychain under service ``com.qimingxing.provider-api-key``
and SQLite stores only the sentinel ``keychain:<provider_id>``.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from typing import Optional, Protocol

logger = logging.getLogger("qimingxing.keychain")

KEYCHAIN_SERVICE = "com.qimingxing.provider-api-key"
KEYCHAIN_SENTINEL_PREFIX = "keychain:"
_SECURITY_BIN = "/usr/bin/security"


class KeychainBackend(Protocol):
    def is_available(self) -> bool: ...
    def get_secret(self, account: str) -> Optional[str]: ...
    def set_secret(self, account: str, secret: str) -> bool: ...
    def delete_secret(self, account: str) -> bool: ...


class MacOSKeychainBackend:
    """Zero-dependency macOS Keychain client via ``/usr/bin/security``."""

    def __init__(self, service: str = KEYCHAIN_SERVICE, timeout: float = 3.0) -> None:
        self.service = service
        self.timeout = timeout

    def is_available(self) -> bool:
        if sys.platform != "darwin":
            return False
        if os.environ.get("QMX_DISABLE_KEYCHAIN", "").strip() in ("1", "true", "yes"):
            return False
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        return os.path.isfile(_SECURITY_BIN)

    def get_secret(self, account: str) -> Optional[str]:
        if not self.is_available() or not account:
            return None
        try:
            proc = subprocess.run(
                [
                    _SECURITY_BIN,
                    "find-generic-password",
                    "-s",
                    self.service,
                    "-a",
                    account,
                    "-w",
                ],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()

    def set_secret(self, account: str, secret: str) -> bool:
        if not self.is_available() or not account or not secret:
            return False
        try:
            proc = subprocess.run(
                [
                    _SECURITY_BIN,
                    "add-generic-password",
                    "-U",
                    "-s",
                    self.service,
                    "-a",
                    account,
                    "-w",
                    secret,
                ],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("Keychain write failed for %s: %s", account, exc)
            return False
        return proc.returncode == 0

    def delete_secret(self, account: str) -> bool:
        if not self.is_available() or not account:
            return False
        try:
            proc = subprocess.run(
                [
                    _SECURITY_BIN,
                    "delete-generic-password",
                    "-s",
                    self.service,
                    "-a",
                    account,
                ],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.returncode == 0


_default_backend: KeychainBackend = MacOSKeychainBackend()


def is_keychain_sentinel(value: str) -> bool:
    return isinstance(value, str) and value.startswith(KEYCHAIN_SENTINEL_PREFIX)


def make_keychain_sentinel(provider_id: str) -> str:
    return f"{KEYCHAIN_SENTINEL_PREFIX}{provider_id}"


def store_provider_key(
    provider_id: str,
    api_key: str,
    *,
    backend: Optional[KeychainBackend] = None,
) -> str:
    """Store *api_key* in Keychain if available; return the value to persist in SQLite."""
    clean = str(api_key or "").strip()
    if not clean:
        return ""
    if is_keychain_sentinel(clean):
        return clean
    client = backend or _default_backend
    if client.is_available() and client.set_secret(provider_id, clean):
        return make_keychain_sentinel(provider_id)
    return clean


def resolve_provider_key(
    provider_id: str,
    stored_value: str,
    *,
    backend: Optional[KeychainBackend] = None,
) -> str:
    """Resolve a SQLite ``api_key`` column value, fetching from Keychain if sentinel."""
    raw = str(stored_value or "").strip()
    if not raw:
        return ""
    if not is_keychain_sentinel(raw):
        return raw
    account = raw[len(KEYCHAIN_SENTINEL_PREFIX) :].strip() or provider_id
    client = backend or _default_backend
    secret = client.get_secret(account)
    return str(secret or "").strip()


def delete_provider_key(
    provider_id: str,
    *,
    backend: Optional[KeychainBackend] = None,
) -> bool:
    client = backend or _default_backend
    return client.delete_secret(provider_id)
