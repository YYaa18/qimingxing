from __future__ import annotations

from typing import Any, Dict, List, Optional

from brain.worker import artifact_ref, result_ref

_SIDE_EFFECT_TOOL_NAMES = frozenset(
    {
        "shell_exec",
        "macos_notes_create",
        "macos_calendar_create",
        "macos_reminders_create",
        "macos_mail_draft",
        "sheet_transform",
        "pdf_ops",
        "doc_generate",
    }
)
_BROWSER_MUTATING_ACTIONS = frozenset({"click", "fill", "select", "press"})


def has_side_effect_step(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> bool:
    if tool_name in _SIDE_EFFECT_TOOL_NAMES:
        return True
    if tool_name == "browser_act":
        action = str((arguments or {}).get("action") or "")
        return action in _BROWSER_MUTATING_ACTIONS
    return False


def build_result_refs(
    task_id: str,
    artifact_path: str,
    trace_steps: list,
) -> List[str]:
    refs = [result_ref(task_id, "report"), artifact_ref(task_id, artifact_path)]
    seen_steps: set[int] = set()
    for trace_step in trace_steps[-10:]:
        step_no = int(getattr(trace_step, "step", 0) or 0)
        if step_no <= 0 or step_no in seen_steps:
            continue
        seen_steps.add(step_no)
        refs.append(result_ref(task_id, f"step_{step_no}"))
    return refs


def build_watchdog_abort_report(error_message: str, trace_steps: list) -> str:
    lines = [
        "任务被 Watchdog 中止，已保存中止前的执行现场。",
        f"原因: {error_message or '无解循环'}",
        "",
        "最近步骤:",
    ]
    for step in trace_steps[-8:]:
        lines.append(
            f"- step {step.step}: {step.tool_name} -> {step.status}: {step.summary[:120]}"
        )
    return "\n".join(lines)
