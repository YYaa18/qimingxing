from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from brain.memory.models import MemorySkill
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


async def test_injected_skill_ids_round_trip_as_strings(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    await store.add_trace_spans([
        _span("sp-injected", injected_skill_ids=["skill-a", "skill-b"]),
    ])
    spans, _ = await store.get_trace_spans("tr-1", limit=10)
    assert spans[0].injected_skill_ids == ["skill-a", "skill-b"]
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
            _span("ok-tool", trace_id="ok", component="tool:shell", outcome="ok", prompt_tokens=10, completion_tokens=5, duration_ms=100, estimated_cost_cny=0.1),
            _span("ok-verify", trace_id="ok", phase="verify", component="verifier:quality", outcome="ok"),
            _span("fail-tool", trace_id="fail", component="tool:shell", outcome="error", pitfall_code=PitfallCode.GIT_CONFLICT, prompt_tokens=20, completion_tokens=10, duration_ms=300, estimated_cost_cny=0.2),
            _span("fail-verify", trace_id="fail", phase="verify", component="verifier", outcome="error"),
            _span("rework-verify", trace_id="rework", phase="verify", component="verifier:quality", outcome="error", started_at=now - 10),
            _span("rework-fixed", trace_id="rework", phase="verify", component="verifier", outcome="ok", started_at=now - 5, estimated_cost_cny=0.3),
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
    assert analytics["average_cost_cny"] == pytest.approx(0.2)
    assert analytics["pitfall_rate"] == pytest.approx(1 / 3)
    assert analytics["runs"] == 3
    assert (await QueryService(store).analytics(window_days=7))["trace_count"] == 4
    await store.close()


async def test_analytics_between_and_pitfall_trace_ids_respect_boundaries(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    await store.add_trace_spans(
        [
            _span("before", trace_id="before", started_at=999.0),
            _span("start-tool", trace_id="start", started_at=1000.0, component="tool:shell", pitfall_code=PitfallCode.GIT_CONFLICT, estimated_cost_cny=0.1),
            _span("start-deliver", trace_id="start", started_at=1001.0, phase="deliver", component="deliver", outcome="ok"),
            _span("middle-tool", trace_id="middle", started_at=1500.0, component="tool:shell", outcome="error", pitfall_code=PitfallCode.GIT_CONFLICT, estimated_cost_cny=0.3),
            _span("middle-retry", trace_id="middle", started_at=1550.0, component="tool:shell", outcome="error", pitfall_code=PitfallCode.GIT_CONFLICT),
            _span("middle-verify", trace_id="middle", started_at=1600.0, phase="verify", component="verifier:quality", outcome="error"),
            _span("new-tool", trace_id="new", started_at=1900.0, component="tool:shell", pitfall_code=PitfallCode.GIT_CONFLICT, estimated_cost_cny=0.2),
            _span("new-retry", trace_id="new", started_at=1950.0, component="tool:shell", pitfall_code=PitfallCode.GIT_CONFLICT),
            _span("clean-deliver", trace_id="clean", started_at=1700.0, phase="deliver", component="deliver", outcome="ok", estimated_cost_cny=0.1),
            _span("end", trace_id="end", started_at=2000.0, component="tool:shell", pitfall_code=PitfallCode.GIT_CONFLICT),
            _span("abandoned", trace_id="abandoned", started_at=1800.0, pitfall_code=PitfallCode.GIT_CONFLICT, is_abandoned=True),
            _span("dry", trace_id="dry", started_at=1800.0, pitfall_code=PitfallCode.GIT_CONFLICT, run_mode="dry_run"),
            _span("writer", trace_id="writer", started_at=1800.0, pitfall_code=PitfallCode.GIT_CONFLICT, worker_slug="writer"),
        ]
    )
    service = QueryService(store)
    analytics = await service.analytics_between(
        1000.0, 2000.0, worker_slug="coder", pitfall_code=PitfallCode.GIT_CONFLICT
    )
    assert analytics["runs"] == 4
    assert analytics["pitfall_rate"] == 0.75
    assert analytics["average_cost_cny"] == pytest.approx(0.175)
    assert analytics["success_count"] == 2
    assert await service.worker_pitfall_trace_ids(
        "coder", PitfallCode.GIT_CONFLICT, 1000.0, 2000.0
    ) == ["new", "middle", "start"]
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
    assert proposal["applied_git_commit"] == "applied123"
    assert proposal["reverted_at"] is not None
    await store.update_worker_proposal_metrics(
        "prp-1",
        before_metrics_json={"runs": 3},
        after_metrics_json='{"runs": 4, "success_rate": 0.75}',
    )
    proposal = await store.get_worker_proposal("prp-1")
    assert proposal is not None
    assert proposal["status"] == "reverted"
    assert proposal["before_metrics_json"] == {"runs": 3}
    assert proposal["after_metrics_json"] == {"runs": 4, "success_rate": 0.75}
    assert proposal["applied_git_commit"] == "applied123"
    assert proposal["reverted_git_commit"] == "reverted123"
    await store.close()


async def test_skill_observation_is_atomic_idempotent_and_dry_run_isolated(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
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
    skill = await store.get_skill(skill_id)
    assert skill is not None
    assert skill.dedup_key == "coder/shell/GIT_CONFLICT"
    assert skill.worker_slug == "coder"
    assert skill.tool_name == "shell"
    assert skill.pitfall_code == "GIT_CONFLICT"
    assert skill.evidence_count == 1
    assert skill.last_injected_at == 0.0
    assert skill.consecutive_failures == 0
    await store.add_trace_spans(
        [_span("evidence", trace_id="trace-evidence", ticket_id="task-evidence", injected_skill_ids=[skill_id])]
    )
    results = await asyncio.gather(
        *(
            store.record_skill_observation(
                observation_id="obs-shared",
                task_id="task-evidence",
                trace_id="trace-evidence",
                skill_id=skill_id,
                outcome="failure",
                pitfall_code=PitfallCode.GIT_CONFLICT,
            )
            for _ in range(20)
        )
    )
    assert sum(results) == 1
    assert await store.record_skill_observation(
        observation_id="obs-other-id",
        task_id="task-evidence",
        trace_id="trace-evidence",
        skill_id=skill_id,
        outcome="failure",
        pitfall_code=PitfallCode.GIT_CONFLICT,
    ) is False
    skill = await store.get_skill(skill_id)
    assert skill is not None
    assert (skill.success_count, skill.failure_count, skill.consecutive_failures) == (0, 1, 1)
    assert skill.evidence_count == 2
    for index in (2, 3):
        assert await store.record_skill_observation(
            observation_id=f"obs-{index}",
            task_id=f"task-{index}",
            trace_id=f"trace-{index}",
            skill_id=skill_id,
            outcome="failure",
            pitfall_code=PitfallCode.GIT_CONFLICT,
        )
    skill = await store.get_skill(skill_id)
    assert skill is not None and skill.status == "deprecated"
    assert skill.consecutive_failures == 3
    assert await store.search_skills('"conflicts"') == []
    assert await store.record_skill_observation(
        observation_id="obs-success",
        task_id="task-success",
        trace_id="trace-success",
        skill_id=skill_id,
        outcome="success",
        pitfall_code=PitfallCode.GIT_CONFLICT,
        recovered=True,
    )
    skill = await store.get_skill(skill_id)
    assert skill is not None
    assert skill.consecutive_failures == 0
    assert skill.status == "deprecated"
    assert skill.evidence_count == 5
    assert await store.search_skills('"conflicts"') == []
    before_dry_run = skill
    assert await store.record_skill_observation(
        observation_id="obs-dry",
        task_id="task-dry",
        trace_id="trace-dry",
        skill_id=skill_id,
        outcome="failure",
        pitfall_code=PitfallCode.GIT_CONFLICT,
        run_mode="dry_run",
    ) is False
    assert await store.get_skill(skill_id) == before_dry_run
    await store.close()


async def test_skill_schema_migrates_and_observation_table_contract(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE memory_skills (
                skill_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                trigger_intent TEXT NOT NULL,
                tool_preference TEXT NOT NULL DEFAULT 'shell',
                prerequisites TEXT NOT NULL DEFAULT '',
                steps_json TEXT NOT NULL DEFAULT '[]',
                success_count INTEGER NOT NULL DEFAULT 1,
                failure_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'active',
                updated_at REAL NOT NULL
            );
            """
        )
    store = SQLiteMemoryStore(db_path)
    await store.initialize()
    await store.close()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO memory_skills (skill_id, name, trigger_intent, updated_at) VALUES (?, ?, ?, ?)",
            ("legacy-skill", "Legacy", "legacy intent", 1.0),
        )
        event_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(skill_observation_events)")
        }
    assert event_columns == {
        "observation_id", "task_id", "trace_id", "skill_id", "outcome",
        "pitfall_code", "recovered", "run_mode", "created_at",
    }
    store = SQLiteMemoryStore(db_path)
    await store.initialize()
    skill = await store.get_skill("legacy-skill")
    assert skill is not None
    assert skill.dedup_key == ""
    assert skill.worker_slug == ""
    assert skill.tool_name == ""
    assert skill.pitfall_code == ""
    assert skill.evidence_count == 0
    assert skill.last_injected_at == 0.0
    assert skill.consecutive_failures == 0
    await store.close()


async def test_three_consecutive_failures_deprecate_low_failure_rate_skill(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "trace.db")
    await store.initialize()
    skill = MemorySkill(
        skill_id="reliable-skill",
        name="Reliable procedure",
        trigger_intent="repeat safely",
        success_count=5,
        failure_count=0,
    )
    await store.upsert_skill(skill)
    for index in range(3):
        assert await store.record_skill_observation(
            observation_id=f"failure-{index}",
            task_id=f"task-{index}",
            trace_id=f"trace-{index}",
            skill_id=skill.skill_id,
            outcome="failure",
        )
    updated = await store.get_skill(skill.skill_id)
    assert updated is not None
    assert updated.status == "deprecated"
    assert updated.consecutive_failures == 3
    assert await store.record_skill_observation(
        observation_id="recovered",
        task_id="task-recovered",
        trace_id="trace-recovered",
        skill_id=skill.skill_id,
        outcome="success",
        recovered=True,
    )
    updated = await store.get_skill(skill.skill_id)
    assert updated is not None
    assert updated.consecutive_failures == 0
    assert updated.status == "active"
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
