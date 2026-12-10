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
    "用于在新上下文窗口中无缝续跑。严禁编造未出现的事实、路径、URL 或结论。\n"
    "务必保留所有可核验的引用句柄（obs_id）、一手来源 URL、关键数字与已写盘路径。\n"
    "严格按以下 6 个二级标题输出（无内容的小节写「无」）：\n"
    "## 目标与约束\n"
    "## 已验证事实与关键发现\n"
    "## 引用索引（obs_id 与一手来源）\n"
    "## 已修改文件与产物\n"
    "## 失败路径与避坑记录\n"
    "## 下一步行动"
)

_FILE_PATH_RE = re.compile(
    r"(?:/[\w.\-/]+\.(?:py|swift|ts|tsx|js|json|yaml|yml|md|csv|xlsx|pdf|txt|html|css))"
)
_OBS_REF_HEADER_RE = re.compile(r"^\[引用归档:\s*(obs_\d+)\b")
_OBS_ID_ANY_RE = re.compile(r"\bobs_\d{3,}\b")
_URL_RE = re.compile(r"https?://[^\s)\]>\"'`]+")


@dataclass(frozen=True)
class CompactionResult:
    compacted: bool
    messages: List[Dict[str, Any]]
    before_tokens: int
    after_tokens: int
    dropped_messages: int
    summary_text: str = ""
    used_llm: bool = False


@dataclass(frozen=True)
class ContextUsageEstimate:
    """Estimated input tokens for the next model turn with provenance metadata."""

    tokens: int
    source: str  # "api_usage_anchor" | "calibrated_heuristic" | "heuristic"
    anchored_prompt_tokens: int = 0
    delta_tokens: int = 0
    calibration_scale: float = 1.0
    last_cache_hit_tokens: int = 0


def estimate_messages_tokens(messages: List[Dict[str, Any]]) -> int:
    total = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            raw = json.dumps(content, ensure_ascii=False)
        else:
            raw = str(content or "")
        total += estimate_tokens(raw) + 4
        if msg.get("reasoning_content"):
            total += estimate_tokens(str(msg.get("reasoning_content") or ""))
        if msg.get("tool_calls"):
            try:
                total += estimate_tokens(json.dumps(msg["tool_calls"], ensure_ascii=False))
            except Exception:
                total += 32
    return total


class ContextTokenTracker:
    """API-anchored token estimator (Claude Code / Codex CLI pattern).

    Anchors on exact provider-reported ``usage.prompt_tokens`` from the previous
    model turn (which already includes system prompt, tool schemas, chat
    template overhead, and cache_read/creation tokens), and only applies a
    calibrated local heuristic to messages appended since that turn.
    """

    def __init__(self) -> None:
        self._anchored_prompt_tokens: int = 0
        self._anchored_msg_count: int = 0
        self._anchored_prefix_sig: Tuple[Tuple[int, int, int], ...] = ()
        self._calibration_scale: float = 1.0
        self._has_calibrated: bool = False
        self._last_cache_hit_tokens: int = 0
        self._last_cache_hit_ratio: Optional[float] = None
        self._last_cache_drop_info: Optional[Dict[str, Any]] = None

    @property
    def calibration_scale(self) -> float:
        return self._calibration_scale

    @property
    def last_cache_hit_tokens(self) -> int:
        return self._last_cache_hit_tokens

    @property
    def last_cache_drop_info(self) -> Optional[Dict[str, Any]]:
        return self._last_cache_drop_info

    @staticmethod
    def _prefix_signature(
        messages: List[Dict[str, Any]], count: int
    ) -> Tuple[Tuple[int, int, int, int], ...]:
        sig: List[Tuple[int, int, int, int]] = []
        for msg in messages[:count]:
            content = msg.get("content", "")
            raw = (
                json.dumps(content, ensure_ascii=False)
                if isinstance(content, list)
                else str(content or "")
            )
            reasoning_len = len(str(msg.get("reasoning_content") or ""))
            tool_calls_count = len(msg.get("tool_calls") or ())
            sig.append((len(raw), hash(raw), reasoning_len, tool_calls_count))
        return tuple(sig)

    def invalidate_anchor(self) -> None:
        """Invalidate the prefix anchor after compaction/folding rewrites history.

        Keeps the learned ``calibration_scale`` so post-compaction estimates
        remain calibrated to the active provider's tokenizer.
        """
        self._anchored_prompt_tokens = 0
        self._anchored_msg_count = 0
        self._anchored_prefix_sig = ()

    def estimate_after_fold(
        self,
        *,
        before_estimate: ContextUsageEstimate,
        before_raw_tokens: int,
        after_messages: List[Dict[str, Any]],
        tools_tokens: int = 0,
    ) -> ContextUsageEstimate:
        """Re-estimate tokens immediately after Stage-0 folding without losing server overhead."""
        self.invalidate_anchor()
        fallback = self.estimate(after_messages, tools_tokens=tools_tokens)
        if before_estimate.source != "api_usage_anchor":
            return fallback
        after_raw_tokens = estimate_messages_tokens(after_messages)
        saved_raw = max(0, int(before_raw_tokens) - after_raw_tokens)
        saved_scaled = int(round(saved_raw * self._calibration_scale))
        adjusted = max(fallback.tokens, before_estimate.tokens - saved_scaled)
        return ContextUsageEstimate(
            tokens=adjusted,
            source="api_usage_anchor_folded",
            anchored_prompt_tokens=before_estimate.anchored_prompt_tokens,
            delta_tokens=max(0, adjusted - before_estimate.anchored_prompt_tokens),
            calibration_scale=self._calibration_scale,
            last_cache_hit_tokens=self._last_cache_hit_tokens,
        )

    def observe_turn_usage(
        self,
        sent_messages: List[Dict[str, Any]],
        *,
        tools_tokens: int = 0,
        usage: Any = None,
        history_mutated: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Record exact prompt token usage and detect unexpected KV-cache drops."""
        self._last_cache_drop_info = None
        if usage is None:
            return None
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        if prompt_tokens <= 0:
            return None
        cache_hit = max(
            int(getattr(usage, "prompt_cache_hit_tokens", 0) or 0),
            int(getattr(usage, "cached_input_tokens", 0) or 0),
        )
        self._last_cache_hit_tokens = cache_hit
        current_ratio = cache_hit / float(prompt_tokens)
        prev_ratio = self._last_cache_hit_ratio
        if (
            not history_mutated
            and prompt_tokens >= 4000
            and prev_ratio is not None
            and prev_ratio >= 0.50
            and current_ratio < 0.20
        ):
            self._last_cache_drop_info = {
                "prev_cache_hit_ratio": round(prev_ratio, 4),
                "cache_hit_ratio": round(current_ratio, 4),
                "prompt_tokens": prompt_tokens,
                "cache_hit_tokens": cache_hit,
            }
        self._last_cache_hit_ratio = current_ratio

        raw_est = max(1, estimate_messages_tokens(sent_messages) + max(0, int(tools_tokens)))
        observed_ratio = max(0.65, min(2.0, prompt_tokens / float(raw_est)))
        if self._has_calibrated:
            self._calibration_scale = round(
                0.6 * self._calibration_scale + 0.4 * observed_ratio, 4
            )
        else:
            self._calibration_scale = round(observed_ratio, 4)
            self._has_calibrated = True

        self._anchored_prompt_tokens = prompt_tokens
        self._anchored_msg_count = len(sent_messages)
        self._anchored_prefix_sig = self._prefix_signature(
            sent_messages, self._anchored_msg_count
        )
        return self._last_cache_drop_info

    def estimate(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools_tokens: int = 0,
    ) -> ContextUsageEstimate:
        """Estimate total input tokens for the next model turn."""
        if (
            self._anchored_prompt_tokens > 0
            and len(messages) >= self._anchored_msg_count
            and self._prefix_signature(messages, self._anchored_msg_count)
            == self._anchored_prefix_sig
        ):
            delta_raw = estimate_messages_tokens(messages[self._anchored_msg_count :])
            delta = int(round(delta_raw * self._calibration_scale))
            return ContextUsageEstimate(
                tokens=self._anchored_prompt_tokens + delta,
                source="api_usage_anchor",
                anchored_prompt_tokens=self._anchored_prompt_tokens,
                delta_tokens=delta,
                calibration_scale=self._calibration_scale,
                last_cache_hit_tokens=self._last_cache_hit_tokens,
            )

        raw_total = estimate_messages_tokens(messages) + max(0, int(tools_tokens))
        if self._has_calibrated:
            return ContextUsageEstimate(
                tokens=int(round(raw_total * self._calibration_scale)),
                source="calibrated_heuristic",
                anchored_prompt_tokens=0,
                delta_tokens=0,
                calibration_scale=self._calibration_scale,
                last_cache_hit_tokens=self._last_cache_hit_tokens,
            )
        return ContextUsageEstimate(
            tokens=raw_total,
            source="heuristic",
            anchored_prompt_tokens=0,
            delta_tokens=0,
            calibration_scale=1.0,
            last_cache_hit_tokens=self._last_cache_hit_tokens,
        )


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


def fold_referenced_tool_outputs(
    messages: List[Dict[str, Any]],
    observation_store: Any,
    *,
    keep_recent_turns: int = 2,
) -> Tuple[List[Dict[str, Any]], int]:
    """Stage-0 zero-token lossless compaction: fold old inline tool messages into obs_id reference cards."""
    if observation_store is None or not messages:
        return list(messages), 0

    prefix, middle, tail = _partition_messages(messages, keep_recent_turns=keep_recent_turns)
    if not middle:
        return list(messages), 0

    folded_count = 0
    new_middle: List[Dict[str, Any]] = []
    for msg in middle:
        if msg.get("role") != "tool":
            new_middle.append(msg)
            continue
        content = str(msg.get("content") or "")
        match = _OBS_REF_HEADER_RE.match(content)
        if not match:
            new_middle.append(msg)
            continue
        obs_id = match.group(1)
        try:
            ref = observation_store.get_ref(obs_id)
            raw_text = ref.file_path.read_text(encoding="utf-8", errors="replace")
            stub = observation_store.format_stub(ref, raw_text)
        except Exception:
            new_middle.append(msg)
            continue
        if len(stub) < len(content):
            updated = dict(msg)
            updated["content"] = stub
            new_middle.append(updated)
            folded_count += 1
        else:
            new_middle.append(msg)

    if folded_count == 0:
        return list(messages), 0
    return [*prefix, *new_middle, *tail], folded_count


def _render_middle_transcript(middle: List[Dict[str, Any]], max_chars: int = 32000) -> str:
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
                call_line += f" {content[:320]}"
            lines.append(call_line)
        elif role == "tool":
            cid = str(msg.get("tool_call_id") or "")
            snippet = content.replace("\n", " ")[:1200]
            lines.append(f"[tool {cid}] {snippet}")
        else:
            lines.append(f"[{role}] {content[:600]}")
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        half = max_chars // 2
        joined = joined[:half] + "\n…（中间轨迹已压缩抽样）…\n" + joined[-half:]
    return joined


def extractive_compaction(messages: List[Dict[str, Any]]) -> str:
    """Public zero-LLM extractive compaction used by the /compact command."""
    return _extractive_compaction(messages)


def _extractive_compaction(middle: List[Dict[str, Any]]) -> str:
    """Deterministic zero-LLM fallback preserving facts, references (obs_id/URLs), files, and failures."""
    facts: List[str] = []
    refs: List[str] = []
    seen_refs: set[str] = set()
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
        for obs in _OBS_ID_ANY_RE.findall(content):
            if obs not in seen_refs and len(refs) < 16:
                seen_refs.add(obs)
                refs.append(f"- `{obs}`（可用 `observation_read(obs_id=\"{obs}\")` 精确回查原文）")
        for url in _URL_RE.findall(content):
            cleaned_url = url.rstrip(".,;:，。；：")
            if cleaned_url not in seen_refs and len(refs) < 16:
                seen_refs.add(cleaned_url)
                refs.append(f"- {cleaned_url}")
        if role == "tool":
            first_line = content.splitlines()[0][:200] if content else ""
            lower = content.lower()
            if any(tok in lower for tok in ("error", "blocked", "denied", "failed", "traceback", "exit_code=1")):
                if len(pitfalls) < 6 and first_line:
                    pitfalls.append(f"- {first_line}")
            elif len(facts) < 10 and first_line:
                facts.append(f"- {first_line}")
        elif role == "assistant" and content and not msg.get("tool_calls"):
            if len(facts) < 10:
                facts.append(f"- {content.splitlines()[0][:200]}")

    sections = [
        "## 目标与约束\n延续首轮用户目标与当前任务约束。",
        "## 已验证事实与关键发现\n" + ("\n".join(facts) if facts else "无"),
        "## 引用索引（obs_id 与一手来源）\n" + ("\n".join(refs) if refs else "无"),
        "## 已修改文件与产物\n" + ("\n".join(f"- `{p}`" for p in files) if files else "无"),
        "## 失败路径与避坑记录\n" + ("\n".join(pitfalls) if pitfalls else "无"),
        "## 下一步行动\n基于最近保留的工具输出与上述引用索引继续推进剩余步骤。",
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
    current_tokens: Optional[int] = None,
    calibration_scale: float = 1.0,
) -> CompactionResult:
    """Two-stage structured compaction preserving an append-only prefix afterward."""
    scale = max(0.5, min(2.5, float(calibration_scale or 1.0)))
    before_tokens = (
        int(current_tokens)
        if current_tokens is not None and int(current_tokens) > 0
        else estimate_messages_tokens(messages)
    )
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
    after_tokens = int(round(estimate_messages_tokens(compacted_messages) * scale))
    return CompactionResult(
        compacted=True,
        messages=compacted_messages,
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        dropped_messages=len(middle),
        summary_text=summary_text,
        used_llm=used_llm,
    )
