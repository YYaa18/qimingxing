from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig, SkillsConfig
from brain.llm_router import (
    LLMCompletionResult,
    LLMRouter,
    LLMUsage,
    ToolCallRequest,
)
from brain.memory.backend import SNAPSHOT_SCHEMA_VERSION
from brain.memory.models import MemorySkill
from brain.memory.skills import SkillManager
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.tools.base import ToolTraceStep
from brain.worker_context import build_worker_context


class _DistillRouter:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self.payload = payload
        self._config = AppConfig(
            default_profile="mock_local",
            profiles={
                "mock_local": ProfileConfig(
                    name="mock_local", label="Mock", provider="mock", model="m"
                )
            },
        )
        self.active_profile = "mock_local"

    async def stream_chat(self, messages, profile_name=None, *, json_mode=False):
        yield json.dumps(self.payload, ensure_ascii=False)


def _trace(*, status: str = "error") -> List[ToolTraceStep]:
    return [
        ToolTraceStep(
            step=1,
            tool_name="shell_exec",
            arguments={"command": "rm -rf ../cache"},
            risk_level="confirm",
            status=status,
            summary="被拒绝" if status != "ok" else "完成",
        ),
        ToolTraceStep(
            step=2,
            tool_name="doc_generate",
            arguments={"output_path": "/tmp/out.md"},
            risk_level="confirm",
            status="ok",
            summary="已写出",
        ),
    ]


async def _store(tmp_path: Path, name: str = "skills.db") -> SQLiteMemoryStore:
    store = SQLiteMemoryStore(tmp_path / name)
    await store.initialize()
    return store


async def test_legacy_skill_table_migrates_and_snapshot_roundtrip(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE memory_skills (
            skill_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            trigger_intent TEXT NOT NULL,
            tool_preference TEXT NOT NULL DEFAULT 'shell',
            prerequisites TEXT NOT NULL DEFAULT '',
            steps_json TEXT NOT NULL DEFAULT '[]',
            success_count INTEGER NOT NULL DEFAULT 1,
            failure_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO memory_skills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("legacy", "旧技能", "旧触发", "shell", "", "[]", 1, 0, "active", 1.0),
    )
    conn.commit()
    conn.close()

    store = SQLiteMemoryStore(db_path)
    await store.initialize()
    legacy = await store.get_skill("legacy")
    assert legacy is not None
    assert legacy.kind == "procedure"
    assert legacy.anti_patterns == []
    assert legacy.pack_tags == []

    pitfall = MemorySkill(
        skill_id="skill_pitfall",
        name="不要删除工作区外缓存",
        trigger_intent="清理测试缓存",
        steps_json=json.dumps(["只删除 workspace 内缓存"]),
        kind="pitfall",
        anti_patterns_json=json.dumps(["不要 rm -rf 工作区外目录"]),
        pack_tags_json=json.dumps(["dev_ops"]),
    )
    await store.upsert_skill(pitfall)
    snap = tmp_path / "snap.jsonl"
    await store.export_snapshot(snap)
    await store.close()

    restored = SQLiteMemoryStore(tmp_path / "restored.db")
    await restored.initialize()
    await restored.import_snapshot(snap)
    got = await restored.get_skill("skill_pitfall")
    assert got is not None
    assert got.kind == "pitfall"
    assert got.anti_patterns == ["不要 rm -rf 工作区外目录"]
    assert got.pack_tags == ["dev_ops"]
    assert SNAPSHOT_SCHEMA_VERSION == "6.0"
    await restored.close()


async def test_procedure_learning_stores_pack_tags(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    payload = {
        "action": "UPSERT",
        "target_skill_id": None,
        "name": "发票核对流程",
        "trigger_intent": "核对发票金额",
        "tool_preference": "hybrid",
        "prerequisites": "输入 CSV 存在",
        "steps": ["读取 CSV", "按票号比对"],
    }
    manager = SkillManager(
        store,
        _DistillRouter(payload),
        SkillsConfig(auto_learn=True, learn_profile="mock_local"),
    )
    skill = await manager.learn_from_trace(
        user_text="核对发票",
        trace_steps=_trace(status="ok"),
        final_summary="核对完成",
        pack_tags=["doc_office"],
    )
    assert skill is not None
    assert skill.kind == "procedure"
    assert skill.pack_tags == ["doc_office"]
    await store.close()


async def test_pitfall_upsert_merge_and_never_auto_deprecate(
    tmp_path: Path,
) -> None:
    store = await _store(tmp_path)
    procedure = MemorySkill(
        skill_id="proc_invoice",
        name="发票核对流程",
        trigger_intent="核对发票",
        pack_tags_json=json.dumps(["doc_office"]),
    )
    await store.upsert_skill(procedure)

    upsert_payload = {
        "action": "UPSERT_PITFALL",
        "name": "不要覆盖测试文件",
        "trigger_intent": "清理测试缓存",
        "anti_patterns": ["不要 rm -rf 工作区外目录"],
        "workaround_steps": ["只删除 workspace 内缓存"],
    }
    manager = SkillManager(
        store,
        _DistillRouter(upsert_payload),
        SkillsConfig(auto_learn=True, learn_profile="mock_local"),
    )
    pitfall = await manager.learn_pitfall_from_trace(
        user_text="清理测试缓存",
        trace_steps=_trace(),
        final_summary="被拒绝后改为安全清理",
        signal="detour_success",
        pack_tags=["dev_ops"],
    )
    assert pitfall is not None
    assert pitfall.kind == "pitfall"
    assert pitfall.anti_patterns == ["不要 rm -rf 工作区外目录"]
    assert pitfall.pack_tags == ["dev_ops"]

    merge_payload = {
        "action": "MERGE_TO_SKILL",
        "target_skill_id": "proc_invoice",
        "anti_patterns": ["不要在未读源表时改名"],
    }
    manager.llm_router.payload = merge_payload  # type: ignore[attr-defined]
    merged = await manager.learn_pitfall_from_trace(
        user_text="发票改名",
        trace_steps=_trace(),
        final_summary="返工后成功",
        signal="critic_rework",
        pack_tags=["doc_office"],
    )
    assert merged is not None
    assert merged.skill_id == "proc_invoice"
    assert "不要在未读源表时改名" in merged.anti_patterns

    # Unrelated failures must not deprecate a pitfall.
    for _ in range(4):
        updated = await manager.record_feedback(pitfall.skill_id, success=False)
        assert updated is not None
        assert updated.status == "active"
    await store.close()


def test_should_learn_pitfall_only_on_failure_evidence() -> None:
    manager = SkillManager.__new__(SkillManager)
    manager.config = SkillsConfig(auto_learn=True)
    assert manager.should_learn_pitfall("detour_success", _trace()) is True
    assert manager.should_learn_pitfall("detour_success", _trace(status="ok")) is False
    assert manager.should_learn_pitfall("critic_rework", _trace(status="ok")) is True
    assert manager.should_learn_pitfall("watchdog_abort", _trace()) is True
    assert manager.should_learn_pitfall("unknown", _trace()) is False


class _RecordingSkillManager:
    def __init__(self) -> None:
        self.pitfall_calls: List[Dict[str, Any]] = []
        self.learn_calls: List[Dict[str, Any]] = []

    async def recall_skills(self, query: str, *, limit=None, allowed_packs=None):
        return []

    async def record_feedback(self, skill_id: str, *, success: bool):
        return None

    def schedule_learn_from_trace(
        self, *, user_text, trace_steps, final_summary, pack_tags=None
    ) -> None:
        self.learn_calls.append({"pack_tags": list(pack_tags or [])})

    def schedule_learn_pitfall(
        self,
        *,
        user_text,
        trace_steps,
        final_summary,
        signal,
        pack_tags=None,
    ) -> None:
        self.pitfall_calls.append(
            {
                "signal": signal,
                "pack_tags": list(pack_tags or []),
                "trace": list(trace_steps),
            }
        )


class _DetourRouter(LLMRouter):
    def __init__(self, config: AppConfig, missing: Path, valid: Path) -> None:
        super().__init__(config)
        self.missing = missing
        self.valid = valid

    async def complete_with_tools(
        self,
        messages,
        tools,
        *,
        profile_name=None,
        on_text_delta=None,
    ) -> LLMCompletionResult:
        if not tools and "独立交付验收" in messages[-1]["content"]:
            return LLMCompletionResult(
                content='{"passed":true,"issues":[],"rework_hint":""}',
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        if not tool_messages:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="inspect_missing",
                        name="doc_inspect",
                        arguments_json=json.dumps({"path": str(self.missing)}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )
        if len(tool_messages) == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="inspect_valid",
                        name="doc_inspect",
                        arguments_json=json.dumps({"path": str(self.valid)}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )
        return LLMCompletionResult(
            content="已完成核对。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )


async def test_worker_detour_success_triggers_pitfall_learning(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(
        default_profile="eval",
        profiles={
            "eval": ProfileConfig(
                name="eval",
                label="Eval",
                provider="openai_compatible",
                model="eval-model",
                base_url="https://example.invalid/v1",
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / "detour.db")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = True
    cfg.background_tasks.max_steps = 4
    backend = SQLiteMemoryStore(tmp_path / "detour.db")
    await backend.initialize()
    missing = tmp_path / "missing.txt"
    valid = tmp_path / "input.txt"
    valid.write_text("hello", encoding="utf-8")
    router = _DetourRouter(cfg, missing, valid)
    skills = _RecordingSkillManager()
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts",
        skill_manager=skills,
    )
    try:
        record = await runner.submit(
            title="detour",
            goal_prompt="先读缺失文件，再读正确文件",
            source_session_id="s1",
            packs=["doc_office"],
            mandate={"writable_paths": [str(tmp_path)], "max_steps": 4},
        )
        for _ in range(100):
            current = await runner.get_task(record.task_id)
            if current is not None and current.status == "completed":
                break
            await asyncio.sleep(0.05)
        current = await runner.get_task(record.task_id)
        assert current is not None and current.status == "completed"
        assert skills.pitfall_calls
        call = skills.pitfall_calls[-1]
        assert call["signal"] == "detour_success"
        assert call["pack_tags"] == ["doc_office"]
        assert any(
            step.status == "error" for step in call["trace"]
        )
    finally:
        await runner.shutdown()
        await backend.close()


async def test_pack_filter_min_score_and_pitfall_rendering(
    tmp_path: Path,
) -> None:
    store = await _store(tmp_path)
    await store.upsert_skill(
        MemorySkill(
            skill_id="doc_proc",
            name="发票核对流程",
            trigger_intent="核对发票",
            pack_tags_json=json.dumps(["doc_office"]),
        )
    )
    await store.upsert_skill(
        MemorySkill(
            skill_id="browser_proc",
            name="浏览器抓取流程",
            trigger_intent="抓取网页",
            pack_tags_json=json.dumps(["browser_auto"]),
        )
    )
    pitfall = MemorySkill(
        skill_id="pitfall_cache",
        name="不要误删缓存",
        trigger_intent="清理缓存时避免删除工作区外文件",
        steps_json=json.dumps(["只清理 workspace"]),
        kind="pitfall",
        anti_patterns_json=json.dumps(["不要 rm -rf ../"]),
        pack_tags_json=json.dumps(["dev_ops"]),
    )
    await store.upsert_skill(pitfall)

    manager = SkillManager(
        store,
        _DistillRouter({"action": "SKIP"}),
        SkillsConfig(auto_learn=True, min_score=0.0),
    )
    assert [s.skill_id for s in await manager.recall_skills(
        "流程", allowed_packs=["doc_office"]
    )] == ["doc_proc"]
    assert await manager.recall_skills(
        "流程", allowed_packs=["web_research"]
    ) == []
    # anti_patterns must be searchable through FTS.
    assert [
        s.skill_id
        for s in await manager.recall_skills(
            "rm -rf", allowed_packs=["dev_ops"]
        )
    ] == ["pitfall_cache"]

    strict = SkillManager(
        store,
        _DistillRouter({"action": "SKIP"}),
        SkillsConfig(auto_learn=True, min_score=0.99),
    )
    assert await strict.recall_skills("流程") == []

    bundle = await build_worker_context(
        goal_prompt="清理缓存时不要误删",
        backend=store,
        skill_manager=manager,
        allowed_packs=["dev_ops"],
    )
    assert "【历史踩坑提醒】" in bundle.text
    assert "不要 rm -rf ../" in bundle.text
    assert "pitfall_cache" in bundle.injected_skill_ids
    await store.close()
