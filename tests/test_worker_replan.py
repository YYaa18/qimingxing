"""G13. Router decisions cannot grant tools or rewrite verified work."""
import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMUsage
from brain.worker import WorkerMandate
from brain.worker_plan import parse_worker_plan
from brain.worker_stages.budget import TaskBudgetManager
from brain.worker_stages.parallel import collaborate
from brain.worker_stages.replan import validate
from brain.workers.team import adopt_plan, freeze
from tests.test_worker_parallel import plan, catalog

ROUTE = dict(lead="general", task_id="T", request_chars=4, planning_roles={"finance":"统计","reviewer":"核对"})


def test_planner_can_schedule_within_catalog_without_mutating_dispatch():
    nodes = [{k:v for k,v in node.items() if k in ("id","worker_slug","depends_on","goal")} for node in plan()]
    original = deepcopy(ROUTE)
    model = parse_worker_plan(json.dumps(dict(milestones=[{"title":"核算"}],subtasks=nodes)), "分析")
    route = adopt_plan(ROUTE, model.proposed_subtasks, catalog(), str)
    assert route["source"]=="planner" and route["team"]["nodes"]["c"]["depends_on"]==["a","b"]
    assert ROUTE==original and "subtasks" not in model.to_dict()
    for patch in (dict(worker_slug="off"),dict(packs=["shell"]),dict(depends_on=["c"])):
        with pytest.raises(ValueError):
            adopt_plan(ROUTE, [*nodes[:2],dict(nodes[2],**patch)], catalog(), str)


@pytest.mark.parametrize("bad", [dict(author="finance"),dict(author="other"),dict(access="request"),
                                 dict(python_cases=[]),dict(goal="省略错误"),dict(depends_on=[]),
                                 dict(expected=[]),dict(expected=[True]),dict(expected=[2])])
def test_amendment_cannot_escape_permissions_or_override_proof(bad):
    node = dict(plan()[1], python_cases=[{"input":[1],"expected":0}])
    with pytest.raises(ValueError):
        validate(node, dict(action="revise",reason="check",**bad), dict(expected=[1],reason="recomputed"))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["correct", "disagree", "stop", "assign", "missing_receipt", "budget"])
async def test_replan_preserves_passed_branch(tmp_path,mode):
    from tests.test_worker_delivery_check import PYTHON,need_engine
    need_engine(PYTHON)
    nodes=plan()[:2]
    if mode!="assign":
        nodes[1]["python_cases"]=[dict(input=[2,3],expected=42)]
    route=dict(ROUTE,team=freeze(nodes,"general",catalog(),PYTHON,str))
    passed=dict(status="passed", output="PRIVATE_RESULT", evidence="独立复核", author="finance",
                reviewer="reviewer", attempts=1, history=[])
    cp=dict(worker_slug="general",routing_v1=route,parallel_v1={"a":deepcopy(passed)})
    original=deepcopy(route)
    profile=ProfileConfig(name="work",label="work",provider="deepseek",model="deepseek-chat")
    slots=[]
    async def complete(messages,tools,**kw):
        assert not tools and "PRIVATE_RESULT" not in str(messages)
        payload=json.loads(messages[-1]["content"])
        if "authors" in payload:
            reply=dict(action="revise",reason="独立分项计算")
            if mode=="assign":
                reply.update(author="general",guidance="按局部目标重算")
            elif mode=="stop":
                reply["action"]="stop"
            else:
                reply.update(expected=[5])
        elif "inputs" in payload:
            assert "42" not in str(messages) and "expected" not in payload
            reply=dict(expected=[6 if mode=="disagree" else 5],reason="2+3")
        elif "candidate" in payload:
            reply=dict(passed=mode!="assign" or payload.get("guidance")=="按局部目标重算",reason="sum")
        else:
            reply="```python\ndef solve(data): return sum(data)\n```"
        return LLMCompletionResult(content=reply if isinstance(reply,str) else json.dumps(reply),
                                   usage=LLMUsage(prompt_tokens=15,estimated_cost_cny=.1))
    async def charge(*args,slot):
        slots.append(slot)
    async def merge(patch):
        return {**cp,**patch}
    async def update(tid,checkpoint,current_step):
        if mode=="missing_receipt" and checkpoint["parallel_v1"]["b"].get("decision"):
            return None
        return SimpleNamespace(status="running",finished_at=None,checkpoint=checkpoint)
    runner=SimpleNamespace(config=AppConfig(),_emit_status=AsyncMock(),_record_bg_usage=charge,
        llm_router=SimpleNamespace(get_profile=lambda _:profile, complete_with_tools=complete))
    budget=TaskBudgetManager(mandate=WorkerMandate(max_cost_cny=.1 if mode=="budget" else 2),
                             max_steps=16,timeout_sec=60)
    messages=[]
    async def run():
        await collaborate(runner=runner,record=SimpleNamespace(task_id="T",source_session_id="s",goal_prompt="测试求和"),
                          checkpoint=cp,messages=messages,profile_name="work",budget=budget,usages=[],
                          lease=AsyncMock(return_value=True),cancel=asyncio.Event(),merge=merge,update=update)
    if mode in ("correct","assign"):
        await run()
        before=list(slots)
        await run()
        assert before==slots and len(messages)==1
        branch=cp["parallel_v1"]["b"]
        assert branch["status"]=="passed"
        if mode=="assign":
            assert branch["author"]=="general" and branch["attempts"]==2
        else:
            assert branch["decision"]["changes"]["python_cases"]==[dict(input=[2,3],expected=5)]
            assert slots==["worker_replan","worker_contract_review","worker_branch","worker_crosscheck"]
    else:
        with pytest.raises(RuntimeError):
            await run()
        assert not messages and "worker_branch" not in slots
        if mode=="budget":
            assert slots==["worker_replan"]
    assert route==original and cp["parallel_v1"]["a"]==passed
    assert budget.spent_cny()==pytest.approx(len(slots)*.1)


@pytest.mark.asyncio
async def test_draft_disagreement_corrected_before_any_task_is_created():
    from brain.tools.orchestration_tools import TaskDispatchTool
    from tests.test_g_orchestration import context
    ctx = context()
    ctx.dispatch_input = "实现 solve(data)，对给定整数列表求和"
    ctx.draft_profile = "work"
    usage = LLMUsage(prompt_tokens=32,estimated_cost_cny=.01)
    complete = AsyncMock(return_value=LLMCompletionResult(content='{"expected":[3,0]}',usage=usage))
    ctx.llm_router = SimpleNamespace(complete_with_tools=complete)
    cases = [dict(input=[1,2],expected=999),dict(input=[],expected=0)]
    args = dict(goal="求和",packs=[],include_request=True,delivery_check=dict(kind="python",cases=cases))
    tool = TaskDispatchTool()
    conflict = await tool.execute(args,ctx)
    assert not conflict.ok and "分歧" in conflict.output and "999" not in str(complete.await_args)
    assert ctx.usage_collector == [usage] and cases[0]["expected"]==999
    assert not (await tool.execute(dict(args,delivery_check=dict(kind="python",cases=cases[1:])),ctx)).ok
    ctx.task_runner.submit.assert_not_awaited()
    cases[0]["expected"]=3
    assert (await tool.execute(args,ctx)).ok
    ctx.task_runner.submit.assert_awaited_once()
    complete.assert_awaited_once()
    assert ctx.task_runner.submit.await_args.kwargs["delivery_check"]["cases"] == cases
