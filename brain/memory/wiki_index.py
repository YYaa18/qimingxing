from __future__ import annotations

import time
from typing import Any, Dict, List, Sequence, Tuple

from brain.memory.models import tokenize_for_fts


class WikiIndexMixin:
    """SQLite-side index for the Markdown wiki.

    Markdown remains the source of truth; these rows are disposable indexes
    rebuilt by `WikiStore.reindex()`.
    """

    async def upsert_wiki_page(
        self, path: str, title: str, text: str
    ) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            self._sync_fts_entry(
                conn, str(path), "wiki", f"{title} {text}"
            )
            conn.commit()

    async def delete_wiki_page(self, path: str) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            self._sync_fts_entry(conn, str(path), "wiki", None)
            conn.execute(
                "DELETE FROM wiki_links WHERE src_path = ? OR dst_path = ?",
                (str(path), str(path)),
            )
            conn.commit()

    async def replace_wiki_links(
        self,
        src_path: str,
        links: Sequence[Tuple[str, str, float]],
    ) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                "DELETE FROM wiki_links WHERE src_path = ?", (str(src_path),)
            )
            now = time.time()
            for dst, relation, weight in links:
                dst_text = str(dst).strip()
                relation_text = str(relation).strip() or "mentions"
                if not dst_text:
                    continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO wiki_links
                    (src_path, dst_path, relation, weight, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        str(src_path),
                        dst_text,
                        relation_text,
                        float(weight or 1.0),
                        now,
                    ),
                )
            conn.commit()

    async def wiki_links_for(
        self,
        path: str,
        *,
        direction: str = "both",
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        async with self._lock:
            conn = self._ensure_conn()
            rows: List[Any] = []
            if direction in ("out", "both"):
                rows.extend(
                    conn.execute(
                        "SELECT * FROM wiki_links WHERE src_path = ? "
                        "ORDER BY updated_at DESC LIMIT ?",
                        (str(path), limit),
                    ).fetchall()
                )
            if direction in ("in", "both"):
                rows.extend(
                    conn.execute(
                        "SELECT * FROM wiki_links WHERE dst_path = ? "
                        "ORDER BY updated_at DESC LIMIT ?",
                        (str(path), limit),
                    ).fetchall()
                )
            seen = set()
            out: List[Dict[str, Any]] = []
            for row in rows:
                key = (
                    str(row["src_path"]),
                    str(row["dst_path"]),
                    str(row["relation"]),
                )
                if key in seen:
                    continue
                seen.add(key)
                out.append(
                    {
                        "src_path": str(row["src_path"]),
                        "dst_path": str(row["dst_path"]),
                        "relation": str(row["relation"]),
                        "weight": float(row["weight"] or 1.0),
                    }
                )
            return out[:limit]

    async def search_wiki(
        self, query_expr: str, *, limit: int = 20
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
                    WHERE memory_fts MATCH ? AND item_type = 'wiki'
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (query_expr, max(1, limit)),
                ).fetchall()
            except Exception:
                return []
            return [
                (str(row["item_id"]), max(0.0, -float(row["rank"])))
                for row in rows
            ]

    async def clear_wiki_index(self) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                "DELETE FROM memory_fts WHERE item_type = 'wiki'"
            )
            # Smart Table links share wiki_links; a wiki reindex must not wipe them.
            conn.execute("DELETE FROM wiki_links WHERE relation != 'sheet_wikilink'")
            conn.commit()


def wiki_terms(text: str) -> str:
    return tokenize_for_fts(text)
