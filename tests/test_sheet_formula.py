from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.sheet.formula import FormulaError, evaluate_formula, evaluate_formulas
from brain.sheet.store import SheetStore, SheetStoreError


def _columns() -> list[dict]:
    return [
        {"column_id": "name", "name": "名称", "type": "text"},
        {"column_id": "amount", "name": "金额", "type": "currency"},
        {"column_id": "status", "name": "状态", "type": "text"},
        {
            "column_id": "tax",
            "name": "税额",
            "type": "formula",
            "formula": "ROUND({金额} * 0.13, 2)",
        },
        {
            "column_id": "rate",
            "name": "费率",
            "type": "formula",
            "formula": "{税额} / {金额}",
        },
        {
            "column_id": "label",
            "name": "标签",
            "type": "formula",
            "formula": 'IF({状态} == "已完成", "✓", "—")',
        },
    ]


def _row() -> dict:
    return {
        "row_id": "r1",
        "name": "项目甲",
        "amount": "1200",
        "status": "已完成",
        "tax": "stale",
    }


def test_formula_arithmetic_functions_and_column_references() -> None:
    columns = _columns()
    row = _row()
    assert evaluate_formula("{金额} * 0.13", row, columns) == 156
    assert evaluate_formula("ROUND({金额} / 3, 2)", row, columns) == 400
    assert evaluate_formula("SUM({金额}, 300)", row, columns) == 1500
    assert evaluate_formula("AVG({金额}, 800)", row, columns) == 1000
    assert evaluate_formula('IF({状态} == "已完成", "完成", "未完成")', row, columns) == "完成"
    assert evaluate_formula('CONCAT({name}, " · ", {金额})', row, columns) == "项目甲 · 1200"
    assert evaluate_formula("LEN({name})", row, columns) == 3
    assert evaluate_formula("CONTAINS({name}, '项目')", row, columns) is True


def test_formula_dependencies_and_error_values() -> None:
    columns = [
        {"column_id": "a", "name": "A", "type": "formula", "formula": "1 + 1"},
        {"column_id": "b", "name": "B", "type": "formula", "formula": "{a} + 1"},
        {"column_id": "bad", "name": "Bad", "type": "formula", "formula": "1 / 0"},
    ]
    rows = evaluate_formulas(columns, [{"row_id": "r1"}])
    assert rows[0]["a"] == 2
    assert rows[0]["b"] == 3
    assert rows[0]["bad"] == "#ERROR"


def test_empty_formula_column_drops_stale_values() -> None:
    columns = [{"column_id": "f", "name": "F", "type": "formula", "formula": ""}]
    rows = evaluate_formulas(columns, [{"row_id": "r1", "f": "stale"}])
    assert "f" not in rows[0]


def test_formula_rejects_unsafe_or_unknown_expressions() -> None:
    columns = _columns()
    row = _row()
    for expression in (
        "__import__('os').system('ls')",
        "open('secret')",
        'f"{1+1}"',
        "{不存在} + 1",
        "1 +",
    ):
        with pytest.raises(FormulaError):
            evaluate_formula(expression, row, columns)
    with pytest.raises(FormulaError):
        evaluate_formula("{金额} / 0", row, columns)


def test_store_computes_formulas_without_persisting_derived_values(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    raw = {
        "schema_version": 1,
        "title": "公式表",
        "schema": {"columns": _columns()},
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [_row()],
    }
    table = store.save_table("formulas.qtable.json", raw, base_revision="")
    computed = store.read_table("formulas.qtable.json")
    assert computed.rows[0]["tax"] == 156
    assert computed.rows[0]["rate"] == 0.13
    assert computed.rows[0]["label"] == "✓"
    assert computed.raw["rows"][0].get("tax") is None
    persisted = json.loads(
        (tmp_path / "sheets" / "formulas.qtable.json").read_text(encoding="utf-8")
    )
    assert "tax" not in persisted["rows"][0]

    csv_text = store.export_csv("formulas.qtable.json").decode("utf-8-sig")
    assert "156" in csv_text
    assert "0.13" in csv_text


def test_store_rejects_direct_writes_to_formula_cells(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    raw = {
        "schema_version": 1,
        "title": "公式表",
        "schema": {"columns": _columns()},
        "views": [],
        "rows": [_row()],
    }
    table = store.save_table("formulas.qtable.json", raw, base_revision="")
    with pytest.raises(SheetStoreError) as exc:
        store.apply_ops(
            "formulas.qtable.json",
            [
                {
                    "op": "update_cells",
                    "cells": [{"row_id": "r1", "column_id": "tax", "value": 999}],
                }
            ],
            base_revision=table.revision,
        )
    assert "公式列" in str(exc.value)
