from __future__ import annotations

from typing import Sequence

from brain.platform.sandbox.policy import (
    SandboxCapabilities,
    SandboxExecutionResult,
    SandboxPolicy,
    SandboxUnavailableError,
)
from brain.platform.sandbox.provider import SandboxProvider


class WindowsSandboxProvider(SandboxProvider):
    """Windows OS sandbox contract & migration stub.

    Planned Win32 implementation (drop-in replacement requiring zero changes to
    `shell_tool.py`, `python_sandbox.py`, or `worker_runner.py`):
    1. Process tree & memory cap:
       - `CreateJobObjectW` + `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` + `JobMemoryLimit`
         mapped from `policy.max_memory_mb`.
    2. Filesystem write isolation & sensitive-read denial:
       - `CreateAppContainerProfile` / `CreateRestrictedToken` + temporary ACL
         write grants restricted strictly to `normalize_paths(policy.writable_paths)`.
    3. Network isolation:
       - AppContainer omits `SECURITY_CAPABILITY_INTERNET_CLIENT` by default;
         attach it only when `policy.allow_network is True`.
    """

    name = "windows_sandbox"

    def is_available(self) -> bool:
        return False

    def capabilities(self) -> SandboxCapabilities:
        return SandboxCapabilities(
            filesystem_write_isolation=False,
            filesystem_read_deny=False,
            network_isolation=False,
            process_tree_termination=False,
            memory_limit=False,
        )

    async def execute_argv(
        self,
        argv: Sequence[str],
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        raise SandboxUnavailableError(
            "WindowsSandboxProvider 尚未完成 Win32 AppContainer / Job Object 实现，"
            "在 strict_enforcement=True 下拒绝降级裸跑。"
        )

    async def execute_shell(
        self,
        command: str,
        policy: SandboxPolicy,
    ) -> SandboxExecutionResult:
        raise SandboxUnavailableError(
            "WindowsSandboxProvider 尚未完成 Win32 AppContainer / Job Object 实现，"
            "在 strict_enforcement=True 下拒绝降级裸跑。"
        )
