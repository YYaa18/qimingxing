from __future__ import annotations

from pathlib import Path

import yaml

from brain.config import (
    get_sanitized_settings,
    load_config,
    save_settings_to_yaml,
)


def _write_minimal_config(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "default_profile: mock_local\n"
        "profiles:\n"
        "  mock_local:\n"
        "    label: Mock\n"
        "    provider: mock\n"
        "    model: mock-model\n",
        encoding="utf-8",
    )
    return cfg_path


def test_settings_roundtrip_for_decision_wiki_and_sandbox(tmp_path: Path) -> None:
    cfg_path = _write_minimal_config(tmp_path)

    save_settings_to_yaml(
        {
            "model_routing": {
                "decision": {
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                }
            },
            "decision": {
                "timeout_sec": 5,
                "watchdog_min_confidence": 0.75,
                "recall_min_noul": 0.60,
                "critic_fastpass_noul": 0.90,
                "critic_fastpass_score": 4.25,
            },
            "wiki": {
                "enabled": True,
                "auto_compile_enabled": False,
                "root_dir": str(tmp_path / "wiki"),
                "read_min_noul": 0.72,
                "write_min_noul": 0.78,
                "journal_min_noul": 0.68,
            },
            "python_sandbox": {
                "enabled": False,
                "use_seatbelt": True,
            },
            "skills": {
                "auto_learn": False,
                "pack_filter_enabled": False,
                "min_score": 0.12,
            },
        },
        config_path=cfg_path,
    )

    cfg = load_config(cfg_path)
    assert cfg.model_routing.decision.provider == "deepseek"
    assert cfg.model_routing.decision.model == "deepseek-flash"
    assert cfg.decision.timeout_sec == 5
    assert cfg.decision.watchdog_min_confidence == 0.75
    assert cfg.decision.recall_min_noul == 0.60
    assert cfg.decision.critic_fastpass_noul == 0.90
    assert cfg.decision.critic_fastpass_score == 4.25
    assert cfg.wiki.enabled is True
    assert cfg.wiki.auto_compile_enabled is False
    assert cfg.wiki.root_dir == str(tmp_path / "wiki")
    assert cfg.wiki.read_min_noul == 0.72
    assert cfg.wiki.write_min_noul == 0.78
    assert cfg.wiki.journal_min_noul == 0.68
    assert cfg.tools.python_sandbox.enabled is False
    assert cfg.tools.python_sandbox.use_seatbelt is True
    assert cfg.tools.skills.auto_learn is False
    assert cfg.tools.skills.pack_filter_enabled is False
    assert cfg.tools.skills.min_score == 0.12

    sanitized = get_sanitized_settings(cfg)
    assert sanitized["decision"]["timeout_sec"] == 5
    assert sanitized["wiki"]["root_dir"] == str(tmp_path / "wiki")
    assert sanitized["python_sandbox"]["enabled"] is False
    assert sanitized["skills"]["pack_filter_enabled"] is False
    assert sanitized["model_routing"]["decision"]["model"] == "deepseek-flash"


def test_empty_decision_slot_clears_override(tmp_path: Path) -> None:
    cfg_path = _write_minimal_config(tmp_path)
    save_settings_to_yaml(
        {
            "model_routing": {
                "decision": {
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                }
            }
        },
        config_path=cfg_path,
    )
    assert load_config(cfg_path).model_routing.decision.model == "deepseek-flash"

    save_settings_to_yaml(
        {"model_routing": {"decision": {"provider": "", "model": ""}}},
        config_path=cfg_path,
    )
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert "decision" not in (raw.get("model_routing") or {})
    assert load_config(cfg_path).model_routing.decision.model == ""


def test_external_skills_settings_roundtrip(tmp_path: Path) -> None:
    cfg_path = _write_minimal_config(tmp_path)
    save_settings_to_yaml(
        {
            "external_skills": {
                "enabled": True,
                "root_dir": str(tmp_path / "external"),
                "max_file_bytes": 100000,
                "max_total_bytes": 500000,
                "max_files": 50,
                "allow_tier_b": False,
                "trusted_sources": ["https://skills.example.invalid"],
                "security_critic_enabled": False,
                "auto_promote_after_uses": 2,
                "overlay_update_every": 4,
                "max_overlay_items": 3,
            }
        },
        config_path=cfg_path,
    )
    cfg = load_config(cfg_path)
    ext = cfg.tools.external_skills
    assert ext.root_dir == str(tmp_path / "external")
    assert ext.allow_tier_b is False
    assert ext.trusted_sources == ["https://skills.example.invalid"]
    assert ext.security_critic_enabled is False
    assert ext.max_overlay_items == 3
    sanitized = get_sanitized_settings(cfg)["external_skills"]
    assert sanitized["root_dir"] == str(tmp_path / "external")
    assert sanitized["allow_tier_b"] is False


def test_worker_profiles_settings_roundtrip(tmp_path: Path) -> None:
    cfg_path = _write_minimal_config(tmp_path)
    save_settings_to_yaml(
        {
            "worker_profiles": {
                "enabled": False,
                "root_dir": str(tmp_path / "profiles"),
                "default_profile_id": "doc_office_strict",
                "allow_shared_import": True,
                "max_profiles": 42,
            }
        },
        config_path=cfg_path,
    )
    cfg = load_config(cfg_path)
    profiles = cfg.tools.worker_profiles
    assert profiles.enabled is False
    assert profiles.root_dir == str(tmp_path / "profiles")
    assert profiles.default_profile_id == "doc_office_strict"
    assert profiles.allow_shared_import is True
    assert profiles.max_profiles == 42
    sanitized = get_sanitized_settings(cfg)["worker_profiles"]
    assert sanitized["root_dir"] == str(tmp_path / "profiles")
    assert sanitized["default_profile_id"] == "doc_office_strict"
    assert sanitized["allow_shared_import"] is True
