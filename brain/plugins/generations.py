"""Immutable plugin generations with atomic activation and rollback."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from brain.plugins.package import PackageFile, import_package, inspect_package

_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_METADATA_NAME = ".qmx-generation.json"


class GenerationError(RuntimeError):
    """Raised when a generation transaction cannot be completed safely."""


@dataclass(frozen=True)
class Generation:
    """An immutable installed package generation."""

    plugin_id: str
    digest: str
    path: Path
    created_at: float

    @property
    def generation_id(self) -> str:
        return self.digest[:12]


@dataclass(frozen=True)
class CurrentGeneration:
    """The atomically published current and retained previous generation."""

    generation: Generation
    previous_digest: str | None
    activated_at: float

    @property
    def digest(self) -> str:
        return self.generation.digest

    @property
    def path(self) -> Path:
        return self.generation.path


@dataclass(frozen=True)
class RepairReport:
    """Paths removed by startup orphan repair."""

    removed: tuple[str, ...]


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_json(path: Path) -> dict[str, object]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return {}
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise GenerationError("generation metadata must be a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise GenerationError("generation metadata exceeds size limit")
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GenerationError("generation metadata is unreadable or malformed") from exc
    finally:
        os.close(fd)
    if not isinstance(value, dict):
        raise GenerationError("generation metadata must be a JSON object")
    return value


def _atomic_json(path: Path, value: dict[str, object]) -> None:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(fd)
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        temporary.unlink(missing_ok=True)
        raise


class GenerationStore:
    """Manage one plugin's immutable generations beneath ``plugins_root``.

    A generation is published only after its complete tree and metadata have
    been fsynced. ``current.json`` is the sole activation pointer; activation and
    rollback replace it atomically and retain exactly one previous generation.
    Construction performs bounded startup orphan repair.
    """

    def __init__(self, plugins_root: Path, plugin_id: str, *, clock: Callable[[], float] = time.time) -> None:
        if not _PLUGIN_ID_RE.fullmatch(plugin_id):
            raise ValueError("plugin_id must be a safe lowercase namespace identifier")
        self.plugins_root = Path(plugins_root)
        self.plugin_id = plugin_id
        self.plugin_dir = self.plugins_root / plugin_id
        self.generations_dir = self.plugin_dir / "generations"
        self.current_path = self.plugin_dir / "current.json"
        self._clock = clock
        self._transaction_lock = threading.RLock()
        self._lock_depth = 0
        self.generations_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.plugin_dir, 0o700)
        os.chmod(self.generations_dir, 0o700)
        self.repair_orphans()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize same-host transactions on the private plugin lock file."""
        with self._transaction_lock:
            if self._lock_depth:
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
                return
            lock_path = self.plugin_dir / ".generation.lock"
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(lock_path, flags, 0o600)
            self._lock_depth = 1
            try:
                os.fchmod(fd, 0o600)
                try:
                    import fcntl
                except ImportError as exc:  # pragma: no cover - non-POSIX host
                    raise GenerationError("plugin generation locking is unavailable on this host") from exc
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                self._lock_depth = 0
                os.close(fd)

    def _now(self) -> float:
        return float(self._clock())

    def _generation_path(self, digest: str) -> Path:
        if not _DIGEST_RE.fullmatch(digest):
            raise GenerationError("generation digest must be a full lowercase SHA-256")
        return self.generations_dir / digest[:12]

    def _verify_generation(self, digest: str) -> Generation:
        path = self._generation_path(digest)
        metadata = _read_json(path / _METADATA_NAME)
        if metadata.get("format") != 1 or metadata.get("digest") != digest:
            raise GenerationError("generation metadata digest does not match its directory")
        created_at = metadata.get("created_at")
        if not isinstance(created_at, (int, float)):
            raise GenerationError("generation metadata has an invalid creation time")
        raw_files = metadata.get("files")
        if not isinstance(raw_files, list):
            raise GenerationError("generation metadata has an invalid file list")
        expected: dict[str, PackageFile] = {}
        for item in raw_files:
            if not isinstance(item, dict) or set(item) != {"path", "size_bytes", "sha256"}:
                raise GenerationError("generation metadata has a malformed file entry")
            file_path = item["path"]
            if not isinstance(file_path, str) or file_path in expected:
                raise GenerationError("generation metadata has an invalid file path")
            try:
                expected[file_path] = PackageFile(
                    file_path, int(item["size_bytes"]), str(item["sha256"])
                )
            except (TypeError, ValueError) as exc:
                raise GenerationError("generation metadata has a malformed file entry") from exc
        try:
            inspected = inspect_package(path)
        except ValueError as exc:
            raise GenerationError("generation failed package integrity validation") from exc
        actual = {item.path: item for item in inspected.files if item.path != _METADATA_NAME}
        if actual != expected:
            raise GenerationError("generation file digest or inventory does not match its metadata")
        return Generation(self.plugin_id, digest, path, float(created_at))

    def _load_current(self) -> CurrentGeneration | None:
        if not os.path.lexists(self.current_path):
            return None
        value = _read_json(self.current_path)
        if set(value) != {"format", "digest", "previous_digest", "activated_at"} or value.get("format") != 1:
            raise GenerationError("current generation pointer is malformed")
        digest = value.get("digest")
        previous = value.get("previous_digest")
        activated_at = value.get("activated_at")
        if not isinstance(digest, str) or not isinstance(activated_at, (int, float)):
            raise GenerationError("current generation pointer is malformed")
        if previous is not None and (not isinstance(previous, str) or not _DIGEST_RE.fullmatch(previous)):
            raise GenerationError("current generation pointer has an invalid previous digest")
        generation = self._verify_generation(digest)
        return CurrentGeneration(generation, previous, float(activated_at))

    def current(self) -> CurrentGeneration | None:
        """Return the verified active generation, or ``None`` before first install."""
        with self._locked():
            return self._load_current()

    def list_generations(self) -> tuple[Generation, ...]:
        """Return integrity-verified immutable generations in deterministic order."""
        with self._locked():
            generations: list[Generation] = []
            for path in sorted(self.generations_dir.iterdir()):
                if path.name.startswith(".") or not path.is_dir() or path.is_symlink():
                    continue
                metadata = _read_json(path / _METADATA_NAME)
                digest = metadata.get("digest")
                if isinstance(digest, str) and digest[:12] == path.name:
                    generations.append(self._verify_generation(digest))
            return tuple(generations)

    def install(self, source: Path, *, expected_digest: str | None = None, repair: bool = True) -> Generation:
        """Import, verify, and atomically activate a local directory or hardened ZIP."""
        with self._locked():
            imported = import_package(source, self.generations_dir / ".pending-install")
            temporary = self.generations_dir / ".pending-install"
            try:
                if expected_digest is not None and imported.digest != expected_digest:
                    raise GenerationError("package digest differs from the prepared digest")
                destination = self._generation_path(imported.digest)
                if os.path.lexists(destination):
                    generation = self._verify_generation(imported.digest)
                    return self._activate(generation, repair=repair)
                os.replace(temporary, destination)
                metadata = {
                    "format": 1,
                    "digest": imported.digest,
                    "created_at": self._now(),
                    "files": [
                        {"path": item.path, "size_bytes": item.size_bytes, "sha256": item.sha256}
                        for item in imported.files
                    ],
                }
                _atomic_json(destination / _METADATA_NAME, metadata)
                generation = self._verify_generation(imported.digest)
                return self._activate(generation, repair=repair)
            except BaseException:
                # A generation that was renamed but not fully recorded is never
                # published; startup repair will remove it as an orphan.
                raise
            finally:
                if temporary.is_dir() and not temporary.is_symlink():
                    shutil.rmtree(temporary)

    def _activate(self, generation: Generation, *, repair: bool = True) -> Generation:
        current = self._load_current()
        if current is not None and current.generation.digest == generation.digest:
            return generation
        previous = current.generation.digest if current is not None else None
        _atomic_json(
            self.current_path,
            {
                "format": 1,
                "digest": generation.digest,
                "previous_digest": previous,
                "activated_at": self._now(),
            },
        )
        if repair:
            self.repair_orphans()
        return generation

    def activate(self, digest: str, *, repair: bool = True) -> Generation:
        """Atomically activate an existing verified generation."""
        with self._locked():
            return self._activate(self._verify_generation(digest), repair=repair)

    def restore(self, current: CurrentGeneration) -> Generation:
        """Restore an exact prior activation pointer after a failed transaction.

        Unlike :meth:`activate`, this preserves the prior ``previous_digest`` and
        ``activated_at`` binding, so a failed update cannot become the next
        rollback target.
        """
        if not isinstance(current, CurrentGeneration):
            raise GenerationError("restore requires a CurrentGeneration snapshot")
        with self._locked():
            generation = self._verify_generation(current.generation.digest)
            if current.previous_digest is not None:
                self._verify_generation(current.previous_digest)
            _atomic_json(
                self.current_path,
                {
                    "format": 1,
                    "digest": current.generation.digest,
                    "previous_digest": current.previous_digest,
                    "activated_at": current.activated_at,
                },
            )
            self.repair_orphans()
            return generation

    def rollback(self, *, repair: bool = True) -> Generation:
        """Atomically switch to the retained previous generation."""
        with self._locked():
            current = self._load_current()
            if current is None or current.previous_digest is None:
                raise GenerationError("no previous generation is available for rollback")
            return self._activate(self._verify_generation(current.previous_digest), repair=repair)

    def repair_orphans(self) -> RepairReport:
        """Remove interrupted temporary files and non-retained orphan generations.

        If the activation pointer is missing or invalid, immutable generations
        are preserved for operator recovery; no generation is auto-activated.
        Temporary files are always safe to remove.
        """
        with self._locked():
            removed: list[str] = []
            for path in sorted(self.plugin_dir.iterdir()):
                if path.name.startswith(".current-"):
                    self._remove(path)
                    removed.append(path.name)
            try:
                current = self._load_current()
            except GenerationError:
                current = None
                invalid_pointer = True
            else:
                invalid_pointer = False
            retained = set()
            if current is not None:
                retained.add(current.generation.generation_id)
                if current.previous_digest is not None:
                    retained.add(current.previous_digest[:12])
            elif os.path.lexists(self.current_path):
                # Fail closed: an unreadable pointer cannot establish ownership
                # of any immutable generation.
                return RepairReport(tuple(removed))
            for path in sorted(self.generations_dir.iterdir()):
                if path.name.startswith("."):
                    self._remove(path)
                    removed.append(path.name)
                elif current is not None and path.name not in retained:
                    self._remove(path)
                    removed.append(path.name)
            if invalid_pointer:
                return RepairReport(tuple(removed))
            return RepairReport(tuple(removed))

    @staticmethod
    def _remove(path: Path) -> None:
        info = os.lstat(path)
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
