from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from brain.config import AppConfig
from brain.plugins.kernel import PluginKernel
from brain.plugins.secrets import PluginSecrets
from brain.tools.registry import ToolRegistry


class FakeKeychain:
    def is_available(self) -> bool:
        return True

    def get_secret(self, account: str):
        return None

    def set_secret(self, account: str, secret: str) -> bool:
        return True

    def delete_secret(self, account: str) -> bool:
        return True


class FakeBridge:
    instances: list["FakeBridge"] = []

    def __init__(self, plugin_dir, manifest, *, http_fetcher=None) -> None:
        self.plugin_dir = Path(plugin_dir)
        self.manifest = manifest
        self.http_fetcher = http_fetcher
        self.started = False
        self.closed = False
        self.tool_calls: list[tuple[str, dict]] = []
        self.hook_calls: list[tuple[str, dict]] = []
        self.card_calls: list[tuple[str, dict]] = []
        self.__class__.instances.append(self)

    async def start(self, manifest, **kwargs) -> None:
        self.started = True

    async def call_tool(self, name, arguments):
        self.tool_calls.append((name, dict(arguments)))
        return {
            "ok": True,
            "output": "pong",
            "structured_value": {"value": arguments.get("value")},
        }

    async def call_hook(self, point, payload):
        self.hook_calls.append((point, payload))
        return {"decision": "allow"}

    async def call_card_action(self, action_id, arguments):
        self.card_calls.append((action_id, dict(arguments)))
        return {"ok": True}

    async def close(self) -> None:
        self.closed = True


def _package(root: Path) -> Path:
    root.mkdir(parents=True)
    manifest = {
        "manifest_version": 1,
        "id": "sandbox_demo",
        "version": "1.0.0",
        "trust_tier": "sandboxed",
        "engines": {"qimingxing": ">=2.4.0 <3.0.0"},
        "permissions": {
            "allow_network": False,
            "allowed_domains": [],
            "readable_paths": [],
            "writable_paths": [],
            "host_capabilities": [],
        },
        "config_schema": {"type": "object", "properties": {}},
        "contributes": {
            "tools": [
                {
                    "name": "echo",
                    "description": "Echo a value",
                    "default_risk": "safe",
                    "read_only": True,
                    "concurrency_safe": True,
                    "effects": {
                        "read_fs": False,
                        "write_fs": False,
                        "network": False,
                        "exec_process": False,
                    },
                    "expose_in_router": True,
                    "parameters_schema": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                    "output_schema": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                }
            ],
            "hooks": [
                {
                    "point": "tools/pre_execute",
                    "filter_tools": ["sandbox_demo__echo"],
                    "timeout_ms": 500,
                }
            ],
            "card_actions": [
                {
                    "id": "open_issue",
                    "description": "Open an issue",
                    "risk": "safe",
                    "parameters_schema": {
                        "type": "object",
                        "properties": {"key": {"type": "string"}},
                        "required": ["key"],
                    },
                }
            ],
        },
    }
    (root / "qmx-plugin.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    (root / "runtime").mkdir()
    (root / "runtime" / "stdio_host.py").write_text("pass\n", encoding="utf-8")
    return root


async def _install(kernel: PluginKernel, source: Path):
    prepared = await kernel.prepare(source, owner="tester")
    return await kernel.commit(
        prepared.staging_id,
        prepared.challenge,
        digest=prepared.digest,
        permissions=prepared.record.permissions,
        host_version=prepared.record.host_version,
        owner=prepared.record.owner,
    )


@pytest.mark.asyncio
async def test_tier1_kernel_registers_deferred_tool_and_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeBridge.instances.clear()
    monkeypatch.setattr("brain.plugins.sandbox_bridge.SandboxedPluginBridge", FakeBridge)
    registry = ToolRegistry()
    kernel = PluginKernel(
        plugins_root=tmp_path / "plugins",
        secrets=PluginSecrets(backend=FakeKeychain()),
        tool_registry=registry,
        host_version="2.4.0",
        workspace_root=tmp_path / "workspace",
    )
    await kernel.start()
    try:
        view = await _install(kernel, _package(tmp_path / "sandbox_demo"))
        assert view["status"] == "active"
        tool = registry.get("sandbox_demo__echo")
        assert tool is not None and registry.is_deferred("sandbox_demo__echo")
        assert tool.approval_scope_key({"value": "x"}).startswith("sandbox_demo__echo:")
        assert "sandbox_demo__echo" in tool.format_status_label({"value": "x"})
        assert "sandbox_demo__echo" in tool.format_approval_summary({"value": "x"})
        assert tool.format_approval_details({"value": "x"}) == {"value": "x"}
        assert kernel.router_tool_names() == {"sandbox_demo__echo"}
        assert "sandbox_demo__echo" in kernel.router_catalog_prompt()

        scope = kernel.resolve_session_scope("thread")[0]
        decision = await kernel.hook_bus.pre_execute(
            "sandbox_demo__echo", {"value": "x"}, "safe", {}, scope=scope
        )
        assert decision.decision == "allow"

        ctx = type("Ctx", (), {"config": AppConfig()})()
        result = await tool.execute({"value": "x"}, ctx)
        assert result.ok and result.structured_value == {"value": "x"}
        bridge = FakeBridge.instances[0]
        assert bridge.started and bridge.tool_calls == [("echo", {"value": "x"})]
        assert bridge.hook_calls[0][0] == "tools/pre_execute"

        assert kernel.card_actions.has_handler("sandbox_demo", "open_issue")
        action = kernel.card_actions.issue(
            card_id="card_1",
            thread_id="thread_1",
            plugin_id="sandbox_demo",
            action_id="open_issue",
            args={"key": "QMX-1"},
        )
        invocation = kernel.card_actions.consume(
            action.capability_token,
            card_id="card_1",
            thread_id="thread_1",
            plugin_id="sandbox_demo",
            action_id="open_issue",
        )
        await kernel.card_actions.handler_for("sandbox_demo", "open_issue")(invocation)
        assert bridge.card_calls == [("open_issue", {"key": "QMX-1"})]

        await kernel.uninstall_plugin("sandbox_demo", expected_revision=view["revision"])
        assert registry.get("sandbox_demo__echo") is None
        assert bridge.closed is True
    finally:
        await kernel.stop()


def test_kernel_resolves_dollar_prefixed_writable_macros(tmp_path: Path) -> None:
    kernel = PluginKernel(
        tmp_path / "plugins",
        secrets=PluginSecrets(backend=FakeKeychain()),
        host_version="2.4.0",
        workspace_root=tmp_path / "workspace",
    )
    runtime = SimpleNamespace(
        plugin_id="demo",
        generation=SimpleNamespace(path=tmp_path / "plugins" / "demo" / "generations" / "abc"),
        permissions={"writable_paths": ["$PLUGIN_DATA/cache"]},
    )

    assert kernel._resolved_writable_paths(runtime) == (
        str(tmp_path / "plugins" / ".data" / "demo" / "cache"),
    )
