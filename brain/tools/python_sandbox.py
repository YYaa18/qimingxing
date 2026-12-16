from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import os
import re
import resource
import shutil
import sys
import sysconfig
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from brain.config_models import PythonSandboxConfig
from brain.platform.sandbox import (
    SandboxPolicy,
    SandboxUnavailableError,
    compile_sbpl_profile,
    default_denied_paths,
    resolve_sandbox_provider,
)
from brain.platform.sandbox.macos_seatbelt import MacOSSeatbeltSandbox
from brain.tools.base import Tool, ToolExecutionContext, ToolResult, current_tool_trace
from brain.tools.ptc_ipc import (
    DEFAULT_MAX_PTC_CALLS,
    PTCEndpoint,
    PTCLimits,
    PTCError,
    PTCProtocolError,
    PTCServer,
    RUNTIME_SOURCE,
    create_endpoint,
)
from protocol.models import RiskLevel

_PTC_RECURSIVE_TOOLS = frozenset({
    "python_sandbox", "shell_exec", "task_dispatch", "subagent_explore", "batch_map",
    "bg_task_submit",
    # This built-in directly instantiates PythonSandboxTool and would otherwise
    # provide an indirect recursive sandbox path.
    "sheet_run_script",
})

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


def _python_sandbox_reads(
    *,
    work_dir: Path,
    output_dir: Path,
    input_paths: Sequence[Path],
) -> tuple[str, ...]:
    return (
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
    )


def _seatbelt_profile(
    *,
    work_dir: Path,
    output_dir: Path,
    input_paths: Sequence[Path],
    ptc_socket: Optional[str] = None,
) -> str:
    policy = SandboxPolicy(
        cwd=str(work_dir),
        mode="strict_exec",
        executable_path=str(_sandbox_python().resolve()),
        readable_paths=_python_sandbox_reads(
            work_dir=work_dir,
            output_dir=output_dir,
            input_paths=input_paths,
        ),
        writable_paths=(str(work_dir), str(output_dir)),
        denied_paths=default_denied_paths(),
        allow_network=False,
    )
    profile = compile_sbpl_profile(policy)
    if ptc_socket:
        if "\n" in ptc_socket or '"' in ptc_socket or "\\" in ptc_socket:
            raise ValueError("invalid PTC socket path")
        # Later rules override earlier ones in SBPL. This grants only the one
        # random AF_UNIX endpoint; TCP, UDP and loopback remain denied.
        profile += (
            '\n(allow network-outbound (remote unix-socket '
            f'(path-literal "{ptc_socket}")))\n'
        )
    return profile


class _PTCSeatbeltSandbox(MacOSSeatbeltSandbox):
    """Seatbelt provider with the single private AF_UNIX exception."""

    def __init__(self, *, work_dir: Path, output_dir: Path, input_paths: Sequence[Path], socket_path: str) -> None:
        super().__init__()
        self._work_dir = work_dir
        self._output_dir = output_dir
        self._input_paths = input_paths
        self._socket_path = socket_path

    async def execute_argv(self, argv: Sequence[str], policy: SandboxPolicy) -> Any:
        profile = _seatbelt_profile(
            work_dir=self._work_dir,
            output_dir=self._output_dir,
            input_paths=self._input_paths,
            ptc_socket=self._socket_path,
        )
        wrapped = ["/usr/bin/sandbox-exec", "-p", profile, *[str(arg) for arg in argv]]
        return await self._run(wrapped, policy)


def _uses_ptc(code: str) -> bool:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    return any(
        (isinstance(node, ast.Import) and any(alias.name == "qmx_runtime" for alias in node.names))
        or (isinstance(node, ast.ImportFrom) and node.module == "qmx_runtime")
        for node in ast.walk(tree)
    )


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
                "description": "可选输出目录（必须在授权 writable_paths 内）；留空时默认使用授权工作区目录，无授权目录则写入临时沙箱目录",
            },
            "timeout_sec": {
                "type": "integer",
                "minimum": 1,
                "maximum": 60,
            },
            "max_ptc_calls": {
                "type": "integer",
                "minimum": 1,
                "maximum": DEFAULT_MAX_PTC_CALLS,
                "description": "单次脚本通过 qmx_runtime.call_tool 调用宿主工具的最大次数（默认 25）",
            },
        },
        "required": ["code"],
    }

    def __init__(
        self,
        config: PythonSandboxConfig,
        *,
        executor: Any = None,
        registry: Any = None,
    ) -> None:
        self.config = config
        # Explicit binding is preferred. ToolExecutionContext may also carry
        # the exact in-flight executor/registry pair as private attributes.
        self._runtime_executor = executor
        self._runtime_registry = registry
        available = _available_modules()
        if available:
            self.description = (
                "在受控 Python 分析沙箱中执行脚本（AST 预检 + 断网 + 文件隔离），"
                "可读取授权输入并输出分析产物；可用 qmx_runtime.call_tool(name, args) "
                "批量调用宿主工具。可用库：" + ", ".join(available)
            )

    def bind_runtime(self, *, executor: Any, registry: Any) -> None:
        """Bind the host single-call pipeline used by this tool instance."""
        if not callable(getattr(executor, "execute_tool_call", None)):
            raise ValueError("executor must provide execute_tool_call")
        if not callable(getattr(registry, "get", None)):
            raise ValueError("registry must provide get")
        self._runtime_executor = executor
        self._runtime_registry = registry

    def _runtime_for(self, ctx: ToolExecutionContext) -> tuple[Any, Any]:
        executor = getattr(ctx, "_ptc_executor", None) or self._runtime_executor or getattr(ctx, "tool_executor", None)
        registry = getattr(ctx, "_ptc_registry", None) or self._runtime_registry or getattr(ctx, "tool_registry", None)
        if (
            callable(getattr(executor, "execute_tool_call", None))
            and callable(getattr(registry, "get", None))
        ):
            return executor, registry
        raise PTCProtocolError("PTC host executor/registry is not bound; refusing a bypass pipeline")

    @staticmethod
    def _is_recursive_tool(name: str) -> bool:
        if name in _PTC_RECURSIVE_TOOLS:
            return True
        short = name.rsplit("__", 1)[-1]
        return short in _PTC_RECURSIVE_TOOLS

    async def _dispatch_ptc(
        self,
        name: str,
        args: Dict[str, Any],
        ordinal: int,
        *,
        executor: Any,
        registry: Any,
        ctx: ToolExecutionContext,
        parent_span_id: str,
        response_limit: int,
    ) -> Any:
        if self._is_recursive_tool(name):
            raise PTCError(f"BLOCKED: recursive PTC tool `{name}` is forbidden")
        from brain.llm.models import ToolCallRequest

        call = ToolCallRequest(
            id=f"ptc_{ordinal}_{id(self):x}",
            name=name,
            arguments_json=json.dumps(args, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
        )
        result = await executor.execute_tool_call(
            call,
            registry=registry,
            ctx=ctx,
            step_idx=ordinal,
            limit=DEFAULT_MAX_PTC_CALLS,
            parent_span_id=parent_span_id,
        )
        if not result.ok:
            status = result.status if result.status in {"blocked", "denied", "cancelled"} else "error"
            output = ctx.config.redact_secrets(result.output or result.summary or "tool call failed")
            if output.upper().startswith(f"{status.upper()}:"):
                raise PTCError(output)
            raise PTCError(f"{status.upper()}: {output}")
        value = result.structured_value
        # Preserve schema validation even on cache hits and for non-plugin
        # tools that expose a private validator. Redact before the final JSON
        # validation so a secret cannot escape through the structured channel.
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise PTCError(f"structured_value is not strict JSON: {type(exc).__name__}") from exc
        redacted = ctx.config.redact_secrets(encoded)
        try:
            value = json.loads(redacted)
        except ValueError as exc:
            raise PTCError("structured_value redaction produced invalid JSON") from exc
        validator = getattr(getattr(registry.get(name), "_spec", None), "validate_structured_output", None)
        if callable(validator) and value is not None:
            try:
                value = validator(value)
            except Exception as exc:
                raise PTCError("structured_value failed output_schema validation") from exc
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        if size > response_limit:
            raise PTCError("structured_value response exceeds PTC response limit")
        return value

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
        elif writable:
            output_dir = Path(writable[0]).expanduser().resolve()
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
        ptc_required = _uses_ptc(code)
        if ptc_required and (
            sys.platform != "darwin"
            or not self.config.use_seatbelt
            or not _SANDBOX_EXEC.exists()
        ):
            return ToolResult(
                ok=False,
                output="BLOCKED: PTC requires macOS Seatbelt hard isolation; refusing fallback execution.",
                summary="PTC 硬沙箱不可用，已拒绝执行",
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

        ptc_server: Optional[PTCServer] = None
        endpoint: Optional[PTCEndpoint] = None
        try:
            timeout = min(
                int(self.config.max_timeout_sec),
                max(1, int(arguments.get("timeout_sec") or self.config.timeout_sec)),
            )
            ptc_limits = PTCLimits(
                max_calls=min(DEFAULT_MAX_PTC_CALLS, int(arguments.get("max_ptc_calls") or DEFAULT_MAX_PTC_CALLS)),
                rpc_timeout_sec=min(300, max(1, timeout)),
            )
        except Exception as exc:
            # _resolve_paths has already created the private workdir. Invalid
            # coercions/limits must not leak it before IPC setup begins.
            shutil.rmtree(work_dir, ignore_errors=True)
            return ToolResult(
                ok=False,
                output=f"沙箱参数校验失败: {exc}",
                summary="沙箱参数无效",
                status="blocked",
            )
        ptc_dispatch_lock = asyncio.Lock()
        if ptc_required:
            try:
                executor, registry = self._runtime_for(ctx)
                endpoint = create_endpoint(work_dir, ptc_limits)
                parent_span_id = str(current_tool_trace().get("parent_span_id") or ctx.parent_span_id or "")
                async def _serialized_dispatch(name: str, args: Dict[str, Any], ordinal: int) -> Any:
                    # The normal model loop dispatches confirm/write tools
                    # serially. PTC must not become a concurrency bypass.
                    async with ptc_dispatch_lock:
                        return await self._dispatch_ptc(
                            name, args, ordinal,
                            executor=executor, registry=registry, ctx=ctx,
                            parent_span_id=parent_span_id,
                            response_limit=ptc_limits.max_response_bytes,
                        )

                ptc_server = PTCServer(
                    endpoint,
                    _serialized_dispatch,
                    cancelled=ctx.cancel_event,
                )
            except asyncio.CancelledError:
                if ptc_server is not None:
                    await ptc_server.aclose()
                shutil.rmtree(work_dir, ignore_errors=True)
                raise
            except Exception as exc:
                if ptc_server is not None:
                    await ptc_server.aclose()
                shutil.rmtree(work_dir, ignore_errors=True)
                return ToolResult(
                    ok=False,
                    output=f"BLOCKED: PTC IPC 初始化失败: {ctx.config.redact_secrets(str(exc))}",
                    summary="PTC IPC 初始化失败",
                    status="blocked",
                )

        try:
            script = work_dir / "analysis.py"
            script.write_text(code, encoding="utf-8")
            launch_script = script
            if ptc_required:
                launch_script = work_dir / "qmx_bootstrap.py"
                # Source is embedded, not imported from a writable sys.path entry.
                # The SDK module is registered before user code starts, including
                # under python -I where the script directory is absent from sys.path.
                launch_script.write_text(
                    "import sys, types\n"
                    f"_runtime = types.ModuleType('qmx_runtime')\n"
                    f"exec(compile({RUNTIME_SOURCE!r}, '<qmx_runtime>', 'exec'), _runtime.__dict__)\n"
                    "sys.modules['qmx_runtime'] = _runtime\n"
                    f"exec(compile(open({str(script)!r}, encoding='utf-8').read(), {str(script)!r}, 'exec'), "
                    "{'__name__': '__main__', '__file__': " + repr(str(script)) + "})\n",
                    encoding="utf-8",
                )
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

            read_cap = max(
                64 * 1024,
                min(
                    int(self.config.max_output_bytes),
                    int(self.config.max_stdout_chars) * 4 + 8192,
                ),
            )
            env_overrides = (
                ("PATH", os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")),
                ("HOME", str(work_dir)),
                ("TMPDIR", str(work_dir)),
                ("PYTHONDONTWRITEBYTECODE", "1"),
                ("MPLBACKEND", "Agg"),
                ("QMX_OUT_DIR", str(output_dir)),
                ("QMX_INPUT_PATHS", json.dumps([str(p) for p in input_paths])),
            )
            if endpoint is not None:
                env_overrides += (
                    ("QMX_PTC_SOCKET", endpoint.path),
                    ("QMX_PTC_TOKEN", endpoint.token),
                    ("QMX_PTC_MAX_FRAME", str(endpoint.limits.max_frame_bytes)),
                    ("QMX_PTC_MAX_ARGS", str(endpoint.limits.max_args_bytes)),
                    ("QMX_PTC_RPC_TIMEOUT", str(endpoint.limits.rpc_timeout_sec)),
                )
            strict_os = bool(self.config.use_seatbelt and sys.platform == "darwin")
            policy = SandboxPolicy(
                cwd=str(work_dir),
                mode="strict_exec",
                executable_path=str(_sandbox_python().resolve()),
                readable_paths=_python_sandbox_reads(
                    work_dir=work_dir,
                    output_dir=output_dir,
                    input_paths=input_paths,
                ),
                writable_paths=(str(work_dir), str(output_dir)),
                denied_paths=default_denied_paths(),
                allow_network=False,
                env_overrides=env_overrides,
                timeout_sec=timeout,
                max_output_bytes=read_cap,
                max_memory_mb=max(64, int(self.config.max_memory_mb)),
                max_fsize_bytes=max(1024, int(self.config.max_output_bytes)),
                strict_enforcement=strict_os,
                merge_stderr=False,
            )
        except BaseException:
            # No process has started and the server is not listening yet, but
            # the private endpoint/workdir must still be removed on write or
            # setup failure (including cancellation).
            if ptc_server is not None:
                await ptc_server.aclose()
            elif endpoint is not None and endpoint.owns_private_dir:
                Path(endpoint.path).unlink(missing_ok=True)
                try:
                    Path(endpoint.private_dir).rmdir()
                except OSError:
                    pass
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        try:
            # Start only after all fallible script/bootstrap/policy setup, so
            # there is no post-start setup window that could leak the socket.
            if ptc_server is not None:
                await ptc_server.start()
            if endpoint is not None:
                provider = _PTCSeatbeltSandbox(
                    work_dir=work_dir,
                    output_dir=output_dir,
                    input_paths=input_paths,
                    socket_path=endpoint.path,
                )
            else:
                provider = resolve_sandbox_provider(
                    policy,
                    allow_soft_fallback=not strict_os,
                )
            exec_res = await provider.execute_argv(
                [str(_sandbox_python()), "-I", str(launch_script)],
                policy,
            )
        except SandboxUnavailableError as exc:
            _cleanup_work_dir()
            return ToolResult(
                ok=False,
                output=f"BLOCKED: {exc}",
                summary="OS 沙箱不可用，已拒绝执行",
                status="blocked",
            )
        except asyncio.CancelledError:
            _cleanup_work_dir()
            raise
        except Exception as exc:
            _cleanup_work_dir()
            return ToolResult(
                ok=False,
                output=f"Python 沙箱启动失败: {ctx.config.redact_secrets(str(exc))}",
                summary="沙箱启动失败",
                status="error",
            )
        finally:
            if ptc_server is not None:
                await ptc_server.aclose()

        if exec_res.timed_out:
            _cleanup_work_dir()
            return ToolResult(
                ok=False,
                output=f"Python 沙箱执行超时（{timeout} 秒），已终止进程组。",
                summary="沙箱执行超时",
                status="error",
                metadata={
                    "sandbox_backend": exec_res.backend_name,
                    "sandbox_enforcement": exec_res.enforcement_mode,
                },
            )

        stdout_b = exec_res.stdout
        stderr_b = exec_res.stderr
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
        ok = exec_res.exit_code == 0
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
                else f"沙箱退出码 {exec_res.exit_code}"
            ),
            status="ok" if ok else "error",
            metadata={
                "output_files": output_files,
                # Worker bundle collects media_paths; include non-image files
                # so generated XLSX/CSV/JSON deliverables are not lost.
                "media_paths": output_files,
                "output_dir": str(output_dir),
                "stdout_path": stdout_path,
                "sandbox_backend": exec_res.backend_name,
                "sandbox_enforcement": exec_res.enforcement_mode,
            },
        )
