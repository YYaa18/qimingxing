from __future__ import annotations

import io
from pathlib import Path

import pytest

from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.sheet.indexer import SheetIndexer
from brain.sheet.store import SheetStore, SheetStoreError


def test_csv_import_export_round_trip(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = store.import_csv(
        "名称,金额,已完成,截止日期\n甲,1200.50,true,2026-12-01\n乙,800,false,2026-12-02\n",
        title="项目跟踪",
    )
    assert table.path == "项目跟踪.qtable.json"
    assert table.row_count == 2
    assert [column["type"] for column in table.columns] == [
        "text",
        "number",
        "checkbox",
        "date",
    ]

    csv_bytes = store.export_csv(table.path)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    text = csv_bytes.decode("utf-8-sig")
    assert "名称,金额,已完成,截止日期" in text
    assert "甲,1200.50,true,2026-12-01" in text


def test_xlsx_import_export_round_trip(tmp_path: Path) -> None:
    from openpyxl import Workbook, load_workbook

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Q4"
    worksheet.append(["渠道", "消耗"])
    worksheet.append(["小红书", 48200])
    worksheet.append(["Newsletter", 15200])
    source = io.BytesIO()
    workbook.save(source)

    store = SheetStore(tmp_path / "sheets")
    table = store.import_xlsx(source.getvalue(), title="渠道台账", sheet_name="Q4")
    assert table.row_count == 2

    exported = store.export_xlsx(table.path)
    loaded = load_workbook(io.BytesIO(exported), read_only=True, data_only=True)
    sheet = loaded.active
    values = [[cell for cell in row] for row in sheet.iter_rows(values_only=True)]
    assert values[0] == ["渠道", "消耗"]
    assert values[1] == ["小红书", 48200]


def test_import_rejects_empty_and_collisions_are_unique(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    with pytest.raises(SheetStoreError):
        store.import_csv("", title="空表")
    first = store.import_csv("A,B\n1,2\n", title="同名")
    second = store.import_csv("A,B\n3,4\n", title="同名")
    assert first.path == "同名.qtable.json"
    assert second.path == "同名-2.qtable.json"


@pytest.mark.asyncio
async def test_sheet_index_and_wikilinks(tmp_path: Path) -> None:
    store = SheetStore(tmp_path / "sheets")
    table = store.save_table(
        "projects.qtable.json",
        {
            "schema_version": 1,
            "title": "项目跟踪",
            "schema": {
                "columns": [
                    {"column_id": "name", "name": "名称", "type": "text"},
                    {"column_id": "doc", "name": "关联", "type": "wikilink"},
                ]
            },
            "rows": [
                {
                    "row_id": "r1",
                    "name": "星河计划",
                    "doc": "[[topics/arch.md]]",
                }
            ],
        },
        base_revision="",
    )
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    await backend.initialize()
    await SheetIndexer.index_table(backend, table)

    hits = await backend.search_sheets("星河")
    assert any(path == table.path for path, _ in hits)
    links = await backend.sheet_links_for(table.path, direction="out")
    assert any(link["dst_path"] == "topics/arch.md" for link in links)

    # A wiki reindex must not wipe Smart Table links.
    await backend.clear_wiki_index()
    assert any(
        link["dst_path"] == "topics/arch.md"
        for link in await backend.sheet_links_for(table.path, direction="out")
    )

    await backend.delete_sheet_index(table.path)
    assert await backend.search_sheets("星河") == []
    assert await backend.sheet_links_for(table.path, direction="out") == []
