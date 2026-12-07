from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from brain.llm_router import LLMCompletionResult
from brain.memory.models import UsageLedgerRecord
from brain.wiki.store import RevisionConflictError, WikiStore, compute_body_revision

logger = logging.getLogger("qimingxing.wiki.organizer")

_AI_START = "<!-- ai-start -->"
_AI_END = "<!-- ai-end -->"
_HUMAN_START = "<!-- human-notes -->"
_MAX_EVENT_CHARS = 3000
_MAX_DIARY_CHARS = 12000
_MAX_TOPIC_CHARS = 16000
_MAX_SOURCE_URLS = 5


@dataclass(frozen=True)
class WikiEvent:
    event_key: str
    kind: str
    ref_id: str
    session_id: str
    occurred_at: float
    title: str
    content: str
    source_urls: tuple[str, ...] = ()


def _local_date(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp)).strftime("%Y-%m-%d")


def _slugify(title: str) -> str:
    words = re.findall(r"[^\W_]+", str(title or "").lower(), flags=re.UNICODE)
    slug = "-".join(words)[:64].strip("-")
    if slug:
        return slug
    return "topic-" + hashlib.sha1(str(title or "").encode("utf-8")).hexdigest()[:10]


def _source_id(url: str, event_key: str) -> str:
    digest = hashlib.sha256(f"{url}|{event_key}".encode("utf-8")).hexdigest()[:12]
    return f"src_{digest}"


def _extract_urls(text: str) -> tuple[str, ...]:
    urls = re.findall(r"https?://[^\s)\]>\"']+", str(text or ""))
    return tuple(dict.fromkeys(urls))[:_MAX_SOURCE_URLS]


def _parse_json_object(raw: str) -> Dict[str, Any]:
    text = str(raw or "").strip()
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict) and ("diary" in value or "topics" in value):
            return value
    raise ValueError("Wiki organizer output contains no diary/topics JSON object")


def _split_human_notes(body: str) -> tuple[str, str]:
    index = body.find(_HUMAN_START)
    if index < 0:
        return body.rstrip(), ""
    return body[:index].rstrip(), body[index:].strip()


def _merge_ai_section(existing: str, ai_markdown: str) -> str:
    base, human = _split_human_notes(existing)
    ai_markdown = ai_markdown.replace(_AI_START, "").replace(_AI_END, "").split(_HUMAN_START, 1)[0].strip()
    section = f"{_AI_START}\n{ai_markdown}\n{_AI_END}"
    start = base.find(_AI_START)
    end = base.rfind(_AI_END) if start >= 0 else -1
    if start >= 0 and end >= start:
        merged = base[:start].rstrip() + "\n\n" + section + base[end + len(_AI_END):].lstrip("\n")
    else:
        merged = (base.rstrip() + "\n\n" if base.strip() else "") + section
    if human:
        merged += "\n\n" + human
    return merged.strip() + "\n"


def _clean_tags(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    tags: List[str] = []
    for item in raw[:8]:
        tag = str(item or "").strip()[:32]
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _string_list(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if str(item)]


class WikiOrganizerService:
    """Serial, durable AI writer for daily journals and reusable topic pages."""

    def __init__(
        self,
        *,
        backend: Any,
        llm_router: Any,
        wiki_store: WikiStore,
        config: Any,
        batch_size: int = 2,
        poll_interval_sec: float = 2.0,
    ) -> None:
        self.backend = backend
        self.llm_router = llm_router
        self.wiki_store = wiki_store
        self.config = config
        self.batch_size = max(1, int(batch_size))
        self.poll_interval_sec = max(0.2, float(poll_interval_sec))
        self._task: Optional[asyncio.Task[None]] = None
        self._wake = asyncio.Event()
        self._stopping = False

    @property
    def available(self) -> bool:
        return all(
            hasattr(self.backend, name)
            for name in (
                "enqueue_wiki_organize_event",
                "claim_wiki_organize_batch",
                "complete_wiki_organize_batch",
                "fail_wiki_organize_batch",
            )
        )

    async def start(self) -> None:
        if not self.available or self._task is not None:
            return
        await self.backend.recover_wiki_organize_events()
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name="qmx-wiki-organizer")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def enqueue(
        self,
        *,
        event_key: str,
        kind: str,
        ref_id: str,
        session_id: str = "",
        occurred_at: Optional[float] = None,
        run_mode: str = "prod",
    ) -> bool:
        if not self.available:
            return False
        if not getattr(self.config.wiki, "enabled", False):
            return False
        if not getattr(self.config.wiki, "auto_compile_enabled", False):
            return False
        if str(run_mode or "prod") != "prod":
            return False
        if str(session_id or "").startswith(("l2_eval", "test", "eval")):
            return False
        inserted = await self.backend.enqueue_wiki_organize_event(
            event_key=event_key,
            kind=kind,
            ref_id=ref_id,
            session_id=session_id,
            occurred_at=occurred_at,
            run_mode=run_mode,
        )
        if inserted:
            self._wake.set()
        return inserted

    async def _run(self) -> None:
        while not self._stopping:
            try:
                batch = await self.backend.claim_wiki_organize_batch(self.batch_size)
            except Exception as exc:
                logger.warning("Wiki organizer claim failed: %s", exc)
                await asyncio.sleep(self.poll_interval_sec)
                continue
            if not batch:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval_sec)
                except asyncio.TimeoutError:
                    pass
                continue
            keys = [str(row["event_key"]) for row in batch]
            try:
                await self._process_batch(batch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Wiki organizer batch failed: %s", exc)
                await self.backend.fail_wiki_organize_batch(keys, error=str(exc))
            else:
                await self.backend.complete_wiki_organize_batch(keys)

    async def _load_events(self, rows: Sequence[Dict[str, Any]]) -> List[WikiEvent]:
        events: List[WikiEvent] = []
        for row in rows:
            kind = str(row.get("kind") or "")
            ref_id = str(row.get("ref_id") or "")
            session_id = str(row.get("session_id") or "")
            occurred_at = float(row.get("occurred_at") or time.time())
            if kind == "turn":
                messages = await self.backend.get_messages(session_id, limit=80)
                matched = [m for m in messages if str(m.turn_id) == ref_id]
                if not matched:
                    continue
                user_text = "\n".join(str(m.content or "") for m in matched if m.role == "user")
                assistant_text = "\n".join(str(m.content or "") for m in matched if m.role == "assistant")
                content = f"用户：{user_text}\n助手：{assistant_text}".strip()
                title = user_text[:80] or "对话"
                if len(content) < 20:
                    continue
                events.append(
                    WikiEvent(
                        event_key=str(row["event_key"]),
                        kind=kind,
                        ref_id=ref_id,
                        session_id=session_id,
                        occurred_at=occurred_at,
                        title=title,
                        content=content[:_MAX_EVENT_CHARS],
                        source_urls=_extract_urls(assistant_text),
                    )
                )
            elif kind == "worker":
                task = await self.backend.get_background_task(ref_id)
                if task is None or task.status != "completed":
                    continue
                summary = str(task.result_summary or "").strip()
                if not summary:
                    continue
                content = f"任务目标：{task.goal_prompt}\n结果：{summary}"
                events.append(
                    WikiEvent(
                        event_key=str(row["event_key"]),
                        kind=kind,
                        ref_id=ref_id,
                        session_id=session_id,
                        occurred_at=occurred_at,
                        title=str(task.title or task.goal_prompt[:80]),
                        content=content[:_MAX_EVENT_CHARS],
                        source_urls=_extract_urls(summary),
                    )
                )
        return events

    async def _process_batch(self, rows: Sequence[Dict[str, Any]]) -> None:
        events = await self._load_events(rows)
        if not events:
            return
        by_date: Dict[str, List[WikiEvent]] = {}
        for event in events:
            by_date.setdefault(_local_date(event.occurred_at), []).append(event)
        for date, dated_events in sorted(by_date.items()):
            await self._organize_date(date, dated_events)

    async def _organize_date(self, date: str, events: Sequence[WikiEvent]) -> None:
        topic_pages = await self.wiki_store.list_pages(kind="topic", limit=30)
        candidates = [page for page in topic_pages if not page.get("private")]
        candidate_paths = {str(page.get("path") or "") for page in candidates}
        diary_path = f"Journal/{date[:4]}/{date}.md"
        diary: Optional[Dict[str, Any]] = None
        try:
            diary = await self.wiki_store.read_page(diary_path)
            if diary.get("private"):
                diary = None
        except FileNotFoundError:
            pass

        candidate_cards = [
            {
                "path": page.get("path"),
                "title": page.get("title"),
                "summary": page.get("summary"),
                "tags": page.get("tags") or [],
            }
            for page in candidates[:20]
        ]
        selected_bodies: Dict[str, Dict[str, Any]] = {}
        for page in candidates[:1]:
            try:
                selected_bodies[str(page["path"])] = await self.wiki_store.read_page(str(page["path"]))
            except FileNotFoundError:
                continue

        event_payload = [
            {
                "event_id": event.event_key,
                "kind": event.kind,
                "title": event.title,
                "content": str(event.content)[:1000],
                "source_urls": list(event.source_urls),
            }
            for event in events
        ]
        allowed_urls = {url for event in events for url in event.source_urls}
        allowed_event_ids = {event.event_key for event in events}
        prompt = self._build_prompt(
            date=date,
            events=event_payload,
            diary=diary,
            topic_cards=candidate_cards,
            topic_bodies=selected_bodies,
        )
        result = await self.llm_router.complete_with_tools(
            [{"role": "user", "content": prompt}],
            [],
            profile_name="@slot:fast_utility",
            thinking_effort="low",
        )
        await self._record_usage(result, events)
        parsed = _parse_json_object(result.content or "")
        await self._apply_result(
            date,
            parsed,
            events,
            allowed_event_ids=allowed_event_ids,
            allowed_urls=allowed_urls,
            candidate_paths=candidate_paths,
            diary=diary,
        )

    def _build_prompt(
        self,
        *,
        date: str,
        events: List[Dict[str, Any]],
        diary: Optional[Dict[str, Any]],
        topic_cards: List[Dict[str, Any]],
        topic_bodies: Dict[str, Dict[str, Any]],
    ) -> str:
        payload = {
            "date": date,
            "events": events,
            "existing_diary": (
                {
                    "path": diary.get("path"),
                    "revision": diary.get("revision"),
                    "markdown": str(diary.get("markdown") or "")[:1500],
                }
                if diary
                else None
            ),
            "topic_candidates": topic_cards,
            "selected_topic_bodies": [
                {
                    "path": path,
                    "revision": page.get("revision"),
                    "markdown": str(page.get("markdown") or "")[:1200],
                }
                for path, page in topic_bodies.items()
            ],
        }
        return (
            "你是启明星的 AI 知识整理员。根据新增事件，更新当天日记并创建或合并可复用主题。\n"
            "只输出一个 JSON 对象，不要 Markdown 代码围栏。格式：\n"
            '{"diary":{"date":"YYYY-MM-DD","markdown":"...","event_ids":[]},'
            '"topics":[{"action":"create|merge|skip","target_path":"",'
            '"title":"","summary":"","tags":[],"markdown":"","source_urls":[],"event_ids":[]}]}\n'
            "要求：日记按天整合，不重复罗列；主题必须提炼可复用知识，不复制原始工具日志；"
            "无值得沉淀的内容可返回 skip。只能引用输入中的 event_id 和 http/https source_url；"
            "merge 的 target_path 必须来自 topic_candidates。不要输出任意文件路径。\n\n"
            + json.dumps(payload, ensure_ascii=False)
        )

    async def _record_usage(self, result: LLMCompletionResult, events: Sequence[WikiEvent]) -> None:
        usage = result.usage
        if int(usage.prompt_tokens or 0) + int(usage.completion_tokens or 0) <= 0:
            return
        await self.backend.add_usage_record(
            UsageLedgerRecord(
                session_id=events[0].session_id if events else "",
                turn_id=f"wiki_organize_{int(time.time() * 1000)}",
                profile=str(usage.profile or ""),
                provider=str(usage.provider or ""),
                slot="wiki_organize",
                model=str(usage.model or ""),
                prompt_tokens=int(usage.prompt_tokens or 0),
                prompt_cache_hit_tokens=int(usage.cached_input_tokens or usage.prompt_cache_hit_tokens or 0),
                cached_input_tokens=int(usage.cached_input_tokens or usage.prompt_cache_hit_tokens or 0),
                completion_tokens=int(usage.completion_tokens or 0),
                estimated_cost_cny=float(usage.estimated_cost_cny or 0.0),
            )
        )

    async def _apply_result(
        self,
        date: str,
        parsed: Dict[str, Any],
        events: Sequence[WikiEvent],
        *,
        allowed_event_ids: set[str],
        allowed_urls: set[str],
        candidate_paths: set[str],
        diary: Optional[Dict[str, Any]],
    ) -> None:
        diary_payload = parsed.get("diary")
        if isinstance(diary_payload, dict):
            diary_date = str(diary_payload.get("date") or "")
            markdown = str(diary_payload.get("markdown") or "").strip()
            event_ids = _string_list(diary_payload.get("event_ids"))
            if diary_date == date and markdown and len(markdown) <= _MAX_DIARY_CHARS:
                if any(event_id not in allowed_event_ids for event_id in event_ids):
                    raise ValueError("Diary references unknown event ids")
                await self._write_diary(date, markdown, event_ids, diary)

        topics = parsed.get("topics")
        if not isinstance(topics, list):
            return
        for item in topics[:_MAX_SOURCE_URLS]:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action") or "").strip()
            if action == "skip":
                continue
            if action not in ("create", "merge"):
                raise ValueError("Unsupported topic action")
            title = str(item.get("title") or "").strip()[:120]
            markdown = str(item.get("markdown") or "").strip()
            summary = str(item.get("summary") or "").strip()[:300]
            tags = _clean_tags(item.get("tags"))
            event_ids = _string_list(item.get("event_ids"))
            if not title or not markdown or len(markdown) > _MAX_TOPIC_CHARS:
                raise ValueError("Invalid topic title/markdown")
            if any(event_id not in allowed_event_ids for event_id in event_ids):
                raise ValueError("Topic references unknown event ids")
            source_urls = [
                str(value)
                for value in _string_list(item.get("source_urls"))[:_MAX_SOURCE_URLS]
                if str(value) in allowed_urls
            ]
            if action == "merge":
                target = str(item.get("target_path") or "").strip()
                if target not in candidate_paths:
                    raise ValueError("Topic merge target is not an allowed candidate")
                await self._merge_topic(target, title, summary, tags, markdown, event_ids, source_urls)
            else:
                path = f"topics/{_slugify(title)}.md"
                try:
                    await self._merge_topic(path, title, summary, tags, markdown, event_ids, source_urls)
                except FileNotFoundError:
                    await self._create_topic(path, title, summary, tags, markdown, event_ids, source_urls)

    async def _write_diary(
        self,
        date: str,
        markdown: str,
        event_ids: List[str],
        existing: Optional[Dict[str, Any]],
    ) -> None:
        path = f"Journal/{date[:4]}/{date}.md"
        if existing is None:
            body = markdown
            await self.wiki_store.write_page(
                path,
                body,
                frontmatter={
                    "title": f"{date} 日记",
                    "tags": ["journal", "ai"],
                    "managed_by": "ai",
                    "source_event_ids": event_ids,
                    "updated_at": date,
                },
            )
            return
        body = _merge_ai_section(str(existing.get("markdown") or ""), markdown)
        try:
            await self.wiki_store.update_page(
                path,
                body,
                base_revision=str(existing.get("revision") or ""),
                title=f"{date} 日记",
                tags=["journal", "ai"],
            )
        except RevisionConflictError:
            latest = await self.wiki_store.read_page(path)
            body = _merge_ai_section(str(latest.get("markdown") or ""), markdown)
            await self.wiki_store.update_page(
                path,
                body,
                base_revision=str(latest.get("revision") or ""),
                title=f"{date} 日记",
                tags=["journal", "ai"],
            )

    async def _create_topic(
        self,
        path: str,
        title: str,
        summary: str,
        tags: List[str],
        markdown: str,
        event_ids: List[str],
        source_urls: List[str],
    ) -> None:
        await self._write_sources(source_urls, event_ids)
        body = _merge_ai_section("", markdown)
        await self.wiki_store.write_page(
            path,
            body,
            frontmatter={
                "title": title,
                "summary": summary,
                "tags": ["ai", *tags],
                "managed_by": "ai",
                "source_event_ids": event_ids,
                "source_urls": source_urls,
                "updated_at": _local_date(time.time()),
            },
        )

    async def _merge_topic(
        self,
        path: str,
        title: str,
        summary: str,
        tags: List[str],
        markdown: str,
        event_ids: List[str],
        source_urls: List[str],
    ) -> None:
        page = await self.wiki_store.read_page(path)
        if page.get("private"):
            raise ValueError("Private topics cannot be modified")
        await self._write_sources(source_urls, event_ids)
        body = _merge_ai_section(str(page.get("markdown") or ""), markdown)
        try:
            await self.wiki_store.update_page(
                path,
                body,
                base_revision=str(page.get("revision") or ""),
                title=title or str(page.get("title") or ""),
                tags=list(dict.fromkeys([*(page.get("tags") or []), "ai", *tags])),
            )
        except RevisionConflictError:
            latest = await self.wiki_store.read_page(path)
            body = _merge_ai_section(str(latest.get("markdown") or ""), markdown)
            await self.wiki_store.update_page(
                path,
                body,
                base_revision=str(latest.get("revision") or ""),
                title=title or str(latest.get("title") or ""),
                tags=list(dict.fromkeys([*(latest.get("tags") or []), "ai", *tags])),
            )

    async def _write_sources(self, source_urls: List[str], event_ids: List[str]) -> None:
        date = _local_date(time.time())
        for url in source_urls:
            event_key = event_ids[0] if event_ids else ""
            path = f"sources/{date[:4]}/{date[5:7]}/{_source_id(url, event_key)}.md"
            try:
                await self.wiki_store.read_page(path)
                continue
            except FileNotFoundError:
                pass
            await self.wiki_store.write_page(
                path,
                f"# 来源 {url}\n\n- URL: {url}\n- 事件: {', '.join(event_ids)}\n",
                frontmatter={"title": url[:120], "source_url": url, "tags": ["source"]},
            )
