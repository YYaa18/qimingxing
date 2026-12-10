from __future__ import annotations

from brain.plugins.scope import ScopedPluginView
from brain.worker_stages.checkpoint import (
    CHECKPOINT_VERSION,
    build_durable_checkpoint_snapshot,
    restore_durable_checkpoint,
)


def test_checkpoint_v2_roundtrips_plugin_execution_state() -> None:
    scope = ScopedPluginView.freeze(
        plugin_id="demo",
        generation_hash="a" * 64,
        config_epoch=4,
        trust_tier="sandboxed",
    )
    snapshot = build_durable_checkpoint_snapshot(
        next_step=3,
        working_messages=[{"role": "user", "content": "goal"}, {"role": "assistant", "content": "step"}],
        usages=[],
        plugin_scope=[scope.to_dict()],
        expanded_tools=["demo__echo"],
        ptc_remaining=17,
        observation_next_seq=9,
        in_flight_side_effect={"tool": "demo__write", "digest": "b" * 64},
    )
    assert snapshot["version"] == CHECKPOINT_VERSION == 2
    restored = restore_durable_checkpoint({"durable_state": snapshot})
    assert restored is not None
    assert restored.plugin_scope[0]["plugin_id"] == "demo"
    assert restored.expanded_tools == ["demo__echo"]
    assert restored.ptc_remaining == 17
    assert restored.observation_next_seq == 9
    assert restored.in_flight_side_effect["tool"] == "demo__write"


def test_checkpoint_v1_remains_restorable() -> None:
    restored = restore_durable_checkpoint(
        {
            "durable_state": {
                "version": 1,
                "next_step": 2,
                "working_messages": [{"role": "user", "content": "goal"}],
                "usage_ledger": [],
            }
        }
    )
    assert restored is not None
    assert restored.plugin_scope == {}
    assert restored.expanded_tools == []
    assert restored.observation_next_seq == 1
