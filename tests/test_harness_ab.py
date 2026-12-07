from __future__ import annotations

from pathlib import Path

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.eval_harness_ab import (
    ARM_ORDER,
    REQUIRED_CASE_IDS,
    HarnessAbReport,
    HarnessArm,
    HarnessMatrix,
    HarnessRunResult,
    build_arm_case,
    build_run_plan,
    load_harness_matrix,
    minimal_tools_for_packs,
    render_harness_markdown,
    select_cases,
    summarize_arm,
)
from brain.eval_l2_runner import (
    L2CaseResult,
    _count_repeat_tool_calls,
    load_l2_cases,
    run_l2_case,
)
from scripts.run_harness_ab import main as cli_main

ROOT = Path(__file__).resolve().parents[1]
MATRIX_PATH = ROOT / "evals" / "harness_ab_matrix.yaml"
CASES_PATH = ROOT / "evals" / "l2_task_cases.yaml"


def _matrix() -> HarnessMatrix:
    return load_harness_matrix(MATRIX_PATH)


def _cases():
    return select_cases(load_l2_cases(CASES_PATH), _matrix())


def test_matrix_is_four_arms_six_cases_two_repeats() -> None:
    matrix = _matrix()
    assert tuple(arm.name for arm in matrix.arms) == ARM_ORDER
    assert matrix.case_ids == REQUIRED_CASE_IDS
    assert matrix.repeats == 2
    assert matrix.run_count == 48


def test_run_plan_interleaves_arms_within_each_case() -> None:
    plan = build_run_plan(_cases(), _matrix())
    assert len(plan) == 48
    assert [arm.name for _, arm, _ in plan[:4]] == list(ARM_ORDER)
    assert [arm.name for _, arm, _ in plan[24:28]] == [
        "minimal_tools",
        "no_skills",
        "minimal_no_skills",
        "control",
    ]
    assert len({(repeat, arm.name, case.case_id) for repeat, arm, case in plan}) == 48


def test_arm_profiles_do_not_mutate_source_case() -> None:
    matrix = _matrix()
    source = _cases()[0]
    minimal = build_arm_case(source, matrix.arms[1])
    no_skills = build_arm_case(source, matrix.arms[2])
    both = build_arm_case(source, matrix.arms[3])

    assert source.worker_profile_id == ""
    assert source.worker_profiles == []
    assert minimal.worker_profile_id == "qmx_harness_ab_minimal_tools"
    disabled = set(
        minimal.worker_profiles[-1]["components"]["packs_and_tools"]["disable_tools"]
    )
    assert {"doc_rename", "doc_match_rename", "wiki_search", "sheet_query"} <= disabled
    assert "doc_inspect" not in disabled
    assert no_skills.worker_profiles[-1]["components"]["skills"] == {
        "visibility": "strict",
        "pinned_skill_ids": [],
    }
    assert set(both.worker_profiles[-1]["components"]) == {
        "packs_and_tools",
        "skills",
    }


def test_minimal_tool_policy_keeps_required_tools() -> None:
    assert minimal_tools_for_packs(["doc_office"]) == {
        "ask_user",
        "memory_search",
        "doc_inspect",
        "sheet_read",
        "sheet_run_script",
        "pdf_ops",
        "doc_generate",
        "python_sandbox",
    }
    with pytest.raises(ValueError, match="No minimal-tool policy"):
        minimal_tools_for_packs(["unknown_pack"])


@pytest.mark.asyncio
async def test_mock_l2_confirms_skill_and_tool_arms_are_real(tmp_path: Path) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )
    matrix = _matrix()
    source = _cases()[0]
    results = {}
    for arm in (matrix.arms[0], matrix.arms[1], matrix.arms[2]):
        result = await run_l2_case(
            build_arm_case(source, arm),
            cfg,
            output_root=tmp_path / arm.name,
            allow_mock=True,
            harness_arm=arm,
            repeat_index=1,
        )
        results[arm.name] = result

    control = results["control"]
    minimal = results["minimal_tools"]
    no_skills = results["no_skills"]
    assert len(control.injected_skill_ids) == 2
    assert len(minimal.injected_skill_ids) == 2
    assert no_skills.injected_skill_ids == []
    assert set(minimal.visible_tool_names) == minimal_tools_for_packs(source.packs)
    assert "doc_rename" in control.visible_tool_names
    assert "doc_rename" not in minimal.visible_tool_names
    assert control.variant == "control"
    assert control.repeat_index == 1
    assert control.execution_cost_cny >= 0
    assert control.judge_cost_cny == 0


def _result(
    case_id: str,
    variant: str,
    *,
    passed: bool = True,
    prompt_tokens: int = 100,
    cached_input_tokens: int = 50,
    execution_cost_cny: float = 0.1,
    judge_cost_cny: float = 0.01,
    judge_prompt_tokens: int = 20,
    steps: int = 3,
) -> HarnessRunResult:
    return HarnessRunResult(
        variant,
        1,
        L2CaseResult(
            case_id=case_id,
            category="office_verify",
            title=case_id,
            status="passed" if passed else "failed",
            deterministic_passed=passed,
            prompt_tokens=prompt_tokens,
            judge_prompt_tokens=judge_prompt_tokens,
            cached_input_tokens=cached_input_tokens,
            execution_cost_cny=execution_cost_cny,
            judge_cost_cny=judge_cost_cny,
            step_count=steps,
            execution_elapsed_sec=2.0,
        ),
    )


def test_repeat_tool_count_accepts_serialized_work_history() -> None:
    trace = [
        {"tool": "doc_inspect", "args": {"path": "a"}},
        {"tool": "doc_inspect", "args": {"path": "a"}},
        {"tool": "doc_inspect", "args": {"path": "b"}},
    ]
    assert _count_repeat_tool_calls(trace) == 1


def test_summary_separates_execution_and_judge_costs() -> None:
    rows = [
        _result("a", "control"),
        _result("b", "control", passed=False, execution_cost_cny=0.3),
        _result("a", "minimal_tools", cached_input_tokens=25),
    ]
    control = summarize_arm(rows, "control")
    assert control["runs"] == 2
    assert control["passed"] == 1
    assert control["pass_rate"] == 0.5
    assert control["execution_cost_cny"] == pytest.approx(0.4)
    assert control["judge_cost_cny"] == pytest.approx(0.02)
    assert control["cache_hit_ratio"] == pytest.approx(0.625)
    assert summarize_arm(rows, "minimal_tools")["cache_hit_ratio"] == pytest.approx(0.3125)


def test_markdown_labels_small_sample_and_lists_failures() -> None:
    report = HarnessAbReport(
        matrix=_matrix(),
        model="mock/mock",
        judge_profile="@slot:worker_critic",
        config_source="yaml",
        results=[_result("l2_office_01", "control", passed=False)],
    )
    text = render_harness_markdown(report)
    assert "n=2" in text
    assert "失败与错误" in text
    assert "l2_office_01" in text


def test_cli_requires_explicit_mode_and_dry_run_uses_no_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["--output-dir", str(tmp_path)]) == 2
    assert cli_main(["--dry-run", "--output-dir", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "48 runs, 0 model calls" in output
    assert not list(tmp_path.rglob("harness-ab.json"))


def test_invalid_matrix_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "matrix.yaml"
    path.write_text(
        "arms: []\ncase_ids: []\nrepeats: 2\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="at least two arms"):
        load_harness_matrix(path)

    no_control = tmp_path / "no_control.yaml"
    no_control.write_text(
        "arms:\n"
        "  - name: minimal_tools\n"
        "    minimal_tools: true\n"
        "    no_skills: false\n"
        "  - name: no_skills\n"
        "    minimal_tools: false\n"
        "    no_skills: true\n"
        "case_ids: [l2_office_01]\n"
        "repeats: 2\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="control"):
        load_harness_matrix(no_control)


def test_focused_matrix_loads_and_dry_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    focused_path = ROOT / "evals" / "harness_ab_focused.yaml"
    matrix = load_harness_matrix(focused_path)
    assert tuple(arm.name for arm in matrix.arms) == ("control", "minimal_no_skills")
    assert matrix.repeats == 4
    assert matrix.run_count == 48

    assert (
        cli_main(
            [
                "--matrix",
                str(focused_path),
                "--dry-run",
                "--output-dir",
                str(tmp_path),
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "48 runs, 0 model calls" in output
    assert "minimal_no_skills" in output
