from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

# Isolated verifier starts with -I -S, before application imports or DB setup.
if __name__ == "__main__":
    import runpy
    import sys

    if sys.argv[1:] != ["--replay"]:
        raise SystemExit(2)
    child = Path(__file__).with_name("_sqlite_replay_child.py")
    runpy.run_path(str(child))["main"](sqlite3)
    raise SystemExit(0)


SqliteConnection = sqlite3.Connection
SqliteRow = sqlite3.Row
SqliteOperationalError = sqlite3.OperationalError


def open_sqlite_connection(
    db_path: Path | str,
    *,
    timeout: float = 15.0,
    wal: bool = True,
    foreign_keys: bool = True,
) -> sqlite3.Connection:
    """Centralized SQLite connection helper keeping sqlite3 imports inside sqlite_store."""
    conn = sqlite3.connect(str(db_path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    if foreign_keys:
        conn.execute("PRAGMA foreign_keys = ON;")
    if wal:
        conn.execute("PRAGMA journal_mode = WAL;")
    return conn

if TYPE_CHECKING:
    from brain.telemetry.models import PitfallCode, TraceSpan, TraceSummary

from brain.memory.schema import _SCHEMA_SQL
from brain.memory.rows import (
    _snapshot_rich,
    _row_to_session,
    _parse_json_list,
    _parse_string_list,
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
from brain.memory.trigger_store import TriggerStoreMixin
from brain.memory.hub_turns_store import HubTurnsStoreMixin
from brain.memory.wiki_index import WikiIndexMixin
from brain.memory.wiki_outbox import WikiOutboxMixin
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
    "attributes_json": "TEXT NOT NULL DEFAULT '{}'",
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


def _metrics_json_value(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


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
        json.dumps(
            dict(_field_value(span, "attributes", {}) or {}),
            ensure_ascii=False,
            separators=(",", ":"),
        ),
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
        injected_skill_ids=_parse_string_list(row["injected_skill_ids_json"]),
        resolved=bool(row["resolved"]),
        recovery_span_id=str(row["recovery_span_id"] or ""),
        is_abandoned=bool(row["is_abandoned"]),
        attributes=_parse_json_dict(
            row["attributes_json"] if "attributes_json" in row.keys() else "{}"
        ),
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
    TriggerStoreMixin,
    HubTurnsStoreMixin,
    SnapshotMixin,
    WikiIndexMixin,
    WikiOutboxMixin,
    SheetProposalMixin,
    SheetIndexMixin,
    MemoryBackend
):
    """Default zero-ops single-file SQLite WAL + FTS5 3-layer memory store."""

    _operational_error = sqlite3.OperationalError
    _integrity_error = sqlite3.IntegrityError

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
            session_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
            if "title" not in session_cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN title TEXT NOT NULL DEFAULT ''"
                )
            if "compacted_up_to_msg_id" not in session_cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN compacted_up_to_msg_id INTEGER NOT NULL DEFAULT 0"
                )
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
                "handoff_id": "TEXT NULL",
                "exec_owner_id": "TEXT NOT NULL DEFAULT ''",
                "exec_lease_until": "REAL NOT NULL DEFAULT 0",
                "exec_epoch": "INTEGER NOT NULL DEFAULT 0",
                "last_heartbeat_at": "REAL NOT NULL DEFAULT 0",
                "bundle_path": "TEXT NOT NULL DEFAULT ''",
                "result_files_json": "TEXT NOT NULL DEFAULT '[]'",
            }
            for col, decl in bg_additions.items():
                if col not in bg_cols:
                    conn.execute(f"ALTER TABLE background_tasks ADD COLUMN {col} {decl}")
            # P0-4 (B03): Safely backfill legacy background_tasks.handoff_id from checkpoint_json.
            # If historical duplicates exist for the same handoff_id, bind only the hub_turns winner
            # (if any) and mark ambiguous rows for audit instead of crashing or blindly running them.
            try:
                legacy_rows = conn.execute(
                    "SELECT task_id, checkpoint_json FROM background_tasks "
                    "WHERE (handoff_id IS NULL OR handoff_id = '') AND checkpoint_json LIKE '%handoff_id%'"
                ).fetchall()
                by_ho: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
                for lrow in legacy_rows:
                    try:
                        lcp = json.loads(str(lrow["checkpoint_json"] or "{}"))
                    except Exception:
                        continue
                    if not isinstance(lcp, dict):
                        continue
                    lho = str(lcp.get("handoff_id") or "").strip()
                    if lho:
                        by_ho.setdefault(lho, []).append((str(lrow["task_id"]), lcp))
                for lho, items in by_ho.items():
                    existing_bound = conn.execute(
                        "SELECT task_id FROM background_tasks WHERE handoff_id = ?",
                        (lho,),
                    ).fetchone()
                    if existing_bound is None and len(items) == 1:
                        conn.execute(
                            "UPDATE background_tasks SET handoff_id = ? WHERE task_id = ?",
                            (lho, items[0][0]),
                        )
                    else:
                        ht_winner_tid = ""
                        try:
                            ht_row = conn.execute(
                                "SELECT handoff_task_id FROM hub_turns WHERE handoff_id = ?",
                                (lho,),
                            ).fetchone()
                            if ht_row is not None:
                                ht_winner_tid = str(ht_row["handoff_task_id"] or "").strip()
                        except Exception:
                            ht_winner_tid = ""
                        winner_tid = str(existing_bound["task_id"]) if existing_bound is not None else ht_winner_tid
                        for dup_tid, dup_cp in items:
                            if winner_tid and dup_tid == winner_tid and existing_bound is None:
                                conn.execute(
                                    "UPDATE background_tasks SET handoff_id = ? WHERE task_id = ?",
                                    (lho, dup_tid),
                                )
                            else:
                                dup_cp["handoff_migration_ambiguous"] = True
                                dup_cp["ambiguous_handoff_id"] = lho
                                conn.execute(
                                    "UPDATE background_tasks SET handoff_id = NULL, checkpoint_json = ? WHERE task_id = ?",
                                    (json.dumps(dup_cp, ensure_ascii=False), dup_tid),
                                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bg_tasks_handoff_id_unique "
                    "ON background_tasks(handoff_id) WHERE handoff_id IS NOT NULL AND handoff_id != ''"
                )
            except Exception:
                logger.warning("background_tasks handoff_id migration check encountered an error", exc_info=True)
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
                "consecutive_failures": "INTEGER NOT NULL DEFAULT 0",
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
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_trace_spans_session_time ON trace_spans(session_id, created_at DESC, span_id ASC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_trace_spans_turn ON trace_spans(turn_id, created_at ASC, span_id ASC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_trace_spans_origin_turn ON trace_spans(origin_turn_id, created_at ASC, span_id ASC)"
            )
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
                """
                SELECT * FROM sessions
                WHERE status = 'active' AND session_id NOT LIKE 'surface_%'
                ORDER BY updated_at DESC LIMIT 1
                """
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
                INSERT INTO sessions (session_id, title, started_at, updated_at, rolling_summary, last_summarized_msg_id, status)
                VALUES (?, '', ?, ?, '', 0, 'active')
                """,
                (rec.session_id, rec.started_at, rec.updated_at),
            )
            conn.commit()
            return rec

    async def create_new_session(
        self,
        *,
        archive_previous: bool = True,
        session_id: Optional[str] = None,
        title: str = "",
    ) -> SessionRecord:
        async with self._lock:
            conn = self._ensure_conn()
            now = time.time()
            if archive_previous:
                conn.execute(
                    """
                    UPDATE sessions SET status = 'archived', updated_at = ?
                    WHERE status = 'active' AND session_id NOT LIKE 'surface_%'
                    """,
                    (now,),
                )
            sid = str(session_id or "").strip() or new_session_id()
            clean_title = str(title or "").strip()[:120]
            existing = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (sid,)
            ).fetchone()
            if existing is not None:
                next_title = clean_title or str(existing["title"] or "")
                conn.execute(
                    "UPDATE sessions SET status = 'active', title = ?, updated_at = ? WHERE session_id = ?",
                    (next_title, now, sid),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM sessions WHERE session_id = ?", (sid,)
                ).fetchone()
                return _row_to_session(updated)
            rec = SessionRecord(
                session_id=sid,
                started_at=now,
                updated_at=now,
                title=clean_title,
            )
            conn.execute(
                """
                INSERT INTO sessions (session_id, title, started_at, updated_at, rolling_summary, last_summarized_msg_id, status)
                VALUES (?, ?, ?, ?, '', 0, 'active')
                """,
                (rec.session_id, rec.title, rec.started_at, rec.updated_at),
            )
            conn.commit()
            return rec

    async def get_or_create_session(
        self,
        session_id: Optional[str] = None,
        *,
        title: str = "",
        reactivate: bool = True,
    ) -> SessionRecord:
        cleaned = str(session_id or "").strip()
        if not cleaned or cleaned.lower() == "default":
            return await self.get_or_create_active_session()
        async with self._lock:
            conn = self._ensure_conn()
            now = time.time()
            clean_title = str(title or "").strip()[:120]
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (cleaned,)
            ).fetchone()
            if row is not None:
                existing = _row_to_session(row)
                needs_update = False
                next_status = existing.status
                next_title = existing.title
                if reactivate and existing.status != "active":
                    next_status = "active"
                    needs_update = True
                if clean_title and not existing.title:
                    next_title = clean_title
                    needs_update = True
                if needs_update:
                    conn.execute(
                        "UPDATE sessions SET status = ?, title = ?, updated_at = ? WHERE session_id = ?",
                        (next_status, next_title, now, cleaned),
                    )
                    conn.commit()
                    existing.status = next_status  # type: ignore[assignment]
                    existing.title = next_title
                    existing.updated_at = now
                return existing

            rec = SessionRecord(
                session_id=cleaned,
                started_at=now,
                updated_at=now,
                title=clean_title,
            )
            conn.execute(
                """
                INSERT INTO sessions (session_id, title, started_at, updated_at, rolling_summary, last_summarized_msg_id, status)
                VALUES (?, ?, ?, ?, '', 0, 'active')
                """,
                (rec.session_id, rec.title, rec.started_at, rec.updated_at),
            )
            conn.commit()
            return rec

    async def archive_session(
        self,
        session_id: str,
        *,
        archived: bool = True,
    ) -> Optional[SessionRecord]:
        cleaned = str(session_id or "").strip()
        if not cleaned:
            return None
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (cleaned,)
            ).fetchone()
            if row is None:
                return None
            now = time.time()
            next_status = "archived" if archived else "active"
            conn.execute(
                "UPDATE sessions SET status = ?, updated_at = ? WHERE session_id = ?",
                (next_status, now, cleaned),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (cleaned,)
            ).fetchone()
            return _row_to_session(updated) if updated else None

    async def update_session_title(
        self,
        session_id: str,
        title: str,
    ) -> Optional[SessionRecord]:
        cleaned = str(session_id or "").strip()
        if not cleaned:
            return None
        clean_title = str(title or "").strip()[:120]
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (cleaned,)
            ).fetchone()
            if row is None:
                return None
            now = time.time()
            conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE session_id = ?",
                (clean_title, now, cleaned),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (cleaned,)
            ).fetchone()
            return _row_to_session(updated) if updated else None

    async def list_session_summaries(
        self,
        *,
        limit: int = 50,
        include_archived: bool = False,
        include_ephemeral: bool = False,
    ) -> List[Dict[str, Any]]:
        safe_limit = max(1, min(200, int(limit)))
        async with self._lock:
            conn = self._ensure_conn()
            conditions: List[str] = []
            if not include_archived:
                conditions.append("s.status = 'active'")
            if not include_ephemeral:
                conditions.append("s.session_id NOT LIKE 'surface_%'")
            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            rows = conn.execute(
                f"""
                SELECT
                    s.session_id,
                    s.title,
                    s.status,
                    s.started_at,
                    s.updated_at,
                    s.rolling_summary,
                    COUNT(m.msg_id) AS message_count,
                    SUM(CASE WHEN m.role = 'user' THEN 1 ELSE 0 END) AS turn_count,
                    (
                        SELECT content FROM messages m1
                        WHERE m1.session_id = s.session_id AND m1.role = 'user'
                        ORDER BY m1.msg_id ASC LIMIT 1
                    ) AS first_user_content,
                    (
                        SELECT content FROM messages m2
                        WHERE m2.session_id = s.session_id AND m2.role = 'assistant'
                        ORDER BY m2.msg_id DESC LIMIT 1
                    ) AS last_assistant_content
                FROM sessions s
                LEFT JOIN messages m ON m.session_id = s.session_id
                {where_clause}
                GROUP BY s.session_id
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                first_prompt = str(r["first_user_content"] or "").strip()
                last_answer = str(r["last_assistant_content"] or "").strip()
                raw_title = str(r["title"] or "").strip()
                derived_title = raw_title or (first_prompt.splitlines()[0][:36] if first_prompt else "新对话")
                preview_source = last_answer or first_prompt
                preview = " ".join(preview_source.split())[:140]
                out.append(
                    {
                        "thread_id": str(r["session_id"]),
                        "title": derived_title,
                        "status": str(r["status"]),
                        "started_at": float(r["started_at"]),
                        "updated_at": float(r["updated_at"]),
                        "rolling_summary": str(r["rolling_summary"] or ""),
                        "turn_count": int(r["turn_count"] or 0),
                        "message_count": int(r["message_count"] or 0),
                        "preview": preview,
                    }
                )
            return out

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

    async def compact_session(
        self,
        session_id: str,
        *,
        rolling_summary: str,
        compacted_up_to_msg_id: int,
    ) -> None:
        """Atomically publish the deterministic summary and its message cursor."""
        cleaned = str(session_id or "").strip()
        if not cleaned:
            raise ValueError("session_id is required")
        cursor = max(0, int(compacted_up_to_msg_id))
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                UPDATE sessions
                SET rolling_summary = ?, compacted_up_to_msg_id = ?, updated_at = ?
                WHERE session_id = ?
                """,
                (str(rolling_summary or ""), cursor, time.time(), cleaned),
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
                            recovery_span_id, is_abandoned, attributes_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    async def list_traces(
        self,
        *,
        thread_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        task_id: Optional[str] = None,
        phase: Optional[str] = None,
        outcome: Optional[str] = None,
        pitfall_code: Optional[str] = None,
        worker_slug: Optional[str] = None,
        run_mode: Optional[str] = None,
        limit: int = 50,
        cursor: Optional[tuple[float, str]] = None,
    ) -> tuple[List[Dict[str, Any]], Optional[tuple[float, str]]]:
        """List traces with stable keyset pagination (last_started_at DESC, trace_id ASC)."""
        limit = max(1, min(200, int(limit)))
        conditions: List[str] = []
        params: List[Any] = []
        if thread_id:
            conditions.append("session_id = ?")
            params.append(str(thread_id))
        if turn_id:
            conditions.append("(turn_id = ? OR origin_turn_id = ?)")
            params.extend((str(turn_id), str(turn_id)))
        if task_id:
            conditions.append("ticket_id = ?")
            params.append(str(task_id))
        if phase:
            conditions.append("phase = ?")
            params.append(str(phase))
        if outcome:
            conditions.append("outcome = ?")
            params.append(str(outcome))
        if pitfall_code:
            conditions.append("pitfall_code = ?")
            params.append(str(pitfall_code))
        if worker_slug:
            conditions.append("worker_slug = ?")
            params.append(str(worker_slug))
        if run_mode:
            conditions.append("run_mode = ?")
            params.append(str(run_mode))
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        having_clause = ""
        if cursor is not None:
            having_clause = (
                "HAVING (MAX(started_at) < ? OR (MAX(started_at) = ? AND trace_id > ?))"
            )
            params.extend((float(cursor[0]), float(cursor[0]), str(cursor[1])))
        params.append(limit + 1)
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                f"""
                SELECT trace_id,
                       MIN(started_at) AS first_started_at,
                       MAX(started_at) AS last_started_at,
                       COUNT(*) AS span_count,
                       SUM(duration_ms) AS total_duration_ms,
                       SUM(prompt_tokens) AS prompt_tokens,
                       SUM(cached_tokens) AS cached_tokens,
                       SUM(completion_tokens) AS completion_tokens,
                       SUM(estimated_cost_cny) AS estimated_cost_cny,
                       SUM(CASE WHEN pitfall_code != '' THEN 1 ELSE 0 END) AS pitfall_count,
                       MAX(session_id) AS session_id,
                       MAX(origin_turn_id) AS origin_turn_id,
                       MAX(turn_id) AS turn_id,
                       MAX(ticket_id) AS ticket_id,
                       MAX(worker_slug) AS worker_slug,
                       MAX(run_mode) AS run_mode
                FROM trace_spans
                {where_clause}
                GROUP BY trace_id
                {having_clause}
                ORDER BY last_started_at DESC, trace_id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        has_more = len(rows) > limit
        page = rows[:limit]
        items: List[Dict[str, Any]] = []
        for r in page:
            pt = int(r["prompt_tokens"] or 0)
            ct = int(r["cached_tokens"] or 0)
            items.append(
                {
                    "trace_id": str(r["trace_id"]),
                    "thread_id": str(r["session_id"] or ""),
                    "turn_id": str(r["origin_turn_id"] or r["turn_id"] or ""),
                    "ticket_id": str(r["ticket_id"] or ""),
                    "worker_slug": str(r["worker_slug"] or ""),
                    "run_mode": str(r["run_mode"] or "prod"),
                    "first_started_at": float(r["first_started_at"] or 0.0),
                    "last_started_at": float(r["last_started_at"] or 0.0),
                    "span_count": int(r["span_count"] or 0),
                    "total_duration_ms": int(r["total_duration_ms"] or 0),
                    "prompt_tokens": pt,
                    "cached_tokens": ct,
                    "cache_hit_ratio": round(min(1.0, max(0.0, ct / pt)), 4) if pt > 0 else 0.0,
                    "completion_tokens": int(r["completion_tokens"] or 0),
                    "estimated_cost_cny": round(float(r["estimated_cost_cny"] or 0.0), 6),
                    "pitfall_count": int(r["pitfall_count"] or 0),
                }
            )
        next_cursor = (
            (float(page[-1]["last_started_at"]), str(page[-1]["trace_id"]))
            if has_more and page
            else None
        )
        return items, next_cursor

    async def get_trace_spans_by_turn(
        self,
        turn_id: str,
        *,
        include_abandoned: bool = False,
        limit: int = 200,
    ) -> List[TraceSpan]:
        """Return all spans for a turn, including background worker branches via origin_turn_id."""
        limit = max(1, min(500, int(limit)))
        abandoned_sql = "" if include_abandoned else "AND is_abandoned = 0"
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                f"""
                SELECT * FROM trace_spans
                WHERE (turn_id = ? OR origin_turn_id = ?)
                {abandoned_sql}
                ORDER BY created_at ASC, span_id ASC
                LIMIT ?
                """,
                (str(turn_id), str(turn_id), limit),
            ).fetchall()
        return [_row_to_trace_span(r) for r in rows]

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
        self,
        *,
        window_days: Optional[int] = 7,
        start_at: Optional[float] = None,
        end_at: Optional[float] = None,
        pitfall_code: Optional[str] = None,
        worker_slug: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Aggregate prod runs; explicit bounds use [start_at, end_at)."""
        days = max(1, int(window_days or 7))
        now = time.time()
        since = float(start_at) if start_at is not None else now - days * 86400
        filters = ["run_mode = 'prod'", "is_abandoned = 0", "created_at >= ?"]
        params: List[Any] = [since]
        if end_at is not None:
            filters.append("created_at < ?")
            params.append(float(end_at))
        if worker_slug is not None:
            filters.append("worker_slug = ?")
            params.append(str(worker_slug))
        where = " AND ".join(filters)
        verifier_component = "(component = 'verifier' OR component LIKE 'verifier:%')"
        async with self._lock:
            conn = self._ensure_conn()
            metrics = conn.execute(
                f"""
                WITH latest_verifier AS (
                    SELECT trace_id, outcome FROM (
                        SELECT trace_id, outcome,
                               ROW_NUMBER() OVER (
                                   PARTITION BY trace_id
                                   ORDER BY started_at + duration_ms / 1000.0 DESC, span_id DESC
                               ) AS position
                        FROM trace_spans
                        WHERE {where} AND {verifier_component}
                    ) WHERE position = 1
                ), trace_rollup AS (
                    SELECT s.trace_id,
                           SUM(CASE WHEN s.component LIKE 'tool:%' THEN 1 ELSE 0 END) AS steps,
                           SUM(s.prompt_tokens + s.completion_tokens) AS tokens,
                           SUM(s.estimated_cost_cny) AS cost_cny,
                           (MAX(s.started_at + s.duration_ms / 1000.0) - MIN(s.started_at)) * 1000.0 AS duration_ms,
                           SUM(CASE WHEN s.component = 'deliver' AND s.outcome = 'ok' THEN 1 ELSE 0 END) AS deliver_ok,
                           SUM(CASE WHEN s.phase = 'deliver' THEN 1 ELSE 0 END) AS deliver_count,
                           SUM(CASE WHEN s.component LIKE 'tool:%' THEN 1 ELSE 0 END) AS tool_calls,
                           SUM(CASE WHEN s.component LIKE 'tool:%' AND s.outcome != 'ok' THEN 1 ELSE 0 END) AS tool_failures,
                           MAX(CASE WHEN lv.outcome IS NOT NULL THEN 1 ELSE 0 END) AS has_verifier,
                           MAX(CASE WHEN lv.outcome = 'ok' THEN 1 ELSE 0 END) AS verifier_ok
                    FROM trace_spans s
                    LEFT JOIN latest_verifier lv ON lv.trace_id = s.trace_id
                    WHERE {where}
                    GROUP BY s.trace_id
                )
                SELECT COUNT(*) AS trace_count,
                       COALESCE(SUM(CASE
                           WHEN has_verifier = 1 THEN verifier_ok
                           WHEN deliver_count > 0 THEN deliver_ok
                           ELSE 0 END), 0) AS success_count,
                       COALESCE(AVG(steps), 0) AS average_steps,
                       COALESCE(AVG(duration_ms), 0) AS average_duration_ms,
                       COALESCE(AVG(tokens), 0) AS average_tokens,
                       COALESCE(AVG(cost_cny), 0) AS average_cost_cny,
                       COALESCE(SUM(tool_calls), 0) AS tool_calls,
                       COALESCE(SUM(tool_failures), 0) AS tool_failures
                FROM trace_rollup
                """,
                (*params, *params),
            ).fetchone()
            pitfall_filters = [where, "pitfall_code != ''"]
            pitfall_params = list(params)
            if pitfall_code is not None:
                pitfall_filters.append("pitfall_code = ?")
                pitfall_params.append(_enum_value(pitfall_code))
            pitfall_where = " AND ".join(pitfall_filters)
            pitfalls = conn.execute(
                f"""
                SELECT pitfall_code, COUNT(DISTINCT trace_id) AS count
                FROM trace_spans
                WHERE {pitfall_where}
                GROUP BY pitfall_code
                ORDER BY count DESC, pitfall_code ASC LIMIT 10
                """,
                pitfall_params,
            ).fetchall()
            pitfall_runs = conn.execute(
                f"""
                SELECT COUNT(DISTINCT trace_id) AS count FROM trace_spans
                WHERE {pitfall_where}
                """,
                pitfall_params,
            ).fetchone()
        trace_count = int(metrics["trace_count"] or 0)
        success_count = int(metrics["success_count"] or 0)
        tool_calls = int(metrics["tool_calls"] or 0)
        tool_failures = int(metrics["tool_failures"] or 0)
        pitfall_count = int(pitfall_runs["count"] or 0)
        return {
            "window_days": days,
            "start_at": since,
            "end_at": float(end_at) if end_at is not None else None,
            "pitfall_code": _enum_value(pitfall_code) if pitfall_code is not None else None,
            "worker_slug": worker_slug,
            "trace_count": trace_count,
            "runs": trace_count,
            "success_count": success_count,
            "success_rate": success_count / trace_count if trace_count else 0.0,
            "average_steps": float(metrics["average_steps"] or 0.0),
            "average_duration_ms": float(metrics["average_duration_ms"] or 0.0),
            "average_tokens": float(metrics["average_tokens"] or 0.0),
            "average_cost_cny": float(metrics["average_cost_cny"] or 0.0),
            "pitfall_rate": pitfall_count / trace_count if trace_count else 0.0,
            "top_pitfalls": [
                {"pitfall_code": str(row["pitfall_code"]), "count": int(row["count"])}
                for row in pitfalls
            ],
            "tool_calls": tool_calls,
            "tool_failures": tool_failures,
            "tool_failure_rate": tool_failures / tool_calls if tool_calls else 0.0,
        }

    async def list_worker_pitfall_trace_ids(
        self,
        worker_slug: str,
        pitfall_code: str,
        start_at: float,
        end_at: float,
        limit: int = 50,
    ) -> List[str]:
        """Return recent distinct prod traces containing the worker pitfall."""
        params: List[Any] = [
            str(worker_slug),
            _enum_value(pitfall_code),
            float(start_at),
            float(end_at),
            max(1, min(200, int(limit))),
        ]
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT trace_id, MAX(created_at) AS latest_at
                FROM trace_spans
                WHERE run_mode = 'prod' AND is_abandoned = 0
                  AND worker_slug = ? AND pitfall_code = ?
                  AND created_at >= ? AND created_at < ?
                GROUP BY trace_id
                ORDER BY latest_at DESC, trace_id DESC LIMIT ?
                """,
                params,
            ).fetchall()
        return [str(row["trace_id"]) for row in rows]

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
        applied_at = fields.get("applied_at", now if new_status == "applied" else None)
        reverted_at = fields.get("reverted_at", now if new_status == "reverted" else None)
        updated_at = float(fields.get("updated_at", now) or now)
        assignments = [
            "status = ?",
            "applied_at = COALESCE(?, applied_at)",
            "reverted_at = COALESCE(?, reverted_at)",
            "updated_at = ?",
        ]
        values: List[Any] = [str(new_status), applied_at, reverted_at, updated_at]
        for column in ("applied_git_commit", "reverted_git_commit"):
            if column in fields:
                assignments.append(f"{column} = ?")
                values.append(str(fields[column] or ""))
        for column in ("before_metrics_json", "after_metrics_json"):
            if column in fields:
                assignments.append(f"{column} = ?")
                values.append(_metrics_json_value(fields[column]))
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

    async def update_worker_proposal_metrics(
        self,
        proposal_id: str,
        *,
        before_metrics_json: Any = None,
        after_metrics_json: Any = None,
    ) -> None:
        """Update supplied measurement snapshots without changing proposal state."""
        assignments = ["updated_at = ?"]
        values: List[Any] = [time.time()]
        for column, value in (
            ("before_metrics_json", before_metrics_json),
            ("after_metrics_json", after_metrics_json),
        ):
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(_metrics_json_value(value))
        if len(assignments) == 1:
            return
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute(
                    f"UPDATE worker_proposals SET {', '.join(assignments)} WHERE proposal_id = ?",
                    (*values, str(proposal_id)),
                )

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

    async def record_skill_observation(
        self,
        *,
        observation_id: str,
        task_id: str,
        trace_id: str,
        skill_id: str,
        outcome: str,
        pitfall_code: str = "",
        recovered: bool = False,
        run_mode: str = "prod",
    ) -> bool:
        """Atomically deduplicate an observation and update its skill evidence."""
        if str(run_mode) != "prod":
            return False
        now = time.time()
        succeeded = str(outcome).lower() in {"success", "succeeded", "ok"}
        async with self._lock:
            conn = self._ensure_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO skill_observation_events (
                        observation_id, task_id, trace_id, skill_id, outcome,
                        pitfall_code, recovered, run_mode, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'prod', ?)
                    """,
                    (
                        str(observation_id),
                        str(task_id),
                        str(trace_id),
                        str(skill_id),
                        str(outcome),
                        _enum_value(pitfall_code),
                        int(bool(recovered)),
                        now,
                    ),
                )
                if int(cursor.rowcount or 0) != 1:
                    conn.rollback()
                    return False
                row = conn.execute(
                    "SELECT * FROM memory_skills WHERE skill_id = ?",
                    (str(skill_id),),
                ).fetchone()
                if row is not None:
                    successes = int(row["success_count"] or 0) + int(succeeded)
                    failures = int(row["failure_count"] or 0) + int(not succeeded)
                    consecutive = 0 if succeeded else int(row["consecutive_failures"] or 0) + 1
                    observations = successes + failures
                    status = (
                        "deprecated"
                        if consecutive >= 3
                        or (observations >= 3 and failures / observations >= 0.6)
                        else "active"
                    )
                    updated_at = time.time()
                    conn.execute(
                        """
                        UPDATE memory_skills
                        SET success_count = ?, failure_count = ?,
                            consecutive_failures = ?, evidence_count = evidence_count + 1,
                            status = ?, updated_at = ?
                        WHERE skill_id = ?
                        """,
                        (
                            successes,
                            failures,
                            consecutive,
                            status,
                            updated_at,
                            str(skill_id),
                        ),
                    )
                    if status == "active":
                        fts_text = self._skill_fts_text(
                            str(row["name"]),
                            str(row["trigger_intent"]),
                            str(row["prerequisites"] or ""),
                            str(row["steps_json"] or "[]"),
                            str(row["anti_patterns_json"] or "[]"),
                            str(row["pack_tags_json"] or "[]"),
                        )
                    else:
                        fts_text = None
                    self._sync_fts_entry(conn, str(skill_id), "skill", fts_text)
                conn.commit()
                return True
            except Exception:
                conn.rollback()
                raise

    async def record_pitfall_observation(self, skill_id: str, *, success: bool) -> None:
        """Compatibility wrapper for callers without task/observation identity."""
        await self.record_skill_observation(
            observation_id=f"obs_{uuid.uuid4().hex}",
            task_id=f"legacy_{uuid.uuid4().hex}",
            trace_id="",
            skill_id=skill_id,
            outcome="success" if success else "failure",
        )
