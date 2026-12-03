from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest

from brain.sheet.store import SheetStore, SheetStoreError


def _suppliers() -> dict:
    return {
        "schema_version": 1,
        "title": "供应商",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "amount", "name": "预算", "type": "currency"},
            ]
        },
        "views": [],
        "rows": [
            {"row_id": "sup1", "name": "星辰传媒", "amount": "1000"},
            {"row_id": "sup2", "name": "极客映像", "amount": "500"},
        ],
    }


def _channels() -> dict:
    return {
        "schema_version": 1,
        "title": "渠道",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "渠道", "type": "text"},
                {
                    "column_id": "supplier",
                    "name": "供应商",
                    "type": "relation",
                    "relation": {
                        "table_path": "suppliers.qtable.json",
                        "display_column": "name",
                    },
                },
                {
                    "column_id": "supplier_name",
                    "name": "供应商名",
                    "type": "lookup",
                    "lookup": {
                        "relation_column": "supplier",
                        "target_column": "name",
                    },
                },
                {
                    "column_id": "supplier_budget",
                    "name": "供应商预算",
                    "type": "rollup",
                    "rollup": {
                        "relation_column": "supplier",
                        "target_column": "amount",
                        "aggregate": "sum",
                    },
                },
                {
                    "column_id": "label",
                    "name": "标签",
                    "type": "formula",
                    "formula": '{supplier_name} + " · " + {supplier_budget}',
                },
            ]
        },
        "views": [],
        "rows": [
            {"row_id": "r1", "name": "搜索", "supplier": "sup1"},
            {"row_id": "r2", "name": "知乎", "supplier": "sup2"},
            {"row_id": "r3", "name": "双供应商", "supplier": ["sup1", "sup2"]},
        ],
    }


def _store(tmp_path: Path) -> SheetStore:
    store = SheetStore(tmp_path / "sheets")
    store.save_table("suppliers.qtable.json", _suppliers(), base_revision="")
    store.save_table("channels.qtable.json", _channels(), base_revision="")
    return store


def test_relation_targets_lookup_and_rollup(tmp_path: Path) -> None:
    store = _store(tmp_path)
    table = store.read_table("channels.qtable.json")
    assert table.relation_targets["supplier"] == [
        {"row_id": "sup1", "display": "星辰传媒"},
        {"row_id": "sup2", "display": "极客映像"},
    ]
    assert table.rows[0]["supplier_name"] == "星辰传媒"
    assert table.rows[0]["supplier_budget"] == 1000
    assert table.rows[1]["supplier_budget"] == 500
    assert table.rows[2]["supplier_name"] == "星辰传媒、极客映像"
    assert table.rows[2]["supplier_budget"] == 1500
    assert table.rows[0]["label"] == "星辰传媒 · 1000"
    exported = list(
        csv.reader(
            io.StringIO(store.export_csv("channels.qtable.json").decode("utf-8-sig"))
        )
    )
    assert exported[1][1] == "星辰传媒"
    assert exported[1][2] == "星辰传媒"


def test_derived_relation_values_are_not_persisted(tmp_path: Path) -> None:
    store = _store(tmp_path)
    raw = json.loads(
        (tmp_path / "sheets" / "channels.qtable.json").read_text(encoding="utf-8")
    )
    first = raw["rows"][0]
    assert "supplier" in first
    assert "supplier_name" not in first
    assert "supplier_budget" not in first
    assert "label" not in first


def test_relation_writes_are_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    table = store.read_table("channels.qtable.json")
    for column_id in ("supplier_name", "supplier_budget", "label"):
        with pytest.raises(SheetStoreError):
            store.apply_ops(
                "channels.qtable.json",
                [
                    {
                        "op": "update_cells",
                        "cells": [{"row_id": "r1", "column_id": column_id, "value": "x"}],
                    }
                ],
                base_revision=table.revision,
            )


def test_missing_target_table_degrades_to_empty(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    raw = _channels()
    raw["schema"]["columns"][1]["relation"]["table_path"] = "missing.qtable.json"
    table = store.save_table("channels.qtable.json", raw, base_revision="")
    assert table.relation_targets["supplier"] == []
    assert table.rows[0]["supplier_name"] == ""
    assert table.rows[0]["supplier_budget"] is None


def test_relation_cycle_does_not_recurse(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    first = store.save_table("suppliers.qtable.json", _suppliers(), base_revision="")
    suppliers = _suppliers()
    suppliers["schema"]["columns"].append(
        {
            "column_id": "channel",
            "name": "渠道",
            "type": "relation",
            "relation": {"table_path": "channels.qtable.json", "display_column": "name"},
        }
    )
    store.save_table(
        "suppliers.qtable.json",
        suppliers,
        base_revision=first.revision,
    )
    store.save_table("channels.qtable.json", _channels(), base_revision="")
    table = store.read_table("channels.qtable.json")
    assert table.rows[0]["supplier_name"] == "星辰传媒"
