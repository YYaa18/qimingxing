"""Transactional Worker method history. Keep original evidence immutable."""
import json
from pathlib import Path

from brain.worker_stages import experience

MIN_CONFIRMATIONS = 3
MIN_VARIANTS = 2
RETIRE_AFTER = 2
PEER_REJECTION_LIMIT = 2
PROMOTED = f"confirmations >= {MIN_CONFIRMATIONS} AND variants >= {MIN_VARIANTS} AND challenges=0"


def artifact_digest(hashes):
    if isinstance(hashes, dict):
        return next((v for k, v in hashes.items()
                     if k != "execution.json" and Path(k).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".bmp", ".svg"}), None)
    return hashes


# A method under challenge stops being a skill immediately. Two distinct
# counterexamples since its last confirmation remove it from recall.
_ACTIVE = """
SELECT e.*, (SELECT COUNT(*) FROM worker_experience_uses u
    JOIN background_tasks t ON u.task_id=t.task_id AND t.status='completed' AND t.finished_at>0
    WHERE u.source_id=e.experience_id) AS uses,
    (SELECT COUNT(*) FROM worker_experience_events v
     WHERE v.source_id=e.experience_id AND action='confirm') AS confirmations,
    (SELECT COUNT(DISTINCT artifact) FROM worker_experience_events v
     WHERE v.source_id=e.experience_id AND action='confirm') AS variants,
    (SELECT COUNT(DISTINCT artifact) FROM worker_experience_events v
     WHERE v.source_id=e.experience_id AND action='obsolete'
     AND v.rowid > COALESCE((SELECT MAX(w.rowid) FROM worker_experience_events w
        WHERE w.source_id=e.experience_id AND action='confirm'),0)) AS challenges
FROM worker_experiences e JOIN background_tasks b ON e.task_id=b.task_id
WHERE e.session_id=? AND e.worker_slug{operator}? AND e.kind=? AND b.source_session_id=e.session_id
AND b.status='completed' AND b.finished_at>0
AND NOT EXISTS (SELECT 1 FROM worker_experience_events v WHERE v.source_id=e.experience_id
                AND v.action IN ('correct','merge'))
AND challenges < {retire}
"""


ACTIVE = _ACTIVE.format(retire=RETIRE_AFTER, operator="=")
PEERS = _ACTIVE.format(retire=RETIRE_AFTER, operator="<>")


def candidates(conn, scope):
    rows = conn.execute(ACTIVE + f"""
        ORDER BY ({PROMOTED}) DESC,
        confirmations DESC, uses DESC, e.learned_at DESC,e.experience_id LIMIT 40""", scope)
    results = [dict(source=r["experience_id"], task_id=r["task_id"], lesson=json.loads(r["lesson_json"]),
                 uses=r["uses"], confirmations=r["confirmations"], worker_slug=r["worker_slug"],
                 learned_at=r["learned_at"], promoted=r["confirmations"] >= MIN_CONFIRMATIONS and r["variants"] >= MIN_VARIANTS and not r["challenges"])
            for r in rows]
    return results


def evolve(conn, task_id, cp, scope, lessons, used, redact):
    key = "sqlite_replay" if scope[2] == "sqlite" else "delivery_check"
    rounds = cp["verification"]["rounds"]
    final = rounds[-1][key]
    hashes = artifact_digest(final["sha256"])
    if not isinstance(hashes, str) or not hashes:
        return

    def event(source, action, target, evidence, reason):
        conn.execute(
            "INSERT OR IGNORE INTO worker_experience_events "
            "(task_id,source_id,action,replacement_id,artifact,evidence,reason) VALUES (?,?,?,?,?,?,?)",
            (task_id, source, action, target, hashes, str(evidence), reason),
        )

    prior = experience.repairs(rounds[:-1], key) if rounds[-1].get("rework_count", 0) else []
    new = {x["round"]: f'{task_id}:{x["round"]}' for x in lessons}
    sources = final.get("experience_sources")
    handled = set()
    for source, action, evidence, reason in experience.reviews(
            final.get("reviews"), sources, final, prior, used, scope[2], redact):
        old = conn.execute(ACTIVE + " AND e.experience_id=? AND e.task_id<>?", (*scope, source, task_id)).fetchone()
        if not old:
            continue
        if action in ("merge", "correct"):
            target = new.get(evidence)
            if not target or target in handled:
                continue
            if action == "correct":
                replacement = conn.execute("SELECT lesson_json FROM worker_experiences WHERE experience_id=?",
                                           (target,)).fetchone()
                if old["lesson_json"] == replacement["lesson_json"]:
                    continue
                event(source, action, target, evidence, reason)
            else:
                event(target, action, source, evidence, reason)
            handled.add(target)
        else:
            event(source, action, None, evidence, reason)
            if action == "confirm":
                used.add(source)

    pairs = final.get("duplicates")
    if isinstance(pairs, list) and isinstance(sources, dict):
        refs = {**sources, **{f"R{k}": v for k, v in new.items()}}
        groups = []
        for pair in pairs[:6]:
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(k, str) for k in pair):
                continue
            ids = [refs.get(k) for k in pair]
            if not all(isinstance(i, str) and i not in handled for i in ids):
                continue
            group = set(ids)
            for other in groups.copy():
                if group & other:
                    group.update(other)
                    groups.remove(other)
            groups.append(group)

        for group in groups:
            placeholders = ",".join("?" for _ in group)
            matches = conn.execute(ACTIVE + f"""
                AND e.experience_id IN ({placeholders}) AND challenges=0
                ORDER BY confirmations DESC, uses DESC, e.rowid""", (*scope, *group)).fetchall()
            if len(matches) != len(group):
                continue
            for alias in matches[1:]:
                drop = alias["experience_id"]
                event(drop, "merge", matches[0]["experience_id"], "", "验收确认触发条件、测试与修复方法等价")
                handled.add(drop)

    # Also collapse exact duplicates when no model review was available.
    for target in new.values():
        if target in handled:
            continue
        same = conn.execute(ACTIVE + """ AND e.lesson_json=(SELECT lesson_json FROM worker_experiences
            WHERE experience_id=?) AND e.rowid < (SELECT rowid FROM worker_experiences WHERE experience_id=?)
            ORDER BY e.rowid LIMIT 1""", (*scope, target, target)).fetchone()
        if same:
            event(target, "merge", same["experience_id"], "", "相同的已验证方法")
