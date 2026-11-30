from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Tuple

from brain.media_cache import MediaCache, MediaDownloadError

logger = logging.getLogger("qimingxing.rich.images")

_INLINE_IMAGE_RE = re.compile(r"!\[([^\]\n]{0,120})\]\((https://[^\s)<>\"']+)\)")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def _extract_image_candidates(text: str) -> List[Tuple[str, str, str]]:
    """Return list of (full_match, alt, https_url) outside fenced code blocks."""
    if not text or "![" not in text or "https://" not in text:
        return []
    candidates: List[Tuple[str, str, str]] = []
    seen_urls: set[str] = set()
    in_fence = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in _INLINE_IMAGE_RE.finditer(line):
            full = match.group(0)
            alt = match.group(1).strip()
            url = match.group(2).strip()
            if url in seen_urls:
                continue
            seen_urls.add(url)
            candidates.append((full, alt, url))
    return candidates


async def extract_inline_image_media(
    text: str,
    *,
    cache: MediaCache,
    max_images: int = 4,
    total_timeout: float = 5.0,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Download HTTPS `![alt](url)` images into MediaCache and strip resolved tags from text."""
    candidates = _extract_image_candidates(text)[: max(1, max_images)]
    if not candidates:
        return text, []

    async def _fetch(entry: Tuple[str, str, str]) -> Tuple[str, str, str, Dict[str, Any] | None]:
        full, alt, url = entry
        try:
            downloaded = await cache.download(url, title=alt or "配图", source_url=url, provider="inline_markdown")
            return full, alt, url, downloaded.as_media_item()
        except (MediaDownloadError, Exception) as exc:
            logger.debug("Inline image download skipped (%s): %s", url, type(exc).__name__)
            return full, alt, url, None

    tasks = [asyncio.create_task(_fetch(c)) for c in candidates]
    try:
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=False), timeout=total_timeout)
    except asyncio.TimeoutError:
        for task in tasks:
            if not task.done():
                task.cancel()
        return text, []

    cleaned = text
    media_items: List[Dict[str, Any]] = []
    for full, _alt, _url, item in results:
        if item is not None:
            media_items.append(item)
            cleaned = cleaned.replace(full, "")

    if media_items:
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, media_items
