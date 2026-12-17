from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from brain.app.routes._deps import RouteDeps
from brain.sheet.assets import MAX_ASSET_BYTES, SheetAssetError, SheetAssetStore
from brain.sheet.ai_fill import (
    DEFAULT_AI_FILL_LIMIT,
    MAX_AI_FILL_ROWS,
    build_ai_fill_messages,
    parse_ai_fill_response,
    select_ai_fill_rows,
)
from brain.sheet.assist import build_sheet_assist_context, stream_sheet_assist_events
from brain.sheet.indexer import SheetIndexer
from brain.sheet.scripts import SheetScriptError, SheetScriptStore
from brain.tools.base import ToolExecutionContext
from brain.tools.sheet_tools import SheetRunScriptTool, SheetScriptSaveTool
from brain.app.routes.phase3_helpers import (
    handle_sheet_convert,
    handle_sheet_lineage,
    handle_sheet_link_doc,
)
from brain.app.routes.task_sheet_helpers import (
    handle_task_sheet_cancel,
    handle_task_sheet_create_template,
    handle_task_sheet_history,
    handle_task_sheet_run,
)
from brain.sheet.task_schedule_sync import (
    cancel_sheet_schedules,
    sync_sheet_schedules,
)
from brain.sheet.embed_service import (
    resolve_inline_metric,
    resolve_sheet_embed,
    update_embed_cell,
)
from brain.app.routes.workbook_helpers import (
    handle_workbook_create,
    handle_workbook_detail,
    handle_workbook_export,
    handle_workbook_import_xlsx,
    handle_workbook_save,
    is_workbook_path,
    merge_unified_sheet_index,
    should_route_xlsx_to_workbook,
    workbook_store_for_root,
)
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

    def _workbook_store():
        return workbook_store_for_root(_store().root)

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
            record_items = _store().list_tables(limit=limit)
            workbook_items = _workbook_store().list_workbooks(limit=limit)
            items = merge_unified_sheet_index(record_items, workbook_items, limit=limit)
        except SheetStoreError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"items": items})

    @router.get("/api/sheet")
    async def sheet_detail(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        if is_workbook_path(path):
            return handle_workbook_detail(_workbook_store(), path)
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
                "kind": "record",
                "sheet_path": table.path,
                "title": table.title,
                "revision": table.revision,
                "metadata": table.raw.get("metadata") if isinstance(table.raw, dict) else {},
                "schema": {"columns": table.columns},
                "views": table.views,
                "rows": table.rows,
                "relation_targets": table.relation_targets,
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
        data_scope = body.get("data_scope") if isinstance(body.get("data_scope"), dict) else {}
        request_id = str(body.get("request_id") or "").strip()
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
            data_scope=data_scope,
            request_id=request_id,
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
                request_id=request_id,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/api/sheet/ai_fill")
    async def sheet_ai_fill(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        column_id = str(body.get("column_id") or "").strip()
        if not path or not column_id:
            raise HTTPException(status_code=400, detail="path and column_id are required.")
        hub = deps.hub
        llm_router = getattr(hub, "llm_router", None) if hub is not None else None
        if llm_router is None:
            raise HTTPException(status_code=503, detail="当前没有可用的语言模型。")
        if deps.backend is None or not hasattr(deps.backend, "create_sheet_proposal"):
            raise HTTPException(status_code=503, detail="提案存储不可用。")

        try:
            table = _store().read_table(path)
        except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        target = next(
            (
                column
                for column in table.columns
                if str(column.get("column_id") or "").strip() == column_id
            ),
            None,
        )
        if target is None:
            raise HTTPException(status_code=404, detail=f"列不存在: {column_id}")
        if str(target.get("type") or "").strip() != "ai":
            raise HTTPException(status_code=400, detail="只有 ai 列支持批量填充。")

        raw_row_ids = body.get("row_ids") if isinstance(body.get("row_ids"), list) else []
        row_ids = [str(item) for item in raw_row_ids if str(item).strip()]
        try:
            limit = max(1, min(MAX_AI_FILL_ROWS, int(body.get("limit") or DEFAULT_AI_FILL_LIMIT)))
        except (TypeError, ValueError):
            limit = DEFAULT_AI_FILL_LIMIT
        overwrite = bool(body.get("overwrite"))
        rows = select_ai_fill_rows(
            table,
            target_column_id=column_id,
            row_ids=row_ids,
            limit=limit,
            overwrite=overwrite,
        )
        if not rows:
            return JSONResponse(
                {
                    "ok": True,
                    "filled": 0,
                    "proposal_id": "",
                    "row_ids": [],
                    "message": "没有需要生成的空 AI 单元格。",
                }
            )

        messages = build_ai_fill_messages(
            table,
            target,
            rows,
            redact=getattr(deps.config, "redact_secrets", None),
        )
        profile_name = None
        if hasattr(deps.config, "resolve_slot_profile"):
            try:
                fast_profile = deps.config.resolve_slot_profile("fast_utility")
                if fast_profile is not None and getattr(fast_profile, "api_key", ""):
                    profile_name = fast_profile.name
            except Exception:
                profile_name = None
        try:
            chunks = [
                chunk
                async for chunk in llm_router.stream_chat(
                    messages,
                    profile_name=profile_name,
                    json_mode=True,
                )
            ]
        except Exception as exc:
            safe = getattr(deps.config, "redact_secrets", lambda text: text)(
                f"AI 列生成失败：{exc}"
            )
            raise HTTPException(status_code=502, detail=safe) from exc

        allowed = [str(row.get("row_id") or "") for row in rows]
        values = parse_ai_fill_response("".join(chunks), allowed_row_ids=allowed)
        if not values:
            return JSONResponse(
                {
                    "ok": True,
                    "filled": 0,
                    "proposal_id": "",
                    "row_ids": [],
                    "message": "模型没有返回可用的 AI 列值。",
                }
            )

        cells = [
            {"row_id": row_id, "column_id": column_id, "value": value}
            for row_id, value in values.items()
        ]
        ops = [{"op": "update_cells", "cells": cells}]
        base_revision = str(body.get("base_revision") or "").strip() or table.revision
        store = _store()
        try:
            store.apply_ops(path, ops, base_revision=base_revision)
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

        proposal_id = f"prop_{uuid.uuid4().hex[:12]}"
        summary = f"AI 列「{target.get('name') or column_id}」生成 {len(cells)} 行"
        await deps.backend.create_sheet_proposal(
            proposal_id=proposal_id,
            sheet_path=table.path,
            base_revision=base_revision,
            ops=ops,
            summary=summary,
        )
        return JSONResponse(
            {
                "ok": True,
                "filled": len(cells),
                "proposal_id": proposal_id,
                "row_ids": list(values.keys()),
                "message": summary,
            }
        )

    @router.post("/api/sheet/create")
    async def sheet_create(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        title = str(body.get("title") or "").strip()
        kind = str(body.get("kind") or "record").strip().lower()
        if kind == "workbook":
            return handle_workbook_create(_workbook_store(), title)
        try:
            table = _store().create_empty_table(title)
        except (SheetPathError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await SheetIndexer.index_table(deps.backend, table)
        return JSONResponse(
            {
                "kind": "record",
                "sheet_path": table.path,
                "title": table.title,
                "revision": table.revision,
                "row_count": table.row_count,
                "column_count": len(table.columns),
            },
            status_code=201,
        )

    @router.delete("/api/sheet")
    async def sheet_delete(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            if is_workbook_path(path):
                trashed = _workbook_store().delete_table(path)
                return JSONResponse({"ok": True, "trashed_to": trashed})
            trashed = _store().delete_table(path)
        except SheetPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SheetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (SheetStoreError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await SheetIndexer.remove_table(deps.backend, path)
        await cancel_sheet_schedules(deps.backend, path)
        return JSONResponse({"ok": True, "trashed_to": trashed})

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
        if is_workbook_path(path):
            workbook_payload = body.get("workbook") or body.get("table")
            ops = body.get("ops")
            if workbook_payload is None and ops is None:
                raise HTTPException(status_code=400, detail="workbook or ops is required.")
            return handle_workbook_save(
                _workbook_store(),
                path=path,
                base_revision=base_revision,
                workbook_payload=workbook_payload if isinstance(workbook_payload, dict) else None,
                ops=ops if isinstance(ops, list) else None,
            )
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
        await sync_sheet_schedules(deps.backend, table, table.path)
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

    @router.post("/api/sheet/asset")
    async def sheet_asset_upload(
        request: Request,
        file: UploadFile = File(...),
        path: str = Form(""),
    ) -> JSONResponse:
        _require_loopback(request)
        data = await file.read()
        if len(data) > MAX_ASSET_BYTES:
            raise HTTPException(status_code=413, detail="Attachment is too large.")
        try:
            asset = _asset_store().save(
                data,
                file.filename or "attachment",
                mime=file.content_type or "",
                sheet_path=path,
            )
        except SheetAssetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(asset.public(), status_code=201)

    @router.get("/api/sheet/asset/{asset_id}")
    async def sheet_asset_download(asset_id: str, request: Request) -> FileResponse:
        _require_loopback(request)
        try:
            path, meta = _asset_store().read(asset_id)
        except SheetAssetError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        filename = str(meta.get("name") or path.name)
        return FileResponse(
            path,
            media_type=str(meta.get("mime") or "application/octet-stream"),
            filename=filename,
        )

    @router.post("/api/sheet/import")
    async def sheet_import(
        request: Request,
        file: UploadFile = File(...),
        title: str = Form(""),
        sheet_name: str = Form(""),
        mode: str = Form("auto"),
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
                use_workbook, detection = should_route_xlsx_to_workbook(data, mode)
                if use_workbook:
                    return handle_workbook_import_xlsx(
                        _workbook_store(),
                        data=data,
                        title=default_title,
                        detection=detection,
                    )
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
                "kind": "record",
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
        if is_workbook_path(path):
            return handle_workbook_export(_workbook_store(), path)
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

    def _asset_store() -> SheetAssetStore:
        return SheetAssetStore(_store().root)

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
            "code": script.code,
            "expected_columns": script.expected_columns,
            "parameters": script.parameters,
            "path": script.path,
            "updated_at": script.updated_at,
            "content_hash": script.content_hash,
            "approved_hash": script.approved_hash,
            "approved_at": script.approved_at,
            "needs_approval": script.needs_approval,
            "last_run_at": script.last_run_at,
            "last_status": script.last_status,
            "last_duration_ms": script.last_duration_ms,
            "last_summary": script.last_summary,
            "run_count": script.run_count,
            "runs": script.runs,
        }

    @router.delete("/api/sheet/scripts")
    async def sheet_script_delete(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        script_id = str(request.query_params.get("script_id") or "").strip()
        recipe_slug = str(request.query_params.get("recipe_slug") or "").strip()
        if not script_id and not recipe_slug:
            raise HTTPException(
                status_code=400,
                detail="script_id or recipe_slug is required.",
            )
        if not recipe_slug and not path:
            raise HTTPException(status_code=400, detail="path is required.")
        store = _script_store()
        try:
            if recipe_slug:
                store.delete_recipe(recipe_slug)
            else:
                store.delete_script(path, script_id)
        except SheetScriptError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return JSONResponse({"ok": True})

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

    @router.post("/api/sheet/scripts/approve")
    async def sheet_script_approve(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        script_id = str(body.get("script_id") or "").strip()
        recipe_slug = str(body.get("recipe_slug") or "").strip()
        if not script_id and not recipe_slug:
            raise HTTPException(
                status_code=400,
                detail="script_id or recipe_slug is required.",
            )
        if not recipe_slug and not path:
            raise HTTPException(status_code=400, detail="path is required.")
        store = _script_store()
        try:
            script = (
                store.approve_recipe(recipe_slug)
                if recipe_slug
                else store.approve_script(path, script_id)
            )
        except SheetScriptError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse({"script": _script_public(script)})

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
        if is_workbook_path(proposal["sheet_path"]):
            wb_store = _workbook_store()
            try:
                new_raw, summaries = wb_store.apply_ops(
                    proposal["sheet_path"],
                    proposal["ops"],
                    base_revision=proposal["base_revision"],
                )
                doc = wb_store.save_workbook(
                    proposal["sheet_path"],
                    new_raw,
                    base_revision=proposal["base_revision"],
                )
            except SheetRevisionConflict as exc:
                return JSONResponse(
                    {"detail": "Revision conflict", "current_revision": exc.current_revision},
                    status_code=409,
                )
            except (SheetPathError, SheetNotFoundError, SheetStoreError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            await backend.finish_sheet_proposal(proposal_id, "applied")
            return JSONResponse(
                {
                    "proposal_id": proposal_id,
                    "kind": "workbook",
                    "sheet_path": doc.path,
                    "title": doc.title,
                    "revision": doc.revision,
                    "sheet_count": doc.sheet_count,
                    "summaries": summaries,
                    "status": "applied",
                }
            )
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
        await sync_sheet_schedules(deps.backend, table, table.path)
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

    @router.get("/api/sheet/embed")
    async def sheet_embed(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        view = str(request.query_params.get("view") or "").strip()
        sheet = str(request.query_params.get("sheet") or "").strip()
        range_expr = str(request.query_params.get("range") or "").strip()
        try:
            limit = max(1, min(100, int(request.query_params.get("limit") or 40)))
        except ValueError:
            limit = 40
        try:
            data = resolve_sheet_embed(
                _store().root,
                path=path,
                view=view,
                sheet=sheet,
                range_expr=range_expr,
                limit=limit,
            )
        except SheetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (SheetPathError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(data)

    @router.get("/api/sheet/metric")
    async def sheet_metric(request: Request) -> JSONResponse:
        _require_loopback(request)
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            data = resolve_inline_metric(
                _store().root,
                path=path,
                view=str(request.query_params.get("view") or "").strip(),
                column=str(request.query_params.get("col") or request.query_params.get("column") or "").strip(),
                agg=str(request.query_params.get("agg") or "count").strip(),
                sheet=str(request.query_params.get("sheet") or "").strip(),
                cell=str(request.query_params.get("cell") or "").strip(),
            )
        except SheetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (SheetPathError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(data)

    @router.post("/api/sheet/embed/cell")
    async def sheet_embed_cell_update(request: Request) -> JSONResponse:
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
        try:
            result = update_embed_cell(
                _store().root,
                path=path,
                base_revision=str(body.get("base_revision") or "").strip(),
                value=body.get("value"),
                row_id=str(body.get("row_id") or "").strip(),
                column_id=str(body.get("column_id") or "").strip(),
                sheet=str(body.get("sheet") or "").strip(),
                cell_ref=str(body.get("cell_ref") or "").strip(),
            )
        except SheetRevisionConflict as exc:
            return JSONResponse(
                {"detail": "Revision conflict", "current_revision": exc.current_revision},
                status_code=409,
            )
        except SheetNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (SheetPathError, SheetStoreError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result)

    @router.post("/api/sheet/convert")
    async def sheet_convert(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        wiki_root = Path(str(deps.config.wiki.root_dir)).expanduser()
        return handle_sheet_convert(wiki_root, body)

    @router.get("/api/sheet/lineage")
    async def sheet_lineage(request: Request) -> JSONResponse:
        _require_loopback(request)
        wiki_root = Path(str(deps.config.wiki.root_dir)).expanduser()
        return handle_sheet_lineage(
            wiki_root,
            sheet_path=str(request.query_params.get("path") or "").strip(),
            doc_path=str(request.query_params.get("doc_path") or "").strip(),
        )

    @router.post("/api/sheet/link_doc")
    async def sheet_link_doc(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        wiki_root = Path(str(deps.config.wiki.root_dir)).expanduser()
        return handle_sheet_link_doc(wiki_root, body)

    @router.post("/api/sheet/task/template")
    async def sheet_task_create_template(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        return await handle_task_sheet_create_template(_store(), deps, body)

    @router.post("/api/sheet/task/run")
    async def sheet_task_run(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        wiki_root = Path(str(deps.config.wiki.root_dir)).expanduser()
        return await handle_task_sheet_run(wiki_root, deps, body)

    @router.post("/api/sheet/task/cancel")
    async def sheet_task_cancel(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        wiki_root = Path(str(deps.config.wiki.root_dir)).expanduser()
        return await handle_task_sheet_cancel(wiki_root, deps, body)

    @router.get("/api/sheet/task/history")
    async def sheet_task_history(request: Request) -> JSONResponse:
        _require_loopback(request)
        wiki_root = Path(str(deps.config.wiki.root_dir)).expanduser()
        return await handle_task_sheet_history(
            wiki_root,
            deps,
            sheet_path=str(request.query_params.get("path") or "").strip(),
            row_id=str(request.query_params.get("row_id") or "").strip(),
        )

    return router
