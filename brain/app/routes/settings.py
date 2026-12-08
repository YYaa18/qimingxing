from __future__ import annotations

import math
import time
from typing import Any, Dict
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps
from brain.config import AppConfig, get_sanitized_settings, save_settings_to_yaml
from brain.llm_router import probe_provider_connectivity
from brain.model_config_store import (
    ModelStoreConflictError,
    ModelStoreValidationError,
)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(-(2**63), min(2**63 - 1, parsed))


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if math.isfinite(parsed) else default


async def fetch_stepfun_usage(
    config: AppConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Dict[str, Any]:
    provider = config.providers.get("stepfun")
    api_key = (provider.api_key if provider else "") or ""
    if not api_key:
        return {
            "ok": False,
            "error_code": "MISSING_API_KEY",
            "message": "请先配置阶跃星辰 Step Plan API Key",
        }

    base_url = (provider.base_url if provider else "") or "https://api.stepfun.com/step_plan/v1"
    client_kwargs: Dict[str, Any] = {"timeout": httpx.Timeout(8.0, connect=5.0)}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            response = await client.get(
                f"{base_url.rstrip('/')}/usage",
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            )
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "NETWORK_ERROR",
            "message": config.redact_secrets(f"用量查询失败: {type(exc).__name__}"),
        }

    if response.status_code == 401:
        return {
            "ok": False,
            "error_code": "INVALID_API_KEY",
            "message": "Step Plan API Key 无效或已过期",
        }
    if response.status_code >= 400:
        return {
            "ok": False,
            "error_code": f"HTTP_{response.status_code}",
            "message": config.redact_secrets(f"用量查询失败 (HTTP {response.status_code})"),
        }
    try:
        payload = response.json()
    except Exception:
        return {
            "ok": False,
            "error_code": "INVALID_RESPONSE",
            "message": "用量接口返回了无法解析的数据",
        }
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "error_code": "INVALID_RESPONSE",
            "message": "用量接口返回格式不正确",
        }

    plan = payload.get("plan") if isinstance(payload.get("plan"), dict) else {}
    subscription = plan.get("subscription") if isinstance(plan.get("subscription"), dict) else {}
    quota = payload.get("quota") if isinstance(payload.get("quota"), dict) else {}
    buckets = []
    raw_buckets = quota.get("credit_buckets")
    if not isinstance(raw_buckets, list):
        raw_buckets = []
    for raw in raw_buckets:
        if not isinstance(raw, dict):
            continue
        total = max(0, _safe_int(raw.get("total")))
        remaining = max(0, min(total, _safe_int(raw.get("remaining"))))
        used_percent = max(0.0, min(100.0, _safe_float(raw.get("used_percent"))))
        buckets.append(
            {
                "type": str(raw.get("type") or ""),
                "total": total,
                "remaining": remaining,
                "used_percent": used_percent,
                "resets_at_ms": _safe_int(raw.get("resets_at_ms")),
                "expires_at_ms": _safe_int(raw.get("expires_at_ms")),
            }
        )

    return {
        "ok": True,
        "schema_version": _safe_int(payload.get("schema_version"), 1),
        "observed_at_ms": _safe_int(payload.get("observed_at_ms")),
        "scope": str(payload.get("scope") or ""),
        "plan": {
            "state": str(plan.get("state") or ""),
            "family": str(plan.get("family") or ""),
            "name": str(plan.get("name") or ""),
            "subscription_id": str(subscription.get("id") or ""),
            "expires_at_ms": _safe_int(subscription.get("expires_at_ms")),
        },
        "quota": {
            "state": str(quota.get("state") or ""),
            "allowed": bool(quota.get("allowed")),
            "reason": str(quota.get("reason") or ""),
            "credit_buckets": buckets,
        },
    }


async def fetch_deepseek_balance(
    config: AppConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Dict[str, Any]:
    provider = config.providers.get("deepseek")
    api_key = (provider.api_key if provider else "") or ""
    if not api_key:
        return {
            "ok": False,
            "error_code": "MISSING_API_KEY",
            "message": "请先配置 DeepSeek API Key",
        }

    base_url = (provider.base_url if provider else "") or "https://api.deepseek.com/v1"
    client_kwargs: Dict[str, Any] = {"timeout": httpx.Timeout(8.0, connect=5.0)}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        parsed = urlsplit(base_url)
        balance_url = urlunsplit((parsed.scheme, parsed.netloc, "/user/balance", "", ""))
        async with httpx.AsyncClient(**client_kwargs) as client:
            response = await client.get(
                balance_url,
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            )
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "NETWORK_ERROR",
            "message": config.redact_secrets(f"余额查询失败: {type(exc).__name__}"),
        }

    if response.status_code == 401:
        return {
            "ok": False,
            "error_code": "INVALID_API_KEY",
            "message": "DeepSeek API Key 无效或已过期",
        }
    if response.status_code >= 400:
        return {
            "ok": False,
            "error_code": f"HTTP_{response.status_code}",
            "message": config.redact_secrets(f"余额查询失败 (HTTP {response.status_code})"),
        }
    try:
        payload = response.json()
    except Exception:
        return {
            "ok": False,
            "error_code": "INVALID_RESPONSE",
            "message": "余额接口返回了无法解析的数据",
        }
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "error_code": "INVALID_RESPONSE",
            "message": "余额接口返回格式不正确",
        }

    balances = []
    raw_balances = payload.get("balance_infos")
    if not isinstance(raw_balances, list):
        raw_balances = []
    for raw in raw_balances:
        if not isinstance(raw, dict):
            continue
        balances.append(
            {
                "currency": str(raw.get("currency") or "").upper(),
                "total_balance": max(0.0, _safe_float(raw.get("total_balance"))),
                "granted_balance": max(0.0, _safe_float(raw.get("granted_balance"))),
                "topped_up_balance": max(0.0, _safe_float(raw.get("topped_up_balance"))),
            }
        )

    return {
        "ok": True,
        "observed_at_ms": int(time.time() * 1000),
        "is_available": bool(payload.get("is_available")),
        "balance_infos": balances,
    }


def build_settings_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/config/settings")
    async def get_settings(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Settings access is restricted to localhost."
            )
        return JSONResponse(get_sanitized_settings(deps.hub.config))

    @router.post("/api/config/settings")
    async def update_settings(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403, detail="Settings updates are restricted to localhost."
            )
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be a JSON object.")

        try:
            if deps.model_store is not None:
                if isinstance(body.get("providers"), dict):
                    deps.model_store.apply_provider_patch(body["providers"])
                if isinstance(body.get("model_routing"), dict):
                    deps.model_store.apply_routing_patch(body["model_routing"])
                body = {
                    key: value
                    for key, value in body.items()
                    if key not in ("providers", "model_routing", "profiles")
                }
            fresh_cfg = save_settings_to_yaml(
                body, config_path=deps.settings_config_path
            )
            if deps.model_store is not None:
                deps.model_store.apply_to_config(fresh_cfg)
        except ModelStoreConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ModelStoreValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            safe_err = deps.hub.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            raise HTTPException(status_code=400, detail=f"保存配置失败: {safe_err}") from exc

        await deps.hub.apply_config_update(fresh_cfg)
        # Route helpers and the background worker hold references to the
        # startup config. Keep them on the same fresh snapshot so
        # WorkerProfile default/root changes take effect on the next task.
        deps.config = fresh_cfg
        if getattr(deps, "task_runner", None) is not None:
            deps.task_runner.config = fresh_cfg
        if getattr(deps, "client_skill_catalog", None) is not None:
            deps.client_skill_catalog.update_config(fresh_cfg.tools.compat_skills)
        return JSONResponse(
            {
                "status": "ok",
                "settings": get_sanitized_settings(fresh_cfg),
            }
        )

    @router.get("/api/config/deepseek/balance")
    async def deepseek_balance(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="DeepSeek balance is restricted to localhost.",
            )
        try:
            payload = await fetch_deepseek_balance(deps.hub.config, transport=deps.probe_transport)
        except Exception as exc:
            payload = {
                "ok": False,
                "error_code": "INTERNAL_ERROR",
                "message": deps.hub.config.redact_secrets(f"余额查询失败: {type(exc).__name__}"),
            }
        return JSONResponse(payload)

    @router.get("/api/config/stepfun/usage")
    async def stepfun_usage(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="StepFun usage is restricted to localhost.",
            )
        try:
            payload = await fetch_stepfun_usage(deps.hub.config, transport=deps.probe_transport)
        except Exception as exc:
            payload = {
                "ok": False,
                "error_code": "INTERNAL_ERROR",
                "message": deps.hub.config.redact_secrets(f"用量查询失败: {type(exc).__name__}"),
            }
        return JSONResponse(payload)

    @router.post("/api/config/test_provider")
    async def test_provider(request: Request) -> JSONResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Provider connectivity probes are restricted to localhost.",
            )
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be a JSON object.")

        res = await probe_provider_connectivity(
            deps.hub.config,
            provider_id=str(body.get("provider_id") or body.get("name") or "").strip(),
            base_url=str(body.get("base_url") or "").strip(),
            api_key=str(body.get("api_key") or "").strip(),
            protocol=str(body.get("protocol") or "openai_compatible").strip(),
            model=str(body.get("model") or "").strip(),
            transport=deps.probe_transport,
        )
        return JSONResponse(res)

    return router
