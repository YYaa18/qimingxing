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
from brain.skills.data_rsi import (
    CaseSynthesizer,
    _build_deterministic_candidate,
    _dedupe_preserve_order,
    _validate_candidate_schema,
)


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


def _candidate_for(
    tool_name: str,
    *,
    turn_ids: list[str] | None = None,
    signature: str = "sig123456",
) -> dict:
    return _build_deterministic_candidate(
        case_id=f"l2_cand_{signature}",
        signature=signature,
        tool_name=tool_name,
        error_preview="tool failed",
        occurrences=2,
        source_turn_ids=turn_ids or ["t1", "t2"],
    )


def test_deterministic_templates_are_tool_specific_and_valid() -> None:
    tools = [
        "shell_exec",
        "python_sandbox",
        "doc_inspect",
        "sheet_transform",
        "pdf_ops",
        "doc_generate",
        "doc_match_rename",
        "macos_notes_search",
        "web_fetch",
        "web_search",
        "web_image_search",
        "browser_open",
        "wiki_search",
    ]
    goals: set[str] = set()
    fixtures: set[str] = set()
    candidates = {}
    for tool in tools:
        candidate = _candidate_for(tool)
        assert _validate_candidate_schema(candidate) is None, tool
        goals.add(candidate["goal_prompt"])
        fixtures.add(
            json.dumps(candidate["workspace_fixture"], sort_keys=True, ensure_ascii=False)
        )
        candidates[tool] = candidate

    # No two tools fall back to the same generic CSV template any more.
    assert len(goals) == len(tools)
    assert len(fixtures) == len(tools)
    assert candidates["macos_notes_search"]["packs"] == ["macos_office"]
    assert "media_studio" in candidates["web_image_search"]["packs"]
    assert candidates["doc_match_rename"]["source_tool"] == "doc_match_rename"


def test_deterministic_candidate_dedupes_turn_ids_preserving_order() -> None:
    assert _dedupe_preserve_order(["t1", "t2", "t1", "", "t3", "t2"]) == [
        "t1",
        "t2",
        "t3",
    ]
    candidate = _candidate_for(
        "doc_inspect",
        turn_ids=["t1", "t2", "t1", "t3", "t4", "t2", "t5", "t6", "t7"],
    )
    assert candidate["source_turn_ids"] == ["t1", "t2", "t3", "t4", "t5"]


async def test_multi_tool_clusters_use_distinct_templates(tmp_path: Path) -> None:
    backend = SQLiteMemoryStore(tmp_path / "data_rsi_multi.db")
    await backend.initialize()
    steps = []
    step_no = 1
    for tool in ("doc_match_rename", "macos_notes_search", "web_fetch"):
        for _ in range(2):
            steps.append(
                {
                    "step": step_no,
                    "tool": tool,
                    "status": "error",
                    "args": {"query": "regression"},
                    "summary": f"{tool} failed",
                }
            )
            step_no += 1
    await backend.add_work_history(
        WorkHistoryRecord(
            work_id="w_multi_01",
            session_id="s1",
            turn_id="t_multi_01",
            goal="multi tool regression",
            result_summary="failed",
            trace_json=json.dumps(steps, ensure_ascii=False),
            step_count=len(steps),
            status="error",
        )
    )
    main_yaml = tmp_path / "l2_task_cases.yaml"
    main_yaml.write_text("version: 1\ncases: []\n", encoding="utf-8")
    try:
        synth = CaseSynthesizer(
            backend,
            config=DataRSIConfig(
                enabled=True,
                output_path=str(tmp_path / "candidates.yaml"),
                use_llm=False,
            ),
            main_cases_path=main_yaml,
        )
        result = await synth.synthesize(apply=False)
        assert result.rejected_invalid == 0
        assert {c["source_tool"] for c in result.candidates_generated} == {
            "doc_match_rename",
            "macos_notes_search",
            "web_fetch",
        }
        assert len({c["goal_prompt"] for c in result.candidates_generated}) == 3
        for candidate in result.candidates_generated:
            turn_ids = candidate["source_turn_ids"]
            assert turn_ids == list(dict.fromkeys(turn_ids))
            assert all(turn_ids)
    finally:
        await backend.close()
