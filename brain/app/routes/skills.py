from __future__ import annotations

import json
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps
from brain.memory.models import MemorySkill


def _skill_payload(skill: MemorySkill) -> Dict[str, Any]:
    def _list(raw: str) -> list[Any]:
        try:
            value = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return []
        return value if isinstance(value, list) else []

    uses = int(skill.success_count) + int(skill.failure_count)
    success_rate = (
        float(skill.success_count) / float(uses) if uses > 0 else 1.0
    )
    return {
        "skill_id": skill.skill_id,
        "name": skill.name,
        "kind": skill.kind,
        "status": skill.status,
        "enabled": skill.status == "active",
        "trigger_intent": skill.trigger_intent,
        "prerequisites": skill.prerequisites,
        "steps": _list(skill.steps_json),
        "anti_patterns": list(skill.anti_patterns),
        "pack_tags": list(skill.pack_tags),
        "success_count": int(skill.success_count),
        "failure_count": int(skill.failure_count),
        "use_count": uses,
        "success_rate": round(success_rate, 4),
        "updated_at": float(skill.updated_at),
        "source": "learned",
        "source_tier": "",
        "overlay": {},
    }


def build_skills_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _check_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Skill access is restricted to localhost.",
            )

    async def _get_skill(skill_id: str) -> MemorySkill:
        if not skill_id or len(skill_id) > 200:
            raise HTTPException(status_code=400, detail="skill_id is required.")
        skill = await deps.backend.get_skill(skill_id)
        if skill is None:
            raise HTTPException(status_code=404, detail="Skill not found.")
        return skill

    @router.get("/api/skills")
    async def list_skills(request: Request) -> JSONResponse:
        _check_loopback(request)
        kind = str(request.query_params.get("kind") or "").strip()
        skills = await deps.backend.list_skills(status=None, limit=200)
        if kind in ("pitfall", "procedure"):
            skills = [skill for skill in skills if skill.kind == kind]
        return JSONResponse(
            {
                "status": "ok",
                "auto_learn": bool(
                    getattr(deps.config.tools.skills, "auto_learn", True)
                ),
                "items": [_skill_payload(skill) for skill in skills],
                # External skills are a P3 capability; keep the UI contract
                # stable so the empty state can explain how they arrive.
                "external": [],
            }
        )

    @router.post("/api/skills/{skill_id}/toggle")
    async def toggle_skill(skill_id: str, request: Request) -> JSONResponse:
        _check_loopback(request)
        skill = await _get_skill(skill_id)
        enabled = not (skill.status == "active")
        try:
            body = await request.json()
        except Exception:
            body = None
        if isinstance(body, dict) and "enabled" in body:
            enabled = bool(body.get("enabled"))
        ok = await deps.backend.update_skill_status(
            skill_id, "active" if enabled else "deprecated"
        )
        if not ok:
            raise HTTPException(status_code=404, detail="Skill not found.")
        updated = await _get_skill(skill_id)
        return JSONResponse(
            {"status": "ok", "enabled": enabled, "item": _skill_payload(updated)}
        )

    @router.delete("/api/skills/{skill_id}")
    async def delete_skill(skill_id: str, request: Request) -> JSONResponse:
        _check_loopback(request)
        ok = await deps.backend.delete_skill(skill_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Skill not found.")
        return JSONResponse({"status": "ok", "deleted": skill_id})

    return router
