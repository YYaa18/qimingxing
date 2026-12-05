from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional

from protocol.models import TaskWatchdogAlertPayload

from brain.memory.models import BackgroundTaskRecord
from brain.telemetry.digest import build_model_trace_digest
from brain.watchdog import SemanticWatchdog, WatchdogDecision

logger = logging.getLogger("qimingxing.worker.watchdog")


class WatchdogMixin:
    """Watchdog loop + decisions (moved verbatim from BackgroundTaskRunner)."""

    async def start_watchdog(self) -> None:
        if not self.config.background_tasks.watchdog_enabled:
            return
        if self._watchdog_task is not None and not self._watchdog_task.done():
            return
        self._watchdog_stop.clear()
        self._watchdog_task = asyncio.create_task(self._watchdog_loop())
        logger.info(
            "SemanticWatchdog started (interval=%.1fs)",
            self.config.background_tasks.watchdog_interval_sec,
        )

    async def stop_watchdog(self) -> None:
        self._watchdog_stop.set()
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            try:
                await self._watchdog_task
            except asyncio.CancelledError:
                pass
            self._watchdog_task = None

    async def _watchdog_loop(self) -> None:
        interval = max(5.0, float(self.config.background_tasks.watchdog_interval_sec))
        while not self._watchdog_stop.is_set():
            try:
                await self.watchdog_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Watchdog tick degraded: %s", exc)
            try:
                await asyncio.wait_for(self._watchdog_stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue

    async def watchdog_tick(self, *, now: Optional[float] = None) -> List[WatchdogDecision]:
        """Run one zero-token rule screening + semantic verdict pass."""
        decisions: List[WatchdogDecision] = []
        active = await self.backend.list_background_tasks(limit=200)
        for record in active:
            if record.status not in ("planning", "running", "verifying"):
                continue
            decision = await self.watchdog.evaluate(record, now=now)
            decisions.append(decision)
            if decision.action == "continue":
                continue
            await self._apply_watchdog_decision(record, decision)
        return decisions

    async def _trace_avoidance_brief(self, record: BackgroundTaskRecord) -> str:
        service = getattr(self, "trace_query_service", None)
        if service is None:
            return ""
        trace_id = str((record.checkpoint or {}).get("trace_id") or "")
        if not trace_id:
            return ""
        try:
            trace = await asyncio.wait_for(
                service.get_trace(trace_id, include_abandoned=True, limit=200),
                timeout=0.2,
            )
            return build_model_trace_digest(
                trace.get("spans") or [], budget_tokens=800, focus="pitfalls"
            )
        except Exception:
            logger.debug("Trace avoidance brief unavailable for %s", record.task_id, exc_info=True)
            return ""

    async def _apply_watchdog_decision(
        self,
        record: BackgroundTaskRecord,
        decision: WatchdogDecision,
    ) -> None:
        task_id = record.task_id
        state = dict(record.watchdog_state or {})
        state["last_check_at"] = time.time()
        state["last_action"] = decision.action
        state["last_reason"] = decision.reason
        if decision.cooldown_sec:
            state["cooldown_until"] = time.time() + decision.cooldown_sec

        if decision.action == "nudge":
            state["nudge_count"] = int(state.get("nudge_count") or 0) + 1
            brief = await self._trace_avoidance_brief(record)
            await self.backend.add_task_inbox(
                task_id,
                sender="watchdog",
                content=(
                    "【Watchdog 纠偏】" + (decision.reason or "当前路径没有进展。")
                    + " 如果任务有执行计划，请先调用 plan_update 修订当前里程碑"
                    "（标记 blocked 或调整状态）再换方法；若被环境或权限卡住，"
                    "请直接说明阻塞点，不要重复同一调用。"
                    + (f"\n\n【前情避坑简报】\n{brief}" if brief else "")
                ),
            )
            await self.backend.update_background_task(
                task_id,
                status="running",
                current_step="Watchdog 已注入纠偏提示",
                watchdog_state=state,
                last_heartbeat_at=time.time(),
            )
        elif decision.action == "escalate":
            state["escalated"] = True
            state["block_reason"] = decision.reason
            # Pause at the next step boundary until the user sends a followup.
            resume = self._resume_events.get(task_id)
            if resume is not None:
                resume.clear()
            await self.backend.update_background_task(
                task_id,
                status="waiting_input",
                current_step="Watchdog：等待主人补充环境或决策",
                watchdog_state=state,
                last_heartbeat_at=time.time(),
            )
        elif decision.action == "abort":
            state["aborted"] = True
            state["block_reason"] = decision.reason
            await self.backend.update_background_task(
                task_id,
                status="failed",
                current_step="Watchdog 已中止无解循环",
                result_summary=(decision.reason or "任务已停止")[:120],
                error_message=(decision.reason or "Watchdog 判定任务无解")[:500],
                watchdog_state=state,
                last_heartbeat_at=time.time(),
                finished_at=time.time(),
            )
            cancel_ev = self._cancel_events.get(task_id)
            if cancel_ev is not None:
                cancel_ev.set()
            task = self._tasks.get(task_id)
            if task is not None and not task.done():
                task.cancel()

        updated = await self.backend.get_background_task(task_id)
        if updated is not None:
            await self._emit_status(updated)
        await self._emit_watchdog_alert(task_id, decision)

    async def _emit_watchdog_alert(
        self, task_id: str, decision: WatchdogDecision
    ) -> None:
        if self.on_watchdog_alert is None:
            return
        try:
            await self.on_watchdog_alert(
                TaskWatchdogAlertPayload(
                    task_id=task_id,
                    action=decision.action,
                    reason=decision.reason,
                )
            )
        except Exception:
            logger.debug("Failed emitting watchdog alert for %s", task_id)

    async def _record_watchdog_decision_usage(
        self,
        signals: Dict[str, Any],
        usage: Any,
    ) -> None:
        if usage is None:
            return
        if (
            int(getattr(usage, "prompt_tokens", 0) or 0)
            + int(getattr(usage, "completion_tokens", 0) or 0)
            <= 0
            and float(getattr(usage, "estimated_cost_cny", 0.0) or 0.0) <= 0.0
        ):
            return
        record_fn = getattr(self, "_record_bg_usage", None)
        backend = getattr(self, "backend", None)
        if record_fn is None or backend is None:
            return
        task_id = str(signals.get("task_id") or "").strip()
        session_id = str(signals.get("session_id") or "").strip()
        try:
            if not session_id and task_id and hasattr(backend, "get_background_task"):
                rec = await backend.get_background_task(task_id)
                if rec is not None:
                    session_id = str(rec.source_session_id or "")
            await record_fn(session_id, task_id, [usage], slot="decision")
        except Exception:
            logger.debug("Failed recording watchdog decision usage", exc_info=True)

    async def _semantic_watchdog_verdict(self, signals: Dict[str, Any]) -> str:
        """Ask the fast utility slot only after a rule hit.

        Mock/offline routing is skipped so unit tests and local no-key setups
        never make surprise network calls.
        """
        try:
            cur = self.llm_router.get_profile()
            if cur.provider == "mock":
                return ""
        except Exception:
            return ""

        decision_router = getattr(self, "decision_router", None)
        if (
            decision_router is not None
            and getattr(decision_router, "available", False)
        ):
            try:
                answers, usage, _backend = await decision_router.decide(
                    state=signals,
                    questions={
                        "action": {
                            "type": "choice",
                            "question": (
                                "Choose the best next action for this "
                                "stalled background task."
                            ),
                            "options": [
                                "continue",
                                "nudge",
                                "escalate",
                                "abort",
                            ],
                        },
                        "stalled": {
                            "type": "noul",
                            "question": (
                                "Is the worker stuck in a non-productive "
                                "loop?"
                            ),
                        },
                    },
                    timeout_sec=self.config.decision.timeout_sec,
                )
                await self._record_watchdog_decision_usage(signals, usage)
                action_answer = answers.get("action")
                action = (
                    str(action_answer.choice or "").strip().lower()
                    if action_answer is not None
                    else ""
                )
                if action not in ("continue", "nudge", "escalate", "abort"):
                    action = "continue"
                confidence = float(
                    action_answer.confidence if action_answer is not None else 0.0
                )
                if confidence < self.config.decision.watchdog_min_confidence:
                    return json.dumps(
                        {
                            "action": "continue",
                            "reason": (
                                "决策层置信度不足，保守继续观察"
                                f"（{confidence:.2f}）"
                            ),
                        },
                        ensure_ascii=False,
                    )
                stalled = answers.get("stalled")
                stalled_noul = (
                    float(stalled.noul)
                    if stalled is not None and stalled.noul is not None
                    else 0.0
                )
                return json.dumps(
                    {
                        "action": action,
                        "reason": (
                            f"决策层判断 action={action}, "
                            f"confidence={confidence:.2f}, "
                            f"stalled={stalled_noul:.2f}"
                        ),
                    },
                    ensure_ascii=False,
                )
            except Exception as exc:
                logger.debug("Decision watchdog path degraded: %s", exc)

        if not self.config.has_explicit_routing:
            return ""
        prompt = (
            "你是启明星后台 Worker 的语义看门狗。根据目标与最近信号判断 Worker 是否仍值得继续。\n"
            '只输出 JSON：{"action":"continue|nudge|escalate|abort","reason":"一句话中文理由"}。\n'
            "continue=复杂但合理；nudge=局部死胡同可换思路；escalate=需要用户决策或环境缺失；"
            "abort=确认无解死循环。\n"
            f"目标: {str(signals.get('goal') or '')[:500]}\n"
            f"信号: {json.dumps(signals, ensure_ascii=False)[:1800]}"
        )
        try:
            chunks: List[str] = []
            async for token in self.llm_router.stream_chat(
                [{"role": "user", "content": prompt}],
                profile_name="@slot:fast_utility",
                json_mode=True,
            ):
                chunks.append(token)
                if sum(len(c) for c in chunks) > 1200:
                    break
            return "".join(chunks)
        except Exception as exc:
            logger.debug("Watchdog semantic call failed: %s", exc)
            return ""

