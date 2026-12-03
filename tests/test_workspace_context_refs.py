from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.config import AppConfig, ContextBudgetConfig
from brain.config_models import WikiConfig
from brain.context_builder import ContextBuilder
from brain.context_store import ContextStore
from brain.workspace_context import WorkspaceContextAssembler
from protocol.models import (
    InputActionPayload,
    InputTextPayload,
    WorkspaceContextRef,
    parse_payload,
    make_envelope,
    parse_envelope,
)


def _config(tmp_path: Path) -> AppConfig:
    return AppConfig(wiki=WikiConfig(enabled=True, root_dir=str(tmp_path / "wiki")))


def _write_fixtures(tmp_path: Path) -> None:
    wiki = tmp_path / "wiki"
    sheets = wiki / "sheets"
    topics = wiki / "topics"
    recipes = sheets / "_recipes" / "weekly"
    topics.mkdir(parents=True, exist_ok=True)
    recipes.mkdir(parents=True, exist_ok=True)
    (sheets / "projects.qtable.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "title": "E2E 项目跟踪",
                "schema": {
                    "columns": [
                        {"column_id": "name", "name": "名称", "type": "text"},
                        {"column_id": "amount", "name": "金额", "type": "currency"},
                    ]
                },
                "views": [{"view_id": "all", "name": "全部", "type": "table"}],
                "rows": [
                    {"row_id": "r1", "name": "甲", "amount": "1200.50"},
                    {"row_id": "r2", "name": "乙", "amount": "800"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (topics / "arch.md").write_text(
        "# 架构\n\n本地优先工作台，token=sk-test-secret123。\n",
        encoding="utf-8",
    )
    (recipes / "recipe.json").write_text(
        json.dumps(
            {"name": "周报清洗", "expected_columns": ["渠道", "ROI"], "version": 2},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_assembler_renders_sheet_doc_and_recipe(tmp_path: Path) -> None:
    _write_fixtures(tmp_path)
    cfg = _config(tmp_path)
    assembler = WorkspaceContextAssembler(cfg)

    text = await assembler.build(
        [
            WorkspaceContextRef(kind="live_sheet", ref="projects.qtable.json"),
            WorkspaceContextRef(kind="topic", ref="topics/arch.md", mode="explicit"),
            WorkspaceContextRef(kind="recipe", ref="weekly"),
        ]
    )

    assert "E2E 项目跟踪" in text
    assert "projects.qtable.json" in text
    assert "名称(text)" in text or "名称 (text)" in text
    assert "架构" in text
    assert "本地优先工作台" in text
    assert "周报清洗" in text
    assert "sk-test-secret123" not in text
    assert "***REDACTED***" in text


@pytest.mark.asyncio
async def test_assembler_dedupes_caps_and_reports_bad_refs(tmp_path: Path) -> None:
    _write_fixtures(tmp_path)
    assembler = WorkspaceContextAssembler(_config(tmp_path))

    deduped = await assembler.build(
        [
            WorkspaceContextRef(kind="live_sheet", ref="projects.qtable.json"),
            WorkspaceContextRef(kind="live_sheet", ref="projects.qtable.json"),
        ]
    )
    assert deduped.count("【工作区上下文 · 智能表】") == 1

    bad = await assembler.build(
        [WorkspaceContextRef(kind="live_sheet", ref="../secret.qtable.json")]
    )
    assert "读取失败" in bad

    unsupported = await assembler.build(
        [WorkspaceContextRef(kind="artifact", ref="artifact-1")]
    )
    assert "暂未接入" in unsupported

    capped = await assembler.build(
        [
            WorkspaceContextRef(kind="topic", ref=f"topics/missing-{index}.md")
            for index in range(12)
        ]
    )
    assert capped.count("· topic】") == 8


def test_context_refs_protocol_additive_fields_and_round_trip() -> None:
    assert InputTextPayload(text="hi").context_refs == []
    assert InputActionPayload(action="ask_with_screen").context_refs == []

    payload = InputTextPayload(
        text="对比这两张表",
        context_refs=[
            {
                "kind": "live_sheet",
                "ref": "projects.qtable.json",
                "revision": "abc123def456",
                "view_id": "all",
                "mode": "explicit",
            }
        ],
    )
    env = make_envelope("body", "input.text", payload)
    parsed = parse_payload(parse_envelope(env.model_dump_json()))
    assert isinstance(parsed, InputTextPayload)
    assert parsed.context_refs[0].kind == "live_sheet"
    assert parsed.context_refs[0].ref == "projects.qtable.json"
    assert parsed.context_refs[0].revision == "abc123def456"
    assert parsed.context_refs[0].mode == "explicit"


def test_context_ref_mode_is_validated() -> None:
    with pytest.raises(Exception):
        WorkspaceContextRef(kind="live_sheet", ref="a.qtable.json", mode="bogus")


def test_context_builder_injects_context_refs_as_separate_l3_block() -> None:
    builder = ContextBuilder(ContextBudgetConfig(l3_context_refs_tokens=200))
    built = builder.build(
        user_text="对比这两张表",
        user_content="对比这两张表",
        core_facts=[],
        rolling_summary="",
        recent_messages=[],
        recalled_memories=[],
        context_store=ContextStore(),
        context_refs_l3="【工作区上下文 · 智能表】\n- 路径: projects.qtable.json\n- 标题: 项目跟踪",
    )
    joined = "\n".join(str(message.get("content") or "") for message in built.messages)
    assert "工作区上下文" in joined
    assert "projects.qtable.json" in joined
    assert built.stats.l3_context_refs_tokens > 0
