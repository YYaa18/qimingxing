from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from brain.memory.trigger_store import (
    TriggerEventRecord,
    TriggerRuleRecord,
    new_event_id,
)
from brain.triggers.adapters.base import EventSourceAdapter
from brain.triggers.models import NormalizedTriggerEvent

logger = logging.getLogger("qimingxing.triggers.email_poll")

# Callback contract: (cursor, limit) -> (list_of_email_dicts, next_cursor)
EmailFetchCallback = Callable[
    [Optional[str], int], Awaitable[Tuple[List[Dict[str, Any]], Optional[str]]]
]


def _rule_has_sender_allowlist(rule: TriggerRuleRecord) -> bool:
    # Runtime filtering reads only filter_config. Accepting source_config here
    # would create a fail-open path where creation succeeds but every sender passes.
    raw = (rule.filter_config or {}).get("allow_senders")
    return isinstance(raw, list) and any(str(item).strip() for item in raw)


class EmailPollAdapter(EventSourceAdapter):
    """Cursor-backed incremental email poller with strict fail-closed allowlist.

    Security invariants (ADR-0005):
    - Every emitted event is hard-pinned to `trust_tier="untrusted_external"` (T3).
    - Any `worker_task` rule without a non-empty `allow_senders` allowlist fails
      closed (`decision="blocked"`) and never dispatches a Worker.
    - Cursor advances only after batch processing completes so restarts never
      replay already-seen messages and transient fetch errors never skip mail.
    """

    def __init__(
        self,
        engine: Any,
        *,
        connector_id: str = "email_gmail",
        fetch_new_emails: Optional[EmailFetchCallback] = None,
        poll_interval_sec: float = 45.0,
        batch_limit: int = 20,
        redact: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.engine = engine
        self.connector_id = str(connector_id).strip().lower()
        self.fetch_new_emails = fetch_new_emails
        self.poll_interval_sec = max(10.0, float(poll_interval_sec))
        self.batch_limit = max(1, min(100, int(batch_limit)))
        self._redact = redact or (lambda value: value)
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()

    @property
    def is_configured(self) -> bool:
        return self.fetch_new_emails is not None

    async def start(self) -> None:
        if not self.is_configured:
            logger.info(
                "EmailPollAdapter (%s) running in standby mode (no fetch provider attached)",
                self.connector_id,
            )
            return
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "EmailPollAdapter poll failed (isolated): %s",
                    self._redact(str(exc)),
                )
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self.poll_interval_sec
                )
            except asyncio.TimeoutError:
                continue

    async def poll_once(self, *, now: Optional[float] = None) -> Dict[str, int]:
        """Poll incremental emails for all active email rules and return outcome counts."""
        counts = {"dispatched": 0, "blocked": 0, "filtered": 0, "deduped": 0}
        if not self.is_configured or self.fetch_new_emails is None:
            return counts

        current = now if now is not None else time.time()
        rules: List[TriggerRuleRecord] = await self.engine.backend.list_trigger_rules(
            connector_id=self.connector_id,
            event_type="email.received",
            status="active",
        )
        if not rules:
            return counts

        for rule in rules:
            cursor = await self.engine.backend.get_trigger_cursor(rule.trigger_id)
            emails, next_cursor = await self.fetch_new_emails(cursor, self.batch_limit)

            for mail in emails or []:
                msg_id = str(
                    mail.get("message_id") or mail.get("id") or mail.get("uid") or ""
                ).strip()
                if not msg_id:
                    continue
                sender = str(mail.get("sender") or mail.get("from") or "").strip().lower()
                event = NormalizedTriggerEvent(
                    connector_id=self.connector_id,
                    event_type="email.received",
                    trigger_id=rule.trigger_id,
                    dedup_key=f"email:{msg_id}",
                    verified_identity=sender or "unknown_sender",
                    payload={
                        "message_id": msg_id,
                        "sender": sender,
                        "subject": str(mail.get("subject") or ""),
                        "body": str(
                            mail.get("body")
                            or mail.get("html")
                            or mail.get("text")
                            or ""
                        ),
                        "received_at": mail.get("received_at") or current,
                    },
                    trust_tier="untrusted_external",
                    received_at=current,
                )

                # Fail-closed gate: worker_task email rules MUST specify allow_senders
                if rule.action_kind == "worker_task" and not _rule_has_sender_allowlist(rule):
                    await self.engine.backend.record_trigger_event_if_new(
                        TriggerEventRecord(
                            event_id=new_event_id(),
                            trigger_id=rule.trigger_id,
                            dedup_key=f"{rule.trigger_id}:{event.dedup_key}",
                            payload_sha256=event.payload_sha256(),
                            trust_tier="untrusted_external",
                            decision="blocked",
                            reason="邮件触发 Worker 必须配置发件人白名单（fail-closed）",
                            created_at=current,
                        )
                    )
                    counts["blocked"] += 1
                    continue

                decisions = await self.engine.ingest(event, now=current)
                for d in decisions:
                    if d.decision in counts:
                        counts[d.decision] += 1

            if next_cursor and next_cursor != cursor:
                await self.engine.backend.set_trigger_cursor(rule.trigger_id, str(next_cursor))

        return counts
