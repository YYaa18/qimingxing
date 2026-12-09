from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from brain.config import AppConfig, ProfileConfig, WebSearchToolConfig
from brain.llm.gateway import resolve_stream_timeout_policy
from brain.llm.models import parse_dsml_tool_calls, strip_leaked_tool_call_markup
from brain.tools.base import ToolExecutionContext
from brain.tools.web_search import WebFetchTool
from brain.worker_stages.formatting import (
    clean_result_narration,
    fallback_summary_from_deliverables,
    result_summary_preview,
)


def test_parse_xml_tool_calls_extracts_stepfun_function_blocks() -> None:
    raw = (
        "<tool_call>\n"
        "<function=doc_inspect>\n"
        "<parameter=path>\n"
        "/tmp/anomaly_summary.json\n"
        "</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    cleaned, calls = parse_dsml_tool_calls(raw)
    assert cleaned == ""
    assert len(calls) == 1
    assert calls[0].name == "doc_inspect"
    assert json.loads(calls[0].arguments_json) == {"path": "/tmp/anomaly_summary.json"}


def test_parse_xml_tool_calls_extracts_json_tool_call_block() -> None:
    raw = '先查一下。\n<tool_call>{"name": "web_search", "arguments": {"query": "GAIA benchmark"}}</tool_call>'
    cleaned, calls = parse_dsml_tool_calls(raw)
    assert cleaned == "先查一下。"
    assert len(calls) == 1
    assert calls[0].name == "web_search"
    assert json.loads(calls[0].arguments_json) == {"query": "GAIA benchmark"}


def test_clean_result_narration_and_preview_strip_truncated_xml_tool_call() -> None:
    truncated = (
        "已完成核心分析。\n\n"
        "<tool_call>\n<function=web_fetch>\n<parameter=url>\nhttps://example.com"
    )
    assert strip_leaked_tool_call_markup(truncated) == "已完成核心分析。"
    assert clean_result_narration(truncated) == "已完成核心分析。"
    assert "<tool_call>" not in result_summary_preview(truncated)


def test_fallback_summary_from_deliverables_uses_primary_markdown(tmp_path: Path) -> None:
    brief = tmp_path / "executive_brief.md"
    brief.write_text("# Q3 经营简报\n\n有效净收入 155,100 元。", encoding="utf-8")
    placeholder = clean_result_narration(
        "<tool_call><function=doc_inspect><parameter=path>/tmp/a.json</parameter></function></tool_call>"
    )
    recovered = fallback_summary_from_deliverables(placeholder, [str(brief)])
    assert "有效净收入 155,100 元" in recovered
    assert "<tool_call>" not in recovered


def test_slow_router_model_gets_extended_ttft_without_breaking_short_test_timeouts() -> None:
    slow_profile = ProfileConfig(
        name="slot_worker_main",
        label="Step Router",
        provider="openai_compatible",
        model="step-router-v1",
        timeout_seconds=30.0,
    )
    prod_policy = resolve_stream_timeout_policy(slow_profile, 30.0, has_fallback=True)
    assert prod_policy.ttft_timeout >= 60.0
    assert prod_policy.idle_timeout >= 45.0

    # Short unit-test timeout (<20s) must remain respected
    test_policy = resolve_stream_timeout_policy(slow_profile, 2.0, has_fallback=True)
    assert test_policy.ttft_timeout <= 2.0


@pytest.mark.asyncio
async def test_web_fetch_caches_501_provider_bypass_and_keeps_404_per_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_calls = 0

    class _UnimplementedProvider:
        async def fetch(self, url: str):
            nonlocal provider_calls
            provider_calls += 1
            req = httpx.Request("POST", "https://api.example.com/v1/tools/fetch")
            resp = httpx.Response(501, request=req)
            raise httpx.HTTPStatusError("501 Not Implemented", request=req, response=resp)

    direct_mock = AsyncMock(
        return_value=SimpleNamespace(title="Example", url="https://example.com", content="Hello world")
    )
    monkeypatch.setattr("brain.tools.web_search.direct_fetch", direct_mock)

    tool = WebFetchTool(WebSearchToolConfig(), provider=_UnimplementedProvider())
    ctx = SimpleNamespace(config=AppConfig())

    r1 = await tool.execute({"url": "https://example.com/1"}, ctx)
    r2 = await tool.execute({"url": "https://example.com/2"}, ctx)
    assert r1.ok and r2.ok
    assert provider_calls == 1
    assert direct_mock.await_count == 2


def test_verify_delivery_catches_backtick_paths_and_goal_required_outputs(tmp_path: Path) -> None:
    from brain.worker import WorkerMandate, verify_delivery
    from brain.worker_bundle import verify_rework_disk_change

    existing = tmp_path / "cost_model.xlsx"
    existing.write_bytes(b"placeholder")
    missing_md = tmp_path / "llm_pricing_audit.md"
    input_csv = tmp_path / "orders_q3.csv"
    input_csv.write_text("id,amount\n1,100\n", encoding="utf-8")

    mandate = WorkerMandate(writable_paths=[str(tmp_path)])

    # 1. Backtick-quoted missing path in summary must be caught
    ok_bt, issues_bt = verify_delivery(
        summary=f"| 定价审计报告 | `{missing_md}` | ✅ 已完成 |",
        artifact_paths=[],
        mandate=mandate,
    )
    assert not ok_bt
    assert any("llm_pricing_audit.md" in item for item in issues_bt)

    # 2. Missing output explicitly required in goal_prompt must be caught even if omitted from summary
    goal = (
        f"读取 `{input_csv}`，输出两份产物：\n"
        f"1. `{missing_md}`：定价审计报告\n"
        f"2. `{existing}`：成本模型\n"
    )
    ok_goal, issues_goal = verify_delivery(
        summary="已完成分析并生成工作簿。",
        artifact_paths=[],
        mandate=mandate,
        goal_prompt=goal,
    )
    assert not ok_goal
    assert any("llm_pricing_audit.md" in item for item in issues_goal)

    # 3. Rework turn that only lists unfixed problems without touching disk must fail
    pre_state = {str(existing.resolve()): (int(existing.stat().st_mtime_ns), int(existing.stat().st_size))}
    disk_ok, disk_msg = verify_rework_disk_change(
        pre_state,
        [str(existing)],
        "经核查，当前磁盘文件存在以下需修正的问题：问题 1 缺少对比表。",
    )
    assert not disk_ok
    assert "未实际调用写入工具" in disk_msg


def test_xlsx_verifier_and_eval_preview_display_uncached_formulas(tmp_path: Path) -> None:
    from openpyxl import Workbook

    from brain.eval_l2_runner import _artifact_preview
    from brain.eval_l2_runner import _check_xlsx as eval_check_xlsx
    from brain.worker_verifier import _check_xlsx as verifier_check_xlsx
    from brain.worker_verifier import _preview_file

    xlsx_path = tmp_path / "cost_model.xlsx"
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "原始定价"
    ws1.append(["模型", "输入单价"])
    ws1.append(["demo-flash", 0.5])
    ws2 = wb.create_sheet("月度成本测算")
    ws2.append(["=原始定价!A2", "=原始定价!B2*50"])
    wb.save(xlsx_path)

    # Pure-formula sheet without cached values must NOT be falsely flagged empty.
    assert verifier_check_xlsx(xlsx_path) == []
    assert eval_check_xlsx({"require_sheet": "月度成本测算"}, xlsx_path) == []

    critic_preview = _preview_file(xlsx_path)
    assert "公式数=2" in critic_preview
    assert "=原始定价!B2*50" in critic_preview

    eval_preview = _artifact_preview(tmp_path)
    assert "公式数=2" in eval_preview
    assert "=原始定价!B2*50" in eval_preview
