import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from brain.llm_router import LLMCompletionResult, LLMUsage
from brain.worker_stages import exploration
from brain.worker_stages.delivery_check import freeze_delivery
from tests.test_worker_interaction import SPEC, STEPS


CONTROLS = {"go": {"tag": "button"}, "amount": {"tag": "input"},
            "unit": {"tag": "select", "options": ["1", "2"]},
            "error": {"tag": "p"}, "total": {"tag": "p"}}
CASE = {"name": "重复动作", "basis": "计算保持结果", "steps": [
    {"action": "click", "target": "go", "count": 2, "expect": {"total": "4"}}]}


@pytest.mark.parametrize("steps", [
    STEPS[:1], [], [dict(CASE["steps"][0], count=True)], [dict(CASE["steps"][0], count=6)],
    [dict(CASE["steps"][0], target="unknown")], [dict(CASE["steps"][0], action="eval")],
    [dict(CASE["steps"][0], expect={"amount": "4"})],
    [dict(STEPS[0], value="404")], [dict(STEPS[0], count=2)], [dict(STEPS[0], script="42")],
    [dict(STEPS[0], expect={"fake": "0"})], [CASE["steps"][0]] * 13,
])
def test_reject_invalid_or_duplicate_scenario(steps):
    with pytest.raises(ValueError):
        exploration.validate_cases([dict(CASE, steps=steps)], STEPS, CONTROLS)


def test_binding_and_explicit_scope():
    assert freeze_delivery(dict(SPEC, explore=False))["explore"] is False
    with pytest.raises(ValueError):
        freeze_delivery(dict(SPEC, explore="false"))
    with pytest.raises(ValueError):
        freeze_delivery({"kind": "html", "required_text": ["a"], "explore": True})
    original = exploration.binding("a", SPEC)
    assert original != exploration.binding("b", SPEC)
    assert original != exploration.binding("a", dict(SPEC, interactions=STEPS[:1]))
    assert original == exploration.binding("a", dict(reversed(list(SPEC.items()))))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["valid", "bad_json", "timeout", "tool", "sensitive"])
async def test_planner_never_executes_tools_and_bills_returned_usage(mode):
    usage = LLMUsage(model="critic", prompt_tokens=22)
    raw = json.dumps({"cases": [CASE]})
    result = LLMCompletionResult(content="{" if mode == "bad_json" else raw, usage=usage)
    if mode == "tool":
        result.tool_calls = [object()]
    request = AsyncMock(return_value=result, side_effect=TimeoutError if mode == "timeout" else None)
    charge = AsyncMock()
    redact = lambda s: s.replace("go", "REDACTED") if mode == "sensitive" else s
    cases = await exploration.design(SimpleNamespace(complete_with_tools=request), "critic", "目标",
                                     SPEC, CONTROLS, redact, charge, 1)
    assert cases == ([CASE] if mode == "valid" else None)
    assert request.call_args.kwargs["tools"] == []
    assert charge.await_count == int(mode != "timeout")


@pytest.mark.asyncio
async def test_multiple_failed_cases_are_reported_without_publishing_partial_results():
    from tests.test_worker_interaction import BODY, HTML, fence, need_engine
    from brain.worker_stages.delivery_check import check_delivery
    need_engine(HTML)
    inventory = {}
    body = BODY.replace('<p id="total">', '<div id="meter" role="img" aria-label="共四席"></div><p id="total">')
    result = await check_delivery(fence(HTML, body), SPEC, inventory=inventory)
    assert inventory["meter"]["ariaLabel"] == "共四席"
    assert inventory["meter"]["visibleText"] == ""
    assert inventory["total"]["visibleText"] == "4"
    assert inventory["amount"]["visibleText"] is None
    assert result["status"] == "passed"
    cases = [dict(CASE, steps=[
        {"action": "fill", "target": "amount", "value": str(value)},
        {"action": "click", "target": "go", "expect": {"total": "0"}},
    ]) for value in (3, 17)]
    exploration.validate_cases(cases, STEPS, inventory)
    bad = await exploration.replay(result["_files"], SPEC, cases, 30)
    assert bad["status"] == "rejected" and "_files" not in bad
    assert "实际 '3'" in bad["issue"] and "实际 '17'" in bad["issue"]
