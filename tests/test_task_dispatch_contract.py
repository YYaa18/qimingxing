from __future__ import annotations

from brain.tools.orchestration_tools import TaskDispatchTool


def test_task_dispatch_description_states_capabilities_and_boundaries() -> None:
    description = TaskDispatchTool.description

    assert "writable_paths" in description
    assert "browser_mode=isolated" in description
    assert "当前对话" in description
