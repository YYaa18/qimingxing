from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from brain.tickets.models import (
    EventKind,
    SubscriptionKind,
    SubscriptionRef,
    TicketEvent,
    TicketMandate,
    TicketRecord,
    TicketStatus,
)


class MandateImmutableError(ValueError):
    """Raised when code attempts to overwrite an already-frozen mandate.json."""


class TicketStore:
    """Disk-backed persistence for Tickets, immutable Mandates, and tree events.jsonl."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir).expanduser().resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def ticket_dir(self, ticket_id: str) -> Path:
        return self.base_dir / ticket_id

    def _mandate_path(self, ticket_id: str) -> Path:
        return self.ticket_dir(ticket_id) / "mandate.json"

    def _ticket_path(self, ticket_id: str) -> Path:
        return self.ticket_dir(ticket_id) / "ticket.json"

    def _events_path(self, ticket_id: str) -> Path:
        return self.ticket_dir(ticket_id) / "events.jsonl"

    @staticmethod
    def _write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def create_ticket(
        self,
        *,
        title: str,
        mandate: TicketMandate,
        origin_session_id: str = "",
        repo_root: str = "",
        branch_name: str = "",
        worktree_path: str = "",
        base_commit: str = "",
        is_git_backed: bool = True,
        subscriptions: Optional[List[SubscriptionRef]] = None,
        ticket_id: Optional[str] = None,
        trace_id: str = "",
        origin_turn_id: str = "",
        run_mode: Literal["prod", "dry_run"] = "prod",
    ) -> TicketRecord:
        now = time.time()
        record_kwargs: Dict[str, Any] = {
            "title": (title or "后台任务").strip()[:160],
            "worker_slug": mandate.worker_slug,
            "mandate_id": mandate.mandate_id,
            "origin_session_id": origin_session_id,
            "repo_root": repo_root,
            "branch_name": branch_name,
            "worktree_path": worktree_path,
            "base_commit": base_commit,
            "is_git_backed": is_git_backed,
            "trace_id": trace_id,
            "origin_turn_id": origin_turn_id,
            "run_mode": run_mode,
            "subscriptions": list(subscriptions or []),
            "created_at": now,
            "updated_at": now,
        }
        if ticket_id:
            record_kwargs["ticket_id"] = ticket_id
        record = TicketRecord(**record_kwargs)
        self.save_mandate(record.ticket_id, mandate)
        self.save_ticket(record)
        self.append_event(
            record.ticket_id,
            "ticket_created",
            {
                "title": record.title,
                "worker_slug": record.worker_slug,
                "mandate_id": mandate.mandate_id,
                "goal": mandate.goal,
            },
            parent_id=None,
            branch="main",
            git_commit=base_commit,
        )
        return self.get_ticket(record.ticket_id) or record

    def save_mandate(self, ticket_id: str, mandate: TicketMandate) -> None:
        path = self._mandate_path(ticket_id)
        if path.exists():
            raise MandateImmutableError(
                f"Mandate for ticket `{ticket_id}` is immutable and already frozen."
            )
        self._write_json_atomic(path, mandate.model_dump())

    def get_mandate(self, ticket_id: str) -> Optional[TicketMandate]:
        path = self._mandate_path(ticket_id)
        if not path.exists():
            return None
        return TicketMandate.model_validate_json(path.read_text(encoding="utf-8"))

    def save_ticket(self, record: TicketRecord) -> TicketRecord:
        record.updated_at = time.time()
        self._write_json_atomic(self._ticket_path(record.ticket_id), record.model_dump())
        return record

    def get_ticket(self, ticket_id: str) -> Optional[TicketRecord]:
        path = self._ticket_path(ticket_id)
        if not path.exists():
            return None
        return TicketRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def update_ticket_status(
        self,
        ticket_id: str,
        status: TicketStatus,
        *,
        merged_commit: Optional[str] = None,
        rework_count: Optional[int] = None,
        reason: str = "",
    ) -> TicketRecord:
        record = self.get_ticket(ticket_id)
        if record is None:
            raise KeyError(f"Ticket `{ticket_id}` not found")
        old_status = record.status
        record.status = status
        if merged_commit is not None:
            record.merged_commit = merged_commit
        if rework_count is not None:
            record.rework_count = rework_count
        self.save_ticket(record)
        self.append_event(
            ticket_id,
            "status_change",
            {"from": old_status, "to": status, "reason": reason},
            git_commit=merged_commit or "",
        )
        return self.get_ticket(ticket_id) or record

    def list_tickets(
        self,
        *,
        include_terminal: bool = True,
        limit: int = 100,
    ) -> List[TicketRecord]:
        records: List[TicketRecord] = []
        if not self.base_dir.exists():
            return records
        for child in self.base_dir.iterdir():
            if not child.is_dir():
                continue
            ticket_file = child / "ticket.json"
            if not ticket_file.exists():
                continue
            try:
                rec = TicketRecord.model_validate_json(ticket_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not include_terminal and rec.is_terminal:
                continue
            records.append(rec)
        records.sort(key=lambda r: r.updated_at, reverse=True)
        return records[: max(1, limit)]

    def append_event(
        self,
        ticket_id: str,
        kind: EventKind,
        payload: Dict[str, Any],
        *,
        parent_id: Optional[str] = "__HEAD__",
        branch: Optional[str] = None,
        git_commit: str = "",
        update_head: bool = True,
        trace_id: str = "",
        span_id: str = "",
        origin_turn_id: str = "",
        phase: Optional[str] = None,
        outcome: Optional[str] = None,
        pitfall_code: Optional[str] = None,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> TicketEvent:
        record = self.get_ticket(ticket_id)
        if record is None:
            raise KeyError(f"Ticket `{ticket_id}` not found")

        # An omitted branch means "stay on the current event branch", including
        # after fork_from has rewound the head. Legacy rows default to main.
        resolved_branch = branch or record.current_event_branch or "main"
        resolved_parent: Optional[str]
        if parent_id == "__HEAD__":
            resolved_parent = record.head_event_id or None
        else:
            resolved_parent = parent_id

        event = TicketEvent(
            parent_id=resolved_parent,
            branch=resolved_branch,
            kind=kind,
            payload=dict(payload or {}),
            git_commit=git_commit,
            trace_id=trace_id or record.trace_id,
            span_id=span_id,
            origin_turn_id=origin_turn_id or record.origin_turn_id,
            phase=phase,
            outcome=outcome,
            pitfall_code=pitfall_code,
            metrics=dict(metrics or {}),
        )
        events_path = self._events_path(ticket_id)
        events_path.parent.mkdir(parents=True, exist_ok=True)
        with events_path.open("a", encoding="utf-8") as fh:
            fh.write(event.model_dump_json() + "\n")
            fh.flush()

        if update_head:
            record.head_event_id = event.event_id
            record.current_event_branch = resolved_branch
            self.save_ticket(record)
        return event

    def load_events(self, ticket_id: str) -> List[TicketEvent]:
        path = self._events_path(ticket_id)
        if not path.exists():
            return []
        events: List[TicketEvent] = []
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            events.append(TicketEvent.model_validate_json(line))
        return events

    def load_active_branch(
        self,
        ticket_id: str,
        *,
        head_event_id: Optional[str] = None,
    ) -> List[TicketEvent]:
        """Walk parent_id links from head back to root for a clean branch trace.

        Abandoned retry branches remain in events.jsonl for auditing but are
        completely excluded from the reconstructed active branch context.
        """
        events = self.load_events(ticket_id)
        if not events:
            return []
        target_head = head_event_id
        if not target_head:
            record = self.get_ticket(ticket_id)
            target_head = record.head_event_id if record is not None else events[-1].event_id
        by_id = {ev.event_id: ev for ev in events}
        chain: List[TicketEvent] = []
        visited: set[str] = set()
        cursor: Optional[str] = target_head
        while cursor and cursor in by_id and cursor not in visited:
            visited.add(cursor)
            ev = by_id[cursor]
            chain.append(ev)
            cursor = ev.parent_id
        chain.reverse()
        return chain

    def fork_from(
        self,
        ticket_id: str,
        parent_event_id: str,
        *,
        branch: str,
        reason: str = "",
    ) -> TicketRecord:
        """Rewind the ticket's active head to a healthy ancestor node for clean retry."""
        record = self.get_ticket(ticket_id)
        if record is None:
            raise KeyError(f"Ticket `{ticket_id}` not found")
        events = self.load_events(ticket_id)
        if not any(ev.event_id == parent_event_id for ev in events):
            raise KeyError(f"Event `{parent_event_id}` not found in ticket `{ticket_id}`")
        self.append_event(
            ticket_id,
            "status_change",
            {"action": "fork", "from_event": parent_event_id, "branch": branch, "reason": reason},
            parent_id=parent_event_id,
            branch=branch,
            update_head=True,
        )
        return self.get_ticket(ticket_id) or record

    def find_owner_ticket(
        self,
        kind: SubscriptionKind,
        ref: str,
    ) -> Optional[TicketRecord]:
        """Return the active Ticket that holds `mode="owner"` on `(kind, ref)`.

        Strictly ignores terminal tickets and `mode="context"` subscriptions.
        """
        target_ref = str(ref or "").strip()
        if not target_ref:
            return None
        for rec in self.list_tickets(include_terminal=False, limit=200):
            for sub in rec.subscriptions:
                if sub.kind == kind and sub.ref == target_ref and sub.mode == "owner":
                    return rec
        return None
