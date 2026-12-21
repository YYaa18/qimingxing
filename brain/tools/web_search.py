from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urljoin, urlparse

import httpx

from brain.config import WebSearchToolConfig
from brain.http_client import PooledHTTPClientMixin
from brain.tools.base import Tool, ToolExecutionContext, ToolResult, truncate_head_tail
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.web_search")

_NOISE_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "svg",
        "template",
        "canvas",
        "iframe",
        "nav",
        "footer",
        "header",
        "aside",
        "form",
    }
)

_SPA_MARKERS = (
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    'id="__next"',
    "id='__next'",
    "__NEXT_DATA__",
    "__NUXT__",
    "window.__INITIAL_STATE__",
    "enable javascript",
    "please enable javascript",
    "您需要启用 javascript",
    "请开启 javascript",
)


@dataclass
class SearchHit:
    title: str
    url: str
    summary: str
    date: str = ""
    site_name: str = ""


@dataclass
class FetchPageResult:
    url: str
    title: str
    content: str
    rendered_by: str = ""


class SearchProvider(ABC):
    """Pluggable web search and page-fetch provider interface."""

    @abstractmethod
    async def search(self, query: str, *, max_results: int = 5) -> List[SearchHit]:
        """Search the web for `query`."""

    @abstractmethod
    async def fetch(self, url: str) -> FetchPageResult:
        """Fetch clean Markdown/text content for `url`."""


class _HTMLTextExtractor(HTMLParser):
    _SKIP = set(_NOISE_TAGS)
    _BLOCK = {
        "p",
        "div",
        "br",
        "li",
        "ul",
        "ol",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "section",
        "article",
        "blockquote",
        "pre",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title_parts: List[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = True
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if tag.lower() in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        if tag in self._SKIP and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif self._skip_depth == 0:
            self.parts.append(data)


def _html_to_text(raw: str) -> tuple[str, str]:
    parser = _HTMLTextExtractor()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        pass
    title = " ".join("".join(parser.title_parts).split())
    lines = [
        re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        for line in "".join(parser.parts).splitlines()
    ]
    text = "\n".join(line for line in lines if line)
    return title, text


def _collapse_inline(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _escape_table_cell(text: str) -> str:
    return _collapse_inline(text).replace("|", "\\|")


def _tag_name(el: Any) -> str:
    tag = getattr(el, "tag", "")
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        tag = tag.rsplit("}", 1)[-1]
    return tag.lower()


def _render_inline_md(el: Any, base_url: str) -> str:
    tag = _tag_name(el)
    if tag in _NOISE_TAGS:
        return ""
    if tag == "br":
        return "  \n"
    if tag == "code":
        txt = _collapse_inline(el.text_content())
        return f"`{txt}`" if txt else ""
    if tag == "a":
        href = str(el.get("href") or "").strip()
        label = _collapse_inline("".join(_render_children_inline(el, base_url)))
        if not label:
            return ""
        if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
            abs_url = urljoin(base_url, href) if base_url else href
            if abs_url.startswith(("http://", "https://")) and label != abs_url:
                return f"[{label}]({abs_url})"
        return label
    parts = _render_children_inline(el, base_url)
    text = "".join(parts)
    if tag in ("strong", "b"):
        inner = text.strip()
        return f"**{inner}**" if inner else ""
    return text


def _render_children_inline(el: Any, base_url: str) -> List[str]:
    parts: List[str] = []
    if el.text:
        parts.append(el.text)
    for child in el:
        parts.append(_render_inline_md(child, base_url))
        if child.tail:
            parts.append(child.tail)
    return parts


def _render_table_md(table_el: Any, base_url: str) -> str:
    rows: List[List[str]] = []
    for tr in table_el.xpath(".//tr"):
        # Avoid double-capturing rows from nested tables
        if tr.xpath("ancestor::table[1]") != [table_el]:
            continue
        cells: List[str] = []
        for cell in tr:
            if _tag_name(cell) not in ("th", "td"):
                continue
            raw_cell = "".join(_render_children_inline(cell, base_url))
            cells.append(_escape_table_cell(raw_cell))
        if cells and any(cells):
            rows.append(cells)
    if not rows:
        return ""
    col_count = max(len(r) for r in rows)
    normalized = [r + [""] * (col_count - len(r)) for r in rows]
    header = normalized[0]
    sep = ["---"] * col_count
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(sep) + " |",
    ]
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _render_block_md(el: Any, base_url: str, out: List[str], *, list_depth: int = 0) -> None:
    tag = _tag_name(el)
    if not tag or tag in _NOISE_TAGS:
        return
    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        level = int(tag[1])
        heading = _collapse_inline("".join(_render_children_inline(el, base_url)))
        if heading:
            out.append(f"\n{'#' * level} {heading}\n")
        return
    if tag == "table":
        tbl = _render_table_md(el, base_url)
        if tbl:
            out.append(f"\n{tbl}\n")
        return
    if tag == "pre":
        code_text = (el.text_content() or "").strip("\n")
        if code_text.strip():
            out.append(f"\n```\n{code_text}\n```\n")
        return
    if tag == "blockquote":
        quote = _collapse_inline("".join(_render_children_inline(el, base_url)))
        if quote:
            out.append(f"\n> {quote}\n")
        return
    if tag in ("ul", "ol"):
        ordered = tag == "ol"
        idx = 1
        indent = "  " * list_depth
        for child in el:
            if _tag_name(child) != "li":
                continue
            nested_lists = [c for c in child if _tag_name(c) in ("ul", "ol")]
            inline_parts: List[str] = []
            if child.text:
                inline_parts.append(child.text)
            for sub in child:
                if _tag_name(sub) in ("ul", "ol"):
                    continue
                inline_parts.append(_render_inline_md(sub, base_url))
                if sub.tail:
                    inline_parts.append(sub.tail)
            item_text = _collapse_inline("".join(inline_parts))
            if item_text:
                prefix = f"{idx}." if ordered else "-"
                out.append(f"{indent}{prefix} {item_text}")
                idx += 1
            for nl in nested_lists:
                _render_block_md(nl, base_url, out, list_depth=list_depth + 1)
        out.append("")
        return
    if tag == "p":
        para = _collapse_inline("".join(_render_children_inline(el, base_url)))
        if para:
            out.append(f"\n{para}\n")
        return

    # Generic container (div, section, article, main, body, etc.)
    block_children = {
        "h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "section", "article",
        "main", "table", "ul", "ol", "pre", "blockquote", "dl", "figure",
    }
    has_block_child = any(_tag_name(c) in block_children for c in el)
    if not has_block_child:
        inline = _collapse_inline("".join(_render_children_inline(el, base_url)))
        if inline:
            out.append(inline)
        return

    if el.text and el.text.strip():
        out.append(_collapse_inline(el.text))
    for child in el:
        _render_block_md(child, base_url, out, list_depth=list_depth)
        if child.tail and child.tail.strip():
            out.append(_collapse_inline(child.tail))


def _html_to_markdown(raw: str, *, base_url: str = "") -> tuple[str, str]:
    """Convert HTML into clean Markdown preserving headings, pipe tables, lists, and links."""
    try:
        from lxml import html as lxml_html
    except Exception:
        return _html_to_text(raw)

    try:
        doc = lxml_html.fromstring(raw)
    except Exception:
        return _html_to_text(raw)

    title_nodes = doc.xpath("//title")
    title = _collapse_inline(title_nodes[0].text_content()) if title_nodes else ""

    # Pick <main> or <article> when it carries substantial content to avoid chrome noise.
    root = None
    for candidate_xpath in ("//main", "//article", "//body"):
        nodes = doc.xpath(candidate_xpath)
        if not nodes:
            continue
        best = max(nodes, key=lambda n: len(n.text_content() or ""))
        if candidate_xpath == "//body" or len(_collapse_inline(best.text_content())) >= 200:
            root = best
            break
    if root is None:
        root = doc

    out: List[str] = []
    _render_block_md(root, base_url, out)
    joined = "\n".join(out)
    # Normalize blank lines while preserving table and paragraph breaks
    lines = [line.rstrip() for line in joined.splitlines()]
    compact_lines: List[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 1 and compact_lines:
                compact_lines.append("")
        else:
            blank_run = 0
            compact_lines.append(line)
    markdown = "\n".join(compact_lines).strip()
    if not markdown:
        return _html_to_text(raw)
    return title, markdown


def _looks_like_spa_shell(raw_html: str, extracted_md: str) -> bool:
    """Detect JS-rendered SPA empty shells where static HTTP GET lacks real body text."""
    compact_text = re.sub(r"\s+", "", extracted_md or "")
    if len(compact_text) >= 260:
        return False
    lower_html = (raw_html or "").lower()
    if any(marker in lower_html for marker in _SPA_MARKERS):
        return True
    script_count = lower_html.count("<script")
    return script_count >= 3 and len(compact_text) < 140


async def _browser_render_fetch(
    url: str,
    *,
    timeout_seconds: float = 20.0,
) -> Optional[FetchPageResult]:
    """Optional bounded headless Chromium render fallback for SPA / anti-bot pages."""
    from brain.browser_security import validate_browser_url

    validate_browser_url(url)
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return None

    timeout_ms = int(max(8.0, min(30.0, float(timeout_seconds))) * 1000)
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                context = await browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0 Safari/537.36"
                    )
                )
                page = await context.new_page()

                async def _abort_heavy(route: Any) -> None:
                    if route.request.resource_type in ("image", "media", "font", "stylesheet"):
                        await route.abort()
                    else:
                        await route.continue_()

                await page.route("**/*", _abort_heavy)
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                try:
                    await page.wait_for_load_state("networkidle", timeout=min(5000, timeout_ms // 2))
                except Exception:
                    pass
                final_url = page.url or url
                validate_browser_url(final_url)
                rendered_html = await page.content()
                page_title = await page.title()
            finally:
                await browser.close()
    except Exception as exc:
        logger.debug("browser render fallback failed for %s: %s", url, exc)
        return None

    title, md = _html_to_markdown(rendered_html, base_url=final_url)
    if not md.strip():
        return None
    return FetchPageResult(
        url=final_url,
        title=title or page_title or final_url,
        content=md,
        rendered_by="playwright",
    )


async def direct_fetch(
    url: str,
    *,
    timeout_seconds: float = 20.0,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    browser_fallback: bool = False,
) -> FetchPageResult:
    """Fetch a public page directly and convert HTML into structured Markdown.

    Preserves headings, pipe tables, lists, and absolute links. When
    `browser_fallback=True` and the page returns an SPA empty shell or 403/429,
    attempts a bounded headless Chromium render before returning.
    """
    from brain.browser_security import validate_browser_url

    validate_browser_url(url)
    timeout = httpx.Timeout(max(5.0, float(timeout_seconds)), connect=8.0)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
    }
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=timeout,
            transport=transport,
        ) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            final_url = str(response.url)
            if final_url != url:
                validate_browser_url(final_url)
            content_type = str(response.headers.get("content-type") or "").lower()
            body = response.text
    except httpx.HTTPStatusError as exc:
        status_code = getattr(exc.response, "status_code", None)
        if browser_fallback and transport is None and status_code in (403, 429):
            rendered = await _browser_render_fetch(url, timeout_seconds=timeout_seconds)
            if rendered is not None:
                return rendered
        raise

    if len(body) > 2_000_000:
        body = body[:2_000_000]
    if "html" in content_type or (not content_type and "<html" in body[:500].lower()):
        title, md = _html_to_markdown(body, base_url=final_url)
        if _looks_like_spa_shell(body, md):
            if browser_fallback and transport is None:
                rendered = await _browser_render_fetch(final_url, timeout_seconds=timeout_seconds)
                if rendered is not None and len(rendered.content) > len(md) + 80:
                    return rendered
            spa_notice = (
                "\n\n[提示：该页面为前端动态渲染（SPA）空壳，静态抓取正文很少；"
                "建议改用浏览器工具打开阅读，或换用其他一手文档链接。]"
            )
            return FetchPageResult(
                url=final_url,
                title=title or final_url,
                content=(md or "").strip() + spa_notice,
                rendered_by="static_spa_shell",
            )
        return FetchPageResult(
            url=final_url,
            title=title or final_url,
            content=md or body,
            rendered_by="static_markdown",
        )
    if content_type and not any(
        token in content_type
        for token in ("text/", "json", "xml", "javascript")
    ):
        raise ValueError(f"不支持的内容类型: {content_type}")
    return FetchPageResult(url=final_url, title=final_url, content=body, rendered_by="raw")


def _truncate_deepseek_query(query: str, max_len: int = 128) -> str:
    """Enforce DeepSeek /tools/search 128-character query limit without mid-word breaks."""
    cleaned = re.sub(r"\s+", " ", str(query or "")).strip()
    if len(cleaned) <= max_len:
        return cleaned
    head = cleaned[:max_len]
    cut = head.rfind(" ")
    if cut >= int(max_len * 0.65):
        return head[:cut].strip()
    return head.strip()


class DeepSeekSearchProvider(PooledHTTPClientMixin, SearchProvider):
    """Official DeepSeek Search & Fetch API provider (`/v1/tools/search` and `/v1/tools/fetch`)."""

    provider_id = "deepseek"

    def __init__(
        self,
        config: WebSearchToolConfig,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._transport = transport

    def update_config(self, config: WebSearchToolConfig) -> None:
        """Pick up a hot-reloaded tool config (base URL, key, timeouts)."""
        self.config = config

    def has_credentials(self) -> bool:
        return bool(str(self.config.api_key or "").strip())

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchHit]:
        if not self.config.api_key:
            raise RuntimeError("WebSearchTool 缺少 DeepSeek API Key。")
        url = f"{self.config.base_url}/tools/search"
        bounded_query = _truncate_deepseek_query(query, 128)
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=8.0)
        client = self._pooled_client(timeout)
        resp = await client.post(
            url, headers=self._headers(), json={"query": bounded_query}, timeout=timeout
        )
        resp.raise_for_status()
        data = resp.json()
        raw_results = data.get("results") or []
        hits: List[SearchHit] = []
        for item in raw_results[: max(1, max_results)]:
            hits.append(
                SearchHit(
                    title=str(item.get("title") or "无标题"),
                    url=str(item.get("url") or ""),
                    summary=str(item.get("summary") or item.get("snippet") or "").strip(),
                    date=str(item.get("date") or ""),
                    site_name=str(item.get("site_name") or ""),
                )
            )
        return hits

    async def fetch(self, url: str) -> FetchPageResult:
        if not self.config.api_key:
            raise RuntimeError("WebFetchTool 缺少 DeepSeek API Key。")
        endpoint = f"{self.config.base_url}/tools/fetch"
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=8.0)
        client = self._pooled_client(timeout)
        resp = await client.post(
            endpoint, headers=self._headers(), json={"url": url}, timeout=timeout
        )
        resp.raise_for_status()
        data = resp.json()
        return FetchPageResult(
            url=url,
            title=str(data.get("title") or url),
            content=str(data.get("content") or ""),
            rendered_by="deepseek",
        )


class TavilySearchProvider(PooledHTTPClientMixin, SearchProvider):
    """Tavily Web Search (`/search`) & Markdown Extract (`/extract`) provider."""

    provider_id = "tavily"

    def __init__(
        self,
        config: WebSearchToolConfig,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._transport = transport

    def update_config(self, config: WebSearchToolConfig) -> None:
        self.config = config

    def _effective_api_key(self) -> str:
        key = str(getattr(self.config, "tavily_api_key", "") or "").strip()
        if key:
            return key
        if str(self.config.provider or "").strip().lower() == "tavily":
            return str(self.config.api_key or "").strip()
        return ""

    def _effective_base_url(self) -> str:
        base = str(getattr(self.config, "tavily_base_url", "") or "").strip()
        if base:
            return base.rstrip("/")
        if str(self.config.provider or "").strip().lower() == "tavily" and self.config.base_url:
            return self.config.base_url.rstrip("/")
        return "https://api.tavily.com"

    def has_credentials(self) -> bool:
        return bool(self._effective_api_key())

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._effective_api_key()}",
            "Content-Type": "application/json",
        }

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchHit]:
        api_key = self._effective_api_key()
        if not api_key:
            raise RuntimeError("WebSearchTool 缺少 Tavily API Key。")
        endpoint = f"{self._effective_base_url()}/search"
        payload = {
            "query": query,
            "search_depth": "basic",
            "max_results": max(1, min(10, max_results)),
            "include_answer": False,
        }
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=8.0)
        client = self._pooled_client(timeout)
        resp = await client.post(endpoint, headers=self._headers(), json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        hits: List[SearchHit] = []
        for item in (data.get("results") or [])[: max(1, max_results)]:
            if not isinstance(item, dict):
                continue
            hit_url = str(item.get("url") or "").strip()
            host = urlparse(hit_url).netloc if hit_url else ""
            hits.append(
                SearchHit(
                    title=str(item.get("title") or hit_url or "无标题"),
                    url=hit_url,
                    summary=str(item.get("content") or item.get("snippet") or "").strip(),
                    date=str(item.get("published_date") or item.get("date") or ""),
                    site_name=host,
                )
            )
        return hits

    async def fetch(self, url: str) -> FetchPageResult:
        api_key = self._effective_api_key()
        if not api_key:
            raise RuntimeError("WebFetchTool 缺少 Tavily API Key。")
        endpoint = f"{self._effective_base_url()}/extract"
        payload = {
            "urls": [url],
            "extract_depth": "basic",
            "format": "markdown",
        }
        timeout = httpx.Timeout(max(20.0, float(self.config.timeout_seconds)), connect=8.0)
        client = self._pooled_client(timeout)
        resp = await client.post(endpoint, headers=self._headers(), json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results") or []
        if not results or not isinstance(results[0], dict):
            failed = data.get("failed_results") or []
            reason = str(failed[0].get("error") if failed and isinstance(failed[0], dict) else "empty extract result")
            raise RuntimeError(f"Tavily extract 未返回正文: {reason}")
        first = results[0]
        raw_md = str(first.get("raw_content") or first.get("content") or "").strip()
        if not raw_md:
            raise RuntimeError("Tavily extract 返回空正文")
        return FetchPageResult(
            url=str(first.get("url") or url),
            title=str(first.get("title") or url),
            content=raw_md,
            rendered_by="tavily_extract",
        )


class MultiSearchProvider(SearchProvider):
    """Configurable multi-backend SearchProvider supporting DeepSeek and Tavily with automatic failover."""

    def __init__(
        self,
        config: WebSearchToolConfig,
        *,
        deepseek: Optional[SearchProvider] = None,
        tavily: Optional[SearchProvider] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._backends: Dict[str, SearchProvider] = {
            "deepseek": deepseek or DeepSeekSearchProvider(config, transport=transport),
            "tavily": tavily or TavilySearchProvider(config, transport=transport),
        }
        self._fetch_unsupported: set[str] = set()

    def update_config(self, config: WebSearchToolConfig) -> None:
        self.config = config
        self._fetch_unsupported.clear()
        for backend in self._backends.values():
            upd = getattr(backend, "update_config", None)
            if callable(upd):
                upd(config)
            elif hasattr(backend, "config"):
                backend.config = config

    async def aclose(self) -> None:
        for backend in self._backends.values():
            close = getattr(backend, "aclose", None)
            if close is not None:
                await close()

    def _ordered_backend_names(self, *, operation: str) -> List[str]:
        mode = str(self.config.provider or "deepseek").strip().lower()
        if mode in ("deepseek", "tavily"):
            names: List[str] = [mode]
            # Allow explicit fallback_order to extend single-mode if configured
            for fb in getattr(self.config, "fallback_order", []) or []:
                fb_norm = str(fb).strip().lower()
                if fb_norm in self._backends and fb_norm not in names:
                    names.append(fb_norm)
            # If the companion backend has credentials, keep it as automatic resilience fallback
            other = "tavily" if mode == "deepseek" else "deepseek"
            if other not in names and self._backend_has_key(other):
                names.append(other)
            # Tavily /extract natively handles JS/modern pages as Markdown whereas
            # DeepSeek /tools/fetch frequently returns 403/timeout on external sites;
            # prefer Tavily first for fetch whenever a Tavily key is configured.
            if operation == "fetch" and "tavily" in names and self._backend_has_key("tavily"):
                names = ["tavily"] + [n for n in names if n != "tavily"]
            return names

        # mode == "auto" (or unknown -> auto)
        configured_order = [
            str(item).strip().lower()
            for item in (getattr(self.config, "fallback_order", []) or [])
            if str(item).strip().lower() in self._backends
        ]
        base_order = configured_order or ["tavily", "deepseek"]
        for name in ("tavily", "deepseek"):
            if name not in base_order:
                base_order.append(name)

        keyed = [name for name in base_order if self._backend_has_key(name)]
        return keyed or base_order

    def _backend_has_key(self, name: str) -> bool:
        backend = self._backends.get(name)
        if backend is None:
            return False
        checker = getattr(backend, "has_credentials", None)
        if callable(checker):
            return bool(checker())
        return True

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchHit]:
        order = self._ordered_backend_names(operation="search")
        last_exc: Optional[Exception] = None
        for idx, name in enumerate(order):
            backend = self._backends[name]
            try:
                return await backend.search(query, max_results=max_results)
            except Exception as exc:
                last_exc = exc
                if idx + 1 < len(order):
                    logger.warning(
                        "web_search backend '%s' failed (%s: %s); falling back to '%s'",
                        name,
                        type(exc).__name__,
                        str(exc)[:300],
                        order[idx + 1],
                    )
        assert last_exc is not None
        raise last_exc

    async def fetch(self, url: str) -> FetchPageResult:
        order = [
            name
            for name in self._ordered_backend_names(operation="fetch")
            if name not in self._fetch_unsupported
        ]
        if not order:
            raise RuntimeError("所有上游 fetch 后端当前均不可用，切换直连抓取")
        last_exc: Optional[Exception] = None
        for idx, name in enumerate(order):
            backend = self._backends[name]
            try:
                res = await backend.fetch(url)
                if (res.content or "").strip():
                    return res
                raise RuntimeError(f"backend '{name}' returned empty content")
            except Exception as exc:
                last_exc = exc
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                # Only disable a backend for the session on 405/501 (method/route genuinely
                # unimplemented). Note: DeepSeek /tools/fetch forwards target-site 404/403
                # status codes, so 404/403 must fall back per-URL rather than disabling the backend.
                if status_code in (405, 501):
                    self._fetch_unsupported.add(name)
                    logger.info(
                        "web_fetch backend '%s' endpoint unavailable (HTTP %s); disabling for session",
                        name,
                        status_code,
                    )
                elif idx + 1 < len(order):
                    logger.warning(
                        "web_fetch backend '%s' failed (%s: %s); trying '%s'",
                        name,
                        type(exc).__name__,
                        str(exc)[:300],
                        order[idx + 1],
                    )
        assert last_exc is not None
        raise last_exc


def build_search_provider(
    config: WebSearchToolConfig,
    *,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> SearchProvider:
    """Build the configured SearchProvider (supports deepseek, tavily, and auto multi-backend)."""
    return MultiSearchProvider(config, transport=transport)


class WebSearchTool(Tool):
    name = "web_search"
    description = (
        "联网搜索实时信息、技术文档、版本发布说明或未知报错解决方案。"
        "当问题涉及最新动态或需要核实外部资料时优先使用。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "精准搜索关键词或问题，支持 site: 等语法",
            },
            "max_results": {
                "type": "integer",
                "description": "返回结果条数（默认 5，最大 10）",
                "minimum": 1,
                "maximum": 10,
            },
        },
        "required": ["query"],
    }

    def __init__(self, config: WebSearchToolConfig, provider: Optional[SearchProvider] = None) -> None:
        self.config = config
        self.provider = provider or build_search_provider(config)

    def update_config(self, config: WebSearchToolConfig) -> None:
        """Rebind the tool and its provider to a hot-reloaded config."""
        self.config = config
        update = getattr(self.provider, "update_config", None)
        if callable(update):
            update(config)
        elif hasattr(self.provider, "config"):
            self.provider.config = config

    async def aclose(self) -> None:
        close = getattr(self.provider, "aclose", None)
        if close is not None:
            await close()

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        q = str(arguments.get("query") or "")[:24]
        return f"正在联网搜索：{q}…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return ToolResult(ok=False, output="query 不能为空", summary="缺少搜索词", status="error")
        max_results = min(
            10,
            max(1, int(arguments.get("max_results") or self.config.max_results)),
        )
        try:
            hits = await self.provider.search(query, max_results=max_results)
        except Exception as exc:
            safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            logger.warning("web_search failed: %s", safe_err)
            return ToolResult(
                ok=False,
                output=f"联网搜索失败: {safe_err}",
                summary="联网搜索失败",
                status="error",
            )

        if not hits:
            return ToolResult(ok=True, output="未检索到相关网页结果。", summary="无搜索结果")

        is_worker = getattr(ctx, "worker_mandate", None) is not None
        summary_cap = 1200 if is_worker else 420
        lines = [f"以下为「{query}」的实时联网搜索结果（共 {len(hits)} 条）："]
        for i, hit in enumerate(hits, start=1):
            meta_parts = [p for p in (hit.site_name, hit.date[:10] if hit.date else "") if p]
            meta_str = f" ({' | '.join(meta_parts)})" if meta_parts else ""
            lines.append(
                f"{i}. **{hit.title}**{meta_str}\n"
                f"   URL: {hit.url}\n"
                f"   摘要: {truncate_head_tail(hit.summary, summary_cap)}"
            )
        rendered = ctx.config.redact_secrets("\n".join(lines))
        search_cap = (
            max(40_000, int(self.config.max_fetch_chars or 6000))
            if is_worker
            else int(self.config.max_fetch_chars or 6000)
        )
        return ToolResult(
            ok=True,
            output=truncate_head_tail(rendered, search_cap) if len(rendered) > search_cap else rendered,
            summary=f"联网搜索命中 {len(hits)} 条结果",
            metadata={"count": len(hits)},
        )


async def _invoke_direct_fetch(
    url: str,
    *,
    timeout_seconds: float,
    browser_fallback: bool,
) -> FetchPageResult:
    """Call `direct_fetch` while staying compatible with test doubles that omit `browser_fallback`."""
    import inspect

    try:
        params = inspect.signature(direct_fetch).parameters
        accepts_browser = "browser_fallback" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts_browser = True
    if accepts_browser:
        return await direct_fetch(
            url,
            timeout_seconds=timeout_seconds,
            browser_fallback=browser_fallback,
        )
    return await direct_fetch(url, timeout_seconds=timeout_seconds)


class WebFetchTool(Tool):
    name = "web_fetch"
    description = "读取并提取指定网页 URL 的 Markdown 正文内容（保留标题、表格与链接），适合深入阅读 web_search 返回的链接。"
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "以 http:// 或 https:// 开头的网页地址",
            }
        },
        "required": ["url"],
    }

    def __init__(self, config: WebSearchToolConfig, provider: Optional[SearchProvider] = None) -> None:
        self.config = config
        self.provider = provider or build_search_provider(config)
        self._provider_fetch_unsupported = False

    def update_config(self, config: WebSearchToolConfig) -> None:
        """Rebind the tool and its provider to a hot-reloaded config."""
        self.config = config
        self._provider_fetch_unsupported = False
        update = getattr(self.provider, "update_config", None)
        if callable(update):
            update(config)
        elif hasattr(self.provider, "config"):
            self.provider.config = config

    async def aclose(self) -> None:
        close = getattr(self.provider, "aclose", None)
        if close is not None:
            await close()

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在读取网页正文…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        url = str(arguments.get("url") or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            return ToolResult(
                ok=False,
                output="url 必须以 http:// 或 https:// 开头",
                summary="URL 格式无效",
                status="error",
            )
        use_browser_fallback = bool(getattr(self.config, "browser_fallback", True))
        if self._provider_fetch_unsupported:
            try:
                page = await _invoke_direct_fetch(
                    url,
                    timeout_seconds=self.config.timeout_seconds,
                    browser_fallback=use_browser_fallback,
                )
            except Exception as direct_exc:
                direct_err = ctx.config.redact_secrets(
                    f"{type(direct_exc).__name__}: {direct_exc}"
                )
                return ToolResult(
                    ok=False,
                    output=f"读取网页失败（直连）: {direct_err}",
                    summary="读取网页失败",
                    status="error",
                )
        else:
            try:
                page = await self.provider.fetch(url)
            except Exception as exc:
                safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in (405, 501):
                    self._provider_fetch_unsupported = True
                    logger.info(
                        "web_fetch provider endpoint unavailable (HTTP %s); switching directly to HTTP fetch for this session",
                        status_code,
                    )
                else:
                    logger.warning(
                        "web_fetch provider failed (%s); trying direct HTTP", safe_err
                    )
                try:
                    page = await _invoke_direct_fetch(
                        url,
                        timeout_seconds=self.config.timeout_seconds,
                        browser_fallback=use_browser_fallback,
                    )
                except Exception as direct_exc:
                    direct_err = ctx.config.redact_secrets(
                        f"{type(direct_exc).__name__}: {direct_exc}"
                    )
                    return ToolResult(
                        ok=False,
                        output=(
                            f"读取网页失败: {safe_err}; "
                            f"直连回退也失败: {direct_err}"
                        ),
                        summary="读取网页失败",
                        status="error",
                    )
        if not (page.content or "").strip():
            try:
                page = await _invoke_direct_fetch(
                    url,
                    timeout_seconds=self.config.timeout_seconds,
                    browser_fallback=use_browser_fallback,
                )
            except Exception:
                logger.debug("web_fetch direct fallback after empty body failed")

        body = ctx.config.redact_secrets(page.content or "")
        # Inside long-running background workers, avoid blind 6K head/tail truncation
        # that destroys mid-page pricing tables/citations; pass full Markdown (up to
        # an 80K safety ceiling) so ObservationStore + reference-aware context
        # compaction manage token budget without losing information.
        is_worker = getattr(ctx, "worker_mandate", None) is not None
        fetch_cap = (
            max(80_000, int(self.config.max_fetch_chars or 6000))
            if is_worker
            else int(self.config.max_fetch_chars or 6000)
        )
        trimmed = truncate_head_tail(body, fetch_cap) if len(body) > fetch_cap else body
        return ToolResult(
            ok=True,
            output=f"# {page.title}\nURL: {page.url}\n\n{trimmed}",
            summary=f"已读取网页「{page.title[:24]}」",
        )
