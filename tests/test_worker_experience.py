import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from brain.config import AppConfig
from brain.llm_router import LLMCompletionResult
from brain.memory.models import BackgroundTaskRecord
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.worker_stages import experience, exploration

LESSON = {"problem": "连续操作使结果超过边界", "test": "快速连续点击并检查边界和反向操作",
          "fix": "逐次更新前检查上下限，正常操作清除错误"}
STEP = {"action": "click", "target": "increase", "expect": {"num": "3"}}
CASE = {"name": "验证上限", "basis": "快速点击不超过五席", "experience": "E1",
        "steps": [dict(STEP, count=4, expect={"num": "5"})]}
SPEC = {"kind": "html", "required_text": ["选座"], "interactions": [STEP]}


def task(tid, *, source=None, session="s", status="completed"):
    final = {"status": "passed", "sha256": {"index.html": "verified"}}
    rounds = []
    cp = {"worker_slug": "general", "delivery_check": {"task_id": tid, "fixture": SPEC}}
    if source:
        cp["interaction_exploration"] = {"task_id": tid, "cases": [CASE], "experience_sources": {"E1": source},
                                          **exploration.binding(tid, SPEC)}
        final["exploration"] = {"status": "passed", "checks": ["ok"]*4, "cases": [CASE]}
    else:
        rounds.append({"round":1,"verification": "rejected", "delivery_check": {"status": "rejected", "issue": "越界"}})
        final["lessons"] = [dict(LESSON,round=1)]
    rounds.append({"verification": "passed", "deterministic_ok": True, "rework_count": int(not source),
                   "delivery_check": final})
    cp["verification"] = {"status": "passed", "rounds": rounds}
    return BackgroundTaskRecord(task_id=tid, title="trial", goal_prompt="不应注入的业务详情",
                                source_session_id=session, checkpoint=cp, status=status, finished_at=100.0)


@pytest.mark.asyncio
async def test_restart_scope_dedup_and_verified_usage(tmp_path):
    cfg = AppConfig()
    db = SQLiteMemoryStore(tmp_path/"test.db")
    await db.initialize()
    try:
        for tid, status in [("A","completed"), ("B","cancelled"), ("C","failed"), ("D","running")]:
            await db.add_background_task(task(tid, status=status))
            await db.save_worker_experience(tid, redact=str)
            await db.save_worker_experience(tid, redact=str)
    finally:
        await db.close()
    db = SQLiteMemoryStore(tmp_path/"test.db")
    await db.initialize()
    try:
        new = task("new", source="A:1")
        async def recall(row):
            return await experience.recall(db, cfg, row, row.checkpoint)
        hints = await recall(new)
        assert hints == [{"ref":"E1","source":"A:1","lesson":LESSON}]
        prompt = experience.insert_hints([{"role":"user","content":"选座"}], hints)
        assert "快速连续" in str(prompt) and "不应注入" not in str(prompt)
        assert not await recall(task("A"))
        assert not await recall(task("new", session="other"))
        for flag, value in [("worker_slug","other"), ("run_mode","dry_run"), ("privacy_local_only",True)]:
            row = task("Z")
            row.checkpoint[flag] = value
            assert not await recall(row)
        cfg.tools.skills.auto_learn = False
        assert not await recall(new)
        cfg.tools.skills.auto_learn = True
        for row in (new, task("cancel",source="A:1",status="cancelled"), task("other",source="A:1",session="other")):
            await db.add_background_task(row)
            for _ in range(2):
                await db.save_worker_experience(row.task_id, redact=str)
        rows = await db.list_worker_experiences("s","general","interactive_html")
        assert len(rows) == 1 and rows[0]["uses"] == 1
    finally:
        await db.close()


@pytest.mark.parametrize("invalid", ["no_repair","unverified","missing_hash","redacted","wrong_task","dry_run"])
def test_only_verified_repairs_become_lessons(invalid):
    cp = task("A").checkpoint
    rounds = cp["verification"]["rounds"]
    if invalid == "no_repair":
        rounds.pop(0)
    if invalid == "unverified":
        rounds[-1]["verification"] = "unverified"
    if invalid == "missing_hash":
        del rounds[-1]["delivery_check"]["sha256"]
    if invalid == "wrong_task":
        cp["delivery_check"]["task_id"] = "other"
    if invalid == "dry_run":
        cp["run_mode"] = "dry_run"
    result = experience.projection("A", cp, (lambda _: "***") if invalid=="redacted" else str)
    assert not result or not result[2]


@pytest.mark.parametrize("fault", ["no_citation", "no_checks", "wrong_case", "wrong_fixture", "failed"])
def test_candidate_is_not_use(fault):
    cp = task("Z",source="A:1").checkpoint
    result = cp["verification"]["rounds"][-1]["delivery_check"]["exploration"]
    if fault == "no_checks":
        result["checks"] = []
    if fault == "wrong_case":
        cp["interaction_exploration"]["cases"] = []
    if fault == "wrong_fixture":
        cp["interaction_exploration"]["fixture_sha256"] = "stale"
    if fault == "failed":
        result["status"] = "rejected"
    if fault == "no_citation":
        cp["interaction_exploration"]["experience_sources"] = {}
    assert not experience.projection("Z", cp, str)[3]


@pytest.mark.asyncio
@pytest.mark.parametrize("ref", ["E1","E2",None])
async def test_model_may_ignore_experience_and_cannot_invent_sources(ref):
    case = dict(CASE, experience=ref)
    model = SimpleNamespace(complete_with_tools=AsyncMock(return_value=LLMCompletionResult(
        content=json.dumps({"cases":[case]}))))
    cases = await exploration.design(model, None, "选座", SPEC,
        {"increase":{"tag":"button"},"num":{"tag":"p"}},str,AsyncMock(),2,
        experiences=[{"ref":"E1",**LESSON}])
    assert cases[0].get("experience") == ("E1" if ref == "E1" else None)
    assert "快速连续" in str(model.complete_with_tools.call_args)


@pytest.mark.asyncio
async def test_distinct_verified_failures_do_not_erase_each_other(tmp_path):
    row = task("A")
    rounds = row.checkpoint["verification"]["rounds"]
    rounds.insert(1, {"round":2,"verification":"rejected","delivery_check":{"status":"rejected","issue":"配色"}})
    rounds[-1]["rework_count"] = 2
    lessons = rounds[-1]["delivery_check"]["lessons"]
    lessons.extend([dict(LESSON, round=1), dict(LESSON,round=2,problem="暗色按钮对比度不足"),
                    dict(LESSON,round=3), dict(LESSON,round=False)])
    db = SQLiteMemoryStore(tmp_path/"lessons.db")
    await db.initialize()
    try:
        await db.add_background_task(row)
        await db.save_worker_experience("A", redact=str)
        rows = await db.list_worker_experiences("s","general","interactive_html")
        assert [r["source"] for r in rows] == ["A:1","A:2"]
        assert rows[1]["lesson"]["problem"] == "暗色按钮对比度不足"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_generated_empty_message_preserves_explicit_hidden_contract():
    from brain.worker_stages.interaction import _read_outputs, validate_steps

    steps = [dict(STEP, expect={"hint": ""})]
    validate_steps(steps, exploratory=True)
    with pytest.raises(ValueError):
        validate_steps(steps)
    with pytest.raises(ValueError):
        validate_steps([dict(STEP, expect={"hint": " "})], exploratory=True)
    for actual in (None, "", "越界"):
        probe = SimpleNamespace(run=AsyncMock(side_effect=lambda *_: {"hint": actual}))
        assert await _read_outputs(probe, {"hint": ""}, True) == {"hint": actual or ""}
        assert await _read_outputs(probe, {"hint": None}, True) == {"hint": actual}
