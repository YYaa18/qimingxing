"""Bounded, per-invocation local IPC for Python sandbox PTC.

The child only receives a capability through its sanitized environment.  There
is no TCP listener, shared directory, or persistent endpoint.  The runtime
source is embedded in the trusted launcher by ``python_sandbox`` so ``python
-I`` can import ``qmx_runtime`` without adding an untrusted directory to
``sys.path``.
"""
from __future__ import annotations

import asyncio
import ctypes
import hmac
import json
import os
import re
import secrets
import struct
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional

DEFAULT_MAX_PTC_CALLS = 25
DEFAULT_MAX_FRAME_BYTES = 1024 * 1024
DEFAULT_MAX_ARGS_BYTES = 64 * 1024
DEFAULT_MAX_RESPONSE_BYTES = 256 * 1024
DEFAULT_MAX_CONCURRENCY = 4
DEFAULT_CALLS_PER_SECOND = 200
HANDSHAKE_TIMEOUT_SEC = 3.0
_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_LENGTH = struct.Struct("!I")


class PTCError(RuntimeError):
    """Safe error surfaced to sandboxed Python code."""


class PTCProtocolError(PTCError):
    pass


def encode_frame(payload: Dict[str, Any], max_bytes: int) -> bytes:
    try:
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise PTCError(f"RPC payload is not strict JSON: {type(exc).__name__}") from exc
    if len(body) > max_bytes:
        raise PTCError(f"RPC frame exceeds {max_bytes} bytes")
    return _LENGTH.pack(len(body)) + body


async def read_frame(reader: asyncio.StreamReader, max_bytes: int) -> Dict[str, Any]:
    header = await reader.readexactly(_LENGTH.size)
    size = _LENGTH.unpack(header)[0]
    if size > max_bytes:
        raise PTCProtocolError(f"RPC frame exceeds {max_bytes} bytes")
    if size == 0:
        raise PTCProtocolError("empty RPC frame")
    body = await reader.readexactly(size)
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PTCProtocolError("invalid UTF-8 JSON RPC frame") from exc
    if not isinstance(value, dict):
        raise PTCProtocolError("RPC frame must be a JSON object")
    return value


async def _write_frame(writer: asyncio.StreamWriter, payload: Dict[str, Any], max_bytes: int) -> None:
    writer.write(encode_frame(payload, max_bytes))
    await writer.drain()


@dataclass(frozen=True)
class PTCLimits:
    max_calls: int = DEFAULT_MAX_PTC_CALLS
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES
    max_args_bytes: int = DEFAULT_MAX_ARGS_BYTES
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    calls_per_second: int = DEFAULT_CALLS_PER_SECOND
    rpc_timeout_sec: int = 55

    def __post_init__(self) -> None:
        values = {
            "max_calls": (1, 100),
            "max_frame_bytes": (4096, 16 * 1024 * 1024),
            "max_args_bytes": (1024, 1024 * 1024),
            "max_response_bytes": (1024, 8 * 1024 * 1024),
            "max_concurrency": (1, 16),
            "calls_per_second": (1, 1000),
            "rpc_timeout_sec": (1, 300),
        }
        for name, (low, high) in values.items():
            value = int(getattr(self, name))
            if not low <= value <= high:
                raise ValueError(f"{name} must be between {low} and {high}")
        if self.max_args_bytes > self.max_frame_bytes:
            raise ValueError("max_args_bytes exceeds max_frame_bytes")
        if self.max_response_bytes > self.max_frame_bytes:
            raise ValueError("max_response_bytes exceeds max_frame_bytes")


@dataclass(frozen=True)
class PTCEndpoint:
    path: str
    token: str
    limits: PTCLimits
    private_dir: str
    owns_private_dir: bool = False


def create_endpoint(private_dir: Path, limits: PTCLimits) -> PTCEndpoint:
    if os.name != "posix":
        raise PTCProtocolError("Unix Domain Socket peer credentials unavailable")
    owns_private_dir = False
    # macOS sockaddr_un.sun_path is 104 bytes. The default macOS TMPDIR can be
    # much longer, so use a short, private sibling directory rather than the
    # (also private) script workdir. Never fall back to a shared/public socket.
    if len(os.fsencode(str(private_dir))) > 70:
        private_dir = Path(tempfile.mkdtemp(prefix="qmxptc-", dir="/tmp"))
        owns_private_dir = True
    private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(private_dir, 0o700)
    path = (private_dir / f"ptc-{secrets.token_hex(16)}.sock").resolve()
    if len(os.fsencode(str(path))) > 100:
        private_dir = Path(tempfile.mkdtemp(prefix="qmxptc-", dir="/tmp"))
        owns_private_dir = True
        os.chmod(private_dir, 0o700)
        path = (private_dir / f"ptc-{secrets.token_hex(16)}.sock").resolve()
    return PTCEndpoint(str(path), secrets.token_urlsafe(32), limits, str(private_dir), owns_private_dir)


def _peer_uid(writer: asyncio.StreamWriter) -> Optional[int]:
    """macOS has no SO_PEERCRED; getpeereid(2) works on macOS and Linux."""
    sock = writer.get_extra_info("socket")
    if sock is None:
        return None
    try:
        uid = ctypes.c_uint32()
        gid = ctypes.c_uint32()
        libc = ctypes.CDLL(None, use_errno=True)
        getpeereid = libc.getpeereid
        getpeereid.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
        getpeereid.restype = ctypes.c_int
        if getpeereid(sock.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
            return None
        return int(uid.value)
    except Exception:
        return None


class PTCServer:
    """One authenticated connection, with bounded concurrency and call budget."""

    def __init__(
        self,
        endpoint: PTCEndpoint,
        dispatch: Callable[[str, Dict[str, Any], int], Awaitable[Any]],
        *,
        cancelled: Optional[asyncio.Event] = None,
    ) -> None:
        self.endpoint = endpoint
        self._dispatch = dispatch
        self._cancelled = cancelled
        self._server: Optional[asyncio.AbstractServer] = None
        self._connections: set[asyncio.Task[Any]] = set()
        self._calls: set[asyncio.Task[Any]] = set()
        self._call_count = 0
        self._rate_stamps: list[float] = []
        self._closed = False

    async def start(self) -> None:
        self._server = await asyncio.start_unix_server(self._accept, path=self.endpoint.path)
        os.chmod(self.endpoint.path, 0o600)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        tasks = [*self._connections, *self._calls]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        Path(self.endpoint.path).unlink(missing_ok=True)
        if self.endpoint.owns_private_dir:
            try:
                Path(self.endpoint.private_dir).rmdir()
            except OSError:
                pass

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._connections.add(task)
        try:
            if self._closed:
                writer.close()
                return
            if self._cancelled is not None and self._cancelled.is_set():
                writer.close()
                return
            peer = _peer_uid(writer)
            if peer is None or peer != os.getuid():
                writer.close()
                return
            try:
                hello = await asyncio.wait_for(
                    read_frame(reader, self.endpoint.limits.max_frame_bytes),
                    HANDSHAKE_TIMEOUT_SEC,
                )
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, PTCError):
                writer.close()
                return
            token = hello.get("token")
            if (
                hello.get("type") != "hello"
                or not isinstance(token, str)
                or not hmac.compare_digest(token, self.endpoint.token)
            ):
                writer.close()
                return
            await _write_frame(writer, {"type": "ready"}, self.endpoint.limits.max_frame_bytes)
            while not self._closed:
                if self._cancelled is not None and self._cancelled.is_set():
                    break
                request = await read_frame(reader, self.endpoint.limits.max_frame_bytes)
                call_id = request.get("id")
                if not isinstance(call_id, str) or not 1 <= len(call_id) <= 64:
                    raise PTCProtocolError("invalid RPC id")
                if request.get("type") != "call":
                    raise PTCProtocolError("expected call frame")
                name = request.get("name")
                if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
                    raise PTCProtocolError("invalid tool name")
                args = request.get("args")
                if not isinstance(args, dict):
                    raise PTCProtocolError("args must be a JSON object")
                try:
                    args_size = len(json.dumps(args, ensure_ascii=False, allow_nan=False).encode("utf-8"))
                except (TypeError, ValueError) as exc:
                    raise PTCProtocolError("args must be strict JSON") from exc
                if args_size > self.endpoint.limits.max_args_bytes:
                    raise PTCProtocolError(f"args exceed {self.endpoint.limits.max_args_bytes} bytes")
                now = time.monotonic()
                self._rate_stamps = [stamp for stamp in self._rate_stamps if now - stamp < 1.0]
                if len(self._rate_stamps) >= self.endpoint.limits.calls_per_second:
                    raise PTCProtocolError("PTC rate limit exceeded")
                self._rate_stamps.append(now)
                if self._call_count >= self.endpoint.limits.max_calls:
                    raise PTCProtocolError(f"max_ptc_calls={self.endpoint.limits.max_calls} exceeded")
                if len(self._calls) >= self.endpoint.limits.max_concurrency:
                    raise PTCProtocolError("PTC concurrency limit exceeded")
                self._call_count += 1
                ordinal = self._call_count
                task = asyncio.create_task(self._run_and_reply(writer, call_id, name, args, ordinal))
                self._calls.add(task)
                task.add_done_callback(self._calls.discard)
        except (asyncio.IncompleteReadError, ConnectionError, PTCError):
            pass
        finally:
            if task is not None:
                self._connections.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _run_and_reply(
        self, writer: asyncio.StreamWriter, call_id: str, name: str, args: Dict[str, Any],
        ordinal: int,
    ) -> None:
        try:
            if self._cancelled is not None and self._cancelled.is_set():
                raise asyncio.CancelledError()
            value = await asyncio.wait_for(
                self._dispatch(name, args, ordinal),
                timeout=self.endpoint.limits.rpc_timeout_sec,
            )
            response: Dict[str, Any] = {"type": "result", "id": call_id, "value": value}
        except asyncio.TimeoutError:
            response = {"type": "error", "id": call_id, "error": "PTC call timed out; dispatched task cancelled"}
        except asyncio.CancelledError:
            response = {"type": "error", "id": call_id, "error": "PTC call cancelled"}
        except PTCError as exc:
            response = {"type": "error", "id": call_id, "error": str(exc)}
        except Exception as exc:
            # Host errors may contain credentials. Only the safe class name is
            # exposed; structured tool failures are sent by the dispatcher.
            response = {"type": "error", "id": call_id, "error": f"PTC dispatch failed: {type(exc).__name__}"}
        try:
            await _write_frame(
                writer, response,
                min(self.endpoint.limits.max_frame_bytes, self.endpoint.limits.max_response_bytes),
            )
        except PTCError:
            # A valid tool result may still exceed the response-specific bound.
            # Replace it with a bounded safe error rather than closing silently.
            try:
                await _write_frame(
                    writer,
                    {"type": "error", "id": call_id, "error": "PTC response exceeds response limit"},
                    min(self.endpoint.limits.max_frame_bytes, self.endpoint.limits.max_response_bytes),
                )
            except (ConnectionError, PTCError):
                pass
        except ConnectionError:
            pass


# This exact source is compiled into a module named qmx_runtime by the trusted
# launcher.  Keep it self-contained: it runs with python -I and no project path.
RUNTIME_SOURCE = r'''"""Trusted qmx_runtime SDK installed by the Python sandbox launcher."""
import asyncio
import json
import os
import socket
import struct

_LENGTH = struct.Struct("!I")
_LOCK = __import__("threading").Lock()
_SERIAL = 0


class PTCCallError(RuntimeError):
    pass


def _frame(payload):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(body) > int(os.environ["QMX_PTC_MAX_FRAME"]):
        raise PTCCallError("RPC frame too large")
    return _LENGTH.pack(len(body)) + body


def _read_exact(sock, size):
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise PTCCallError("PTC connection closed")
        chunks.extend(chunk)
    return bytes(chunks)


def _connect():
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(float(os.environ.get("QMX_PTC_RPC_TIMEOUT", "55")))
    try:
        sock.connect(os.environ["QMX_PTC_SOCKET"])
        sock.sendall(_frame({"type": "hello", "token": os.environ["QMX_PTC_TOKEN"]}))
        header = _read_exact(sock, _LENGTH.size)
        size = _LENGTH.unpack(header)[0]
        if size > int(os.environ["QMX_PTC_MAX_FRAME"]):
            raise PTCCallError("invalid handshake frame")
        reply = json.loads(_read_exact(sock, size).decode("utf-8"))
        if reply.get("type") != "ready":
            raise PTCCallError("PTC capability handshake rejected")
        return sock
    except BaseException:
        sock.close()
        raise


def _call(name, args, call_id):
    if not isinstance(name, str) or not isinstance(args, dict):
        raise PTCCallError("call_tool requires a tool name and arguments object")
    args_json = json.dumps(args, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(args_json.encode("utf-8")) > int(os.environ["QMX_PTC_MAX_ARGS"]):
        raise PTCCallError("tool arguments too large")
    sock = _connect()
    try:
        sock.sendall(_frame({"type": "call", "id": call_id, "name": name, "args": args}))
        header = _read_exact(sock, _LENGTH.size)
        size = _LENGTH.unpack(header)[0]
        if size > int(os.environ["QMX_PTC_MAX_FRAME"]):
            raise PTCCallError("RPC response too large")
        reply = json.loads(_read_exact(sock, size).decode("utf-8"))
        if reply.get("type") == "error":
            raise PTCCallError(str(reply.get("error") or "PTC call failed"))
        if reply.get("type") != "result" or reply.get("id") != call_id:
            raise PTCCallError("invalid RPC response")
        return reply.get("value")
    finally:
        sock.close()


def call_tool(name, args=None):
    """Invoke a host tool through the current sandbox's capability and return structured_value."""
    global _SERIAL
    with _LOCK:
        _SERIAL += 1
        call_id = str(_SERIAL)
    return _call(name, {} if args is None else args, call_id)


async def call_tool_async(name, args=None):
    """Async variant; all calls still share the same per-invocation quota."""
    return await asyncio.to_thread(call_tool, name, args)
'''
