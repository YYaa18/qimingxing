from __future__ import annotations

import time
from pathlib import Path

import pytest

from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.telemetry.models import PitfallCode, TraceSpan
from brain.telemetry.query import QueryService, TraceQueryService


def _span(span_id: str, **overrides) -> TraceSpan:
    now = time.time()
    values = {
        "span_id": span_id,
        "trace_id": "tr-1",
        "phase": "execute",
        "component": "tool:shell",
        "worker_slug": "coder",
        "started_at": now,
    }
    values.update(overrides)
    return TraceSpan(**values)


async def test_batch_write_is_atomic_and_isolates_failures(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    await store.add_trace_spans([_span("sp-1"), _span("sp-2", ticket_id="task-1")])
    with pytest.raises(Exception):
        await store.add_trace_spans([_span("sp-3"), _span("sp-1")])
    spans, cursor = await store.get_trace_spans("tr-1", limit=10)
    assert [span.span_id for span in spans] == ["sp-1", "sp-2"]
    assert cursor is None
    assert await store.get_trace_by_task("task-1") == "tr-1"
    assert await store.get_trace_by_task("missing") is None
    await store.close()


async def test_stable_cursor_pagination_and_abandoned_filter(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    await store.add_trace_spans(
        [
            _span("sp-b", started_at=10.0),
            _span("sp-a", started_at=10.0),
            _span("sp-c", started_at=11.0),
            _span("sp-old", started_at=9.0, is_abandoned=True),
        ]
    )
    page, cursor = await store.get_trace_spans("tr-1", limit=2)
    assert [span.span_id for span in page] == ["sp-a", "sp-b"]
    assert cursor == (10.0, "sp-b")
    page, cursor = await store.get_trace_spans("tr-1", limit=2, cursor=cursor)
    assert [span.span_id for span in page] == ["sp-c"]
    assert cursor is None
    page, _ = await store.get_trace_spans("tr-1", include_abandoned=True, limit=10)
    assert [span.span_id for span in page] == ["sp-old", "sp-a", "sp-b", "sp-c"]
    assert page[0].is_abandoned is True
    await store.close()


async def test_summary_and_query_service(tmp_path: Path) -> None:
    assert TraceQueryService is QueryService
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    await store.add_trace_spans(
        [
            _span(
                "sp-bad",
                trace_id="tr-query",
                started_at=10.0,
                pitfall_code=PitfallCode.GIT_CONFLICT,
                duration_ms=50,
                prompt_tokens=20,
                completion_tokens=5,
            ),
            _span(
                "sp-fix",
                trace_id="tr-query",
                started_at=11.0,
                pitfall_code=PitfallCode.GIT_CONFLICT,
                resolved=True,
                recovery_span_id="sp-fix",
                duration_ms=25,
            ),
        ]
    )
    service = QueryService(store)
    trace = await service.get_trace("tr-query")
    assert len(trace["spans"]) == 2
    assert trace["next_cursor"] is None
    assert trace["summary"]["total_spans"] == 2
    assert trace["summary"]["pitfall_count"] == 2
    assert trace["summary"]["unresolved_pitfall_count"] == 1
    assert (await service.get_by_task("missing")) is None
    pitfalls = await service.get_pitfalls("tr-query")
    assert pitfalls[0]["count"] == 2
    assert pitfalls[0]["unresolved_count"] == 1
    empty = await QueryService(object()).analytics()
    assert empty["trace_count"] == 0
    assert await QueryService(object()).get_by_task("task") is None
    await store.close()


async def test_analytics_are_sql_prod_only_and_verifier_led(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    now = time.time()
    await store.add_trace_spans(
        [
            _span("ok-tool", trace_id="ok", component="tool:shell", outcome="ok", prompt_tokens=10, completion_tokens=5, duration_ms=100),
            _span("ok-verify", trace_id="ok", phase="verify", component="verifier", outcome="ok"),
            _span("fail-tool", trace_id="fail", component="tool:shell", outcome="error", pitfall_code=PitfallCode.GIT_CONFLICT, prompt_tokens=20, completion_tokens=10, duration_ms=300),
            _span("fail-verify", trace_id="fail", phase="verify", component="verifier", outcome="error"),
            _span("rework-verify", trace_id="rework", phase="verify", component="verifier", outcome="error", started_at=now - 10),
            _span("rework-fixed", trace_id="rework", phase="verify", component="verifier", outcome="ok", started_at=now - 5),
            _span("dry", trace_id="dry", run_mode="dry_run", component="tool:shell", outcome="error"),
            _span("abandoned", trace_id="ok", component="tool:shell", outcome="error", is_abandoned=True),
            _span("other-worker", trace_id="other", worker_slug="writer", component="tool:shell", outcome="ok"),
            _span("stale", trace_id="stale", started_at=now - 40 * 86400),
        ]
    )
    analytics = await store.get_trace_analytics(window_days=7, worker_slug="coder")
    assert analytics["trace_count"] == 3
    assert analytics["success_rate"] == pytest.approx(2 / 3)
    assert analytics["average_steps"] == pytest.approx(2 / 3)
    assert analytics["tool_calls"] == 2
    assert analytics["tool_failure_rate"] == 0.5
    assert analytics["top_pitfalls"][0]["pitfall_code"] == "GIT_CONFLICT"
    assert analytics["average_tokens"] == pytest.approx(45 / 3)
    assert (await QueryService(store).analytics(window_days=7))["trace_count"] == 4
    await store.close()


async def test_cleanup_retention_and_snapshot_exclusion(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    now = time.time()
    await store.add_trace_spans(
        [_span("old", started_at=now - 31 * 86400), _span("new", started_at=now)]
    )
    snapshot = tmp_path / "snapshot.jsonl"
    await store.export_snapshot(snapshot)
    assert "trace_spans" not in snapshot.read_text(encoding="utf-8")
    assert await store.cleanup_trace_spans(retention_days=30) == 1
    spans, _ = await store.get_trace_spans("tr-1", limit=10)
    assert [span.span_id for span in spans] == ["new"]
    await store.close()


async def test_worker_proposal_crud_cas_and_serialized_json(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    await store.create_worker_proposal(
        {
            "proposal_id": "prp-1",
            "worker_slug": "coder",
            "pitfall_code": "GIT_CONFLICT",
            "title": "Avoid conflicts",
            "rationale": "Repeated conflict",
            "patch_json": '{"after_yaml": "name: coder"}',
            "evidence_trace_ids_json": ["tr-1"],
            "before_metrics_json": {"success_rate": 0.5},
            "base_git_commit": "base123",
        }
    )
    proposal = await store.get_worker_proposal("prp-1")
    assert proposal is not None
    assert proposal["patch_json"] == {"after_yaml": "name: coder"}
    assert proposal["evidence_trace_ids_json"] == ["tr-1"]
    assert proposal["status"] == "pending"
    assert len(await store.list_worker_proposals("coder", status="pending")) == 1
    assert await store.list_worker_proposals("writer") == []
    assert await store.update_worker_proposal_status(
        "prp-1", "pending", "applied", applied_git_commit="applied123"
    ) is True
    assert await store.update_worker_proposal_status(
        "prp-1", "pending", "applied", applied_git_commit="applied123"
    ) is False
    proposal = await store.get_worker_proposal("prp-1")
    assert proposal is not None
    assert proposal["applied_git_commit"] == "applied123"
    assert proposal["applied_at"] is not None
    assert await store.update_worker_proposal_status(
        "prp-1", "applied", "reverted", reverted_git_commit="reverted123"
    ) is True
    proposal = await store.get_worker_proposal("prp-1")
    assert proposal is not None
    assert proposal["reverted_git_commit"] == "reverted123"
    assert proposal["reverted_at"] is not None
    await store.close()


async def test_distillation_idempotency_and_pitfall_skill_observation(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    assert await store.is_trace_distilled("tr-1") is False
    await store.mark_trace_distilled("tr-1", "task-1", "running")
    assert await store.is_trace_distilled("tr-1") is True
    await store.mark_trace_distilled("tr-1", "task-1", "done")
    skill_id = await store.upsert_pitfall_skill(
        dedup_key="coder/shell/GIT_CONFLICT",
        worker_slug="coder",
        tool_name="shell",
        pitfall_code="GIT_CONFLICT",
        name="Avoid git conflicts",
        trigger_intent="merge work",
        wrong_action="force merge",
        correct_action="resolve conflicts",
        confidence=0.9,
    )
    assert await store.upsert_pitfall_skill(
        dedup_key="coder/shell/GIT_CONFLICT",
        worker_slug="coder",
        tool_name="shell",
        pitfall_code="GIT_CONFLICT",
        name="Avoid git conflicts",
        trigger_intent="merge work",
        wrong_action="force merge",
        correct_action="resolve conflicts",
        confidence=0.9,
    ) == skill_id
    await store.record_pitfall_observation(skill_id, success=False)
    await store.record_pitfall_observation(skill_id, success=False)
    await store.record_pitfall_observation(skill_id, success=False)
    assert (await store.get_skill(skill_id)).status == "deprecated"
    await store.close()
