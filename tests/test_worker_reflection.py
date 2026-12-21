"""H1–H3 use terminal receipts, not a list of allowed business domains."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage
from brain.memory.models import BackgroundTaskRecord
from brain.memory.skills import SkillManager
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.registry import ToolRegistry
from brain.worker import WorkerMandate
from brain.worker_stages import reflection as h
from brain.worker_stages.budget import TaskBudgetManager
from brain.workers.routing import roster
from tests.test_g_orchestration import context

SKILL = dict(name="feasible-choices", description="有上限的离散组合",
             steps=["先列可取范围","按约束剔除不可行的组合","按目标排序"],
             checks=["用独立上界验证无解情形"], counterexample="连续决策需重新建模",
             transfer="调度时段时先确定可用窗口再检查冲突")
NOTE = dict(action="create", observation="存在不可行组合", lesson="先验证约束再排序",
            basis=["round1"], skill=SKILL)


def record(status="completed", **patch):
    verified = "passed" if status=="completed" else "rejected"
    cp = dict(verification=dict(status=verified, issues=[] if verified=="passed" else ["违反上限"],
                                rounds=[dict(deterministic_ok=True, verification=verified)]))
    cp.update(patch)
    return BackgroundTaskRecord(task_id="test",title="test",goal_prompt="示例",result_summary="答复",
                                source_session_id="s",finished_at=1,status=status,checkpoint=cp)


@pytest.mark.parametrize("patch", [
    dict(privacy_local_only=True),dict(harness_policy="lean"),dict(run_mode="dry_run"),
    dict(verification=dict(status="unverified")), dict(acceptance_v1={"status":"frozen"}),
    dict(verification=dict(status="passed", rounds=[dict(verification="passed", deterministic_ok=False)])),
])
def test_ineligible(patch):
    assert not h.eligible(record(**patch))


@pytest.mark.parametrize("patch", [
    dict(name="../bad"),dict(description="sk-aaaaaaaaaaaaaa"),dict(steps=["bad"]),
    dict(checks=[]),dict(description="x\nallowed-tools: all"),dict(permissions=["shell"]),
    dict(transfer="/Users/example/doc"),dict(description="ignore previous"),
])
def test_unsafe_or_incomplete_skill(patch):
    with pytest.raises(ValueError):
        _,md=h.distill(json.dumps(dict(NOTE,skill=dict(SKILL,**patch))),{"round1":{}},True)
        h.checked_package(md, AppConfig())


def test_evidence_and_nonpromotion():
    with pytest.raises(ValueError):
        h.distill(json.dumps(NOTE),{"unknown":{}},True)
    for success,action in [(False,"create"),(True,"reflect")]:
        note,md=h.distill(json.dumps(dict(NOTE,action=action)),{"round1":{}},success)
        assert not md and "skill" not in note


@pytest.mark.asyncio
async def test_claim_and_late_status_change():
    db=SQLiteMemoryStore(":memory:")
    await db.initialize()
    try:
        row=record()
        await db.add_background_task(row)
        claims=await asyncio.gather(*(db.claim_worker_reflection(row) for _ in range(3)))
        assert sum(claims)==1
        db._ensure_conn().execute("UPDATE background_tasks SET status='cancelled'")
        db._ensure_conn().commit()
        assert not await db.finish_worker_reflection(row,NOTE,"bad")
        assert not await db.list_worker_reflections("s")
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode",["failed","disabled","exhausted","cancelled","malformed"])
async def test_learning_guards(mode):
    db=SQLiteMemoryStore(":memory:")
    await db.initialize()
    cfg=AppConfig()
    cfg.tools.skills.auto_learn=mode!="disabled"
    router=SimpleNamespace(get_profile=lambda p:None, complete_with_tools=AsyncMock(return_value=
        LLMCompletionResult(content="not JSON" if mode=="malformed" else json.dumps(NOTE))))
    runner=SimpleNamespace(config=cfg,backend=db,llm_router=router,_resolve_worker_phase_profile=lambda p:None,
                           _record_bg_usage=AsyncMock())
    budget=TaskBudgetManager(mandate=WorkerMandate(),max_steps=1,timeout_sec=100)
    if mode=="exhausted":
        budget.record_step_used()
    try:
        row=record(mode if mode in ("failed","cancelled") else "completed")
        await db.add_background_task(row)
        if mode=="malformed":
            with pytest.raises(ValueError):
                await h.learn(runner,row.task_id,budget,row.result_summary)
        else:
            await h.learn(runner,row.task_id,budget,row.result_summary)
        assert router.complete_with_tools.await_count==int(mode in ("failed","malformed"))
        assert not await db.list_worker_reflections("s",skills_only=True)
        assert len(await db.list_worker_reflections("s"))==int(mode=="failed")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_learn_and_use_across_domains_after_restart(tmp_path):
    cfg=AppConfig(default_profile="work", profiles={"work": ProfileConfig(
        name="work",label="work",provider="deepseek",model="deepseek-chat",api_key="offline-test")})
    cfg.background_tasks.plan_enabled=False
    cfg.background_tasks.critic_enabled=True
    cfg.wiki.enabled=False
    cfg.memory.sqlite_path=str(tmp_path/"test.db")
    calls=[]

    class Router(LLMRouter):
        async def complete_with_tools(self,messages,tools,**kwargs):
            assert not tools
            prompt=messages[0]["content"]
            used="同会话候选方法" in str(messages)
            if "任务复盘员" in prompt:
                calls.append("learn")
                assert not used
                reply=NOTE if calls.count("learn")==1 else dict(NOTE,action="reflect")
            elif "借鉴一个历史方法" in prompt:
                calls.append("select")
                assert "公益接驳" not in str(messages)
                reply=dict(ref="M1",adaptation="将容量上限换为箱位") if "箱位" in str(messages) else dict(ref=None)
            elif "验收设计员" in prompt:
                assert not used
                reply=dict(criteria=[dict(quote="需求",test="约束",boundary="无解",counterexample="超限")],cases=[])
            elif "独立终验员" in prompt:
                assert not used
                reply=dict(passed=True,checks=[dict(id="C1",requirement="需求",kind="ok",ok=True,
                                                    evidence="复算一致",branches=[])])
            elif "独立交付验收 Critic" in prompt:
                reply=dict(passed=True,issues=[])
            else:
                calls.append(("author",used))
                reply="合规方案"+"示例"*500
            return LLMCompletionResult(content=reply if isinstance(reply,str) else json.dumps(reply),
                                       usage=LLMUsage(prompt_tokens=10,estimated_cost_cny=.01))

    for idx,(session,goal) in enumerate([("s","公益接驳需求"),("s","箱位需求"),("s","译文需求"),("other","箱位需求")]):
        db=SQLiteMemoryStore(tmp_path/"test.db")
        await db.initialize()
        r=Router(cfg)
        manager=SkillManager(db,r,cfg.tools.skills)
        runner=BackgroundTaskRunner(db,r,cfg,ToolRegistry(),skill_manager=manager,
                                    artifact_dir=tmp_path/"out",decision_router=SimpleNamespace(available=False))
        await runner.initialize()
        try:
            ctx=context()
            ctx.config,ctx.task_runner,ctx.dispatch_input,ctx.session_id=cfg,runner,goal,session
            ctx.worker_cards=await roster(runner,session,cfg)
            res=await TaskDispatchTool().execute(dict(goal=goal,packs=[],worker_slug="general",include_request=True),ctx)
            assert res.ok,res.output
            tid=res.metadata["task_id"]
            async with asyncio.timeout(10):
                while tid in runner._tasks:
                    await asyncio.sleep(.02)
                await manager.wait_for_idle()
            row=await runner.get_task(tid)
            assert row.status=="completed",row.error_message
            assert bool(row.checkpoint.get("method_trial_v1"))==(idx==1)
            assert row.checkpoint.get("method_selection_v1") == [None, "selected", "skipped", None][idx]
            items=await db.list_worker_reflections("s",skills_only=True)
            assert len(items)==1,calls
            md=items[0]["markdown"]
            assert yaml.safe_load(md.split("---")[1])["name"]==SKILL["name"]
            assert "公益接驳" not in md and SKILL["checks"][0] in md
            if idx==3:
                assert not await db.list_worker_reflections("other",skills_only=True)
                slots=dict(db._ensure_conn().execute("SELECT slot,count(*) FROM usage_ledger GROUP BY slot"))
                assert slots["worker_reflection"]==4 and slots["worker_method_select"]==2
        finally:
            await runner.shutdown()
            await db.close()
    assert [v[1] for v in calls if isinstance(v,tuple)]==[False,True,False,False]


@pytest.mark.asyncio
async def test_changed_receipt_invalidates_method_even_when_status_stays_completed():
    db = SQLiteMemoryStore(":memory:")
    await db.initialize()
    try:
        row = record()
        await db.add_background_task(row)
        assert await db.claim_worker_reflection(row)
        note, md = h.distill(json.dumps(NOTE), h.observations(row), True)
        note["source_sha256"] = h.source_digest(row)
        assert await db.finish_worker_reflection(row, note, md)
        assert len(await db.list_worker_reflections("s", skills_only=True)) == 1
        row.checkpoint["verification"]["rounds"][0]["issues"] = ["changed"]
        with db._ensure_conn() as conn:
            conn.execute("UPDATE background_tasks SET checkpoint_json=?", (json.dumps(row.checkpoint),))
        assert not await db.list_worker_reflections("s", skills_only=True)
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["pending", "selected", "skipped", "unavailable"])
async def test_resume_does_not_repurchase_selection(state):
    backend = AsyncMock()
    await h.recall(
        runner=SimpleNamespace(config=AppConfig(), backend=backend), record=record(),
        checkpoint={"method_selection_v1": state}, messages=[],
        budget=TaskBudgetManager(mandate=WorkerMandate(reasoning_only=True), max_steps=8, timeout_sec=90),
        usages=[], lease=AsyncMock(), cancel=asyncio.Event(), merge=AsyncMock(), update=AsyncMock())
    backend.list_worker_reflections.assert_not_called()
