from __future__ import annotations

import json
from pathlib import Path
from typing import List

import pytest

from brain.config_models import WorkerProfilesConfig
from brain.memory.models import MemorySkill
from brain.skills.macro_forensics import EvolutionProposal, ForensicsReport
from brain.skills.profile_store import WorkerProfileStore
from brain.skills.promotion import (
    PromotionPlanner,
    RegressionThresholds,
    SubtractionCandidate,
    apply_subtraction_async,
    compare_regression,
    render_promotion_report,
    summary_metrics,
)


def _report() -> ForensicsReport:
    proposal = EvolutionProposal(
        proposal_id="profile_patch_shell",
        kind="profile_patch",
        title="为 `doc_rename` 增加失败前置约束",
        rationale="重复失败",
        target_profile_id="office",
        components={"verifier": {"acceptance_criteria": ["不得声称成功"]}},
        evidence=[
            {
                "turn_id": "t1",
                "status": "error",
                "arguments": "{\"path\": \"report.docx\"}",
                "preview": "不要直接覆盖源文件，应该先复制到输出目录",
            },
            {
                "turn_id": "t2",
                "status": "error",
                "arguments": "{}",
                "preview": "不要直接覆盖源文件",
            },
            {
                "turn_id": "t3",
                "status": "error",
                "arguments": "{}",
                "preview": "覆盖源文件后被拒绝",
            },
        ],
    )
    return ForensicsReport(
        window_days=30,
        sampled_work=3,
        sampled_feedback=0,
        sampled_skills=1,
        proposals=[proposal],
    )


def _pitfall() -> MemorySkill:
    return MemorySkill(
        skill_id="skill_pitfall_1",
        name="不要覆盖源文件",
        trigger_intent="文档改名",
        kind="pitfall",
        anti_patterns_json=json.dumps(["不要直接覆盖源文件"]),
        pack_tags_json='["doc_office"]',
        failure_count=3,
        success_count=1,
    )


def _store(tmp_path: Path) -> WorkerProfileStore:
    return WorkerProfileStore(
        WorkerProfilesConfig(root_dir=str(tmp_path / "profiles"))
    )


def test_promotion_planner_promotes_repeated_pitfall(tmp_path: Path) -> None:
    planner = PromotionPlanner()
    promotions, candidates = planner.plan(_report(), [_pitfall()])
    assert len(promotions) == 1
    assert len(candidates) == 1
    promotion = promotions[0]
    assert promotion.target_profile_id == "office"
    assert promotion.source_skill_ids == ["skill_pitfall_1"]
    assert "不要直接覆盖源文件" in promotion.components["verifier"][
        "acceptance_criteria"
    ][0]

    store = _store(tmp_path)
    profile = planner.apply_promotion(store, promotion)
    assert profile.profile_id == "office"
    assert profile.components["verifier"]["acceptance_criteria"]
    text = render_promotion_report(promotions, candidates)
    assert "避坑晋升" in text
    assert "skill_pitfall_1" in text


def test_promotion_requires_matching_evidence() -> None:
    report = _report()
    report.proposals[0].evidence = [
        {"turn_id": "t1", "status": "error", "preview": "网络超时"}
    ]
    promotions, candidates = PromotionPlanner().plan(report, [_pitfall()])
    assert promotions == []
    assert candidates == []


def test_external_overlay_pitfall_promotes_without_deleting_external_skill() -> None:
    promotions, candidates = PromotionPlanner().plan(
        _report(),
        [],
        external_skills=[
            {
                "skill_id": "ext_invoice",
                "overlay": {"local_pitfalls": ["不要直接覆盖源文件"]},
            }
        ],
    )
    assert len(promotions) == 1
    assert promotions[0].source_skill_ids == ["ext_invoice"]
    # External packages are not learned skills; subtraction must not target
    # them via memory_skills.delete.
    assert candidates == []


def test_regression_gate_blocks_pass_drop_and_explains_metrics() -> None:
    baseline = {
        "summary": {
            "pass_at_1": 18 / 19,
            "avg_score": 0.9711,
            "avg_steps": 10.79,
            "total_cost_cny": 1.2021,
        }
    }
    same = {
        "summary": {
            "pass_at_1": 18 / 19,
            "avg_score": 0.9711,
            "avg_steps": 10.5,
            "total_cost_cny": 1.15,
        }
    }
    verdict = compare_regression(baseline, same)
    assert verdict.passed is True
    assert verdict.improvements
    assert summary_metrics(baseline)["avg_steps"] == pytest.approx(10.79)

    worse = {
        "summary": {
            "pass_at_1": 17 / 19,
            "avg_score": 0.95,
            "avg_steps": 12.0,
            "total_cost_cny": 1.5,
        }
    }
    failed = compare_regression(baseline, worse)
    assert failed.passed is False
    assert any("通过率" in item for item in failed.regressions)
    assert any("总成本" in item for item in failed.regressions)


def test_cost_and_step_tolerances_are_configurable() -> None:
    baseline = {"pass_at_1": 1.0, "avg_score": 1.0, "avg_steps": 10.0, "total_cost_cny": 1.0}
    candidate = {"pass_at_1": 1.0, "avg_score": 1.0, "avg_steps": 11.0, "total_cost_cny": 1.1}
    assert compare_regression(baseline, candidate).passed
    strict = compare_regression(
        baseline,
        candidate,
        thresholds=RegressionThresholds(
            max_step_increase_ratio=0.05, max_cost_increase_ratio=0.05
        ),
    )
    assert strict.passed is False


class _DeleteBackend:
    def __init__(self) -> None:
        self.deleted: List[str] = []
        self.skills = {"skill_a", "skill_b"}

    async def delete_skill(self, skill_id: str) -> bool:
        if skill_id in self.skills:
            self.skills.remove(skill_id)
            self.deleted.append(skill_id)
            return True
        return False


async def test_subtraction_requires_human_and_clean_gate() -> None:
    backend = _DeleteBackend()
    candidate = SubtractionCandidate(
        candidate_id="c1",
        proposal_id="p1",
        skill_ids=["skill_a", "skill_b"],
        reason="redundant",
    )
    passed = compare_regression(
        {"pass_at_1": 1.0, "avg_steps": 10.0, "total_cost_cny": 1.0},
        {"pass_at_1": 1.0, "avg_steps": 10.0, "total_cost_cny": 1.0},
    )
    failed = compare_regression(
        {"pass_at_1": 1.0}, {"pass_at_1": 0.9}
    )
    with pytest.raises(PermissionError):
        await apply_subtraction_async(candidate, backend, passed, human_approved=False)
    with pytest.raises(ValueError):
        await apply_subtraction_async(candidate, backend, failed, human_approved=True)
    deleted = await apply_subtraction_async(
        candidate, backend, passed, human_approved=True
    )
    assert deleted == ["skill_a", "skill_b"]
    assert backend.deleted == ["skill_a", "skill_b"]
