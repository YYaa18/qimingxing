from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

from brain.platform.sandbox.policy import (
    SandboxCapabilities,
    SandboxExecutionResult,
    SandboxPolicy,
    SandboxUnavailableError,
)
from brain.platform.sandbox.provider import (
    SandboxProvider,
    build_sanitized_env,
    detect_policy_denied_hint,
    kill_process_tree,
    normalize_paths,
    posix_resource_limits,
    read_capped,
)

_SANDBOX_EXEC_PATH = Path("/usr/bin/sandbox-exec")


def _escape_sbpl(path: str) -> str:
    if any(ord(ch) < 32 for ch in path):
        raise ValueError(f"Sandbox path contains control characters: {path!r}")
    return path.replace("\\", "\\\\").replace('"', '\\"')


def _path_filter(path: str) -> str:
    """Emit an SBPL path matcher (`literal` for files, `subpath` for dirs/unknown)."""
    escaped = _escape_sbpl(path)
    if os.path.isfile(path):
        return f'(literal "{escaped}")'
    return f'(subpath "{escaped}")'


def compile_sbpl_profile(policy: SandboxPolicy) -> str:
    """Compile a platform-agnostic SandboxPolicy into a deterministic macOS SBPL profile.

    In Apple SBPL, later rules override earlier rules:
    - `strict_exec` starts with `(deny default)` and grants explicit read/write/exec rules.
    - `shell` starts with `(allow default)`, denies sensitive reads, denies all writes
      globally, then re-allows writes strictly inside `writable_paths` + `/dev/null`,
      and denies `network*` whenever `allow_network=False`.
    """
    writable = normalize_paths(policy.writable_paths)
    readable = normalize_paths(policy.readable_paths)
    denied = normalize_paths(policy.denied_paths)

    if policy.mode == "strict_exec":
        if not policy.executable_path:
            raise ValueError("strict_exec mode requires policy.executable_path")
        exe_real = os.path.realpath(os.path.expanduser(policy.executable_path))
        all_reads = normalize_paths([exe_real, *readable, *writable])
        read_lines = "\n".join(
            f'(allow file-read* (subpath "{_escape_sbpl(p)}"))' for p in all_reads
        )
        deny_lines = "\n".join(
            f"(deny file-read* {_path_filter(p)})" for p in denied
        )
        write_lines = "\n".join(
            f'(allow file-write* (subpath "{_escape_sbpl(p)}"))' for p in writable
        )
        net_line = "(allow network*)" if policy.allow_network else "(deny network*)"
        parts = [
            "(version 1)",
            "(deny default)",
            f'(allow process-exec (literal "{_escape_sbpl(exe_real)}"))',
            "(allow sysctl-read)",
            "(allow mach-lookup)",
            "(allow file-read-metadata)",
            '(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")',
            '  (literal "/etc/apache2/mime.types") (literal "/private/etc/apache2/mime.types")',
            '  (literal "/etc/mime.types") (literal "/private/etc/mime.types"))',
            read_lines,
            deny_lines,
            write_lines,
            net_line,
        ]
        return "\n".join(part for part in parts if part) + "\n"

    # `shell` mode: allow normal CLI execution while kernel-enforcing
    # sensitive-read denial, strict write whitelist, and optional network block.
    deny_read_lines = "\n".join(
        f"(deny file-read* {_path_filter(p)})" for p in denied
    )
    write_allow_lines = [
        '(allow file-write* (literal "/dev/null") (literal "/dev/tty") '
        '(literal "/dev/stdout") (literal "/dev/stderr"))'
    ]
    for path in writable:
        write_allow_lines.append(f'(allow file-write* (subpath "{_escape_sbpl(path)}"))')
    net_line = "" if policy.allow_network else "(deny network*)"
    parts = [
        "(version 1)",
        "(allow default)",
        deny_read_lines,
        "(deny file-write*)",
        "\n".join(write_allow_lines),
        net_line,
    ]
    return "\n".join(part for part in parts if part) + "\n"


class MacOSSeatbeltSandbox(SandboxProvider):
    """macOS kernel sandbox backed by `/usr/bin/sandbox-exec` (Seatbelt SBPL)."""

    name = "macos_seatbelt"

    def __init__(self, sandbox_exec_path: Path = _SANDBOX_EXEC_PATH) -> None:
        self._sandbox_exec = sandbox_exec_path

    def is_available(self) -> bool:
        return sys.platform == "darwin" and self._sandbox_exec.is_file()

    def capabilities(self) -> SandboxCapabilities:
        return SandboxCapabilities(
            filesystem_write_isolation=True,
            filesystem_read_deny=True,
            network_isolation=True,
            process_tree_termination=True,
            memory_limit=True,
        )

    async def execute_argv(
        self,
        argv: Sequence[str],
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        if not self.is_available():
            raise SandboxUnavailableError(
                f"macOS Seatbelt 不可用：{self._sandbox_exec} 不存在或当前平台非 macOS。"
            )
        profile = compile_sbpl_profile(policy)
        wrapped = [str(self._sandbox_exec), "-p", profile, *[str(a) for a in argv]]
        return await self._run(wrapped, policy)

    async def execute_shell(
        self,
        command: str,
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        return await self.execute_argv(["/bin/sh", "-c", command], policy)

    async def _run(
        self,
        wrapped_argv: Sequence[str],
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        cwd = os.path.realpath(os.path.expanduser(policy.cwd))
        env = build_sanitized_env(policy)
        timeout = max(1, int(policy.timeout_sec))
        preexec = posix_resource_limits(policy)

        proc: Optional[asyncio.subprocess.Process] = None
        stdout_task: Optional[asyncio.Task[bytes]] = None
        stderr_task: Optional[asyncio.Task[bytes]] = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *wrapped_argv,
                cwd=cwd,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=(
                    asyncio.subprocess.STDOUT
                    if policy.merge_stderr
                    else asyncio.subprocess.PIPE
                ),
                start_new_session=True,
                preexec_fn=preexec,
            )
            stdout_task = asyncio.create_task(
                read_capped(proc.stdout, policy.max_output_bytes)
            )
            stderr_task = (
                None
                if policy.merge_stderr
                else asyncio.create_task(
                    read_capped(proc.stderr, policy.max_output_bytes)
                )
            )
            waitables = [stdout_task, proc.wait()]
            if stderr_task is not None:
                waitables.append(stderr_task)
            try:
                await asyncio.wait_for(asyncio.gather(*waitables), timeout=timeout)
            except asyncio.TimeoutError:
                kill_process_tree(proc)
                for task in (stdout_task, stderr_task):
                    if task is not None and not task.done():
                        task.cancel()
                try:
                    await proc.wait()
                except Exception:
                    pass
                return SandboxExecutionResult(
                    exit_code=-1,
                    stdout=b"",
                    stderr=b"",
                    timed_out=True,
                    backend_name=self.name,
                    enforcement_mode="os_enforced",
                )
        except asyncio.CancelledError:
            if proc is not None:
                kill_process_tree(proc)
            for task in (stdout_task, stderr_task):
                if task is not None and not task.done():
                    task.cancel()
            if proc is not None:
                try:
                    await proc.wait()
                except Exception:
                    pass
            raise

        stdout_b = stdout_task.result() if stdout_task is not None else b""
        stderr_b = stderr_task.result() if stderr_task is not None else b""
        code = proc.returncode if proc.returncode is not None else -1
        return SandboxExecutionResult(
            exit_code=code,
            stdout=stdout_b,
            stderr=stderr_b,
            timed_out=False,
            backend_name=self.name,
            enforcement_mode="os_enforced",
            policy_denied_hint=detect_policy_denied_hint(stdout_b, stderr_b, code),
        )
