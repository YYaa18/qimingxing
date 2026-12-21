"""Frozen, independent pre-execution standards and adversarial acceptance."""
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
from brain.worker_stages.acceptance import normalize, validate, prepare, digest, encode, source
from brain.worker_stages.final_review import parse
from brain.workers.routing import roster
from tests.test_g_orchestration import context
from tests.test_worker_delivery_check import PYTHON, need_engine


RULE = dict(quote="列表求和", test="含负值复算", boundary="空列表返回零", counterexample="负数净额被截零")
CASE = dict(input=[1,-4], expected=-3)


@pytest.mark.parametrize("patch", [
    dict(criteria=[]), dict(criteria=[dict(RULE, quote="输出Excel")]),
    dict(criteria=[dict(RULE, boundary="")]), dict(criteria=[dict(RULE, counterexample=" ")]),
    dict(criteria=[RULE, RULE]), dict(cases=[CASE, CASE]), dict(cases=[]),
    dict(cases=[dict(input=[4],expected=5)]), dict(permissions=["write"]),
])
def test_no_guesses_no_duplicate_cases(patch):
    with pytest.raises(ValueError):
        normalize({**dict(criteria=[RULE],cases=[CASE]),**patch},
                  dict(original_request="列表求和", python=True, public_inputs=[[4]]))


@pytest.mark.parametrize("ids", [["C1"],["C1","C1"],["C1","X"],["C1",None],["extra"]])
def test_cannot_omit_or_substitute_criteria(ids):
    checks = [dict(id=k, requirement="计算", evidence="一致", ok=True, kind="ok", branches=[]) for k in ids]
    with pytest.raises(ValueError):
        parse(json.dumps(dict(passed=True, checks=checks)), {}, dict(criteria=[dict(id="C1"),dict(id="C2")]))


@pytest.mark.asyncio
async def test_resume_binds_task_request_and_contract():
    record = SimpleNamespace(task_id="t")
    cp = dict(routing_v1=dict(task_id="t", original_request="列表求和"))
    data = normalize(dict(criteria=[RULE], cases=[]),source(record,cp))
    value = dict(task_id="t", source=digest(encode(source(record,cp))), status="frozen", **data)
    value["sha256"] = digest(encode(value))
    cp["acceptance_v1"] = value
    async def resume():
        return await prepare(runner=None, record=record, checkpoint=cp, budget=None, usages=[],
                             lease=None, cancel=None, merge=None, update=None)
    assert await resume() == value
    cp["routing_v1"]["original_request"] = "改为求积"
    with pytest.raises(ValueError):
        await resume()
    cp["routing_v1"]["original_request"] = "列表求和"
    value["criteria"][0]["test"] = "更换标准"
    with pytest.raises(ValueError):
        validate(record, cp)
    cp["acceptance_v1"] = dict(status="pending")
    with pytest.raises(ValueError):
        await resume()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["repair","wrong_again","disagree","uncovered","missing_quote","renumber","no_ids"])
async def test_independent_hidden_case(tmp_path, mode):
    need_engine(PYTHON)
    cfg = AppConfig(default_profile="work", profiles={
        "work": ProfileConfig(name="work", label="work", provider="deepseek",
                              model="deepseek-chat", api_key="offline-test")})
    cfg.memory.sqlite_path = str(tmp_path/"test.db")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = True
    cfg.wiki.enabled = False
    db = SQLiteMemoryStore(tmp_path/"test.db")
    await db.initialize()
    calls = []

    class Router(LLMRouter):
        async def complete_with_tools(self, messages, tools, **kwargs):
            assert not tools
            policy = messages[0]["content"]
            if "Router 的验收设计员" in policy:
                assert not calls
                calls.append("design")
                data = json.loads(messages[-1]["content"])
                assert data["public_inputs"] == [c["input"] for c in PYTHON["cases"]]
                rule = RULE if mode != "missing_quote" else dict(RULE, quote="与原文无关")
                reply = dict(criteria=[rule], cases=[CASE])
            elif "独立样本复算员" in policy:
                calls.append("blind")
                data = json.loads(messages[-1]["content"])
                assert data == dict(original_request=ctx.dispatch_input,inputs=[[1,-4]])
                reply = dict(expected=[0 if mode=="disagree" else -3], reason="一减四")
            elif "Router 的独立终验员" in policy:
                calls.append("audit")
                data = json.loads(messages[-1]["content"])
                assert data["criteria"] == [{"id":"C1","quote":"列表求和"}]
                assert data["internal_probes"]["C1"]["counterexample"] == RULE["counterexample"]
                assert json.loads(data["execution"]["boundary"])["outputs"][0]["actual"] == -3
                reply = dict(passed=True, checks=[dict(id="C9" if mode=="uncovered" else "C1",
                    requirement="列表求和", evidence="负值正确", ok=True, kind="ok", branches=[])])
                if mode=="no_ids" or (mode=="renumber" and calls.count("audit")==1):
                    reply["checks"][0].pop("id")
            elif "独立交付验收 Critic" in policy:
                calls.append("critic")
                reply = dict(passed=True, issues=[])
            else:
                assert calls[:2] == ["design","blind"]
                if "author" not in calls:
                    assert "负数净额被截零" not in str(messages) and "[1, -4]" not in str(messages)
                calls.append("author")
                expr = "max(0,sum(data))" if calls.count("author")==1 or mode=="wrong_again" else "sum(data)"
                reply = f"```python\ndef solve(data): return {expr}\n```"
            return LLMCompletionResult(content=reply if isinstance(reply,str) else json.dumps(reply),
                                       usage=LLMUsage(prompt_tokens=10,estimated_cost_cny=.01))

    runner = BackgroundTaskRunner(db, Router(cfg), cfg, ToolRegistry(), artifact_dir=tmp_path/"out",
                                  decision_router=SimpleNamespace(available=False))
    await runner.initialize()
    try:
        ctx = context()
        ctx.config,ctx.task_runner,ctx.dispatch_input = cfg,runner,"写 Python solve(data)，列表求和。"
        ctx.worker_cards = await roster(runner,"s",cfg)
        res = await TaskDispatchTool().execute(dict(goal="求和",worker_slug="general",
                                                    delivery_check=PYTHON,packs=[],include_request=True),ctx)
        assert res.ok, res.output
        async with asyncio.timeout(15):
            while True:
                row = await runner.get_task(res.metadata["task_id"])
                if row.finished_at:
                    break
                await asyncio.sleep(.03)
        success = mode in ("repair","renumber")
        assert (row.status=="completed") == success, (calls,row.error_message)
        assert calls.count("design")==1 and calls.count("blind")==int(mode!="missing_quote")
        if mode in ("disagree","missing_quote"):
            assert "author" not in calls
            return
        assert row.checkpoint["delivery_check"]["fixture"]==PYTHON
        assert calls.count("author")== (3 if mode=="wrong_again" else 2)
        assert calls.count("audit")== (2 if mode in ("renumber","no_ids") else int(mode!="wrong_again"))
        assert calls.count("critic")==int(success)
        assert "独立边界检验" in row.checkpoint["verification"]["rounds"][0]["delivery_check"]["issue"]
        assert len(list(tmp_path.rglob("boundary.json")))==int(success)
        slots=dict(db._ensure_conn().execute("SELECT slot,count(*) FROM usage_ledger GROUP BY slot"))
        assert slots.get("worker_final_review",0)==calls.count("audit")
        assert slots["worker_acceptance"]==slots["worker_acceptance_blind"]==1
    finally:
        await runner.shutdown()
        await db.close()


def test_internal_probe_is_not_a_user_requirement():
    item = dict(id="C1", requirement="列出未超支余额", evidence="未给出", ok=False, kind="omission", branches=[])
    with pytest.raises(ValueError, match="原文"):
        parse(json.dumps(dict(passed=False, checks=[item])), {}, dict(criteria=[dict(id="C1")]), "只标记超支")
