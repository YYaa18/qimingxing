from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Optional

from brain.memory.models import new_notice_id
from brain.memory.trigger_store import TriggerRuleRecord
from brain.triggers.guard import EventMandatePolicy, TriggerGuard
from brain.triggers.models import NormalizedTriggerEvent, TriggerDecision
from protocol.models import OutputProactiveNoticePayload

logger = logging.getLogger("qimingxing.triggers.dispatcher")

NoticeCallback = Callable[[OutputProactiveNoticePayload], Awaitable[None]]
SheetRowTriggerCallback = Callable[[str, str, str], Awaitable[Optional[str]]]


class EventDispatcher:
    """Routes verified trigger events to proactive notices, Smart Table rows, or restricted Workers."""

    def __init__(
        self,
        *,
        task_runner: Optional[Any] = None,
        on_notice: Optional[NoticeCallback] = None,
        on_sheet_row_trigger: Optional[SheetRowTriggerCallback] = None,
    ) -> None:
        self.task_runner = task_runner
        self.on_notice = on_notice
        self.on_sheet_row_trigger = on_sheet_row_trigger

    async def dispatch(
        self,
        rule: TriggerRuleRecord,
        event: NormalizedTriggerEvent,
    ) -> TriggerDecision:
        if rule.action_kind == "proactive_notice":
            return await self._dispatch_notice(rule, event)
        if rule.action_kind == "sheet_row":
            return await self._dispatch_sheet_row(rule, event)
        if rule.action_kind == "worker_task":
            return await self._dispatch_worker(rule, event)
        return TriggerDecision(
            event_id=event.event_id,
            trigger_id=rule.trigger_id,
            decision="blocked",
            reason=f"未知的动作类型: {rule.action_kind}",
        )

    async def _dispatch_notice(
        self,
        rule: TriggerRuleRecord,
        event: NormalizedTriggerEvent,
    ) -> TriggerDecision:
        cfg = rule.action_config or {}
        title = str(cfg.get("title") or f"事件触发：{rule.name}").strip()[:120]
        summary_tpl = str(cfg.get("message_template") or "").strip()
        if summary_tpl:
            content = summary_tpl
        else:
            brief = str(
                event.payload.get("summary")
                or event.payload.get("subject")
                or event.payload.get("path")
                or event.payload.get("title")
                or f"{event.connector_id}/{event.event_type}"
            )
            content = f"来源 {event.verified_identity} 触发了规则「{rule.name}」：{brief[:240]}"
        notice = OutputProactiveNoticePayload(
            notice_id=new_notice_id(),
            task_id=rule.trigger_id,
            kind="reminder",
            title=title,
            content=content,
            created_at=datetime.fromtimestamp(time.time()).isoformat(timespec="seconds"),
        )
        sent = False
        if self.on_notice is not None:
            try:
                await self.on_notice(notice)
                sent = True
            except Exception as exc:
                logger.warning("Failed emitting trigger notice (%s): %s", rule.trigger_id, exc)
        return TriggerDecision(
            event_id=event.event_id,
            trigger_id=rule.trigger_id,
            decision="dispatched",
            reason="已发送主动提醒",
            notice_sent=sent,
        )

    async def _dispatch_sheet_row(
        self,
        rule: TriggerRuleRecord,
        event: NormalizedTriggerEvent,
    ) -> TriggerDecision:
        cfg = rule.action_config or {}
        sheet_path = str(cfg.get("sheet_path") or "").strip()
        row_id = str(cfg.get("row_id") or "").strip()
        if not sheet_path or not row_id or self.on_sheet_row_trigger is None:
            return TriggerDecision(
                event_id=event.event_id,
                trigger_id=rule.trigger_id,
                decision="blocked",
                reason="sheet_row 规则缺少 sheet_path/row_id 或未挂载执行器",
            )
        summary = await self.on_sheet_row_trigger(sheet_path, row_id, "event")
        return TriggerDecision(
            event_id=event.event_id,
            trigger_id=rule.trigger_id,
            decision="dispatched",
            reason=str(summary or f"已触发智能表 {sheet_path}#{row_id}"),
        )

    async def _dispatch_worker(
        self,
        rule: TriggerRuleRecord,
        event: NormalizedTriggerEvent,
    ) -> TriggerDecision:
        if self.task_runner is None:
            return TriggerDecision(
                event_id=event.event_id,
                trigger_id=rule.trigger_id,
                decision="blocked",
                reason="BackgroundTaskRunner 未挂载",
            )
        cfg = rule.action_config or {}
        effective_tier = event.trust_tier or rule.trust_tier or "untrusted_external"
        allowed_domains = cfg.get("allowed_domains")
        allowed_plugins = cfg.get("allowed_plugins")
        policy = EventMandatePolicy.for_trust_tier(
            effective_tier,  # type: ignore[arg-type]
            allowed_domains=allowed_domains if isinstance(allowed_domains, list) else None,
            allowed_plugins=allowed_plugins if isinstance(allowed_plugins, list) else None,
        )
        requested_packs = cfg.get("packs")
        writable_paths = cfg.get("writable_paths")
        mandate = policy.apply_to_mandate(
            allowed_packs=requested_packs if isinstance(requested_packs, list) else ["knowledge_wiki"],
            writable_paths=writable_paths if isinstance(writable_paths, list) else [],
            allowed_domains=allowed_domains if isinstance(allowed_domains, list) else None,
        )
        delimited_prompt, nonce = TriggerGuard.build_delimited_prompt(rule, event)
        worker_slug = str(cfg.get("worker_slug") or "general").strip() or "general"
        title = str(cfg.get("title") or f"[事件] {rule.name}").strip()[:120]

        record = await self.task_runner.submit(
            title=title,
            goal_prompt=delimited_prompt,
            packs=mandate.allowed_packs,
            mandate=mandate.to_dict(),
            origin=mandate.origin,
            worker_slug=worker_slug,
        )
        # Attach trigger provenance to checkpoint for audit & 3-strike circuit breaker
        if hasattr(self.task_runner, "attach_trigger_provenance"):
            await self.task_runner.attach_trigger_provenance(
                record.task_id,
                {
                    "trigger_id": rule.trigger_id,
                    "event_id": event.event_id,
                    "connector_id": event.connector_id,
                    "event_type": event.event_type,
                    "trust_tier": effective_tier,
                    "verified_identity": event.verified_identity,
                    "nonce": nonce,
                    "approval_ttl_sec": int(rule.approval_ttl_sec),
                },
            )
        return TriggerDecision(
            event_id=event.event_id,
            trigger_id=rule.trigger_id,
            decision="dispatched",
            reason=f"已提交受限后台 Worker（{effective_tier}）",
            linked_task_id=record.task_id,
        )
