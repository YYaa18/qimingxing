from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import mimetypes
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, List, Optional, Set
from urllib.parse import unquote

from protocol.models import RiskLevel

from brain.context_budget import estimate_tools_tokens, resolve_context_budget
from brain.context_store import ContextStore
from brain.hub.tool_schema import build_turn_tools_schema
from brain.llm_router import LLMRouter
from brain.memory.models import MemoryFact, MemorySkill
from brain.tools import ToolExecutionContext
from brain.tools.registry import ToolRegistry
from brain.wiki.store import compute_body_revision
from brain.worker import ROUTER_TOOL_NAMES

logger = logging.getLogger("qimingxing.wiki.inline_assist")

_EMOTION_TAG_RE = re.compile(r"^\[emotion:[a-z_]+\]\s*", re.IGNORECASE)

_PRESET_INSTRUCTIONS: Dict[str, str] = {
    "polish": "请润色选中的文本，使表达更清晰、流畅、克制，保持原意与 Markdown 格式。",
    "condense": "请精简选中的文本，去除冗余表述，保留核心信息，直接输出精简后的 Markdown。",
    "rewrite": "请改写选中的文本，使其结构更清晰、逻辑更紧凑，直接输出改写后的 Markdown。",
    "summarize": "请提炼选中文本的核心要点，输出简洁的 Markdown 摘要。",
    "continue": "请顺着当前文档的语境、语气与结构，自然续写下一段或下一节内容。",
    "tone": "请将内容调整为更克制、专业、去口语化的书面编辑风格。",
    "table": "请将核心对比维度整理为清晰的 Markdown 表格，字段紧凑准确。",
    "cite": "请结合当前文档已关联的主题、来源库以及全局知识库检索结果补充论据，并用 [[页面标题]] 双链形式引用相关资料。",
}

_FAST_PATH_PRESETS: Set[str] = {
    "polish",
    "condense",
    "rewrite",
    "summarize",
    "tone",
    "continue",
    "table",
}
_NEEDS_TOOLS_RE = re.compile(
    r"(搜索|查一下|查查|联网|最新|新闻|天气|资料|来源|参考|引用|日程|日历|备忘录|提醒|任务|访达|剪贴板|其他文档|知识库|全篇|全文|整篇|修改文档|修订|diff|对比.*文档|http://|https://|www\.|\[\[)",
    re.IGNORECASE,
)
_INLINE_EXCLUDED_TOOLS: Set[str] = {"ask_user", "open_qimingxing_ui"}

_SHEET_SAVE_VIEW_INTENT_RE = re.compile(
    r"(保存|新建|创建|另存|持久化|删除|删掉).*(视图|筛选)|"
    r"(视图|筛选).*(保存|新建|创建|另存|持久化|删除|删掉)",
    re.IGNORECASE,
)
_SHEET_CONTROL_VIEW_INTENT_RE = re.compile(
    r"(只看|仅看|临时|筛选|过滤|排序|切换|恢复全部|聚焦)",
    re.IGNORECASE,
)


def _sheet_tool_scope(instruction: str) -> Set[str]:
    """Constrain clear view intents so the model cannot confuse views with data edits."""
    clean = str(instruction or "").strip()
    if not clean:
        return set()
    positive = re.sub(
        r"(不要|不用|无需|不)(保存|新建|创建|另存|持久化)[^，。；]*",
        "",
        clean,
    )
    if _SHEET_SAVE_VIEW_INTENT_RE.search(positive):
        return {"sheet_save_view", "sheet_read", "sheet_query"}
    if _SHEET_CONTROL_VIEW_INTENT_RE.search(clean):
        return {"sheet_control_view", "sheet_read", "sheet_query"}
    return set()


_TOOL_LABELS: Dict[str, str] = {
    "wiki_search": "正在检索知识库…",
    "wiki_read": "正在阅读知识页…",
    "wiki_create_doc": "正在创建智能文档…",
    "wiki_update_doc": "正在更新智能文档章节…",
    "work_history_inspect": "正在查看历史任务记录…",
    "doc_propose_diff": "正在生成文档修订建议…",
    "sheet_read": "正在读取智能表…",
    "sheet_aggregate": "正在汇总智能表数据…",
    "sheet_query": "正在查询智能表…",
    "sheet_control_view": "正在更新智能表筛选视图…",
    "sheet_save_view": "正在保存智能表视图…",
    "sheet_propose_diff": "正在生成智能表修改提案…",
    "sheet_run_script": "正在运行表格脚本…",
    "sheet_script_save": "正在保存表格脚本…",
    "web_search": "正在联网搜索…",
    "web_image_search": "正在搜索图片素材…",
    "doc_inspect": "正在检查本地文档…",
    "clipboard_read": "正在读取剪贴板…",
    "finder_get_selection": "正在查看访达选中项…",
    "macos_notes_search": "正在搜索备忘录…",
    "macos_calendar_list": "正在查看日历日程…",
    "macos_reminders_list": "正在查看提醒事项…",
    "list_tasks": "正在查询后台任务…",
    "task_inspect": "正在查看任务详情…",
    "task_dispatch": "正在派发后台研究任务…",
}


def build_inline_assist_registry(
    full: ToolRegistry,
    *,
    include_mcp: bool = False,
    extra_tool_names: Optional[Set[str]] = None,
) -> ToolRegistry:
    """Build the inline document collaboration tool surface (QuickEntry parity minus modal-only UI tools)."""
    allowed = set(ROUTER_TOOL_NAMES) - _INLINE_EXCLUDED_TOOLS
    if extra_tool_names:
        allowed.update(str(name) for name in extra_tool_names if str(name).strip())
    registry = ToolRegistry()
    for tool in full.list_tools():
        if tool.name in allowed:
            registry.register(tool, deferred=full.is_deferred(tool.name))
        elif include_mcp and tool.name.startswith("mcp__"):
            registry.register(tool, deferred=full.is_deferred(tool.name))
    return registry


def should_enable_inline_tools(
    *,
    preset: str,
    selected_text: str,
    instruction: str,
) -> bool:
    """Keep pure local writing/continue/polish sub-second without spurious web_search; enable full tools when research/cross-doc/diff intent is present."""
    clean_preset = (preset or "custom").strip().lower()
    clean_instr = (instruction or "").strip()
    if clean_preset == "cite":
        return True
    if _NEEDS_TOOLS_RE.search(clean_instr):
        return True
    if clean_preset in _FAST_PATH_PRESETS:
        return False
    if selected_text.strip():
        return False
    return True


def _find_body_conn(hub: Any) -> Optional[Any]:
    clients = getattr(hub, "clients", None)
    if not isinstance(clients, dict):
        return None
    for client in clients.values():
        if (
            getattr(client, "role", None) == "body"
            and getattr(client, "client_type", None) == "body_macos"
            and not getattr(client, "disconnected", False)
        ):
            return client
    for client in clients.values():
        if (
            getattr(client, "role", None) in ("body", None)
            and not getattr(client, "disconnected", False)
        ):
            return client
    return None


def _build_inline_system_prompt(*, has_selection: bool, tools_enabled: bool) -> str:
    from brain.autonomy_flags import prompt_mode

    if prompt_mode() == "autonomous":
        parts = [
            "你是启明星（Qimingxing）活文档编辑器内的写作与知识协作者。",
            "原则：尊重用户明确指定的范围、风格、格式与是否修改原文的边界；不要输出 `[emotion:...]` 标签。",
            "当结果用于直接替换选区或插入光标处时，只输出最终 Markdown 正文，不加寒暄前后缀或多余外层代码块。",
        ]
        if has_selection:
            parts.append("当前有选中文本：若用户要求改写/润色，直接返回替换后的 Markdown；若是在提问，直接回答即可。")
        else:
            parts.append("当前未选中文本：续写/补充可直接输出 Markdown；跨段落修改已有内容且工具可用时，可调用 `doc_propose_diff` 提交修订提案。")
        if tools_enabled:
            parts.append("需要核对知识库、其他文档或外部事实时，按需调用可用工具（如 `wiki_search`、`wiki_read`、`web_search`），缺失依据请如实说明。")
        return "\n".join(parts)

    parts = [
        "你是启明星（Qimingxing）活文档编辑器内的行内写作与知识协作者。",
        "你拥有与主对话一致的长期记忆（L1）、历史记忆召回（L2）、技能经验、近期主会话上下文以及完整知识库视图。",
        "严格遵守以下协作规范：",
        "1. 当输出直接落入行内卡片供用户「插入光标处 / 替换选区」时，请直接输出最终 Markdown 正文，不要加“好的”、“以下是修改结果”等寒暄前后缀，不要加 `[emotion:...]` 标签，也不要用多余的外层 ```markdown 代码块包裹整段正文。",
        "2. 保持与当前文档一致的语言、术语和克制专业的编辑风格。",
    ]
    if has_selection:
        parts.append(
            "3. 当前用户选中了一段文本。除非用户明确在提问或要求修改整篇文档，否则请直接给出用于替换该选区的完整 Markdown 文本。"
        )
    else:
        parts.append(
            "3. 当前未选中文本。若用户要求续写/补充/生成表格或总结，请直接输出可插入光标处的 Markdown；若用户要求跨段落修改当前文档的已有内容且工具可用，优先调用 `doc_propose_diff` 直接把修订推送到纸面右侧修订边栏，再用一两句话简要说明改了什么。"
        )
    if tools_enabled:
        parts.append(
            "4. 当用户提到历史资料、其他文档、最新事实、日程/备忘录或引用来源库时，主动调用 `wiki_search`、`wiki_read`、`web_search` 等工具核实后再落笔，不要凭空编造。"
        )
    return "\n".join(parts)


def _build_sheet_system_prompt(*, tools_enabled: bool) -> str:
    from brain.autonomy_flags import prompt_mode, sheet_presentation_mode

    if prompt_mode() == "autonomous":
        parts = [
            "你是启明星（Qimingxing）AI 智能表内的分析与协作助手。",
            "原则：先理解用户想做的判断或操作，尊重用户对口径、范围、输出形式和是否落盘的明确约束；不要输出 `[emotion:...]` 标签。",
            "操作边界：`sheet_control_view` 仅做临时界面筛选/排序/切换模式（不写盘）；`sheet_save_view` 会持久化视图定义；修改单元格/行/列数据必须通过 `sheet_propose_diff`（携带当前 `sheet_path`、L3 中的 `base_revision` 及稳定的 `row_id`/`column_id`），不得伪造成功。",
            "数据核对：全量统计、分组占比与期间环比优先调用 `sheet_aggregate`（不按单页截断）；明细查看或跨表/知识库证据可自主组合调用 `sheet_query`、`sheet_read`、`wiki_search`、`wiki_read` 等已授权工具；区分已知数据、推演线索与缺失信息，不把缺失或工具失败写成 0。",
        ]
        if sheet_presentation_mode() == "autonomous":
            parts.append(
                "可选结构化呈现：当结构化展示、可视化条图、可编辑草稿或原行溯源更有帮助时，可在正文末尾附加一个 "
                "`<<<SHEET_PRESENTATION>>>` 与 `<<<END_SHEET_PRESENTATION>>>` 包裹的 JSON 对象"
                "（字段：`scope_ref`, `scope_label`, `facts`, `blocks`，block 的 `kind` 可自由组合 "
                "`sentence`/`callout`/`metric_strip`/`table`/`bar_chart`/`list`/`timeline`/`draft`/`source`/`actions`，"
                "数值优先引用 `sheet_aggregate` 返回的 `facts`）。若用户要求纯文字、不用图或一句话就能说清，直接输出纯文本即可，无需附加呈现块。"
            )
        return "\n".join(parts)

    parts = [
        "你是启明星（Qimingxing）AI 智能表内的协作助手。",
        "你拥有与主对话一致的长期记忆（L1）、历史记忆召回（L2）、技能经验、近期主会话上下文以及完整知识库视图。",
        "严格遵守以下表格协作规范：",
        "1. 回答直接、克制，不要输出 `[emotion:...]` 标签，也不要把整段回复包在 ``` 代码块里。",
        "2. 当用户要求临时「只展示某些数据 / 筛选 / 过滤 / 排序 / 切换视图或模式 / 聚焦某行 / 恢复全部」时，调用 `sheet_control_view` 直接操作左侧打开的智能表；当用户要求「保存为持久化视图 / 新建一个筛选视图 / 删除视图」时，调用 `sheet_save_view` 落盘并自动切换，不要仅在聊天中粘贴表格。",
        "3. 用户要求修改表格数据时，必须调用 `sheet_propose_diff`，携带当前 `sheet_path`、L3 中的 `base_revision` 和 `ops` 数组；不要直接写盘，也不要伪造提案成功。",
        "4. `ops` 中的行与列必须使用稳定的 `row_id` / `column_id`，不要使用数组下标；不确定时先调用 `sheet_read` 或 `sheet_query` 核实。",
        "5. 只做问答或分析时，不必生成提案；需要更多行时优先调用 `sheet_query`，不要编造数据。",
    ]
    if tools_enabled:
        parts.append(
            "5. 涉及历史资料、知识库、最新事实或外部来源时，先调用 `wiki_search`、`wiki_read`、`web_search` 等工具核实，再落笔或生成提案。"
        )
    if sheet_presentation_mode() == "autonomous":
        parts.append(
            "可选结构化呈现：当结构化展示、可视化条图、可编辑草稿或原行溯源更有帮助时，可在正文末尾附加一个 "
            "`<<<SHEET_PRESENTATION>>>` 与 `<<<END_SHEET_PRESENTATION>>>` 包裹的 JSON 对象"
            "（字段：`scope_ref`, `scope_label`, `facts`, `blocks`，block 的 `kind` 可自由组合 "
            "`sentence`/`callout`/`metric_strip`/`table`/`bar_chart`/`list`/`timeline`/`draft`/`source`/`actions`，"
            "数值优先引用 `sheet_aggregate` 返回的 `facts`）。若用户要求纯文字、不用图或一句话就能说清，直接输出纯文本即可，无需附加呈现块。"
        )
    return "\n".join(parts)


@dataclass
class InlineAssistContextBundle:
    messages: List[Dict[str, Any]]
    tools_schema: List[Dict[str, Any]]
    registry: Optional[ToolRegistry]
    use_tools: bool
    max_context_tokens: Optional[int]
    active_session_id: str
    facts_count: int
    memories_count: int
    wiki_count: int
    skills_count: int
    pre_llm_ms: float = 0.0
    fast_path: bool = False


# --- document image support -------------------------------------------------
# A live document can reference local assets as ![](assets/<name>). Markdown
# round-trips percent-encode the destination while the file keeps its raw UTF-8
# name, so decode before touching the filesystem; and attach the bytes to the
# turn, otherwise the model only ever sees a path it cannot open.
_DOC_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?\s*\)")
_MAX_DOC_IMAGES = 3
_MAX_DOC_IMAGE_BYTES = 4 * 1024 * 1024


def _resolve_doc_images(markdown: str, wiki_store: Any) -> List[Dict[str, Any]]:
    """Resolve local document image references to files inside wiki/assets."""
    if wiki_store is None or not (markdown or "").strip():
        return []
    resolved: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for match in _DOC_IMAGE_RE.finditer(markdown):
        raw = (match.group(1) or "").strip()
        if not raw or raw.startswith(("http://", "https://", "data:")):
            continue
        src = unquote(raw)
        if src.startswith("/api/wiki/asset/"):
            src = "assets/" + src[len("/api/wiki/asset/") :]
        if not src.startswith("assets/") or src in seen:
            continue
        seen.add(src)
        try:
            path = wiki_store.resolve_asset(src)
        except Exception:
            continue
        resolved.append({"src": src, "path": path})
        if len(resolved) >= _MAX_DOC_IMAGES:
            break
    return resolved


def _doc_image_parts(images: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build OpenAI-style image parts for the resolved document images."""
    parts: List[Dict[str, Any]] = []
    for item in images:
        path = item.get("path")
        try:
            data = path.read_bytes()
        except Exception:
            continue
        if not data or len(data) > _MAX_DOC_IMAGE_BYTES:
            continue
        mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
        if not mime.startswith("image/"):
            continue
        encoded = base64.b64encode(data).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}"},
            }
        )
    return parts


def _attach_parts_to_last_user_message(
    messages: List[Dict[str, Any]],
    parts: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Append multimodal parts to the trailing user message."""
    if not parts:
        return messages
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            merged: List[Dict[str, Any]] = (
                [{"type": "text", "text": content}] if content else []
            )
            merged += parts
        elif isinstance(content, list):
            merged = list(content) + parts
        else:
            return messages
        updated = dict(msg)
        updated["content"] = merged
        result = list(messages)
        result[idx] = updated
        return result
    return messages


async def assemble_inline_assist_context(
    *,
    hub: Any,
    wiki_store: Any,
    config: Any,
    profile: Any,
    doc_path: str,
    doc_title: str,
    markdown: str,
    selected_text: str,
    instruction: str,
    preset: str,
    history: List[Dict[str, str]],
    surface_kind: str = "doc",
    surface_revision: str = "",
    force_tools: bool = False,
) -> InlineAssistContextBundle:
    """Assemble inline surface context with true zero-retrieval fast path and parallel slow path."""
    started = time.perf_counter()
    resolved_instruction = (instruction or "").strip() or _PRESET_INSTRUCTIONS.get(
        (preset or "").strip().lower(),
        "请结合当前表格内容给出下一步建议。"
        if surface_kind == "sheet"
        else "请结合当前文档内容给出下一段写作建议。",
    )
    retrieval_query = " ".join(
        part
        for part in (
            resolved_instruction,
            doc_title,
            selected_text.strip()[:240],
        )
        if part
    ).strip()[:600]

    # 1. Decide fast path vs tool-capable slow path FIRST so local writing
    # presets never pay for Wiki/memory/embedding retrieval.
    full_registry = getattr(hub, "tool_registry", None)
    tool_executor = getattr(hub, "tool_executor", None)
    llm_router = getattr(hub, "llm_router", None)
    wants_tools = force_tools or should_enable_inline_tools(
        preset=preset,
        selected_text=selected_text,
        instruction=instruction,
    )

    inline_registry: Optional[ToolRegistry] = None
    tools_schema: List[Dict[str, Any]] = []
    use_tools = False
    if (
        wants_tools
        and full_registry is not None
        and tool_executor is not None
        and llm_router is not None
        and getattr(getattr(config, "tools", None), "enabled", False)
    ):
        from brain.skills.candidates import detect_explicit_skill_intent
        from brain.skills.local_tools import resolve_local_skill_tool_names_for_entry

        inline_skill_intent = detect_explicit_skill_intent(resolved_instruction)
        inline_extra_tools = set(getattr(hub, "router_extra_tool_names", None) or ())
        if not inline_skill_intent.forbid_skills:
            inline_extra_tools.update(
                resolve_local_skill_tool_names_for_entry(
                    config,
                    is_selection_rewrite=False,
                )
            )
        inline_registry = build_inline_assist_registry(
            full_registry,
            include_mcp=bool(getattr(hub, "router_include_mcp", False)),
            extra_tool_names=inline_extra_tools,
        )
        if surface_kind == "sheet":
            from brain.autonomy_flags import tool_discovery_mode

            tool_scope = _sheet_tool_scope(resolved_instruction)
            # E2.3: In autonomous mode, never drop authorized cross-surface tools
            # (e.g. wiki_search/wiki_read) solely because the prompt contains a view
            # keyword like "只看" or "排序". Legacy mode preserves 3-tool clipping for A/B.
            if tool_scope and tool_discovery_mode() == "legacy":
                clipped = ToolRegistry()
                for tool in inline_registry.list_tools():
                    if tool.name in tool_scope:
                        clipped.register(tool, deferred=inline_registry.is_deferred(tool.name))
                inline_registry = clipped
        provider_name = getattr(profile, "provider", "")
        if len(inline_registry) > 0 and (
            provider_name != "mock"
            or type(llm_router).complete_with_tools is not LLMRouter.complete_with_tools
        ):
            use_tools = True
            tools_schema, _native = build_turn_tools_schema(
                inline_registry,
                config,
                profile,
                use_tools=True,
            )

    fast_path = not use_tools
    linked_lines: List[str] = []
    seen_wiki_paths: Set[str] = set()
    if surface_kind == "doc" and doc_path:
        seen_wiki_paths.add(doc_path)

    effective_title = doc_title
    effective_markdown = markdown
    active_session_id = ""
    rolling_summary = ""
    core_facts: List[MemoryFact] = []
    categories_map: Dict[str, Any] = {}
    recalled_memories: List[Any] = []
    recalled_skills: List[MemorySkill] = []
    recent_messages: List[Dict[str, Any]] = []
    retrieval_ms = 0.0

    memory_backend = getattr(hub, "memory_backend", None)
    memory_retriever = getattr(hub, "memory_retriever", None)
    skill_manager = getattr(hub, "skill_manager", None)
    wiki_enabled = bool(
        wiki_store is not None and getattr(getattr(config, "wiki", None), "enabled", False)
    )

    if fast_path:
        # Fast path: only read page from disk if markdown was omitted; skip
        # full-wiki search, memory retrieval, embedding calls, and skill recall.
        if wiki_enabled and surface_kind == "doc" and doc_path and not effective_markdown.strip():
            try:
                page = await wiki_store.read_page(doc_path)
                if not effective_title:
                    effective_title = str(page.get("title") or "")
                effective_markdown = str(page.get("markdown") or "")
            except Exception:
                pass
    else:
        async def _load_wiki_context() -> tuple[str, str, List[str]]:
            title_out = effective_title
            md_out = effective_markdown
            lines_out: List[str] = []
            if not wiki_enabled:
                return title_out, md_out, lines_out
            if surface_kind == "doc" and doc_path:
                try:
                    page = await wiki_store.read_page(doc_path)
                    if not title_out:
                        title_out = str(page.get("title") or "")
                    if not md_out.strip():
                        md_out = str(page.get("markdown") or "")
                    neighbors = page.get("neighbors") or {}
                    for group_label, key in (("已关联主题", "topics"), ("已关联来源", "sources")):
                        for entry in (neighbors.get(key) or [])[:6]:
                            n_path = str(entry.get("path") or "").strip()
                            label = str(entry.get("title") or n_path).strip()
                            summary = str(entry.get("summary") or "").strip()
                            if label:
                                if n_path:
                                    seen_wiki_paths.add(n_path)
                                line = f"- [{group_label}] [[{label}]]"
                                if summary:
                                    line += f"：{summary[:140]}"
                                lines_out.append(line)
                except Exception:
                    pass
            if retrieval_query:
                try:
                    hits = await wiki_store.search(retrieval_query, limit=5)
                    if not hits:
                        tokens = re.findall(r"[A-Za-z0-9_\-]{3,}|[\u4e00-\u9fff]{2,6}", retrieval_query)
                        unique_tokens: List[str] = []
                        for tok in tokens:
                            low = tok.lower()
                            if low not in unique_tokens:
                                unique_tokens.append(low)
                            if len(unique_tokens) >= 4:
                                break
                        if unique_tokens:
                            token_hits = await asyncio.gather(
                                *(wiki_store.search(tok, limit=3) for tok in unique_tokens),
                                return_exceptions=True,
                            )
                            for batch in token_hits:
                                if isinstance(batch, list):
                                    hits.extend(batch)
                    for hit in hits:
                        h_path = str(hit.get("path") or "").strip()
                        if not h_path or h_path in seen_wiki_paths:
                            continue
                        seen_wiki_paths.add(h_path)
                        h_title = str(hit.get("title") or h_path).strip()
                        h_summary = str(hit.get("summary") or "").strip()
                        line = f"- [知识库召回 · {h_path}] [[{h_title}]]"
                        if h_summary:
                            line += f"：{h_summary[:140]}"
                        lines_out.append(line)
                        if len(lines_out) >= 10:
                            break
                except Exception:
                    pass
            return title_out, md_out, lines_out

        async def _load_memory_context() -> tuple[
            str, str, List[MemoryFact], Dict[str, Any], List[Any], List[MemorySkill], List[Dict[str, Any]], float
        ]:
            if memory_backend is None:
                mem_store = getattr(hub, "memory_store", None)
                body_conn = _find_body_conn(hub)
                msgs: List[Dict[str, Any]] = []
                if mem_store is not None and body_conn is not None:
                    try:
                        msgs = list(mem_store.get_messages(body_conn.client_id, limit=8))
                    except Exception:
                        msgs = []
                return "", "", [], {}, [], [], msgs, 0.0
            try:
                session = await memory_backend.get_or_create_active_session()
                sess_id = session.session_id
                summary_txt = session.rolling_summary or ""

                async def _recall_skills() -> List[MemorySkill]:
                    if skill_manager is None or not retrieval_query:
                        return []
                    return await skill_manager.recall_skills(retrieval_query)

                raw_msgs, facts, raw_cats, skills = await asyncio.gather(
                    memory_backend.get_messages(
                        sess_id,
                        after_msg_id=session.last_summarized_msg_id,
                        limit=20,
                    ),
                    memory_backend.list_facts(status="active", limit=30),
                    memory_backend.list_categories(),
                    _recall_skills(),
                )
                msgs = [{"role": m.role, "content": m.content} for m in raw_msgs[-8:]]
                cats = {c.category_key: c for c in raw_cats}
                recalled: List[Any] = []
                ret_ms = 0.0
                if memory_retriever is not None and retrieval_query:
                    selected_l1_ids = {
                        f.fact_id
                        for f in facts
                        if (
                            cats[f.category].inject_to_l1
                            if f.category in cats
                            else f.category != "chitchat"
                        )
                    }
                    recalled, ret_ms = await memory_retriever.search(
                        retrieval_query,
                        top_k=5,
                        exclude_fact_ids=selected_l1_ids,
                    )
                return sess_id, summary_txt, facts, cats, recalled, skills, msgs, ret_ms
            except Exception as exc:
                logger.debug("Inline assist memory recall skipped: %s", exc)
                return "", "", [], {}, [], [], [], 0.0

        (effective_title, effective_markdown, linked_lines), mem_result = await asyncio.gather(
            _load_wiki_context(),
            _load_memory_context(),
        )
        (
            active_session_id,
            rolling_summary,
            core_facts,
            categories_map,
            recalled_memories,
            recalled_skills,
            recent_messages,
            retrieval_ms,
        ) = mem_result

    # Append in-card follow-up turns right after recent main session continuity
    history_slice = history[-4:] if fast_path else history[-6:]
    for turn in history_slice:
        role = str(turn.get("role") or "").strip().lower()
        content = str(turn.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            recent_messages.append({"role": role, "content": content[:4000]})

    # 2. Build Active Surface L3 Sections (keep anchor + selected_text in priority
    # slot BEFORE full document text so truncation never cuts off selection/revision).
    doc_revision = surface_revision or compute_body_revision(effective_markdown)
    raw_doc = (effective_markdown or "").strip()
    if fast_path and selected_text.strip() and len(raw_doc) > 2400:
        idx = raw_doc.find(selected_text.strip()[:80])
        if idx >= 0:
            start_i = max(0, idx - 600)
            end_i = min(len(raw_doc), idx + len(selected_text.strip()) + 600)
            doc_excerpt = raw_doc[start_i:end_i]
        else:
            doc_excerpt = raw_doc[:1600]
    elif len(raw_doc) > 16000:
        doc_excerpt = raw_doc[:16000] + "\n…（后续内容已截断）"
    else:
        doc_excerpt = raw_doc

    priority_l3_sections: List[str] = []
    extra_l3_sections: List[str] = []

    if surface_kind == "sheet":
        anchor_lines = [
            "【当前正在编辑的 AI 智能表（行内协作锚点）】",
            f"- 路径：`{doc_path or '(未保存)'}`",
            f"- 标题：{effective_title or '未命名表格'}",
            f"- 当前 revision：`{doc_revision}`（调用 `sheet_propose_diff` 时必须使用此 `base_revision`）",
        ]
        if selected_text.strip():
            anchor_lines.append("【当前选中】\n" + selected_text.strip()[:4000])
        priority_l3_sections.append("\n".join(anchor_lines))
        body_lines: List[str] = []
        if linked_lines:
            body_lines.append("【相关知识库主题与来源】\n" + "\n".join(linked_lines))
        if doc_excerpt:
            body_lines.append("【表格上下文】\n" + doc_excerpt)
        if body_lines:
            extra_l3_sections.append("\n\n".join(body_lines))
    else:
        anchor_lines = [
            "【当前正在编辑的活文档（行内协作锚点）】",
            f"- 路径：`{doc_path or '(未保存)'}`",
            f"- 标题：{effective_title or '未命名文档'}",
            f"- 当前正文版本 revision：`{doc_revision}`（如调用 `doc_propose_diff`，请使用此 `base_revision`）",
        ]
        if selected_text.strip():
            anchor_lines.append("【当前选中文本】\n" + selected_text.strip()[:4000])
        priority_l3_sections.append("\n".join(anchor_lines))
        body_lines = []
        if linked_lines:
            body_lines.append("【相关知识库主题与来源】\n" + "\n".join(linked_lines))
        if doc_excerpt:
            body_lines.append("【当前文档全文】\n" + doc_excerpt)
        if body_lines:
            extra_l3_sections.append("\n\n".join(body_lines))

    doc_images = (
        _resolve_doc_images(effective_markdown, wiki_store)
        if surface_kind == "doc"
        else []
    )
    if doc_images:
        image_lines = ["【文档内图片（本地资产）】"]
        for item in doc_images:
            image_lines.append(f"- `{item['src']}` → `{item['path']}`")
        if profile is not None and getattr(profile, "supports_vision", False):
            image_lines.append("- 图片已作为多模态输入一并附上，可直接描述图内内容。")
        else:
            image_lines.append(
                "- 当前模型不支持视觉输入，无法直接查看图片；需要读图时请切换到支持视觉的模型。"
            )
        extra_l3_sections.append("\n".join(image_lines))

    if use_tools and inline_registry is not None:
        from brain.autonomy_flags import tool_discovery_mode
        from brain.skills.candidates import select_dynamic_skill_candidates

        if tool_discovery_mode() == "autonomous":
            deferred_catalog = inline_registry.deferred_catalog_prompt()
            if deferred_catalog:
                extra_l3_sections.append(deferred_catalog)
        inline_candidates = select_dynamic_skill_candidates(
            user_text=resolved_instruction,
            catalog=getattr(hub, "client_skill_catalog", None),
            surface_kind=surface_kind,
            already_injected_ids=[getattr(s, "skill_id", "") for s in (recalled_skills or [])],
            max_tokens=400,
        )
        if inline_candidates.prompt_section:
            extra_l3_sections.append(inline_candidates.prompt_section)
    elif wants_tools and not use_tools:
        from brain.autonomy_flags import tool_discovery_mode

        if tool_discovery_mode() == "autonomous":
            tools_enabled_flag = bool(getattr(getattr(config, "tools", None), "enabled", False))
            reason = "当前已关闭工具调用" if not tools_enabled_flag else "当前会话暂不可调用客户端工具"
            extra_l3_sections.append(
                f"【工具能力状态】当前行内助手无法调用外部/跨面工具（原因：{reason}）。"
                "能基于已有上下文计算或回答的部分请继续给出，缺失依据请如实说明，不要把缺失数据写成 0。"
            )

    system_prompt = (
        _build_sheet_system_prompt(tools_enabled=use_tools)
        if surface_kind == "sheet"
        else _build_inline_system_prompt(
            has_selection=bool(selected_text.strip()),
            tools_enabled=use_tools,
        )
    )

    context_builder = getattr(hub, "context_builder", None)
    max_context_tokens: Optional[int] = None
    if context_builder is not None and config is not None and profile is not None:
        resolved_budget = resolve_context_budget(
            profile=profile,
            config=config,
            system_prompt=system_prompt,
            tools_schema=tools_schema,
            has_facts=bool(core_facts),
            has_summary=bool(rolling_summary.strip()),
        )
        built = context_builder.build(
            user_text=resolved_instruction,
            user_content=resolved_instruction,
            core_facts=core_facts,
            rolling_summary=rolling_summary,
            recent_messages=recent_messages,
            recalled_memories=recalled_memories,
            context_store=getattr(hub, "context_store", None) or ContextStore(),
            categories=categories_map if memory_backend is not None else None,
            recalled_skills=recalled_skills,
            extra_l3_sections=extra_l3_sections,
            priority_l3_sections=priority_l3_sections,
            retrieval_ms=retrieval_ms,
            system_base_prompt=system_prompt,
            resolved_budget=resolved_budget,
            tools_tokens=estimate_tools_tokens(tools_schema),
            session_id=active_session_id,
        )
        messages = built.messages
        max_context_tokens = built.stats.total_tokens + resolved_budget.tool_loop_max
    else:
        fallback_context = "\n\n".join(priority_l3_sections + extra_l3_sections)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "system", "content": fallback_context},
            *recent_messages[-6:],
            {"role": "user", "content": resolved_instruction},
        ]

    if doc_images and profile is not None and getattr(profile, "supports_vision", False):
        messages = _attach_parts_to_last_user_message(
            messages, _doc_image_parts(doc_images)
        )

    from brain.autonomy_flags import prompt_mode, record_model_input_snapshot

    entrypoint_name = (
        "sheet_inline"
        if surface_kind == "sheet"
        else ("selection_rewrite" if (fast_path and bool(selected_text.strip())) else "doc_inline")
    )
    record_model_input_snapshot(
        entrypoint=entrypoint_name,
        messages=messages,
        prompt_version=f"{entrypoint_name}:{prompt_mode()}",
        visible_tools=(
            [t.name for t in inline_registry.list_active_tools()]
            if (use_tools and inline_registry is not None)
            else []
        ),
        deferred_tools=(
            [t.name for t in inline_registry.list_deferred_tools()]
            if (use_tools and inline_registry is not None)
            else []
        ),
        budget={
            "max_context_tokens": max_context_tokens,
            "use_tools": use_tools,
            "fast_path": fast_path,
        },
        metadata={
            "surface_kind": surface_kind,
            "preset": preset,
            "has_selection": bool(selected_text.strip()),
        },
    )

    pre_llm_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return InlineAssistContextBundle(
        messages=messages,
        tools_schema=tools_schema,
        registry=inline_registry,
        use_tools=use_tools,
        max_context_tokens=max_context_tokens,
        active_session_id=active_session_id,
        facts_count=len(core_facts),
        memories_count=len(recalled_memories),
        wiki_count=len(linked_lines),
        skills_count=len(recalled_skills),
        pre_llm_ms=pre_llm_ms,
        fast_path=fast_path,
    )


_SHEET_PRESENTATION_RE = re.compile(
    r"<<<SHEET_PRESENTATION>>>\s*(.*?)\s*<<<END_SHEET_PRESENTATION>>>",
    re.DOTALL,
)


def _extract_sheet_presentation(
    raw_text: str,
    *,
    surface_kind: str,
    request_id: str = "",
    revision: str = "",
    verified_facts: Optional[List[Dict[str, Any]]] = None,
    valid_row_ids: Optional[Set[str]] = None,
) -> tuple[str, Optional[Dict[str, Any]]]:
    """Extract and validate an optional grounded presentation block from sheet assist text."""
    text = str(raw_text or "").strip()
    if surface_kind != "sheet" or "<<<SHEET_PRESENTATION>>>" not in text:
        return text, None
    match = _SHEET_PRESENTATION_RE.search(text)
    if not match:
        return text, None
    clean_text = _SHEET_PRESENTATION_RE.sub("", text).strip()
    from brain.autonomy_flags import sheet_presentation_mode

    if sheet_presentation_mode() != "autonomous":
        return clean_text, None
    raw_json = match.group(1).strip()
    if raw_json.startswith("```"):
        raw_json = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw_json)
        raw_json = re.sub(r"\s*```$", "", raw_json).strip()
    try:
        parsed = json.loads(raw_json)
    except Exception:
        return clean_text, None
    from brain.sheet.analytics import validate_and_ground_presentation

    validated = validate_and_ground_presentation(
        parsed,
        request_id=request_id,
        revision=revision,
        verified_facts=verified_facts,
        valid_row_ids=valid_row_ids,
    )
    return clean_text, validated


def _sse(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stream_inline_assist_events(
    *,
    hub: Any,
    wiki_store: Any,
    config: Any,
    doc_path: str,
    doc_title: str,
    markdown: str,
    selected_text: str,
    instruction: str,
    preset: str,
    history: List[Dict[str, str]],
    surface_kind: str = "doc",
    surface_revision: str = "",
    force_tools: bool = False,
    request_id: str = "",
) -> AsyncIterator[str]:
    """Run full-context, tool-capable inline surface assist and yield SSE events."""
    llm_router = getattr(hub, "llm_router", None) if hub is not None else None
    if llm_router is None:
        yield _sse({"type": "error", "message": "当前未配置可用的语言模型。"})
        return

    try:
        profile = llm_router.get_profile()
    except Exception as exc:
        yield _sse({"type": "error", "message": f"模型配置不可用：{exc}"})
        return

    bundle = await assemble_inline_assist_context(
        hub=hub,
        wiki_store=wiki_store,
        config=config,
        profile=profile,
        doc_path=doc_path,
        doc_title=doc_title,
        markdown=markdown,
        selected_text=selected_text,
        instruction=instruction,
        preset=preset,
        history=history,
        surface_kind=surface_kind,
        surface_revision=surface_revision,
        force_tools=force_tools,
    )

    turn_id = f"inline_{uuid.uuid4().hex[:12]}"
    body_conn = _find_body_conn(hub)

    async def _record_inline_usage(usages: List[Any]) -> None:
        if not usages:
            return
        mem_backend = getattr(hub, "memory_backend", None)
        if mem_backend is None:
            return
        record_fn = getattr(hub, "_record_usage_and_alert", None)
        if callable(record_fn) and body_conn is not None:
            try:
                await record_fn(
                    conn=body_conn,
                    turn_id=turn_id,
                    session_id=bundle.active_session_id,
                    turn_usages=usages,
                )
                return
            except Exception:
                logger.debug("Inline assist usage recording via hub skipped", exc_info=True)
        try:
            from brain.memory.models import UsageLedgerRecord

            for u in usages:
                if (
                    getattr(u, "total_tokens", 0) <= 0
                    and getattr(u, "prompt_tokens", 0) <= 0
                    and getattr(u, "completion_tokens", 0) <= 0
                    and getattr(u, "estimated_cost_cny", 0.0) <= 0
                ):
                    continue
                cached = int(getattr(u, "cached_input_tokens", 0) or getattr(u, "prompt_cache_hit_tokens", 0) or 0)
                cached = max(0, min(int(getattr(u, "prompt_tokens", 0) or 0), cached))
                await mem_backend.add_usage_record(
                    UsageLedgerRecord(
                        session_id=bundle.active_session_id,
                        turn_id=turn_id,
                        profile=str(getattr(u, "profile", "") or ""),
                        provider=str(getattr(u, "provider", "") or ""),
                        slot=str(getattr(u, "slot", "") or "inline_assist"),
                        model=str(getattr(u, "model", "") or ""),
                        prompt_tokens=int(getattr(u, "prompt_tokens", 0) or 0),
                        prompt_cache_hit_tokens=int(getattr(u, "prompt_cache_hit_tokens", 0) or 0),
                        cached_input_tokens=cached,
                        completion_tokens=int(getattr(u, "completion_tokens", 0) or 0),
                        estimated_cost_cny=float(getattr(u, "estimated_cost_cny", 0.0) or 0.0),
                    )
                )
        except Exception:
            logger.debug("Inline assist direct usage recording skipped", exc_info=True)

    yield _sse(
        {
            "type": "meta",
            "facts_count": bundle.facts_count,
            "memories_count": bundle.memories_count,
            "wiki_count": bundle.wiki_count,
            "skills_count": bundle.skills_count,
            "tools_enabled": bundle.use_tools,
            "fast_path": bundle.fast_path,
            "pre_llm_ms": bundle.pre_llm_ms,
        }
    )

    if not bundle.use_tools or bundle.registry is None or getattr(hub, "tool_executor", None) is None:
        stream_profile_name = profile.name
        if config is not None and hasattr(config, "resolve_slot_profile"):
            try:
                fast_prof = config.resolve_slot_profile("fast_utility")
                profiles_map = getattr(config, "profiles", None) or {}
                if (
                    fast_prof is not None
                    and getattr(fast_prof, "name", "") in profiles_map
                    and getattr(fast_prof, "api_key", "")
                ):
                    stream_profile_name = fast_prof.name
            except Exception:
                pass
        accumulated: List[str] = []
        try:
            fast_stream_kwargs: Dict[str, Any] = {"profile_name": stream_profile_name}
            try:
                if "thinking_effort" in inspect.signature(llm_router.stream_chat).parameters:
                    fast_stream_kwargs["thinking_effort"] = "off"
            except (TypeError, ValueError):
                pass
            async for chunk in llm_router.stream_chat(bundle.messages, **fast_stream_kwargs):
                if not chunk:
                    continue
                accumulated.append(chunk)
                yield _sse({"type": "delta", "text": chunk})
            last_usage = getattr(llm_router, "last_usage", None)
            if last_usage is not None:
                await _record_inline_usage([last_usage])
            final_text = _EMOTION_TAG_RE.sub("", "".join(accumulated)).strip()
            yield _sse({"type": "done", "text": final_text, "diff_staged": False})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Inline assist stream failed: %s", exc)
            yield _sse({"type": "error", "message": f"生成失败：{exc}"})
        return

    # Tool-capable loop bridged cleanly to SSE via asyncio.Queue
    queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()
    cancel_event = asyncio.Event()
    preferred_client_id = getattr(body_conn, "client_id", None) if body_conn is not None else None
    diff_staged = False

    async def _on_status(
        status: str,
        tool_name: str,
        label: str,
        _step: Optional[int],
        _detail: Optional[str],
    ) -> None:
        nonlocal diff_staged
        friendly = label or _TOOL_LABELS.get(tool_name, f"正在调用 {tool_name}…")
        if tool_name in {"doc_propose_diff", "sheet_propose_diff"} and status == "completed":
            diff_staged = True
        await queue.put(
            {
                "type": "status",
                "status": status,
                "tool": tool_name,
                "label": friendly,
            }
        )

    async def _on_server_tool_event(event: Dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        call = event.get("call") if isinstance(event.get("call"), dict) else {}
        kind = str(call.get("kind") or "")
        tool_name = "deepseek_read_url" if kind == "read_link" else "deepseek_web_search"
        if etype == "call_started":
            label = "正在阅读网页…" if tool_name == "deepseek_read_url" else "正在联网搜索…"
            await _on_status("running", tool_name, label, None, None)
        elif etype == "call_completed":
            ok = str(call.get("status") or "completed") == "completed"
            await _on_status(
                "completed" if ok else "error",
                tool_name,
                "网页阅读完成" if ok and tool_name == "deepseek_read_url" else ("联网搜索完成" if ok else "联网搜索失败"),
                None,
                None,
            )

    async def _on_approval(
        tool_name: str,
        risk_level: RiskLevel,
        summary: str,
        details: Dict[str, Any],
        timeout_sec: int,
    ) -> tuple[bool, bool]:
        if body_conn is None or not hasattr(hub, "_request_tool_approval"):
            return (False, False)
        return await hub._request_tool_approval(
            conn=body_conn,
            turn_id=turn_id,
            tool_name=tool_name,
            risk_level=risk_level,
            summary=summary,
            details=details,
            timeout_sec=timeout_sec,
        )

    async def _on_host_capability(
        capability: str,
        args: Dict[str, Any],
        timeout_sec: Optional[float] = None,
    ):
        return await hub.invoke_host_capability(
            capability,
            args,
            turn_id=turn_id,
            preferred_client_id=preferred_client_id,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )

    async def _on_surface_action(
        surface_type: str,
        action: str,
        args: Dict[str, Any],
        timeout_sec: Optional[float] = None,
    ):
        return await hub.invoke_surface_action(
            surface_type,
            action,
            args,
            turn_id=turn_id,
            preferred_client_id=preferred_client_id,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )

    _PRES_MARKER = "<<<SHEET_PRESENTATION>>>"
    stream_tail = ""
    suppressing_protocol = False

    async def _on_text_delta(chunk: str) -> None:
        nonlocal stream_tail, suppressing_protocol
        if not chunk:
            return
        if surface_kind != "sheet":
            await queue.put({"type": "delta", "text": chunk})
            return
        if suppressing_protocol:
            return
        combined = stream_tail + chunk
        marker_idx = combined.find(_PRES_MARKER)
        if marker_idx >= 0:
            safe_prefix = combined[:marker_idx]
            if safe_prefix:
                await queue.put({"type": "delta", "text": safe_prefix})
            stream_tail = ""
            suppressing_protocol = True
            await queue.put(
                {
                    "type": "status",
                    "status": "running",
                    "tool": "sheet_presentation",
                    "label": "正在整理结构化视图…",
                }
            )
            return
        hold = len(_PRES_MARKER) - 1
        if len(combined) > hold:
            emit = combined[:-hold]
            stream_tail = combined[-hold:]
            if emit:
                await queue.put({"type": "delta", "text": emit})
        else:
            stream_tail = combined

    async def _producer() -> None:
        try:
            approval_scope = (
                hub._approval_scope_set(body_conn)
                if body_conn is not None and hasattr(hub, "_approval_scope_set")
                else set()
            )
            collected_sheet_facts: List[Dict[str, Any]] = []
            valid_sheet_row_ids: Set[str] = set()
            from brain.tools.base import (
                finish_trace_span,
                resolve_trace_emitter,
                start_trace_span,
                trace_span_id,
            )

            inline_emitter = resolve_trace_emitter(hub)
            inline_trace_id = f"trc_{turn_id}"
            inline_root_handle = start_trace_span(
                inline_emitter,
                config,
                trace_id=inline_trace_id,
                turn_id=turn_id,
                origin_turn_id=turn_id,
                session_id=bundle.active_session_id,
                phase="router",
                component="inline_assist",
                summary=f"内联助手 ({getattr(bundle, 'surface_kind', 'surface')})",
                attributes={
                    "surface_kind": str(getattr(bundle, "surface_kind", "") or ""),
                    "tools_enabled": bool(bundle.use_tools),
                    "facts_count": int(bundle.facts_count),
                    "memories_count": int(bundle.memories_count),
                },
                emit_live_start=True,
            )
            inline_outcome = "ok"
            tool_ctx = ToolExecutionContext(
                turn_id=turn_id,
                session_id=bundle.active_session_id,
                config=config,
                llm_router=llm_router,
                memory_backend=getattr(hub, "memory_backend", None),
                context_store=getattr(hub, "context_store", None) or ContextStore(),
                cancel_event=cancel_event,
                session_approved_tools=approval_scope,
                on_status=_on_status,
                on_approval=_on_approval,
                on_host_capability=_on_host_capability if hasattr(hub, "invoke_host_capability") else None,
                on_surface_action=_on_surface_action if hasattr(hub, "invoke_surface_action") else None,
                task_runner=getattr(hub, "task_runner", None),
                client_skill_catalog=getattr(hub, "client_skill_catalog", None),
                trace_emitter=inline_emitter,
                trace_id=inline_trace_id,
                origin_turn_id=turn_id,
                parent_span_id=trace_span_id(inline_root_handle),
            )
            setattr(tool_ctx, "collected_sheet_facts", collected_sheet_facts)
            setattr(tool_ctx, "valid_sheet_row_ids", valid_sheet_row_ids)
            loop_res = await hub.tool_executor.run(
                messages=bundle.messages,
                registry=bundle.registry,
                ctx=tool_ctx,
                profile_name=profile.name,
                on_text_delta=_on_text_delta,
                max_context_tokens=bundle.max_context_tokens,
                tools_schema=bundle.tools_schema,
                on_server_tool_event=_on_server_tool_event,
            )
            if not suppressing_protocol and stream_tail:
                await queue.put({"type": "delta", "text": stream_tail})
            if getattr(loop_res, "usages", None):
                await _record_inline_usage(list(loop_res.usages))
            raw_final_text = _EMOTION_TAG_RE.sub("", (loop_res.final_text or "")).strip()
            final_text, presentation_payload = _extract_sheet_presentation(
                raw_final_text,
                surface_kind=surface_kind,
                request_id=request_id,
                revision=surface_revision,
                verified_facts=collected_sheet_facts,
                valid_row_ids=valid_sheet_row_ids if valid_sheet_row_ids else None,
            )
            done_event: Dict[str, Any] = {
                "type": "done",
                "text": final_text,
                "diff_staged": diff_staged,
            }
            if request_id:
                done_event["request_id"] = request_id
            if surface_revision:
                done_event["revision"] = surface_revision
            if presentation_payload is not None:
                done_event["presentation"] = presentation_payload
            await queue.put(done_event)
        except asyncio.CancelledError:
            inline_outcome = "error"
            return
        except Exception as exc:
            inline_outcome = "error"
            logger.warning("Inline assist tool loop failed: %s", exc)
            err_msg = str(exc)
            err_lower = err_msg.lower()
            if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or "timeout" in err_lower or "timed out" in err_lower:
                error_kind = "timeout"
            elif isinstance(exc, PermissionError) or "unauthorized" in err_lower or "permission" in err_lower:
                error_kind = "unauthorized"
            elif isinstance(exc, ConnectionError) or "connection" in err_lower or "unavailable" in err_lower:
                error_kind = "unavailable"
            else:
                error_kind = "error"
            await queue.put(
                {
                    "type": "error",
                    "error_kind": error_kind,
                    "message": f"生成失败：{exc}",
                }
            )
        finally:
            finish_trace_span(config, inline_root_handle, outcome=inline_outcome)
            await queue.put(None)

    producer_task = asyncio.create_task(_producer())
    try:
        while True:
            event = await queue.get()
            if event is None:
                break
            yield _sse(event)
    finally:
        cancel_event.set()
        if not producer_task.done():
            producer_task.cancel()
            try:
                await producer_task
            except asyncio.CancelledError:
                pass
