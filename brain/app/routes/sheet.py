from __future__ import annotations

import logging
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse

from brain.app.routes._deps import RouteDeps
from brain.sheet.assist import build_sheet_assist_context, stream_sheet_assist_events
from brain.sheet.indexer import SheetIndexer
from brain.sheet.scripts import SheetScriptError, SheetScriptStore
from brain.tools.base import ToolExecutionContext
from brain.tools.sheet_tools import SheetRunScriptTool, SheetScriptSaveTool
from brain.sheet.store import (
    MAX_TABLE_BYTES,
    SheetNotFoundError,
    SheetPathError,
    SheetRevisionConflict,
    SheetStore,
    SheetStoreError,
)

logger = logging.getLogger("qimingxing.sheet.api")


def build_sheet_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _store() -> SheetStore:
        root = Path(str(deps.config.wiki.root_dir)).expanduser() / "sheets"
        return SheetStore(root)

    def _require_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Sheets are loopback-only.")

    @router.get("/api/sheet/index")
    async def sheet_index(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            limit = max(1, min(500, int(request.query_params.get("limit") or 100)))
        except ValueError:
            limit = 100
        try:
            items = _store().list_tables(limit=limit)
        except SheetStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"items": items})

    @router.get("/api/sheet")
    async def sheet_detail(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            table = _store().read_table(path)
        except SheetPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SheetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SheetStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        active_view = ""
        if table.views:
            first = table.views[0]
            if isinstance(first, dict):
                active_view = str(first.get("view_id") or "").strip()

        return JSONResponse(
            {
                "sheet_path": table.path,
                "title": table.title,
                "revision": table.revision,
                "schema": {"columns": table.columns},
                "views": table.views,
                "rows": table.rows,
                "active_view": active_view,
                "read_only": False,
            }
        )

    @router.post("/api/sheet/assist")
    async def sheet_assist(request: Request) -> StreamingResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        prompt = str(body.get("prompt") or "").strip()
        if not path or not prompt:
            raise HTTPException(status_code=400, detail="path and prompt are required.")
        try:
            table = _store().read_table(path)
        except SheetPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SheetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SheetStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        selection = body.get("selection") if isinstance(body.get("selection"), dict) else {}
        active_view = str(body.get("active_view") or "").strip()
        client_revision = str(body.get("base_revision") or "").strip()
        raw_history = body.get("history") if isinstance(body.get("history"), list) else []
        history = [
            {
                "role": str(item.get("role") or "").strip().lower(),
                "content": str(item.get("content") or "").strip()[:4000],
            }
            for item in raw_history[-8:]
            if isinstance(item, dict)
            and str(item.get("role") or "").strip().lower() in {"user", "assistant"}
            and str(item.get("content") or "").strip()
        ]
        sheet_context, selected_text = build_sheet_assist_context(
            table,
            selection=selection,
            active_view=active_view,
            client_revision=client_revision,
        )
        redact = getattr(deps.config, "redact_secrets", None)
        if callable(redact):
            sheet_context = redact(sheet_context)
            selected_text = redact(selected_text)
        return StreamingResponse(
            stream_sheet_assist_events(
                hub=deps.hub,
                wiki_store=getattr(deps, "wiki_store", None),
                config=deps.config,
                sheet_path=table.path,
                sheet_title=table.title,
                sheet_revision=table.revision,
                sheet_context=sheet_context,
                selected_text=selected_text,
                instruction=prompt[:8000],
                history=history,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.put("/api/sheet")
    async def sheet_save(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        base_revision = str(body.get("base_revision") or "").strip()
        table_payload = body.get("table")
        ops = body.get("ops")
        if table_payload is None and ops is None:
            raise HTTPException(
                status_code=400,
                detail="table or ops is required.",
            )
        if table_payload is not None and not isinstance(table_payload, dict):
            raise HTTPException(status_code=400, detail="table must be an object.")
        if ops is not None and not isinstance(ops, list):
            raise HTTPException(status_code=400, detail="ops must be an array.")

        store = _store()
        try:
            if ops is not None:
                new_raw, summaries = store.apply_ops(
                    path,
                    ops,
                    base_revision=base_revision,
                )
                table = store.save_table(
                    path,
                    new_raw,
                    base_revision=base_revision,
                )
            else:
                summaries = []
                table = store.save_table(
                    path,
                    table_payload,
                    base_revision=base_revision,
                )
        except SheetRevisionConflict as exc:
            return JSONResponse(
                {
                    "detail": "Revision conflict",
                    "current_revision": exc.current_revision,
                },
                status_code=409,
            )
        except SheetPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SheetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SheetStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        await SheetIndexer.index_table(deps.backend, table)
        return JSONResponse(
            {
                "sheet_path": table.path,
                "title": table.title,
                "revision": table.revision,
                "row_count": table.row_count,
                "column_count": len(table.columns),
                "summaries": summaries,
            }
        )

    @router.post("/api/sheet/import")
    async def sheet_import(
        request: Request,
        file: UploadFile = File(...),
        title: str = Form(""),
        sheet_name: str = Form(""),
    ) -> JSONResponse:
        _require_loopback(request)
        filename = str(file.filename or "")
        suffix = Path(filename).suffix.lower()
        data = await file.read()
        if len(data) > MAX_TABLE_BYTES:
            raise HTTPException(status_code=413, detail="File is too large.")
        store = _store()
        default_title = title.strip() or Path(filename).stem or "导入表格"
        try:
            if suffix in {".csv", ".txt"}:
                table = store.import_csv(
                    data.decode("utf-8-sig", errors="replace"),
                    title=default_title,
                )
            elif suffix in {".xlsx", ".xlsm"}:
                table = store.import_xlsx(
                    data,
                    title=default_title,
                    sheet_name=sheet_name.strip() or None,
                )
            else:
                raise HTTPException(
                    status_code=400,
                    detail="Only .csv, .txt, .xlsx and .xlsm are supported.",
                )
        except SheetStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await SheetIndexer.index_table(deps.backend, table)
        return JSONResponse(
            {
                "sheet_path": table.path,
                "title": table.title,
                "revision": table.revision,
                "row_count": table.row_count,
                "column_count": len(table.columns),
            },
            status_code=201,
        )

    @router.get("/api/sheet/export")
    async def sheet_export(request: Request) -> Response:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        fmt = str(request.query_params.get("format") or "").strip().lower()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        if not fmt:
            fmt = "xlsx" if path.lower().endswith((".xlsx", ".xlsm")) else "csv"
        store = _store()
        try:
            if fmt == "csv":
                content = store.export_csv(path)
                media_type = "text/csv; charset=utf-8"
                suffix = ".csv"
            elif fmt in {"xlsx", "xlsm"}:
                content = store.export_xlsx(path)
                media_type = (
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                )
                suffix = ".xlsx"
            else:
                raise HTTPException(status_code=400, detail="format must be csv or xlsx.")
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        filename = f"{Path(path).name.replace('.qtable.json', '')}{suffix}"
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            },
        )

    def _script_store() -> SheetScriptStore:
        return SheetScriptStore(_store().root)

    def _tool_context() -> ToolExecutionContext:
        return ToolExecutionContext(
            turn_id=f"api_sheet_{time.time_ns()}",
            session_id="api_sheet",
            config=deps.config,
            memory_backend=deps.backend,
        )

    def _script_public(script) -> Dict[str, Any]:
        return {
            "script_id": script.script_id,
            "recipe_slug": script.recipe_slug,
            "kind": script.kind,
            "name": script.name,
            "description": script.description,
            "expected_columns": script.expected_columns,
            "parameters": script.parameters,
            "path": script.path,
            "updated_at": script.updated_at,
        }

    @router.get("/api/sheet/scripts")
    async def sheet_scripts(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        store = _store()
        try:
            table = store.read_table(path)
            scripts = _script_store().list_scripts(path)
            recipes = _script_store().match_recipes(
                [
                    str(column.get("name") or column.get("column_id") or "")
                    for column in table.columns
                ]
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(
            {
                "scripts": [_script_public(item) for item in scripts],
                "recipes": [_script_public(item) for item in recipes],
            }
        )

    @router.post("/api/sheet/scripts")
    async def sheet_script_save(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        result = await SheetScriptSaveTool().execute(
            {
                "sheet_path": body.get("path") or "",
                "script_id": body.get("script_id") or "",
                "scope": body.get("scope") or "script",
                "name": body.get("name") or "",
                "description": body.get("description") or "",
                "code": body.get("code") or "",
                "expected_columns": body.get("expected_columns") or [],
                "parameters": body.get("parameters") or {},
            },
            _tool_context(),
        )
        return JSONResponse(
            {
                "ok": result.ok,
                "output": result.output,
                "summary": result.summary,
                "metadata": result.metadata,
            },
            status_code=200 if result.ok else 400,
        )

    @router.post("/api/sheet/scripts/promote")
    async def sheet_script_promote(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        script_id = str(body.get("script_id") or "").strip()
        if not path or not script_id:
            raise HTTPException(status_code=400, detail="path and script_id are required.")
        try:
            recipe = _script_store().promote_script(
                path,
                script_id,
                recipe_slug=str(body.get("recipe_slug") or "").strip(),
                expected_columns=body.get("expected_columns") or None,
            )
        except (SheetScriptError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"recipe": _script_public(recipe)})

    @router.post("/api/sheet/run_script")
    async def sheet_run_script(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        result = await SheetRunScriptTool().execute(
            {
                "sheet_path": body.get("path") or body.get("sheet_path") or "",
                "base_revision": body.get("base_revision") or "",
                "script_id": body.get("script_id") or "",
                "recipe_slug": body.get("recipe_slug") or "",
                "timeout_sec": body.get("timeout_sec") or 60,
                "parameters": body.get("parameters") or {},
            },
            _tool_context(),
        )
        return JSONResponse(
            {
                "ok": result.ok,
                "output": result.output,
                "summary": result.summary,
                "metadata": result.metadata,
            },
            status_code=200 if result.ok else 400,
        )

    def _proposal_backend():
        backend = deps.backend
        if backend is None or not hasattr(backend, "create_sheet_proposal"):
            raise HTTPException(status_code=503, detail="Proposal store is unavailable.")
        return backend

    @router.get("/api/sheet/proposals")
    async def sheet_proposals(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        include_expired = str(
            request.query_params.get("include_expired") or ""
        ).lower() in {"1", "true", "yes"}
        items = await _proposal_backend().list_sheet_proposals(
            path,
            include_expired=include_expired,
        )
        return JSONResponse({"items": items})

    @router.post("/api/sheet/proposals/{proposal_id}/apply")
    async def sheet_proposal_apply(proposal_id: str, request: Request) -> JSONResponse:
        _require_loopback(request)
        backend = _proposal_backend()
        proposal = await backend.get_sheet_proposal(proposal_id)
        if proposal is None or proposal.get("status") != "pending":
            raise HTTPException(status_code=404, detail="Proposal not found.")
        if float(proposal.get("expires_at") or 0) < time.time():
            await backend.finish_sheet_proposal(proposal_id, "expired")
            raise HTTPException(status_code=409, detail="Proposal expired.")
        store = _store()
        try:
            new_raw, summaries = store.apply_ops(
                proposal["sheet_path"],
                proposal["ops"],
                base_revision=proposal["base_revision"],
            )
            table = store.save_table(
                proposal["sheet_path"],
                new_raw,
                base_revision=proposal["base_revision"],
            )
        except SheetRevisionConflict as exc:
            return JSONResponse(
                {
                    "detail": "Revision conflict",
                    "current_revision": exc.current_revision,
                },
                status_code=409,
            )
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await backend.finish_sheet_proposal(proposal_id, "applied")
        await SheetIndexer.index_table(deps.backend, table)
        return JSONResponse(
            {
                "proposal_id": proposal_id,
                "sheet_path": table.path,
                "title": table.title,
                "revision": table.revision,
                "row_count": table.row_count,
                "column_count": len(table.columns),
                "summaries": summaries,
                "status": "applied",
            }
        )

    @router.delete("/api/sheet/proposals/{proposal_id}")
    async def sheet_proposal_reject(proposal_id: str, request: Request) -> JSONResponse:
        _require_loopback(request)
        backend = _proposal_backend()
        proposal = await backend.get_sheet_proposal(proposal_id)
        if proposal is None or proposal.get("status") != "pending":
            raise HTTPException(status_code=404, detail="Proposal not found.")
        await backend.finish_sheet_proposal(proposal_id, "rejected")
        return JSONResponse({"proposal_id": proposal_id, "status": "rejected"})

    return router
