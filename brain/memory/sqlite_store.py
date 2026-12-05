from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from brain.telemetry.models import PitfallCode, TraceSpan, TraceSummary

from brain.memory.schema import _SCHEMA_SQL
from brain.memory.rows import (
    _snapshot_rich,
    _row_to_session,
    _parse_json_list,
    _row_to_message,
    _row_to_fact,
    _row_to_skill,
    _row_to_work_history,
    _row_to_scheduled_task,
    _parse_json_dict,
    _row_to_background_task,
    _row_to_category,
    _row_to_episode,
)
from brain.memory.messages import MessagesMixin
from brain.memory.facts import FactsMixin
from brain.memory.skills_usage import SkillsUsageMixin
from brain.memory.tasks_store import TasksStoreMixin
from brain.memory.sheet_index import SheetIndexMixin
from brain.memory.sheet_proposals import SheetProposalMixin
from brain.memory.snapshot import SnapshotMixin
from brain.memory.wiki_index import WikiIndexMixin
from brain.memory.backend import SNAPSHOT_SCHEMA_VERSION, MemoryBackend
from brain.memory.models import (
    DEFAULT_MEMORY_CATEGORIES,
    BackgroundTaskRecord,
    BackgroundTaskStatus,
    ResourceLockRecord,
    EpisodeKind,
    EpisodeStatus,
    FactStatus,
    FeedbackRecord,
    MemoryCategory,
    MemoryEpisode,
    MemoryFact,
    MemorySkill,
    MessageRecord,
    ScheduleKind,
    ScheduledTaskRecord,
    SessionRecord,
    SkillStatus,
    TaskInboxRecord,
    TaskStatus,
    TaskType,
    UsageLedgerRecord,
    UsageSlotSummary,
    UsageSummary,
    WorkHistoryRecord,
    new_session_id,
    tokenize_for_fts,
)

_TRACE_COLUMN_MIGRATIONS = {
    "parent_span_id": "TEXT NOT NULL DEFAULT ''",
    "origin_turn_id": "TEXT NOT NULL DEFAULT ''",
    "started_at": "REAL NOT NULL DEFAULT 0",
    "input_preview": "TEXT NOT NULL DEFAULT ''",
    "output_preview": "TEXT NOT NULL DEFAULT ''",
    "resolved": "INTEGER NOT NULL DEFAULT 0",
    "recovery_span_id": "TEXT NOT NULL DEFAULT ''",
    "is_abandoned": "INTEGER NOT NULL DEFAULT 0",
}

_PROPOSAL_COLUMN_MIGRATIONS = {
    "base_git_commit": "TEXT NOT NULL DEFAULT ''",
    "reverted_git_commit": "TEXT NOT NULL DEFAULT ''",
    "reverted_at": "REAL NULL",
}


def _field_value(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, dict):
        return record.get(name, default)
    return getattr(record, name, default)


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def _trace_span_values(span: TraceSpan) -> Tuple[Any, ...]:
    started_at = float(_field_value(span, "started_at"))
    return (
        str(_field_value(span, "span_id", "")),
        str(_field_value(span, "parent_span_id", "") or ""),
        str(_field_value(span, "trace_id", "")),
        str(_field_value(span, "ticket_id", "") or ""),
        str(_field_value(span, "turn_id", "") or ""),
        str(_field_value(span, "origin_turn_id", "") or ""),
        str(_field_value(span, "session_id", "") or ""),
        str(_field_value(span, "branch", "main") or "main"),
        _enum_value(_field_value(span, "run_mode", "prod")),
        _enum_value(_field_value(span, "phase", "")),
        str(_field_value(span, "component", "")),
        str(_field_value(span, "worker_slug", "") or ""),
        _enum_value(_field_value(span, "outcome", "ok")),
        _enum_value(_field_value(span, "pitfall_code", "")),
        started_at,
        int(_field_value(span, "duration_ms", 0) or 0),
        int(_field_value(span, "prompt_tokens", 0) or 0),
        int(_field_value(span, "cached_tokens", 0) or 0),
        int(_field_value(span, "completion_tokens", 0) or 0),
        float(_field_value(span, "estimated_cost_cny", 0.0) or 0.0),
        str(_field_value(span, "summary", "") or ""),
        str(_field_value(span, "input_preview", "") or ""),
        str(_field_value(span, "output_preview", "") or ""),
        str(_field_value(span, "artifact_ref", "") or ""),
        json.dumps(list(_field_value(span, "injected_skill_ids", []) or []), ensure_ascii=False),
        int(bool(_field_value(span, "resolved", False))),
        str(_field_value(span, "recovery_span_id", "") or ""),
        int(bool(_field_value(span, "is_abandoned", False))),
        started_at,
    )


def _row_to_trace_span(row: sqlite3.Row) -> TraceSpan:
    from brain.telemetry.models import TraceSpan

    return TraceSpan(
        span_id=str(row["span_id"]),
        parent_span_id=str(row["parent_span_id"] or ""),
        trace_id=str(row["trace_id"]),
        ticket_id=str(row["ticket_id"] or ""),
        turn_id=str(row["turn_id"] or ""),
        origin_turn_id=str(row["origin_turn_id"] or ""),
        session_id=str(row["session_id"] or ""),
        branch=str(row["branch"] or "main"),
        run_mode=str(row["run_mode"]),
        phase=str(row["phase"]),
        component=str(row["component"]),
        worker_slug=str(row["worker_slug"] or ""),
        outcome=str(row["outcome"]),
        pitfall_code=str(row["pitfall_code"]) or None,
        started_at=float(row["started_at"]),
        duration_ms=int(row["duration_ms"]),
        prompt_tokens=int(row["prompt_tokens"]),
        cached_tokens=int(row["cached_tokens"]),
        completion_tokens=int(row["completion_tokens"]),
        estimated_cost_cny=float(row["estimated_cost_cny"]),
        summary=str(row["summary"] or ""),
        input_preview=str(row["input_preview"] or ""),
        output_preview=str(row["output_preview"] or ""),
        artifact_ref=str(row["artifact_ref"] or ""),
        injected_skill_ids=_parse_json_list(row["injected_skill_ids_json"]),
        resolved=bool(row["resolved"]),
        recovery_span_id=str(row["recovery_span_id"] or ""),
        is_abandoned=bool(row["is_abandoned"]),
    )


def _row_to_worker_proposal(row: sqlite3.Row) -> Dict[str, Any]:
    def _json(name: str, default: Any) -> Any:
        try:
            return json.loads(row[name])
        except (TypeError, ValueError):
            return default

    return {
        "proposal_id": str(row["proposal_id"]),
        "worker_slug": str(row["worker_slug"]),
        "pitfall_code": str(row["pitfall_code"]),
        "title": str(row["title"]),
        "rationale": str(row["rationale"]),
        "patch_json": _json("patch_json", {}),
        "evidence_trace_ids_json": _json("evidence_trace_ids_json", []),
        "status": str(row["status"]),
        "before_metrics_json": _json("before_metrics_json", {}),
        "after_metrics_json": _json("after_metrics_json", {}),
        "applied_git_commit": str(row["applied_git_commit"] or ""),
        "base_git_commit": str(row["base_git_commit"] or ""),
        "reverted_git_commit": str(row["reverted_git_commit"] or ""),
        "created_at": float(row["created_at"]),
        "applied_at": float(row["applied_at"]) if row["applied_at"] is not None else None,
        "reverted_at": float(row["reverted_at"]) if row["reverted_at"] is not None else None,
        "updated_at": float(row["updated_at"]),
    }


class SQLiteMemoryStore(
    MessagesMixin,
    FactsMixin,
    SkillsUsageMixin,
    TasksStoreMixin,
    SnapshotMixin,
    WikiIndexMixin,
    SheetProposalMixin,
    SheetIndexMixin,
    MemoryBackend
):
    """Default zero-ops single-file SQLite WAL + FTS5 3-layer memory store."""

    def __init__(self, db_path: Path | str = "data/qimingxing_memory.db") -> None:
        self.db_path = Path(db_path)
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = asyncio.Lock()

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.executescript(_SCHEMA_SQL)
            usage_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(usage_ledger)").fetchall()
            }
            if "provider" not in usage_cols:
                conn.execute(
                    "ALTER TABLE usage_ledger ADD COLUMN provider TEXT NOT NULL DEFAULT ''"
                )
            if "slot" not in usage_cols:
                conn.execute(
                    "ALTER TABLE usage_ledger ADD COLUMN slot TEXT NOT NULL DEFAULT ''"
                )
            if "cached_input_tokens" not in usage_cols:
                conn.execute(
                    "ALTER TABLE usage_ledger ADD COLUMN cached_input_tokens INTEGER NOT NULL DEFAULT 0"
                )
            # Reconcile on every startup: older app versions may still write the
            # legacy column after the one-time migration.
            conn.execute(
                """UPDATE usage_ledger SET cached_input_tokens = prompt_cache_hit_tokens
                   WHERE cached_input_tokens = 0 AND prompt_cache_hit_tokens > 0"""
            )
            for table in ("messages", "messages_archive"):
                msg_cols = {
                    str(r["name"])
                    for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                if "sources_json" not in msg_cols:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN sources_json TEXT NOT NULL DEFAULT '[]'"
                    )
                if "media_json" not in msg_cols:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN media_json TEXT NOT NULL DEFAULT '[]'"
                    )
                if "cards_json" not in msg_cols:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN cards_json TEXT NOT NULL DEFAULT '[]'"
                    )
            bg_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(background_tasks)").fetchall()
            }
            bg_additions = {
                "worker_session_id": "TEXT NOT NULL DEFAULT ''",
                "origin": "TEXT NOT NULL DEFAULT 'explicit_user'",
                "mandate_json": "TEXT NOT NULL DEFAULT '{}'",
                "checkpoint_json": "TEXT NOT NULL DEFAULT '{}'",
                "result_refs_json": "TEXT NOT NULL DEFAULT '[]'",
                "watchdog_state_json": "TEXT NOT NULL DEFAULT '{}'",
                "last_heartbeat_at": "REAL NOT NULL DEFAULT 0",
                "bundle_path": "TEXT NOT NULL DEFAULT ''",
                "result_files_json": "TEXT NOT NULL DEFAULT '[]'",
            }
            for col, decl in bg_additions.items():
                if col not in bg_cols:
                    conn.execute(f"ALTER TABLE background_tasks ADD COLUMN {col} {decl}")
            skill_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(memory_skills)").fetchall()
            }
            skill_additions = {
                "kind": "TEXT NOT NULL DEFAULT 'procedure'",
                "anti_patterns_json": "TEXT NOT NULL DEFAULT '[]'",
                "pack_tags_json": "TEXT NOT NULL DEFAULT '[]'",
                "last_used_at": "REAL NOT NULL DEFAULT 0",
                "dedup_key": "TEXT NOT NULL DEFAULT ''",
                "worker_slug": "TEXT NOT NULL DEFAULT ''",
                "tool_name": "TEXT NOT NULL DEFAULT ''",
                "pitfall_code": "TEXT NOT NULL DEFAULT ''",
                "evidence_count": "INTEGER NOT NULL DEFAULT 0",
                "last_injected_at": "REAL NOT NULL DEFAULT 0",
            }
            for col, decl in skill_additions.items():
                if col not in skill_cols:
                    conn.execute(f"ALTER TABLE memory_skills ADD COLUMN {col} {decl}")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_skills_pitfall_dedup ON memory_skills(dedup_key)"
            )
            for table, additions in (
                ("trace_spans", _TRACE_COLUMN_MIGRATIONS),
                ("worker_proposals", _PROPOSAL_COLUMN_MIGRATIONS),
            ):
                columns = {
                    str(r["name"])
                    for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                for col, decl in additions.items():
                    if col not in columns:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            for cat in DEFAULT_MEMORY_CATEGORIES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO memory_categories (
                        category_key, display_name, description, tier,
                        retrieval_weight, decay_rate, inject_to_l1, created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cat.category_key,
                        cat.display_name,
                        cat.description,
                        cat.tier,
                        cat.retrieval_weight,
                        cat.decay_rate,
                        1 if cat.inject_to_l1 else 0,
                        cat.created_by,
                        cat.created_at,
                    ),
                )
            conn.commit()
            self._conn = conn
        return self._conn

    async def initialize(self) -> None:
        async with self._lock:
            self._ensure_conn()
        await self.cleanup_trace_spans()

    async def close(self) -> None:
        async with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # --- L1: Sessions & Messages ---

    async def get_or_create_active_session(self) -> SessionRecord:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM sessions WHERE status = 'active' ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                return _row_to_session(row)

            now = time.time()
            rec = SessionRecord(
                session_id=new_session_id(),
                started_at=now,
                updated_at=now,
            )
            conn.execute(
                """
                INSERT INTO sessions (session_id, started_at, updated_at, rolling_summary, last_summarized_msg_id, status)
                VALUES (?, ?, ?, '', 0, 'active')
                """,
                (rec.session_id, rec.started_at, rec.updated_at),
            )
            conn.commit()
            return rec

    async def create_new_session(self, *, archive_previous: bool = True) -> SessionRecord:
        async with self._lock:
            conn = self._ensure_conn()
            now = time.time()
            if archive_previous:
                conn.execute(
                    "UPDATE sessions SET status = 'archived', updated_at = ? WHERE status = 'active'",
                    (now,),
                )
            rec = SessionRecord(
                session_id=new_session_id(),
                started_at=now,
                updated_at=now,
            )
            conn.execute(
                """
                INSERT INTO sessions (session_id, started_at, updated_at, rolling_summary, last_summarized_msg_id, status)
                VALUES (?, ?, ?, '', 0, 'active')
                """,
                (rec.session_id, rec.started_at, rec.updated_at),
            )
            conn.commit()
            return rec

    async def get_session(self, session_id: str) -> Optional[SessionRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            return _row_to_session(row) if row else None

    async def list_sessions(self, *, limit: int = 20) -> List[SessionRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [_row_to_session(r) for r in rows]

    async def update_session_summary(
        self,
        session_id: str,
        rolling_summary: str,
        last_summarized_msg_id: int,
    ) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                UPDATE sessions
                SET rolling_summary = ?, last_summarized_msg_id = ?, updated_at = ?
                WHERE session_id = ?
                """,
                (rolling_summary, last_summarized_msg_id, time.time(), session_id),
            )
            conn.commit()

    # --- Trace observability (SQLite is the complete source of truth) ---

    async def add_trace_spans(self, spans: List[TraceSpan]) -> None:
        """Atomically append a batch; a bad batch never poisons the connection."""
        if not spans:
            return
        values = [_trace_span_values(span) for span in spans]
        async with self._lock:
            conn = self._ensure_conn()
            try:
                with conn:
                    conn.executemany(
                        """
                        INSERT INTO trace_spans (
                            span_id, parent_span_id, trace_id, ticket_id, turn_id,
                            origin_turn_id, session_id, branch, run_mode, phase,
                            component, worker_slug, outcome, pitfall_code, started_at,
                            duration_ms, prompt_tokens, cached_tokens, completion_tokens,
                            estimated_cost_cny, summary, input_preview, output_preview,
                            artifact_ref, injected_skill_ids_json, resolved,
                            recovery_span_id, is_abandoned, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        values,
                    )
            except Exception:
                conn.rollback()
                raise

    async def get_trace_spans(
        self,
        trace_id: str,
        *,
        include_abandoned: bool = False,
        limit: int = 100,
        cursor: Optional[tuple[float, str]] = None,
    ) -> tuple[List[TraceSpan], Optional[tuple[float, str]]]:
        limit = max(1, min(200, int(limit)))
        conditions = ["trace_id = ?"]
        params: List[Any] = [str(trace_id)]
        if not include_abandoned:
            conditions.append("is_abandoned = 0")
        if cursor is not None:
            conditions.append("(created_at > ? OR (created_at = ? AND span_id > ?))")
            params.extend((float(cursor[0]), float(cursor[0]), str(cursor[1])))
        params.append(limit + 1)
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                f"""
                SELECT * FROM trace_spans
                WHERE {' AND '.join(conditions)}
                ORDER BY created_at ASC, span_id ASC LIMIT ?
                """,
                params,
            ).fetchall()
        has_more = len(rows) > limit
        page = rows[:limit]
        spans = [_row_to_trace_span(row) for row in page]
        next_cursor = (
            (float(page[-1]["created_at"]), str(page[-1]["span_id"]))
            if has_more and page
            else None
        )
        return spans, next_cursor

    async def get_trace_pitfalls(
        self, trace_id: str, *, limit: int = 100
    ) -> List[Dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT pitfall_code, component, COUNT(*) AS count,
                       SUM(CASE WHEN resolved = 0 THEN 1 ELSE 0 END) AS unresolved_count,
                       MIN(summary) AS root_cause_summary
                FROM trace_spans
                WHERE trace_id = ? AND pitfall_code != ''
                GROUP BY pitfall_code, component
                ORDER BY count DESC, pitfall_code ASC, component ASC LIMIT ?
                """,
                (str(trace_id), limit),
            ).fetchall()
        return [
            {
                "pitfall_code": str(row["pitfall_code"]),
                "component": str(row["component"]),
                "count": int(row["count"]),
                "unresolved_count": int(row["unresolved_count"] or 0),
                "root_cause_summary": str(row["root_cause_summary"] or ""),
            }
            for row in rows
        ]

    async def get_trace_by_task(self, task_id: str) -> Optional[str]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                """
                SELECT trace_id FROM trace_spans
                WHERE ticket_id = ?
                ORDER BY created_at ASC, span_id ASC LIMIT 1
                """,
                (str(task_id),),
            ).fetchone()
        return str(row["trace_id"]) if row is not None else None

    async def get_trace_summary(self, trace_id: str) -> Optional[TraceSummary]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                """
                SELECT COUNT(*) AS span_count,
                       SUM(CASE WHEN is_abandoned = 1 THEN 1 ELSE 0 END) AS abandoned_count,
                       SUM(CASE WHEN pitfall_code != '' THEN 1 ELSE 0 END) AS pitfall_count,
                       SUM(CASE WHEN pitfall_code != '' AND resolved = 0 THEN 1 ELSE 0 END) AS unresolved_count,
                       SUM(duration_ms) AS total_duration_ms,
                       SUM(prompt_tokens) AS prompt_tokens,
                       SUM(cached_tokens) AS cached_tokens,
                       SUM(completion_tokens) AS completion_tokens,
                       SUM(estimated_cost_cny) AS estimated_cost_cny
                FROM trace_spans WHERE trace_id = ?
                """,
                (str(trace_id),),
            ).fetchone()
        if row is None or not row["span_count"]:
            return None
        from brain.telemetry.models import TraceSummary

        return TraceSummary(
            trace_id=str(trace_id),
            total_spans=int(row["span_count"]),
            abandoned_span_count=int(row["abandoned_count"] or 0),
            pitfall_count=int(row["pitfall_count"] or 0),
            unresolved_pitfall_count=int(row["unresolved_count"] or 0),
            total_duration_ms=int(row["total_duration_ms"] or 0),
            prompt_tokens=int(row["prompt_tokens"] or 0),
            cached_tokens=int(row["cached_tokens"] or 0),
            completion_tokens=int(row["completion_tokens"] or 0),
            estimated_cost_cny=float(row["estimated_cost_cny"] or 0.0),
        )

    async def get_trace_analytics(
        self, *, window_days: int = 7, worker_slug: Optional[str] = None
    ) -> Dict[str, Any]:
        """Aggregate prod traces in SQL; dry-run and abandoned branches are excluded."""
        window_days = max(1, int(window_days))
        since = time.time() - window_days * 86400
        filters = ["run_mode = 'prod'", "is_abandoned = 0", "created_at >= ?"]
        params: List[Any] = [since]
        if worker_slug is not None:
            filters.append("worker_slug = ?")
            params.append(str(worker_slug))
        where = " AND ".join(filters)
        async with self._lock:
            conn = self._ensure_conn()
            metrics = conn.execute(
                f"""
                WITH trace_rollup AS (
                    SELECT trace_id,
                           SUM(CASE WHEN component LIKE 'tool:%' THEN 1 ELSE 0 END) AS steps,
                           SUM(prompt_tokens + completion_tokens) AS tokens,
                           (MAX(started_at + duration_ms / 1000.0) - MIN(started_at)) * 1000.0 AS duration_ms,
                           MAX(CASE WHEN component = 'verifier' THEN started_at + duration_ms / 1000.0 END) AS last_verifier_at,
                           SUM(CASE WHEN component = 'verifier' AND outcome = 'ok' THEN 1 ELSE 0 END) AS verifier_ok,
                           SUM(CASE WHEN component = 'verifier' AND outcome = 'ok' AND
                                     (started_at + duration_ms / 1000.0) = (
                                         SELECT MAX(v.started_at + v.duration_ms / 1000.0)
                                         FROM trace_spans v
                                         WHERE v.trace_id = trace_spans.trace_id
                                           AND v.run_mode = 'prod' AND v.is_abandoned = 0
                                           AND v.component = 'verifier'
                                     ) THEN 1 ELSE 0 END) AS verifier_last_ok,
                           SUM(CASE WHEN component = 'deliver' AND outcome = 'ok' THEN 1 ELSE 0 END) AS deliver_ok,
                           SUM(CASE WHEN phase = 'deliver' THEN 1 ELSE 0 END) AS deliver_count,
                           SUM(CASE WHEN component LIKE 'tool:%' THEN 1 ELSE 0 END) AS tool_calls,
                           SUM(CASE WHEN component LIKE 'tool:%' AND outcome != 'ok' THEN 1 ELSE 0 END) AS tool_failures
                    FROM trace_spans
                    WHERE {where}
                    GROUP BY trace_id
                )
                SELECT COUNT(*) AS trace_count,
                       COALESCE(SUM(CASE
                           WHEN verifier_ok > 0 THEN verifier_last_ok
                           WHEN deliver_count > 0 THEN deliver_ok
                           ELSE 0 END), 0) AS success_count,
                       COALESCE(AVG(steps), 0) AS average_steps,
                       COALESCE(AVG(duration_ms), 0) AS average_duration_ms,
                       COALESCE(AVG(tokens), 0) AS average_tokens,
                       COALESCE(SUM(tool_calls), 0) AS tool_calls,
                       COALESCE(SUM(tool_failures), 0) AS tool_failures
                FROM trace_rollup
                """,
                params,
            ).fetchone()
            pitfalls = conn.execute(
                f"""
                SELECT pitfall_code, COUNT(*) AS count
                FROM trace_spans
                WHERE {where} AND pitfall_code != ''
                GROUP BY pitfall_code
                ORDER BY count DESC, pitfall_code ASC LIMIT 10
                """,
                params,
            ).fetchall()
        trace_count = int(metrics["trace_count"] or 0)
        success_count = int(metrics["success_count"] or 0)
        tool_calls = int(metrics["tool_calls"] or 0)
        tool_failures = int(metrics["tool_failures"] or 0)
        return {
            "window_days": window_days,
            "worker_slug": worker_slug,
            "trace_count": trace_count,
            "success_count": success_count,
            "success_rate": success_count / trace_count if trace_count else 0.0,
            "average_steps": float(metrics["average_steps"] or 0.0),
            "average_duration_ms": float(metrics["average_duration_ms"] or 0.0),
            "average_tokens": float(metrics["average_tokens"] or 0.0),
            "top_pitfalls": [
                {"pitfall_code": str(row["pitfall_code"]), "count": int(row["count"])}
                for row in pitfalls
            ],
            "tool_calls": tool_calls,
            "tool_failures": tool_failures,
            "tool_failure_rate": tool_failures / tool_calls if tool_calls else 0.0,
        }

    async def get_worker_top_pitfalls(
        self, *, window_days: int = 7, limit: int = 3
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Return per-Worker top pitfalls in one query for Worker overview cards."""
        since = time.time() - max(1, int(window_days)) * 86400
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT worker_slug, pitfall_code, COUNT(*) AS count
                FROM trace_spans
                WHERE run_mode = 'prod' AND is_abandoned = 0 AND created_at >= ?
                  AND pitfall_code != '' AND worker_slug != ''
                GROUP BY worker_slug, pitfall_code
                ORDER BY worker_slug ASC, count DESC, pitfall_code ASC
                """,
                (since,),
            ).fetchall()
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            bucket = grouped.setdefault(str(row["worker_slug"]), [])
            if len(bucket) < max(1, int(limit)):
                bucket.append(
                    {"pitfall_code": str(row["pitfall_code"]), "count": int(row["count"])}
                )
        return grouped

    async def cleanup_trace_spans(self, retention_days: int = 30) -> int:
        cutoff = time.time() - max(0, int(retention_days)) * 86400
        async with self._lock:
            conn = self._ensure_conn()
            try:
                with conn:
                    cursor = conn.execute(
                        "DELETE FROM trace_spans WHERE created_at < ?", (cutoff,)
                    )
            except Exception:
                conn.rollback()
                raise
        return int(cursor.rowcount or 0)

    # --- Worker evolution proposals (long-lived, never snapshot-exported) ---

    async def create_worker_proposal(self, proposal: Dict[str, Any]) -> None:
        now = time.time()

        def _json_field(name: str, default: Any) -> str:
            value = _field_value(proposal, name, default)
            if isinstance(value, str):
                return value
            return json.dumps(value if value is not None else default, ensure_ascii=False)

        values = (
            str(_field_value(proposal, "proposal_id", "")),
            str(_field_value(proposal, "worker_slug", "")),
            _enum_value(_field_value(proposal, "pitfall_code", "")),
            str(_field_value(proposal, "title", "")),
            str(_field_value(proposal, "rationale", "")),
            _json_field("patch_json", {}),
            _json_field("evidence_trace_ids_json", []),
            "pending",
            _json_field("before_metrics_json", {}),
            _json_field("after_metrics_json", {}),
            str(_field_value(proposal, "applied_git_commit", "") or ""),
            str(_field_value(proposal, "base_git_commit", "") or ""),
            str(_field_value(proposal, "reverted_git_commit", "") or ""),
            float(_field_value(proposal, "created_at", now) or now),
            _field_value(proposal, "applied_at", None),
            _field_value(proposal, "reverted_at", None),
            float(_field_value(proposal, "updated_at", now) or now),
        )
        async with self._lock:
            conn = self._ensure_conn()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO worker_proposals (
                            proposal_id, worker_slug, pitfall_code, title, rationale,
                            patch_json, evidence_trace_ids_json, status, before_metrics_json,
                            after_metrics_json, applied_git_commit, base_git_commit,
                            reverted_git_commit, created_at, applied_at, reverted_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        values,
                    )
            except Exception:
                conn.rollback()
                raise

    async def get_worker_proposal(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM worker_proposals WHERE proposal_id = ?",
                (str(proposal_id),),
            ).fetchone()
        return _row_to_worker_proposal(row) if row is not None else None

    async def list_worker_proposals(
        self,
        worker_slug: str,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        conditions = ["worker_slug = ?"]
        params: List[Any] = [str(worker_slug)]
        if status is not None:
            conditions.append("status = ?")
            params.append(str(status))
        params.append(max(1, min(200, int(limit))))
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                f"""
                SELECT * FROM worker_proposals WHERE {' AND '.join(conditions)}
                ORDER BY created_at DESC, proposal_id DESC LIMIT ?
                """,
                params,
            ).fetchall()
        return [_row_to_worker_proposal(row) for row in rows]

    async def update_worker_proposal_status(
        self,
        proposal_id: str,
        expected_status: str,
        new_status: str,
        **fields: Any,
    ) -> bool:
        """Compare-and-swap status so repeated apply/dismiss/revert clicks lose."""
        now = time.time()
        applied_git_commit = str(fields.get("applied_git_commit") or "")
        reverted_git_commit = str(fields.get("reverted_git_commit") or "")
        applied_at = fields.get("applied_at", now if new_status == "applied" else None)
        reverted_at = fields.get("reverted_at", now if new_status == "reverted" else None)
        updated_at = float(fields.get("updated_at", now) or now)
        assignments = [
            "status = ?", "applied_git_commit = ?", "reverted_git_commit = ?",
            "applied_at = COALESCE(?, applied_at)",
            "reverted_at = COALESCE(?, reverted_at)", "updated_at = ?",
        ]
        values: List[Any] = [
            str(new_status), applied_git_commit, reverted_git_commit,
            applied_at, reverted_at, updated_at,
        ]
        for column in ("before_metrics_json", "after_metrics_json"):
            if column in fields:
                raw = fields[column]
                assignments.append(f"{column} = ?")
                values.append(raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False))
        async with self._lock:
            conn = self._ensure_conn()
            try:
                with conn:
                    cursor = conn.execute(
                        f"""
                        UPDATE worker_proposals SET {', '.join(assignments)}
                        WHERE proposal_id = ? AND status = ?
                        """,
                        (*values, str(proposal_id), str(expected_status)),
                    )
            except Exception:
                conn.rollback()
                raise
        return int(cursor.rowcount or 0) == 1

    # --- Distillation idempotency and deterministic pitfall skills ---

    async def is_trace_distilled(self, trace_id: str) -> bool:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT 1 FROM trace_distillations WHERE trace_id = ?",
                (str(trace_id),),
            ).fetchone()
        return row is not None

    async def mark_trace_distilled(
        self, trace_id: str, ticket_id: str, status: str, error: str = ""
    ) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO trace_distillations (trace_id, ticket_id, status, error, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(trace_id) DO UPDATE SET
                            ticket_id = excluded.ticket_id, status = excluded.status,
                            error = excluded.error
                        """,
                        (str(trace_id), str(ticket_id), str(status), str(error), time.time()),
                    )
            except Exception:
                conn.rollback()
                raise

    async def upsert_pitfall_skill(
        self,
        *,
        dedup_key: str,
        worker_slug: str,
        tool_name: str,
        pitfall_code: str,
        name: str,
        trigger_intent: str,
        wrong_action: str,
        correct_action: str,
        confidence: float,
    ) -> str:
        """Create or refresh one deterministic skill per worker/tool/pitfall key."""
        now = time.time()
        skill_id = f"skill_{hashlib.sha256(dedup_key.encode('utf-8')).hexdigest()[:20]}"
        anti_patterns = [
            {
                "wrong_action": str(wrong_action),
                "correct_action": str(correct_action),
                "confidence": float(confidence),
            }
        ]
        async with self._lock:
            conn = self._ensure_conn()
            try:
                with conn:
                    existing = conn.execute(
                        "SELECT skill_id FROM memory_skills WHERE dedup_key = ?",
                        (str(dedup_key),),
                    ).fetchone()
                    if existing is not None:
                        skill_id = str(existing["skill_id"])
                    conn.execute(
                        """
                        INSERT INTO memory_skills (
                            skill_id, name, trigger_intent, tool_preference, prerequisites,
                            steps_json, success_count, failure_count, status, updated_at,
                            kind, dedup_key, worker_slug, tool_name, pitfall_code,
                            evidence_count, last_injected_at, anti_patterns_json,
                            pack_tags_json, last_used_at
                        ) VALUES (?, ?, ?, ?, '', '[]', 0, 0, 'active', ?, 'pitfall', ?, ?, ?, ?, 1, 0, ?, '[]', 0)
                        ON CONFLICT(skill_id) DO UPDATE SET
                            name = excluded.name, trigger_intent = excluded.trigger_intent,
                            updated_at = excluded.updated_at, status = 'active',
                            worker_slug = excluded.worker_slug, tool_name = excluded.tool_name,
                            pitfall_code = excluded.pitfall_code,
                            evidence_count = memory_skills.evidence_count + 1,
                            anti_patterns_json = excluded.anti_patterns_json
                        """,
                        (
                            skill_id,
                            str(name),
                            str(trigger_intent),
                            str(tool_name),
                            now,
                            str(dedup_key),
                            str(worker_slug),
                            str(tool_name),
                            str(pitfall_code),
                            json.dumps(anti_patterns, ensure_ascii=False),
                        ),
                    )
                    self._sync_fts_entry(
                        conn,
                        skill_id,
                        "skill",
                        f"{name} {trigger_intent} {wrong_action} {correct_action}",
                    )
            except Exception:
                conn.rollback()
                raise
        return skill_id

    async def record_pitfall_observation(self, skill_id: str, *, success: bool) -> None:
        """Track recurrence after injection and deprecate persistently failing advice."""
        async with self._lock:
            conn = self._ensure_conn()
            try:
                with conn:
                    row = conn.execute(
                        "SELECT success_count, failure_count FROM memory_skills WHERE skill_id = ?",
                        (str(skill_id),),
                    ).fetchone()
                    if row is None:
                        return
                    successes = int(row["success_count"] or 0) + int(bool(success))
                    failures = int(row["failure_count"] or 0) + int(not success)
                    observations = successes + failures
                    status = (
                        "deprecated"
                        if observations >= 3 and failures / observations >= 0.6
                        else "active"
                    )
                    conn.execute(
                        """
                        UPDATE memory_skills
                        SET success_count = ?, failure_count = ?,
                            evidence_count = evidence_count + 1, status = ?, updated_at = ?
                        WHERE skill_id = ?
                        """,
                        (successes, failures, status, time.time(), str(skill_id)),
                    )
            except Exception:
                conn.rollback()
                raise
