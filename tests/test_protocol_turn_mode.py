from __future__ import annotations

import pytest
from pydantic import ValidationError

from protocol.models import InputActionPayload, InputTextPayload


def test_input_text_keeps_legacy_payload_valid() -> None:
    payload = InputTextPayload(text="hello")

    assert payload.turn_mode is None
    assert payload.source_text is None
    assert payload.model_dump(exclude_none=True) == {
        "text": "hello",
        "attachments": [],
        "context_refs": [],
        "selected_skill_ids": [],
        "allow_worker_mention_fallback": True,
        "permission_mode": "confirm",
    }


def test_input_text_accepts_rewrite_mode_and_source() -> None:
    payload = InputTextPayload(
        text="把这段话改正式一点",
        turn_mode="rewrite",
        source_text="原话",
    )

    assert payload.turn_mode == "rewrite"
    assert payload.source_text == "原话"


def test_input_text_accepts_insert_mode_and_cursor_context() -> None:
    payload = InputTextPayload(
        text="在这里写一句开场白",
        turn_mode="insert",
        source_text="光标前后的上下文",
    )

    assert payload.turn_mode == "insert"
    assert payload.source_text == "光标前后的上下文"


def test_input_action_accepts_turn_mode() -> None:
    payload = InputActionPayload(
        action="more_hint",
        card_id="card_1",
        turn_mode="rewrite",
        source_text="原话",
    )

    assert payload.turn_mode == "rewrite"
    assert payload.source_text == "原话"


def test_unknown_turn_mode_is_rejected() -> None:
    with pytest.raises(ValidationError):
        InputTextPayload(text="x", turn_mode="chat")


def test_schema_exposes_optional_fields() -> None:
    properties = InputTextPayload.model_json_schema()["properties"]

    assert "turn_mode" in properties
    assert "source_text" in properties
