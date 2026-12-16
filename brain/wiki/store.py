from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import yaml

from brain.config_models import WikiConfig
from brain.memory.models import tokenize_query_for_fts

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_LINK_RE = re.compile(r"\[\[([^\]\n]+)\]\]")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)
_AUTO_DOC_STEM_RE = re.compile(r"^doc-\d{8}-\d{6}(?:-[0-9a-f]{4,8})?$", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_UNTITLED_LABELS = frozenset({"未命名文档", "无标题文档", "untitled"})
_SAFE_PAGE_ROOTS = ("docs", "topics", "Journal", "sources")
_ASSET_EXT_TYPES: Dict[str, str] = {
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".gif": "image",
    ".webp": "image",
    ".svg": "image",
    ".heic": "image",
    ".mp3": "audio",
    ".m4a": "audio",
    ".wav": "audio",
    ".ogg": "audio",
    ".aac": "audio",
    ".flac": "audio",
    ".mp4": "video",
    ".mov": "video",
    ".webm": "video",
    ".m4v": "video",
}
_MAX_ASSET_BYTES = 50 * 1024 * 1024
_WIKI_ASCII_TERM_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]*")
_WIKI_CJK_STOP_RE = re.compile(r"[的了在是和与把请帮我这那里到给个]+")
_WIKI_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def _extract_wiki_query_terms(query: str) -> Tuple[List[str], List[str]]:
    ascii_terms: List[str] = []
    seen_ascii: set[str] = set()
    for match in _WIKI_ASCII_TERM_RE.finditer(query):
        token = match.group(0).lower().strip("._-")
        if len(token) >= 2 and token not in seen_ascii:
            seen_ascii.add(token)
            ascii_terms.append(token)

    cjk_bigrams: List[str] = []
    seen_cjk: set[str] = set()
    cleaned = _WIKI_CJK_STOP_RE.sub(" ", query)
    for match in _WIKI_CJK_RUN_RE.finditer(cleaned):
        run = match.group(0)
        if len(run) == 1:
            if not ascii_terms and run not in seen_cjk:
                seen_cjk.add(run)
                cjk_bigrams.append(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                if bg not in seen_cjk:
                    seen_cjk.add(bg)
                    cjk_bigrams.append(bg)
    return ascii_terms, cjk_bigrams


def _wiki_page_matches_query(
    query: str,
    ascii_terms: List[str],
    cjk_bigrams: List[str],
    haystack: str,
) -> bool:
    if query.lower() in haystack:
        return True
    total = len(ascii_terms) + len(cjk_bigrams)
    if total == 0:
        return True
    ascii_hits = sum(1 for tok in ascii_terms if tok in haystack)
    cjk_hits = sum(1 for bg in cjk_bigrams if bg in haystack)
    if ascii_terms and ascii_hits == 0:
        if not cjk_bigrams:
            return False
        # Require strong CJK coverage if explicit ASCII tokens did not appear.
        required = max(3, int(len(cjk_bigrams) * 0.5 + 0.999))
        return cjk_hits >= required
    hits = ascii_hits + cjk_hits
    if hits == 0:
        return False
    if total <= 3:
        return True
    return (hits / total) >= 0.30 or (ascii_hits >= 1 and hits >= 2)


_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _upsert_markdown_section(
    body: str,
    heading: str,
    section_markdown: str,
) -> Tuple[str, str]:
    """Replace or insert a Markdown section by heading while ignoring fenced code blocks."""
    raw_heading = str(heading or "").strip()
    m_target = _ATX_HEADING_RE.match(raw_heading)
    if m_target:
        target_level = len(m_target.group(1))
        target_title = m_target.group(2).strip()
    else:
        target_level = 2
        target_title = raw_heading.lstrip("#").strip()
    if not target_title:
        raise ValueError("heading 不能为空")

    heading_line = f"{'#' * target_level} {target_title}"
    clean_content = str(section_markdown or "").strip()
    first_line = clean_content.splitlines()[0].strip() if clean_content else ""
    m_first = _ATX_HEADING_RE.match(first_line)
    if m_first and m_first.group(2).strip().lower() == target_title.lower():
        replacement_block = clean_content
    else:
        replacement_block = f"{heading_line}\n\n{clean_content}" if clean_content else f"{heading_line}\n"

    lines = (body or "").splitlines()
    in_fence = False
    fence_char = ""
    start_idx = -1
    matched_level = target_level

    for idx, line in enumerate(lines):
        m_fence = _FENCE_RE.match(line)
        if m_fence:
            marker = m_fence.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if in_fence:
            continue
        m_h = _ATX_HEADING_RE.match(line)
        if m_h and m_h.group(2).strip().lower() == target_title.lower():
            start_idx = idx
            matched_level = len(m_h.group(1))
            break

    if start_idx < 0:
        prefix = (body or "").rstrip()
        combined = f"{prefix}\n\n{replacement_block}\n" if prefix else f"{replacement_block}\n"
        return combined, "inserted"

    end_idx = len(lines)
    in_fence = False
    fence_char = ""
    for idx in range(start_idx + 1, len(lines)):
        line = lines[idx]
        m_fence = _FENCE_RE.match(line)
        if m_fence:
            marker = m_fence.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if in_fence:
            continue
        m_h = _ATX_HEADING_RE.match(line)
        if m_h and len(m_h.group(1)) <= matched_level:
            end_idx = idx
            break

    rep_lines = replacement_block.splitlines()
    if end_idx < len(lines):
        rep_lines.append("")
    new_lines = lines[:start_idx] + rep_lines + lines[end_idx:]
    return "\n".join(new_lines).rstrip() + "\n", "updated"


def _kind_for_path(rel: str) -> str:
    if rel.startswith("docs/"):
        return "doc"
    if rel.startswith("topics/"):
        return "topic"
    if rel.startswith("Journal/"):
        return "journal"
    return "source"


def _origin(meta: Dict[str, Any], rel: str) -> str:
    raw = str((meta or {}).get("origin") or "").strip().lower()
    if raw in ("user", "ai", "system"):
        return raw
    return "user" if rel.startswith("docs/") else "ai"


def _now() -> float:
    return time.time()


class RevisionConflictError(Exception):
    """Raised when an optimistic-locked Wiki update does not match disk revision."""

    def __init__(self, path: str, current_revision: str) -> None:
        self.path = path
        self.current_revision = current_revision
        super().__init__(
            f"Revision conflict on {path} (current_revision={current_revision})"
        )


def compute_body_revision(body: str) -> str:
    """Return the canonical 12-char lowercase hex SHA-256 revision for body Markdown."""
    normalized = str(body or "").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def split_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    match = _FRONTMATTER_RE.match(text or "")
    if not match:
        return {}, text or ""
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, (text or "")[match.end() :]


def render_frontmatter(meta: Dict[str, Any], body: str) -> str:
    clean = {
        key: value
        for key, value in (meta or {}).items()
        if value is not None and value != "" and value != []
    }
    if not clean:
        return body.strip() + "\n"
    dumped = yaml.safe_dump(clean, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{dumped}\n---\n\n{body.strip()}\n"


def _clean_heading_or_line(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _LINK_RE.sub(lambda m: m.group(1).split("|")[-1].strip(), text)
    text = re.sub(r"^[\s>#*\-+•\d.)]+", "", text)
    text = re.sub(r"[`*_~]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _derive_body_title(body: str) -> str:
    text = str(body or "")
    if not text.strip():
        return ""

    # 1. Prefer the first meaningful Markdown heading (skip placeholder "未命名文档" if content follows)
    headings = [m.group(1).strip() for m in _HEADING_RE.finditer(text)]
    non_placeholder_heading = next(
        (h for h in headings if h and h.lower() not in _UNTITLED_LABELS),
        "",
    )
    if non_placeholder_heading:
        return _clean_heading_or_line(non_placeholder_heading)[:120]

    # 2. Fall back to the first meaningful prose line (skip code fences, hr, bare images)
    in_fence = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if stripped in ("---", "***", "___") or stripped.startswith("!["):
            continue
        if stripped.startswith("#"):
            cand = _clean_heading_or_line(stripped)
            if cand and cand.lower() not in _UNTITLED_LABELS:
                return cand[:120]
            continue
        cleaned = _clean_heading_or_line(stripped)
        if cleaned and cleaned.lower() not in _UNTITLED_LABELS:
            return cleaned[:36]

    if headings:
        return headings[0][:120]
    return ""


def _title(meta: Dict[str, Any], body: str, fallback: str) -> str:
    body_title = _derive_body_title(body)
    meta_title = str((meta or {}).get("title") or "").strip()
    if meta_title and (meta_title.lower() not in _UNTITLED_LABELS or not body_title):
        return meta_title[:120]
    if body_title:
        return body_title
    clean_fallback = str(fallback or "").strip()
    if not clean_fallback or _AUTO_DOC_STEM_RE.match(clean_fallback):
        return "未命名文档"
    return clean_fallback


def _summary(meta: Dict[str, Any], body: str) -> str:
    value = str(meta.get("summary") or "").strip()
    if value:
        return value[:240]
    lines = [
        line.strip()
        for line in (body or "").splitlines()
        if line.strip() and not line.lstrip().startswith(("#", "[[", "- ", "* "))
    ]
    return (lines[0] if lines else "")[:240]


def _tags(meta: Dict[str, Any]) -> List[str]:
    raw = meta.get("tags") or []
    if not isinstance(raw, list):
        raw = [raw]
    return [str(item).strip() for item in raw if str(item).strip()][:12]


class WikiStore:
    """Markdown-first local wiki with disposable SQLite FTS/link indexes."""

    def __init__(
        self,
        config: WikiConfig,
        backend: Optional[Any] = None,
        *,
        root_dir: Optional[Path | str] = None,
        redact: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.config = config
        self.backend = backend
        self.root = Path(
            root_dir if root_dir is not None else config.root_dir
        ).expanduser().resolve()
        self._redact = redact or (lambda text: text)

    # ---------------------------------------------------------------- paths
    def ensure(self) -> None:
        for name in (*_SAFE_PAGE_ROOTS, "assets", ".qimingxing"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        index = self.root / "index.md"
        if not index.exists():
            index.write_text("# Wiki\n\n", encoding="utf-8")

    def _path(self, relative: str, *, must_exist: bool = False) -> Path:
        raw = str(relative or "").strip().replace("\\", "/").lstrip("/")
        parts = [part for part in raw.split("/") if part]
        if not parts or any(part in (".", "..") for part in parts):
            raise ValueError("非法 Wiki 路径")
        target = (self.root / Path(*parts)).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError("Wiki 路径越界")
        probe = target
        while probe != self.root:
            if probe.is_symlink():
                raise ValueError("Wiki 路径包含符号链接")
            probe = probe.parent
        if must_exist and not target.is_file():
            raise FileNotFoundError(f"Wiki 页面不存在: {relative}")
        return target

    def _relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    def _atomic_write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    # ----------------------------------------------------------- read model
    async def list_pages(
        self,
        *,
        kind: str = "topic",
        tag: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        self.ensure()
        base = {
            "doc": self.root / "docs",
            "topic": self.root / "topics",
            "journal": self.root / "Journal",
            "source": self.root / "sources",
        }.get(str(kind or "topic").strip().lower())
        if base is None or not base.exists():
            return []
        items: List[Dict[str, Any]] = []
        for path in base.rglob("*.md"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except OSError:
                continue
            meta, body = split_frontmatter(text)
            tags = _tags(meta)
            if tag and str(tag).strip() not in tags:
                continue
            rel = self._relative(path)
            try:
                updated = path.stat().st_mtime
            except OSError:
                updated = 0.0
            items.append(
                {
                    "path": rel,
                    "title": _title(meta, body, path.stem),
                    "kind": str(kind).lower(),
                    "origin": _origin(meta, rel),
                    "summary": _summary(meta, body),
                    "tags": tags,
                    "updated_at": updated,
                    "private": bool(meta.get("private", False)),
                    "link_count": int(meta.get("link_count") or 0),
                }
            )
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return items[: max(1, int(limit))]

    async def _enrich_neighbor(
        self, entry: Dict[str, Any], other: str
    ) -> None:
        """Attach display metadata so the UI never has to show raw link paths."""
        if other.startswith("skill:"):
            skill_id = other.split(":", 1)[1].strip()
            if (
                not skill_id
                or self.backend is None
                or not hasattr(self.backend, "get_skill")
            ):
                return
            try:
                skill = await self.backend.get_skill(skill_id)
            except Exception:
                return
            if skill is None:
                return
            entry["title"] = skill.name
            entry["summary"] = skill.trigger_intent
            entry["anti_patterns"] = list(skill.anti_patterns)
            entry["pack_tags"] = list(skill.pack_tags)
            return
        if other.startswith("pitfall:"):
            entry["title"] = other.split(":", 1)[1].strip()
            return
        try:
            target = self._path(other)
            if not target.is_file():
                return
            meta, body = split_frontmatter(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return
        entry["title"] = _title(meta, body, target.stem)

    async def read_page(self, path: str) -> Dict[str, Any]:
        self.ensure()
        target = self._path(path, must_exist=True)
        text = target.read_text(encoding="utf-8-sig")
        meta, body = split_frontmatter(text)
        rel = self._relative(target)
        neighbors: Dict[str, List[Dict[str, Any]]] = {
            "topics": [],
            "sources": [],
            "pitfalls": [],
        }
        if self.backend is not None and hasattr(self.backend, "wiki_links_for"):
            try:
                links = await self.backend.wiki_links_for(rel, direction="both", limit=50)
            except Exception:
                links = []
            for link in links:
                other = (
                    link["dst_path"]
                    if link["src_path"] == rel
                    else link["src_path"]
                )
                entry = {
                    "path": other,
                    "relation": link["relation"],
                    "weight": link["weight"],
                }
                await self._enrich_neighbor(entry, other)
                if other.startswith(("topics/", "docs/")):
                    neighbors["topics"].append(entry)
                elif other.startswith("sources/"):
                    neighbors["sources"].append(entry)
                else:
                    neighbors["pitfalls"].append(entry)
        return {
            "path": rel,
            "title": _title(meta, body, target.stem),
            "kind": _kind_for_path(rel),
            "origin": _origin(meta, rel),
            "summary": _summary(meta, body),
            "tags": _tags(meta),
            "markdown": body,
            "revision": compute_body_revision(body),
            "raw": text,
            "frontmatter": meta,
            "private": bool(meta.get("private", False)),
            "file_url": target.as_uri(),
            "neighbors": neighbors,
        }

    async def search(self, query: str, *, limit: int = 30) -> List[Dict[str, Any]]:
        self.ensure()
        query = (query or "").strip()
        if not query:
            return []
        ascii_terms, cjk_bigrams = _extract_wiki_query_terms(query)
        paths: List[str] = []
        scores: Dict[str, float] = {}
        expr = tokenize_query_for_fts(query)
        fts_limit = max(limit * 3, 30)
        if self.backend is not None and hasattr(self.backend, "search_wiki"):
            try:
                hits = await self.backend.search_wiki(expr, limit=fts_limit)
            except Exception:
                hits = []
            for path, score in hits:
                paths.append(path)
                scores[path] = score

        results: List[Dict[str, Any]] = []
        seen_paths: set[str] = set()
        for rel in paths:
            if rel in seen_paths:
                continue
            try:
                page = await self.read_page(rel)
            except Exception:
                continue
            body = page["markdown"]
            haystack = f"{page['title']}\n{rel}\n{body}".lower()
            if not _wiki_page_matches_query(query, ascii_terms, cjk_bigrams, haystack):
                continue
            seen_paths.add(rel)
            pos = body.lower().find(query.lower())
            snippet = body[max(0, pos - 60) : pos + 180] if pos >= 0 else page["title"]
            results.append(
                {
                    "path": rel,
                    "title": page["title"],
                    "kind": page["kind"],
                    "origin": page.get("origin", _origin({}, rel)),
                    "summary": " ".join(snippet.split())[:240],
                    "score": scores.get(rel, 0.0),
                }
            )
            if len(results) >= limit:
                return results

        if not results:
            lowered = query.lower()
            for base in (self.root / "docs", self.root / "topics", self.root / "Journal", self.root / "sources"):
                if not base.exists():
                    continue
                for path in base.rglob("*.md"):
                    if path.is_symlink():
                        continue
                    try:
                        text = path.read_text(encoding="utf-8-sig")
                    except OSError:
                        continue
                    if lowered in text.lower():
                        rel = self._relative(path)
                        if rel in seen_paths:
                            continue
                        seen_paths.add(rel)
                        try:
                            page = await self.read_page(rel)
                        except Exception:
                            continue
                        body = page["markdown"]
                        pos = body.lower().find(lowered)
                        snippet = body[max(0, pos - 60) : pos + 180] if pos >= 0 else page["title"]
                        results.append(
                            {
                                "path": rel,
                                "title": page["title"],
                                "kind": page["kind"],
                                "origin": page.get("origin", _origin({}, rel)),
                                "summary": " ".join(snippet.split())[:240],
                                "score": 1.0,
                            }
                        )
                        if len(results) >= limit:
                            return results
        return results

    async def neighbors(self, path: str, *, limit: int = 50) -> List[Dict[str, Any]]:
        rel = self._relative(self._path(path))
        if self.backend is None or not hasattr(self.backend, "wiki_links_for"):
            return []
        return await self.backend.wiki_links_for(rel, direction="both", limit=limit)

    # ---------------------------------------------------------- write model
    def _links(self, body: str) -> List[Tuple[str, str, float]]:
        out: List[Tuple[str, str, float]] = []
        seen: set[Tuple[str, str]] = set()
        for match in _LINK_RE.finditer(body or ""):
            raw = match.group(1).split("|", 1)[0].strip()
            if not raw or raw.startswith(("http://", "https://")):
                continue
            if raw.startswith("skill:"):
                relation = "uses_skill"
            elif raw.startswith("pitfall:"):
                relation = "avoids_pitfall"
            elif raw.startswith("sources/"):
                relation = "derived_from"
            else:
                relation = "mentions"
            key = (raw, relation)
            if key in seen:
                continue
            seen.add(key)
            out.append((raw, relation, 1.0))
        return out

    async def write_page(
        self,
        path: str,
        body: str,
        *,
        frontmatter: Optional[Dict[str, Any]] = None,
        private: Optional[bool] = None,
    ) -> Dict[str, Any]:
        self.ensure()
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(frontmatter or {})
        if private is not None:
            meta["private"] = bool(private)
        clean_body = self._redact(str(body or "")).strip() + "\n"
        text = render_frontmatter(meta, clean_body)
        self._atomic_write(target, text)
        rel = self._relative(target)
        if self.backend is not None:
            if hasattr(self.backend, "upsert_wiki_page"):
                await self.backend.upsert_wiki_page(
                    rel, _title(meta, clean_body, target.stem), clean_body
                )
            if hasattr(self.backend, "replace_wiki_links"):
                await self.backend.replace_wiki_links(rel, self._links(clean_body))
        self._rebuild_index()
        return {
            "path": rel,
            "title": _title(meta, clean_body, target.stem),
            "private": bool(meta.get("private", False)),
            "revision": compute_body_revision(clean_body),
        }

    async def update_page(
        self,
        path: str,
        markdown: str,
        *,
        base_revision: Optional[str] = None,
        title: Optional[str] = None,
        tags: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Update an existing Wiki page body while preserving YAML frontmatter.

        Enforces optimistic concurrency when `base_revision` is provided,
        raising `RevisionConflictError` on mismatch.
        """
        self.ensure()
        target = self._path(path, must_exist=True)
        rel = self._relative(target)
        existing_text = target.read_text(encoding="utf-8-sig")
        meta, existing_body = split_frontmatter(existing_text)
        current_revision = compute_body_revision(existing_body)

        expected = str(base_revision or "").strip()
        if expected and expected != current_revision:
            raise RevisionConflictError(rel, current_revision)

        updated_meta = dict(meta)
        if title is not None:
            clean_title = str(title).strip()
            if clean_title:
                updated_meta["title"] = clean_title
            else:
                updated_meta.pop("title", None)
        else:
            # If user edited or removed the document's heading in body, don't let a stale
            # frontmatter title (like "未命名文档" or the previous heading) lock the title.
            old_meta_title = str(updated_meta.get("title") or "").strip()
            old_body_title = _derive_body_title(existing_body)
            new_body_title = _derive_body_title(markdown)
            if old_meta_title and (
                old_meta_title.lower() in _UNTITLED_LABELS
                or (old_body_title and old_meta_title == old_body_title and new_body_title != old_body_title)
            ):
                updated_meta.pop("title", None)
        if tags is not None:
            clean_tags = [str(t).strip() for t in tags if str(t).strip()]
            if clean_tags:
                updated_meta["tags"] = clean_tags
            else:
                updated_meta.pop("tags", None)

        normalized_body = str(markdown or "").replace("\r\n", "\n").replace("\r", "\n")
        clean_body = self._redact(normalized_body).strip()
        clean_body = (clean_body + "\n") if clean_body else "\n"
        self._atomic_write(target, render_frontmatter(updated_meta, clean_body))

        if self.backend is not None:
            if hasattr(self.backend, "upsert_wiki_page"):
                await self.backend.upsert_wiki_page(
                    rel, _title(updated_meta, clean_body, target.stem), clean_body
                )
            if hasattr(self.backend, "replace_wiki_links"):
                await self.backend.replace_wiki_links(rel, self._links(clean_body))
        self._rebuild_index()
        return await self.read_page(rel)

    async def create_page(
        self,
        title: str = "",
        *,
        kind: str = "doc",
        markdown: str = "",
        tags: Optional[Sequence[str]] = None,
        origin: str = "",
    ) -> Dict[str, Any]:
        """Create a new local Markdown page without overwriting existing files."""
        self.ensure()
        clean_kind = str(kind or "doc").strip().lower()
        if clean_kind not in ("doc", "topic", "journal", "source"):
            raise ValueError(f"Unsupported wiki kind: {clean_kind}")
        clean_origin = str(origin or "").strip().lower()
        if clean_origin not in ("user", "ai", "system"):
            clean_origin = "user" if clean_kind == "doc" else "ai"

        clean_title = str(title or "").strip()
        date_str = time.strftime("%Y-%m-%d", time.localtime(_now()))
        year = date_str[:4]
        month = date_str[5:7]

        if clean_kind == "journal":
            rel = f"Journal/{year}/{date_str}.md"
            target = self._path(rel)
            if target.exists():
                return await self.read_page(rel)
            heading = clean_title or date_str
            body = str(markdown or "").strip() or f"# {heading}\n\n"
            meta: Dict[str, Any] = {
                "tags": list(tags) if tags else ["journal"],
                "origin": clean_origin,
            }
            await self.write_page(rel, body, frontmatter=meta)
            return await self.read_page(rel)

        slug_words = re.findall(r"[a-z0-9\u4e00-\u9fff]+", clean_title.lower())
        slug_base = "-".join(slug_words)[:40].strip("-")
        if not slug_base:
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(_now()))
            slug_base = f"doc-{stamp}"

        if clean_kind == "doc":
            prefix = "docs"
        elif clean_kind == "source":
            prefix = f"sources/{year}/{month}"
        else:
            prefix = "topics"
        candidate = f"{prefix}/{slug_base}.md"
        if self._path(candidate).exists():
            suffix = hashlib.sha1(f"{slug_base}-{time.time_ns()}".encode("utf-8")).hexdigest()[:6]
            candidate = f"{prefix}/{slug_base}-{suffix}.md"

        raw_markdown = str(markdown or "").strip()
        if raw_markdown:
            body = raw_markdown
        elif clean_title:
            body = f"# {clean_title}\n\n"
        else:
            # Leave blank docs body-empty so Live Word renders a placeholder H1
            # without forcing users to backspace literal "未命名文档" text.
            body = "\n"
        meta = {"origin": clean_origin}
        clean_tags = [str(t).strip() for t in (tags or ()) if str(t).strip()]
        if clean_tags:
            meta["tags"] = clean_tags

        await self.write_page(candidate, body, frontmatter=meta)
        return await self.read_page(candidate)

    async def update_doc_section(
        self,
        path: str,
        *,
        mode: str = "upsert_section",
        markdown: str = "",
        heading: str = "",
    ) -> Dict[str, Any]:
        """Progressively update an existing Smart Document under `docs/` without touching private pages."""
        self.ensure()
        clean_path = str(path or "").strip()
        if clean_path and "/" not in clean_path and clean_path.lower().endswith(".md"):
            clean_path = f"docs/{clean_path}"
        target = self._path(clean_path, must_exist=True)
        rel = self._relative(target)
        if not rel.startswith("docs/") or target.suffix.lower() != ".md":
            raise ValueError(f"wiki_update_doc 仅允许更新 docs/ 下的智能文档: {rel}")

        page = await self.read_page(rel)
        if page.get("private"):
            raise PermissionError(
                f"文档 `{rel}` 已标记为 private，禁止直接覆盖；请改用 doc_propose_diff 提交修订建议。"
            )

        clean_mode = str(mode or "upsert_section").strip().lower()
        body = str(page.get("markdown") or "")
        clean_md = str(markdown or "").strip()

        if clean_mode == "upsert_section":
            if not str(heading or "").strip():
                raise ValueError("mode=upsert_section 必须提供 heading 参数")
            updated_body, action = _upsert_markdown_section(body, heading, clean_md)
        elif clean_mode == "append":
            if not clean_md:
                raise ValueError("mode=append 时 markdown 不能为空")
            base = body.rstrip()
            updated_body = f"{base}\n\n{clean_md}\n" if base else f"{clean_md}\n"
            action = "appended"
        elif clean_mode == "replace":
            if not clean_md:
                raise ValueError("mode=replace 时 markdown 不能为空")
            updated_body = f"{clean_md}\n"
            action = "replaced"
        else:
            raise ValueError(f"不支持的 mode: {mode}（仅支持 upsert_section / append / replace）")

        saved = await self.write_page(
            rel,
            updated_body,
            frontmatter=dict(page.get("frontmatter") or {}),
        )
        return {
            "path": saved["path"],
            "title": saved["title"],
            "revision": saved["revision"],
            "mode": clean_mode,
            "heading": str(heading or "").strip(),
            "action": action,
            "file_url": str(saved.get("file_url") or target.as_uri()),
        }

    async def delete_page(self, path: str) -> Dict[str, Any]:
        """Move a local Markdown page inside safe page roots into .trash and clean indexes."""
        self.ensure()
        target = self._path(path, must_exist=True)
        rel = self._relative(target)
        first_segment = rel.split("/", 1)[0]
        if first_segment not in _SAFE_PAGE_ROOTS or target.suffix.lower() != ".md":
            raise ValueError(f"不允许删除受保护路径: {rel}")
        trash_dir = (self.root / ".trash").resolve()
        trash_dir.mkdir(parents=True, exist_ok=True)
        trashed = trash_dir / f"{target.stem}.{int(time.time() * 1000)}.md"
        os.replace(target, trashed)
        if self.backend is not None:
            if hasattr(self.backend, "delete_wiki_page"):
                await self.backend.delete_wiki_page(rel)
            elif hasattr(self.backend, "replace_wiki_links"):
                await self.backend.replace_wiki_links(rel, [])
        self._rebuild_index()
        return {
            "deleted": True,
            "path": rel,
            "trashed_path": trashed.relative_to(self.root).as_posix(),
        }

    def list_trash(self) -> List[Dict[str, Any]]:
        """List soft-deleted Markdown pages currently in ``wiki/.trash``."""
        self.ensure()
        trash_dir = (self.root / ".trash").resolve()
        if not trash_dir.is_dir():
            return []
        items: List[Dict[str, Any]] = []
        for path in trash_dir.glob("*.md"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
                deleted_at = path.stat().st_mtime
            except OSError:
                continue
            meta, body = split_frontmatter(text)
            stem = re.sub(r"\.\d{10,16}$", "", path.stem) or path.stem
            items.append(
                {
                    "kind": "doc",
                    "trash_name": path.name,
                    "title": _title(meta, body, stem),
                    "summary": _summary(meta, body),
                    "deleted_at": deleted_at,
                }
            )
        items.sort(key=lambda item: item["deleted_at"], reverse=True)
        return items

    async def restore_from_trash(self, trash_name: str) -> Dict[str, Any]:
        """Restore a soft-deleted Markdown page from ``wiki/.trash`` into ``docs/``."""
        self.ensure()
        clean_name = Path(str(trash_name or "").strip()).name
        if not clean_name or clean_name != str(trash_name or "").strip() or not clean_name.endswith(".md"):
            raise ValueError("非法回收站文件名")
        trash_dir = (self.root / ".trash").resolve()
        source = (trash_dir / clean_name).resolve()
        if trash_dir not in source.parents or source.is_symlink() or not source.is_file():
            raise FileNotFoundError(f"回收站中不存在文档: {clean_name}")
        stem = re.sub(r"\.\d{10,16}$", "", source.stem) or source.stem
        candidate = f"docs/{stem}.md"
        if self._path(candidate).exists():
            suffix = hashlib.sha1(f"{stem}-{time.time_ns()}".encode("utf-8")).hexdigest()[:6]
            candidate = f"docs/{stem}-restored-{suffix}.md"
        dest = self._path(candidate)
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, dest)
        rel = self._relative(dest)
        text = dest.read_text(encoding="utf-8-sig")
        meta, body = split_frontmatter(text)
        if self.backend is not None:
            if hasattr(self.backend, "upsert_wiki_page"):
                await self.backend.upsert_wiki_page(rel, _title(meta, body, dest.stem), body)
            if hasattr(self.backend, "replace_wiki_links"):
                await self.backend.replace_wiki_links(rel, self._links(body))
        self._rebuild_index()
        return {"restored": True, "kind": "doc", "path": rel, "title": _title(meta, body, dest.stem)}

    def purge_trash(self, trash_name: Optional[str] = None) -> Dict[str, Any]:
        """Permanently delete one trashed doc or empty ``wiki/.trash``."""
        self.ensure()
        trash_dir = (self.root / ".trash").resolve()
        if not trash_dir.is_dir():
            return {"purged": 0}
        if trash_name:
            clean_name = Path(str(trash_name).strip()).name
            if not clean_name or clean_name != str(trash_name).strip() or not clean_name.endswith(".md"):
                raise ValueError("非法回收站文件名")
            target = (trash_dir / clean_name).resolve()
            if trash_dir not in target.parents or target.is_symlink() or not target.is_file():
                raise FileNotFoundError(f"回收站中不存在文档: {clean_name}")
            target.unlink(missing_ok=True)
            return {"purged": 1}
        count = 0
        for path in list(trash_dir.glob("*.md")):
            if path.is_file() and not path.is_symlink():
                path.unlink(missing_ok=True)
                count += 1
        return {"purged": count}

    def save_asset(self, filename: str, data: bytes) -> Dict[str, Any]:
        """Persist an uploaded image/audio/video file safely under wiki/assets/."""
        self.ensure()
        if not data:
            raise ValueError("上传的文件内容为空")
        if len(data) > _MAX_ASSET_BYTES:
            raise ValueError("文件大小超过 50MB 限制")

        raw_name = Path(str(filename or "file").strip()).name
        ext = Path(raw_name).suffix.lower()
        media_type = _ASSET_EXT_TYPES.get(ext)
        if not media_type:
            raise ValueError(f"不支持的多媒体格式: {ext or '(无扩展名)'}")

        stem_words = re.findall(r"[A-Za-z0-9_\u4e00-\u9fff]+", Path(raw_name).stem)
        safe_stem = "-".join(stem_words)[:36].strip("-") or media_type
        digest = hashlib.sha256(data).hexdigest()[:8]
        date_prefix = time.strftime("%Y%m%d", time.localtime(_now()))
        stored_name = f"{date_prefix}-{digest}-{safe_stem}{ext}"

        assets_dir = (self.root / "assets").resolve()
        target = (assets_dir / stored_name).resolve()
        if assets_dir not in target.parents:
            raise ValueError("非法资源路径")

        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(data)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

        return {
            "path": f"assets/{stored_name}",
            "url": f"/api/wiki/asset/{stored_name}",
            "media_type": media_type,
            "filename": raw_name,
            "size": len(data),
        }

    def resolve_asset(self, asset_name: str) -> Path:
        """Resolve an asset file safely inside wiki/assets/ without path traversal."""
        self.ensure()
        clean = str(asset_name or "").strip().replace("\\", "/").lstrip("/")
        if clean.startswith("assets/"):
            clean = clean[len("assets/") :]
        parts = [p for p in clean.split("/") if p]
        if not parts or len(parts) > 2 or any(p in (".", "..") for p in parts):
            raise ValueError("非法资源路径")
        assets_dir = (self.root / "assets").resolve()
        target = (assets_dir / Path(*parts)).resolve()
        if assets_dir not in target.parents:
            raise ValueError("资源路径越界")
        probe = target
        while probe != assets_dir:
            if probe.is_symlink():
                raise ValueError("资源路径包含符号链接")
            probe = probe.parent
        if not target.is_file():
            raise FileNotFoundError(f"资源不存在: {asset_name}")
        if target.suffix.lower() not in _ASSET_EXT_TYPES:
            raise ValueError("不支持的资源类型")
        return target

    async def set_private(self, path: str, private: bool) -> Dict[str, Any]:
        target = self._path(path, must_exist=True)
        text = target.read_text(encoding="utf-8-sig")
        meta, body = split_frontmatter(text)
        meta["private"] = bool(private)
        self._atomic_write(target, render_frontmatter(meta, body))
        return {"path": self._relative(target), "private": bool(private)}

    async def append_journal(
        self,
        *,
        date: str,
        lines: Sequence[str],
        links: Sequence[str] = (),
    ) -> Dict[str, Any]:
        match = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(date or ""))
        if not match:
            raise ValueError("日期必须是 YYYY-MM-DD")
        year, month, _day = match.groups()
        rel = f"Journal/{year}/{date}.md"
        target = self._path(rel)
        meta: Dict[str, Any] = {"title": f"{date} 日记", "tags": ["journal"]}
        body = f"# {date}\n\n"
        if target.exists():
            meta, existing = split_frontmatter(
                target.read_text(encoding="utf-8-sig")
            )
            body = existing.rstrip() + "\n\n"
        bullets = [f"- {str(line).strip()}" for line in lines if str(line).strip()]
        if not bullets:
            return {"path": rel, "appended": 0}
        body += "\n".join(bullets)
        for link in links:
            text = str(link).strip()
            if text and f"[[{text}]]" not in body:
                body += f"\n- 关联：[[{text}]]"
        body += "\n"
        result = await self.write_page(rel, body, frontmatter=meta)
        return {"path": result["path"], "appended": len(bullets)}

    # ------------------------------------------------------------- indexing
    async def reindex(self) -> int:
        self.ensure()
        if self.backend is not None and hasattr(self.backend, "clear_wiki_index"):
            await self.backend.clear_wiki_index()
        count = 0
        for base in (self.root / "topics", self.root / "Journal", self.root / "sources"):
            if not base.exists():
                continue
            for path in base.rglob("*.md"):
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    text = path.read_text(encoding="utf-8-sig")
                except OSError:
                    continue
                meta, body = split_frontmatter(text)
                rel = self._relative(path)
                if self.backend is not None:
                    if hasattr(self.backend, "upsert_wiki_page"):
                        await self.backend.upsert_wiki_page(
                            rel, _title(meta, body, path.stem), body
                        )
                    if hasattr(self.backend, "replace_wiki_links"):
                        await self.backend.replace_wiki_links(
                            rel, self._links(body)
                        )
                count += 1
        self._rebuild_index()
        return count

    def _rebuild_index(self) -> None:
        lines = ["# Wiki", ""]
        for title, folder, kind in (
            ("Docs", "docs", "doc"),
            ("Topics", "topics", "topic"),
            ("Journal", "Journal", "journal"),
            ("Sources", "sources", "source"),
        ):
            lines.append(f"## {title}")
            base = self.root / folder
            entries: List[Tuple[float, str]] = []
            if base.exists():
                for path in base.rglob("*.md"):
                    if path.is_symlink():
                        continue
                    try:
                        text = path.read_text(encoding="utf-8-sig")
                        meta, body = split_frontmatter(text)
                        rel = self._relative(path)
                        summary = _summary(meta, body)
                        line = f"- [[{rel}]] {_title(meta, body, path.stem)}"
                        if summary:
                            line += f" — {summary[:100]}"
                        entries.append((path.stat().st_mtime, line))
                    except Exception:
                        continue
            entries.sort(reverse=True)
            lines.extend(line for _mtime, line in entries[:80])
            lines.append("")
        self._atomic_write(self.root / "index.md", "\n".join(lines).rstrip() + "\n")
