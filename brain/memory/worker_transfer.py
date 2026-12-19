"""One-hop, session-bound transfer. Peer suggestions never modify the donor."""
import json

from brain.memory.experience_evolution import PEERS, PROMOTED, PEER_REJECTION_LIMIT, artifact_digest
from brain.worker_stages import experience


def quality_score(wins, losses):
    """Laplace smoothing with one prior success and one prior failure."""
    return round(100 * (wins + 1) / (wins + losses + 2))


def offers(conn, scope, source=None):
    """Eligibility is rechecked under the terminal write lock, not just at recall."""
    session, receiver, kind = scope
    if not session.strip() or not receiver.strip():
        return []
    rows = conn.execute("""
        SELECT p.*,
          (SELECT count(*) FROM worker_experience_transfers x
           WHERE x.source_id=p.experience_id AND x.outcome='adopted') AS adopted,
          (SELECT count(*) FROM worker_experience_transfers x
           WHERE x.source_id=p.experience_id AND x.outcome='rejected') AS rejected,
          (SELECT count(*) FROM worker_experience_events v
           WHERE v.source_id=p.experience_id AND action='obsolete') AS objections
        FROM (""" + PEERS + f""") p
        WHERE {PROMOTED}
          AND (? IS NULL OR p.experience_id=?)
          AND NOT EXISTS (SELECT 1 FROM worker_experience_transfers t
                          WHERE t.source_id=p.experience_id AND t.receiver=?)
          AND NOT EXISTS (SELECT 1 FROM worker_experience_transfers t WHERE t.local_id=p.experience_id)
          AND NOT EXISTS (SELECT 1 FROM worker_experiences l
                          WHERE l.session_id=p.session_id AND l.worker_slug=?
                            AND l.kind=p.kind AND l.lesson_json=p.lesson_json)
          AND rejected<{PEER_REJECTION_LIMIT}
        ORDER BY rejected, adopted DESC, p.confirmations DESC, p.experience_id LIMIT 40
    """, (session, receiver, kind, source, source, receiver, receiver))
    results = []
    for row in rows:
        wins = row["confirmations"] + row["adopted"]
        losses = row["objections"] + 2 * row["rejected"]
        # Smoothed ranking signal, not a probability of successful delivery.
        quality = dict(score=quality_score(wins, losses),
                       verified=row["confirmations"], variants=row["variants"],
                       adopted=row["adopted"], rejected=row["rejected"], objections=row["objections"])
        results.append(dict(source=row["experience_id"], lesson=json.loads(row["lesson_json"]),
                            quality=quality))
    return sorted(results, key=lambda r: -r["quality"]["score"])


def absorb(conn, task_id, checkpoint, scope, used, redact, finished_at):
    key = "sqlite_replay" if scope[2] == "sqlite" else "delivery_check"
    rounds = checkpoint["verification"]["rounds"]
    last = rounds[-1]
    final = last[key]
    trial = final.get("peer_trial")
    if not isinstance(trial, dict):
        return
    ref = trial.get("ref")
    if ref not in ("E1", "E2", "E3"):
        return
    sources = final.get("experience_sources", {})
    source = sources.get(ref)
    if not isinstance(source, str) or not offers(conn, scope, source):
        return
    prior = experience.repairs(rounds[:-1], key) if last.get("rework_count", 0) else []
    for sid, action, proof, reason in experience.reviews(
            final.get("reviews"), sources, final, prior, used, scope[2], redact):
        if sid != source:
            continue
        local_id = None
        if action == "confirm":
            lesson = experience.clean(trial.get("adaptation"), redact)
            hashes = artifact_digest(final["sha256"])
            if not lesson or not isinstance(hashes, str) or not hashes:
                return
            local_id = f"{task_id}:peer:{ref}"
            encoded = json.dumps(lesson, ensure_ascii=False)
            if conn.execute("SELECT 1 FROM worker_experiences WHERE session_id=? AND worker_slug=? "
                            "AND kind=? AND lesson_json=?", (*scope, encoded)).fetchone():
                return
            conn.execute("INSERT INTO worker_experiences "
                         "(experience_id,task_id,session_id,worker_slug,kind,lesson_json,learned_at) "
                         "VALUES (?,?,?,?,?,?,?)", (local_id, task_id, *scope, encoded, finished_at))
            conn.execute("INSERT INTO worker_experience_events "
                         "(task_id,source_id,action,artifact,evidence,reason) VALUES (?,?,'confirm',?,?,?)",
                         (task_id, local_id, hashes, proof, reason))
        elif action not in ("obsolete", "correct"):
            return
        conn.execute("INSERT INTO worker_experience_transfers "
                     "(source_id,receiver,task_id,outcome,local_id,evidence) VALUES (?,?,?,?,?,?)",
                     (source, scope[1], task_id, "adopted" if local_id else "rejected", local_id, str(proof)))
        return
