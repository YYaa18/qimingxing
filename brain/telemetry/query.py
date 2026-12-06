from __future__ import annotations

from dataclasses import asdict, is_dataclass
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel


def _jsonable(value: Any) -> Any:
    """Convert span/summary models without changing backend implementations."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


class QueryService:
    """Bounded read facade over optional trace-capable memory backends."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend

    @staticmethod
    def _limit(limit: int, *, maximum: int = 200) -> int:
        return max(1, min(maximum, int(limit)))

    async def get_trace(
        self,
        trace_id: str,
        include_abandoned: bool = False,
        limit: int = 100,
        cursor: Optional[tuple[float, str]] = None,
    ) -> Dict[str, Any]:
        limit = self._limit(limit)
        spans: List[Any] = []
        next_cursor = None
        get_spans = getattr(self.backend, "get_trace_spans", None)
        if callable(get_spans):
            spans, next_cursor = await get_spans(
                trace_id,
                include_abandoned=bool(include_abandoned),
                limit=limit,
                cursor=cursor,
            )
        summary = None
        get_summary = getattr(self.backend, "get_trace_summary", None)
        if callable(get_summary):
            summary = await get_summary(trace_id)
        abandoned_branches = sorted(
            {
                str(_jsonable(span).get("branch") or "")
                for span in spans
                if bool(_jsonable(span).get("is_abandoned"))
            }
            - {""}
        )
        summary_payload = _jsonable(summary)
        if isinstance(summary_payload, dict):
            prompt_tokens = int(summary_payload.get("prompt_tokens") or 0)
            cached_tokens = int(summary_payload.get("cached_tokens") or 0)
            summary_payload["cache_hit_ratio"] = (
                round(min(1.0, max(0.0, cached_tokens / prompt_tokens)), 4)
                if prompt_tokens > 0
                else 0.0
            )
        return {
            "trace_id": str(trace_id),
            "spans": [_jsonable(span) for span in spans],
            "summary": summary_payload,
            "abandoned_branches": abandoned_branches,
            "next_cursor": list(next_cursor) if next_cursor is not None else None,
        }

    async def resolve_trace_id_by_task(self, task_id: str) -> Optional[str]:
        get_by_task = getattr(self.backend, "get_trace_by_task", None)
        if not callable(get_by_task):
            return None
        trace_id = await get_by_task(task_id)
        return str(trace_id) if trace_id else None

    async def get_by_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        trace_id = await self.resolve_trace_id_by_task(task_id)
        if not trace_id:
            return None
        return await self.get_trace(trace_id)

    async def get_pitfalls(
        self, trace_id: str, *, limit: int = 100
    ) -> List[Dict[str, Any]]:
        limit = self._limit(limit)
        get_pitfalls = getattr(self.backend, "get_trace_pitfalls", None)
        if callable(get_pitfalls):
            return [
                _jsonable(item)
                for item in await get_pitfalls(trace_id, limit=limit)
            ][:limit]
        # Compatibility with older backends: page spans instead of loading a trace.
        get_spans = getattr(self.backend, "get_trace_spans", None)
        if not callable(get_spans):
            return []
        spans: List[Dict[str, Any]] = []
        cursor = None
        while len(spans) < limit:
            page, cursor = await get_spans(
                trace_id, include_abandoned=True, limit=limit, cursor=cursor
            )
            spans.extend(
                _jsonable(span)
                for span in page
                if _jsonable(span).get("pitfall_code")
            )
            if cursor is None:
                break
        return spans[:limit]

    async def analytics(
        self, *, window_days: int = 7, worker_slug: Optional[str] = None
    ) -> Dict[str, Any]:
        get_analytics = getattr(self.backend, "get_trace_analytics", None)
        if not callable(get_analytics):
            return {
                "window_days": int(window_days),
                "worker_slug": worker_slug,
                "trace_count": 0,
                "runs": 0,
                "success_count": 0,
                "success_rate": 0.0,
                "average_steps": 0.0,
                "average_duration_ms": 0.0,
                "average_tokens": 0.0,
                "average_cost_cny": 0.0,
                "pitfall_rate": 0.0,
                "top_pitfalls": [],
                "tool_calls": 0,
                "tool_failures": 0,
                "tool_failure_rate": 0.0,
            }
        return _jsonable(
            await get_analytics(window_days=window_days, worker_slug=worker_slug)
        )

    async def analytics_between(
        self,
        start_at: float,
        end_at: float,
        *,
        pitfall_code: Optional[str] = None,
        worker_slug: Optional[str] = None,
    ) -> Dict[str, Any]:
        get_analytics = getattr(self.backend, "get_trace_analytics", None)
        if not callable(get_analytics):
            return await self.analytics(window_days=1, worker_slug=worker_slug)
        return _jsonable(
            await get_analytics(
                window_days=1,
                start_at=start_at,
                end_at=end_at,
                pitfall_code=pitfall_code,
                worker_slug=worker_slug,
            )
        )

    async def worker_pitfall_trace_ids(
        self,
        worker_slug: str,
        pitfall_code: str,
        start_at: float,
        end_at: float,
        limit: int = 50,
    ) -> List[str]:
        get_ids = getattr(self.backend, "list_worker_pitfall_trace_ids", None)
        if not callable(get_ids):
            return []
        return [
            str(item)
            for item in await get_ids(
                worker_slug, pitfall_code, start_at, end_at, limit=self._limit(limit)
            )
        ]

    async def worker_top_pitfalls(
        self, *, window_days: int = 7, limit: int = 3
    ) -> Dict[str, List[Dict[str, Any]]]:
        get_top = getattr(self.backend, "get_worker_top_pitfalls", None)
        if not callable(get_top):
            return {}
        return _jsonable(await get_top(window_days=window_days, limit=limit))


# Phase 2 consumers use the more explicit name; keep the original facade name.
TraceQueryService = QueryService
