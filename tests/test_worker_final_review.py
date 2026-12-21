"""G14 acceptance through real dispatch, verification, checkpoints and usage ledger."""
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
from brain.worker_stages.final_review import parse, digest
from brain.workers.routing import roster
from tests.test_g_orchestration import context
from tests.test_worker_parallel import plan
from tests.test_worker_routing import spec


def verdict(ok, roots, kind="error"):
    return dict(passed=ok, checks=[dict(id="C1", requirement="原始末尾约束",
                                        evidence="复算为42" if ok else "缺少42",
                                        ok=ok, kind="ok" if ok else kind, branches=roots)])


@pytest.mark.parametrize("bad", [
    {}, {"passed": True, "checks": []}, verdict(True, ["a"]),
    verdict(False, ["missing"]), verdict(False, [], "ok"),
    dict(verdict(False, []), passed=True), dict(verdict(True, []), passed=1),
    {"passed": True, "checks": [dict(ok=True, requirement="a", evidence="", branches=[], kind="ok")]},
])
def test_invalid_final_verdict(bad):
    with pytest.raises(ValueError):
        parse(json.dumps(bad), {"a": {"depends_on": []}})


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["branch", "lead", "invalid", "repeat", "timeout", "disabled", "mismatch", "no_budget"])
async def test_team_final(tmp_path, mode, monkeypatch):
    from brain.worker_stages import final_review

    if mode == "mismatch":
        # Change the digest checked immediately before publication.
        original_audit = final_review.audit

        async def replaced(**kwargs):
            result = await original_audit(**kwargs)
            if result["passed"]:
                monkeypatch.setattr(final_review, "digest", lambda answer: "stale")
            return result

        monkeypatch.setattr(final_review, "audit", replaced)
    if mode == "no_budget":
        from brain.worker_stages.budget import TaskBudgetManager

        reserve = TaskBudgetManager.reserve

        async def deny_review(self, *args, **kwargs):
            if kwargs.get("slot") == "worker_final_review":
                return None
            return await reserve(self, *args, **kwargs)

        monkeypatch.setattr(TaskBudgetManager, "reserve", deny_review)

    cfg = AppConfig(default_profile="work", profiles={
        "work": ProfileConfig(name="work", label="work", provider="deepseek",
                              model="deepseek-chat", api_key="offline-test")})
    cfg.memory.sqlite_path = str(tmp_path/"test.db")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = mode != "disabled"
    cfg.wiki.enabled = False
    db = SQLiteMemoryStore(tmp_path/"test.db")
    await db.initialize()
    original = "本轮用户原文" + "数据" * 1200 + "原始末尾约束"
    authors, audits, leads = [], [], []

    class Router(LLMRouter):
        async def complete_with_tools(self, messages, tools, **kwargs):
            assert not tools
            prompt = messages[0]["content"]
            if "Router 的验收设计员" in prompt:
                assert not authors and not leads and json.loads(messages[1]["content"])["original_request"] == original
                reply = dict(criteria=[dict(quote="原始末尾约束", test="复算",
                                            boundary="检查末项", counterexample="少一项")], cases=[])
            elif "Router 的独立终验员" in prompt:
                data = json.loads(messages[1]["content"])
                audits.append(data)
                if mode == "timeout":
                    raise asyncio.TimeoutError
                ok = len(audits) > 1 and mode != "repeat"
                reply = verdict(ok, ["a"] if mode == "branch" and not ok else [],
                                "contradiction" if mode == "branch" else "omission")
                if mode == "invalid":
                    reply = {"passed": True}
            elif "独立交付验收 Critic" in prompt:
                reply = dict(passed=True, issues=[])
            elif len(messages) == 2 and messages[-1]["content"].startswith('{"goal":'):
                data = json.loads(messages[-1]["content"])
                key = data["goal"]
                if key in ("A","C"):
                    assert "原始末尾约束" not in str(data)
                if "authors" in data:
                    reply = dict(action="keep", reason="重算")
                elif "candidate" in data:
                    reply = dict(passed=True, reason="分支已核算")
                else:
                    authors.append(key)
                    if key == "C":
                        assert data["dependencies"]["a"] == "A"+str(authors.count("A"))
                    reply = key+str(authors.count(key))
            else:
                leads.append(str(messages))
                reply = "答复41" if len(leads) == 1 else "已修正答复42"
            return LLMCompletionResult(content=reply if isinstance(reply,str) else json.dumps(reply),
                                       usage=LLMUsage(prompt_tokens=10, estimated_cost_cny=.01))

    runner = BackgroundTaskRunner(db, Router(cfg), cfg, ToolRegistry(), artifact_dir=tmp_path/"out",
                                  decision_router=SimpleNamespace(available=False))
    for slug in ("finance","reviewer"):
        runner.worker_spec_store.register_ephemeral(spec(slug))
    await runner.initialize()
    try:
        ctx = context()
        ctx.config,ctx.task_runner,ctx.dispatch_input = cfg,runner,original
        ctx.worker_cards = await roster(runner,"s",cfg)
        res = await TaskDispatchTool().execute(dict(goal="复算",worker_slug="finance",
                                                    subtasks=plan(),packs=[],include_request=True),ctx)
        assert res.ok, res.output
        async with asyncio.timeout(15):
            while True:
                row = await runner.get_task(res.metadata["task_id"])
                if row.finished_at:
                    break
                await asyncio.sleep(.03)
        reviews = row.checkpoint.get("final_reviews_v1", [])
        assert authors.count("B") == 1
        if mode in ("disabled", "no_budget"):
            assert not audits and row.status != "completed"
            return
        assert audits and audits[0]["original_request"] == original
        assert audits[0]["final_answer"] == "答复41"
        calls = db._ensure_conn().execute(
            "SELECT count(*) FROM usage_ledger WHERE slot='worker_final_review'").fetchone()[0]
        assert calls == (0 if mode=="timeout" else len(audits))
        if mode in ("timeout", "invalid"):
            assert row.status != "completed" and len(leads)==1
            return
        assert len(audits) == len(leads) == 2, (row.status,row.error_message,reviews,authors)
        assert len(reviews)==2 and reviews[-1]["answer_sha256"] == digest("已修正答复42")
        assert (row.status=="completed") == (mode not in ("repeat","mismatch"))
        if mode == "branch":
            assert reviews[0]["affected"] == ["a","c"]
            assert authors.count("A") == authors.count("C") == 2
            assert "A2" in leads[-1] and "A1" not in leads[-1]
            assert audits[-1]["branches"]["c"]["output"]=="C2"
        else:
            assert len(authors)==3
    finally:
        await runner.shutdown()
        await db.close()
