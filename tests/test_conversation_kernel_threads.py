from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List

import pytest
from fastapi.testclient import TestClient

from brain.config import AppConfig
from brain.config_models import ProfileConfig
from brain.context_store import ContextStore
from brain.hub import Hub
from brain.llm_router import LLMRouter
from brain.main import create_app
from brain.memory.models import normalize_thread_id
from brain.memory.sqlite_store import SQLiteMemoryStore
from protocol.models import (
    InputActionPayload,
    InputTextPayload,
    OutputTurnEndPayload,
    OutputTurnStartPayload,
    make_envelope,
)


class _RecordingLLMRouter(LLMRouter):
    """Captures the exact chat messages sent to the LLM for each turn."""

    def __init__(self, cfg: AppConfig) -> None:
        super().__init__(cfg)
        self.recorded_calls: List[List[Dict[str, Any]]] = []

    async def stream_chat(  # type: ignore[override]
        self,
        messages: List[Dict[str, Any]],
        *,
        profile_name: str | None = None,
        tools: List[Dict[str, Any]] | None = None,
        usage_collector: Any = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        self.recorded_calls.append(list(messages))
        last_user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_user = str(m.get("content") or "")
                break
        yield f"收到：{last_user}"


def test_protocol_thread_id_fields_and_defaults() -> None:
    txt = InputTextPayload(text="hello", thread_id="th_abc123456789")
    assert txt.thread_id == "th_abc123456789"
    assert InputTextPayload(text="legacy").thread_id is None

    act = InputActionPayload(action="thread_new", thread_id="th_abc123456789")
    assert act.thread_id == "th_abc123456789"
    assert InputActionPayload(action="clear_history").thread_id is None

    start = OutputTurnStartPayload(profile="mock", thread_id="th_abc123456789")
    assert start.thread_id == "th_abc123456789"
    assert OutputTurnStartPayload(profile="mock").thread_id == ""

    end = OutputTurnEndPayload(finish_reason="completed", thread_id="th_abc123456789")
    assert end.thread_id == "th_abc123456789"
    assert OutputTurnEndPayload().thread_id == ""

    assert normalize_thread_id(None) is None
    assert normalize_thread_id("default") is None
    assert normalize_thread_id("  th_0123456789ab  ") == "th_0123456789ab"


@pytest.mark.asyncio
async def test_sqlite_multi_thread_sessions_and_summaries(tmp_path: Path) -> None:
    store = SQLiteMemoryStore(tmp_path / "memory.db")
    await store.initialize()
    try:
        s1 = await store.get_or_create_session("th_alpha000001", title="架构设计")
        s2 = await store.get_or_create_session("th_beta0000002", title="财报核对")
        surface = await store.get_or_create_session("surface_sheet_01", title="表格临时抽屉")

        assert s1.status == "active"
        assert s2.status == "active"
        assert surface.status == "active"

        await store.append_message(
            session_id=s1.session_id,
            turn_id="turn_a1",
            role="user",
            content="帮我分析对话内核架构",
        )
        await store.append_message(
            session_id=s1.session_id,
            turn_id="turn_a1",
            role="assistant",
            content="核心是 thread_id == session_id。",
        )
        await store.append_message(
            session_id=s2.session_id,
            turn_id="turn_b1",
            role="user",
            content="Q1 营收同比如何？",
        )

        # Default list excludes surface_* ephemeral sessions
        summaries = await store.list_session_summaries(limit=20)
        ids = [item["thread_id"] for item in summaries]
        assert "th_alpha000001" in ids
        assert "th_beta0000002" in ids
        assert "surface_sheet_01" not in ids

        alpha_summary = next(x for x in summaries if x["thread_id"] == "th_alpha000001")
        assert alpha_summary["title"] == "架构设计"
        assert alpha_summary["turn_count"] == 1
        assert "thread_id == session_id" in alpha_summary["preview"]

        # Archiving one thread must not touch sibling threads
        archived = await store.archive_session("th_beta0000002", archived=True)
        assert archived is not None and archived.status == "archived"

        active_after = await store.list_session_summaries(include_archived=False)
        assert [x["thread_id"] for x in active_after] == ["th_alpha000001"]

        all_after = await store.list_session_summaries(include_archived=True)
        assert {x["thread_id"] for x in all_after} == {"th_alpha000001", "th_beta0000002"}

        # Rename thread
        renamed = await store.update_session_title("th_alpha000001", "统一对话内核评审")
        assert renamed is not None and renamed.title == "统一对话内核评审"
    finally:
        await store.close()


def _receive_until_type(ws: Any, expected_type: str) -> Dict[str, Any]:
    for _ in range(40):
        msg = ws.receive_json()
        if msg.get("type") == expected_type:
            return msg
    raise AssertionError(f"Did not receive {expected_type}")


def _drain_turn_envelopes(ws: Any) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    for _ in range(80):
        msg = ws.receive_json()
        frames.append(msg)
        if msg.get("type") == "output.turn_end":
            break
    return frames


def test_ws_multi_thread_isolation_actions_and_rest_api(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.default_profile = "mock"
    cfg.profiles["mock"] = ProfileConfig(
        name="mock",
        label="Mock",
        provider="mock",
        model="mock-v1",
    )
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.auto_extract_after_turn = False
    cfg.audio.tts.enabled = False
    cfg.tools.enabled = False

    router = _RecordingLLMRouter(cfg)
    app = create_app(config=cfg, llm_router=router)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_text(
                make_envelope(
                    "body",
                    "system.hello",
                    {
                        "role": "body",
                        "client_name": "test_shell",
                        "client_type": "body_macos",
                        "platform": "macos",
                    },
                ).model_dump_json()
            )
            # Drain welcome + privacy_state
            ws.receive_json()
            ws.receive_json()

            # Turn 1 on Thread A
            ws.send_text(
                make_envelope(
                    "body",
                    "input.text",
                    InputTextPayload(text="线程A密码是橘子汽水", thread_id="th_alpha111111"),
                ).model_dump_json()
            )
            frames_a1 = _drain_turn_envelopes(ws)
            start_a1 = next(f for f in frames_a1 if f["type"] == "output.turn_start")
            end_a1 = next(f for f in frames_a1 if f["type"] == "output.turn_end")
            assert start_a1["payload"]["thread_id"] == "th_alpha111111"
            assert end_a1["payload"]["thread_id"] == "th_alpha111111"

            # Turn 1 on Thread B — must NOT see Thread A's message
            ws.send_text(
                make_envelope(
                    "body",
                    "input.text",
                    InputTextPayload(text="线程B讨论天气", thread_id="th_beta2222222"),
                ).model_dump_json()
            )
            frames_b1 = _drain_turn_envelopes(ws)
            start_b1 = next(f for f in frames_b1 if f["type"] == "output.turn_start")
            end_b1 = next(f for f in frames_b1 if f["type"] == "output.turn_end")
            assert start_b1["payload"]["thread_id"] == "th_beta2222222"
            assert end_b1["payload"]["thread_id"] == "th_beta2222222"

            call_b1_text = "\n".join(str(m.get("content", "")) for m in router.recorded_calls[1])
            assert "橘子汽水" not in call_b1_text

            # Turn 2 back on Thread A — MUST see Thread A's earlier turn, NOT Thread B
            ws.send_text(
                make_envelope(
                    "body",
                    "input.text",
                    InputTextPayload(text="我刚才在线程A说的密码是什么？", thread_id="th_alpha111111"),
                ).model_dump_json()
            )
            _drain_turn_envelopes(ws)
            call_a2_text = "\n".join(str(m.get("content", "")) for m in router.recorded_calls[2])
            assert "橘子汽水" in call_a2_text
            assert "线程B讨论天气" not in call_a2_text

            # Action: thread_new creates a fresh thread without destroying alpha or beta
            ws.send_text(
                make_envelope(
                    "body",
                    "input.action",
                    InputActionPayload(
                        action="thread_new",
                        thread_id="th_alpha111111",
                        data={"new_thread_id": "th_gamma333333", "title": "新话题Gamma"},
                    ),
                ).model_dump_json()
            )
            status_frame = _receive_until_type(ws, "output.tool_status")
            assert status_frame["payload"]["tool"] == "thread"

            # Action: thread-scoped clear_history archives ONLY beta
            ws.send_text(
                make_envelope(
                    "body",
                    "input.action",
                    InputActionPayload(action="clear_history", thread_id="th_beta2222222"),
                ).model_dump_json()
            )
            clear_frame = _receive_until_type(ws, "output.tool_status")
            assert clear_frame["payload"]["tool"] == "memory"

        # REST API verification
        list_resp = client.get("/api/threads")
        assert list_resp.status_code == 200
        active_ids = {t["thread_id"] for t in list_resp.json()["threads"]}
        assert "th_alpha111111" in active_ids
        assert "th_gamma333333" in active_ids
        assert "th_beta2222222" not in active_ids  # archived by scoped clear_history

        detail_resp = client.get("/api/threads/th_alpha111111")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["thread_id"] == "th_alpha111111"
        assert detail["turn_count"] == 2
        assert detail["turns"][0]["prompt"] == "线程A密码是橘子汽水"
        assert "橘子汽水" in detail["turns"][0]["answer"]

        patch_resp = client.patch(
            "/api/threads/th_alpha111111",
            json={"title": "线程A已重命名"},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["title"] == "线程A已重命名"

        create_resp = client.post(
            "/api/threads",
            json={"thread_id": "th_rest4444444", "title": "REST创建"},
        )
        assert create_resp.status_code == 200
        assert create_resp.json()["thread_id"] == "th_rest4444444"

        missing_resp = client.get("/api/threads/th_does_not_exist")
        assert missing_resp.status_code == 404
