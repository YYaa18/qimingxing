from __future__ import annotations

import sys
from typing import Optional

from brain.platform.sandbox.macos_seatbelt import (
    MacOSSeatbeltSandbox,
    compile_sbpl_profile,
)
from brain.platform.sandbox.noop import NoopSandboxProvider
from brain.platform.sandbox.policy import (
    DEFAULT_ENV_ALLOWLIST,
    DEFAULT_SENSITIVE_HOME_SUBPATHS,
    EnforcementMode,
    SandboxCapabilities,
    SandboxExecutionResult,
    SandboxMode,
    SandboxPolicy,
    SandboxUnavailableError,
    default_denied_paths,
)
from brain.platform.sandbox.provider import (
    SandboxProvider,
    build_sanitized_env,
    normalize_paths,
)
from brain.platform.sandbox.windows_provider import WindowsSandboxProvider


def resolve_sandbox_provider(
    policy: SandboxPolicy,
    *,
    platform_name: Optional[str] = None,
    allow_soft_fallback: bool = False,
) -> SandboxProvider:
    """Resolve the active OS sandbox provider with fail-closed semantics."""
    plat = (platform_name or sys.platform).lower()
    candidate: Optional[SandboxProvider] = None
    if plat == "darwin":
        candidate = MacOSSeatbeltSandbox()
    elif plat.startswith("win"):
        candidate = WindowsSandboxProvider()

    if candidate is not None and candidate.is_available():
        return candidate

    if policy.strict_enforcement and not allow_soft_fallback:
        raise SandboxUnavailableError(
            f"当前平台 ({plat}) 缺少可用的 OS 级沙箱后端，"
            "strict_enforcement=True 已拒绝降级为无沙箱执行。"
        )
    return NoopSandboxProvider()


__all__ = [
    "DEFAULT_ENV_ALLOWLIST",
    "DEFAULT_SENSITIVE_HOME_SUBPATHS",
    "EnforcementMode",
    "MacOSSeatbeltSandbox",
    "NoopSandboxProvider",
    "SandboxCapabilities",
    "SandboxExecutionResult",
    "SandboxMode",
    "SandboxPolicy",
    "SandboxProvider",
    "SandboxUnavailableError",
    "WindowsSandboxProvider",
    "build_sanitized_env",
    "compile_sbpl_profile",
    "default_denied_paths",
    "normalize_paths",
    "resolve_sandbox_provider",
]
