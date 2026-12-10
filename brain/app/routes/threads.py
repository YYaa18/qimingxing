from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.app.routes._deps import RouteDeps
from brain.memory.models import MessageRecord, new_thread_id, normalize_thread_id


class CreateThreadRequest(BaseModel):
    thread_id: Optional[str] = None
    title: str = ""


class PatchThreadRequest(BaseModel):
    title: Optional[str] = None
    archived: Optional[bool] = None


def _pair_messages_into_turns(messages: List[MessageRecord]) -> List[Dict[str, Any]]:
    """Collapse chronological L1 messages into UI-ready user/assistant turn pairs."""
    turns: List[Dict[str, Any]] = []
    by_turn_id: Dict[str, Dict[str, Any]] = {}

    for msg in messages:
        tid = (msg.turn_id or "").strip()
        if msg.role == "user":
            turn_key = tid or f"msg_{msg.msg_id}"
            turn_obj: Dict[str, Any] = {
                "turn_id": tid or turn_key,
                "prompt": msg.content,
                "answer": "",
                "created_at": msg.created_at,
                "updated_at": msg.created_at,
                "sources": [],
                "media": [],
                "cards": [],
            }
            turns.append(turn_obj)
            if tid:
                by_turn_id[tid] = turn_obj
        elif msg.role == "assistant":
            target: Optional[Dict[str, Any]] = None
            if tid and tid in by_turn_id:
                target = by_turn_id[tid]
            elif turns and not turns[-1]["answer"]:
                target = turns[-1]

            if target is not None:
                if target["answer"]:
                    target["answer"] = f"{target['answer']}\n\n{msg.content}"
                else:
                    target["answer"] = msg.content
                target["updated_at"] = max(float(target["updated_at"]), msg.created_at)
                if msg.sources:
                    target["sources"] = list(msg.sources)
                if msg.media:
                    target["media"] = list(msg.media)
                if msg.cards:
                    target["cards"] = list(msg.cards)
            else:
                turn_key = tid or f"msg_{msg.msg_id}"
                turns.append(
                    {
                        "turn_id": tid or turn_key,
                        "prompt": "",
                        "answer": msg.content,
                        "created_at": msg.created_at,
                        "updated_at": msg.created_at,
                        "sources": list(msg.sources or []),
                        "media": list(msg.media or []),
                        "cards": list(msg.cards or []),
                    }
                )
    return turns


def build_threads_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _require_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Conversation thread API is restricted to localhost.",
            )

    @router.get("/api/threads")
    async def list_threads(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        include_archived: bool = Query(default=False),
        include_ephemeral: bool = Query(default=False),
    ) -> JSONResponse:
        _require_loopback(request)
        items = await deps.backend.list_session_summaries(
            limit=limit,
            include_archived=include_archived,
            include_ephemeral=include_ephemeral,
        )
        return JSONResponse({"threads": items})

    @router.post("/api/threads")
    async def create_thread(
        request: Request,
        body: CreateThreadRequest,
    ) -> JSONResponse:
        _require_loopback(request)
        tid = normalize_thread_id(body.thread_id) or new_thread_id()
        rec = await deps.backend.get_or_create_session(
            tid,
            title=body.title,
            reactivate=True,
        )
        return JSONResponse(
            {
                "thread_id": rec.session_id,
                "title": rec.title or "新对话",
                "status": rec.status,
                "started_at": rec.started_at,
                "updated_at": rec.updated_at,
                "rolling_summary": rec.rolling_summary,
            }
        )

    @router.get("/api/threads/{thread_id}")
    async def get_thread_history(
        request: Request,
        thread_id: str,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> JSONResponse:
        _require_loopback(request)
        cleaned = normalize_thread_id(thread_id)
        if not cleaned:
            raise HTTPException(status_code=400, detail="Invalid thread_id.")
        session = await deps.backend.get_session(cleaned)
        if session is None:
            raise HTTPException(status_code=404, detail="Thread not found.")
        msgs = await deps.backend.get_messages(cleaned, limit=limit)
        turns = _pair_messages_into_turns(msgs)
        derived_title = session.title.strip() if session.title else ""
        if not derived_title and turns:
            first_prompt = str(turns[0].get("prompt") or "").strip()
            derived_title = first_prompt.splitlines()[0][:36] if first_prompt else "新对话"
        return JSONResponse(
            {
                "thread_id": session.session_id,
                "title": derived_title or "新对话",
                "status": session.status,
                "started_at": session.started_at,
                "updated_at": session.updated_at,
                "rolling_summary": session.rolling_summary,
                "turn_count": len(turns),
                "turns": turns,
            }
        )

    @router.patch("/api/threads/{thread_id}")
    async def patch_thread(
        request: Request,
        thread_id: str,
        body: PatchThreadRequest,
    ) -> JSONResponse:
        _require_loopback(request)
        cleaned = normalize_thread_id(thread_id)
        if not cleaned:
            raise HTTPException(status_code=400, detail="Invalid thread_id.")
        session = await deps.backend.get_session(cleaned)
        if session is None:
            raise HTTPException(status_code=404, detail="Thread not found.")
        if body.title is not None:
            updated = await deps.backend.update_session_title(cleaned, body.title)
            if updated is not None:
                session = updated
        if body.archived is not None:
            updated = await deps.backend.archive_session(cleaned, archived=body.archived)
            if updated is not None:
                session = updated
            if body.archived:
                deps.hub.context_builder.invalidate_l1_snapshot(cleaned)
        return JSONResponse(
            {
                "thread_id": session.session_id,
                "title": session.title or "新对话",
                "status": session.status,
                "started_at": session.started_at,
                "updated_at": session.updated_at,
                "rolling_summary": session.rolling_summary,
            }
        )

    return router
