from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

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
        "read_only": False,
        "user_invocable": skill.status == "active",
        "argument_hint": "",
        "compatibility": "managed",
        "fingerprint": "",
        "integrity_ok": True,
        "security_risk_level": "low",
        "security_blocked": False,
        "path": "",
        "overlay": {},
    }


def _external_payload(item: Dict[str, Any]) -> Dict[str, Any]:
    telemetry = item.get("telemetry") or {}
    uses = int(telemetry.get("uses") or 0)
    first_pass = int(telemetry.get("critic_first_pass") or 0)
    status = str(item.get("status") or "staged")
    scan = item.get("security_scan") if isinstance(item.get("security_scan"), dict) else {}
    findings = scan.get("findings") if isinstance(scan.get("findings"), list) else []
    return {
        "skill_id": item.get("skill_id"),
        "name": item.get("name"),
        "kind": "procedure",
        "status": status,
        "enabled": status == "active",
        "trigger_intent": item.get("description") or "",
        "description": item.get("description") or "",
        "prerequisites": "",
        "steps": [],
        "anti_patterns": [],
        "pack_tags": list(item.get("pack_tags") or []),
        "success_count": first_pass,
        "failure_count": int(telemetry.get("failures") or 0),
        "use_count": uses,
        "success_rate": round(first_pass / uses, 4) if uses else 1.0,
        "updated_at": float(item.get("updated_at") or 0.0),
        "source": "external",
        "source_tier": f"Tier {item.get('source_tier') or item.get('tier') or 'A'}",
        "source_url": str(item.get("source_url") or ""),
        "overlay": item.get("overlay") or {},
        "telemetry": telemetry,
        "last_used_at": float(telemetry.get("last_used_at") or 0.0),
        "reworks": int(telemetry.get("reworks") or 0),
        "avg_steps": float(telemetry.get("avg_steps") or 0.0),
        "security": {
            "risk_level": str(scan.get("risk_level") or "low"),
            "blocked": bool(
                scan.get("blocked")
                or str(scan.get("risk_level") or "") == "blocked"
                or not scan.get("passed", True)
            ),
            "findings_count": len(findings),
            "rule_summary": str(scan.get("rule_summary") or ""),
        },
        "path": item.get("path") or "",
        "integrity_ok": bool(item.get("integrity_ok")),
        "read_only": False,
        "user_invocable": status == "active",
        "argument_hint": "",
        "compatibility": "external",
        "fingerprint": "",
        "security_risk_level": str(scan.get("risk_level") or "low"),
        "security_blocked": bool(
            scan.get("blocked")
            or str(scan.get("risk_level") or "") == "blocked"
            or not scan.get("passed", True)
        ),
    }


def _external_store(deps: RouteDeps) -> Any:
    return getattr(deps, "external_skill_store", None)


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
        if skill_id.startswith("compat:"):
            raise HTTPException(status_code=409, detail="Client skills are read-only.")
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
        skills = [
            skill for skill in skills if not skill.skill_id.startswith("ext_")
        ]
        if kind in ("pitfall", "procedure"):
            skills = [skill for skill in skills if skill.kind == kind]
        store = _external_store(deps)
        external: List[Dict[str, Any]] = []
        if store is not None:
            try:
                external = [
                    _external_payload(item)
                    for item in store.list_installed(limit=200)
                ]
            except Exception:
                external = []
        catalog = getattr(deps, "client_skill_catalog", None)
        compat_cfg = getattr(deps.config.tools, "compat_skills", None)
        compat_enabled = bool(getattr(compat_cfg, "enabled", True))
        compat_extra_roots = list(getattr(compat_cfg, "extra_readonly_roots", []) or [])
        compat_disabled_ids = list(getattr(compat_cfg, "disabled_skill_ids", []) or [])
        client_skills: List[Dict[str, Any]] = []
        if catalog is not None and compat_enabled:
            try:
                client_skills = catalog.list_metadata(
                    force=True,
                    include_non_invocable=True,
                    include_disabled=True,
                )
            except Exception:
                client_skills = []
        return JSONResponse(
            {
                "status": "ok",
                "auto_learn": bool(
                    getattr(deps.config.tools.skills, "auto_learn", True)
                ),
                "items": [_skill_payload(skill) for skill in skills],
                "external": external,
                "compat_enabled": compat_enabled,
                "compat_extra_roots": compat_extra_roots,
                "compat_disabled_ids": compat_disabled_ids,
                "client_skills": client_skills,
            }
        )

    @router.get("/api/skills/discover")
    async def discover_client_skills(request: Request) -> JSONResponse:
        _check_loopback(request)
        catalog = getattr(deps, "client_skill_catalog", None)
        client_items: List[Dict[str, Any]] = []
        if catalog is not None:
            try:
                client_items = catalog.list_metadata(force=True)
            except Exception:
                client_items = []
        skills = await deps.backend.list_skills(status=None, limit=200)
        managed = [
            {
                **_skill_payload(skill),
                "source": "local",
                "read_only": False,
                "user_invocable": skill.status == "active",
                "argument_hint": "",
                "compatibility": "managed",
                "fingerprint": "",
                "path": "",
            }
            for skill in skills
            if not skill.skill_id.startswith("ext_")
        ]
        store = _external_store(deps)
        external = []
        if store is not None:
            try:
                external = [
                    {**_external_payload(item), "source": "managed", "read_only": False,
                     "user_invocable": item.get("status") == "active",
                     "argument_hint": "", "compatibility": "external", "fingerprint": "",
                     "path": item.get("path") or ""}
                    for item in store.list_installed(limit=200)
                ]
            except Exception:
                external = []
        return JSONResponse({"status": "ok", "items": [*managed, *external, *client_items]})

    @router.post("/api/skills/{skill_id}/toggle")
    async def toggle_skill(skill_id: str, request: Request) -> JSONResponse:
        _check_loopback(request)
        if skill_id.startswith("compat:"):
            raise HTTPException(status_code=409, detail="Client skills are read-only.")
        try:
            body = await request.json()
        except Exception:
            body = None
        enabled: Optional[bool] = None
        if isinstance(body, dict) and "enabled" in body:
            enabled = bool(body.get("enabled"))
        store = _external_store(deps)
        if store is not None and skill_id.startswith("ext_"):
            current = None
            for item in store.list_installed(limit=200):
                if item.get("skill_id") == skill_id:
                    current = item
                    break
            if current is None:
                raise HTTPException(status_code=404, detail="Skill not found.")
            target = (
                enabled
                if enabled is not None
                else current.get("status") != "active"
            )
            item = await store.set_status(
                skill_id, "active" if target else "disabled"
            )
            return JSONResponse(
                {
                    "status": "ok",
                    "enabled": target,
                    "item": _external_payload(item),
                }
            )
        skill = await _get_skill(skill_id)
        if enabled is None:
            enabled = not (skill.status == "active")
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
        if skill_id.startswith("compat:"):
            raise HTTPException(status_code=409, detail="Client skills are read-only.")
        store = _external_store(deps)
        if store is not None and skill_id.startswith("ext_"):
            try:
                await store.uninstall(skill_id)
            except Exception as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            return JSONResponse({"status": "ok", "deleted": skill_id})
        ok = await deps.backend.delete_skill(skill_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Skill not found.")
        return JSONResponse({"status": "ok", "deleted": skill_id})

    @router.post("/api/skills/{skill_id}/revalidate")
    async def revalidate_skill(skill_id: str, request: Request) -> JSONResponse:
        _check_loopback(request)
        if skill_id.startswith("compat:"):
            raise HTTPException(status_code=409, detail="Client skills are read-only.")
        store = _external_store(deps)
        if store is None or not skill_id.startswith("ext_"):
            raise HTTPException(status_code=404, detail="External skill not found.")
        try:
            item = await store.revalidate(skill_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(
            {"status": "ok", "item": _external_payload(item)}
        )

    @router.post("/api/skills/{skill_id}/overlay/reset")
    async def reset_skill_overlay(skill_id: str, request: Request) -> JSONResponse:
        _check_loopback(request)
        if skill_id.startswith("compat:"):
            raise HTTPException(status_code=409, detail="Client skills are read-only.")
        store = _external_store(deps)
        if store is None or not skill_id.startswith("ext_"):
            raise HTTPException(status_code=404, detail="External skill not found.")
        try:
            item = await store.reset_overlay(skill_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(
            {"status": "ok", "item": _external_payload(item)}
        )

    return router
