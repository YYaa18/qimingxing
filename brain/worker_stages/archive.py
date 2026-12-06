from __future__ import annotations

import logging
import re
import time
from typing import Any, Awaitable, Callable, List

from brain.memory.models import BackgroundTaskRecord
from brain.worker import WorkerMandate

logger = logging.getLogger("qimingxing.worker.stages.archive")


async def maybe_archive_wiki(
    *,
    record: BackgroundTaskRecord,
    summary_text: str,
    trace_steps: list,
    verify_ok: bool,
    config: Any,
    backend: Any,
    llm_router: Any,
    wiki_store: Any,
    decision_router: Any,
    emit_status: Callable[[BackgroundTaskRecord], Awaitable[None]],
    record_bg_usage: Callable[..., Awaitable[None]],
) -> None:
    """Optionally compile a verified Worker result into the user's long-term Wiki."""
    mandate = WorkerMandate.from_dict(record.mandate)
    if mandate.surface_write_policy != "direct":
        # Archiving is a persistent Wiki write even though it is not a
        # tool call. Read-only/proposal-only Workers must never trigger it.
        return
    if wiki_store is None or not config.wiki.enabled or not verify_ok:
        return
    if not config.wiki.auto_compile_enabled:
        return
    from brain.wiki.compiler import WikiCompiler

    summary = (summary_text or "").strip()
    if not summary:
        return
    urls = list(dict.fromkeys(re.findall(r"https?://[^\s)\]>]+", summary)))[:5]
    worth = len(summary) >= 200 or bool(urls)
    append_journal = True
    target_topic = "__new_topic__"

    if decision_router is not None and getattr(decision_router, "available", False):
        try:
            topics = await wiki_store.list_pages(kind="topic", limit=30)
            options = ["__new_topic__"] + [
                page["path"][len("topics/") : -3]
                for page in topics
                if page["path"].startswith("topics/") and page["path"].endswith(".md")
            ][:20]
            answers, decision_usage, dec_backend = await decision_router.decide(
                state={
                    "goal": record.goal_prompt[:1500],
                    "summary": summary[:2500],
                    "topics": [
                        {
                            "slug": page["path"][len("topics/") : -3],
                            "title": page["title"],
                            "summary": page["summary"],
                        }
                        for page in topics[:20]
                    ],
                },
                questions={
                    "worth_archiving": {
                        "type": "noul",
                        "question": "Is this task result worth compiling into the long-term wiki?",
                    },
                    "target_topic": {
                        "type": "choice",
                        "question": "Choose the most relevant existing topic, or __new_topic__ if none fits.",
                        "options": options,
                    },
                    "append_journal": {
                        "type": "noul",
                        "question": "Should this task be appended to today's journal?",
                    },
                },
                timeout_sec=min(2.0, config.decision.timeout_sec),
            )
            if decision_usage is not None and (
                int(decision_usage.prompt_tokens or 0)
                + int(decision_usage.completion_tokens or 0)
                > 0
                or float(decision_usage.estimated_cost_cny or 0.0) > 0.0
            ):
                await record_bg_usage(
                    record.source_session_id,
                    record.task_id,
                    [decision_usage],
                    slot="decision",
                )
            if dec_backend != "fast_utility" and answers:
                worth_answer = answers.get("worth_archiving")
                worth = bool(
                    worth_answer and (worth_answer.noul or 0.0) >= config.wiki.write_min_noul
                )
                journal_answer = answers.get("append_journal")
                append_journal = bool(
                    journal_answer
                    and (journal_answer.noul or 0.0) >= config.wiki.journal_min_noul
                )
                target_answer = answers.get("target_topic")
                if target_answer is not None and target_answer.choice:
                    target_topic = target_answer.choice
        except Exception:
            logger.debug("Wiki write gate degraded", exc_info=True)

    if not worth and not append_journal:
        return
    try:
        if worth:
            compiler = WikiCompiler(wiki_store, llm_router)
            result = await compiler.compile_topic(
                goal=record.goal_prompt,
                summary=summary,
                task_id=record.task_id,
                source_urls=urls,
                target_topic=target_topic,
                trace_steps=trace_steps,
                append_journal=append_journal,
            )
            checkpoint = dict(record.checkpoint or {})
            checkpoint["wiki_topic_path"] = result.get("topic_path", "")
            checkpoint["wiki_topic_title"] = result.get("title", "")
            record.checkpoint = checkpoint
            updated = await backend.update_background_task(
                record.task_id,
                checkpoint=checkpoint,
                last_heartbeat_at=time.time(),
            )
            if updated is not None:
                await emit_status(updated)
        elif append_journal:
            await wiki_store.append_journal(
                date=time.strftime("%Y-%m-%d"),
                lines=[f"《{record.title[:80]}》：{summary[:220]}"],
            )
    except Exception:
        logger.warning("Wiki auto-compile failed for %s", record.task_id, exc_info=True)
