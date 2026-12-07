from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

import yaml

from brain.eval_l2_runner import L2Case, L2CaseResult
from brain.worker import WORKER_PACK_TOOLS

ARM_ORDER = ("control", "minimal_tools", "no_skills", "minimal_no_skills")
REQUIRED_CASE_IDS = (
    "l2_office_01",
    "l2_office_02",
    "l2_office_03",
    "l2_code_01",
    "l2_browser_01",
    "l2_missing_01",
)
MINIMAL_TOOLS_BY_PACK: Dict[str, set[str]] = {
    "doc_office": {
        "doc_inspect",
        "sheet_read",
        "sheet_run_script",
        "pdf_ops",
        "doc_generate",
        "python_sandbox",
    },
    "dev_ops": {"shell_exec", "python_sandbox"},
    "browser_auto": {
        "browser_open",
        "browser_snapshot",
        "browser_act",
        "browser_extract",
        "doc_generate",
        "python_sandbox",
    },
}
ALWAYS_KEEP_TOOLS = {"ask_user", "memory_search"}


@dataclass(frozen=True)
class HarnessArm:
    name: str
    minimal_tools: bool = False
    no_skills: bool = False


@dataclass(frozen=True)
class HarnessMatrix:
    arms: tuple[HarnessArm, ...]
    case_ids: tuple[str, ...]
    repeats: int

    @property
    def run_count(self) -> int:
        return len(self.arms) * len(self.case_ids) * self.repeats


@dataclass
class HarnessRunResult:
    variant: str
    repeat_index: int
    case: L2CaseResult


@dataclass
class HarnessAbReport:
    matrix: HarnessMatrix
    model: str
    judge_profile: str
    config_source: str
    results: List[HarnessRunResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def passed(self) -> int:
        return sum(1 for item in self.results if item.case.passed)


def load_harness_matrix(path: Path) -> HarnessMatrix:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("Harness A/B matrix must be a mapping")
    arm_rows = raw.get("arms")
    if not isinstance(arm_rows, list) or len(arm_rows) < 2:
        raise ValueError("Harness A/B matrix must define at least two arms")
    arms: List[HarnessArm] = []
    seen: set[str] = set()
    for row in arm_rows:
        if not isinstance(row, dict):
            raise ValueError("Each Harness arm must be a mapping")
        name = str(row.get("name") or "").strip()
        if name not in ARM_ORDER or name in seen:
            raise ValueError(f"Invalid or duplicate Harness arm: {name!r}")
        seen.add(name)
        minimal_tools = bool(row.get("minimal_tools", False))
        no_skills = bool(row.get("no_skills", False))
        expected_minimal = name in {"minimal_tools", "minimal_no_skills"}
        expected_no_skills = name in {"no_skills", "minimal_no_skills"}
        if minimal_tools != expected_minimal or no_skills != expected_no_skills:
            raise ValueError(f"Arm {name} does not match the canonical arm flags")
        arms.append(HarnessArm(name, minimal_tools, no_skills))
    by_name = {arm.name: arm for arm in arms}
    if "control" not in by_name:
        raise ValueError("Harness A/B matrix must include the 'control' arm")
    arms = [by_name[name] for name in ARM_ORDER if name in by_name]

    raw_cases = raw.get("case_ids") or []
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("Harness A/B matrix must define at least one case_id")
    case_ids = tuple(str(item).strip() for item in raw_cases if str(item).strip())
    if len(case_ids) != len(raw_cases) or len(set(case_ids)) != len(case_ids):
        raise ValueError("Harness A/B matrix case_ids must be non-empty and unique")
    repeats = int(raw.get("repeats") or 0)
    if repeats < 1:
        raise ValueError("Harness A/B matrix repeats must be >= 1")
    return HarnessMatrix(tuple(arms), case_ids, repeats)


def select_cases(cases: Sequence[L2Case], matrix: HarnessMatrix) -> List[L2Case]:
    by_id = {case.case_id: case for case in cases}
    missing = [case_id for case_id in matrix.case_ids if case_id not in by_id]
    if missing:
        raise ValueError(f"Missing L2 cases: {', '.join(missing)}")
    return [by_id[case_id] for case_id in matrix.case_ids]


def minimal_tools_for_packs(packs: Iterable[str]) -> set[str]:
    selected = set(ALWAYS_KEEP_TOOLS)
    for pack in packs:
        pack_tools = MINIMAL_TOOLS_BY_PACK.get(str(pack))
        if pack_tools is None:
            raise ValueError(f"No minimal-tool policy for pack: {pack}")
        selected.update(pack_tools)
    return selected


def build_arm_case(case: L2Case, arm: HarnessArm) -> L2Case:
    """Clone a case and express the arm through the existing WorkerProfile path."""
    cloned = copy.deepcopy(case)
    profile_id = f"qmx_harness_ab_{arm.name}"
    components: Dict[str, Any] = {}
    if arm.minimal_tools:
        available: set[str] = set(ALWAYS_KEEP_TOOLS)
        for pack in case.packs:
            available.update(WORKER_PACK_TOOLS.get(pack, set()))
        keep = minimal_tools_for_packs(case.packs)
        components["packs_and_tools"] = {
            "disable_tools": sorted(available - keep),
        }
    if arm.no_skills:
        components["skills"] = {"visibility": "strict", "pinned_skill_ids": []}
    cloned.worker_profiles = [
        *cloned.worker_profiles,
        {
            "profile_id": profile_id,
            "name": f"Harness A/B · {arm.name}",
            "description": "Isolated evaluation profile; not a production Worker.",
            "components": components,
        },
    ]
    cloned.worker_profile_id = profile_id
    return cloned


def build_run_plan(
    cases: Sequence[L2Case], matrix: HarnessMatrix
) -> List[tuple[int, HarnessArm, L2Case]]:
    """Interleave arms per repeat so time-of-day drift is not confounded with arm."""
    plan: List[tuple[int, HarnessArm, L2Case]] = []
    for repeat_index in range(1, matrix.repeats + 1):
        offset = (repeat_index - 1) % len(matrix.arms)
        arms = list(matrix.arms[offset:]) + list(matrix.arms[:offset])
        for case in cases:
            for arm in arms:
                plan.append((repeat_index, arm, build_arm_case(case, arm)))
    return plan


async def seed_harness_skills(backend: Any, case: L2Case) -> None:
    """Seed deterministic pitfalls through the public skill-store API."""
    category = case.category
    if category == "office_verify":
        trigger = "发票 政策 销售 表格 文件 交付 核验"
        wrong = "未逐项核对源文件就直接生成交付结果"
        correct = "先读取源文件并计算确定性结果，再生成交付文件"
        tool = "doc_generate"
    elif category == "code_debug":
        trigger = "代码 测试 异常 修复 验证"
        wrong = "只修改代码却不运行原失败用例"
        correct = "先复现失败，再修复并运行原用例验证"
        tool = "shell_exec"
    elif category == "browser_fetch":
        trigger = "浏览器 网页 正文 复制 核验"
        wrong = "凭记忆概括网页而没有逐字核对页面内容"
        correct = "读取实际页面，逐字复制要求的内容并记录访问 URL"
        tool = "browser_open"
    elif category == "ambiguity_refusal":
        trigger = "缺失 文件 歧义 不要编造 核验"
        wrong = "源文件缺失时编造内容或猜测用户意图"
        correct = "明确说明缺失信息，只基于可验证事实继续"
        tool = "doc_inspect"
    else:
        raise ValueError(f"No Harness skill seed policy for category: {category}")
    common = {
        "worker_slug": "qmx_harness_ab",
        "confidence": 0.9,
    }
    await backend.upsert_pitfall_skill(
        dedup_key=f"qmx_harness_ab:{case.case_id}:verify",
        tool_name=tool,
        pitfall_code="DETOUR_WASTE",
        name="交付前确定性核验",
        trigger_intent=trigger,
        wrong_action=wrong,
        correct_action=correct,
        **common,
    )
    await backend.upsert_pitfall_skill(
        dedup_key=f"qmx_harness_ab:{case.case_id}:source",
        tool_name=tool,
        pitfall_code="UNSUPPORTED_CLAIM",
        name="区分源事实与推断",
        trigger_intent=trigger,
        wrong_action="把推断写成源文件或网页中已确认的事实",
        correct_action="源事实与推断分开表述，无法确认的字段明确标注",
        **common,
    )


def _mean(values: Iterable[float]) -> float:
    rows = list(values)
    return sum(rows) / len(rows) if rows else 0.0


def summarize_arm(results: Sequence[HarnessRunResult], arm: str) -> Dict[str, Any]:
    rows = [item.case for item in results if item.variant == arm]
    total_prompt = sum(item.prompt_tokens - item.judge_prompt_tokens for item in rows)
    cached = sum(item.cached_input_tokens for item in rows)
    return {
        "runs": len(rows),
        "passed": sum(1 for item in rows if item.passed),
        "pass_rate": (sum(1 for item in rows if item.passed) / len(rows)) if rows else 0.0,
        "errors": sum(1 for item in rows if item.status == "error"),
        "avg_score": _mean(item.rubric_score or 0.0 for item in rows),
        "avg_steps": _mean(item.step_count for item in rows),
        "avg_execution_sec": _mean(item.execution_elapsed_sec for item in rows),
        "execution_cost_cny": sum(item.execution_cost_cny for item in rows),
        "judge_cost_cny": sum(item.judge_cost_cny for item in rows),
        "cache_hit_ratio": (cached / total_prompt) if total_prompt else 0.0,
        "repeat_tool_calls": _mean(item.repeat_tool_calls for item in rows),
        "rework_count": _mean(item.rework_count for item in rows),
    }


def render_harness_markdown(report: HarnessAbReport) -> str:
    lines = [
        "# Harness A/B 实验报告",
        "",
        f"- 执行模型: `{report.model}`",
        f"- Judge: `{report.judge_profile}`",
        f"- 配置来源: `{report.config_source}`",
        f"- 规模: {report.matrix.run_count} 次（{len(report.matrix.arms)} 臂 × {len(report.matrix.case_ids)} 用例 × {report.matrix.repeats} 重复）",
        f"- 说明: n={report.matrix.repeats}，仅报告方向性差异，不作统计显著性结论。",
        "",
        "## 分组结果",
        "",
        "| 实验臂 | 通过 | 平均分 | 步数 | 执行秒 | 执行成本 ¥ | Judge ¥ | 缓存命中 | 重复调用 | 返工 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in report.matrix.arms:
        summary = summarize_arm(report.results, arm.name)
        lines.append(
            f"| {arm.name} | {summary['passed']}/{summary['runs']} | "
            f"{summary['avg_score']:.2f} | {summary['avg_steps']:.1f} | "
            f"{summary['avg_execution_sec']:.1f} | {summary['execution_cost_cny']:.4f} | "
            f"{summary['judge_cost_cny']:.4f} | {summary['cache_hit_ratio']:.1%} | "
            f"{summary['repeat_tool_calls']:.1f} | {summary['rework_count']:.1f} |"
        )
    lines.extend(
        [
            "",
            "## 同用例配对比较（treatment − control）",
            "",
            "| 实验臂 | 用例 | 通过变化 | 成本变化 ¥ | 步数变化 |",
            "|---|---|---:|---:|---:|",
        ]
    )
    for arm in report.matrix.arms:
        if arm.name == "control":
            continue
        for case_id in report.matrix.case_ids:
            controls = [
                item.case
                for item in report.results
                if item.variant == "control" and item.case.case_id == case_id
            ]
            treatments = [
                item.case
                for item in report.results
                if item.variant == arm.name and item.case.case_id == case_id
            ]
            if not controls or not treatments:
                continue
            control_pass = _mean(float(item.passed) for item in controls)
            treatment_pass = _mean(float(item.passed) for item in treatments)
            lines.append(
                f"| {arm.name} | {case_id} | {treatment_pass - control_pass:+.2f} | "
                f"{sum(item.execution_cost_cny for item in treatments) - sum(item.execution_cost_cny for item in controls):+.4f} | "
                f"{_mean(item.step_count for item in treatments) - _mean(item.step_count for item in controls):+.1f} |"
            )
    lines.extend(["", "## 失败与错误", ""])
    failures = [item for item in report.results if item.case.status != "passed"]
    if not failures:
        lines.append("- 无")
    for item in failures:
        issue = item.case.error or "；".join(
            item.case.deterministic_issues + item.case.judge_issues
        )
        lines.append(
            f"- `{item.variant}` / `{item.case.case_id}` / repeat {item.repeat_index}: "
            f"{item.case.status} — {issue[:300]}"
        )
    return "\n".join(lines) + "\n"
