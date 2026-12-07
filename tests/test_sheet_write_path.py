from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.sheet.store import (
    SheetNotFoundError,
    SheetRevisionConflict,
    SheetStore,
    SheetStoreError,
)


def _raw() -> dict:
    return {
        "schema_version": 1,
        "title": "项目跟踪",
        "schema": {
            "columns": [
                {"column_id": "name", "name": "名称", "type": "text"},
                {"column_id": "amount", "name": "金额", "type": "currency"},
            ]
        },
        "views": [{"view_id": "all", "name": "全部", "type": "table"}],
        "rows": [
            {"row_id": "r1", "name": "甲", "amount": "1200.50"},
            {"row_id": "r2", "name": "乙", "amount": "800"},
        ],
    }


def test_save_table_creates_and_enforces_revision_conflict(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = store.save_table("projects.qtable.json", _raw(), base_revision="")
    assert table.title == "项目跟踪"
    assert len(table.revision) == 12
    assert store.read_table("projects.qtable.json").revision == table.revision

    with pytest.raises(SheetRevisionConflict) as exc:
        store.save_table(
            "projects.qtable.json",
            _raw(),
            base_revision="stale0000000",
        )
    assert exc.value.current_revision == table.revision

    updated = store.save_table(
        "projects.qtable.json",
        {**_raw(), "title": "项目跟踪 v2"},
        base_revision=table.revision,
    )
    assert updated.title == "项目跟踪 v2"
    snapshots = list((tmp_path / "sheets" / ".snapshots" / "projects").glob("*.qtable.json"))
    assert len(snapshots) == 1
    assert snapshots[0].read_text(encoding="utf-8").find("项目跟踪") >= 0


def test_apply_ops_is_in_memory_and_save_persists(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = store.save_table("projects.qtable.json", _raw(), base_revision="")

    new_raw, summaries = store.apply_ops(
        "projects.qtable.json",
        [
            {
                "op": "add_column",
                "column": {"column_id": "status", "name": "状态", "type": "select"},
            },
            {
                "op": "update_cells",
                "cells": [{"row_id": "r1", "column_id": "status", "value": "进行中"}],
            },
            {
                "op": "insert_rows",
                "rows": [{"row_id": "r3", "name": "丙", "amount": "1500"}],
            },
            {"op": "delete_rows", "row_ids": ["r2"]},
            {
                "op": "set_view",
                "view": {"view_id": "active", "name": "进行中", "type": "table"},
            },
        ],
        base_revision=table.revision,
    )
    assert len(summaries) == 5
    assert new_raw["rows"][0]["status"] == "进行中"
    assert [row["row_id"] for row in new_raw["rows"]] == ["r1", "r3"]
    assert len(new_raw["schema"]["columns"]) == 3
    assert new_raw["views"][-1]["view_id"] == "active"
    # apply_ops must not mutate disk
    assert store.read_table("projects.qtable.json").row_count == 2

    saved = store.save_table(
        "projects.qtable.json",
        new_raw,
        base_revision=table.revision,
    )
    assert saved.row_count == 2
    assert len(saved.columns) == 3
    assert saved.revision == new_raw["revision"]


def test_apply_ops_rejects_unknown_ids_and_ops(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = store.save_table("projects.qtable.json", _raw(), base_revision="")

    with pytest.raises(SheetStoreError):
        store.apply_ops(
            "projects.qtable.json",
            [{"op": "update_cells", "cells": [{"row_id": "nope", "column_id": "name", "value": "x"}]}],
            base_revision=table.revision,
        )
    with pytest.raises(SheetStoreError):
        store.apply_ops(
            "projects.qtable.json",
            [{"op": "drop_table"}],
            base_revision=table.revision,
        )
    with pytest.raises(SheetRevisionConflict):
        store.apply_ops(
            "projects.qtable.json",
            [{"op": "delete_rows", "row_ids": ["r1"]}],
            base_revision="stale0000000",
        )


def test_set_and_delete_view_ops_persist(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = store.save_table("projects.qtable.json", _raw(), base_revision="")

    new_raw, summaries = store.apply_ops(
        "projects.qtable.json",
        [
            {
                "op": "set_view",
                "view": {
                    "view_id": "board",
                    "name": "看板",
                    "type": "kanban",
                    "group_by": "name",
                },
            }
        ],
        base_revision=table.revision,
    )
    assert "设置视图 board" in summaries
    saved = store.save_table(
        "projects.qtable.json",
        new_raw,
        base_revision=table.revision,
    )
    assert next(
        view for view in saved.views if view["view_id"] == "board"
    )["type"] == "kanban"

    new_raw, summaries = store.apply_ops(
        "projects.qtable.json",
        [{"op": "delete_view", "view_id": "board"}],
        base_revision=saved.revision,
    )
    assert "删除视图 board" in summaries
    saved = store.save_table(
        "projects.qtable.json",
        new_raw,
        base_revision=saved.revision,
    )
    assert all(view["view_id"] != "board" for view in saved.views)

    with pytest.raises(SheetStoreError):
        store.apply_ops(
            "projects.qtable.json",
            [{"op": "delete_view", "view_id": "missing"}],
            base_revision=saved.revision,
        )


def test_create_and_delete_table(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    created = store.create_empty_table("项目 台账")
    assert created.path == "项目-台账.qtable.json"
    assert created.title == "项目 台账"
    assert len(created.columns) == 1
    assert created.row_count == 0

    second = store.create_empty_table("项目 台账")
    assert second.path == "项目-台账-2.qtable.json"

    trashed = store.delete_table(created.path)
    assert trashed.startswith(".trash/")
    assert (tmp_path / "sheets" / trashed).is_file()
    with pytest.raises(SheetNotFoundError):
        store.read_table(created.path)
    assert all(item["path"] != created.path for item in store.list_tables())


def test_set_title_op_renames_table(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    created = store.create_empty_table("")
    assert created.title == "未命名表格"

    updated_raw, summaries = store.apply_ops(
        created.path,
        [{"op": "set_title", "title": "Q4 渠道投放台账"}],
        base_revision=created.revision,
    )
    saved = store.save_table(created.path, updated_raw, base_revision=created.revision)
    assert saved.title == "Q4 渠道投放台账"
    assert any("Q4 渠道投放台账" in s for s in summaries)

    with pytest.raises(SheetStoreError):
        store.apply_ops(
            created.path,
            [{"op": "set_title", "title": "   "}],
            base_revision=saved.revision,
        )


def test_add_column_auto_id_and_delete_last_column_guard(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    created = store.create_empty_table("列边界测试")
    assert len(created.columns) == 1

    # Deleting the only column must be rejected
    with pytest.raises(SheetStoreError, match="至少保留一列"):
        store.apply_ops(
            created.path,
            [{"op": "delete_column", "column_id": created.columns[0]["column_id"]}],
            base_revision=created.revision,
        )

    # Adding a column without column_id auto-generates c_N
    added_raw, _ = store.apply_ops(
        created.path,
        [{"op": "add_column", "column": {"name": "预算", "type": "currency"}}],
        base_revision=created.revision,
    )
    saved = store.save_table(created.path, added_raw, base_revision=created.revision)
    assert len(saved.columns) == 2
    new_col = saved.columns[1]
    assert new_col["column_id"].startswith("c_")
    assert new_col["name"] == "预算"

    # Now deleting the added column succeeds while 1 column remains
    removed_raw, _ = store.apply_ops(
        created.path,
        [{"op": "delete_column", "column_id": new_col["column_id"]}],
        base_revision=saved.revision,
    )
    saved2 = store.save_table(created.path, removed_raw, base_revision=saved.revision)
    assert len(saved2.columns) == 1


def test_insert_rows_preserves_client_row_id_for_undo(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    created = store.create_empty_table("撤销插入测试")
    inserted_raw, _ = store.apply_ops(
        created.path,
        [{"op": "insert_rows", "rows": [{"row_id": "row_custom_1", "name": "首行"}]}],
        base_revision=created.revision,
    )
    saved = store.save_table(created.path, inserted_raw, base_revision=created.revision)
    assert [row["row_id"] for row in saved.rows] == ["row_custom_1"]

    undone_raw, _ = store.apply_ops(
        created.path,
        [{"op": "delete_rows", "row_ids": ["row_custom_1"]}],
        base_revision=saved.revision,
    )
    saved2 = store.save_table(created.path, undone_raw, base_revision=saved.revision)
    assert saved2.rows == []
