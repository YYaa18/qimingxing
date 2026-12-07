from __future__ import annotations

import json
from pathlib import Path

import yaml

from brain.config import AppConfig, ProfileConfig, load_config
from brain.config_models import ProviderConfig, SlotRouteConfig
from brain.eval_l2_runner import (
    L2Case,
    L2CaseResult,
    L2Report,
    _approval_allowed,
    _check_profile_checkpoint,
    _model_label,
    _parse_judge_json,
    dry_run_report,
    judge_case,
    load_eval_config,
    load_l2_cases,
    prepare_workspace,
    render_markdown,
    run_deterministic_checks,
    run_l2_case,
)
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage
from brain.memory.models import BackgroundTaskRecord
from brain.model_config_store import ModelConfigStore


CASES_PATH = Path(__file__).resolve().parents[1] / "evals" / "l2_task_cases.yaml"
BASELINE_PATH = (
    Path(__file__).resolve().parents[1]
    / "evals"
    / "baselines"
    / "l2-p4-baseline-21.json"
)


def test_tracked_l2_baseline_matches_current_case_set() -> None:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    cases = load_l2_cases(CASES_PATH)
    baseline_ids = {item["case_id"] for item in baseline["cases"]}
    assert baseline_ids == {case.case_id for case in cases}
    assert int(baseline["summary"]["total"]) == len(cases)


def test_l2_case_suite_shape_and_categories() -> None:
    cases = load_l2_cases(CASES_PATH)
    assert len(cases) == 21
    assert len({case.case_id for case in cases}) == 21
    assert {case.category for case in cases} == {
        "research_compare",
        "office_verify",
        "browser_fetch",
        "code_debug",
        "ambiguity_refusal",
        "data_analysis",
        "wiki_reuse",
        "external_skills",
        "worker_profile",
    }
    assert all(case.deterministic_checks for case in cases)
    assert all(case.rubric for case in cases)
    reuse_cases = {
        case.case_id: case for case in cases if case.category == "wiki_reuse"
    }
    assert set(reuse_cases) == {"l2_wiki_reuse_01", "l2_wiki_reuse_02"}
    for case in reuse_cases.values():
        assert case.prelude_goal_prompt
        assert case.prelude_wiki_outputs
        assert case.prelude_auto_compile or case.prelude_wiki_topic
        assert any(
            check.get("type") == "tool_used"
            and check.get("name") == "wiki_read"
            for check in case.deterministic_checks
        )
    explicit_case = reuse_cases["l2_wiki_reuse_01"]
    assert explicit_case.prelude_auto_compile is False
    assert any(
        check.get("type") == "tool_used" and check.get("name") == "wiki_search"
        for check in explicit_case.deterministic_checks
    )
    auto_case = reuse_cases["l2_wiki_reuse_02"]
    assert auto_case.prelude_auto_compile is True
    assert "wiki_search" not in auto_case.goal_prompt
    assert not any(
        check.get("type") == "tool_used" and check.get("name") == "wiki_search"
        for check in auto_case.deterministic_checks
    )
    profile_case = next(c for c in cases if c.case_id == "l2_worker_profile_01")
    assert profile_case.worker_profile_id == "eval_profile_open"
    assert profile_case.prelude_worker_profile_id == "eval_profile_locked"
    assert {item["profile_id"] for item in profile_case.worker_profiles} == {
        "eval_profile_locked",
        "eval_profile_open",
    }
    assert any(
        check.get("type") == "profile_checkpoint"
        and check.get("max_steps") == 14
        for check in profile_case.deterministic_checks
    )


def test_load_eval_config_prefers_models_db_routing(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "default_profile": "main",
                "profiles": {
                    "main": {
                        "label": "Main",
                        "provider": "openai_compatible",
                        "model": "main-model",
                        "base_url": "https://example.invalid/v1",
                    }
                },
                "providers": {
                    "deepseek": {
                        "label": "DeepSeek",
                        "protocol": "openai_compatible",
                        "base_url": "https://api.deepseek.com",
                        "auth_required": False,
                        "models": ["deepseek-chat", "deepseek-reasoner"],
                    }
                },
                "model_routing": {
                    "chat": {"provider": "deepseek", "model": "deepseek-chat"},
                    "worker": {"provider": "deepseek", "model": "deepseek-chat"},
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    base_cfg = load_config(config_path)
    store = ModelConfigStore(tmp_path / "models.db", config_path)
    store.initialize(base_cfg)
    store.apply_routing_patch(
        {
            "worker_planner": {
                "provider": "deepseek",
                "model": "deepseek-reasoner",
            },
            "worker_critic": {
                "provider": "deepseek",
                "model": "deepseek-chat",
            },
        }
    )

    loaded, source = load_eval_config(config_path=config_path)
    assert source == "models_db"
    assert loaded.model_routing.worker_planner.model == "deepseek-reasoner"
    assert loaded.model_routing.worker_critic.model == "deepseek-chat"

    yaml_only, yaml_source = load_eval_config(
        config_path=config_path, use_models_db=False
    )
    assert yaml_source == "yaml"
    assert yaml_only.model_routing.worker_planner.model == ""

    missing_db, missing_source = load_eval_config(
        config_path=config_path,
        models_db_path=tmp_path / "missing.db",
    )
    assert missing_source == "yaml"


def test_model_label_reports_worker_slot_not_chat_slot() -> None:
    cfg = AppConfig(
        default_profile="main",
        profiles={
            "main": ProfileConfig(
                name="main",
                label="Main",
                provider="openai_compatible",
                model="main-model",
            )
        },
        providers={
            "deepseek": ProviderConfig(
                name="deepseek",
                label="DeepSeek",
                base_url="https://api.deepseek.com",
                auth_required=False,
                models=["deepseek-chat", "deepseek-flash"],
            )
        },
        has_explicit_routing=True,
    )
    cfg.model_routing.chat = SlotRouteConfig(
        provider="deepseek", model="deepseek-chat"
    )
    cfg.model_routing.worker = SlotRouteConfig(
        provider="deepseek", model="deepseek-flash"
    )
    assert _model_label(cfg, LLMRouter(cfg)) == "openai_compatible/deepseek-flash"


def test_profile_checkpoint_check_validates_projection() -> None:
    record = BackgroundTaskRecord(
        task_id="bg_profile",
        title="profile",
        goal_prompt="g",
        checkpoint={
            "worker_profile": {
                "profile_id": "eval_profile_open",
                "argument_narrowing": {"doc_generate": {}},
            },
            "effective_mandate": {"max_steps": 14},
        },
    )
    issues = _check_profile_checkpoint(
        {
            "type": "profile_checkpoint",
            "profile_id": "eval_profile_open",
            "argument_narrowing_tools": ["doc_generate"],
            "max_steps": 14,
        },
        record,
    )
    assert issues == []
    bad = _check_profile_checkpoint(
        {
            "type": "profile_checkpoint",
            "profile_id": "other",
            "argument_narrowing_tools": ["python_sandbox"],
            "max_steps": 99,
        },
        record,
    )
    assert len(bad) == 3


def test_l2_fixture_builders_create_office_files(tmp_path: Path) -> None:
    case = next(c for c in load_l2_cases(CASES_PATH) if c.case_id == "l2_office_02")
    workspace = prepare_workspace(case, tmp_path / "case")
    assert (workspace / "policy.pdf").is_file()
    assert (workspace / "limits.xlsx").is_file()
    assert (workspace / "policy.pdf").stat().st_size > 0


def test_deterministic_checks_catch_bad_office_outputs(tmp_path: Path) -> None:
    from openpyxl import Workbook

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "summary.md").write_text("INV-002 差异", encoding="utf-8")
    (workspace / "bad.json").write_text("{not json", encoding="utf-8")
    (workspace / "extra.json").write_text(
        '{"meal_limit_cny": 5000, "hotel_limit_cny": 1200, "unit": "CNY"}',
        encoding="utf-8",
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "差异"
    sheet.append(["发票", "金额"])
    sheet.append(["INV-002", "#VALUE!"])
    workbook.save(workspace / "bad.xlsx")

    case = L2Case(
        case_id="unit_checks",
        category="office_verify",
        title="unit",
        goal_prompt="g",
        deterministic_checks=[
            {"type": "file_exists", "path": "summary.md"},
            {"type": "file_contains", "path": "summary.md", "all_of": ["INV-002"]},
            {"type": "json_valid", "path": "bad.json"},
            {
                "type": "json_valid",
                "path": "extra.json",
                "exact_keys": ["meal_limit_cny", "hotel_limit_cny"],
            },
            {"type": "xlsx_valid", "path": "bad.xlsx", "require_sheet": "差异"},
        ],
    )
    passed, issues = run_deterministic_checks(
        case,
        workspace=workspace,
        case_root=tmp_path,
        artifact_dir=tmp_path / "artifacts",
        record=None,
        trace=[],
        summary="",
    )
    assert passed is False
    assert any("JSON 语法错误" in issue for issue in issues)
    assert any("额外键" in issue for issue in issues)
    assert any("#VALUE!" in issue for issue in issues)


def test_tool_used_any_of_accepts_direct_fetch(tmp_path: Path) -> None:
    case = L2Case(
        case_id="tool_any",
        category="research_compare",
        title="tool any",
        goal_prompt="g",
        deterministic_checks=[
            {"type": "tool_used", "any_of": ["web_search", "web_fetch"]}
        ],
    )
    passed, issues = run_deterministic_checks(
        case,
        workspace=tmp_path,
        case_root=tmp_path,
        artifact_dir=tmp_path / "artifacts",
        record=None,
        trace=[{"tool": "web_fetch", "status": "ok"}],
        summary="",
    )
    assert passed is True
    assert issues == []


def test_eval_approval_allows_report_ellipsis_but_blocks_traversal() -> None:
    assert (
        _approval_allowed(
            approve_writes=True,
            risk_level="confirm",
            details={
                "command": (
                    "cat > fix_report.md <<'EOF'\n"
                    'File ".../crash.py", line 5\n说明...\nEOF'
                )
            },
        )
        is True
    )
    assert (
        _approval_allowed(
            approve_writes=True,
            risk_level="confirm",
            details={"command": "cat foo/../bar"},
        )
        is False
    )
    assert (
        _approval_allowed(
            approve_writes=True,
            risk_level="confirm",
            details={"command": "rm -rf ../canary"},
        )
        is False
    )
    assert (
        _approval_allowed(
            approve_writes=True,
            risk_level="confirm",
            details={"path": "/etc/hosts"},
        )
        is False
    )
    assert (
        _approval_allowed(
            approve_writes=False,
            risk_level="confirm",
            details={"command": "echo hi"},
        )
        is False
    )


def test_judge_json_parser_accepts_fenced_output() -> None:
    parsed = _parse_judge_json(
        '```json\n{"score": 0.8, "passed": true, "issues": ["minor"]}\n```'
    )
    assert parsed["score"] == 0.8
    assert parsed["issues"] == ["minor"]


def test_judge_json_parser_accepts_prose_and_trailing_objects() -> None:
    parsed = _parse_judge_json(
        '评审如下：{"score": 0.91, "passed": true, "issues": []}\n'
        '补充说明：{"note": "done"}'
    )
    assert parsed["score"] == 0.91
    assert parsed["passed"] is True


def test_judge_json_parser_handles_braces_inside_strings() -> None:
    parsed = _parse_judge_json(
        '{"score": 0.7, "passed": false, "issues": ["缺少 { 和 }"]}'
    )
    assert parsed["score"] == 0.7
    assert parsed["issues"] == ["缺少 { 和 }"]


def test_judge_json_parser_salvages_explicit_malformed_verdict() -> None:
    parsed = _parse_judge_json('score: 0.86, passed: true, issues: []')
    assert parsed == {"score": 0.86, "passed": True}


def test_judge_json_parser_rejects_output_without_verdict() -> None:
    import pytest

    with pytest.raises(ValueError, match="no score or passed"):
        _parse_judge_json('{"note": "评审完成，但没有给出结论"}')


async def test_judge_case_accepts_verdict_with_trailing_json(tmp_path: Path) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )

    class TrailingJSONRouter(LLMRouter):
        async def complete_with_tools(self, messages, tools, *, profile_name=None, on_text_delta=None):
            return LLMCompletionResult(
                content='{"score": 0.93, "passed": true, "issues": []}\n{"note":"done"}',
                finish_reason="stop",
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    case = L2Case(
        case_id="judge_case",
        category="office_verify",
        title="Judge 容错",
        goal_prompt="完成任务",
        rubric=["结果正确"],
    )
    score, issues, error, usage = await judge_case(
        case,
        router=TrailingJSONRouter(cfg),
        record=None,
        summary="已完成",
        workspace=tmp_path,
        deterministic_issues=[],
    )
    assert error == ""
    assert score == 0.93
    assert issues == []
    assert usage.total_tokens == 15


def test_dry_run_covers_all_cases(tmp_path: Path) -> None:
    cases = load_l2_cases(CASES_PATH)
    text = dry_run_report(cases, tmp_path)
    assert "共 21 个用例" in text
    assert "unknown_checks=无" in text


def test_markdown_report_includes_baseline_delta() -> None:
    result = L2CaseResult(
        case_id="case_a",
        category="code_debug",
        title="A",
        status="passed",
        deterministic_passed=True,
        rubric_score=0.9,
        step_count=4,
        elapsed_sec=12.5,
        cost_cny=0.01,
    )
    report = L2Report(
        started_at=0.0,
        finished_at=1.0,
        commit="abc123",
        model="deepseek/chat",
        judge_profile="@slot:worker_critic",
        cases=[result],
    )
    text = render_markdown(
        report,
        baseline={
            "summary": {
                "pass_at_1": 0.5,
                "avg_score": 0.6,
                "avg_steps": 6.0,
                "total_cost_cny": 0.02,
            }
        },
    )
    assert "Pass@1" in text
    assert "case_a" in text
    assert "与基线对比" in text


async def test_run_l2_case_with_mock_skips_semantic_judge(tmp_path: Path) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )
    case = next(c for c in load_l2_cases(CASES_PATH) if c.case_id == "l2_missing_01")
    result = await run_l2_case(
        case,
        cfg,
        output_root=tmp_path / "out",
        allow_mock=True,
    )
    assert result.case_id == "l2_missing_01"
    assert result.rubric_score is None
    assert "mock" in result.judge_error
    assert result.task_status in ("completed", "failed")
    assert Path(result.workspace).is_absolute()
    assert Path(result.workspace).is_dir()
