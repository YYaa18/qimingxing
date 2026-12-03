from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional


class SheetProposalMixin:
    """Disposable SQLite store for Smart Table diff proposals."""

    async def create_sheet_proposal(
        self,
        *,
        proposal_id: str,
        sheet_path: str,
        base_revision: str,
        ops: List[Dict[str, Any]],
        summary: str = "",
        ttl_sec: float = 86_400.0,
    ) -> Dict[str, Any]:
        created_at = time.time()
        expires_at = created_at + max(60.0, float(ttl_sec))
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                "DELETE FROM sheet_proposals WHERE status = 'pending' AND expires_at < ?",
                (created_at,),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO sheet_proposals
                (proposal_id, sheet_path, base_revision, ops_json, summary, created_at, expires_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    str(proposal_id),
                    str(sheet_path),
                    str(base_revision),
                    json.dumps(ops, ensure_ascii=False),
                    str(summary or ""),
                    created_at,
                    expires_at,
                ),
            )
            conn.commit()
        return {
            "proposal_id": str(proposal_id),
            "sheet_path": str(sheet_path),
            "base_revision": str(base_revision),
            "ops": ops,
            "summary": str(summary or ""),
            "created_at": created_at,
            "expires_at": expires_at,
            "status": "pending",
        }

    async def list_sheet_proposals(
        self,
        sheet_path: str,
        *,
        limit: int = 50,
        include_expired: bool = False,
    ) -> List[Dict[str, Any]]:
        now = time.time()
        async with self._lock:
            conn = self._ensure_conn()
            if include_expired:
                rows = conn.execute(
                    """
                    SELECT proposal_id, sheet_path, base_revision, ops_json, summary,
                           created_at, expires_at, status
                    FROM sheet_proposals
                    WHERE sheet_path = ? AND status = 'pending'
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (str(sheet_path), max(1, min(200, int(limit)))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT proposal_id, sheet_path, base_revision, ops_json, summary,
                           created_at, expires_at, status
                    FROM sheet_proposals
                    WHERE sheet_path = ? AND status = 'pending' AND expires_at >= ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (str(sheet_path), now, max(1, min(200, int(limit)))),
                ).fetchall()
        return [self._sheet_proposal_row(row) for row in rows]

    async def get_sheet_proposal(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                """
                SELECT proposal_id, sheet_path, base_revision, ops_json, summary,
                       created_at, expires_at, status
                FROM sheet_proposals WHERE proposal_id = ?
                """,
                (str(proposal_id),),
            ).fetchone()
        return self._sheet_proposal_row(row) if row is not None else None

    async def finish_sheet_proposal(self, proposal_id: str, status: str) -> bool:
        async with self._lock:
            conn = self._ensure_conn()
            cursor = conn.execute(
                "UPDATE sheet_proposals SET status = ? WHERE proposal_id = ?",
                (str(status), str(proposal_id)),
            )
            conn.commit()
            return cursor.rowcount > 0

    async def expire_sheet_proposals(self) -> int:
        async with self._lock:
            conn = self._ensure_conn()
            cursor = conn.execute(
                "DELETE FROM sheet_proposals WHERE status = 'pending' AND expires_at < ?",
                (time.time(),),
            )
            conn.commit()
            return int(cursor.rowcount or 0)

    @staticmethod
    def _sheet_proposal_row(row: Any) -> Dict[str, Any]:
        try:
            ops = json.loads(row["ops_json"])
        except (TypeError, ValueError, KeyError):
            ops = []
        return {
            "proposal_id": str(row["proposal_id"]),
            "sheet_path": str(row["sheet_path"]),
            "base_revision": str(row["base_revision"]),
            "ops": ops if isinstance(ops, list) else [],
            "summary": str(row["summary"] or ""),
            "created_at": float(row["created_at"]),
            "expires_at": float(row["expires_at"]),
            "status": str(row["status"]),
        }
