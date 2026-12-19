"""G10: discovery, evidence, privacy and independent local learning."""
from types import SimpleNamespace

import pytest

from brain.config import AppConfig
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.worker_stages import experience
from tests.test_worker_evolution import review, save, SCOPE
from tests.test_worker_experience import task, LESSON

TARGET = ("s", "counter", "interactive_html")
ADAPTED = dict(LESSON, problem="多次增加席位后提示与数量不一致")


@pytest.fixture
async def store(tmp_path):
    db = SQLiteMemoryStore(tmp_path/"sharing.db")
    await db.initialize()
    try:
        await save(db, task("A"))
        for tid in "BCD":
            await save(db, review(tid))
        yield db
    finally:
        await db.close()


def trial(tid="T", slug="counter", action="confirm", **kw):
    row = review(tid, action, **kw)
    row.checkpoint["worker_slug"] = slug
    final = row.checkpoint["verification"]["rounds"][-1]["delivery_check"]
    final["peer_trial"] = {"ref": "E1", "adaptation": ADAPTED}
    return row


async def recall(db, row):
    return await experience.recall(db, AppConfig(), row, row.checkpoint)


@pytest.mark.asyncio
async def test_discover_adapt_and_independent_upgrade(store):
    row = trial()
    hints = await recall(store, row)
    assert len(hints) == 1 and hints[0]["peer_trial"]["score"] == 80
    prompt = str(experience.insert_hints([], hints))
    assert "peer_trial" in prompt and "A:1" not in prompt and "不应注入" not in prompt
    assert "verified_skill" not in prompt
    assert "adaptation" in experience.review_format(experience.hints(hints))
    final = row.checkpoint["verification"]["rounds"][-1]["delivery_check"]
    item = final.pop("reviews")[0]
    del final["peer_trial"]
    verdict = SimpleNamespace(reviews=[dict(item, adaptation=ADAPTED)])
    experience.attach_reviews(verdict, hints, final, [], TARGET[-1], str)
    await save(store, row)
    await store.close()
    await store.initialize()
    local, = await store.list_worker_experiences(*TARGET)
    assert local["confirmations"] == 1 and local["lesson"] == ADAPTED and not local["promoted"]
    assert not await store.list_peer_methods(*TARGET)
    assert "peer_trial" not in (await recall(store, trial("later")))[0]
    for tid in "UV":
        local_review = review(tid,source=local["source"])
        local_review.checkpoint["worker_slug"] = TARGET[1]
        await save(store, local_review)
    skill, = await store.list_worker_method_skills(*TARGET)
    assert skill.success_count == 3
    donor, = await store.list_worker_experiences(*SCOPE)
    assert donor["confirmations"] == 3 and donor["uses"] == 3
    shared, = await store.list_peer_methods("s", "third", TARGET[2])
    assert shared["source"] == "A:1" and shared["quality"]["adopted"] == 1
    assert shared["quality"]["score"] > 80


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["other_session", "no_session", "private", "dry", "wrong_kind", "disabled",
                                   "underqualified", "revoked"])
async def test_discovery_boundaries(store, fault):
    cfg = AppConfig()
    row = trial()
    cp = row.checkpoint
    if fault == "other_session":
        row.source_session_id = "somewhere"
    if fault == "no_session":
        row.source_session_id = ""
    if fault == "private":
        cp["privacy_local_only"] = True
    if fault == "dry":
        cp["run_mode"] = "dry_run"
    if fault == "wrong_kind":
        cp["delivery_check"]["fixture"] = {"kind":"python"}
    if fault == "disabled":
        cfg.tools.skills.auto_learn = False
    if fault == "underqualified":
        with store._ensure_conn() as conn:
            conn.execute("DELETE FROM worker_experience_events WHERE task_id='D'")
    if fault == "revoked":
        await save(store, review("E", "obsolete"))
    assert not await experience.recall(store,cfg,row,cp)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["missing", "private", "failed", "cancelled", "other_session", "skip",
                                   "secret", "bad_check", "stale", "wrong_ref", "no_browser", "no_hash"])
async def test_no_unverified_absorption(store, fault):
    row = trial()
    final = row.checkpoint["verification"]["rounds"][-1]["delivery_check"]
    if fault == "missing":
        del final["peer_trial"]["adaptation"]
    if fault == "private":
        row.checkpoint["privacy_local_only"] = True
    if fault in ("failed", "cancelled"):
        row.status = fault
    if fault == "other_session":
        row.source_session_id = "isolated"
    if fault == "skip":
        final["reviews"][0]["action"] = "skip"
    if fault == "secret":
        final["peer_trial"]["adaptation"] = dict(ADAPTED, problem="/Users/private/customer")
    if fault == "bad_check":
        final["reviews"][0]["check"] = "不存在"
    if fault == "stale":
        assert await recall(store,row)
        await save(store,review("E","obsolete"))
    if fault == "wrong_ref":
        final["peer_trial"]["ref"] = "E2"
    if fault == "no_browser":
        final["exploration"]["checks"] = []
    if fault == "no_hash":
        del final["sha256"]
    await save(store,row)
    assert not await store.list_worker_experiences(*TARGET)
    assert not store._ensure_conn().execute("SELECT 1 FROM worker_experience_transfers").fetchone()


@pytest.mark.asyncio
async def test_counterexamples_quarantine_but_never_mutate_donor(store):
    await save(store,trial(action="obsolete"))
    assert not await store.list_peer_methods(*TARGET)
    offer, = await store.list_peer_methods("s","different",TARGET[2])
    assert offer["quality"]["score"] < 80 and offer["quality"]["rejected"] == 1
    await save(store,trial("U","different","obsolete"))
    assert not await store.list_peer_methods("s","new",TARGET[2])
    assert (await store.list_worker_experiences(*SCOPE))[0]["promoted"]


@pytest.mark.asyncio
async def test_second_task_same_receiver_is_not_another_vote(store):
    first, second = trial("one"), trial("two")
    assert await recall(store, first) == await recall(store, second)
    await save(store, first)
    await save(store, second)
    assert len(await store.list_worker_experiences(*TARGET)) == 1
    offer, = await store.list_peer_methods("s","new",TARGET[2])
    assert offer["quality"]["adopted"] == 1


@pytest.mark.asyncio
async def test_peer_does_not_override_only_local_slot(store):
    row = task("personal")
    row.checkpoint["worker_slug"] = TARGET[1]
    row.checkpoint["verification"]["rounds"][-1]["delivery_check"]["lessons"][0]["test"] = "验证表单还原"
    await save(store,row)
    cfg = AppConfig()
    cfg.tools.skills.max_recalled_skills = 1
    current = trial()
    local, = await experience.recall(store,cfg,current,current.checkpoint)
    assert local["source"] == "personal:1"
    cfg.tools.skills.max_recalled_skills = 2
    local, peer = await experience.recall(store,cfg,current,current.checkpoint)
    assert local["ref"] == "E1" and peer["ref"] == "E2"
    assert "peer_trial" in peer


def test_same_quality_prefers_related_method_without_keyword_gate():
    unrelated = {"quality":{"score":80},"lesson":LESSON}
    related = {"quality":{"score":80},"lesson":dict(LESSON, problem="退款求和忽略负数")}
    assert experience.rank_peers("退款求和", [unrelated, related]) == [related, unrelated]
