from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from brain.sheet.base_store import SheetNotFoundError, SheetPathError, SheetStoreError
from brain.sheet.converter import (
    preview_workbook_to_record,
    record_to_workbook,
    workbook_range_to_record,
)
from brain.sheet.lineage import build_doc_lineage, build_sheet_lineage
from brain.sheet.store import SheetStore
from brain.sheet.workbook_store import WorkbookStore
from brain.tools.sheet.phase3_tools import link_doc_to_sheet


def handle_sheet_convert(wiki_root: Path, body: Dict[str, Any]) -> JSONResponse:
    direction = str(body.get("direction") or "").strip().lower()
    source_path = str(body.get("source_path") or body.get("path") or "").strip()
    if not source_path or direction not in {"workbook_to_record", "record_to_workbook"}:
        raise HTTPException(status_code=400, detail="direction and source_path are required.")

    sheets_root = wiki_root / "sheets"
    record_store = SheetStore(sheets_root)
    wb_store = WorkbookStore(sheets_root)
    title = str(body.get("title") or "").strip()

    try:
        if direction == "workbook_to_record":
            raw_header = body.get("header_row")
            parsed_header = int(raw_header) if raw_header is not None and str(raw_header).strip() != "" else None
            raw_grid_header = body.get("grid_header_row")
            parsed_grid_header = (
                int(raw_grid_header)
                if raw_grid_header is not None and str(raw_grid_header).strip() != ""
                else None
            )
            exclude_summary = bool(body.get("exclude_summary_rows", True))
            raw_excluded = body.get("excluded_rows")
            parsed_excluded = (
                [int(r) for r in raw_excluded if str(r).strip().isdigit()]
                if isinstance(raw_excluded, list)
                else None
            )
            if bool(body.get("preview", False)):
                preview_data = preview_workbook_to_record(
                    wb_store,
                    workbook_path=source_path,
                    sheet_ref=str(body.get("sheet") or "").strip(),
                    range_expr=str(body.get("range") or "").strip(),
                    header_row=parsed_header,
                    grid_header_row=parsed_grid_header,
                    exclude_summary_rows=exclude_summary,
                    excluded_rows=parsed_excluded,
                )
                return JSONResponse(preview_data, status_code=200)
            table = workbook_range_to_record(
                wb_store,
                record_store,
                workbook_path=source_path,
                sheet_ref=str(body.get("sheet") or "").strip(),
                range_expr=str(body.get("range") or "").strip(),
                title=title,
                header_row=parsed_header,
                grid_header_row=parsed_grid_header,
                exclude_summary_rows=exclude_summary,
                excluded_rows=parsed_excluded,
            )
            return JSONResponse(
                {
                    "ok": True,
                    "kind": "record",
                    "sheet_path": table.path,
                    "title": table.title,
                    "revision": table.revision,
                    "row_count": table.row_count,
                    "column_count": len(table.columns),
                },
                status_code=201,
            )

        wb = record_to_workbook(
            record_store,
            wb_store,
            table_path=source_path,
            view_id=str(body.get("view_id") or "").strip(),
            title=title,
            include_summary_row=bool(body.get("include_summary_row", True)),
        )
        return JSONResponse(
            {
                "ok": True,
                "kind": "workbook",
                "sheet_path": wb.path,
                "title": wb.title,
                "revision": wb.revision,
                "sheet_count": wb.sheet_count,
            },
            status_code=201,
        )
    except SheetNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (SheetPathError, SheetStoreError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def handle_sheet_lineage(wiki_root: Path, *, sheet_path: str = "", doc_path: str = "") -> JSONResponse:
    if sheet_path:
        return JSONResponse(build_sheet_lineage(wiki_root, sheet_path))
    if doc_path:
        return JSONResponse(build_doc_lineage(wiki_root, doc_path))
    raise HTTPException(status_code=400, detail="path or doc_path is required.")


def handle_sheet_link_doc(wiki_root: Path, body: Dict[str, Any]) -> JSONResponse:
    try:
        res = link_doc_to_sheet(
            wiki_root,
            sheet_path=str(body.get("sheet_path") or body.get("path") or "").strip(),
            doc_path=str(body.get("doc_path") or "").strip(),
            doc_title=str(body.get("doc_title") or "").strip(),
            create_if_missing=bool(body.get("create_if_missing", False)),
            row_id=str(body.get("row_id") or "").strip(),
            column_id=str(body.get("column_id") or "").strip(),
            sheet_name=str(body.get("sheet_name") or "").strip(),
            cell_ref=str(body.get("cell_ref") or "").strip(),
        )
        return JSONResponse(res)
    except SheetNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (SheetPathError, SheetStoreError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
