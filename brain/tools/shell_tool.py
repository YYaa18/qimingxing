from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import sys
import tempfile
from typing import Any, Dict, Optional

from brain.config import ShellToolConfig
from brain.platform.sandbox import (
    SandboxPolicy,
    SandboxUnavailableError,
    default_denied_paths,
    resolve_sandbox_provider,
)
from brain.platform.sandbox.provider import (
    kill_process_tree as _kill_process_group,
    read_capped as _read_capped,
)
from brain.tools.base import Tool, ToolExecutionContext, ToolResult, truncate_head_tail
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.shell")

_CHAIN_OR_REDIRECT_TOKENS = (";", "&&", "||", "|", ">", "<", "`", "$(", "\n", "\r")
_SENSITIVE_PATH_RE = re.compile(
    r"(\.ssh/|id_rsa|id_ed25519|id_ecdsa|\.aws/|\.kube/|\.docker/config\.json|"
    r"\.config/gh/|\.npmrc|\.pypirc|\.netrc|\.gnupg/|\.password-store/|"
    r"config\.yaml|\.env\b)",
    re.IGNORECASE,
)
# Hard cap on what a single command may buffer; the visible truncation to
# max_output_chars happens later. Reading continues so the child never blocks.
_MAX_CAPTURE_BYTES = 256 * 1024
_MUTATING_BINARIES = {
    "rm",
    "rmdir",
    "mv",
    "cp",
    "chmod",
    "chown",
    "chgrp",
    "kill",
    "pkill",
    "killall",
    "tee",
    "curl",
    "wget",
    "dd",
    "truncate",
    "unlink",
    "ln",
    "sh",
    "bash",
    "zsh",
    "osascript",
}
_MUTATING_GIT_SUBCMDS = {
    "push",
    "reset",
    "checkout",
    "switch",
    "clean",
    "commit",
    "rebase",
    "merge",
    "cherry-pick",
    "restore",
}


class ShellTool(Tool):
    name = "shell_exec"
    description = (
        "在本机受控工作目录执行命令行操作（支持只读查看、运行测试脚本或调用本机已安装的通用 CLI 工具）。"
        "高危破坏或读取密钥命令会被硬拦截；写入/执行/外部 CLI 会触发用户审批确认。"
    )
    default_risk: RiskLevel = "confirm"
    parameters_schema = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "要执行的单条 Shell 命令字符串",
            },
            "cwd": {
                "type": "string",
                "description": "可选工作目录，默认使用系统配置根目录",
            },
        },
        "required": ["command"],
    }

    def __init__(self, config: ShellToolConfig) -> None:
        self.config = config
        self._blocked_res = [
            re.compile(pat, re.IGNORECASE) for pat in (config.blocked_patterns or []) if pat
        ]
        self._safe_prefixes = [s.strip() for s in (config.safe_commands or []) if s.strip()]

    def _resolve_cwd(self, raw_cwd: Optional[str]) -> str:
        chosen = (raw_cwd or self.config.default_cwd or "~").strip()
        expanded = os.path.abspath(os.path.expanduser(chosen))
        return expanded

    def _workspace_root(self) -> str:
        return os.path.realpath(self._resolve_cwd(None))

    def _paths_escape_root(self, cmd: str, root: str) -> bool:
        """True when a path-like token resolves outside the workspace root."""
        try:
            tokens = shlex.split(cmd)
        except ValueError:
            return True
        root_real = os.path.realpath(root)
        for token in tokens:
            probe = token
            if probe.startswith("--") and "=" in probe:
                probe = probe.split("=", 1)[1]
            if not probe or probe.startswith("-"):
                continue
            if not (probe.startswith(("/", "~", "./", "../")) or "/" in probe):
                continue
            expanded = os.path.realpath(os.path.expanduser(probe))
            if expanded != root_real and not expanded.startswith(root_real + os.sep):
                return True
        return False

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        cmd = str(arguments.get("command") or "").strip()
        if not cmd:
            return "blocked"
        if _SENSITIVE_PATH_RE.search(cmd):
            return "blocked"
        for pat in self._blocked_res:
            if pat.search(cmd):
                return "blocked"

        # SAFE only for simple single readonly commands with no shell chaining/redirection
        if any(tok in cmd for tok in _CHAIN_OR_REDIRECT_TOKENS):
            return "confirm"

        # Default-deny: a "safe" prefix may only read inside the workspace.
        root = self._workspace_root()
        if self._paths_escape_root(cmd, root):
            return "confirm"
        requested_cwd = os.path.realpath(self._resolve_cwd(arguments.get("cwd")))
        if requested_cwd != root and not requested_cwd.startswith(root + os.sep):
            return "confirm"

        lower_cmd = cmd.lower()
        for prefix in self._safe_prefixes:
            lp = prefix.lower()
            if lower_cmd == lp or lower_cmd.startswith(lp + " "):
                return "safe"
        return "confirm"

    def is_concurrency_safe(self, arguments: Dict[str, Any]) -> bool:
        """Only commands that already classify as SAFE may join a read batch."""
        return self.classify_risk(arguments) == "safe"

    def approval_scope_key(self, arguments: Dict[str, Any]) -> Optional[str]:
        """Bind remember_for_session to a narrow non-mutating command prefix; disable for mutating ops."""
        cmd = str(arguments.get("command") or "").strip()
        if not cmd or self.classify_risk(arguments) == "blocked":
            return None
        if any(tok in cmd for tok in _CHAIN_OR_REDIRECT_TOKENS):
            return None
        try:
            tokens = shlex.split(cmd)
        except ValueError:
            return None
        if not tokens:
            return None

        prog = os.path.basename(tokens[0]).lower()
        if prog in _MUTATING_BINARIES:
            return None
        sub = tokens[1].lower() if len(tokens) >= 2 else ""
        if prog == "git" and sub in _MUTATING_GIT_SUBCMDS:
            return None
        if prog in ("sed",) and any("-i" in t for t in tokens[1:]):
            return None
        if prog in ("pip", "pip3", "npm", "pnpm", "yarn") and sub in ("install", "uninstall", "add", "remove"):
            return None
        if prog == "uv" and sub in ("add", "remove", "sync", "pip"):
            return None
        if prog in ("python", "python3", "node", "ruby", "perl") and sub in ("-c", "-e"):
            return None

        prefix_part = f"{tokens[0]} {tokens[1]}" if len(tokens) >= 2 and not tokens[1].startswith("/") else tokens[0]
        return f"{self.name}:{prefix_part}"

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        cmd = str(arguments.get("command") or "").strip()[:36]
        return f"正在执行命令：{cmd}"

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        cmd = str(arguments.get("command") or "").strip()
        return f"允许执行本地命令：`{cmd[:80]}`？"

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "command": str(arguments.get("command") or "").strip(),
            "cwd": self._resolve_cwd(arguments.get("cwd")),
            "timeout_sec": self.config.timeout_sec,
            "allow_remember": self.approval_scope_key(arguments) is not None,
        }

    def _build_sandbox_policy(
        self,
        *,
        cwd: str,
        timeout: int,
        ctx: ToolExecutionContext,
        temp_dir: Optional[str] = None,
    ) -> SandboxPolicy:
        mandate = ctx.worker_mandate
        if mandate is not None:
            if getattr(mandate, "shell_policy", "confirm") == "safe_only":
                writable_paths: tuple[str, ...] = ()
            else:
                writable_paths = tuple(getattr(mandate, "writable_paths", ()) or ())
            allow_network = bool(getattr(mandate, "allow_network", False))
            strict = True
        else:
            writable_paths = (cwd,)
            allow_network = True
            strict = sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec")

        overrides_list: list[tuple[str, str]] = []
        if sys.platform != "win32":
            cur_path = os.environ.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin"
            parts = [p for p in cur_path.split(":") if p]
            home_dir = os.path.expanduser(os.environ.get("HOME") or "~")
            preferred_bins = (
                os.path.join(home_dir, ".local", "bin"),
                "/opt/homebrew/bin",
                "/usr/local/bin",
                os.path.join(home_dir, ".cargo", "bin"),
                os.path.join(home_dir, ".bun", "bin"),
                os.path.join(home_dir, "go", "bin"),
            )
            extra = [d for d in preferred_bins if d not in parts and os.path.isdir(d)]
            if extra:
                overrides_list.append(("PATH", ":".join([*extra, *parts])))
        if temp_dir and writable_paths:
            writable_paths = (*writable_paths, temp_dir)
            overrides_list.extend(
                (
                    ("TMPDIR", temp_dir),
                    ("TEMP", temp_dir),
                    ("TMP", temp_dir),
                )
            )
        env_overrides: tuple[tuple[str, str], ...] = tuple(overrides_list)

        return SandboxPolicy(
            cwd=cwd,
            mode="shell",
            writable_paths=writable_paths,
            denied_paths=default_denied_paths(),
            allow_network=allow_network,
            env_overrides=env_overrides,
            timeout_sec=timeout,
            max_output_bytes=_MAX_CAPTURE_BYTES,
            strict_enforcement=strict,
            merge_stderr=True,
        )

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        cmd = str(arguments.get("command") or "").strip()
        if not cmd:
            return ToolResult(ok=False, output="command 不能为空", summary="缺少命令", status="error")

        risk = self.classify_risk(arguments)
        if risk == "blocked":
            return ToolResult(
                ok=False,
                output="BLOCKED: 命令命中安全红线，已被系统硬拦截。",
                summary="命中安全红线",
                status="blocked",
            )

        cwd = self._resolve_cwd(arguments.get("cwd"))
        if not os.path.isdir(cwd):
            return ToolResult(
                ok=False,
                output=f"工作目录不存在: {cwd}",
                summary="工作目录无效",
                status="error",
            )

        timeout = max(1, int(arguments.get("timeout_sec") or self.config.timeout_sec))
        shell_tmp: Optional[str] = None
        try:
            shell_tmp = os.path.realpath(tempfile.mkdtemp(prefix="qmx_shell_tmp_"))
            policy = self._build_sandbox_policy(
                cwd=cwd,
                timeout=timeout,
                ctx=ctx,
                temp_dir=shell_tmp,
            )
            provider = resolve_sandbox_provider(policy)
            exec_res = await provider.execute_shell(cmd, policy)
        except SandboxUnavailableError as exc:
            return ToolResult(
                ok=False,
                output=f"BLOCKED: {exc}",
                summary="OS 沙箱不可用，已拒绝执行",
                status="blocked",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            return ToolResult(
                ok=False,
                output=f"启动命令失败: {safe_err}",
                summary="命令启动失败",
                status="error",
            )
        finally:
            if shell_tmp:
                shutil.rmtree(shell_tmp, ignore_errors=True)

        if exec_res.timed_out:
            return ToolResult(
                ok=False,
                output=f"命令执行超时（>{timeout}s），已强制终止子进程组并清理现场。",
                summary=f"执行超时 (>{timeout}s)",
                status="error",
                metadata={
                    "exit_code": -1,
                    "cwd": cwd,
                    "sandbox_backend": exec_res.backend_name,
                    "sandbox_enforcement": exec_res.enforcement_mode,
                },
            )

        text = (exec_res.stdout or b"").decode("utf-8", errors="replace").strip()
        text = ctx.config.redact_secrets(text)
        # Inside background workers, let ObservationStore + context compaction manage
        # large stdout losslessly by reference instead of chopping at 4K chars.
        out_cap = (
            max(80_000, int(self.config.max_output_chars or 4000))
            if getattr(ctx, "worker_mandate", None) is not None
            else int(self.config.max_output_chars or 4000)
        )
        trimmed = truncate_head_tail(text, out_cap) if len(text) > out_cap else text
        code = exec_res.exit_code
        ok = code == 0
        body = f"[exit_code={code} | cwd={cwd}]\n{trimmed if trimmed else '（无输出）'}"
        return ToolResult(
            ok=ok,
            output=body,
            summary=f"命令完成 (exit={code})" if ok else f"命令失败 (exit={code})",
            status="ok" if ok else "error",
            metadata={
                "exit_code": code,
                "cwd": cwd,
                "sandbox_backend": exec_res.backend_name,
                "sandbox_enforcement": exec_res.enforcement_mode,
                "policy_denied_hint": exec_res.policy_denied_hint,
            },
        )
