from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.app.routes._deps import RouteDeps
from brain.plugin_store import PluginStore, PluginStoreError, PluginStoreUnavailable


class PrepareStorePluginRequest(BaseModel):
    plugin_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,127}$")
    version: str = Field(min_length=1, max_length=128)


def build_plugin_store_router(*, deps: RouteDeps, store: PluginStore | None = None) -> APIRouter:
    router = APIRouter()

    def _require_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(status_code=403, detail="Plugin store is restricted to localhost.")

    def _kernel() -> Any:
        kernel = getattr(deps, "plugin_kernel", None)
        if kernel is None:
            raise HTTPException(status_code=503, detail="Plugin kernel is unavailable.")
        return kernel

    def _store() -> Any:
        if store is not None:
            return store
        config = getattr(getattr(deps, "config", None), "tools", None)
        store_config = getattr(config, "plugin_store", None)
        if store_config is None:
            raise HTTPException(status_code=503, detail="Plugin store configuration is unavailable.")
        return PluginStore(store_config, kernel=_kernel())

    def _raise_http(exc: Exception) -> None:
        redact = getattr(deps.config, "redact_secrets", None)
        message = str(exc)
        if callable(redact):
            message = redact(message)
        if isinstance(exc, PluginStoreUnavailable):
            raise HTTPException(status_code=503, detail=message) from exc
        if isinstance(exc, PluginStoreError):
            raise HTTPException(status_code=400, detail=message) from exc
        raise HTTPException(status_code=503, detail=message) from exc

    @router.get("/api/plugin-store/catalog")
    async def get_catalog(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            return JSONResponse(await _store().catalog_response())
        except Exception as exc:
            _raise_http(exc)

    @router.post("/api/plugin-store/refresh")
    async def refresh_catalog(request: Request) -> JSONResponse:
        _require_loopback(request)
        try:
            return JSONResponse(await _store().catalog_response(force=True))
        except Exception as exc:
            _raise_http(exc)

    @router.post("/api/plugin-store/prepare")
    async def prepare_store_plugin(request: Request, body: PrepareStorePluginRequest) -> JSONResponse:
        _require_loopback(request)
        try:
            return JSONResponse(await _store().prepare(body.plugin_id, body.version))
        except Exception as exc:
            _raise_http(exc)

    return router
