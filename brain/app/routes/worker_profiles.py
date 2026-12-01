from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps
from brain.skills.profile_merge import (
    SKILL_VISIBILITIES,
    ProfileValidationError,
    project_profile,
    validate_components,
)
from brain.skills.profile_store import WorkerProfile, WorkerProfileStore
from brain.skills.redaction_gate import RedactionError
from brain.worker import WORKER_PACK_TOOLS, WorkerMandate

logger = logging.getLogger("qimingxing.routes.worker_profiles")

_MAX_BODY_BYTES = 256 * 1024


def _config_for(deps: RouteDeps) -> Any:
    hub = getattr(deps, "hub", None)
    return getattr(hub, "config", None) or deps.config


def _store(deps: RouteDeps) -> WorkerProfileStore:
    return WorkerProfileStore(_config_for(deps).tools.worker_profiles)


def _summary(profile: WorkerProfile, default_id: str) -> Dict[str, Any]:
    components = profile.components
    packs = components.get("packs_and_tools") or {}
    skills = components.get("skills") or {}
    integrations = components.get("integrations") or {}
    verifier = components.get("verifier") or {}
    narrowing = packs.get("argument_narrowing") or {}
    return {
        "profile_id": profile.profile_id,
        "name": profile.name,
        "description": profile.description,
        "version": profile.version,
        "source": profile.source,
        "seed": profile.seed,
        "is_default": profile.profile_id == default_id,
        "summary": {
            "allowed_packs": list(packs.get("allowed_packs") or []),
            "enabled_tools": list(packs.get("enable_tools") or []),
            "disabled_tools": list(packs.get("disable_tools") or []),
            "argument_narrowing_tools": sorted(narrowing),
            "skill_visibility": str(skills.get("visibility") or "inherit"),
            "pinned_skills": list(skills.get("pinned_skill_ids") or []),
            "mcp_servers": list(integrations.get("mcp_servers") or []),
            "verifier_criteria": list(verifier.get("acceptance_criteria") or []),
        },
    }


def _detail(profile: WorkerProfile, default_id: str) -> Dict[str, Any]:
    payload = _summary(profile, default_id)
    payload["components"] = profile.components
    return payload


async def _json_body(request: Request) -> Dict[str, Any]:
    raw = await request.body()
    if len(raw) > _MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="WorkerProfile 请求体过大")
    try:
        value = json.loads(raw or b"{}")
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="请求体必须是合法 JSON") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="请求体必须是对象")
    return value


def _raise_mapped(exc: Exception) -> None:
    if isinstance(exc, RedactionError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, ProfileValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, (TypeError, ValueError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.exception("WorkerProfile route failed")
    raise HTTPException(status_code=500, detail="WorkerProfile 读写失败") from exc


def build_worker_profiles_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _check_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="WorkerProfile access is restricted to localhost.",
            )

    @router.get("/api/worker_profiles/options")
    async def profile_options(request: Request) -> JSONResponse:
        _check_loopback(request)
        tools = {tool for tools in WORKER_PACK_TOOLS.values() for tool in tools}
        tools.update({"ask_user", "plan_update"})
        return JSONResponse(
            {
                "status": "ok",
                "packs": sorted(WORKER_PACK_TOOLS),
                "tools": sorted(tools),
                "skill_visibilities": sorted(SKILL_VISIBILITIES),
                "browser_modes": ["isolated", "live"],
            }
        )

    @router.get("/api/worker_profiles")
    async def list_profiles(request: Request) -> JSONResponse:
        _check_loopback(request)
        config = _config_for(deps).tools.worker_profiles
        store = _store(deps)
        try:
            profiles, invalid = store.list_profiles_with_errors()
        except Exception as exc:
            _raise_mapped(exc)
            raise AssertionError("unreachable")
        default_id = str(config.default_profile_id or "").strip()
        return JSONResponse(
            {
                "status": "ok",
                "enabled": bool(config.enabled),
                "default_profile_id": default_id,
                "allow_shared_import": bool(config.allow_shared_import),
                "root_dir": str(config.root_dir),
                "items": [_summary(profile, default_id) for profile in profiles],
                "invalid": invalid,
            }
        )

    @router.post("/api/worker_profiles/validate")
    async def validate_profile(request: Request) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        store = _store(deps)
        try:
            components = body.get("components")
            if components is None:
                profile_id = str(body.get("profile_id") or "").strip()
                if not profile_id:
                    raise ProfileValidationError("需要 components 或 profile_id")
                components = store.load(profile_id).components
            clean = validate_components(components)
            project_profile(
                "__validate__",
                clean,
                WorkerMandate(),
                enforce_escalation=False,
            )
        except Exception as exc:
            _raise_mapped(exc)
            raise AssertionError("unreachable")
        return JSONResponse({"status": "ok", "valid": True})

    @router.get("/api/worker_profiles/{profile_id}")
    async def get_profile(request: Request, profile_id: str) -> JSONResponse:
        _check_loopback(request)
        store = _store(deps)
        config = _config_for(deps).tools.worker_profiles
        try:
            profile = store.load(profile_id)
        except ProfileValidationError as exc:
            status = 404 if "不存在" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        except Exception as exc:
            _raise_mapped(exc)
            raise AssertionError("unreachable")
        return JSONResponse(
            {
                "status": "ok",
                "item": _detail(profile, str(config.default_profile_id or "")),
            }
        )

    @router.put("/api/worker_profiles/{profile_id}")
    async def save_profile(request: Request, profile_id: str) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        store = _store(deps)
        config = _config_for(deps).tools.worker_profiles
        try:
            body_id = str(body.get("profile_id") or "").strip()
            if body_id and body_id != profile_id:
                raise ProfileValidationError("请求路径与 profile_id 不一致")
            existing: Optional[WorkerProfile] = None
            try:
                existing = store.load(profile_id)
            except ProfileValidationError:
                existing = None
            components = body.get("components")
            if components is None:
                components = existing.components if existing is not None else {}
            version_raw = body.get("version")
            if version_raw is None:
                version = (existing.version + 1) if existing is not None else 1
            else:
                version = int(version_raw)
            profile = store.save_profile(
                profile_id,
                components,
                name=str(body.get("name") or (existing.name if existing else profile_id)),
                description=str(
                    body.get("description")
                    or (existing.description if existing else "")
                ),
                version=version,
            )
        except Exception as exc:
            _raise_mapped(exc)
            raise AssertionError("unreachable")
        return JSONResponse(
            {
                "status": "ok",
                "item": _detail(profile, str(config.default_profile_id or "")),
            }
        )

    @router.delete("/api/worker_profiles/{profile_id}")
    async def delete_profile(request: Request, profile_id: str) -> JSONResponse:
        _check_loopback(request)
        store = _store(deps)
        try:
            store.delete_profile(profile_id)
        except ProfileValidationError as exc:
            detail = str(exc)
            status = 409 if "内置" in detail else 404
            raise HTTPException(status_code=status, detail=detail) from exc
        except Exception as exc:
            _raise_mapped(exc)
            raise AssertionError("unreachable")
        return JSONResponse({"status": "ok", "deleted": profile_id})

    @router.get("/api/worker_profiles/{profile_id}/export")
    async def export_profile(request: Request, profile_id: str) -> JSONResponse:
        _check_loopback(request)
        store = _store(deps)
        try:
            payload = store.export_profile(profile_id)
        except ProfileValidationError as exc:
            status = 404 if "不存在" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        except Exception as exc:
            _raise_mapped(exc)
            raise AssertionError("unreachable")
        return JSONResponse({"status": "ok", "profile": payload})

    @router.post("/api/worker_profiles/import")
    async def import_profile(request: Request) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        store = _store(deps)
        config = _config_for(deps).tools.worker_profiles
        raw = body.get("profile")
        payload = raw if isinstance(raw, dict) else body
        try:
            profile = store.import_profile(payload)
        except Exception as exc:
            _raise_mapped(exc)
            raise AssertionError("unreachable")
        return JSONResponse(
            {
                "status": "ok",
                "item": _detail(
                    profile, str(config.default_profile_id or "")
                ),
            }
        )

    return router
