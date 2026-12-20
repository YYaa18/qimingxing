import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMUsage
from brain.memory.models import UsageLedgerRecord
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.tools.executor import _analysis_preflight
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.worker import WorkerMandate
from brain.worker_stages.budget import TaskBudgetManager
from brain.worker_stages.consult import consult
from brain.workers.routing import roster, prompt
from brain.workers.spec import WorkerSpec
from tests.test_g_orchestration import context
from tests.test_worker_experience import task


def spec(slug, enabled=True):
    return WorkerSpec(identity={"slug":slug, "name":slug, "enabled":enabled})


def catalog():
    items = [spec("finance"),spec("reviewer"),spec("off",False)]
    return SimpleNamespace(list_workers=lambda:(items,[]), get={x.slug:x for x in items}.__getitem__)


@pytest.mark.asyncio
async def test_bounded_session_evidence_and_cost():
    db = SQLiteMemoryStore(":memory:")
    await db.initialize()
    try:
        for tid in ["first","fixed","cancelled","rejected","unknown","private","other","dry","failed"]:
            row = task(tid,session="o" if tid=="other" else "s")
            cp = row.checkpoint
            cp["worker_slug"] = "finance"
            last = cp["verification"]["rounds"][-1]
            if tid in ("cancelled","failed"):
                row.status = tid
            if tid == "unknown":
                cp["verification"]["status"] = "unverified"
            if tid == "rejected":
                last["delivery_check"]["status"] = "rejected"
            if tid == "private":
                cp["privacy_local_only"] = True
            if tid == "dry":
                cp["run_mode"] = "dry_run"
            if tid == "first":
                last["rework_count"] = 0
            await db.add_background_task(row)
        for tid,session,amount in [("first","s",.2),("first","s",.3),("fixed","s",.1),("first","o",9)]:
            await db.add_usage_record(UsageLedgerRecord(turn_id=tid,session_id=session,estimated_cost_cny=amount))
        runner = SimpleNamespace(worker_spec_store=catalog(),backend=db)
        cards = await roster(runner,"s",AppConfig())
        assert "off" not in cards and "不应注入" not in prompt(cards)
        stats = cards["finance"]["history"]["interactive_html"]
        assert stats == dict(tasks=5,verified=2,success_pct=40,first_pass=1,mean_cny=.3,priced=2,methods=[])
        assert "history" not in (await roster(runner,"fresh",AppConfig()))["finance"]
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [
    dict(worker_slug="off"),dict(worker_slug="missing"),dict(worker_slug="finance",packs=["dev_ops"]),
    dict(consultant="finance",worker_slug="finance",consult_goal="复核"),
    dict(consultant="reviewer"),dict(consultant="off",consult_goal="复核"),
    dict(consultant="reviewer",consult_goal="复核",handoff_turn=True),
])
async def test_invalid_assignment_never_submits(args):
    ctx=context()
    ctx.task_runner.worker_spec_store=catalog()
    result=await TaskDispatchTool().execute(dict(goal="核算",**args),ctx)
    assert not result.ok
    ctx.task_runner.submit.assert_not_awaited()


@pytest.mark.asyncio
async def test_evidence_reaches_router_and_selected_pair():
    ctx=context()
    ctx.task_runner.worker_spec_store=catalog()
    ctx.dispatch_input *= 30
    ctx.worker_cards={"finance":{"history":{"python":{"verified":4}}},"reviewer":{}}
    ctx.analysis_router=SimpleNamespace(available=True,decide=AsyncMock())
    assert await _analysis_preflight(ctx,[{"function":{"name":"task_dispatch"}}]) is None
    ctx.analysis_router.decide.assert_not_awaited()
    result=await TaskDispatchTool().execute(dict(goal="核算",worker_slug="finance",
        consultant="reviewer",consult_goal="复算",routing_reason="历史验收通过"),ctx)
    assert result.ok
    kwargs=ctx.task_runner.submit.await_args.kwargs
    assert kwargs["worker_slug"]=="finance" and not kwargs["packs"]
    assert kwargs["routing"]["evidence"]["finance"]["python"]["verified"]==4


@pytest.mark.asyncio
@pytest.mark.parametrize("mode",["ok","budget","cancel","lease","pending_receipt","refusal","recovery","last_step"])
async def test_consultation_budget_lease_receipt_and_replay(mode):
    adviser=spec("reviewer")
    cp=dict(worker_slug="finance",routing_v1=dict(task_id="T",lead="finance",consultant="reviewer",
        spec=adviser.to_yaml_dict(),focus="反例",status="running" if mode=="recovery" else "pending"))
    record=SimpleNamespace(task_id="T",goal_prompt="原始问题",source_session_id="s")
    usage=LLMUsage(estimated_cost_cny=.25,prompt_tokens=4)
    llm=SimpleNamespace(get_profile=lambda _:SimpleNamespace(provider="remote"),
        complete_with_tools=AsyncMock(return_value=LLMCompletionResult(
            content="需要考虑行内负数",usage=usage,refusal="no" if mode=="refusal" else "")))
    runner=SimpleNamespace(config=AppConfig(),llm_router=llm,_emit_status=AsyncMock(),_record_bg_usage=AsyncMock())
    mandate=WorkerMandate(max_cost_cny=0 if mode=="budget" else 1)
    budget=TaskBudgetManager(mandate=mandate,max_steps=1 if mode=="last_step" else 4,timeout_sec=60)
    messages=[{"role":"user","content":"原文"}]
    cancel=asyncio.Event()
    if mode=="cancel":
        cancel.set()
    async def merge(patch):
        return {**cp,**patch}
    async def update(tid,checkpoint,current_step):
        if mode=="pending_receipt":
            return None
        return SimpleNamespace(status="running",finished_at=None,checkpoint=checkpoint)
    async def run():
        await consult(runner=runner,record=record,checkpoint=cp,messages=messages,
            profile_name="m",budget=budget,usages=[],lease=AsyncMock(return_value=mode!="lease"),
            cancel=cancel,merge=merge,update=update)
    if mode=="ok":
        await run()
        await run()
        assert cp["routing_v1"]["status"]=="received" and len(messages)==2
        assert "行内负数" in messages[0]["content"]
    else:
        with pytest.raises((asyncio.CancelledError,RuntimeError)):
            await run()
        assert len(messages)==1
    expected=int(mode in ("ok","refusal"))
    assert llm.complete_with_tools.await_count==runner._record_bg_usage.await_count==expected
    assert budget.spent_cny()==.25*expected
    if mode=="last_step":
        assert budget.used_steps == 0
    if expected:
        assert budget.used_steps == cp["worker_policy_v1"]["budget"]["used_steps"] == 1
        assert llm.complete_with_tools.await_args.kwargs["tools"]==[]


@pytest.mark.asyncio
async def test_one_ticket_two_roles_and_final_evidence(tmp_path):
    from brain.llm_router import LLMRouter
    from brain.task_runner import BackgroundTaskRunner
    from brain.tools.registry import ToolRegistry
    from tests.test_worker_delivery_check import PYTHON, need_engine

    need_engine(PYTHON)
    cfg = AppConfig(default_profile="work", profiles={
        "work": ProfileConfig(name="work", label="work", provider="deepseek",
                              model="deepseek-chat", api_key="offline-test")
    })
    cfg.memory.sqlite_path = str(tmp_path/"test.db")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = True
    cfg.wiki.enabled = False
    db = SQLiteMemoryStore(tmp_path/"test.db")
    await db.initialize()
    phases = []

    class Router(LLMRouter):
        async def complete_with_tools(self, messages, tools, **kwargs):
            assert not tools
            text = str(messages)
            if len(messages) == 2 and "复核边界" in messages[-1]["content"]:
                assert "以下为验收数据" not in text
                phases.append("peer")
                answer = "独立反例：核对负值抵扣"
            elif "独立交付验收 Critic" in text:
                phases.append("critic")
                answer = '{"passed":true,"issues":[]}'
            else:
                assert "独立反例：核对负值抵扣" in text
                phases.append("lead")
                answer = "```python\ndef solve(data):\n    return sum(data)\n```"
            return LLMCompletionResult(content=answer, usage=LLMUsage(prompt_tokens=15,estimated_cost_cny=.02))

    runner = BackgroundTaskRunner(db,Router(cfg),cfg,ToolRegistry(),artifact_dir=tmp_path/"out",
                                  decision_router=SimpleNamespace(available=False))
    for slug in ("finance","reviewer"):
        runner.worker_spec_store.register_ephemeral(spec(slug))
    await runner.initialize()
    try:
        ctx = context()
        ctx.config,ctx.task_runner,ctx.dispatch_input = cfg,runner,"写 Python solve(data)，对列表求和。"
        ctx.worker_cards = await roster(runner,"s",cfg)
        receipt = await TaskDispatchTool().execute(dict(
            goal="列表求和",worker_slug="finance",consultant="reviewer",consult_goal="复核边界",
            packs=[],include_request=True,delivery_check=PYTHON),ctx)
        assert receipt.ok
        async with asyncio.timeout(20):
            while True:
                row = await runner.get_task(receipt.metadata["task_id"])
                if row.finished_at:
                    break
                await asyncio.sleep(.05)
        assert row.status=="completed", row.error_message
        assert row.checkpoint["routing_v1"]["status"]=="received"
        assert phases==["peer","lead","critic"]
        assert len(await runner.list_tasks())==1
        conn=db._ensure_conn()
        assert conn.execute("select count(*) from usage_ledger where slot='worker_consult'").fetchone()[0]==1
        stats=(await db.worker_routing_history("s",{"finance"}))["finance"]["python"]
        assert stats["mean_cny"]==.06 and stats["verified"]==1
    finally:
        await runner.shutdown()
        await db.close()
