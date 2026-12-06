from __future__ import annotations

import abc
import asyncio
import os
import signal
import sys
from typing import Callable, Dict, Mapping, Optional, Sequence

from brain.platform.sandbox.policy import (
    SandboxCapabilities,
    SandboxExecutionResult,
    SandboxPolicy,
)

_SECRET_ENV_SUBSTRINGS = (
    "API_KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "PASSWD",
    "PRIVATE_KEY",
    "CREDENTIAL",
)

_POLICY_DENIED_MARKERS = (
    b"operation not permitted",
    b"sandbox:",
    b"permission denied",
    b"access is denied",
)


def normalize_paths(paths: Sequence[str]) -> tuple[str, ...]:
    """Expand `~` and resolve symlinks deterministically while preserving order."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        text = str(raw or "").strip()
        if not text:
            continue
        resolved = os.path.realpath(os.path.expanduser(text))
        if resolved not in seen:
            seen.add(resolved)
            result.append(resolved)
    return tuple(result)


def build_sanitized_env(
    policy: SandboxPolicy,
    base_env: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Build a minimal environment stripped of API keys and host secrets."""
    source = os.environ if base_env is None else base_env
    allowed_upper = {name.upper() for name in policy.env_allowlist}
    sanitized: Dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper not in allowed_upper:
            continue
        if any(marker in upper for marker in _SECRET_ENV_SUBSTRINGS):
            continue
        sanitized[key] = str(value)
    if "PATH" not in sanitized and sys.platform != "win32":
        sanitized["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    for key, value in policy.env_overrides:
        sanitized[str(key)] = str(value)
    return sanitized


async def read_capped(
    stream: Optional[asyncio.StreamReader],
    cap: int,
) -> bytes:
    """Buffer at most `cap` bytes while draining the pipe so children never block."""
    if stream is None:
        return b""
    buf = bytearray()
    limit = max(1024, int(cap))
    while True:
        chunk = await stream.read(8192)
        if not chunk:
            break
        if len(buf) < limit:
            buf.extend(chunk[: limit - len(buf)])
    return bytes(buf)


def kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Terminate the child process group on POSIX, falling back to proc.kill()."""
    if proc.returncode is not None:
        return
    if sys.platform != "win32":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except ProcessLookupError:
            return
        except Exception:
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


def detect_policy_denied_hint(
    stdout: bytes,
    stderr: bytes,
    exit_code: int,
) -> bool:
    if exit_code == 0:
        return False
    combined = (stdout + b"\n" + stderr).lower()
    return any(marker in combined for marker in _POLICY_DENIED_MARKERS)


def posix_resource_limits(policy: SandboxPolicy) -> Optional[Callable[[], None]]:
    """Return a POSIX preexec_fn for strict_exec mode (None on Windows/shell)."""
    if sys.platform == "win32" or policy.mode != "strict_exec":
        return None
    import resource

    max_mem = max(64, int(policy.max_memory_mb)) * 1024 * 1024
    max_cpu = max(1, int(policy.timeout_sec))
    max_fsize = int(policy.max_fsize_bytes)

    def _apply() -> None:
        try:
            resource.setrlimit(resource.RLIMIT_AS, (max_mem, max_mem))
            resource.setrlimit(resource.RLIMIT_CPU, (max_cpu, max_cpu))
            if max_fsize > 0:
                resource.setrlimit(resource.RLIMIT_FSIZE, (max_fsize, max_fsize))
        except Exception:
            pass

    return _apply


class SandboxProvider(abc.ABC):
    """Cross-platform OS sandbox contract shared by macOS, Windows, and fallbacks."""

    name: str = "abstract"

    @abc.abstractmethod
    def is_available(self) -> bool:
        """Return True when the underlying OS isolation backend can execute."""

    @abc.abstractmethod
    def capabilities(self) -> SandboxCapabilities:
        """Declare which isolation guarantees this provider enforces."""

    @abc.abstractmethod
    async def execute_argv(
        self,
        argv: Sequence[str],
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        """Execute an argument vector under `policy`."""

    @abc.abstractmethod
    async def execute_shell(
        self,
        command: str,
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        """Execute a shell command string under `policy`."""
