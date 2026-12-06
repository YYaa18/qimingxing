from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.config import AppConfig, ProfileConfig
from brain.context_builder import estimate_tokens
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage
from brain.memory import create_memory_backend
from brain.memory.models import (
    MemoryFact,
    MemorySkill,
    RetrievedMemory,
    WorkHistoryRecord,
    new_work_id,
)
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.worker_context import build_worker_context


class _StubRetriever:
    def __init__(self, memories: List[RetrievedMemory]) -> None:
        self.memories = memories
        self.queries: List[str] = []

    async def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        min_score: float = 0.0,
    ):
        self.queries.append(query)
        return self.memories[:top_k], 1.0


class _StubSkillManager:
    def __init__(self, skills: List[MemorySkill]) -> None:
        self.skills = skills
        self.feedback: List[tuple[str, bool]] = []
        self.learn_calls: List[Dict[str, Any]] = []
        self.pitfall_calls: List[Dict[str, Any]] = []

    async def recall_skills(
        self,
        query: str,
        *,
        limit: Optional[int] = None,
        allowed_packs: Optional[List[str]] = None,
    ):
        return self.skills[: (limit or 2)]

    async def record_feedback(self, skill_id: str, *, success: bool) -> None:
        self.feedback.append((skill_id, success))

    def schedule_learn_from_trace(
        self,
        *,
        user_text: str,
        trace_steps: list,
        final_summary: str,
        pack_tags=None,
    ) -> None:
        self.learn_calls.append(
            {
                "user_text": user_text,
                "trace_steps": list(trace_steps),
                "final_summary": final_summary,
                "pack_tags": list(pack_tags or []),
            }
        )

    def schedule_learn_pitfall(
        self,
        *,
        user_text: str,
        trace_steps: list,
        final_summary: str,
        signal: str,
        pack_tags=None,
    ) -> None:
        self.pitfall_calls.append(
            {
                "user_text": user_text,
                "trace_steps": list(trace_steps),
                "final_summary": final_summary,
                "signal": signal,
                "pack_tags": list(pack_tags or []),
            }
        )


class _ContextRouter(LLMRouter):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
    ) -> LLMCompletionResult:
        self.messages.append([dict(m) for m in messages])
        return LLMCompletionResult(
            content="已完成发票核对。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )


async def test_worker_context_assembles_l1_memory_skills_and_history(
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "worker_ctx.db")
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    try:
        await backend.add_fact(
            MemoryFact(
                fact_id="f_pref",
                category="preference",
                content="用户偏好简洁直接的中文回答",
                importance=0.95,
            )
        )
        await backend.add_fact(
            MemoryFact(
                fact_id="f_chat",
                category="chitchat",
                content="用户养了一只叫团子的猫",
                importance=0.9,
            )
        )
        await backend.add_work_history(
            WorkHistoryRecord(
                work_id=new_work_id(),
                session_id="s1",
                turn_id="old_task",
                goal="整理上季度发票",
                result_summary="核对 12 张发票，合计 8,640 元",
                status="completed",
            )
        )

        retriever = _StubRetriever(
            [
                RetrievedMemory(
                    item_id="e1",
                    item_type="episode",
                    content="上次做过发票核对，先读表格再逐张匹配 PDF。",
                    category="work_log",
                    importance=0.8,
                    score=0.9,
                    updated_at=1.0,
                )
            ]
        )
        skill_manager = _StubSkillManager(
            [
                MemorySkill(
                    skill_id="skill_invoice",
                    name="发票核对流程",
                    trigger_intent="核对发票并生成汇总表",
                    steps_json='[{"action":"doc_inspect"},{"action":"doc_match_rename"}]',
                )
            ]
        )

        bundle = await build_worker_context(
            goal_prompt="核对本季度发票并生成汇总表",
            backend=backend,
            memory_retriever=retriever,
            skill_manager=skill_manager,
            current_turn_id="current_task",
            allowed_packs=["doc_office"],
        )

        assert "用户偏好简洁直接的中文回答" in bundle.text
        assert "用户养了一只叫团子的猫" not in bundle.text
        assert "上次做过发票核对" in bundle.text
        assert "发票核对流程" in bundle.text
        assert "核对 12 张发票" in bundle.text
        assert bundle.injected_skill_ids == ["skill_invoice"]
        assert estimate_tokens(bundle.text) <= 1800
    finally:
        await backend.close()


async def test_worker_context_isolates_failed_block(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "worker_ctx_fail.db")
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    try:
        await backend.add_fact(
            MemoryFact(
                fact_id="f_tech",
                category="tech_stack",
                content="主力技术栈是 Python 与 Swift",
                importance=0.9,
            )
        )

        class _BrokenRetriever:
            async def search(self, query: str, *, top_k: int = 5):
                raise RuntimeError("fts unavailable")

        bundle = await build_worker_context(
            goal_prompt="写一个 Python 脚本",
            backend=backend,
            memory_retriever=_BrokenRetriever(),  # type: ignore[arg-type]
        )
        assert "主力技术栈是 Python 与 Swift" in bundle.text
    finally:
        await backend.close()


async def test_background_worker_injects_context_and_feeds_skills_back(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="mock-v1"
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / "worker_feedback.db")
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    skill_manager = _StubSkillManager(
        [
            MemorySkill(
                skill_id="skill_reuse",
                name="发票核对流程",
                trigger_intent="核对发票",
            )
        ]
    )
    router = _ContextRouter(cfg)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts",
        memory_retriever=_StubRetriever([]),
        skill_manager=skill_manager,
    )
    try:
        record = await runner.submit(
            title="核对发票",
            goal_prompt="核对本季度发票并给出汇总",
            source_session_id="s1",
        )
        for _ in range(80):
            current = await runner.get_task(record.task_id)
            if current is not None and current.status == "completed":
                break
            await asyncio.sleep(0.05)

        current = await runner.get_task(record.task_id)
        assert current is not None and current.status == "completed"
        assert current.checkpoint.get("injected_skill_ids") == ["skill_reuse"]

        first_prompt = router.messages[0]
        assert [message["role"] for message in first_prompt] == [
            "system",
            "system",
            "user",
        ]
        assert "【后台任务上下文" in first_prompt[1]["content"]
        assert "发票核对流程" in first_prompt[1]["content"]
        assert skill_manager.feedback == [("skill_reuse", True)]
        assert len(skill_manager.learn_calls) == 1
        assert skill_manager.learn_calls[0]["user_text"] == "核对本季度发票并给出汇总"
    finally:
        await runner.shutdown()
        await backend.close()
