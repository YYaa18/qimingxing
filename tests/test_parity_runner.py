from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List

import pytest

from brain.config import AppConfig
from brain.parity_runner import run_parity
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.registry import ToolRegistry


@dataclass
class _Call:
    name: str


@dataclass
class _Result:
    content: str
    tool_calls: List[_Call]


class _FakeRouter:
    async def complete_with_tools(self, messages, tools, *, profile_name=None):
        prompt = str(messages[-1]["content"])
        if "苹果" in prompt:
            return _Result("苹果公司今天股价小幅上涨。", [])
        if "深度调研" in prompt:
            return _Result("", [_Call("task_dispatch")])
        if "再正式" in prompt:
            return _Result("好的，以下是更正式的版本：……", [])
        if "改写" in prompt:
            return _Result("这是改写后的文本。", [])
        return _Result("同步回答", [])


@pytest.mark.asyncio
async def test_parity_runner_sync_async_and_clean_rewrite() -> None:
    registry = ToolRegistry([TaskDispatchTool()])
    report = await run_parity(
        profile_name="test",
        case_ids=["PAR-01", "PAR-04", "PAR-07", "PAR-08"],
        config=AppConfig(),
        router=_FakeRouter(),
        registry=registry,
    )
    by_id = {result.case_id: result for result in report.results}

    assert by_id["PAR-01"].passed is True
    assert by_id["PAR-04"].passed is True
    assert by_id["PAR-07"].passed is True
    assert by_id["PAR-08"].passed is False
    assert [r.case_id for r in report.hard_failures] == ["PAR-08"]


@pytest.mark.asyncio
async def test_parity_runner_reports_hard_gate_failure() -> None:
    registry = ToolRegistry([TaskDispatchTool()])
    report = await run_parity(
        profile_name="test",
        case_ids=["PAR-08"],
        config=AppConfig(),
        router=_FakeRouter(),
        registry=registry,
    )

    assert report.passed == 0
    assert report.failed == 1
    assert report.hard_failures[0].case_id == "PAR-08"
