from __future__ import annotations

from types import SimpleNamespace

from brain.task_runner import task_report_body
from brain.worker_stages.formatting import result_summary_preview


def test_result_summary_preview_stops_before_markdown_table() -> None:
    text = (
        "**结论：首选 X870E HERO。** 以下是完整推荐。\n\n"
        "> 核验时间：2026-12-21。\n\n"
        "## 一、显卡、M.2 与扩展槽\n\n"
        "| 主板 | 显卡槽 | M.2 |\n"
        "|---|---|---|\n"
        + "".join(f"| 主板{i} | x16 | Gen5 |\n" for i in range(20))
    )
    preview = result_summary_preview(text)
    assert "首选 X870E HERO" in preview
    assert "核验时间" in preview
    assert "|" not in preview
    assert "## 一、" not in preview
    assert preview.endswith("…")
    assert len(preview) <= 500


def test_result_summary_preview_avoids_partial_code_fence() -> None:
    text = "说明。\n\n```python\n" + "print('x')\n" * 80 + "```"
    preview = result_summary_preview(text, limit=120)
    assert "```" not in preview
    assert preview.endswith("…")


def test_task_report_body_strips_generated_header(tmp_path) -> None:
    report = tmp_path / "report.md"
    report.write_text(
        "# 标题\n\n"
        "- 任务 ID: `bg_1`\n"
        "- 原始指令: 做点事\n\n"
        "---\n\n"
        "**结论**：完整正文\n\n"
        "| A | B |\n|---|---|\n| 1 | 2 |\n",
        encoding="utf-8",
    )
    task = SimpleNamespace(
        result_files=[str(report)], artifact_path="", bundle_path=""
    )
    body = task_report_body(task)
    assert body.startswith("**结论**：完整正文")
    assert "任务 ID" not in body
    assert "| 1 | 2 |" in body
    assert (
        task_report_body(
            SimpleNamespace(result_files=[], artifact_path=str(report), bundle_path="")
        )
        == body
    )
    assert (
        task_report_body(
            SimpleNamespace(result_files=[], artifact_path="", bundle_path=str(tmp_path))
        )
        == body
    )
    assert (
        task_report_body(
            SimpleNamespace(result_files=[], artifact_path="", bundle_path="")
        )
        == ""
    )


def test_task_payload_includes_result_body(tmp_path) -> None:
    from brain.app.routes.tasks import _task_payload

    report = tmp_path / "report.md"
    report.write_text(
        "# 标题\n\n- 任务 ID: `bg_1`\n- 原始指令: 做点事\n\n---\n\n完整结论正文\n",
        encoding="utf-8",
    )
    rec = SimpleNamespace(
        task_id="bg_1",
        title="任务",
        status="completed",
        checkpoint={"verification": {"status": "passed", "issues": []}},
        watchdog_state={},
        progress_pct=100,
        current_step="任务已完成",
        result_summary="预览摘要",
        artifact_path=str(report),
        bundle_path=str(tmp_path),
        result_files=[str(report)],
        error_message="",
        created_at=1.0,
        started_at=1.0,
        finished_at=2.0,
    )
    payload = _task_payload(rec)
    assert payload["result_summary"] == "完整结论正文"
    assert payload["result_body"] == "完整结论正文"
