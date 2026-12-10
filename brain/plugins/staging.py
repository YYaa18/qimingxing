"""Digest-bound, single-use plugin staging with expiry and quota cleanup."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from brain.plugins.generations import Generation, GenerationStore
from brain.plugins.package import PackageLimits, import_package, inspect_package

_STAGING_ID_RE = re.compile(r"^stg_[0-9a-f]{32}$")
_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class StagingError(RuntimeError):
    """Raised when a staging or approval transaction is rejected."""


@dataclass(frozen=True)
class StagingRecord:
    """Public approval binding; the one-time challenge is returned only once."""

    staging_id: str
    plugin_id: str
    digest: str
    total_bytes: int
    permissions: dict[str, Any]
    host_version: str
    owner: str
    created_at: float
    expires_at: float
    path: Path
    trust_tier: str = "declarative"


@dataclass(frozen=True)
class StagingPreparation:
    """A staged package and its single-use approval challenge."""

    record: StagingRecord
    challenge: str

    @property
    def staging_id(self) -> str:
        return self.record.staging_id

    @property
    def digest(self) -> str:
        return self.record.digest


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise StagingError("permissions must be a finite JSON object") from exc


def _normalize_permissions(permissions: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(permissions, Mapping):
        raise StagingError("permissions must be a JSON object")
    raw = _canonical(dict(permissions))
    if len(raw) > 64 * 1024:
        raise StagingError("permissions exceed the staging binding size limit")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise StagingError("permissions must be a JSON object")
    return value


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class StagingStore:
    """Persist prepared packages and burn challenges exactly once on commit.

    Records are authenticated with a host-private HMAC key, so editing either
    the approval fields or the stored package cannot silently change what was
    approved. All paths and metadata are owner-only (0700/0600).
    """

    def __init__(
        self,
        root: Path,
        *,
        clock: Callable[[], float] = time.time,
        ttl_seconds: int = 900,
        max_staged_bytes: int = 256 * 1024 * 1024,
        max_staging_entries: int = 64,
    ) -> None:
        if ttl_seconds <= 0 or max_staged_bytes <= 0 or max_staging_entries <= 0:
            raise ValueError("staging TTL and quota limits must be positive")
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self._clock = clock
        self.ttl_seconds = ttl_seconds
        self.max_staged_bytes = max_staged_bytes
        self.max_staging_entries = max_staging_entries
        self._transaction_lock = threading.RLock()
        self._lock_depth = 0
        self._key = self._load_or_create_key()
        self.cleanup()

    def _now(self) -> float:
        return float(self._clock())

    def _load_or_create_key(self) -> bytes:
        path = self.root / ".staging-key"
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fchmod(fd, 0o600)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise StagingError("staging integrity key must be a regular file")
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    key = stream.read(33)
            finally:
                os.close(fd)
            if len(key) != 32:
                raise StagingError("staging integrity key is invalid")
            return key
        try:
            os.fchmod(fd, 0o600)
            key = secrets.token_bytes(32)
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(key)
                stream.flush()
                os.fsync(fd)
            _fsync_directory(self.root)
            return key
        finally:
            os.close(fd)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._transaction_lock:
            if self._lock_depth:
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
                return
            path = self.root / ".staging.lock"
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags, 0o600)
            self._lock_depth = 1
            try:
                os.fchmod(fd, 0o600)
                try:
                    import fcntl
                except ImportError as exc:  # pragma: no cover - non-POSIX host
                    raise StagingError("staging locking is unavailable on this host") from exc
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                self._lock_depth = 0
                os.close(fd)

    def _binding(self, record: Mapping[str, object]) -> bytes:
        return _canonical(
            {
                "plugin_id": record["plugin_id"],
                "digest": record["digest"],
                "permissions": record["permissions"],
                "host_version": record["host_version"],
                "owner": record["owner"],
                "trust_tier": record.get("trust_tier", "declarative"),
                "expires_at": record["expires_at"],
            }
        )

    def _mac(self, binding: bytes) -> str:
        return hmac.new(self._key, binding, hashlib.sha256).hexdigest()

    def _record_from_data(self, staging_id: str, path: Path, envelope: object) -> StagingRecord:
        if not isinstance(envelope, dict) or set(envelope) != {"record", "mac", "challenge_sha256"}:
            raise StagingError("staging record is malformed")
        record = envelope["record"]
        required = {
            "staging_id", "plugin_id", "digest", "total_bytes", "permissions",
            "host_version", "owner", "created_at", "expires_at",
        }
        if not isinstance(record, dict) or set(record) not in (required, required | {"trust_tier"}):
            raise StagingError("staging record is malformed")
        try:
            expected_mac = self._mac(self._binding(record))
        except (KeyError, TypeError, ValueError) as exc:
            raise StagingError("staging record binding is malformed") from exc
        if not isinstance(envelope["mac"], str) or not hmac.compare_digest(expected_mac, envelope["mac"]):
            raise StagingError("staging record integrity check failed")
        if not isinstance(record.get("staging_id"), str) or record["staging_id"] != staging_id:
            raise StagingError("staging record identity mismatch")
        if not isinstance(record.get("plugin_id"), str) or not _PLUGIN_ID_RE.fullmatch(record["plugin_id"]):
            raise StagingError("staging record has an invalid plugin id")
        if not isinstance(record.get("digest"), str) or not _DIGEST_RE.fullmatch(record["digest"]):
            raise StagingError("staging record has an invalid digest")
        if not isinstance(record.get("host_version"), str) or not record["host_version"]:
            raise StagingError("staging record has an invalid host version")
        if not isinstance(record.get("owner"), str) or not record["owner"]:
            raise StagingError("staging record has an invalid owner")
        if record.get("trust_tier", "declarative") not in {"declarative", "sandboxed", "in_process_trusted"}:
            raise StagingError("staging record has an invalid trust tier")
        if not isinstance(record.get("permissions"), dict):
            raise StagingError("staging record has invalid permissions")
        if not isinstance(record.get("total_bytes"), int) or record["total_bytes"] < 0:
            raise StagingError("staging record has an invalid size")
        if not isinstance(record.get("created_at"), (int, float)) or not isinstance(
            record.get("expires_at"), (int, float)
        ):
            raise StagingError("staging record has invalid timestamps")
        challenge_hash = envelope["challenge_sha256"]
        if not isinstance(challenge_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", challenge_hash):
            raise StagingError("staging record has an invalid challenge binding")
        return StagingRecord(
            staging_id=staging_id,
            plugin_id=record["plugin_id"],
            digest=record["digest"],
            total_bytes=record["total_bytes"],
            permissions=record["permissions"],
            host_version=record["host_version"],
            owner=record["owner"],
            created_at=float(record["created_at"]),
            expires_at=float(record["expires_at"]),
            path=path,
            trust_tier=str(record.get("trust_tier", "declarative")),
        )

    def _read_record(self, staging_id: str) -> StagingRecord | None:
        if not _STAGING_ID_RE.fullmatch(staging_id):
            return None
        path = self.root / staging_id
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise StagingError("staging entry is not a private directory")
        record_path = path / "record.json"
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(record_path, flags)
        except FileNotFoundError as exc:
            raise StagingError("staging record is missing") from exc
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise StagingError("staging record must be a regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(256 * 1024 + 1)
            if len(raw) > 256 * 1024:
                raise StagingError("staging record exceeds size limit")
            envelope = json.loads(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StagingError("staging record is unreadable or malformed") from exc
        finally:
            os.close(fd)
        return self._record_from_data(staging_id, path, envelope)

    def _read_challenge_hash(self, record: StagingRecord) -> str:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(record.path / "record.json", flags)
        try:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                envelope = json.load(stream)
            return str(envelope["challenge_sha256"])
        finally:
            os.close(fd)

    def get(self, staging_id: str) -> StagingRecord | None:
        """Return a verified pending record without consuming its challenge."""
        with self._locked():
            return self._read_record(staging_id)

    def prepare(
        self,
        source: Path,
        *,
        plugin_id: str,
        permissions: Mapping[str, Any],
        host_version: str,
        owner: str,
        trust_tier: str = "declarative",
        limits: PackageLimits = PackageLimits(),
    ) -> StagingPreparation:
        """Validate and stage a package, returning its one-time approval challenge."""
        if not _PLUGIN_ID_RE.fullmatch(plugin_id):
            raise StagingError("plugin_id must be a safe lowercase namespace identifier")
        if not isinstance(host_version, str) or not host_version or len(host_version) > 128:
            raise StagingError("host_version must be a non-empty bounded string")
        if not isinstance(owner, str) or not owner or len(owner) > 128:
            raise StagingError("owner must be a non-empty bounded string")
        if trust_tier not in {"declarative", "sandboxed", "in_process_trusted"}:
            raise StagingError("invalid trust tier")
        normalized_permissions = _normalize_permissions(permissions)
        with self._locked():
            self.cleanup()
            staging_id = f"stg_{secrets.token_hex(16)}"
            temporary = Path(tempfile.mkdtemp(prefix=".prepare-", dir=self.root))
            try:
                os.chmod(temporary, 0o700)
                package_path = temporary / "package"
                imported = import_package(source, package_path, limits=limits)
                if imported.total_bytes > self.max_staged_bytes:
                    raise StagingError("package exceeds staging byte quota")
                now = self._now()
                record = {
                    "staging_id": staging_id,
                    "plugin_id": plugin_id,
                    "digest": imported.digest,
                    "total_bytes": imported.total_bytes,
                    "permissions": normalized_permissions,
                    "host_version": host_version,
                    "owner": owner,
                    "trust_tier": trust_tier,
                    "created_at": now,
                    "expires_at": now + self.ttl_seconds,
                }
                challenge = secrets.token_urlsafe(32)
                envelope = {
                    "record": record,
                    "mac": self._mac(self._binding(record)),
                    "challenge_sha256": hashlib.sha256(challenge.encode("utf-8")).hexdigest(),
                }
                record_path = temporary / "record.json"
                fd = os.open(record_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(_canonical(envelope))
                    stream.flush()
                    os.fsync(fd)
                self._enforce_quota(incoming_bytes=imported.total_bytes)
                destination = self.root / staging_id
                os.replace(temporary, destination)
                _fsync_directory(self.root)
                public = self._record_from_data(staging_id, destination, envelope)
                return StagingPreparation(public, challenge)
            except BaseException:
                if temporary.exists():
                    shutil.rmtree(temporary)
                raise

    def _pending_records(self) -> list[StagingRecord]:
        records: list[StagingRecord] = []
        for path in self.root.iterdir():
            if _STAGING_ID_RE.fullmatch(path.name):
                record = self._read_record(path.name)
                if record is not None:
                    records.append(record)
        return records

    def _enforce_quota(self, *, incoming_bytes: int) -> None:
        records = sorted(self._pending_records(), key=lambda item: (item.created_at, item.staging_id))
        total = sum(item.total_bytes for item in records) + incoming_bytes
        remaining_count = len(records) + 1
        for record in records:
            if total <= self.max_staged_bytes and remaining_count <= self.max_staging_entries:
                break
            self._remove(record.path)
            total -= record.total_bytes
            remaining_count -= 1
        if total > self.max_staged_bytes or remaining_count > self.max_staging_entries:
            raise StagingError("staging quota exceeded")

    def cleanup(self) -> tuple[str, ...]:
        """Remove expired and consumed records, returning their staging ids."""
        with self._locked():
            now = self._now()
            removed: list[str] = []
            for path in sorted(self.root.iterdir()):
                if path.name.startswith(".prepare-"):
                    self._remove(path)
                    removed.append(path.name)
                    continue
                if not _STAGING_ID_RE.fullmatch(path.name):
                    continue
                record = self._read_record(path.name)
                if record is None:
                    continue
                if record.expires_at <= now or os.path.lexists(path / "consumed.json"):
                    self._remove(path)
                    removed.append(path.name)
            return tuple(removed)

    def _consume(self, record: StagingRecord, challenge: str) -> None:
        expected_hash = self._read_challenge_hash(record)
        actual_hash = hashlib.sha256(challenge.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(expected_hash, actual_hash):
            raise StagingError("approval challenge does not match this staging record")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(record.path / "consumed.json", flags, 0o600)
        except FileExistsError as exc:
            raise StagingError("staging challenge has already been consumed") from exc
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"{}\n")
                stream.flush()
                os.fsync(fd)
        except BaseException:
            (record.path / "consumed.json").unlink(missing_ok=True)
            raise

    def commit(
        self,
        staging_id: str,
        challenge: str,
        *,
        digest: str,
        permissions: Mapping[str, Any],
        host_version: str,
        owner: str,
        generations: GenerationStore,
        repair: bool = True,
    ) -> Generation:
        """Verify every approval binding, burn the challenge, and publish a generation."""
        if not isinstance(challenge, str) or not challenge:
            raise StagingError("approval challenge is required")
        normalized_permissions = _normalize_permissions(permissions)
        with self._locked():
            record = self._read_record(staging_id)
            if record is None:
                raise StagingError("staging record does not exist")
            if record.expires_at <= self._now():
                raise StagingError("staging record has expired")
            if record.digest != digest:
                raise StagingError("package digest does not match the approval binding")
            if record.permissions != normalized_permissions:
                raise StagingError("permissions do not match the approval binding")
            if record.host_version != host_version:
                raise StagingError("host version does not match the approval binding")
            if record.owner != owner:
                raise StagingError("owner does not match the approval binding")
            if generations.plugin_id != record.plugin_id:
                raise StagingError("generation store plugin id does not match the approval binding")
            package_path = record.path / "package"
            try:
                inspected = inspect_package(package_path)
            except ValueError as exc:
                raise StagingError("staged package failed integrity validation") from exc
            if inspected.digest != record.digest or inspected.total_bytes != record.total_bytes:
                raise StagingError("staged package digest differs from the approval binding")
            self._consume(record, challenge)
            return generations.install(package_path, expected_digest=record.digest, repair=repair)

    @staticmethod
    def _remove(path: Path) -> None:
        info = os.lstat(path)
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
