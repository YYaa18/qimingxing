from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.config import AppConfig
from brain.llm_router import LLMCompletionResult, LLMUsage
from brain.maintenance.wiki_cleanup import apply_cleanup_plan, build_cleanup_plan
from brain.memory import create_memory_backend
from brain.platform.paths import get_default_wiki_dir
from brain.wiki.organizer import WikiEvent, WikiOrganizerService, _extract_urls, _merge_ai_section, _slugify
from brain.wiki.store import WikiStore


class _Router:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def complete_with_tools(self, messages, tools, *, profile_name=None, on_text_delta=None, thinking_effort=None):
        return LLMCompletionResult(
            content=json.dumps(self.payload, ensure_ascii=False),
            finish_reason="stop",
            usage=LLMUsage(
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
                estimated_cost_cny=0.001,
                model="mock-wiki",
                profile="fast_utility",
                provider="mock",
            ),
        )


def _config(tmp_path: Path) -> AppConfig:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.extraction.enabled = False
    cfg.wiki.root_dir = str(tmp_path / "wiki")
    cfg.wiki.enabled = True
    cfg.wiki.auto_compile_enabled = True
    return cfg


@pytest.mark.asyncio
async def test_wiki_outbox_is_idempotent_and_recovers_processing(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    try:
        assert await backend.enqueue_wiki_organize_event(
            event_key="turn:t1", kind="turn", ref_id="t1", session_id="s1"
        )
        assert not await backend.enqueue_wiki_organize_event(
            event_key="turn:t1", kind="turn", ref_id="t1", session_id="s1"
        )
        batch = await backend.claim_wiki_organize_batch()
        assert [row["event_key"] for row in batch] == ["turn:t1"]
        assert await backend.recover_wiki_organize_events() == 1
        status = await backend.wiki_organize_status()
        assert status["pending"] == 1
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_organizer_writes_ai_diary_topic_and_usage(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    store = WikiStore(cfg.wiki, backend)
    payload = {
        "diary": {
            "date": "2026-12-07",
            "markdown": "# 2026-12-07 日记\n\n- 完成发票差异核对。",
            "event_ids": ["worker:bg_1"],
        },
        "topics": [
            {
                "action": "create",
                "title": "发票对账流程",
                "summary": "两份 CSV 的金额差异核对与 Excel 交付。",
                "tags": ["财务", "对账"],
                "markdown": "## 关键结论\n\n先核对源文件，再生成差异表。",
                "source_urls": [],
                "event_ids": ["worker:bg_1"],
            }
        ],
    }
    service = WikiOrganizerService(
        backend=backend,
        llm_router=_Router(payload),
        wiki_store=store,
        config=cfg,
    )
    try:
        await service._organize_date(
            "2026-12-07",
            [
                WikiEvent(
                    event_key="worker:bg_1",
                    kind="worker",
                    ref_id="bg_1",
                    session_id="s1",
                    occurred_at=0,
                    title="发票对账",
                    content="对比 invoices_a.csv 与 invoices_b.csv，输出 reconciliation.xlsx。",
                )
            ],
        )
        diary = await store.read_page("Journal/2026/2026-12-07.md")
        topic = await store.read_page("topics/发票对账流程.md")
        assert "完成发票差异核对" in diary["markdown"]
        assert "先核对源文件" in topic["markdown"]
        assert topic["frontmatter"]["managed_by"] == "ai"
        usages = await backend.list_usage_records(limit=5)
        assert usages[0].slot == "wiki_organize"
        assert usages[0].prompt_tokens + usages[0].completion_tokens == 150
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_organizer_merge_preserves_human_notes(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    store = WikiStore(cfg.wiki, backend)
    await store.write_page(
        "topics/existing.md",
        "# 现有主题\n\n人工内容。\n\n<!-- human-notes -->\n人工补充：周五前完成。",
        frontmatter={"title": "现有主题", "tags": ["manual"]},
    )
    payload = {
        "diary": None,
        "topics": [
            {
                "action": "merge",
                "target_path": "topics/existing.md",
                "title": "现有主题",
                "summary": "更新",
                "tags": ["ai"],
                "markdown": "AI 更新内容。",
                "source_urls": [],
                "event_ids": ["turn:t1"],
            }
        ],
    }
    service = WikiOrganizerService(
        backend=backend,
        llm_router=_Router(payload),
        wiki_store=store,
        config=cfg,
    )
    try:
        await service._organize_date(
            "2026-12-07",
            [
                WikiEvent(
                    event_key="turn:t1",
                    kind="turn",
                    ref_id="t1",
                    session_id="s1",
                    occurred_at=0,
                    title="更新主题",
                    content="补充现有主题的新知识。",
                )
            ],
        )
        page = await store.read_page("topics/existing.md")
        assert "人工内容" in page["markdown"]
        assert "周五前完成" in page["markdown"]
        assert "AI 更新内容" in page["markdown"]
        assert "<!-- ai-start -->" in page["markdown"]
    finally:
        await backend.close()


def test_ai_section_merge_is_idempotent() -> None:
    existing = "# 日记\n\n旧内容\n\n<!-- human-notes -->\n人工备注"
    once = _merge_ai_section(existing, "AI 内容")
    twice = _merge_ai_section(once, "AI 内容")
    assert once == twice
    assert twice.count("<!-- ai-start -->") == 1
    assert "人工备注" in twice


def test_ai_section_merge_repairs_nested_markers_and_strips_model_markers() -> None:
    existing = "<!-- ai-start -->\n旧 AI\n<!-- ai-start -->\n嵌套\n<!-- ai-end -->\n<!-- ai-end -->"
    merged = _merge_ai_section(existing, "<!-- ai-start -->\n新 AI\n<!-- ai-end -->")
    assert merged.count("<!-- ai-start -->") == 1
    assert merged.count("<!-- ai-end -->") == 1
    assert "新 AI" in merged
    assert "嵌套" not in merged


def test_unicode_slug_keeps_chinese_title() -> None:
    assert _slugify("发票对账流程") == "发票对账流程"


def test_extract_urls_is_bounded_and_deduplicated() -> None:
    assert _extract_urls("见 https://a.example 和 https://a.example") == ("https://a.example",)


@pytest.mark.asyncio
async def test_organizer_rejects_unapproved_merge_path(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    store = WikiStore(cfg.wiki, backend)
    service = WikiOrganizerService(
        backend=backend,
        llm_router=_Router({}),
        wiki_store=store,
        config=cfg,
    )
    event = WikiEvent(
        event_key="turn:t1",
        kind="turn",
        ref_id="t1",
        session_id="s1",
        occurred_at=0,
        title="测试",
        content="尝试写入未授权路径。",
    )
    try:
        with pytest.raises(ValueError, match="not an allowed candidate"):
            await service._apply_result(
                "2026-12-07",
                {
                    "diary": None,
                    "topics": [
                        {
                            "action": "merge",
                            "target_path": "../../etc/passwd",
                            "title": "恶意",
                            "summary": "",
                            "tags": [],
                            "markdown": "bad",
                            "source_urls": [],
                            "event_ids": ["turn:t1"],
                        }
                    ],
                },
                [event],
                allowed_event_ids={"turn:t1"},
                allowed_urls=set(),
                candidate_paths=set(),
                diary=None,
            )
    finally:
        await backend.close()


def test_cleanup_plan_apply_backs_up_and_preserves_real_content(tmp_path: Path) -> None:
    root = tmp_path / "wiki"
    journal = root / "Journal" / "2026" / "2026-12-07.md"
    topic = root / "topics" / "topic-test.md"
    real = root / "topics" / "real.md"
    journal.parent.mkdir(parents=True)
    topic.parent.mkdir(parents=True)
    journal.write_text("# 日记\n\n- 《审批后台测试》：测试内容\n\n- 《真实工作》：完成发票核对\n", encoding="utf-8")
    topic.write_text("---\ntitle: 测试\nprivate: true\n---\n\npytest-of-yangyang/picked.md\n", encoding="utf-8")
    real.write_text("# 真实主题\n\n保留。\n", encoding="utf-8")

    manifest = build_cleanup_plan(root)
    assert len(manifest["entries"]) == 2
    result = apply_cleanup_plan(root, manifest, manifest["manifest_sha256"])
    assert Path(result["backup_path"]).is_dir()
    assert not topic.exists()
    assert (root / ".trash" / Path(result["trash_path"]).name / "topics" / "topic-test.md").is_file()
    text = journal.read_text(encoding="utf-8")
    assert "审批后台测试" not in text
    assert "完成发票核对" in text
    assert real.read_text(encoding="utf-8").startswith("# 真实主题")


def test_default_wiki_dir_honors_test_override(monkeypatch, tmp_path: Path) -> None:
    target = str(tmp_path / "isolated-wiki")
    monkeypatch.setenv("QIMINGXING_WIKI_ROOT", target)
    assert get_default_wiki_dir(platform="darwin") == target
