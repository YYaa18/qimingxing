from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List

from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import CardAction, OutputCardPayload, RiskLevel

MAX_INTERACTIVE_HTML_BYTES = 48 * 1024
MAX_SURFACE_ACTIONS = 4
MIN_HEIGHT_HINT = 120
MAX_HEIGHT_HINT = 680
DEFAULT_HEIGHT_HINT = 320

_FORBIDDEN_BLOCK_TAG_RE = re.compile(
    r"<\s*(iframe|object|embed|applet|frameset|frame)\b[^>]*>.*?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_FORBIDDEN_VOID_TAG_RE = re.compile(
    r"<\s*(?:iframe|object|embed|applet|base|meta|link|frameset|frame)\b[^>]*/?\s*>",
    re.IGNORECASE,
)
_EXTERNAL_SCRIPT_RE = re.compile(
    r"<\s*script\b[^>]*\bsrc\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)[^>]*>.*?<\s*/\s*script\s*>",
    re.IGNORECASE | re.DOTALL,
)
_EXTERNAL_URL_ATTR_RE = re.compile(
    r"""(\b(?:src|href|action|formaction|poster|xlink:href)\s*=\s*)(?:"\s*(?:https?:|//|javascript:|vbscript:)[^"]*"|'\s*(?:https?:|//|javascript:|vbscript:)[^']*')""",
    re.IGNORECASE,
)
_CSS_EXTERNAL_URL_RE = re.compile(
    r"""url\(\s*['"]?\s*(?:https?:|//|javascript:)[^)]*\)""",
    re.IGNORECASE,
)


def sanitize_interactive_html(raw_html: str) -> str:
    """Strip external network vectors and forbidden embed tags before sending to WKWebView.

    Defense-in-depth alongside the WKWebView CSP (`default-src 'none'`).
    Inline `<style>`, `<script>`, `<svg>`, and `data:`/`blob:` images are preserved.
    """
    text = str(raw_html or "").strip()
    if not text:
        return ""
    text = _FORBIDDEN_BLOCK_TAG_RE.sub("", text)
    text = _FORBIDDEN_VOID_TAG_RE.sub("", text)
    text = _EXTERNAL_SCRIPT_RE.sub("", text)
    text = _EXTERNAL_URL_ATTR_RE.sub(r'\1"#"', text)
    text = _CSS_EXTERNAL_URL_RE.sub("none", text)
    return text.strip()


def _normalize_actions(raw_actions: Any) -> List[CardAction]:
    if not isinstance(raw_actions, list):
        return []
    actions: List[CardAction] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_actions[:MAX_SURFACE_ACTIONS], start=1):
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id") or f"act_{idx}").strip()
        clean_id = re.sub(r"[^A-Za-z0-9_.-]", "_", raw_id)[:40]
        if not clean_id or clean_id in ("dismiss", "copy") or clean_id in seen:
            continue
        label = str(item.get("label") or "").strip()[:36]
        prompt = str(item.get("prompt") or "").strip()[:400]
        if not label or not prompt:
            continue
        seen.add(clean_id)
        actions.append(CardAction(id=clean_id, label=label, kind="prompt", prompt=prompt))
    return actions


class RenderUISurfaceTool(Tool):
    """A2UI-aligned interactive UI surface emitter backed by `qmx.interactive_html`."""

    name = "render_ui_surface"
    description = (
        "在断网沙箱中渲染受控交互界面卡片（如计算器、滑块、可交互对比表或 SVG 原理图），"
        "让首屏容纳核心结论与完整主图，按问题选择趋势、直接标注的对比条或贡献分解，避免同权指标方块堆叠。"
        "兼顾深浅主题，颜色搭配文字或形状；长标签可换行，明细可展开，零值与缺失分开。"
        "正负条形图按含合计的最大绝对值统一缩放，居中零轴时单侧不超过绘图区的一半。次要文字用 var(--qmx-text-secondary)。"
        "并附带纯文本兜底（fallback_markdown）。输入仅限自包含 HTML/SVG/JS body 片段，使用 var(--qmx-*) 主题变量与 "
        "window.qmx（dataModel/saveState/sendAction/copy），禁止外链网络请求；纯静态文本足够清晰时无需调用。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "简短标题"},
            "html": {"type": "string", "description": "自包含 HTML/SVG/JS body 片段，禁外链"},
            "fallback_markdown": {"type": "string", "description": "纯文本/Markdown 兜底摘要"},
            "data_model": {"type": "object", "description": "可选初始状态 JSON"},
            "height_hint": {
                "type": "integer",
                "minimum": MIN_HEIGHT_HINT,
                "maximum": MAX_HEIGHT_HINT,
            },
            "actions": {
                "type": "array",
                "maxItems": MAX_SURFACE_ACTIONS,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "label": {"type": "string"},
                        "prompt": {"type": "string"},
                    },
                    "required": ["id", "label", "prompt"],
                },
            },
        },
        "required": ["title", "html", "fallback_markdown"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        title = str(arguments.get("title") or "").strip()[:20]
        return f"正在构建交互界面：{title}…" if title else "正在构建交互界面…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        title = str(arguments.get("title") or "").strip()[:80]
        raw_html = str(arguments.get("html") or "")
        fallback_markdown = str(arguments.get("fallback_markdown") or "").strip()[:8000]

        if not title:
            return ToolResult(ok=False, output="title 不能为空。", summary="缺少标题", status="error")
        if not raw_html.strip():
            return ToolResult(ok=False, output="html 不能为空。", summary="缺少界面内容", status="error")
        if len(raw_html.encode("utf-8")) > MAX_INTERACTIVE_HTML_BYTES:
            return ToolResult(
                ok=False,
                output=f"html 体积超过 {MAX_INTERACTIVE_HTML_BYTES // 1024} KB 上限，请精简样式与脚本后重试。",
                summary="界面代码过大",
                status="error",
            )

        clean_html = sanitize_interactive_html(raw_html)
        if not clean_html:
            return ToolResult(
                ok=False,
                output="html 经安全过滤后为空，请仅使用内联 HTML/CSS/SVG/JS。",
                summary="界面内容无效",
                status="error",
            )

        raw_height = arguments.get("height_hint", DEFAULT_HEIGHT_HINT)
        try:
            height_hint = max(MIN_HEIGHT_HINT, min(MAX_HEIGHT_HINT, int(raw_height)))
        except (TypeError, ValueError):
            height_hint = DEFAULT_HEIGHT_HINT

        raw_model = arguments.get("data_model")
        data_model = dict(raw_model) if isinstance(raw_model, dict) else {}
        actions = _normalize_actions(arguments.get("actions"))
        actions.append(CardAction(id="dismiss", label="收起", kind="dismiss"))

        card_id = f"card_{uuid.uuid4().hex[:10]}"
        payload = OutputCardPayload(
            card_id=card_id,
            card_type="interactive_html",
            title=title,
            content_markdown=fallback_markdown or title,
            catalog_id="qmx.interactive_html",
            surface_version=1,
            props={
                "html": clean_html,
                "height_hint": height_hint,
            },
            data_model=data_model,
            actions=actions,
        )

        emitter = getattr(ctx, "_on_emit_card", None)
        if emitter is not None:
            await emitter(payload)

        return ToolResult(
            ok=True,
            output=(
                f"已向用户渲染交互界面卡片「{title}」（card_id={card_id}）。"
                "界面已直接展示在对话中，请只用 1–2 句简洁口语引导或补充要点，不要重复输出 HTML 代码或大段文字。"
            ),
            summary=f"已生成交互界面：{title}",
            metadata={
                "card_id": card_id,
                "catalog_id": "qmx.interactive_html",
                "height_hint": height_hint,
            },
        )
