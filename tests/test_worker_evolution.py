import json

import pytest

from brain.config import AppConfig
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.worker_stages import experience
from tests.test_worker_experience import task, LESSON

SCOPE = ("s", "general", "interactive_html")


def review(tid, action="confirm", *, source="A:1", digest=None, lesson=None, session="s"):
    row = task(tid, source=source, session=session)
    rounds = row.checkpoint["verification"]["rounds"]
    final = rounds[-1]["delivery_check"]
    final.update(sha256={"index.html": digest or tid}, checks=[], case_checks=experience.case_checks(final["exploration"]["cases"]),
                 experience_sources={"E1": source}, reviews=[{
                     "ref": "E1", "action": action, "check": "case-1",
                     "round": 1, "reason": "边界回放支持该判定"}])
    if action != "confirm" or lesson:
        rounds.insert(0, {"verification": "rejected", "round": 1,
                          "delivery_check": {"status": "rejected", "issue": "边界结果不符"}})
        rounds[-1]["rework_count"] = 1
    if lesson:
        final["lessons"] = [dict(lesson, round=1)]
    return row


async def save(db, row):
    await db.add_background_task(row)
    for _ in range(2):
        await db.save_worker_experience(row.task_id, redact=str)
    return await db.list_worker_experiences(*SCOPE)


@pytest.fixture
async def db(tmp_path):
    store = SQLiteMemoryStore(tmp_path / "g9.db")
    await store.initialize()
    try:
        await save(store, task("A"))
        yield store
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_upgrade_restart_and_retirement(db):
    for tid in ("B", "C", "D"):
        rows = await save(db, review(tid, digest="same"))
        assert not rows[0]["promoted"]
    rows = await save(db, review("E"))
    assert rows[0]["promoted"] and rows[0]["confirmations"] == 4
    await db.close()
    await db.initialize()
    new = task("Z")
    candidates = await experience.recall(db, AppConfig(), new, new.checkpoint)
    assert candidates[0]["skill"]["steps"][:2] == [LESSON["test"], LESSON["fix"]]
    assert "verified_skill" in json.dumps(experience.hints(candidates))
    assert not await db.list_skills()
    assert not await db.list_worker_experiences("other", *SCOPE[1:])
    assert not (await save(db, review("F","obsolete")))[0]["promoted"]
    assert (await save(db, review("G")))[0]["promoted"]
    assert await save(db, review("H","obsolete"))
    assert not await save(db, review("I","obsolete"))
    assert not await save(db, review("J"))


@pytest.mark.asyncio
async def test_new_revision_does_not_inherit_success(db):
    for tid in "BCD":
        await save(db, review(tid))
    replacement = dict(LESSON, fix="逐项核实下限与上限的独立处理")
    rows = await save(db, review("E", "correct", lesson=replacement))
    assert len(rows) == 1 and rows[0]["source"] == "E:1"
    assert rows[0]["lesson"] == replacement and not rows[0]["confirmations"]
    assert not (await save(db, review("F")))[0]["promoted"]


@pytest.mark.asyncio
async def test_exact_semantic_merge_and_replay(db):
    assert len(await save(db, task("B"))) == 1
    alias = dict(LESSON, problem="多次点击超上限")
    assert len(await save(db, review("C","merge",lesson=alias))) == 1
    row = review("D",lesson=alias)
    row.checkpoint["verification"]["rounds"][-1]["delivery_check"]["duplicates"] = [["R1","E1"]]
    rows = await save(db, row)
    assert len(rows) == 1 and rows[0]["confirmations"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["unknown_check","no_replay","unrelated","missing_round","foreign",
                                   "failed","skipped","mismatch","broken","bad_source"])
async def test_unproven_evolution_is_ignored(db, fault):
    row = review("B", "obsolete" if fault=="missing_round" else "confirm")
    final = row.checkpoint["verification"]["rounds"][-1]["delivery_check"]
    item = final["reviews"][0]
    if fault=="unknown_check":
        item["check"] = "未验证"
    if fault=="no_replay":
        final["exploration"]["checks"] = []
    if fault=="unrelated":
        final["checks"].append("其他")
        item["check"] = "其他"
    if fault=="missing_round":
        item["round"] = 2
    if fault=="foreign":
        row.source_session_id = "another"
    if fault=="failed":
        row.status = "failed"
    if fault=="skipped":
        item["action"] = "skip"
    if fault=="mismatch":
        row.checkpoint["interaction_exploration"]["experience_sources"] = {}
    if fault=="broken":
        item["ref"] = {}
    if fault=="bad_source":
        final["experience_sources"] = {"E1":"missing"}
    rows = await save(db, row)
    assert rows[0]["confirmations"] == 0
    assert not db._ensure_conn().execute("SELECT 1 FROM worker_experience_events").fetchone()


@pytest.mark.asyncio
async def test_transitive_duplicates_can_be_confirmed_and_merged_together(db):
    from types import SimpleNamespace

    for tid in "BC":
        row = task(tid)
        row.checkpoint["verification"]["rounds"][-1]["delivery_check"]["lessons"][0]["problem"] += tid
        await save(db, row)
    row = review("D", source="C:1")
    final = row.checkpoint["verification"]["rounds"][-1]["delivery_check"]
    # All three references are known; the model explicitly links both pairs.
    verdict = SimpleNamespace(reviews=final.pop("reviews"),
                              duplicates=[["E1", "E2"], ["E1", "E3"], ["E4","E1"],[{}, "E3"]])
    candidates = [{"ref": f"E{i}", "source": f"{tid}:1"} for i, tid in enumerate("CBA",1)]
    experience.attach_reviews(verdict, candidates, final, [], "interactive_html", str)
    assert len(final["duplicates"]) == 2
    rows = await save(db, row)
    assert len(rows) == 1 and rows[0]["source"] == "C:1"
    assert rows[0]["confirmations"] == 1


@pytest.mark.asyncio
async def test_scoped_catalog_and_two_connections(tmp_path):
    stores = [SQLiteMemoryStore(tmp_path/"shared.db") for _ in range(2)]
    for store in stores:
        await store.initialize()
    try:
        await save(stores[0], task("A"))
        for tid in "BCD":
            await save(stores[0], review(tid))
            await stores[1].save_worker_experience(tid, redact=str)
        skills = await stores[1].list_worker_method_skills(*SCOPE)
        assert len(skills) == 1 and skills[0].success_count == 3
        assert skills[0].skill_id == "worker-method:A:1"
        for scope in [("s","other","interactive_html"), ("other","general","interactive_html"),
                      ("s","general","html")]:
            assert not await stores[1].list_worker_method_skills(*scope)
        await save(stores[0], review("E","obsolete"))
        assert not await stores[1].list_worker_method_skills(*SCOPE)
    finally:
        for store in stores:
            await store.close()
