"""Exercise the actual dispatch, scheduler, SQLite ledger and lead verifier."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMUsage, LLMRouter
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.registry import ToolRegistry
from brain.workers.routing import roster
from brain.workers.team import freeze
from tests.test_g_orchestration import context
from tests.test_worker_delivery_check import PYTHON, need_engine
from tests.test_worker_routing import spec, catalog


def plan():
    return [dict(id="a", goal="A", worker_slug="finance", depends_on=[], access="brief"),
            dict(id="b", goal="B", worker_slug="reviewer", depends_on=[], access="request",
                 fallback="general", reviewer="finance"),
            dict(id="c", goal="C", worker_slug="finance", depends_on=["a","b"], access="brief")]


@pytest.mark.parametrize("bad", [dict(depends_on=["c"]),dict(depends_on=["missing"]),
                                 dict(access="all"),dict(reviewer="finance"),dict(worker_slug="off"),
                                 dict(packs=["shell"]),dict(python_cases=[{"input":0,"expected":1}])])
def test_invalid_plan(bad):
    nodes = plan()
    nodes[-1].update(bad)
    with pytest.raises(ValueError):
        freeze(nodes,"general",catalog(),None,str)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["recover","blocked","review_retry","python","duplicate"])
async def test_team_dispatch(tmp_path, mode):
    need_engine(PYTHON)
    cfg = AppConfig(default_profile="work", profiles={
        "work": ProfileConfig(name="work", label="work", provider="deepseek",
                              model="deepseek-chat", api_key="offline-test")
    })
    cfg.memory.sqlite_path = str(tmp_path/"test.db")
    cfg.background_tasks.plan_enabled = mode == "duplicate"
    cfg.background_tasks.critic_enabled = True
    cfg.background_tasks.max_concurrency = 2
    cfg.wiki.enabled = False
    db = SQLiteMemoryStore(tmp_path/"test.db")
    await db.initialize()
    nodes = plan()
    if mode == "python":
        nodes[1].update(python_cases=[{"input": [-2, 3], "expected": 3}])
    authors, reviews, leads = [], [], []
    barrier = asyncio.Event()
    plans = []

    class Router(LLMRouter):
        async def complete_with_tools(self, messages, tools, **kwargs):
            assert not tools
            text = str(messages)
            if "subtasks" in messages[0]["content"] and mode == "duplicate":
                proposal = [{k:v for k,v in node.items() if k in ("id","goal","worker_slug","depends_on","fallback")}
                            for node in nodes]
                if not plans:
                    proposal[1]["worker_slug"]="finance"
                else:
                    assert "上次分工未通过" in text
                plans.append(proposal)
                answer=json.dumps(dict(milestones=[dict(title="复算")],subtasks=proposal))
            elif "authors" in messages[-1]["content"] and "previous_author" in messages[-1]["content"]:
                answer=json.dumps(dict(action="keep",reason="按原口径复算"))
            elif len(messages)==2 and messages[-1]["content"].startswith('{"goal":'):
                data=json.loads(messages[-1]["content"])
                goal=data["goal"]
                assert ("request" in data) == (goal=="B" or mode=="duplicate")
                assert "以下为验收数据" not in text
                if "candidate" in data:
                    reviews.append(goal)
                    passed=mode=="python" or goal!="B" or (mode!="blocked" and reviews.count(goal)>1)
                    answer="~~~" if mode=="review_retry" and not passed else (
                        "```JSON\n"+json.dumps(dict(passed=passed,reason="recalculate"))+"\n```")
                else:
                    authors.append(goal)
                    if {"A","B"} <= set(authors):
                        barrier.set()
                    await asyncio.wait_for(barrier.wait(),2)
                    if goal=="C":
                        assert data["dependencies"]["a"] == "draftA"
                        if mode == "python":
                            assert "max(data)" in data["dependencies"]["b"]
                        else:
                            assert data["dependencies"]["b"] == "draftB"
                            assert reviews.count("B")==2
                    answer="draft"+goal
                    if mode=="python" and goal=="B":
                        expr = "sum(data)" if authors.count("B")==1 else "max(data)"
                        answer=f"```python\ndef solve(data): return {expr}\n```"
            elif "Router 的验收设计员" in text:
                assert not authors
                answer=json.dumps(dict(criteria=[dict(quote="求和", test="复算",
                    boundary="含负值", counterexample="只累加正数")], cases=[dict(input=[-20,7], expected=-13)]))
            elif "独立样本复算员" in text:
                assert "-13" not in text
                answer=json.dumps(dict(expected=[-13], reason="7-20"))
            elif "Router 的独立终验员" in text:
                data = json.loads(messages[-1]["content"])
                assert data["original_request"] == ctx.dispatch_input and data["execution"]["execution"]
                answer=json.dumps(dict(passed=True, checks=[
                    dict(id="C1", requirement="列表求和", evidence="sum(data)", ok=True, kind="ok", branches=[])]))
            elif "独立交付验收 Critic" in text:
                answer='{"passed":true,"issues":[]}'
            else:
                leads.append(text)
                assert "draftC" in text
                answer="```python\ndef solve(data):\n    return sum(data)\n```"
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
            goal="列表求和",worker_slug="finance",**({} if mode=="duplicate" else dict(subtasks=nodes)),
            packs=[],include_request=True,delivery_check=PYTHON),ctx)
        assert receipt.ok, receipt.output
        async with asyncio.timeout(20):
            while True:
                row = await runner.get_task(receipt.metadata["task_id"])
                if row.finished_at:
                    break
                await asyncio.sleep(.05)
        states=row.checkpoint.get("parallel_v1",{})
        assert authors.count("A")==1 and reviews.count("A")==1, (row.error_message,states)
        assert authors.count("B")== (1 if mode=="review_retry" else 2)
        assert reviews.count("B")== (1 if mode=="python" else 2)
        if mode=="python":
            assert states["b"]["checks"] and "样本" in states["b"]["history"][0]["issue"]
        assert len(await runner.list_tasks())==1
        if mode=="blocked":
            assert row.status!="completed" and not leads and "C" not in authors
        else:
            assert row.status=="completed" and len(leads)==1, (row.error_message,states)
            assert all(s["status"]=="passed" for s in states.values())
            if mode=="recover":
                assert states["b"]["author"]=="general"
        slots=dict(db._ensure_conn().execute("SELECT slot,count(*) FROM usage_ledger GROUP BY slot"))
        if mode=="duplicate":
            assert len(plans)==2 and row.checkpoint["routing_v1"]["source"]=="replanned"
            assert slots["worker_plan"]==1 and slots["worker_replan"]==2
        assert slots["worker_branch"]==len(authors)
        assert slots["worker_crosscheck"]==len(reviews)
    finally:
        await runner.shutdown()
        await db.close()


def test_role_options_are_turn_local():
    from brain.workers.team import bind_roles
    raw = ToolRegistry([TaskDispatchTool()]).to_openai_tools()
    cards = {"general": {}, "finance": {}, "online": {"needs_url": True}}
    bound = bind_roles(raw, cards)
    fields = bound[0]["function"]["parameters"]["properties"]
    for field in ("worker_slug", "reviewer", "fallback"):
        assert fields["subtasks"]["items"]["properties"][field]["enum"] == ["general", "finance"]
    assert "enum" not in raw[0]["function"]["parameters"]["properties"]["subtasks"]["items"]["properties"]["worker_slug"]
    assert "subtasks" not in bind_roles(raw, {"general": {}})[0]["function"]["parameters"]["properties"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["lease", "cancel", "no_receipt", "budget", "private", "ambiguous",
                                  "role_budget", "wrong_task", "self_review", "replay"])
async def test_parallel_recovery_guards(mode):
    from unittest.mock import AsyncMock
    from brain.worker import WorkerMandate
    from brain.worker_stages.budget import TaskBudgetManager
    from brain.worker_stages.parallel import collaborate

    team = freeze(plan(), "general", catalog(), None, str)
    cp = dict(worker_slug="general", privacy_local_only=mode=="private",
              routing_v1=dict(task_id="U" if mode=="wrong_task" else "T",
                              lead="general", request_chars=4, team=team))
    if mode=="ambiguous":
        cp["parallel_v1"] = {"a": {"status": "reviewing"}}
    if mode in {"self_review", "replay"}:
        cp["parallel_v1"] = {k:dict(status="passed", output=k, evidence="verified", attempts=1,
                                   author=n["worker_slug"], reviewer=n["reviewer"])
                             for k,n in team["nodes"].items()}
    if mode=="self_review":
        cp["parallel_v1"]["a"]["reviewer"]="finance"
    if mode=="role_budget":
        cp["parallel_usage_v1"] = {slug: dict(spent=100, calls=1) for slug in team["specs"]}
    record = SimpleNamespace(task_id="T", goal_prompt="原始问题", source_session_id="s")
    llm = SimpleNamespace(get_profile=lambda _:ProfileConfig(name="work",label="work",provider="deepseek",model="deepseek-chat"),
                          complete_with_tools=AsyncMock())
    runner = SimpleNamespace(config=AppConfig(), llm_router=llm, _emit_status=AsyncMock(),
                             _record_bg_usage=AsyncMock())
    budget = TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=0 if mode=="budget" else 1),
                               max_steps=10, timeout_sec=60)
    cancel = asyncio.Event()
    if mode=="cancel":
        cancel.set()
    messages = []

    async def update(tid,checkpoint,current_step):
        if mode!="no_receipt":
            return SimpleNamespace(status="running",finished_at=None,checkpoint=checkpoint)

    async def merge(patch):
        return {**cp, **patch}

    async def run():
        await collaborate(runner=runner,record=record,checkpoint=cp,messages=messages,
                          profile_name="work",budget=budget,usages=[],cancel=cancel,
                          lease=AsyncMock(return_value=mode!="lease"),merge=merge,update=update)
    if mode=="replay":
        await run()
        await run()
        assert len(messages)==1
    else:
        with pytest.raises((RuntimeError, asyncio.CancelledError, ValueError)):
            await run()
        assert not messages
    llm.complete_with_tools.assert_not_awaited()
    runner._record_bg_usage.assert_not_awaited()
