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
        # 44 is macOS Security framework's errSecItemNotFound; deleting an
        # already-absent item must be idempotent (matching Windows DPAPI), so
        # uninstalling plugins with unconfigured secret fields succeeds cleanly.
        return proc.returncode in (0, 44)


class NoopKeychainBackend:
    """Fallback credential backend when no OS keystore is available."""

    def is_available(self) -> bool:
        return False

    def get_secret(self, account: str) -> Optional[str]:
        return None

    def set_secret(self, account: str, secret: str) -> bool:
        return False

    def delete_secret(self, account: str) -> bool:
        return False


def _win32_dpapi_protect(plaintext: bytes) -> bytes:
    """Encrypt bytes using Windows DPAPI (CryptProtectData, CurrentUser scope)."""
    import ctypes
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    buf = ctypes.create_string_buffer(plaintext)
    blob_in = _DATA_BLOB(len(plaintext), buf)
    blob_out = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
    ):
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _win32_dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Decrypt bytes using Windows DPAPI (CryptUnprotectData, CurrentUser scope)."""
    import ctypes
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    buf = ctypes.create_string_buffer(ciphertext)
    blob_in = _DATA_BLOB(len(ciphertext), buf)
    blob_out = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
    ):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


class WindowsDPAPICredentialBackend:
    """Zero-dependency Windows credential store backed by per-user DPAPI blobs."""

    def __init__(
        self,
        storage_dir: Optional[os.PathLike[str] | str] = None,
        *,
        protect_fn: Optional[object] = None,
        unprotect_fn: Optional[object] = None,
    ) -> None:
        from pathlib import Path
        from brain.platform.paths import get_default_credentials_dir

        self.storage_dir = (
            Path(storage_dir)
            if storage_dir is not None
            else get_default_credentials_dir(platform="win32")
        )
        self._protect = protect_fn or _win32_dpapi_protect
        self._unprotect = unprotect_fn or _win32_dpapi_unprotect
        self._injected = protect_fn is not None and unprotect_fn is not None

    def is_available(self) -> bool:
        if os.environ.get("QMX_DISABLE_KEYCHAIN", "").strip() in ("1", "true", "yes"):
            return False
        if self._injected:
            return True
        if sys.platform != "win32":
            return False
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        return True

    def _blob_path(self, account: str):
        safe = "".join(ch if (ch.isalnum() or ch in ("_", "-", ".")) else "_" for ch in account.strip())
        return self.storage_dir / f"{safe or 'provider'}.dpapi"

    def get_secret(self, account: str) -> Optional[str]:
        if not self.is_available() or not account:
            return None
        path = self._blob_path(account)
        if not path.is_file():
            return None
        try:
            raw = path.read_bytes()
            plain = self._unprotect(raw)  # type: ignore[operator]
            return plain.decode("utf-8").strip()
        except Exception as exc:
            logger.warning("Windows DPAPI read failed for %s: %s", account, exc)
            return None

    def set_secret(self, account: str, secret: str) -> bool:
        if not self.is_available() or not account or not secret:
            return False
        try:
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            encrypted = self._protect(secret.encode("utf-8"))  # type: ignore[operator]
            path = self._blob_path(account)
            tmp = path.with_suffix(".dpapi.tmp")
            tmp.write_bytes(encrypted)
            os.replace(tmp, path)
            return True
        except Exception as exc:
            logger.warning("Windows DPAPI write failed for %s: %s", account, exc)
            return False

    def delete_secret(self, account: str) -> bool:
        if not self.is_available() or not account:
            return False
        path = self._blob_path(account)
        try:
            if path.exists():
                path.unlink()
            return True
        except OSError:
            return False


def build_default_keychain_backend(platform: Optional[str] = None) -> KeychainBackend:
    target = (platform or sys.platform).strip().lower()
    if target in ("darwin", "macos"):
        return MacOSKeychainBackend()
    if target.startswith("win") or target == "nt":
        return WindowsDPAPICredentialBackend()
    return NoopKeychainBackend()


_default_backend: KeychainBackend = build_default_keychain_backend()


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
