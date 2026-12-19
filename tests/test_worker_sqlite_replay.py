import asyncio
from types import SimpleNamespace

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import ToolExecutionContext
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.registry import ToolRegistry
from brain.worker_stages.sqlite_replay import freeze_fixture, replay_sqlite


FIXTURE = {
    "table": "monthly", "columns": ["period", "refund", "fixed"],
    "before": [["current", 12000, 61000], ["previous", 123, 51000]],
    "after": [["current", 4000, 65000], ["previous", 8123, 51000]],
}


def script(reverse=False):
    amount = -8000 if reverse else 8000
    return f"""```sql
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS ledger (direction TEXT PRIMARY KEY);
CREATE TEMP TABLE IF NOT EXISTS guard(ok INTEGER NOT NULL CHECK(ok=1));
INSERT OR ROLLBACK INTO ledger VALUES ('{reverse}');
UPDATE monthly SET refund=refund-({amount}),fixed=fixed+({amount}/2) WHERE period='current';
INSERT OR ROLLBACK INTO guard VALUES(changes());
UPDATE monthly SET refund=refund+({amount}) WHERE period='previous';
INSERT OR ROLLBACK INTO guard VALUES(changes());
COMMIT;
```"""


GOOD = script() + "\n" + script(True)
BAD = GOOD.replace("fixed=fixed+", "fixed=fixed-", 1)


@pytest.mark.asyncio
async def test_isolated_replay_checks_each_missing_row_and_reconnect():
    result = await replay_sqlite(GOOD, FIXTURE)
    assert result["status"] == "passed" and len(result["checks"]) == 15
    for bad, reason in [
        (BAD, "fixed"), (script(), "两个"),
        (GOOD.replace("INSERT OR ROLLBACK INTO guard", "INSERT INTO guard"), "事务未关闭"),
        (GOOD.replace("CREATE TABLE", "CREATE TEMP TABLE"), "正向重放"),
        (GOOD.replace("PRIMARY KEY", ""), "正向重放"),
        (script() + "\n" + script(True).replace("INSERT OR ROLLBACK INTO guard", "INSERT INTO guard"),
         "撤销缺第1行回滚"),
    ]:
        result = await replay_sqlite(bad, FIXTURE)
        assert result["status"] == "rejected" and reason in result["issue"]


@pytest.mark.asyncio
async def test_no_host_db_or_extensions_and_time_limit(tmp_path):
    path = tmp_path / "outside.db"
    for statement in [f"ATTACH '{path}' AS outside", f"VACUUM INTO '{path}'",
                      "PRAGMA writable_schema=ON", "SELECT load_extension('other')",
                      "CREATE VIRTUAL TABLE docs USING fts5(x)"]:
        result = await replay_sqlite(GOOD.replace("BEGIN IMMEDIATE;", statement+";", 1), FIXTURE)
        assert result["status"] == "rejected"
        assert not path.exists() and str(path) not in str(result)
    assert (await replay_sqlite(GOOD, FIXTURE, timeout=0.0001))["status"] == "unverified"


@pytest.mark.parametrize("bad", [{"table": "a;drop"}, {"columns": ["a", "A"]},
                                  {"before": [[True, 1, 2]]}, {"after": FIXTURE["before"]},
                                  {"setup": "sql"}])
def test_contract_has_no_setup_code_or_vacuous_oracle(bad):
    with pytest.raises(ValueError):
        freeze_fixture({**FIXTURE, **bad})


@pytest.mark.asyncio
@pytest.mark.parametrize("repair,expected", [
    (GOOD, "completed"), (BAD, "failed"), ("已修好", "failed"), (None, "failed"),
], ids=["corrected", "still-wrong", "removed-scripts", "offline"])
async def test_dispatch_replay_rework_and_persist(tmp_path, repair, expected, monkeypatch):
    if repair is None:
        from unittest.mock import AsyncMock
        monkeypatch.setattr("brain.worker_stages.sqlite_replay.replay_sqlite", AsyncMock(
            return_value={"status": "unverified", "issue": "进程超时"}))

    cfg = AppConfig(default_profile="work", profiles={
        "work": ProfileConfig(name="work", label="work", provider="deepseek",
                              model="deepseek-chat", api_key="offline-test")
    })
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = True
    cfg.background_tasks.watchdog_enabled = False
    cfg.wiki.enabled = False
    cfg.memory.sqlite_path = str(tmp_path / "test.db")
    backend = SQLiteMemoryStore(tmp_path / "test.db")
    await backend.initialize()
    prompts, critics = [], []

    class Router(LLMRouter):
        async def complete_with_tools(self, messages, tools, **kwargs):
            assert not tools
            text = str(messages)
            if "独立交付验收 Critic" in text:
                critics.append(text)
                return LLMCompletionResult(content='{"passed":true,"issues":[]}')
            prompts.append(text)
            return LLMCompletionResult(content=repair if len(prompts) > 1 else BAD)

    runner = BackgroundTaskRunner(backend, Router(cfg), cfg, ToolRegistry(),
                                  decision_router=SimpleNamespace(available=False),
                                  artifact_dir=tmp_path / "artifacts")
    await runner.initialize()
    try:
        ctx = ToolExecutionContext(turn_id="turn", session_id="session", config=cfg,
                                   task_runner=runner, dispatch_input="在隔离环境验证调整及撤销")
        receipt = await TaskDispatchTool().execute(
            dict(goal="验证模拟数据", packs=[], include_request=True, sqlite_replay=FIXTURE), ctx)
        assert receipt.ok, receipt
        for _ in range(200):
            row = await runner.get_task(receipt.metadata["task_id"])
            if row.finished_at:
                break
            await asyncio.sleep(.025)
        assert row.status == expected, (row.error_message, row.result_summary[:300])
        assert row.checkpoint["sqlite_replay"]["fixture"] == FIXTURE
        rounds = row.checkpoint["verification"]["rounds"]
        if repair is None:
            assert len(prompts) == 1 and not critics
            assert rounds[0]["verification"] == "unverified"
            return
        assert rounds[0]["sqlite_replay"]["status"] == "rejected"
        assert "fixed" in prompts[1] and "隔离回放" in prompts[1]
        if expected == "completed":
            assert len(critics) == 1 and len(prompts) == 2
            assert "独立 SQLite 隔离回放通过" in critics[0]
            assert "15 项" in row.current_step and "返工 1 次" in row.current_step
            assert len(rounds[1]["sqlite_replay"]["checks"]) == 15
        else:
            assert not critics and len(prompts) == 3
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_replay_dispatch_retry_cannot_drop_fixture_or_add_permissions():
    from unittest.mock import AsyncMock
    runner = SimpleNamespace(submit=AsyncMock())
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=AppConfig(),
                               task_runner=runner, dispatch_input="用隔离样本验证")
    args = dict(goal="交付调整和撤销 SQL", include_request=True)
    tool = TaskDispatchTool()
    for extra in [dict(sqlite_replay={}), {}, dict(sqlite_replay=FIXTURE, packs=["dev_ops"]),
                  dict(sqlite_replay=FIXTURE, writable_paths=["/tmp"])]:
        assert not (await tool.execute({**args, **extra}, ctx)).ok
    runner.submit.assert_not_awaited()


@pytest.mark.asyncio
async def test_drift_must_not_overwrite_with_hardcoded_original():
    bad_undo = script(True).replace("fixed=fixed+(-8000/2)", "fixed=61000")
    result = await replay_sqlite(script() + "\n" + bad_undo, FIXTURE)
    assert result["status"] == "rejected"
    assert "原值偏移" in result["issue"] and "fixed" in result["issue"]
