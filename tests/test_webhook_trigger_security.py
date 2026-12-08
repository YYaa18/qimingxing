from __future__ import annotations

import json
import time
import pytest
from fastapi.testclient import TestClient

from brain.config import AppConfig
from brain.main import create_app
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.triggers.adapters.webhook import (
    WEBHOOK_MAX_BODY_BYTES,
    compute_webhook_signature,
)


def _build_test_client(tmp_path) -> TestClient:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "mem.db")
    store = SQLiteMemoryStore(tmp_path / "mem.db")
    app = create_app(config=cfg, memory_backend=store)
    return TestClient(app)


def test_connectors_catalog_and_webhook_security_gates(tmp_path) -> None:
    with _build_test_client(tmp_path) as client:
        # 1. List builtin connectors
        r_list = client.get("/api/connectors")
        assert r_list.status_code == 200
        ids = [c["manifest"]["connector_id"] for c in r_list.json()["connectors"]]
        assert set(["local_fs", "macos_native", "webhook"]).issubset(ids)

        # 2. Toggle webhook connector on
        r_toggle = client.post(
            "/api/connectors/webhook/toggle", json={"enabled": True}
        )
        assert r_toggle.status_code == 200
        assert r_toggle.json()["connector"]["enabled"] is True

        # 3. Create webhook trigger -> returns one-time secret
        r_create = client.post(
            "/api/triggers",
            json={
                "connector_id": "webhook",
                "event_type": "webhook.received",
                "name": "CI 告警",
                "action_kind": "proactive_notice",
                "cooldown_sec": 0,
            },
        )
        assert r_create.status_code == 201
        data = r_create.json()
        tid = data["trigger"]["trigger_id"]
        secret = data["webhook_secret"]
        assert len(secret) == 64

        body_bytes = json.dumps({"title": "deploy failed"}).encode("utf-8")
        now_ts = str(int(time.time()))

        # 4. Missing or invalid HMAC -> 401
        r_no_sig = client.post(
            f"/api/triggers/webhook/{tid}",
            content=body_bytes,
            headers={"content-type": "application/json"},
        )
        assert r_no_sig.status_code == 401

        r_bad_sig = client.post(
            f"/api/triggers/webhook/{tid}",
            content=body_bytes,
            headers={
                "content-type": "application/json",
                "x-qmx-timestamp": now_ts,
                "x-qmx-signature": "sha256=deadbeef",
            },
        )
        assert r_bad_sig.status_code == 401

        # 5. Stale timestamp (> 5 min) -> 401
        stale_ts = str(int(time.time()) - 600)
        stale_sig = compute_webhook_signature(secret, stale_ts, body_bytes)
        r_stale = client.post(
            f"/api/triggers/webhook/{tid}",
            content=body_bytes,
            headers={
                "content-type": "application/json",
                "x-qmx-timestamp": stale_ts,
                "x-qmx-signature": stale_sig,
            },
        )
        assert r_stale.status_code == 401

        # 6. Non-JSON content-type -> 415
        r_ct = client.post(
            f"/api/triggers/webhook/{tid}",
            content=b"plain=text",
            headers={"content-type": "text/plain"},
        )
        assert r_ct.status_code == 415

        # 7. Oversized payload (> 256 KB) -> 413
        huge_body = json.dumps({"blob": "x" * (WEBHOOK_MAX_BODY_BYTES + 100)}).encode("utf-8")
        huge_sig = compute_webhook_signature(secret, now_ts, huge_body)
        r_huge = client.post(
            f"/api/triggers/webhook/{tid}",
            content=huge_body,
            headers={
                "content-type": "application/json",
                "x-qmx-timestamp": now_ts,
                "x-qmx-signature": huge_sig,
            },
        )
        assert r_huge.status_code == 413

        # 8. Valid HMAC -> dispatched, replay same Idempotency-Key -> deduped
        valid_sig = compute_webhook_signature(secret, now_ts, body_bytes)
        headers = {
            "content-type": "application/json",
            "x-qmx-timestamp": now_ts,
            "x-qmx-signature": valid_sig,
            "idempotency-key": "ci-run-42",
        }
        r_ok = client.post(
            f"/api/triggers/webhook/{tid}", content=body_bytes, headers=headers
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["decision"] == "dispatched"

        r_replay = client.post(
            f"/api/triggers/webhook/{tid}", content=body_bytes, headers=headers
        )
        assert r_replay.status_code == 200
        assert r_replay.json()["decision"] == "deduped"
