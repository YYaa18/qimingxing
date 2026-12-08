from __future__ import annotations

from typing import Dict, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.triggers import build_triggers_router
from brain.config import AppConfig
from brain.connectors import ConnectorRegistry
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.tools.base import ToolExecutionContext
from brain.tools.trigger_tools import TriggerManageTool
from brain.triggers.guard import TriggerGuard
from brain.triggers.models import NormalizedTriggerEvent
from brain.triggers.recipes import (
    build_builtin_recipes,
    build_rule_from_recipe,
    enable_recipe,
    get_builtin_recipe,
    list_recipes_with_status,
    recipe_trigger_id,
)


class _MemSecretStore:
    def __init__(self) -> None:
        self.secrets: Dict[str, str] = {}

    def set_secret(self, trigger_id: str, secret: str) -> None:
        self.secrets[trigger_id] = secret

    def get_secret(self, trigger_id: str) -> Optional[str]:
        return self.secrets.get(trigger_id)

    def delete_secret(self, trigger_id: str) -> None:
        self.secrets.pop(trigger_id, None)


class _FakeEngine:
    def __init__(self) -> None:
        self.reload_count = 0

    async def reload_adapters(self) -> None:
        self.reload_count += 1


def _make_ctx(store: SQLiteMemoryStore) -> ToolExecutionContext:
    return ToolExecutionContext(
        config=AppConfig(),
        memory_backend=store,
        turn_id="turn_recipes_test",
        session_id="session_recipes_test",
    )


def test_builtin_recipes_match_connector_registry_and_trust_tiers() -> None:
    recipes = build_builtin_recipes()
    assert len(recipes) == 5
    registry = ConnectorRegistry()
    seen_ids = set()
    for recipe in recipes:
        assert recipe.recipe_id not in seen_ids
        seen_ids.add(recipe.recipe_id)
        ev = registry.get_event_source(recipe.connector_id, recipe.event_type)
        assert ev is not None, f"Missing event source for {recipe.recipe_id}"
        assert recipe.default_trust_tier == ev.default_trust_tier


def test_vip_email_recipe_fail_closed_and_runtime_filter() -> None:
    recipe = get_builtin_recipe("vip_email_reply_draft")
    assert recipe is not None
    registry = ConnectorRegistry()

    # Missing allow_senders -> fail-closed
    with pytest.raises(ValueError, match="fail-closed"):
        build_rule_from_recipe(recipe, params={}, connector_registry=registry)

    # Empty allow_senders -> fail-closed
    with pytest.raises(ValueError, match="不能为空"):
        build_rule_from_recipe(
            recipe, params={"allow_senders": ["  "]}, connector_registry=registry
        )

    # Valid allow_senders -> written strictly into filter_config and enforced by TriggerGuard
    rule = build_rule_from_recipe(
        recipe,
        params={"allow_senders": ["@vip.example.com"]},
        connector_registry=registry,
    )
    assert rule.trigger_id == recipe_trigger_id("vip_email_reply_draft")
    assert rule.trust_tier == "untrusted_external"
    assert rule.filter_config["allow_senders"] == ["@vip.example.com"]
    assert "allow_senders" not in rule.source_config

    blocked_ev = NormalizedTriggerEvent(
        connector_id="email_gmail",
        event_type="email.received",
        trigger_id=rule.trigger_id,
        dedup_key="email:m1",
        verified_identity="stranger@attacker.test",
        payload={"subject": "hi"},
        trust_tier="untrusted_external",
    )
    ok_blocked, _ = TriggerGuard.matches_deterministic_filter(rule, blocked_ev)
    assert ok_blocked is False

    allowed_ev = NormalizedTriggerEvent(
        connector_id="email_gmail",
        event_type="email.received",
        trigger_id=rule.trigger_id,
        dedup_key="email:m2",
        verified_identity="ceo@vip.example.com",
        payload={"subject": "Q4"},
        trust_tier="untrusted_external",
    )
    ok_allowed, _ = TriggerGuard.matches_deterministic_filter(rule, allowed_ev)
    assert ok_allowed is True


def test_inbox_doc_recipe_rejects_credential_paths_and_unknown_params() -> None:
    recipe = get_builtin_recipe("inbox_doc_digest")
    assert recipe is not None
    with pytest.raises(ValueError, match="禁止监听"):
        build_rule_from_recipe(recipe, params={"paths": ["~/.ssh"]})
    with pytest.raises(ValueError, match="不支持参数"):
        build_rule_from_recipe(recipe, params={"trust_tier": "local_event"})


@pytest.mark.asyncio
async def test_enable_recipe_idempotent_resume_and_webhook_secret_once(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    secret_store = _MemSecretStore()
    engine = _FakeEngine()
    registry = ConnectorRegistry(backend=store)
    try:
        # 1. First enable creates rule + webhook secret
        first = await enable_recipe(
            "webhook_incident_alert",
            backend=store,
            connector_registry=registry,
            webhook_secret_store=secret_store,
            trigger_engine=engine,
        )
        assert first.created is True
        assert first.webhook_secret is not None
        assert secret_store.get_secret(first.trigger.trigger_id) == first.webhook_secret
        assert engine.reload_count == 1

        # 2. Second enable is idempotent: no duplicate, no secret re-exposure
        second = await enable_recipe(
            "webhook_incident_alert",
            backend=store,
            connector_registry=registry,
            webhook_secret_store=secret_store,
            trigger_engine=engine,
        )
        assert second.created is False
        assert second.trigger.trigger_id == first.trigger.trigger_id
        assert second.webhook_secret is None
        assert len(await store.list_trigger_rules()) == 1

        # 3. Pause then re-enable resumes without recreating
        await store.update_trigger_rule_status(
            first.trigger.trigger_id, status="paused", consecutive_rejections=2
        )
        resumed = await enable_recipe(
            "webhook_incident_alert",
            backend=store,
            connector_registry=registry,
            webhook_secret_store=secret_store,
            trigger_engine=engine,
        )
        assert resumed.created is False
        assert resumed.trigger.status == "active"
        assert resumed.trigger.consecutive_rejections == 0
        assert engine.reload_count == 2

        catalog = await list_recipes_with_status(store)
        webhook_entry = next(r for r in catalog if r["recipe_id"] == "webhook_incident_alert")
        assert webhook_entry["installed"] is True
        assert webhook_entry["enabled"] is True
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_enable_webhook_recipe_rolls_back_when_secret_write_fails(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()

    class _FailingSecretStore:
        def set_secret(self, trigger_id: str, secret: str) -> None:
            raise RuntimeError("keychain unavailable")

    try:
        with pytest.raises(RuntimeError, match="keychain unavailable"):
            await enable_recipe(
                "webhook_incident_alert",
                backend=store,
                connector_registry=ConnectorRegistry(backend=store),
                webhook_secret_store=_FailingSecretStore(),
            )
        assert await store.get_trigger_rule(recipe_trigger_id("webhook_incident_alert")) is None
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_trigger_recipes_rest_api_endpoints(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    secret_store = _MemSecretStore()
    engine = _FakeEngine()
    registry = ConnectorRegistry(backend=store)
    deps = RouteDeps(
        hub=None,
        config=AppConfig(),
        model_store=None,
        mcp=None,
        oauth=None,
        backend=store,
        task_runner=None,
        loopback_hosts={"127.0.0.1", "::1", "localhost", "testclient"},
        settings_config_path=None,
        config_injected=False,
        desktop_command_runner=None,
        probe_transport=None,
        connector_registry=registry,
        trigger_engine=engine,
        webhook_secret_store=secret_store,
    )
    app = FastAPI()
    app.include_router(build_triggers_router(deps=deps))

    try:
        with TestClient(app) as client:
            # 1. List 5 recipes
            resp = client.get("/api/triggers/recipes")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "ok"
            assert len(data["recipes"]) == 5

            # 2. Unknown recipe -> 404
            resp_404 = client.post("/api/triggers/recipes/no_such_recipe/enable", json={})
            assert resp_404.status_code == 404

            # 3. Email recipe without allow_senders -> 400 (fail-closed)
            resp_400 = client.post("/api/triggers/recipes/vip_email_reply_draft/enable", json={})
            assert resp_400.status_code == 400

            # 4. Enable with valid allow_senders -> 201, then replay -> 200
            resp_201 = client.post(
                "/api/triggers/recipes/vip_email_reply_draft/enable",
                json={"params": {"allow_senders": ["@partner.example.com"]}},
            )
            assert resp_201.status_code == 201
            body_201 = resp_201.json()
            assert body_201["created"] is True
            assert body_201["trigger"]["filter_config"]["allow_senders"] == ["@partner.example.com"]

            resp_200 = client.post(
                "/api/triggers/recipes/vip_email_reply_draft/enable",
                json={"params": {"allow_senders": ["@partner.example.com"]}},
            )
            assert resp_200.status_code == 200
            assert resp_200.json()["created"] is False

            # 5. Webhook recipe returns secret on first create only
            resp_wh1 = client.post("/api/triggers/recipes/webhook_incident_alert/enable", json={})
            assert resp_wh1.status_code == 201
            assert "webhook_secret" in resp_wh1.json()

            resp_wh2 = client.post("/api/triggers/recipes/webhook_incident_alert/enable", json={})
            assert resp_wh2.status_code == 200
            assert "webhook_secret" not in resp_wh2.json()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_trigger_manage_tool_recipes_and_redaction(tmp_path) -> None:
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    await store.initialize()
    tool = TriggerManageTool()
    ctx = _make_ctx(store)
    try:
        # Risk classification: notice recipes are safe, worker recipes require confirm
        assert tool.classify_risk({"action": "list_recipes"}) == "safe"
        assert tool.classify_risk({"action": "enable_recipe", "recipe_id": "meeting_prep_brief"}) == "safe"
        assert tool.classify_risk({"action": "enable_recipe", "recipe_id": "inbox_doc_digest"}) == "confirm"
        assert tool.classify_risk({"action": "enable_recipe", "recipe_id": "vip_email_reply_draft"}) == "confirm"
        assert tool.classify_risk({"action": "enable_recipe", "recipe_id": "unknown"}) == "confirm"

        res_list = await tool.execute({"action": "list_recipes"}, ctx)
        assert res_list.ok is True
        assert "inbox_doc_digest" in res_list.output
        assert "vip_email_reply_draft" in res_list.output

        # Fail-closed & redaction when invalid secret-like param is passed
        res_bad = await tool.execute(
            {
                "action": "enable_recipe",
                "recipe_id": "inbox_doc_digest",
                "params": {"sk-leak-param": "sk-secret-value"},
            },
            ctx,
        )
        assert res_bad.ok is False
        assert res_bad.status == "blocked"
        assert "sk-leak-param" not in res_bad.output
        assert "sk-secret-value" not in res_bad.output

        # The dialogue tool has no Keychain-backed webhook secret store, so it
        # must fail closed instead of creating an unverifiable webhook rule.
        res_webhook = await tool.execute(
            {"action": "enable_recipe", "recipe_id": "webhook_incident_alert"},
            ctx,
        )
        assert res_webhook.ok is False
        assert res_webhook.status == "blocked"
        assert await store.get_trigger_rule(recipe_trigger_id("webhook_incident_alert")) is None

        # Enable meeting_prep_brief via tool + idempotent second call
        res_en1 = await tool.execute(
            {"action": "enable_recipe", "recipe_id": "meeting_prep_brief", "params": {"lead_minutes": 10}},
            ctx,
        )
        assert res_en1.ok is True
        assert res_en1.metadata["created"] is True

        res_en2 = await tool.execute(
            {"action": "enable_recipe", "recipe_id": "meeting_prep_brief"},
            ctx,
        )
        assert res_en2.ok is True
        assert res_en2.metadata["created"] is False
    finally:
        await store.close()
