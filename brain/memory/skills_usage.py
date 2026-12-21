from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from brain.memory.models import (
    BackgroundTaskRecord,
    FeedbackRecord,
    MemoryCategory,
    MemoryEpisode,
    MemoryFact,
    MemorySkill,
    ResourceLockRecord,
    ScheduledTaskRecord,
    SessionRecord,
    SkillStatus,
    FactStatus,
    EpisodeStatus,
    TaskInboxRecord,
    UsageLedgerRecord,
    UsageSlotSummary,
    UsageSummary,
    WorkHistoryRecord,
)
from brain.memory.models import parse_skill_list, tokenize_for_fts
from brain.memory.rows import (
    _parse_json_dict,
    _parse_json_list,
    _row_to_background_task,
    _row_to_category,
    _row_to_episode,
    _row_to_fact,
    _row_to_message,
    _row_to_scheduled_task,
    _row_to_session,
    _row_to_skill,
    _row_to_work_history,
    _snapshot_rich,
)


class SkillsUsageMixin:
    """Moved verbatim from SQLiteMemoryStore."""

    @staticmethod
    def _skill_fts_text(
        name: str,
        trigger_intent: str,
        prerequisites: str,
        steps_json: str,
        anti_patterns_json: str = "[]",
        pack_tags_json: str = "[]",
    ) -> str:
        parts = [
            name,
            trigger_intent,
            prerequisites,
            steps_json,
            *parse_skill_list(anti_patterns_json, limit=5),
            *parse_skill_list(pack_tags_json),
        ]
        return " ".join(str(part) for part in parts if str(part).strip())

    async def upsert_skill(self, skill: MemorySkill) -> MemorySkill:
        async with self._lock:
            conn = self._ensure_conn()
            now = skill.updated_at or time.time()
            conn.execute(
                """
                INSERT INTO memory_skills (
                    skill_id, name, trigger_intent, tool_preference, prerequisites,
                    steps_json, success_count, failure_count, status, updated_at,
                    kind, anti_patterns_json, pack_tags_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(skill_id) DO UPDATE SET
                    name = excluded.name,
                    trigger_intent = excluded.trigger_intent,
                    tool_preference = excluded.tool_preference,
                    prerequisites = excluded.prerequisites,
                    steps_json = excluded.steps_json,
                    success_count = excluded.success_count,
                    failure_count = excluded.failure_count,
                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    kind = excluded.kind,
                    anti_patterns_json = excluded.anti_patterns_json,
                    pack_tags_json = excluded.pack_tags_json
                """,
                (
                    skill.skill_id,
                    skill.name,
                    skill.trigger_intent,
                    skill.tool_preference,
                    skill.prerequisites,
                    skill.steps_json,
                    skill.success_count,
                    skill.failure_count,
                    skill.status,
                    now,
                    skill.kind,
                    skill.anti_patterns_json,
                    skill.pack_tags_json,
                ),
            )
            if skill.status == "active":
                fts_text = self._skill_fts_text(
                    skill.name,
                    skill.trigger_intent,
                    skill.prerequisites,
                    skill.steps_json,
                    skill.anti_patterns_json,
                    skill.pack_tags_json,
                )
                self._sync_fts_entry(conn, skill.skill_id, "skill", fts_text)
            else:
                self._sync_fts_entry(conn, skill.skill_id, "skill", None)
            conn.commit()
            return skill

    async def get_skill(self, skill_id: str) -> Optional[MemorySkill]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM memory_skills WHERE skill_id = ?", (skill_id,)
            ).fetchone()
            return _row_to_skill(row) if row else None

    async def list_skills(
        self,
        *,
        status: Optional[SkillStatus] = "active",
        limit: int = 100,
    ) -> List[MemorySkill]:
        async with self._lock:
            conn = self._ensure_conn()
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM memory_skills ORDER BY success_count DESC, updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memory_skills WHERE status = ? ORDER BY success_count DESC, updated_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            return [_row_to_skill(r) for r in rows]

    async def search_skills(
        self,
        query_expr: str,
        *,
        limit: int = 5,
        min_score: float = 0.0,
        allowed_packs: Optional[Sequence[str]] = None,
    ) -> List[MemorySkill]:
        if not query_expr or not query_expr.strip():
            return []
        allowed = {
            str(pack).strip()
            for pack in (allowed_packs or [])
            if str(pack).strip()
        }
        if allowed:
            allowed.add("general")
        async with self._lock:
            conn = self._ensure_conn()
            try:
                fts_rows = conn.execute(
                    """
                    SELECT item_id, bm25(memory_fts) AS rank
                    FROM memory_fts
                    WHERE memory_fts MATCH ? AND item_type = 'skill'
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (query_expr, max(limit * 5, limit)),
                ).fetchall()
            except sqlite3.OperationalError:
                return []

            results: List[Tuple[float, MemorySkill]] = []
            for r in fts_rows:
                srow = conn.execute(
                    "SELECT * FROM memory_skills WHERE skill_id = ? AND status = 'active'",
                    (str(r["item_id"]),),
                ).fetchone()
                if srow is None:
                    continue
                skill = _row_to_skill(srow)
                tags = skill.pack_tags
                if allowed and tags and not (set(tags) & allowed):
                    continue
                reliability = (skill.success_count + 1) / (
                    skill.success_count + skill.failure_count + 2
                )
                # FTS5 bm25 magnitudes are corpus-dependent and tiny on small
                # stores. Use query-term coverage as an absolute relevance
                # signal, then multiply by historical reliability.
                terms = re.findall(r'"([^"]+)"', query_expr) or [query_expr]
                skill_text = " ".join(
                    [
                        skill.name,
                        skill.trigger_intent,
                        skill.prerequisites,
                        skill.steps_json,
                        skill.anti_patterns_json,
                        skill.pack_tags_json,
                    ]
                ).lower()
                matched = sum(
                    1 for term in terms if str(term).lower() in skill_text
                )
                coverage = matched / max(1, len(terms))
                score = coverage * (0.6 + 0.4 * reliability)
                if score < max(0.0, float(min_score)):
                    continue
                conn.execute(
                    "UPDATE memory_skills SET last_used_at = ? WHERE skill_id = ?",
                    (time.time(), skill.skill_id),
                )
                skill.last_used_at = time.time()
                results.append((score, skill))
            results.sort(key=lambda pair: pair[0], reverse=True)
            conn.commit()
            return [s for _, s in results[:limit]]

    async def record_skill_outcome(
        self, skill_id: str, *, success: bool
    ) -> Optional[MemorySkill]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM memory_skills WHERE skill_id = ?", (skill_id,)
            ).fetchone()
            if row is None:
                return None
            succ = int(row["success_count"]) + (1 if success else 0)
            fail = int(row["failure_count"]) + (0 if success else 1)
            kind = str(row["kind"] or "procedure")
            new_status: SkillStatus = str(row["status"])  # type: ignore[assignment]
            # Pitfall knowledge is not a procedure: unrelated task failures
            # must never auto-deprecate it.
            if not success and kind != "pitfall" and fail >= 3 and fail > succ:
                new_status = "deprecated"
            elif success:
                new_status = "active"
            now = time.time()
            conn.execute(
                """
                UPDATE memory_skills
                SET success_count = ?, failure_count = ?, status = ?, updated_at = ?
                WHERE skill_id = ?
                """,
                (succ, fail, new_status, now, skill_id),
            )
            if new_status != "active":
                self._sync_fts_entry(conn, skill_id, "skill", None)
            else:
                fts_text = self._skill_fts_text(
                    str(row["name"]),
                    str(row["trigger_intent"]),
                    str(row["prerequisites"] or ""),
                    str(row["steps_json"] or "[]"),
                    str(row["anti_patterns_json"] or "[]"),
                    str(row["pack_tags_json"] or "[]"),
                )
                self._sync_fts_entry(conn, skill_id, "skill", fts_text)
            conn.commit()
            updated_row = conn.execute(
                "SELECT * FROM memory_skills WHERE skill_id = ?", (skill_id,)
            ).fetchone()
            return _row_to_skill(updated_row) if updated_row else None

    async def update_skill_status(self, skill_id: str, status: SkillStatus) -> bool:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM memory_skills WHERE skill_id = ?", (skill_id,)
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                "UPDATE memory_skills SET status = ?, updated_at = ? WHERE skill_id = ?",
                (status, time.time(), skill_id),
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
                self._sync_fts_entry(conn, skill_id, "skill", fts_text)
            else:
                self._sync_fts_entry(conn, skill_id, "skill", None)
            conn.commit()
            return True

    async def delete_skill(self, skill_id: str) -> bool:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT skill_id FROM memory_skills WHERE skill_id = ?",
                (skill_id,),
            ).fetchone()
            if row is None:
                return False
            conn.execute(
                "DELETE FROM memory_skills WHERE skill_id = ?", (skill_id,)
            )
            self._sync_fts_entry(conn, skill_id, "skill", None)
            conn.commit()
            return True

    async def archive_cold_skills(
        self,
        *,
        days: int = 60,
        limit: int = 500,
    ) -> int:
        """Move stale active skills out of the hot FTS index.

        Rows stay in memory_skills with status='cold' and can be reactivated
        explicitly or by a future successful reuse.
        """
        cutoff = time.time() - max(1, int(days)) * 86400
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT skill_id, updated_at, last_used_at
                FROM memory_skills
                WHERE status = 'active'
                  AND updated_at < ?
                  AND COALESCE(last_used_at, 0) < ?
                ORDER BY updated_at ASC
                LIMIT ?
                """,
                (cutoff, cutoff, max(1, int(limit))),
            ).fetchall()
            for row in rows:
                skill_id = str(row["skill_id"])
                conn.execute(
                    "UPDATE memory_skills SET status = 'cold', updated_at = ? "
                    "WHERE skill_id = ?",
                    (time.time(), skill_id),
                )
                self._sync_fts_entry(conn, skill_id, "skill", None)
            conn.commit()
            return len(rows)

    async def add_feedback(self, record: FeedbackRecord) -> FeedbackRecord:
        async with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute(
                """
                INSERT INTO message_feedback (
                    turn_id, session_id, rating, profile, prompt, answer, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.turn_id,
                    record.session_id,
                    record.rating,
                    record.profile,
                    record.prompt,
                    record.answer,
                    record.source,
                    record.created_at,
                ),
            )
            conn.commit()
            record.feedback_id = int(cur.lastrowid)
            return record

    async def list_feedback(
        self,
        *,
        since_ts: float = 0.0,
        limit: int = 500,
    ) -> List[FeedbackRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            if since_ts > 0:
                rows = conn.execute(
                    "SELECT * FROM message_feedback WHERE created_at >= ? "
                    "ORDER BY created_at DESC LIMIT ?",
                    (since_ts, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM message_feedback ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                FeedbackRecord(
                    feedback_id=int(row["feedback_id"]),
                    turn_id=row["turn_id"],
                    session_id=row["session_id"],
                    rating=row["rating"],
                    profile=row["profile"],
                    prompt=row["prompt"],
                    answer=row["answer"],
                    source=row["source"],
                    created_at=float(row["created_at"]),
                )
                for row in rows
            ]

    async def claim_worker_reflection(self, record) -> bool:
        """One learning call per terminal task, including across runner processes."""
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO worker_reflections(task_id, session_id, finished_at, outcome) "
                    "SELECT task_id,source_session_id,finished_at,status FROM background_tasks "
                    "WHERE task_id=? AND source_session_id=? AND finished_at=? AND status=?",
                    (record.task_id, record.source_session_id, record.finished_at, record.status))
                return cur.rowcount == 1

    async def finish_worker_reflection(self, record, reflection, markdown) -> bool:
        from brain.worker_stages.reflection import valid_source
        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM background_tasks WHERE task_id=?", (record.task_id,)).fetchone()
                if not row or not valid_source(_row_to_background_task(row), reflection):
                    return False
                if (row["status"] != record.status or row["source_session_id"] != record.source_session_id
                        or row["finished_at"] != record.finished_at or row["result_summary"] != record.result_summary
                        or (markdown and row["status"] != "completed")):
                    return False
                result = conn.execute(
                    "UPDATE worker_reflections SET reflection_json=?, skill_md=? "
                    "WHERE task_id=? AND session_id=? AND finished_at=? AND outcome=? AND reflection_json IS NULL",
                    (json.dumps(reflection, ensure_ascii=False), markdown, record.task_id,
                     record.source_session_id, record.finished_at, record.status))
                return result.rowcount == 1

    async def list_worker_reflections(self, session_id, *, skills_only=False, limit=20):
        from brain.worker_stages.reflection import valid_source
        if not session_id:
            return []
        async with self._lock:
            rows = self._ensure_conn().execute(
                "SELECT b.*, r.reflection_json, r.skill_md FROM worker_reflections r JOIN background_tasks b "
                "ON b.task_id=r.task_id AND b.finished_at=r.finished_at AND b.status=r.outcome "
                "AND b.source_session_id=r.session_id WHERE r.session_id=? AND r.reflection_json IS NOT NULL "
                "AND (?=0 OR (r.skill_md<>'' AND r.outcome='completed')) "
                "ORDER BY r.finished_at DESC LIMIT ?", (session_id, int(skills_only), min(100,max(1,limit)))).fetchall()
            items = []
            for row in rows:
                note = json.loads(row["reflection_json"])
                if valid_source(_row_to_background_task(row), note):
                    items.append(dict(task_id=row["task_id"], status=row["status"],
                                      finished_at=row["finished_at"], reflection=note,
                                      markdown=row["skill_md"]))
            return items

    async def save_worker_experience(self, task_id: str, *, redact) -> None:
        """Project only the authoritative committed task. Retries are idempotent."""
        from brain.memory.experience_evolution import evolve
        from brain.memory.worker_transfer import absorb
        from brain.worker_stages.experience import projection

        async with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT source_session_id, checkpoint_json, finished_at FROM background_tasks "
                    "WHERE task_id=? AND status='completed' AND finished_at>0", (task_id,)
                ).fetchone()
                if not row or not row["source_session_id"]:
                    return
                checkpoint = json.loads(row["checkpoint_json"])
                snapshot = projection(task_id, checkpoint, redact)
                if not snapshot:
                    return
                slug, kind, lessons, used = snapshot
                scope = (row["source_session_id"], slug, kind)
                for item in lessons:
                    lesson = dict(item)
                    eid = f"{task_id}:{lesson.pop('round')}"
                    conn.execute(
                        "INSERT OR IGNORE INTO worker_experiences "
                        "(experience_id,task_id,session_id,worker_slug,kind,lesson_json,learned_at) VALUES (?,?,?,?,?,?,?)",
                        (eid, task_id, *scope, json.dumps(lesson, ensure_ascii=False), row["finished_at"]),
                    )
                evolve(conn, task_id, checkpoint, scope, lessons, used, redact)
                absorb(conn, task_id, checkpoint, scope, used, redact, row["finished_at"])
                for source in used:
                    conn.execute(
                        "INSERT OR IGNORE INTO worker_experience_uses(task_id,source_id) "
                        "SELECT ?,e.experience_id FROM worker_experiences e JOIN background_tasks b ON b.task_id=e.task_id "
                        "WHERE e.experience_id=? AND e.task_id<>? AND e.session_id=? AND e.worker_slug=? "
                        "AND e.kind=? AND b.status='completed' AND b.finished_at>0",
                        (task_id, source, task_id, *scope),
                    )

    async def list_worker_experiences(self, session_id: str, worker_slug: str, kind: str):
        from brain.memory.experience_evolution import candidates
        async with self._lock:
            return candidates(self._ensure_conn(), (session_id, worker_slug, kind))

    async def worker_routing_history(self, session_id, slugs, include_methods=True):
        from brain.workers.routing import history

        async with self._lock:
            return history(self._ensure_conn(), session_id, slugs, include_methods)

    async def list_peer_methods(self, session_id: str, worker_slug: str, kind: str):
        from brain.memory.worker_transfer import offers

        async with self._lock:
            return offers(self._ensure_conn(), (session_id, worker_slug, kind))

    async def list_worker_method_skills(
        self, session_id: str, worker_slug: str, kind: str
    ) -> List[MemorySkill]:
        """Read-only scoped catalog. Never exported to the global skill registry."""
        from brain.worker_stages.experience import procedure

        rows = await self.list_worker_experiences(session_id, worker_slug, kind)
        return [procedure(row) for row in rows if row["promoted"]]

    async def add_work_history(self, record: WorkHistoryRecord) -> WorkHistoryRecord:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO work_history (
                    work_id, session_id, turn_id, goal, result_summary,
                    trace_json, step_count, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.work_id,
                    record.session_id,
                    record.turn_id,
                    record.goal,
                    record.result_summary,
                    record.trace_json,
                    record.step_count,
                    record.status,
                    record.created_at,
                ),
            )
            conn.commit()
            return record

    async def get_work_history(self, work_id: str) -> Optional[WorkHistoryRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM work_history WHERE work_id = ?", (work_id,)
            ).fetchone()
            return _row_to_work_history(row) if row else None

    async def list_work_history(
        self,
        *,
        session_id: Optional[str] = None,
        since_ts: float = 0.0,
        limit: int = 20,
    ) -> List[WorkHistoryRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            clauses: List[str] = []
            params: List[Any] = []
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            if since_ts > 0:
                clauses.append("created_at >= ?")
                params.append(since_ts)
            where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
            params.append(limit)
            rows = conn.execute(
                f"SELECT * FROM work_history {where}"
                "ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [_row_to_work_history(r) for r in rows]

    async def add_usage_record(self, record: UsageLedgerRecord) -> UsageLedgerRecord:
        async with self._lock:
            conn = self._ensure_conn()
            cached_tokens = int(record.cached_input_tokens or record.prompt_cache_hit_tokens or 0)
            cur = conn.execute(
                """
                INSERT INTO usage_ledger (
                    session_id, turn_id, profile, provider, slot, model,
                    prompt_tokens, prompt_cache_hit_tokens, cached_input_tokens,
                    completion_tokens, estimated_cost_cny, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.session_id,
                    record.turn_id,
                    record.profile,
                    record.provider,
                    record.slot,
                    record.model,
                    record.prompt_tokens,
                    cached_tokens,
                    cached_tokens,
                    record.completion_tokens,
                    record.estimated_cost_cny,
                    record.created_at,
                ),
            )
            conn.commit()
            return UsageLedgerRecord(
                ledger_id=int(cur.lastrowid),
                session_id=record.session_id,
                turn_id=record.turn_id,
                profile=record.profile,
                provider=record.provider,
                slot=record.slot,
                model=record.model,
                prompt_tokens=record.prompt_tokens,
                prompt_cache_hit_tokens=cached_tokens,
                cached_input_tokens=cached_tokens,
                completion_tokens=record.completion_tokens,
                estimated_cost_cny=record.estimated_cost_cny,
                created_at=record.created_at,
            )

    async def list_usage_records(self, *, limit: int = 50) -> List[UsageLedgerRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                "SELECT * FROM usage_ledger ORDER BY ledger_id DESC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
            return [
                UsageLedgerRecord(
                    ledger_id=int(r["ledger_id"]),
                    session_id=str(r["session_id"] or ""),
                    turn_id=str(r["turn_id"] or ""),
                    profile=str(r["profile"] or ""),
                    provider=str(r["provider"] or ""),
                    slot=str(r["slot"] or ""),
                    model=str(r["model"] or ""),
                    prompt_tokens=int(r["prompt_tokens"] or 0),
                    prompt_cache_hit_tokens=int(r["cached_input_tokens"] or r["prompt_cache_hit_tokens"] or 0),
                    cached_input_tokens=int(r["cached_input_tokens"] or r["prompt_cache_hit_tokens"] or 0),
                    completion_tokens=int(r["completion_tokens"] or 0),
                    estimated_cost_cny=float(r["estimated_cost_cny"] or 0.0),
                    created_at=float(r["created_at"] or 0.0),
                )
                for r in rows
            ]

    async def get_usage_summary(self, *, since_ts: float = 0.0) -> UsageSummary:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS calls,
                    COALESCE(SUM(prompt_tokens), 0) AS pt,
                    COALESCE(SUM(cached_input_tokens), 0) AS ht,
                    COALESCE(SUM(completion_tokens), 0) AS ct,
                    COALESCE(SUM(estimated_cost_cny), 0.0) AS cost
                FROM usage_ledger
                WHERE created_at >= ?
                """,
                (since_ts,),
            ).fetchone()
            calls = int(row["calls"]) if row else 0
            pt = int(row["pt"]) if row else 0
            ht = int(row["ht"]) if row else 0
            ct = int(row["ct"]) if row else 0
            cost = float(row["cost"]) if row else 0.0
            hit_rate = (ht / pt) if pt > 0 else 0.0
            return UsageSummary(
                calls=calls,
                prompt_tokens=pt,
                prompt_cache_hit_tokens=ht,
                cached_input_tokens=ht,
                completion_tokens=ct,
                total_cost_cny=cost,
                cache_hit_rate=hit_rate,
            )

    async def get_usage_by_slot(self, *, since_ts: float = 0.0) -> List[UsageSlotSummary]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT
                    slot,
                    COUNT(*) AS calls,
                    COALESCE(SUM(prompt_tokens), 0) AS pt,
                    COALESCE(SUM(cached_input_tokens), 0) AS ht,
                    COALESCE(SUM(completion_tokens), 0) AS ct,
                    COALESCE(SUM(estimated_cost_cny), 0.0) AS cost
                FROM usage_ledger
                WHERE created_at >= ?
                GROUP BY slot
                ORDER BY slot
                """,
                (since_ts,),
            ).fetchall()
            result: List[UsageSlotSummary] = []
            for row in rows:
                pt = int(row["pt"] or 0)
                ht = int(row["ht"] or 0)
                result.append(UsageSlotSummary(
                    slot=str(row["slot"] or ""),
                    calls=int(row["calls"] or 0),
                    prompt_tokens=pt,
                    cached_input_tokens=ht,
                    completion_tokens=int(row["ct"] or 0),
                    total_cost_cny=float(row["cost"] or 0.0),
                    cache_hit_rate=(ht / pt) if pt > 0 else 0.0,
                ))
            return result

    # --- M5: Scheduled Tasks ---

