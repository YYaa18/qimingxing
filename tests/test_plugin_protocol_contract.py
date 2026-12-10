from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from protocol.export_schema import build_protocol_schema
from protocol.models import CardAction, ToolApprovalRequestPayload


def test_legacy_card_action_json_keeps_existing_defaults() -> None:
    action = CardAction.model_validate({"id": "more_hint", "label": "More"})

    assert action.kind == "prompt"
    assert action.prompt == ""
    assert action.handler is None
    assert action.card_id is None
    assert action.thread_id is None
    assert action.plugin_id is None
    assert action.action_id is None
    assert action.expires_at is None
    assert action.args == {}


@pytest.mark.parametrize("kind", ["prompt", "copy", "dismiss"])
def test_legacy_card_action_kinds_remain_valid(kind: str) -> None:
    action = CardAction.model_validate(
        {"id": "legacy", "label": "Legacy", "kind": kind, "prompt": "Continue"}
    )

    assert action.kind == kind
    assert action.prompt == "Continue"
    assert action.handler is None


def test_plugin_card_action_roundtrips_binding_and_args() -> None:
    raw = {
        "id": "open_issue",
        "label": "Open issue",
        "kind": "prompt",
        "handler": "plugin_action",
        "card_id": "card_01",
        "thread_id": "thread_01",
        "plugin_id": "jira_assistant",
        "action_id": "issues.open",
        "expires_at": 1768000000000,
        "args": {"issue_key": "QMX-42", "options": {"dry_run": True}},
    }

    action = CardAction.model_validate(raw)
    restored = CardAction.model_validate_json(action.model_dump_json())

    assert restored.model_dump() == action.model_dump()
    assert restored.handler == "plugin_action"
    assert restored.card_id == "card_01"
    assert restored.thread_id == "thread_01"
    assert restored.plugin_id == "jira_assistant"
    assert restored.action_id == "issues.open"
    assert restored.expires_at == 1768000000000
    assert restored.args == raw["args"]


@pytest.mark.parametrize(
    "missing_field",
    ["card_id", "thread_id", "plugin_id", "action_id", "expires_at"],
)
def test_plugin_card_action_requires_complete_binding(missing_field: str) -> None:
    raw = {
        "id": "open_issue",
        "label": "Open issue",
        "handler": "plugin_action",
        "card_id": "card_01",
        "thread_id": "thread_01",
        "plugin_id": "jira_assistant",
        "action_id": "issues.open",
        "expires_at": 1768000000000,
        "args": {},
    }
    del raw[missing_field]

    with pytest.raises(ValidationError):
        CardAction.model_validate(raw)


def test_plugin_card_action_rejects_invalid_expiry_and_non_object_args() -> None:
    base = {
        "id": "open_issue",
        "label": "Open issue",
        "handler": "plugin_action",
        "card_id": "card_01",
        "thread_id": "thread_01",
        "plugin_id": "jira_assistant",
        "action_id": "issues.open",
        "expires_at": 1768000000000,
    }

    with pytest.raises(ValidationError):
        CardAction.model_validate({**base, "expires_at": 0})
    with pytest.raises(ValidationError):
        CardAction.model_validate({**base, "args": []})


def test_card_action_binding_cannot_silently_fall_back_to_prompt() -> None:
    with pytest.raises(ValidationError):
        CardAction.model_validate(
            {
                "id": "open_issue",
                "label": "Open issue",
                "plugin_id": "jira_assistant",
                "action_id": "issues.open",
            }
        )


def _legacy_approval_json() -> dict:
    return {
        "approval_id": "apr_01",
        "turn_id": "turn_01",
        "tool_name": "plugin.install",
        "summary": "Install jira_assistant?",
        "details": {"kind": "plugin_install_scan", "plugin_id": "jira_assistant"},
    }


def test_legacy_approval_json_keeps_existing_defaults() -> None:
    approval = ToolApprovalRequestPayload.model_validate(_legacy_approval_json())

    assert approval.risk_level == "confirm"
    assert approval.timeout_sec == 60
    assert approval.details["kind"] == "plugin_install_scan"
    assert approval.plugin_install_scan is None


def test_plugin_install_scan_roundtrips_challenge_binding() -> None:
    scan = {
        "plugin_id": "jira_assistant",
        "staging_id": "staging_01",
        "pkg_sha256": "a" * 64,
        "trust_tier": "sandboxed",
        "permissions": {
            "allow_network": True,
            "allowed_domains": ["api.atlassian.com"],
            "readable_paths": ["$WORKSPACE"],
            "writable_paths": ["$PLUGIN_DATA"],
            "host_capabilities": [],
        },
        "host_version": "2.4.0",
        "challenge": "one-time-challenge",
        "expires_at": 1768000000000,
    }
    approval = ToolApprovalRequestPayload.model_validate(
        {**_legacy_approval_json(), "plugin_install_scan": scan}
    )
    restored = ToolApprovalRequestPayload.model_validate_json(approval.model_dump_json())

    assert restored.plugin_install_scan is not None
    assert restored.plugin_install_scan.model_dump() == scan
    assert restored.details == approval.details


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pkg_sha256", "not-a-sha256"),
        ("trust_tier", "unknown"),
        ("challenge", ""),
        ("expires_at", 0),
    ],
)
def test_plugin_install_scan_rejects_invalid_challenge_binding(field: str, value: object) -> None:
    scan = {
        "plugin_id": "jira_assistant",
        "staging_id": "staging_01",
        "pkg_sha256": "a" * 64,
        "trust_tier": "sandboxed",
        "permissions": {},
        "host_version": "2.4.0",
        "challenge": "one-time-challenge",
        "expires_at": 1768000000000,
    }
    scan[field] = value

    with pytest.raises(ValidationError):
        ToolApprovalRequestPayload.model_validate(
            {**_legacy_approval_json(), "plugin_install_scan": scan}
        )


def test_generated_schema_keeps_plugin_fields_additive() -> None:
    schema = build_protocol_schema()
    on_disk = json.loads(
        (Path(__file__).resolve().parents[1] / "protocol.schema.json").read_text(encoding="utf-8")
    )
    assert schema == on_disk

    card_schema = schema["$defs"]["CardAction"]
    assert card_schema["required"] == ["id", "label"]
    assert card_schema["properties"]["kind"]["enum"] == ["prompt", "copy", "dismiss"]
    assert card_schema["properties"]["handler"]["anyOf"][0]["const"] == "plugin_action"
    assert card_schema["properties"]["args"]["type"] == "object"

    approval_schema = schema["$defs"]["ToolApprovalRequestPayload"]
    assert "plugin_install_scan" not in approval_schema["required"]
    assert approval_schema["properties"]["plugin_install_scan"]["anyOf"][0]["$ref"].endswith(
        "/PluginInstallScanPayload"
    )
    assert schema["$defs"]["PluginInstallScanPayload"]["required"] == [
        "plugin_id",
        "staging_id",
        "pkg_sha256",
        "trust_tier",
        "permissions",
        "host_version",
        "challenge",
        "expires_at",
    ]
