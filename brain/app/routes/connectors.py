from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps


def build_connectors_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    def _safe_error(exc: Exception) -> str:
        raw = str(exc)
        if deps.config is not None and hasattr(deps.config, "redact_secrets"):
            return deps.config.redact_secrets(raw)
        return raw

    @router.get("/api/connectors")
    async def list_connectors(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Connector access is restricted to localhost."
            )
        if deps.connector_bridge is not None:
            enriched = await deps.connector_bridge.list_enriched_views()
            return JSONResponse({"status": "ok", "connectors": enriched})
        if deps.connector_registry is None:
            return JSONResponse({"status": "ok", "connectors": []})
        views = await deps.connector_registry.list_views()
        return JSONResponse(
            {"status": "ok", "connectors": [v.to_dict() for v in views]}
        )

    @router.post("/api/connectors/{connector_id}/toggle")
    async def toggle_connector(connector_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Connector control is restricted to localhost."
            )
        if deps.connector_registry is None:
            raise HTTPException(status_code=503, detail="Connector registry unavailable.")
        body = await request.json()
        if not isinstance(body, dict) or "enabled" not in body:
            raise HTTPException(status_code=400, detail="Missing boolean 'enabled' field.")
        settings = body.get("settings")
        if settings is not None and not isinstance(settings, dict):
            raise HTTPException(status_code=400, detail="'settings' must be a JSON object.")
        try:
            if deps.connector_bridge is not None:
                view = await deps.connector_bridge.sync_connector_runtime(
                    connector_id,
                    enabled=bool(body.get("enabled")),
                    settings=settings,
                )
                payload = await deps.connector_bridge.enrich_view(view)
            else:
                view = await deps.connector_registry.set_enabled(
                    connector_id,
                    bool(body.get("enabled")),
                    settings=settings,
                )
                payload = view.to_dict()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=_safe_error(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_safe_error(exc)) from exc
        if deps.trigger_engine is not None:
            await deps.trigger_engine.reload_adapters()
        return JSONResponse({"status": "ok", "connector": payload})

    @router.post("/api/connectors/{connector_id}/authorize")
    async def authorize_connector(connector_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Connector authorization is restricted to localhost."
            )
        if deps.connector_bridge is None:
            raise HTTPException(status_code=503, detail="Connector runtime bridge unavailable.")
        try:
            result = await deps.connector_bridge.authorize_connector(connector_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=_safe_error(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_safe_error(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=_safe_error(exc)) from exc
        return JSONResponse(result)

    return router
