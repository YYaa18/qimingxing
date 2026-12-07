from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, List, Optional

from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.app.routes._deps import RouteDeps
from brain.app.routes.skills import build_skills_router
from brain.app.routes.tasks import build_tasks_router
from brain.config import AppConfig
from brain.memory.models import (
    BackgroundTaskRecord,
    MemorySkill,
    ScheduledTaskRecord,
)
from brain.memory.sqlite_store import SQLiteMemoryStore


class _TaskRunnerStub:
    def __init__(self, record: BackgroundTaskRecord) -> None:
        self.record = record

    async def list_tasks(
        self, *, status: Optional[str] = None, limit: int = 20
    ) -> List[BackgroundTaskRecord]:
        return [self.record]

    def active_count(self) -> int:
        return 0

    async def cancel(self, task_id: str) -> tuple[bool, str]:
        return False, "未找到任务"


def _client(tmp_path: Path, runner: Any) -> tuple[TestClient, SQLiteMemoryStore]:
    backend = SQLiteMemoryStore(tmp_path / "memory.db")
    asyncio.run(backend.initialize())
    app = FastAPI()
    deps = RouteDeps(
        hub=None,
        config=AppConfig(),
        model_store=None,
        mcp=None,
        oauth=None,
        backend=backend,
        task_runner=runner,
        loopback_hosts={"testclient"},
        settings_config_path=None,
        config_injected=True,
        desktop_command_runner=None,
        probe_transport=None,
    )
    app.include_router(build_skills_router(deps=deps))
    app.include_router(build_tasks_router(deps=deps))
    return TestClient(app), backend


def test_skills_api_list_toggle_delete(tmp_path: Path) -> None:
    record = BackgroundTaskRecord(
        task_id="task_api",
        title="t",
        goal_prompt="g",
        checkpoint={"rework_count": 2, "sandbox_used": True},
        watchdog_state={"block_reason": "沙箱越界", "last_reason": "无进展"},
    )
    client, backend = _client(tmp_path, _TaskRunnerStub(record))
    try:
        asyncio.run(
            backend.upsert_skill(
                MemorySkill(
                    skill_id="skill_pitfall",
                    name="发票核对",
                    trigger_intent="含税与未税并存",
                    kind="pitfall",
                    anti_patterns_json='["不要直接相加"]',
                    pack_tags_json='["doc_office"]',
                )
            )
        )
        asyncio.run(
            backend.upsert_skill(
                MemorySkill(
                    skill_id="skill_proc",
                    name="周报流程",
                    trigger_intent="每周五",
                    kind="procedure",
                )
            )
        )

        listed = client.get("/api/skills")
        assert listed.status_code == 200
        body = listed.json()
        assert body["auto_learn"] is True
        assert {item["skill_id"] for item in body["items"]} == {
            "skill_pitfall",
            "skill_proc",
        }
        pitfall = next(
            item for item in body["items"] if item["skill_id"] == "skill_pitfall"
        )
        assert pitfall["kind"] == "pitfall"
        assert pitfall["anti_patterns"] == ["不要直接相加"]
        assert pitfall["pack_tags"] == ["doc_office"]

        disabled = client.post(
            "/api/skills/skill_pitfall/toggle", json={"enabled": False}
        )
        assert disabled.status_code == 200
        assert disabled.json()["enabled"] is False
        assert disabled.json()["item"]["status"] == "deprecated"

        deleted = client.delete("/api/skills/skill_proc")
        assert deleted.status_code == 200
        assert client.delete("/api/skills/skill_proc").status_code == 404

        after = client.get("/api/skills").json()["items"]
        assert [item["skill_id"] for item in after] == ["skill_pitfall"]
    finally:
        asyncio.run(backend.close())


def test_scheduled_tasks_api_list_toggle_cancel(tmp_path: Path) -> None:
    record = BackgroundTaskRecord(task_id="task_api", title="t", goal_prompt="g")
    client, backend = _client(tmp_path, _TaskRunnerStub(record))
    try:
        asyncio.run(
            backend.add_scheduled_task(
                ScheduledTaskRecord(
                    task_id="sched_1",
                    title="每日复盘",
                    task_type="reminder",
                    schedule_kind="daily",
                    schedule_expr="每日 22:00",
                    next_run_at=time.time() + 3600,
                )
            )
        )
        listed = client.get("/api/scheduled_tasks")
        assert listed.status_code == 200
        tasks = listed.json()["tasks"]
        assert len(tasks) == 1
        assert tasks[0]["task_id"] == "sched_1"
        assert tasks[0]["schedule_expr"] == "每日 22:00"

        paused = client.post("/api/scheduled_tasks/sched_1/toggle")
        assert paused.status_code == 200
        assert paused.json()["enabled"] is False
        assert paused.json()["task"]["status"] == "paused"

        resumed = client.post(
            "/api/scheduled_tasks/sched_1/toggle", json={"enabled": True}
        )
        assert resumed.status_code == 200
        assert resumed.json()["task"]["status"] == "active"

        cancelled = client.delete("/api/scheduled_tasks/sched_1")
        assert cancelled.status_code == 200
        assert cancelled.json()["task"]["status"] == "cancelled"
        assert client.delete("/api/scheduled_tasks/missing").status_code == 404
    finally:
        asyncio.run(backend.close())


def test_tasks_api_exposes_phase_telemetry_and_block_reason(tmp_path: Path) -> None:
    record = BackgroundTaskRecord(
        task_id="task_phase",
        title="数据分析",
        goal_prompt="分析",
        status="failed",
        progress_pct=92,
        checkpoint={
            "rework_count": 2,
            "sandbox_used": True,
            "wiki_topic_path": "topics/data.md",
            "wiki_topic_title": "数据分析",
            "harness_policy": "lean",
            "harness_visible_tools": ["doc_generate", "memory_search"],
            "injected_skill_ids": [],
        },
        watchdog_state={
            "block_reason": "全局超时未获进展",
            "last_reason": "连续重复同一工具",
        },
    )
    client, backend = _client(tmp_path, _TaskRunnerStub(record))
    try:
        response = client.get("/api/tasks")
        assert response.status_code == 200
        item = response.json()["tasks"][0]
        assert item["rework_count"] == 2
        assert item["sandbox_used"] is True
        assert item["block_reason"] == "全局超时未获进展"
        assert item["watchdog_reason"] == "连续重复同一工具"
        assert item["wiki_topic_path"] == "topics/data.md"
        assert item["harness_policy"] == "lean"
        assert item["harness_visible_tools"] == ["doc_generate", "memory_search"]
        assert item["injected_skill_ids"] == []
    finally:
        asyncio.run(backend.close())
