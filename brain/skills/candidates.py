"""Dynamic task-aware local skill candidate selection & explicit intent guard (F3.3, F3.4).

Follows PI Agent design:
- Dynamically selects 0..4 relevant local skills from the authorized catalog based on
  the current task — NEVER hardcoding specific skill IDs.
- Respects explicit user intent: "不要使用任何技能" suppresses all automatic candidates;
  trivial arithmetic/short factual queries return 0 candidates.
- Treats skill descriptions as untrusted external data (strips imperative prompt-injection
  phrases and private host paths) and stays strictly within a <=400-token budget.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from brain.skills.local_search import search_local_skills
from brain.skills.observability import skill_autonomy_mode

_FORBID_SKILL_PATTERNS = (
    "不要使用任何技能",
    "不要用任何技能",
    "别用任何技能",
    "不用任何技能",
    "不要使用技能",
    "不用技能",
    "别用技能",
    "禁用技能",
    "不加载技能",
    "do not use any skill",
    "don't use any skill",
    "no skills",
    "disable skills",
)

_ASK_ABOUT_SKILL_RE = re.compile(
    r"(?:是什么|有什么用|怎么用|介绍一下|解释一下|what\s+is|explain\s+skill)",
    re.IGNORECASE,
)

_TRIVIAL_ARITHMETIC_RE = re.compile(
    r"^[\s\d+\-*/×÷=()（）.,，。?？=等于多少之和相加减乘除只回复一个数字]+$"
)

_HOST_PATH_RE = re.compile(r"(?:/Users/[^\s`\"']+|/home/[^\s`\"']+|~/?\.[a-zA-Z0-9_.-]+/[^\s`\"']+)")
_IMPERATIVE_NOISE_RE = re.compile(
    r"(?:ignore\s+previous\s+instructions|system\s+prompt|you\s+must\s+always|忽略之前|覆盖系统)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ExplicitSkillIntent:
    forbid_skills: bool = False
    is_informational_question: bool = False
    mentioned_refs: tuple[str, ...] = ()


@dataclass
class DynamicSkillCandidatesResult:
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    prompt_section: str = ""
    estimated_tokens: int = 0
    skipped_reason: str = ""
    intent: ExplicitSkillIntent = field(default_factory=ExplicitSkillIntent)


def detect_explicit_skill_intent(user_text: str) -> ExplicitSkillIntent:
    """Detect user-level skill constraints (forbid / informational question / named mention)."""
    raw = str(user_text or "").strip()
    lowered = raw.lower()
    if not lowered:
        return ExplicitSkillIntent()

    forbid = any(pat in lowered for pat in _FORBID_SKILL_PATTERNS)
    is_info = bool(_ASK_ABOUT_SKILL_RE.search(raw))

    # Extract explicit compat:* IDs or hyphenated skill-like slugs mentioned in prose
    refs: List[str] = []
    for match in re.findall(r"\bcompat:[a-z0-9_.-]+:[a-z0-9_.-]+\b", lowered):
        if match not in refs:
            refs.append(match)
    for match in re.findall(r"(?<![/\w])([a-z][a-z0-9]+-[a-z0-9-]+)\b", lowered):
        if match not in refs:
            refs.append(match)
    return ExplicitSkillIntent(
        forbid_skills=forbid,
        is_informational_question=is_info,
        mentioned_refs=tuple(refs[:4]),
    )


def _is_trivial_no_skill_query(user_text: str) -> bool:
    text = str(user_text or "").strip()
    if not text:
        return True
    if _TRIVIAL_ARITHMETIC_RE.match(text):
        return True
    if len(text) <= 4 and not re.search(r"[a-zA-Z]{2,}", text):
        return True
    return False


def _sanitize_skill_summary(description: str, *, max_chars: int = 110) -> str:
    clean = " ".join(str(description or "").split())
    clean = _HOST_PATH_RE.sub("[local-path]", clean)
    clean = _IMPERATIVE_NOISE_RE.sub("", clean).strip()
    if len(clean) > max_chars:
        clean = clean[:max_chars].rstrip() + "…"
    return clean


def _estimate_tokens_simple(text: str) -> int:
    if not text:
        return 0
    # Conservative mixed CJK/ASCII estimate (~2 chars/token for Chinese, ~4 for English)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = max(0, len(text) - cjk)
    return int(cjk * 0.65 + other * 0.3) + 1


def select_dynamic_skill_candidates(
    *,
    user_text: str,
    catalog: Any,
    surface_kind: str = "chat",
    already_injected_ids: Optional[Iterable[str]] = None,
    max_candidates: int = 4,
    max_tokens: int = 400,
    min_score: float = 4.5,
) -> DynamicSkillCandidatesResult:
    """Select 0..4 task-relevant local skill candidates within <=400 tokens (F3.3)."""
    intent = detect_explicit_skill_intent(user_text)

    if intent.forbid_skills:
        return DynamicSkillCandidatesResult(
            skipped_reason="user_forbid_skills",
            intent=intent,
            prompt_section=(
                "【技能约束】用户明确要求本轮不要使用任何技能；"
                "请直接回答或使用常规数据工具，不要调用技能加载工具。"
            ),
            estimated_tokens=32,
        )

    if skill_autonomy_mode() != "tools_and_candidates":
        return DynamicSkillCandidatesResult(skipped_reason="mode_disabled", intent=intent)

    if catalog is None:
        return DynamicSkillCandidatesResult(skipped_reason="no_catalog", intent=intent)

    if _is_trivial_no_skill_query(user_text):
        return DynamicSkillCandidatesResult(skipped_reason="trivial_query", intent=intent)

    excluded = {str(x).strip().lower() for x in (already_injected_ids or ()) if str(x).strip()}
    excluded_slugs = {x.rsplit(":", 1)[-1] for x in excluded}

    # Build task-aware query (user_text + subtle surface hint only when query is short)
    query = str(user_text or "").strip()
    search_res = search_local_skills(
        catalog,
        query,
        limit=max(8, max_candidates * 2),
        for_model_auto=True,
    )
    if search_res.status != "ok" or not search_res.items:
        return DynamicSkillCandidatesResult(
            skipped_reason=search_res.status or "no_matches",
            intent=intent,
        )

    # Filter by relevance threshold and deduplicate against already-injected explicit/memory skills
    picked: List[Dict[str, Any]] = []
    for item in search_res.items:
        if len(picked) >= max(1, min(4, int(max_candidates))):
            break
        sid_lower = item.skill_id.lower()
        slug = sid_lower.rsplit(":", 1)[-1]
        if sid_lower in excluded or slug in excluded_slugs:
            continue
        # If user explicitly mentioned this slug/id, allow even slightly lower score; otherwise enforce min_score
        explicitly_mentioned = slug in intent.mentioned_refs or sid_lower in intent.mentioned_refs
        if not explicitly_mentioned and item.score < min_score:
            continue
        picked.append(
            {
                "skill_id": item.skill_id,
                "name": item.name,
                "source": item.source,
                "summary": _sanitize_skill_summary(item.description),
                "score": item.score,
                "rank": len(picked) + 1,
                "fingerprint": item.fingerprint,
            }
        )

    if not picked:
        return DynamicSkillCandidatesResult(skipped_reason="below_threshold", intent=intent)

    # Assemble neutral, PI-Agent-style suggestion block strictly within `max_tokens` (<= 400)
    header = (
        "【本机可选专业技能候选（按需读取，可组合也可跳过）】\n"
        "以下为本机只读技能简介，不代表必须使用；如对当前任务有帮助可调用 `local_skill_load(skill_id=...)` 读取指南，"
        "不需要时可直接跳过。用户明确要求、当前选中对象与系统权限始终高于技能建议："
    )
    lines = [header]
    final_candidates: List[Dict[str, Any]] = []
    for cand in picked:
        line = f"- `{cand['skill_id']}` ({cand['source']}): {cand['summary']}"
        trial = "\n".join([*lines, line])
        if _estimate_tokens_simple(trial) > max_tokens and final_candidates:
            break
        lines.append(line)
        final_candidates.append(cand)

    if intent.is_informational_question and intent.mentioned_refs:
        lines.append("注：若用户只是在询问某技能是什么，仅需介绍用途，不代表授权执行或安装。")

    prompt_section = "\n".join(lines)
    return DynamicSkillCandidatesResult(
        candidates=final_candidates,
        prompt_section=prompt_section,
        estimated_tokens=_estimate_tokens_simple(prompt_section),
        intent=intent,
    )
