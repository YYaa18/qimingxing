from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ProfileConfig, WikiConfig
from brain.context_gate import decide_retrieval_policy
from brain.hub.core import Hub
from brain.llm_router import LLMRouter, LLMUsage
from brain.memory import create_memory_backend
from brain.memory.models import (
    MemoryFact,
    MemorySkill,
    RetrievedMemory,
    WorkHistoryRecord,
    new_work_id,
)
from brain.worker_context import build_worker_context
from brain.wiki.store import WikiStore


def test_decide_retrieval_policy_routes_all_tiers() -> None:
    p_weather = decide_retrieval_policy("查一下今天北京的雪什么时候会停")
    assert p_weather.mode == "skip_realtime"
    assert p_weather.skip_all_history is True
    assert p_weather.include_l1_profile is True

    p_stock = decide_retrieval_policy("苹果今天股价多少")
    assert p_stock.mode == "skip_realtime"
    assert p_stock.skip_all_history is True

    p_rewrite = decide_retrieval_policy("帮我改短一点", turn_mode="rewrite")
    assert p_rewrite.mode == "skip_self_contained"
    assert p_rewrite.skip_all_history is True

    p_translate = decide_retrieval_policy("帮我把这段翻译成英文：Hello")
    assert p_translate.mode == "skip_self_contained"
    assert p_translate.skip_all_history is True

    # Explicit back-reference overrides realtime keywords so user can still inspect past queries.
    p_explicit = decide_retrieval_policy("把上次查北京下雪的那条记录找出来")
    assert p_explicit.mode == "explicit_history"
    assert p_explicit.recall_memories is True
    assert p_explicit.recall_work_history is True
    assert p_explicit.recall_wiki is True

    p_workspace = decide_retrieval_policy(
        "核对今天发票并生成报表",
        allowed_packs=["doc_office"],
    )
    assert p_workspace.mode == "workspace_task"
    assert p_workspace.recall_memories is True
    assert p_workspace.recall_skills is True

    # Pull-First default: memories, work_history, and wiki are NOT pushed into context.
    p_default = decide_retrieval_policy("解释一下 KV Cache 的原理")
    assert p_default.mode == "default"
    assert p_default.recall_memories is False
    assert p_default.recall_work_history is False
    assert p_default.recall_wiki is False
    assert p_default.include_l1_profile is True


class _SpyRetriever:
    def __init__(self, items: List[RetrievedMemory]) -> None:
        self.items = items
        self.calls: List[str] = []

    async def search(self, query: str, *, top_k: int = 5, min_score: float = 0.0, exclude_fact_ids=None):
        self.calls.append(query)
        return self.items[:top_k], 1.0


class _SpySkillManager:
    def __init__(self, skills: List[MemorySkill]) -> None:
        self.skills = skills
        self.calls: List[str] = []

    async def recall_skills(self, query: str, *, limit=None, allowed_packs=None):
        self.calls.append(query)
        return self.skills[: (limit or 2)]

    def schedule_learn_from_trace(self, **kwargs) -> None:
        return None


@pytest.mark.asyncio
async def test_worker_context_skips_stale_history_for_realtime_query(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "gate_worker.db")
    cfg.wiki = WikiConfig(root_dir=str(tmp_path / "wiki"))
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    try:
        await backend.add_fact(
            MemoryFact(
                fact_id="f_pref",
                category="preference",
                content="回答尽量简洁直接",
                importance=0.95,
            )
        )
        await backend.add_work_history(
            WorkHistoryRecord(
                work_id=new_work_id(),
                session_id="s1",
                turn_id="old_snow_task",
                goal="查一下北京下雪什么时候停",
                result_summary="12月3日降雪预计明天白天停止",
                status="completed",
            )
        )
        wiki = WikiStore(cfg.wiki, backend, root_dir=cfg.wiki.root_dir)
        await wiki.write_page(
            "topics/beijing-snow.md",
            "# 北京降雪\n\n12月3日北京大雪。\n",
            frontmatter={"title": "北京降雪", "summary": "12月3日北京下雪记录"},
        )
        retriever = _SpyRetriever(
            [
                RetrievedMemory(
                    item_id="m_stale",
                    item_type="episode",
                    content="12月3日北京下雪，预计12月4日停。",
                    category="work_log",
                    importance=0.8,
                    score=0.95,
                    updated_at=1764720000.0,
                )
            ]
        )
        skill_manager = _SpySkillManager(
            [
                MemorySkill(
                    skill_id="s_snow",
                    name="查雪情",
                    trigger_intent="北京下雪",
                )
            ]
        )

        # Realtime query: must skip memories, past tasks, wiki, and skills; keep only L1 preference.
        bundle = await build_worker_context(
            goal_prompt="查一下今天北京的雪什么时候会停",
            backend=backend,
            memory_retriever=retriever,
            skill_manager=skill_manager,
            wiki_store=wiki,
            current_turn_id="cur_task",
        )
        assert bundle.retrieval_mode == "skip_realtime"
        assert retriever.calls == []
        assert skill_manager.calls == []
        assert "回答尽量简洁直接" in bundle.text
        assert "12月3日" not in bundle.text
        assert bundle.injected_wiki_paths == []
        assert bundle.injected_skill_ids == []

        # Explicit back-reference: must allow recalling past records.
        hist_bundle = await build_worker_context(
            goal_prompt="帮我把上次查北京下雪的历史记录找出来",
            backend=backend,
            memory_retriever=retriever,
            skill_manager=skill_manager,
            wiki_store=wiki,
            current_turn_id="cur_task_2",
        )
        assert hist_bundle.retrieval_mode == "explicit_history"
        assert len(retriever.calls) == 1
        assert "12月3日" in hist_bundle.text
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_foreground_turn_skips_memory_and_skill_recall_on_realtime_query(
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    cfg.tools.enabled = False
    cfg.memory.sqlite_path = str(tmp_path / "gate_fg.db")
    cfg.profiles["mock_local"] = ProfileConfig(
        name="mock_local",
        label="Mock",
        provider="mock",
        model="qimingxing-mock-v1",
    )
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    class _CaptureRouter(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.captured_messages: List[Dict[str, Any]] = []

        async def stream_chat(self, messages, *, profile_name=None, **kwargs):
            self.captured_messages = list(messages)
            self.last_usage = LLMUsage(prompt_tokens=50, completion_tokens=10, total_tokens=60)
            yield "[EMOTION:neutral] 今天北京无降雪。"

    class _DummyWS:
        async def send_text(self, text: str) -> None:
            json.loads(text)

    retriever = _SpyRetriever(
        [
            RetrievedMemory(
                item_id="m_old",
                item_type="episode",
                content="11月25日北京大雪，明天白天停。",
                category="work_log",
                importance=0.8,
                score=0.95,
                updated_at=1764028800.0,
            )
        ]
    )
    skills = _SpySkillManager(
        [MemorySkill(skill_id="sk_1", name="旧雪情查询", trigger_intent="北京下雪")]
    )
    router = _CaptureRouter(cfg)
    hub = Hub(
        llm_router=router,
        config=cfg,
        memory_backend=backend,
        memory_retriever=retriever,
        skill_manager=skills,
    )
    conn = hub.register(_DummyWS())
    conn.role = "body"
    try:
        await hub._run_turn(conn, "turn_rt_1", "查一下今天北京的雪什么时候会停", force_screen=False)
        assert retriever.calls == []
        assert skills.calls == []
        full_prompt = "\n".join(str(m.get("content") or "") for m in router.captured_messages)
        assert "11月25日" not in full_prompt
        assert "【当前本地时间】" in full_prompt
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_memory_search_tool_pulls_dated_memories_and_work_history(
    tmp_path: Path,
) -> None:
    from brain.tools.base import ToolExecutionContext
    from brain.tools.history_tool import MemorySearchTool

    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "pull_tool.db")
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    try:
        await backend.add_work_history(
            WorkHistoryRecord(
                work_id=new_work_id(),
                session_id="s1",
                turn_id="t_old",
                goal="整理启明星架构文档",
                result_summary="已同步 architecture.md 与 worker_stages 说明",
                status="completed",
                created_at=1764720000.0,
            )
        )
        retriever = _SpyRetriever(
            [
                RetrievedMemory(
                    item_id="m_arch",
                    item_type="fact",
                    content="启明星桌面壳使用 SwiftUI 编写",
                    category="project",
                    importance=0.9,
                    score=0.92,
                    updated_at=1764720000.0,
                )
            ]
        )
        tool = MemorySearchTool()
        ctx = ToolExecutionContext(
            turn_id="t_pull",
            session_id="s1",
            config=cfg,
            memory_backend=backend,
            memory_retriever=retriever,
        )
        res = await tool.execute({"query": "启明星架构"}, ctx)
        assert res.ok is True
        assert "启明星桌面壳使用 SwiftUI 编写" in res.output
        assert "整理启明星架构文档" in res.output
        assert "[2025-" in res.output or "[2026-" in res.output
        assert "严禁覆盖当前日期" in res.output
    finally:
        await backend.close()
