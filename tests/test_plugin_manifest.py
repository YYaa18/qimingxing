from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from brain.plugins.manifest import (
    HOST_SERVICES,
    QmxPluginManifest,
    PluginManifestError,
    PluginPermissions,
    PluginTool,
    load_manifest,
    secret_sentinel,
    validate_schema,
)


def manifest_data(**changes):
    data = {
        "manifest_version": 1,
        "id": "jira_assistant",
        "version": "1.2.3",
        "trust_tier": "declarative",
        "engines": {"qimingxing": ">=2.4.0 <3.0.0"},
        "config_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "base_url": {"type": "string", "default": "https://api.atlassian.com"},
                "max_items": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
            "required": ["base_url"],
        },
    }
    data.update(changes)
    return data


def write_manifest(tmp_path: Path, data) -> Path:
    path = tmp_path / "qmx-plugin.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def tool_data(**changes):
    data = {
        "name": "list_issues",
        "description": "List issues",
        "default_risk": "safe",
        "read_only": True,
        "concurrency_safe": True,
        "expose_in_router": True,
        "effects": {"read_fs": False, "write_fs": False, "network": False, "exec_process": False},
        "parameters_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"project": {"type": "string", "pattern": "^[A-Z]+$"}},
            "required": ["project"],
        },
        "output_schema": {
            "type": "object",
            "properties": {"items": {"type": "array", "items": {"type": "integer"}}},
            "required": ["items"],
        },
    }
    data.update(changes)
    return data


def test_load_manifest_and_defaults(tmp_path):
    path = write_manifest(tmp_path, manifest_data())
    manifest = load_manifest(path, host_version="2.4.0", platform="darwin")
    assert isinstance(manifest, QmxPluginManifest)
    assert manifest.id == "jira_assistant"
    assert manifest.version == "1.2.3"
    assert manifest.platforms == ()
    assert manifest.permissions == PluginPermissions()
    assert manifest.config_defaults() == {"base_url": "https://api.atlassian.com", "max_items": 20}
    assert manifest.compose_config() == manifest.config_defaults()
    assert manifest.compose_config({"max_items": 40}, {"max_items": 50})["max_items"] == 50
    # Inputs are never mutated.
    patch = {"max_items": 30}
    local = {"max_items": 10}
    manifest.compose_config(patch, local)
    assert patch == {"max_items": 30} and local == {"max_items": 10}


def test_duplicate_yaml_keys_rejected_at_every_depth(tmp_path):
    path = tmp_path / "qmx-plugin.yaml"
    path.write_text(
        "id: plugin_a\nid: plugin_b\nengines:\n  qimingxing: '>=2.4.0'\n  qimingxing: '<3'\n",
        encoding="utf-8",
    )
    with pytest.raises(PluginManifestError, match="Duplicate YAML key"):
        load_manifest(path)


@pytest.mark.parametrize(
    "payload",
    [
        "!!python/object/apply:os.system ['echo unsafe']",
        "!!python/name:os.system",
        "!custom {id: plugin_a}",
    ],
)
def test_yaml_tags_and_non_mapping_rejected(tmp_path, payload):
    path = tmp_path / "qmx-plugin.yaml"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(PluginManifestError):
        load_manifest(path)


@pytest.mark.parametrize("version", ["1", "v1.2.3", "01.2.3", "1.2.3.4", "1.2.3-", "1.2.3-01", " 1.2.3", "not-semver"])
def test_semver_is_strict(version):
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(version=version))


def test_semver_prerelease_and_build_metadata_allowed():
    assert QmxPluginManifest.model_validate(manifest_data(version="1.2.3-rc.1+build.5")).version == "1.2.3-rc.1+build.5"


@pytest.mark.parametrize("specifier", ["", "latest", ">=banana", ">=2.4.0,,"])
def test_engine_specifier_is_validated(specifier):
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(engines={"qimingxing": specifier}))


def test_engine_and_platform_compatibility(tmp_path):
    manifest = load_manifest(write_manifest(tmp_path, manifest_data(platforms=["darwin"])), host_version="2.4.0", platform="darwin")
    manifest.check_compatibility(host_version="2.9.0", platform="darwin")
    with pytest.raises(PluginManifestError, match="requires qimingxing"):
        manifest.check_compatibility(host_version="3.0.0", platform="darwin")
    with pytest.raises(PluginManifestError, match="platform"):
        manifest.check_compatibility(host_version="2.4.0", platform="win32")
    with pytest.raises(PluginManifestError, match="Host version"):
        manifest.check_compatibility(host_version="invalid", platform="darwin")


@pytest.mark.parametrize("value", [["darwin", "darwin"], ["plan9"], ["Darwin"], "darwin"])
def test_platform_list_is_strict(value):
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(platforms=value))


def test_requires_only_names_builtin_host_services():
    manifest = QmxPluginManifest.model_validate(manifest_data(requires=["calendar.list", "http.fetch", "calendar.list"]))
    assert manifest.requires == ("calendar.list", "http.fetch")
    for invalid in (["plugin:other"], ["jira_assistant"], ["../calendar.list"], ["Calendar.List"]):
        with pytest.raises(ValueError):
            QmxPluginManifest.model_validate(manifest_data(requires=invalid))
    assert "calendar.list" in HOST_SERVICES


@pytest.mark.parametrize("field", ["manifest_version", "id", "version", "trust_tier", "engines"])
def test_required_fields(field):
    data = manifest_data()
    del data[field]
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(data)


def test_unknown_manifest_fields_are_rejected():
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(runtime="runtime/inproc_entry.py"))


@pytest.mark.parametrize("plugin_id", ["a", "../bad", "Bad", "plugin:id", "a" * 64])
def test_plugin_id_namespace(plugin_id):
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(id=plugin_id))


def test_permissions_domains_and_macros():
    manifest = QmxPluginManifest.model_validate(
        manifest_data(
            permissions={
                "allow_network": True,
                "allowed_domains": ["API.Atlassian.com.", "api.atlassian.com"],
                "readable_paths": ["$WORKSPACE", "/Users/alice/Documents"],
                "writable_paths": ["$PLUGIN_DATA/cache"],
                "host_capabilities": ["calendar.list"],
            }
        )
    )
    assert manifest.permissions.allowed_domains == ("api.atlassian.com",)
    assert manifest.permissions.readable_paths == ("$WORKSPACE", "/Users/alice/Documents")


@pytest.mark.parametrize(
    "permissions",
    [
        {"allowed_domains": ["*.example.com"]},
        {"allowed_domains": ["127.0.0.1:80"]},
        {"allowed_domains": ["https://example.com"]},
        {"allowed_domains": ["evil..com"]},
        {"readable_paths": ["~/Documents"]},
        {"readable_paths": ["$HOME"]},
        {"readable_paths": ["relative/path"]},
        {"readable_paths": ["$PLUGIN_DATA/../.ssh"]},
        {"writable_paths": ["/etc"]},
        {"writable_paths": ["/Users/alice/.ssh"]},
        {"readable_paths": ["/home/alice/.aws/config"]},
        {"readable_paths": ["/home/alice/config.yaml"]},
        {"host_capabilities": ["unknown.capability"]},
        {"allow_network": 1},
    ],
)
def test_permissions_reject_unsafe_values(permissions):
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(permissions=permissions))


@pytest.mark.parametrize(
    "path",
    ["/absolute", "../escape", "skills/../../escape", "skills//x", "./skills/x", "skills/./x", "skills/", "skills\\x", "C:/windows", "~/secrets", "https://example.com/x"],
)
def test_contribution_paths_are_safe_and_relative(path):
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(contributes={"skills": [path]}))


def test_contribution_paths_and_duplicates():
    manifest = QmxPluginManifest.model_validate(
        manifest_data(
            contributes={
                "skills": ["skills/jira-triage"],
                "workers": ["workers/analyst.yaml"],
                "connectors": ["connectors/webhook.yaml"],
                "cards": ["cards/table.html"],
                "commands": [{"name": "jira-sync", "description": "Sync", "risk": "safe"}],
            }
        )
    )
    assert manifest.contributes.skills == ("skills/jira-triage",)
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(contributes={"skills": ["skills/a", "skills/a"]}))


def test_trust_tier_payload_rules():
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(contributes={"tools": [tool_data()]}))
    sandboxed = QmxPluginManifest.model_validate(
        manifest_data(trust_tier="sandboxed", contributes={"tools": [tool_data()], "hooks": [{"point": "tools/post_execute"}]})
    )
    assert sandboxed.trust_tier == "sandboxed"
    QmxPluginManifest.model_validate(manifest_data(trust_tier="in_process_trusted", contributes={"tools": [tool_data()]}))
    with pytest.raises(ValueError, match="Tier 1"):
        QmxPluginManifest.model_validate(manifest_data(trust_tier="sandboxed", contributes={"skills": ["runtime/inproc_entry.py"]}))
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(trust_tier="in_process_trusted", contributes={"cards": ["runtime/inproc_entry.py"]}))


def test_tool_effect_schema_and_output_validation():
    manifest = QmxPluginManifest.model_validate(manifest_data(trust_tier="sandboxed", contributes={"tools": [tool_data()]}))
    tool = manifest.contributes.tools[0]
    assert tool.validate_input({"project": "ABC"}) == {"project": "ABC"}
    with pytest.raises(PluginManifestError):
        tool.validate_input({"project": "../escape"})
    with pytest.raises(PluginManifestError):
        tool.validate_input({"project": "ABC", "extra": True})
    with pytest.raises(PluginManifestError):
        tool.validate_input({})
    assert tool.validate_structured_output({"items": [1, 2]}) == {"items": [1, 2]}
    with pytest.raises(PluginManifestError):
        tool.validate_structured_output({"items": ["one"]})
    with pytest.raises(PluginManifestError):
        tool.validate_structured_output({})


def test_tool_rejects_implicit_effects_and_unsafe_router_exposure():
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(trust_tier="sandboxed", contributes={"tools": [tool_data(effects={"network": True})]}))
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(trust_tier="sandboxed", contributes={"tools": [tool_data(default_risk="confirm")]}))
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(trust_tier="sandboxed", contributes={"tools": [tool_data(read_only=False)]}))
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(trust_tier="sandboxed", contributes={"tools": [tool_data(effects={"read_fs": True, "write_fs": False, "network": False, "exec_process": False})]}))


def test_tool_path_roles_are_extracted_and_require_effects():
    tool = tool_data(
        expose_in_router=False,
        read_only=False,
        effects={"read_fs": True, "write_fs": True, "network": False, "exec_process": False},
        parameters_schema={
            "type": "object",
            "properties": {
                "input": {"type": "string", "x-qmx-path-role": "read"},
                "output": {"type": "string", "x-qmx-path-role": "write"},
            },
        },
    )
    parsed = PluginTool.model_validate(tool)
    from brain.plugins.effects import parse_path_roles

    assert parse_path_roles(parsed.parameters_schema) == {"input": "read", "output": "write"}
    with pytest.raises(ValueError):
        PluginTool.model_validate(tool_data(parameters_schema=tool["parameters_schema"]))


def test_hook_points_filters_and_timeouts():
    manifest = QmxPluginManifest.model_validate(
        manifest_data(
            trust_tier="sandboxed",
            contributes={"hooks": [{"point": "tools/post_execute", "filter_tools": ["jira_assistant__list_issues"], "timeout_ms": 500}]},
        )
    )
    assert manifest.contributes.hooks[0].timeout_ms == 500
    for hook in ({"point": "custom/event"}, {"point": "tools/result", "timeout_ms": 0}, {"point": "tools/result", "filter_tools": ["*"]}):
        with pytest.raises(ValueError):
            QmxPluginManifest.model_validate(manifest_data(trust_tier="sandboxed", contributes={"hooks": [hook]}))


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"x": {"$ref": "https://evil.example/schema"}}},
        {"type": "object", "properties": {"x": {"$dynamicRef": "#x"}}},
        {"type": "object", "$defs": {}},
        {"type": "object", "allOf": []},
        {"type": "object", "if": {}},
        {"type": "object", "properties": {"x": {"type": "string", "format": "email"}}},
        {"type": "object", "properties": {"x": {"type": "string", "default": "x", "x-qmx-secret": True}}},
        {"type": "object", "properties": {"x": {"type": "string", "x-qmx-path-role": "execute"}}},
        {"type": "object", "properties": {"x": {"type": "integer", "minimum": "1"}}},
        {"type": "object", "properties": {"x": {"type": "string", "pattern": "["}}},
        {"type": "object", "properties": {"x": {"type": "object", "properties": []}}},
        {"type": "object", "required": ["x", "x"]},
        {"type": "object", "properties": {"x": {"type": ["string", "string"]}}},
    ],
)
def test_controlled_schema_rejects_unsupported_or_malformed_keywords(schema):
    with pytest.raises(PluginManifestError):
        validate_schema(schema)


def test_schema_defaults_are_validated_and_cannot_embed_secrets():
    with pytest.raises(PluginManifestError, match="default"):
        validate_schema({"type": "object", "properties": {"limit": {"type": "integer", "default": "many"}}})
    with pytest.raises(PluginManifestError, match="secret fields"):
        validate_schema(
            {
                "type": "object",
                "properties": {
                    "auth": {
                        "type": "object",
                        "default": {"token": "never-default-this"},
                        "properties": {"token": {"type": "string", "x-qmx-secret": True}},
                    }
                },
            }
        )


def test_schema_rejects_yaml_dates_nonfinite_and_nonstring_keys():
    with pytest.raises(PluginManifestError):
        validate_schema({"type": "object", "properties": {"x": {"type": "string", "default": float("nan")}}})
    with pytest.raises(PluginManifestError):
        validate_schema({"type": "object", "properties": {1: {"type": "string"}}})
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(config_schema={"type": "array", "items": {"type": "string"}}))


def test_schema_depth_and_recursion_fail_closed():
    schema = {"type": "string"}
    for _ in range(200):
        schema = {"type": "object", "properties": {"x": schema}}
    with pytest.raises((PluginManifestError, RecursionError)):
        validate_schema(schema)
    recursive = {"type": "object", "properties": {}}
    recursive["properties"]["self"] = recursive
    with pytest.raises(PluginManifestError):
        validate_schema(recursive)


def test_secret_fields_defaults_composition_and_validation():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "api_token": {"type": "string", "x-qmx-secret": True},
            "auth": {
                "type": "object",
                "properties": {"password": {"type": "string", "x-qmx-secret": True}},
            },
            "nested": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "default": 5}},
            },
        },
        "required": ["api_token"],
    }
    manifest = QmxPluginManifest.model_validate(manifest_data(config_schema=schema))
    assert manifest.secret_fields == ("api_token", "auth.password")
    assert manifest.config_defaults() == {"nested": {"limit": 5}}
    token = secret_sentinel(manifest.id, "api_token")
    password = secret_sentinel(manifest.id, "auth.password")
    config = manifest.compose_config({"api_token": token, "nested": {"limit": 10}}, {"nested": {"limit": 20}})
    assert config == {"api_token": token, "nested": {"limit": 20}}
    assert manifest.validate_config(config) == config
    assert manifest.masked_config({"api_token": token}) == {"api_token": "********", "nested": {"limit": 5}}
    with pytest.raises(PluginManifestError, match="Secret field"):
        manifest.compose_config({"api_token": "never-persist-me"})
    with pytest.raises(PluginManifestError):
        manifest.compose_config({"api_token": secret_sentinel("other", "api_token")})
    with pytest.raises(PluginManifestError):
        manifest.compose_config({"api_token": None})
    with pytest.raises(PluginManifestError):
        manifest.compose_config({"unknown": 1})
    with pytest.raises(PluginManifestError):
        manifest.compose_config()
    assert "never-persist-me" not in str(manifest)


def test_nested_secret_path_and_sentinel_validation():
    with pytest.raises(PluginManifestError):
        secret_sentinel("../bad", "token")
    with pytest.raises(PluginManifestError):
        secret_sentinel("plugin_a", "auth..token")
    assert secret_sentinel("plugin_a", "auth.password") == "keychain:com.qimingxing.plugin-secret:plugin_a:auth.password"


def test_manifest_errors_do_not_echo_secret_input(tmp_path):
    secret = "super-sensitive-plaintext"
    data = manifest_data(config_schema={"type": "object", "properties": {"token": {"type": "string", "x-qmx-secret": True}}, "required": ["token"]})
    path = write_manifest(tmp_path, data)
    manifest = load_manifest(path)
    with pytest.raises(PluginManifestError) as caught:
        manifest.validate_config({"token": secret})
    assert secret not in str(caught.value)


def test_validation_errors_expose_locations_not_values(tmp_path):
    data = manifest_data(version="bad")
    path = write_manifest(tmp_path, data)
    with pytest.raises(PluginManifestError) as caught:
        load_manifest(path)
    assert "version" in str(caught.value)
    assert "bad" not in str(caught.value)


def test_manifest_size_and_unknown_yaml_values(tmp_path):
    path = tmp_path / "qmx-plugin.yaml"
    path.write_bytes(b" " * (1024 * 1024 + 1))
    with pytest.raises(PluginManifestError, match="1 MiB"):
        load_manifest(path)
    path.write_text("id: plugin_a\nversion: 2026-01-01\n", encoding="utf-8")
    with pytest.raises(PluginManifestError):
        load_manifest(path)


def test_strict_models_reject_wrong_scalar_types():
    data = manifest_data()
    data["engines"]["qimingxing"] = 2.4
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(data)
    data = manifest_data()
    data["contributes"] = {"commands": [{"name": "x", "description": "x", "extra": True}]}
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(data)


def test_recursive_yaml_alias_is_rejected(tmp_path):
    path = tmp_path / "qmx-plugin.yaml"
    path.write_text(
        "id: plugin_a\nversion: 1.0.0\ntrust_tier: declarative\n"
        "engines: {qimingxing: '>=2.4.0'}\n"
        "config_schema: &schema\n  type: object\n  properties:\n    self: *schema\n",
        encoding="utf-8",
    )
    with pytest.raises(PluginManifestError, match="recursive aliases"):
        load_manifest(path)


def test_json_entry_limit():
    schema = {"type": "array", "items": {"type": "integer"}}
    with pytest.raises(PluginManifestError, match="entry limit"):
        validate_schema({"type": "object", "properties": {f"p{i}": schema for i in range(5001)}})


def test_array_path_roles_and_tool_validation():
    tool = PluginTool.model_validate(
        tool_data(
            expose_in_router=False,
            read_only=False,
            effects={"read_fs": True, "write_fs": False, "network": False, "exec_process": False},
            parameters_schema={
                "type": "object",
                "properties": {
                    "inputs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "x-qmx-path-role": "read",
                    }
                },
            },
        )
    )
    from brain.plugins.effects import extract_declared_paths

    assert extract_declared_paths(tool.parameters_schema, {"inputs": ["/tmp/a", "/tmp/b"]})["read"] == ("/tmp/a", "/tmp/b")
    for bad_items in ({"type": "integer"}, {}, True):
        with pytest.raises(PluginManifestError):
            validate_schema(
                {
                    "type": "object",
                    "properties": {
                        "inputs": {"type": "array", "items": bad_items, "x-qmx-path-role": "read"}
                    },
                }
            )


def test_multiple_hooks_on_same_point_and_tier_zero_templates():
    manifest = QmxPluginManifest.model_validate(
        manifest_data(
            trust_tier="sandboxed",
            contributes={
                "commands": [
                    {"name": "status", "description": "Status", "template": "Sync {args}"},
                    {"name": "card", "description": "Card", "card_template": "cards/status.html"},
                ],
                "hooks": [
                    {"point": "tools/post_execute", "filter_tools": ["plugin_a__one"], "timeout_ms": 500},
                    {"point": "tools/post_execute", "filter_tools": ["plugin_a__two"], "timeout_ms": 1000},
                ],
            }
        )
    )
    assert len(manifest.contributes.hooks) == 2
    assert manifest.contributes.commands[0].template == "Sync {args}"
    assert manifest.contributes.commands[1].card_template == "cards/status.html"
    for risk in ("confirm", "blocked"):
        with pytest.raises(ValueError, match="Tier-0 commands"):
            QmxPluginManifest.model_validate(manifest_data(contributes={"commands": [{"name": "bad", "description": "Bad", "risk": risk}]}))
    for template in ("x\x00y", "x" * (64 * 1024 + 1)):
        with pytest.raises(ValueError):
            QmxPluginManifest.model_validate(manifest_data(contributes={"commands": [{"name": "bad", "description": "Bad", "template": template}]}))
    with pytest.raises(ValueError):
        QmxPluginManifest.model_validate(manifest_data(contributes={"commands": [{"name": "bad", "description": "Bad", "card_template": "../escape"}]}))
