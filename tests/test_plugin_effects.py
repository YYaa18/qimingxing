from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from brain.plugins.effects import (
    EffectPolicyError,
    ToolEffect,
    ToolEffectDecision,
    authorize_tool_effect,
    extract_declared_paths,
    parse_path_roles,
    parse_tool_effect,
)
from brain.triggers.guard import EventMandatePolicy
from brain.worker import WorkerMandate


def test_parse_tool_effect_is_explicit_and_strict() -> None:
    effect = parse_tool_effect(
        {
            "read_fs": True,
            "write_fs": False,
            "network": True,
            "exec_process": False,
            "host_capabilities": ["calendar.list"],
        }
    )
    assert effect == ToolEffect(
        read_fs=True,
        write_fs=False,
        network=True,
        exec_process=False,
        host_capabilities=("calendar.list",),
    )
    # Host capabilities default to the empty set for older manifests.
    assert parse_tool_effect(
        {"read_fs": False, "write_fs": False, "network": False, "exec_process": False}
    ).host_capabilities == ()


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"read_fs": "false", "write_fs": False, "network": False, "exec_process": False},
        {"read_fs": False, "write_fs": False, "network": False},
        {
            "read_fs": False,
            "write_fs": False,
            "network": False,
            "exec_process": False,
            "unknown": True,
        },
        {
            "read_fs": False,
            "write_fs": False,
            "network": False,
            "exec_process": False,
            "host_capabilities": "calendar.list",
        },
        {
            "read_fs": False,
            "write_fs": False,
            "network": False,
            "exec_process": False,
            "host_capabilities": ["calendar.list", ""],
        },
    ],
)
def test_malformed_effects_fail_closed(raw: object) -> None:
    with pytest.raises(EffectPolicyError):
        parse_tool_effect(raw)


def test_path_roles_support_nested_and_array_parameters() -> None:
    schema = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "x-qmx-path-role": "read"},
            "nested": {
                "type": "object",
                "properties": {
                    "outputs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "x-qmx-path-role": "write",
                    }
                },
            },
        },
    }
    assert parse_path_roles(schema) == {"source": "read", "nested.outputs": "write"}
    assert extract_declared_paths(
        schema, {"source": "/tmp/in.txt", "nested": {"outputs": ["/tmp/a", "/tmp/b"]}}
    ) == {
        "read": ("/tmp/in.txt",),
        "write": ("/tmp/a", "/tmp/b"),
    }


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"p": {"x-qmx-path-role": "admin"}}},
        {"type": "object", "properties": {"p": {"x-qmx-path-role": True}}},
        {"type": "object", "properties": {"p": {"x-qmx-path-role": None}}},
        {"type": "object", "properties": []},
    ],
)
def test_malformed_path_roles_fail_closed(schema: object) -> None:
    with pytest.raises(EffectPolicyError):
        parse_path_roles(schema)


def test_declared_paths_reject_wrong_argument_shapes() -> None:
    schema = {
        "type": "object",
        "properties": {
            "paths": {"type": "array", "items": {"type": "string"}, "x-qmx-path-role": "read"}
        },
    }
    with pytest.raises(EffectPolicyError):
        extract_declared_paths(schema, {"paths": "/tmp/not-a-list"})
    with pytest.raises(EffectPolicyError):
        extract_declared_paths(schema, {"paths": ["/tmp/ok", 42]})
    with pytest.raises(EffectPolicyError):
        extract_declared_paths(schema, {"paths": [""]})


def test_path_intersection_narrows_plugin_and_worker_roots(tmp_path: pytest.TempPathFactory) -> None:
    workspace = tmp_path / "workspace"
    plugin_data = workspace / "plugin-data"
    plugin_data.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    effect = ToolEffect(read_fs=True, write_fs=True)
    schema = {
        "type": "object",
        "properties": {
            "src": {"type": "string", "x-qmx-path-role": "read"},
            "dst": {"type": "string", "x-qmx-path-role": "write"},
        },
    }
    mandate = WorkerMandate(writable_paths=[str(workspace)], allow_network=False)
    permissions = {
        "readable_paths": [str(workspace)],
        "writable_paths": [str(plugin_data)],
        "allow_network": False,
    }
    allowed = authorize_tool_effect(
        effect,
        parameters_schema=schema,
        arguments={"src": str(workspace / "input.txt"), "dst": str(plugin_data / "out.txt")},
        policies=(mandate,),
        permissions=permissions,
    )
    assert isinstance(allowed, ToolEffectDecision)
    assert allowed.allowed
    assert allowed.write_paths == (str(plugin_data / "out.txt"),)

    escaped = authorize_tool_effect(
        effect,
        parameters_schema=schema,
        arguments={"src": str(workspace / "input.txt"), "dst": str(outside / "out.txt")},
        policies=(mandate,),
        permissions=permissions,
    )
    assert not escaped.allowed
    assert escaped.write_paths == ()

    traversal = authorize_tool_effect(
        effect,
        parameters_schema=schema,
        arguments={"src": str(workspace / "input.txt"), "dst": str(plugin_data / ".." / "out.txt")},
        policies=(mandate,),
        permissions=permissions,
    )
    assert not traversal.allowed


def test_path_role_cannot_exceed_tool_effect() -> None:
    schema = {
        "type": "object",
        "properties": {"src": {"type": "string", "x-qmx-path-role": "read"}},
    }
    decision = authorize_tool_effect(
        ToolEffect(),
        parameters_schema=schema,
        arguments={"src": "/tmp/input"},
        policies=(WorkerMandate(writable_paths=["/tmp"]),),
    )
    assert not decision.allowed


def test_write_capability_without_worker_roots_fails_closed() -> None:
    decision = authorize_tool_effect(
        ToolEffect(write_fs=True),
        parameters_schema={"type": "object", "properties": {}},
        arguments={},
        policies=(WorkerMandate(writable_paths=[]),),
    )
    assert not decision.allowed


def test_network_and_domains_are_intersected() -> None:
    effect = ToolEffect(network=True)
    schema = {"type": "object", "properties": {}}
    allowed = authorize_tool_effect(
        effect,
        parameters_schema=schema,
        arguments={},
        policies=(WorkerMandate(allow_network=True, allowed_domains=["example.com"]),),
        permissions={"allow_network": True, "allowed_domains": ["api.example.com"]},
    )
    assert allowed.allowed
    assert allowed.network
    assert allowed.domains == ("api.example.com",)

    no_overlap = authorize_tool_effect(
        effect,
        parameters_schema=schema,
        arguments={},
        policies=(WorkerMandate(allow_network=True, allowed_domains=["example.com"]),),
        permissions={"allow_network": True, "allowed_domains": ["other.test"]},
    )
    assert not no_overlap.allowed
    assert no_overlap.domains == ()


def test_plugin_network_requires_an_explicit_domain_allowlist() -> None:
    decision = authorize_tool_effect(
        ToolEffect(network=True),
        parameters_schema={"type": "object", "properties": {}},
        arguments={},
        policies=(WorkerMandate(allow_network=True, allowed_domains=[]),),
        permissions={"allow_network": True, "allowed_domains": []},
    )
    assert not decision.allowed


def test_exec_and_host_capabilities_are_intersected_with_all_policies() -> None:
    effect = ToolEffect(exec_process=True, host_capabilities=("calendar.list", "calendar.write"))
    schema = {"type": "object", "properties": {}}
    event = EventMandatePolicy.for_trust_tier("verified_webhook", allowed_domains=["example.com"])
    session = SimpleNamespace(
        shell_policy="confirm",
        host_capabilities={"calendar.list", "calendar.write"},
    )
    allowed = authorize_tool_effect(
        effect,
        parameters_schema=schema,
        arguments={},
        policies=(WorkerMandate(shell_policy="allow"), event, session),
    )
    assert not allowed.allowed  # event policy's shell_policy=deny wins

    local_event = EventMandatePolicy.for_trust_tier("local_event")
    denied = authorize_tool_effect(
        effect,
        parameters_schema=schema,
        arguments={},
        policies=(WorkerMandate(shell_policy="allow"), local_event, session),
    )
    assert not denied.allowed
    assert not denied.exec_process
    assert denied.host_capabilities == ()


def test_host_capabilities_do_not_inherit_an_absent_session_limit() -> None:
    decision = authorize_tool_effect(
        ToolEffect(host_capabilities=("calendar.list",)),
        parameters_schema={"type": "object", "properties": {}},
        arguments={},
        policies=(SimpleNamespace(shell_policy="deny"),),
    )
    assert not decision.allowed
    assert decision.host_capabilities == ()


def test_surface_policy_does_not_gate_generic_filesystem_writes() -> None:
    decision = authorize_tool_effect(
        ToolEffect(write_fs=True),
        parameters_schema={
            "type": "object",
            "properties": {"dst": {"type": "string", "x-qmx-path-role": "write"}},
        },
        arguments={"dst": "/tmp/plugin-output.txt"},
        policies=(WorkerMandate(writable_paths=["/tmp"], surface_write_policy="read_only"),),
        permissions={"writable_paths": ["/tmp"]},
    )
    assert decision.allowed
    assert decision.write_paths == (os.path.realpath("/tmp/plugin-output.txt"),)


def test_wildcard_domains_are_rejected_instead_of_broadened() -> None:
    decision = authorize_tool_effect(
        ToolEffect(network=True),
        parameters_schema={"type": "object", "properties": {}},
        arguments={},
        policies=(WorkerMandate(allow_network=True, allowed_domains=["example.com"]),),
        permissions={"allow_network": True, "allowed_domains": ["*.example.com"]},
    )
    assert not decision.allowed
    assert decision.domains == ()


def test_no_policy_is_fail_closed_for_any_capability() -> None:
    decision = authorize_tool_effect(
        ToolEffect(read_fs=True, write_fs=True, network=True, exec_process=True),
        parameters_schema={"type": "object", "properties": {}},
        arguments={},
    )
    assert not decision.allowed


def test_macros_expand_only_with_explicit_bindings() -> None:
    schema = {
        "type": "object",
        "properties": {
            "dst": {"type": "string", "x-qmx-path-role": "write"},
        },
    }
    base = dict(
        parameters_schema=schema,
        arguments={"dst": "$PLUGIN_DATA/out.txt"},
        policies=(WorkerMandate(writable_paths=["$PLUGIN_DATA"]),),
        permissions={"writable_paths": ["$PLUGIN_DATA"]},
    )
    assert not authorize_tool_effect(ToolEffect(write_fs=True), **base).allowed
    decision = authorize_tool_effect(
        ToolEffect(write_fs=True),
        **base,
        path_variables={"PLUGIN_DATA": "/srv/qmx/plugin-data"},
    )
    assert decision.allowed
    assert decision.write_paths == ("/srv/qmx/plugin-data/out.txt",)
