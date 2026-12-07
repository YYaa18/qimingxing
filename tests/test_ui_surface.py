from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.hub.core import Hub
from brain.llm_router import LLMRouter, LLMUsage
from brain.tools.base import ToolExecutionContext
from brain.tools.ui_surface_tool import (
    MAX_INTERACTIVE_HTML_BYTES,
    RenderUISurfaceTool,
    sanitize_interactive_html,
)
from protocol.models import InputActionPayload, OutputCardPayload, make_envelope


def test_sanitize_interactive_html_strips_external_vectors_and_keeps_inline() -> None:
    dirty = """
    <style>.box { color: var(--qmx-text); background: url('https://cdn.example.invalid/bg.png'); }</style>
    <iframe src="https://cdn.example.invalid/frame"></iframe>
    <script src="https://cdn.example.invalid/lib.js"></script>
    <div class="box">
      <a href="javascript:void(0)">bad</a>
      <img src="https://cdn.example.invalid/pixel.gif" />
      <img src="data:image/png;base64,AAAA" />
      <svg viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" /></svg>
    </div>
    <script>window.qmx.saveState({ok: true});</script>
    """
    clean = sanitize_interactive_html(dirty)
    assert "<iframe" not in clean.lower()
    assert "cdn.example.invalid" not in clean
    assert "javascript:void" not in clean
    # Inline SVG, data-URI images, theme CSS vars, and inline JS are preserved.
    assert "var(--qmx-text)" in clean
    assert "data:image/png;base64,AAAA" in clean
    assert "<svg" in clean
    assert "window.qmx.saveState" in clean


@pytest.mark.asyncio
async def test_render_ui_surface_emits_a2ui_aligned_card_and_enforces_size_limit() -> None:
    emitted: List[OutputCardPayload] = []

    async def _capture(card: OutputCardPayload) -> None:
        emitted.append(card)

    tool = RenderUISurfaceTool()
    ctx = ToolExecutionContext(
        turn_id="t_ui_1",
        session_id="s1",
        config=AppConfig(),
        on_emit_card=_capture,
    )

    # Oversized HTML is rejected cleanly.
    big = await tool.execute(
        {
            "title": "超大组件",
            "html": "<div>" + ("a" * (MAX_INTERACTIVE_HTML_BYTES + 100)) + "</div>",
            "fallback_markdown": "fallback",
        },
        ctx,
    )
    assert big.ok is False
    assert emitted == []

    # Valid interactive calculator emits A2UI-aligned surface payload.
    res = await tool.execute(
        {
            "title": "复利计算器",
            "html": "<div><input id='p' type='range' /><button onclick=\"window.qmx.sendAction('save_plan')\">保存</button></div>",
            "fallback_markdown": "本金 10 万，年化 3.5%，5 年本息约 11.88 万。",
            "data_model": {"principal": 100000, "rate": 3.5, "years": 5},
            "height_hint": 280,
            "actions": [
                {"id": "save_plan", "label": "基于此方案生成说明", "prompt": "请根据我调整后的复利参数写一份简洁说明。"}
            ],
        },
        ctx,
    )
    assert res.ok is True
    assert len(emitted) == 1
    card = emitted[0]
    assert card.card_type == "interactive_html"
    assert card.catalog_id == "qmx.interactive_html"
    assert card.surface_version == 1
    assert card.props["height_hint"] == 280
    assert "window.qmx.sendAction" in card.props["html"]
    assert card.data_model == {"principal": 100000, "rate": 3.5, "years": 5}
    assert [a.id for a in card.actions] == ["save_plan", "dismiss"]
    assert card.actions[0].prompt == "请根据我调整后的复利参数写一份简洁说明。"


@pytest.mark.asyncio
async def test_hub_handles_registered_surface_action_and_blocks_forged_actions() -> None:
    cfg = AppConfig()
    cfg.tools.enabled = False
    cfg.profiles["mock_local"] = ProfileConfig(
        name="mock_local",
        label="Mock",
        provider="mock",
        model="qimingxing-mock-v1",
    )

    class _CaptureRouter(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.last_user_prompt = ""

        async def stream_chat(self, messages, *, profile_name=None, **kwargs):
            self.last_user_prompt = str(messages[-1].get("content") or "")
            self.last_usage = LLMUsage(prompt_tokens=20, completion_tokens=5, total_tokens=25)
            yield "[EMOTION:happy] 已按新参数整理完成。"

    class _DummyWS:
        def __init__(self) -> None:
            self.sent: List[Dict[str, Any]] = []

        async def send_text(self, text: str) -> None:
            self.sent.append(json.loads(text))

    router = _CaptureRouter(cfg)
    hub = Hub(llm_router=router, config=cfg)
    ws = _DummyWS()
    conn = hub.register(ws)
    conn.role = "body"

    hub._register_card_actions(
        "card_calc_1",
        ["save_plan", "dismiss"],
        action_prompts={"save_plan": "请根据我调整后的复利参数写一份简洁说明。"},
    )

    # Forged action ID must be rejected with invalid_card_action.
    forged_env = make_envelope(
        "body",
        "input.action",
        InputActionPayload(action="unknown_cmd", card_id="card_calc_1", data={"x": 1}),
    )
    await hub._handle_action(conn, forged_env, InputActionPayload(action="unknown_cmd", card_id="card_calc_1"))
    assert any(
        m.get("type") == "system.error" and m.get("payload", {}).get("code") == "invalid_card_action"
        for m in ws.sent
    )

    # Registered action starts a turn with server prompt + sanitized interactive state data.
    valid_payload = InputActionPayload(
        action="save_plan",
        card_id="card_calc_1",
        data={"principal": 200000, "years": 10},
    )
    valid_env = make_envelope("body", "input.action", valid_payload)
    await hub._handle_action(conn, valid_env, valid_payload)
    if conn.active_task is not None:
        await conn.active_task
    assert "请根据我调整后的复利参数写一份简洁说明。" in router.last_user_prompt
    assert "200000" in router.last_user_prompt
