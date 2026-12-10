from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from brain.app.routes._deps import RouteDeps
from brain.context_builder import TokenMeter, truncate_to_tokens
from brain.git_engine import GitEngine
from brain.skills.explicit import resolve_explicit_skills
from brain.worker import WORKER_PACK_TOOLS
from brain.workers.draft import draft_worker_spec
from brain.workers.dry_run import run_worker_dry_run
from brain.workers.spec import WorkerSpec
from brain.workers.store import WorkerSpecError, WorkerSpecStore
from brain.workspace_context import WorkspaceContextAssembler
from protocol.models import WorkspaceContextRef

logger = logging.getLogger("qimingxing.routes.workers")

_MAX_BODY_BYTES = 256 * 1024
_SEVEN_DAYS_SEC = 7 * 86400

_ICON_PRESETS = [
    "magnifyingglass.circle.fill",
    "doc.text.fill",
    "tablecells.fill",
    "chevron.left.forwardslash.chevron.right",
    "safari.fill",
    "cpu.fill",
    "wand.and.stars",
    "chart.bar.xaxis",
    "tray.full.fill",
    "shield.checkerboard",
]
_ACCENT_COLORS = ["blue", "indigo", "green", "orange", "teal", "purple", "pink"]


def _config_for(deps: RouteDeps) -> Any:
    hub = getattr(deps, "hub", None)
    return getattr(hub, "config", None) or deps.config


def _resolve_workers_root(
    deps: RouteDeps,
    override_root: Optional[Path | str] = None,
) -> Path:
    if override_root is not None:
        return Path(override_root).expanduser().resolve()
    cfg = _config_for(deps)
    wiki_cfg = getattr(cfg, "wiki", None)
    wiki_root = getattr(wiki_cfg, "root_dir", None)
    if wiki_root:
        return Path(str(wiki_root)).expanduser().resolve().parent / "workers"
    return Path("data/workers").resolve()


def _store_for(
    deps: RouteDeps,
    *,
    workers_root: Optional[Path | str] = None,
    repo_root: Optional[Path | str] = None,
) -> WorkerSpecStore:
    root = _resolve_workers_root(deps, workers_root)
    resolved_repo = (
        Path(repo_root).expanduser().resolve()
        if repo_root is not None
        else (root.parent if (root.parent / ".git").exists() else None)
    )
    git_engine = (
        getattr(deps.task_runner, "git_engine", None)
        if deps.task_runner is not None
        else None
    ) or GitEngine()
    return WorkerSpecStore(root, git_engine=git_engine, repo_root=resolved_repo)


async def _json_body(request: Request) -> Dict[str, Any]:
    raw = await request.body()
    if len(raw) > _MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Worker 请求体过大")
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="请求体必须是合法 JSON") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    return value


async def _render_request_context(body: Dict[str, Any], deps: RouteDeps) -> str:
    raw_refs = body.get("context_refs") or body.get("refs") or []
    if not isinstance(raw_refs, list):
        raise HTTPException(status_code=422, detail="context_refs 必须是数组")
    try:
        context_refs = [WorkspaceContextRef.model_validate(item) for item in raw_refs]
    except ValidationError as exc:
        _raise_worker_error(exc, _config_for(deps))
        raise AssertionError("unreachable")
    assembler = WorkspaceContextAssembler(
        _config_for(deps), getattr(deps, "backend", None)
    )
    selected_skill_ids = body.get("selected_skill_ids") or []
    if not isinstance(selected_skill_ids, list) or any(
        not isinstance(item, str) for item in selected_skill_ids
    ):
        raise HTTPException(status_code=422, detail="selected_skill_ids 必须是字符串数组")

    # Keep the pre-existing aggregate context budget. Explicit skills reserve at
    # most half of it so workspace refs remain available; the resolver applies
    # its own integrity, active-status and untrusted-text checks.
    total_cap = assembler.max_tokens
    skills_cap = min(
        max(0, int(getattr(_config_for(deps).context_budget, "l3_skills_tokens", 1000) or 0)),
        total_cap // 2,
    ) if selected_skill_ids else 0
    explicit_skills = await resolve_explicit_skills(
        selected_skill_ids,
        backend=getattr(deps, "backend", None),
        external_skill_store=getattr(deps, "external_skill_store", None),
        client_skill_catalog=getattr(deps, "client_skill_catalog", None),
        max_tokens=skills_cap,
    ) if selected_skill_ids else None
    context_text = await assembler.build(context_refs)
    skill_text = explicit_skills.text if explicit_skills is not None else ""
    separator_tokens = TokenMeter().count("\n\n") if context_text and skill_text else 0
    if context_text:
        context_text = truncate_to_tokens(
            context_text,
            max(0, total_cap - TokenMeter().count(skill_text) - separator_tokens),
        )
    if skill_text:
        context_text = "\n\n".join(part for part in (context_text, skill_text) if part)
    return context_text


def _empty_stats() -> Dict[str, Any]:
    return {
        "runs_7d": 0,
        "completed_7d": 0,
        "failed_7d": 0,
        "success_rate_7d": None,
        "avg_duration_ms_7d": None,
        "last_run_at": None,
    }


async def _compute_7d_stats(deps: RouteDeps) -> Dict[str, Dict[str, Any]]:
    backend = getattr(deps, "backend", None)
    if backend is None or not hasattr(backend, "list_background_tasks"):
        return {}
    try:
        tasks = await backend.list_background_tasks(limit=200)
    except Exception:
        logger.debug("Failed reading background tasks for worker stats", exc_info=True)
        return {}

    ticket_store = (
        getattr(deps.task_runner, "ticket_store", None)
        if deps.task_runner is not None
        else None
    )
    cutoff = time.time() - _SEVEN_DAYS_SEC
    buckets: Dict[str, Dict[str, Any]] = {}

    for rec in tasks:
        created = float(getattr(rec, "created_at", 0.0) or 0.0)
        if created < cutoff:
            continue
        checkpoint = rec.checkpoint if isinstance(rec.checkpoint, dict) else {}
        slug = str(checkpoint.get("worker_slug") or "").strip().lower()
        if not slug and ticket_store is not None:
            tkt = ticket_store.get_ticket(rec.task_id)
            if tkt is not None and tkt.mandate is not None:
                slug = str(tkt.mandate.worker_slug or "").strip().lower()
        if not slug:
            mandate = rec.mandate if isinstance(rec.mandate, dict) else {}
            slug = str(mandate.get("profile_id") or "").strip().lower()
        if not slug:
            continue

        entry = buckets.setdefault(
            slug,
            {
                "runs_7d": 0,
                "completed_7d": 0,
                "failed_7d": 0,
                "durations_ms": [],
                "last_run_at": 0.0,
            },
        )
        entry["runs_7d"] += 1
        status = str(getattr(rec, "status", "") or "")
        if status == "completed":
            entry["completed_7d"] += 1
        elif status in ("failed", "stalled"):
            entry["failed_7d"] += 1
        started = float(getattr(rec, "started_at", 0.0) or 0.0)
        finished = float(getattr(rec, "finished_at", 0.0) or 0.0)
        if started > 0 and finished >= started:
            entry["durations_ms"].append(int((finished - started) * 1000))
        if created > entry["last_run_at"]:
            entry["last_run_at"] = created

    stats: Dict[str, Dict[str, Any]] = {}
    for slug, entry in buckets.items():
        terminal = entry["completed_7d"] + entry["failed_7d"]
        durations = entry["durations_ms"]
        stats[slug] = {
            "runs_7d": entry["runs_7d"],
            "completed_7d": entry["completed_7d"],
            "failed_7d": entry["failed_7d"],
            "success_rate_7d": (
                round(entry["completed_7d"] / terminal, 3) if terminal > 0 else None
            ),
            "avg_duration_ms_7d": (
                int(sum(durations) / len(durations)) if durations else None
            ),
            "last_run_at": entry["last_run_at"] or None,
        }
    return stats


def _serialize_worker(
    spec: WorkerSpec,
    stats_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "slug": spec.slug,
        "spec": spec.to_yaml_dict(),
        "resolved_tools": spec.tools.resolved_tool_names(
            shell_policy=spec.mandate.shell_policy
        ),
        "stats": stats_map.get(spec.slug, _empty_stats()),
    }


def _raise_worker_error(exc: Exception, config: Any) -> None:
    def safe(message: str) -> str:
        redact = getattr(config, "redact_secrets", None)
        return str(redact(message)) if callable(redact) else message

    if isinstance(exc, ValidationError):
        raise HTTPException(status_code=422, detail=safe(str(exc))) from exc
    if isinstance(exc, WorkerSpecError):
        msg = safe(str(exc))
        if "不存在" in msg:
            raise HTTPException(status_code=404, detail=msg) from exc
        if "已存在" in msg or "内置" in msg:
            raise HTTPException(status_code=409, detail=msg) from exc
        raise HTTPException(status_code=422, detail=msg) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=422, detail=safe(str(exc))) from exc
    logger.exception("Worker route failed")
    raise HTTPException(status_code=500, detail="Worker 配置读写失败") from exc


def build_workers_router(
    *,
    deps: RouteDeps,
    workers_root: Optional[Path | str] = None,
    repo_root: Optional[Path | str] = None,
) -> APIRouter:
    router = APIRouter()

    def _check_loopback(request: Request) -> None:
        client_host = request.client.host if request.client else ""
        if client_host not in deps.loopback_hosts:
            raise HTTPException(
                status_code=403,
                detail="Workers access is restricted to localhost.",
            )

    @router.get("/api/workers/options")
    async def worker_options(request: Request) -> JSONResponse:
        _check_loopback(request)
        cfg = _config_for(deps)
        tools = {tool for pack_tools in WORKER_PACK_TOOLS.values() for tool in pack_tools}
        tools.update({"ask_user", "plan_update"})
        mcp_servers = [
            srv.name for srv in (getattr(cfg, "mcp_servers", None) or []) if srv.name
        ]
        plugin_ids = sorted(
            getattr(getattr(deps, "plugin_kernel", None), "tool_plugin_ids", lambda: set())()
        )
        return JSONResponse(
            {
                "status": "ok",
                "packs": sorted(WORKER_PACK_TOOLS.keys()),
                "pack_tools": {
                    k: sorted(v) for k, v in sorted(WORKER_PACK_TOOLS.items())
                },
                "tools": sorted(tools),
                "thinking_efforts": ["off", "low", "medium", "high"],
                "shell_policies": ["deny", "safe_only", "confirm"],
                "surface_write_policies": ["read_only", "propose_diff", "direct"],
                "default_surfaces": [
                    "chat_report",
                    "live_doc",
                    "live_sheet",
                    "file_bundle",
                ],
                "browser_modes": ["isolated", "live"],
                "icon_presets": list(_ICON_PRESETS),
                "accent_colors": list(_ACCENT_COLORS),
                "mcp_servers": sorted(mcp_servers),
                "plugins": plugin_ids,
                "plugin_ids": plugin_ids,
            }
        )

    @router.get("/api/workers")
    async def list_workers(request: Request) -> JSONResponse:
        _check_loopback(request)
        store = _store_for(deps, workers_root=workers_root, repo_root=repo_root)
        try:
            workers, invalid = store.list_workers()
        except Exception as exc:
            _raise_worker_error(exc, _config_for(deps))
            raise AssertionError("unreachable")
        stats_map = await _compute_7d_stats(deps)
        hub = getattr(deps, "hub", None)
        trace_query = getattr(hub, "trace_query_service", None)
        top_pitfalls = (
            await trace_query.worker_top_pitfalls(window_days=7, limit=3)
            if trace_query is not None
            else {}
        )
        items = []
        for spec in workers:
            payload = _serialize_worker(spec, stats_map)
            payload["stats"]["top_pitfalls"] = top_pitfalls.get(spec.slug, [])
            items.append(payload)
        return JSONResponse(
            {
                "status": "ok",
                "items": items,
                "invalid": invalid,
            }
        )

    @router.post("/api/workers/draft")
    async def draft_worker(request: Request) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        prompt = str(
            body.get("override_prompt")
            or body.get("overridePrompt")
            or body.get("prompt")
            or ""
        ).strip()
        if not prompt:
            raise HTTPException(status_code=422, detail="请提供一句话需求描述 prompt")
        context_text = await _render_request_context(body, deps)
        preferred_slug = str(body.get("slug") or "").strip()
        current_spec: Optional[WorkerSpec] = None
        if isinstance(body.get("current_spec"), dict):
            try:
                current_spec = WorkerSpec.model_validate(body["current_spec"])
            except Exception:
                current_spec = None
        hub = getattr(deps, "hub", None)
        llm_router = getattr(hub, "llm_router", None) if hub is not None else None
        spec, source = await draft_worker_spec(
            prompt,
            llm_router=llm_router,
            preferred_slug=preferred_slug,
            current_spec=current_spec,
            context_text=context_text,
        )
        changed_modules: List[str] = []
        if current_spec is not None:
            for key in ("identity", "model", "mandate", "tools", "output", "verifier"):
                if getattr(current_spec, key) != getattr(spec, key):
                    changed_modules.append(key)
        else:
            changed_modules = ["identity", "model", "mandate", "tools", "output", "verifier"]
        return JSONResponse(
            {
                "status": "ok",
                "source": source,
                "spec": spec.to_yaml_dict(),
                "changed_modules": changed_modules,
                "resolved_tools": spec.tools.resolved_tool_names(
                    shell_policy=spec.mandate.shell_policy
                ),
            }
        )

    @router.get("/api/workers/{slug}")
    async def get_worker(request: Request, slug: str) -> JSONResponse:
        _check_loopback(request)
        store = _store_for(deps, workers_root=workers_root, repo_root=repo_root)
        try:
            spec = store.get(slug)
        except Exception as exc:
            _raise_worker_error(exc, _config_for(deps))
            raise AssertionError("unreachable")
        stats_map = await _compute_7d_stats(deps)
        return JSONResponse(
            {"status": "ok", "item": _serialize_worker(spec, stats_map)}
        )

    @router.post("/api/workers")
    async def create_worker(request: Request) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        raw_spec = body.get("spec") if isinstance(body.get("spec"), dict) else body
        store = _store_for(deps, workers_root=workers_root, repo_root=repo_root)
        try:
            spec = WorkerSpec.model_validate(raw_spec)
            saved, commit_sha = await store.save(spec, create_only=True)
        except Exception as exc:
            _raise_worker_error(exc, _config_for(deps))
            raise AssertionError("unreachable")
        stats_map = await _compute_7d_stats(deps)
        return JSONResponse(
            {
                "status": "ok",
                "git_commit": commit_sha,
                "item": _serialize_worker(saved, stats_map),
            },
            status_code=201,
        )

    @router.put("/api/workers/{slug}")
    async def update_worker(request: Request, slug: str) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        raw_spec = dict(body.get("spec") if isinstance(body.get("spec"), dict) else body)
        identity = dict(raw_spec.get("identity") or {})
        body_slug = str(identity.get("slug") or "").strip().lower()
        clean_slug = str(slug or "").strip().lower()
        if body_slug and body_slug != clean_slug:
            raise HTTPException(status_code=422, detail="路径 slug 与配置内 identity.slug 不一致")
        identity["slug"] = clean_slug
        raw_spec["identity"] = identity

        store = _store_for(deps, workers_root=workers_root, repo_root=repo_root)
        try:
            spec = WorkerSpec.model_validate(raw_spec)
            saved, commit_sha = await store.save(spec, create_only=False)
        except Exception as exc:
            _raise_worker_error(exc, _config_for(deps))
            raise AssertionError("unreachable")
        stats_map = await _compute_7d_stats(deps)
        return JSONResponse(
            {
                "status": "ok",
                "git_commit": commit_sha,
                "item": _serialize_worker(saved, stats_map),
            }
        )

    @router.delete("/api/workers/{slug}")
    async def delete_worker(request: Request, slug: str) -> JSONResponse:
        _check_loopback(request)
        store = _store_for(deps, workers_root=workers_root, repo_root=repo_root)
        try:
            commit_sha = await store.delete(slug)
        except Exception as exc:
            _raise_worker_error(exc, _config_for(deps))
            raise AssertionError("unreachable")
        return JSONResponse(
            {"status": "ok", "deleted": slug, "git_commit": commit_sha}
        )

    @router.post("/api/workers/{slug}/toggle")
    async def toggle_worker(request: Request, slug: str) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        enabled = body.get("enabled") if "enabled" in body else None
        store = _store_for(deps, workers_root=workers_root, repo_root=repo_root)
        try:
            saved, commit_sha = await store.toggle(
                slug, enabled=(bool(enabled) if enabled is not None else None)
            )
        except Exception as exc:
            _raise_worker_error(exc, _config_for(deps))
            raise AssertionError("unreachable")
        stats_map = await _compute_7d_stats(deps)
        return JSONResponse(
            {
                "status": "ok",
                "enabled": saved.identity.enabled,
                "git_commit": commit_sha,
                "item": _serialize_worker(saved, stats_map),
            }
        )

    @router.post("/api/workers/{slug}/dry-run")
    async def dry_run_worker(request: Request, slug: str) -> JSONResponse:
        _check_loopback(request)
        body = await _json_body(request)
        test_prompt = str(body.get("prompt") or "").strip()
        if not test_prompt:
            raise HTTPException(status_code=422, detail="请提供试运行测试语句 prompt")
        context_text = await _render_request_context(body, deps)
        if context_text:
            test_prompt = (
                f"{test_prompt}\n\n【用户引用的工作区资料】\n{context_text}"
            )

        store = _store_for(deps, workers_root=workers_root, repo_root=repo_root)
        try:
            if isinstance(body.get("spec"), dict):
                raw_spec = dict(body["spec"])
                ident = dict(raw_spec.get("identity") or {})
                ident.setdefault("slug", slug)
                raw_spec["identity"] = ident
                spec = WorkerSpec.model_validate(raw_spec)
                spec.validate_references()
            else:
                spec = store.get(slug)
        except Exception as exc:
            _raise_worker_error(exc, _config_for(deps))
            raise AssertionError("unreachable")

        hub = getattr(deps, "hub", None)
        llm_router = getattr(hub, "llm_router", None) if hub is not None else None
        tool_registry = getattr(hub, "tool_registry", None) if hub is not None else None
        if llm_router is None or tool_registry is None:
            raise HTTPException(status_code=503, detail="当前服务未初始化 LLMRouter 或 ToolRegistry")

        max_steps = max(1, min(12, int(body.get("max_steps") or 6)))
        report = await run_worker_dry_run(
            spec=spec,
            test_prompt=test_prompt,
            llm_router=llm_router,
            full_registry=tool_registry,
            config=_config_for(deps),
            repo_root=store.repo_root,
            git_engine=store.git_engine,
            max_steps=max_steps,
        )
        return JSONResponse({"status": "ok" if report.ok else "error", "report": report.to_dict()})

    return router
