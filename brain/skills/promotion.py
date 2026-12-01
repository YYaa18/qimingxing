from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from brain.skills.macro_forensics import ForensicsReport
from brain.skills.profile_merge import validate_components


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha1(
        "\x1f".join([prefix, *parts]).encode("utf-8", errors="replace")
    ).hexdigest()[:10]
    return f"{prefix}_{digest}"


@dataclass
class PromotionProposal:
    """Promote repeated textual lessons into a deterministic profile rule."""

    proposal_id: str
    target_profile_id: str
    title: str
    rationale: str
    components: Dict[str, Any]
    source_skill_ids: List[str] = field(default_factory=list)
    occurrences: int = 0
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    status: str = "proposed"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "target_profile_id": self.target_profile_id,
            "title": self.title,
            "rationale": self.rationale,
            "components": self.components,
            "source_skill_ids": list(self.source_skill_ids),
            "occurrences": self.occurrences,
            "evidence": list(self.evidence),
            "status": self.status,
        }


@dataclass
class SubtractionCandidate:
    candidate_id: str
    proposal_id: str
    skill_ids: List[str]
    reason: str
    status: str = "blocked_until_eval"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "proposal_id": self.proposal_id,
            "skill_ids": list(self.skill_ids),
            "reason": self.reason,
            "status": self.status,
        }


@dataclass
class RegressionThresholds:
    max_pass_drop: float = 0.0
    max_step_increase_ratio: float = 0.15
    max_cost_increase_ratio: float = 0.15


@dataclass
class RegressionVerdict:
    passed: bool
    regressions: List[str] = field(default_factory=list)
    improvements: List[str] = field(default_factory=list)
    baseline: Dict[str, float] = field(default_factory=dict)
    candidate: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "regressions": list(self.regressions),
            "improvements": list(self.improvements),
            "baseline": dict(self.baseline),
            "candidate": dict(self.candidate),
        }


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9_]{4,}|[\u4e00-\u9fff]{2,}", (text or "").lower())
    }


def _overlap(left: str, right: str) -> float:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


class PromotionPlanner:
    """Promote repeated pitfalls into profile verifier rules.

    This planner is deterministic and side-effect free. It never writes a
    profile or deletes a skill; callers must show the proposal to a human and
    pass the L2 regression gate before `apply_subtraction`.
    """

    def __init__(self, *, match_threshold: float = 0.34) -> None:
        self.match_threshold = match_threshold

    def plan(
        self,
        report: ForensicsReport,
        skills: Sequence[Any],
        *,
        target_profile_id: str = "",
        external_skills: Sequence[Dict[str, Any]] = (),
    ) -> tuple[List[PromotionProposal], List[SubtractionCandidate]]:
        pitfalls = self._pitfall_entries(skills, external_skills)
        promotions: List[PromotionProposal] = []
        candidates: List[SubtractionCandidate] = []

        for proposal in report.proposals:
            if proposal.kind != "profile_patch":
                continue
            profile_id = target_profile_id or proposal.target_profile_id
            if not profile_id:
                continue
            matched: List[Dict[str, Any]] = []
            text_evidence = " ".join(
                str(item.get("preview") or item.get("arguments") or "")
                for item in proposal.evidence
            )
            if text_evidence:
                for entry in pitfalls:
                    anti = " ".join(entry["anti_patterns"])
                    if anti and _overlap(anti, text_evidence) >= self.match_threshold:
                        matched.append(entry)
            if not matched:
                continue
            source_ids = [entry["skill_id"] for entry in matched if entry["skill_id"]]
            learned_ids = [
                entry["skill_id"]
                for entry in matched
                if entry["skill_id"] and not entry["external"]
            ]
            criteria = [
                f"不得重复历史避坑：{anti}"
                for entry in matched[:2]
                for anti in entry["anti_patterns"][:1]
            ]
            components = {
                "verifier": {
                    "acceptance_criteria": [
                        *criteria,
                        "若相关步骤失败，最终回复必须说明失败原因与替代路径",
                    ][:4]
                }
            }
            validate_components(components)
            promotion = PromotionProposal(
                proposal_id=_stable_id(
                    "promote", profile_id, *source_ids, proposal.proposal_id
                ),
                target_profile_id=profile_id,
                title=f"把 {len(matched)} 条避坑经验晋升为确定性验收条款",
                rationale=(
                    f"工具 `{proposal.title}` 的失败证据与现有避坑技能高度重合，"
                    "把重复文本升级为每条任务都会执行的 verifier 条款，"
                    "后续可评估删除原技能提示以释放上下文。"
                ),
                components=components,
                source_skill_ids=source_ids,
                occurrences=max(1, len(proposal.evidence)),
                evidence=list(proposal.evidence),
            )
            promotions.append(promotion)
            if learned_ids:
                candidates.append(
                    SubtractionCandidate(
                        candidate_id=_stable_id("subtract", promotion.proposal_id),
                        proposal_id=promotion.proposal_id,
                        skill_ids=learned_ids,
                        reason=(
                            "仅在 L2 回放确认通过率、步数与成本不退化后，"
                            "才删除对应避坑技能的冗余提示。"
                        ),
                    )
                )
        return promotions, candidates

    def _pitfall_entries(
        self,
        skills: Sequence[Any],
        external_skills: Sequence[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        for skill in skills:
            if str(getattr(skill, "kind", "")) != "pitfall":
                continue
            entries.append(
                {
                    "skill_id": str(getattr(skill, "skill_id", "")),
                    "anti_patterns": list(getattr(skill, "anti_patterns", None) or []),
                    "external": False,
                }
            )
        for item in external_skills:
            if not isinstance(item, dict):
                continue
            overlay = item.get("overlay") if isinstance(item.get("overlay"), dict) else {}
            local = [
                str(value).strip()
                for value in (overlay.get("local_pitfalls") or [])
                if str(value).strip()
            ]
            if not local:
                continue
            entries.append(
                {
                    "skill_id": str(item.get("skill_id") or ""),
                    "anti_patterns": local[:5],
                    "external": True,
                }
            )
        return entries

    def apply_promotion(self, store: Any, promotion: PromotionProposal) -> Any:
        """Persist an approved promotion; no skill is deleted here."""
        if not promotion.target_profile_id:
            raise ValueError("promotion 缺少 target_profile_id")
        clean = validate_components(promotion.components)
        existing = None
        try:
            existing = store.load(promotion.target_profile_id)
        except Exception:
            existing = None
        components = _deep_merge(
            existing.components if existing is not None else {}, clean
        )
        return store.save_profile(
            promotion.target_profile_id,
            components,
            name=existing.name if existing is not None else promotion.target_profile_id,
            description=(
                existing.description if existing is not None else ""
            ),
            version=(existing.version + 1) if existing is not None else 1,
        )


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def summary_metrics(payload: Dict[str, Any]) -> Dict[str, float]:
    """Accept an L2 report JSON or a bare summary mapping."""
    summary = payload.get("summary") if isinstance(payload, dict) else {}
    if not isinstance(summary, dict):
        summary = payload if isinstance(payload, dict) else {}
    metrics: Dict[str, float] = {}
    for key in ("pass_at_1", "avg_score", "avg_steps", "total_cost_cny"):
        try:
            metrics[key] = float(summary.get(key, 0.0))
        except (TypeError, ValueError):
            metrics[key] = 0.0
    return metrics


def compare_regression(
    baseline: Dict[str, Any],
    candidate: Dict[str, Any],
    *,
    thresholds: Optional[RegressionThresholds] = None,
) -> RegressionVerdict:
    limits = thresholds or RegressionThresholds()
    base = summary_metrics(baseline)
    cand = summary_metrics(candidate)
    regressions: List[str] = []
    improvements: List[str] = []

    pass_drop = base["pass_at_1"] - cand["pass_at_1"]
    if pass_drop > limits.max_pass_drop + 1e-9:
        regressions.append(
            f"通过率下降 {pass_drop:.1%}（基线 {base['pass_at_1']:.1%}）"
        )
    elif cand["pass_at_1"] > base["pass_at_1"] + 1e-9:
        improvements.append(
            f"通过率提升 {cand['pass_at_1'] - base['pass_at_1']:.1%}"
        )

    if base["avg_score"] > 0 and cand["avg_score"] + 1e-9 < base["avg_score"]:
        regressions.append(
            f"平均分下降 {base['avg_score'] - cand['avg_score']:.2f}"
        )
    elif cand["avg_score"] > base["avg_score"] + 1e-9:
        improvements.append(
            f"平均分提升 {cand['avg_score'] - base['avg_score']:.2f}"
        )

    if base["avg_steps"] > 0:
        ratio = (cand["avg_steps"] - base["avg_steps"]) / base["avg_steps"]
        if ratio > limits.max_step_increase_ratio + 1e-9:
            regressions.append(
                f"平均步数增加 {ratio:.0%}（{base['avg_steps']:.1f} → "
                f"{cand['avg_steps']:.1f}）"
            )
        elif ratio < -0.005:
            improvements.append(
                f"平均步数减少 {abs(ratio):.0%}（{base['avg_steps']:.1f} → "
                f"{cand['avg_steps']:.1f}）"
            )

    if base["total_cost_cny"] > 0:
        ratio = (cand["total_cost_cny"] - base["total_cost_cny"]) / base[
            "total_cost_cny"
        ]
        if ratio > limits.max_cost_increase_ratio + 1e-9:
            regressions.append(
                f"总成本增加 {ratio:.0%}（¥{base['total_cost_cny']:.4f} → "
                f"¥{cand['total_cost_cny']:.4f}）"
            )
        elif ratio < -0.005:
            improvements.append(f"总成本减少 {abs(ratio):.0%}")

    return RegressionVerdict(
        passed=not regressions,
        regressions=regressions,
        improvements=improvements,
        baseline=base,
        candidate=cand,
    )


def compare_l2_reports(
    baseline_report: Dict[str, Any],
    candidate_report: Dict[str, Any],
    *,
    thresholds: Optional[RegressionThresholds] = None,
) -> RegressionVerdict:
    return compare_regression(
        baseline_report, candidate_report, thresholds=thresholds
    )


async def apply_subtraction_async(
    candidate: SubtractionCandidate,
    backend: Any,
    verdict: RegressionVerdict,
    *,
    human_approved: bool,
) -> List[str]:
    if not human_approved:
        raise PermissionError("删除技能必须先获得人工确认")
    if not verdict.passed:
        raise ValueError("L2 回归门禁未通过，禁止做减法")
    deleted: List[str] = []
    for skill_id in candidate.skill_ids:
        if skill_id and await backend.delete_skill(skill_id):
            deleted.append(skill_id)
    return deleted


def render_promotion_report(
    promotions: Sequence[PromotionProposal],
    candidates: Sequence[SubtractionCandidate],
    verdict: Optional[RegressionVerdict] = None,
) -> str:
    lines = ["# 避坑晋升与减法提案", ""]
    if not promotions:
        lines.append("没有达到晋升门槛的重复避坑证据。")
    for promotion in promotions:
        lines.append(f"## {promotion.title}")
        lines.append("")
        lines.append(promotion.rationale)
        lines.append("")
        lines.append(f"- 目标 Profile: `{promotion.target_profile_id}`")
        lines.append(f"- 证据次数: {promotion.occurrences}")
        lines.append(f"- 来源技能: {', '.join(promotion.source_skill_ids) or '无'}")
        lines.append("- 待确认组件:")
        lines.append("```json")
        lines.append(json.dumps(promotion.components, ensure_ascii=False, indent=2))
        lines.append("```")
        lines.append("")
    if candidates:
        lines.append("## 待验证的减法候选")
        lines.append("")
        for candidate in candidates:
            lines.append(
                f"- `{candidate.candidate_id}`: 删除 {candidate.skill_ids}；"
                f"{candidate.reason}"
            )
    if verdict is not None:
        lines.extend(["", "## L2 回归门禁", ""])
        lines.append(f"- 结果: {'PASS' if verdict.passed else 'FAIL'}")
        for item in verdict.regressions:
            lines.append(f"- 退化: {item}")
        for item in verdict.improvements:
            lines.append(f"- 改善: {item}")
    return "\n".join(lines) + "\n"
