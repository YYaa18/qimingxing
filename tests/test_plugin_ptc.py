from __future__ import annotations

import asyncio
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig
from brain.config_models import PythonSandboxConfig
from brain.llm.models import ToolCallRequest
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.python_sandbox import PythonSandboxTool, _seatbelt_profile
from brain.tools.ptc_ipc import PTCLimits, PTCProtocolError, PTCServer, create_endpoint
from brain.tools.registry import ToolRegistry

pytestmark = pytest.mark.skipif(
    platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").exists(),
    reason="real macOS Seatbelt required",
)


class _Emitter:
    def __init__(self) -> None:
        self.spans: List[Dict[str, Any]] = []

    def start_span(self, **kwargs: Any) -> "_Handle":
        return _Handle(self, kwargs)


class _Handle:
    def __init__(self, emitter: _Emitter, span: Dict[str, Any]) -> None:
        self.emitter = emitter
        self.span_id = f"span_{len(emitter.spans)}"
        self.span = {**span, "span_id": self.span_id}
        self.emitter.spans.append(self.span)

    def finish(self, **kwargs: Any) -> None:
        self.span.update(kwargs)


class _Echo(Tool):
    name = "ptc_echo"
    description = "test echo"
    parameters_schema = {
        "type": "object",
        "properties": {"n": {"type": "integer"}},
        "required": ["n"],
    }
    default_risk = "safe"
    concurrency_safe = True

    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls += 1
        value = {"n": arguments["n"]}
        if arguments["n"] == 999:
            value["credential"] = "sk-testsecret123456789"
        return ToolResult(ok=True, output="not returned", structured_value=value)


class _Confirm(Tool):
    name = "ptc_confirm"
    description = "test approval"
    parameters_schema = {"type": "object", "properties": {}}
    default_risk = "confirm"

    def __init__(self) -> None:
        self.calls = 0
        self.active = 0
        self.max_active = 0

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.05)
        finally:
            self.active -= 1
        return ToolResult(ok=True, output="approved", structured_value={"approved": True})


class _Slow(Tool):
    name = "ptc_slow"
    description = "test cancellation"
    parameters_schema = {"type": "object", "properties": {}}
    default_risk = "safe"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return ToolResult(ok=True, output="slow", structured_value={})


class _GuardDeny:
    reason = "guard says no"
    pitfall_code = "TEST_GUARD"


class _Bus:
    def __init__(self) -> None:
        self.events: List[str] = []
        self.observed: List[Any] = []
        self.deny = False

    async def pre_execute(self, tool_name, frozen_args, risk_level, exec_meta, *, scope=None):
        self.events.append(f"pre:{tool_name}")
        return None

    async def guard(self, tool_name, frozen_args, exec_meta, *, scope=None):
        self.events.append(f"guard:{tool_name}")
        return _GuardDeny() if self.deny and tool_name == "ptc_echo" else None

    async def post_execute(self, tool_name, frozen_args, tool_result, exec_meta, *, scope=None):
        self.events.append(f"post:{tool_name}")
        return None

    def observe_result(self, trace_step, tool_result, *, scope=None):
        self.events.append(f"observe:{trace_step.tool_name}")
        self.observed.append((trace_step, tool_result))

    def drain_result_observations(self, max_items=None):
        return None


class _Harness:
    def __init__(self, tmp_path: Path, monkeypatch: Any, *, timeout: int = 15) -> None:
        self.tmp_path = tmp_path
        self.cfg = AppConfig()
        self.echo = _Echo()
        self.confirm = _Confirm()
        self.slow = _Slow()
        self.emitter = _Emitter()
        self.bus = _Bus()
        self.sandbox = PythonSandboxTool(PythonSandboxConfig(use_seatbelt=True, timeout_sec=timeout, max_timeout_sec=timeout))
        self.registry = ToolRegistry([self.sandbox, self.echo, self.confirm, self.slow])
        self.executor = ToolExecutor(None, hook_bus=self.bus)
        self.sandbox.bind_runtime(executor=self.executor, registry=self.registry)
        self.approvals: List[str] = []
        self.ctx = ToolExecutionContext(
            turn_id="ptc-test",
            session_id="ptc-session",
            config=self.cfg,
            permission_mode="full",
            trace_emitter=self.emitter,
            plugin_hook_bus=self.bus,
            on_approval=self._approval,
        )
        self.work_dirs: List[Path] = []
        real_mkdtemp = __import__("tempfile").mkdtemp

        def tracked_mkdtemp(*args: Any, **kwargs: Any) -> str:
            path = real_mkdtemp(*args, **kwargs)
            self.work_dirs.append(Path(path))
            return path

        monkeypatch.setattr("brain.tools.python_sandbox.tempfile.mkdtemp", tracked_mkdtemp)

    async def _approval(self, tool_name, risk_level, summary, details, timeout_sec):
        self.approvals.append(tool_name)
        return tool_name != "ptc_confirm", False

    async def run_code(self, code: str, **arguments: Any) -> ToolResult:
        # Keep real products outside the private workdir so cleanup assertions
        # can distinguish socket/bootstrap removal from delivered artifacts.
        output = Path(arguments.pop("output_dir", str(self.tmp_path / "out")))
        return await self.executor.execute_tool_call(
            ToolCallRequest(
                id="sandbox-call",
                name="python_sandbox",
                arguments_json=json.dumps({"code": code, "output_dir": str(output), **arguments}),
            ),
            registry=self.registry,
            ctx=self.ctx,
            parent_span_id="model-span",
        )


async def test_ptc_24_calls_same_pipeline_and_parent_span(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    # Exercise ToolExecutor's explicit ctx binding, not the test-only fallback.
    h.sandbox._runtime_executor = None
    h.sandbox._runtime_registry = None
    result = await h.run_code(
        "import qmx_runtime, json\n"
        "values = [qmx_runtime.call_tool('ptc_echo', {'n': n})['n'] for n in range(24)]\n"
        "print(json.dumps({'count': len(values), 'sum': sum(values)}))\n"
    )
    assert result.ok, result.output
    assert json.loads(result.output) == {"count": 24, "sum": 276}
    assert h.echo.calls == 24
    assert h.bus.events.count("pre:ptc_echo") == 24
    assert h.bus.events.count("guard:ptc_echo") == 24
    assert h.bus.events.count("post:ptc_echo") == 24
    assert h.bus.events.count("observe:ptc_echo") == 24
    outers = [span for span in h.emitter.spans if span["component"] == "tool:python_sandbox"]
    assert outers, h.emitter.spans
    outer = outers[0]
    children = [span for span in h.emitter.spans if span["component"] == "tool:ptc_echo"]
    assert len(children) == 24
    assert {span["parent_span_id"] for span in children} == {outer["span_id"]}
    assert all(not path.exists() for path in h.work_dirs)


async def test_ptc_approval_denial_and_recursion(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    h.ctx.permission_mode = "confirm"
    result = await h.run_code(
        "import qmx_runtime\n"
        "try:\n"
        "    qmx_runtime.call_tool('ptc_confirm', {})\n"
        "except qmx_runtime.PTCCallError as exc:\n"
        "    print('APPROVAL', str(exc))\n"
        "for name in ('python_sandbox', 'shell_exec', 'task_dispatch', 'subagent_explore', 'batch_map'):\n"
        "    try:\n"
        "        qmx_runtime.call_tool(name, {})\n"
        "    except qmx_runtime.PTCCallError as exc:\n"
        "        print('RECURSION', name)\n"
    )
    assert result.ok, result.output
    assert "APPROVAL DENIED" in result.output
    assert result.output.count("RECURSION") == 5
    assert h.approvals == ["python_sandbox", "ptc_confirm"]
    assert h.confirm.calls == 0
    components = [span["component"] for span in h.emitter.spans]
    assert components.count("tool:python_sandbox") == 1
    assert "tool:shell_exec" not in components
    assert "tool:task_dispatch" not in components
    assert "tool:subagent_explore" not in components
    assert "tool:batch_map" not in components


async def test_ptc_guard_denial_never_executes_tool(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    h.bus.deny = True
    result = await h.run_code(
        "import qmx_runtime\n"
        "try:\n"
        "    qmx_runtime.call_tool('ptc_echo', {'n': 1})\n"
        "except qmx_runtime.PTCCallError as exc:\n"
        "    print('GUARD', str(exc))\n"
    )
    assert result.ok, result.output
    assert "GUARD BLOCKED: guard says no" in result.output
    assert h.echo.calls == 0
    assert h.bus.events.count("observe:ptc_echo") == 1


async def test_ptc_async_confirm_calls_are_serialized(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    result = await h.run_code(
        "import qmx_runtime, asyncio\n"
        "async def main():\n"
        "    await asyncio.gather(qmx_runtime.call_tool_async('ptc_confirm', {}), qmx_runtime.call_tool_async('ptc_confirm', {}))\n"
        "asyncio.run(main())\n"
        "print('DONE')\n"
    )
    assert result.ok, result.output
    assert "DONE" in result.output
    assert h.confirm.calls == 2
    assert h.confirm.max_active == 1


async def test_ptc_structured_value_is_redacted_before_return(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    result = await h.run_code(
        "import qmx_runtime, json\n"
        "print(json.dumps(qmx_runtime.call_tool('ptc_echo', {'n': 999})))\n"
    )
    assert result.ok, result.output
    value = json.loads(result.output)
    assert value["credential"] == "***REDACTED***"
    assert "sk-testsecret" not in result.output


async def test_ptc_oversized_frame_is_rejected_and_socket_cleaned(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    result = await h.run_code(
        "import qmx_runtime, struct, os\n"
        "sock = qmx_runtime._connect()\n"
        "try:\n"
        "    sock.sendall(struct.pack('!I', int(os.environ['QMX_PTC_MAX_FRAME']) + 1))\n"
        "    reply = sock.recv(10)\n"
        "    if reply != b'':\n"
        "        print('UNEXPECTED')\n"
        "    else:\n"
        "        print('OVERSIZED connection closed')\n"
        "except qmx_runtime.PTCCallError as exc:\n"
        "    print('OVERSIZED', type(exc).__name__)\n"
        "finally:\n"
        "    sock.close()\n"
    )
    assert result.ok, result.output
    assert "OVERSIZED connection closed" in result.output
    assert "UNEXPECTED" not in result.output
    assert h.echo.calls == 0
    assert all(not path.exists() for path in h.work_dirs)


async def test_ptc_invalid_max_calls_cleans_workdir(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    result = await h.sandbox.execute(
        {
            "code": "import qmx_runtime\nprint('never')\n",
            "output_dir": str(tmp_path / "out"),
            "max_ptc_calls": -1,
        },
        h.ctx,
    )
    assert result.ok is False
    assert result.status == "blocked"
    assert "沙箱参数校验失败" in result.output
    assert h.work_dirs
    assert all(not path.exists() for path in h.work_dirs)


async def test_ptc_setup_write_failure_cleans_workdir_without_listener(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    endpoints = []

    def track_endpoint(*args, **kwargs):
        endpoint = create_endpoint(*args, **kwargs)
        endpoints.append(endpoint)
        return endpoint

    monkeypatch.setattr("brain.tools.python_sandbox.create_endpoint", track_endpoint)
    start_called = False

    async def unexpected_start(self):
        nonlocal start_called
        start_called = True
        raise AssertionError("listener must not start before setup completes")

    monkeypatch.setattr("brain.tools.python_sandbox.PTCServer.start", unexpected_start)
    real_write_text = Path.write_text

    def fail_bootstrap(self, *args, **kwargs):
        if self.name == "qmx_bootstrap.py":
            raise OSError("injected bootstrap write failure")
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_bootstrap)
    result = await h.run_code("import qmx_runtime\nprint('never')\n")
    assert result.ok is False
    assert "injected bootstrap write failure" in result.output
    assert start_called is False
    assert len(endpoints) == 1
    assert not Path(endpoints[0].path).exists()
    assert not Path(endpoints[0].private_dir).exists()
    assert all(not path.exists() for path in h.work_dirs)


async def test_ptc_cancellation_kills_child_and_cleans_ipc(tmp_path: Path, monkeypatch: Any) -> None:
    h = _Harness(tmp_path, monkeypatch)
    task = asyncio.create_task(h.run_code("import qmx_runtime\nqmx_runtime.call_tool('ptc_slow', {})\n"))
    await asyncio.wait_for(h.slow.started.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.slow.cancelled.is_set()
    assert all(not path.exists() for path in h.work_dirs)


async def test_ptc_concurrent_invocations_keep_independent_quotas(tmp_path: Path, monkeypatch: Any) -> None:
    first = _Harness(tmp_path / "first", monkeypatch)
    second = _Harness(tmp_path / "second", monkeypatch)
    # Model the real shared registry singleton while turns have distinct ctx.
    second.sandbox = first.sandbox
    second.registry = first.registry
    second.executor = first.executor
    second.echo = first.echo
    second.confirm = first.confirm
    second.slow = first.slow

    async def invoke(harness: _Harness, quota: int) -> ToolResult:
        return await harness.run_code(
            "import qmx_runtime\n"
            "ok = 0\n"
            "for n in range(5):\n"
            "    try:\n"
            "        qmx_runtime.call_tool('ptc_echo', {'n': n})\n"
            "        ok += 1\n"
            "    except qmx_runtime.PTCCallError:\n"
            "        pass\n"
            "print(ok)\n",
            max_ptc_calls=quota,
        )

    low, high = await asyncio.gather(invoke(first, 2), invoke(second, 5))
    assert low.ok, low.output
    assert high.ok, high.output
    assert low.output.strip() == "2"
    assert high.output.strip() == "5"
    assert first.echo.calls == 7


async def test_ptc_response_specific_limit_returns_safe_error(tmp_path: Path) -> None:
    endpoint = create_endpoint(tmp_path / "private", PTCLimits(max_response_bytes=1024))

    async def dispatch(name, args, ordinal):
        return {"large": "x" * 2048}

    class _Writer:
        def __init__(self) -> None:
            self.frames: List[bytes] = []

        def write(self, data: bytes) -> None:
            self.frames.append(data)

        async def drain(self) -> None:
            pass

    server = PTCServer(endpoint, dispatch)
    writer = _Writer()
    await server._run_and_reply(writer, "1", "ptc_echo", {}, 1)
    assert len(writer.frames) == 1
    reply = json.loads(writer.frames[-1][4:])
    assert reply["type"] == "error"
    assert "response limit" in reply["error"]
    await server.aclose()


async def test_ptc_profile_keeps_tcp_and_loopback_denied(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "out"
    socket_path = str(work / "private.sock")
    profile = _seatbelt_profile(work_dir=work, output_dir=out, input_paths=[], ptc_socket=socket_path)
    assert "(deny network*)" in profile
    assert f'(path-literal "{socket_path}")' in profile
    assert profile.index("(deny network*)") < profile.index("(allow network-outbound")
    script = work / "network.py"
    script.write_text(
        "import socket\n"
        "for address in [('1.1.1.1', 80), ('127.0.0.1', 18790)]:\n"
        "    try:\n"
        "        socket.create_connection(address, 0.25)\n"
        "        print('NETWORK_OK')\n"
        "    except OSError:\n"
        "        print('NETWORK_DENIED')\n",
        encoding="utf-8",
    )
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/sandbox-exec", "-p", profile, sys.executable, "-I", str(script),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
    assert proc.returncode == 0
    assert stdout.decode().count("NETWORK_DENIED") == 2
    assert b"NETWORK_OK" not in stdout


async def test_ptc_server_rpc_timeout_cancels_dispatch(tmp_path: Path) -> None:
    endpoint = create_endpoint(tmp_path / "private", PTCLimits(rpc_timeout_sec=1))
    cancelled = asyncio.Event()
    calls = 0

    async def dispatch(name, args, ordinal):
        nonlocal calls
        calls += 1
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    server = PTCServer(endpoint, dispatch)
    await server.start()
    class _Writer:
        def write(self, data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

    task = asyncio.create_task(server._run_and_reply(_Writer(), "1", "ptc_echo", {}, 1))
    await asyncio.wait_for(task, timeout=3)
    assert calls == 1
    assert cancelled.is_set()
    await server.aclose()
    assert not Path(endpoint.path).exists()


async def test_ptc_concurrent_replies_use_request_ordinals(tmp_path: Path) -> None:
    endpoint = create_endpoint(tmp_path / "private", PTCLimits())
    seen: List[int] = []

    async def dispatch(name, args, ordinal):
        await asyncio.sleep(0.01)
        seen.append(ordinal)
        return {"ordinal": ordinal}

    class _Writer:
        def __init__(self) -> None:
            self.frames: List[bytes] = []

        def write(self, data: bytes) -> None:
            self.frames.append(data)

        async def drain(self) -> None:
            pass

    server = PTCServer(endpoint, dispatch)
    server._call_count = 99  # Must never be consulted by in-flight replies.
    writers = [_Writer(), _Writer()]
    await asyncio.gather(
        server._run_and_reply(writers[0], "a", "ptc_echo", {}, 1),
        server._run_and_reply(writers[1], "b", "ptc_echo", {}, 2),
    )
    assert sorted(seen) == [1, 2]
    values = []
    for writer in writers:
        payload = writer.frames[0][4:]
        values.append(json.loads(payload)["value"]["ordinal"])
    assert sorted(values) == [1, 2]
    await server.aclose()
