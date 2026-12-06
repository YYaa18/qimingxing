from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.config_models import WikiConfig
from brain.decision_router import DecisionAnswer
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.worker_context import build_worker_context
from brain.wiki.store import WikiStore


class _FakeDecision:
    available = True

    def __init__(self, answers: Dict[str, DecisionAnswer], backend: str = "jev"):
        self.answers = answers
        self.backend = backend

    async def decide(self, *, state, questions, timeout_sec=None):
        return (
            self.answers,
            LLMUsage(prompt_tokens=10, total_tokens=10, slot="decision"),
            self.backend,
        )


class _SummaryRouter(LLMRouter):
    def __init__(self, config: AppConfig, summary: str) -> None:
        super().__init__(config)
        self.summary = summary

    async def complete_with_tools(
        self,
        messages,
        tools,
        *,
        profile_name=None,
        on_text_delta=None,
    ) -> LLMCompletionResult:
        usage = LLMUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20)
        if on_text_delta is not None:
            await on_text_delta(self.summary)
        return LLMCompletionResult(content=self.summary, usage=usage)


async def test_worker_context_injects_wiki_index_card_not_full_body(
    tmp_path: Path,
) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "mem.db")
    cfg.wiki = WikiConfig(root_dir=str(tmp_path / "wiki"))
    backend = SQLiteMemoryStore(tmp_path / "mem.db")
    await backend.initialize()
    store = WikiStore(cfg.wiki, backend, root_dir=cfg.wiki.root_dir)
    await store.write_page(
        "topics/invoice.md",
        "# 发票核对\n\n" + ("超长正文不应该出现在初始上下文。" * 200) + "\n",
        frontmatter={
            "title": "发票核对",
            "summary": "核对发票金额与差异的流程",
            "tags": ["finance"],
        },
    )
    fake = _FakeDecision(
        {"w0": DecisionAnswer(noul=0.93)}
    )
    bundle = await build_worker_context(
        goal_prompt="帮我核对本季度发票",
        backend=backend,
        decision_router=fake,
        wiki_store=store,
        wiki_min_noul=0.70,
        allowed_packs=["knowledge_wiki"],
    )
    assert bundle.injected_wiki_paths == ["topics/invoice.md"]
    assert "topics/invoice.md" in bundle.text
    assert "核对发票金额与差异的流程" in bundle.text
    assert "超长正文不应该出现在初始上下文" not in bundle.text
    await backend.close()


async def test_worker_auto_compiles_wiki_and_returns_topic_metadata(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="m"
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / "bg.db")
    cfg.wiki = WikiConfig(root_dir=str(tmp_path / "wiki"))
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    cfg.background_tasks.max_steps = 4
    backend = SQLiteMemoryStore(tmp_path / "bg.db")
    await backend.initialize()
    store = WikiStore(cfg.wiki, backend, root_dir=cfg.wiki.root_dir)
    summary = (
        "本轮完成了发票核对并生成了差异汇总。"
        "核对了全部发票号、金额与来源，确认差异项已记录，"
        "最终交付文件完整可读，关键数字均已复核。"
        "这是一段足够长的结论，用于触发保守的 Wiki 归档门槛。" * 3
    )
    router = _SummaryRouter(cfg, summary)
    statuses: List[Any] = []

    async def _on_status(payload):
        statuses.append(payload)

    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts",
        on_task_status=_on_status,
        wiki_store=store,
    )
    try:
        record = await runner.submit(
            title="发票核对",
            goal_prompt="核对本季度发票并输出差异汇总",
            source_session_id="s1",
        )
        for _ in range(80):
            current = await runner.get_task(record.task_id)
            if current is not None and current.status == "completed":
                break
            await asyncio.sleep(0.05)
        current = await runner.get_task(record.task_id)
        assert current is not None and current.status == "completed"
        topic_path = current.checkpoint.get("wiki_topic_path")
        assert topic_path and topic_path.startswith("topics/")
        page = await store.read_page(topic_path)
        assert "发票" in page["title"]
        assert any(
            payload.wiki_topic_path == topic_path for payload in statuses
        )
        topics = await store.list_pages(kind="topic")
        assert any(item["path"] == topic_path for item in topics)
    finally:
        await runner.shutdown()
        await backend.close()


class _WikiDecision:
    available = True

    async def decide(self, *, state, questions, timeout_sec=None):
        return (
            {
                "worth_archiving": DecisionAnswer(noul=0.95),
                "target_topic": DecisionAnswer(choice="invoice", confidence=0.9),
                "append_journal": DecisionAnswer(noul=0.9),
            },
            LLMUsage(prompt_tokens=10, total_tokens=10, slot="decision"),
            "jev",
        )


async def test_wiki_write_gate_uses_decision_target(tmp_path: Path) -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="m"
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / "gate.db")
    cfg.wiki = WikiConfig(root_dir=str(tmp_path / "wiki2"))
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    cfg.background_tasks.max_steps = 4
    backend = SQLiteMemoryStore(tmp_path / "gate.db")
    await backend.initialize()
    store = WikiStore(cfg.wiki, backend, root_dir=cfg.wiki.root_dir)
    await store.write_page(
        "topics/invoice.md",
        "# 发票核对\n\n旧内容\n",
        frontmatter={"title": "发票核对", "tags": ["finance"]},
    )
    summary = "差异核对完成，所有发票金额与来源均已确认。" * 10
    runner = BackgroundTaskRunner(
        backend,
        _SummaryRouter(cfg, summary),
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts2",
        wiki_store=store,
        decision_router=_WikiDecision(),
    )
    try:
        record = await runner.submit(
            title="发票核对",
            goal_prompt="核对发票差异",
            source_session_id="s1",
        )
        for _ in range(80):
            current = await runner.get_task(record.task_id)
            if current is not None and current.status == "completed":
                break
            await asyncio.sleep(0.05)
        current = await runner.get_task(record.task_id)
        assert current is not None
        assert current.checkpoint.get("wiki_topic_path") == "topics/invoice.md"
        page = await store.read_page("topics/invoice.md")
        assert "旧内容" in page["markdown"]
        assert "差异核对完成" in page["markdown"]
    finally:
        await runner.shutdown()
        await backend.close()
