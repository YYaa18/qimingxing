from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.app.routes._deps import RouteDeps
from brain.plugins.effects import EffectPolicyError
from brain.plugins.generations import GenerationError
from brain.plugins.kernel import PluginConflictError, PluginNotFoundError, PluginValidationError
from brain.plugins.package import PackageSecurityError
from brain.plugins.secrets import PluginSecretError
from brain.plugins.staging import StagingError


class PreparePluginRequest(BaseModel):
    source: str = Field(min_length=1, max_length=4096)
    owner: str = Field(min_length=1, max_length=128)
    permissions: Optional[Dict[str, Any]] = None


class CommitPluginRequest(BaseModel):
    staging_id: str = Field(min_length=1, max_length=128)
    challenge: str = Field(min_length=1, max_length=512)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    permissions: Dict[str, Any]
    host_version: str = Field(min_length=1, max_length=128)
    owner: str = Field(min_length=1, max_length=128)


class PatchPluginRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    enabled: Optional[bool] = None
    config: Optional[Any] = None
    secrets: Optional[Any] = None
    clear_secrets: List[str] = Field(default_factory=list)


class ReloadPluginRequest(BaseModel):
    expected_revision: Optional[int] = Field(default=None, ge=1)


class RollbackPluginRequest(BaseModel):
    expected_revision: Optional[int] = Field(default=None, ge=1)


def _safe_error(config: Any, exc: Exception) -> str:
    message = str(exc)
    if config is not None and hasattr(config, "redact_secrets"):
        message = config.redact_secrets(message)
    return message


def build_plugins_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _require_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Plugin management is restricted to localhost.",
            )

    def _kernel() -> Any:
        kernel = getattr(deps, "plugin_kernel", None)
        if kernel is None:
            raise HTTPException(status_code=503, detail="Plugin kernel is unavailable.")
        return kernel

    def _raise_http(exc: Exception) -> None:
        if isinstance(exc, PluginNotFoundError):
            raise HTTPException(status_code=404, detail=_safe_error(deps.config, exc)) from exc
        if isinstance(exc, PluginConflictError):
            raise HTTPException(status_code=409, detail=_safe_error(deps.config, exc)) from exc
        if isinstance(
            exc,
            (
                StagingError,
                GenerationError,
                PackageSecurityError,
                PluginSecretError,
                EffectPolicyError,
                PluginValidationError,
            ),
        ):
            raise HTTPException(status_code=400, detail=_safe_error(deps.config, exc)) from exc
        if isinstance(exc, KeyError):
            raise HTTPException(status_code=404, detail=_safe_error(deps.config, exc)) from exc
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail=_safe_error(deps.config, exc)) from exc
        raise HTTPException(status_code=503, detail=_safe_error(deps.config, exc)) from exc

    @router.get("/api/plugins")
    async def list_plugins(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            from brain.hub.builtin_commands import (
                BUILTIN_COMMAND_SPECS,
                list_builtin_command_payloads,
            )

            kernel = _kernel()
            plugins = await kernel.list_plugins()
            commands: list[dict[str, Any]] = []
            seen_names: set[str] = set()
            list_commands = getattr(getattr(kernel, "commands", None), "list_commands", None)
            if callable(list_commands):
                for resolved in list_commands():
                    spec = getattr(resolved, "spec", resolved)
                    name = str(getattr(resolved, "name", getattr(spec, "name", "")) or "").strip().lower()
                    if not name:
                        continue
                    is_core = bool(getattr(resolved, "core", False))
                    fallback_spec = BUILTIN_COMMAND_SPECS.get(name, {}) if is_core else {}
                    description = str(getattr(spec, "description", "") or fallback_spec.get("description") or "")
                    input_hint = str(getattr(spec, "input_hint", "") or fallback_spec.get("input_hint") or "")
                    commands.append(
                        {
                            "name": name,
                            "description": description,
                            "input_hint": input_hint,
                            "risk": getattr(spec, "risk", fallback_spec.get("risk", "safe")),
                            "plugin_id": getattr(resolved, "plugin_id", None),
                            "core": is_core,
                        }
                    )
                    seen_names.add(name)
            for builtin in list_builtin_command_payloads():
                if builtin["name"] not in seen_names:
                    commands.append(builtin)
                    seen_names.add(builtin["name"])
            commands.sort(key=lambda item: (not bool(item.get("core")), str(item.get("name") or "")))
        except Exception as exc:
            _raise_http(exc)
        return JSONResponse({"status": "ok", "plugins": plugins, "commands": commands})

    @router.post("/api/plugins/prepare")
    async def prepare_plugin(
        request: Request,
        body: PreparePluginRequest,
    ) -> JSONResponse:
        _require_loopback(request)
        try:
            prepared = await _kernel().prepare(
                body.source,
                owner=body.owner,
                permissions=body.permissions,
            )
        except Exception as exc:
            _raise_http(exc)
        record = prepared.record
        return JSONResponse(
            {
                "status": "ok",
                "staging": {
                    "staging_id": record.staging_id,
                    "plugin_id": record.plugin_id,
                    "pkg_sha256": record.digest,
                    "total_bytes": record.total_bytes,
                    "permissions": record.permissions,
                    "host_version": record.host_version,
                    "owner": record.owner,
                    "trust_tier": record.trust_tier,
                    "created_at": record.created_at,
                    "expires_at": int(record.expires_at * 1000),
                },
                "challenge": prepared.challenge,
                "revision": int(getattr(_kernel(), "revision", 0)),
            }
        )

    @router.post("/api/plugins/commit")
    async def commit_plugin(
        request: Request,
        body: CommitPluginRequest,
    ) -> JSONResponse:
        _require_loopback(request)
        try:
            plugin = await _kernel().commit(
                body.staging_id,
                body.challenge,
                digest=body.digest,
                permissions=body.permissions,
                host_version=body.host_version,
                owner=body.owner,
            )
        except Exception as exc:
            _raise_http(exc)
        return JSONResponse(
            {
                "status": "ok",
                "plugin": plugin,
                "revision": int(getattr(_kernel(), "revision", 0)),
            }
        )

    @router.patch("/api/plugins/{plugin_id}")
    async def patch_plugin(
        plugin_id: str,
        request: Request,
        body: PatchPluginRequest,
    ) -> JSONResponse:
        _require_loopback(request)
        try:
            plugin = await _kernel().patch_plugin(
                plugin_id,
                expected_revision=body.expected_revision,
                enabled=body.enabled,
                config=body.config,
                secret_values=body.secrets,
                clear_secrets=body.clear_secrets,
            )
        except Exception as exc:
            _raise_http(exc)
        return JSONResponse({"status": "ok", "plugin": plugin})

    @router.post("/api/plugins/{plugin_id}/reload")
    async def reload_plugin(
        plugin_id: str,
        request: Request,
        body: ReloadPluginRequest,
    ) -> JSONResponse:
        _require_loopback(request)
        try:
            plugin = await _kernel().reload_plugin(
                plugin_id,
                expected_revision=body.expected_revision,
            )
        except Exception as exc:
            _raise_http(exc)
        return JSONResponse({"status": "ok", "plugin": plugin})

    @router.post("/api/plugins/{plugin_id}/rollback")
    async def rollback_plugin(
        plugin_id: str,
        request: Request,
        body: RollbackPluginRequest,
    ) -> JSONResponse:
        _require_loopback(request)
        try:
            plugin = await _kernel().rollback_plugin(
                plugin_id,
                expected_revision=body.expected_revision,
            )
        except Exception as exc:
            _raise_http(exc)
        return JSONResponse({"status": "ok", "plugin": plugin})

    @router.delete("/api/plugins/{plugin_id}")
    async def uninstall_plugin(
        plugin_id: str,
        request: Request,
        expected_revision: Optional[int] = Query(default=None, ge=1),
    ) -> JSONResponse:
        _require_loopback(request)
        try:
            await _kernel().uninstall_plugin(
                plugin_id,
                expected_revision=expected_revision,
            )
        except Exception as exc:
            _raise_http(exc)
        return JSONResponse({"status": "ok", "plugin_id": plugin_id})

    return router
