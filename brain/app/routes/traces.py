from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.app.routes._deps import RouteDeps
from brain.telemetry.eval_export import (
    export_pitfall_trace_to_l2_case,
    export_traces_to_l2_yaml,
)
from brain.workers.store import WorkerSpecError


def _check_loopback(request: Request, deps: RouteDeps) -> None:
    host = request.client.host if request.client else ""
    if host not in deps.loopback_hosts:
        raise HTTPException(status_code=403, detail="Traces access is restricted to localhost.")


def _service(request: Request, name: str) -> Any:
    service = getattr(request.app.state, name, None)
    if service is None:
        raise HTTPException(status_code=503, detail=f"{name} unavailable")
    return service


def _cursor(raw: str) -> Optional[tuple[float, str]]:
    if not raw:
        return None
    try:
        created, span_id = raw.split(":", 1)
        return float(created), span_id
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="invalid trace cursor")


def _wire_trace(result: Dict[str, Any]) -> Dict[str, Any]:
    payload = dict(result)
    cursor = payload.get("next_cursor")
    if isinstance(cursor, (tuple, list)) and len(cursor) == 2:
        payload["next_cursor"] = f"{cursor[0]}:{cursor[1]}"
    return payload


async def _resolve_task_trace_id(service: Any, task_id: str) -> str:
    resolver = getattr(service, "resolve_trace_id_by_task", None)
    if callable(resolver):
        return str(await resolver(task_id) or "").strip()
    resolved = await service.get_by_task(task_id)
    if isinstance(resolved, dict):
        return str(resolved.get("trace_id") or "").strip()
    return str(resolved or "").strip()


def _wire_proposal(proposal: Dict[str, Any]) -> Dict[str, Any]:
    payload = dict(proposal)
    patch = payload.get("patch_json") or "{}"
    if isinstance(patch, str):
        try:
            patch = json.loads(patch)
        except (TypeError, json.JSONDecodeError):
            patch = {}
    if isinstance(patch, dict):
        for key in ("before_yaml", "after_yaml", "unified_diff"):
            if key in patch:
                payload[key] = patch[key]
    return payload


def build_traces_router(*, deps: RouteDeps) -> APIRouter:
    router = APIRouter()

    @router.get("/api/traces")
    async def list_traces(
        request: Request,
        thread_id: str = "",
        turn_id: str = "",
        task_id: str = "",
        phase: str = "",
        outcome: str = "",
        pitfall: str = "",
        worker_slug: str = "",
        run_mode: str = "",
        limit: int = 50,
        cursor: str = "",
    ) -> JSONResponse:
        _check_loopback(request, deps)
        if limit < 1 or limit > 200:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
        service = _service(request, "trace_query_service")
        result = await service.list_traces(
            thread_id=thread_id or None,
            turn_id=turn_id or None,
            task_id=task_id or None,
            phase=phase or None,
            outcome=outcome or None,
            pitfall_code=pitfall or None,
            worker_slug=worker_slug or None,
            run_mode=run_mode or None,
            limit=limit,
            cursor=_cursor(cursor),
        )
        return JSONResponse({"status": "ok", **result})

    @router.get("/api/traces/by-thread/{thread_id}")
    async def by_thread(
        request: Request,
        thread_id: str,
        limit: int = 50,
        cursor: str = "",
    ) -> JSONResponse:
        _check_loopback(request, deps)
        if limit < 1 or limit > 200:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
        service = _service(request, "trace_query_service")
        result = await service.get_by_thread(thread_id, limit=limit, cursor=_cursor(cursor))
        return JSONResponse({"status": "ok", "thread_id": thread_id, **result})

    @router.get("/api/traces/by-turn/{turn_id}")
    async def by_turn(
        request: Request,
        turn_id: str,
        include_abandoned: bool = False,
        limit: int = 200,
    ) -> JSONResponse:
        _check_loopback(request, deps)
        if limit < 1 or limit > 500:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 500")
        service = _service(request, "trace_query_service")
        result = await service.get_by_turn(
            turn_id,
            include_abandoned=include_abandoned,
            limit=limit,
        )
        return JSONResponse({"status": "ok", **result})

    @router.get("/api/turns/active")
    async def list_active_turns(
        request: Request,
        thread_id: str = "",
        include_handed_off: bool = False,
        limit: int = 50,
    ) -> JSONResponse:
        _check_loopback(request, deps)
        if limit < 1 or limit > 200:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
        hub = getattr(request.app.state, "hub", None)
        runtime = getattr(hub, "turn_runtime", None) if hub is not None else None
        if runtime is not None:
            items = await runtime.list_active_projections(
                thread_id=thread_id or None,
                include_handed_off=include_handed_off,
                limit=limit,
            )
            return JSONResponse({"status": "ok", "items": items})
        memory = getattr(request.app.state, "memory", None)
        list_fn = getattr(memory, "list_active_hub_turns", None)
        if callable(list_fn):
            records = await list_fn(
                thread_id=thread_id or None,
                include_handed_off=include_handed_off,
                limit=limit,
            )
            return JSONResponse(
                {"status": "ok", "items": [r.to_projection() for r in records]}
            )
        return JSONResponse({"status": "ok", "items": []})

    @router.post("/api/turns/{turn_id}/cancel")
    async def cancel_durable_turn(request: Request, turn_id: str) -> JSONResponse:
        _check_loopback(request, deps)
        hub = getattr(request.app.state, "hub", None)
        runtime = getattr(hub, "turn_runtime", None) if hub is not None else None
        if runtime is None:
            raise HTTPException(status_code=503, detail="turn runtime unavailable")
        ok, reason, projection = await runtime.cancel_turn(turn_id)
        if not ok and reason == "turn_not_found":
            raise HTTPException(status_code=404, detail="turn not found")
        return JSONResponse(
            {"status": "ok" if ok else "ignored", "reason": reason, "turn": projection}
        )

    @router.post("/api/turns/{turn_id}/steer")
    async def steer_durable_turn(request: Request, turn_id: str) -> JSONResponse:
        _check_loopback(request, deps)
        body = await _optional_json_body(request)
        content = str(body.get("content") or "").strip()
        thread_id = str(body.get("thread_id") or "").strip()
        steer_id = str(body.get("steer_id") or "").strip() or None
        if not content:
            raise HTTPException(status_code=422, detail="content is required")
        hub = getattr(request.app.state, "hub", None)
        runtime = getattr(hub, "turn_runtime", None) if hub is not None else None
        if runtime is None:
            raise HTTPException(status_code=503, detail="turn runtime unavailable")
        ok, reason, steer = await runtime.submit_steer(
            turn_id=turn_id,
            thread_id=thread_id,
            content=content,
            steer_id=steer_id,
        )
        if not ok and reason == "turn_not_found":
            raise HTTPException(status_code=404, detail="turn not found")
        if not ok and reason == "steering_disabled":
            raise HTTPException(status_code=403, detail="steering is disabled")
        return JSONResponse(
            {"status": "ok" if ok else "rejected", "reason": reason, "steer": steer}
        )

    @router.get("/api/traces/analytics")
    async def analytics(request: Request, window: str = "7d", worker_slug: str = "") -> JSONResponse:
        _check_loopback(request, deps)
        days = 1 if window == "24h" else 7
        service = _service(request, "trace_query_service")
        return JSONResponse(
            {"status": "ok", "analytics": await service.analytics(window_days=days, worker_slug=worker_slug or None)}
        )

    @router.get("/api/traces/by-task/{task_id}")
    async def by_task(
        request: Request,
        task_id: str,
        include_abandoned: bool = True,
        limit: int = 100,
        cursor: str = "",
    ) -> JSONResponse:
        _check_loopback(request, deps)
        if limit < 50 or limit > 200:
            raise HTTPException(status_code=422, detail="limit must be between 50 and 200")
        service = _service(request, "trace_query_service")
        trace_id = await _resolve_task_trace_id(service, task_id)
        if not trace_id:
            raise HTTPException(status_code=404, detail="trace not found")
        trace = await service.get_trace(
            trace_id,
            include_abandoned=include_abandoned,
            limit=limit,
            cursor=_cursor(cursor),
        )
        return JSONResponse({"status": "ok", "trace_id": trace_id, "trace": _wire_trace(trace)})

    async def _optional_json_body(request: Request) -> Dict[str, Any]:
        try:
            raw = await request.body()
            if not raw or not raw.strip():
                return {}
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    @router.get("/api/traces/{trace_id}/pitfalls")
    async def pitfalls(request: Request, trace_id: str) -> JSONResponse:
        _check_loopback(request, deps)
        service = _service(request, "trace_query_service")
        return JSONResponse({"status": "ok", "pitfalls": await service.get_pitfalls(trace_id)})

    @router.post("/api/traces/{trace_id}/export-eval")
    async def export_trace_eval(request: Request, trace_id: str) -> JSONResponse:
        _check_loopback(request, deps)
        service = _service(request, "trace_query_service")
        trace_data = await service.get_trace(trace_id, include_abandoned=True, limit=200)
        if not trace_data.get("spans"):
            raise HTTPException(status_code=404, detail="trace not found")
        body = await _optional_json_body(request)
        config = getattr(request.app.state, "config", None) or getattr(deps, "config", None)
        case = export_pitfall_trace_to_l2_case(trace_data, config=config)
        if case is None:
            raise HTTPException(status_code=422, detail="trace contains no exportable goal")
        yaml_text = yaml.safe_dump(
            {"version": 1, "source": "pitfall_trace_export", "cases": [case]},
            allow_unicode=True,
            sort_keys=False,
        )
        output_path = ""
        if bool(body.get("write_file", False)):
            out_dir = Path(
                str(body.get("output_dir") or "evals/candidates")
            ).expanduser()
            meta = export_traces_to_l2_yaml(
                [trace_data],
                out_dir / f"{case['id']}.yaml",
                config=config,
            )
            output_path = str(meta.get("output_path") or "")
        return JSONResponse(
            {
                "status": "ok",
                "trace_id": trace_id,
                "case": case,
                "yaml_text": yaml_text,
                "output_path": output_path,
            }
        )

    @router.get("/api/traces/{trace_id}")
    async def trace(
        request: Request,
        trace_id: str,
        include_abandoned: bool = False,
        limit: int = 100,
        cursor: str = "",
    ) -> JSONResponse:
        _check_loopback(request, deps)
        if limit < 50 or limit > 200:
            raise HTTPException(status_code=422, detail="limit must be between 50 and 200")
        service = _service(request, "trace_query_service")
        result = await service.get_trace(
            trace_id,
            include_abandoned=include_abandoned,
            limit=limit,
            cursor=_cursor(cursor),
        )
        if not result.get("spans"):
            raise HTTPException(status_code=404, detail="trace not found")
        return JSONResponse({"status": "ok", "trace": _wire_trace(result)})

    @router.get("/api/workers/{slug}/proposals")
    async def list_proposals(request: Request, slug: str) -> JSONResponse:
        _check_loopback(request, deps)
        service = _service(request, "proposal_service")
        return JSONResponse({"status": "ok", "proposals": [_wire_proposal(item) for item in await service.list_for_worker(slug)]})

    def _resolve_gate_runtime(request: Request) -> tuple[Any, Any, Any]:
        hub = getattr(deps, "hub", None) or getattr(request.app.state, "hub", None)
        task_runner = getattr(deps, "task_runner", None) or getattr(request.app.state, "task_runner", None)
        llm_router = getattr(request.app.state, "llm_router", None) or getattr(hub, "llm_router", None)
        full_registry = (
            getattr(request.app.state, "tool_registry", None)
            or getattr(hub, "tool_registry", None)
            or getattr(task_runner, "tool_registry", None)
        )
        config = getattr(request.app.state, "config", None) or getattr(deps, "config", None)
        return llm_router, full_registry, config

    @router.post("/api/workers/{slug}/proposals/{proposal_id}/regression-gate")
    async def preview_proposal_regression_gate(
        request: Request, slug: str, proposal_id: str
    ) -> JSONResponse:
        _check_loopback(request, deps)
        service = _service(request, "proposal_service")
        body = await _optional_json_body(request)
        llm_router, full_registry, config = _resolve_gate_runtime(request)
        try:
            gate = await service.run_regression_gate(
                proposal_id,
                expected_slug=slug,
                window_days=int(body.get("window_days") or 30),
                max_cases=int(body.get("max_cases") or 5),
                min_pass_rate=float(body.get("min_pass_rate", 0.8)),
                llm_router=llm_router,
                full_registry=full_registry,
                config=config,
            )
        except WorkerSpecError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse({"status": "ok", "regression_gate": gate})

    @router.post("/api/workers/{slug}/proposals/{proposal_id}/apply")
    async def apply_proposal(request: Request, slug: str, proposal_id: str) -> JSONResponse:
        _check_loopback(request, deps)
        service = _service(request, "proposal_service")
        body = await _optional_json_body(request)
        run_gate = bool(body.get("run_regression_gate", False))
        try:
            if run_gate:
                llm_router, full_registry, config = _resolve_gate_runtime(request)
                proposal = await service.apply(
                    proposal_id,
                    expected_slug=slug,
                    run_regression_gate=True,
                    min_pass_rate=float(body.get("min_pass_rate", 0.8)),
                    window_days=int(body.get("window_days") or 30),
                    max_cases=int(body.get("max_cases") or 5),
                    llm_router=llm_router,
                    full_registry=full_registry,
                    config=config,
                )
            else:
                proposal = await service.apply(proposal_id, expected_slug=slug)
        except WorkerSpecError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if str(proposal.get("worker_slug") or "") != slug:
            raise HTTPException(status_code=409, detail="proposal worker mismatch")
        return JSONResponse({"status": "ok", "proposal": _wire_proposal(proposal)})

    @router.post("/api/workers/{slug}/proposals/{proposal_id}/dismiss")
    async def dismiss_proposal(request: Request, slug: str, proposal_id: str) -> JSONResponse:
        _check_loopback(request, deps)
        service = _service(request, "proposal_service")
        try:
            proposal = await service.dismiss(proposal_id, expected_slug=slug)
        except WorkerSpecError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if str(proposal.get("worker_slug") or "") != slug:
            raise HTTPException(status_code=409, detail="proposal worker mismatch")
        return JSONResponse({"status": "ok", "proposal": _wire_proposal(proposal)})

    @router.post("/api/workers/{slug}/proposals/{proposal_id}/revert")
    async def revert_proposal(request: Request, slug: str, proposal_id: str) -> JSONResponse:
        _check_loopback(request, deps)
        service = _service(request, "proposal_service")
        try:
            proposal = await service.revert(proposal_id, expected_slug=slug)
        except WorkerSpecError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if str(proposal.get("worker_slug") or "") != slug:
            raise HTTPException(status_code=409, detail="proposal worker mismatch")
        return JSONResponse({"status": "ok", "proposal": _wire_proposal(proposal)})

    return router
