from __future__ import annotations

from pathlib import Path

import pytest

from brain.sheet.store import SheetStore, SheetStoreError


def _raw() -> dict:
    return {
        "schema_version": 1,
        "title": "项目",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "amount", "name": "金额", "type": "currency"},
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [{"row_id": "r1", "name": "甲", "amount": "100"}],
    }


def _save(store: SheetStore, raw: dict, base_revision: str):
    return store.save_table("projects.qtable.json", raw, base_revision=base_revision)


def test_annotate_and_delete_annotation(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = _save(store, _raw(), "")
    raw, summaries = store.apply_ops(
        "projects.qtable.json",
        [
            {
                "op": "annotate_cells",
                "cells": [
                    {"row_id": "r1", "column_id": "name", "note": "重点客户"},
                    {"row_id": "r1", "column_id": "amount", "note": "待核对"},
                ],
            }
        ],
        base_revision=table.revision,
    )
    assert summaries == ["标注 2 个单元格"]
    table = _save(store, raw, table.revision)
    annotations = table.rows[0]["annotations"]
    assert [item["note"] for item in annotations] == ["重点客户", "待核对"]

    raw, summaries = store.apply_ops(
        "projects.qtable.json",
        [
            {
                "op": "delete_annotation",
                "row_id": "r1",
                "column_id": "name",
                "index": 0,
            }
        ],
        base_revision=table.revision,
    )
    assert summaries == ["删除 1 条批注"]
    table = _save(store, raw, table.revision)
    assert [item["note"] for item in table.rows[0]["annotations"]] == ["待核对"]

    raw, _ = store.apply_ops(
        "projects.qtable.json",
        [{"op": "delete_annotation", "row_id": "r1", "column_id": "amount"}],
        base_revision=table.revision,
    )
    table = _save(store, raw, table.revision)
    assert "annotations" not in table.rows[0]


def test_invalid_annotations_are_rejected(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = _save(store, _raw(), "")
    with pytest.raises(SheetStoreError):
        store.apply_ops(
            "projects.qtable.json",
            [
                {
                    "op": "annotate_cells",
                    "cells": [{"row_id": "r1", "column_id": "name", "note": ""}],
                }
            ],
            base_revision=table.revision,
        )
    with pytest.raises(SheetStoreError):
        store.apply_ops(
            "projects.qtable.json",
            [
                {
                    "op": "annotate_cells",
                    "cells": [{"row_id": "nope", "column_id": "name", "note": "x"}],
                }
            ],
            base_revision=table.revision,
        )
    with pytest.raises(SheetStoreError):
        store.apply_ops(
            "projects.qtable.json",
            [{"op": "delete_annotation", "row_id": "r1", "column_id": "name"}],
            base_revision=table.revision,
        )
