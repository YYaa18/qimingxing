from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.sheet.base_store import SheetRevisionConflict
from brain.sheet.workbook_layout import inspect_workbook_layout, read_workbook_range
from brain.sheet.workbook_store import WorkbookStore, a1_to_rc, parse_a1_range, rc_to_a1
from brain.sheet.xlsx_codec import (
    detect_xlsx_mode,
    export_workbook_to_xlsx,
    import_xlsx_to_workbook,
)
from brain.tools.base import ToolExecutionContext
from brain.tools.sheet.workbook_tools import (
    WorkbookInspectLayoutTool,
    WorkbookProposeEditsTool,
    WorkbookReadRangeTool,
)


class _DummyBackend:
    def __init__(self) -> None:
        self.proposals: dict[str, dict] = {}

    async def create_sheet_proposal(self, **kwargs):
        self.proposals[kwargs["proposal_id"]] = kwargs


def _make_ctx(tmp_path: Path, backend=None) -> ToolExecutionContext:
    cfg = SimpleNamespace(
        wiki=SimpleNamespace(root_dir=str(tmp_path)),
        redact_secrets=lambda text: text,
    )
    return ToolExecutionContext(
        turn_id="t_wb_1",
        session_id="s_wb_1",
        config=cfg,  # type: ignore[arg-type]
        memory_backend=backend,
    )


def test_a1_coordinate_roundtrip() -> None:
    assert a1_to_rc("A1") == (0, 0)
    assert a1_to_rc("C12") == (11, 2)
    assert a1_to_rc("AA2") == (1, 26)
    assert rc_to_a1(1, 26) == "AA2"
    sheet, r1, c1, r2, c2 = parse_a1_range("'总预算'!B2:E10")
    assert sheet == "总预算"
    assert (r1, c1, r2, c2) == (1, 1, 9, 4)


def test_workbook_store_ops_merges_and_conflict(tmp_path: Path) -> None:
    store = WorkbookStore(tmp_path / "sheets")
    doc = store.create_empty_workbook("Q1 部门预算")
    assert doc.path.endswith(".qsheet.json")
    assert doc.sheet_count == 1

    new_raw, summaries = store.apply_ops(
        doc.path,
        [
            {"op": "set_cells", "cells": [{"ref": "A1", "v": "2026 Q1 预算总表"}, {"ref": "B3", "v": 100}, {"ref": "C3", "v": 250}, {"ref": "D3", "f": "=SUM(B3:C3)"}]},
            {"op": "merge_cells", "range": "A1:D1"},
            {"op": "add_sheet", "name": "明细"},
        ],
        base_revision=doc.revision,
    )
    assert len(summaries) == 3
    saved = store.save_workbook(doc.path, new_raw, base_revision=doc.revision)
    assert saved.sheet_count == 2
    assert saved.total_merges == 1

    # Stale revision must fail with conflict
    with pytest.raises(SheetRevisionConflict):
        store.apply_ops(doc.path, [{"op": "add_sheet", "name": "冲突"}], base_revision=doc.revision)

    layout = inspect_workbook_layout(saved)
    assert layout["sheet_count"] == 2
    assert layout["sheets"][0]["title_banners"][0]["range"] == "A1:D1"
    assert layout["sheets"][0]["formula_count"] == 1

    rng = read_workbook_range(saved, "Sheet1!A1:D3")
    assert rng["merges"][0]["range"] == "A1:D1"
    assert rng["rows"][2]["cells"]["D"]["f"] == "=SUM(B3:C3)"


def test_xlsx_mode_detection_and_lossless_roundtrip(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")

    # Build a complex workbook with merged cells, formula, and 2 sheets
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "总预算"
    ws["A1"] = "2026 预算"
    ws.merge_cells("A1:D1")
    ws["A2"] = "部门"
    ws["B2"] = "人力"
    ws["C2"] = "采购"
    ws["D2"] = "合计"
    ws["A3"] = "研发部"
    ws["B3"] = 50000
    ws["C3"] = 20000
    ws["D3"] = "=SUM(B3:C3)"
    ws.freeze_panes = "A3"
    ws2 = wb.create_sheet("说明")
    ws2["A1"] = "备注"
    buf = io.BytesIO()
    wb.save(buf)
    raw_bytes = buf.getvalue()

    detection = detect_xlsx_mode(raw_bytes)
    assert detection["recommended_mode"] == "workbook"
    assert detection["sheet_count"] == 2
    assert detection["merge_count"] == 1

    payload = import_xlsx_to_workbook(raw_bytes, title="预算导入")
    store = WorkbookStore(tmp_path / "sheets")
    doc = store.save_workbook("budget.qsheet.json", payload, base_revision="")
    assert doc.sheet_count == 2
    assert doc.sheets[0]["frozen"] == {"rows": 2, "cols": 0}
    assert doc.sheets[0]["merges"] == [{"r1": 0, "c1": 0, "r2": 0, "c2": 3}]
    assert doc.sheets[0]["cells"]["2:3"]["f"] == "=SUM(B3:C3)"

    # Export back to xlsx and verify merges & formula survived
    exported = export_workbook_to_xlsx(doc)
    reloaded = openpyxl.load_workbook(io.BytesIO(exported), data_only=False)
    assert reloaded.sheetnames == ["总预算", "说明"]
    assert "A1:D1" in {str(r) for r in reloaded["总预算"].merged_cells.ranges}
    assert reloaded["总预算"]["D3"].value == "=SUM(B3:C3)"


def test_workbook_ai_tools_end_to_end(tmp_path: Path) -> None:
    store = WorkbookStore(tmp_path / "sheets")
    doc = store.create_empty_workbook("报价单")
    backend = _DummyBackend()
    ctx = _make_ctx(tmp_path, backend=backend)

    propose = asyncio.run(
        WorkbookProposeEditsTool().execute(
            {
                "sheet_path": doc.path,
                "base_revision": doc.revision,
                "summary": "填入报价单标题与合并表头",
                "ops": [
                    {"op": "set_cells", "cells": [{"ref": "A1", "v": "项目报价单"}]},
                    {"op": "merge_cells", "range": "A1:E1"},
                ],
            },
            ctx,
        )
    )
    assert propose.ok
    assert len(backend.proposals) == 1

    inspect_res = asyncio.run(
        WorkbookInspectLayoutTool().execute({"sheet_path": doc.path}, ctx)
    )
    assert inspect_res.ok

    read_res = asyncio.run(
        WorkbookReadRangeTool().execute({"sheet_path": doc.path, "range": "A1:C3"}, ctx)
    )
    assert read_res.ok
