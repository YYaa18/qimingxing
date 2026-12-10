"""Long-lived Tier-1 JSON-RPC bridge and strict one-shot sandbox runner.

Tier-1 code runs in a separate process under ``MacOSSeatbeltSandbox``'s
``strict_exec`` profile. Network is *always* denied in the child, including
loopback. The only host-mediated operation is ``host.http_fetch`` over stdio.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
try:
    import resource
except ImportError:  # Windows: import succeeds, execution fails closed below.
    resource = None  # type: ignore[assignment]
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.platform.sandbox import (
    MacOSSeatbeltSandbox,
    SandboxPolicy,
    SandboxExecutionResult,
    build_sanitized_env,
    compile_sbpl_profile,
    default_denied_paths,
    normalize_paths,
)
from brain.platform.sandbox.provider import kill_process_tree, read_capped
from brain.plugins.http_fetch import HttpFetchDenied, SafePluginHttpFetcher


class SandboxBridgeError(RuntimeError):
    """The sandbox or its JSON-RPC protocol failed."""


class SandboxUnavailable(SandboxBridgeError):
    """No supported hard sandbox is available; execution must fail closed."""


@dataclass(frozen=True)
class SandboxBridgeConfig:
    max_frame_bytes: int = 1024 * 1024
    max_concurrency: int = 4
    max_pending_host_requests: int = 8
    default_timeout_sec: float = 30.0
    max_timeout_sec: float = 120.0
    idle_timeout_sec: float = 300.0
    max_wall_sec: float = 3600.0
    max_memory_mb: int = 512
    max_file_bytes: int = 16 * 1024 * 1024
    max_open_files: int = 128
    restart_backoff_sec: float = 0.25
    max_restart_backoff_sec: float = 5.0
    max_restarts: int = 5
    healthy_reset_sec: float = 60.0
    memory_check_interval_sec: float = 0.5

    def __post_init__(self) -> None:
        positive_ints = {
            "max_frame_bytes": (1024, 16 * 1024 * 1024),
            "max_concurrency": (1, 64),
            "max_pending_host_requests": (1, 128),
            "max_memory_mb": (64, 8192),
            "max_file_bytes": (1024, 128 * 1024 * 1024),
            "max_open_files": (16, 4096),
            "max_restarts": (0, 100),
        }
        for name, (low, high) in positive_ints.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise SandboxBridgeError(f"Invalid sandbox configuration: {name}")
        for name in ("default_timeout_sec", "max_timeout_sec", "idle_timeout_sec", "max_wall_sec", "restart_backoff_sec", "max_restart_backoff_sec", "healthy_reset_sec", "memory_check_interval_sec"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise SandboxBridgeError(f"Invalid sandbox configuration: {name}")
        if self.default_timeout_sec > self.max_timeout_sec or self.max_timeout_sec > self.max_wall_sec:
            raise SandboxBridgeError("Sandbox timeouts are inconsistent")
        if self.restart_backoff_sec > self.max_restart_backoff_sec:
            raise SandboxBridgeError("Sandbox restart backoff is inconsistent")


def _json_bytes(value: Any, limit: int) -> bytes:
    try:
        data = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise SandboxBridgeError("JSON-RPC values must be finite JSON") from exc
    if len(data) + 1 > limit:
        raise SandboxBridgeError("JSON-RPC frame exceeds the size limit")
    return data + b"\n"


def _resource_limits(config: SandboxBridgeConfig, cpu_seconds: int) -> Any:
    """Build a preexec function that fails closed if limits cannot be applied."""
    if sys.platform == "win32":
        raise SandboxUnavailable("POSIX resource limits are unavailable")

    def apply() -> None:
        memory = config.max_memory_mb * 1024 * 1024
        soft_files, hard_files = resource.getrlimit(resource.RLIMIT_NOFILE)
        file_limit = min(config.max_open_files, soft_files if soft_files > 0 else config.max_open_files)
        limits = (
            (resource.RLIMIT_AS, memory),
            (resource.RLIMIT_CPU, cpu_seconds),
            (resource.RLIMIT_FSIZE, config.max_file_bytes),
            (resource.RLIMIT_NOFILE, file_limit),
            (resource.RLIMIT_CORE, 0),
        )
        for limit, value in limits:
            current_soft, current_hard = resource.getrlimit(limit)
            try:
                if current_soft == resource.RLIM_INFINITY or current_soft > value:
                    # Lower soft first: POSIX rejects lowering hard below an
                    # inherited (often infinite) soft value in a single call.
                    resource.setrlimit(limit, (value, current_hard))
                resource.setrlimit(limit, (value, value))
            except ValueError:
                # macOS can refuse lowering RLIMIT_AS/RLIMIT_DATA from an
                # inherited unlimited value even when the requested value is
                # valid. Do not pretend the memory ceiling was installed; keep
                # every enforceable limit fail-closed and report this gap.
                if limit not in {resource.RLIMIT_AS, resource.RLIMIT_DATA} or sys.platform != "darwin":
                    raise

    return apply


def _safe_file(root: Path, relative: str) -> Path:
    path = root / relative
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
        if path.is_symlink() or not resolved.is_file():
            raise ValueError
    except (OSError, ValueError):
        raise SandboxBridgeError("Sandbox entrypoint must be a regular file inside the plugin") from None
    return resolved


def _check_authorized_paths(paths: Sequence[str | Path]) -> tuple[str, ...]:
    normalized = normalize_paths([str(path) for path in paths])
    for path in normalized:
        lower = path.lower()
        if any(part in {".ssh", ".aws", ".kube", ".gnupg"} for part in Path(path).parts) or lower.endswith(("/config.yaml", "/credentials.json", "/secrets.json", "/secrets.yaml")):
            raise SandboxBridgeError("Sandbox permissions target a protected credential path")
    return normalized


def _python_reads() -> tuple[str, ...]:
    return tuple(dict.fromkeys([
        str(Path(sys.prefix).resolve()),
        str(Path(sys.base_prefix).resolve()),
        "/usr/lib", "/System/Library", "/Library/Frameworks",
        "/Library/Fonts", "/System/Library/Fonts", "/opt/homebrew", "/usr/local",
    ]))


class SandboxedPluginBridge:
    """Interactive stdio JSON-RPC bridge for one ``sandboxed`` manifest.

    ``start(manifest, config=None, *, workspace=None, plugin_data=None,
    writable_paths=())`` starts the process. ``call_tool`` and ``call_hook``
    return decoded JSON-RPC results; protocol errors raise
    :class:`SandboxBridgeError`. ``close`` is idempotent and kills the whole
    process group. A crashed/idle child restarts lazily with exponential
    backoff, up to ``SandboxBridgeConfig.max_restarts``.
    """

    def __init__(
        self,
        plugin_dir: str | Path,
        manifest: Any = None,
        *,
        config: SandboxBridgeConfig | None = None,
        http_fetcher: Any = None,
        sandbox_provider: MacOSSeatbeltSandbox | None = None,
    ) -> None:
        self.plugin_dir = Path(plugin_dir).expanduser().resolve()
        self.manifest = manifest
        self.config = config or SandboxBridgeConfig()
        self._sandbox_provider = sandbox_provider or MacOSSeatbeltSandbox()
        self._http_fetcher = http_fetcher
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[bytes] | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._memory_task: asyncio.Task[None] | None = None
        self._write_lock = asyncio.Lock()
        self._call_slots = asyncio.Semaphore(self.config.max_concurrency)
        self._host_slots = asyncio.Semaphore(self.config.max_concurrency)
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._host_tasks: set[asyncio.Task[None]] = set()
        self._next_id = 0
        self._started = False
        self._closed = False
        self._start_lock = asyncio.Lock()
        self._last_activity = time.monotonic()
        self._process_started = 0.0
        self._last_exit = 0.0
        self._restarts = 0
        self._workspace: Path | None = None
        self._plugin_data: Path | None = None
        self._mandate_writable: tuple[str, ...] = ()
        self._work_dir: Path | None = None
        self._secret_env: dict[str, str] = {}

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def _validate_hard_sandbox(self) -> None:
        if sys.platform != "darwin" or not isinstance(self._sandbox_provider, MacOSSeatbeltSandbox):
            raise SandboxUnavailable("Tier-1 requires a macOS hard sandbox; refusing unsandboxed execution")
        if not self._sandbox_provider.is_available():
            raise SandboxUnavailable("macOS Seatbelt hard sandbox is unavailable")
        capabilities = self._sandbox_provider.capabilities()
        if not all((capabilities.filesystem_write_isolation, capabilities.filesystem_read_deny, capabilities.network_isolation, capabilities.process_tree_termination)):
            raise SandboxUnavailable("Seatbelt provider does not advertise the required hard isolation")

    async def start(
        self,
        manifest: Any = None,
        config: Mapping[str, Any] | None = None,
        *,
        workspace: str | Path | None = None,
        plugin_data: str | Path | None = None,
        writable_paths: Sequence[str | Path] = (),
        secrets: Mapping[str, str] | None = None,
    ) -> None:
        """Start (or validate and reuse) this plugin's strict sandbox process."""
        async with self._start_lock:
            if self._closed:
                raise SandboxBridgeError("Sandbox bridge is closed")
            if manifest is not None:
                if self._started and self.manifest is not manifest:
                    raise SandboxBridgeError("A running bridge cannot change manifests")
                self.manifest = manifest
            if config is not None:
                raise SandboxBridgeError("Sandbox limits must be fixed at bridge construction")
            current = self.manifest
            if current is None or getattr(current, "trust_tier", None) != "sandboxed":
                raise SandboxBridgeError("Tier-1 bridge requires a sandboxed manifest")
            self._validate_hard_sandbox()
            self._workspace = Path(workspace).expanduser().resolve() if workspace is not None else None
            self._plugin_data = Path(plugin_data).expanduser().resolve() if plugin_data is not None else None
            self._mandate_writable = normalize_paths([str(path) for path in writable_paths])
            if secrets is not None:
                if not isinstance(secrets, Mapping):
                    raise SandboxBridgeError("Plugin secrets must be a mapping")
                self._secret_env = {}
                for name, value in secrets.items():
                    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name):
                        raise SandboxBridgeError("Invalid plugin secret environment name")
                    if not isinstance(value, str) or not value:
                        raise SandboxBridgeError("Invalid plugin secret value")
                    self._secret_env[f"QMX_PLUGIN_SECRET_{name.upper()}"] = value
            if self._plugin_data is not None:
                self._plugin_data.mkdir(parents=True, exist_ok=True)
            if not self._started:
                entrypoint = _safe_file(self.plugin_dir, "runtime/stdio_host.py")
                self._work_dir = Path(tempfile.mkdtemp(prefix="qmx_plugin_sandbox_")).resolve()
                self._started = True
            if self.running:
                return
            try:
                await self._spawn()
            except BaseException:
                await self._terminate()
                if self._work_dir is not None:
                    shutil.rmtree(self._work_dir, ignore_errors=True)
                    self._work_dir = None
                self._started = False
                raise

    def _policy(self) -> SandboxPolicy:
        permissions = self.manifest.permissions
        roots: dict[str, str] = {
            "PLUGIN_DIR": str(self.plugin_dir),
            "PLUGIN_DATA": str(self._plugin_data or (self._work_dir / "data")),
            "WORKSPACE": str(self._workspace or (self._work_dir / "workspace")),
        }

        def expand(values: Sequence[str]) -> tuple[str, ...]:
            result: list[str] = []
            for raw in values:
                for macro, path in roots.items():
                    token = f"${macro}"
                    if raw == token or raw.startswith(token + "/"):
                        raw = path + raw[len(token):]
                        break
                if not raw.startswith("/"):
                    raise SandboxBridgeError("Plugin permissions require resolved absolute paths")
                if any(part.lower() in {".ssh", ".aws", ".kube", ".gnupg"} for part in Path(raw).parts):
                    raise SandboxBridgeError("Plugin permissions target a protected credential path")
                result.append(raw)
            return _check_authorized_paths(result)

        readable = expand(permissions.readable_paths)
        writable = expand(permissions.writable_paths)
        # The runtime host is executable payload, not an implicit data grant.
        # It is readable because the plugin package itself is approved.
        readable = tuple(dict.fromkeys([str(self.plugin_dir), *readable]))
        writable = tuple(dict.fromkeys([*writable, str(self._work_dir)]))
        if self._mandate_writable:
            allowed_mandate = set(self._mandate_writable)
            writable = tuple(path for path in writable if path in allowed_mandate or any(path == root or path.startswith(root + "/") for root in allowed_mandate))
        else:
            # No mandate grant: only the private process scratch directory may
            # be written. Plugin data is usable only when explicitly included
            # in both the manifest and the caller's writable_paths.
            writable = (str(self._work_dir),)
        return SandboxPolicy(
            cwd=str(self._work_dir),
            mode="strict_exec",
            executable_path=str(Path(sys.executable).resolve()),
            readable_paths=tuple(dict.fromkeys([*_python_reads(), *readable])),
            writable_paths=writable,
            denied_paths=default_denied_paths(str(self._work_dir)),
            allow_network=False,
            allowed_hosts=(),
            env_allowlist=("PATH", "LANG", "LC_ALL", "LC_CTYPE"),
            env_overrides=(
                ("HOME", str(self._work_dir)),
                ("TMPDIR", str(self._work_dir)),
                ("PYTHONDONTWRITEBYTECODE", "1"),
                ("PYTHONNOUSERSITE", "1"),
                *tuple(sorted(self._secret_env.items())),
            ),
            timeout_sec=max(1, math.ceil(self.config.max_wall_sec)),
            max_output_bytes=self.config.max_frame_bytes,
            max_memory_mb=self.config.max_memory_mb,
            max_fsize_bytes=self.config.max_file_bytes,
            strict_enforcement=True,
            merge_stderr=False,
        )

    async def _spawn(self) -> None:
        self._validate_hard_sandbox()
        profile = compile_sbpl_profile(self._policy())
        # Defense in depth: never let a policy compiler regression open TCP,
        # UDP, or loopback in a Tier-1 child.
        if "(deny network*)" not in profile or "(allow network*)" in profile:
            raise SandboxUnavailable("Refusing a Tier-1 profile without global network denial")
        policy = self._policy()
        env = build_sanitized_env(policy)
        entrypoint = _safe_file(self.plugin_dir, "runtime/stdio_host.py")
        argv = ["/usr/bin/sandbox-exec", "-p", profile, str(Path(sys.executable).resolve()), "-I", str(entrypoint)]
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=policy.cwd,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                limit=self.config.max_frame_bytes + 1,
                preexec_fn=_resource_limits(self.config, math.ceil(self.config.max_wall_sec)),
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SandboxBridgeError("Strict sandbox process failed to start") from exc
        self._process_started = time.monotonic()
        self._last_activity = self._process_started
        self._reader_task = asyncio.create_task(self._read_loop(), name="plugin-sandbox-reader")
        self._stderr_task = asyncio.create_task(read_capped(self._proc.stderr, self.config.max_frame_bytes), name="plugin-sandbox-stderr")
        self._idle_task = asyncio.create_task(self._idle_loop(), name="plugin-sandbox-idle")
        self._memory_task = asyncio.create_task(self._memory_watchdog(), name="plugin-sandbox-memory")

    @staticmethod
    def _process_tree_rss_kb(root_pid: int) -> int:
        try:
            result = subprocess.run(
                ["/bin/ps", "-axo", "pid=,ppid=,rss="],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return 0
        if result.returncode != 0:
            return 0
        rows: list[tuple[int, int, int]] = []
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) != 3:
                continue
            try:
                rows.append((int(parts[0]), int(parts[1]), int(parts[2])))
            except ValueError:
                continue
        children: dict[int, list[int]] = {}
        rss_by_pid = {pid: rss for pid, _, rss in rows}
        for pid, ppid, _ in rows:
            children.setdefault(ppid, []).append(pid)
        total = 0
        stack = [root_pid]
        seen: set[int] = set()
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.add(pid)
            total += rss_by_pid.get(pid, 0)
            stack.extend(children.get(pid, ()))
        return total

    async def _memory_watchdog(self) -> None:
        while not self._closed:
            await asyncio.sleep(self.config.memory_check_interval_sec)
            proc = self._proc
            if proc is None or proc.returncode is not None:
                continue
            rss_kb = await asyncio.to_thread(self._process_tree_rss_kb, proc.pid)
            if rss_kb > self.config.max_memory_mb * 1024:
                await self._terminate()
                return

    async def _ensure_running(self) -> None:
        if self._closed:
            raise SandboxBridgeError("Sandbox bridge is closed")
        if self.running:
            if time.monotonic() - self._process_started > self.config.max_wall_sec:
                raise SandboxBridgeError("Sandbox process exceeded its wall-time budget")
            return
        async with self._start_lock:
            if self._closed:
                raise SandboxBridgeError("Sandbox bridge is closed")
            if self.running:
                return
            if not self._started:
                raise SandboxBridgeError("Call start(manifest) before invoking the sandbox")
            if self._restarts >= self.config.max_restarts:
                raise SandboxBridgeError("Sandbox crash restart budget exhausted")
            delay = min(self.config.max_restart_backoff_sec, self.config.restart_backoff_sec * (2 ** self._restarts))
            remaining = self._last_exit + delay - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)
            self._restarts += 1
            await self._spawn()

    async def _send(self, message: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise SandboxBridgeError("Sandbox process is not running")
        frame = _json_bytes(message, self.config.max_frame_bytes)
        async with self._write_lock:
            if self._proc is None or self._proc.stdin is None:
                raise SandboxBridgeError("Sandbox process stopped")
            try:
                self._proc.stdin.write(frame)
                await asyncio.wait_for(self._proc.stdin.drain(), timeout=2.0)
            except (OSError, RuntimeError, asyncio.TimeoutError) as exc:
                raise SandboxBridgeError("Sandbox stdin write failed") from exc

    async def _call(self, method: str, params: Mapping[str, Any], timeout_sec: float | None) -> Any:
        if not isinstance(params, Mapping):
            raise SandboxBridgeError("RPC params must be an object")
        timeout = self.config.default_timeout_sec if timeout_sec is None else timeout_sec
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= self.config.max_timeout_sec:
            raise SandboxBridgeError("Invalid RPC timeout")
        async with asyncio.timeout(timeout):
            async with self._call_slots:
                await self._ensure_running()
                self._next_id += 1
                request_id = self._next_id
                future = asyncio.get_running_loop().create_future()
                self._pending[request_id] = future
                try:
                    await self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params)})
                    result = await future
                    self._last_activity = time.monotonic()
                    return result
                except SandboxBridgeError:
                    if future.done() and not future.cancelled():
                        future.exception()  # Retrieve a protocol failure raised before awaiting.
                    raise
                finally:
                    self._pending.pop(request_id, None)
                    if not future.done():
                        future.cancel()

    async def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None, *, timeout_sec: float | None = None) -> Any:
        """Invoke a plugin tool through ``plugin.call_tool``."""
        if not isinstance(name, str) or not name:
            raise SandboxBridgeError("Tool name is required")
        return await self._call("plugin.call_tool", {"name": name, "arguments": dict(arguments or {})}, timeout_sec)

    async def call_hook(self, point: str, payload: Mapping[str, Any], *, timeout_sec: float | None = None) -> Any:
        """Invoke a standard plugin Hook through ``plugin.call_hook``."""
        if not isinstance(point, str) or not point:
            raise SandboxBridgeError("Hook point is required")
        return await self._call("plugin.call_hook", {"point": point, "payload": dict(payload)}, timeout_sec)

    async def call_card_action(self, action_id: str, arguments: Mapping[str, Any] | None = None, *, timeout_sec: float | None = None) -> Any:
        """Invoke one deterministic plugin card action through JSON-RPC."""
        if not isinstance(action_id, str) or not action_id:
            raise SandboxBridgeError("Card action id is required")
        return await self._call(
            "plugin.call_card_action",
            {"action_id": action_id, "arguments": dict(arguments or {})},
            timeout_sec,
        )

    async def _read_loop(self) -> None:
        proc = self._proc
        failure: BaseException | None = None
        try:
            while proc is not None and proc.stdout is not None:
                try:
                    line = await proc.stdout.readline()
                except ValueError as exc:
                    failure = SandboxBridgeError("JSON-RPC frame exceeds the size limit")
                    break
                if not line:
                    failure = SandboxBridgeError("Sandbox process closed stdout")
                    break
                if len(line) > self.config.max_frame_bytes or not line.endswith(b"\n"):
                    failure = SandboxBridgeError("JSON-RPC frame exceeds the size limit")
                    break
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeError):
                    failure = SandboxBridgeError("Sandbox emitted malformed JSON")
                    break
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    failure = SandboxBridgeError("Sandbox emitted an invalid JSON-RPC envelope")
                    break
                if "method" in message:
                    if not isinstance(message.get("id"), (str, int)) or isinstance(message.get("id"), bool):
                        failure = SandboxBridgeError("Host RPC requests require a scalar id")
                        break
                    if len(self._host_tasks) >= self.config.max_pending_host_requests:
                        failure = SandboxBridgeError("Too many concurrent host RPC requests")
                        break
                    task = asyncio.create_task(self._handle_host_request(message))
                    self._host_tasks.add(task)
                    task.add_done_callback(self._host_tasks.discard)
                elif "id" in message:
                    request_id = message["id"]
                    if isinstance(request_id, bool) or not isinstance(request_id, int):
                        failure = SandboxBridgeError("JSON-RPC response has an invalid id")
                        break
                    future = self._pending.get(request_id)
                    if future is not None and not future.done():
                        if "error" in message:
                            error = message["error"]
                            code = error.get("code") if isinstance(error, dict) else None
                            text = error.get("message") if isinstance(error, dict) else None
                            future.set_exception(SandboxBridgeError(f"Plugin RPC error {code if isinstance(code, int) else 'unknown'}: {text if isinstance(text, str) else 'invalid error'}"))
                        elif "result" in message:
                            future.set_result(message["result"])
                        else:
                            future.set_exception(SandboxBridgeError("JSON-RPC response lacks result or error"))
                else:
                    failure = SandboxBridgeError("JSON-RPC message is neither request nor response")
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = exc
        finally:
            if proc is not None and proc.returncode is None and failure is not None:
                kill_process_tree(proc)
            self._fail_pending(failure or SandboxBridgeError("Sandbox process closed stdout"))
            if self._proc is proc:
                self._last_exit = time.monotonic()
                if self._process_started and time.monotonic() - self._process_started >= self.config.healthy_reset_sec:
                    self._restarts = 0
                if not self._closed:
                    self._proc = None

    def _fail_pending(self, error: BaseException) -> None:
        for future in tuple(self._pending.values()):
            if not future.done():
                future.set_exception(SandboxBridgeError(str(error)))

    async def _handle_host_request(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        response: dict[str, Any]
        try:
            async with self._host_slots:
                if message.get("method") != "host.http_fetch":
                    response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Unknown host method"}}
                else:
                    params = message.get("params")
                    if not isinstance(params, dict) or set(params) - {"url", "method", "headers", "body"}:
                        raise SandboxBridgeError("Invalid host.http_fetch params")
                    permissions = self.manifest.permissions
                    if not permissions.allow_network or "http.fetch" not in permissions.host_capabilities:
                        raise HttpFetchDenied("Host HTTP request denied: plugin lacks network capability")
                    fetcher = self._http_fetcher
                    if fetcher is None:
                        if self._http_fetcher is None:
                            fetcher = SafePluginHttpFetcher(
                                allowed_domains=permissions.allowed_domains,
                                allow_network=permissions.allow_network,
                            )
                            self._http_fetcher = fetcher
                    result = await asyncio.wait_for(asyncio.to_thread(fetcher.fetch, **params), timeout=self.config.default_timeout_sec + 2)
                    response = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except HttpFetchDenied:
            response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32001, "message": "Host HTTP request denied by network policy"}}
        except (TypeError, ValueError, asyncio.TimeoutError):
            response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Invalid host.http_fetch request"}}
        except Exception:
            response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": "Host HTTP request failed"}}
        try:
            await self._send(response)
        except SandboxBridgeError:
            if self._proc is not None:
                kill_process_tree(self._proc)

    async def _idle_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(min(1.0, self.config.idle_timeout_sec))
                if not self.running:
                    return
                if time.monotonic() - self._process_started > self.config.max_wall_sec:
                    await self._terminate()
                    self._last_exit = time.monotonic()
                    return
                if time.monotonic() - self._last_activity >= self.config.idle_timeout_sec:
                    await self._terminate()
                    self._last_exit = time.monotonic()
                    return
        except asyncio.CancelledError:
            raise

    async def _terminate(self) -> None:
        proc, self._proc = self._proc, None
        current_task = asyncio.current_task()
        for task in (self._reader_task, self._stderr_task, self._idle_task, self._memory_task):
            if task is not None and task is not current_task:
                task.cancel()
        self._reader_task = self._stderr_task = self._idle_task = self._memory_task = None
        if proc is not None:
            kill_process_tree(proc)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
        tasks = tuple(self._host_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._host_tasks.clear()
        self._fail_pending(SandboxBridgeError("Sandbox process was terminated"))

    async def close(self) -> None:
        """Kill the process group, cancel readers and remove private scratch."""
        if self._closed:
            return
        self._closed = True
        await self._terminate()
        if self._work_dir is not None:
            shutil.rmtree(self._work_dir, ignore_errors=True)
            self._work_dir = None

    async def __aenter__(self) -> SandboxedPluginBridge:
        await self.start()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()


async def run_sandboxed_argv(
    argv: Sequence[str],
    *,
    cwd: str | Path,
    readable_paths: Sequence[str | Path] = (),
    writable_paths: Sequence[str | Path] = (),
    env_overrides: Sequence[tuple[str, str]] = (),
    stdin_data: bytes = b"",
    timeout_ms: int = 3000,
    max_output_bytes: int = 256 * 1024,
    max_memory_mb: int = 256,
    extra_executables: Sequence[str] = (),
) -> SandboxExecutionResult:
    """Run one short argv in the same strict, network-denied Seatbelt profile.

    This is shared by the compatibility Hook bridge. It is intentionally not a
    general shell API: callers must provide an argv and approved filesystem
    roots. Wall timeout is enforced in milliseconds and the entire process group
    is killed on timeout, cancellation or frame overflow.
    """
    if sys.platform != "darwin":
        raise SandboxUnavailable("Compatibility execution requires a macOS hard sandbox")
    provider = MacOSSeatbeltSandbox()
    if not provider.is_available():
        raise SandboxUnavailable("macOS Seatbelt hard sandbox is unavailable")
    if not argv or any(not isinstance(item, str) or "\x00" in item for item in argv):
        raise SandboxBridgeError("A valid argv is required")
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 1 <= timeout_ms <= 3000:
        raise SandboxBridgeError("Compatibility commands have a maximum 3000ms wall timeout")
    config = SandboxBridgeConfig(max_frame_bytes=max_output_bytes, max_memory_mb=max_memory_mb, max_file_bytes=max_output_bytes)
    cwd_path = Path(cwd).expanduser().resolve()
    scratch = Path(tempfile.mkdtemp(prefix="qmx_hook_sandbox_")).resolve()
    policy = SandboxPolicy(
        cwd=str(cwd_path),
        mode="strict_exec",
        executable_path=str(Path(argv[0]).resolve()),
        readable_paths=tuple(dict.fromkeys([*_python_reads(), *_check_authorized_paths(readable_paths)])),
        writable_paths=tuple(_check_authorized_paths(writable_paths)),
        denied_paths=default_denied_paths(str(scratch)),
        allow_network=False,
        env_allowlist=("PATH", "LANG", "LC_ALL", "LC_CTYPE"),
        env_overrides=(("HOME", str(scratch)), ("TMPDIR", str(scratch)), *env_overrides),
        timeout_sec=math.ceil(timeout_ms / 1000),
        max_output_bytes=max_output_bytes,
        max_memory_mb=max_memory_mb,
        max_fsize_bytes=max_output_bytes,
        strict_enforcement=True,
        merge_stderr=False,
    )
    profile = compile_sbpl_profile(policy)
    if extra_executables:
        from brain.platform.sandbox.macos_seatbelt import _escape_sbpl

        extra_lines: list[str] = []
        for executable in extra_executables:
            path = Path(executable).expanduser().resolve()
            if not path.is_absolute() or not path.is_file() or path.is_symlink():
                raise SandboxBridgeError("Extra sandbox executable must be an approved regular file")
            extra_lines.append(f'(allow process-exec (literal "{_escape_sbpl(str(path))}"))')
        profile = profile.replace("(version 1)\n", "(version 1)\n(allow process-fork)\n" + "\n".join(extra_lines) + "\n", 1)
    if "(deny network*)" not in profile or "(allow network*)" in profile:
        raise SandboxUnavailable("Refusing a compatibility profile without global network denial")
    wrapped = ["/usr/bin/sandbox-exec", "-p", profile, *argv]
    proc: asyncio.subprocess.Process | None = None
    stdout_task: asyncio.Task[bytes] | None = None
    stderr_task: asyncio.Task[bytes] | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *wrapped,
            cwd=policy.cwd,
            env=build_sanitized_env(policy),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_resource_limits(config, math.ceil(timeout_ms / 1000)),
        )
        try:
            proc.stdin.write(stdin_data)
            await proc.stdin.drain()
            proc.stdin.close()
        except (OSError, RuntimeError):
            pass
        stdout_task = asyncio.create_task(read_capped(proc.stdout, max_output_bytes))
        stderr_task = asyncio.create_task(read_capped(proc.stderr, max_output_bytes))
        await asyncio.wait_for(asyncio.gather(stdout_task, stderr_task, proc.wait()), timeout=timeout_ms / 1000)
        return SandboxExecutionResult(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            stdout=stdout_task.result(),
            stderr=stderr_task.result(),
            timed_out=False,
            backend_name=provider.name,
            enforcement_mode="os_enforced",
        )
    except asyncio.TimeoutError:
        return SandboxExecutionResult(-1, b"", b"", True, provider.name, "os_enforced")
    except asyncio.CancelledError:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        raise SandboxBridgeError("Compatibility sandbox failed to start") from exc
    finally:
        if proc is not None:
            if proc.returncode is None:
                kill_process_tree(proc)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
        for task in (stdout_task, stderr_task):
            if task is not None and not task.done():
                task.cancel()
        shutil.rmtree(scratch, ignore_errors=True)


__all__ = [
    "SandboxBridgeConfig",
    "SandboxBridgeError",
    "SandboxUnavailable",
    "SandboxedPluginBridge",
    "run_sandboxed_argv",
]
