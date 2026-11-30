from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from brain.wiki.store import WikiStore, split_frontmatter


def _slugify(text: str) -> str:
    source = (text or "").strip().lower()
    ascii_words = re.findall(r"[a-z0-9]+", source)
    if ascii_words:
        slug = "-".join(ascii_words)[:48].strip("-")
        if slug:
            return slug
    digest = hashlib.sha1(source.encode("utf-8")).hexdigest()[:10]
    return f"topic-{digest}"


def _date_heading(now: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now or time.time()))


def _source_id(url: str, task_id: str) -> str:
    digest = hashlib.sha1(f"{url}|{task_id}".encode("utf-8")).hexdigest()[:12]
    return f"src_{digest}"


def _human_notes(body: str) -> tuple[str, str]:
    start = body.find("<!-- human-notes -->")
    if start < 0:
        return body, ""
    return body[:start].rstrip(), body[start:].strip()


class WikiCompiler:
    """Deterministic offline compiler for task results -> topics/journal/sources."""

    def __init__(self, store: WikiStore, llm_router: Any = None) -> None:
        self.store = store
        self.llm_router = llm_router

    async def compile_topic(
        self,
        *,
        goal: str,
        summary: str,
        task_id: str = "",
        source_urls: Sequence[str] = (),
        target_topic: str = "",
        trace_steps: Sequence[Any] = (),
        now: Optional[float] = None,
        append_journal: bool = True,
    ) -> Dict[str, Any]:
        goal = " ".join(str(goal or "").split())
        summary = " ".join(str(summary or "").split())
        target = str(target_topic or "").strip()
        if target in ("", "__new_topic__"):
            slug = _slugify(goal)
            topic_path = f"topics/{slug}.md"
        else:
            topic_path = (
                target if target.startswith("topics/") else f"topics/{target}"
            )
            if not topic_path.endswith(".md"):
                topic_path += ".md"
        date = _date_heading(now)

        source_paths: List[str] = []
        urls = [str(url).strip() for url in source_urls if str(url).strip()]
        for url in dict.fromkeys(urls):
            sid = _source_id(url, task_id)
            source_path = f"sources/{date[:4]}/{date[5:7]}/{sid}.md"
            body = (
                f"# 来源 {url}\n\n"
                f"- URL: {url}\n"
                f"- 任务: `{task_id or 'unknown'}`\n"
                f"- 收录时间: {date}\n\n"
                f"## 摘录\n\n{summary[:2000]}\n"
            )
            await self.store.write_page(
                source_path,
                body,
                frontmatter={
                    "title": url[:120],
                    "source_url": url,
                    "task_id": task_id,
                    "tags": ["source"],
                },
            )
            source_paths.append(source_path)
        if not source_paths and task_id:
            sid = _source_id("", task_id)
            source_path = f"sources/{date[:4]}/{date[5:7]}/{sid}.md"
            await self.store.write_page(
                source_path,
                (
                    f"# 任务 {task_id}\n\n- 任务: `{task_id}`\n"
                    f"- 收录时间: {date}\n\n## 摘录\n\n{summary[:2000]}\n"
                ),
                frontmatter={
                    "title": goal[:120] or f"任务 {task_id}",
                    "task_id": task_id,
                    "tags": ["source"],
                },
            )
            source_paths.append(source_path)

        existing_meta: Dict[str, Any] = {}
        existing_body = ""
        try:
            page = await self.store.read_page(topic_path)
            existing_meta = dict(page.get("frontmatter") or {})
            existing_body = str(page.get("markdown") or "")
            if page.get("private"):
                return {
                    "topic_path": topic_path,
                    "title": page.get("title") or goal[:80],
                    "skipped_private": True,
                    "source_paths": source_paths,
                }
        except FileNotFoundError:
            pass

        base, human = _human_notes(existing_body)
        steps = [
            str(getattr(step, "summary", "") or "").strip()
            for step in trace_steps
            if str(getattr(step, "summary", "") or "").strip()
        ][-5:]
        lines = [f"## {date} 更新", "", f"- 目标：{goal[:300]}"]
        if summary:
            lines.append(f"- 结论：{summary[:1200]}")
        if steps:
            lines.append("- 关键步骤：")
            lines.extend(f"  - {step[:220]}" for step in steps)
        if source_paths:
            lines.append("- 来源：")
            lines.extend(f"  - [[{path}]]" for path in source_paths)
        section = "\n".join(lines).strip()
        body = (base.rstrip() + "\n\n" + section).strip() + "\n"
        if human:
            body += "\n" + human + "\n"

        title = str(existing_meta.get("title") or goal[:80] or "未命名主题")
        meta = dict(existing_meta)
        meta.update(
            {
                "title": title,
                "summary": summary[:240],
                "tags": list(
                    dict.fromkeys(
                        [*(meta.get("tags") or []), "task-compiled"]
                    )
                )[:12],
                "updated_at": date,
            }
        )
        result = await self.store.write_page(
            topic_path, body, frontmatter=meta
        )
        journal_path = ""
        if summary and append_journal:
            journal = await self.store.append_journal(
                date=date,
                lines=[f"《{goal[:80]}》：{summary[:220]}"],
                links=[topic_path],
            )
            journal_path = journal["path"]
        return {
            "topic_path": result["path"],
            "title": result["title"],
            "source_paths": source_paths,
            "journal_path": journal_path,
        }
