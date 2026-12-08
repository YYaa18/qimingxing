from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from brain.config import AppConfig, load_config
from brain.main import create_app


def test_experimental_settings_default_save_hot_reload_and_persist(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "default_profile": "mock_local",
                "profiles": {
                    "mock_local": {
                        "label": "Mock",
                        "provider": "mock",
                        "model": "mock-v1",
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.extraction.enabled = False
    app = create_app(config=cfg, settings_config_path=cfg_path)

    with TestClient(app) as client:
        response = client.get("/api/config/settings")
        assert response.status_code == 200
        assert response.json()["experimental"]["lean_harness"] is False
        assert response.json()["experimental"]["harness_mm_guard"] is False
        assert response.json()["experimental"]["harness_mm_direct_guard"] is False

        response = client.post(
            "/api/config/settings",
            json={
                "experimental": {
                    "lean_harness": True,
                    "harness_mm_guard": True,
                    "harness_mm_direct_guard": True,
                }
            },
        )
        assert response.status_code == 200
        assert response.json()["settings"]["experimental"]["lean_harness"] is True
        assert response.json()["settings"]["experimental"]["harness_mm_guard"] is True
        assert response.json()["settings"]["experimental"]["harness_mm_direct_guard"] is True
        assert app.state.hub.config.experimental.lean_harness is True
        assert app.state.hub.config.experimental.harness_mm_guard is True
        assert app.state.hub.config.experimental.harness_mm_direct_guard is True
        assert app.state.task_runner.config.experimental.lean_harness is True
        assert app.state.task_runner.config.experimental.harness_mm_guard is True
        assert app.state.task_runner.config.experimental.harness_mm_direct_guard is True

        saved_enabled = load_config(cfg_path)
        assert saved_enabled.experimental.lean_harness is True
        assert saved_enabled.experimental.harness_mm_guard is True
        assert saved_enabled.experimental.harness_mm_direct_guard is True

        response = client.post(
            "/api/config/settings",
            json={
                "experimental": {
                    "lean_harness": False,
                    "harness_mm_guard": False,
                    "harness_mm_direct_guard": False,
                }
            },
        )
        assert response.status_code == 200
        assert response.json()["settings"]["experimental"]["lean_harness"] is False
        assert response.json()["settings"]["experimental"]["harness_mm_guard"] is False
        assert response.json()["settings"]["experimental"]["harness_mm_direct_guard"] is False
        assert app.state.hub.config.experimental.lean_harness is False
        assert app.state.hub.config.experimental.harness_mm_guard is False
        assert app.state.hub.config.experimental.harness_mm_direct_guard is False
        assert app.state.task_runner.config.experimental.lean_harness is False
        assert app.state.task_runner.config.experimental.harness_mm_guard is False
        assert app.state.task_runner.config.experimental.harness_mm_direct_guard is False

    reloaded = load_config(cfg_path)
    assert reloaded.experimental.lean_harness is False
    assert reloaded.experimental.harness_mm_guard is False
    assert reloaded.experimental.harness_mm_direct_guard is False
    assert (cfg_path.stat().st_mode & 0o777) == 0o600


def test_experimental_config_defaults_off() -> None:
    assert AppConfig().experimental.lean_harness is False
    assert AppConfig().experimental.harness_mm_guard is False
    assert AppConfig().experimental.harness_mm_direct_guard is False
