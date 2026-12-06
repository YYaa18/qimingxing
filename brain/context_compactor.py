from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from brain.context_builder import estimate_tokens

logger = logging.getLogger("qimingxing.context_compactor")

_COMPACTION_SYSTEM_PROMPT = (
    "你是启明星长任务上下文压缩器。请把给定的历史执行轨迹压缩为极简、精确的结构化检查点，"
    "用于在新上下文窗口中无缝续跑。严禁编造未出现的事实、路径或结论。\n"
    "严格按以下 5 个二级标题输出（无内容的小节写「无」）：\n"
    "## 目标与约束\n"
    "## 已验证事实与关键发现\n"
    "## 已修改文件与产物\n"
    "## 失败路径与避坑记录\n"
    "## 下一步行动"
)

_FILE_PATH_RE = re.compile(
    r"(?:/[\w.\-/]+\.(?:py|swift|ts|tsx|js|json|yaml|yml|md|csv|xlsx|pdf|txt|html|css))"
)


@dataclass(frozen=True)
class CompactionResult:
    compacted: bool
    messages: List[Dict[str, Any]]
    before_tokens: int
    after_tokens: int
    dropped_messages: int
    summary_text: str = ""
    used_llm: bool = False


def estimate_messages_tokens(messages: List[Dict[str, Any]]) -> int:
    total = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            raw = json.dumps(content, ensure_ascii=False)
        else:
            raw = str(content or "")
        total += estimate_tokens(raw) + 4
        if msg.get("tool_calls"):
            try:
                total += estimate_tokens(json.dumps(msg["tool_calls"], ensure_ascii=False))
            except Exception:
                total += 32
    return total


def should_compact(
    messages: List[Dict[str, Any]],
    max_context_tokens: Optional[int],
    *,
    trigger_ratio: float = 0.75,
) -> bool:
    if not max_context_tokens or max_context_tokens <= 0:
        return False
    threshold = max(1024, int(max_context_tokens * trigger_ratio))
    return estimate_messages_tokens(messages) >= threshold


def _partition_messages(
    messages: List[Dict[str, Any]],
    keep_recent_turns: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split messages into (prefix, middle, tail) without breaking tool-call pairs.

    - `prefix`: leading system messages + the first user message (original goal).
    - `tail`: the last `keep_recent_turns` complete turns (keeping every
      assistant(tool_calls) paired with its subsequent role=tool messages).
    - `middle`: everything between `prefix` and `tail`, eligible for compaction.
    """
    prefix_end = 0
    while prefix_end < len(messages) and messages[prefix_end].get("role") == "system":
        prefix_end += 1
    if prefix_end < len(messages) and messages[prefix_end].get("role") == "user":
        prefix_end += 1

    body = messages[prefix_end:]
    if not body:
        return list(messages), [], []

    # Group body into atomic turns so an assistant(tool_calls) + its tool results
    # are never torn apart.
    groups: List[List[Dict[str, Any]]] = []
    idx = 0
    while idx < len(body):
        msg = body[idx]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            group = [msg]
            idx += 1
            while idx < len(body) and body[idx].get("role") == "tool":
                group.append(body[idx])
                idx += 1
            groups.append(group)
        else:
            groups.append([msg])
            idx += 1

    keep = max(1, int(keep_recent_turns))
    if len(groups) <= keep:
        return list(messages), [], []

    middle_groups = groups[:-keep]
    tail_groups = groups[-keep:]
    middle = [m for grp in middle_groups for m in grp]
    tail = [m for grp in tail_groups for m in grp]
    return list(messages[:prefix_end]), middle, tail


def _render_middle_transcript(middle: List[Dict[str, Any]], max_chars: int = 12000) -> str:
    lines: List[str] = []
    for msg in middle:
        role = str(msg.get("role") or "unknown")
        content = str(msg.get("content") or "").strip()
        if role == "assistant" and msg.get("tool_calls"):
            names = [
                str((tc.get("function") or {}).get("name") or "tool")
                for tc in (msg.get("tool_calls") or [])
                if isinstance(tc, dict)
            ]
            call_line = f"[assistant -> tools: {', '.join(names)}]"
            if content:
                call_line += f" {content[:240]}"
            lines.append(call_line)
        elif role == "tool":
            cid = str(msg.get("tool_call_id") or "")
            snippet = content.replace("\n", " ")[:400]
            lines.append(f"[tool {cid}] {snippet}")
        else:
            lines.append(f"[{role}] {content[:400]}")
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        half = max_chars // 2
        joined = joined[:half] + "\n…（中间轨迹已截断）…\n" + joined[-half:]
    return joined


def _extractive_compaction(middle: List[Dict[str, Any]]) -> str:
    """Deterministic zero-LLM fallback preserving facts, files, and failures."""
    facts: List[str] = []
    files: List[str] = []
    seen_files: set[str] = set()
    pitfalls: List[str] = []

    for msg in middle:
        role = str(msg.get("role") or "")
        content = str(msg.get("content") or "").strip()
        for match in _FILE_PATH_RE.findall(content):
            if match not in seen_files and len(files) < 12:
                seen_files.add(match)
                files.append(match)
        if role == "tool":
            first_line = content.splitlines()[0][:200] if content else ""
            lower = content.lower()
            if any(tok in lower for tok in ("error", "blocked", "denied", "failed", "traceback", "exit_code=1")):
                if len(pitfalls) < 6 and first_line:
                    pitfalls.append(f"- {first_line}")
            elif len(facts) < 8 and first_line:
                facts.append(f"- {first_line}")
        elif role == "assistant" and content and not msg.get("tool_calls"):
            if len(facts) < 8:
                facts.append(f"- {content.splitlines()[0][:200]}")

    sections = [
        "## 目标与约束\n延续首轮用户目标与当前任务约束。",
        "## 已验证事实与关键发现\n" + ("\n".join(facts) if facts else "无"),
        "## 已修改文件与产物\n" + ("\n".join(f"- `{p}`" for p in files) if files else "无"),
        "## 失败路径与避坑记录\n" + ("\n".join(pitfalls) if pitfalls else "无"),
        "## 下一步行动\n基于最近保留的工具输出继续推进剩余步骤。",
    ]
    return "\n\n".join(sections)


async def _llm_compaction(
    middle: List[Dict[str, Any]],
    *,
    llm_router: Any,
    profile_name: Optional[str],
) -> Optional[str]:
    if llm_router is None or not hasattr(llm_router, "stream_chat"):
        return None
    target_profile = "@slot:fast_utility"
    try:
        resolved = llm_router.get_profile(target_profile)
    except Exception:
        target_profile = profile_name or None
        try:
            resolved = llm_router.get_profile(target_profile)
        except Exception:
            return None
    if getattr(resolved, "provider", "") == "mock":
        return None

    transcript = _render_middle_transcript(middle)
    req_messages = [
        {"role": "system", "content": _COMPACTION_SYSTEM_PROMPT},
        {"role": "user", "content": f"以下是需要压缩的历史轨迹：\n\n{transcript}"},
    ]
    parts: List[str] = []
    try:
        async for tok in llm_router.stream_chat(req_messages, profile_name=target_profile):
            parts.append(str(tok))
    except Exception:
        logger.debug("LLM semantic compaction failed; falling back to extractive compaction", exc_info=True)
        return None
    summary = "".join(parts).strip()
    return summary if len(summary) >= 40 else None


async def compact_messages(
    messages: List[Dict[str, Any]],
    *,
    max_context_tokens: int,
    llm_router: Any = None,
    profile_name: Optional[str] = None,
    keep_recent_turns: int = 2,
) -> CompactionResult:
    """Two-stage structured compaction preserving an append-only prefix afterward."""
    before_tokens = estimate_messages_tokens(messages)
    if max_context_tokens <= 0 or before_tokens <= max_context_tokens:
        return CompactionResult(
            compacted=False,
            messages=list(messages),
            before_tokens=before_tokens,
            after_tokens=before_tokens,
            dropped_messages=0,
        )

    prefix, middle, tail = _partition_messages(messages, keep_recent_turns=keep_recent_turns)
    if not middle:
        return CompactionResult(
            compacted=False,
            messages=list(messages),
            before_tokens=before_tokens,
            after_tokens=before_tokens,
            dropped_messages=0,
        )

    llm_summary = await _llm_compaction(
        middle, llm_router=llm_router, profile_name=profile_name
    )
    used_llm = llm_summary is not None
    summary_text = llm_summary if llm_summary is not None else _extractive_compaction(middle)

    checkpoint_msg: Dict[str, Any] = {
        "role": "assistant",
        "content": f"[上下文压缩检查点 · 已归并 {len(middle)} 条历史消息]\n\n{summary_text}",
    }
    compacted_messages = [*prefix, checkpoint_msg, *tail]
    after_tokens = estimate_messages_tokens(compacted_messages)
    return CompactionResult(
        compacted=True,
        messages=compacted_messages,
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        dropped_messages=len(middle),
        summary_text=summary_text,
        used_llm=used_llm,
    )
