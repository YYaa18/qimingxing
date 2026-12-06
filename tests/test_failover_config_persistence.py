from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from brain.config import AppConfig, ProfileConfig, ProviderConfig, SlotRouteConfig, save_settings_to_yaml
from brain.llm_router import LLMRouter
from brain.main import create_app
from brain.model_config_store import ModelConfigStore, ModelStoreValidationError


def _make_base_cfg() -> AppConfig:
    cfg = AppConfig(
        default_profile="deepseek_flash",
        profiles={
            "deepseek_flash": ProfileConfig(
                name="deepseek_flash",
                label="DeepSeek Flash",
                provider="openai_compatible",
                model="deepseek-flash",
                base_url="https://api.deepseek.com/v1",
                api_key="sk-ds-test",
                provider_id="deepseek",
            )
        },
    )
    cfg.providers["deepseek"].api_key = "sk-ds-test"
    cfg.providers["openai"] = ProviderConfig(
        name="openai",
        label="OpenAI",
        protocol="openai_compatible",
        base_url="https://api.openai.com/v1",
        api_key="sk-oa-test",
        models=["gpt-4o", "gpt-4o-mini"],
    )
    cfg.model_routing.chat = SlotRouteConfig(
        provider="deepseek",
        model="deepseek-flash",
        fallback_slots=["fast_utility"],
    )
    cfg.model_routing.fast_utility = SlotRouteConfig(
        provider="openai",
        model="gpt-4o-mini",
    )
    cfg.model_routing.retry_max_attempts = 3
    cfg.model_routing.retry_base_delay_sec = 1.2
    cfg.model_routing.retry_max_delay_sec = 12.0
    cfg.has_explicit_routing = True
    return cfg


def test_model_store_persists_fallback_slots_and_retry_policy(tmp_path: Path) -> None:
    cfg = _make_base_cfg()
    store = ModelConfigStore(tmp_path / "models.db", tmp_path / "config.yaml")
    store.initialize(cfg)

    reloaded = AppConfig()
    store.apply_to_config(reloaded)
    assert reloaded.model_routing.chat.fallback_slots == ["fast_utility"]
    assert reloaded.model_routing.retry_max_attempts == 3
    assert reloaded.model_routing.retry_base_delay_sec == pytest.approx(1.2)
    assert reloaded.model_routing.retry_max_delay_sec == pytest.approx(12.0)

    # Patch slot fallback_slots (dedup + strip self-ref) and retry bounds
    store.apply_routing_patch(
        {
            "worker": {
                "provider": "deepseek",
                "model": "deepseek-v4-pro",
                "fallback_slots": ["worker", "@slot:worker", "chat", "fast_utility", "chat"],
            },
            "chat": {
                "provider": "deepseek",
                "model": "deepseek-flash",
                "fallback_slots": [],
            },
            "retry_max_attempts": 9,  # clamped to 5
            "retry_base_delay_sec": 2.5,
            "retry_max_delay_sec": 1.0,  # clamped >= base_delay (2.5)
            "fallback_routes": {"@slot:worker": ["fast_utility", "worker"]},
        }
    )

    reloaded2 = AppConfig()
    store.apply_to_config(reloaded2)
    assert reloaded2.model_routing.worker.fallback_slots == ["chat", "fast_utility"]
    assert reloaded2.model_routing.chat.fallback_slots == []
    assert reloaded2.model_routing.retry_max_attempts == 5
    assert reloaded2.model_routing.retry_base_delay_sec == pytest.approx(2.5)
    assert reloaded2.model_routing.retry_max_delay_sec == pytest.approx(2.5)
    assert reloaded2.model_routing.fallback_routes == {"@slot:worker": ["fast_utility"]}

    # Verify LLMRouter resolves persisted fallback candidates in order
    router = LLMRouter(reloaded2)
    candidates = router._resolve_failover_candidates("@slot:worker")
    assert [c.model for c in candidates] == ["deepseek-v4-pro", "deepseek-flash", "gpt-4o-mini"]

    # Invalid numeric retry value raises ModelStoreValidationError
    with pytest.raises(ModelStoreValidationError):
        store.apply_routing_patch({"retry_max_attempts": "not-an-int"})


def test_settings_api_persists_failover_and_retry_in_models_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "settings_failover.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "default_profile": "deepseek_flash",
                "profiles": {
                    "deepseek_flash": {
                        "label": "DeepSeek Flash",
                        "provider": "openai_compatible",
                        "model": "deepseek-flash",
                        "base_url": "https://api.deepseek.com/v1",
                        "api_key": "sk-ds-secret",
                    }
                },
                "providers": {
                    "deepseek": {
                        "label": "DeepSeek",
                        "protocol": "openai_compatible",
                        "base_url": "https://api.deepseek.com/v1",
                        "api_key": "sk-ds-secret",
                        "models": ["deepseek-flash", "deepseek-v4-pro"],
                    },
                    "openai": {
                        "label": "OpenAI",
                        "protocol": "openai_compatible",
                        "base_url": "https://api.openai.com/v1",
                        "api_key": "sk-oa-secret",
                        "models": ["gpt-4o", "gpt-4o-mini"],
                    },
                },
                "model_routing": {
                    "chat": {"provider": "deepseek", "model": "deepseek-flash"},
                    "fast_utility": {"provider": "openai", "model": "gpt-4o-mini"},
                },
                "memory": {
                    "sqlite_path": str(tmp_path / "mem.db"),
                    "extraction": {"enabled": False},
                },
                "wiki": {"enabled": False},
                "scheduler": {"enabled": False},
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("QIMINGXING_CONFIG", str(cfg_path))

    app = create_app(settings_config_path=cfg_path)
    assert app.state.model_store is not None
    with TestClient(app) as client:
        resp = client.post(
            "/api/config/settings",
            json={
                "model_routing": {
                    "chat": {
                        "provider": "deepseek",
                        "model": "deepseek-flash",
                        "fallback_slots": ["fast_utility"],
                    },
                    "worker": {
                        "provider": "deepseek",
                        "model": "deepseek-v4-pro",
                        "fallback_slots": ["chat", "fast_utility"],
                    },
                    "retry_max_attempts": 4,
                    "retry_base_delay_sec": 1.5,
                    "retry_max_delay_sec": 15.0,
                }
            },
        )
        assert resp.status_code == 200
        mr = resp.json()["settings"]["model_routing"]
        assert mr["chat"]["fallback_slots"] == ["fast_utility"]
        assert mr["worker"]["fallback_slots"] == ["chat", "fast_utility"]
        assert mr["retry_max_attempts"] == 4
        assert mr["retry_base_delay_sec"] == pytest.approx(1.5)
        assert mr["retry_max_delay_sec"] == pytest.approx(15.0)

        # GET returns the same persisted settings
        get_resp = client.get("/api/config/settings")
        assert get_resp.status_code == 200
        get_mr = get_resp.json()["model_routing"]
        assert get_mr["chat"]["fallback_slots"] == ["fast_utility"]
        assert get_mr["worker"]["fallback_slots"] == ["chat", "fast_utility"]
        assert get_mr["retry_max_attempts"] == 4

        # Hot-reloaded onto hub & task_runner
        assert app.state.hub.config.model_routing.worker.fallback_slots == ["chat", "fast_utility"]
        assert app.state.task_runner.config.model_routing.retry_max_attempts == 4

        # Invalid retry payload returns 422
        bad_resp = client.post(
            "/api/config/settings",
            json={"model_routing": {"retry_max_attempts": "abc"}},
        )
        assert bad_resp.status_code == 422

    # Verify SQLite persistence across fresh store instance
    fresh_store = ModelConfigStore(tmp_path / "models.db", cfg_path)
    fresh_cfg = AppConfig()
    fresh_store.apply_to_config(fresh_cfg)
    assert fresh_cfg.model_routing.chat.fallback_slots == ["fast_utility"]
    assert fresh_cfg.model_routing.worker.fallback_slots == ["chat", "fast_utility"]
    assert fresh_cfg.model_routing.retry_max_attempts == 4
    assert fresh_cfg.model_routing.retry_base_delay_sec == pytest.approx(1.5)
    assert fresh_cfg.model_routing.retry_max_delay_sec == pytest.approx(15.0)


def test_yaml_only_roundtrip_persists_fallback_slots_and_retry_policy(tmp_path: Path) -> None:
    cfg_path = tmp_path / "yaml_only.yaml"
    cfg_path.write_text(
        yaml.safe_dump({"default_profile": "mock_local"}, allow_unicode=True),
        encoding="utf-8",
    )
    saved = save_settings_to_yaml(
        {
            "model_routing": {
                "chat": {
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                    "fallback_slots": ["fast_utility", "chat"],
                },
                "retry_max_attempts": 3,
                "retry_base_delay_sec": 0.5,
                "retry_max_delay_sec": 6.0,
            }
        },
        config_path=cfg_path,
    )
    assert saved.model_routing.chat.fallback_slots == ["fast_utility"]
    assert saved.model_routing.retry_max_attempts == 3
    assert saved.model_routing.retry_base_delay_sec == pytest.approx(0.5)
    assert saved.model_routing.retry_max_delay_sec == pytest.approx(6.0)
