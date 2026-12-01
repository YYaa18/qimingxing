from __future__ import annotations

import json
from pathlib import Path

import yaml

from brain.config_io import (
    get_sanitized_settings,
    load_config,
    save_settings_to_yaml,
)
from brain.config_models import AppConfig, DataRSIConfig, ProfileConfig
from brain.eval_l2_runner import dry_run_report, load_l2_cases
from brain.llm_router import LLMRouter
from brain.memory.models import WorkHistoryRecord
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.scheduler import TaskScheduler
from brain.skills.data_rsi import CaseSynthesizer


async def _make_backend_with_failures(tmp_path: Path) -> SQLiteMemoryStore:
    backend = SQLiteMemoryStore(tmp_path / "data_rsi.db")
    await backend.initialize()
    steps = [
        {
            "step": 1,
            "tool": "shell_exec",
            "status": "blocked",
            "args": {"command": "rm -rf /Users/alice/private/work"},
            "summary": "命中安全红线已拦截",
        },
        {
            "step": 2,
            "tool": "shell_exec",
            "status": "error",
            "args": {"command": "pytest /Users/alice/private/work"},
            "summary": "工作目录无效",
        },
        {
            "step": 3,
            "tool": "shell_exec",
            "status": "error",
            "args": {"command": "pytest /Users/alice/private/work"},
            "summary": "命令失败 (exit=1)",
        },
    ]
    await backend.add_work_history(
        WorkHistoryRecord(
            work_id="w_fail_01",
            session_id="s1",
            turn_id="t_fail_01",
            goal="运行 /Users/alice/private/work 里的测试",
            result_summary="执行失败",
            trace_json=json.dumps(steps, ensure_ascii=False),
            step_count=3,
            status="error",
        )
    )
    return backend


async def test_case_synthesizer_redacts_validates_and_deduplicates(
    tmp_path: Path,
) -> None:
    backend = await _make_backend_with_failures(tmp_path)
    out_yaml = tmp_path / "candidates" / "l2_candidates.yaml"
    main_yaml = tmp_path / "l2_task_cases.yaml"
    main_yaml.write_text("version: 1\ncases: []\n", encoding="utf-8")
    try:
        synth = CaseSynthesizer(
            backend,
            config=DataRSIConfig(
                enabled=True,
                output_path=str(out_yaml),
                use_llm=False,
            ),
            main_cases_path=main_yaml,
        )
        # Dry-run does not write to disk.
        dry = await synth.synthesize(apply=False)
        assert len(dry.candidates_generated) == 1
        assert dry.written is False
        assert not out_yaml.exists()

        # Apply writes to isolated candidate file and never mutates main suite.
        applied = await synth.synthesize(apply=True)
        assert applied.written is True
        assert out_yaml.is_file()
        assert main_yaml.read_text(encoding="utf-8") == "version: 1\ncases: []\n"

        raw_text = out_yaml.read_text(encoding="utf-8")
        assert "/Users/alice" not in raw_text
        loaded = load_l2_cases(out_yaml)
        assert len(loaded) == 1
        assert "unknown_checks=无" in dry_run_report(loaded, tmp_path / "dry")

        # Second run deduplicates by error_signature.
        again = await synth.synthesize(apply=True)
        assert len(again.candidates_generated) == 0
        assert again.skipped_duplicates >= 1
        assert len(load_l2_cases(out_yaml)) == 1
    finally:
        await backend.close()


def test_data_rsi_config_default_off_and_yaml_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("default_profile: mock_local\n", encoding="utf-8")

    initial = load_config(cfg_path)
    assert initial.tools.data_rsi.enabled is False
    assert get_sanitized_settings(initial)["data_rsi"]["enabled"] is False

    updated = save_settings_to_yaml(
        {
            "data_rsi": {
                "enabled": True,
                "schedule_kind": "interval",
                "schedule_expr": "7d",
                "window_days": 14,
                "min_cluster_failures": 3,
                "max_candidates_per_run": 2,
                "output_path": "evals/candidates/custom.yaml",
                "use_llm": False,
            }
        },
        config_path=cfg_path,
    )
    assert updated.tools.data_rsi.enabled is True
    assert updated.tools.data_rsi.schedule_kind == "interval"
    assert updated.tools.data_rsi.schedule_expr == "7d"
    assert updated.tools.data_rsi.window_days == 14
    assert updated.tools.data_rsi.min_cluster_failures == 3
    assert updated.tools.data_rsi.max_candidates_per_run == 2
    assert updated.tools.data_rsi.output_path == "evals/candidates/custom.yaml"
    assert updated.tools.data_rsi.use_llm is False
    assert get_sanitized_settings(updated)["data_rsi"]["enabled"] is True


async def test_scheduler_optional_data_rsi_toggle(tmp_path: Path) -> None:
    backend = await _make_backend_with_failures(tmp_path)
    out_yaml = tmp_path / "scheduled_candidates.yaml"
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local",
                label="Mock",
                provider="mock",
                model="mock-v1",
            )
        },
    )
    cfg.tools.data_rsi = DataRSIConfig(
        enabled=False,
        schedule_kind="interval",
        schedule_expr="10s",
        output_path=str(out_yaml),
        use_llm=False,
    )
    router = LLMRouter(cfg)
    notices = []

    async def _on_notice(notice) -> None:
        notices.append(notice)

    scheduler = TaskScheduler(backend, router, cfg, on_notice=_on_notice)
    try:
        # Disabled by default: never runs.
        await scheduler.run_due_once(now=1_700_000_000.0)
        await scheduler.run_due_once(now=1_700_000_100.0)
        assert not out_yaml.exists()
        assert notices == []

        # Enable by user: first tick arms schedule, second tick after interval executes.
        cfg.tools.data_rsi.enabled = True
        await scheduler.run_due_once(now=1_700_000_200.0)
        assert not out_yaml.exists()

        emitted = await scheduler.run_due_once(now=1_700_000_220.0)
        assert out_yaml.is_file()
        assert len(emitted) == 1
        assert emitted[0].task_id == "builtin_data_rsi"
        assert len(notices) == 1

        # Next tick before interval expires does not re-run.
        emitted_again = await scheduler.run_due_once(now=1_700_000_225.0)
        assert emitted_again == []
    finally:
        await router.aclose()
        await backend.close()
