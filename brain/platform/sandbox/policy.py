from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

SandboxMode = Literal["shell", "strict_exec"]
EnforcementMode = Literal["os_enforced", "soft_fallback"]

DEFAULT_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
)

DEFAULT_SENSITIVE_HOME_SUBPATHS: tuple[str, ...] = (
    ".ssh",
    ".aws",
    ".kube",
    ".gnupg",
    ".config/gh",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".password-store",
    ".docker/config.json",
)


def default_denied_paths(home: Optional[str] = None) -> tuple[str, ...]:
    """Return expanded realpaths for sensitive credential directories/files."""
    base = os.path.expanduser(home if home is not None else "~")
    resolved: list[str] = []
    seen: set[str] = set()
    for rel in DEFAULT_SENSITIVE_HOME_SUBPATHS:
        candidate = os.path.realpath(os.path.join(base, rel))
        if candidate not in seen:
            seen.add(candidate)
            resolved.append(candidate)
    return tuple(resolved)


@dataclass(frozen=True)
class SandboxCapabilities:
    filesystem_write_isolation: bool = False
    filesystem_read_deny: bool = False
    network_isolation: bool = False
    process_tree_termination: bool = False
    memory_limit: bool = False


@dataclass(frozen=True)
class SandboxPolicy:
    cwd: str
    mode: SandboxMode = "shell"
    readable_paths: tuple[str, ...] = ()
    writable_paths: tuple[str, ...] = ()
    denied_paths: tuple[str, ...] = ()
    allow_network: bool = False
    allowed_hosts: tuple[str, ...] = ()
    executable_path: Optional[str] = None
    env_allowlist: tuple[str, ...] = DEFAULT_ENV_ALLOWLIST
    env_overrides: tuple[tuple[str, str], ...] = ()
    timeout_sec: int = 30
    max_output_bytes: int = 256 * 1024
    max_memory_mb: int = 1024
    max_fsize_bytes: int = 0
    strict_enforcement: bool = True
    merge_stderr: bool = True

    def with_default_denied(self, extra_denied: Sequence[str] = ()) -> "SandboxPolicy":
        merged = tuple(dict.fromkeys([*default_denied_paths(), *self.denied_paths, *extra_denied]))
        return SandboxPolicy(
            cwd=self.cwd,
            mode=self.mode,
            readable_paths=self.readable_paths,
            writable_paths=self.writable_paths,
            denied_paths=merged,
            allow_network=self.allow_network,
            allowed_hosts=self.allowed_hosts,
            executable_path=self.executable_path,
            env_allowlist=self.env_allowlist,
            env_overrides=self.env_overrides,
            timeout_sec=self.timeout_sec,
            max_output_bytes=self.max_output_bytes,
            max_memory_mb=self.max_memory_mb,
            max_fsize_bytes=self.max_fsize_bytes,
            strict_enforcement=self.strict_enforcement,
            merge_stderr=self.merge_stderr,
        )


@dataclass(frozen=True)
class SandboxExecutionResult:
    exit_code: int
    stdout: bytes
    stderr: bytes
    timed_out: bool
    backend_name: str
    enforcement_mode: EnforcementMode
    policy_denied_hint: bool = False


class SandboxUnavailableError(RuntimeError):
    """Raised when strict OS sandboxing is requested but no provider is available."""
