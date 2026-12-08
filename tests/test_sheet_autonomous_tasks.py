from __future__ import annotations

import asyncio
import copy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest

from brain.memory.models import BackgroundTaskRecord, ScheduledTaskRecord
from brain.scheduler import compute_next_run_at
from brain.sheet.store import SheetStore, SheetStoreError
from brain.sheet.task_state import (
    RUNNABLE_TASK_STATUSES,
    can_user_transition_task_status,
    validate_task_status_transition,
)
from brain.sheet.task_executor import SheetTaskExecutor, sanitize_public_error
from brain.sheet.task_schedule_sync import (
    cancel_sheet_schedules,
    parse_human_schedule,
    sync_sheet_schedules,
)
from brain.sheet.task_template import (
    TASK_SHEET_PRESET,
    build_autonomous_task_table_payload,
    is_autonomous_task_table,
)
from brain.tools.sheet.task_sheet_tools import SheetRunRowTaskTool


class _FakeMemoryBackend:
    def __init__(self) -> None:
        self.tasks: Dict[str, ScheduledTaskRecord] = {}

    async def add_scheduled_task(self, task: ScheduledTaskRecord) -> ScheduledTaskRecord:
        self.tasks[task.task_id] = task
        return task

    async def list_scheduled_tasks(self, *, status: Optional[str] = "active", limit: int = 50):
        items = list(self.tasks.values())
        if status is not None:
            items = [t for t in items if t.status == status]
        return items[:limit]

    async def update_scheduled_task(
        self,
        task_id: str,
        *,
        status: Optional[str] = None,
        next_run_at: Optional[float] = None,
        last_run_at: Optional[float] = None,
        title: Optional[str] = None,
        schedule_kind: Optional[str] = None,
        schedule_expr: Optional[str] = None,
        payload_json: Optional[str] = None,
    ):
        rec = self.tasks.get(task_id)
        if rec is None:
            return None
        if status is not None:
            rec.status = status
        if next_run_at is not None:
            rec.next_run_at = next_run_at
        if last_run_at is not None:
            rec.last_run_at = last_run_at
        if title is not None:
            rec.title = title
        if schedule_kind is not None:
            rec.schedule_kind = schedule_kind
        if schedule_expr is not None:
            rec.schedule_expr = schedule_expr
        if payload_json is not None:
            rec.payload_json = payload_json
        return rec


class _FakeTaskRunner:
    def __init__(self, *, submit_delay: float = 0.0, cancel_ok: bool = True) -> None:
        self.records: Dict[str, BackgroundTaskRecord] = {}
        self.counter = 0
        self.submit_delay = submit_delay
        self.cancel_ok = cancel_ok
        self.sheet_task_executor: Optional[SheetTaskExecutor] = None

    async def submit(self, *, title: str, goal_prompt: str, source_session_id: str = "", origin: str = ""):
        if self.submit_delay > 0:
            await asyncio.sleep(self.submit_delay)
        self.counter += 1
        tid = f"bg_test_{self.counter}"
        rec = BackgroundTaskRecord(
            task_id=tid,
            title=title,
            goal_prompt=goal_prompt,
            source_session_id=source_session_id,
            status="queued",
            origin=origin,
        )
        self.records[tid] = rec
        return rec

    async def get_task(self, task_id: str) -> Optional[BackgroundTaskRecord]:
        return self.records.get(task_id)

    async def cancel(self, task_id: str):
        if not self.cancel_ok:
            return False, "Task already finishing /Users/secret/path"
        rec = self.records.get(task_id)
        if rec:
            rec.status = "cancelled"
        return True, "cancelled"


def _create_task_table(tmp_path: Path, title: str = "AI 任务板"):
    store = SheetStore(tmp_path / "sheets")
    empty = store.create_empty_table(title)
    payload = build_autonomous_task_table_payload(title)
    table = store.save_table(empty.path, payload, base_revision=empty.revision)
    return store, table


def test_parse_human_schedule_and_weekly_compute():
    assert parse_human_schedule("每 30 分钟") == ("interval", "30m")
    assert parse_human_schedule("每天 09:00") == ("daily", "09:00")
    assert parse_human_schedule("工作日 09:30") == ("weekly", "weekdays 09:30")
    assert parse_human_schedule("每周一、三、五 18:00") == ("weekly", "mon,wed,fri 18:00")
    assert parse_human_schedule("一次性 2026-12-08 10:00") == ("once", "2026-12-08T10:00")

    # 2026-12-07 is Monday 08:00 -> next weekdays 09:30 is same day 09:30
    mon_morning = datetime(2026, 12, 7, 8, 0, 0).timestamp()
    nxt = compute_next_run_at("weekly", "weekdays 09:30", now=mon_morning)
    assert nxt is not None
    dt = datetime.fromtimestamp(nxt)
    assert (dt.year, dt.month, dt.day, dt.hour, dt.minute) == (2026, 12, 7, 9, 30)


@pytest.mark.asyncio
async def test_schedule_sync_and_cancel_lifecycle(tmp_path: Path):
    store = SheetStore(tmp_path / "sheets")
    empty = store.create_empty_table("任务总控")
    payload = build_autonomous_task_table_payload("任务总控")
    payload["rows"][0]["schedule_enabled"] = True
    table = store.save_table(empty.path, payload, base_revision=empty.revision)
    assert is_autonomous_task_table(table)
    assert table.raw["metadata"]["preset"] == TASK_SHEET_PRESET

    backend = _FakeMemoryBackend()
    res1 = await sync_sheet_schedules(backend, table, table.path)
    assert res1["active"] == 1
    assert res1["cancelled"] == 0
    active_list = await backend.list_scheduled_tasks(status="active")
    assert len(active_list) == 1

    # Simulate scheduler advancing next_run_at; unchanged rule sync MUST NOT clobber it
    advanced_ts = active_list[0].next_run_at + 86400.0
    active_list[0].next_run_at = advanced_ts
    res_same = await sync_sheet_schedules(backend, table, table.path)
    assert res_same["active"] == 1
    assert active_list[0].next_run_at == advanced_ts

    # Turn off schedule checkbox -> cancels existing SQLite schedule idempotently
    raw2 = dict(table.raw)
    raw2["rows"][0]["schedule_enabled"] = False
    table2 = store.save_table(table.path, raw2, base_revision=table.revision)
    res2 = await sync_sheet_schedules(backend, table2, table2.path)
    assert res2["active"] == 0
    assert res2["cancelled"] == 1

    # Re-enable then delete table -> cancels all schedules for sheet
    raw3 = dict(table2.raw)
    raw3["rows"][0]["schedule_enabled"] = True
    table3 = store.save_table(table2.path, raw3, base_revision=table2.revision)
    await sync_sheet_schedules(backend, table3, table3.path)
    cancelled = await cancel_sheet_schedules(backend, table3.path)
    assert cancelled == 1


@pytest.mark.asyncio
async def test_task_executor_trigger_reentry_and_livedoc_writeback(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)

    try:
        r1 = await executor.trigger_row(table.path, "row_1", trigger="manual")
        assert r1["ok"] is True
        bg_id = r1["bg_task_id"]

        # Re-entry while queued/running must be rejected
        r_dup = await executor.trigger_row(table.path, "row_1", trigger="schedule")
        assert r_dup["ok"] is False
        assert r_dup["already_running"] is True

        # Simulate completion and wait for watcher writeback
        runner.records[bg_id].status = "completed"
        runner.records[bg_id].result_summary = "已完成今日工作区进展梳理，发现 2 项高优事项。"
        await asyncio.sleep(0.8)

        updated = store.read_table(table.path)
        row1 = next(r for r in updated.rows if r["row_id"] == "row_1")
        assert row1["status"] == "待审阅"
        assert "[[docs/" in row1["output_doc"]
        assert "高优事项" in row1["last_summary"]
        assert row1["_task_meta"]["run_count"] == 1
        assert len(row1["_task_meta"]["history"]) == 1

        # Generated LiveDoc file exists on disk
        rel_doc = row1["_task_meta"]["history"][0]["output_doc"]
        assert (tmp_path / rel_doc).is_file()
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_concurrent_trigger_is_atomic(tmp_path: Path):
    _, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner(submit_delay=0.05)
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)

    try:
        r1, r2 = await asyncio.gather(
            executor.trigger_row(table.path, "row_1", trigger="manual"),
            executor.trigger_row(table.path, "row_1", trigger="schedule"),
        )
        ok_results = [r for r in (r1, r2) if r.get("ok")]
        dup_results = [r for r in (r1, r2) if r.get("already_running")]
        assert len(ok_results) == 1
        assert len(dup_results) == 1
        assert runner.counter == 1
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_cancel_atomicity_and_terminal_guard(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)

    try:
        r1 = await executor.trigger_row(table.path, "row_1", trigger="manual")
        assert r1["ok"] is True
        bg_id = r1["bg_task_id"]

        # Cancelling an active queued task succeeds and resets row status to 待办
        c_ok = await executor.cancel_row(table.path, "row_1")
        assert c_ok["ok"] is True
        after_cancel = store.read_table(table.path)
        row1 = next(r for r in after_cancel.rows if r["row_id"] == "row_1")
        assert row1["status"] == "待办"
        assert row1["_task_meta"]["active_bg_task_id"] == ""

        # Start a second run, let it finish, then cancel MUST refuse and preserve output
        r2 = await executor.trigger_row(table.path, "row_1", trigger="manual")
        assert r2["ok"] is True
        bg_id2 = r2["bg_task_id"]
        runner.records[bg_id2].status = "completed"
        runner.records[bg_id2].result_summary = "第二轮已完成结果"
        await asyncio.sleep(0.8)

        c_late = await executor.cancel_row(table.path, "row_1")
        assert c_late["ok"] is False
        after_late = store.read_table(table.path)
        row1_late = next(r for r in after_late.rows if r["row_id"] == "row_1")
        assert row1_late["status"] == "待审阅"
        assert "[[docs/" in row1_late["output_doc"]
        assert bg_id != bg_id2
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_cancel_respects_runner_failure_and_sanitizes_error(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner(cancel_ok=False)
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)

    try:
        r1 = await executor.trigger_row(table.path, "row_1", trigger="manual")
        assert r1["ok"] is True
        bg_id = r1["bg_task_id"]

        c_fail = await executor.cancel_row(table.path, "row_1")
        assert c_fail["ok"] is False
        assert "/Users/secret" not in str(c_fail.get("error", ""))

        # Active ownership must remain intact when runner.cancel() returns False
        table_now = store.read_table(table.path)
        row1 = next(r for r in table_now.rows if r["row_id"] == "row_1")
        assert row1["_task_meta"]["active_bg_task_id"] == bg_id
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_stale_watcher_cannot_overwrite_newer_run(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)

    try:
        r1 = await executor.trigger_row(table.path, "row_1", trigger="manual")
        bg_old = r1["bg_task_id"]
        await executor.cancel_row(table.path, "row_1")

        r2 = await executor.trigger_row(table.path, "row_1", trigger="manual")
        bg_new = r2["bg_task_id"]
        assert bg_old != bg_new

        # Simulate stale watcher trying to finalize bg_old after bg_new took ownership
        stale_rec = BackgroundTaskRecord(
            task_id=bg_old,
            title="stale",
            goal_prompt="stale",
            status="failed",
            error_message="stale failure",
        )
        await executor._finalize_row(
            sheet_path=table.path,
            row_id="row_1",
            row_title="stale",
            rec=stale_rec,
            trigger="manual",
            started_at=100.0,
        )

        after = store.read_table(table.path)
        row1 = next(r for r in after.rows if r["row_id"] == "row_1")
        assert row1["_task_meta"]["active_bg_task_id"] == bg_new
        assert row1["status"] in ("排队中", "执行中")
        assert len(row1["_task_meta"]["history"]) == 0
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_malformed_task_meta_is_tolerated(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    raw = dict(table.raw)
    raw["rows"][0]["_task_meta"] = {"run_count": "not-an-int", "history": "oops"}
    table = store.save_table(table.path, raw, base_revision=table.revision)

    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)

    try:
        hist = await executor.get_row_history(table.path, "row_1")
        assert hist["ok"] is True
        assert hist["run_count"] == 0
        assert hist["history"] == []

        r1 = await executor.trigger_row(table.path, "row_1", trigger="manual")
        assert r1["ok"] is True
        bg_id = r1["bg_task_id"]
        runner.records[bg_id].status = "completed"
        runner.records[bg_id].result_summary = "容错完成"
        await asyncio.sleep(0.8)

        hist2 = await executor.get_row_history(table.path, "row_1")
        assert hist2["run_count"] == 1
        assert len(hist2["history"]) == 1
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_artifact_path_boundary_and_error_sanitization(tmp_path: Path):
    wiki_root = tmp_path / "wiki"
    wiki_root.mkdir()
    outside_secret = tmp_path / "outside_secret.md"
    outside_secret.write_text("TOP SECRET OUTSIDE WIKI", encoding="utf-8")

    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=wiki_root, task_runner=runner)

    rec = BackgroundTaskRecord(
        task_id="bg_path_test",
        title="t",
        goal_prompt="g",
        status="completed",
        artifact_path=str(outside_secret),
        result_summary="安全摘要内容",
    )
    body = executor._load_report_body(rec, rec.result_summary)
    assert "TOP SECRET OUTSIDE WIKI" not in body
    assert "安全摘要内容" in body

    sanitized = sanitize_public_error(
        "RuntimeError: failed reading /Users/alice/.ssh/id_rsa with token=abc"
    )
    assert "/Users/alice" not in sanitized


def test_sanitize_public_error_fails_closed_when_redaction_breaks():
    def broken_redact(_value: str) -> str:
        raise RuntimeError("redactor failed")

    assert sanitize_public_error("token=super-secret", redact=broken_redact) == "操作未能完成，请稍后重试。"


@pytest.mark.asyncio
async def test_unpersisted_trigger_compensates_background_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)

    async def fail_write(*_args, **_kwargs):
        return False

    monkeypatch.setattr(executor, "_update_row_fields", fail_write)
    result = await executor.trigger_row(table.path, "row_1", trigger="manual")
    assert result["ok"] is False
    assert runner.records[result["bg_task_id"]].status == "cancelled"
    await executor.shutdown()


@pytest.mark.asyncio
async def test_artifact_symlink_to_sensitive_path_is_rejected(tmp_path: Path):
    wiki_root = tmp_path / "wiki"
    sensitive_dir = wiki_root / ".ssh"
    sensitive_dir.mkdir(parents=True)
    secret = sensitive_dir / "secret.md"
    secret.write_text("TOP SECRET", encoding="utf-8")
    link = wiki_root / "report.md"
    link.symlink_to(secret)

    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=wiki_root, task_runner=runner)
    rec = BackgroundTaskRecord(
        task_id="bg_symlink",
        title="t",
        goal_prompt="g",
        status="completed",
        artifact_path=str(link),
        result_summary="安全摘要",
    )
    assert executor._load_report_body(rec, rec.result_summary) == "安全摘要"
    await executor.shutdown()


@pytest.mark.asyncio
async def test_completed_once_schedule_is_not_reactivated_and_past_once_is_invalid(tmp_path: Path):
    store = SheetStore(tmp_path / "sheets")
    empty = store.create_empty_table("一次性任务")
    payload = build_autonomous_task_table_payload("一次性任务")
    payload["rows"][0]["schedule_enabled"] = True
    payload["rows"][0]["schedule_expr"] = "一次性 2099-01-01 09:00"
    table = store.save_table(empty.path, payload, base_revision=empty.revision)
    backend = _FakeMemoryBackend()

    first = await sync_sheet_schedules(backend, table, table.path, now=datetime(2026, 12, 8, 8, 0).timestamp())
    assert first["active"] == 1
    scheduled = next(iter(backend.tasks.values()))
    scheduled.status = "completed"
    original_next = scheduled.next_run_at

    second = await sync_sheet_schedules(backend, table, table.path, now=datetime(2026, 12, 8, 8, 1).timestamp())
    assert second["active"] == 0
    assert scheduled.status == "completed"
    assert scheduled.next_run_at == original_next

    raw = dict(table.raw)
    raw["rows"][0]["schedule_expr"] = "一次性 2026-12-08 07:00"
    past = store.save_table(table.path, raw, base_revision=table.revision)
    third = await sync_sheet_schedules(backend, past, past.path, now=datetime(2026, 12, 8, 8, 2).timestamp())
    assert third["invalid"] == ["row_1"]


def test_user_task_status_transition_matrix():
    allowed = {
        ("待审阅", "已完成"),
        ("待审阅", "待办"),
        ("失败", "待办"),
    }
    statuses = ["待办", "排队中", "执行中", "待审阅", "已完成", "失败"]
    for source in statuses:
        for target in statuses:
            assert can_user_transition_task_status(source, target) is ((source, target) in allowed)
    assert RUNNABLE_TASK_STATUSES == {"待办", "失败", "待审阅"}


def test_store_rejects_illegal_status_writes_and_allows_review_flow(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    raw = dict(table.raw)
    raw["rows"][0]["status"] = "执行中"
    raw["rows"][0]["_task_meta"] = {"active_bg_task_id": "bg_active"}
    table = store.save_table(table.path, raw, base_revision=table.revision, allow_task_status_transition=True)

    invalid = copy.deepcopy(table.raw)
    invalid["rows"][0]["status"] = "待办"
    with pytest.raises(SheetStoreError, match="请先停止"):
        store.save_table(table.path, invalid, base_revision=table.revision)

    direct_run = copy.deepcopy(table.raw)
    direct_run["rows"][0]["status"] = "待办"
    direct_run["rows"][0].pop("_task_meta", None)
    table = store.save_table(table.path, direct_run, base_revision=table.revision, allow_task_status_transition=True)
    direct_run["rows"][0]["status"] = "执行中"
    with pytest.raises(SheetStoreError, match="运行按钮"):
        store.save_table(table.path, direct_run, base_revision=table.revision)

    review = copy.deepcopy(table.raw)
    review["rows"][0]["status"] = "待审阅"
    table = store.save_table(table.path, review, base_revision=table.revision, allow_task_status_transition=True)
    approved = copy.deepcopy(table.raw)
    approved["rows"][0]["status"] = "已完成"
    table = store.save_table(table.path, approved, base_revision=table.revision)
    assert table.rows[0]["status"] == "已完成"

    regress = copy.deepcopy(table.raw)
    regress["rows"][0]["status"] = "待办"
    with pytest.raises(SheetStoreError, match="终态"):
        store.save_table(table.path, regress, base_revision=table.revision)

    new_running = copy.deepcopy(table.raw)
    new_running["rows"].append({"row_id": "row_3", "title": "新任务", "prompt": "x", "status": "执行中"})
    with pytest.raises(SheetStoreError, match="新建自主任务"):
        store.save_table(table.path, new_running, base_revision=table.revision)


def test_validate_task_status_transition_protects_active_ownership(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    raw = dict(table.raw)
    raw["rows"][0]["status"] = "执行中"
    raw["rows"][0]["_task_meta"] = {"active_bg_task_id": "bg_1"}
    current = store.save_table(table.path, raw, base_revision=table.revision, allow_task_status_transition=True).raw
    candidate = dict(current)
    candidate["rows"] = [dict(row) for row in current["rows"]]
    candidate["rows"][0]["_task_meta"] = {"active_bg_task_id": "bg_2"}
    with pytest.raises(SheetStoreError, match="所有权"):
        validate_task_status_transition(current, candidate)


@pytest.mark.asyncio
async def test_trigger_rejects_completed_and_allows_failed_retry(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    raw = dict(table.raw)
    raw["rows"][0]["status"] = "已完成"
    table = store.save_table(table.path, raw, base_revision=table.revision, allow_task_status_transition=True)
    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)
    try:
        rejected = await executor.trigger_row(table.path, "row_1")
        assert rejected["ok"] is False
        assert runner.counter == 0

        raw = dict(table.raw)
        raw["rows"][0]["status"] = "失败"
        table = store.save_table(table.path, raw, base_revision=table.revision, allow_task_status_transition=True)
        retried = await executor.trigger_row(table.path, "row_1")
        assert retried["ok"] is True
        assert runner.counter == 1
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_schedule_sync_skips_completed_tasks(tmp_path: Path):
    store = SheetStore(tmp_path / "sheets")
    empty = store.create_empty_table("终态任务")
    payload = build_autonomous_task_table_payload("终态任务")
    payload["rows"][0]["schedule_enabled"] = True
    payload["rows"][0]["status"] = "已完成"
    table = store.save_table(empty.path, payload, base_revision=empty.revision, allow_task_status_transition=True)
    backend = _FakeMemoryBackend()
    result = await sync_sheet_schedules(backend, table, table.path)
    assert result["active"] == 0
    assert backend.tasks == {}


@pytest.mark.asyncio
async def test_history_reconciles_terminal_run_after_watcher_loss(tmp_path: Path):
    store, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)
    try:
        result = await executor.trigger_row(table.path, "row_1")
        bg_id = result["bg_task_id"]
        watcher = executor._watchers.pop(f"{table.path}::row_1", None)
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        runner.records[bg_id].status = "cancelled"

        history = await executor.get_row_history(table.path, "row_1")
        assert history["run_count"] == 1
        assert history["history"][0]["status"] == "cancelled"
        updated = store.read_table(table.path)
        row1 = next(row for row in updated.rows if row["row_id"] == "row_1")
        assert row1["status"] == "待办"
        assert row1["_task_meta"]["active_bg_task_id"] == ""
    finally:
        await executor.shutdown()


@pytest.mark.asyncio
async def test_run_row_task_tool_uses_shared_executor(tmp_path: Path):
    _, table = _create_task_table(tmp_path)
    runner = _FakeTaskRunner()
    executor = SheetTaskExecutor(wiki_root=tmp_path, task_runner=runner)
    runner.sheet_task_executor = executor

    ctx = SimpleNamespace(
        config=SimpleNamespace(
            wiki=SimpleNamespace(root_dir=str(tmp_path)),
            redact_secrets=lambda s: s,
        ),
        task_runner=runner,
        session_id="sess_test",
    )
    tool = SheetRunRowTaskTool()
    try:
        res1 = await tool.execute({"sheet_path": table.path, "row_id": "row_1"}, ctx)
        assert res1.ok is True
        # Second trigger through the same shared executor must see active lock and reject
        res2 = await tool.execute({"sheet_path": table.path, "row_id": "row_1"}, ctx)
        assert res2.ok is False
        assert res2.metadata.get("already_running") is True
        assert runner.counter == 1
    finally:
        await executor.shutdown()
