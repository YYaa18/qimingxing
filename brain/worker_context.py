from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from brain.context_builder import estimate_tokens
from brain.context_gate import decide_retrieval_policy
from brain.llm_router import LLMUsage
from brain.memory.backend import MemoryBackend
from brain.memory.models import (
    MemoryCategory,
    MemoryFact,
    MemorySkill,
    RetrievedMemory,
    WorkHistoryRecord,
)
from brain.memory.retrieval import MemoryRetriever
from brain.memory.skills import SkillManager

logger = logging.getLogger("qimingxing.worker.context")

WORKER_CONTEXT_TOTAL_TOKENS = 1800
_L1_TOKENS = 500
_RECALL_TOKENS = 500
_SKILLS_TOKENS = 600
_HISTORY_TOKENS = 200
_CONTEXT_LOAD_TIMEOUT_SEC = 2.5

_CONTEXT_HEADER = (
    "【后台任务上下文（系统自动召回的历史资料，仅供你规划与执行时参考；"
    "其中出现的日期均为历史记录，严禁覆盖当前日期，也不要向用户复述本段或把未观测到的内容当成事实）】"
)

_ASCII_TERM_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


@dataclass
class WorkerContextBundle:
    text: str = ""
    injected_skill_ids: List[str] = field(default_factory=list)
    injected_external_skill_ids: List[str] = field(default_factory=list)
    injected_client_skill_ids: List[str] = field(default_factory=list)
    injected_wiki_paths: List[str] = field(default_factory=list)
    section_tokens: Dict[str, int] = field(default_factory=dict)
    decision_usages: List[LLMUsage] = field(default_factory=list)
    retrieval_mode: str = "default"


TokenCounter = Callable[[str], int]


def _fit_to_tokens(text: str, max_tokens: int, count: TokenCounter) -> str:
    """Trim to the token cap without splitting the final newline budget."""
    if not text or max_tokens <= 0:
        return ""
    if count(text) <= max_tokens:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count(text[:mid]) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    cut = text[:lo].rstrip()
    return (cut + "…") if cut else ""


def _terms(text: str) -> set[str]:
    """Cheap lexical terms for CJK bigrams + ASCII words (no embedding call)."""
    lower = (text or "").lower()
    terms = set(_ASCII_TERM_RE.findall(lower))
    for run in _CJK_RUN_RE.findall(lower):
        if len(run) == 1:
            terms.add(run)
        else:
            terms.update(run[index : index + 2] for index in range(len(run) - 1))
    return terms


def _lexical_relevance(query: str, document: str) -> float:
    query_terms = _terms(query)
    if not query_terms:
        return 0.0
    doc_terms = _terms(document)
    if not doc_terms:
        return 0.0
    return len(query_terms & doc_terms) / float(len(query_terms))


async def _safe_load(
    awaitable: Any,
    *,
    label: str,
    fallback: Any,
) -> Any:
    try:
        return await asyncio.wait_for(awaitable, timeout=_CONTEXT_LOAD_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        logger.info("Worker context block %s timed out; continuing without it", label)
    except Exception as exc:
        logger.warning("Worker context block %s failed: %s", label, exc)
    return fallback


async def _load_l1_profile(
    backend: MemoryBackend,
    *,
    max_tokens: int,
    count: TokenCounter,
) -> tuple[str, int]:
    facts: List[MemoryFact] = await backend.list_facts(status="active", limit=80)
    categories: List[MemoryCategory] = await backend.list_categories()
    eligible = {category.category_key for category in categories if category.inject_to_l1}
    category_map = {category.category_key: category for category in categories}

    selected: List[MemoryFact] = []
    for fact in facts:
        if fact.status != "active":
            continue
        category = category_map.get(fact.category)
        if category is not None:
            if not category.inject_to_l1:
                continue
        elif fact.category in ("chitchat", "work_log"):
            # No category row yet (legacy DB): keep the same conservative
            # exclusions the main ContextBuilder applies.
            continue
        elif eligible and fact.category not in eligible:
            continue
        selected.append(fact)

    selected.sort(key=lambda fact: (-fact.importance, -fact.updated_at))
    lines = [f"- {fact.content.strip()}" for fact in selected if fact.content.strip()]
    if not lines:
        return "", 0
    block = _fit_to_tokens(
        "【长期画像】\n" + "\n".join(lines), max_tokens, count
    )
    return block, count(block)


def _has_usage(usage: Optional[LLMUsage]) -> bool:
    if usage is None:
        return False
    return (
        int(usage.prompt_tokens or 0) > 0
        or int(usage.completion_tokens or 0) > 0
        or int(usage.total_tokens or 0) > 0
        or float(usage.estimated_cost_cny or 0.0) > 0.0
    )


async def _load_recalled_memories(
    retriever: Optional[MemoryRetriever],
    goal_prompt: str,
    *,
    max_tokens: int,
    count: TokenCounter,
    min_score: float = 0.0,
    decision_router: Any = None,
    recall_min_noul: float = 0.65,
    decision_usages: Optional[List[LLMUsage]] = None,
) -> tuple[str, int]:
    if retriever is None:
        return "", 0
    memories, _elapsed_ms = await retriever.search(
        goal_prompt[:800], top_k=8, min_score=min_score
    )
    if (
        memories
        and decision_router is not None
        and getattr(decision_router, "available", False)
    ):
        try:
            questions = {
                f"m{index}": {
                    "type": "noul",
                    "question": (
                        "Is this candidate genuinely useful for the current "
                        "task goal?"
                    ),
                }
                for index in range(len(memories))
            }
            answers, usage, backend = await decision_router.decide(
                state={
                    "goal": goal_prompt[:800],
                    "candidates": [
                        {
                            "id": index,
                            "type": item.item_type,
                            "content": str(item.content or "")[:600],
                        }
                        for index, item in enumerate(memories)
                    ],
                },
                questions=questions,
                timeout_sec=1.5,
            )
            if decision_usages is not None and _has_usage(usage):
                decision_usages.append(usage)
            if backend != "fast_utility" and answers:
                scored = []
                for index, item in enumerate(memories):
                    answer = answers.get(f"m{index}")
                    noul = float(answer.noul) if answer and answer.noul is not None else 0.0
                    if noul >= recall_min_noul:
                        scored.append((noul, index, item))
                scored.sort(key=lambda row: row[0], reverse=True)
                memories = [item for _noul, _index, item in scored[:3]]
            else:
                memories = memories[:3]
        except Exception:
            memories = memories[:3]
    else:
        memories = memories[:3]
    labels = {"fact": "长期事实", "episode": "工作情景", "message": "近期对话"}
    lines: List[str] = []
    seen: set[str] = set()
    for item in memories:
        content = str(item.content or "").strip()
        if not content or content in seen:
            continue
        seen.add(content)
        label = labels.get(str(item.item_type), "相关记忆")
        date_tag = (
            f"{time.strftime('%Y-%m-%d', time.localtime(item.updated_at))} "
            if float(getattr(item, "updated_at", 0.0) or 0.0) >= 1_000_000_000
            else ""
        )
        lines.append(f"- [{date_tag}{label}] {content}")
    if not lines:
        return "", 0
    block = _fit_to_tokens(
        "【相关记忆】\n" + "\n".join(lines), max_tokens, count
    )
    return block, count(block)


def _compact_skill_steps(raw_steps: str, limit: int = 4) -> str:
    try:
        steps = json_load_steps(raw_steps)
    except Exception:
        return ""
    rendered: List[str] = []
    for step in steps[:limit]:
        if isinstance(step, dict):
            text = str(
                step.get("action")
                or step.get("step")
                or step.get("description")
                or step.get("tool")
                or ""
            ).strip()
            if text:
                rendered.append(text[:80])
        elif isinstance(step, str) and step.strip():
            rendered.append(step.strip()[:80])
    return " → ".join(rendered)


def json_load_steps(raw: str) -> List[Any]:
    value = json.loads(raw or "[]")
    return value if isinstance(value, list) else []


async def _load_skills(
    skill_manager: Optional[SkillManager],
    goal_prompt: str,
    *,
    max_tokens: int,
    count: TokenCounter,
    allowed_packs: Optional[Sequence[str]] = None,
    visibility: str = "inherit",
    allowed_tags: Optional[Sequence[str]] = None,
    pinned_skill_ids: Optional[Sequence[str]] = None,
) -> tuple[str, int, List[str]]:
    if skill_manager is None:
        return "", 0, []
    vis = str(visibility or "inherit").lower()
    pinned = [str(item).strip() for item in (pinned_skill_ids or []) if str(item).strip()]
    skills: List[MemorySkill] = []
    if vis == "strict":
        for skill_id in pinned[:4]:
            if skill_id.startswith("ext_"):
                # External skills are injected as L0 cards only; the cold
                # memory row must not duplicate their full text.
                continue
            try:
                skill = await skill_manager.backend.get_skill(skill_id)
            except Exception:
                skill = None
            if skill is not None:
                skills.append(skill)
    else:
        skills = await skill_manager.recall_skills(
            goal_prompt[:800],
            limit=4,
            allowed_packs=allowed_packs,
        )
        tags = {
            str(tag).strip().lower()
            for tag in (allowed_tags or [])
            if str(tag).strip()
        }
        if vis == "scoped":
            skills = [
                skill
                for skill in skills
                if skill.skill_id in pinned
                or (tags and tags & {tag.lower() for tag in skill.pack_tags})
            ]
        existing = {skill.skill_id for skill in skills}
        for skill_id in pinned:
            if skill_id in existing or skill_id.startswith("ext_"):
                continue
            try:
                skill = await skill_manager.backend.get_skill(skill_id)
            except Exception:
                skill = None
            if skill is not None:
                skills.append(skill)
                existing.add(skill_id)
            if len(skills) >= 4:
                break
    skills = skills[:4]
    procedures = [skill for skill in skills if skill.kind != "pitfall"][:2]
    pitfalls = [skill for skill in skills if skill.kind == "pitfall"][:2]
    ids = [skill.skill_id for skill in [*procedures, *pitfalls]]

    sections: List[str] = []
    if procedures:
        lines: List[str] = ["【可复用技能】"]
        for skill in procedures:
            steps = _compact_skill_steps(skill.steps_json)
            detail = (
                f"- {skill.name}（触发：{skill.trigger_intent or '未标注'}；"
                f"成功 {skill.success_count}/失败 {skill.failure_count}）"
            )
            if steps:
                detail += f"\n  参考步骤：{steps}"
            anti = skill.anti_patterns
            if anti:
                detail += "\n  避坑：" + "；".join(anti[:2])
            lines.append(detail)
        sections.append("\n".join(lines))
    if pitfalls:
        lines = ["【历史踩坑提醒】"]
        for skill in pitfalls:
            lines.append(
                f"- {skill.name}（触发：{skill.trigger_intent or '未标注'}）"
            )
            anti = skill.anti_patterns
            if anti:
                lines.append("  不要重复：" + "；".join(anti[:3]))
            steps = _compact_skill_steps(skill.steps_json)
            if steps:
                lines.append("  替代路径：" + steps)
        sections.append("\n".join(lines))
    if not sections:
        return "", 0, []
    block = _fit_to_tokens("\n\n".join(sections), max_tokens, count)
    return block, count(block), ids


async def _load_external_skill_cards(
    store: Any,
    goal_prompt: str,
    *,
    max_tokens: int,
    count: TokenCounter,
    visibility: str = "inherit",
    allowed_tags: Optional[Sequence[str]] = None,
    pinned_skill_ids: Optional[Sequence[str]] = None,
) -> tuple[str, int, List[str]]:
    if store is None:
        return "", 0, []
    try:
        items = store.list_installed(status="active", limit=50)
    except Exception:
        return "", 0, []
    vis = str(visibility or "inherit").lower()
    pinned = [str(item).strip() for item in (pinned_skill_ids or []) if str(item).strip()]
    by_id = {str(item.get("skill_id")): item for item in items}
    picked: List[Dict[str, Any]] = []
    for skill_id in pinned:
        item = by_id.get(skill_id)
        if item is not None and item not in picked:
            picked.append(item)
    if vis != "strict":
        tags = {
            str(tag).strip().lower()
            for tag in (allowed_tags or [])
            if str(tag).strip()
        }
        scored: List[tuple[float, Dict[str, Any]]] = []
        for item in items:
            if item in picked:
                continue
            if vis == "scoped" and (
                not tags
                or not (
                    tags
                    & {str(tag).lower() for tag in (item.get("pack_tags") or [])}
                )
            ):
                continue
            document = " ".join(
                [
                    str(item.get("name") or ""),
                    str(item.get("description") or ""),
                    " ".join(str(tag) for tag in (item.get("pack_tags") or [])),
                ]
            )
            score = _lexical_relevance(goal_prompt, document)
            if score >= 0.12:
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        for _score, item in scored:
            if len(picked) >= 3:
                break
            picked.append(item)
    selected = picked[:3]
    if not selected:
        return "", 0, []
    lines = [
        "【外部技能目录（L0 卡片；需要正文时用 skill_load 懒加载，"
        "不要把卡片描述当完整步骤）】"
    ]
    for item in selected:
        description = str(item.get("description") or "").strip()[:140]
        line = f"- {item.get('skill_id')} | {item.get('name')}"
        if description:
            line += f" — {description}"
        lines.append(line)
    block = _fit_to_tokens("\n".join(lines), max_tokens, count)
    return block, count(block), [str(item.get("skill_id")) for item in selected]


async def _load_recent_work_history(
    backend: MemoryBackend,
    goal_prompt: str,
    *,
    current_turn_id: str,
    max_tokens: int,
    count: TokenCounter,
) -> tuple[str, int]:
    records: List[WorkHistoryRecord] = await backend.list_work_history(limit=20)
    scored: List[Tuple[float, WorkHistoryRecord]] = []
    for record in records:
        if record.turn_id == current_turn_id:
            continue
        if record.status not in ("completed", "partial"):
            continue
        score = _lexical_relevance(
            goal_prompt, f"{record.goal} {record.result_summary}"
        )
        if score >= 0.15:
            scored.append((score, record))
    scored.sort(key=lambda item: item[0], reverse=True)
    lines: List[str] = []
    for _score, record in scored[:2]:
        goal = " ".join(str(record.goal or "").split())[:60]
        summary = " ".join(str(record.result_summary or "").split())[:120]
        date_tag = (
            f"[{time.strftime('%Y-%m-%d', time.localtime(record.created_at))}] "
            if float(getattr(record, "created_at", 0.0) or 0.0) >= 1_000_000_000
            else ""
        )
        lines.append(f"- {date_tag}过去任务《{goal}》：{summary}")
    if not lines:
        return "", 0
    block = _fit_to_tokens(
        "【近期同类任务】\n" + "\n".join(lines), max_tokens, count
    )
    return block, count(block)


async def _load_wiki_navigation(
    wiki_store: Any,
    goal_prompt: str,
    *,
    max_tokens: int,
    count: TokenCounter,
    decision_router: Any = None,
    min_noul: float = 0.70,
    decision_usages: Optional[List[LLMUsage]] = None,
) -> tuple[str, int, List[str]]:
    if wiki_store is None:
        return "", 0, []
    try:
        pages = await wiki_store.list_pages(kind="topic", limit=15)
    except Exception:
        return "", 0, []
    pages = [page for page in pages if not page.get("private")]
    if not pages:
        return "", 0, []
    selected: List[Dict[str, Any]] = []
    if decision_router is not None and getattr(decision_router, "available", False):
        try:
            questions = {
                f"w{index}": {
                    "type": "noul",
                    "question": (
                        "Is this wiki topic genuinely useful for the current "
                        "task goal?"
                    ),
                }
                for index in range(len(pages))
            }
            answers, usage, backend = await decision_router.decide(
                state={
                    "goal": goal_prompt[:800],
                    "topics": [
                        {
                            "path": page["path"],
                            "title": page["title"],
                            "summary": page["summary"],
                        }
                        for page in pages
                    ],
                },
                questions=questions,
                timeout_sec=1.5,
            )
            if decision_usages is not None and _has_usage(usage):
                decision_usages.append(usage)
            if backend != "fast_utility" and answers:
                scored = []
                for index, page in enumerate(pages):
                    answer = answers.get(f"w{index}")
                    noul = (
                        float(answer.noul)
                        if answer is not None and answer.noul is not None
                        else 0.0
                    )
                    if noul >= min_noul:
                        scored.append((noul, page))
                scored.sort(key=lambda row: row[0], reverse=True)
                selected = [page for _noul, page in scored[:2]]
        except Exception:
            selected = []
    if not selected:
        scored = [
            (
                _lexical_relevance(
                    goal_prompt, f"{page['title']} {page['summary']}"
                ),
                page,
            )
            for page in pages
        ]
        scored = [row for row in scored if row[0] >= 0.12]
        scored.sort(key=lambda row: row[0], reverse=True)
        selected = [page for _score, page in scored[:2]]
    if not selected:
        return "", 0, []
    lines = [
        "【Wiki 知识导航（需要细节时用 wiki_read 懒加载，不要凭空补全）】"
    ]
    for page in selected:
        line = f"- [[{page['path']}]] {page['title']}"
        if page.get("summary"):
            line += f" — {str(page['summary'])[:160]}"
        try:
            detail = await wiki_store.read_page(page["path"])
            neighbor_paths = [
                item.get("path", "")
                for group in (detail.get("neighbors") or {}).values()
                for item in group[:2]
                if item.get("path")
            ][:3]
            if neighbor_paths:
                line += f"；关联：{', '.join(neighbor_paths)}"
        except Exception:
            pass
        lines.append(line)
    block = _fit_to_tokens("\n".join(lines), max_tokens, count)
    return block, count(block), [page["path"] for page in selected]


async def build_worker_context(
    *,
    goal_prompt: str,
    backend: MemoryBackend,
    memory_retriever: Optional[MemoryRetriever] = None,
    skill_manager: Optional[SkillManager] = None,
    context_builder: Any = None,
    current_turn_id: str = "",
    max_tokens: int = WORKER_CONTEXT_TOTAL_TOKENS,
    allowed_packs: Optional[Sequence[str]] = None,
    recall_min_score: float = 0.0,
    decision_router: Any = None,
    recall_min_noul: float = 0.65,
    wiki_store: Any = None,
    wiki_min_noul: float = 0.70,
    external_skill_store: Any = None,
    skill_visibility: str = "inherit",
    allowed_skill_tags: Optional[Sequence[str]] = None,
    pinned_skill_ids: Optional[Sequence[str]] = None,
    selected_skill_ids: Optional[Sequence[str]] = None,
    client_skill_catalog: Any = None,
) -> WorkerContextBundle:
    """Recall four cheap context blocks for a background Worker.

    The call is best-effort: every block has its own timeout/fallback, so a
    slow embedding provider or damaged FTS index can never block the task.
    """
    query = (goal_prompt or "").strip()
    if not query:
        return WorkerContextBundle()

    policy = decide_retrieval_policy(
        query,
        allowed_packs=allowed_packs,
        has_pinned_skills=bool(pinned_skill_ids),
    )
    meter = getattr(context_builder, "meter", None)
    count: TokenCounter = meter.count if meter is not None else estimate_tokens
    decision_usages: List[LLMUsage] = []
    external_store_for_context = external_skill_store
    if external_skill_store is not None and allowed_packs is not None:
        if not (
            {"external_skills", "knowledge_wiki"}
            & {str(pack) for pack in allowed_packs}
        ):
            external_store_for_context = None

    async def _empty_pair() -> tuple[str, int]:
        return "", 0

    async def _empty_triple() -> tuple[str, int, List[str]]:
        return "", 0, []

    l1_result, memory_result, skills_result, history_result, wiki_result, external_result = await asyncio.gather(
        _safe_load(
            _load_l1_profile(backend, max_tokens=_L1_TOKENS, count=count),
            label="l1_profile",
            fallback=("", 0),
        )
        if policy.include_l1_profile
        else _empty_pair(),
        _safe_load(
            _load_recalled_memories(
                memory_retriever,
                query,
                max_tokens=_RECALL_TOKENS,
                count=count,
                min_score=recall_min_score,
                decision_router=decision_router,
                recall_min_noul=recall_min_noul,
                decision_usages=decision_usages,
            ),
            label="recalled_memories",
            fallback=("", 0),
        )
        if policy.recall_memories
        else _empty_pair(),
        _safe_load(
            _load_skills(
                skill_manager,
                query,
                max_tokens=_SKILLS_TOKENS,
                count=count,
                allowed_packs=allowed_packs,
                visibility=skill_visibility,
                allowed_tags=allowed_skill_tags,
                pinned_skill_ids=pinned_skill_ids,
            ),
            label="skills",
            fallback=("", 0, []),
        )
        if policy.recall_skills and not selected_skill_ids
        else _empty_triple(),
        _safe_load(
            _load_recent_work_history(
                backend,
                query,
                current_turn_id=current_turn_id,
                max_tokens=_HISTORY_TOKENS,
                count=count,
            ),
            label="work_history",
            fallback=("", 0),
        )
        if policy.recall_work_history
        else _empty_pair(),
        _safe_load(
            _load_wiki_navigation(
                wiki_store,
                query,
                max_tokens=400,
                count=count,
                decision_router=decision_router,
                min_noul=wiki_min_noul,
                decision_usages=decision_usages,
            ),
            label="wiki_navigation",
            fallback=("", 0, []),
        )
        if policy.recall_wiki
        else _empty_triple(),
        _safe_load(
            _load_external_skill_cards(
                external_store_for_context,
                query,
                max_tokens=320,
                count=count,
                visibility=skill_visibility,
                allowed_tags=allowed_skill_tags,
                pinned_skill_ids=pinned_skill_ids,
            ),
            label="external_skill_cards",
            fallback=("", 0, []),
        )
        if policy.recall_external_skills and not selected_skill_ids
        else _empty_triple(),
    )

    l1_block, l1_tokens = l1_result
    memory_block, memory_tokens = memory_result
    skills_block, skills_tokens, skill_ids = skills_result
    history_block, history_tokens = history_result
    wiki_block, wiki_tokens, wiki_paths = wiki_result
    external_block, external_tokens, external_skill_ids = external_result

    explicit_result = None
    if selected_skill_ids:
        # Explicit IDs suppress automatic skill recall. Profile pins are
        # merged without mutating the Profile; the runner clears both for lean.
        from brain.skills.explicit import resolve_explicit_skills

        explicit_cap = max(
            0,
            min(
                _SKILLS_TOKENS + 320,
                max_tokens - count(_CONTEXT_HEADER) - count("\n\n"),
            ),
        )
        explicit_result = await resolve_explicit_skills(
            [*selected_skill_ids, *(pinned_skill_ids or [])],
            backend=backend,
            external_skill_store=external_skill_store,
            client_skill_catalog=client_skill_catalog,
            max_tokens=explicit_cap,
        )
        skills_result = ("", 0, [])
        external_result = ("", 0, [])
        skills_block, skills_tokens, skill_ids = skills_result
        external_block, external_tokens, external_skill_ids = external_result

    local_candidate_block = ""
    local_candidate_tokens = 0
    packs_set = {str(p).strip() for p in (allowed_packs or []) if str(p).strip()}
    if (
        client_skill_catalog is not None
        and skill_visibility != "none"
        and (not packs_set or bool(packs_set & {"knowledge_wiki", "external_skills"}))
    ):
        from brain.skills.candidates import select_dynamic_skill_candidates

        already_ids = [
            *(explicit_result.injected_local_ids if explicit_result else []),
            *(explicit_result.injected_external_ids if explicit_result else []),
            *(explicit_result.injected_client_ids if explicit_result else []),
            *skill_ids,
            *external_skill_ids,
        ]
        cand_res = select_dynamic_skill_candidates(
            user_text=query,
            catalog=client_skill_catalog,
            surface_kind="worker",
            already_injected_ids=already_ids,
            max_tokens=min(360, max(120, max_tokens // 6)),
        )
        local_candidate_block = cand_res.prompt_section
        local_candidate_tokens = cand_res.estimated_tokens

    sections = [
        block
        for block in (
            *(([explicit_result.text] if explicit_result is not None and explicit_result.text else [])),
            l1_block,
            memory_block,
            skills_block,
            history_block,
            wiki_block,
            external_block,
            local_candidate_block,
        )
        if block
    ]
    if not sections:
        return WorkerContextBundle(
            injected_skill_ids=(explicit_result.injected_local_ids if explicit_result else []),
            injected_external_skill_ids=(explicit_result.injected_external_ids if explicit_result else []),
            injected_client_skill_ids=(explicit_result.injected_client_ids if explicit_result else []),
            section_tokens={
                "l1_profile": l1_tokens,
                "recalled_memories": memory_tokens,
                "skills": skills_tokens,
                "work_history": history_tokens,
                "wiki_navigation": wiki_tokens,
                "external_skills": external_tokens,
            },
            decision_usages=decision_usages,
            retrieval_mode=policy.mode,
        )

    body = "\n\n".join(sections)
    fitted = _fit_to_tokens(f"{_CONTEXT_HEADER}\n\n{body}", max_tokens, count)
    return WorkerContextBundle(
        text=fitted,
        injected_skill_ids=(explicit_result.injected_local_ids if explicit_result else skill_ids),
        injected_external_skill_ids=(explicit_result.injected_external_ids if explicit_result else external_skill_ids),
        injected_client_skill_ids=(explicit_result.injected_client_ids if explicit_result else []),
        injected_wiki_paths=wiki_paths,
        section_tokens={
            "l1_profile": l1_tokens,
            "recalled_memories": memory_tokens,
            "skills": skills_tokens,
            "work_history": history_tokens,
            "wiki_navigation": wiki_tokens,
            "external_skills": external_tokens,
        },
        decision_usages=decision_usages,
        retrieval_mode=policy.mode,
    )
