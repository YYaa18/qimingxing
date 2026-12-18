"""Local read-only skill search with Chinese phrase tokenization & bilingual synonyms (F3.2).

Zero remote services, zero hardcoded skill names or test prompts.
All scoring is driven by normalized exact IDs, slug/name matches, field weights,
general-purpose bilingual concept synonyms, and Chinese sub-phrase fallback.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

_SPLIT_RE = re.compile(r"[\s,，。、;；:：/\\|()（）\[\]【】《》\"'“”‘’?!？！]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")

# General-purpose bilingual concept groups (strictly domain concepts, never specific skill IDs).
_SYNONYM_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("操作流程", "交互流程", "使用流程", "工作流", "流程", "步骤", "中断恢复", "误操作", "workflow", "flow", "ux", "usability"),
    ("用户体验", "交互设计", "体验", "可用性", "用户旅程", "ux", "interaction", "usability", "experience"),
    ("界面", "视觉", "排版", "配色", "样式", "组件", "前端", "ui", "interface", "layout", "design", "typography", "css"),
    ("动效", "动画", "转场", "微交互", "手感", "motion", "animation", "transition"),
    ("寻找", "查找", "发现", "搜索", "检索", "找", "discover", "find", "search", "lookup"),
    ("技能", "能力", "工具", "skill", "skills", "capability"),
    ("代码评审", "审查", "检视", "review", "audit", "pr"),
    ("调试", "排查", "排错", "诊断", "debug", "diagnose", "troubleshoot"),
    ("测试", "单测", "集成测试", "tdd", "test", "testing"),
    ("文档", "说明", "写作", "doc", "docs", "markdown", "writing"),
    ("表格", "数据", "报表", "统计", "分析", "sheet", "table", "chart", "dashboard", "data"),
    ("日程", "会议", "日历", "calendar", "meeting", "schedule"),
    ("邮件", "邮箱", "mail", "email"),
    ("插件", "扩展", "plugin", "extension"),
    ("提示词", "提示", "prompt"),
    ("原型", "草图", "prototype", "wireframe"),
)

# High-frequency generic Chinese stop phrases that carry little retrieval signal alone.
_STOP_WORDS: Set[str] = {
    "的", "了", "和", "与", "在", "是", "有", "我", "你", "帮", "帮我", "请", "一下",
    "一个", "这个", "那个", "什么", "怎么", "如何", "可以", "需要", "想要", "改进",
    "优化", "相关", "关于", "用于", "使用", "进行", "可复用", "复用", "编程助手",
}

_SYNONYM_INDEX: Dict[str, Set[str]] = {}
for _group in _SYNONYM_GROUPS:
    _norm_group = {t.lower() for t in _group}
    for _term in _norm_group:
        _SYNONYM_INDEX.setdefault(_term, set()).update(_norm_group - {_term})


@dataclass
class LocalSkillSearchItem:
    skill: Any
    skill_id: str
    name: str
    source: str
    description: str
    fingerprint: str
    score: float
    match_reason: str
    duplicate_sources: List[str] = field(default_factory=list)


@dataclass
class LocalSkillSearchResult:
    status: str  # "ok" | "empty_catalog" | "no_matches" | "disabled" | "unreadable"
    scope: str = "local_only"
    query: str = ""
    total_available: int = 0
    matched_total: int = 0
    returned_count: int = 0
    truncated: bool = False
    fallback_used: bool = False
    items: List[LocalSkillSearchItem] = field(default_factory=list)
    error: str = ""


def normalize_query_text(text: str) -> str:
    """Normalize full/half-width characters, whitespace, and case while preserving IDs."""
    return unicodedata.normalize("NFKC", str(text or "")).strip().lower()


def _extract_cjk_phrases(run: str) -> List[str]:
    """Extract meaningful Chinese sub-phrases (known concepts first, then 2-4 char chunks)."""
    phrases: List[str] = []
    if len(run) >= 2:
        phrases.append(run)
    # Match any known domain concept embedded inside a longer Chinese compound
    # (e.g. "产品操作流程改进" -> "操作流程", "流程").
    for concept in _SYNONYM_INDEX:
        if len(concept) >= 2 and concept in run and concept not in phrases:
            phrases.append(concept)
    # Also add 2-character bigrams as recall fallback for unseen Chinese terms
    if len(run) >= 4:
        for i in range(0, len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _STOP_WORDS and bg not in phrases:
                phrases.append(bg)
    return phrases


def tokenize_skill_query(query: str) -> Tuple[str, List[str], List[str]]:
    """Return (normalized_full, primary_tokens, expanded_synonyms)."""
    norm = normalize_query_text(query)
    if not norm:
        return "", [], []

    primary: List[str] = []
    seen_primary: Set[str] = set()

    def _add_primary(tok: str) -> None:
        t = tok.strip()
        if not t or t in _STOP_WORDS or t in seen_primary:
            return
        seen_primary.add(t)
        primary.append(t)

    # Protect full compat:* IDs and hyphenated slugs intact
    for raw_part in _SPLIT_RE.split(norm):
        part = raw_part.strip()
        if not part:
            continue
        if part.startswith("compat:") or "-" in part or "_" in part:
            _add_primary(part)
            for sub in re.split(r"[-_:]+", part):
                if len(sub) >= 2 and sub != "compat":
                    _add_primary(sub)
        else:
            _add_primary(part)
        for ascii_tok in _ASCII_TOKEN_RE.findall(part):
            _add_primary(ascii_tok)
        for cjk_run in _CJK_RUN_RE.findall(part):
            for phrase in _extract_cjk_phrases(cjk_run):
                _add_primary(phrase)

    # Expand bilingual synonyms from primary tokens
    synonyms: List[str] = []
    seen_syn: Set[str] = set(seen_primary)
    for tok in primary:
        for syn in _SYNONYM_INDEX.get(tok, ()):
            if syn not in seen_syn:
                seen_syn.add(syn)
                synonyms.append(syn)

    # Also treat multi-word phrase like "find skills" -> hyphenated "find-skills"
    ascii_words = _ASCII_TOKEN_RE.findall(norm)
    if len(ascii_words) >= 2:
        joined_hyphen = "-".join(ascii_words[:3])
        if joined_hyphen not in seen_primary:
            _add_primary(joined_hyphen)

    return norm, primary, synonyms


def _score_skill(
    skill: Any,
    *,
    norm_query: str,
    primary_tokens: Sequence[str],
    synonym_tokens: Sequence[str],
) -> Tuple[float, str]:
    skill_id = str(getattr(skill, "skill_id", "") or "").lower()
    slug = skill_id.rsplit(":", 1)[-1]
    name = normalize_query_text(getattr(skill, "name", "") or "")
    desc = normalize_query_text(getattr(skill, "description", "") or "")
    source = normalize_query_text(getattr(skill, "source", "") or "")

    if not norm_query:
        return 1.0, "browse"

    # 1. Exact ID or slug or name match (highest priority)
    q_clean = norm_query.lstrip("/")
    if q_clean == skill_id:
        return 100.0, "exact_id"
    if q_clean == slug or q_clean == name:
        return 90.0, "exact_name"
    q_hyphen = re.sub(r"\s+", "-", q_clean)
    if q_hyphen == slug or q_hyphen == name:
        return 85.0, "exact_slug"

    # Split description into positive purpose vs "不用于/do not use" counterexample section
    neg_split = re.split(r"(?:不用于|不适用|do not use|don't use|skip when)", desc, maxsplit=1)
    pos_desc = neg_split[0]
    neg_desc = neg_split[1] if len(neg_split) > 1 else ""

    score = 0.0
    matched_reasons: List[str] = []
    name_slug_hay = f"{name} {slug} {skill_id}"

    # 2. Primary token matches
    primary_hits = 0
    for tok in primary_tokens:
        if len(tok) < 2:
            continue
        if tok == slug or tok == name:
            score += 30.0
            primary_hits += 1
            matched_reasons.append(f"name:{tok}")
        elif tok in name_slug_hay:
            score += 14.0
            primary_hits += 1
            matched_reasons.append(f"slug:{tok}")
        elif tok in pos_desc:
            # Longer phrase hits in description are much stronger than 2-char bigrams
            weight = 10.0 if len(tok) >= 4 else (6.0 if len(tok) >= 3 else 3.5)
            score += weight
            primary_hits += 1
            matched_reasons.append(f"desc:{tok}")
        elif tok in source:
            score += 2.0
            primary_hits += 1
        elif neg_desc and tok in neg_desc:
            # Mentioned only in "do not use" counterexamples -> slight penalty
            score -= 2.0

    # 3. Synonym token matches (weighted lower than direct query tokens)
    syn_hits = 0
    for syn in synonym_tokens:
        if len(syn) < 2:
            continue
        if syn == slug or syn == name:
            score += 12.0
            syn_hits += 1
            matched_reasons.append(f"syn_name:{syn}")
        elif syn in name_slug_hay:
            score += 8.0
            syn_hits += 1
            matched_reasons.append(f"syn_slug:{syn}")
        elif syn in pos_desc:
            weight = 5.0 if len(syn) >= 4 else 2.5
            score += weight
            syn_hits += 1
            matched_reasons.append(f"syn_desc:{syn}")

    # Bonus for multi-concept coverage (e.g. matching both "find" and "skills" or "操作流程" + "ux")
    if primary_hits >= 2:
        score += 4.0
    elif primary_hits >= 1 and syn_hits >= 1:
        score += 2.0

    if score <= 0.0:
        return 0.0, ""
    reason = ", ".join(matched_reasons[:4]) or "match"
    return round(score, 2), reason


def search_local_skills(
    catalog: Any,
    query: str,
    *,
    limit: int = 10,
    for_model_auto: bool = False,
    allowed_sources: Optional[Set[str]] = None,
) -> LocalSkillSearchResult:
    """Search local skills with Chinese phrase recall, dedup, and accurate counts."""
    safe_limit = max(1, min(50, int(limit or 10)))
    if catalog is None:
        return LocalSkillSearchResult(status="disabled", query=str(query or ""), error="本机技能目录未配置")
    cfg = getattr(catalog, "config", None)
    if cfg is not None and not getattr(cfg, "enabled", True):
        return LocalSkillSearchResult(status="disabled", query=str(query or ""), error="本机技能目录已关闭")

    try:
        discovered = list(catalog.discover())
    except Exception as exc:
        return LocalSkillSearchResult(
            status="unreadable",
            query=str(query or ""),
            error=f"无法读取本机技能目录：{exc}",
        )

    disabled_ids: Set[str] = set()
    if hasattr(catalog, "_disabled_ids"):
        try:
            disabled_ids = set(catalog._disabled_ids())
        except Exception:
            disabled_ids = set()

    # Filter eligible skills first
    eligible: List[Any] = []
    for skill in discovered:
        sid = str(getattr(skill, "skill_id", "") or "")
        if not sid or sid in disabled_ids:
            continue
        if not getattr(skill, "user_invocable", True):
            continue
        if getattr(skill, "security_blocked", False):
            continue
        if for_model_auto and getattr(skill, "disable_model_invocation", False):
            continue
        if allowed_sources is not None and str(getattr(skill, "source", "") or "") not in allowed_sources:
            continue
        eligible.append(skill)

    # Deduplicate identical-content copies (same slug + fingerprint), keeping catalog priority order;
    # keep same-slug skills with DIFFERENT fingerprints as distinct entries (distinguished by source).
    deduped: List[Tuple[Any, List[str]]] = []
    seen_fp_key: Dict[Tuple[str, str], int] = {}
    for skill in eligible:
        sid = str(getattr(skill, "skill_id", "") or "")
        slug = sid.rsplit(":", 1)[-1].lower()
        fp = str(getattr(skill, "fingerprint", "") or "")
        key = (slug, fp)
        if fp and key in seen_fp_key:
            idx = seen_fp_key[key]
            src = str(getattr(skill, "source", "") or "")
            if src and src not in deduped[idx][1]:
                deduped[idx][1].append(src)
            continue
        seen_fp_key[key] = len(deduped)
        deduped.append((skill, []))

    total_available = len(deduped)
    if total_available == 0:
        return LocalSkillSearchResult(
            status="empty_catalog",
            query=str(query or ""),
            total_available=0,
        )

    norm_query, primary_tokens, synonym_tokens = tokenize_skill_query(query)
    scored: List[LocalSkillSearchItem] = []
    fallback_used = False

    def _run_scoring(p_toks: Sequence[str], s_toks: Sequence[str]) -> List[LocalSkillSearchItem]:
        out: List[LocalSkillSearchItem] = []
        for skill, dup_sources in deduped:
            sc, reason = _score_skill(
                skill,
                norm_query=norm_query,
                primary_tokens=p_toks,
                synonym_tokens=s_toks,
            )
            if sc > 0:
                out.append(
                    LocalSkillSearchItem(
                        skill=skill,
                        skill_id=str(getattr(skill, "skill_id", "") or ""),
                        name=str(getattr(skill, "name", "") or ""),
                        source=str(getattr(skill, "source", "") or ""),
                        description=str(getattr(skill, "description", "") or ""),
                        fingerprint=str(getattr(skill, "fingerprint", "") or ""),
                        score=sc,
                        match_reason=reason,
                        duplicate_sources=list(dup_sources),
                    )
                )
        out.sort(key=lambda item: (-item.score, item.skill_id))
        return out

    scored = _run_scoring(primary_tokens, synonym_tokens)

    # Fallback: if full query had 0 hits, try shorter 2-char CJK / 3-char ASCII sub-tokens
    if not scored and norm_query:
        short_tokens: List[str] = []
        for run in _CJK_RUN_RE.findall(norm_query):
            for i in range(0, max(0, len(run) - 1)):
                bg = run[i : i + 2]
                if bg not in _STOP_WORDS and bg not in short_tokens:
                    short_tokens.append(bg)
        for tok in _ASCII_TOKEN_RE.findall(norm_query):
            if len(tok) >= 3 and tok not in short_tokens:
                short_tokens.append(tok)
        if short_tokens:
            fallback_used = True
            scored = _run_scoring(short_tokens, [])

    matched_total = len(scored)
    page = scored[:safe_limit]
    return LocalSkillSearchResult(
        status="ok" if page else "no_matches",
        scope="local_only",
        query=str(query or ""),
        total_available=total_available,
        matched_total=matched_total,
        returned_count=len(page),
        truncated=matched_total > len(page),
        fallback_used=fallback_used,
        items=page,
    )
