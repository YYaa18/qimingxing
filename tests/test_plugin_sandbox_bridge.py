from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from brain.plugins import sandbox_bridge
from brain.plugins.sandbox_bridge import SandboxBridgeConfig, SandboxBridgeError, SandboxedPluginBridge


def manifest(**permissions):
    defaults = dict(
        allow_network=False,
        allowed_domains=(),
        readable_paths=(),
        writable_paths=(),
        host_capabilities=(),
    )
    defaults.update(**permissions)
    return SimpleNamespace(id="demo_plugin", trust_tier="sandboxed", permissions=SimpleNamespace(**defaults))


def test_policy_expands_dollar_prefixed_permission_macros(tmp_path) -> None:
    workspace = tmp_path / "workspace"
    plugin_data = tmp_path / "plugin-data"
    work_dir = tmp_path / "sandbox"
    bridge = SandboxedPluginBridge(
        tmp_path,
        manifest(readable_paths=("$WORKSPACE",), writable_paths=("$PLUGIN_DATA",)),
    )
    bridge._workspace = workspace
    bridge._plugin_data = plugin_data
    bridge._work_dir = work_dir
    bridge._mandate_writable = (str(plugin_data),)

    policy = bridge._policy()

    assert str(workspace) in policy.readable_paths
    assert str(plugin_data) in policy.writable_paths



class FakeProcess:
    def __init__(self, frames: list[dict]) -> None:
        self.stdin = self
        self.write = self._write  # type: ignore[method-assign]
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.returncode = None
        self.pid = 43210
        self.frames = frames
        self.sent = bytearray()
        self.killed = False
        for frame in frames:
            frame.setdefault("jsonrpc", "2.0")
            self.stdout.feed_data(json.dumps(frame).encode() + b"\n")

    def _write(self, data: bytes) -> None:
        self.sent.extend(data)

    async def drain(self) -> None:
        return None

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        self.kill()


@pytest.fixture
def fake_exec(monkeypatch):
    processes: list[FakeProcess] = []
    calls: list[tuple[tuple, dict]] = []

    async def factory(*argv, **kwargs):
        calls.append((argv, kwargs))
        process = FakeProcess(processes_frame.pop(0))
        for frame in process.frames:
            frame.setdefault("jsonrpc", "2.0")
        processes.append(process)
        return process

    processes_frame: list[list[dict]] = []
    kills: list[int] = []
    monkeypatch.setattr(sandbox_bridge.asyncio, "create_subprocess_exec", factory)
    monkeypatch.setattr(sandbox_bridge.os, "killpg", lambda pid, *_: kills.append(pid))
    return processes, calls, processes_frame, kills


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_start_uses_strict_seatbelt_sanitized_env_and_calls_tool(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].append([{"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}])
    bridge = SandboxedPluginBridge(
        tmp_path,
        manifest(),
        config=SandboxBridgeConfig(idle_timeout_sec=3600),
    )
    await bridge.start(plugin_data=tmp_path / "data")
    assert await bridge.call_tool("echo", {"value": "x"}) == {"ok": True}
    argv, kwargs = fake_exec[1][0]
    assert argv[0] == "/usr/bin/sandbox-exec"
    assert "-p" in argv
    profile = argv[argv.index("-p") + 1]
    assert "(deny network*)" in profile
    assert "(allow network*)" not in profile
    assert "(deny default)" in profile
    assert kwargs["start_new_session"] is True
    assert kwargs["limit"] > bridge.config.max_frame_bytes
    assert callable(kwargs["preexec_fn"])
    assert "API_KEY" not in kwargs["env"]
    assert kwargs["env"]["HOME"] != __import__("os").environ.get("HOME")
    assert str(runtime / "stdio_host.py") in argv
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_frame_limit_and_process_cleanup(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].append([{"jsonrpc": "2.0", "id": 1, "result": "x" * (1024 * 1024)}])
    bridge = SandboxedPluginBridge(tmp_path, manifest(), config=SandboxBridgeConfig(max_frame_bytes=4096))
    await bridge.start()
    with pytest.raises(SandboxBridgeError):
        await bridge.call_tool("echo", {})
    await bridge.close()
    assert fake_exec[3] == [43210]


async def test_non_macos_fails_closed(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(sandbox_bridge.sys, "platform", "win32")
    bridge = SandboxedPluginBridge(tmp_path, manifest())
    with pytest.raises(SandboxBridgeError, match="hard sandbox"):
        await bridge.start()
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_host_http_fetch_rpc_reaches_proxy(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].append([
        {"jsonrpc": "2.0", "id": "host-1", "method": "host.http_fetch", "params": {"url": "https://api.example.com"}},
        {"jsonrpc": "2.0", "id": 1, "result": {"done": True}},
    ])
    calls = []

    class Fetcher:
        def fetch(self, url, **kwargs):
            calls.append((url, kwargs))
            return {"status": 200, "headers": {}, "body_base64": ""}

    bridge = SandboxedPluginBridge(
        tmp_path,
        manifest(allow_network=True, allowed_domains=("api.example.com",), host_capabilities=("http.fetch",)),
        http_fetcher=Fetcher(),
    )
    await bridge.start()
    assert await bridge.call_tool("fetch", {}) == {"done": True}
    await asyncio.sleep(0.01)
    assert calls[0][0] == "https://api.example.com"
    assert any(b"host-1" in line and b'"status":200' in line for line in fake_exec[0][0].sent.splitlines())
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_http_fetch_denied_without_network_permission(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].append([
        {"jsonrpc": "2.0", "id": "host-1", "method": "host.http_fetch", "params": {"url": "https://api.example.com"}},
        {"jsonrpc": "2.0", "id": 1, "result": "done"},
    ])
    bridge = SandboxedPluginBridge(tmp_path, manifest())
    await bridge.start()
    assert await bridge.call_tool("fetch", {}) == "done"
    await asyncio.sleep(0.01)
    assert any(b'"code":-32001' in line for line in fake_exec[0][0].sent.splitlines())
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_concurrency_is_bounded_and_call_hook_uses_rpc(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].append([])
    bridge = SandboxedPluginBridge(tmp_path, manifest(), config=SandboxBridgeConfig(max_concurrency=1, idle_timeout_sec=3600))
    await bridge.start()
    process = fake_exec[0][0]
    first = asyncio.create_task(bridge.call_tool("one", {}))
    second = asyncio.create_task(bridge.call_tool("two", {}))
    await asyncio.sleep(0.01)
    assert process.sent.count(b"\n") == 1
    process.stdout.feed_data(b'{"jsonrpc":"2.0","id":1,"result":"first"}\n')
    assert await first == "first"
    await asyncio.sleep(0.01)
    assert process.sent.count(b"\n") == 2
    process.stdout.feed_data(b'{"jsonrpc":"2.0","id":2,"result":"second"}\n')
    assert await second == "second"
    hook = asyncio.create_task(bridge.call_hook("tools/pre_execute", {"tool_name": "echo"}))
    await asyncio.sleep(0.01)
    assert b"plugin.call_hook" in process.sent
    process.stdout.feed_data(b'{"jsonrpc":"2.0","id":3,"result":null}\n')
    assert await hook is None
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_idle_cleanup_and_lazy_restart_with_backoff(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].extend([
        [{"jsonrpc": "2.0", "id": 1, "result": "first"}],
        [{"jsonrpc": "2.0", "id": 2, "result": "second"}],
    ])
    bridge = SandboxedPluginBridge(
        tmp_path,
        manifest(),
        config=SandboxBridgeConfig(idle_timeout_sec=0.02, restart_backoff_sec=0.01),
    )
    await bridge.start()
    assert await bridge.call_tool("echo", {}) == "first"
    await asyncio.sleep(0.05)
    assert not bridge.running
    assert fake_exec[3] == [43210]
    assert await bridge.call_tool("echo", {}) == "second"
    assert len(fake_exec[0]) == 2
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_rpc_timeout_does_not_silently_restart_running_child(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].append([])
    bridge = SandboxedPluginBridge(tmp_path, manifest(), config=SandboxBridgeConfig(idle_timeout_sec=3600))
    await bridge.start()
    with pytest.raises(TimeoutError):
        await bridge.call_tool("hang", {}, timeout_sec=0.01)
    assert bridge.running
    await bridge.close()
    assert fake_exec[3] == [43210]


async def test_call_before_start_fails_without_deadlock(tmp_path) -> None:
    bridge = SandboxedPluginBridge(tmp_path, manifest())
    with pytest.raises(SandboxBridgeError, match="start"):
        await bridge.call_tool("echo", {})
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_missing_seatbelt_binary_fails_closed(tmp_path) -> None:
    from brain.platform.sandbox import MacOSSeatbeltSandbox

    bridge = SandboxedPluginBridge(tmp_path, manifest(), sandbox_provider=MacOSSeatbeltSandbox(tmp_path / "missing"))
    with pytest.raises(SandboxBridgeError, match="unavailable"):
        await bridge.start()
    await bridge.close()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_real_seatbelt_denies_network_env_and_unauthorized_file(tmp_path) -> None:
    plugin_root = tmp_path / "plugin"
    runtime = plugin_root / "runtime"
    runtime.mkdir(parents=True)
    # The host speaks one request and writes JSON results. Any security failure
    # is reported as data so this test asserts kernel enforcement, not crashes.
    script = '''import json, os, socket, sys
from pathlib import Path
request = json.loads(sys.stdin.readline())
result = {}
try:
    result["secret_env"] = os.environ["QMX_TEST_PARENT_SECRET"]
except KeyError as exc:
    result["env_error"] = type(exc).__name__
try:
    result["secret"] = Path(__SECRET_PATH__).read_text()
except OSError as exc:
    result["secret_error"] = type(exc).__name__
try:
    Path(__DENIED_PATH__).write_text("bad")
except OSError as exc:
    result["write_error"] = type(exc).__name__
for family, address in ((socket.AF_INET, ("127.0.0.1", 9)), (socket.AF_INET, ("93.184.216.34", 443))):
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(0.2)
        try:
            sock.connect(address)
            result.setdefault("network", []).append("connected")
        except OSError as exc:
            result.setdefault("network", []).append(type(exc).__name__)
        finally:
            sock.close()
    except OSError as exc:
        result.setdefault("network", []).append(type(exc).__name__)
print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
'''
    secret = tmp_path / "secret.txt"
    secret.write_text("parent-secret")
    denied = tmp_path / "denied.txt"
    (runtime / "stdio_host.py").write_text(script.replace("__SECRET_PATH__", repr(str(secret))).replace("__DENIED_PATH__", repr(str(denied))))
    plugin = SandboxedPluginBridge(plugin_root, manifest())
    # Give only the test host access to probe locations; these are not plugin
    # permissions. They must remain denied because HOME is a private directory.
    import os
    old = os.environ.get("QMX_TEST_SECRET_PATH")
    os.environ["QMX_TEST_SECRET_PATH"] = str(secret)
    os.environ["QMX_TEST_DENIED_WRITE"] = str(denied)
    os.environ["QMX_TEST_PARENT_SECRET"] = "must-not-leak"
    try:
        await plugin.start()
        result = await plugin.call_tool("probe", {}, timeout_sec=3)
    finally:
        await plugin.close()
        if old is None:
            os.environ.pop("QMX_TEST_SECRET_PATH", None)
        else:
            os.environ["QMX_TEST_SECRET_PATH"] = old
        os.environ.pop("QMX_TEST_DENIED_WRITE", None)
    assert "secret" not in result
    assert "secret_env" not in result
    assert result["env_error"] == "KeyError"
    assert result["secret_error"] == "PermissionError"
    assert result["write_error"] == "PermissionError"
    assert result["network"] == ["PermissionError", "PermissionError"]
    assert not denied.exists()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS Seatbelt only")
async def test_http_fetch_errors_are_json_rpc_errors(fake_exec, tmp_path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "stdio_host.py").write_text("pass\n")
    fake_exec[2].append([
        {"jsonrpc": "2.0", "id": "host-1", "method": "host.http_fetch", "params": {"url": "https://127.0.0.1/"}},
        {"jsonrpc": "2.0", "id": 1, "result": "done"},
    ])
    bridge = SandboxedPluginBridge(tmp_path, manifest(allow_network=True, allowed_domains=("api.example.com",)))
    await bridge.start()
    assert await bridge.call_tool("fetch", {}) == "done"
    await asyncio.sleep(0.01)
    assert any(b"Host HTTP request denied" in line for line in fake_exec[0][0].sent.splitlines())
    await bridge.close()
