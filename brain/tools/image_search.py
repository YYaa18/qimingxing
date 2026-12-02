from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import httpx

from brain.config import ImageSearchToolConfig
from brain.http_client import PooledHTTPClientMixin
from brain.media_cache import MediaCache, MediaDownloadError
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.image_search")
_USER_AGENT = "Qimingxing/1.3 (https://github.com/YYaa18/qimingxing; desktop assistant)"
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_meta_text(value: Any, limit: int = 200) -> str:
    text = html.unescape(_HTML_TAG_RE.sub("", str(value or "")))
    return " ".join(text.split())[:limit]


@dataclass
class ImageHit:
    image_url: str
    title: str = ""
    source_url: str = ""
    source_title: str = ""
    license: str = ""
    attribution: str = ""
    provider: str = ""
    thumbnail_url: str = ""


class TavilyImageSearchProvider(PooledHTTPClientMixin):
    """Tavily /search with include_images; Tavily has no dedicated image endpoint."""

    def __init__(
        self,
        config: ImageSearchToolConfig,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        safe_search: bool,
    ) -> List[ImageHit]:
        if not self.config.api_key:
            raise RuntimeError("图片搜索缺少 Tavily API Key。")
        endpoint = f"{self.config.base_url.rstrip('/')}/search"
        payload = {
            "query": query,
            "search_depth": "basic",
            "include_images": True,
            "include_image_descriptions": True,
            "max_results": max(1, min(20, max_results)),
            "safe_search": bool(safe_search),
        }
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=8.0)
        client = self._pooled_client(timeout)
        resp = await client.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {self.config.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()

        hits: List[ImageHit] = []
        seen: set[str] = set()

        def add(raw: Any, *, source_url: str = "", source_title: str = "") -> None:
            if isinstance(raw, str):
                url = raw.strip()
                description = ""
                thumbnail = ""
            elif isinstance(raw, dict):
                url = str(raw.get("url") or raw.get("image_url") or "").strip()
                description = str(raw.get("description") or raw.get("title") or "").strip()
                thumbnail = str(
                    raw.get("thumbnail_url") or raw.get("thumbnailUrl") or ""
                ).strip()
            else:
                return
            if not url.startswith("https://") or url in seen:
                return
            seen.add(url)
            hits.append(
                ImageHit(
                    image_url=url,
                    title=description,
                    source_url=source_url,
                    source_title=source_title,
                    provider="tavily",
                    thumbnail_url=thumbnail,
                )
            )

        # Build a URL -> source-page map first so top-level query images can
        # still carry attribution when the same image appears in a result.
        source_map: Dict[str, tuple[str, str]] = {}
        for result in data.get("results") or []:
            if not isinstance(result, dict):
                continue
            source_url = str(result.get("url") or "").strip()
            source_title = str(result.get("title") or "").strip()
            for image in result.get("images") or []:
                url = (
                    str(image.get("url") or "").strip()
                    if isinstance(image, dict)
                    else str(image or "").strip()
                )
                if url:
                    source_map.setdefault(url, (source_url, source_title))

        # Query-level images are generally more relevant than all images
        # scraped from one long travel page; put them first.
        for image in data.get("images") or []:
            url = (
                str(image.get("url") or "").strip()
                if isinstance(image, dict)
                else str(image or "").strip()
            )
            source_url, source_title = source_map.get(url, ("", ""))
            add(image, source_url=source_url, source_title=source_title)

        # Then diversify per-result images instead of taking every image from
        # the first result page (which often includes logos/hotels/maps).
        for result in data.get("results") or []:
            if not isinstance(result, dict):
                continue
            source_url = str(result.get("url") or "").strip()
            source_title = str(result.get("title") or "").strip()
            for image in (result.get("images") or [])[:2]:
                add(image, source_url=source_url, source_title=source_title)
        return hits[: max(1, max_results)]


class WikimediaCommonsImageProvider(PooledHTTPClientMixin):
    """Keyless public-domain & Creative Commons image search via Wikimedia Commons."""

    ENDPOINT = "https://commons.wikimedia.org/w/api.php"
    _ALLOWED_MIMES = {"image/jpeg", "image/png", "image/webp", "image/gif"}

    def __init__(
        self,
        config: ImageSearchToolConfig,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        safe_search: bool,  # noqa: ARG002 - Wikimedia Commons search is curated
    ) -> List[ImageHit]:
        timeout = httpx.Timeout(min(12.0, self.config.timeout_seconds), connect=6.0)
        client = self._pooled_client(timeout)
        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrnamespace": "6",
            "gsrsearch": query,
            "gsrlimit": str(max(4, min(20, max_results * 2))),
            "prop": "imageinfo",
            "iiprop": "url|extmetadata|mime",
            "iiurlwidth": "1200",
        }
        resp = await client.get(
            self.ENDPOINT,
            params=params,
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        pages = ((data.get("query") or {}).get("pages") or {})
        if not isinstance(pages, dict):
            return []

        hits: List[ImageHit] = []
        seen: set[str] = set()
        for page in sorted(pages.values(), key=lambda p: int(p.get("index") or 999) if isinstance(p, dict) else 999):
            if not isinstance(page, dict):
                continue
            infos = page.get("imageinfo") or []
            if not infos or not isinstance(infos[0], dict):
                continue
            info = infos[0]
            mime = str(info.get("mime") or "").lower()
            if mime and mime not in self._ALLOWED_MIMES:
                continue
            thumb_url = str(info.get("thumburl") or "").strip()
            orig_url = str(info.get("url") or "").strip()
            image_url = thumb_url or orig_url
            if not image_url.startswith("https://") or image_url in seen:
                continue
            seen.add(image_url)
            meta = info.get("extmetadata") or {}
            raw_title = str(page.get("title") or "").removeprefix("File:")
            title = _clean_meta_text((meta.get("ObjectName") or {}).get("value") or raw_title, limit=120)
            license_name = _clean_meta_text((meta.get("LicenseShortName") or {}).get("value"), limit=60)
            artist = _clean_meta_text((meta.get("Artist") or {}).get("value"), limit=120)
            source_url = str(info.get("descriptionurl") or "").strip()
            hits.append(
                ImageHit(
                    image_url=image_url,
                    title=title or raw_title,
                    source_url=source_url,
                    source_title="Wikimedia Commons",
                    license=license_name,
                    attribution=artist,
                    provider="wikimedia",
                    thumbnail_url=thumb_url,
                )
            )
            if len(hits) >= max_results:
                break
        return hits


class OpenverseImageProvider(PooledHTTPClientMixin):
    """Keyless Creative Commons / public-domain image search via Openverse API."""

    ENDPOINT = "https://api.openverse.org/v1/images/"

    def __init__(
        self,
        config: ImageSearchToolConfig,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        safe_search: bool,
    ) -> List[ImageHit]:
        timeout = httpx.Timeout(min(12.0, self.config.timeout_seconds), connect=6.0)
        client = self._pooled_client(timeout)
        params = {
            "q": query,
            "page_size": str(max(2, min(20, max_results * 2))),
            "mature": "false" if safe_search else "true",
        }
        resp = await client.get(
            self.ENDPOINT,
            params=params,
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        hits: List[ImageHit] = []
        seen: set[str] = set()
        for item in data.get("results") or []:
            if not isinstance(item, dict):
                continue
            image_url = str(item.get("url") or "").strip()
            thumb = str(item.get("thumbnail") or "").strip()
            if not image_url.startswith("https://"):
                image_url = thumb if thumb.startswith("https://") else ""
            if not image_url or image_url in seen:
                continue
            seen.add(image_url)
            hits.append(
                ImageHit(
                    image_url=image_url,
                    title=_clean_meta_text(item.get("title"), limit=120),
                    source_url=str(item.get("foreign_landing_url") or item.get("detail_url") or "").strip(),
                    source_title=str(item.get("source") or "Openverse"),
                    license=str(item.get("license") or "").upper(),
                    attribution=_clean_meta_text(item.get("creator"), limit=120),
                    provider="openverse",
                    thumbnail_url=thumb,
                )
            )
            if len(hits) >= max_results:
                break
        return hits


class CompositeImageSearchProvider:
    """Route image search across Tavily (when configured) and keyless CC sources."""

    def __init__(
        self,
        config: ImageSearchToolConfig,
        *,
        tavily: Optional[TavilyImageSearchProvider] = None,
        wikimedia: Optional[WikimediaCommonsImageProvider] = None,
        openverse: Optional[OpenverseImageProvider] = None,
    ) -> None:
        self.config = config
        self._tavily = tavily or TavilyImageSearchProvider(config)
        self._wikimedia = wikimedia or WikimediaCommonsImageProvider(config)
        self._openverse = openverse or OpenverseImageProvider(config)

    async def aclose(self) -> None:
        for child in (self._tavily, self._wikimedia, self._openverse):
            close = getattr(child, "aclose", None)
            if close is not None:
                await close()

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        safe_search: bool,
    ) -> List[ImageHit]:
        mode = (self.config.provider or "auto").strip().lower()
        if mode == "tavily":
            return await self._tavily.search(query, max_results=max_results, safe_search=safe_search)
        if mode == "wikimedia":
            return await self._wikimedia.search(query, max_results=max_results, safe_search=safe_search)
        if mode == "openverse":
            return await self._openverse.search(query, max_results=max_results, safe_search=safe_search)

        hits: List[ImageHit] = []
        seen: set[str] = set()
        last_err: Optional[Exception] = None

        def merge(batch: List[ImageHit]) -> None:
            for h in batch:
                if h.image_url and h.image_url not in seen:
                    seen.add(h.image_url)
                    hits.append(h)

        if self.config.api_key:
            try:
                merge(await self._tavily.search(query, max_results=max_results, safe_search=safe_search))
            except Exception as exc:
                last_err = exc
                logger.info("Tavily image search failed, falling back to keyless sources: %s", type(exc).__name__)

        if len(hits) < max_results:
            remaining = max_results - len(hits)
            for provider in (self._wikimedia, self._openverse):
                if len(hits) >= max_results:
                    break
                try:
                    merge(await provider.search(query, max_results=remaining, safe_search=safe_search))
                except Exception as exc:
                    last_err = exc
                    logger.info("Keyless image provider %s failed: %s", type(provider).__name__, type(exc).__name__)

        if not hits and last_err is not None:
            raise last_err
        return hits[: max(1, max_results)]


_INVALID_IMAGE_QUERIES = {
    "ignore",
    "none",
    "null",
    "nil",
    "n/a",
    "na",
    "skip",
    "empty",
    "false",
    "no",
    "test",
    "testing",
    "dummy",
    "placeholder",
    "sample",
    "example",
    "foo",
    "bar",
    "baz",
    "ping",
    "probe",
    "check",
    "hello",
    "hi",
    "ok",
    "default",
    "query",
    "search",
    "image",
    "images",
    "photo",
    "picture",
    "无",
    "没有",
    "不需要",
    "不用",
    "忽略",
    "跳过",
    "测试",
    "示例",
    "占位",
    "随便",
    "图片",
    "照片",
}


def _is_invalid_image_query(query: str) -> bool:
    clean = (query or "").strip()
    if not clean or len(clean) <= 1:
        return True
    if clean.lower() in _INVALID_IMAGE_QUERIES:
        return True
    return not any(ch.isalpha() or ord(ch) >= 0x4E00 for ch in clean)


class ImageSearchTool(Tool):
    # `image_search` is reserved by DeepSeek when server-side web tools are
    # enabled. The local function tool must use a non-reserved name so it can
    # coexist with deepseek_web_search/deepseek_read_url.
    name = "web_image_search"
    description = (
        "联网搜索真实照片与配图并下载到本地媒体条（已配置 Tavily 时优先 Tavily，未配置 Key 时自动走 Wikimedia / Openverse 公开图库）。"
        "仅当用户明确要求“找图/搜图/看照片/配图/壁纸”，或询问纯视觉外观（如景点实拍、动植物长相、实物/设计参考图）时才调用；"
        "禁止在天气、新闻、股价/价格、数据统计、概念问答或未要求配图的研究任务中主动调用。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "图片搜索关键词，尽量具体"},
            "en_query": {
                "type": "string",
                "description": "可选：英文关键词。使用中文搜图（尤其是免 Key 公开图库）时强烈建议同时提供准确英文词，例如 query=呼伦贝尔草原, en_query=Hulunbuir grassland",
            },
            "count": {
                "type": "integer",
                "description": "返回并下载的图片数量（默认 4，最大 8）",
                "minimum": 1,
                "maximum": 8,
            },
        },
        "required": ["query"],
    }

    def __init__(
        self,
        config: ImageSearchToolConfig,
        *,
        provider: Optional[Any] = None,
        cache: Optional[MediaCache] = None,
    ) -> None:
        self.config = config
        self.provider = provider or CompositeImageSearchProvider(config)
        self.cache = cache or MediaCache(
            config.cache_dir,
            max_bytes=config.max_bytes,
            timeout_seconds=min(8.0, config.timeout_seconds),
        )
        self._retired: List[Any] = []

    def update_config(self, config: ImageSearchToolConfig) -> None:
        old_provider, old_cache = self.provider, self.cache
        self.config = config
        self.provider = CompositeImageSearchProvider(config)
        self.cache = MediaCache(
            config.cache_dir,
            max_bytes=config.max_bytes,
            timeout_seconds=min(8.0, config.timeout_seconds),
        )
        # Do not close while a search/download may still be in flight; close on
        # shutdown (or when the tool is unregistered, which now awaits aclose).
        self._retired.extend([old_provider, old_cache])

    async def aclose(self) -> None:
        current = [self.provider, self.cache]
        retired, self._retired = self._retired, []
        for obj in current + retired:
            close = getattr(obj, "aclose", None)
            if close is not None:
                await close()

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        query = str(arguments.get("query") or "")[:28]
        return f"正在联网搜图：{query}…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        en_query = str(arguments.get("en_query") or "").strip()
        if _is_invalid_image_query(query):
            return ToolResult(
                ok=False,
                output="query 必须是具体有效的图片检索词，不能是空值或占位/测试词（如 ignore/none/test）。如当前任务不需要配图，请勿调用 web_image_search。",
                summary="无效的图片搜索词",
                status="error",
            )
        if en_query and _is_invalid_image_query(en_query):
            en_query = ""
        count = min(
            8,
            max(1, int(arguments.get("count") or self.config.max_results or 4)),
        )
        candidate_limit = min(16, count * 2 + 2)
        effective_query = en_query or query
        try:
            hits = await self.provider.search(
                effective_query,
                max_results=candidate_limit,
                safe_search=self.config.safe_search,
            )
        except Exception as exc:
            safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            logger.warning("image_search failed: %s", safe_err)
            return ToolResult(
                ok=False,
                output=f"图片搜索失败: {safe_err}",
                summary="图片搜索失败",
                status="error",
            )
        if not hits:
            return ToolResult(
                ok=True,
                output="没有找到可用的图片结果。",
                summary="未找到图片",
                status="ok",
            )

        media_items: List[Dict[str, Any]] = []
        failures = 0
        semaphore = asyncio.Semaphore(4)

        async def fetch_one(hit: ImageHit) -> Optional[Dict[str, Any]]:
            nonlocal failures
            async with semaphore:
                urls = [hit.image_url]
                if hit.thumbnail_url and hit.thumbnail_url != hit.image_url:
                    urls.append(hit.thumbnail_url)
                for url in urls:
                    try:
                        media = await self.cache.download(
                            url,
                            title=hit.title or hit.source_title or query,
                            source_url=hit.source_url,
                            source_title=hit.source_title,
                            license=hit.license,
                            attribution=hit.attribution,
                            provider=hit.provider,
                        )
                        return media.as_media_item()
                    except MediaDownloadError as exc:
                        logger.info("Image candidate failed %s: %s", url, exc)
                    except Exception as exc:
                        logger.warning("Unexpected image download error: %s", type(exc).__name__)
                failures += 1
                return None

        tasks = [asyncio.create_task(fetch_one(hit)) for hit in hits[:candidate_limit]]
        try:
            for task in asyncio.as_completed(tasks):
                item = await task
                if item is not None:
                    media_items.append(item)
                    if len(media_items) >= count:
                        break
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()

        if not media_items:
            return ToolResult(
                ok=False,
                output="找到了图片结果，但图片下载均失败（可能源站防盗链或链接已失效）。",
                summary="图片下载失败",
                status="error",
            )

        try:
            if ctx.memory_backend is not None:
                refs = await ctx.memory_backend.list_referenced_media_paths()
                self.cache.prune(refs)
        except Exception:
            logger.debug("Media cache prune skipped", exc_info=True)

        lines = [f"已找到并下载 {len(media_items)} 张图片，已放入媒体条："]
        for index, item in enumerate(media_items, start=1):
            source = item.get("source_title") or item.get("source_url") or ""
            suffix = f"（来源：{source}）" if source else ""
            lines.append(f"{index}. {item.get('title') or '图片'}{suffix}")
        if failures:
            lines.append(f"另有 {failures} 张图片下载失败，未展示。")
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            summary=f"已下载 {len(media_items)} 张图片",
            status="ok",
            metadata={
                "media_paths": [str(item["local_path"]) for item in media_items],
                "media_items": media_items,
                "count": len(media_items),
            },
        )
