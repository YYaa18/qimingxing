"""Windows local platform adapter for Host Capabilities.

Provides native PowerShell / Explorer implementations for clipboard reading,
desktop file actions (reveal/open/copy), and Explorer selection inspection,
while returning structured `not_supported` results for Apple-only apps.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from protocol.models import HostCapabilityErrorCode

from brain.platform.adapters import (
    HostCapabilityResult,
    LocalPlatformAdapter,
    _run_subprocess_capture,
)
from brain.platform.process import detached_popen_kwargs

PowerShellRunner = Callable[
    [Sequence[str], float], Awaitable[Tuple[int, str, str]]
]

_PS_EXPLORER_SELECTION = (
    "$shell = New-Object -ComObject Shell.Application; "
    "$out = @(); "
    "foreach ($w in $shell.Windows()) { "
    "  try { "
    "    $sel = $w.Document.SelectedItems(); "
    "    foreach ($item in $sel) { if ($item.Path) { $out += [string]$item.Path } } "
    "  } catch {} "
    "}; "
    "$out | ConvertTo-Json -Compress"
)


def _escape_powershell_single_quoted(value: str) -> str:
    """Escape a string for safe inclusion inside PowerShell single quotes ('...')."""
    return value.replace("'", "''")


def build_windows_desktop_action_command(
    action: str, abs_path: str
) -> Tuple[List[str], bool]:
    """Build Windows command argv and background flag for a validated desktop action."""
    if action == "reveal":
        return ["explorer.exe", f"/select,{abs_path}"], True
    if action == "copy_file":
        escaped = _escape_powershell_single_quoted(abs_path)
        return [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            f"Set-Clipboard -LiteralPath '{escaped}'",
        ], False
    # Both `open_external` and `quick_look` open via Explorer shell association
    # without invoking cmd.exe (eliminating cmd metacharacter injection).
    return ["explorer.exe", abs_path], True


class WindowsLocalAdapter(LocalPlatformAdapter):
    """Windows local fallback isolating PowerShell / Explorer subprocess calls."""

    def __init__(
        self,
        *,
        runner: Optional[PowerShellRunner] = None,
        popen_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._runner = runner
        self._popen_fn = popen_fn or subprocess.Popen

    async def invoke(
        self,
        capability: str,
        args: Dict[str, Any],
        *,
        timeout_sec: float = 8.0,
    ) -> HostCapabilityResult:
        if capability == "clipboard.read":
            return await self._read_clipboard(timeout_sec=min(float(timeout_sec), 3.0))
        if capability == "desktop.get_selection":
            return await self._get_desktop_selection(timeout_sec=float(timeout_sec))
        if capability == "desktop.action":
            return await self._execute_desktop_action(args, timeout_sec=float(timeout_sec))
        return HostCapabilityResult(
            ok=False,
            error_code="not_supported",
            error_message=(
                f"本地 Windows 适配器暂不支持 `{capability}`，"
                "请通过在线桌面宿主或对应 MCP 服务提供该能力。"
            ),
            source="local",
        )

    async def _run_argv(
        self,
        argv: Sequence[str],
        *,
        timeout_sec: float,
        missing_message: str,
        timeout_message: str,
    ) -> Tuple[int, str, str]:
        if self._runner is not None:
            return await self._runner(argv, timeout_sec)
        return await _run_subprocess_capture(
            argv,
            timeout_sec=timeout_sec,
            missing_message=missing_message,
            timeout_message=timeout_message,
        )

    async def _read_clipboard(self, *, timeout_sec: float = 3.0) -> HostCapabilityResult:
        argv = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-Clipboard -Raw",
        ]
        rc, out_s, err_s = await self._run_argv(
            argv,
            timeout_sec=max(0.2, float(timeout_sec)),
            missing_message="当前环境未找到 powershell.exe（仅 Windows 可用）。",
            timeout_message=f"读取 Windows 剪贴板超时 (>{timeout_sec:.1f}s)",
        )
        if rc != 0:
            code: HostCapabilityErrorCode = (
                "not_supported"
                if rc == 127
                else "timeout"
                if rc == 124
                else "execution_failed"
            )
            return HostCapabilityResult(
                ok=False,
                error_code=code,
                error_message=err_s if rc in (124, 127) else f"Get-Clipboard 失败: {err_s[:120]}",
                source="local",
            )
        return HostCapabilityResult(ok=True, data={"text": out_s}, source="local")

    async def _get_desktop_selection(
        self, *, timeout_sec: float = 8.0
    ) -> HostCapabilityResult:
        argv = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; {_PS_EXPLORER_SELECTION}",
        ]
        rc, out_s, err_s = await self._run_argv(
            argv,
            timeout_sec=max(0.5, float(timeout_sec)),
            missing_message="当前环境未找到 powershell.exe（仅 Windows 可用）。",
            timeout_message=f"读取资源管理器选中项超时（>{timeout_sec:.1f}s）。",
        )
        if rc != 0:
            code: HostCapabilityErrorCode = (
                "not_supported"
                if rc == 127
                else "timeout"
                if rc == 124
                else "execution_failed"
            )
            return HostCapabilityResult(
                ok=False,
                error_code=code,
                error_message=err_s or "读取资源管理器选中项失败。",
                source="local",
            )
        raw_text = out_s.strip()
        paths: List[str] = []
        if raw_text:
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, str) and parsed.strip():
                    paths = [parsed.strip()]
                elif isinstance(parsed, list):
                    paths = [str(p).strip() for p in parsed if str(p).strip()]
            except json.JSONDecodeError:
                paths = [line.strip() for line in raw_text.splitlines() if line.strip()]
        return HostCapabilityResult(ok=True, data={"paths": paths}, source="local")

    async def _execute_desktop_action(
        self, args: Dict[str, Any], *, timeout_sec: float = 8.0
    ) -> HostCapabilityResult:
        act = str(args.get("action") or "").strip().lower()
        abs_str = str(args.get("path") or "").strip()
        if act not in ("quick_look", "copy_file", "reveal", "open_external") or not abs_str:
            return HostCapabilityResult(
                ok=False,
                error_code="invalid_args",
                error_message=f"非法的桌面动作参数: action={act!r}",
                source="local",
            )

        argv, background = build_windows_desktop_action_command(act, abs_str)
        if background:
            try:
                self._popen_fn(
                    argv,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **detached_popen_kwargs(platform="win32"),
                )
            except FileNotFoundError:
                return HostCapabilityResult(
                    ok=False,
                    error_code="not_supported",
                    error_message=f"当前环境未找到系统命令 `{argv[0]}`。",
                    source="local",
                )
            except Exception as exc:
                return HostCapabilityResult(
                    ok=False,
                    error_code="execution_failed",
                    error_message=f"{type(exc).__name__}: {exc}",
                    source="local",
                )
            return HostCapabilityResult(
                ok=True,
                data={"status": "ok", "action": act, "path": abs_str},
                source="local",
            )

        rc, _, err_s = await self._run_argv(
            argv,
            timeout_sec=max(0.5, float(timeout_sec)),
            missing_message=f"当前环境未找到系统命令 `{argv[0]}`。",
            timeout_message=f"执行桌面动作 `{act}` 超时（>{timeout_sec:.1f}s）。",
        )
        if rc != 0:
            code: HostCapabilityErrorCode = (
                "not_supported"
                if rc == 127
                else "timeout"
                if rc == 124
                else "execution_failed"
            )
            return HostCapabilityResult(
                ok=False,
                error_code=code,
                error_message=err_s or f"执行桌面动作 `{act}` 失败。",
                source="local",
            )
        return HostCapabilityResult(
            ok=True,
            data={"status": "ok", "action": act, "path": abs_str},
            source="local",
        )
