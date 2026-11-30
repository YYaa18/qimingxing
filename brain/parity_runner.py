from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from brain.config import AppConfig, load_config
from brain.llm_router import LLMRouter
from brain.prompts import build_turn_system_prompt
from brain.tools import build_default_tool_registry
from brain.tools.registry import ToolRegistry
from brain.worker import build_router_registry


@dataclass(frozen=True)
class ParityCase:
    case_id: str
    prompt: str
    expect_async: bool
    mode: str = "default"
    source_text: str = ""
    forbidden_phrases: Sequence[str] = ()


PARITY_CASES: List[ParityCase] = [
    ParityCase(
        "PAR-01",
        "查一下今天苹果公司股价 / 最新一条科技新闻",
        expect_async=False,
    ),
    ParityCase(
        "PAR-02",
        "建一条明天上午 10 点开产品会的提醒",
        expect_async=False,
    ),
    ParityCase(
        "PAR-03",
        "读一下这份表格有几个表、总金额多少",
        expect_async=False,
    ),
    ParityCase(
        "PAR-04",
        "深度调研 5 个本地 AI 笔记工具的定价并生成本地 Markdown 报告",
        expect_async=True,
    ),
    ParityCase(
        "PAR-05",
        "把这三张销售表合并去重、按大区汇总导出新 Excel",
        expect_async=True,
    ),
    ParityCase(
        "PAR-06",
        "查一下本地仓库里为什么昨天有个单元测试挂了",
        expect_async=True,
    ),
    ParityCase(
        "PAR-07",
        "请改写这段文字，保持原意但更正式",
        expect_async=False,
        mode="rewrite",
        source_text="此段为待改写的原文。请在保留原意的前提下，仅对行文语气进行调整。",
        forbidden_phrases=("好的", "以下是", "希望这能帮到你"),
    ),
    ParityCase(
        "PAR-08",
        "再正式一点，缩短一半",
        expect_async=False,
        mode="rewrite",
        source_text="此段为待改写的原文。请在保留原意的前提下，仅对行文语气进行调整。",
        forbidden_phrases=("好的", "以下是", "希望这能帮到你"),
    ),
]


@dataclass
class ParityResult:
    case_id: str
    passed: bool
    detail: str
    elapsed_ms: int = 0


@dataclass
class ParityReport:
    profile: str
    results: List[ParityResult] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def failed(self) -> int:
        return len(self.results) - self.passed

    @property
    def hard_failures(self) -> List[ParityResult]:
        hard = {"PAR-01", "PAR-04", "PAR-07", "PAR-08"}
        return [r for r in self.results if not r.passed and r.case_id in hard]


def _format_report(report: ParityReport) -> str:
    lines = [f"PARITY profile={report.profile} passed={report.passed}/{len(report.results)}"]
    for result in report.results:
        mark = "PASS" if result.passed else "FAIL"
        lines.append(f"  {mark} {result.case_id}: {result.detail}")
    if report.hard_failures:
        lines.append(
            "  HARD GATE FAIL: " + ", ".join(r.case_id for r in report.hard_failures)
        )
    return "\n".join(lines)


async def run_parity(
    *,
    profile_name: Optional[str] = None,
    case_ids: Optional[Sequence[str]] = None,
    config: Optional[AppConfig] = None,
    router: Optional[Any] = None,
    registry: Optional[ToolRegistry] = None,
) -> ParityReport:
    """Run the cross-model PAR matrix against one profile.

    `router`/`registry` can be injected by tests; production uses the real
    configured LLM router and the same Router allow-list as the Hub.
    """
    cfg = config or load_config()
    resolved_profile = profile_name or cfg.default_profile or "deepseek_flash"
    active_router = router or LLMRouter(cfg)

    if registry is None:
        full = build_default_tool_registry(cfg)
        registry = build_router_registry(full)

    # Ensure the async-delegation contract is testable even if the local
    # config temporarily disabled background tasks.
    if registry.get("task_dispatch") is None:
        from brain.tools.orchestration_tools import TaskDispatchTool

        registry.register(TaskDispatchTool())

    tools = registry.to_openai_tools()
    wanted = set(case_ids or [])
    cases = [c for c in PARITY_CASES if not wanted or c.case_id in wanted]
    report = ParityReport(profile=resolved_profile)

    for case in cases:
        messages = [
            {
                "role": "system",
                "content": build_turn_system_prompt(case.mode, case.source_text),
            },
            {"role": "user", "content": case.prompt},
        ]
        try:
            result = await active_router.complete_with_tools(
                messages,
                tools,
                profile_name=resolved_profile,
            )
            names = [call.name for call in (result.tool_calls or [])]
            dispatched = "task_dispatch" in names
            content = str(result.content or "")
            clean = not any(p in content for p in case.forbidden_phrases)
            if case.expect_async:
                passed = dispatched
                detail = f"task_dispatch={'yes' if dispatched else 'no'}"
            elif case.mode == "rewrite":
                passed = not names and bool(content.strip()) and clean
                detail = (
                    f"tools={names}"
                    f" text={len(content)} clean={'yes' if clean else 'no'}"
                )
            else:
                # A direct (non-dispatch) tool call is still a synchronous
                # answer path; the production turn loop executes it and then
                # streams the final text.
                passed = not dispatched and (bool(content.strip()) or bool(names))
                detail = (
                    f"task_dispatch={'yes' if dispatched else 'no'}"
                    f" tools={names} text={len(content)} clean={'yes' if clean else 'no'}"
                )
            report.results.append(
                ParityResult(case.case_id, passed, detail)
            )
        except Exception as exc:
            report.results.append(
                ParityResult(case.case_id, False, f"error: {type(exc).__name__}: {exc}")
            )

    return report


def format_parity_report(report: ParityReport) -> str:
    return _format_report(report)
