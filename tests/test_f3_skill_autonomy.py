from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig
from brain.config_models import CompatSkillsConfig
from brain.skills.candidates import (
    detect_explicit_skill_intent,
    select_dynamic_skill_candidates,
)
from brain.skills.client_catalog import ClientSkillCatalog
from brain.skills.local_search import search_local_skills
from brain.skills.local_tools import (
    LocalSkillDiscoverTool,
    LocalSkillLoadTool,
    invalidate_session_skill_cache,
    resolve_local_skill_tool_names_for_entry,
)
from brain.skills.observability import (
    LoadedSkillEntry,
    SkillRuntimeState,
    clear_skill_telemetry,
    create_skill_telemetry,
    get_skill_telemetry,
    skill_autonomy_mode,
)
from brain.tools import build_default_tool_registry
from brain.tools.base import ToolExecutionContext
from brain.wiki.inline_assist import assemble_inline_assist_context
from brain.worker import ROUTER_TOOL_NAMES, WORKER_PACK_TOOLS, build_worker_registry


def _write_skill(
    root: Path,
    slug: str,
    *,
    name: str,
    description: str,
    body: str = "## Guidance\nFollow user constraints first.",
    extra_frontmatter: str = "",
    references: Dict[str, str] | None = None,
) -> Path:
    sdir = root / slug
    sdir.mkdir(parents=True, exist_ok=True)
    fm = f"---\nname: {name}\ndescription: {description}\n"
    if extra_frontmatter:
        fm += extra_frontmatter.strip() + "\n"
    fm += "---\n\n"
    skill_md = sdir / "SKILL.md"
    skill_md.write_text(fm + body, encoding="utf-8")
    for rel, content in (references or {}).items():
        ref_path = sdir / rel
        ref_path.parent.mkdir(parents=True, exist_ok=True)
        ref_path.write_text(content, encoding="utf-8")
    return skill_md


def _make_catalog(tmp_path: Path, *, enabled: bool = True, disabled_ids: List[str] | None = None) -> ClientSkillCatalog:
    agents_dir = tmp_path / "agents_skills"
    claude_dir = tmp_path / "claude_skills"
    agents_dir.mkdir(exist_ok=True)
    claude_dir.mkdir(exist_ok=True)

    _write_skill(
        agents_dir,
        "flow-craft",
        name="flow-craft",
        description="梳理网页与桌面应用的操作流程、减少误操作与中断恢复，交付流程方案。",
        body="# Flow Craft\n## 中断恢复\n保留用户草稿与筛选位置。\n## 确认策略\n不要在发送前静默跳过确认。",
        references={"references/recovery.md": "# Recovery Checklist\nKeep user edits intact."},
    )
    _write_skill(
        agents_dir,
        "skill-finder",
        name="skill-finder",
        description="Helps users discover and find installable skills for agent workflows. 寻找与发现可复用技能。",
        body="# Skill Finder\nInspect dependencies, permissions, and scope before recommending.",
    )
    _write_skill(
        agents_dir,
        "invoice-audit",
        name="invoice-audit",
        description="核对采购发票税率、抬头与重复报销风险，适用于财务对账。",
        body="# Invoice Audit\nCheck tax ID and duplicate invoice numbers.",
    )
    _write_skill(
        agents_dir,
        "manual-only-skill",
        name="manual-only-skill",
        description="操作流程专用但禁止模型自动调用的内部技能。",
        extra_frontmatter="disable-model-invocation: true",
    )
    # Identical copy in another directory -> should be deduplicated
    _write_skill(
        claude_dir,
        "flow-craft",
        name="flow-craft",
        description="梳理网页与桌面应用的操作流程、减少误操作与中断恢复，交付流程方案。",
        body="# Flow Craft\n## 中断恢复\n保留用户草稿与筛选位置。\n## 确认策略\n不要在发送前静默跳过确认。",
    )
    # 12 extra matching skills to verify pagination counts (total vs matched vs returned)
    for idx in range(1, 13):
        _write_skill(
            agents_dir,
            f"batch-report-{idx:02d}",
            name=f"batch-report-{idx:02d}",
            description=f"生成第 {idx} 类季度报表分析与数据校验规则。",
        )

    cfg = CompatSkillsConfig(
        enabled=enabled,
        disabled_skill_ids=list(disabled_ids or []),
    )
    catalog = ClientSkillCatalog(cfg)
    from brain.skills.client_catalog import _Root

    catalog._roots = (
        _Root(path=agents_dir, source="agents"),
        _Root(path=claude_dir, source="claude"),
    )
    catalog._allowed_roots = (agents_dir.resolve(), claude_dir.resolve())
    return catalog


# ---------------------------------------------------------------------------
# A1–A4 · F3.1 Entrypoints, switches, Worker packs, offline fail-closed
# ---------------------------------------------------------------------------


def test_f3_1_a1_a2_a3_registration_switches_and_worker_packs(monkeypatch: pytest.MonkeyPatch) -> None:
    # Frozen ROUTER_TOOL_NAMES contract remains untouched
    for ext_name in ("skill_discover", "skill_load", "skill_install", "skill_manage"):
        assert ext_name not in ROUTER_TOOL_NAMES

    # compat_skills=True + external_skills=False -> local tools registered, external tools NOT
    cfg = AppConfig()
    cfg.tools.compat_skills.enabled = True
    cfg.tools.external_skills.enabled = False
    reg = build_default_tool_registry(cfg)
    assert reg.get("local_skill_discover") is not None
    assert reg.get("local_skill_load") is not None
    assert reg.get("skill_discover") is None
    assert reg.get("skill_install") is None

    # compat_skills=False + external_skills=True -> local tools NOT registered
    cfg2 = AppConfig()
    cfg2.tools.compat_skills.enabled = False
    cfg2.tools.external_skills.enabled = True
    reg2 = build_default_tool_registry(cfg2)
    assert reg2.get("local_skill_discover") is None
    assert reg2.get("local_skill_load") is None
    assert reg2.get("skill_discover") is not None

    # Worker packs: only knowledge_wiki & external_skills include local skill tools, NOT doc_office
    assert {"local_skill_discover", "local_skill_load"}.issubset(WORKER_PACK_TOOLS["knowledge_wiki"])
    assert {"local_skill_discover", "local_skill_load"}.issubset(WORKER_PACK_TOOLS["external_skills"])
    assert "local_skill_discover" not in WORKER_PACK_TOOLS["doc_office"]

    # Selection rewrite fast path NEVER exposes local skill tools
    monkeypatch.setenv("QMX_E_SKILL_AUTONOMY", "tools_and_candidates")
    assert resolve_local_skill_tool_names_for_entry(cfg, is_selection_rewrite=True) == set()
    assert resolve_local_skill_tool_names_for_entry(cfg, is_selection_rewrite=False) == {
        "local_skill_discover",
        "local_skill_load",
    }

    # Legacy switch suppresses automatic local skill exposure
    monkeypatch.setenv("QMX_E_SKILL_AUTONOMY", "legacy")
    assert resolve_local_skill_tool_names_for_entry(cfg, is_selection_rewrite=False) == set()


@pytest.mark.asyncio
async def test_f3_1_a2_offline_worker_without_injected_catalog_fails_closed() -> None:
    cfg = AppConfig()
    cfg.tools.compat_skills.enabled = True
    ctx = ToolExecutionContext(
        turn_id="w1",
        session_id="ws1",
        config=cfg,
        worker_mandate=SimpleNamespace(allow_network=False),
        client_skill_catalog=None,
    )
    res = await LocalSkillDiscoverTool().execute({"query": "操作流程"}, ctx)
    assert res.ok is False
    assert res.status == "blocked"
    assert res.metadata["status"] == "offline_no_injected_catalog"


@pytest.mark.asyncio
async def test_f3_1_a1_inline_sheet_assist_exposes_local_skill_tools_and_candidates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QMX_E_SKILL_AUTONOMY", "tools_and_candidates")
    cfg = AppConfig()
    cfg.tools.enabled = True
    cfg.tools.compat_skills.enabled = True
    catalog = _make_catalog(tmp_path)
    full = build_default_tool_registry(cfg)

    class _FakeLLM:
        async def complete_with_tools(self, *args, **kwargs):
            return SimpleNamespace(content="ok")

    hub = SimpleNamespace(
        config=cfg,
        tool_registry=full,
        tool_executor=object(),
        llm_router=_FakeLLM(),
        client_skill_catalog=catalog,
        router_include_mcp=False,
        router_extra_tool_names=set(),
        memory_backend=None,
        memory_retriever=None,
        skill_manager=None,
        context_builder=None,
        context_store=None,
    )
    profile = SimpleNamespace(
        provider="openai",
        provider_id="openai",
        name="test",
        model="gpt-4o",
        base_url="",
        supports_vision=False,
    )
    bundle = await assemble_inline_assist_context(
        hub=hub,
        wiki_store=None,
        config=cfg,
        profile=profile,
        surface_kind="sheet",
        doc_path="projects.qtable.json",
        doc_title="项目表",
        markdown="",
        selected_text="",
        preset="custom",
        history=[],
        instruction="帮我梳理表格操作流程和中断恢复方案",
        force_tools=True,
    )
    assert bundle.registry is not None
    tool_names = {t.name for t in bundle.registry.list_tools()}
    assert {"local_skill_discover", "local_skill_load"}.issubset(tool_names)
    joined_sys = "\n".join(str(m.get("content") or "") for m in bundle.messages)
    assert "compat:agents:flow-craft" in joined_sys


# ---------------------------------------------------------------------------
# B1–B3 · F3.2 Chinese Search, Synonyms, Dedup, Pagination Counts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f3_2_b1_b2_b3_chinese_search_dedup_and_accurate_counts(tmp_path: Path) -> None:
    catalog = _make_catalog(tmp_path)

    # Chinese compound query finds flow-craft at rank 1 and excludes disable-model-invocation
    r_flow = search_local_skills(catalog, "产品操作流程改进", limit=10, for_model_auto=True)
    assert r_flow.status == "ok"
    assert r_flow.items[0].name == "flow-craft"
    assert all(it.name != "manual-only-skill" for it in r_flow.items)
    # Identical duplicate from claude_skills was deduplicated and noted
    assert "claude" in r_flow.items[0].duplicate_sources

    # Chinese synonym for skill discovery finds skill-finder at rank 1
    r_find = search_local_skills(catalog, "寻找技能", limit=10, for_model_auto=True)
    assert r_find.status == "ok"
    assert r_find.items[0].name == "skill-finder"

    # Unseen business domain (invoice audit) generalizes cleanly
    r_inv = search_local_skills(catalog, "财务发票对账", limit=10, for_model_auto=True)
    assert r_inv.status == "ok"
    assert r_inv.items[0].name == "invoice-audit"

    # Pagination counts: 12 matching quarterly report skills, page limit=10 -> matched=12, returned=10, truncated=True
    cfg = AppConfig()
    ctx = ToolExecutionContext(turn_id="t1", session_id="s1", config=cfg, client_skill_catalog=catalog)
    tool_res = await LocalSkillDiscoverTool().execute({"query": "季度报表", "limit": 10}, ctx)
    assert tool_res.ok is True
    assert tool_res.metadata["matched_total"] == 12
    assert tool_res.metadata["returned_count"] == 10
    assert tool_res.metadata["truncated"] is True
    assert tool_res.metadata["total_available"] == 15  # 3 core + 12 batch (manual-only excluded, dup deduped)
    assert "本机可用总数：15" in tool_res.output
    assert "本次命中：12" in tool_res.output
    assert "本页返回：10" in tool_res.output

    # No matches vs disabled catalog return distinct statuses
    no_hit = await LocalSkillDiscoverTool().execute({"query": "完全不存在的火星术语xyz"}, ctx)
    assert no_hit.ok is True
    assert no_hit.metadata["status"] == "no_matches"
    assert no_hit.metadata["matched_total"] == 0


# ---------------------------------------------------------------------------
# B4–B6 · F3.3 Dynamic Candidates, F3.4 Explicit Intent, F3.5 Caching & Invalidation
# ---------------------------------------------------------------------------


def test_f3_3_and_f3_4_candidates_trivial_skip_and_forbid_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QMX_E_SKILL_AUTONOMY", "tools_and_candidates")
    catalog = _make_catalog(tmp_path)

    # Simple arithmetic returns 0 candidates
    arith = select_dynamic_skill_candidates(user_text="12000 + 8000 + 5000 等于多少", catalog=catalog)
    assert arith.candidates == []
    assert arith.prompt_section == ""
    assert arith.skipped_reason == "trivial_query"

    # Explicit forbid suppresses candidates and injects constraint
    forbid = select_dynamic_skill_candidates(
        user_text="帮我优化产品操作流程，不要使用任何技能",
        catalog=catalog,
    )
    assert forbid.intent.forbid_skills is True
    assert forbid.candidates == []
    assert "不要使用任何技能" in forbid.prompt_section

    # Relevant task returns <=4 candidates within <=400 tokens, excluding already-injected skills
    rel = select_dynamic_skill_candidates(
        user_text="帮我核对发票税率和报销重复风险",
        catalog=catalog,
        max_candidates=4,
        max_tokens=400,
    )
    assert len(rel.candidates) >= 1
    assert rel.candidates[0]["name"] == "invoice-audit"
    assert rel.estimated_tokens <= 400

    # Dedup against already_injected_ids
    dedup = select_dynamic_skill_candidates(
        user_text="帮我核对发票税率和报销重复风险",
        catalog=catalog,
        already_injected_ids=["compat:agents:invoice-audit"],
    )
    assert all(c["name"] != "invoice-audit" for c in dedup.candidates)


@pytest.mark.asyncio
async def test_f3_5_b6_session_cache_reuse_invalidation_and_concurrency_isolation(tmp_path: Path) -> None:
    catalog = _make_catalog(tmp_path)
    cfg = AppConfig()
    loader = LocalSkillLoadTool()

    ctx_a = ToolExecutionContext(turn_id="ta1", session_id="sess_a", config=cfg, client_skill_catalog=catalog)
    ctx_b = ToolExecutionContext(turn_id="tb1", session_id="sess_b", config=cfg, client_skill_catalog=catalog)

    # First load in session A returns full body
    r1 = await loader.execute({"skill_id": "compat:agents:flow-craft"}, ctx_a)
    assert r1.ok is True
    assert r1.metadata["cached_reuse"] is False
    assert "保留用户草稿与筛选位置" in r1.output

    # Second load in session A (same uncompacted window & fingerprint) reuses cleanly
    r2 = await loader.execute({"skill_id": "compat:agents:flow-craft"}, ctx_a)
    assert r2.ok is True
    assert r2.metadata["cached_reuse"] is True
    assert "已在当前会话上下文中加载" in r2.output

    # Concurrent session B does NOT share session A's cache
    rb = await loader.execute({"skill_id": "compat:agents:flow-craft"}, ctx_b)
    assert rb.ok is True
    assert rb.metadata["cached_reuse"] is False
    assert "保留用户草稿与筛选位置" in rb.output

    # Reference file load works on demand
    ref_res = await loader.execute(
        {"skill_id": "compat:agents:flow-craft", "reference": "references/recovery.md"},
        ctx_a,
    )
    assert ref_res.ok is True
    assert "Recovery Checklist" in ref_res.output

    # After context compaction invalidation, session A re-loads full body
    invalidate_session_skill_cache(ctx_a)
    r3 = await loader.execute({"skill_id": "compat:agents:flow-craft"}, ctx_a)
    assert r3.ok is True
    assert r3.metadata["cached_reuse"] is False
    assert "保留用户草稿与筛选位置" in r3.output

    # Updating file on disk changes fingerprint -> invalidates cache and loads new content
    skill_md = tmp_path / "agents_skills" / "flow-craft" / "SKILL.md"
    skill_md.write_text(
        "---\nname: flow-craft\ndescription: 更新后的流程技能。\n---\n\n# Updated Body V2\n",
        encoding="utf-8",
    )
    catalog.discover(force=True)
    r4 = await loader.execute({"skill_id": "compat:agents:flow-craft"}, ctx_a)
    assert r4.ok is True
    assert r4.metadata["cached_reuse"] is False
    assert "Updated Body V2" in r4.output

    # Disabling skill blocks further loading immediately
    catalog.config.disabled_skill_ids.append("compat:agents:flow-craft")
    r5 = await loader.execute({"skill_id": "compat:agents:flow-craft"}, ctx_a)
    assert r5.ok is False
    assert r5.status == "blocked"
    assert r5.metadata["status"] == "disabled_by_user"


# ---------------------------------------------------------------------------
# C1–C2 · F3.6 Telemetry, Serializable Durable State, and A/B Switch
# ---------------------------------------------------------------------------


def test_f3_6_c1_c2_telemetry_serializable_state_and_ab_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_skill_telemetry()
    monkeypatch.setenv("QMX_CAPTURE_MODEL_INPUT", "1")
    monkeypatch.setenv("QMX_E_SKILL_AUTONOMY", "tools_only")
    assert skill_autonomy_mode() == "tools_only"

    tel = create_skill_telemetry(
        turn_id="turn_f3_1",
        entrypoint="main_turn",
        provider_allows_tools=True,
        tools_active=["local_skill_discover", "local_skill_load"],
        candidates=[{"skill_id": "compat:agents:flow-craft", "rank": 1, "score": 18.0, "source": "agents"}],
    )
    assert tel is not None
    records = get_skill_telemetry()
    assert len(records) == 1
    assert records[0]["mode"] == "tools_only"
    assert records[0]["candidates"][0]["opaque_id"].startswith("compat:")
    clear_skill_telemetry()

    # Serializable SkillRuntimeState round-trip for future Durable Hub Turn integration
    state = SkillRuntimeState(
        session_id="s_durable",
        turn_id="t_durable",
        autonomy_mode="tools_and_candidates",
        explicit_skill_ids=["compat:agents:flow-craft"],
        forbid_skills=False,
        context_epoch=2,
        loaded_skills=[
            LoadedSkillEntry(
                skill_id="compat:agents:flow-craft",
                source="agents",
                fingerprint="abcdef123456",
                reference="references/recovery.md",
                loaded_at_step=1,
                context_epoch=2,
            )
        ],
    )
    restored = SkillRuntimeState.from_dict(state.to_dict())
    assert restored == state
