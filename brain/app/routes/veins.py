from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps
from brain.sheet.store import SheetStore
from brain.veins.store import (
    VeinNotFoundError,
    VeinStore,
    VeinValidationError,
    resolve_veins_db_path,
)

logger = logging.getLogger("qimingxing.veins.api")

_VIRTUAL_FOLDER_SPACE_LABELS = {
    "docs": "文档",
    "sheets": "表格",
    "conversations": "对话",
    "artifacts": "产物",
}


def _default_virtual_folders_path() -> Path:
    return (
        Path.home()
        / "Library"
        / "Application Support"
        / "Qimingxing"
        / "virtual_folders.json"
    )


def _read_virtual_folders(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    target = path or _default_virtual_folders_path()
    if not target.exists():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, dict):
        return []
    folders = raw.get("folders") or []
    item_map = raw.get("itemFolderMap") or {}
    counts: Dict[str, int] = {}
    if isinstance(item_map, dict):
        for fid in item_map.values():
            if isinstance(fid, str):
                counts[fid] = counts.get(fid, 0) + 1

    items: List[Dict[str, Any]] = []
    for f in folders:
        if not isinstance(f, dict):
            continue
        fid = str(f.get("id") or "").strip()
        name = str(f.get("name") or "").strip()
        space = str(f.get("space") or "docs").strip()
        if not fid or not name:
            continue
        space_label = _VIRTUAL_FOLDER_SPACE_LABELS.get(space, space)
        cnt = counts.get(fid, 0)
        items.append(
            {
                "id": f"folder:{fid}",
                "kind": "folder",
                "title": name,
                "path": f"工作区/{space_label}/{name}",
                "sub": f"{space_label}文件夹 · {cnt} 项",
                "resource_ref": {
                    "type": "folder",
                    "id": f"folder:{fid}",
                    "path": f"工作区/{space_label}/{name}",
                },
            }
        )
    return items


def build_veins_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _guard(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Veins API is loopback-only.")

    def _store() -> VeinStore:
        store = getattr(deps, "vein_store", None)
        if store is None:
            store = VeinStore(resolve_veins_db_path(deps.config))
            deps.vein_store = store
        return store

    async def _json_body(request: Request) -> Dict[str, Any]:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be a JSON object.")
        return body

    # ------------------------------------------------------------------
    # Global Library / Search / Context endpoints (must precede /{map_id})
    # ------------------------------------------------------------------

    @router.get("/api/veins/library")
    async def veins_library(request: Request) -> JSONResponse:
        """Aggregate workspace folders, sheets, docs/topics, chats and artifacts."""
        _guard(request)
        kind_filter = str(request.query_params.get("kind") or "all").strip().lower()
        query = str(request.query_params.get("q") or "").strip().lower()
        map_id = str(request.query_params.get("map_id") or "").strip()

        mounted_branch_by_key: Dict[str, str] = {}
        if map_id:
            try:
                m = _store().get_map(map_id)
                branch_titles = {
                    n["id"]: n["title"] for n in m["nodes"] if n["node_role"] == "branch"
                }
                for n in m["nodes"]:
                    ref = n.get("resource_ref")
                    if not isinstance(ref, dict):
                        continue
                    b_title = branch_titles.get(str(n.get("parent_id") or ""), "已挂载")
                    for k in ("id", "path"):
                        val = str(ref.get(k) or "").strip()
                        if val:
                            mounted_branch_by_key[val] = b_title
            except VeinNotFoundError:
                pass

        items: List[Dict[str, Any]] = []

        # 1. Virtual folders (first-class citizens)
        if kind_filter in ("all", "folder"):
            items.extend(_read_virtual_folders())

        # 2. Smart Sheets
        if kind_filter in ("all", "sheet"):
            try:
                sheets_root = Path(str(deps.config.wiki.root_dir)).expanduser() / "sheets"
                if sheets_root.exists():
                    for s in SheetStore(sheets_root).list_tables():
                        path = str(s.get("path") or "")
                        title = str(s.get("title") or path)
                        row_cnt = int(s.get("row_count") or 0)
                        col_cnt = int(s.get("column_count") or 0)
                        items.append(
                            {
                                "id": f"sheet:{path}",
                                "kind": "sheet",
                                "title": title,
                                "path": f"表格/{path}",
                                "sub": f"智能表 · {row_cnt} 行 · {col_cnt} 列",
                                "resource_ref": {
                                    "type": "live_sheet",
                                    "id": path,
                                    "path": path,
                                },
                            }
                        )
            except Exception as exc:
                logger.debug("veins_library sheets scan skipped: %s", exc)

        # 3. Live Docs & Wiki Topics
        if kind_filter in ("all", "doc"):
            wiki_store = getattr(deps, "wiki_store", None)
            if wiki_store is not None and deps.config.wiki.enabled:
                for wk in ("doc", "topic"):
                    try:
                        pages = await wiki_store.list_pages(kind=wk, limit=120)
                        for p in pages:
                            path = str(p.get("path") or "")
                            title = str(p.get("title") or path)
                            summary = str(p.get("summary") or "").strip()
                            label = "活文档" if wk == "doc" else "主题库"
                            items.append(
                                {
                                    "id": f"doc:{path}",
                                    "kind": "doc",
                                    "title": title,
                                    "path": path,
                                    "sub": f"{label}" + (f" · {summary[:48]}" if summary else ""),
                                    "summary": summary[:200],
                                    "resource_ref": {
                                        "type": "live_doc" if wk == "doc" else "topic",
                                        "id": path,
                                        "path": path,
                                    },
                                }
                            )
                    except Exception as exc:
                        logger.debug("veins_library wiki(%s) scan skipped: %s", wk, exc)

        # 4. Conversations / Work History
        if kind_filter in ("all", "chat"):
            backend = getattr(deps, "backend", None)
            if backend is not None and hasattr(backend, "list_work_history"):
                try:
                    logs = await backend.list_work_history(limit=40)
                    seen_titles: set[str] = set()
                    for rec in logs:
                        wid = str(getattr(rec, "work_id", "") or "")
                        prompt = str(getattr(rec, "user_prompt", "") or "").strip()
                        summary = str(getattr(rec, "summary", "") or "").strip()
                        title = (prompt or summary or wid)[:48].replace("\n", " ")
                        if not wid or not title or title in seen_titles:
                            continue
                        seen_titles.add(title)
                        items.append(
                            {
                                "id": f"chat:{wid}",
                                "kind": "chat",
                                "title": title,
                                "path": f"对话/{wid}",
                                "sub": f"历史对话 · {summary[:48]}" if summary else "历史对话记录",
                                "summary": summary[:200],
                                "resource_ref": {
                                    "type": "chat",
                                    "id": wid,
                                    "path": f"chat:{wid}",
                                },
                            }
                        )
                except Exception as exc:
                    logger.debug("veins_library chats scan skipped: %s", exc)

        # 5. Local Artifacts / Files
        if kind_filter in ("all", "file"):
            try:
                artifacts_dir = Path("data/artifacts")
                if artifacts_dir.exists():
                    for p in sorted(
                        artifacts_dir.iterdir(),
                        key=lambda x: x.stat().st_mtime if x.exists() else 0,
                        reverse=True,
                    )[:60]:
                        if p.name.startswith(".") or not p.is_file():
                            continue
                        rel = f"data/artifacts/{p.name}"
                        size_kb = max(1, int(p.stat().st_size / 1024))
                        items.append(
                            {
                                "id": f"file:{rel}",
                                "kind": "file",
                                "title": p.name,
                                "path": rel,
                                "sub": f"附件/产物 · {size_kb} KB",
                                "resource_ref": {
                                    "type": "file",
                                    "id": rel,
                                    "path": rel,
                                },
                            }
                        )
            except Exception as exc:
                logger.debug("veins_library artifacts scan skipped: %s", exc)

        # Annotate mounted state & apply live search query
        filtered: List[Dict[str, Any]] = []
        for item in items:
            ref = item.get("resource_ref") or {}
            mounted_branch = (
                mounted_branch_by_key.get(str(ref.get("id") or ""))
                or mounted_branch_by_key.get(str(ref.get("path") or ""))
                or mounted_branch_by_key.get(str(item.get("id") or ""))
            )
            item["mounted_branch"] = mounted_branch
            if query:
                hay = f"{item.get('title', '')} {item.get('path', '')} {item.get('sub', '')}".lower()
                if query not in hay:
                    continue
            filtered.append(item)

        return JSONResponse({"items": filtered})

    @router.get("/api/veins/search")
    async def veins_search(request: Request) -> JSONResponse:
        _guard(request)
        q = str(request.query_params.get("q") or "").strip()
        try:
            limit = max(1, min(30, int(request.query_params.get("limit") or 12)))
        except ValueError:
            limit = 12
        items = _store().search_veins(q, limit=limit) if q else []
        return JSONResponse({"items": items})

    @router.get("/api/veins/context")
    async def veins_resource_context(request: Request) -> JSONResponse:
        _guard(request)
        resource_id = str(
            request.query_params.get("resource_id")
            or request.query_params.get("path")
            or ""
        ).strip()
        if not resource_id:
            raise HTTPException(status_code=400, detail="resource_id is required.")
        contexts = _store().get_resource_vein_context(resource_id)
        return JSONResponse({"resource_id": resource_id, "contexts": contexts})

    # ------------------------------------------------------------------
    # Maps CRUD
    # ------------------------------------------------------------------

    @router.get("/api/veins")
    async def list_veins(request: Request) -> JSONResponse:
        _guard(request)
        status = request.query_params.get("status")
        q = request.query_params.get("q")
        maps = _store().list_maps(status=status, q=q)
        return JSONResponse({"items": maps})

    @router.post("/api/veins")
    async def create_vein(request: Request) -> JSONResponse:
        _guard(request)
        body = await _json_body(request)
        try:
            created = _store().create_map(
                title=str(body.get("title") or ""),
                desc=str(body.get("desc") or ""),
                note=str(body.get("note") or ""),
                accent=str(body.get("accent") or "cyan"),
                status=str(body.get("status") or "active"),
                initial_branches=body.get("initial_branches"),
            )
        except VeinValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(created, status_code=201)

    @router.get("/api/veins/{map_id}")
    async def get_vein(map_id: str, request: Request) -> JSONResponse:
        _guard(request)
        try:
            return JSONResponse(_store().get_map(map_id))
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.patch("/api/veins/{map_id}")
    async def update_vein(map_id: str, request: Request) -> JSONResponse:
        _guard(request)
        body = await _json_body(request)
        try:
            updated = _store().update_map(map_id, **body)
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except VeinValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(updated)

    @router.delete("/api/veins/{map_id}")
    async def delete_vein(map_id: str, request: Request) -> JSONResponse:
        _guard(request)
        deleted = _store().delete_map(map_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"VeinMap not found: {map_id}")
        return JSONResponse({"deleted": True, "id": map_id})

    @router.post("/api/veins/{map_id}/branches/collapse-all")
    async def collapse_all_branches(map_id: str, request: Request) -> JSONResponse:
        _guard(request)
        body = await _json_body(request)
        collapsed = bool(body.get("collapsed", True))
        try:
            updated = _store().set_all_branches_collapsed(map_id, collapsed)
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(updated)

    # ------------------------------------------------------------------
    # Nodes CRUD & Batch Mount
    # ------------------------------------------------------------------

    @router.post("/api/veins/{map_id}/nodes")
    async def create_node(map_id: str, request: Request) -> JSONResponse:
        _guard(request)
        body = await _json_body(request)
        try:
            node = _store().create_node(
                map_id,
                node_role=str(body.get("node_role") or ""),
                title=str(body.get("title") or ""),
                parent_id=body.get("parent_id"),
                kind=str(body.get("kind") or "custom"),
                resource_ref=body.get("resource_ref"),
                sub=str(body.get("sub") or ""),
                tag=str(body.get("tag") or ""),
                accent=str(body.get("accent") or "cyan"),
                content=str(body.get("content") or ""),
                note=str(body.get("note") or ""),
                collapsed=bool(body.get("collapsed", False)),
                pos_x=body.get("pos_x"),
                pos_y=body.get("pos_y"),
                source_node_ids=body.get("source_node_ids"),
            )
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except VeinValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"node": node, "map": _store().get_map(map_id)}, status_code=201)

    @router.post("/api/veins/{map_id}/nodes/mount")
    async def batch_mount_nodes(map_id: str, request: Request) -> JSONResponse:
        _guard(request)
        body = await _json_body(request)
        parent_id = str(body.get("parent_id") or "").strip()
        resources = body.get("resources")
        if not parent_id or not isinstance(resources, list):
            raise HTTPException(
                status_code=400, detail="parent_id and resources[] are required."
            )
        try:
            created = _store().batch_mount_resources(
                map_id, parent_id=parent_id, resources=resources
            )
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except VeinValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(
            {"created": created, "map": _store().get_map(map_id)}, status_code=201
        )

    @router.patch("/api/veins/{map_id}/nodes/{node_id}")
    async def update_node(map_id: str, node_id: str, request: Request) -> JSONResponse:
        _guard(request)
        body = await _json_body(request)
        try:
            node = _store().update_node(map_id, node_id, **body)
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except VeinValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"node": node, "map": _store().get_map(map_id)})

    @router.delete("/api/veins/{map_id}/nodes/{node_id}")
    async def delete_node(map_id: str, node_id: str, request: Request) -> JSONResponse:
        _guard(request)
        try:
            deleted_ids = _store().delete_node(map_id, node_id)
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse({"deleted_ids": deleted_ids, "map": _store().get_map(map_id)})

    @router.delete("/api/veins/{map_id}/nodes/{node_id}/edges")
    async def clear_node_edges(map_id: str, node_id: str, request: Request) -> JSONResponse:
        _guard(request)
        count = _store().clear_node_edges(map_id, node_id)
        return JSONResponse({"cleared": count, "map": _store().get_map(map_id)})

    # ------------------------------------------------------------------
    # Edges CRUD
    # ------------------------------------------------------------------

    @router.post("/api/veins/{map_id}/edges")
    async def create_edge(map_id: str, request: Request) -> JSONResponse:
        _guard(request)
        body = await _json_body(request)
        try:
            edge = _store().create_edge(
                map_id,
                edge_type=str(body.get("edge_type") or "float_link"),
                source_node_id=str(body.get("source_node_id") or ""),
                target_node_id=str(body.get("target_node_id") or ""),
                label=body.get("label"),
            )
        except VeinNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except VeinValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse({"edge": edge, "map": _store().get_map(map_id)}, status_code=201)

    @router.delete("/api/veins/{map_id}/edges/{edge_id}")
    async def delete_edge(map_id: str, edge_id: str, request: Request) -> JSONResponse:
        _guard(request)
        deleted = _store().delete_edge(map_id, edge_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"VeinEdge not found: {edge_id}")
        return JSONResponse({"deleted": True, "map": _store().get_map(map_id)})

    return router
