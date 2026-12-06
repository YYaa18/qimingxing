from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List

from fastapi.testclient import TestClient

from brain.artifact_store import ArtifactStore
from brain.config import AppConfig, OCRConfig, PrivacyConfig, ProfileConfig
from brain.intent_detector import ScreenIntentDetector
from brain.llm_router import LLMRouter
from brain.main import create_app
from brain.screen_router import DeepSeekOCRProvider, OCRProvider, ScreenUnderstandingRouter
from protocol.models import ContextScreenRefPayload


def test_intent_detector_accuracy_and_zero_false_positives() -> None:
    detector = ScreenIntentDetector()
    # General chat must NOT trigger screen capture
    assert detector.detect("今天新加坡天气怎么样") is False
    assert detector.detect("解释一下 Python 装饰器的原理") is False
    assert detector.detect("你好，启明星") is False
    assert detector.detect("我刚才这十几分钟主要在忙什么？") is False

    # Visual references MUST trigger
    assert detector.detect("帮我看看屏幕上这个报错怎么修？") is True
    assert detector.detect("解释一下我现在正在看的这段内容") is True
    assert detector.detect("What is on my screen right now?") is True

    # Explicit user button bypasses NLP check
    assert detector.detect("你好", explicit_action=True) is True


async def test_screen_router_dual_path_vision_and_deepseek_ocr(monkeypatch) -> None:
    app_cfg = AppConfig(
        ocr=OCRConfig(
            provider="deepseek_ocr",
            base_url="https://api.deepseek.com/v1",
            api_key="sk-ocr-dummy-key-1234",
        )
    )

    class FakeOCRResp:
        status_code = 200

        def json(self) -> dict:
            return {"pages": [{"index": 0, "text": "ZeroDivisionError: division by zero"}]}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            assert url == "https://api.deepseek.com/v1/tools/ocr"
            assert kwargs["data"]["purpose"] == "text_recognition"
            return FakeOCRResp()

    import brain.screen_router as sr_mod

    monkeypatch.setattr(sr_mod.httpx, "AsyncClient", FakeAsyncClient)

    ocr = DeepSeekOCRProvider(app_cfg.ocr, app_cfg)
    router = ScreenUnderstandingRouter(ocr)
    screen_ref = ContextScreenRefPayload(
        request_id="req1",
        turn_id="t1",
        status="ok",
        artifact_id="art_1",
        target_app="VS Code",
        target_title="main.py",
    )

    # Path A: Vision direct
    vision_profile = ProfileConfig(
        name="flash", label="Flash", provider="openai_compatible", model="deepseek-flash", supports_vision=True
    )
    msg_a, path_a = await router.prepare_user_message(
        user_text="看看这个报错",
        image_bytes=b"fakejpeg",
        content_type="image/jpeg",
        profile=vision_profile,
        screen_ref=screen_ref,
    )
    assert path_a == "vision"
    assert isinstance(msg_a, list)
    assert msg_a[1]["type"] == "image_url"

    # Path B: DeepSeek OCR fallback
    text_profile = ProfileConfig(
        name="chat", label="Chat", provider="openai_compatible", model="deepseek-chat", supports_vision=False
    )
    msg_b, path_b = await router.prepare_user_message(
        user_text="看看这个报错",
        image_bytes=b"fakejpeg",
        content_type="image/jpeg",
        profile=text_profile,
        screen_ref=screen_ref,
    )
    assert path_b == "ocr"
    assert isinstance(msg_b, str)
    assert "ZeroDivisionError: division by zero" in msg_b


class CaptureSpyRouter(LLMRouter):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.seen_user_contents: List[Any] = []
        self.cancelled_event = asyncio.Event()

    async def stream_chat(
        self,
        messages: List[Dict[str, Any]],
        profile_name: str | None = None,
        *,
        json_mode: bool = False,
    ) -> AsyncIterator[str]:
        self.seen_user_contents.append(messages[-1]["content"])
        user_raw = messages[-1]["content"]
        text_str = str(user_raw)
        if "slow_screen_cancel" in text_str:
            try:
                for i in range(60):
                    await asyncio.sleep(0.02)
                    yield f"chunk{i} "
            except asyncio.CancelledError:
                self.cancelled_event.set()
                raise
        yield "[EMOTION:happy]\n看到画面里的 `SyntaxError` 啦，少了一个冒号。"


class StubOCR(OCRProvider):
    async def extract_text(self, image_bytes: bytes, content_type: str = "image/jpeg") -> str:
        return "SyntaxError: expected ':' at line 12"


def _make_phase2_app(tmp_path: Path, *, timeout_sec: float = 1.5):
    cfg = AppConfig(
        default_profile="vision_mock",
        profiles={
            "vision_mock": ProfileConfig(
                name="vision_mock", label="Vision", provider="mock", model="deepseek-flash", supports_vision=True
            ),
            "text_mock": ProfileConfig(
                name="text_mock", label="Text", provider="mock", model="deepseek-chat", supports_vision=False
            ),
        },
        privacy=PrivacyConfig(default_mode="meta_only"),
    )
    cfg.memory.sqlite_path = ":memory:"
    cfg.memory.extraction.enabled = False
    cfg.tools.enabled = False
    router = CaptureSpyRouter(cfg)
    artifacts = ArtifactStore(base_dir=tmp_path)
    screen_router = ScreenUnderstandingRouter(StubOCR())
    app = create_app(
        config=cfg,
        llm_router=router,
        artifact_store=artifacts,
        screen_router=screen_router,
        capture_timeout_seconds=timeout_sec,
    )
    return app, router, artifacts


def test_run_turn_does_not_precapture_screen_intent(tmp_path: Path) -> None:
    app, router, _artifacts = _make_phase2_app(tmp_path)
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as body_ws:
            body_ws.send_text(json.dumps({
                "v": "1.0", "id": "b1", "ts": 1, "source": "body",
                "type": "system.hello",
                "payload": {"client_name": "body", "role": "body"},
            }))
            while json.loads(body_ws.receive_text())["type"] != "system.welcome":
                pass
            body_ws.send_text(json.dumps({
                "v": "1.0", "id": "b2", "turn_id": "t_no_precapture", "ts": 2,
                "source": "body", "type": "input.text",
                "payload": {"text": "帮我看看屏幕上这个报错"},
            }))
            text = []
            while True:
                event = json.loads(body_ws.receive_text())
                if event["type"] == "output.text_delta":
                    text.append(event["payload"]["delta"])
                if event["type"] == "output.turn_end":
                    break
            assert len(router.seen_user_contents) == 1
            assert "看到画面" in "".join(text)


def test_request_screen_capture_accepts_cancel_event_with_future(tmp_path: Path, monkeypatch) -> None:
    from functools import partial

    app, _router, _artifacts = _make_phase2_app(tmp_path)

    class Conn:
        async def send_envelope(self, envelope):
            return None

    class Senses:
        async def send_envelope(self, envelope):
            if envelope.type != "senses.capture_request":
                return
            request_id = envelope.payload["request_id"]
            future = app.state.hub._pending_captures[request_id]
            future.set_result(ContextScreenRefPayload(
                request_id=request_id,
                turn_id="t_capture_future",
                status="ok",
                artifact_id="art_future",
                width=1280,
                height=720,
            ))

    with TestClient(app) as client:
        hub = app.state.hub
        monkeypatch.setattr(hub, "_get_active_senses", lambda: Senses())
        ref, error = client.portal.call(partial(
            hub._request_screen_capture,
            Conn(),
            "t_capture_future",
            "tool_triggered",
            cancel_event=asyncio.Event(),
        ))
        assert error is None
        assert ref is not None and ref.artifact_id == "art_future"


def test_screen_understand_callback_burns_artifact_and_records_usage(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    from brain.llm_router import LLMUsage

    app, _router, artifacts = _make_phase2_app(tmp_path)
    with TestClient(app) as client:
        hub = app.state.hub
        hub.privacy_mode = "full_on_demand"
        record = artifacts.save(b"jpeg-payload", content_type="image/jpeg", filename="shot.jpg")

        async def fake_capture(*args, **kwargs):
            return ContextScreenRefPayload(
                request_id="req1", turn_id="t_screen_tool", status="ok",
                artifact_id=record.artifact_id, width=1280, height=720,
                target_app="VS Code", target_title="main.py",
            ), None

        monkeypatch.setattr(hub, "_request_screen_capture", fake_capture)
        usages: List[LLMUsage] = []
        from functools import partial
        result = client.portal.call(partial(
            hub._screen_understand,
            conn=SimpleNamespace(), turn_id="t_screen_tool", question="读取报错",
            cancel_event=asyncio.Event(), trace_emitter=None,
            trace_id="trc_screen_tool", parent_span_id="", usage_collector=usages,
        ))
        assert result.ok is True
        assert "SyntaxError" in result.output
        assert record.artifact_id not in result.output
        assert artifacts.get_path(record.artifact_id) is None
        assert len(usages) == 1 and usages[0].slot == "vision_ocr"


def test_screen_understand_callback_blocks_privacy_and_burns_late_artifact(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    app, _router, artifacts = _make_phase2_app(tmp_path)
    with TestClient(app) as client:
        hub = app.state.hub
        hub.privacy_mode = "meta_only"
        capture_calls = 0

        async def fake_capture(*args, **kwargs):
            nonlocal capture_calls
            capture_calls += 1
            raise AssertionError("privacy mode must block before capture")

        monkeypatch.setattr(hub, "_request_screen_capture", fake_capture)
        from functools import partial
        denied = client.portal.call(partial(
            hub._screen_understand,
            conn=SimpleNamespace(), turn_id="t_privacy", question="",
            cancel_event=asyncio.Event(), trace_emitter=None,
            trace_id="trc_privacy", parent_span_id="", usage_collector=[],
        ))
        assert denied.ok is False and denied.status == "denied"
        assert capture_calls == 0

        hub.privacy_mode = "full_on_demand"
        record = artifacts.save(b"jpeg-payload", content_type="image/jpeg", filename="shot.jpg")

        async def late_privacy(*args, **kwargs):
            return ContextScreenRefPayload(
                request_id="req2", turn_id="t_privacy_late", status="privacy_blocked",
                artifact_id=record.artifact_id,
            ), None

        monkeypatch.setattr(hub, "_request_screen_capture", late_privacy)
        blocked = client.portal.call(partial(
            hub._screen_understand,
            conn=SimpleNamespace(), turn_id="t_privacy_late", question="",
            cancel_event=asyncio.Event(), trace_emitter=None,
            trace_id="trc_privacy_late", parent_span_id="", usage_collector=[],
        ))
        assert blocked.ok is False and blocked.status == "blocked"
        assert artifacts.get_path(record.artifact_id) is None


async def test_vision_chat_does_not_downgrade_to_non_vision_ocr_slot() -> None:
    from brain.config import ModelRoutingConfig, ProviderConfig, SlotRouteConfig

    cfg = AppConfig(
        providers={
            "deepseek": ProviderConfig(
                name="deepseek",
                label="DeepSeek",
                protocol="openai_compatible",
                base_url="https://api.deepseek.com/v1",
                api_key="sk-ds",
                models=["deepseek-chat"],
            ),
            "gemini": ProviderConfig(
                name="gemini",
                label="Gemini",
                protocol="gemini_native",
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key="AIzaDummy",
                models=["gemini-4-hydrogen"],
            ),
        },
        model_capabilities={
            "deepseek/deepseek-chat": {"supports_vision": False},
            "gemini/gemini-4-hydrogen": {"supports_vision": True},
        },
        has_explicit_routing=True,
        model_routing=ModelRoutingConfig(
            chat=SlotRouteConfig(provider="gemini", model="gemini-4-hydrogen"),
            vision_ocr=SlotRouteConfig(provider="deepseek", model="deepseek-chat"),
        ),
    )
    router = ScreenUnderstandingRouter(DeepSeekOCRProvider(cfg.ocr, cfg), config=cfg)
    chat_prof = cfg.resolve_slot_profile("chat")
    assert chat_prof.supports_vision is True

    screen_ref = ContextScreenRefPayload(
        request_id="r_mime",
        turn_id="t_mime",
        status="ok",
        artifact_id="art_mime",
        target_app="用户直投图片",
        target_title="shot.png",
    )
    msg, path = await router.prepare_user_message(
        user_text="图里有什么",
        image_bytes=b"\x89PNG\r\n\x1a\nfakepng",
        content_type="application/octet-stream",
        profile=chat_prof,
        screen_ref=screen_ref,
    )
    assert path == "vision"
    assert isinstance(msg, list)
    url = msg[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
