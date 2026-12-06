from __future__ import annotations

import asyncio
import os
import sys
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
    posix_resource_limits,
    read_capped,
)


class NoopSandboxProvider(SandboxProvider):
    """Controlled non-OS fallback (never permitted when strict_enforcement=True)."""

    name = "noop"

    def is_available(self) -> bool:
        return True

    def capabilities(self) -> SandboxCapabilities:
        return SandboxCapabilities(
            filesystem_write_isolation=False,
            filesystem_read_deny=False,
            network_isolation=False,
            process_tree_termination=(sys.platform != "win32"),
            memory_limit=(sys.platform != "win32"),
        )

    async def execute_argv(
        self,
        argv: Sequence[str],
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        if policy.strict_enforcement:
            raise SandboxUnavailableError(
                "strict_enforcement=True 已禁止使用无内核隔离的 NoopSandboxProvider。"
            )
        return await self._run(argv=argv, shell_command=None, policy=policy)

    async def execute_shell(
        self,
        command: str,
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        if policy.strict_enforcement:
            raise SandboxUnavailableError(
                "strict_enforcement=True 已禁止使用无内核隔离的 NoopSandboxProvider。"
            )
        return await self._run(argv=None, shell_command=command, policy=policy)

    async def _run(
        self,
        *,
        argv: Optional[Sequence[str]],
        shell_command: Optional[str],
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        cwd = os.path.realpath(os.path.expanduser(policy.cwd))
        env = build_sanitized_env(policy)
        timeout = max(1, int(policy.timeout_sec))
        preexec = posix_resource_limits(policy)
        stderr_pipe = (
            asyncio.subprocess.STDOUT
            if policy.merge_stderr
            else asyncio.subprocess.PIPE
        )
        kwargs = {
            "cwd": cwd,
            "env": env,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": stderr_pipe,
        }
        if sys.platform != "win32":
            kwargs["start_new_session"] = True
            if preexec is not None:
                kwargs["preexec_fn"] = preexec

        proc: Optional[asyncio.subprocess.Process] = None
        stdout_task: Optional[asyncio.Task[bytes]] = None
        stderr_task: Optional[asyncio.Task[bytes]] = None
        try:
            if shell_command is not None:
                proc = await asyncio.create_subprocess_shell(shell_command, **kwargs)
            else:
                proc = await asyncio.create_subprocess_exec(
                    *[str(a) for a in (argv or ())], **kwargs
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
                    enforcement_mode="soft_fallback",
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
            enforcement_mode="soft_fallback",
            policy_denied_hint=detect_policy_denied_hint(stdout_b, stderr_b, code),
        )
