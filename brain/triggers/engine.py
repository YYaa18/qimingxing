from __future__ import annotations

import logging
import time
from dataclasses import replace
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.memory.models import new_notice_id
from brain.memory.trigger_store import (
    TriggerEventRecord,
    TriggerRuleRecord,
    new_event_id,
)
from brain.triggers.dispatcher import EventDispatcher, NoticeCallback, SheetRowTriggerCallback
from brain.triggers.guard import TriggerGuard
from brain.triggers.models import NormalizedTriggerEvent, TriggerDecision
from protocol.models import OutputProactiveNoticePayload

logger = logging.getLogger("qimingxing.triggers.engine")

_CIRCUIT_BREAKER_REJECTION_LIMIT = 3


class EventTriggerEngine:
    """Coordinates event adapters, 4-stage TriggerGuard, SQLite dedup, and dispatch."""

    def __init__(
        self,
        backend: Any,
        *,
        task_runner: Optional[Any] = None,
        on_notice: Optional[NoticeCallback] = None,
        on_sheet_row_trigger: Optional[SheetRowTriggerCallback] = None,
        dispatcher: Optional[EventDispatcher] = None,
    ) -> None:
        self.backend = backend
        self.on_notice = on_notice
        self.dispatcher = dispatcher or EventDispatcher(
            task_runner=task_runner,
            on_notice=on_notice,
            on_sheet_row_trigger=on_sheet_row_trigger,
        )
        self._adapters: Dict[str, Any] = {}
        self._started = False

    def register_adapter(self, name: str, adapter: Any) -> None:
        self._adapters[str(name)] = adapter

    def get_adapter(self, name: str) -> Optional[Any]:
        return self._adapters.get(str(name))

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        for name, adapter in self._adapters.items():
            try:
                await adapter.start()
            except Exception as exc:
                logger.warning("Trigger adapter '%s' failed to start (isolated): %s", name, exc)

    async def stop(self) -> None:
        self._started = False
        for name, adapter in self._adapters.items():
            try:
                await adapter.stop()
            except Exception as exc:
                logger.debug("Trigger adapter '%s' stop degraded: %s", name, exc)

    async def reload_adapters(self) -> None:
        for name, adapter in self._adapters.items():
            reloader = getattr(adapter, "reload_rules", None)
            if callable(reloader):
                try:
                    await reloader()
                except Exception as exc:
                    logger.warning("Trigger adapter '%s' reload failed: %s", name, exc)

    async def ingest(
        self,
        event: NormalizedTriggerEvent,
        *,
        now: Optional[float] = None,
    ) -> List[TriggerDecision]:
        current = now if now is not None else time.time()
        rules: List[TriggerRuleRecord] = []
        if event.trigger_id:
            rule = await self.backend.get_trigger_rule(event.trigger_id)
            if rule is not None:
                rules = [rule]
        else:
            rules = await self.backend.list_trigger_rules(
                connector_id=event.connector_id,
                event_type=event.event_type,
                status="active",
            )

        decisions: List[TriggerDecision] = []
        for rule in rules:
            decisions.append(await self._process_rule(rule, event, now=current))
        return decisions

    async def _process_rule(
        self,
        rule: TriggerRuleRecord,
        event: NormalizedTriggerEvent,
        *,
        now: float,
    ) -> TriggerDecision:
        # One source event may fan out to multiple rules; each persisted dispatch
        # record needs its own event_id while dedup_key remains rule-scoped.
        ev_id = new_event_id()
        scoped_event = replace(event, event_id=ev_id)
        scoped_dedup = f"{rule.trigger_id}:{event.dedup_key}"

        # 1. Rate-limit & status gate
        recent_1h = await self.backend.count_recent_dispatched_events(
            rule.trigger_id, since_ts=now - 3600.0
        )
        ok_rate, rate_reason = TriggerGuard.check_rate_limit(
            rule, recent_dispatched_1h=recent_1h, now=now
        )
        if not ok_rate:
            return TriggerDecision(
                event_id=ev_id,
                trigger_id=rule.trigger_id,
                decision="rate_limited",
                reason=rate_reason,
                http_status=429,
            )

        # 2. 0-Token deterministic filter
        ok_filter, filter_reason = TriggerGuard.matches_deterministic_filter(rule, event)
        if not ok_filter:
            return TriggerDecision(
                event_id=ev_id,
                trigger_id=rule.trigger_id,
                decision="filtered",
                reason=filter_reason,
                http_status=200,
            )

        # 3. Atomic SQLite deduplication
        inserted, existing = await self.backend.record_trigger_event_if_new(
            TriggerEventRecord(
                event_id=ev_id,
                trigger_id=rule.trigger_id,
                dedup_key=scoped_dedup,
                payload_sha256=event.payload_sha256(),
                trust_tier=event.trust_tier or rule.trust_tier,
                decision="dispatched",
                reason="processing",
                created_at=now,
            )
        )
        if not inserted:
            return TriggerDecision(
                event_id=existing.event_id,
                trigger_id=rule.trigger_id,
                decision="deduped",
                reason="命中幂等去重键，跳过重复执行",
                linked_task_id=existing.linked_task_id,
                http_status=200,
            )

        # 4. Dispatch to notice / sheet / restricted Worker
        decision = await self.dispatcher.dispatch(rule, scoped_event)
        await self.backend.update_trigger_event_outcome(
            ev_id,
            decision=decision.decision,
            reason=decision.reason,
            linked_task_id=decision.linked_task_id,
        )
        if decision.decision == "dispatched":
            await self.backend.update_trigger_rule_status(
                rule.trigger_id, last_triggered_at=now
            )
        return decision

    async def handle_approval_outcome(
        self, trigger_id: str, *, approved: bool
    ) -> Optional[TriggerRuleRecord]:
        """Track consecutive approval rejections and trip circuit breaker at 3."""
        rule = await self.backend.get_trigger_rule(trigger_id)
        if rule is None:
            return None
        if approved:
            return await self.backend.update_trigger_rule_status(
                trigger_id, consecutive_rejections=0
            )
        new_count = int(rule.consecutive_rejections) + 1
        new_status = (
            "paused" if new_count >= _CIRCUIT_BREAKER_REJECTION_LIMIT else rule.status
        )
        updated = await self.backend.update_trigger_rule_status(
            trigger_id,
            status=new_status,
            consecutive_rejections=new_count,
        )
        if new_status == "paused" and self.on_notice is not None:
            try:
                await self.on_notice(
                    OutputProactiveNoticePayload(
                        notice_id=new_notice_id(),
                        task_id=trigger_id,
                        kind="reminder",
                        title=f"自动化规则已自动暂停：{rule.name}",
                        content=(
                            f"规则「{rule.name}」触发的审批已连续 {new_count} 次被拒绝，"
                            "为防止提示词注入或误触发，已自动暂停该规则。请收紧白名单或改为仅提醒模式。"
                        ),
                        created_at=datetime.fromtimestamp(time.time()).isoformat(
                            timespec="seconds"
                        ),
                    )
                )
            except Exception as exc:
                logger.warning("Failed emitting circuit-breaker notice: %s", exc)
        return updated
