from __future__ import annotations

import secrets
from dataclasses import asdict
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps
from brain.memory.trigger_store import TriggerRuleRecord, new_trigger_id
from brain.triggers.adapters.webhook import (
    WEBHOOK_MAX_BODY_BYTES,
    WebhookVerificationError,
)
from brain.triggers.recipes import (
    enable_recipe,
    list_recipes_with_status,
)


def _rule_to_dict(rule: TriggerRuleRecord) -> Dict[str, Any]:
    return asdict(rule)


def build_triggers_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/triggers/recipes")
    async def list_trigger_recipes(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Trigger recipe access is restricted to localhost."
            )
        recipes = await list_recipes_with_status(deps.backend)
        return JSONResponse({"status": "ok", "recipes": recipes})

    @router.post("/api/triggers/recipes/{recipe_id}/enable")
    async def enable_trigger_recipe(recipe_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Trigger recipe enable is restricted to localhost."
            )
        raw_body = await request.body()
        params: Dict[str, Any] = {}
        if raw_body.strip():
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Body must be valid JSON.") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Body must be a JSON object.")
            raw_params = body.get("params")
            if raw_params is not None:
                if not isinstance(raw_params, dict):
                    raise HTTPException(status_code=400, detail="params must be a JSON object.")
                params = raw_params
            else:
                params = {k: v for k, v in body.items() if k != "params"}
        try:
            res = await enable_recipe(
                recipe_id,
                backend=deps.backend,
                params=params,
                connector_registry=deps.connector_registry,
                webhook_secret_store=deps.webhook_secret_store,
                trigger_engine=deps.trigger_engine,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            detail = (
                deps.config.redact_secrets(str(exc))
                if deps.config is not None and hasattr(deps.config, "redact_secrets")
                else str(exc)
            )
            raise HTTPException(status_code=400, detail=detail) from exc

        resp: Dict[str, Any] = {
            "status": "ok",
            "recipe_id": res.recipe.recipe_id,
            "created": res.created,
            "trigger": _rule_to_dict(res.trigger),
        }
        if res.webhook_secret is not None:
            resp["webhook_secret"] = res.webhook_secret
        return JSONResponse(resp, status_code=201 if res.created else 200)

    @router.get("/api/triggers")
    async def list_triggers(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Trigger access is restricted to localhost."
            )
        connector_id = request.query_params.get("connector_id") or None
        status = request.query_params.get("status") or None
        rules = await deps.backend.list_trigger_rules(
            connector_id=connector_id,
            status=status,  # type: ignore[arg-type]
        )
        return JSONResponse(
            {"status": "ok", "triggers": [_rule_to_dict(r) for r in rules]}
        )

    @router.post("/api/triggers")
    async def create_trigger(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Trigger creation is restricted to localhost."
            )
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object.")
        connector_id = str(body.get("connector_id") or "").strip().lower()
        event_type = str(body.get("event_type") or "").strip().lower()
        name = str(body.get("name") or "").strip()
        action_kind = str(body.get("action_kind") or "proactive_notice").strip()
        if not connector_id or not event_type or not name:
            raise HTTPException(
                status_code=400,
                detail="connector_id, event_type, and name are required.",
            )
        if action_kind not in ("proactive_notice", "sheet_row", "worker_task"):
            raise HTTPException(status_code=400, detail="Invalid action_kind.")

        default_tier = "untrusted_external"
        if deps.connector_registry is not None:
            ev_spec = deps.connector_registry.get_event_source(connector_id, event_type)
            if ev_spec is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown event_type '{event_type}' for connector '{connector_id}'.",
                )
            default_tier = ev_spec.default_trust_tier

        tid = new_trigger_id()
        rule = TriggerRuleRecord(
            trigger_id=tid,
            connector_id=connector_id,
            event_type=event_type,
            name=name,
            action_kind=action_kind,  # type: ignore[arg-type]
            source_config=body.get("source_config") if isinstance(body.get("source_config"), dict) else {},
            filter_config=body.get("filter_config") if isinstance(body.get("filter_config"), dict) else {},
            action_config=body.get("action_config") if isinstance(body.get("action_config"), dict) else {},
            trust_tier=str(body.get("trust_tier") or default_tier),
            cooldown_sec=int(body.get("cooldown_sec", 30)),
            max_runs_per_hour=int(body.get("max_runs_per_hour", 20)),
            approval_ttl_sec=int(body.get("approval_ttl_sec", 86400)),
            status="active",
        )
        try:
            saved = await deps.backend.upsert_trigger_rule(rule)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        created_secret: str | None = None
        if connector_id == "webhook" and deps.webhook_secret_store is not None:
            created_secret = secrets.token_hex(32)
            deps.webhook_secret_store.set_secret(tid, created_secret)

        if deps.trigger_engine is not None:
            await deps.trigger_engine.reload_adapters()

        resp: Dict[str, Any] = {"status": "ok", "trigger": _rule_to_dict(saved)}
        if created_secret is not None:
            resp["webhook_secret"] = created_secret
        return JSONResponse(resp, status_code=201)

    @router.patch("/api/triggers/{trigger_id}")
    async def update_trigger(trigger_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Trigger update is restricted to localhost."
            )
        existing = await deps.backend.get_trigger_rule(trigger_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Trigger not found.")
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Body must be a JSON object.")
        new_status = body.get("status")
        if new_status is not None and new_status not in ("active", "paused", "tripped"):
            raise HTTPException(status_code=400, detail="Invalid status.")
        updated = await deps.backend.update_trigger_rule_status(
            trigger_id,
            status=new_status,
            consecutive_rejections=(
                0 if new_status == "active" else None
            ),
        )
        if deps.trigger_engine is not None:
            await deps.trigger_engine.reload_adapters()
        return JSONResponse(
            {"status": "ok", "trigger": _rule_to_dict(updated)}
        )

    @router.delete("/api/triggers/{trigger_id}")
    async def delete_trigger(trigger_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Trigger deletion is restricted to localhost."
            )
        deleted = await deps.backend.delete_trigger_rule(trigger_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Trigger not found.")
        if deps.webhook_secret_store is not None:
            deps.webhook_secret_store.delete_secret(trigger_id)
        if deps.trigger_engine is not None:
            await deps.trigger_engine.reload_adapters()
        return JSONResponse({"status": "ok", "deleted": True})

    @router.get("/api/triggers/{trigger_id}/events")
    async def list_trigger_events(trigger_id: str, request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Trigger audit access is restricted to localhost."
            )
        limit = max(1, min(200, int(request.query_params.get("limit") or 50)))
        events = await deps.backend.list_trigger_events(trigger_id, limit=limit)
        return JSONResponse(
            {"status": "ok", "events": [asdict(ev) for ev in events]}
        )

    @router.post("/api/triggers/webhook/{trigger_id}")
    async def ingest_webhook(trigger_id: str, request: Request) -> JSONResponse:
        if deps.webhook_adapter is None:
            raise HTTPException(status_code=503, detail="Webhook adapter unavailable.")
        raw_body = await request.body()
        if len(raw_body) > WEBHOOK_MAX_BODY_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Webhook payload exceeds {WEBHOOK_MAX_BODY_BYTES} byte limit.",
            )
        try:
            decision = await deps.webhook_adapter.handle_request(
                trigger_id=trigger_id,
                raw_body=raw_body,
                content_type=request.headers.get("content-type", ""),
                timestamp_header=request.headers.get("x-qmx-timestamp", ""),
                signature_header=request.headers.get("x-qmx-signature", ""),
                idempotency_key=request.headers.get("idempotency-key", ""),
                source_identity=request.headers.get("x-qmx-source", "webhook"),
            )
        except WebhookVerificationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return JSONResponse(
            {
                "status": "ok",
                "event_id": decision.event_id,
                "trigger_id": decision.trigger_id,
                "decision": decision.decision,
                "reason": decision.reason,
                "linked_task_id": decision.linked_task_id,
            },
            status_code=decision.http_status,
        )

    return router
