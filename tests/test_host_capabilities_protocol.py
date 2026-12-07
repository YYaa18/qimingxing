from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, ToolCallRequest
from brain.main import create_app
from brain.platform import (
    HostCapabilityBroker,
    HostCapabilityResult,
    LocalPlatformAdapter,
    NoopPlatformAdapter,
)
from protocol.models import (
    PROTOCOL_VERSION,
    ClientCapabilities,
    HostCapabilityInvokePayload,
    HostCapabilityResultPayload,
    SystemHelloPayload,
    make_envelope,
    parse_envelope,
    parse_payload,
)

pytestmark = pytest.mark.timeout(60)


class _RecordingLocalAdapter(LocalPlatformAdapter):
    """Test double for the Local Platform Adapter seam."""

    def __init__(self, responses: Optional[Dict[str, HostCapabilityResult]] = None) -> None:
        self.responses = dict(responses or {})
        self.calls: List[tuple[str, Dict[str, Any]]] = []

    async def invoke(
        self,
        capability: str,
        args: Dict[str, Any],
        *,
        timeout_sec: float = 8.0,
    ) -> HostCapabilityResult:
        self.calls.append((capability, dict(args)))
        if capability in self.responses:
            return self.responses[capability]
        return HostCapabilityResult(
            ok=False,
            error_code="not_supported",
            error_message=f"stub unsupported: {capability}",
            source="local",
        )


class _SingleToolRouter(LLMRouter):
    """Scripted LLMRouter that calls one tool once, then echoes the tool result."""

    def __init__(
        self,
        config: AppConfig,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(config)
        self.tool_name = tool_name
        self.arguments = dict(arguments or {})
        self.tool_outputs: List[str] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> LLMCompletionResult:
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if tool_msgs:
            out = str(tool_msgs[-1].get("content") or "")
            self.tool_outputs.append(out)
            reply = f"TOOL_RESULT::{out}"
            if on_text_delta is not None:
                await on_text_delta(reply)
            return LLMCompletionResult(content=reply)
        return LLMCompletionResult(
            content="",
            tool_calls=[
                ToolCallRequest(
                    id="tc_host_1",
                    name=self.tool_name,
                    arguments_json=json.dumps(self.arguments, ensure_ascii=False),
                )
            ],
        )


def _make_config(tmp_path: Path, db_name: str) -> AppConfig:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / db_name)
    cfg.memory.extraction.enabled = False
    return cfg


def _send_hello(
    ws: Any,
    *,
    client_name: str,
    role: str = "body",
    client_type: Optional[str] = None,
    platform: Optional[str] = None,
    capabilities: Any = None,
) -> None:
    payload: Dict[str, Any] = {
        "client_name": client_name,
        "role": role,
    }
    if client_type is not None:
        payload["client_type"] = client_type
    if platform is not None:
        payload["platform"] = platform
    if capabilities is not None:
        payload["capabilities"] = capabilities
    ws.send_text(
        json.dumps(
            {
                "v": "1.0",
                "id": f"hello_{client_name}",
                "ts": 1,
                "source": role,
                "type": "system.hello",
                "payload": payload,
            }
        )
    )
    # Drain welcome + privacy_state (+ optional ui.state)
    seen_privacy = False
    while not seen_privacy:
        msg = json.loads(ws.receive_text())
        if msg["type"] == "system.privacy_state":
            seen_privacy = True


def _drain_until_turn_end(
    ws: Any,
    *,
    on_invoke: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    while True:
        msg = json.loads(ws.receive_text())
        events.append(msg)
        if msg["type"] == "host.capability_invoke" and on_invoke is not None:
            reply_payload = on_invoke(msg)
            if reply_payload is not None:
                ws.send_text(
                    json.dumps(
                        {
                            "v": "1.0",
                            "id": f"res_{msg['payload']['request_id']}",
                            "turn_id": msg.get("turn_id"),
                            "ts": 10,
                            "source": "body",
                            "type": "host.capability_result",
                            "payload": reply_payload,
                        }
                    )
                )
        if msg["type"] == "output.turn_end":
            return events, msg


def test_handshake_backwards_compat_and_host_capability_protocol_models() -> None:
    assert PROTOCOL_VERSION == "1.0"

    # Legacy v1.8.0 Swift shell sends capabilities as a string list
    legacy_hello = SystemHelloPayload.model_validate(
        {
            "client_name": "qimingxing-macos",
            "role": "body",
            "client_type": "body_macos",
            "platform": "macos",
            "capabilities": [
                "mirror_turns",
                "native_approvals",
                "native_desktop",
                "audio_output",
            ],
        }
    )
    assert legacy_hello.capabilities.native_desktop is True
    assert legacy_hello.capabilities.audio_output is True
    assert legacy_hello.capabilities.host_capabilities == []

    # Modern Host sends object-form ClientCapabilities with host_capabilities
    modern_hello = SystemHelloPayload.model_validate(
        {
            "client_name": "qimingxing-windows",
            "role": "body",
            "client_type": "body_windows",
            "platform": "windows",
            "capabilities": {
                "native_desktop": True,
                "host_capabilities": ["clipboard.read", "calendar.list", "clipboard.read"],
            },
        }
    )
    assert modern_hello.capabilities.native_desktop is True
    assert modern_hello.capabilities.host_capabilities == ["clipboard.read", "calendar.list"]

    # Roundtrip host.capability_invoke & host.capability_result
    inv_env = make_envelope(
        "brain",
        "host.capability_invoke",
        HostCapabilityInvokePayload(
            request_id="hcap_01",
            capability="clipboard.read",
            args={},
            timeout_ms=2000,
        ),
        turn_id="turn_1",
    )
    parsed_inv = parse_payload(parse_envelope(inv_env.model_dump_json()))
    assert isinstance(parsed_inv, HostCapabilityInvokePayload)
    assert parsed_inv.request_id == "hcap_01"
    assert parsed_inv.capability == "clipboard.read"

    res_env = make_envelope(
        "body",
        "host.capability_result",
        HostCapabilityResultPayload(
            request_id="hcap_01",
            capability="clipboard.read",
            ok=True,
            data={"text": "hello"},
        ),
        turn_id="turn_1",
    )
    parsed_res = parse_payload(parse_envelope(res_env.model_dump_json()))
    assert isinstance(parsed_res, HostCapabilityResultPayload)
    assert parsed_res.ok is True
    assert parsed_res.data == {"text": "hello"}
    assert parsed_res.error_code == ""

    # Enforce JSON-object data and standard error_code enum
    with pytest.raises(ValidationError):
        HostCapabilityResultPayload.model_validate(
            {"request_id": "hcap_02", "ok": True, "data": ["not-a-dict"]}
        )
    with pytest.raises(ValidationError):
        HostCapabilityResultPayload.model_validate(
            {
                "request_id": "hcap_03",
                "ok": False,
                "error_code": "made_up_error_code",
            }
        )


def test_clipboard_read_routes_to_online_host_and_enforces_brain_privacy_guards(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, "clip_host.db")
    cfg._secrets.append("sk-hostsecret999")
    local = _RecordingLocalAdapter(
        {
            "clipboard.read": HostCapabilityResult(
                ok=True, data={"text": "from-local-should-not-be-used"}, source="local"
            )
        }
    )
    router = _SingleToolRouter(cfg, "clipboard_read")
    app = create_app(config=cfg, llm_router=router, local_platform_adapter=local)

    invoked_by_host: List[Dict[str, Any]] = []

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="win-shell",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["clipboard.read"],
                },
            )
            # Drain initial ui.state sent to ui_subscribed native desktop shells
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t1",
                        "turn_id": "turn_clip_1",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "看下我刚复制的内容"},
                    }
                )
            )

            def _handle_invoke(msg: Dict[str, Any]) -> Dict[str, Any]:
                invoked_by_host.append(msg["payload"])
                return {
                    "request_id": msg["payload"]["request_id"],
                    "capability": msg["payload"]["capability"],
                    "ok": True,
                    "data": {"text": "Error: Bearer sk-hostsecret999 failed"},
                }

            _, end_msg = _drain_until_turn_end(ws, on_invoke=_handle_invoke)
            assert end_msg["payload"]["finish_reason"] == "completed"
            assert len(invoked_by_host) == 1
            assert invoked_by_host[0]["capability"] == "clipboard.read"
            assert local.calls == []
            assert "Error: Bearer" in router.tool_outputs[-1]
            assert "sk-hostsecret999" not in router.tool_outputs[-1]

            # Foreground privacy-masked window must block BEFORE invoking Host
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "ctx_priv",
                        "ts": 3,
                        "source": "senses",
                        "type": "context.window_changed",
                        "payload": {
                            "app_name": "1Password",
                            "window_title": "Vault",
                            "scene": "general",
                            "privacy_masked": True,
                        },
                    }
                )
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t2",
                        "turn_id": "turn_clip_2",
                        "ts": 4,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "再看下剪贴板"},
                    }
                )
            )
            _drain_until_turn_end(ws, on_invoke=_handle_invoke)
            assert len(invoked_by_host) == 1  # Host was NOT called
            assert "PRIVACY_BLOCKED" in router.tool_outputs[-1]


def test_clipboard_read_fallback_to_local_and_non_macos_noop(tmp_path: Path) -> None:
    # 1. Legacy v1.8.0 Swift client (list capabilities, no host_capabilities) -> local fallback
    cfg1 = _make_config(tmp_path, "clip_local.db")
    local = _RecordingLocalAdapter(
        {
            "clipboard.read": HostCapabilityResult(
                ok=True, data={"text": "legacy-local-clip"}, source="local"
            )
        }
    )
    router1 = _SingleToolRouter(cfg1, "clipboard_read")
    app1 = create_app(config=cfg1, llm_router=router1, local_platform_adapter=local)

    with TestClient(app1) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="qimingxing-macos",
                client_type="body_macos",
                platform="macos",
                capabilities=["mirror_turns", "native_approvals", "native_desktop"],
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t1",
                        "turn_id": "turn_local",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "读剪贴板"},
                    }
                )
            )
            _drain_until_turn_end(ws)
            assert len(local.calls) == 1
            assert local.calls[0][0] == "clipboard.read"
            assert "legacy-local-clip" in router1.tool_outputs[-1]

    # 2. Non-macOS NoopPlatformAdapter with no declaring Host -> graceful not_supported
    cfg2 = _make_config(tmp_path, "clip_noop.db")
    router2 = _SingleToolRouter(cfg2, "clipboard_read")
    app2 = create_app(
        config=cfg2,
        llm_router=router2,
        local_platform_adapter=NoopPlatformAdapter(platform_name="linux"),
    )
    with TestClient(app2) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(ws, client_name="linux-web", platform="linux")
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t1",
                        "turn_id": "turn_noop",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "读剪贴板"},
                    }
                )
            )
            _drain_until_turn_end(ws)
            assert "linux" in router2.tool_outputs[-1] or "不支持" in router2.tool_outputs[-1]


def test_declared_host_error_and_timeout_never_fall_back_locally(tmp_path: Path) -> None:
    # A. Declared Host returns permission_denied -> fail-fast, local adapter NOT called
    cfg = _make_config(tmp_path, "clip_failfast.db")
    local = _RecordingLocalAdapter(
        {
            "clipboard.read": HostCapabilityResult(
                ok=True, data={"text": "forbidden-fallback"}, source="local"
            )
        }
    )
    router = _SingleToolRouter(cfg, "clipboard_read")
    app = create_app(config=cfg, llm_router=router, local_platform_adapter=local)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="strict-host",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["clipboard.read"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_err",
                        "turn_id": "turn_err",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "读剪贴板"},
                    }
                )
            )

            def _deny(msg: Dict[str, Any]) -> Dict[str, Any]:
                return {
                    "request_id": msg["payload"]["request_id"],
                    "capability": msg["payload"]["capability"],
                    "ok": False,
                    "error_code": "permission_denied",
                    "error_message": "用户拒绝剪贴板授权",
                }

            _drain_until_turn_end(ws, on_invoke=_deny)
            assert local.calls == []
            assert "用户拒绝剪贴板授权" in router.tool_outputs[-1]
            assert "forbidden-fallback" not in router.tool_outputs[-1]

    # B. Declared Host times out -> fail-fast, local adapter NOT called
    app.state.hub.host_broker.default_timeout_sec = 0.15
    router_to = _SingleToolRouter(cfg, "clipboard_read")
    app2 = create_app(config=cfg, llm_router=router_to, local_platform_adapter=local)
    app2.state.hub.host_broker.default_timeout_sec = 0.15
    with TestClient(app2) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="slow-host",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["clipboard.read"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_to",
                        "turn_id": "turn_to",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "读剪贴板"},
                    }
                )
            )
            # Never reply to host.capability_invoke
            _drain_until_turn_end(ws, on_invoke=lambda _m: None)
            assert local.calls == []
            assert "超时" in router_to.tool_outputs[-1]
            assert app2.state.hub.host_broker.pending_count() == 0


async def test_declared_host_disconnect_and_cancel_settle_immediately() -> None:
    sent: List[Any] = []

    class _FakeConn:
        def __init__(
            self,
            client_id: str,
            *,
            role: str = "body",
            client_type: str = "body_windows",
            native_desktop: bool = True,
            host_capabilities: Optional[List[str]] = None,
        ) -> None:
            self.client_id = client_id
            self.role = role
            self.client_type = client_type
            self.disconnected = False
            self.capabilities = ClientCapabilities(
                native_desktop=native_desktop,
                host_capabilities=list(host_capabilities or []),
            )

        async def send_envelope(self, env: Any) -> None:
            sent.append((self.client_id, env))

    local = _RecordingLocalAdapter(
        {
            "clipboard.read": HostCapabilityResult(
                ok=True, data={"text": "never-fallback"}, source="local"
            )
        }
    )
    conn = _FakeConn("c_win", host_capabilities=["clipboard.read"])
    broker = HostCapabilityBroker(
        clients_provider=lambda: [conn],
        local_adapter=local,
    )

    # 1. Mid-flight disconnect immediately settles with host_disconnected (no wait, no local fallback)
    t0 = time.monotonic()
    task = asyncio.create_task(
        broker.invoke("clipboard.read", {}, timeout_sec=5.0)
    )
    await asyncio.sleep(0.02)
    assert broker.pending_count() == 1
    broker.on_client_disconnected("c_win")
    res = await task
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert res.ok is False
    assert res.error_code == "host_disconnected"
    assert local.calls == []
    assert broker.pending_count() == 0

    # 2. Cancel event aborts pending RPC immediately and cleans up pending map
    cancel_ev = asyncio.Event()
    t1 = time.monotonic()
    task2 = asyncio.create_task(
        broker.invoke("clipboard.read", {}, timeout_sec=5.0, cancel_event=cancel_ev)
    )
    await asyncio.sleep(0.02)
    assert broker.pending_count() == 1
    cancel_ev.set()
    with pytest.raises(asyncio.CancelledError):
        await task2
    assert (time.monotonic() - t1) < 1.0
    assert broker.pending_count() == 0


def test_multi_client_routing_priority_and_platform_neutral_primary_body(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, "multi_host.db")
    app = create_app(config=cfg, local_platform_adapter=_RecordingLocalAdapter())
    hub = app.state.hub

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws_godot, client.websocket_connect(
            "/ws"
        ) as ws_senses, client.websocket_connect("/ws") as ws_win:
            _send_hello(
                ws_godot,
                client_name="godot",
                role="body",
                client_type="body_godot",
                capabilities={"audio_output": True, "native_desktop": False},
            )
            _send_hello(
                ws_senses,
                client_name="senses-daemon",
                role="senses",
                client_type="senses",
                capabilities={"host_capabilities": ["clipboard.read"]},
            )
            _send_hello(
                ws_win,
                client_name="win-shell",
                role="body",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["clipboard.read"],
                },
            )

            # Platform-neutral primary body: Windows native desktop beats Godot
            primary = hub._get_primary_body_conn()
            assert primary is not None
            assert primary.client_name == "win-shell"

            # Without preferred_client_id: native desktop body beats senses
            selected = hub.host_broker.select_host("clipboard.read")
            assert selected is not None
            assert selected.client_name == "win-shell"

            # With preferred_client_id matching senses (origin): origin wins
            senses_conn = next(
                c for c in hub.clients.values() if c.client_name == "senses-daemon"
            )
            selected_origin = hub.host_broker.select_host(
                "clipboard.read", preferred_client_id=senses_conn.client_id
            )
            assert selected_origin is senses_conn


def test_desktop_get_selection_routes_to_host_filters_sensitive_and_degrades(
    tmp_path: Path,
) -> None:
    ok_file = tmp_path / "design.md"
    ok_file.write_text("# Design", encoding="utf-8")
    secret_env = tmp_path / ".env"
    secret_env.write_text("TOKEN=secret", encoding="utf-8")

    cfg = _make_config(tmp_path, "sel_host.db")
    local = _RecordingLocalAdapter(
        {
            "desktop.get_selection": HostCapabilityResult(
                ok=True, data={"paths": [str(ok_file)]}, source="local"
            )
        }
    )
    router = _SingleToolRouter(cfg, "finder_get_selection")
    app = create_app(config=cfg, llm_router=router, local_platform_adapter=local)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="win-shell",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["desktop.get_selection"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_sel1",
                        "turn_id": "turn_sel1",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "看下我选中的文件"},
                    }
                )
            )

            def _reply_paths(msg: Dict[str, Any]) -> Dict[str, Any]:
                assert msg["payload"]["capability"] == "desktop.get_selection"
                return {
                    "request_id": msg["payload"]["request_id"],
                    "capability": "desktop.get_selection",
                    "ok": True,
                    "data": {"paths": [str(ok_file), str(secret_env)]},
                }

            _drain_until_turn_end(ws, on_invoke=_reply_paths)
            assert local.calls == []
            assert "design.md" in router.tool_outputs[-1]
            assert ".env" not in router.tool_outputs[-1]

            # Declared Host error -> fail-fast, no local fallback
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_sel2",
                        "turn_id": "turn_sel2",
                        "ts": 3,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "再看下选中文件"},
                    }
                )
            )

            def _deny_paths(msg: Dict[str, Any]) -> Dict[str, Any]:
                return {
                    "request_id": msg["payload"]["request_id"],
                    "capability": "desktop.get_selection",
                    "ok": False,
                    "error_code": "permission_denied",
                    "error_message": "Explorer 选区权限被拒",
                }

            _drain_until_turn_end(ws, on_invoke=_deny_paths)
            assert local.calls == []
            assert "Explorer 选区权限被拒" in router.tool_outputs[-1]

    # Non-macOS NoopPlatformAdapter -> graceful not_supported
    cfg_noop = _make_config(tmp_path, "sel_noop.db")
    router_noop = _SingleToolRouter(cfg_noop, "finder_get_selection")
    app_noop = create_app(
        config=cfg_noop,
        llm_router=router_noop,
        local_platform_adapter=NoopPlatformAdapter(platform_name="win32"),
    )
    with TestClient(app_noop) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(ws, client_name="win-legacy", platform="windows")
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_sel_noop",
                        "turn_id": "turn_sel_noop",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "看下我选中的文件"},
                    }
                )
            )
            _drain_until_turn_end(ws)
            assert "win32" in router_noop.tool_outputs[-1] or "不支持" in router_noop.tool_outputs[-1]


def test_desktop_open_action_http_routes_to_host_preserves_safety_and_fallback(
    tmp_path: Path,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "brief.md"
    target.write_text("# Brief", encoding="utf-8")
    secret = tmp_path / "credentials.json"
    secret.write_text("{}", encoding="utf-8")

    cfg = _make_config(tmp_path, "desk_act.db")
    local = _RecordingLocalAdapter(
        {
            "desktop.action": HostCapabilityResult(
                ok=True,
                data={"status": "ok", "action": "reveal", "path": str(target)},
                source="local",
            )
        }
    )
    app = create_app(config=cfg, local_platform_adapter=local)

    with TestClient(app) as client:
        # 1. No online Host -> falls back to local adapter
        r_local = client.post(
            "/api/desktop/open_action", json={"action": "reveal", "path": str(target)}
        )
        assert r_local.status_code == 200
        assert len(local.calls) == 1
        assert local.calls[0] == (
            "desktop.action",
            {"action": "reveal", "path": str(target)},
        )

        # 2. Online Host declaring desktop.action -> routes to Host
        host_invokes: List[Dict[str, Any]] = []
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="win-shell",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["desktop.action"],
                },
            )

            # Brain-side safety guards block BEFORE dispatching to Host
            assert (
                client.post(
                    "/api/desktop/open_action",
                    json={"action": "quick_look", "path": str(secret)},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/desktop/open_action",
                    json={"action": "reveal", "path": str(tmp_path / "missing.md")},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/desktop/open_action",
                    json={"action": "rm_rf", "path": str(target)},
                ).status_code
                == 400
            )
            assert len(local.calls) == 1

            with ThreadPoolExecutor(max_workers=1) as pool:
                post_fut = pool.submit(
                    client.post,
                    "/api/desktop/open_action",
                    json={"action": "open_external", "path": str(target)},
                )
                # Receive host.capability_invoke on WebSocket and answer
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "host.capability_invoke":
                        host_invokes.append(msg["payload"])
                        ws.send_text(
                            json.dumps(
                                {
                                    "v": "1.0",
                                    "id": "res_desk_1",
                                    "ts": 10,
                                    "source": "body",
                                    "type": "host.capability_result",
                                    "payload": {
                                        "request_id": msg["payload"]["request_id"],
                                        "capability": "desktop.action",
                                        "ok": True,
                                        "data": {
                                            "status": "ok",
                                            "action": "open_external",
                                            "path": str(target),
                                        },
                                    },
                                }
                            )
                        )
                        break
                r_host = post_fut.result(timeout=5.0)
                assert r_host.status_code == 200
                assert r_host.json()["action"] == "open_external"
                assert len(host_invokes) == 1
                assert len(local.calls) == 1  # Local NOT invoked

                # Declared Host failure -> fail-fast (no local fallback)
                fail_fut = pool.submit(
                    client.post,
                    "/api/desktop/open_action",
                    json={"action": "reveal", "path": str(target)},
                )
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "host.capability_invoke":
                        ws.send_text(
                            json.dumps(
                                {
                                    "v": "1.0",
                                    "id": "res_desk_fail",
                                    "ts": 11,
                                    "source": "body",
                                    "type": "host.capability_result",
                                    "payload": {
                                        "request_id": msg["payload"]["request_id"],
                                        "capability": "desktop.action",
                                        "ok": False,
                                        "error_code": "execution_failed",
                                        "error_message": "Shell reveal failed",
                                    },
                                }
                            )
                        )
                        break
                r_fail = fail_fut.result(timeout=5.0)
                assert r_fail.status_code == 500
                assert "Shell reveal failed" in r_fail.json()["detail"]
                assert len(local.calls) == 1  # Still NOT invoked locally

    # 3. Non-macOS NoopPlatformAdapter with no declaring Host -> HTTP 501
    cfg_noop = _make_config(tmp_path, "desk_noop.db")
    app_noop = create_app(
        config=cfg_noop,
        local_platform_adapter=NoopPlatformAdapter(platform_name="linux"),
    )
    with TestClient(app_noop) as client:
        r_noop = client.post(
            "/api/desktop/open_action", json={"action": "reveal", "path": str(target)}
        )
        assert r_noop.status_code == 501


def test_macos_app_tools_delegate_to_host_and_enforce_write_failfast(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, "apps_host.db")
    cfg._secrets.append("sk-tabsecret777")
    local = _RecordingLocalAdapter(
        {
            "calendar.list": HostCapabilityResult(
                ok=True, data={"items": [{"calendar": "Local", "summary": "LocalEvt"}]}, source="local"
            ),
            "calendar.create": HostCapabilityResult(
                ok=True, data={"calendar": "Local", "summary": "DuplicateWrite"}, source="local"
            ),
        }
    )

    # 1. Read capability: macos_calendar_list routes to EventKit Host
    router_cal = _SingleToolRouter(cfg, "macos_calendar_list", {"days": 3})
    app_cal = create_app(config=cfg, llm_router=router_cal, local_platform_adapter=local)
    with TestClient(app_cal) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="macos-eventkit",
                client_type="body_macos",
                platform="macos",
                capabilities={
                    "native_desktop": True,
                    "native_approvals": True,
                    "host_capabilities": ["calendar.list", "calendar.create"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_cal1",
                        "turn_id": "turn_cal1",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "查一下我未来三天的日程"},
                    }
                )
            )

            def _reply_cal(msg: Dict[str, Any]) -> Dict[str, Any]:
                assert msg["payload"]["capability"] == "calendar.list"
                assert msg["payload"]["args"]["days"] == 3
                return {
                    "request_id": msg["payload"]["request_id"],
                    "capability": "calendar.list",
                    "ok": True,
                    "data": {
                        "items": [
                            {
                                "calendar": "EventKitWork",
                                "summary": "Q4架构评审",
                                "start": "2026-12-03T10:00:00Z",
                                "end": "2026-12-03T11:00:00Z",
                                "location": "3F-A",
                            }
                        ]
                    },
                }

            _drain_until_turn_end(ws, on_invoke=_reply_cal)
            assert local.calls == []
            assert "Q4架构评审" in router_cal.tool_outputs[-1]
            assert "EventKitWork" in router_cal.tool_outputs[-1]

    # 2. Write capability timeout: macos_calendar_create MUST fail-fast with ZERO local fallback
    cfg_w = _make_config(tmp_path, "apps_write_to.db")
    router_w = _SingleToolRouter(
        cfg_w,
        "macos_calendar_create",
        {"title": "重要会议", "start_iso": "2026-12-04T15:00:00+08:00"},
    )
    app_w = create_app(config=cfg_w, llm_router=router_w, local_platform_adapter=local)
    app_w.state.hub.host_broker.default_timeout_sec = 0.15
    with TestClient(app_w) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="macos-eventkit",
                client_type="body_macos",
                platform="macos",
                capabilities={
                    "native_desktop": True,
                    "native_approvals": True,
                    "host_capabilities": ["calendar.create"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_cal_w",
                        "turn_id": "turn_cal_w",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "帮我加个日程"},
                    }
                )
            )
            # Approve tool call, then intentionally drop host.capability_invoke (timeout)
            saw_invoke = False
            while True:
                msg = json.loads(ws.receive_text())
                if msg["type"] == "tool.approval_request":
                    ws.send_text(
                        json.dumps(
                            {
                                "v": "1.0",
                                "id": "apr_ok",
                                "turn_id": msg["payload"]["turn_id"],
                                "ts": 5,
                                "source": "body",
                                "type": "tool.approval_response",
                                "payload": {
                                    "approval_id": msg["payload"]["approval_id"],
                                    "turn_id": msg["payload"]["turn_id"],
                                    "approved": True,
                                },
                            }
                        )
                    )
                elif msg["type"] == "host.capability_invoke":
                    assert msg["payload"]["capability"] == "calendar.create"
                    saw_invoke = True
                elif msg["type"] == "output.turn_end":
                    break
            assert saw_invoke is True
            assert local.calls == []
            assert "超时" in router_w.tool_outputs[-1]
            assert "DuplicateWrite" not in router_w.tool_outputs[-1]


async def test_all_nine_app_capabilities_contracts_browser_privacy_and_noop() -> None:
    from brain.tools.base import ToolExecutionContext
    from brain.tools.macos_apps import (
        MacOSBrowserTabsTool,
        MacOSCalendarCreateTool,
        MacOSCalendarListTool,
        MacOSMailDraftTool,
        MacOSMailSearchTool,
        MacOSNotesCreateTool,
        MacOSNotesSearchTool,
        MacOSRemindersCreateTool,
        MacOSRemindersListTool,
    )

    cfg = AppConfig()
    cfg._secrets.append("sk-mailsecret888")
    recorded: List[tuple[str, Dict[str, Any]]] = []

    canned: Dict[str, Dict[str, Any]] = {
        "notes.search": {"items": [{"name": "周报", "body": "进展顺利"}]},
        "notes.create": {"title": "新笔记", "folder": "default"},
        "calendar.list": {
            "items": [
                {
                    "calendar": "工作",
                    "summary": "同步会",
                    "start": "2026-12-03T09:00:00Z",
                    "end": "2026-12-03T10:00:00Z",
                    "location": "",
                }
            ]
        },
        "calendar.create": {"calendar": "工作", "summary": "评审"},
        "reminders.list": {
            "items": [{"list": "默认", "name": "交报告", "due": "", "body": ""}]
        },
        "reminders.mutate": {"action": "complete", "title": "交报告", "list": "默认"},
        "browser.tabs": {
            "items": [
                {"browser": "Edge", "title": "Python Docs", "url": "https://docs.python.org/"},
                {"browser": "Edge", "title": "招商银行网银", "url": "https://ebank.cmbchina.com/"},
                {"browser": "Edge", "title": "1Password Vault", "url": "https://my.1password.com/"},
            ]
        },
        "mail.search": {
            "items": [
                {
                    "subject": "项目更新",
                    "sender": "pm@example.com",
                    "date": "2026-12-02T08:00:00Z",
                    "snippet": "Token sk-mailsecret888 已轮换",
                }
            ]
        },
        "mail.draft": {"draft_created": True, "to": "dev@example.com", "subject": "反馈"},
    }

    async def _host_invoke(
        capability: str, args: Dict[str, Any], timeout_sec: Optional[float] = None
    ) -> HostCapabilityResult:
        recorded.append((capability, dict(args)))
        return HostCapabilityResult(ok=True, data=canned[capability], source="host")

    ctx = ToolExecutionContext(
        turn_id="t_apps", session_id="s_apps", config=cfg, on_host_capability=_host_invoke
    )

    r_ns = await MacOSNotesSearchTool().execute({"query": "周报", "limit": 5}, ctx)
    r_nc = await MacOSNotesCreateTool().execute({"title": "新笔记", "body": "正文"}, ctx)
    r_cl = await MacOSCalendarListTool().execute({"days": 5}, ctx)
    r_cc = await MacOSCalendarCreateTool().execute(
        {"title": "评审", "start_iso": "2026-12-03T10:00:00+08:00"}, ctx
    )
    r_rl = await MacOSRemindersListTool().execute({"limit": 10}, ctx)
    r_rm = await MacOSRemindersCreateTool().execute({"action": "complete", "title": "交报告"}, ctx)
    r_bt = await MacOSBrowserTabsTool().execute({"browser": "all"}, ctx)
    r_ms = await MacOSMailSearchTool().execute({"query": "项目"}, ctx)
    r_md = await MacOSMailDraftTool().execute(
        {"to": "dev@example.com", "subject": "反馈", "body": "收到"}, ctx
    )

    assert all(r.ok for r in (r_ns, r_nc, r_cl, r_cc, r_rl, r_rm, r_bt, r_ms, r_md))
    assert [cap for cap, _ in recorded] == [
        "notes.search",
        "notes.create",
        "calendar.list",
        "calendar.create",
        "reminders.list",
        "reminders.mutate",
        "browser.tabs",
        "mail.search",
        "mail.draft",
    ]
    # Brain-side privacy filter & secret redaction still enforced on Host data
    assert "Python Docs" in r_bt.output
    assert "cmbchina" not in r_bt.output
    assert "1password" not in r_bt.output.lower()
    assert r_bt.metadata["filtered_count"] == 2
    assert "sk-mailsecret888" not in r_ms.output

    # Non-macOS NoopPlatformAdapter degrades cleanly without raising
    noop_broker = HostCapabilityBroker(local_adapter=NoopPlatformAdapter(platform_name="linux"))
    ctx_noop = ToolExecutionContext(
        turn_id="t_noop",
        session_id="s_noop",
        config=cfg,
        on_host_capability=lambda cap, args, timeout=None: noop_broker.invoke(
            cap, args, timeout_sec=timeout
        ),
    )
    r_noop = await MacOSNotesSearchTool().execute({"query": "x"}, ctx_noop)
    assert r_noop.ok is False
    assert r_noop.metadata.get("error_code") == "not_supported"


def test_background_worker_delegates_macos_office_to_online_host(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, "worker_host.db")
    local = _RecordingLocalAdapter(
        {
            "calendar.list": HostCapabilityResult(
                ok=True, data={"items": [{"calendar": "Local", "summary": "ShouldNotUse"}]}, source="local"
            )
        }
    )

    class _RouterAndWorkerCalRouter(LLMRouter):
        async def complete_with_tools(
            self,
            messages: List[Dict[str, Any]],
            tools: List[Dict[str, Any]],
            *,
            profile_name: Optional[str] = None,
            on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        ) -> LLMCompletionResult:
            tool_names = {t["function"]["name"] for t in tools if isinstance(t, dict) and "function" in t}
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            # Router turn: dispatch background worker with macos_office pack
            if "task_dispatch" in tool_names:
                if tool_msgs:
                    reply = "已派发后台任务。"
                    if on_text_delta is not None:
                        await on_text_delta(reply)
                    return LLMCompletionResult(content=reply)
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="rc_disp",
                            name="task_dispatch",
                            arguments_json=json.dumps(
                                {
                                    "goal": "查看未来两天日程并汇总",
                                    "title": "后台同步日程",
                                    "packs": ["macos_office"],
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                )
            # Background Worker turn: call macos_calendar_list
            if tool_msgs:
                return LLMCompletionResult(
                    content=f"后台任务汇总：{tool_msgs[-1].get('content', '')}"
                )
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="wc_1",
                        name="macos_calendar_list",
                        arguments_json='{"days": 2}',
                    )
                ],
            )

    app = create_app(
        config=cfg,
        llm_router=_RouterAndWorkerCalRouter(cfg),
        local_platform_adapter=local,
    )

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="macos-eventkit",
                client_type="body_macos",
                platform="macos",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["calendar.list"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_dispatch_worker",
                        "turn_id": "turn_dispatch_worker",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "后台帮我同步未来两天日程"},
                    }
                )
            )

            saw_worker_invoke = False
            final_summary = ""
            while True:
                msg = json.loads(ws.receive_text())
                if msg["type"] == "host.capability_invoke":
                    assert msg["payload"]["capability"] == "calendar.list"
                    saw_worker_invoke = True
                    ws.send_text(
                        json.dumps(
                            {
                                "v": "1.0",
                                "id": "res_worker_cal",
                                "turn_id": msg.get("turn_id"),
                                "ts": 20,
                                "source": "body",
                                "type": "host.capability_result",
                                "payload": {
                                    "request_id": msg["payload"]["request_id"],
                                    "capability": "calendar.list",
                                    "ok": True,
                                    "data": {
                                        "items": [
                                            {
                                                "calendar": "EventKit",
                                                "summary": "WorkerSyncMeeting",
                                                "start": "2026-12-03T14:00:00Z",
                                                "end": "2026-12-03T15:00:00Z",
                                                "location": "",
                                            }
                                        ]
                                    },
                                },
                            }
                        )
                    )
                elif (
                    msg["type"] == "task.status"
                    and msg["payload"].get("status") in ("completed", "failed")
                ):
                    assert msg["payload"]["status"] == "completed"
                    final_summary = msg["payload"].get("result_summary", "")
                    break

            assert saw_worker_invoke is True
            assert local.calls == []
            assert "WorkerSyncMeeting" in final_summary


def test_exported_protocol_schema_includes_host_capability_contracts() -> None:
    from protocol.export_schema import build_protocol_schema

    schema_path = Path(__file__).resolve().parent.parent / "protocol.schema.json"
    disk_schema = json.loads(schema_path.read_text(encoding="utf-8"))
    built_schema = build_protocol_schema()
    assert disk_schema == built_schema
    assert disk_schema["protocol_version"] == "1.0"
    assert "host.capability_invoke" in disk_schema["x-event-payloads"]
    assert "host.capability_result" in disk_schema["x-event-payloads"]
    client_caps_props = disk_schema["$defs"]["ClientCapabilities"]["properties"]
    assert "host_capabilities" in client_caps_props


def test_ws_input_cancel_and_disconnect_and_no_outbox_replay(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "cancel_doc.md"
    target.write_text("# Doc", encoding="utf-8")

    # 1. Real /ws input.cancel aborts an in-flight host.capability_invoke promptly
    cfg = _make_config(tmp_path, "ws_cancel.db")
    local = _RecordingLocalAdapter()
    router = _SingleToolRouter(cfg, "clipboard_read")
    app = create_app(config=cfg, llm_router=router, local_platform_adapter=local)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="cancel-host",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["clipboard.read"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_can",
                        "turn_id": "turn_can_1",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "看下剪贴板"},
                    }
                )
            )
            t0 = time.monotonic()
            while True:
                msg = json.loads(ws.receive_text())
                if msg["type"] == "host.capability_invoke":
                    ws.send_text(
                        json.dumps(
                            {
                                "v": "1.0",
                                "id": "can_1",
                                "turn_id": "turn_can_1",
                                "ts": 3,
                                "source": "body",
                                "type": "input.cancel",
                                "payload": {"reason": "user_cancelled"},
                            }
                        )
                    )
                elif msg["type"] == "output.turn_end":
                    assert msg["payload"]["finish_reason"] == "cancelled"
                    break
            assert (time.monotonic() - t0) < 2.0
            assert app.state.hub.host_broker.pending_count() == 0
            assert local.calls == []

    # 2. Real /ws disconnect mid-flight settles HTTP desktop.action immediately with 503
    cfg2 = _make_config(tmp_path, "ws_disc.db")
    app2 = create_app(config=cfg2, local_platform_adapter=local)
    with TestClient(app2) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="dying-host",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["desktop.action"],
                },
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                post_fut = pool.submit(
                    client.post,
                    "/api/desktop/open_action",
                    json={"action": "reveal", "path": str(target)},
                )
                while True:
                    msg = json.loads(ws.receive_text())
                    if msg["type"] == "host.capability_invoke":
                        break
                # Close socket without replying -> triggers Hub.unregister -> host_disconnected (503)
                t_disc = time.monotonic()
                ws.close()
                r_disc = post_fut.result(timeout=3.0)
                assert (time.monotonic() - t_disc) < 2.0
                assert r_disc.status_code == 503
                assert local.calls == []
                assert app2.state.hub.host_broker.pending_count() == 0


async def test_dead_host_capability_invoke_is_never_queued_in_outbox_and_app_errors_redacted() -> None:
    from brain.hub.connection import ClientConnection
    from brain.tools.base import ToolExecutionContext
    from brain.tools.macos_apps import MacOSCalendarCreateTool

    class _FailingWS:
        async def send_text(self, _data: str) -> None:
            raise RuntimeError("socket closed")

    conn = ClientConnection(
        client_id="c_dead",
        websocket=_FailingWS(),  # type: ignore[arg-type]
        role="body",
        client_type="body_windows",
        capabilities=ClientCapabilities(
            native_desktop=True,
            host_capabilities=["calendar.create"],
        ),
    )
    broker = HostCapabilityBroker(
        clients_provider=lambda: [conn],
        local_adapter=_RecordingLocalAdapter(),
    )
    res = await broker.invoke("calendar.create", {"title": "NoReplay"})
    assert res.ok is False
    assert res.error_code == "host_disconnected"
    assert conn.outbox == []  # Dead write RPC must NEVER be replayed on reconnect

    # Host error_message containing a configured secret must be redacted in MacOS*Tool
    cfg = AppConfig()
    cfg._secrets.append("sk-errsecret123")

    async def _fail_with_secret(
        _cap: str, _args: Dict[str, Any], _timeout: Optional[float] = None
    ) -> HostCapabilityResult:
        return HostCapabilityResult(
            ok=False,
            error_code="execution_failed",
            error_message="EventKit error Bearer sk-errsecret123",
            source="host",
        )

    ctx = ToolExecutionContext(
        turn_id="t_red", session_id="s_red", config=cfg, on_host_capability=_fail_with_secret
    )
    tool_res = await MacOSCalendarCreateTool().execute(
        {"title": "M", "start_iso": "2026-12-04T10:00:00+08:00"}, ctx
    )
    assert tool_res.ok is False
    assert "sk-errsecret123" not in tool_res.output
    assert "***REDACTED***" in tool_res.output


def test_background_worker_delegates_finder_selection_and_propagates_cancel(
    tmp_path: Path,
) -> None:
    ok_file = tmp_path / "picked.md"
    ok_file.write_text("# Picked", encoding="utf-8")

    cfg = _make_config(tmp_path, "worker_sel.db")
    local = _RecordingLocalAdapter()

    class _WorkerSelRouter(LLMRouter):
        async def complete_with_tools(
            self,
            messages: List[Dict[str, Any]],
            tools: List[Dict[str, Any]],
            *,
            profile_name: Optional[str] = None,
            on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        ) -> LLMCompletionResult:
            tool_names = {t["function"]["name"] for t in tools if isinstance(t, dict) and "function" in t}
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            if "task_dispatch" in tool_names:
                if tool_msgs:
                    reply = "已派发。"
                    if on_text_delta is not None:
                        await on_text_delta(reply)
                    return LLMCompletionResult(content=reply)
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="rc_sel_disp",
                            name="task_dispatch",
                            arguments_json=json.dumps(
                                {
                                    "goal": "查看选中文件",
                                    "title": "后台选区任务",
                                    "packs": ["media_studio"],
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                )
            if tool_msgs:
                return LLMCompletionResult(content=f"已拿到：{tool_msgs[-1].get('content', '')}")
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(id="ws_1", name="finder_get_selection", arguments_json="{}")
                ],
            )

    app = create_app(
        config=cfg,
        llm_router=_WorkerSelRouter(cfg),
        local_platform_adapter=local,
    )

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            _send_hello(
                ws,
                client_name="win-shell",
                client_type="body_windows",
                platform="windows",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["desktop.get_selection"],
                },
            )
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_wsel",
                        "turn_id": "turn_wsel",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "后台整理我选中的文件"},
                    }
                )
            )
            saw_sel = False
            summary = ""
            while True:
                msg = json.loads(ws.receive_text())
                if msg["type"] == "host.capability_invoke":
                    assert msg["payload"]["capability"] == "desktop.get_selection"
                    saw_sel = True
                    ws.send_text(
                        json.dumps(
                            {
                                "v": "1.0",
                                "id": "res_wsel",
                                "turn_id": msg.get("turn_id"),
                                "ts": 20,
                                "source": "body",
                                "type": "host.capability_result",
                                "payload": {
                                    "request_id": msg["payload"]["request_id"],
                                    "capability": "desktop.get_selection",
                                    "ok": True,
                                    "data": {"paths": [str(ok_file)]},
                                },
                            }
                        )
                    )
                elif (
                    msg["type"] == "task.status"
                    and msg["payload"].get("status") in ("completed", "failed")
                ):
                    assert msg["payload"]["status"] == "completed"
                    summary = msg["payload"].get("result_summary", "")
                    break
            assert saw_sel is True
            assert local.calls == []
            assert "picked.md" in summary

            # Also verify Worker cancellation aborts an in-flight Host RPC immediately
            ws.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_wsel_can",
                        "turn_id": "turn_wsel_can",
                        "ts": 30,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "再派发一次后台整理选中文件"},
                    }
                )
            )
            worker_task_id = ""
            t_cancel = 0.0
            while True:
                msg = json.loads(ws.receive_text())
                if msg["type"] == "host.capability_invoke":
                    worker_task_id = str(msg.get("turn_id") or "")
                    assert worker_task_id
                    t_cancel = time.monotonic()
                    r_can = client.post(f"/api/tasks/{worker_task_id}/cancel")
                    assert r_can.status_code == 200
                elif (
                    msg["type"] == "task.status"
                    and worker_task_id
                    and msg["payload"].get("task_id") == worker_task_id
                    and msg["payload"].get("status") == "cancelled"
                ):
                    break
            assert (time.monotonic() - t_cancel) < 2.0
            assert app.state.hub.host_broker.pending_count() == 0


async def test_subprocess_capture_kills_child_process_on_cancellation(tmp_path: Path) -> None:
    import os
    import sys
    from brain.platform.adapters import _run_subprocess_capture

    pid_file = tmp_path / "child.pid"
    script = (
        f"import os, pathlib, time; "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        f"time.sleep(30)"
    )
    task = asyncio.create_task(
        _run_subprocess_capture([sys.executable, "-c", script], timeout_sec=10.0)
    )
    for _ in range(50):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.02)
    assert pid_file.exists(), "Child process never wrote its PID"
    child_pid = int(pid_file.read_text().strip())

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Verify child process was killed and reaped (no orphan)
    for _ in range(20):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.02)
    else:
        pytest.fail(f"Orphaned child process {child_pid} still alive after cancellation")


def test_host_capability_result_rejects_mismatched_client_id_without_popping(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path, "spoof_guard.db")
    local = _RecordingLocalAdapter()
    router = _SingleToolRouter(cfg, "clipboard_read")
    app = create_app(config=cfg, llm_router=router, local_platform_adapter=local)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws_real, client.websocket_connect(
            "/ws"
        ) as ws_other:
            _send_hello(
                ws_real,
                client_name="real-host",
                client_type="body_macos",
                platform="macos",
                capabilities={
                    "native_desktop": True,
                    "host_capabilities": ["clipboard.read"],
                },
            )
            _send_hello(
                ws_other,
                client_name="other-client",
                client_type="body_godot",
                platform="macos",
                capabilities={"audio_output": True},
            )

            ws_real.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "t_spoof",
                        "turn_id": "turn_spoof",
                        "ts": 2,
                        "source": "body",
                        "type": "input.text",
                        "payload": {"text": "读取我刚复制的内容"},
                    }
                )
            )

            # Wait for ws_real to receive host.capability_invoke
            req_id = ""
            while True:
                msg = json.loads(ws_real.receive_text())
                if msg["type"] == "host.capability_invoke":
                    req_id = msg["payload"]["request_id"]
                    break

            # ws_other tries to spoof/resolve the pending request_id -> must be ignored
            ws_other.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "res_spoof",
                        "turn_id": "turn_spoof",
                        "ts": 3,
                        "source": "body",
                        "type": "host.capability_result",
                        "payload": {
                            "request_id": req_id,
                            "capability": "clipboard.read",
                            "ok": True,
                            "data": {"text": "SPOOFED_CONTENT"},
                        },
                    }
                )
            )
            # Ping ws_other to guarantee the spoof message was processed by Hub
            ws_other.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "ping_sync",
                        "ts": 4,
                        "source": "body",
                        "type": "system.ping",
                        "payload": {"client_ts": 4},
                    }
                )
            )
            while json.loads(ws_other.receive_text())["type"] != "system.pong":
                pass
            assert app.state.hub.host_broker.pending_count() == 1

            # Now genuine ws_real replies -> resolves cleanly with genuine payload
            ws_real.send_text(
                json.dumps(
                    {
                        "v": "1.0",
                        "id": "res_real",
                        "turn_id": "turn_spoof",
                        "ts": 5,
                        "source": "body",
                        "type": "host.capability_result",
                        "payload": {
                            "request_id": req_id,
                            "capability": "clipboard.read",
                            "ok": True,
                            "data": {"text": "GENUINE_HOST_TEXT"},
                        },
                    }
                )
            )
            _drain_until_turn_end(ws_real)
            assert "GENUINE_HOST_TEXT" in router.tool_outputs[-1]
            assert "SPOOFED_CONTENT" not in router.tool_outputs[-1]
            assert app.state.hub.host_broker.pending_count() == 0


@pytest.mark.asyncio
async def test_all_twelve_capabilities_noop_platform_adapter_zero_osascript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cross-platform acceptance: all 12 canonical capabilities degrade cleanly
    under NoopPlatformAdapter with zero implicit osascript / subprocess calls."""
    import subprocess as _subprocess

    async def _forbid_async_subprocess(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"Unexpected asyncio subprocess call under NoopPlatformAdapter: {args}")

    def _forbid_popen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"Unexpected subprocess.Popen call under NoopPlatformAdapter: {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _forbid_async_subprocess)
    monkeypatch.setattr(_subprocess, "Popen", _forbid_popen)

    canonical_12 = [
        ("clipboard.read", {}),
        ("desktop.get_selection", {}),
        ("desktop.action", {"action": "reveal", "path": "/tmp/demo.md"}),
        ("notes.search", {"query": "周会", "limit": 5}),
        ("notes.create", {"title": "测试", "body": "正文", "folder": ""}),
        ("calendar.list", {"days": 7, "calendar_name": ""}),
        ("calendar.create", {"title": "例会", "start_iso": "2026-12-03T10:00:00Z"}),
        ("reminders.list", {"list_name": "", "limit": 10}),
        ("reminders.mutate", {"action": "create", "title": "买牛奶"}),
        ("browser.tabs", {"browser": "all"}),
        ("mail.search", {"query": "发票", "limit": 5}),
        ("mail.draft", {"to": "a@example.com", "subject": "周报", "body": "正文", "cc": ""}),
    ]
    broker = HostCapabilityBroker(
        local_adapter=NoopPlatformAdapter(platform_name="linux"),
    )
    assert len(canonical_12) == 12
    for cap, args in canonical_12:
        res = await broker.invoke(cap, args)
        assert res.ok is False, f"{cap} unexpectedly succeeded under NoopPlatformAdapter"
        assert res.error_code == "not_supported"
        assert res.source == "local"
        assert "linux" in res.error_message
