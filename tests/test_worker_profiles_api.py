from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.worker_profiles import build_worker_profiles_router
from brain.config import AppConfig


def _client(tmp_path: Path, *, allow_shared_import: bool = False) -> TestClient:
    cfg = AppConfig()
    cfg.tools.worker_profiles.root_dir = str(tmp_path / "profiles")
    cfg.tools.worker_profiles.allow_shared_import = allow_shared_import
    deps = RouteDeps(
        hub=SimpleNamespace(config=cfg),
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app = FastAPI()
    app.include_router(build_worker_profiles_router(deps=deps))
    return TestClient(app)


def test_worker_profiles_list_detail_options_and_no_path_leak(tmp_path: Path) -> None:
    client = _client(tmp_path)
    listing = client.get("/api/worker_profiles")
    assert listing.status_code == 200
    body = listing.json()
    ids = {item["profile_id"] for item in body["items"]}
    assert {"doc_office_strict", "browser_readonly"} <= ids
    assert all("path" not in item for item in body["items"])
    assert "profile.json" not in listing.text

    detail = client.get("/api/worker_profiles/doc_office_strict")
    assert detail.status_code == 200
    item = detail.json()["item"]
    assert item["source"] == "seed"
    assert item["seed"] is True
    assert "instructions" in item["components"]
    assert "path" not in item
    assert str(tmp_path) not in detail.text

    options = client.get("/api/worker_profiles/options")
    assert options.status_code == 200
    assert "doc_office" in options.json()["packs"]
    assert "python_sandbox" in options.json()["tools"]
    assert "strict" in options.json()["skill_visibilities"]


def test_worker_profile_save_validate_overwrite_and_delete(tmp_path: Path) -> None:
    client = _client(tmp_path)
    payload = {
        "name": "测试配置",
        "description": "只读 + 参数收窄",
        "components": {
            "packs_and_tools": {
                "allowed_packs": ["doc_office"],
                "disable_tools": ["doc_generate"],
                "argument_narrowing": {
                    "python_sandbox": {
                        "code": {"deny_patterns": ["os\\.remove"]}
                    }
                },
            },
            "mandate": {"max_steps": 9},
        },
    }
    valid = client.post(
        "/api/worker_profiles/validate", json={"components": payload["components"]}
    )
    assert valid.status_code == 200
    assert valid.json()["valid"] is True

    saved = client.put("/api/worker_profiles/eval_custom", json=payload)
    assert saved.status_code == 200
    item = saved.json()["item"]
    assert item["profile_id"] == "eval_custom"
    assert item["version"] == 1
    assert item["source"] == "local"

    updated = client.put(
        "/api/worker_profiles/eval_custom",
        json={"name": "更新后", "components": {"mandate": {"max_steps": 5}}},
    )
    assert updated.status_code == 200
    assert updated.json()["item"]["version"] == 2
    assert "packs_and_tools" not in updated.json()["item"]["components"]

    bad = client.put(
        "/api/worker_profiles/bad_profile",
        json={"components": {"packs_and_tools": {"disable_tools": ["task_dispatch"]}}},
    )
    assert bad.status_code == 422
    assert str(tmp_path) not in bad.text

    deleted = client.delete("/api/worker_profiles/eval_custom")
    assert deleted.status_code == 200
    assert client.get("/api/worker_profiles/eval_custom").status_code == 404
    seed_delete = client.delete("/api/worker_profiles/doc_office_strict")
    assert seed_delete.status_code == 409


def test_worker_profile_import_gate_export_redaction(tmp_path: Path) -> None:
    client = _client(tmp_path, allow_shared_import=False)
    shared = {
        "profile_id": "shared_eval",
        "name": "共享配置",
        "components": {
            "instructions": {"append_worker_prompt": "只读核对。"}
        },
    }
    blocked = client.post("/api/worker_profiles/import", json={"profile": shared})
    assert blocked.status_code == 422
    assert "共享 WorkerProfile 导入未启用" in blocked.text

    allowed = _client(tmp_path, allow_shared_import=True)
    imported = allowed.post("/api/worker_profiles/import", json={"profile": shared})
    assert imported.status_code == 200
    assert imported.json()["item"]["profile_id"] == "shared_eval"

    safe_export = allowed.get("/api/worker_profiles/shared_eval/export")
    assert safe_export.status_code == 200
    assert "path" not in safe_export.json()["profile"]

    local_only = {
        "profile_id": "local_only",
        "components": {
            "instructions": {
                "append_worker_prompt": "读取 /Users/alice/Desktop/secret.md"
            }
        },
    }
    bad = allowed.post("/api/worker_profiles/import", json={"profile": local_only})
    assert bad.status_code == 422
    assert "/Users/alice" not in bad.text


def test_worker_profile_invalid_config_diagnostics(tmp_path: Path) -> None:
    client = _client(tmp_path)
    root = tmp_path / "profiles" / "broken"
    root.mkdir(parents=True)
    (root / "profile.json").write_text("{not-json", encoding="utf-8")
    listing = client.get("/api/worker_profiles")
    assert listing.status_code == 200
    invalid = listing.json()["invalid"]
    assert any(item["profile_id"] == "broken" for item in invalid)
    assert "profile.json" not in listing.text


def test_worker_profile_loopback_403(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.tools.worker_profiles.root_dir = str(tmp_path / "profiles")
    deps = RouteDeps(
        hub=SimpleNamespace(config=cfg),
        config=cfg,
        model_store=None,
        mcp=None,
        oauth=None,
        backend=None,
        task_runner=None,
        loopback_hosts=set(),
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app = FastAPI()
    app.include_router(build_worker_profiles_router(deps=deps))
    client = TestClient(app)
    assert client.get("/api/worker_profiles").status_code == 403
