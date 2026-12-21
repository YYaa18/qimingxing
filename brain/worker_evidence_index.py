"""Indexed, tool-retrievable execution-evidence view for the semantic Critic.

The Critic prompt carries a compact catalog of evidence entries
(``[E01] step:3:web_search ok | ... | src=5``) instead of the full evidence
text. The model can call ``evidence_search`` / ``evidence_read`` to inspect
full previews, complete source URLs, arguments and archived tool output
(``obs_*``) on demand.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

INLINE_MODE_MAX_CHARS = 2400
VIEW_MAX_CHARS = 16000
INDEX_LINE_MAX_CHARS = 220
INDEX_PREVIEW_CHARS = 80
TOOL_RESULT_MAX_CHARS = 6000


def _clip_text(value: Any, limit: int) -> str:
    raw = str(value or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[: max(1, limit - 1)].rstrip() + "…"


def _clip_tool_result(text: Any) -> str:
    raw = str(text or "").strip()
    if len(raw) <= TOOL_RESULT_MAX_CHARS:
        return raw
    cut = raw[: max(1, TOOL_RESULT_MAX_CHARS - 60)].rstrip()
    return cut + "\n…（结果过长已截断，请用 query 或 start_line/max_lines 缩小范围）"


def _one_line(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _snippet(text: str, query: str, *, width: int = 140) -> str:
    low = text.lower()
    idx = low.find(query.lower()) if query else -1
    if idx < 0:
        for token in query.lower().split():
            if not token:
                continue
            idx = low.find(token)
            if idx >= 0:
                break
    if idx < 0:
        return _clip_text(_one_line(text), width)
    start = max(0, idx - width // 3)
    end = min(len(text), idx + len(query) + width // 2)
    snippet = _one_line(text[start:end])
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet + "…"
    return _clip_text(snippet, width)


class EvidenceIndex:
    """In-memory evidence catalog rendered as an index and exposed via tools."""

    def __init__(
        self,
        entries: Optional[Sequence[Mapping[str, Any]]] = None,
        *,
        observation_store: Any = None,
        redactor: Any = None,
    ) -> None:
        self._observation_store = observation_store
        self._redactor = redactor if callable(redactor) else None
        normalized: List[Dict[str, Any]] = []
        used_refs: set[str] = set()
        next_num = 1
        for raw in entries or ():
            if not isinstance(raw, Mapping):
                continue
            item = dict(raw)
            item["kind"] = str(item.get("kind") or "reference")
            existing_ref = str(item.get("ref") or "").strip()
            ref = existing_ref if (
                existing_ref and existing_ref.upper() not in used_refs
            ) else ""
            if not ref:
                while True:
                    cand = f"E{next_num:02d}"
                    next_num += 1
                    if cand.upper() not in used_refs:
                        ref = cand
                        break
            used_refs.add(ref.upper())
            item["ref"] = ref
            normalized.append(item)
        self._entries: List[Dict[str, Any]] = normalized
        self._by_ref: Dict[str, Dict[str, Any]] = {
            str(e["ref"]).upper(): e for e in self._entries
        }

    @classmethod
    def from_text(
        cls,
        text: str,
        *,
        observation_store: Any = None,
        redactor: Any = None,
    ) -> "EvidenceIndex":
        entries: List[Dict[str, Any]] = []
        for raw_line in str(text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            content = line[2:].strip() if line.startswith("- ") else line
            entries.append({"kind": "reference", "text": content})
        return cls(entries, observation_store=observation_store, redactor=redactor)

    @property
    def entries(self) -> List[Dict[str, Any]]:
        return self._entries

    @property
    def entry_count(self) -> int:
        return len(self._entries)

    @property
    def has_entries(self) -> bool:
        return bool(self._entries)

    def _redact(self, value: Any) -> str:
        raw = str(value or "")
        if self._redactor is not None and raw:
            try:
                raw = str(self._redactor(raw) or "")
            except Exception:
                pass
        return raw

    def _title(self, entry: Mapping[str, Any]) -> str:
        kind = str(entry.get("kind") or "reference")
        if kind == "step":
            return (
                f"step:{entry.get('step', '?')}:{entry.get('tool', 'tool')} "
                f"{entry.get('status', 'ok')}"
            )
        if kind == "gap":
            return f"gap:{entry.get('code') or 'open_gap'}"
        if kind == "gap_omitted":
            return f"omitted:gaps={entry.get('count', 0)} (unverified)"
        if kind == "conflict":
            return "conflict"
        if kind == "artifact":
            return (
                f"artifact:{entry.get('name', '')} "
                f"(v{entry.get('version', 0)}, size={entry.get('size', 0)}, "
                f"step={entry.get('step', 0)})"
            )
        return "evidence"

    def _index_line(self, entry: Mapping[str, Any]) -> str:
        ref = entry["ref"]
        kind = str(entry.get("kind") or "reference")
        if kind == "step":
            preview = _clip_text(
                _one_line(
                    self._redact(entry.get("preview") or entry.get("summary") or "")
                ),
                INDEX_PREVIEW_CHARS,
            )
            parts = [f"[{ref}] {self._title(entry)}"]
            if preview:
                parts.append(preview)
            sources = entry.get("sources") or []
            if sources:
                parts.append(f"src={len(sources)}")
            obs_id = str(entry.get("obs_id") or "").strip()
            if obs_id:
                parts.append(f"obs={obs_id}")
            return _clip_text(" | ".join(parts), INDEX_LINE_MAX_CHARS)
        if kind == "gap":
            text = (
                f"[{ref}] gap:{entry.get('code') or 'open_gap'} - "
                f"{self._redact(entry.get('summary') or '')}"
            )
            return _clip_text(_one_line(text), INDEX_LINE_MAX_CHARS)
        if kind == "gap_omitted":
            return f"[{ref}] omitted:gaps={entry.get('count', 0)} (unverified)"
        if kind == "conflict":
            text = (
                f"[{ref}] conflict:{self._redact(entry.get('summary') or '')} "
                f"(sources={self._redact(entry.get('sources') or 'multiple')})"
            )
            return _clip_text(_one_line(text), INDEX_LINE_MAX_CHARS)
        if kind == "artifact":
            return _clip_text(f"[{ref}] {self._title(entry)}", INDEX_LINE_MAX_CHARS)
        text = f"[{ref}] {_one_line(self._redact(entry.get('text') or ''))}"
        return _clip_text(text, INDEX_LINE_MAX_CHARS)

    def _detail_text(self, entry: Mapping[str, Any]) -> str:
        ref = entry["ref"]
        kind = str(entry.get("kind") or "reference")
        if kind == "step":
            lines = [f"[{ref}] {self._title(entry)}"]
            summary = self._redact(entry.get("summary") or "").strip()
            if summary:
                lines.append(f"摘要：{summary}")
            arguments = self._redact(entry.get("arguments") or "").strip()
            if arguments:
                lines.append(f"参数：{arguments}")
            preview = self._redact(entry.get("preview") or "").strip()
            if preview:
                lines.append(f"输出节选：{preview}")
            sources = [
                self._redact(s).strip()
                for s in (entry.get("sources") or [])
                if str(s).strip()
            ]
            if sources:
                lines.append(f"来源（{len(sources)}）：")
                lines.extend(f"- {s}" for s in sources)
            else:
                lines.append("来源：无")
            obs_id = str(entry.get("obs_id") or "").strip()
            if obs_id:
                info = ""
                if self._observation_store is not None:
                    try:
                        oref = self._observation_store.get_ref(obs_id)
                        info = (
                            f"（{getattr(oref, 'total_chars', 0)} 字符 / "
                            f"{getattr(oref, 'total_lines', 0)} 行）"
                        )
                    except Exception:
                        pass
                lines.append(
                    f"归档原文：{obs_id}{info}，可用 evidence_read(id=\"{ref}\", "
                    f"query=\"关键词\") 或 start_line/max_lines 检索。"
                )
            return "\n".join(lines)
        if kind == "gap":
            lines = [f"[{ref}] gap:{entry.get('code') or 'open_gap'}（未解决缺口）"]
            summary = self._redact(entry.get("summary") or "").strip()
            if summary:
                lines.append(f"说明：{summary}")
            target_ref = self._redact(entry.get("target_ref") or "").strip()
            if target_ref:
                lines.append(f"目标：{target_ref}")
            return "\n".join(lines)
        if kind == "gap_omitted":
            return (
                f"[{ref}] omitted:gaps={entry.get('count', 0)}"
                "（其余 open gap 已省略，未验证）"
            )
        if kind == "conflict":
            lines = [f"[{ref}] conflict"]
            summary = self._redact(entry.get("summary") or "").strip()
            if summary:
                lines.append(f"说明：{summary}")
            sources = self._redact(entry.get("sources") or "").strip()
            if sources:
                lines.append(f"来源：{sources}")
            return "\n".join(lines)
        if kind == "artifact":
            return (
                f"[{ref}] {self._title(entry)}\n"
                "产物内容见上方产物预览。"
            )
        return f"[{ref}] {self._redact(entry.get('text') or '').strip()}"

    def _search_text(self, entry: Mapping[str, Any]) -> str:
        kind = str(entry.get("kind") or "reference")
        if kind == "step":
            parts = [
                f"step:{entry.get('step', '?')}:{entry.get('tool', 'tool')}",
                str(entry.get("status") or ""),
                str(entry.get("summary") or ""),
                str(entry.get("preview") or ""),
                str(entry.get("arguments") or ""),
                *[str(s) for s in (entry.get("sources") or [])],
                str(entry.get("obs_id") or ""),
            ]
            return self._redact("\n".join(p for p in parts if p.strip()))
        if kind == "gap":
            parts = [
                f"gap:{entry.get('code') or 'open_gap'}",
                str(entry.get("summary") or ""),
                str(entry.get("target_ref") or ""),
            ]
            return self._redact("\n".join(p for p in parts if p.strip()))
        if kind == "conflict":
            parts = [
                "conflict",
                str(entry.get("summary") or ""),
                str(entry.get("sources") or ""),
            ]
            return self._redact("\n".join(p for p in parts if p.strip()))
        if kind in ("artifact", "gap_omitted"):
            return self._redact(self._title(entry))
        return self._redact(str(entry.get("text") or ""))

    def render_inline(self) -> str:
        parts: List[str] = []
        for entry in self._entries:
            if str(entry.get("kind") or "") == "reference":
                parts.append(f"- {self._redact(entry.get('text') or '').strip()}")
            else:
                parts.append(self._detail_text(entry))
        return "\n".join(parts)

    def render_view(self, *, max_chars: int = VIEW_MAX_CHARS) -> str:
        if not self._entries:
            return ""
        lines = [self._index_line(e) for e in self._entries]
        if sum(len(ln) + 1 for ln in lines) <= max_chars:
            return "\n".join(lines)
        kept_head: List[str] = []
        used = 0
        split_idx = len(lines)
        for idx, ln in enumerate(lines):
            if used + len(ln) + 1 > max_chars:
                split_idx = idx
                break
            kept_head.append(ln)
            used += len(ln) + 1
        else:
            return "\n".join(lines)
        tail_lines: List[str] = []
        tail_budget = max(0, max_chars - used - 160)
        tail_used = 0
        for idx in range(len(lines) - 1, split_idx - 1, -1):
            ln = lines[idx]
            if tail_used + len(ln) + 1 > tail_budget:
                break
            tail_lines.insert(0, ln)
            tail_used += len(ln) + 1
        omitted = max(0, len(lines) - len(kept_head) - len(tail_lines))
        marker = (
            f"…（索引已省略中间 {omitted} 条证据，可用 evidence_search 按关键词定位编号，"
            "再用 evidence_read 查看）…"
        )
        return "\n".join([*kept_head, marker, *tail_lines])

    def tool_schemas(self) -> List[Dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "evidence_search",
                    "description": (
                        "在本次任务全部执行证据条目（工具输出节选、摘要、参数、来源 URL、"
                        "缺口/冲突/产物）中按关键词或短语检索，返回命中证据编号与片段。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "检索关键词或短语",
                            },
                            "limit": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 20,
                                "description": "最多返回命中条数，默认 8",
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "evidence_read",
                    "description": (
                        "读取某条证据的完整详情：摘要、参数、完整输出节选与全部来源 URL。"
                        "若该条目有 obs 归档原文，可用 query 检索关键词或用 "
                        "start_line/max_lines 分页读取全文。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "证据编号，如 E12",
                            },
                            "query": {
                                "type": "string",
                                "description": "可选：在该条目或归档原文中检索关键词",
                            },
                            "start_line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": "可选：归档原文起始行号，默认 1",
                            },
                            "max_lines": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": 120,
                                "description": "可选：最多返回行数，默认 40",
                            },
                        },
                        "required": ["id"],
                    },
                },
            },
        ]

    def execute_tool(self, name: str, arguments: Any = None) -> str:
        tool = str(name or "").strip()
        args = arguments if isinstance(arguments, Mapping) else {}
        if tool == "evidence_search":
            return self._tool_search(args)
        if tool == "evidence_read":
            return self._tool_read(args)
        return f"未知工具：{tool}。可用工具：evidence_search、evidence_read。"

    def _resolve_entry(self, raw_id: str) -> Optional[Dict[str, Any]]:
        key = str(raw_id or "").strip()
        if not key:
            return None
        upper = key.upper()
        if upper in self._by_ref:
            return self._by_ref[upper]
        lower = key.lower()
        if lower.startswith("obs_"):
            for entry in self._entries:
                if str(entry.get("obs_id") or "").strip().lower() == lower:
                    return entry
        if lower.startswith("step:"):
            digits = lower[5:].strip()
            if digits.isdigit():
                for entry in self._entries:
                    if (
                        str(entry.get("kind")) == "step"
                        and str(entry.get("step")) == digits
                    ):
                        return entry
        if key.isdigit():
            cand = self._by_ref.get(f"E{int(key):02d}")
            if cand is not None:
                return cand
            for entry in self._entries:
                if (
                    str(entry.get("kind")) == "step"
                    and str(entry.get("step")) == key
                ):
                    return entry
        return None

    def _tool_search(self, args: Mapping[str, Any]) -> str:
        query = str(args.get("query") or "").strip()
        if not query:
            return "错误：query 不能为空。请传入要检索的关键词。"
        try:
            limit = int(args.get("limit") or 8)
        except (TypeError, ValueError):
            limit = 8
        limit = max(1, min(20, limit))
        terms = [t for t in re.split(r"\s+", query.lower()) if t]
        scored: List[tuple[int, int, Dict[str, Any], str]] = []
        for order, entry in enumerate(self._entries):
            search_text = self._search_text(entry)
            low = search_text.lower()
            phrase_hits = low.count(query.lower())
            token_hits = sum(1 for t in terms if t in low)
            if phrase_hits <= 0 and token_hits <= 0:
                continue
            score = phrase_hits * 1000 + token_hits
            scored.append((score, order, entry, search_text))
        scored.sort(key=lambda item: (-item[0], item[1]))
        if not scored:
            return (
                f"未在全部 {len(self._entries)} 条证据中找到「{query}」。"
                "可尝试更短的关键词，或使用 evidence_read(id=\"E01\") 逐条查看。"
            )
        shown = scored[:limit]
        lines = [
            f"证据检索「{query}」命中 {len(scored)} 条（展示 {len(shown)} 条）："
        ]
        for _score, _order, entry, search_text in shown:
            snippet = _snippet(_one_line(search_text), query)
            lines.append(f"[{entry['ref']}] {self._title(entry)} | 命中：{snippet}")
        lines.append(
            "提示：调用 evidence_read(id=\"E..\", query=\"...\") 可查看某条完整详情或归档原文。"
        )
        return _clip_tool_result("\n".join(lines))

    def _tool_read(self, args: Mapping[str, Any]) -> str:
        raw_id = str(args.get("id") or "").strip()
        entry = self._resolve_entry(raw_id)
        if entry is None:
            refs = ", ".join(str(e["ref"]) for e in self._entries[:6])
            suffix = f"可用编号如 {refs}…" if refs else ""
            return (
                f"未找到证据条目「{raw_id}」。{suffix}"
                "请使用 evidence_search 按关键词检索编号。"
            )
        ref = str(entry["ref"])
        query = str(args.get("query") or "").strip()
        try:
            start_line = max(1, int(args.get("start_line") or 1))
        except (TypeError, ValueError):
            start_line = 1
        try:
            max_lines = int(args.get("max_lines") or 40)
        except (TypeError, ValueError):
            max_lines = 40
        max_lines = max(1, min(120, max_lines))
        detail = self._detail_text(entry)
        obs_id = str(entry.get("obs_id") or "").strip()
        archive_text = ""
        if obs_id and self._observation_store is not None:
            try:
                if query:
                    archive_text = str(
                        self._observation_store.read(
                            obs_id,
                            query=query,
                            start_line=start_line,
                            max_lines=max_lines,
                        )
                    )
                else:
                    archive_text = str(
                        self._observation_store.read(
                            obs_id,
                            start_line=start_line,
                            max_lines=max_lines,
                        )
                    )
            except Exception:
                archive_text = ""
        if query:
            if archive_text:
                output = f"{detail}\n\n{archive_text}"
            else:
                search_text = self._search_text(entry)
                if query.lower() in search_text.lower():
                    output = (
                        f"{detail}\n\n"
                        f"（该条目无可用归档原文；以上详情已包含匹配「{query}」的内容。）"
                    )
                else:
                    output = f"{detail}\n\n该条目可见内容中未找到关键词「{query}」。"
        else:
            if archive_text:
                output = (
                    f"{detail}\n\n"
                    f"归档原文阅读（obs_id={obs_id}，start_line={start_line}，"
                    f"max_lines={max_lines}）：\n{archive_text}"
                )
            else:
                output = detail
        return _clip_tool_result(output)
