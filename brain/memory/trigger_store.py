from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Tuple

from brain.connectors.manifest import assert_no_plaintext_secrets

TriggerActionKind = Literal["proactive_notice", "sheet_row", "worker_task"]
TriggerRuleStatus = Literal["active", "paused", "tripped"]
TriggerEventDecision = Literal[
    "dispatched", "filtered", "deduped", "rate_limited", "blocked"
]


def new_trigger_id() -> str:
    return f"trg_{uuid.uuid4().hex[:12]}"


def new_event_id() -> str:
    return f"evt_{uuid.uuid4().hex[:12]}"


@dataclass
class ConnectorStateRecord:
    connector_id: str
    enabled: bool = False
    settings: Dict[str, Any] = field(default_factory=dict)
    health_status: str = "idle"
    last_error: str = ""
    updated_at: float = field(default_factory=time.time)


@dataclass
class TriggerRuleRecord:
    trigger_id: str
    connector_id: str
    event_type: str
    name: str
    action_kind: TriggerActionKind
    source_config: Dict[str, Any] = field(default_factory=dict)
    filter_config: Dict[str, Any] = field(default_factory=dict)
    action_config: Dict[str, Any] = field(default_factory=dict)
    trust_tier: str = "untrusted_external"
    cooldown_sec: int = 30
    max_runs_per_hour: int = 20
    approval_ttl_sec: int = 86400
    consecutive_rejections: int = 0
    status: TriggerRuleStatus = "active"
    last_triggered_at: Optional[float] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


@dataclass
class TriggerEventRecord:
    event_id: str
    trigger_id: str
    dedup_key: str
    payload_sha256: str
    trust_tier: str
    decision: TriggerEventDecision
    reason: str = ""
    linked_task_id: str = ""
    created_at: float = field(default_factory=time.time)


class TriggerStoreMixin:
    """Async SQLite WAL CRUD mixin for connectors, trigger rules, events, and cursors."""

    # -- Connector States ---------------------------------------------------

    async def upsert_connector_state(
        self, record: ConnectorStateRecord
    ) -> ConnectorStateRecord:
        assert_no_plaintext_secrets(record.settings)
        now = time.time()
        record.updated_at = now
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO connector_states
                    (connector_id, enabled, settings_json, health_status, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(connector_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    settings_json = excluded.settings_json,
                    health_status = excluded.health_status,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    str(record.connector_id),
                    1 if record.enabled else 0,
                    json.dumps(record.settings, ensure_ascii=False),
                    str(record.health_status or "idle"),
                    str(record.last_error or "")[:500],
                    now,
                ),
            )
            conn.commit()
        return record

    async def get_connector_state(
        self, connector_id: str
    ) -> Optional[ConnectorStateRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM connector_states WHERE connector_id = ?",
                (str(connector_id),),
            ).fetchone()
        return self._row_to_connector_state(row) if row is not None else None

    async def list_connector_states(self) -> List[ConnectorStateRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                "SELECT * FROM connector_states ORDER BY connector_id ASC"
            ).fetchall()
        return [self._row_to_connector_state(r) for r in rows]

    # -- Trigger Rules ------------------------------------------------------

    async def upsert_trigger_rule(
        self, rule: TriggerRuleRecord
    ) -> TriggerRuleRecord:
        assert_no_plaintext_secrets(rule.source_config)
        assert_no_plaintext_secrets(rule.action_config)
        now = time.time()
        rule.updated_at = now
        if rule.created_at <= 0:
            rule.created_at = now
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO trigger_rules (
                    trigger_id, connector_id, event_type, name,
                    source_config_json, filter_json, action_kind, action_config_json,
                    trust_tier, cooldown_sec, max_runs_per_hour, approval_ttl_sec,
                    consecutive_rejections, status, last_triggered_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trigger_id) DO UPDATE SET
                    connector_id = excluded.connector_id,
                    event_type = excluded.event_type,
                    name = excluded.name,
                    source_config_json = excluded.source_config_json,
                    filter_json = excluded.filter_json,
                    action_kind = excluded.action_kind,
                    action_config_json = excluded.action_config_json,
                    trust_tier = excluded.trust_tier,
                    cooldown_sec = excluded.cooldown_sec,
                    max_runs_per_hour = excluded.max_runs_per_hour,
                    approval_ttl_sec = excluded.approval_ttl_sec,
                    consecutive_rejections = excluded.consecutive_rejections,
                    status = excluded.status,
                    last_triggered_at = excluded.last_triggered_at,
                    updated_at = excluded.updated_at
                """,
                (
                    str(rule.trigger_id),
                    str(rule.connector_id),
                    str(rule.event_type),
                    str(rule.name)[:120],
                    json.dumps(rule.source_config, ensure_ascii=False),
                    json.dumps(rule.filter_config, ensure_ascii=False),
                    str(rule.action_kind),
                    json.dumps(rule.action_config, ensure_ascii=False),
                    str(rule.trust_tier),
                    max(0, int(rule.cooldown_sec)),
                    max(1, int(rule.max_runs_per_hour)),
                    max(60, int(rule.approval_ttl_sec)),
                    max(0, int(rule.consecutive_rejections)),
                    str(rule.status),
                    rule.last_triggered_at,
                    float(rule.created_at),
                    float(rule.updated_at),
                ),
            )
            conn.commit()
        return rule

    async def get_trigger_rule(
        self, trigger_id: str
    ) -> Optional[TriggerRuleRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT * FROM trigger_rules WHERE trigger_id = ?",
                (str(trigger_id),),
            ).fetchone()
        return self._row_to_trigger_rule(row) if row is not None else None

    async def list_trigger_rules(
        self,
        *,
        connector_id: Optional[str] = None,
        event_type: Optional[str] = None,
        status: Optional[TriggerRuleStatus] = None,
    ) -> List[TriggerRuleRecord]:
        clauses: List[str] = []
        params: List[Any] = []
        if connector_id:
            clauses.append("connector_id = ?")
            params.append(str(connector_id))
        if event_type:
            clauses.append("event_type = ?")
            params.append(str(event_type))
        if status:
            clauses.append("status = ?")
            params.append(str(status))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                f"SELECT * FROM trigger_rules {where} ORDER BY created_at DESC",
                tuple(params),
            ).fetchall()
        return [self._row_to_trigger_rule(r) for r in rows]

    async def update_trigger_rule_status(
        self,
        trigger_id: str,
        *,
        status: Optional[TriggerRuleStatus] = None,
        consecutive_rejections: Optional[int] = None,
        last_triggered_at: Optional[float] = None,
    ) -> Optional[TriggerRuleRecord]:
        sets = ["updated_at = ?"]
        params: List[Any] = [time.time()]
        if status is not None:
            sets.append("status = ?")
            params.append(str(status))
        if consecutive_rejections is not None:
            sets.append("consecutive_rejections = ?")
            params.append(max(0, int(consecutive_rejections)))
        if last_triggered_at is not None:
            sets.append("last_triggered_at = ?")
            params.append(float(last_triggered_at))
        params.append(str(trigger_id))
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                f"UPDATE trigger_rules SET {', '.join(sets)} WHERE trigger_id = ?",
                tuple(params),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM trigger_rules WHERE trigger_id = ?",
                (str(trigger_id),),
            ).fetchone()
        return self._row_to_trigger_rule(row) if row is not None else None

    async def delete_trigger_rule(self, trigger_id: str) -> bool:
        async with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute(
                "DELETE FROM trigger_rules WHERE trigger_id = ?",
                (str(trigger_id),),
            )
            conn.commit()
        return int(cur.rowcount or 0) > 0

    # -- Trigger Events (Atomic Dedup) --------------------------------------

    async def record_trigger_event_if_new(
        self, event: TriggerEventRecord
    ) -> Tuple[bool, TriggerEventRecord]:
        """Atomically insert event by UNIQUE(dedup_key). Returns (inserted, record)."""
        async with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute(
                """
                INSERT INTO trigger_events (
                    event_id, trigger_id, dedup_key, payload_sha256,
                    trust_tier, decision, reason, linked_task_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dedup_key) DO NOTHING
                """,
                (
                    str(event.event_id),
                    str(event.trigger_id),
                    str(event.dedup_key),
                    str(event.payload_sha256),
                    str(event.trust_tier),
                    str(event.decision),
                    str(event.reason or "")[:300],
                    str(event.linked_task_id or ""),
                    float(event.created_at),
                ),
            )
            conn.commit()
            if int(cur.rowcount or 0) == 1:
                return True, event
            existing = conn.execute(
                "SELECT * FROM trigger_events WHERE dedup_key = ?",
                (str(event.dedup_key),),
            ).fetchone()
        return False, self._row_to_trigger_event(existing)

    async def update_trigger_event_outcome(
        self,
        event_id: str,
        *,
        decision: TriggerEventDecision,
        reason: str = "",
        linked_task_id: str = "",
    ) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                UPDATE trigger_events
                SET decision = ?, reason = ?, linked_task_id = ?
                WHERE event_id = ?
                """,
                (str(decision), str(reason or "")[:300], str(linked_task_id or ""), str(event_id)),
            )
            conn.commit()

    async def count_recent_dispatched_events(
        self, trigger_id: str, *, since_ts: float
    ) -> int:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM trigger_events
                WHERE trigger_id = ? AND decision = 'dispatched' AND created_at >= ?
                """,
                (str(trigger_id), float(since_ts)),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    async def list_trigger_events(
        self, trigger_id: str, *, limit: int = 50
    ) -> List[TriggerEventRecord]:
        async with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT * FROM trigger_events
                WHERE trigger_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (str(trigger_id), max(1, min(200, int(limit)))),
            ).fetchall()
        return [self._row_to_trigger_event(r) for r in rows]

    # -- Trigger Cursors ----------------------------------------------------

    async def get_trigger_cursor(self, trigger_id: str) -> Optional[str]:
        async with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                "SELECT cursor_value FROM trigger_cursors WHERE trigger_id = ?",
                (str(trigger_id),),
            ).fetchone()
        return str(row["cursor_value"]) if row is not None else None

    async def set_trigger_cursor(self, trigger_id: str, cursor_value: str) -> None:
        async with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO trigger_cursors (trigger_id, cursor_value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(trigger_id) DO UPDATE SET
                    cursor_value = excluded.cursor_value,
                    updated_at = excluded.updated_at
                """,
                (str(trigger_id), str(cursor_value), time.time()),
            )
            conn.commit()

    # -- Row Mappers --------------------------------------------------------

    @staticmethod
    def _parse_dict(raw: Any) -> Dict[str, Any]:
        if not raw:
            return {}
        try:
            val = json.loads(raw)
            return val if isinstance(val, dict) else {}
        except (TypeError, ValueError):
            return {}

    @classmethod
    def _row_to_connector_state(cls, row: Any) -> ConnectorStateRecord:
        return ConnectorStateRecord(
            connector_id=str(row["connector_id"]),
            enabled=bool(row["enabled"]),
            settings=cls._parse_dict(row["settings_json"]),
            health_status=str(row["health_status"]),
            last_error=str(row["last_error"] or ""),
            updated_at=float(row["updated_at"]),
        )

    @classmethod
    def _row_to_trigger_rule(cls, row: Any) -> TriggerRuleRecord:
        return TriggerRuleRecord(
            trigger_id=str(row["trigger_id"]),
            connector_id=str(row["connector_id"]),
            event_type=str(row["event_type"]),
            name=str(row["name"]),
            source_config=cls._parse_dict(row["source_config_json"]),
            filter_config=cls._parse_dict(row["filter_json"]),
            action_kind=row["action_kind"],  # type: ignore[arg-type]
            action_config=cls._parse_dict(row["action_config_json"]),
            trust_tier=str(row["trust_tier"]),
            cooldown_sec=int(row["cooldown_sec"]),
            max_runs_per_hour=int(row["max_runs_per_hour"]),
            approval_ttl_sec=int(row["approval_ttl_sec"]),
            consecutive_rejections=int(row["consecutive_rejections"]),
            status=row["status"],  # type: ignore[arg-type]
            last_triggered_at=(
                float(row["last_triggered_at"])
                if row["last_triggered_at"] is not None
                else None
            ),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def _row_to_trigger_event(row: Any) -> TriggerEventRecord:
        return TriggerEventRecord(
            event_id=str(row["event_id"]),
            trigger_id=str(row["trigger_id"]),
            dedup_key=str(row["dedup_key"]),
            payload_sha256=str(row["payload_sha256"]),
            trust_tier=str(row["trust_tier"]),
            decision=row["decision"],  # type: ignore[arg-type]
            reason=str(row["reason"] or ""),
            linked_task_id=str(row["linked_task_id"] or ""),
            created_at=float(row["created_at"]),
        )
