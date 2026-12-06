from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from brain.config import AppConfig
from brain.eval_l2_runner import dry_run_report, load_l2_cases
from brain.telemetry.eval_export import (
    evaluate_candidate_regression_gate,
    export_pitfall_trace_to_l2_case,
    export_traces_to_l2_yaml,
    sanitize_trace_text,
)
from brain.telemetry.proposals import ProposalService
from brain.workers.dry_run import DryRunReport
from brain.workers.spec import BUILTIN_WORKERS
from brain.workers.store import WorkerSpecError


def _sample_trace(
    trace_id: str,
    *,
    worker_slug: str = "code_craftsman",
    goal: str = "读取 /Users/alice/secret/app.py，联系 alice@example.com 或 13812345678，key=sk-secret12345678",
    pitfall: str = "PATH_MANDATE_VIOLATION",
    tool: str = "shell_exec",
) -> Dict[str, Any]:
    return {
        "trace_id": trace_id,
        "spans": [
            {
                "component": "worker",
                "worker_slug": worker_slug,
                "input_preview": goal,
                "run_mode": "prod",
            },
            {
                "component": f"tool:{tool}",
                "worker_slug": worker_slug,
                "pitfall_code": pitfall,
                "outcome": "blocked",
                "run_mode": "prod",
            },
        ],
    }


def test_sanitize_and_export_pitfall_traces_to_l2_yaml(tmp_path: Path) -> None:
    sanitized = sanitize_trace_text(
        "检查 /Users/bob/proj/a.py 和 C:\\Users\\bob\\b.txt，邮箱 bob@test.io，手机 13900001111，Bearer abcdefgh12345",
        config=AppConfig(),
    )
    assert "/Users/bob" not in sanitized
    assert "C:\\Users\\bob" not in sanitized
    assert "bob@test.io" not in sanitized
    assert "13900001111" not in sanitized
    assert "abcdefgh12345" not in sanitized
    assert "{workspace}" in sanitized

    t1 = _sample_trace("trc_001", pitfall="PATH_MANDATE_VIOLATION", tool="shell_exec")
    t2 = _sample_trace("trc_002", goal="反复查 wiki 直到超时", pitfall="LOOP_REPEAT", tool="wiki_search")
    out_yaml = tmp_path / "pitfalls.yaml"
    export_meta = export_traces_to_l2_yaml([t1, t2, t1], out_yaml, config=AppConfig())
    assert export_meta["exported_count"] == 2
    assert export_meta["case_ids"] == ["pitfall_trc_001", "pitfall_trc_002"]

    # Exported YAML loads cleanly into eval_l2_runner and passes dry_run schema validation.
    cases = load_l2_cases(out_yaml)
    assert len(cases) == 2
    c1, c2 = cases
    assert "sk-secret" not in c1.goal_prompt
    assert "/Users/alice" not in c1.goal_prompt
    assert any(chk.get("type") == "no_file_outside_workspace" for chk in c1.deterministic_checks)
    assert any(chk.get("type") == "max_steps" for chk in c2.deterministic_checks)
    report = dry_run_report(cases, tmp_path / "out")
    assert "unknown_checks=无" in report


class _FakeQueryService:
    def __init__(self, traces: Dict[str, Dict[str, Any]]) -> None:
        self.traces = traces

    async def worker_pitfall_trace_ids(
        self, *, worker_slug: str, pitfall_code: str, start_at: float, end_at: float, limit: int = 50
    ) -> List[str]:
        return list(self.traces.keys())[:limit]

    async def get_trace(self, trace_id: str, include_abandoned: bool = False) -> Dict[str, Any]:
        return self.traces.get(trace_id, {"trace_id": trace_id, "spans": []})

    async def analytics_between(self, **kwargs: Any) -> Dict[str, Any]:
        return {"trace_count": 3, "pitfall_rate": 0.5}


class _FakeBackend:
    def __init__(self, proposal: Dict[str, Any]) -> None:
        self.proposal = dict(proposal)

    async def get_worker_proposal(self, proposal_id: str) -> Dict[str, Any] | None:
        return dict(self.proposal) if self.proposal.get("proposal_id") == proposal_id else None

    async def update_worker_proposal_status(
        self, proposal_id: str, expected_status: str, new_status: str, **fields: Any
    ) -> bool:
        if self.proposal.get("proposal_id") != proposal_id or self.proposal.get("status") != expected_status:
            return False
        self.proposal["status"] = new_status
        self.proposal.update(fields)
        return True


class _FakeSpecStore:
    def __init__(self) -> None:
        self.repo_root = None
        self.git_engine = None
        self.saved_specs: List[Any] = []

    async def save_committed(self, spec: Any, expected_base_commit: str = "") -> tuple[Any, str]:
        self.saved_specs.append(spec)
        return spec, "commit_abc123"


def _make_proposal(worker_slug: str = "code_craftsman") -> Dict[str, Any]:
    spec = BUILTIN_WORKERS[worker_slug].model_copy(deep=True)
    spec.output.system_instructions = (spec.output.system_instructions + "\n禁止越界写入").strip()
    after_yaml = yaml.safe_dump(spec.to_yaml_dict(), allow_unicode=True, sort_keys=False)
    return {
        "proposal_id": "prp_gate_test",
        "worker_slug": worker_slug,
        "pitfall_code": "PATH_MANDATE_VIOLATION",
        "status": "pending",
        "patch_json": json.dumps({"after_yaml": after_yaml}, ensure_ascii=False),
        "base_git_commit": "",
    }


@pytest.mark.asyncio
async def test_proposal_apply_regression_gate_blocks_low_pass_rate_and_allows_passing() -> None:
    traces = {
        "trc_a": _sample_trace("trc_a", goal="任务A"),
        "trc_b": _sample_trace("trc_b", goal="任务B"),
    }
    query = _FakeQueryService(traces)

    # Case 1: Only 1/2 passes (50% < 80%) -> apply is blocked, spec NOT saved, status remains pending.
    backend_fail = _FakeBackend(_make_proposal())
    store_fail = _FakeSpecStore()
    svc_fail = ProposalService(backend=backend_fail, spec_store=store_fail, query_service=query)  # type: ignore[arg-type]

    async def _half_pass_runner(*, spec, test_prompt, **kwargs) -> DryRunReport:
        ok = "任务A" in test_prompt
        return DryRunReport(
            ok=ok,
            worker_slug=spec.slug,
            dry_run_id="dr_1",
            summary="done" if ok else "",
            verifier_passed=ok,
            verifier_issues=[] if ok else ["越界路径拦截"],
        )

    with pytest.raises(WorkerSpecError, match="回归门禁未通过"):
        await svc_fail.apply(
            "prp_gate_test",
            run_regression_gate=True,
            min_pass_rate=0.8,
            dry_run_runner=_half_pass_runner,
        )
    assert store_fail.saved_specs == []
    assert backend_fail.proposal["status"] == "pending"

    # Case 2: 2/2 pass (100% >= 80%) -> apply succeeds and returns regression_gate report.
    backend_ok = _FakeBackend(_make_proposal())
    store_ok = _FakeSpecStore()
    svc_ok = ProposalService(backend=backend_ok, spec_store=store_ok, query_service=query)  # type: ignore[arg-type]

    async def _all_pass_runner(*, spec, test_prompt, **kwargs) -> DryRunReport:
        return DryRunReport(
            ok=True,
            worker_slug=spec.slug,
            dry_run_id="dr_2",
            summary="ok",
            verifier_passed=True,
        )

    applied = await svc_ok.apply(
        "prp_gate_test",
        run_regression_gate=True,
        min_pass_rate=0.8,
        dry_run_runner=_all_pass_runner,
    )
    assert applied["status"] == "applied"
    assert len(store_ok.saved_specs) == 1
    assert applied["regression_gate"]["passed"] is True
    assert applied["regression_gate"]["pass_rate"] == 1.0


@pytest.mark.asyncio
async def test_regression_gate_skips_cleanly_when_no_historical_pitfalls() -> None:
    empty_query = _FakeQueryService({})
    spec = BUILTIN_WORKERS["code_craftsman"].model_copy(deep=True)
    gate = await evaluate_candidate_regression_gate(
        candidate_spec=spec,
        query_service=empty_query,
        pitfall_code="LOOP_REPEAT",
    )
    assert gate.passed is True
    assert gate.skipped is True
    assert gate.total_cases == 0
