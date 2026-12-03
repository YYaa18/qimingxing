from __future__ import annotations

import time
from typing import Any, Dict, List, Sequence, Tuple


class SheetIndexMixin:
    """Disposable FTS/link index for Smart Table documents."""

    async def upsert_sheet_index(self, path: str, title: str, text: str) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            self._sync_fts_entry(
                conn,
                str(path),
                "sheet",
                f"{title} {text}",
            )
            conn.commit()

    async def delete_sheet_index(self, path: str) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            self._sync_fts_entry(conn, str(path), "sheet", None)
            conn.execute(
                "DELETE FROM wiki_links WHERE src_path = ? AND relation = 'sheet_wikilink'",
                (str(path),),
            )
            conn.commit()

    async def replace_sheet_links(
        self,
        src_path: str,
        links: Sequence[Tuple[str, str, float]],
    ) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                "DELETE FROM wiki_links WHERE src_path = ? AND relation = 'sheet_wikilink'",
                (str(src_path),),
            )
            now = time.time()
            for dst, relation, weight in links:
                dst_text = str(dst).strip()
                if not dst_text:
                    continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO wiki_links
                    (src_path, dst_path, relation, weight, updated_at)
                    VALUES (?, ?, 'sheet_wikilink', ?, ?)
                    """,
                    (
                        str(src_path),
                        dst_text,
                        float(weight or 1.0),
                        now,
                    ),
                )
            conn.commit()

    async def search_sheets(
        self,
        query_expr: str,
        *,
        limit: int = 20,
    ) -> List[Tuple[str, float]]:
        if not query_expr or not query_expr.strip():
            return []
        async with self._lock:
            conn = self._ensure_conn()
            try:
                rows = conn.execute(
                    """
                    SELECT item_id, bm25(memory_fts) AS rank
                    FROM memory_fts
                    WHERE memory_fts MATCH ? AND item_type = 'sheet'
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (query_expr, max(1, min(100, int(limit)))),
                ).fetchall()
            except Exception:
                return []
            return [
                (str(row["item_id"]), max(0.0, -float(row["rank"])))
                for row in rows
            ]

    async def sheet_links_for(
        self,
        path: str,
        *,
        direction: str = "both",
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        async with self._lock:
            conn = self._ensure_conn()
            clauses = []
            params: List[Any] = []
            if direction in ("out", "both"):
                clauses.append("src_path = ?")
                params.append(str(path))
            if direction in ("in", "both"):
                clauses.append("dst_path = ?")
                params.append(str(path))
            if not clauses:
                return []
            rows = conn.execute(
                f"""
                SELECT src_path, dst_path, relation, weight, updated_at
                FROM wiki_links
                WHERE relation = 'sheet_wikilink' AND ({" OR ".join(clauses)})
                LIMIT ?
                """,
                (*params, max(1, min(200, int(limit)))),
            ).fetchall()
        return [
            {
                "src_path": str(row["src_path"]),
                "dst_path": str(row["dst_path"]),
                "relation": str(row["relation"]),
                "weight": float(row["weight"]),
                "updated_at": float(row["updated_at"]),
            }
            for row in rows
        ]
