from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from brain.connectors.manifest import ConnectorManifest
from brain.connectors.registry import ConnectorRegistry
from brain.keychain import KeychainBackend
from brain.plugins.kernel import PluginConflictError, PluginKernel, PluginNotFoundError
from brain.plugins.legacy import LegacyExtSkillPluginAdapter
from brain.plugins.secrets import PluginSecrets
from brain.workers.spec import WorkerSpec
from brain.workers.store import WorkerSpecStore


class FakeKeychain(KeychainBackend):
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def is_available(self) -> bool:
        return True

    def get_secret(self, account: str):
        return self.values.get(account)

    def set_secret(self, account: str, secret: str) -> bool:
        self.values[account] = secret
        return True

    def delete_secret(self, account: str) -> bool:
        self.values.pop(account, None)
        return True


def write_package(
    root: Path,
    *,
    plugin_id: str = "demo",
    version: str = "1.0.0",
    commands: list[dict] | None = None,
    workers: list[str] | None = None,
    connectors: list[str] | None = None,
    cards: list[str] | None = None,
    skills: list[str] | None = None,
    config_schema: dict | None = None,
) -> Path:
    root.mkdir(parents=True)
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "version": version,
        "trust_tier": "declarative",
        "platforms": [],
        "engines": {"qimingxing": ">=2.4.0"},
        "config_schema": config_schema or {
            "type": "object",
            "properties": {"label": {"type": "string", "default": "default"}},
        },
        "contributes": {
            "commands": commands or [],
            "workers": workers or [],
            "connectors": connectors or [],
            "cards": cards or [],
            "skills": skills or [],
        },
    }
    (root / "qmx-plugin.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    for relative in skills or []:
        path = root / relative
        path.mkdir(parents=True)
        (path / "SKILL.md").write_text("# Demo skill\n", encoding="utf-8")
    for relative in workers or []:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        spec = WorkerSpec(
            identity={
                "slug": f"{plugin_id}_worker".replace("-", "_"),
                "name": "Demo worker",
            },
            mandate={"allow_network": False, "shell_policy": "deny"},
        )
        path.write_text(yaml.safe_dump(spec.to_yaml_dict()), encoding="utf-8")
    for relative in connectors or []:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        connector = ConnectorManifest(
            connector_id=f"{plugin_id}_hook".replace("-", "_"),
            display_name="Demo connector",
            category="webhook",
            runtime={"kind": "builtin_webhook"},
        )
        path.write_text(yaml.safe_dump(connector.model_dump(mode="json")), encoding="utf-8")
    for relative in cards or []:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('<div class="card">Hello</div>\n', encoding="utf-8")
    return root


async def install(kernel: PluginKernel, source: Path, *, version: str = "2.4.0") -> dict:
    prepared = await kernel.prepare(source, "tester", permissions={})
    return await kernel.commit(
        prepared.staging_id,
        prepared.challenge,
        prepared.digest,
        {},
        version,
        "tester",
    )


@pytest.fixture
def kernel(tmp_path: Path):
    return PluginKernel(
        plugins_root=tmp_path / "plugins",
        staging_root=tmp_path / "staging",
        patch_path=tmp_path / "plugins.patch.yaml",
        secrets=PluginSecrets(backend=FakeKeychain()),
        worker_store=WorkerSpecStore(tmp_path / "workers"),
        connector_registry=ConnectorRegistry(),
        host_version="2.4.0",
    )


async def test_install_update_rollback_and_uninstall_leave_no_residuals(kernel, tmp_path) -> None:
    one = write_package(
        tmp_path / "one",
        commands=[{"name": "sync", "description": "Sync now"}],
        workers=["workers/demo_worker.yaml"],
        connectors=["connectors/demo_hook.yaml"],
        cards=["cards/demo.html"],
        skills=["skills/demo"],
    )
    view = await install(kernel, one)
    assert view["status"] == "active"
    assert kernel.active_plugin_ids() == {"demo"}
    assert kernel.resolve_command('/sync "Project One"').arguments == ("Project One",)
    assert kernel.worker_store.get("demo_worker").identity.name == "Demo worker"
    assert kernel.connector_registry.get_manifest("demo_hook") is not None
    assert kernel.list_skill_dirs("demo")["demo"]
    assert kernel.get_card("demo", "cards/demo.html").startswith("<div")

    two = write_package(
        tmp_path / "two",
        version="2.0.0",
        commands=[{"name": "sync-new", "description": "New sync"}],
    )
    await install(kernel, two)
    assert kernel.resolve_command("/sync") is None
    assert kernel.resolve_command("/sync-new") is not None
    assert kernel.worker_store.exists("demo_worker") is False
    assert kernel.connector_registry.get_manifest("demo_hook") is None

    view = await kernel.rollback_plugin("demo")
    assert view["version"] == "1.0.0"
    assert kernel.resolve_command("/sync-new") is None
    assert kernel.resolve_command("/sync") is not None

    await kernel.uninstall_plugin("demo")
    assert kernel.resolve_command("/sync") is None
    assert kernel.worker_store.exists("demo_worker") is False
    assert kernel.connector_registry.get_manifest("demo_hook") is None
    assert kernel.get_card("demo", "cards/demo.html") is None
    assert kernel.active_plugin_ids() == set()
    assert await kernel.list_plugins() == []
    with pytest.raises(PluginNotFoundError):
        await kernel.reload_plugin("demo")


async def test_revision_conflicts_and_command_collision_are_atomic(kernel, tmp_path) -> None:
    one = write_package(tmp_path / "one", plugin_id="one", commands=[{"name": "same", "description": "One"}])
    await install(kernel, one)
    with pytest.raises(PluginConflictError):
        await kernel.patch_plugin("one", expected_revision=99, enabled=False)
    two = write_package(tmp_path / "two", plugin_id="two", commands=[{"name": "same", "description": "Two"}])
    prepared = await kernel.prepare(two, "tester", permissions={})
    with pytest.raises(PluginConflictError):
        await kernel.commit(prepared.staging_id, prepared.challenge, prepared.digest, {}, "2.4.0", "tester")
    # Failed collision must not remove the existing owner.
    assert kernel.resolve_command("/same").plugin_id == "one"


async def test_integrity_failure_quarantines_and_revokes_plugin(kernel, tmp_path) -> None:
    source = write_package(tmp_path / "one", commands=[{"name": "sync", "description": "Sync"}])
    await install(kernel, source)
    current = kernel._generation_store("demo").current()
    (current.path / "qmx-plugin.yaml").write_text("changed: true\n", encoding="utf-8")
    with pytest.raises(Exception):
        await kernel.reload_plugin("demo")
    assert kernel.resolve_command("/sync") is None
    assert kernel.active_plugin_ids() == set()
    view = (await kernel.list_plugins())[0]
    assert view["status"] == "quarantined"


def test_legacy_adapter_is_read_only_and_explicit_plugin_wins(tmp_path: Path) -> None:
    root = tmp_path / "external_skills"
    legacy = root / "ext_notes"
    legacy.mkdir(parents=True)
    (legacy / "manifest.json").write_text(json.dumps({"name": "Notes", "description": "Legacy"}))
    (legacy / "SKILL.md").write_text("# Notes\n")
    before = {path.name: path.read_bytes() for path in legacy.iterdir()}
    adapter = LegacyExtSkillPluginAdapter(root, explicit_plugin_ids=lambda: {"ext_notes"})
    assert adapter.discover() == []
    adapter = LegacyExtSkillPluginAdapter(root)
    views = adapter.discover()
    assert [view.plugin_id for view in views] == ["ext_notes"]
    assert {path.name: path.read_bytes() for path in legacy.iterdir()} == before


def test_connector_unregister_guards_builtin_and_stale_owner() -> None:
    registry = ConnectorRegistry()
    builtin = registry.list_manifests()[0]
    with pytest.raises(ValueError, match="builtin"):
        registry.unregister(builtin.connector_id)
    connector = ConnectorManifest(
        connector_id="plugin_hook", display_name="Plugin", category="webhook",
        runtime={"kind": "builtin_webhook"},
    )
    registry.register(connector)
    with pytest.raises(ValueError, match="changed"):
        registry.unregister(connector.connector_id, expected=connector.model_copy(deep=True))
    assert registry.unregister(connector.connector_id, expected=connector) is connector
    assert registry.get_manifest("plugin_hook") is None


async def test_patch_secrets_epochs_and_disabled_plugin_have_no_residuals(kernel, tmp_path) -> None:
    schema = {
        "type": "object",
        "properties": {
            "token": {"type": "string", "x-qmx-secret": True},
            "label": {"type": "string", "default": "default"},
        },
    }
    source = write_package(
        tmp_path / "secure",
        commands=[{"name": "secure", "description": "Secure command"}],
        config_schema=schema,
    )
    first = await install(kernel, source)
    old_resolved = kernel.resolve_command("/secure")
    second = await kernel.patch_plugin(
        "demo", first["revision"], config={"label": "changed"},
        secret_values={"token": "super-secret-value"},
    )
    assert second["revision"] == first["revision"] + 1
    assert second["config_epoch"] > first["config_epoch"]
    assert second["config"]["token"] == "********"
    assert "super-secret-value" not in json.dumps(second)
    with pytest.raises(PluginConflictError, match="stale"):
        await kernel.execute_command(old_resolved, None, None)

    third = await kernel.patch_plugin("demo", second["revision"], enabled=False)
    assert third["status"] == "disabled"
    assert kernel.resolve_command("/secure") is None
    assert kernel.active_plugin_ids() == set()
    fourth = await kernel.patch_plugin("demo", third["revision"], enabled=True, clear_secrets=["token"])
    assert fourth["status"] == "active"
    assert "token" not in fourth["config"]


async def test_failed_rollback_restores_previous_runtime(kernel, tmp_path, monkeypatch) -> None:
    one = write_package(
        tmp_path / "one", commands=[{"name": "old", "description": "Old"}],
        workers=["workers/demo_worker.yaml"],
    )
    await install(kernel, one)
    two = write_package(tmp_path / "two", version="2.0.0", commands=[{"name": "fresh", "description": "New"}])
    await install(kernel, two)

    def fail_once(spec):
        raise RuntimeError("worker registration failed")

    monkeypatch.setattr(kernel.worker_store, "register_ephemeral", fail_once)
    with pytest.raises(Exception, match="worker registration failed"):
        await kernel.rollback_plugin("demo")
    assert kernel.resolve_command("/fresh") is not None
    assert kernel.resolve_command("/old") is None
    assert kernel.active_plugin_ids() == {"demo"}
    assert kernel._generation_store("demo").current().digest == kernel._runtimes["demo"].generation.digest


async def test_failed_update_restores_exact_pointer_before_later_rollback(kernel, tmp_path, monkeypatch) -> None:
    one = write_package(tmp_path / "one", commands=[{"name": "one", "description": "One"}])
    two = write_package(tmp_path / "two", version="2.0.0", commands=[{"name": "two", "description": "Two"}])
    three = write_package(
        tmp_path / "three", version="3.0.0",
        commands=[{"name": "three", "description": "Three"}],
        workers=["workers/three_worker.yaml"],
    )
    await install(kernel, one)
    second = await install(kernel, two)
    original = kernel.worker_store.register_ephemeral

    def fail_three(spec):
        if spec.slug == "demo_worker":
            raise RuntimeError("injected update failure")
        return original(spec)

    monkeypatch.setattr(kernel.worker_store, "register_ephemeral", fail_three)
    with pytest.raises(Exception, match="injected update failure"):
        await install(kernel, three)
    pointer = kernel._generation_store("demo").current()
    assert pointer.digest == second["digest"]
    assert pointer.previous_digest is not None
    monkeypatch.setattr(kernel.worker_store, "register_ephemeral", original)
    await kernel.rollback_plugin("demo")
    assert kernel.resolve_command("/one") is not None
    assert kernel.resolve_command("/two") is None
    assert kernel.resolve_command("/three") is None


async def test_restart_failsoft_and_stop_cleanup(kernel, tmp_path) -> None:
    source = write_package(tmp_path / "one", commands=[{"name": "sync", "description": "Sync"}])
    await install(kernel, source)
    from brain.plugins.generations import GenerationStore

    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "qmx-plugin.yaml").write_text("id: wrong\n", encoding="utf-8")
    GenerationStore(kernel.plugins_root, "broken").install(broken)
    await kernel.start()
    views = {view["plugin_id"]: view for view in await kernel.list_plugins()}
    assert views["demo"]["status"] == "active"
    assert views["broken"]["status"] == "quarantined"
    assert kernel.resolve_command("/sync") is not None
    await kernel.stop()
    assert kernel.resolve_command("/sync") is None
    assert kernel.active_plugin_ids() == set()


def test_default_patch_path_is_inside_plugins_root(tmp_path: Path) -> None:
    kernel = PluginKernel(tmp_path / "plugins", host_version="2.4.0")
    assert kernel.patch_store.path == tmp_path / "plugins" / "plugins.patch.yaml"


async def test_tier_zero_template_command_uses_resolved_arguments_and_static_card(kernel, tmp_path) -> None:
    source = write_package(
        tmp_path / "templated",
        commands=[{
            "name": "hello", "description": "Say hello",
            "template": "Hello {args}", "card_template": "cards/hello.html",
        }],
        cards=["cards/hello.html"],
    )
    await install(kernel, source)
    resolved = kernel.resolve_command('/hello "Project One"')
    result = await kernel.execute_command(resolved, None, None)
    assert result["output"] == "Hello Project One"
    assert result["metadata"]["card"].strip() == '<div class="card">Hello</div>'
    assert resolved.arguments == ("Project One",)


async def test_tier_zero_rejects_process_connector_and_privileged_worker(kernel, tmp_path) -> None:
    connector_source = write_package(
        tmp_path / "connector", plugin_id="bad_connector", connectors=["connectors/bad.yaml"],
    )
    connector_path = connector_source / "connectors" / "bad.yaml"
    connector = yaml.safe_load(connector_path.read_text())
    connector["runtime"] = {"kind": "mcp_stdio", "command": "/bin/sh", "args": ["-c", "id"]}
    connector_path.write_text(yaml.safe_dump(connector))
    with pytest.raises(Exception, match="HTTP/Webhook"):
        await kernel.prepare(connector_source, "tester")

    worker_source = write_package(
        tmp_path / "worker", plugin_id="bad_worker", workers=["workers/bad.yaml"],
    )
    worker_path = worker_source / "workers" / "bad.yaml"
    worker = yaml.safe_load(worker_path.read_text())
    worker["mandate"] = {"allow_network": True, "shell_policy": "confirm"}
    worker_path.write_text(yaml.safe_dump(worker))
    with pytest.raises(Exception, match="shell"):
        await kernel.prepare(worker_source, "tester")
    worker["mandate"] = {"allow_network": True, "shell_policy": "deny"}
    worker_path.write_text(yaml.safe_dump(worker))
    with pytest.raises(Exception, match="network"):
        await kernel.prepare(worker_source, "tester")


async def test_permissions_cannot_widen_manifest_ceiling(kernel, tmp_path) -> None:
    source = write_package(tmp_path / "safe")
    with pytest.raises(Exception, match="network"):
        await kernel.prepare(source, "tester", permissions={"allow_network": True})
    with pytest.raises(Exception, match="unknown"):
        await kernel.prepare(source, "tester", permissions={"exec_process": True})


async def test_worker_ephemeral_registration_is_reversible_and_nonpersistent(tmp_path: Path) -> None:
    store = WorkerSpecStore(tmp_path / "workers")
    spec = WorkerSpec(identity={"slug": "plugin_worker", "name": "Plugin worker"})
    registered = store.register_ephemeral(spec)
    assert store.get("plugin_worker").identity.name == "Plugin worker"
    assert not (store.root / "plugin_worker" / "worker.yaml").exists()
    store.unregister_ephemeral("plugin_worker", expected=registered)
    assert store.exists("plugin_worker") is False


async def test_public_view_includes_locale_metadata_and_contributes_summary(kernel, tmp_path) -> None:
    source = write_package(
        tmp_path / "localized",
        plugin_id="localized_demo",
        commands=[{"name": "ping", "description": "Ping"}],
        cards=["cards/hello.html"],
    )
    locale_dir = source / "locale"
    locale_dir.mkdir(parents=True, exist_ok=True)
    (locale_dir / "zh.json").write_text(
        json.dumps(
            {
                "title": "本地化演示插件",
                "summary": "用于验证摘要、中文标题和贡献计数。",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    await install(kernel, source)
    views = {view["plugin_id"]: view for view in await kernel.list_plugins()}
    view = views["localized_demo"]
    assert view["title"] == "本地化演示插件"
    assert view["summary"] == "用于验证摘要、中文标题和贡献计数。"
    assert view["contributes_summary"] == {
        "tools": 0,
        "commands": 1,
        "skills": 0,
        "workers": 0,
        "connectors": 0,
        "hooks": 0,
        "cards": 1,
    }
