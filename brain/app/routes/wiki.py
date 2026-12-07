from __future__ import annotations

import base64
import io
import json
import logging
import mimetypes
import time
import zipfile
from typing import Dict, List

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from brain.app.routes._deps import RouteDeps
from brain.sheet.store import QTABLE_SUFFIX, SheetNotFoundError, SheetPathError, SheetStore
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

    @router.get("/api/wiki/organizer")
    async def wiki_organizer_status(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Wiki is loopback-only.")
        organizer = getattr(deps.hub, "wiki_organizer", None)
        if organizer is None:
            return JSONResponse({"status": "disabled"})
        backend = getattr(organizer, "backend", None)
        if backend is None or not hasattr(backend, "wiki_organize_status"):
            return JSONResponse({"status": "unavailable"})
        return JSONResponse(await backend.wiki_organize_status())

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

    # ------------------------------------------------- Workspace Trash & Backup
    def _sheet_store() -> SheetStore:
        wiki_store = _store()
        return SheetStore(wiki_store.root / "sheets")

    @router.get("/api/workspace/trash")
    async def workspace_trash_list(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Trash is loopback-only.")
        wiki_items = _store().list_trash()
        sheet_items = _sheet_store().list_trash()
        combined = sorted(
            wiki_items + sheet_items,
            key=lambda item: float(item.get("deleted_at") or 0.0),
            reverse=True,
        )
        return JSONResponse({"items": combined, "count": len(combined)})

    @router.post("/api/workspace/trash/restore")
    async def workspace_trash_restore(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Trash is loopback-only.")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be an object.")
        kind = str(body.get("kind") or "").strip().lower()
        trash_name = str(body.get("trash_name") or "").strip()
        if kind not in ("doc", "sheet") or not trash_name:
            raise HTTPException(status_code=400, detail="kind (doc|sheet) and trash_name are required.")
        try:
            if kind == "doc":
                result = await _store().restore_from_trash(trash_name)
            else:
                result = _sheet_store().restore_from_trash(trash_name)
        except (FileNotFoundError, SheetNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, SheetPathError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result)

    @router.delete("/api/workspace/trash")
    async def workspace_trash_purge(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Trash is loopback-only.")
        kind = str(request.query_params.get("kind") or "").strip().lower()
        trash_name = str(request.query_params.get("trash_name") or "").strip()
        try:
            if kind == "doc":
                result = _store().purge_trash(trash_name or None)
            elif kind == "sheet":
                result = _sheet_store().purge_trash(trash_name or None)
            elif not kind and not trash_name:
                d = _store().purge_trash(None)
                s = _sheet_store().purge_trash(None)
                result = {"purged": int(d.get("purged", 0)) + int(s.get("purged", 0))}
            else:
                raise HTTPException(status_code=400, detail="Unsupported kind.")
        except (FileNotFoundError, SheetNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, SheetPathError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result)

    @router.get("/api/workspace/backup")
    async def workspace_backup_export(request: Request) -> Response:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Backup is loopback-only.")
        wiki_store = _store()
        wiki_store.ensure()
        sheet_store = _sheet_store()
        sheet_store.ensure()

        buf = io.BytesIO()
        doc_count = 0
        sheet_count = 0
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for sub in ("docs", "topics", "Journal", "sources", "assets"):
                base = wiki_store.root / sub
                if not base.is_dir():
                    continue
                for file_path in sorted(base.rglob("*")):
                    if file_path.is_symlink() or not file_path.is_file():
                        continue
                    if file_path.name.startswith("."):
                        continue
                    rel = file_path.relative_to(wiki_store.root).as_posix()
                    zf.write(file_path, arcname=f"wiki/{rel}")
                    if file_path.suffix.lower() == ".md":
                        doc_count += 1

            for file_path in sorted(sheet_store.root.glob(f"*{QTABLE_SUFFIX}")):
                if file_path.is_symlink() or not file_path.is_file():
                    continue
                zf.write(file_path, arcname=f"sheets/{file_path.name}")
                sheet_count += 1

            manifest = {
                "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "docs_count": doc_count,
                "sheets_count": sheet_count,
                "includes_secrets": False,
            }
            zf.writestr(
                "backup_manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2),
            )

        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        filename = f"qimingxing-backup-{stamp}.zip"
        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return router
