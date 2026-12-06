from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from brain.telemetry.efficacy import SkillEfficacyService


class Backend:
    def __init__(self, skills: Optional[Dict[str, Any]] = None) -> None:
        self.skills = skills or {}
        self.observations: List[Dict[str, Any]] = []
        self.saved_ids: set[str] = set()

    async def get_skill(self, skill_id: str) -> Any:
        return self.skills.get(skill_id)

    async def record_skill_observation(self, **kwargs: Any) -> bool:
        self.observations.append(kwargs)
        if kwargs["observation_id"] in self.saved_ids:
            return False
        self.saved_ids.add(kwargs["observation_id"])
        return True


class Query:
    def __init__(self, spans: List[Dict[str, Any]], delay: float = 0.0) -> None:
        self.spans = spans
        self.delay = delay
        self.calls = 0

    async def get_trace(self, trace_id: str, **kwargs: Any) -> Dict[str, Any]:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return {"trace_id": trace_id, "spans": self.spans}


def skill(skill_id: str = "skill-pitfall", **overrides: Any) -> SimpleNamespace:
    values = {
        "skill_id": skill_id,
        "kind": "pitfall",
        "dedup_key": "coder:shell_exec:LOOP_REPEAT",
        "worker_slug": "coder",
        "tool_name": "shell_exec",
        "pitfall_code": "LOOP_REPEAT",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def span(component: str = "tool:shell_exec", **overrides: Any) -> Dict[str, Any]:
    values = {
        "phase": "execute",
        "component": component,
        "worker_slug": "coder",
        "outcome": "ok",
        "pitfall_code": None,
        "resolved": False,
        "run_mode": "prod",
        "injected_skill_ids": [],
    }
    values.update(overrides)
    return values


async def observe(
    spans: List[Dict[str, Any]],
    *,
    success: bool = True,
    skills: Optional[Dict[str, Any]] = None,
    delay: float = 0.0,
    trace_id: str = "trc_1",
) -> tuple[Backend, List[Dict[str, Any]], int]:
    backend = Backend(skills)
    query = Query([span(component="worker"), *spans], delay)
    service = SkillEfficacyService(
        backend=backend, query_service=query, retry_delay_sec=0.001,
    )
    service.start()
    service.enqueue_trace(trace_id, "task-1", "coder", success, "prod")
    for _ in range(200):
        if backend.observations:
            break
        await asyncio.sleep(0.002)
    await service.stop()
    return backend, backend.observations, query.calls


@pytest.mark.asyncio
async def test_recurrence_is_failure_including_resolved_recovery() -> None:
    failure = span(
        outcome="error", pitfall_code="LOOP_REPEAT", resolved=True,
        injected_skill_ids=["skill-pitfall", "skill-pitfall"],
    )
    recovery = span("worker:recovery", outcome="ok")
    backend, observations, _ = await observe(
        [failure, recovery], skills={"skill-pitfall": skill()},
    )
    assert len(observations) == 1
    assert observations[0]["outcome"] == "failure"
    assert observations[0]["pitfall_code"] == "LOOP_REPEAT"
    assert observations[0]["recovered"] is True


@pytest.mark.asyncio
async def test_success_without_recurrence_and_with_exercise_is_avoided() -> None:
    backend, observations, _ = await observe([
        span(injected_skill_ids=["skill-pitfall"]),
        span(component="worker", injected_skill_ids=["other"]),
    ], skills={"skill-pitfall": skill()})
    assert len(observations) == 1
    assert observations[0]["outcome"] == "success"
    assert observations[0]["recovered"] is False


@pytest.mark.asyncio
async def test_not_exercised_and_unrelated_tool_do_not_count() -> None:
    backend, observations, _ = await observe([
        span(component="model_turn", injected_skill_ids=["skill-pitfall"]),
    ], skills={"skill-pitfall": skill()})
    assert observations == []
    backend, observations, _ = await observe([
        span(component="tool:web_search", injected_skill_ids=["skill-pitfall"]),
    ], skills={"skill-pitfall": skill()})
    assert observations == []


@pytest.mark.asyncio
async def test_old_skills_without_deterministic_signature_are_skipped() -> None:
    injected = ["legacy", "procedure", "other-worker", "other-tool", "other-code"]
    backend, observations, _ = await observe([
        span(injected_skill_ids=injected),
    ], skills={
        "legacy": skill(kind="procedure"),
        "procedure": skill(dedup_key=""),
        "other-worker": skill(worker_slug="other"),
        "other-tool": skill(tool_name=""),
        "other-code": skill(pitfall_code=""),
    })
    assert observations == []


@pytest.mark.asyncio
async def test_observation_id_is_stable_and_backend_idempotency_is_used() -> None:
    async def run() -> List[Dict[str, Any]]:
        backend, observations, _ = await observe([
            span(injected_skill_ids=["skill-pitfall"]),
        ], skills={"skill-pitfall": skill()})
        return observations

    first, second = await asyncio.gather(run(), run())
    assert first[0]["observation_id"] == second[0]["observation_id"]
    assert first[0]["observation_id"] != ""
    assert first[0]["task_id"] == second[0]["task_id"] == "task-1"


@pytest.mark.asyncio
async def test_duplicate_observation_is_idempotent_at_storage_boundary() -> None:
    backend = Backend({"skill-pitfall": skill()})
    results: List[bool] = []
    original = backend.record_skill_observation

    async def record(**kwargs: Any) -> bool:
        result = await original(**kwargs)
        results.append(result)
        return result

    backend.record_skill_observation = record
    for _ in range(2):
        service = SkillEfficacyService(
            backend=backend,
            query_service=Query([
                span(component="worker"),
                span(injected_skill_ids=["skill-pitfall"]),
            ]),
            retry_delay_sec=0.001,
        )
        service.start()
        service.enqueue_trace("trc_1", "task-1", "coder", True, "prod")
        for _ in range(100):
            if backend.observations and service._queue.empty():
                break
            await asyncio.sleep(0.002)
        await service.stop()
    assert results == [True, False]
    assert backend.observations[0]["observation_id"] == backend.observations[1]["observation_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("run_mode", ["dry_run", "general"])
async def test_dry_run_and_general_are_not_processed(run_mode: str) -> None:
    backend = Backend({"skill-pitfall": skill()})
    query = Query([span(injected_skill_ids=["skill-pitfall"])])
    service = SkillEfficacyService(backend=backend, query_service=query)
    service.start()
    service.enqueue_trace("trc_1", "task-1", run_mode, True, "dry_run")
    await asyncio.sleep(0.01)
    await service.stop()
    assert query.calls == 0
    assert backend.observations == []


@pytest.mark.asyncio
async def test_waits_for_trace_to_land_with_finite_retries() -> None:
    class DelayedQuery(Query):
        async def get_trace(self, trace_id: str, **kwargs: Any) -> Dict[str, Any]:
            result = await super().get_trace(trace_id, **kwargs)
            if self.calls == 1:
                result["spans"] = []
            return result

    backend = Backend({"skill-pitfall": skill()})
    query = DelayedQuery([
        span(component="worker"), span(injected_skill_ids=["skill-pitfall"]),
    ], delay=0.001)
    service = SkillEfficacyService(
        backend=backend, query_service=query, max_attempts=3, retry_delay_sec=0.001,
    )
    service.start()
    service.enqueue_trace("trc_1", "task-1", "coder", True, "prod")
    for _ in range(100):
        if backend.observations:
            break
        await asyncio.sleep(0.002)
    await service.stop()
    assert query.calls == 2
    assert len(backend.observations) == 1

    backend = Backend({"skill-pitfall": skill()})
    query = Query([])
    service = SkillEfficacyService(
        backend=backend, query_service=query, max_attempts=2, retry_delay_sec=0.001,
    )
    service.start()
    service.enqueue_trace("trc_1", "task-1", "coder", True, "prod")
    for _ in range(100):
        if query.calls >= 2:
            break
        await asyncio.sleep(0.002)
    await service.stop()
    assert query.calls == 2
    assert backend.observations == []


@pytest.mark.asyncio
async def test_queue_is_bounded_and_stop_is_idempotent() -> None:
    backend = Backend()
    service = SkillEfficacyService(
        backend=backend, query_service=Query([]), queue_size=1,
    )
    service.start()
    service.enqueue_trace("trc_1", "task-1", "coder", True, "prod")
    service.enqueue_trace("trc_2", "task-2", "coder", False, "prod")
    await asyncio.sleep(0.01)
    await asyncio.gather(service.stop(), service.stop())
    assert service._queue.maxsize == 1
