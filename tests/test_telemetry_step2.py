from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock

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

    async def analytics_between(self, **kwargs: Any) -> Dict[str, Any]:
        return {"trace_count": 0}

    async def worker_pitfall_trace_ids(self, **kwargs: Any) -> List[str]:
        return []


class _ProposalQuery(_Query):
    def __init__(self, spans: List[TraceSpan], evidence: Dict[str, List[str]] | None = None) -> None:
        super().__init__(spans)
        self.evidence = evidence or {}
        self.evidence_calls: List[Dict[str, Any]] = []
        self.windows: List[Dict[str, Any]] = []
        self.metrics_by_window: Dict[tuple[float, float], Dict[str, Any]] = {}

    async def analytics_between(self, **kwargs: Any) -> Dict[str, Any]:
        self.windows.append(kwargs)
        key = (float(kwargs["start_at"]), float(kwargs["end_at"]))
        return self.metrics_by_window.get(key, {"trace_count": 0})

    async def worker_pitfall_trace_ids(self, **kwargs: Any) -> List[str]:
        self.evidence_calls.append(kwargs)
        return list(self.evidence.get(str(kwargs["pitfall_code"]), []))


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


async def _proposal_service(
    tmp_path: Path,
    query: _ProposalQuery,
    *,
    backend: SQLiteMemoryStore | None = None,
) -> tuple[ProposalService, WorkerSpecStore, SQLiteMemoryStore]:
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)
    store = WorkerSpecStore(workspace / "workers", git_engine=engine, repo_root=workspace)
    await store.save(
        WorkerSpec(identity=WorkerIdentitySpec(slug="looper", name="Looper")),
        create_only=True,
    )
    backend = backend or SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    return ProposalService(backend=backend, spec_store=store, query_service=query), store, backend


def _pitfall_trace(trace_id: str = "trc_failed", *, outcome: str = "error") -> TraceSpan:
    return TraceSpan(
        trace_id=trace_id,
        ticket_id="bg_1",
        phase="execute",
        component="tool:shell",
        worker_slug="looper",
        run_mode="prod",
        outcome=outcome,
        pitfall_code="LOOP_REPEAT",
    )


async def _wait_for_proposals(service: ProposalService, count: int) -> List[Dict[str, Any]]:
    async def _poll() -> List[Dict[str, Any]]:
        for _ in range(100):
            proposals = await service.list_for_worker("looper")
            if len(proposals) >= count:
                return proposals
            await asyncio.sleep(0.01)
        return proposals

    return await asyncio.wait_for(_poll(), timeout=2)


@pytest.mark.asyncio
async def test_failed_trace_triggers_one_proposal_and_skips_clean_trace(tmp_path: Path) -> None:
    query = _ProposalQuery([_pitfall_trace()], {"LOOP_REPEAT": ["trc_failed"]})
    service, _, backend = await _proposal_service(tmp_path, query)
    try:
        await service.start()
        await asyncio.gather(*[
            service.enqueue_trace("trc_failed", "bg_1", "looper", "prod")
            for _ in range(8)
        ])
        proposals = await _wait_for_proposals(service, 1)
        assert len(proposals) == 1
        assert proposals[0]["evidence_trace_ids_json"] == ["trc_failed"]
        await service.enqueue_trace("trc_failed", "bg_1", "looper", "prod")
        await service.enqueue_trace("missing", "bg_1", "looper", "prod")
        await asyncio.sleep(0.35)
        assert len(await service.list_for_worker("looper")) == 1

        query.spans = [_pitfall_trace("trc_clean", outcome="ok")]
        query.evidence["LOOP_REPEAT"] = ["trc_clean"]
        await service.enqueue_trace("trc_clean", "bg_1", "looper", "prod")
        await asyncio.sleep(0.1)
        assert len(await service.list_for_worker("looper")) == 1
    finally:
        await service.stop()
        await backend.close()


@pytest.mark.asyncio
async def test_successful_trace_with_pitfall_still_triggers_proposal(tmp_path: Path) -> None:
    query = _ProposalQuery(
        [_pitfall_trace("trc_recovered", outcome="ok")],
        {"LOOP_REPEAT": ["trc_recovered"]},
    )
    service, _, backend = await _proposal_service(tmp_path, query)
    try:
        await service.start()
        await service.enqueue_trace("trc_recovered", "bg_1", "looper", "prod")
        proposals = await _wait_for_proposals(service, 1)
        assert proposals[0]["evidence_trace_ids_json"] == ["trc_recovered"]
    finally:
        await service.stop()
        await backend.close()


@pytest.mark.asyncio
async def test_generation_evidence_prioritizes_trigger_and_deduplicates_pending(tmp_path: Path) -> None:
    evidence = [f"trc_{index}" for index in range(60)]
    query = _ProposalQuery(
        [_pitfall_trace()],
        {
            "LOOP_REPEAT": evidence,
            "VERIFIER_REJECT": ["trc_verify", "trc_verify"],
        },
    )
    query.analytics = AsyncMock(return_value={"top_pitfalls": [
        {"pitfall_code": "LOOP_REPEAT", "count": 4},
        {"pitfall_code": "VERIFIER_REJECT", "count": 3},
        {"pitfall_code": "VERIFIER_REJECT", "count": 3},
    ]})
    service, _, backend = await _proposal_service(tmp_path, query)
    try:
        created = await service.generate_for_worker("looper", trigger_trace_id="trc_failed")
        assert len(created) == 2
        loop = next(item for item in created if item["pitfall_code"] == "LOOP_REPEAT")
        ids = json.loads(loop["evidence_trace_ids_json"])
        assert ids[0] == "trc_failed"
        assert ids[1:] == evidence[:49]
        assert len(ids) == 50
        verify = next(item for item in created if item["pitfall_code"] == "VERIFIER_REJECT")
        assert json.loads(verify["evidence_trace_ids_json"]) == ["trc_verify"]
        assert await service.generate_for_worker("looper", trigger_trace_id="trc_other") == []
        assert query.worker_pitfall_trace_ids
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_apply_freezes_before_and_present_dynamic_after_revert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1_800_000_000.0
    query = _ProposalQuery([_pitfall_trace()], {"LOOP_REPEAT": ["trc_failed"]})
    before = {"trace_count": 4, "success_rate": 0.5}
    after = {"trace_count": 2, "success_rate": 1.0}
    query.metrics_by_window[(now - 7 * 86400, now)] = before
    query.metrics_by_window[(now, now + 2 * 86400)] = after
    query.metrics_by_window[(now, now + 3 * 86400)] = after
    service, _, backend = await _proposal_service(tmp_path, query)
    persist = AsyncMock(wraps=backend.update_worker_proposal_metrics)
    monkeypatch.setattr(backend, "update_worker_proposal_metrics", persist)
    try:
        created = await service.generate_for_worker("looper", trigger_trace_id="trc_failed")
        proposal_id = created[0]["proposal_id"]
        monkeypatch.setattr("brain.telemetry.proposals.time.time", lambda: now)
        applied = await service.apply(proposal_id)
        assert json.loads(applied["before_metrics_json"]) == before
        assert json.loads(applied["after_metrics_json"]) == {}
        assert applied["before_window_complete"] is True
        assert applied["after_window_complete"] is False
        assert applied["before_observed_until"] == now
        assert applied["after_observed_until"] == now
        assert query.windows[0] == {
            "start_at": now - 7 * 86400, "end_at": now, "worker_slug": "looper",
            "pitfall_code": "LOOP_REPEAT",
        }

        monkeypatch.setattr("brain.telemetry.proposals.time.time", lambda: now + 2 * 86400)
        presented = (await service.list_for_worker("looper"))[0]
        assert json.loads(presented["after_metrics_json"]) == after
        assert presented["after_observed_until"] == now + 2 * 86400

        monkeypatch.setattr("brain.telemetry.proposals.time.time", lambda: now + 3 * 86400)
        reverted = await service.revert(proposal_id)
        assert json.loads(reverted["before_metrics_json"]) == before
        assert json.loads(reverted["after_metrics_json"]) == after
        assert reverted["after_observed_until"] == now + 3 * 86400
        assert reverted["after_window_complete"] is False
        assert all(call["end_at"] == now + 3 * 86400 for call in query.windows[2:])
        stored = await backend.get_worker_proposal(proposal_id)
        assert stored["before_metrics_json"] == before
        assert stored["after_metrics_json"] == after
        assert persist.await_count >= 2
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_present_after_caps_at_seven_days_and_no_samples_are_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1_800_000_000.0
    query = _ProposalQuery([_pitfall_trace()], {"LOOP_REPEAT": ["trc_failed"]})
    service, _, backend = await _proposal_service(tmp_path, query)
    try:
        created = await service.generate_for_worker("looper", trigger_trace_id="trc_failed")
        proposal_id = created[0]["proposal_id"]
        monkeypatch.setattr("brain.telemetry.proposals.time.time", lambda: now)
        await service.apply(proposal_id)
        monkeypatch.setattr("brain.telemetry.proposals.time.time", lambda: now + 9 * 86400)
        proposals = await service.list_for_worker("looper")
        assert json.loads(proposals[0]["before_metrics_json"]) == {}
        assert json.loads(proposals[0]["after_metrics_json"]) == {}
        assert proposals[0]["before_window_complete"] is True
        assert proposals[0]["after_window_complete"] is True
        assert proposals[0]["after_observed_until"] == now + 7 * 86400
        assert query.windows[-1] == {
            "start_at": now, "end_at": now + 7 * 86400, "worker_slug": "looper",
            "pitfall_code": "LOOP_REPEAT",
        }
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_concurrent_generation_for_worker_creates_one_proposal(tmp_path: Path) -> None:
    query = _ProposalQuery([_pitfall_trace()], {"LOOP_REPEAT": ["trc_failed"]})
    service, _, backend = await _proposal_service(tmp_path, query)
    try:
        results = await asyncio.gather(*[
            service.generate_for_worker("looper", trigger_trace_id=f"trc_{index}")
            for index in range(8)
        ])
        assert sum(len(items) for items in results) == 1
        assert len(await service.list_for_worker("looper")) == 1
    finally:
        await backend.close()
async def _async_value(value: Any) -> Any:
    return value


@pytest.mark.asyncio
async def test_by_task_route_and_trace_inspect_with_real_query_service(tmp_path: Path) -> None:
    backend = SQLiteMemoryStore(str(tmp_path / "memory.db"))
    await backend.initialize()
    try:
        await backend.add_trace_spans([
            TraceSpan(
                trace_id="trc_real",
                ticket_id="bg_real",
                phase="execute",
                component="tool:shell",
                worker_slug="code_craftsman",
                outcome="error",
                pitfall_code="LOOP_REPEAT",
                summary="repeated shell error",
            )
        ])
        query = TraceQueryService(backend)
        app = FastAPI()
        app.state.trace_query_service = query
        app.state.proposal_service = SimpleNamespace()
        deps = RouteDeps(
            hub=None, config=AppConfig(), model_store=None, mcp=None, oauth=None,
            backend=backend, task_runner=None, loopback_hosts={"127.0.0.1", "testclient"},
            settings_config_path=None, config_injected=True,
            desktop_command_runner=None, probe_transport=None,
        )
        app.include_router(build_traces_router(deps=deps))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            resp = await client.get("/api/traces/by-task/bg_real")
            assert resp.status_code == 200
            body = resp.json()
            assert body["trace_id"] == "trc_real"
            assert len(body["trace"]["spans"]) == 1
            assert body["trace"]["spans"][0]["trace_id"] == "trc_real"

        tool = TraceInspectTool()
        tool.set_query_service(query)
        ctx = ToolExecutionContext(
            turn_id="turn_real", session_id="s1", config=AppConfig(),
            trace_id="trc_real", origin_turn_id="turn_real",
        )
        result = await tool.execute({"mode": "task_pitfalls", "task_id": "bg_real"}, ctx)
        assert result.ok is True
        assert "LOOP_REPEAT" in result.output
    finally:
        await backend.close()
