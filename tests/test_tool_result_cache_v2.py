from __future__ import annotations

from brain.tools.base import ToolResult
from brain.tools.result_cache import ToolResultCache


def test_result_cache_v2_deep_copies_structured_fields_and_metadata(tmp_path) -> None:
    path = tmp_path / "cache.json"
    cache = ToolResultCache(persist_path=path)
    value = {"items": [{"name": "original"}]}
    card = {"actions": [{"id": "open"}]}
    metadata = {"nested": {"items": [1]}}
    cache.put("web_search", {"q": "x"}, ToolResult(
        ok=True, output="ok", structured_value=value, card_intent=card, metadata=metadata))
    value["items"][0]["name"] = "mutated"
    card["actions"].clear()
    metadata["nested"]["items"].append(2)
    first = cache.get("web_search", {"q": "x"})
    assert first is not None
    assert first.structured_value == {"items": [{"name": "original"}]}
    assert first.card_intent == {"actions": [{"id": "open"}]}
    assert first.metadata["nested"] == {"items": [1]}
    first.structured_value["items"].clear()
    first.card_intent["actions"].clear()
    first.metadata["nested"]["items"].clear()
    second = cache.get("web_search", {"q": "x"})
    assert second.structured_value == {"items": [{"name": "original"}]}
    assert second.card_intent == {"actions": [{"id": "open"}]}
    reloaded = ToolResultCache(persist_path=path).get("web_search", {"q": "x"})
    assert reloaded.structured_value == {"items": [{"name": "original"}]}
    assert reloaded.card_intent == {"actions": [{"id": "open"}]}


def test_plugin_generation_and_config_epoch_are_part_of_cache_key() -> None:
    cache = ToolResultCache()
    result = ToolResult(ok=True, output="ok", structured_value={"v": 1})
    cache.put("plugin__read", {}, result, plugin_id="p", generation_hash="g1", config_epoch=1)
    assert cache.get("plugin__read", {}, plugin_id="p", generation_hash="g1", config_epoch=1) is not None
    assert cache.get("plugin__read", {}, plugin_id="p", generation_hash="g2", config_epoch=1) is None
    assert cache.get("plugin__read", {}, plugin_id="p", generation_hash="g1", config_epoch=2) is None
    assert cache.get("plugin__read", {}, plugin_id="other", generation_hash="g1", config_epoch=1) is None
    assert cache.get("plugin__read", {}) is None
