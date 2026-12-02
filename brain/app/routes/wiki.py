from __future__ import annotations

import base64
import logging
import mimetypes
from typing import Dict, List

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from brain.app.routes._deps import RouteDeps
from brain.wiki.inline_assist import stream_inline_assist_events
from brain.wiki.store import RevisionConflictError

logger = logging.getLogger("qimingxing.wiki.api")


def build_wiki_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _store():
        store = deps.wiki_store
        if store is None or not deps.config.wiki.enabled:
            raise HTTPException(status_code=404, detail="Wiki is disabled.")
        return store

    @router.get("/api/wiki/index")
    async def wiki_index(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        kind = request.query_params.get("kind") or "topic"
        tag = request.query_params.get("tag") or ""
        try:
            limit = max(1, min(200, int(request.query_params.get("limit") or 100)))
        except ValueError:
            limit = 100
        items = await _store().list_pages(kind=kind, tag=tag, limit=limit)
        return JSONResponse({"items": items})

    @router.get("/api/wiki/page")
    async def wiki_page(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            page = await _store().read_page(path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki read failed.") from exc
        return JSONResponse(page)

    @router.put("/api/wiki/page")
    async def wiki_page_update(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        path = str(body.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        if "markdown" not in body or not isinstance(body.get("markdown"), str):
            raise HTTPException(status_code=400, detail="markdown string is required.")
        base_revision = body.get("base_revision")
        if base_revision is not None and not isinstance(base_revision, str):
            raise HTTPException(status_code=400, detail="base_revision must be a string.")
        title = body.get("title")
        if title is not None and not isinstance(title, str):
            raise HTTPException(status_code=400, detail="title must be a string.")
        tags = body.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise HTTPException(status_code=400, detail="tags must be a list of strings.")
        try:
            updated = await _store().update_page(
                path,
                body["markdown"],
                base_revision=base_revision,
                title=title,
                tags=tags,
            )
        except RevisionConflictError as exc:
            return JSONResponse(
                {
                    "detail": "Revision conflict",
                    "path": exc.path,
                    "current_revision": exc.current_revision,
                },
                status_code=409,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki update failed.") from exc
        return JSONResponse(updated)

    @router.post("/api/wiki/page")
    async def wiki_page_create(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        title = str(body.get("title") or "").strip()
        kind = str(body.get("kind") or "doc").strip().lower()
        markdown = str(body.get("markdown") or "")
        origin = str(body.get("origin") or "").strip().lower()
        tags = body.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise HTTPException(status_code=400, detail="tags must be a list of strings.")
        try:
            created = await _store().create_page(
                title=title,
                kind=kind,
                markdown=markdown,
                tags=tags,
                origin=origin,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki create failed.") from exc
        return JSONResponse(created, status_code=201)

    @router.delete("/api/wiki/page")
    async def wiki_page_delete(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        path = str(request.query_params.get("path") or "").strip()
        if not path:
            raise HTTPException(status_code=400, detail="path is required.")
        try:
            result = await _store().delete_page(path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Wiki delete failed.") from exc
        return JSONResponse(result)

    @router.post("/api/wiki/inline-assist")
    async def wiki_inline_assist(request: Request) -> StreamingResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")

        doc_path = str(body.get("doc_path") or "").strip()
        doc_title = str(body.get("doc_title") or "").strip()
        markdown = str(body.get("markdown") or "")
        selected_text = str(body.get("selected_text") or "")
        instruction = str(body.get("instruction") or "")
        preset = str(body.get("preset") or "custom").strip().lower()
        raw_history = body.get("history")
        history: List[Dict[str, str]] = (
            [item for item in raw_history if isinstance(item, dict)]
            if isinstance(raw_history, list)
            else []
        )

        return StreamingResponse(
            stream_inline_assist_events(
                hub=deps.hub,
                wiki_store=deps.wiki_store,
                config=deps.config,
                doc_path=doc_path,
                doc_title=doc_title,
                markdown=markdown,
                selected_text=selected_text,
                instruction=instruction,
                preset=preset,
                history=history,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.get("/api/wiki/search")
    async def wiki_search(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        query = str(request.query_params.get("q") or "").strip()
        if not query:
            return JSONResponse({"items": []})
        try:
            limit = max(1, min(100, int(request.query_params.get("limit") or 30)))
        except ValueError:
            limit = 30
        items = await _store().search(query, limit=limit)
        return JSONResponse({"items": items})

    @router.post("/api/wiki/privacy")
    async def wiki_privacy(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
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
            result = await _store().set_private(
                path, bool(body.get("private", True))
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result)

    @router.post("/api/wiki/asset")
    async def wiki_asset_upload(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")

        content_type = (request.headers.get("content-type") or "").lower()
        filename = ""
        raw_bytes = b""
        if "multipart/form-data" in content_type:
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise HTTPException(status_code=400, detail="file field is required.")
            filename = str(getattr(upload, "filename", "") or "file")
            raw_bytes = await upload.read()
        else:
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Payload must be an object.")
            filename = str(body.get("filename") or "file").strip()
            b64 = str(body.get("data_base64") or "").strip()
            if not b64:
                raise HTTPException(status_code=400, detail="data_base64 is required.")
            if "," in b64 and b64.startswith("data:"):
                b64 = b64.split(",", 1)[1]
            try:
                raw_bytes = base64.b64decode(b64, validate=True)
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Invalid base64 data.") from exc

        try:
            saved = _store().save_asset(filename, raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.warning("Wiki asset upload failed: %s", exc)
            raise HTTPException(status_code=500, detail="Wiki asset upload failed.") from exc
        return JSONResponse(saved, status_code=201)

    @router.get("/api/wiki/asset/{asset_name:path}")
    async def wiki_asset_get(asset_name: str, request: Request) -> FileResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        try:
            target = _store().resolve_asset(asset_name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        guessed, _ = mimetypes.guess_type(str(target))
        return FileResponse(target, media_type=guessed or "application/octet-stream")

    return router
