from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List, Optional


class WikiOutboxMixin:
    async def enqueue_wiki_organize_event(
        self,
        *,
        event_key: str,
        kind: str,
        ref_id: str,
        session_id: str = "",
        occurred_at: Optional[float] = None,
        run_mode: str = "prod",
    ) -> bool:
        key = str(event_key or "").strip()
        if not key:
            return False
        now = float(time.time())
        async with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO wiki_organize_outbox (
                    event_key, kind, ref_id, session_id, occurred_at, run_mode,
                    status, attempts, next_attempt_at, last_error, batch_id,
                    created_at, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 0, '', '', ?, NULL)
                """,
                (
                    key,
                    str(kind or ""),
                    str(ref_id or ""),
                    str(session_id or ""),
                    float(occurred_at if occurred_at is not None else now),
                    str(run_mode or "prod"),
                    now,
                ),
            )
            conn.commit()
            return bool(cur.rowcount)

    async def recover_wiki_organize_events(self) -> int:
        async with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute(
                """
                UPDATE wiki_organize_outbox
                SET status = 'pending', next_attempt_at = 0, batch_id = ''
                WHERE status = 'processing'
                """
            )
            conn.commit()
            return int(cur.rowcount or 0)

    async def claim_wiki_organize_batch(self, limit: int = 8) -> List[Dict[str, Any]]:
        now = float(time.time())
        batch_id = uuid.uuid4().hex
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT event_key FROM wiki_organize_outbox
                WHERE status IN ('pending', 'error') AND next_attempt_at <= ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (now, max(1, int(limit))),
            ).fetchall()
            keys = [str(row["event_key"]) for row in rows]
            if not keys:
                return []
            placeholders = ",".join("?" for _ in keys)
            conn.execute(
                f"""
                UPDATE wiki_organize_outbox
                SET status = 'processing', batch_id = ?
                WHERE event_key IN ({placeholders})
                """,
                [batch_id, *keys],
            )
            conn.commit()
            result = conn.execute(
                f"""
                SELECT event_key, kind, ref_id, session_id, occurred_at, run_mode,
                       attempts, batch_id, created_at
                FROM wiki_organize_outbox
                WHERE event_key IN ({placeholders})
                ORDER BY created_at ASC
                """,
                keys,
            ).fetchall()
            return [dict(row) for row in result]

    async def complete_wiki_organize_batch(self, event_keys: List[str]) -> None:
        if not event_keys:
            return
        now = float(time.time())
        async with self._lock:
            conn = self._ensure_conn()
            placeholders = ",".join("?" for _ in event_keys)
            conn.execute(
                f"""
                UPDATE wiki_organize_outbox
                SET status = 'done', processed_at = ?, last_error = '', batch_id = ''
                WHERE event_key IN ({placeholders})
                """,
                [now, *event_keys],
            )
            conn.commit()

    async def fail_wiki_organize_batch(
        self,
        event_keys: List[str],
        *,
        error: str,
        max_attempts: int = 3,
    ) -> None:
        if not event_keys:
            return
        now = float(time.time())
        async with self._lock:
            conn = self._ensure_conn()
            placeholders = ",".join("?" for _ in event_keys)
            rows = conn.execute(
                f"""
                SELECT event_key, attempts FROM wiki_organize_outbox
                WHERE event_key IN ({placeholders})
                """,
                event_keys,
            ).fetchall()
            for row in rows:
                attempts = int(row["attempts"] or 0) + 1
                exhausted = attempts >= max(1, int(max_attempts))
                status = "failed" if exhausted else "error"
                delay = min(300.0, 2.0 ** max(0, attempts - 1))
                conn.execute(
                    """
                    UPDATE wiki_organize_outbox
                    SET status = ?, attempts = ?, next_attempt_at = ?,
                        last_error = ?, batch_id = '', processed_at = ?
                    WHERE event_key = ?
                    """,
                    (
                        status,
                        attempts,
                        now + delay,
                        str(error or "")[:1000],
                        now if exhausted else None,
                        str(row["event_key"]),
                    ),
                )
            conn.commit()

    async def wiki_organize_status(self) -> Dict[str, Any]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT status, COUNT(*) AS count FROM wiki_organize_outbox
                GROUP BY status
                """
            ).fetchall()
            counts = {str(row["status"]): int(row["count"]) for row in rows}
            last = conn.execute(
                """
                SELECT event_key, status, last_error, processed_at, attempts
                FROM wiki_organize_outbox
                WHERE last_error != ''
                ORDER BY COALESCE(processed_at, created_at) DESC
                LIMIT 1
                """
            ).fetchone()
            return {
                "pending": counts.get("pending", 0) + counts.get("error", 0) + counts.get("processing", 0),
                "done": counts.get("done", 0),
                "failed": counts.get("failed", 0),
                "last_error": dict(last) if last is not None else None,
            }
