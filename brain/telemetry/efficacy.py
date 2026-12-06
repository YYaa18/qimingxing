from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger("qimingxing.telemetry.efficacy")


@dataclass(frozen=True)
class _ObservationJob:
    trace_id: str
    task_id: str
    worker_slug: str
    success: bool
    run_mode: str


class SkillEfficacyService:
    """Bounded, post-task attribution for deterministically signed pitfall skills."""

    def __init__(
        self,
        *,
        backend: Any,
        query_service: Any,
        queue_size: int = 128,
        max_attempts: int = 5,
        retry_delay_sec: float = 0.1,
        stop_timeout_sec: float = 2.0,
        max_trace_pages: int = 20,
    ) -> None:
        self.backend = backend
        self.query_service = query_service
        self.max_attempts = max(1, int(max_attempts))
        self.retry_delay_sec = max(0.0, float(retry_delay_sec))
        self.stop_timeout_sec = max(0.0, float(stop_timeout_sec))
        self.max_trace_pages = max(1, int(max_trace_pages))
        self._queue: asyncio.Queue[_ObservationJob] = asyncio.Queue(maxsize=queue_size)
        self._task: Optional[asyncio.Task[None]] = None
        self._pending: Set[tuple[str, str]] = set()
        self._accepting = True
        self._stop_lock = asyncio.Lock()

    def start(self) -> None:
        self._accepting = True
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="skill-efficacy")

    async def stop(self) -> None:
        async with self._stop_lock:
            self._accepting = False
            task = self._task
            if task is None:
                return
            try:
                await asyncio.wait_for(self._queue.join(), timeout=self.stop_timeout_sec)
            except asyncio.TimeoutError:
                pass
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            while not self._queue.empty():
                self._queue.get_nowait()
                self._queue.task_done()
            self._pending.clear()
            self._task = None

    def enqueue_trace(
        self,
        trace_id: str,
        task_id: str,
        worker_slug: str,
        success: bool,
        run_mode: str = "prod",
    ) -> None:
        if not self._accepting or not trace_id or not task_id:
            return
        worker_slug = str(worker_slug or "").strip().lower()
        if run_mode != "prod" or not worker_slug or worker_slug == "general":
            return
        key = (trace_id, task_id)
        if key in self._pending:
            return
        try:
            self._queue.put_nowait(_ObservationJob(
                trace_id=trace_id,
                task_id=task_id,
                worker_slug=worker_slug,
                success=bool(success),
                run_mode=run_mode,
            ))
        except asyncio.QueueFull:
            logger.debug("Skill efficacy queue is full; dropping %s", trace_id)
            return
        self._pending.add(key)

    async def _run(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._process_with_retry(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("Skill efficacy processing failed for %s", job.trace_id, exc_info=True)
            finally:
                self._pending.discard((job.trace_id, job.task_id))
                self._queue.task_done()

    async def _process_with_retry(self, job: _ObservationJob) -> None:
        for attempt in range(self.max_attempts):
            try:
                spans = await self._load_finished_trace(job.trace_id)
            except _TraceNotReady:
                if attempt + 1 < self.max_attempts and self.retry_delay_sec:
                    await asyncio.sleep(self.retry_delay_sec * (2 ** attempt))
                continue
            await self._observe(job, spans)
            return

    async def _load_finished_trace(self, trace_id: str) -> List[Dict[str, Any]]:
        spans: List[Dict[str, Any]] = []
        cursor: Optional[tuple[float, str]] = None
        root_finished = False
        for _ in range(self.max_trace_pages):
            trace = await self.query_service.get_trace(
                trace_id, include_abandoned=True, limit=200, cursor=cursor,
            )
            page = trace.get("spans") or []
            spans.extend(page)
            root_finished = root_finished or any(
                item.get("phase") == "execute" and item.get("component") == "worker"
                for item in page
            )
            next_cursor = trace.get("next_cursor")
            if not next_cursor:
                break
            cursor = (float(next_cursor[0]), str(next_cursor[1]))
        if not root_finished:
            raise _TraceNotReady(trace_id)
        if any(str(item.get("run_mode") or "prod") != "prod" for item in spans):
            return []
        return spans

    async def _observe(self, job: _ObservationJob, spans: List[Dict[str, Any]]) -> None:
        injected_ids = {
            str(skill_id)
            for item in spans
            for skill_id in (item.get("injected_skill_ids") or [])
            if str(skill_id)
        }
        for skill_id in sorted(injected_ids):
            skill = await self.backend.get_skill(skill_id)
            if not self._is_signed_pitfall(skill):
                continue
            worker_slug = str(getattr(skill, "worker_slug", "") or "").strip().lower()
            tool_name = str(getattr(skill, "tool_name", "") or "").strip()
            pitfall_code = str(getattr(skill, "pitfall_code", "") or "").strip()
            recurrences = [
                item for item in spans
                if str(item.get("worker_slug") or job.worker_slug).strip().lower() == worker_slug
                and _span_tool(item) == tool_name
                and str(item.get("pitfall_code") or "") == pitfall_code
            ]
            if recurrences:
                outcome = "failure"
                recovered = any(bool(item.get("resolved")) for item in recurrences)
            elif job.success and any(
                str(item.get("worker_slug") or job.worker_slug).strip().lower() == worker_slug
                and _span_exercises(item, tool_name)
                for item in spans
            ):
                outcome = "success"
                recovered = False
            else:
                continue
            observation_id = hashlib.sha256(
                json.dumps(
                    ["skill_observation", job.task_id, skill_id],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            await self.backend.record_skill_observation(
                observation_id=observation_id,
                task_id=job.task_id,
                trace_id=job.trace_id,
                skill_id=skill_id,
                outcome=outcome,
                pitfall_code=pitfall_code,
                recovered=recovered,
                run_mode="prod",
            )

    @staticmethod
    def _is_signed_pitfall(skill: Any) -> bool:
        return bool(
            skill is not None
            and getattr(skill, "kind", None) == "pitfall"
            and str(getattr(skill, "dedup_key", "") or "").strip()
            and str(getattr(skill, "worker_slug", "") or "").strip()
            and str(getattr(skill, "tool_name", "") or "").strip()
            and str(getattr(skill, "pitfall_code", "") or "").strip()
        )


class _TraceNotReady(Exception):
    pass


def _span_tool(span: Dict[str, Any]) -> str:
    component = str(span.get("component") or "")
    return component.split(":", 1)[1] if ":" in component else component


def _span_exercises(span: Dict[str, Any], tool_name: str) -> bool:
    component = str(span.get("component") or "")
    if (
        component == tool_name
        or component == f"tool:{tool_name}"
        or component.startswith(f"{tool_name}:")
    ):
        return True
    return (
        tool_name in {"verifier", "worker_verifier"}
        and component.startswith("verifier")
        and span.get("phase") == "verify"
        and span.get("outcome") == "ok"
    )
