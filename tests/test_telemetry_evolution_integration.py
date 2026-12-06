from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from brain.git_engine import GitEngine
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.telemetry.efficacy import SkillEfficacyService
from brain.telemetry.models import TraceSpan
from brain.telemetry.proposals import ProposalService
from brain.telemetry.query import TraceQueryService
from brain.workers import WorkerIdentitySpec, WorkerSpec, WorkerSpecStore


@pytest.mark.asyncio
async def test_real_sqlite_evolution_loop_from_failure_to_metrics_and_revert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = time.time()
    workspace = tmp_path / "workspace"
    engine = GitEngine()
    await engine.ensure_workspace_repo(workspace)
    spec_store = WorkerSpecStore(workspace / "workers", git_engine=engine, repo_root=workspace)
    await spec_store.save(
        WorkerSpec(identity=WorkerIdentitySpec(slug="looper", name="Looper")),
        create_only=True,
    )
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    await backend.initialize()
    query = TraceQueryService(backend)
    proposal_service = ProposalService(backend=backend, spec_store=spec_store, query_service=query)
    efficacy = SkillEfficacyService(backend=backend, query_service=query, retry_delay_sec=0.001)
    try:
        failed_spans = [
            TraceSpan(
                trace_id=f"trc_failed_{index}",
                ticket_id=f"bg_failed_{index}",
                phase="execute",
                component="tool:shell_exec",
                worker_slug="looper",
                outcome="error",
                pitfall_code="LOOP_REPEAT",
                started_at=now - (index + 1) * 3600,
            )
            for index in range(3)
        ]
        await backend.add_trace_spans(failed_spans)
        created = await proposal_service.generate_for_worker("looper", trigger_trace_id="trc_failed_0")
        assert len(created) == 1
        proposal_id = created[0]["proposal_id"]
        assert set(json.loads(created[0]["evidence_trace_ids_json"])) == {span.trace_id for span in failed_spans}

        monkeypatch.setattr("brain.telemetry.proposals.time.time", lambda: now)
        applied = await proposal_service.apply(proposal_id)
        assert applied["status"] == "applied"
        assert json.loads(applied["before_metrics_json"])["trace_count"] == 3
        assert json.loads(applied["before_metrics_json"])["pitfall_rate"] == 1.0

        skill_id = await backend.upsert_pitfall_skill(
            dedup_key="looper:shell_exec:LOOP_REPEAT",
            worker_slug="looper",
            tool_name="shell_exec",
            pitfall_code="LOOP_REPEAT",
            name="Looper loop avoidance",
            trigger_intent="repeated shell failure",
            wrong_action="repeat the same command",
            correct_action="inspect the error and change approach",
            confidence=0.9,
        )
        await backend.add_trace_spans([
            TraceSpan(
                trace_id="trc_after",
                ticket_id="bg_after",
                phase="execute",
                component="worker",
                worker_slug="looper",
                outcome="ok",
                started_at=now + 1,
            ),
            TraceSpan(
                trace_id="trc_after",
                ticket_id="bg_after",
                phase="execute",
                component="tool:shell_exec",
                worker_slug="looper",
                outcome="error",
                pitfall_code="LOOP_REPEAT",
                injected_skill_ids=[skill_id],
                started_at=now + 2,
            ),
        ])
        monkeypatch.setattr("brain.telemetry.proposals.time.time", lambda: now + 3)
        presented = (await proposal_service.list_for_worker("looper"))[0]
        assert json.loads(presented["after_metrics_json"])["trace_count"] == 1
        assert json.loads(presented["after_metrics_json"])["pitfall_rate"] == 1.0
        assert presented["after_window_complete"] is False

        efficacy.start()
        efficacy.enqueue_trace("trc_after", "bg_after", "looper", True, "prod")
        await asyncio.wait_for(efficacy._queue.join(), timeout=1)
        skill = await backend.get_skill(skill_id)
        assert skill is not None and skill.failure_count == 1

        reverted = await proposal_service.revert(proposal_id)
        assert reverted["status"] == "reverted"
        assert reverted["applied_git_commit"]
        assert reverted["reverted_git_commit"]
    finally:
        await efficacy.stop()
        await proposal_service.stop()
        await backend.close()
