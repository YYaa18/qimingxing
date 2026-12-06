from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig, ContextBudgetConfig, ProfileConfig, WikiConfig
from brain.context_builder import ContextBuilder
from brain.context_store import ContextStore
from brain.hub.core import Hub
from brain.llm_router import LLMRouter, LLMUsage
from brain.memory.models import (
    MemoryCategory,
    MemoryFact,
    MemorySkill,
    MessageRecord,
    RetrievedMemory,
    SessionRecord,
    UsageLedgerRecord,
)
from brain.tools import build_default_tool_registry
from brain.tools.base import Tool, ToolResult
from brain.tools.executor import ToolLoopResult
from brain.tools.registry import ToolRegistry
from brain.wiki.inline_assist import (
    assemble_inline_assist_context,
    stream_inline_assist_events,
)
from brain.worker import (
    ROUTER_BUCKET_LIVE_DOC,
    ROUTER_BUCKET_LIVE_SHEET,
    ROUTER_BUCKET_QUICK,
    ROUTER_TOOL_NAMES,
    build_router_registry,
    select_router_bucket,
)


# ---------------------------------------------------------------------------
# 1. Static ordered Router tool buckets & deterministic routing
# ---------------------------------------------------------------------------


def test_router_bucket_selection_and_schema_reduction() -> None:
    cfg = AppConfig()
    full_registry = build_default_tool_registry(cfg)

    assert select_router_bucket("帮我解释一下 Python GIL 是什么") == "quick"
    assert select_router_bucket("帮我改一下这一段", active_surfaces=["live_doc"]) == "live_doc"
    assert select_router_bucket("统计一下金额", active_surfaces=["live_sheet"]) == "live_sheet"
    assert select_router_bucket("明天下午3点加个日历提醒") == "full"
    assert select_router_bucket("帮我画一张赛博朋克猫") == "full"
    assert select_router_bucket("帮我看看这个附件", attachments=["report.pdf"]) == "full"
    assert (
        select_router_bucket("对照一下", active_surfaces=["live_doc", "live_sheet"])
        == "full"
    )

    quick_reg = build_router_registry(full_registry, bucket="quick")
    doc_reg = build_router_registry(full_registry, bucket="live_doc")
    sheet_reg = build_router_registry(full_registry, bucket="live_sheet")
    full_router_reg = build_router_registry(full_registry, bucket="full")

    quick_names = {t.name for t in quick_reg.list_tools()}
    doc_names = {t.name for t in doc_reg.list_tools()}
    sheet_names = {t.name for t in sheet_reg.list_tools()}
    full_names = {t.name for t in full_router_reg.list_tools()}

    assert quick_names.issubset(ROUTER_BUCKET_QUICK)
    assert "doc_propose_diff" not in quick_names
    assert "sheet_propose_diff" not in quick_names
    assert "macos_calendar_create" not in quick_names
    assert "open_qimingxing_ui" in quick_names

    assert "doc_propose_diff" in doc_names
    assert "sheet_propose_diff" not in doc_names
    assert doc_names.issubset(ROUTER_BUCKET_LIVE_DOC)

    assert "sheet_propose_diff" in sheet_names
    assert "doc_propose_diff" not in sheet_names
    assert sheet_names.issubset(ROUTER_BUCKET_LIVE_SHEET)

    assert full_names.issubset(ROUTER_TOOL_NAMES)
    assert len(quick_names) < len(full_names)

    # Byte-stable schema ordering per bucket (Prefix Cache contract)
    schema_a = json.dumps(quick_reg.to_openai_tools(), ensure_ascii=False, sort_keys=True)
    schema_b = json.dumps(
        build_router_registry(full_registry, bucket="quick").to_openai_tools(),
        ensure_ascii=False,
        sort_keys=True,
    )
    assert schema_a == schema_b
    full_schema = json.dumps(full_router_reg.to_openai_tools(), ensure_ascii=False, sort_keys=True)
    assert len(schema_a) < len(full_schema) * 0.55


# ---------------------------------------------------------------------------
# 2. L1 Session-pinned snapshot & L3 priority slot protection
# ---------------------------------------------------------------------------


def test_l1_session_snapshot_freezes_prefix_until_invalidated() -> None:
    builder = ContextBuilder(ContextBudgetConfig())
    facts_v1 = [
        MemoryFact(fact_id="f1", category="preference", content="回答简洁直接", importance=0.9, updated_at=1.0),
    ]
    facts_v2 = [
        *facts_v1,
        MemoryFact(fact_id="f2", category="tech_stack", content="新增的高优事实会尝试改动 L1", importance=0.99, updated_at=2.0),
    ]

    first = builder.build(
        user_text="第一轮",
        user_content="第一轮",
        core_facts=facts_v1,
        rolling_summary="",
        recent_messages=[],
        recalled_memories=[],
        context_store=ContextStore(),
        system_base_prompt="L0 固定系统提示",
        session_id="sess_a",
    )
    assert first.stats.l1_snapshot_hit is False

    second = builder.build(
        user_text="第二轮",
        user_content="第二轮",
        core_facts=facts_v2,
        rolling_summary="",
        recent_messages=[],
        recalled_memories=[],
        context_store=ContextStore(),
        system_base_prompt="L0 固定系统提示",
        session_id="sess_a",
    )
    assert second.stats.l1_snapshot_hit is True
    assert second.stats.static_prefix_hash == first.stats.static_prefix_hash
    assert second.messages[0]["content"] == first.messages[0]["content"]

    # Invalidating the snapshot (e.g. on clear_history / session boundary) refreshes L1.
    builder.invalidate_l1_snapshot("sess_a")
    third = builder.build(
        user_text="第三轮",
        user_content="第三轮",
        core_facts=facts_v2,
        rolling_summary="",
        recent_messages=[],
        recalled_memories=[],
        context_store=ContextStore(),
        system_base_prompt="L0 固定系统提示",
        session_id="sess_a",
    )
    assert third.stats.l1_snapshot_hit is False
    assert third.stats.static_prefix_hash != first.stats.static_prefix_hash
    assert "新增的高优事实" in third.messages[0]["content"]


def test_l3_priority_slot_survives_huge_attachments() -> None:
    builder = ContextBuilder(ContextBudgetConfig(l3_attachments_tokens=400))
    huge_attachment = "附件冗余内容 " * 3000
    anchor = "【活跃表格锚点】base_revision=rev_999999\n【当前选中文本】必须保留的核心选区"

    built = builder.build(
        user_text="帮我修改选区",
        user_content="帮我修改选区",
        core_facts=[],
        rolling_summary="",
        recent_messages=[],
        recalled_memories=[],
        context_store=ContextStore(),
        extra_l3_sections=[huge_attachment],
        priority_l3_sections=[anchor],
        system_base_prompt="L0",
    )
    user_tail = built.messages[-1]["content"]
    assert "rev_999999" in user_tail
    assert "必须保留的核心选区" in user_tail


# ---------------------------------------------------------------------------
# 3. Foreground turns.py: parallel pre-LLM I/O, async touch_fact, L0 catalog
# ---------------------------------------------------------------------------


def _test_config(**kwargs) -> AppConfig:
    cfg = AppConfig(**kwargs)
    cfg.profiles["mock_local"] = ProfileConfig(
        name="mock_local",
        label="Mock Local",
        provider="mock",
        model="qimingxing-mock-v1",
    )
    return cfg


class _DummyWebSocket:
    def __init__(self) -> None:
        self.sent: List[Dict[str, Any]] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


class _DelayedMemoryBackend:
    """Simulated backend with explicit sleeps to prove concurrency & non-blocking touch_fact."""

    def __init__(self, *, read_delay: float = 0.06, touch_delay: float = 0.25) -> None:
        self.read_delay = read_delay
        self.touch_delay = touch_delay
        self.touched_ids: List[str] = []
        self.touch_started = asyncio.Event()
        self.usage_records: List[UsageLedgerRecord] = []

    async def get_or_create_active_session(self) -> SessionRecord:
        return SessionRecord(session_id="sess_perf", started_at=1.0, updated_at=1.0, rolling_summary="", last_summarized_msg_id=0)

    async def get_messages(self, session_id: str, *, after_msg_id: int = 0, limit: int = 100) -> List[MessageRecord]:
        await asyncio.sleep(self.read_delay)
        return []

    async def list_facts(self, *, status: str = "active", limit: int = 30) -> List[MemoryFact]:
        await asyncio.sleep(self.read_delay)
        return [
            MemoryFact(fact_id="f_l1", category="preference", content="喜欢直接给结论", importance=0.9, updated_at=1.0)
        ]

    async def list_categories(self) -> List[MemoryCategory]:
        await asyncio.sleep(self.read_delay)
        return [MemoryCategory(category_key="preference", display_name="偏好", inject_to_l1=True)]

    async def touch_fact(self, fact_id: str) -> None:
        self.touch_started.set()
        await asyncio.sleep(self.touch_delay)
        self.touched_ids.append(fact_id)

    async def append_message(self, **kwargs) -> MessageRecord:
        return MessageRecord(
            msg_id=1,
            session_id=kwargs.get("session_id", "sess_perf"),
            turn_id=kwargs.get("turn_id", "t1"),
            role=kwargs.get("role", "user"),
            content=kwargs.get("content", ""),
        )

    async def add_usage_record(self, rec: UsageLedgerRecord) -> None:
        self.usage_records.append(rec)

    async def get_usage_summary(self, *, since_ts: float = 0.0) -> Any:
        @dataclass
        class _Summary:
            total_cost_cny: float = 0.0
            cache_hit_rate: float = 0.8

        return _Summary()


class _FakeRetriever:
    async def search(self, query: str, *, top_k: int = 5, exclude_fact_ids=None):
        return (
            [
                RetrievedMemory(
                    item_type="fact",
                    item_id="f_recalled_1",
                    category="project",
                    content="启明星是一个 macOS 本地 AI 工作台",
                    importance=0.8,
                    score=0.9,
                    updated_at=1.0,
                )
            ],
            2.0,
        )


class _DelayedSkillManager:
    def __init__(self, delay: float = 0.06) -> None:
        self.delay = delay

    async def recall_skills(self, query: str) -> List[MemorySkill]:
        await asyncio.sleep(self.delay)
        return []

    def schedule_learn_from_trace(self, **kwargs) -> None:
        return None


class _CaptureLLMRouter(LLMRouter):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.captured_messages: List[Dict[str, Any]] = []
        self.llm_called_at: float = 0.0

    async def stream_chat(self, messages, *, profile_name=None):
        self.llm_called_at = time.perf_counter()
        self.captured_messages = list(messages)
        self.last_usage = LLMUsage(
            prompt_tokens=200,
            prompt_cache_hit_tokens=150,
            cached_input_tokens=150,
            completion_tokens=20,
            total_tokens=220,
            model="qimingxing-mock-v1",
            profile="mock_local",
            provider="mock",
            slot="chat",
        )
        yield "[EMOTION:happy] 搞定了。"


@pytest.mark.asyncio
async def test_turns_parallel_pre_llm_async_touch_and_l0_catalog() -> None:
    cfg = _test_config()
    cfg.tools.enabled = True
    backend = _DelayedMemoryBackend(read_delay=0.06, touch_delay=0.25)
    llm_router = _CaptureLLMRouter(cfg)
    hub = Hub(
        llm_router=llm_router,
        config=cfg,
        memory_backend=backend,
        memory_retriever=_FakeRetriever(),
        skill_manager=_DelayedSkillManager(delay=0.06),
    )
    ws = _DummyWebSocket()
    conn = hub.register(ws)
    conn.role = "body"

    t0 = time.perf_counter()
    await hub._run_turn(conn, "turn_perf_1", "结合我之前的项目解释一下 KV Cache 的原理", force_screen=False)
    pre_llm_elapsed = llm_router.llm_called_at - t0

    # 4 reads * 0.06s = 0.24s if serial, plus 0.25s if touch_fact blocked = 0.49s.
    # With asyncio.gather + async touch_fact, pre-LLM must finish well below 0.22s.
    assert pre_llm_elapsed < 0.22, f"pre-LLM took too long ({pre_llm_elapsed:.3f}s)"
    assert hub.last_build_stats is not None
    assert hub.last_build_stats.pre_llm_ms > 0
    assert hub.last_build_stats.tool_bucket == "quick"

    # Capability catalog now lives in L0 static prefix, NOT in L3 user tail.
    assert "【能力目录" in llm_router.captured_messages[0]["content"]
    assert "【能力目录" not in llm_router.captured_messages[-1]["content"]

    # Async touch_fact completes in the background without blocking LLM invocation.
    await asyncio.sleep(0.30)
    assert backend.touched_ids == ["f_recalled_1"]


# ---------------------------------------------------------------------------
# 4. Inline assist: true zero-retrieval fast path, selection protection, usage
# ---------------------------------------------------------------------------


class _SpyWikiStore:
    def __init__(self) -> None:
        self.search_calls = 0
        self.read_calls = 0

    async def read_page(self, path: str) -> Dict[str, Any]:
        self.read_calls += 1
        return {"title": "测试文档", "markdown": "# 正文\n内容", "neighbors": {}}

    async def search(self, query: str, *, limit: int = 5) -> List[Dict[str, Any]]:
        self.search_calls += 1
        return [{"path": "topics/ref.md", "title": "参考资料", "summary": "相关说明"}]


class _SpyMemoryBackend(_DelayedMemoryBackend):
    def __init__(self) -> None:
        super().__init__(read_delay=0.0, touch_delay=0.0)
        self.get_messages_calls = 0

    async def get_messages(self, session_id: str, *, after_msg_id: int = 0, limit: int = 100):
        self.get_messages_calls += 1
        return []


class _SpyRetriever:
    def __init__(self) -> None:
        self.search_calls = 0

    async def search(self, query: str, *, top_k: int = 5, exclude_fact_ids=None):
        self.search_calls += 1
        return [], 1.0


class _SpySkillManager:
    def __init__(self) -> None:
        self.recall_calls = 0

    async def recall_skills(self, query: str) -> List[MemorySkill]:
        self.recall_calls += 1
        return []


@pytest.mark.asyncio
async def test_inline_assist_fast_path_skips_retrieval_and_preserves_selection() -> None:
    cfg = _test_config(
        wiki=WikiConfig(enabled=True),
        context_budget=ContextBudgetConfig(l3_attachments_tokens=400),
    )
    cfg.tools.enabled = True
    wiki_spy = _SpyWikiStore()
    mem_spy = _SpyMemoryBackend()
    ret_spy = _SpyRetriever()
    skill_spy = _SpySkillManager()

    class _FastHub:
        llm_router = _CaptureLLMRouter(cfg)
        memory_backend = mem_spy
        memory_retriever = ret_spy
        skill_manager = skill_spy
        context_builder = ContextBuilder(cfg.context_budget)
        context_store = ContextStore()
        tool_registry = build_default_tool_registry(cfg)
        tool_executor = object()
        router_include_mcp = False
        router_extra_tool_names = set()
        clients: Dict[str, Any] = {}

    huge_doc = ("这是一段很长的背景说明文字，用来撑爆附件预算。" * 800) + "\nTARGET_SELECTION_MARKER\n" + ("尾部文字。" * 200)
    bundle = await assemble_inline_assist_context(
        hub=_FastHub(),
        wiki_store=wiki_spy,
        config=cfg,
        profile=cfg.profiles["mock_local"],
        doc_path="topics/demo.md",
        doc_title="演示文档",
        markdown=huge_doc,
        selected_text="TARGET_SELECTION_MARKER",
        instruction="润色一下",
        preset="polish",
        history=[],
        surface_kind="doc",
        surface_revision="rev_inline_42",
    )

    assert bundle.fast_path is True
    assert bundle.use_tools is False
    assert bundle.pre_llm_ms >= 0.0
    # Zero retrieval on fast path!
    assert wiki_spy.search_calls == 0
    assert wiki_spy.read_calls == 0
    assert mem_spy.get_messages_calls == 0
    assert ret_spy.search_calls == 0
    assert skill_spy.recall_calls == 0

    # Selection & base_revision survive even under tight 400-token attachments_cap!
    user_msg = bundle.messages[-1]["content"]
    assert "TARGET_SELECTION_MARKER" in user_msg
    assert "rev_inline_42" in user_msg


@pytest.mark.asyncio
async def test_inline_assist_records_usage_and_emits_perf_meta() -> None:
    cfg = _test_config(wiki=WikiConfig(enabled=True))
    cfg.tools.enabled = False
    mem_spy = _SpyMemoryBackend()
    router = _CaptureLLMRouter(cfg)

    class _StreamHub:
        llm_router = router
        memory_backend = mem_spy
        memory_retriever = None
        skill_manager = None
        context_builder = ContextBuilder(cfg.context_budget)
        context_store = ContextStore()
        tool_registry = None
        tool_executor = None
        clients: Dict[str, Any] = {}

    raw_events: List[Dict[str, Any]] = []
    async for chunk in stream_inline_assist_events(
        hub=_StreamHub(),
        wiki_store=None,
        config=cfg,
        doc_path="topics/demo.md",
        doc_title="演示",
        markdown="# 标题\n这是一段正文。",
        selected_text="这是一段正文。",
        instruction="精简一下",
        preset="condense",
        history=[],
        surface_kind="doc",
    ):
        if chunk.startswith("data: "):
            raw_events.append(json.loads(chunk[len("data: ") :]))

    meta = next(ev for ev in raw_events if ev.get("type") == "meta")
    assert meta["fast_path"] is True
    assert isinstance(meta["pre_llm_ms"], (int, float))

    # Usage must be recorded into memory_backend ledger (previously leaked!)
    assert len(mem_spy.usage_records) == 1
    assert mem_spy.usage_records[0].prompt_tokens == 200
    assert mem_spy.usage_records[0].cached_input_tokens == 150


# ---------------------------------------------------------------------------
# 5. Tail-end decoupling: immediate text flush, deterministic-first sources,
#    parallel image+labeling, and turn_end before DB persistence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turns_tail_deterministic_snippet_skips_llm_tagger(monkeypatch) -> None:
    cfg = _test_config()
    cfg.tools.enabled = False
    tagger_called = False

    async def _fail_if_called(*args, **kwargs):
        nonlocal tagger_called
        tagger_called = True
        return args[0]

    monkeypatch.setattr("brain.hub.turns.label_sources_with_llm", _fail_if_called)

    class _AnnotatedRouter(_CaptureLLMRouter):
        async def stream_chat(self, messages, *, profile_name=None):
            self.last_annotations = [
                {
                    "title": "example.com",
                    "url": "https://example.com/a",
                    "snippet": "《启明星架构指南》介绍了本地三层架构设计。",
                },
                {
                    "title": "example.com",
                    "url": "https://example.com/b",
                    "snippet": "《智能表格设计规范》说明了乐观锁和提案队列。",
                },
            ]
            async for chunk in super().stream_chat(messages, profile_name=profile_name):
                yield chunk

    hub = Hub(llm_router=_AnnotatedRouter(cfg), config=cfg)
    ws = _DummyWebSocket()
    conn = hub.register(ws)
    conn.role = "body"

    await hub._run_turn(conn, "turn_tail_det", "总结一下资料", force_screen=False)

    assert tagger_called is False
    turn_ends = [m for m in ws.sent if m.get("type") == "output.turn_end"]
    assert len(turn_ends) == 1
    titles = [s["title"] for s in turn_ends[0]["payload"]["sources"]]
    assert titles == ["启明星架构指南", "智能表格设计规范"]


@pytest.mark.asyncio
async def test_turns_tail_parallel_images_and_labeling_and_early_text_final(monkeypatch) -> None:
    cfg = _test_config()
    cfg.tools.enabled = False
    events_order: List[str] = []

    async def _slow_extract_images(text, **kwargs):
        events_order.append("img_start")
        await asyncio.sleep(0.14)
        events_order.append("img_end")
        return text, []

    async def _slow_label_sources(sources, **kwargs):
        events_order.append("label_start")
        await asyncio.sleep(0.14)
        events_order.append("label_end")
        return [{"title": "定制标签", "url": sources[0]["url"], "domain": sources[0]["domain"]}]

    monkeypatch.setattr("brain.hub.turns.extract_inline_image_media", _slow_extract_images)
    monkeypatch.setattr("brain.hub.turns.label_sources_with_llm", _slow_label_sources)

    class _ImageAndGenericSourceRouter(_CaptureLLMRouter):
        async def stream_chat(self, messages, *, profile_name=None):
            self.last_annotations = [
                {"title": "youtube.com", "url": "https://youtube.com/watch?v=1"},
            ]
            yield "[EMOTION:happy] 看这张图 ![pic](https://example.com/demo.png)"

    class _OrderWS(_DummyWebSocket):
        async def send_text(self, text: str) -> None:
            parsed = json.loads(text)
            if parsed.get("type") == "output.text_delta" and parsed.get("payload", {}).get("is_final"):
                events_order.append("text_final")
            elif parsed.get("type") == "output.turn_end":
                events_order.append("turn_end")
            self.sent.append(parsed)

    hub = Hub(llm_router=_ImageAndGenericSourceRouter(cfg), config=cfg)
    ws = _OrderWS()
    conn = hub.register(ws)
    conn.role = "body"

    await hub._run_turn(conn, "turn_tail_par", "给我看图", force_screen=False)

    # Final text delta must be flushed BEFORE slow image download / LLM labeling starts.
    assert events_order.index("text_final") < events_order.index("img_start")
    assert events_order.index("text_final") < events_order.index("label_start")
    # Parallel execution: 0.14s || 0.14s should finish well under 0.25s (serial would be >= 0.28s).
    assert hub.last_build_stats is not None
    assert hub.last_build_stats.turn_end_tail_ms < 250.0


@pytest.mark.asyncio
async def test_turns_tail_sends_turn_end_before_db_persistence() -> None:
    cfg = _test_config()
    cfg.tools.enabled = False
    timeline: List[str] = []

    class _SlowPersistBackend(_DelayedMemoryBackend):
        def __init__(self) -> None:
            super().__init__(read_delay=0.0, touch_delay=0.0)

        async def append_message(self, **kwargs) -> MessageRecord:
            await asyncio.sleep(0.08)
            timeline.append(f"db_append_{kwargs.get('role')}")
            return await super().append_message(**kwargs)

        async def add_usage_record(self, rec: UsageLedgerRecord) -> None:
            await asyncio.sleep(0.05)
            timeline.append("db_usage")
            await super().add_usage_record(rec)

    class _TimelineWS(_DummyWebSocket):
        async def send_text(self, text: str) -> None:
            parsed = json.loads(text)
            if parsed.get("type") == "output.turn_end":
                timeline.append("ws_turn_end")
            self.sent.append(parsed)

    backend = _SlowPersistBackend()
    hub = Hub(
        llm_router=_CaptureLLMRouter(cfg),
        config=cfg,
        memory_backend=backend,
        memory_retriever=_FakeRetriever(),
        skill_manager=_DelayedSkillManager(delay=0.0),
    )
    ws = _TimelineWS()
    conn = hub.register(ws)
    conn.role = "body"

    await hub._run_turn(conn, "turn_tail_db", "你好", force_screen=False)

    assert "ws_turn_end" in timeline
    assert "db_usage" in timeline
    assert "db_append_user" in timeline
    assert "db_append_assistant" in timeline
    # UI gets unlocked by output.turn_end BEFORE SQLite writes run.
    assert timeline.index("ws_turn_end") < timeline.index("db_usage")
    assert timeline.index("ws_turn_end") < timeline.index("db_append_user")


# ---------------------------------------------------------------------------
# 6. Option A + C: Contract-based thinking effort & isolated reasoning stream
# ---------------------------------------------------------------------------


def test_protocol_thinking_mode_and_reasoning_delta_roundtrip() -> None:
    from protocol.models import (
        PAYLOAD_REGISTRY,
        InputActionPayload,
        InputTextPayload,
        OutputReasoningDeltaPayload,
        make_envelope,
    )

    p_text = InputTextPayload(text="测试", thinking_mode="off")
    assert p_text.thinking_mode == "off"
    assert InputTextPayload(text="默认").thinking_mode is None

    p_action = InputActionPayload(
        action="ask_with_screen",
        data={"text": "看看屏幕"},
        thinking_mode="deep",
    )
    assert p_action.thinking_mode == "deep"

    assert PAYLOAD_REGISTRY["output.reasoning_delta"] is OutputReasoningDeltaPayload
    env = make_envelope(
        "brain",
        "output.reasoning_delta",
        OutputReasoningDeltaPayload(seq=1, delta="先拆解问题", is_final=False),
        turn_id="t_reason_1",
    )
    assert env.type == "output.reasoning_delta"
    assert env.payload["delta"] == "先拆解问题"
    assert env.payload["is_final"] is False


def test_resolve_turn_thinking_effort_pure_contract() -> None:
    from brain.hub.turns import resolve_turn_thinking_effort

    cfg = _test_config()
    cfg.deepseek.thinking = "auto"

    # Rewrite / summarize / insert always force off, regardless of explicit deep.
    assert resolve_turn_thinking_effort("rewrite", "deep", cfg) == "off"
    assert resolve_turn_thinking_effort("summarize", "deep", cfg) == "off"
    assert resolve_turn_thinking_effort("insert", "auto", cfg) == "off"

    # Explicit UI toggle contract.
    assert resolve_turn_thinking_effort("default", "off", cfg) == "off"
    assert resolve_turn_thinking_effort("default", "auto", cfg) == "low"
    assert resolve_turn_thinking_effort("default", "deep", cfg) == "high"

    # Unspecified thinking_mode falls back cleanly to config without regex.
    assert resolve_turn_thinking_effort("default", None, cfg) == "off"
    cfg.deepseek.thinking = "enabled"
    assert resolve_turn_thinking_effort("default", None, cfg) == "high"


def test_provider_adapters_thinking_effort_mapping() -> None:
    from brain.providers import DeepSeekAdapter, GeminiNativeAdapter

    cfg = _test_config()
    ds_profile = ProfileConfig(
        name="ds_test",
        label="DS",
        provider="openai_compatible",
        provider_id="deepseek",
        model="deepseek-flash",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-test",
        temperature=0.7,
    )
    req_off = DeepSeekAdapter().build_request(
        [{"role": "user", "content": "hi"}],
        [],
        ds_profile,
        cfg,
        thinking_effort="off",
    )
    assert req_off.body["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in req_off.body
    assert req_off.body["temperature"] == 0.7

    req_high = DeepSeekAdapter().build_request(
        [{"role": "user", "content": "hi"}],
        [],
        ds_profile,
        cfg,
        thinking_effort="high",
    )
    assert req_high.body["thinking"] == {"type": "enabled"}
    assert req_high.body["reasoning_effort"] == "high"
    assert "temperature" not in req_high.body

    gem_profile = ProfileConfig(
        name="gem_test",
        label="Gemini",
        provider="gemini",
        provider_id="gemini",
        model="gemini-2.5-flash",
        api_key="gm-test",
    )
    gem_off = GeminiNativeAdapter().build_request(
        [{"role": "user", "content": "hi"}],
        [],
        gem_profile,
        cfg,
        thinking_effort="off",
    )
    assert gem_off.body["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 0

    gem_high = GeminiNativeAdapter().build_request(
        [{"role": "user", "content": "hi"}],
        [],
        gem_profile,
        cfg,
        thinking_effort="high",
    )
    assert gem_high.body["generationConfig"]["thinkingConfig"]["includeThoughts"] is True


def test_deepseek_off_disables_client_tools_but_other_providers_keep_them() -> None:
    from brain.hub.turns import provider_allows_client_tools

    deepseek = ProfileConfig(
        name="ds_off",
        label="DeepSeek",
        provider="openai_compatible",
        provider_id="deepseek",
        model="deepseek-flash",
        base_url="https://api.deepseek.com/v1",
    )
    stepfun = ProfileConfig(
        name="sf_off",
        label="StepFun",
        provider="openai_compatible",
        provider_id="stepfun",
        model="step-router-v1",
        base_url="https://api.stepfun.com/step_plan/v1",
    )
    gemini = ProfileConfig(
        name="gem_off",
        label="Gemini",
        provider="gemini",
        provider_id="gemini",
        model="gemini-2.5-flash",
    )

    assert provider_allows_client_tools(deepseek, "off") is False
    assert provider_allows_client_tools(deepseek, "low") is True
    assert provider_allows_client_tools(stepfun, "off") is True
    assert provider_allows_client_tools(gemini, "off") is True


@pytest.mark.asyncio
async def test_deepseek_off_turn_uses_stream_without_client_tools() -> None:
    cfg = _test_config()
    cfg.default_profile = "ds_off"
    cfg.profiles["ds_off"] = ProfileConfig(
        name="ds_off",
        label="DeepSeek",
        provider="openai_compatible",
        provider_id="deepseek",
        model="deepseek-flash",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-test",
    )

    class _NoToolRouter(_CaptureLLMRouter):
        async def complete_with_tools(self, *args, **kwargs):
            raise AssertionError("DeepSeek off mode must not send client tools")

    router = _NoToolRouter(cfg)
    hub = Hub(
        llm_router=router,
        config=cfg,
        memory_backend=_DelayedMemoryBackend(read_delay=0.0, touch_delay=0.0),
        memory_retriever=_FakeRetriever(),
        skill_manager=_DelayedSkillManager(delay=0.0),
    )
    conn = hub.register(_DummyWebSocket())
    conn.role = "body"

    await hub._run_turn(conn, "turn_ds_off", "你好", force_screen=False, thinking_mode="off")

    assert router.captured_messages
    assert not any(m.get("role") == "tool" for m in router.captured_messages)


@pytest.mark.asyncio
async def test_turns_reasoning_stream_isolated_from_sqlite_and_preserves_kv_prefix() -> None:
    cfg = _test_config()
    cfg.tools.enabled = False
    stored_assistant_texts: List[str] = []

    class _RecordBackend(_DelayedMemoryBackend):
        def __init__(self) -> None:
            super().__init__(read_delay=0.0, touch_delay=0.0)

        async def append_message(self, **kwargs) -> MessageRecord:
            if kwargs.get("role") == "assistant":
                stored_assistant_texts.append(str(kwargs.get("content") or ""))
            return await super().append_message(**kwargs)

    class _ReasoningRouter(_CaptureLLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.seen_efforts: List[Optional[str]] = []

        async def stream_chat(
            self,
            messages,
            *,
            profile_name=None,
            thinking_effort=None,
            on_reasoning_delta=None,
        ):
            self.seen_efforts.append(thinking_effort)
            if thinking_effort != "off" and on_reasoning_delta is not None:
                await on_reasoning_delta("内部推理步骤：先核对前提，再给结论。")
            async for chunk in super().stream_chat(messages, profile_name=profile_name):
                yield chunk

    backend = _RecordBackend()
    router = _ReasoningRouter(cfg)
    hub = Hub(
        llm_router=router,
        config=cfg,
        memory_backend=backend,
        memory_retriever=_FakeRetriever(),
        skill_manager=_DelayedSkillManager(delay=0.0),
    )
    ws = _DummyWebSocket()
    conn = hub.register(ws)
    conn.role = "body"

    # Turn 1: thinking_mode="off"
    await hub._run_turn(conn, "turn_reason_off", "1+1等于几", force_screen=False, thinking_mode="off")
    stats_off = hub.last_build_stats
    assert stats_off is not None
    assert stats_off.thinking_effort == "off"

    # Turn 2: thinking_mode="deep"
    ws.sent.clear()
    await hub._run_turn(conn, "turn_reason_deep", "分析一下利弊", force_screen=False, thinking_mode="deep")
    stats_deep = hub.last_build_stats
    assert stats_deep is not None
    assert stats_deep.thinking_effort == "high"
    # Toggling thinking mode must NOT invalidate L0+L1 KV Cache prefix.
    assert stats_deep.static_prefix_hash == stats_off.static_prefix_hash
    assert router.seen_efforts == ["off", "high"]

    event_types = [m.get("type") for m in ws.sent]
    assert "output.reasoning_delta" in event_types
    assert "output.text_delta" in event_types
    assert event_types.index("output.reasoning_delta") < event_types.index("output.text_delta")

    reasoning_events = [m for m in ws.sent if m.get("type") == "output.reasoning_delta"]
    assert any("内部推理步骤" in str(m["payload"].get("delta") or "") for m in reasoning_events)
    assert reasoning_events[-1]["payload"]["is_final"] is True

    # Reasoning tokens must NEVER leak into persisted assistant messages.
    assert len(stored_assistant_texts) == 2
    assert "内部推理步骤" not in stored_assistant_texts[-1]
    assert "搞定了" in stored_assistant_texts[-1]
