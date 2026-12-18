from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
from brain.memory.models import tokenize_for_fts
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


class TasksStoreMixin:
    """Moved verbatim from SQLiteMemoryStore."""

    async def add_scheduled_task(self, task: ScheduledTaskRecord) -> ScheduledTaskRecord:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO scheduled_tasks (
                    task_id, title, task_type, schedule_kind, schedule_expr,
                    payload_json, next_run_at, last_run_at, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.title,
                    task.task_type,
                    task.schedule_kind,
                    task.schedule_expr,
                    task.payload_json,
                    task.next_run_at,
                    task.last_run_at,
                    task.status,
                    task.created_at,
                ),
            )
            conn.commit()
            return task

    async def get_scheduled_task(self, task_id: str) -> Optional[ScheduledTaskRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM scheduled_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            return _row_to_scheduled_task(row) if row else None

    async def list_scheduled_tasks(
        self,
        *,
        status: Optional[TaskStatus] = "active",
        limit: int = 50,
    ) -> List[ScheduledTaskRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM scheduled_tasks ORDER BY next_run_at ASC, created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM scheduled_tasks WHERE status = ? ORDER BY next_run_at ASC, created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            return [_row_to_scheduled_task(r) for r in rows]

    async def list_due_tasks(self, *, now: float) -> List[ScheduledTaskRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT * FROM scheduled_tasks
                WHERE status = 'active' AND next_run_at <= ?
                ORDER BY next_run_at ASC
                """,
                (now,),
            ).fetchall()
            return [_row_to_scheduled_task(r) for r in rows]

    async def update_scheduled_task(
        self,
        task_id: str,
        *,
        status: Optional[TaskStatus] = None,
        next_run_at: Optional[float] = None,
        last_run_at: Optional[float] = None,
        title: Optional[str] = None,
        schedule_kind: Optional[str] = None,
        schedule_expr: Optional[str] = None,
        payload_json: Optional[str] = None,
    ) -> Optional[ScheduledTaskRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM scheduled_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            new_status = status if status is not None else row["status"]
            new_next = next_run_at if next_run_at is not None else float(row["next_run_at"])
            new_last = last_run_at if last_run_at is not None else row["last_run_at"]
            new_title = title if title is not None else row["title"]
            new_kind = schedule_kind if schedule_kind is not None else row["schedule_kind"]
            new_expr = schedule_expr if schedule_expr is not None else row["schedule_expr"]
            new_payload = payload_json if payload_json is not None else row["payload_json"]
            conn.execute(
                """
                UPDATE scheduled_tasks
                SET status = ?, next_run_at = ?, last_run_at = ?,
                    title = ?, schedule_kind = ?, schedule_expr = ?, payload_json = ?
                WHERE task_id = ?
                """,
                (
                    new_status,
                    new_next,
                    new_last,
                    new_title,
                    new_kind,
                    new_expr,
                    new_payload,
                    task_id,
                ),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM scheduled_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            return _row_to_scheduled_task(updated) if updated else None

    # --- GA 1.0: Background Long Tasks ---

    async def add_background_task(
        self, task: BackgroundTaskRecord
    ) -> BackgroundTaskRecord:
        async with self._lock:
            conn = self._ensure_conn()
            raw_ho = str((task.checkpoint or {}).get("handoff_id") or "").strip() or None
            conn.execute(
                """
                INSERT INTO background_tasks (
                    task_id, title, goal_prompt, source_session_id, status,
                    progress_pct, current_step, result_summary, artifact_path,
                    bundle_path, result_files_json, error_message, slot_used,
                    worker_session_id, origin, mandate_json, checkpoint_json,
                    result_refs_json, watchdog_state_json, handoff_id, last_heartbeat_at,
                    created_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.title,
                    task.goal_prompt,
                    task.source_session_id,
                    task.status,
                    int(task.progress_pct),
                    task.current_step,
                    task.result_summary,
                    task.artifact_path,
                    task.bundle_path,
                    json.dumps(task.result_files, ensure_ascii=False),
                    task.error_message,
                    task.slot_used,
                    task.worker_session_id,
                    task.origin,
                    json.dumps(task.mandate, ensure_ascii=False),
                    json.dumps(task.checkpoint, ensure_ascii=False),
                    json.dumps(task.result_refs, ensure_ascii=False),
                    json.dumps(task.watchdog_state, ensure_ascii=False),
                    raw_ho,
                    task.last_heartbeat_at,
                    task.created_at,
                    task.started_at,
                    task.finished_at,
                ),
            )
            conn.commit()
            return task

    async def get_background_task_by_handoff(
        self, handoff_id: str
    ) -> Optional[BackgroundTaskRecord]:
        """Lookup the unique background task associated with a durable handoff_id (P0-4 / B03)."""
        clean_ho = str(handoff_id or "").strip()
        if not clean_ho:
            return None
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM background_tasks WHERE handoff_id = ?",
                (clean_ho,),
            ).fetchone()
            if row is not None:
                return _row_to_background_task(row)
            # Legacy fallback: scan rows where handoff_id column wasn't populated yet
            candidates = conn.execute(
                "SELECT * FROM background_tasks WHERE (handoff_id IS NULL OR handoff_id = '') "
                "AND checkpoint_json LIKE ? ORDER BY created_at ASC",
                (f"%{clean_ho}%",),
            ).fetchall()
            matched = []
            for cand in candidates:
                rec = _row_to_background_task(cand)
                if str((rec.checkpoint or {}).get("handoff_id") or "").strip() == clean_ho:
                    matched.append(rec)
            if len(matched) == 1:
                return matched[0]
            return None

    async def add_or_get_background_task_for_handoff(
        self,
        task: BackgroundTaskRecord,
        handoff_id: str,
        *,
        bind_hub_turn: bool = True,
    ) -> Tuple[BackgroundTaskRecord, bool]:
        """Atomically insert a unique background task for ``handoff_id`` or reclaim the existing one.

        Enforced by SQLite's partial unique index ``idx_bg_tasks_handoff_id_unique`` across
        independent connections and processes; optionally binds ``hub_turns.handoff_task_id``
        in the same transaction so crash windows between submit and bind cannot duplicate tasks.
        Returns ``(record, created)``.
        """
        clean_ho = str(handoff_id or "").strip()
        if not clean_ho:
            return (await self.add_background_task(task)), True

        for attempt in range(5):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 4:
                        await asyncio.sleep(0.02 * (attempt + 1))
                        continue
                    raise
                try:
                    now = time.time()
                    # 1) Check unique handoff_id column first
                    existing_row = conn.execute(
                        "SELECT * FROM background_tasks WHERE handoff_id = ?",
                        (clean_ho,),
                    ).fetchone()
                    # 2) Fallback: check hub_turns.handoff_task_id or legacy checkpoint_json
                    if existing_row is None:
                        ht_row = conn.execute(
                            "SELECT handoff_task_id FROM hub_turns WHERE handoff_id = ?",
                            (clean_ho,),
                        ).fetchone()
                        ht_tid = str(ht_row["handoff_task_id"] or "").strip() if ht_row else ""
                        if ht_tid:
                            existing_row = conn.execute(
                                "SELECT * FROM background_tasks WHERE task_id = ?",
                                (ht_tid,),
                            ).fetchone()
                    if existing_row is None:
                        legacy_cands = conn.execute(
                            "SELECT * FROM background_tasks WHERE (handoff_id IS NULL OR handoff_id = '') "
                            "AND checkpoint_json LIKE ? ORDER BY created_at ASC",
                            (f"%{clean_ho}%",),
                        ).fetchall()
                        for cand in legacy_cands:
                            cand_rec = _row_to_background_task(cand)
                            if str((cand_rec.checkpoint or {}).get("handoff_id") or "").strip() == clean_ho:
                                existing_row = cand
                                conn.execute(
                                    "UPDATE background_tasks SET handoff_id = ? WHERE task_id = ?",
                                    (clean_ho, cand_rec.task_id),
                                )
                                break

                    if existing_row is not None:
                        winner = _row_to_background_task(existing_row)
                        if bind_hub_turn:
                            conn.execute(
                                "UPDATE hub_turns "
                                "SET handoff_task_id = CASE WHEN handoff_task_id = '' THEN ? ELSE handoff_task_id END, "
                                "    state_version = CASE WHEN handoff_task_id = '' THEN state_version + 1 ELSE state_version END, "
                                "    updated_at = ? "
                                "WHERE handoff_id = ?",
                                (winner.task_id, now, clean_ho),
                            )
                        conn.commit()
                        return winner, False

                    # 3) Insert new unique background_tasks row + bind hub_turns atomically!
                    cp_dict = dict(task.checkpoint or {})
                    cp_dict["handoff_id"] = clean_ho
                    task.checkpoint = cp_dict
                    conn.execute(
                        """
                        INSERT INTO background_tasks (
                            task_id, title, goal_prompt, source_session_id, status,
                            progress_pct, current_step, result_summary, artifact_path,
                            bundle_path, result_files_json, error_message, slot_used,
                            worker_session_id, origin, mandate_json, checkpoint_json,
                            result_refs_json, watchdog_state_json, handoff_id, last_heartbeat_at,
                            created_at, started_at, finished_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            task.task_id,
                            task.title,
                            task.goal_prompt,
                            task.source_session_id,
                            task.status,
                            int(task.progress_pct),
                            task.current_step,
                            task.result_summary,
                            task.artifact_path,
                            task.bundle_path,
                            json.dumps(task.result_files, ensure_ascii=False),
                            task.error_message,
                            task.slot_used,
                            task.worker_session_id,
                            task.origin,
                            json.dumps(task.mandate, ensure_ascii=False),
                            json.dumps(task.checkpoint, ensure_ascii=False),
                            json.dumps(task.result_refs, ensure_ascii=False),
                            json.dumps(task.watchdog_state, ensure_ascii=False),
                            clean_ho,
                            task.last_heartbeat_at,
                            task.created_at,
                            task.started_at,
                            task.finished_at,
                        ),
                    )
                    if bind_hub_turn:
                        conn.execute(
                            "UPDATE hub_turns "
                            "SET handoff_task_id = CASE WHEN handoff_task_id = '' THEN ? ELSE handoff_task_id END, "
                            "    state_version = CASE WHEN handoff_task_id = '' THEN state_version + 1 ELSE state_version END, "
                            "    updated_at = ? "
                            "WHERE handoff_id = ?",
                            (task.task_id, now, clean_ho),
                        )
                    conn.commit()
                    return task, True
                except sqlite3.IntegrityError:
                    conn.rollback()
                    winner_row = conn.execute(
                        "SELECT * FROM background_tasks WHERE handoff_id = ?",
                        (clean_ho,),
                    ).fetchone()
                    if winner_row is not None:
                        winner = _row_to_background_task(winner_row)
                        if bind_hub_turn:
                            conn.execute(
                                "UPDATE hub_turns "
                                "SET handoff_task_id = CASE WHEN handoff_task_id = '' THEN ? ELSE handoff_task_id END, "
                                "    state_version = CASE WHEN handoff_task_id = '' THEN state_version + 1 ELSE state_version END, "
                                "    updated_at = ? "
                                "WHERE handoff_id = ?",
                                (winner.task_id, time.time(), clean_ho),
                            )
                            conn.commit()
                        return winner, False
                    raise
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 4:
                        await asyncio.sleep(0.02 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        raise RuntimeError(f"Failed to claim unique handoff task for {clean_ho}")

    async def get_background_task(
        self, task_id: str
    ) -> Optional[BackgroundTaskRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM background_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            return _row_to_background_task(row) if row else None

    async def list_background_tasks(
        self,
        *,
        status: Optional[BackgroundTaskStatus] = None,
        limit: int = 50,
    ) -> List[BackgroundTaskRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM background_tasks ORDER BY created_at DESC LIMIT ?",
                    (max(1, limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM background_tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, max(1, limit)),
                ).fetchall()
            return [_row_to_background_task(r) for r in rows]

    async def get_background_task_execution_lease(
        self, task_id: str, *, now: Optional[float] = None
    ) -> Dict[str, Any]:
        """Inspect persistent execution-instance lease metadata for a background task."""
        ts = float(now if now is not None else time.time())
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT status, exec_owner_id, exec_lease_until, exec_epoch "
                "FROM background_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                return {
                    "exists": False,
                    "status": "",
                    "exec_owner_id": "",
                    "exec_lease_until": 0.0,
                    "exec_epoch": 0,
                    "is_active": False,
                }
            owner = str(row["exec_owner_id"] or "").strip()
            lease_until = float(row["exec_lease_until"] or 0.0)
            epoch = int(row["exec_epoch"] or 0)
            return {
                "exists": True,
                "status": str(row["status"] or ""),
                "exec_owner_id": owner,
                "exec_lease_until": lease_until,
                "exec_epoch": epoch,
                "is_active": bool(owner and lease_until > ts),
            }

    async def verify_background_task_lease(
        self,
        task_id: str,
        *,
        owner_id: str,
        exec_epoch: int,
        now: Optional[float] = None,
    ) -> bool:
        """Return True iff ``(owner_id, exec_epoch)`` still holds an unexpired lease on a non-terminal task."""
        clean_owner = str(owner_id or "").strip()
        if not clean_owner or int(exec_epoch) <= 0:
            return False
        ts = float(now if now is not None else time.time())
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT status, exec_owner_id, exec_lease_until, exec_epoch "
                "FROM background_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                return False
            cur_status = str(row["status"] or "")
            if cur_status in ("completed", "failed", "cancelled"):
                return False
            if str(row["exec_owner_id"] or "").strip() != clean_owner:
                return False
            if int(row["exec_epoch"] or 0) != int(exec_epoch):
                return False
            return float(row["exec_lease_until"] or 0.0) > ts

    async def transition_background_task_for_recovery(
        self,
        task_id: str,
        *,
        target_status: BackgroundTaskStatus,
        current_step: str,
        allowed_from_statuses: Tuple[str, ...] = (
            "queued",
            "planning",
            "running",
            "verifying",
        ),
        expected_exec_epoch: Optional[int] = None,
        require_has_side_effect: bool = False,
        require_legacy_no_checkpoint: bool = False,
        update_heartbeat: bool = False,
        now: Optional[float] = None,
    ) -> Tuple[bool, Optional[BackgroundTaskRecord], str]:
        """Atomically apply a startup or lease-expiry recovery transition inside BEGIN IMMEDIATE.

        Re-validates latest status, active lease ownership, exec_epoch, and checkpoint
        invariants in the same SQLite write transaction so concurrent successors or
        already-committed terminal states (completed/failed/cancelled) are never overwritten.
        Returns ``(applied, latest_record, reason)``.
        """
        terminal_statuses = ("completed", "failed", "cancelled")
        for attempt in range(8):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    ts = float(now if now is not None else time.time())
                    row = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    if row is None:
                        conn.rollback()
                        return False, None, "not_found"
                    cur_status = str(row["status"] or "")
                    cur_owner = str(row["exec_owner_id"] or "").strip()
                    cur_until = float(row["exec_lease_until"] or 0.0)
                    cur_epoch = int(row["exec_epoch"] or 0)
                    if cur_status in terminal_statuses:
                        conn.rollback()
                        return False, _row_to_background_task(row), f"terminal:{cur_status}"
                    if cur_status not in allowed_from_statuses:
                        conn.rollback()
                        return False, _row_to_background_task(row), f"status_changed:{cur_status}"
                    if cur_owner and cur_until > ts:
                        conn.rollback()
                        return False, _row_to_background_task(row), "active_lease_held"
                    if expected_exec_epoch is not None and cur_epoch != int(expected_exec_epoch):
                        conn.rollback()
                        return False, _row_to_background_task(row), f"epoch_changed:{cur_epoch}"
                    latest_cp = _parse_json_dict(row["checkpoint_json"])
                    if require_has_side_effect and not bool(latest_cp.get("has_side_effect")):
                        conn.rollback()
                        return False, _row_to_background_task(row), "no_side_effect"
                    if require_legacy_no_checkpoint and (
                        str(row["worker_session_id"] or "").strip() or bool(latest_cp)
                    ):
                        conn.rollback()
                        return False, _row_to_background_task(row), "not_legacy"
                    new_hb = ts if update_heartbeat else row["last_heartbeat_at"]
                    conn.execute(
                        """
                        UPDATE background_tasks
                        SET status = ?,
                            current_step = ?,
                            last_heartbeat_at = ?,
                            exec_owner_id = '',
                            exec_lease_until = 0
                        WHERE task_id = ?
                        """,
                        (target_status, current_step, new_hb, task_id),
                    )
                    conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    return (
                        True,
                        _row_to_background_task(updated) if updated else None,
                        "applied",
                    )
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return False, None, "lock_retry_exhausted"

    async def recover_background_task_atomically(
        self,
        task_id: str,
        *,
        owner_id: str,
        lease_seconds: float = 120.0,
        recover_step: str = "检测到未完成任务，正在从检查点恢复…",
        expected_exec_epoch: Optional[int] = None,
        now: Optional[float] = None,
    ) -> Tuple[str, Optional[BackgroundTaskRecord], int, float]:
        """Atomically inspect latest task state/lease/checkpoint/receipts and execute the recovery decision.

        Performs ALL checks and the single chosen transition inside ONE SQLite ``BEGIN IMMEDIATE``
        transaction, eliminating scan-to-write race windows across startup recovery and deferred
        lease-expiry recovery (R6 P0).

        Returns ``(action, record, exec_epoch, lease_until)`` where ``action`` is one of:
        - ``"skip_missing"``
        - ``"skip_terminal"``
        - ``"skip_active_lease"``
        - ``"skip_epoch_changed"``
        - ``"parked_legacy"``
        - ``"parked_waiting"``
        - ``"parked_side_effect"``
        - ``"claimed_resume"``
        """
        clean_owner = str(owner_id or "").strip()
        if not clean_owner:
            raise ValueError("owner_id is required for atomic recovery")
        lease_ttl = max(1.0, float(lease_seconds))
        terminal_statuses = ("completed", "failed", "cancelled", "interrupted")
        waiting_statuses = ("waiting_approval", "waiting_input")
        resumable_statuses = ("queued", "planning", "running", "verifying")

        for attempt in range(8):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    ts = float(now if now is not None else time.time())
                    row = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    if row is None:
                        conn.rollback()
                        return "skip_missing", None, 0, 0.0

                    cur_status = str(row["status"] or "")
                    cur_owner = str(row["exec_owner_id"] or "").strip()
                    cur_until = float(row["exec_lease_until"] or 0.0)
                    cur_epoch = int(row["exec_epoch"] or 0)

                    if cur_status in terminal_statuses:
                        conn.rollback()
                        return "skip_terminal", _row_to_background_task(row), cur_epoch, cur_until

                    if cur_owner and cur_until > ts:
                        conn.rollback()
                        return "skip_active_lease", _row_to_background_task(row), cur_epoch, cur_until

                    if expected_exec_epoch is not None and cur_epoch != int(expected_exec_epoch):
                        conn.rollback()
                        return "skip_epoch_changed", _row_to_background_task(row), cur_epoch, cur_until

                    latest_cp = _parse_json_dict(row["checkpoint_json"])
                    worker_sid = str(row["worker_session_id"] or "").strip()

                    # 1) Legacy task with no isolated worker session or checkpoint -> park as interrupted
                    if not worker_sid and not latest_cp:
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET status = 'interrupted',
                                current_step = ?,
                                exec_owner_id = '',
                                exec_lease_until = 0
                            WHERE task_id = ?
                            """,
                            ("旧版任务无检查点，等待手动重试", task_id),
                        )
                        conn.commit()
                        updated = conn.execute(
                            "SELECT * FROM background_tasks WHERE task_id = ?",
                            (task_id,),
                        ).fetchone()
                        return (
                            "parked_legacy",
                            _row_to_background_task(updated) if updated else None,
                            cur_epoch,
                            0.0,
                        )

                    # 2) Already waiting for user approval or input -> keep parked, refresh heartbeat
                    if cur_status in waiting_statuses:
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET current_step = ?,
                                last_heartbeat_at = ?,
                                exec_owner_id = '',
                                exec_lease_until = 0
                            WHERE task_id = ?
                            """,
                            ("重启后等待主人确认，未自动重放", ts, task_id),
                        )
                        conn.commit()
                        updated = conn.execute(
                            "SELECT * FROM background_tasks WHERE task_id = ?",
                            (task_id,),
                        ).fetchone()
                        return (
                            "parked_waiting",
                            _row_to_background_task(updated) if updated else None,
                            cur_epoch,
                            0.0,
                        )

                    if cur_status not in resumable_statuses:
                        conn.rollback()
                        return "skip_terminal", _row_to_background_task(row), cur_epoch, cur_until

                    # 3) Side-effect risk check against LATEST DB checkpoint AND unresolved turn_side_effects
                    has_unresolved_se = False
                    origin_tid = str(latest_cp.get("origin_turn_id") or "").strip()
                    turn_keys = [k for k in (task_id, origin_tid) if k]
                    if turn_keys:
                        try:
                            placeholders = ",".join("?" for _ in turn_keys)
                            se_row = conn.execute(
                                f"SELECT 1 FROM turn_side_effects "
                                f"WHERE turn_id IN ({placeholders}) "
                                f"  AND status IN ('prepared', 'uncertain') LIMIT 1",
                                tuple(turn_keys),
                            ).fetchone()
                            if se_row is not None:
                                has_unresolved_se = True
                        except sqlite3.OperationalError:
                            pass

                    appr = (
                        latest_cp.get("approval_resolution")
                        if isinstance(latest_cp.get("approval_resolution"), dict)
                        else {}
                    )
                    has_unconsumed_approval = (
                        str(appr.get("decision") or "") == "approved"
                        and appr.get("consumed") is False
                    )
                    has_cp_side_effect = bool(latest_cp.get("has_side_effect"))
                    must_park_side_effect = has_unresolved_se or (
                        has_cp_side_effect and not has_unconsumed_approval
                    )
                    if must_park_side_effect:
                        prev_pending = (
                            latest_cp.get("pending_approval")
                            if isinstance(latest_cp.get("pending_approval"), dict)
                            else {}
                        )
                        prev_recovery = (
                            latest_cp.get("recovery_approval")
                            if isinstance(latest_cp.get("recovery_approval"), dict)
                            else {}
                        )
                        prev_res = (
                            latest_cp.get("approval_resolution")
                            if isinstance(latest_cp.get("approval_resolution"), dict)
                            else {}
                        )
                        prev_id = str(
                            prev_pending.get("approval_id")
                            or prev_recovery.get("approval_id")
                            or ""
                        ).strip()
                        prev_seq = int(latest_cp.get("approval_round_seq") or 0)
                        if prev_seq <= 0 and (prev_pending or prev_recovery or prev_res):
                            prev_seq = 1
                        next_seq = prev_seq + 1
                        replaced_ids = [
                            str(x)
                            for x in (latest_cp.get("replaced_approval_ids") or [])
                            if str(x)
                        ]
                        was_replaced = bool(latest_cp.get("approval_replaced"))
                        if prev_pending or prev_recovery:
                            was_replaced = True
                            if prev_id and prev_id not in replaced_ids:
                                replaced_ids.append(prev_id)
                        park_cp = dict(latest_cp)
                        park_cp.pop("pending_approval", None)
                        park_cp["approval_round_seq"] = next_seq
                        park_cp["approval_replaced"] = was_replaced
                        if replaced_ids:
                            park_cp["replaced_approval_ids"] = replaced_ids[-20:]
                        park_cp["recovery_approval"] = {
                            "approval_id": f"apv_{uuid.uuid4().hex[:12]}",
                            "round_seq": next_seq,
                            "reason": (
                                "pending_side_effect_receipt"
                                if has_unresolved_se
                                else "checkpoint_has_side_effect"
                            ),
                            "created_at": ts,
                        }
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET status = 'waiting_approval',
                                current_step = ?,
                                checkpoint_json = ?,
                                exec_owner_id = '',
                                exec_lease_until = 0
                            WHERE task_id = ?
                            """,
                            (
                                "上次中断发生在写操作，是否继续重试？",
                                json.dumps(park_cp, ensure_ascii=False),
                                task_id,
                            ),
                        )
                        conn.commit()
                        updated = conn.execute(
                            "SELECT * FROM background_tasks WHERE task_id = ?",
                            (task_id,),
                        ).fetchone()
                        return (
                            "parked_side_effect",
                            _row_to_background_task(updated) if updated else None,
                            cur_epoch,
                            0.0,
                        )

                    # 4) Safe to auto-resume -> atomically claim lease & transition to queued!
                    # If resuming via a single-use recovery approval, consume it atomically
                    # WITHOUT clearing has_side_effect so any subsequent crash parks safely again.
                    new_epoch = cur_epoch + 1
                    new_until = ts + lease_ttl
                    if has_unconsumed_approval:
                        consumed_cp = dict(latest_cp)
                        consumed_appr = dict(appr)
                        consumed_appr["consumed"] = True
                        consumed_appr["consumed_at"] = ts
                        consumed_appr["consumed_by"] = clean_owner
                        consumed_cp["approval_resolution"] = consumed_appr
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET status = 'queued',
                                current_step = ?,
                                checkpoint_json = ?,
                                exec_owner_id = ?,
                                exec_lease_until = ?,
                                exec_epoch = ?,
                                last_heartbeat_at = ?
                            WHERE task_id = ?
                            """,
                            (
                                recover_step,
                                json.dumps(consumed_cp, ensure_ascii=False),
                                clean_owner,
                                new_until,
                                new_epoch,
                                ts,
                                task_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET status = 'queued',
                                current_step = ?,
                                exec_owner_id = ?,
                                exec_lease_until = ?,
                                exec_epoch = ?,
                                last_heartbeat_at = ?
                            WHERE task_id = ?
                            """,
                            (recover_step, clean_owner, new_until, new_epoch, ts, task_id),
                        )
                    conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    return (
                        "claimed_resume",
                        _row_to_background_task(updated) if updated else None,
                        new_epoch,
                        new_until,
                    )
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return "skip_epoch_changed", None, 0, 0.0

    async def claim_background_task_execution(
        self,
        task_id: str,
        *,
        owner_id: str,
        lease_seconds: float = 90.0,
        now: Optional[float] = None,
        consume_approval_resolution: bool = False,
    ) -> Tuple[bool, Optional[BackgroundTaskRecord], int]:
        """Atomically claim exclusive execution-instance ownership for a background task.

        Uses ``BEGIN IMMEDIATE`` across SQLite connections/processes so dual runners
        or concurrent recovery attempts never execute the same task twice.
        Returns ``(acquired, record, exec_epoch)``.
        """
        clean_owner = str(owner_id or "").strip()
        if not clean_owner:
            raise ValueError("owner_id is required to claim background task execution")
        non_claimable = (
            "completed",
            "failed",
            "cancelled",
            "waiting_approval",
            "waiting_input",
            "interrupted",
        )
        lease_ttl = max(1.0, float(lease_seconds))
        for attempt in range(8):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    ts = float(now if now is not None else time.time())
                    row = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    if row is None:
                        conn.rollback()
                        return False, None, 0
                    cur_status = str(row["status"] or "")
                    cur_owner = str(row["exec_owner_id"] or "").strip()
                    cur_until = float(row["exec_lease_until"] or 0.0)
                    cur_epoch = int(row["exec_epoch"] or 0)
                    if cur_status in non_claimable:
                        conn.rollback()
                        return False, _row_to_background_task(row), cur_epoch
                    if cur_owner and cur_until > ts:
                        conn.rollback()
                        return False, _row_to_background_task(row), cur_epoch
                    new_epoch = cur_epoch + 1
                    new_until = ts + lease_ttl
                    if consume_approval_resolution:
                        cp = _parse_json_dict(row["checkpoint_json"])
                        appr = cp.get("approval_resolution")
                        if (
                            isinstance(appr, dict)
                            and str(appr.get("decision") or "") == "approved"
                            and appr.get("consumed") is False
                        ):
                            appr = dict(appr)
                            appr["consumed"] = True
                            appr["consumed_at"] = ts
                            appr["consumed_by"] = clean_owner
                            cp["approval_resolution"] = appr
                            conn.execute(
                                """
                                UPDATE background_tasks
                                SET exec_owner_id = ?, exec_lease_until = ?, exec_epoch = ?,
                                    last_heartbeat_at = ?, checkpoint_json = ?
                                WHERE task_id = ?
                                """,
                                (
                                    clean_owner,
                                    new_until,
                                    new_epoch,
                                    ts,
                                    json.dumps(cp, ensure_ascii=False),
                                    task_id,
                                ),
                            )
                        else:
                            conn.execute(
                                """
                                UPDATE background_tasks
                                SET exec_owner_id = ?, exec_lease_until = ?, exec_epoch = ?,
                                    last_heartbeat_at = ?
                                WHERE task_id = ?
                                """,
                                (clean_owner, new_until, new_epoch, ts, task_id),
                            )
                    else:
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET exec_owner_id = ?, exec_lease_until = ?, exec_epoch = ?,
                                last_heartbeat_at = ?
                            WHERE task_id = ?
                            """,
                            (clean_owner, new_until, new_epoch, ts, task_id),
                        )
                    conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    return (
                        True,
                        _row_to_background_task(updated) if updated else None,
                        new_epoch,
                    )
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return False, None, 0

    async def resolve_background_task_approval_atomically(
        self,
        task_id: str,
        *,
        approved: bool,
        actor: str = "user",
        expected_approval_id: Optional[str] = None,
        expire_only: bool = False,
        now: Optional[float] = None,
    ) -> Tuple[str, Optional[BackgroundTaskRecord], str]:
        """Atomically resolve a ``waiting_approval`` task inside ONE SQLite ``BEGIN IMMEDIATE`` transaction.

        Enforces single-resolution semantics across concurrent connections/runners (R7 P0-1):
        - Rejects missing tasks (``"not_found"``), non-waiting/terminal tasks (``"not_waiting"``),
          and stale approval rounds (``"approval_id_mismatch"``) without overwriting state.
        - Rejects non-boolean ``approved`` values defensively.
        - Transitions expired or rejected approvals atomically to ``cancelled`` (clearing leases).
        - Transitions approved tasks atomically to ``running`` with a single-use unconsumed
          ``approval_resolution`` record (without clearing ``has_side_effect`` or side-effect ledgers).
        Returns ``(outcome, record, trigger_id)``.
        """
        if not isinstance(approved, bool):
            return "invalid_approved", None, ""
        clean_expected: Optional[str] = None
        if expected_approval_id is not None:
            if not isinstance(expected_approval_id, str) or not expected_approval_id.strip():
                return "invalid_approval_id", None, ""
            clean_expected = expected_approval_id.strip()
        for attempt in range(8):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    current = float(now if now is not None else time.time())
                    row = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    if row is None:
                        conn.rollback()
                        return "not_found", None, ""
                    cur_status = str(row["status"] or "")
                    if cur_status != "waiting_approval":
                        conn.rollback()
                        return "not_waiting", _row_to_background_task(row), ""

                    cp = _parse_json_dict(row["checkpoint_json"])
                    pending = (
                        cp.get("pending_approval")
                        if isinstance(cp.get("pending_approval"), dict)
                        else {}
                    )
                    recovery_park = (
                        cp.get("recovery_approval")
                        if isinstance(cp.get("recovery_approval"), dict)
                        else {}
                    )
                    current_approval_id = str(
                        pending.get("approval_id")
                        or recovery_park.get("approval_id")
                        or ""
                    ).strip()
                    round_seq = max(
                        int(cp.get("approval_round_seq") or 0),
                        int(pending.get("round_seq") or 0),
                        int(recovery_park.get("round_seq") or 0),
                    )
                    replaced_ids = (
                        cp.get("replaced_approval_ids")
                        if isinstance(cp.get("replaced_approval_ids"), list)
                        else []
                    )
                    has_multi_round_ambiguity = (
                        round_seq > 1
                        or bool(cp.get("approval_replaced"))
                        or bool(replaced_ids)
                        or bool(cp.get("approval_resolution"))
                    )
                    if clean_expected is not None:
                        if not current_approval_id or clean_expected != current_approval_id:
                            conn.rollback()
                            return "approval_id_mismatch", _row_to_background_task(row), ""
                    elif not expire_only and has_multi_round_ambiguity:
                        conn.rollback()
                        return "approval_id_required", _row_to_background_task(row), ""

                    expires_at = float(pending.get("expires_at") or 0.0)
                    prov = (
                        cp.get("trigger_provenance")
                        if isinstance(cp.get("trigger_provenance"), dict)
                        else {}
                    )
                    trigger_id = str(prov.get("trigger_id") or "")

                    if expires_at > 0 and current > expires_at:
                        cp.pop("pending_approval", None)
                        cp.pop("recovery_approval", None)
                        cp["approval_resolution"] = {
                            "decision": "expired",
                            "approval_id": current_approval_id,
                            "resolved_at": current,
                            "actor": "system",
                        }
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET status = 'cancelled',
                                current_step = ?,
                                checkpoint_json = ?,
                                finished_at = ?,
                                exec_owner_id = '',
                                exec_lease_until = 0
                            WHERE task_id = ?
                            """,
                            (
                                "审批已超时失效（approval_expired），未执行高危操作",
                                json.dumps(cp, ensure_ascii=False),
                                current,
                                task_id,
                            ),
                        )
                        conn.commit()
                        updated = conn.execute(
                            "SELECT * FROM background_tasks WHERE task_id = ?",
                            (task_id,),
                        ).fetchone()
                        return (
                            "expired",
                            _row_to_background_task(updated) if updated else None,
                            trigger_id,
                        )

                    if expire_only:
                        conn.rollback()
                        return "not_expired", _row_to_background_task(row), trigger_id

                    cp.pop("pending_approval", None)
                    cp.pop("recovery_approval", None)
                    if not approved:
                        cp["approval_resolution"] = {
                            "decision": "rejected",
                            "approval_id": current_approval_id,
                            "resolved_at": current,
                            "actor": actor,
                        }
                        conn.execute(
                            """
                            UPDATE background_tasks
                            SET status = 'cancelled',
                                current_step = ?,
                                checkpoint_json = ?,
                                finished_at = ?,
                                exec_owner_id = '',
                                exec_lease_until = 0
                            WHERE task_id = ?
                            """,
                            (
                                "用户已拒绝高危操作，任务已中止（不会重试）",
                                json.dumps(cp, ensure_ascii=False),
                                current,
                                task_id,
                            ),
                        )
                        conn.commit()
                        updated = conn.execute(
                            "SELECT * FROM background_tasks WHERE task_id = ?",
                            (task_id,),
                        ).fetchone()
                        return (
                            "rejected",
                            _row_to_background_task(updated) if updated else None,
                            trigger_id,
                        )

                    cp["approval_resolution"] = {
                        "decision": "approved",
                        "resolution_id": f"apr_{uuid.uuid4().hex[:12]}",
                        "approval_id": current_approval_id,
                        "resolved_at": current,
                        "actor": actor,
                        "consumed": False,
                    }
                    conn.execute(
                        """
                        UPDATE background_tasks
                        SET status = 'running',
                            current_step = ?,
                            checkpoint_json = ?,
                            last_heartbeat_at = ?
                        WHERE task_id = ?
                        """,
                        (
                            "审批已通过，继续执行…",
                            json.dumps(cp, ensure_ascii=False),
                            current,
                            task_id,
                        ),
                    )
                    conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                    return (
                        "approved",
                        _row_to_background_task(updated) if updated else None,
                        trigger_id,
                    )
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 7:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return "not_waiting", None, ""

    async def renew_background_task_lease(
        self,
        task_id: str,
        *,
        owner_id: str,
        exec_epoch: int,
        lease_seconds: float = 90.0,
        now: Optional[float] = None,
    ) -> bool:
        """Extend an active execution lease only if ``(owner_id, exec_epoch)`` still matches."""
        clean_owner = str(owner_id or "").strip()
        if not clean_owner or int(exec_epoch) <= 0:
            return False
        lease_ttl = max(1.0, float(lease_seconds))
        for attempt in range(6):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 5:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    ts = float(now if now is not None else time.time())
                    cur = conn.execute(
                        """
                        UPDATE background_tasks
                        SET exec_lease_until = ?, last_heartbeat_at = ?
                        WHERE task_id = ?
                          AND exec_owner_id = ?
                          AND exec_epoch = ?
                          AND status NOT IN ('completed', 'failed', 'cancelled')
                        """,
                        (ts + lease_ttl, ts, task_id, clean_owner, int(exec_epoch)),
                    )
                    conn.commit()
                    return cur.rowcount == 1
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 5:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return False

    async def release_background_task_lease(
        self,
        task_id: str,
        *,
        owner_id: str,
        exec_epoch: Optional[int] = None,
    ) -> bool:
        """Release an execution lease owned by ``(owner_id, exec_epoch)``."""
        clean_owner = str(owner_id or "").strip()
        if not clean_owner:
            return False
        for attempt in range(6):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 5:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    if exec_epoch is not None:
                        cur = conn.execute(
                            """
                            UPDATE background_tasks
                            SET exec_owner_id = '', exec_lease_until = 0
                            WHERE task_id = ? AND exec_owner_id = ? AND exec_epoch = ?
                            """,
                            (task_id, clean_owner, int(exec_epoch)),
                        )
                    else:
                        cur = conn.execute(
                            """
                            UPDATE background_tasks
                            SET exec_owner_id = '', exec_lease_until = 0
                            WHERE task_id = ? AND exec_owner_id = ?
                            """,
                            (task_id, clean_owner),
                        )
                    conn.commit()
                    return cur.rowcount == 1
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 5:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return False

    async def release_runner_execution_leases(self, runner_prefix: str) -> int:
        """Release all execution leases belonging to a cleanly shutting-down runner instance."""
        clean_prefix = str(runner_prefix or "").strip()
        if not clean_prefix:
            return 0
        for attempt in range(5):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 4:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    cur = conn.execute(
                        """
                        UPDATE background_tasks
                        SET exec_owner_id = '', exec_lease_until = 0
                        WHERE exec_owner_id = ? OR exec_owner_id LIKE ?
                        """,
                        (clean_prefix, f"{clean_prefix}:%"),
                    )
                    conn.commit()
                    return int(cur.rowcount or 0)
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 4:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return 0

    async def update_background_task(
        self,
        task_id: str,
        *,
        status: Optional[BackgroundTaskStatus] = None,
        progress_pct: Optional[int] = None,
        current_step: Optional[str] = None,
        result_summary: Optional[str] = None,
        artifact_path: Optional[str] = None,
        bundle_path: Optional[str] = None,
        result_files: Optional[List[str]] = None,
        error_message: Optional[str] = None,
        slot_used: Optional[str] = None,
        worker_session_id: Optional[str] = None,
        origin: Optional[str] = None,
        mandate: Optional[Dict[str, Any]] = None,
        checkpoint: Optional[Dict[str, Any]] = None,
        result_refs: Optional[List[str]] = None,
        watchdog_state: Optional[Dict[str, Any]] = None,
        last_heartbeat_at: Optional[float] = None,
        started_at: Optional[float] = None,
        finished_at: Optional[float] = None,
        expected_exec_owner_id: Optional[str] = None,
        expected_exec_epoch: Optional[int] = None,
    ) -> Optional[BackgroundTaskRecord]:
        fenced = expected_exec_owner_id is not None or expected_exec_epoch is not None
        for attempt in range(6 if fenced else 1):
            async with self._lock:
                conn = self._ensure_conn()
                if fenced:
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                    except sqlite3.OperationalError:
                        if attempt < 5:
                            await asyncio.sleep(0.015 * (attempt + 1))
                            continue
                        raise
                try:
                    row = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?", (task_id,)
                    ).fetchone()
                    if row is None:
                        if fenced:
                            conn.rollback()
                        return None
                    if expected_exec_owner_id is not None or expected_exec_epoch is not None:
                        cur_status = str(row["status"] or "")
                        if cur_status in ("completed", "failed", "cancelled"):
                            conn.rollback()
                            return None
                        if expected_exec_owner_id is not None:
                            if str(row["exec_owner_id"] or "") != str(expected_exec_owner_id):
                                conn.rollback()
                                return None
                        if expected_exec_epoch is not None:
                            if int(row["exec_epoch"] or 0) != int(expected_exec_epoch):
                                conn.rollback()
                                return None
                        if float(row["exec_lease_until"] or 0.0) <= time.time():
                            conn.rollback()
                            return None
                    new_status = status if status is not None else row["status"]
                    new_progress = (
                        max(0, min(100, int(progress_pct)))
                        if progress_pct is not None
                        else int(row["progress_pct"])
                    )
                    new_step = current_step if current_step is not None else row["current_step"]
                    new_summary = (
                        result_summary if result_summary is not None else row["result_summary"]
                    )
                    new_artifact = (
                        artifact_path if artifact_path is not None else row["artifact_path"]
                    )
                    new_bundle = bundle_path if bundle_path is not None else row["bundle_path"]
                    new_result_files = (
                        json.dumps(result_files, ensure_ascii=False)
                        if result_files is not None
                        else row["result_files_json"]
                    )
                    new_error = error_message if error_message is not None else row["error_message"]
                    new_slot = slot_used if slot_used is not None else row["slot_used"]
                    new_worker = worker_session_id if worker_session_id is not None else row["worker_session_id"]
                    new_origin = origin if origin is not None else row["origin"]
                    new_mandate = json.dumps(mandate, ensure_ascii=False) if mandate is not None else row["mandate_json"]
                    new_checkpoint = json.dumps(checkpoint, ensure_ascii=False) if checkpoint is not None else row["checkpoint_json"]
                    new_refs = json.dumps(result_refs, ensure_ascii=False) if result_refs is not None else row["result_refs_json"]
                    new_watchdog = json.dumps(watchdog_state, ensure_ascii=False) if watchdog_state is not None else row["watchdog_state_json"]
                    new_heartbeat = last_heartbeat_at if last_heartbeat_at is not None else row["last_heartbeat_at"]
                    new_started = started_at if started_at is not None else row["started_at"]
                    new_finished = finished_at if finished_at is not None else row["finished_at"]
                    clear_lease = new_status in ("completed", "failed", "cancelled")
                    new_exec_owner = "" if clear_lease else row["exec_owner_id"]
                    new_exec_until = 0.0 if clear_lease else row["exec_lease_until"]
                    conn.execute(
                        """
                        UPDATE background_tasks
                        SET status = ?, progress_pct = ?, current_step = ?, result_summary = ?,
                            artifact_path = ?, bundle_path = ?, result_files_json = ?,
                            error_message = ?, slot_used = ?,
                            worker_session_id = ?, origin = ?, mandate_json = ?,
                            checkpoint_json = ?, result_refs_json = ?, watchdog_state_json = ?,
                            last_heartbeat_at = ?, started_at = ?, finished_at = ?,
                            exec_owner_id = ?, exec_lease_until = ?
                        WHERE task_id = ?
                        """,
                        (
                            new_status,
                            new_progress,
                            new_step,
                            new_summary,
                            new_artifact,
                            new_bundle,
                            new_result_files,
                            new_error,
                            new_slot,
                            new_worker,
                            new_origin,
                            new_mandate,
                            new_checkpoint,
                            new_refs,
                            new_watchdog,
                            new_heartbeat,
                            new_started,
                            new_finished,
                            new_exec_owner,
                            new_exec_until,
                            task_id,
                        ),
                    )
                    conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM background_tasks WHERE task_id = ?", (task_id,)
                    ).fetchone()
                    return _row_to_background_task(updated) if updated else None
                except sqlite3.OperationalError:
                    if fenced:
                        conn.rollback()
                        if attempt < 5:
                            await asyncio.sleep(0.015 * (attempt + 1))
                            continue
                    raise
                except Exception:
                    if fenced:
                        conn.rollback()
                    raise
        return None

    async def add_task_inbox(
        self, task_id: str, *, sender: str, content: str
    ) -> TaskInboxRecord:
        async with self._lock:
            conn = self._ensure_conn()
            now = time.time()
            cur = conn.execute(
                "INSERT INTO task_inbox(task_id, sender, content, created_at) VALUES (?, ?, ?, ?)",
                (task_id, sender, content, now),
            )
            conn.commit()
            return TaskInboxRecord(
                id=int(cur.lastrowid), task_id=task_id, sender=sender,
                content=content, created_at=now,
            )

    async def consume_task_inbox(self, task_id: str) -> List[TaskInboxRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                "SELECT * FROM task_inbox WHERE task_id = ? AND consumed_at IS NULL ORDER BY id ASC",
                (task_id,),
            ).fetchall()
            if not rows:
                return []
            now = time.time()
            conn.executemany(
                "UPDATE task_inbox SET consumed_at = ? WHERE id = ?",
                [(now, int(row["id"])) for row in rows],
            )
            conn.commit()
            return [
                TaskInboxRecord(
                    id=int(row["id"]), task_id=str(row["task_id"]),
                    sender=str(row["sender"]), content=str(row["content"]),
                    created_at=float(row["created_at"]), consumed_at=now,
                )
                for row in rows
            ]

    async def acquire_resource_lock(
        self,
        resource_key: str,
        task_id: str,
        *,
        mode: str = "exclusive",
        lease_seconds: float = 120.0,
    ) -> bool:
        async with self._lock:
            conn = self._ensure_conn()
            now = time.time()
            conn.execute("DELETE FROM resource_locks WHERE lease_expires_at <= ?", (now,))
            rows = conn.execute(
                "SELECT * FROM resource_locks WHERE resource_key = ?", (resource_key,)
            ).fetchall()
            for row in rows:
                if str(row["task_id"]) == task_id:
                    continue
                if mode == "exclusive" or str(row["mode"]) == "exclusive":
                    conn.commit()
                    return False
            conn.execute(
                """INSERT OR REPLACE INTO resource_locks
                   (resource_key, task_id, mode, acquired_at, lease_expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (resource_key, task_id, mode, now, now + max(15.0, lease_seconds)),
            )
            conn.commit()
            return True

    async def renew_resource_lock(
        self, resource_key: str, task_id: str, *, lease_seconds: float = 120.0
    ) -> bool:
        async with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute(
                "UPDATE resource_locks SET lease_expires_at = ? WHERE resource_key = ? AND task_id = ?",
                (time.time() + max(15.0, lease_seconds), resource_key, task_id),
            )
            conn.commit()
            return bool(cur.rowcount)

    async def release_resource_lock(self, resource_key: str, task_id: str) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                "DELETE FROM resource_locks WHERE resource_key = ? AND task_id = ?",
                (resource_key, task_id),
            )
            conn.commit()

    async def cleanup_expired_resource_locks(self) -> int:
        async with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute("DELETE FROM resource_locks WHERE lease_expires_at <= ?", (time.time(),))
            conn.commit()
            return int(cur.rowcount or 0)

    async def list_resource_locks(self, task_id: str = "") -> List[ResourceLockRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM resource_locks WHERE task_id = ? ORDER BY resource_key",
                    (task_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM resource_locks ORDER BY resource_key").fetchall()
            return [
                ResourceLockRecord(
                    resource_key=str(r["resource_key"]), task_id=str(r["task_id"]),
                    mode=str(r["mode"]), acquired_at=float(r["acquired_at"]),
                    lease_expires_at=float(r["lease_expires_at"]),
                )
                for r in rows
            ]

    async def mark_unfinished_background_tasks_interrupted(
        self,
        *,
        reason: str = "服务重启，任务已中断",
        now: Optional[float] = None,
    ) -> int:
        """Atomically mark unowned or expired-lease unfinished tasks as interrupted.

        Preserves tasks currently held by another live execution instance
        (``exec_owner_id != '' AND exec_lease_until > now``) and all terminal tasks.
        """
        for attempt in range(6):
            async with self._lock:
                conn = self._ensure_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    if attempt < 5:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                try:
                    ts = float(now if now is not None else time.time())
                    cur = conn.execute(
                        """
                        UPDATE background_tasks
                        SET status = 'interrupted',
                            error_message = CASE WHEN error_message = '' THEN ? ELSE error_message END,
                            finished_at = COALESCE(finished_at, ?),
                            exec_owner_id = '',
                            exec_lease_until = 0
                        WHERE status IN ('queued', 'planning', 'running', 'waiting_approval', 'waiting_input', 'verifying')
                          AND (exec_owner_id = '' OR exec_lease_until <= ?)
                        """,
                        (reason, ts, ts),
                    )
                    conn.commit()
                    return int(cur.rowcount or 0)
                except sqlite3.OperationalError:
                    conn.rollback()
                    if attempt < 5:
                        await asyncio.sleep(0.015 * (attempt + 1))
                        continue
                    raise
                except Exception:
                    conn.rollback()
                    raise
        return 0

    # --- Lossless JSONL Snapshot Export / Import ---

    async def list_referenced_media_paths(self) -> set[str]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                "SELECT media_json FROM messages UNION ALL SELECT media_json FROM messages_archive"
            ).fetchall()
        paths: set[str] = set()
        for row in rows:
            try:
                items = json.loads(str(row["media_json"] or "[]"))
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("local_path") or "").strip()
                if path:
                    paths.add(path)
        return paths

