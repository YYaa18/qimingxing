from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes.traces import build_traces_router
from brain.config import AppConfig
from brain.telemetry.models import TraceSummary
from brain.telemetry.query import QueryService
from brain.workers.store import WorkerSpecError


class _FakeTraceBackend:
    def __init__(self) -> None:
        self.spans = [
            {
                "span_id": "spn_1",
                "trace_id": "trc_demo",
                "component": "worker",
                "worker_slug": "code_craftsman",
                "input_preview": "检查 /Users/alice/app.py，不要泄漏 sk-secret99999999",
                "pitfall_code": "PATH_MANDATE_VIOLATION",
                "prompt_tokens": 1000,
                "cached_tokens": 750,
            }
        ]
        self.summary = {
            "trace_id": "trc_demo",
            "total_spans": 1,
            "prompt_tokens": 1000,
            "cached_tokens": 750,
            "completion_tokens": 200,
            "estimated_cost_cny": 0.02,
        }

    async def get_trace_spans(self, trace_id: str, **kwargs: Any):
        if trace_id != "trc_demo":
            return [], None
        return list(self.spans), None

    async def get_trace_summary(self, trace_id: str):
        if trace_id != "trc_demo":
            return None
        return dict(self.summary)


class _FakeProposalService:
    def __init__(self, *, allow_gate: bool = True) -> None:
        self.allow_gate = allow_gate
        self.last_apply_kwargs: Dict[str, Any] = {}

    async def run_regression_gate(self, proposal_id: str, **kwargs: Any) -> Dict[str, Any]:
        return {
            "passed": self.allow_gate,
            "total_cases": 2,
            "passed_cases": 2 if self.allow_gate else 1,
            "pass_rate": 1.0 if self.allow_gate else 0.5,
            "min_pass_rate": float(kwargs.get("min_pass_rate", 0.8)),
            "skipped": False,
            "reason": "ok" if self.allow_gate else "pass rate too low",
            "case_results": [],
        }

    async def apply(self, proposal_id: str, **kwargs: Any) -> Dict[str, Any]:
        self.last_apply_kwargs = dict(kwargs)
        if kwargs.get("run_regression_gate") and not self.allow_gate:
            raise WorkerSpecError("Dry-Run 回归门禁未通过：pass rate too low")
        payload: Dict[str, Any] = {
            "proposal_id": proposal_id,
            "worker_slug": kwargs.get("expected_slug", "code_craftsman"),
            "status": "applied",
            "patch_json": "{}",
        }
        if kwargs.get("run_regression_gate"):
            payload["regression_gate"] = await self.run_regression_gate(proposal_id, **kwargs)
        return payload


def _build_client(*, allow_gate: bool = True) -> tuple[TestClient, _FakeProposalService]:
    app = FastAPI()
    app.state.config = AppConfig()
    app.state.trace_query_service = QueryService(_FakeTraceBackend())
    proposal_svc = _FakeProposalService(allow_gate=allow_gate)
    app.state.proposal_service = proposal_svc
    deps = SimpleNamespace(loopback_hosts={"127.0.0.1", "testclient", "::1"})
    app.include_router(build_traces_router(deps=deps))  # type: ignore[arg-type]
    return TestClient(app), proposal_svc


def test_trace_summary_exposes_cache_hit_ratio() -> None:
    s1 = TraceSummary(trace_id="t1", prompt_tokens=1000, cached_tokens=600)
    assert s1.cache_hit_ratio == 0.6
    s0 = TraceSummary(trace_id="t0", prompt_tokens=0, cached_tokens=0)
    assert s0.cache_hit_ratio == 0.0

    client, _ = _build_client()
    resp = client.get("/api/traces/trc_demo")
    assert resp.status_code == 200
    summary = resp.json()["trace"]["summary"]
    assert summary["cache_hit_ratio"] == 0.75


def test_export_trace_eval_endpoint_sanitizes_and_writes_optional_yaml(tmp_path: Path) -> None:
    client, _ = _build_client()

    missing = client.post("/api/traces/trc_missing/export-eval")
    assert missing.status_code == 404

    resp = client.post(
        "/api/traces/trc_demo/export-eval",
        json={"write_file": True, "output_dir": str(tmp_path)},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["case"]["id"] == "pitfall_trc_demo"
    assert "/Users/alice" not in data["case"]["goal_prompt"]
    assert "sk-secret" not in data["case"]["goal_prompt"]
    assert "pitfall_trc_demo" in data["yaml_text"]
    assert Path(data["output_path"]).is_file()


def test_proposal_regression_gate_preview_and_apply_modes() -> None:
    # Mode 1: legacy empty-body apply still works with run_regression_gate=False.
    client_ok, svc_ok = _build_client(allow_gate=True)
    legacy = client_ok.post("/api/workers/code_craftsman/proposals/prp_1/apply")
    assert legacy.status_code == 200
    assert "run_regression_gate" not in svc_ok.last_apply_kwargs

    # Mode 2: preview regression gate returns structured pass_rate.
    preview = client_ok.post(
        "/api/workers/code_craftsman/proposals/prp_1/regression-gate",
        json={"window_days": 30, "max_cases": 5, "min_pass_rate": 0.8},
    )
    assert preview.status_code == 200
    assert preview.json()["regression_gate"]["passed"] is True
    assert preview.json()["regression_gate"]["pass_rate"] == 1.0

    # Mode 3: apply with run_regression_gate=True succeeds when gate passes.
    gated_ok = client_ok.post(
        "/api/workers/code_craftsman/proposals/prp_1/apply",
        json={"run_regression_gate": True, "min_pass_rate": 0.8},
    )
    assert gated_ok.status_code == 200
    assert gated_ok.json()["proposal"]["regression_gate"]["passed"] is True

    # Mode 4: apply with run_regression_gate=True returns 409 when gate fails.
    client_fail, _ = _build_client(allow_gate=False)
    gated_fail = client_fail.post(
        "/api/workers/code_craftsman/proposals/prp_1/apply",
        json={"run_regression_gate": True, "min_pass_rate": 0.8},
    )
    assert gated_fail.status_code == 409
    assert "回归门禁未通过" in gated_fail.json()["detail"]
