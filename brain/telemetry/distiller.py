from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from brain.telemetry.digest import build_model_trace_digest
from brain.telemetry.models import PitfallCode

logger = logging.getLogger("qimingxing.telemetry.distiller")


class _DistillationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trigger_pattern: str = Field(min_length=1, max_length=300)
    pitfall_code: PitfallCode
    wrong_action: str = Field(min_length=1, max_length=400)
    correct_action: str = Field(min_length=1, max_length=400)
    confidence: float = Field(ge=0.0, le=1.0)


class PitfallDistiller:
    """Bounded, post-delivery pitfall distillation; never blocks task completion."""

    def __init__(
        self,
        *,
        backend: Any,
        query_service: Any,
        llm_router: Any,
        config: Any,
        queue_size: int = 128,
        proposal_service: Any = None,
    ) -> None:
        self.backend = backend
        self.query_service = query_service
        self.llm_router = llm_router
        self.config = config
        self.proposal_service = proposal_service
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=queue_size)
        self._task: Optional[asyncio.Task[None]] = None
        self._pending: set[tuple[str, str]] = set()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="trace-pitfall-distiller")

    async def stop(self, timeout_sec: float = 2.0) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await asyncio.wait_for(self._task, timeout=timeout_sec)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        self._task = None

    def enqueue(self, trace_id: str, ticket_id: str = "") -> None:
        key = (trace_id, ticket_id)
        if key in self._pending:
            return
        try:
            self._queue.put_nowait(key)
        except asyncio.QueueFull:
            logger.debug("Trace distiller queue is full; dropping %s", trace_id)
            return
        self._pending.add(key)

    async def _run(self) -> None:
        while True:
            trace_id, ticket_id = await self._queue.get()
            try:
                await self.distill(trace_id, ticket_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("Trace distillation failed for %s", trace_id, exc_info=True)
            finally:
                self._pending.discard((trace_id, ticket_id))
                self._queue.task_done()

    async def distill(self, trace_id: str, ticket_id: str = "") -> None:
        if await self.backend.is_trace_distilled(trace_id):
            return
        trace = await self.query_service.get_trace(trace_id, include_abandoned=True, limit=500)
        spans = trace.get("spans") or []
        if not spans or any(span.get("run_mode") != "prod" for span in spans):
            await self.backend.mark_trace_distilled(trace_id, ticket_id, "skipped")
            return
        pitfalls = [span for span in spans if span.get("pitfall_code")]
        if not pitfalls:
            await self.backend.mark_trace_distilled(trace_id, ticket_id, "skipped")
            return
        verifier_ok = any(
            span.get("phase") == "verify"
            and span.get("component") in {"verifier", "worker_verifier"}
            and span.get("outcome") == "ok"
            for span in spans
        )
        if not verifier_ok:
            await self.backend.mark_trace_distilled(trace_id, ticket_id, "skipped")
            return

        digest = build_model_trace_digest(spans, budget_tokens=1500, focus="pitfalls")
        prompt = (
            "从以下真实执行轨迹中提炼一条可复用的避坑经验。只返回严格 JSON，字段为 "
            "trigger_pattern、pitfall_code、wrong_action、correct_action、confidence。"
            "pitfall_code 必须是给定枚举之一；confidence 低于 0.65 将丢弃。\n\n"
            + digest
        )
        chunks: List[str] = []
        async with asyncio.timeout(20):
            async for chunk in self.llm_router.stream_chat(
                [{"role": "user", "content": prompt}],
                profile_name="@slot:fast_utility",
                json_mode=True,
            ):
                chunks.append(str(chunk))
        raw = "".join(chunks).strip()
        try:
            result = _DistillationResult.model_validate_json(raw)
        except Exception:
            await self.backend.mark_trace_distilled(trace_id, ticket_id, "invalid_json")
            return
        if result.confidence < 0.65:
            await self.backend.mark_trace_distilled(trace_id, ticket_id, "low_confidence")
            return

        first = pitfalls[0]
        worker_slug = str(first.get("worker_slug") or "")
        component = str(first.get("component") or "")
        tool_name = component.split(":", 1)[1] if ":" in component else component
        dedup_key = f"{worker_slug}:{tool_name}:{result.pitfall_code.value}"
        await self.backend.upsert_pitfall_skill(
            dedup_key=dedup_key,
            worker_slug=worker_slug,
            tool_name=tool_name,
            pitfall_code=result.pitfall_code.value,
            name=f"{worker_slug or 'worker'} · {result.pitfall_code.value} 避坑",
            trigger_intent=result.trigger_pattern,
            wrong_action=result.wrong_action,
            correct_action=result.correct_action,
            confidence=result.confidence,
        )
        await self.backend.mark_trace_distilled(trace_id, ticket_id, "distilled")
        if self.proposal_service is not None and worker_slug:
            try:
                await self.proposal_service.generate_for_worker(worker_slug)
            except Exception:
                logger.debug("Proposal generation failed for %s", worker_slug, exc_info=True)
