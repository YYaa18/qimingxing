from __future__ import annotations

from brain.tools.orchestration_tools import TaskDispatchTool


def test_task_dispatch_description_has_sync_counterexamples() -> None:
    description = TaskDispatchTool.description

    assert "禁止用于" in description
    assert "简单事实查询" in description
    assert "选中文本改写" in description
    assert "单步日历" in description
