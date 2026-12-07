from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from brain.memory.sqlite_store import (
    SqliteConnection,
    SqliteOperationalError,
    SqliteRow,
    open_sqlite_connection,
)

VEIN_ACCENTS = ("cyan", "blue", "green", "amber", "violet")
VEIN_STATUSES = ("active", "archived")
VEIN_NODE_ROLES = ("branch", "leaf", "synth", "float")
VEIN_NODE_KINDS = ("folder", "sheet", "doc", "chat", "file", "req", "custom")
VEIN_EDGE_TYPES = ("synth_link", "float_link")


class VeinValidationError(ValueError):
    """Raised when a Vein payload fails validation."""


class VeinNotFoundError(KeyError):
    """Raised when a Vein map, node, or edge does not exist."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_veins_db_path(config: Any) -> Path:
    """Resolve `veins.db` inside the configured workspace root so tests stay isolated."""
    wiki_cfg = getattr(config, "wiki", None)
    root_dir = getattr(wiki_cfg, "root_dir", None) if wiki_cfg is not None else None
    if root_dir:
        return Path(str(root_dir)).expanduser() / "veins.db"
    mem_cfg = getattr(config, "memory", None)
    sqlite_path = getattr(mem_cfg, "sqlite_path", None) if mem_cfg is not None else None
    if sqlite_path:
        return Path(str(sqlite_path)).expanduser().parent / "veins.db"
    return Path("data") / "veins.db"


def _normalize_accent(value: Any, default: str = "cyan") -> str:
    accent = str(value or default).strip().lower()
    return accent if accent in VEIN_ACCENTS else default


def _normalize_status(value: Any, default: str = "active") -> str:
    status = str(value or default).strip().lower()
    return status if status in VEIN_STATUSES else default


def _normalize_role(value: Any) -> str:
    role = str(value or "").strip().lower()
    if role not in VEIN_NODE_ROLES:
        raise VeinValidationError(f"Unsupported node_role: {role!r}")
    return role


def _normalize_kind(value: Any, default: str = "custom") -> str:
    kind = str(value or default).strip().lower()
    if kind in ("live_sheet", "table"):
        return "sheet"
    if kind in ("live_doc", "wiki", "topic", "journal", "source"):
        return "doc"
    if kind in ("conversation", "thread"):
        return "chat"
    if kind in ("artifact", "attachment"):
        return "file"
    if kind not in VEIN_NODE_KINDS:
        return default
    return kind


def _normalize_edge_type(value: Any) -> str:
    edge_type = str(value or "").strip().lower()
    if edge_type not in VEIN_EDGE_TYPES:
        raise VeinValidationError(f"Unsupported edge_type: {edge_type!r}")
    return edge_type


def _normalize_resource_ref(raw: Any) -> Optional[Dict[str, str]]:
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        return {"type": "file", "id": text, "path": text}
    if not isinstance(raw, dict):
        return None
    ref_type = str(raw.get("type") or raw.get("kind") or "").strip().lower()
    ref_id = str(raw.get("id") or raw.get("ref") or raw.get("path") or "").strip()
    ref_path = str(raw.get("path") or raw.get("ref") or ref_id).strip()
    if not ref_id and not ref_path:
        return None
    return {
        "type": ref_type or "file",
        "id": ref_id or ref_path,
        "path": ref_path or ref_id,
    }


def _resource_keys(resource_ref: Optional[Dict[str, str]]) -> List[str]:
    if not resource_ref:
        return []
    keys: List[str] = []
    for k in ("id", "path"):
        val = str(resource_ref.get(k) or "").strip()
        if val and val not in keys:
            keys.append(val)
    return keys


def _fts_query_tokens(query: str) -> str:
    parts = [
        p.strip().replace('"', "").replace("'", "")
        for p in query.replace("，", " ").replace("、", " ").split()
        if p.strip()
    ]
    if not parts:
        return ""
    return " OR ".join(f'"{p}"*' for p in parts[:8])


class VeinStore:
    """Thread-safe local SQLite + FTS5 store for Veins (脉络)."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> SqliteConnection:
        return open_sqlite_connection(self.db_path, timeout=15.0, wal=True, foreign_keys=True)

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS vein_maps (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        desc TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        accent TEXT NOT NULL DEFAULT 'cyan',
                        status TEXT NOT NULL DEFAULT 'active',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS vein_nodes (
                        id TEXT PRIMARY KEY,
                        map_id TEXT NOT NULL,
                        node_role TEXT NOT NULL,
                        parent_id TEXT,
                        kind TEXT NOT NULL DEFAULT 'custom',
                        resource_ref_json TEXT,
                        title TEXT NOT NULL,
                        sub TEXT NOT NULL DEFAULT '',
                        tag TEXT NOT NULL DEFAULT '',
                        accent TEXT NOT NULL DEFAULT 'cyan',
                        content TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        collapsed INTEGER NOT NULL DEFAULT 0,
                        pos_x REAL,
                        pos_y REAL,
                        sort_order INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY(map_id) REFERENCES vein_maps(id) ON DELETE CASCADE
                    );

                    CREATE INDEX IF NOT EXISTS idx_vein_nodes_map_id
                        ON vein_nodes(map_id);
                    CREATE INDEX IF NOT EXISTS idx_vein_nodes_parent_id
                        ON vein_nodes(parent_id);

                    CREATE TABLE IF NOT EXISTS vein_edges (
                        id TEXT PRIMARY KEY,
                        map_id TEXT NOT NULL,
                        edge_type TEXT NOT NULL,
                        source_node_id TEXT NOT NULL,
                        target_node_id TEXT NOT NULL,
                        label TEXT,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(map_id) REFERENCES vein_maps(id) ON DELETE CASCADE
                    );

                    CREATE INDEX IF NOT EXISTS idx_vein_edges_map_id
                        ON vein_edges(map_id);

                    CREATE VIRTUAL TABLE IF NOT EXISTS vein_fts USING fts5(
                        entity_type UNINDEXED,
                        entity_id UNINDEXED,
                        map_id UNINDEXED,
                        title,
                        sub,
                        tag,
                        content,
                        note,
                        resource_key
                    );
                    """
                )

    # ------------------------------------------------------------------
    # Row serialization & FTS synchronization
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_map(row: SqliteRow) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "desc": row["desc"],
            "note": row["note"],
            "accent": row["accent"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _row_to_node(row: SqliteRow) -> Dict[str, Any]:
        raw_ref = row["resource_ref_json"]
        resource_ref = None
        if raw_ref:
            try:
                parsed = json.loads(raw_ref)
                if isinstance(parsed, dict):
                    resource_ref = parsed
            except Exception:
                resource_ref = None
        return {
            "id": row["id"],
            "map_id": row["map_id"],
            "node_role": row["node_role"],
            "parent_id": row["parent_id"],
            "kind": row["kind"],
            "resource_ref": resource_ref,
            "title": row["title"],
            "sub": row["sub"],
            "tag": row["tag"],
            "accent": row["accent"],
            "content": row["content"],
            "note": row["note"],
            "collapsed": bool(row["collapsed"]),
            "pos_x": row["pos_x"],
            "pos_y": row["pos_y"],
            "sort_order": int(row["sort_order"] or 0),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _row_to_edge(row: SqliteRow) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "map_id": row["map_id"],
            "edge_type": row["edge_type"],
            "source_node_id": row["source_node_id"],
            "target_node_id": row["target_node_id"],
            "label": row["label"],
            "created_at": row["created_at"],
        }

    def _sync_map_fts(self, conn: SqliteConnection, map_id: str) -> None:
        conn.execute(
            "DELETE FROM vein_fts WHERE entity_type = 'map' AND entity_id = ?",
            (map_id,),
        )
        row = conn.execute("SELECT * FROM vein_maps WHERE id = ?", (map_id,)).fetchone()
        if row is None:
            return
        conn.execute(
            """
            INSERT INTO vein_fts (entity_type, entity_id, map_id, title, sub, tag, content, note, resource_key)
            VALUES ('map', ?, ?, ?, '', '', ?, ?, '')
            """,
            (row["id"], row["id"], row["title"], row["desc"], row["note"]),
        )

    def _sync_node_fts(self, conn: SqliteConnection, node_id: str) -> None:
        conn.execute(
            "DELETE FROM vein_fts WHERE entity_type = 'node' AND entity_id = ?",
            (node_id,),
        )
        row = conn.execute("SELECT * FROM vein_nodes WHERE id = ?", (node_id,)).fetchone()
        if row is None:
            return
        node = self._row_to_node(row)
        res_keys = " ".join(_resource_keys(node["resource_ref"]))
        conn.execute(
            """
            INSERT INTO vein_fts (entity_type, entity_id, map_id, title, sub, tag, content, note, resource_key)
            VALUES ('node', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                node["id"],
                node["map_id"],
                node["title"],
                node["sub"],
                node["tag"],
                node["content"],
                node["note"],
                res_keys,
            ),
        )

    def _touch_map(self, conn: SqliteConnection, map_id: str, now: Optional[str] = None) -> None:
        conn.execute(
            "UPDATE vein_maps SET updated_at = ? WHERE id = ?",
            (now or _utc_now_iso(), map_id),
        )

    @staticmethod
    def _compute_stats_and_preview(
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
    ) -> Tuple[Dict[str, int], Dict[str, Any]]:
        branches = [n for n in nodes if n["node_role"] == "branch"]
        leaves = [n for n in nodes if n["node_role"] == "leaf"]
        synths = [n for n in nodes if n["node_role"] == "synth"]
        floats = [n for n in nodes if n["node_role"] == "float"]

        folder_count = sum(1 for n in leaves if n["kind"] == "folder")
        req_count = sum(1 for n in leaves if n["kind"] in ("req", "custom"))
        resource_count = sum(
            1 for n in leaves if n["kind"] in ("sheet", "doc", "chat", "file")
        )

        stats = {
            "branch_count": len(branches),
            "folder_count": folder_count,
            "resource_count": resource_count,
            "req_count": req_count,
            "synth_count": len(synths),
            "float_count": len(floats),
            "node_count": len(nodes),
            "edge_count": len(edges),
        }

        leaf_by_parent: Dict[str, List[Dict[str, Any]]] = {}
        for leaf in leaves:
            pid = str(leaf.get("parent_id") or "")
            leaf_by_parent.setdefault(pid, []).append(leaf)

        preview_branches = [
            {
                "id": b["id"],
                "title": b["title"],
                "accent": b["accent"],
                "leaf_count": len(leaf_by_parent.get(b["id"], [])),
                "has_folder": any(
                    l["kind"] == "folder" for l in leaf_by_parent.get(b["id"], [])
                ),
            }
            for b in branches[:6]
        ]
        preview = {
            "branches": preview_branches,
            "synth_count": len(synths),
            "float_count": len(floats),
        }
        return stats, preview

    # ------------------------------------------------------------------
    # Maps CRUD
    # ------------------------------------------------------------------

    def list_maps(
        self,
        *,
        status: Optional[str] = None,
        q: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                if status and status in VEIN_STATUSES:
                    map_rows = conn.execute(
                        "SELECT * FROM vein_maps WHERE status = ? ORDER BY updated_at DESC",
                        (status,),
                    ).fetchall()
                else:
                    map_rows = conn.execute(
                        "SELECT * FROM vein_maps ORDER BY updated_at DESC"
                    ).fetchall()

                maps = [self._row_to_map(r) for r in map_rows]
                if not maps:
                    return []

                map_ids = [m["id"] for m in maps]
                placeholders = ",".join("?" for _ in map_ids)
                node_rows = conn.execute(
                    f"""
                    SELECT * FROM vein_nodes
                    WHERE map_id IN ({placeholders})
                    ORDER BY sort_order ASC, created_at ASC
                    """,
                    map_ids,
                ).fetchall()
                edge_rows = conn.execute(
                    f"""
                    SELECT * FROM vein_edges
                    WHERE map_id IN ({placeholders})
                    ORDER BY created_at ASC
                    """,
                    map_ids,
                ).fetchall()

                nodes_by_map: Dict[str, List[Dict[str, Any]]] = {}
                for row in node_rows:
                    node = self._row_to_node(row)
                    nodes_by_map.setdefault(node["map_id"], []).append(node)

                edges_by_map: Dict[str, List[Dict[str, Any]]] = {}
                for row in edge_rows:
                    edge = self._row_to_edge(row)
                    edges_by_map.setdefault(edge["map_id"], []).append(edge)

                needle = str(q or "").strip().lower()
                results: List[Dict[str, Any]] = []
                for m in maps:
                    m_nodes = nodes_by_map.get(m["id"], [])
                    m_edges = edges_by_map.get(m["id"], [])
                    if needle:
                        haystacks = [
                            m["title"],
                            m["desc"],
                            m["note"],
                            *(n["title"] for n in m_nodes),
                            *(n["sub"] for n in m_nodes),
                            *(n["tag"] for n in m_nodes),
                            *(n["content"] for n in m_nodes),
                            *(n["note"] for n in m_nodes),
                        ]
                        if not any(needle in str(h or "").lower() for h in haystacks):
                            continue
                    stats, preview = self._compute_stats_and_preview(m_nodes, m_edges)
                    enriched = dict(m)
                    enriched["stats"] = stats
                    enriched["preview"] = preview
                    results.append(enriched)
                return results

    def get_map(self, map_id: str) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM vein_maps WHERE id = ?",
                    (map_id,),
                ).fetchone()
                if row is None:
                    raise VeinNotFoundError(f"VeinMap not found: {map_id}")
                m = self._row_to_map(row)
                node_rows = conn.execute(
                    """
                    SELECT * FROM vein_nodes
                    WHERE map_id = ?
                    ORDER BY sort_order ASC, created_at ASC
                    """,
                    (map_id,),
                ).fetchall()
                edge_rows = conn.execute(
                    """
                    SELECT * FROM vein_edges
                    WHERE map_id = ?
                    ORDER BY created_at ASC
                    """,
                    (map_id,),
                ).fetchall()
                nodes = [self._row_to_node(r) for r in node_rows]
                edges = [self._row_to_edge(r) for r in edge_rows]
                stats, preview = self._compute_stats_and_preview(nodes, edges)
                m["nodes"] = nodes
                m["edges"] = edges
                m["stats"] = stats
                m["preview"] = preview
                return m

    def create_map(
        self,
        *,
        title: str,
        desc: str = "",
        note: str = "",
        accent: str = "cyan",
        status: str = "active",
        initial_branches: Optional[Sequence[Dict[str, Any] | str]] = None,
    ) -> Dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            raise VeinValidationError("脉络标题不能为空")
        map_id = f"vein_{uuid.uuid4().hex[:12]}"
        now = _utc_now_iso()
        norm_accent = _normalize_accent(accent)
        norm_status = _normalize_status(status)

        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO vein_maps (id, title, desc, note, accent, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        map_id,
                        clean_title,
                        str(desc or "").strip(),
                        str(note or "").strip(),
                        norm_accent,
                        norm_status,
                        now,
                        now,
                    ),
                )
                self._sync_map_fts(conn, map_id)

                if initial_branches:
                    for idx, raw_branch in enumerate(initial_branches):
                        if isinstance(raw_branch, str):
                            b_title = raw_branch.strip()
                            b_tag = ""
                            b_accent = VEIN_ACCENTS[idx % len(VEIN_ACCENTS)]
                        elif isinstance(raw_branch, dict):
                            b_title = str(raw_branch.get("title") or "").strip()
                            b_tag = str(raw_branch.get("tag") or "").strip()
                            b_accent = _normalize_accent(
                                raw_branch.get("accent"),
                                VEIN_ACCENTS[idx % len(VEIN_ACCENTS)],
                            )
                        else:
                            continue
                        if not b_title:
                            continue
                        nid = f"node_{uuid.uuid4().hex[:12]}"
                        conn.execute(
                            """
                            INSERT INTO vein_nodes (
                                id, map_id, node_role, parent_id, kind, resource_ref_json,
                                title, sub, tag, accent, content, note, collapsed,
                                pos_x, pos_y, sort_order, created_at, updated_at
                            )
                            VALUES (?, ?, 'branch', NULL, 'custom', NULL, ?, '', ?, ?, '', '', 0, NULL, NULL, ?, ?, ?)
                            """,
                            (nid, map_id, b_title, b_tag, b_accent, idx, now, now),
                        )
                        self._sync_node_fts(conn, nid)
        return self.get_map(map_id)

    def update_map(self, map_id: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM vein_maps WHERE id = ?",
                    (map_id,),
                ).fetchone()
                if row is None:
                    raise VeinNotFoundError(f"VeinMap not found: {map_id}")

                updates: Dict[str, Any] = {}
                if "title" in fields and fields["title"] is not None:
                    t = str(fields["title"]).strip()
                    if not t:
                        raise VeinValidationError("脉络标题不能为空")
                    updates["title"] = t
                if "desc" in fields and fields["desc"] is not None:
                    updates["desc"] = str(fields["desc"])
                if "note" in fields and fields["note"] is not None:
                    updates["note"] = str(fields["note"])
                if "accent" in fields and fields["accent"] is not None:
                    updates["accent"] = _normalize_accent(fields["accent"])
                if "status" in fields and fields["status"] is not None:
                    updates["status"] = _normalize_status(fields["status"])

                if updates:
                    updates["updated_at"] = _utc_now_iso()
                    clause = ", ".join(f"{k} = ?" for k in updates)
                    conn.execute(
                        f"UPDATE vein_maps SET {clause} WHERE id = ?",
                        [*updates.values(), map_id],
                    )
                    self._sync_map_fts(conn, map_id)
        return self.get_map(map_id)

    def delete_map(self, map_id: str) -> bool:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute("DELETE FROM vein_maps WHERE id = ?", (map_id,))
                conn.execute("DELETE FROM vein_fts WHERE map_id = ?", (map_id,))
                return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Nodes CRUD & Batch Mount
    # ------------------------------------------------------------------

    def create_node(
        self,
        map_id: str,
        *,
        node_role: str,
        title: str,
        parent_id: Optional[str] = None,
        kind: str = "custom",
        resource_ref: Optional[Dict[str, Any]] = None,
        sub: str = "",
        tag: str = "",
        accent: str = "cyan",
        content: str = "",
        note: str = "",
        collapsed: bool = False,
        pos_x: Optional[float] = None,
        pos_y: Optional[float] = None,
        source_node_ids: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        role = _normalize_role(node_role)
        clean_title = str(title or "").strip()
        if not clean_title:
            raise VeinValidationError("节点标题不能为空")
        norm_kind = _normalize_kind(kind)
        norm_accent = _normalize_accent(accent)
        norm_ref = _normalize_resource_ref(resource_ref)
        clean_parent = str(parent_id).strip() if parent_id else None
        if role != "leaf":
            clean_parent = None

        with self._lock:
            with self._connect() as conn:
                if conn.execute("SELECT 1 FROM vein_maps WHERE id = ?", (map_id,)).fetchone() is None:
                    raise VeinNotFoundError(f"VeinMap not found: {map_id}")

                if role == "leaf":
                    if not clean_parent:
                        raise VeinValidationError("叶子节点必须指定所属分支 parent_id")
                    parent_row = conn.execute(
                        "SELECT id, node_role FROM vein_nodes WHERE id = ? AND map_id = ?",
                        (clean_parent, map_id),
                    ).fetchone()
                    if parent_row is None or parent_row["node_role"] != "branch":
                        raise VeinValidationError("所属分支不存在或不是分支节点")

                max_order_row = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) AS m FROM vein_nodes WHERE map_id = ? AND node_role = ?",
                    (map_id, role),
                ).fetchone()
                sort_order = int(max_order_row["m"]) + 1 if max_order_row is not None else 0

                node_id = f"node_{uuid.uuid4().hex[:12]}"
                now = _utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO vein_nodes (
                        id, map_id, node_role, parent_id, kind, resource_ref_json,
                        title, sub, tag, accent, content, note, collapsed,
                        pos_x, pos_y, sort_order, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        node_id,
                        map_id,
                        role,
                        clean_parent,
                        norm_kind,
                        json.dumps(norm_ref, ensure_ascii=False) if norm_ref else None,
                        clean_title,
                        str(sub or "").strip(),
                        str(tag or "").strip(),
                        norm_accent,
                        str(content or ""),
                        str(note or ""),
                        1 if collapsed else 0,
                        float(pos_x) if pos_x is not None else None,
                        float(pos_y) if pos_y is not None else None,
                        sort_order,
                        now,
                        now,
                    ),
                )
                self._sync_node_fts(conn, node_id)

                # Expand parent branch automatically when adding a leaf.
                if role == "leaf" and clean_parent:
                    conn.execute(
                        "UPDATE vein_nodes SET collapsed = 0, updated_at = ? WHERE id = ?",
                        (now, clean_parent),
                    )

                # Optionally wire source edges for synth / float nodes.
                if source_node_ids and role in ("synth", "float"):
                    edge_type = "synth_link" if role == "synth" else "float_link"
                    for src_id in source_node_ids:
                        src = str(src_id or "").strip()
                        if not src or src == node_id:
                            continue
                        exists = conn.execute(
                            "SELECT 1 FROM vein_nodes WHERE id = ? AND map_id = ?",
                            (src, map_id),
                        ).fetchone()
                        if exists is None:
                            continue
                        eid = f"edge_{uuid.uuid4().hex[:12]}"
                        conn.execute(
                            """
                            INSERT INTO vein_edges (id, map_id, edge_type, source_node_id, target_node_id, label, created_at)
                            VALUES (?, ?, ?, ?, ?, NULL, ?)
                            """,
                            (eid, map_id, edge_type, src, node_id, now),
                        )

                self._touch_map(conn, map_id, now)
                row = conn.execute("SELECT * FROM vein_nodes WHERE id = ?", (node_id,)).fetchone()
                return self._row_to_node(row)

    def update_node(self, map_id: str, node_id: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM vein_nodes WHERE id = ? AND map_id = ?",
                    (node_id, map_id),
                ).fetchone()
                if row is None:
                    raise VeinNotFoundError(f"VeinNode not found: {node_id}")

                role = row["node_role"]
                updates: Dict[str, Any] = {}
                if "title" in fields and fields["title"] is not None:
                    t = str(fields["title"]).strip()
                    if not t:
                        raise VeinValidationError("节点标题不能为空")
                    updates["title"] = t
                if "sub" in fields and fields["sub"] is not None:
                    updates["sub"] = str(fields["sub"])
                if "tag" in fields and fields["tag"] is not None:
                    updates["tag"] = str(fields["tag"])
                if "accent" in fields and fields["accent"] is not None:
                    updates["accent"] = _normalize_accent(fields["accent"])
                if "kind" in fields and fields["kind"] is not None:
                    updates["kind"] = _normalize_kind(fields["kind"])
                if "content" in fields and fields["content"] is not None:
                    updates["content"] = str(fields["content"])
                if "note" in fields and fields["note"] is not None:
                    updates["note"] = str(fields["note"])
                if "collapsed" in fields and fields["collapsed"] is not None:
                    updates["collapsed"] = 1 if bool(fields["collapsed"]) else 0
                if "pos_x" in fields:
                    updates["pos_x"] = (
                        float(fields["pos_x"]) if fields["pos_x"] is not None else None
                    )
                if "pos_y" in fields:
                    updates["pos_y"] = (
                        float(fields["pos_y"]) if fields["pos_y"] is not None else None
                    )
                if "sort_order" in fields and fields["sort_order"] is not None:
                    updates["sort_order"] = int(fields["sort_order"])
                if "resource_ref" in fields:
                    norm_ref = _normalize_resource_ref(fields["resource_ref"])
                    updates["resource_ref_json"] = (
                        json.dumps(norm_ref, ensure_ascii=False) if norm_ref else None
                    )
                if "parent_id" in fields and role == "leaf":
                    pid = str(fields["parent_id"] or "").strip()
                    if not pid:
                        raise VeinValidationError("叶子节点必须有所属分支")
                    parent_row = conn.execute(
                        "SELECT id, node_role FROM vein_nodes WHERE id = ? AND map_id = ?",
                        (pid, map_id),
                    ).fetchone()
                    if parent_row is None or parent_row["node_role"] != "branch":
                        raise VeinValidationError("目标分支不存在")
                    updates["parent_id"] = pid

                if updates:
                    now = _utc_now_iso()
                    updates["updated_at"] = now
                    clause = ", ".join(f"{k} = ?" for k in updates)
                    conn.execute(
                        f"UPDATE vein_nodes SET {clause} WHERE id = ? AND map_id = ?",
                        [*updates.values(), node_id, map_id],
                    )
                    self._sync_node_fts(conn, node_id)
                    self._touch_map(conn, map_id, now)

                updated = conn.execute(
                    "SELECT * FROM vein_nodes WHERE id = ? AND map_id = ?",
                    (node_id, map_id),
                ).fetchone()
                return self._row_to_node(updated)

    def delete_node(self, map_id: str, node_id: str) -> List[str]:
        """Delete a node (and child leaves if it is a branch) plus incident edges."""
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT id, node_role FROM vein_nodes WHERE id = ? AND map_id = ?",
                    (node_id, map_id),
                ).fetchone()
                if row is None:
                    raise VeinNotFoundError(f"VeinNode not found: {node_id}")

                to_delete = [node_id]
                if row["node_role"] == "branch":
                    child_rows = conn.execute(
                        "SELECT id FROM vein_nodes WHERE map_id = ? AND parent_id = ?",
                        (map_id, node_id),
                    ).fetchall()
                    to_delete.extend(r["id"] for r in child_rows)

                placeholders = ",".join("?" for _ in to_delete)
                conn.execute(
                    f"""
                    DELETE FROM vein_edges
                    WHERE map_id = ?
                      AND (source_node_id IN ({placeholders}) OR target_node_id IN ({placeholders}))
                    """,
                    [map_id, *to_delete, *to_delete],
                )
                conn.execute(
                    f"DELETE FROM vein_nodes WHERE map_id = ? AND id IN ({placeholders})",
                    [map_id, *to_delete],
                )
                conn.execute(
                    f"DELETE FROM vein_fts WHERE entity_type = 'node' AND entity_id IN ({placeholders})",
                    to_delete,
                )
                self._touch_map(conn, map_id)
                return to_delete

    def batch_mount_resources(
        self,
        map_id: str,
        *,
        parent_id: str,
        resources: Sequence[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        if not resources:
            return []
        with self._lock:
            with self._connect() as conn:
                parent_row = conn.execute(
                    "SELECT id, node_role FROM vein_nodes WHERE id = ? AND map_id = ?",
                    (parent_id, map_id),
                ).fetchone()
                if parent_row is None or parent_row["node_role"] != "branch":
                    raise VeinValidationError("目标分支不存在")

                existing_rows = conn.execute(
                    "SELECT resource_ref_json FROM vein_nodes WHERE map_id = ? AND resource_ref_json IS NOT NULL",
                    (map_id,),
                ).fetchall()
                existing_keys: set[str] = set()
                for r in existing_rows:
                    try:
                        ref = json.loads(r["resource_ref_json"])
                        existing_keys.update(_resource_keys(ref))
                    except Exception:
                        continue

                max_order_row = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), -1) AS m FROM vein_nodes WHERE map_id = ? AND parent_id = ?",
                    (map_id, parent_id),
                ).fetchone()
                next_order = int(max_order_row["m"]) + 1 if max_order_row is not None else 0

                now = _utc_now_iso()
                created: List[Dict[str, Any]] = []
                for item in resources:
                    if not isinstance(item, dict):
                        continue
                    norm_ref = _normalize_resource_ref(
                        item.get("resource_ref")
                        or {
                            "type": item.get("kind") or item.get("type") or "file",
                            "id": item.get("id") or item.get("ref") or item.get("path"),
                            "path": item.get("path") or item.get("ref") or item.get("id"),
                        }
                    )
                    keys = _resource_keys(norm_ref)
                    if keys and any(k in existing_keys for k in keys):
                        continue
                    title = str(item.get("title") or (norm_ref or {}).get("path") or "").strip()
                    if not title:
                        continue
                    kind = _normalize_kind(item.get("kind") or (norm_ref or {}).get("type"))
                    sub = str(item.get("sub") or item.get("subtitle") or "").strip()
                    content = str(item.get("content") or item.get("summary") or "").strip()
                    nid = f"node_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        """
                        INSERT INTO vein_nodes (
                            id, map_id, node_role, parent_id, kind, resource_ref_json,
                            title, sub, tag, accent, content, note, collapsed,
                            pos_x, pos_y, sort_order, created_at, updated_at
                        )
                        VALUES (?, ?, 'leaf', ?, ?, ?, ?, ?, '', 'cyan', ?, '', 0, NULL, NULL, ?, ?, ?)
                        """,
                        (
                            nid,
                            map_id,
                            parent_id,
                            kind,
                            json.dumps(norm_ref, ensure_ascii=False) if norm_ref else None,
                            title,
                            sub,
                            content,
                            next_order,
                            now,
                            now,
                        ),
                    )
                    next_order += 1
                    existing_keys.update(keys)
                    self._sync_node_fts(conn, nid)
                    row = conn.execute("SELECT * FROM vein_nodes WHERE id = ?", (nid,)).fetchone()
                    created.append(self._row_to_node(row))

                conn.execute(
                    "UPDATE vein_nodes SET collapsed = 0, updated_at = ? WHERE id = ?",
                    (now, parent_id),
                )
                self._touch_map(conn, map_id, now)
                return created

    def set_all_branches_collapsed(self, map_id: str, collapsed: bool) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                if conn.execute("SELECT 1 FROM vein_maps WHERE id = ?", (map_id,)).fetchone() is None:
                    raise VeinNotFoundError(f"VeinMap not found: {map_id}")
                now = _utc_now_iso()
                conn.execute(
                    "UPDATE vein_nodes SET collapsed = ?, updated_at = ? WHERE map_id = ? AND node_role = 'branch'",
                    (1 if collapsed else 0, now, map_id),
                )
                self._touch_map(conn, map_id, now)
        return self.get_map(map_id)

    # ------------------------------------------------------------------
    # Edges CRUD
    # ------------------------------------------------------------------

    def create_edge(
        self,
        map_id: str,
        *,
        edge_type: str,
        source_node_id: str,
        target_node_id: str,
        label: Optional[str] = None,
    ) -> Dict[str, Any]:
        norm_type = _normalize_edge_type(edge_type)
        src = str(source_node_id or "").strip()
        dst = str(target_node_id or "").strip()
        if not src or not dst or src == dst:
            raise VeinValidationError("连线必须指定两个不同的有效节点")

        with self._lock:
            with self._connect() as conn:
                src_row = conn.execute(
                    "SELECT id FROM vein_nodes WHERE id = ? AND map_id = ?",
                    (src, map_id),
                ).fetchone()
                dst_row = conn.execute(
                    "SELECT id FROM vein_nodes WHERE id = ? AND map_id = ?",
                    (dst, map_id),
                ).fetchone()
                if src_row is None or dst_row is None:
                    raise VeinValidationError("连线两端节点必须存在于当前脉络")

                existing = conn.execute(
                    """
                    SELECT * FROM vein_edges
                    WHERE map_id = ? AND edge_type = ?
                      AND ((source_node_id = ? AND target_node_id = ?)
                           OR (source_node_id = ? AND target_node_id = ?))
                    """,
                    (map_id, norm_type, src, dst, dst, src),
                ).fetchone()
                if existing is not None:
                    return self._row_to_edge(existing)

                eid = f"edge_{uuid.uuid4().hex[:12]}"
                now = _utc_now_iso()
                clean_label = str(label).strip() if label else None
                conn.execute(
                    """
                    INSERT INTO vein_edges (id, map_id, edge_type, source_node_id, target_node_id, label, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (eid, map_id, norm_type, src, dst, clean_label, now),
                )
                self._touch_map(conn, map_id, now)
                row = conn.execute("SELECT * FROM vein_edges WHERE id = ?", (eid,)).fetchone()
                return self._row_to_edge(row)

    def delete_edge(self, map_id: str, edge_id: str) -> bool:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "DELETE FROM vein_edges WHERE id = ? AND map_id = ?",
                    (edge_id, map_id),
                )
                if cur.rowcount > 0:
                    self._touch_map(conn, map_id)
                return cur.rowcount > 0

    def clear_node_edges(self, map_id: str, node_id: str) -> int:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    DELETE FROM vein_edges
                    WHERE map_id = ? AND (source_node_id = ? OR target_node_id = ?)
                    """,
                    (map_id, node_id, node_id),
                )
                if cur.rowcount > 0:
                    self._touch_map(conn, map_id)
                return cur.rowcount

    # ------------------------------------------------------------------
    # Global Search, 1-Hop Context Diffusion & Skeleton Rendering
    # ------------------------------------------------------------------

    def search_veins(self, query: str, *, limit: int = 12) -> List[Dict[str, Any]]:
        clean_q = str(query or "").strip()
        if not clean_q:
            return []
        capped_limit = max(1, min(30, int(limit or 12)))

        with self._lock:
            with self._connect() as conn:
                hits: List[Tuple[str, str, str]] = []
                seen: set[Tuple[str, str]] = set()

                fts_q = _fts_query_tokens(clean_q)
                if fts_q:
                    try:
                        rows = conn.execute(
                            """
                            SELECT entity_type, entity_id, map_id
                            FROM vein_fts
                            WHERE vein_fts MATCH ?
                            ORDER BY bm25(vein_fts)
                            LIMIT ?
                            """,
                            (fts_q, capped_limit * 2),
                        ).fetchall()
                        for r in rows:
                            key = (r["entity_type"], r["entity_id"])
                            if key not in seen:
                                seen.add(key)
                                hits.append((r["entity_type"], r["entity_id"], r["map_id"]))
                    except SqliteOperationalError:
                        pass

                # Substring LIKE fallback for Chinese/CJK phrases without spaces.
                if len(hits) < capped_limit:
                    tokens = [t.strip() for t in clean_q.split() if t.strip()] or [clean_q]
                    for tok in tokens[:4]:
                        like = f"%{tok}%"
                        node_rows = conn.execute(
                            """
                            SELECT id, map_id FROM vein_nodes
                            WHERE title LIKE ? OR sub LIKE ? OR tag LIKE ?
                               OR content LIKE ? OR note LIKE ? OR COALESCE(resource_ref_json, '') LIKE ?
                            ORDER BY updated_at DESC
                            LIMIT ?
                            """,
                            (like, like, like, like, like, like, capped_limit),
                        ).fetchall()
                        for r in node_rows:
                            key = ("node", r["id"])
                            if key not in seen:
                                seen.add(key)
                                hits.append(("node", r["id"], r["map_id"]))

                        map_rows = conn.execute(
                            """
                            SELECT id FROM vein_maps
                            WHERE title LIKE ? OR desc LIKE ? OR note LIKE ?
                            ORDER BY updated_at DESC
                            LIMIT ?
                            """,
                            (like, like, like, capped_limit),
                        ).fetchall()
                        for r in map_rows:
                            key = ("map", r["id"])
                            if key not in seen:
                                seen.add(key)
                                hits.append(("map", r["id"], r["id"]))

                if not hits:
                    return []

                map_cache: Dict[str, Dict[str, Any]] = {}
                node_cache: Dict[str, Dict[str, Any]] = {}
                results: List[Dict[str, Any]] = []

                for entity_type, entity_id, map_id in hits[:capped_limit]:
                    if map_id not in map_cache:
                        m_row = conn.execute(
                            "SELECT * FROM vein_maps WHERE id = ?", (map_id,)
                        ).fetchone()
                        if m_row is None:
                            continue
                        map_cache[map_id] = self._row_to_map(m_row)
                    m = map_cache[map_id]

                    if entity_type == "map":
                        results.append(
                            {
                                "entity_type": "map",
                                "map_id": m["id"],
                                "map_title": m["title"],
                                "node_id": None,
                                "node_role": "root",
                                "kind": "root",
                                "title": m["title"],
                                "path": m["title"],
                                "content": m["desc"][:300],
                                "note": m["note"][:240],
                                "status": m["status"],
                            }
                        )
                        continue

                    if entity_id not in node_cache:
                        n_row = conn.execute(
                            "SELECT * FROM vein_nodes WHERE id = ?", (entity_id,)
                        ).fetchone()
                        if n_row is None:
                            continue
                        node_cache[entity_id] = self._row_to_node(n_row)
                    node = node_cache[entity_id]

                    path_parts = [m["title"]]
                    parent_title = ""
                    if node["parent_id"]:
                        pid = node["parent_id"]
                        if pid not in node_cache:
                            p_row = conn.execute(
                                "SELECT * FROM vein_nodes WHERE id = ?", (pid,)
                            ).fetchone()
                            if p_row is not None:
                                node_cache[pid] = self._row_to_node(p_row)
                        if pid in node_cache:
                            parent_title = node_cache[pid]["title"]
                            path_parts.append(parent_title)
                    path_parts.append(node["title"])

                    results.append(
                        {
                            "entity_type": "node",
                            "map_id": m["id"],
                            "map_title": m["title"],
                            "node_id": node["id"],
                            "node_role": node["node_role"],
                            "kind": node["kind"],
                            "title": node["title"],
                            "branch_title": parent_title,
                            "path": " → ".join(path_parts),
                            "content": node["content"][:320],
                            "note": node["note"][:240],
                            "resource_ref": node["resource_ref"],
                        }
                    )
                return results

    def get_resource_vein_context(
        self,
        resource_ref: str,
        *,
        max_siblings: int = 8,
    ) -> List[Dict[str, Any]]:
        """Reverse-lookup a workspace resource in Veins and return bounded 1-hop context."""
        needle = str(resource_ref or "").strip()
        if not needle:
            return []
        needle_lower = needle.lower()

        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM vein_nodes WHERE resource_ref_json IS NOT NULL"
                ).fetchall()
                matched_nodes: List[Dict[str, Any]] = []
                for row in rows:
                    node = self._row_to_node(row)
                    keys = [k.lower() for k in _resource_keys(node["resource_ref"])]
                    if needle_lower in keys or any(
                        needle_lower.endswith("/" + k) or k.endswith("/" + needle_lower)
                        for k in keys
                    ):
                        matched_nodes.append(node)

                if not matched_nodes:
                    return []

                contexts: List[Dict[str, Any]] = []
                for node in matched_nodes[:6]:
                    map_data = self.get_map(node["map_id"])
                    nodes_by_id = {n["id"]: n for n in map_data["nodes"]}

                    branch = nodes_by_id.get(node["parent_id"]) if node["parent_id"] else None
                    path_parts = [map_data["title"]]
                    if branch:
                        path_parts.append(branch["title"])
                    path_parts.append(node["title"])

                    siblings: List[Dict[str, Any]] = []
                    if branch:
                        for candidate in map_data["nodes"]:
                            if candidate["parent_id"] == branch["id"] and candidate["id"] != node["id"]:
                                siblings.append(self._node_skeleton(candidate))
                                if len(siblings) >= max_siblings:
                                    break

                    connected: List[Dict[str, Any]] = []
                    seen_connected: set[str] = set()
                    for edge in map_data["edges"]:
                        other_id = None
                        if edge["source_node_id"] == node["id"]:
                            other_id = edge["target_node_id"]
                        elif edge["target_node_id"] == node["id"]:
                            other_id = edge["source_node_id"]
                        elif branch and edge["source_node_id"] == branch["id"]:
                            other_id = edge["target_node_id"]
                        elif branch and edge["target_node_id"] == branch["id"]:
                            other_id = edge["source_node_id"]
                        if other_id and other_id not in seen_connected and other_id in nodes_by_id:
                            seen_connected.add(other_id)
                            skel = self._node_skeleton(nodes_by_id[other_id])
                            skel["edge_type"] = edge["edge_type"]
                            if edge.get("label"):
                                skel["edge_label"] = edge["label"]
                            connected.append(skel)

                    contexts.append(
                        {
                            "map_id": map_data["id"],
                            "map_title": map_data["title"],
                            "map_desc": map_data["desc"][:180],
                            "map_note": map_data["note"][:180],
                            "path": " → ".join(path_parts),
                            "node": self._node_skeleton(node),
                            "branch": self._node_skeleton(branch) if branch else None,
                            "siblings": siblings,
                            "connected": connected[:8],
                        }
                    )
                return contexts

    @staticmethod
    def _node_skeleton(node: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": node["id"],
            "node_role": node["node_role"],
            "kind": node["kind"],
            "title": node["title"],
            "sub": node["sub"][:100],
            "content_summary": node["content"][:220],
            "note": node["note"][:220],
            "resource_ref": node["resource_ref"],
        }

    def render_map_skeleton(
        self,
        map_id: str,
        *,
        focus_node_ids: Optional[Sequence[str]] = None,
        max_chars: int = 2400,
    ) -> str:
        """Render a bounded, structured Markdown summary for @vein / @vein_node injection."""
        m = self.get_map(map_id)
        nodes_by_id = {n["id"]: n for n in m["nodes"]}
        focus_set = {str(nid).strip() for nid in (focus_node_ids or ()) if str(nid).strip()}

        lines: List[str] = [
            f"【脉络上下文】{m['title']} (map_id: {m['id']}, 状态: {m['status']})"
        ]
        if m["desc"]:
            lines.append(f"- 脉络说明: {m['desc'][:220]}")
        if m["note"]:
            lines.append(f"- 根节点备注: {m['note'][:220]}")

        if focus_set:
            focused = [nodes_by_id[nid] for nid in focus_set if nid in nodes_by_id]
            if focused:
                lines.append("- 当前聚焦节点:")
                for fn in focused:
                    lines.append(self._format_node_line(fn, indent="  "))
                    if fn["node_role"] == "branch":
                        children = [n for n in m["nodes"] if n["parent_id"] == fn["id"]]
                        for ch in children[:12]:
                            lines.append(self._format_node_line(ch, indent="    "))

        branches = [n for n in m["nodes"] if n["node_role"] == "branch"]
        if branches:
            lines.append("- 分支与挂载资源:")
            for b in branches[:12]:
                tag = f"[{b['tag']}] " if b["tag"] else ""
                b_line = f"  • 分支 {tag}{b['title']} (id: {b['id']})"
                if b["note"]:
                    b_line += f" | 备注: {b['note'][:120]}"
                if b["content"]:
                    b_line += f" | 内容: {b['content'][:120]}"
                lines.append(b_line)
                children = [n for n in m["nodes"] if n["parent_id"] == b["id"]]
                for ch in children[:10]:
                    lines.append(self._format_node_line(ch, indent="    "))

        synths = [n for n in m["nodes"] if n["node_role"] == "synth"]
        if synths:
            lines.append("- 跨分支组合节点:")
            for s in synths[:8]:
                lines.append(self._format_node_line(s, indent="  "))

        floats = [n for n in m["nodes"] if n["node_role"] == "float"]
        if floats:
            lines.append("- 自由空白节点:")
            for fl in floats[:8]:
                lines.append(self._format_node_line(fl, indent="  "))

        if m["edges"]:
            lines.append("- 关联关系边:")
            for edge in m["edges"][:16]:
                src = nodes_by_id.get(edge["source_node_id"])
                dst = nodes_by_id.get(edge["target_node_id"])
                if src and dst:
                    lbl = f" ({edge['label']})" if edge.get("label") else ""
                    lines.append(
                        f"  • {src['title']} --[{edge['edge_type']}{lbl}]--> {dst['title']}"
                    )

        rendered = "\n".join(lines)
        if len(rendered) > max_chars:
            rendered = rendered[:max_chars] + "\n…(已截断，可用 search_veins 或 doc/sheet 工具按需读取详情)"
        return rendered

    @staticmethod
    def _format_node_line(node: Dict[str, Any], *, indent: str = "  ") -> str:
        parts = [f"{indent}- [{node['node_role']}/{node['kind']}] {node['title']} (id: {node['id']})"]
        if node.get("resource_ref"):
            ref_path = node["resource_ref"].get("path") or node["resource_ref"].get("id")
            if ref_path:
                parts.append(f"ref={ref_path}")
        if node.get("content"):
            parts.append(f"内容: {node['content'][:160]}")
        if node.get("note"):
            parts.append(f"备注: {node['note'][:160]}")
        return " | ".join(parts)
