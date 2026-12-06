from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

RetrievalMode = Literal[
    "skip_realtime",
    "skip_self_contained",
    "explicit_history",
    "workspace_task",
    "default",
]

# Explicit back-references to past conversations, tasks, or personal state.
_EXPLICIT_HISTORY_RE = re.compile(
    r"(上次|之前|刚才|刚刚|昨天|前天|前几天|上周|上个月|接着|继续|照旧|按老办法|"
    r"我说过|我提过|我之前|我上次|我昨天|我的项目|我的文档|我的表格|我的文件|我的习惯|我的偏好|"
    r"记不记得|还记得|历史记录|以前|之前聊|之前做|过去任务|查一下我|帮我找之前)"
)

# Real-time external world state queries where historical memories/tasks/wiki
# are stale by definition and cause date/fact poisoning.
_REALTIME_EXTERNAL_RE = re.compile(
    r"(天气|下雨|下雪|降雪|降雨|气温|温度|空气质量|雾霾|aqi|pm2\.5|台风|寒潮|预警|穿什么|带伞|"
    r"股价|股票|大盘|上证|纳斯达克|标普|汇率|美元兑|人民币兑|金价|油价|比特币|以太坊|btc|eth|"
    r"航班|列车|高铁|火车票|路况|堵车|限行|"
    r"热搜|头条|最新消息|今天的新闻|今日新闻|比分|赛果|几点开赛|什么时候停|什么时候会停|几点停|什么时候结束|什么时候会结束|何时停|何时结束)"
)

# Self-contained pure text transformation / translation requests.
_SELF_CONTAINED_RE = re.compile(
    r"^(?:请|帮我)?(?:把下面|将下面|把这段|将这段)?(?:内容|文字|句子|段落)?(?:翻译成|译成|润色|改写|纠错|校对|精简|缩写|扩写)"
)

_WORKSPACE_PACKS = frozenset(
    {"doc_office", "dev_ops", "macos_office", "knowledge_wiki", "media_studio"}
)


@dataclass(frozen=True)
class RetrievalPolicy:
    """Deterministic pre-LLM retrieval gate for foreground turns and background Workers."""

    mode: RetrievalMode
    recall_memories: bool
    recall_skills: bool
    recall_work_history: bool
    recall_wiki: bool
    recall_external_skills: bool
    include_l1_profile: bool = True
    reason: str = ""

    @property
    def skip_all_history(self) -> bool:
        return not (
            self.recall_memories
            or self.recall_skills
            or self.recall_work_history
            or self.recall_wiki
            or self.recall_external_skills
        )


def decide_retrieval_policy(
    text: str,
    *,
    turn_mode: str = "default",
    has_context_refs: bool = False,
    has_attachments: bool = False,
    active_surfaces: Sequence[str] = (),
    allowed_packs: Optional[Sequence[str]] = None,
    has_pinned_skills: bool = False,
) -> RetrievalPolicy:
    """Decide which historical/memory retrieval channels should run for a query.

    Order of precedence:
    1. Non-default inline text modes (rewrite/explain/summarize/insert) -> skip history.
    2. Explicit history/personal back-reference -> enable full recall.
    3. Mounted workspace refs/attachments/surfaces or local workspace packs -> workspace_task.
    4. Real-time external fact queries (weather/markets/news/flights) -> skip all history
       (prevents stale-date context poisoning; keeps only stable L1 preferences).
    5. Self-contained one-shot text/translation commands -> skip all history.
    6. Otherwise -> default (keeps existing recall behavior).
    """
    clean = " ".join(str(text or "").split()).strip()
    mode_norm = (turn_mode or "default").strip().lower()

    if mode_norm in ("rewrite", "explain", "summarize", "insert"):
        return RetrievalPolicy(
            mode="skip_self_contained",
            recall_memories=False,
            recall_skills=False,
            recall_work_history=False,
            recall_wiki=False,
            recall_external_skills=False,
            include_l1_profile=True,
            reason=f"inline_turn_mode:{mode_norm}",
        )

    if clean and _EXPLICIT_HISTORY_RE.search(clean):
        return RetrievalPolicy(
            mode="explicit_history",
            recall_memories=True,
            recall_skills=True,
            recall_work_history=True,
            recall_wiki=True,
            recall_external_skills=True,
            include_l1_profile=True,
            reason="explicit_history_reference",
        )

    pack_set = {str(p).strip() for p in (allowed_packs or ()) if str(p).strip()}
    if (
        has_context_refs
        or has_attachments
        or bool(active_surfaces)
        or has_pinned_skills
        or bool(pack_set & _WORKSPACE_PACKS)
    ):
        return RetrievalPolicy(
            mode="workspace_task",
            recall_memories=True,
            recall_skills=True,
            recall_work_history=True,
            recall_wiki=True,
            recall_external_skills=True,
            include_l1_profile=True,
            reason="workspace_or_local_task",
        )

    if clean and _REALTIME_EXTERNAL_RE.search(clean.lower()):
        return RetrievalPolicy(
            mode="skip_realtime",
            recall_memories=False,
            recall_skills=False,
            recall_work_history=False,
            recall_wiki=False,
            recall_external_skills=False,
            include_l1_profile=True,
            reason="realtime_external_query",
        )

    if clean and _SELF_CONTAINED_RE.search(clean):
        return RetrievalPolicy(
            mode="skip_self_contained",
            recall_memories=False,
            recall_skills=False,
            recall_work_history=False,
            recall_wiki=False,
            recall_external_skills=False,
            include_l1_profile=True,
            reason="self_contained_text_op",
        )

    # Pull-First default: do NOT push historical memories, past tasks, or wiki
    # into normal prompts. The model can pull them on demand via `memory_search`,
    # `work_history_inspect`, or `wiki_search` when personal history is needed.
    return RetrievalPolicy(
        mode="default",
        recall_memories=False,
        recall_skills=True,
        recall_work_history=False,
        recall_wiki=False,
        recall_external_skills=False,
        include_l1_profile=True,
        reason="pull_first_default",
    )
