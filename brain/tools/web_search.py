from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional

import httpx

from brain.config import WebSearchToolConfig
from brain.http_client import PooledHTTPClientMixin
from brain.tools.base import Tool, ToolExecutionContext, ToolResult, truncate_head_tail
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.web_search")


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


class SearchProvider(ABC):
    """Pluggable web search and page-fetch provider interface."""

    @abstractmethod
    async def search(self, query: str, *, max_results: int = 5) -> List[SearchHit]:
        """Search the web for `query`."""

    @abstractmethod
    async def fetch(self, url: str) -> FetchPageResult:
        """Fetch clean Markdown/text content for `url`."""


class _HTMLTextExtractor(HTMLParser):
    _SKIP = {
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


async def direct_fetch(
    url: str,
    *,
    timeout_seconds: float = 20.0,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> FetchPageResult:
    """Fetch a public page without the DeepSeek /tools/fetch endpoint.

    Some API-compatible hosts do not implement the proprietary fetch route;
    a direct GET keeps web_fetch useful instead of failing every URL with 404.
    Each hop connects only to the IPs validated for that hop while preserving
    the original Host header and TLS SNI/certificate hostname.
    """
    from urllib.parse import urljoin, urlsplit, urlunsplit

    from brain.browser_security import resolve_browser_url

    timeout = httpx.Timeout(max(5.0, float(timeout_seconds)), connect=8.0)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
    }
    current_url = url
    for hop in range(4):
        resolved = resolve_browser_url(current_url)
        parsed = urlsplit(current_url)
        request_headers = dict(headers)
        request_headers["Host"] = resolved.authority
        extensions = {"sni_hostname": resolved.host} if parsed.scheme == "https" else {}
        response: Optional[httpx.Response] = None
        last_error: Optional[Exception] = None
        for address in resolved.addresses:
            connect_host = f"[{address}]" if ":" in address else address
            default_port = 443 if parsed.scheme == "https" else 80
            netloc = connect_host if resolved.port == default_port else f"{connect_host}:{resolved.port}"
            pinned_url = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))
            try:
                async with httpx.AsyncClient(
                    follow_redirects=False,
                    timeout=timeout,
                    transport=transport,
                    trust_env=False,
                ) as client:
                    response = await client.get(
                        pinned_url,
                        headers=request_headers,
                        extensions=extensions,
                    )
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_error = exc
        if response is None:
            raise ValueError(f"无法连接已校验的公开地址: {last_error or '无可用地址'}")
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("location")
            if not location:
                raise ValueError("重定向缺少 Location")
            if hop >= 3:
                raise ValueError("网页重定向超过 3 跳")
            current_url = urljoin(current_url, location)
            continue
        response.raise_for_status()
        final_url = current_url
        content_type = str(response.headers.get("content-type") or "").lower()
        body = response.text
        break
    else:  # pragma: no cover - loop always returns or raises
        raise ValueError("网页重定向失败")
    if len(body) > 2_000_000:
        body = body[:2_000_000]
    if "html" in content_type:
        title, text = _html_to_text(body)
        return FetchPageResult(
            url=final_url,
            title=title or final_url,
            content=text or body,
        )
    if content_type and not any(
        token in content_type
        for token in ("text/", "json", "xml", "javascript")
    ):
        raise ValueError(f"不支持的内容类型: {content_type}")
    return FetchPageResult(url=final_url, title=final_url, content=body)


class DeepSeekSearchProvider(PooledHTTPClientMixin, SearchProvider):
    """Official DeepSeek Search & Fetch API provider (`/v1/tools/search` and `/v1/tools/fetch`)."""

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

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchHit]:
        if not self.config.api_key:
            raise RuntimeError("WebSearchTool 缺少 DeepSeek API Key。")
        url = f"{self.config.base_url}/tools/search"
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=8.0)
        client = self._pooled_client(timeout)
        resp = await client.post(
            url, headers=self._headers(), json={"query": query}, timeout=timeout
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
        )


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
        self.provider = provider or DeepSeekSearchProvider(config)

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
            return ToolResult(
                ok=True,
                output="未检索到相关网页结果。",
                summary="无搜索结果",
                data={"items": []},
            )

        lines = [f"以下为「{query}」的实时联网搜索结果（共 {len(hits)} 条）："]
        for i, hit in enumerate(hits, start=1):
            meta_parts = [p for p in (hit.site_name, hit.date[:10] if hit.date else "") if p]
            meta_str = f" ({' | '.join(meta_parts)})" if meta_parts else ""
            lines.append(
                f"{i}. **{hit.title}**{meta_str}\n"
                f"   URL: {hit.url}\n"
                f"   摘要: {truncate_head_tail(hit.summary, 420)}"
            )
        rendered = ctx.config.redact_secrets("\n".join(lines))
        items = [
            {
                key: ctx.config.redact_secrets(value) if isinstance(value, str) else value
                for key, value in asdict(hit).items()
            }
            for hit in hits
        ]
        return ToolResult(
            ok=True,
            output=truncate_head_tail(rendered, self.config.max_fetch_chars),
            summary=f"联网搜索命中 {len(hits)} 条结果",
            metadata={"count": len(hits)},
            data={"items": items},
        )


class WebFetchTool(Tool):
    name = "web_fetch"
    description = "读取并提取指定网页 URL 的 Markdown 正文内容，适合深入阅读 web_search 返回的链接。"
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
        self.provider = provider or DeepSeekSearchProvider(config)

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
        from brain.browser_security import validate_browser_url
        try:
            validate_browser_url(url)
        except ValueError as exc:
            safe_err = ctx.config.redact_secrets(str(exc))
            return ToolResult(
                ok=False,
                output=f"URL 未通过安全校验: {safe_err}",
                summary="URL 被安全策略拒绝",
                status="blocked",
            )
        try:
            page = await self.provider.fetch(url)
        except Exception as exc:
            safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            logger.warning(
                "web_fetch provider failed (%s); trying direct HTTP", safe_err
            )
            try:
                page = await direct_fetch(
                    url, timeout_seconds=self.config.timeout_seconds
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
                page = await direct_fetch(
                    url, timeout_seconds=self.config.timeout_seconds
                )
            except Exception:
                logger.debug("web_fetch direct fallback after empty body failed")

        body = ctx.config.redact_secrets(page.content or "")
        trimmed = truncate_head_tail(body, self.config.max_fetch_chars)
        return ToolResult(
            ok=True,
            output=f"# {page.title}\nURL: {page.url}\n\n{trimmed}",
            summary=f"已读取网页「{page.title[:24]}」",
            data={
                "url": ctx.config.redact_secrets(page.url),
                "title": ctx.config.redact_secrets(page.title),
                "content": trimmed,
            },
        )
