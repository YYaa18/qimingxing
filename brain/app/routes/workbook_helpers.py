from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response
from urllib.parse import quote

from brain.sheet.base_store import (
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStoreError,
)
from brain.sheet.workbook_store import WorkbookStore
from brain.sheet.xlsx_codec import (
    detect_xlsx_mode,
    export_workbook_to_xlsx,
    import_xlsx_to_workbook,
)


def is_workbook_path(path: str) -> bool:
    return str(path or "").strip().lower().endswith(".qsheet.json")


def workbook_store_for_root(sheets_root: Path) -> WorkbookStore:
    return WorkbookStore(sheets_root)


def merge_unified_sheet_index(
    record_items: List[Dict[str, Any]],
    workbook_items: List[Dict[str, Any]],
    *,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    normalized_records = [
        {"kind": "record", **item} if "kind" not in item else item
        for item in record_items
    ]
    merged = normalized_records + list(workbook_items)
    merged.sort(key=lambda item: float(item.get("updated_at") or 0.0), reverse=True)
    return merged[: max(1, min(500, int(limit)))]


def handle_workbook_detail(store: WorkbookStore, path: str) -> JSONResponse:
    try:
        doc = store.read_workbook(path)
    except SheetPathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SheetNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SheetStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(doc.to_payload())


def handle_workbook_create(store: WorkbookStore, title: str) -> JSONResponse:
    try:
        doc = store.create_empty_workbook(title)
    except (SheetPathError, SheetStoreError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(
        {
            "kind": "workbook",
            "sheet_path": doc.path,
            "title": doc.title,
            "revision": doc.revision,
            "sheet_count": doc.sheet_count,
            "row_count": int(doc.sheets[0].get("row_count") or 0) if doc.sheets else 0,
            "column_count": int(doc.sheets[0].get("col_count") or 0) if doc.sheets else 0,
        },
        status_code=201,
    )


def handle_workbook_save(
    store: WorkbookStore,
    *,
    path: str,
    base_revision: str,
    workbook_payload: Optional[Dict[str, Any]],
    ops: Optional[List[Dict[str, Any]]],
) -> JSONResponse:
    try:
        if ops is not None:
            new_raw, summaries = store.apply_ops(path, ops, base_revision=base_revision)
            doc = store.save_workbook(path, new_raw, base_revision=base_revision)
        else:
            summaries = []
            doc = store.save_workbook(path, workbook_payload or {}, base_revision=base_revision)
    except SheetRevisionConflict as exc:
        return JSONResponse(
            {"detail": "Revision conflict", "current_revision": exc.current_revision},
            status_code=409,
        )
    except SheetPathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SheetNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SheetStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(
        {
            "kind": "workbook",
            "sheet_path": doc.path,
            "title": doc.title,
            "revision": doc.revision,
            "sheet_count": doc.sheet_count,
            "summaries": summaries,
        }
    )


def handle_workbook_import_xlsx(
    store: WorkbookStore,
    *,
    data: bytes,
    title: str,
    detection: Optional[Dict[str, Any]] = None,
) -> JSONResponse:
    try:
        payload = import_xlsx_to_workbook(data, title=title)
        slug = store._title_slug(title)
        candidate = f"{slug}{store.file_suffix}"
        suffix = 2
        while (store.root / candidate).exists():
            candidate = f"{slug}-{suffix}{store.file_suffix}"
            suffix += 1
        doc = store.save_workbook(candidate, payload, base_revision="")
    except SheetStoreError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(
        {
            "kind": "workbook",
            "sheet_path": doc.path,
            "title": doc.title,
            "revision": doc.revision,
            "sheet_count": doc.sheet_count,
            "merge_count": doc.total_merges,
            "cell_count": doc.total_cells,
            "row_count": int(doc.sheets[0].get("row_count") or 0) if doc.sheets else 0,
            "column_count": int(doc.sheets[0].get("col_count") or 0) if doc.sheets else 0,
            "detection": detection or {},
        },
        status_code=201,
    )


def handle_workbook_export(store: WorkbookStore, path: str) -> Response:
    try:
        doc = store.read_workbook(path)
        content = export_workbook_to_xlsx(doc)
    except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    filename = f"{Path(path).name.replace('.qsheet.json', '')}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


def should_route_xlsx_to_workbook(data: bytes, requested_mode: str) -> tuple[bool, Dict[str, Any]]:
    mode = str(requested_mode or "auto").strip().lower()
    if mode == "record":
        return False, {"recommended_mode": "record", "reasons": ["用户指定结构化智能表模式"]}
    if mode == "workbook":
        return True, {"recommended_mode": "workbook", "reasons": ["用户指定自由电子表格模式"]}
    detection = detect_xlsx_mode(data)
    return detection.get("recommended_mode") == "workbook", detection
