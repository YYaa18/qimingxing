from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from brain.sheet.analytics import aggregate_table, validate_and_ground_presentation
from brain.sheet.assist import build_sheet_assist_context
from brain.wiki.inline_assist import _extract_sheet_presentation


def _make_table(rows, columns, *, path="demo.qtable.json", title="演示表", revision="r1"):
    return SimpleNamespace(
        path=path,
        title=title,
        revision=revision,
        columns=columns,
        rows=rows,
        views=[{"view_id": "all", "name": "全部", "type": "table"}],
    )


def test_e4_1_explicit_selection_8_rows_not_truncated_and_conflict_noted() -> None:
    cols = [
        {"column_id": "name", "name": "项目", "type": "text"},
        {"column_id": "status", "name": "状态", "type": "select"},
        {"column_id": "amount", "name": "金额", "type": "currency"},
    ]
    rows = [
        {"row_id": f"r{i}", "name": f"项目{i}", "status": "已完成" if i <= 4 else "进行中", "amount": 1000 * i}
        for i in range(1, 11)
    ]
    table = _make_table(rows, cols)
    selected_ids = [f"r{i}" for i in range(1, 9)]  # 8 rows
    ctx_text, _ = build_sheet_assist_context(
        table,
        selection={"row_ids": selected_ids, "column_ids": ["name", "status", "amount"]},
        active_view="all",
        client_revision="r1",
        data_scope={
            "filters": [{"column": "状态", "op": "eq", "value": "已完成"}],
            "search": "",
            "has_unsaved_edits": True,
        },
        request_id="req-e4-1",
    )
    json_part = ctx_text.split("\n", 1)[1]
    payload = json.loads(json_part)
    assert len(payload["selection"]["row_ids"]) == 8
    assert len(payload["sample_rows"]) == 8
    scope = payload["data_scope"]
    assert scope["request_id"] == "req-e4-1"
    assert scope["mode"] == "selection"
    assert scope["filtered_rows"] == 4
    assert scope["selected_rows"] == 8
    assert scope["selection_in_filter_count"] == 4
    assert "scope_conflict_note" in scope
    assert "unsaved_edits_note" in scope


def test_e4_2_600_rows_full_aggregation_and_filtered_shares() -> None:
    cols = [
        {"column_id": "rec", "name": "记录号", "type": "number"},
        {"column_id": "cat", "name": "类别", "type": "select"},
    ]
    rows_ab = [
        {"row_id": f"a{i}", "rec": i, "cat": "A"} for i in range(1, 301)
    ] + [
        {"row_id": f"b{i}", "rec": 300 + i, "cat": "B"} for i in range(1, 301)
    ]
    table = _make_table(rows_ab, cols)

    full_res = aggregate_table(table, group_by="类别")
    assert full_res["matched_rows"] == 600
    by_group = {g["group"]: g for g in full_res["groups"]}
    assert by_group["A"]["count"] == 300 and by_group["A"]["count_percent"] == "50%"
    assert by_group["B"]["count"] == 300 and by_group["B"]["count_percent"] == "50%"

    # Filter rec > 200 -> A=100, B=300 -> 25% / 75%
    filtered_res = aggregate_table(
        table,
        filters=[{"column": "记录号", "op": "gt", "value": 200}],
        group_by="类别",
    )
    assert filtered_res["matched_rows"] == 400
    fg = {g["group"]: g for g in filtered_res["groups"]}
    assert fg["A"]["count"] == 100 and fg["A"]["count_percent"] == "25%"
    assert fg["B"]["count"] == 300 and fg["B"]["count_percent"] == "75%"


def test_e4_2_t07_filtered_vs_all_denominator_and_t10_zero_denom_and_missing() -> None:
    # T07: 官网改版 12000 (已完成), 内部工具 5000 (已完成), 数据看板 8000 (进行中)
    cols = [
        {"column_id": "name", "name": "项目", "type": "text"},
        {"column_id": "status", "name": "状态", "type": "select"},
        {"column_id": "amount", "name": "金额", "type": "currency"},
    ]
    rows = [
        {"row_id": "a", "name": "官网改版", "status": "已完成", "amount": 12000},
        {"row_id": "b", "name": "数据看板", "status": "进行中", "amount": 8000},
        {"row_id": "c", "name": "内部工具", "status": "已完成", "amount": 5000},
    ]
    table = _make_table(rows, cols)

    in_filter = aggregate_table(
        table,
        filters=[{"column": "状态", "op": "eq", "value": "已完成"}],
        group_by="项目",
        metric_column="金额",
        denominator_scope="filtered",
    )
    assert in_filter["metric_summary"]["sum"] == 17000
    g_map = {g["group"]: g for g in in_filter["groups"]}
    assert g_map["官网改版"]["sum_percent"] == "70.6%"

    vs_all = aggregate_table(
        table,
        filters=[{"column": "状态", "op": "eq", "value": "已完成"}],
        metric_column="金额",
        denominator_scope="all",
    )
    sum_fact = next(f for f in vs_all["facts"] if f["id"] == "scope_sum")
    assert sum_fact["numerator"] == 17000
    assert sum_fact["denominator"] == 25000
    assert sum_fact["percent"] == "68%"

    # T10: Net zero (0.10 + 0.20 - 0.30 = 0.00), 1 missing value, and "合计咨询" preserved
    anom_rows = [
        {"row_id": "m1", "name": "合计咨询", "status": "明细", "amount": 0.10},
        {"row_id": "m2", "name": "差旅", "status": "明细", "amount": 0.20},
        {"row_id": "m3", "name": "退款冲销", "status": "明细", "amount": -0.30},
        {"row_id": "m4", "name": "待报价项", "status": "明细", "amount": ""},
    ]
    anom_table = _make_table(anom_rows, cols)
    anom_res = aggregate_table(
        anom_table,
        filters=[{"column": "状态", "op": "eq", "value": "明细"}],
        group_by="项目",
        metric_column="金额",
    )
    assert anom_res["matched_rows"] == 4
    assert anom_res["metric_summary"]["known_count"] == 3
    assert anom_res["metric_summary"]["missing_count"] == 1
    assert anom_res["metric_summary"]["sum"] == 0.0
    assert anom_res["zero_denominator"] is True
    for g in anom_res["groups"]:
        assert g["sum_percent"] is None


def test_e4_2_t11_period_growth_and_15_groups_overflow() -> None:
    cols = [
        {"column_id": "region", "name": "区域", "type": "select"},
        {"column_id": "month", "name": "月份", "type": "text"},
        {"column_id": "amount", "name": "回款金额", "type": "currency"},
    ]
    rows = [
        {"row_id": "e10", "region": "华东", "month": "2026-10", "amount": 100},
        {"row_id": "e11", "region": "华东", "month": "2026-11", "amount": 120},
        {"row_id": "e12", "region": "华东", "month": "2026-12", "amount": 126},
        {"row_id": "w12", "region": "华西", "month": "2026-12", "amount": 999},
    ]
    table = _make_table(rows, cols)
    res = aggregate_table(
        table,
        filters=[{"column": "区域", "op": "eq", "value": "华东"}],
        metric_column="回款金额",
        period_column="月份",
    )
    periods = res["periods"]
    assert len(periods) == 3
    assert periods[1]["growth_percent"] == "20%"
    assert periods[2]["growth_percent"] == "5%"
    assert periods[2]["growth_pp_delta"] == -15.0

    # 15 groups with top_n=10 -> 10 + "其他" covering all 15
    g_cols = [{"column_id": "g", "name": "分组", "type": "text"}]
    g_rows = [{"row_id": f"g{i}", "g": f"组{i:02d}"} for i in range(1, 16)]
    g_res = aggregate_table(_make_table(g_rows, g_cols), group_by="分组", top_n=10)
    assert g_res["distinct_count"] == 15
    assert len(g_res["groups"]) == 11
    assert g_res["groups"][-1]["group"] == "其他"
    assert g_res["groups"][-1]["count"] == 5
    assert sum(g["count"] for g in g_res["groups"]) == 15


def test_e4_3_presentation_validation_grounding_and_legacy_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = {
        "scope_ref": "completed",
        "scope_label": "已完成项目（2 条）",
        "facts": [
            {"id": "share", "metric": "amount_share", "row_ids": ["a"], "numerator": 12000, "denominator": 17000, "percent": "70.6%"}
        ],
        "blocks": [
            {"kind": "sentence", "template": "官网改版约占 {share.percent}。<script>alert(1)</script>"},
            {"kind": "unknown_widget", "fallback": "静态降级文本"},
            {"kind": "source", "fact_ref": "share"},
        ],
    }
    validated = validate_and_ground_presentation(raw, request_id="r-1", revision="rev-1")
    assert validated is not None
    assert validated["schema_version"] == 1
    assert "70.6%" in validated["blocks"][0]["text"]
    assert "<script>" not in validated["blocks"][0]["text"]
    assert validated["blocks"][1]["kind"] == "sentence"
    assert validated["blocks"][1]["text"] == "静态降级文本"
    assert validated["blocks"][2]["fact"]["row_ids"] == ["a"]

    raw_text = f"这是正文摘要。\n\n<<<SHEET_PRESENTATION>>>\n{json.dumps(raw, ensure_ascii=False)}\n<<<END_SHEET_PRESENTATION>>>"
    monkeypatch.setenv("QMX_E_SHEET_PRESENTATION", "autonomous")
    clean, pres = _extract_sheet_presentation(raw_text, surface_kind="sheet", request_id="r-1", revision="rev-1")
    assert clean == "这是正文摘要。"
    assert pres is not None and len(pres["blocks"]) == 3

    monkeypatch.setenv("QMX_E_SHEET_PRESENTATION", "legacy")
    clean_legacy, pres_legacy = _extract_sheet_presentation(raw_text, surface_kind="sheet", request_id="r-1", revision="rev-1")
    assert clean_legacy == "这是正文摘要。"
    assert pres_legacy is None


def test_e4_r1_row_ids_scope_chinese_months_forged_facts_and_aliases() -> None:
    # E4.1: data_scope.row_ids=["r1"] must filter to 1 row, not full 3-row table
    cols = [
        {"column_id": "name", "name": "项目", "type": "text"},
        {"column_id": "amount", "name": "金额", "type": "currency"},
    ]
    rows = [
        {"row_id": "r1", "name": "A", "amount": 100},
        {"row_id": "r2", "name": "B", "amount": 200},
        {"row_id": "r3", "name": "C", "amount": 300},
    ]
    ctx_text, _ = build_sheet_assist_context(
        _make_table(rows, cols),
        data_scope={"row_ids": ["r1"]},
        request_id="req-row-ids",
    )
    payload = json.loads(ctx_text.split("\n", 1)[1])
    assert payload["data_scope"]["mode"] == "filtered"
    assert payload["data_scope"]["filtered_rows"] == 1
    assert len(payload["sample_rows"]) == 1 and payload["sample_rows"][0]["row_id"] == "r1"

    # E4.2: Chinese months 8月, 9月, 10月 sort chronologically (never 10月 before 8月)
    p_cols = [
        {"column_id": "m", "name": "月份", "type": "text"},
        {"column_id": "v", "name": "金额", "type": "currency"},
    ]
    p_rows = [
        {"row_id": "p10", "m": "10月", "v": 150},
        {"row_id": "p8", "m": "8月", "v": 100},
        {"row_id": "p9", "m": "9月", "v": 120},
    ]
    p_res = aggregate_table(_make_table(p_rows, p_cols), metric_column="金额", period_column="月份")
    assert [p["period"] for p in p_res["periods"]] == ["8月", "9月", "10月"]
    assert p_res["periods"][0]["growth_percent"] is None
    assert p_res["periods"][1]["growth_percent"] == "20%"
    assert p_res["periods"][2]["growth_percent"] == "25%"

    # E4.3 + E4.4: Server-authoritative revision & verified_facts block forged model numbers;
    # bar_chart.data and table.columns normalize cleanly.
    forged = {
        "revision": "stale_old_rev",
        "scope_label": "01-项目 · revision 1d89d39a29c3",
        "facts": [{"id": "fake", "value": 999999}],
        "blocks": [
            {"kind": "sentence", "template": "总额 {fake.value}，实测 {scope_sum.value}"},
            {"kind": "bar_chart", "title": "构成", "data": [{"name": "官网", "amount": 12000}]},
            {"kind": "table", "title": "明细", "columns": ["项目", "金额"], "rows": [{"项目": "官网", "金额": 12000}]},
        ],
    }
    validated = validate_and_ground_presentation(
        forged,
        request_id="req-real",
        revision="rev-real",
        verified_facts=[{"id": "scope_sum", "value": 25000}],
    )
    assert validated is not None
    assert validated["revision"] == "rev-real"
    assert "revision" not in validated["scope_label"].lower()
    assert "999999" not in validated["blocks"][0]["text"]
    assert "25000" in validated["blocks"][0]["text"]
    assert validated["blocks"][1]["items"][0]["label"] == "官网"
    assert validated["blocks"][1]["items"][0]["value"] == 12000
    assert validated["blocks"][2]["headers"] == ["项目", "金额"]
    assert validated["blocks"][2]["rows"] == [["官网", 12000]]


@pytest.mark.asyncio
async def test_e3_3_forbid_background_handoff_blocks_explicit_task_dispatch() -> None:
    from brain.config import AppConfig
    from brain.tools.base import ToolExecutionContext
    from brain.tools.orchestration_tools import TaskDispatchTool

    submitted = False

    class _FakeRunner:
        async def submit(self, **kwargs):
            nonlocal submitted
            submitted = True
            return SimpleNamespace(task_id="t_bad")

    ctx = ToolExecutionContext(
        turn_id="t1",
        session_id="s1",
        config=AppConfig(),
        task_runner=_FakeRunner(),
        forbid_background_handoff=True,
    )
    res = await TaskDispatchTool().execute({"goal": "整理华东周报"}, ctx)
    assert res.ok is False
    assert res.status == "blocked"
    assert submitted is False


def test_a4_task_payload_handles_completed_failed_and_waiting_tasks() -> None:
    from brain.app.routes.tasks import _task_payload

    for status, cp in (
        ("completed", {"verification": {"status": "passed", "issues": []}}),
        ("failed", {"verification": {"status": "failed", "issues": ["缺少来源"]}, "watchdog": {"block_reason": "超时"}}),
        ("waiting_approval", {"pending_approval": {"summary": "确认写入"}}),
    ):
        rec = SimpleNamespace(
            task_id=f"task_{status}",
            title=f"任务 {status}",
            status=status,
            checkpoint=cp,
            progress_pct=50,
            current_step="处理中",
            result_summary="",
            artifact_path="",
            bundle_path="",
            result_files=[],
            error_message="",
            created_at=1.0,
            started_at=1.0,
            finished_at=2.0,
        )
        out = _task_payload(rec)
        assert out["task_id"] == f"task_{status}"
        assert out["status"] == status
