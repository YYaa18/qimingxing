from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI

from brain.app.routes._deps import RouteDeps
from brain.app.routes.traces import build_traces_router
from brain.config import AppConfig
from brain.git_engine import GitEngine
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.telemetry.distiller import PitfallDistiller
from brain.telemetry.models import TraceSpan
from brain.telemetry.proposals import ProposalService
from brain.telemetry.query import TraceQueryService
from brain.tools.base import ToolExecutionContext
from brain.tools.registry import ToolRegistry
from brain.tools.trace_tools import TraceInspectTool
from brain.workers import WorkerIdentitySpec, WorkerSpec, WorkerSpecStore


class _Query:
    def __init__(self, spans: List[TraceSpan] | None = None) -> None:
        self.spans = spans or []
        self.analytics_calls: List[Dict[str, Any]] = []

    async def get_trace(self, trace_id: str, **kwargs: Any) -> Dict[str, Any]:
        spans = self.spans if trace_id != "missing" else []
        return {
            "spans": [span.model_dump(mode="json") for span in spans],
            "summary": {},
            "abandoned_branches": [],
            "next_cursor": None,
        }

    async def get_by_task(self, task_id: str) -> str:
        return "trc_task" if task_id == "bg_1" else ""

    async def get_pitfalls(self, trace_id: str) -> List[Dict[str, Any]]:
        return [span.model_dump(mode="json") for span in self.spans if span.pitfall_code]

    async def analytics(self, **kwargs: Any) -> Dict[str, Any]:
        self.analytics_calls.append(kwargs)
        return {"top_pitfalls": [{"pitfall_code": "LOOP_REPEAT", "count": 3}]}


@pytest.mark.asyncio
async def test_trace_routes_contract_order_and_loopback() -> None:
    query = _Query([TraceSpan(trace_id="trc_1", phase="execute", component="tool:shell")])
    app = FastAPI()
    app.state.trace_query_service = query
    app.state.proposal_service = SimpleNamespace()
    deps = RouteDeps(
        hub=None, config=AppConfig(), model_store=None, mcp=None, oauth=None,
        backend=None, task_runner=None, loopback_hosts={"127.0.0.1", "testclient"},
        settings_config_path=None, config_injected=True,
        desktop_command_runner=None, probe_transport=None,
    )
    app.include_router(build_traces_router(deps=deps))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        analytics = await client.get("/api/traces/analytics?window=7d")
        assert analytics.status_code == 200
        by_task = await client.get("/api/traces/by-task/bg_1")
        assert by_task.status_code == 200
        assert by_task.json()["trace_id"] == "trc_task"
        trace = await client.get("/api/traces/trc_1?limit=50")
        assert trace.status_code == 200
        assert trace.json()["trace"]["spans"][0]["span_id"]
        assert (await client.get("/api/traces/trc_1?limit=20")).status_code == 422
        assert (await client.get("/api/traces/missing?limit=50")).status_code == 404
    denied = FastAPI()
    denied.state.trace_query_service = query
    denied.state.proposal_service = SimpleNamespace()
    denied.include_router(
        build_traces_router(
            deps=RouteDeps(
                hub=None, config=AppConfig(), model_store=None, mcp=None, oauth=None,
                backend=None, task_runner=None, loopback_hosts={"127.0.0.1"},
                settings_config_path=None, config_injected=True,
                desktop_command_runner=None, probe_transport=None,
            )
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=denied, client=("10.0.0.1", 1234)),
        base_url="http://127.0.0.1",
    ) as client:
        assert (await client.get("/api/traces/analytics")).status_code == 403


@pytest.mark.asyncio
async def test_trace_inspect_shared_budget_and_output() -> None:
    span = TraceSpan(
        trace_id="trc_1", phase="execute", component="tool:shell",
        outcome="error", summary="loop",
    )
    tool = TraceInspectTool()
    tool.set_query_service(_Query([span]))
    ctx = ToolExecutionContext(
        turn_id="turn_1", session_id="s1", config=AppConfig(),
        trace_id="trc_1", origin_turn_id="turn_1",
    )
    first = await tool.execute({"mode": "task_pitfalls", "trace_id": "trc_1"}, ctx)
    second = await tool.execute({"mode": "task_pitfalls", "trace_id": "trc_1"}, ctx)
    third = await tool.execute({"mode": "task_pitfalls", "trace_id": "trc_1"}, ctx)
    assert first.ok and second.ok
    assert third.ok is False and third.status == "blocked"


class _DistillBackend:
    def __init__(self) -> None:
        self.distilled: List[tuple[str, str]] = []
        self.skills: List[Dict[str, Any]] = []

    async def is_trace_distilled(self, trace_id: str) -> bool:
        return False

    async def mark_trace_distilled(self, trace_id: str, ticket_id: str, status: str) -> None:
        self.distilled.append((trace_id, status))

    async def upsert_pitfall_skill(self, **kwargs: Any) -> str:
        self.skills.append(kwargs)
        return "skill_1"


class _DistillRouter:
    def __init__(self, payload: str) -> None:
        self.payload = payload
        self.calls = 0

    async def stream_chat(self, messages, profile_name=None, *, json_mode=False, **kwargs):
        self.calls += 1
        yield self.payload


@pytest.mark.asyncio
async def test_distiller_skips_dry_run_and_requires_verifier_success() -> None:
    backend = _DistillBackend()
    router = _DistillRouter("{}")
    query = _Query([
        TraceSpan(trace_id="trc_dry", phase="execute", component="tool:shell", run_mode="dry_run"),
    ])
    distiller = PitfallDistiller(
        backend=backend, query_service=query, llm_router=router, config=AppConfig()
    )
    await distiller.distill("trc_dry", "bg_dry")
    assert router.calls == 0
    assert backend.distilled == [("trc_dry", "skipped")]


@pytest.mark.asyncio
async def test_distiller_strict_json_and_deterministic_upsert() -> None:
    backend = _DistillBackend()
    payload = json.dumps({
        "trigger_pattern": "重复调用失败工具",
        "pitfall_code": "LOOP_REPEAT",
        "wrong_action": "重复相同调用",
        "correct_action": "检查错误并更换方案",
        "confidence": 0.9,
    })
    router = _DistillRouter(payload)
    query = _Query([
        TraceSpan(
            trace_id="trc_1", phase="execute", component="tool:shell",
            worker_slug="code_craftsman", outcome="error", summary="loop",
            pitfall_code="LOOP_REPEAT",
        ),
        TraceSpan(trace_id="trc_1", phase="verify", component="verifier", outcome="ok"),
    ])
    distiller = PitfallDistiller(
        backend=backend, query_service=query, llm_router=router, config=AppConfig()
    )
    await distiller.distill("trc_1", "bg_1")
    assert router.calls == 1
    assert backend.distilled == [("trc_1", "distilled")]
    assert backend.skills[0]["dedup_key"] == "code_craftsman:shell:LOOP_REPEAT"


@pytest.mark.asyncio
async def test_proposal_generation_and_apply_are_human_confirmed(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)
    store = WorkerSpecStore(workspace / "workers", git_engine=engine, repo_root=workspace)
    spec = WorkerSpec(identity=WorkerIdentitySpec(slug="looper", name="Looper"))
    await store.save(spec, create_only=True)
    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    query = _Query()
    query.analytics = lambda **kwargs: _async_value({
        "top_pitfalls": [{"pitfall_code": "LOOP_REPEAT", "count": 3}],
        "trace_count": 4,
    })
    service = ProposalService(backend=backend, spec_store=store, query_service=query)
    try:
        created = await service.generate_for_worker("looper")
        assert len(created) == 1
        proposal_id = created[0]["proposal_id"]
        assert store.get("looper").output.system_instructions == ""
        applied = await service.apply(proposal_id)
        assert applied["status"] == "applied"
        assert applied["applied_git_commit"]
        assert "同一工具" in store.get("looper").output.system_instructions
        reverted = await service.revert(proposal_id)
        assert reverted["status"] == "reverted"
        assert reverted["reverted_git_commit"]
    finally:
        await backend.close()


async def _async_value(value: Any) -> Any:
    return value
