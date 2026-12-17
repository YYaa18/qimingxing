from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from brain.sheet.analytics import aggregate_table, validate_and_ground_presentation
from brain.sheet.assist import build_sheet_assist_context

_QA_REPLAY_PATH = Path(
    "/Users/yangyang/.codex/visualizations/2026/12/16/01a27dd8-fce9-79c0-b857-42457f545a60/F1-F8/回放/replay.json"
)


def test_f1_1_model01_cells_table_and_model20_categories_series_bar() -> None:
    model_01_raw = {
        "schema_version": 1,
        "scope_label": "01-项目 · 全部 3 行",
        "blocks": [
            {
                "kind": "table",
                "title": "明细",
                "columns": ["项目", "金额", "占比", "负责人", "状态", "计划结束日期"],
                "rows": [
                    {"row_id": "r1", "cells": ["官网改版", 12000, "48%", "张三", "已完成", "2026-12-12"]},
                    {"row_id": "r2", "cells": ["数据看板", 8000, "32%", "李四", "进行中", "2026-12-28"]},
                    {"row_id": "r3", "cells": ["内容整理", 5000, "20%", "王五", "已完成", "2026-12-18"]},
                ],
            }
        ],
    }
    norm_01 = validate_and_ground_presentation(model_01_raw, request_id="m01", revision="r1")
    assert norm_01 is not None
    tbl = norm_01["blocks"][0]
    assert tbl["headers"] == ["项目", "金额", "占比", "负责人", "状态", "计划结束日期"]
    assert tbl["rows"][0] == ["官网改版", 12000, "48%", "张三", "已完成", "2026-12-12"]
    assert tbl["row_ids"] == ["r1", "r2", "r3"]

    model_20_raw = {
        "schema_version": 1,
        "scope_label": "03-分页 · 全部 600 行",
        "blocks": [
            {
                "kind": "bar_chart",
                "title": "各分组的行数",
                "categories": ["A", "B"],
                "series": [{"name": "行数", "values": [300, 300]}],
            }
        ],
    }
    norm_20 = validate_and_ground_presentation(model_20_raw, request_id="m20", revision="r2")
    assert norm_20 is not None
    bar = norm_20["blocks"][0]
    assert bar["items"] == [
        {"label": "A", "value": 300, "display_value": 300, "percent": None, "row_ids": None},
        {"label": "B", "value": 300, "display_value": 300, "percent": None, "row_ids": None},
    ]


def test_f1_2_empty_row_whitelist_is_zero_rows_and_invalid_filter_fails_closed() -> None:
    table = SimpleNamespace(
        path="demo.qtable.json",
        title="测试表",
        revision="r1",
        columns=[{"column_id": "name", "name": "项目", "type": "text"}],
        rows=[
            {"row_id": "r1", "name": "A"},
            {"row_id": "r2", "name": "B"},
        ],
        views=[],
    )
    # Explicit empty whitelist [] must yield 0 rows (never silently widen to full table)
    ctx_empty, _ = build_sheet_assist_context(table, data_scope={"row_ids": []}, request_id="req-0")
    payload_empty = json.loads(ctx_empty.split("\n", 1)[1])
    assert payload_empty["data_scope"]["mode"] == "filtered"
    assert payload_empty["data_scope"]["filtered_rows"] == 0
    assert payload_empty["sample_rows"] == []

    # Invalid filter column must fail closed (0 rows + filter_eval_error), not widen to full table
    ctx_bad, _ = build_sheet_assist_context(
        table,
        data_scope={"filters": [{"column": "不存在的列", "op": "eq", "value": "x"}]},
        request_id="req-bad",
    )
    payload_bad = json.loads(ctx_bad.split("\n", 1)[1])
    assert payload_bad["data_scope"]["filtered_rows"] == 0
    assert "filter_eval_error" in payload_bad["data_scope"]


def test_f1_3_foreign_row_ids_rejected_and_cross_year_periods_sorted() -> None:
    raw = {
        "blocks": [
            {"kind": "source", "row_ids": ["r1", "foreign_999"]},
            {"kind": "bar_chart", "items": [{"label": "官网", "value": 12000, "row_ids": ["r1", "other_table_1"]}]},
        ]
    }
    validated = validate_and_ground_presentation(
        raw,
        request_id="req-f13",
        revision="rev-1",
        valid_row_ids={"r1", "r2"},
    )
    assert validated is not None
    assert validated["blocks"][0]["row_ids"] == ["r1"]
    assert validated["blocks"][1]["items"][0]["row_ids"] == ["r1"]

    # Cross-year sorting: 2025年12月 -> 2026年1月 -> 2026年2月
    table = SimpleNamespace(
        path="p.qtable.json",
        title="跨年",
        revision="r1",
        columns=[
            {"column_id": "m", "name": "月份", "type": "text"},
            {"column_id": "v", "name": "金额", "type": "currency"},
        ],
        rows=[
            {"row_id": "r2", "m": "2026年1月", "v": 120},
            {"row_id": "r1", "m": "2025年12月", "v": 100},
            {"row_id": "r3", "m": "2026年2月", "v": 150},
        ],
    )
    res = aggregate_table(table, metric_column="金额", period_column="月份")
    assert [p["period"] for p in res["periods"]] == ["2025年12月", "2026年1月", "2026年2月"]


def test_f8_1_replay_pack_all_12_tables_and_10_bar_charts_have_real_values() -> None:
    if not _QA_REPLAY_PATH.is_file():
        return
    samples = json.loads(_QA_REPLAY_PATH.read_text(encoding="utf-8"))
    table_count = 0
    bar_count = 0
    for item in samples:
        cid = item.get("id") or ""
        pres = item.get("presentation")
        validated = validate_and_ground_presentation(
            pres,
            request_id=cid,
            revision=str((pres or {}).get("revision") or "r1"),
        )
        assert validated is not None, f"{cid} failed validation"
        for blk in validated["blocks"]:
            if blk["kind"] == "table":
                table_count += 1
                assert len(blk["headers"]) > 0, f"{cid} empty table headers"
                assert len(blk["rows"]) > 0, f"{cid} empty table rows"
                # Ensure no table is all dashes
                non_dash = [c for row in blk["rows"] for c in row if str(c).strip() not in ("", "—")]
                assert len(non_dash) > 0, f"{cid} table rendered all dashes"
            elif blk["kind"] == "bar_chart":
                bar_count += 1
                assert len(blk["items"]) > 0, f"{cid} empty bar_chart items"
                for it in blk["items"]:
                    assert it["label"] != "行数" or it["value"] is not None, f"{cid} bogus bar item"
                    assert it["value"] is not None, f"{cid} bar item missing numeric value"
    assert table_count == 12
    assert bar_count == 10
