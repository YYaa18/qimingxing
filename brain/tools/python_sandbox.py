from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import os
import re
import resource
import shutil
import signal
import sys
import sysconfig
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from brain.config_models import PythonSandboxConfig
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.shell_tool import _read_capped
from protocol.models import RiskLevel

_BLOCKED_IMPORTS = {
    "socket",
    "ssl",
    "urllib",
    "http",
    "httpx",
    "requests",
    "ftplib",
    "smtplib",
    "telnetlib",
    "subprocess",
    "pty",
    "ctypes",
    "cffi",
    "multiprocessing",
    "keyring",
    "webbrowser",
    "importlib",
}
_BLOCKED_CALLS = {
    "os.system",
    "os.popen",
    "os.exec",
    "os.execl",
    "os.execle",
    "os.execlp",
    "os.execlpe",
    "os.execv",
    "os.execve",
    "os.execvp",
    "os.execvpe",
    "os.spawn",
    "os.spawnl",
    "os.spawnle",
    "os.spawnlp",
    "os.spawnlpe",
    "os.spawnv",
    "os.spawnve",
    "os.spawnvp",
    "os.spawnvpe",
    "__import__",
    "eval",
    "exec",
    "compile",
}
_SENSITIVE_RE = re.compile(
    r"(\.ssh/|id_rsa|id_ed25519|id_ecdsa|\.aws/|\.kube/|\.gnupg/|"
    r"\.password-store/|config\.yaml|\.env\b|qimingxing_memory\.db|"
    r"models\.db|Keychain)",
    re.IGNORECASE,
)
_OUTPUT_EXTENSIONS = (".xlsx", ".xlsm", ".csv", ".pdf", ".json", ".md", ".txt")
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".svg")
_SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")


def _sandbox_python() -> Path:
    """Use the real interpreter binary when macOS exposes a Python.app launcher."""
    executable = Path(sys.executable)
    resolved = executable.resolve()
    if "Python.app" in str(executable) or "Python.app" in str(resolved):
        framework_version = next(
            (
                ancestor
                for ancestor in resolved.parents
                if ancestor.parent.name == "Versions"
                and ancestor.parent.parent.name == "Python.framework"
            ),
            None,
        )
        bindir = (
            framework_version / "bin"
            if framework_version is not None
            else Path(sysconfig.get_config_var("BINDIR") or "")
        )
        versioned = bindir / f"python{sys.version_info.major}.{sys.version_info.minor}"
        if versioned.exists():
            return versioned
        unversioned = bindir / f"python{sys.version_info.major}"
        if unversioned.exists():
            return unversioned
        base = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
        if "Python.app" not in str(base):
            return base
    return executable


def _has_control_chars(text: str) -> bool:
    return any(ord(char) < 32 for char in str(text))


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def scan_python_code(code: str) -> List[str]:
    """Layer 1 static AST gate; returns violation messages."""
    issues: List[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"Python 语法错误: {exc}"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _BLOCKED_IMPORTS:
                    issues.append(f"禁止导入模块: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _BLOCKED_IMPORTS:
                issues.append(f"禁止导入模块: {node.module}")
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name in _BLOCKED_CALLS or name.startswith(("os.exec", "os.spawn")):
                issues.append(f"禁止调用: {name}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _SENSITIVE_RE.search(node.value):
                issues.append("代码中包含敏感路径或配置文件名")
    return issues


def _available_modules() -> List[str]:
    names = ["openpyxl", "pypdf", "pandas", "numpy", "matplotlib", "scipy", "docx"]
    found: List[str] = []
    for name in names:
        try:
            if importlib.util.find_spec(name) is not None:
                found.append(name)
        except (ImportError, ValueError):
            continue
    return found


def _snapshot(path: Path) -> Dict[str, Tuple[int, int]]:
    out: Dict[str, Tuple[int, int]] = {}
    if not path.exists():
        return out
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [
            name
            for name in dirs
            if not (Path(root) / name).is_symlink()
        ]
        for name in files:
            item = Path(root) / name
            if item.is_symlink() or not item.is_file():
                continue
            try:
                resolved = item.resolve()
                if not _within(resolved, [str(path)]):
                    continue
                stat = item.stat()
            except OSError:
                continue
            out[str(resolved)] = (stat.st_mtime_ns, stat.st_size)
    return out


def _symlinks(path: Path) -> Set[str]:
    links: Set[str] = set()
    if not path.exists():
        return links
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in dirs:
            item = Path(root) / name
            if item.is_symlink():
                links.add(str(item))
        for name in files:
            item = Path(root) / name
            if item.is_symlink():
                links.add(str(item))
    return links


def _within(path: Path, roots: Iterable[str]) -> bool:
    try:
        target = path.resolve()
    except OSError:
        return False
    for raw in roots:
        try:
            root = Path(str(raw)).expanduser().resolve()
        except OSError:
            continue
        if target == root or root in target.parents:
            return True
    return False


def _seatbelt_profile(
    *,
    work_dir: Path,
    output_dir: Path,
    input_paths: Sequence[Path],
) -> str:
    def esc(path: Path) -> str:
        return str(path).replace("\\", "\\\\").replace('"', '\\"')

    python = _sandbox_python()
    reads = [
        sys.prefix,
        sys.base_prefix,
        str(_sandbox_python().resolve()),
        "/usr/lib",
        "/System/Library",
        "/Library/Frameworks",
        "/Library/Fonts",
        "/System/Library/Fonts",
        "/opt/homebrew",
        "/usr/local",
        str(work_dir),
        str(output_dir),
        *[str(path) for path in input_paths],
    ]
    read_rules = "\n".join(
        f'(allow file-read* (subpath "{esc(Path(item))}"))'
        for item in dict.fromkeys(reads)
    )
    return f"""(version 1)
(deny default)
(allow process-exec (literal "{esc(_sandbox_python().resolve())}"))
(allow sysctl-read)
(allow mach-lookup)
(allow file-read-metadata)
(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")
  (literal "/etc/apache2/mime.types") (literal "/private/etc/apache2/mime.types")
  (literal "/etc/mime.types") (literal "/private/etc/mime.types"))
{read_rules}
(allow file-write* (subpath "{esc(work_dir)}") (subpath "{esc(output_dir)}"))
(deny network*)
"""


class PythonSandboxTool(Tool):
    name = "python_sandbox"
    description = "在受控 Python 分析沙箱中执行脚本，支持读取授权输入并输出结构化分析产物。"
    default_risk: RiskLevel = "confirm"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "要执行的 Python 3 分析脚本"},
            "input_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "脚本需只读访问的本地文件或目录路径",
            },
            "output_dir": {
                "type": "string",
                "description": "可选输出目录（必须在授权 writable_paths 内）；留空则写入临时沙箱目录",
            },
            "timeout_sec": {
                "type": "integer",
                "minimum": 1,
                "maximum": 60,
            },
        },
        "required": ["code"],
    }

    def __init__(self, config: PythonSandboxConfig) -> None:
        self.config = config
        available = _available_modules()
        if available:
            self.description = (
                "在受控 Python 分析沙箱中执行脚本（AST 预检 + 断网 + 文件隔离），"
                "可读取授权输入并输出分析产物。可用库：" + ", ".join(available)
            )

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在受控 Python 沙箱中分析数据…"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        code = str(arguments.get("code") or "")
        if scan_python_code(code):
            return "blocked"
        for raw in arguments.get("input_paths") or []:
            if _SENSITIVE_RE.search(str(raw)):
                return "blocked"
        if _SENSITIVE_RE.search(str(arguments.get("output_dir") or "")):
            return "blocked"
        return "confirm"

    def _resolve_paths(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> Tuple[List[Path], Path, Path]:
        mandate = ctx.worker_mandate
        writable = list(getattr(mandate, "writable_paths", []) or [])
        inputs: List[Path] = []
        for raw in arguments.get("input_paths") or []:
            if _has_control_chars(str(raw)):
                raise ValueError("输入路径包含控制字符")
            path = Path(str(raw)).expanduser()
            if not path.is_absolute():
                path = (Path(writable[0]) if writable else Path.cwd()) / path
            path = path.resolve()
            if _SENSITIVE_RE.search(str(path)):
                raise ValueError(f"输入路径敏感，已拒绝: {path}")
            if not path.exists():
                raise ValueError(f"输入路径不存在: {path}")
            inputs.append(path)

        raw_out = str(arguments.get("output_dir") or "").strip()
        if raw_out and _has_control_chars(raw_out):
            raise ValueError("输出目录包含控制字符")
        if raw_out:
            output_dir = Path(raw_out).expanduser()
            if not output_dir.is_absolute():
                base = Path(writable[0]) if writable else Path.cwd()
                output_dir = base / output_dir
            output_dir = output_dir.resolve()
            if writable and not _within(output_dir, writable):
                raise ValueError("输出目录超出 mandate.writable_paths")
            if _SENSITIVE_RE.search(str(output_dir)):
                raise ValueError("输出目录敏感，已拒绝")
            work_dir = Path(
                tempfile.mkdtemp(prefix="qmx_pysandbox_")
            ).resolve()
        else:
            work_dir = Path(
                tempfile.mkdtemp(prefix="qmx_pysandbox_")
            ).resolve()
            output_dir = (work_dir / "out").resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        return inputs, work_dir, output_dir

    def _limits(self) -> None:
        try:
            memory = max(64, int(self.config.max_memory_mb)) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
            resource.setrlimit(
                resource.RLIMIT_CPU,
                (max(1, int(self.config.max_timeout_sec)),) * 2,
            )
            resource.setrlimit(
                resource.RLIMIT_FSIZE,
                (max(1024, int(self.config.max_output_bytes)),) * 2,
            )
        except Exception:
            pass

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        code = str(arguments.get("code") or "")
        if not code.strip():
            return ToolResult(
                ok=False,
                output="code 不能为空",
                summary="缺少分析脚本",
                status="error",
            )
        issues = scan_python_code(code)
        if issues:
            return ToolResult(
                ok=False,
                output="BLOCKED: " + "；".join(issues[:5]),
                summary="静态安全预检拒绝",
                status="blocked",
            )
        if (
            self.config.use_seatbelt
            and sys.platform == "darwin"
            and not _SANDBOX_EXEC.exists()
        ):
            return ToolResult(
                ok=False,
                output=(
                    "BLOCKED: 已启用 Seatbelt，但 /usr/bin/sandbox-exec "
                    "不可用；拒绝降级为无内核隔离执行。"
                ),
                summary="Seatbelt 不可用，已拒绝执行",
                status="blocked",
            )
        try:
            input_paths, work_dir, output_dir = self._resolve_paths(arguments, ctx)
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"沙箱参数校验失败: {exc}",
                summary="沙箱参数无效",
                status="blocked",
            )

        timeout = min(
            int(self.config.max_timeout_sec),
            max(1, int(arguments.get("timeout_sec") or self.config.timeout_sec)),
        )
        script = work_dir / "analysis.py"
        script.write_text(code, encoding="utf-8")
        before = _snapshot(output_dir)
        links_before = _symlinks(output_dir)
        stdout_path: Optional[str] = None

        def _cleanup_work_dir() -> None:
            """Remove the temp script/inputs while preserving real products.

            When the caller did not provide output_dir, products live inside
            work_dir/out and that directory must survive. A spilled stdout file
            is also kept because the tool returns its path as a debug pointer.
            """
            keep_output = output_dir == work_dir or work_dir in output_dir.parents
            keep_stdout = Path(stdout_path).resolve() if stdout_path else None
            try:
                children = list(work_dir.iterdir())
            except OSError:
                return
            for child in children:
                try:
                    resolved = child.resolve()
                except OSError:
                    continue
                if keep_output and (
                    resolved == output_dir or resolved in output_dir.parents
                ):
                    continue
                if keep_stdout is not None and resolved == keep_stdout:
                    continue
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
            if not keep_output and keep_stdout is None:
                shutil.rmtree(work_dir, ignore_errors=True)

        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
            "HOME": str(work_dir),
            "TMPDIR": str(work_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
            "MPLBACKEND": "Agg",
            "QMX_OUT_DIR": str(output_dir),
            "QMX_INPUT_PATHS": json.dumps([str(p) for p in input_paths]),
        }
        command = [str(_sandbox_python()), "-I", str(script)]
        if (
            self.config.use_seatbelt
            and sys.platform == "darwin"
            and _SANDBOX_EXEC.exists()
        ):
            profile = _seatbelt_profile(
                work_dir=work_dir,
                output_dir=output_dir,
                input_paths=input_paths,
            )
            command = [str(_SANDBOX_EXEC), "-p", profile, *command]

        proc: Optional[asyncio.subprocess.Process] = None
        stdout_task: Optional[asyncio.Task[bytes]] = None
        stderr_task: Optional[asyncio.Task[bytes]] = None
        read_cap = max(
            64 * 1024,
            min(
                int(self.config.max_output_bytes),
                int(self.config.max_stdout_chars) * 4 + 8192,
            ),
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(work_dir),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                preexec_fn=self._limits,
            )
            stdout_task = asyncio.create_task(
                _read_capped(proc.stdout, read_cap)
            )
            stderr_task = asyncio.create_task(
                _read_capped(proc.stderr, read_cap)
            )
            await asyncio.wait_for(
                asyncio.gather(stdout_task, stderr_task, proc.wait()),
                timeout=timeout,
            )
            stdout_b = stdout_task.result()
            stderr_b = stderr_task.result()
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except Exception:
                    proc.kill()
                try:
                    await proc.wait()
                except Exception:
                    pass
            for task in (stdout_task, stderr_task):
                if task is not None and not task.done():
                    task.cancel()
            _cleanup_work_dir()
            return ToolResult(
                ok=False,
                output=f"Python 沙箱执行超时（{timeout} 秒），已终止进程组。",
                summary="沙箱执行超时",
                status="error",
            )
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    pass
            for task in (stdout_task, stderr_task):
                if task is not None and not task.done():
                    task.cancel()
            _cleanup_work_dir()
            raise
        except Exception as exc:
            for task in (stdout_task, stderr_task):
                if task is not None and not task.done():
                    task.cancel()
            _cleanup_work_dir()
            return ToolResult(
                ok=False,
                output=f"Python 沙箱启动失败: {ctx.config.redact_secrets(str(exc))}",
                summary="沙箱启动失败",
                status="error",
            )

        stdout = ctx.config.redact_secrets(
            stdout_b.decode("utf-8", errors="replace")
        )
        stderr = ctx.config.redact_secrets(
            stderr_b.decode("utf-8", errors="replace")
        )
        if len(stdout) > int(self.config.max_stdout_chars):
            stdout_path = str(work_dir / "stdout.txt")
            Path(stdout_path).write_text(stdout, encoding="utf-8")
            stdout = (
                stdout[: int(self.config.max_stdout_chars)]
                + f"\n…（stdout 已落盘: {stdout_path}）"
            )

        links_after = _symlinks(output_dir)
        new_links = sorted(links_after - links_before)
        if new_links:
            _cleanup_work_dir()
            return ToolResult(
                ok=False,
                output=(
                    "BLOCKED: 产物目录出现符号链接，已拒绝交付："
                    + "；".join(new_links[:5])
                ),
                summary="产物符号链接逃逸已拦截",
                status="blocked",
            )
        after = _snapshot(output_dir)
        changed = [
            path
            for path, meta in after.items()
            if before.get(path) != meta
        ]
        changed.sort()
        total_bytes = sum(after[path][1] for path in changed)
        if total_bytes > int(self.config.max_output_bytes):
            _cleanup_work_dir()
            return ToolResult(
                ok=False,
                output=(
                    f"沙箱产物总大小 {total_bytes} 字节超过上限 "
                    f"{self.config.max_output_bytes} 字节。"
                ),
                summary="产物超出大小限制",
                status="error",
            )
        output_files = [
            path
            for path in changed
            if Path(path).suffix.lower() in _OUTPUT_EXTENSIONS
            or Path(path).suffix.lower() in _IMAGE_EXTENSIONS
        ]
        media_paths = [
            path
            for path in output_files
            if Path(path).suffix.lower() in _IMAGE_EXTENSIONS
        ]
        ok = proc.returncode == 0
        body = stdout.strip()
        if stderr.strip():
            body += ("\n" if body else "") + "[stderr]\n" + stderr.strip()
        if output_files:
            body += "\n产物文件：\n" + "\n".join(f"- {path}" for path in output_files)
        if not body:
            body = "Python 沙箱执行完成。"
        _cleanup_work_dir()
        return ToolResult(
            ok=ok,
            output=body[: self.config.max_stdout_chars + 2000],
            summary=(
                f"沙箱完成，{len(output_files)} 个产物"
                if ok
                else f"沙箱退出码 {proc.returncode}"
            ),
            status="ok" if ok else "error",
            metadata={
                "output_files": output_files,
                # Worker bundle collects media_paths; include non-image files
                # so generated XLSX/CSV/JSON deliverables are not lost.
                "media_paths": output_files,
                "output_dir": str(output_dir),
                "stdout_path": stdout_path,
            },
        )
