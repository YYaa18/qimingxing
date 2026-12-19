import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from brain.config import AppConfig
from brain.tools.base import ToolExecutionContext
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.worker_stages.delivery_check import check_delivery, freeze_delivery
from tests.test_worker_delivery_check import HTML, fence, need_engine


STEPS = [
    {"action": "select", "target": "unit", "value": "2", "expect": {"total": "8"}},
    {"action": "fill", "target": "amount", "value": "-7"},
    {"action": "press", "target": "amount", "value": "Enter", "expect": {"total": None, "error": "无效"}},
    {"action": "fill", "target": "amount", "value": "5"},
    {"action": "click", "target": "go", "expect": {"total": "10", "error": None}},
    {"action": "click", "target": "reset", "expect": {"total": "4", "error": None}},
]
SPEC = {**HTML, "interactions": STEPS}
BODY = """<style>body{background:white;color:black}input{width:80px}</style>
<h1>净额 退款</h1>
<select id="unit"><option value="1">单倍</option><option value="2">双倍</option></select>
<input id="amount" value="4">
<button id="go">计算</button><button id="reset">重置</button>
<p id="total">4</p><p id="error" hidden>无效</p>
<script>
const get = id=>document.getElementById(id);
function calc(){
 const n=Number(get('amount').value);
 get('error').hidden=n>0;
 get('total').hidden=!(n>0);
 get('total').textContent=String(n*get('unit').value);
}
get('unit').onchange=calc;
get('go').onclick=calc;
get('amount').onkeydown=e=>{if(e.key==='Enter')calc()};
get('reset').onclick=()=>{get('unit').value='1';get('amount').value='4';calc()};
</script>"""


@pytest.mark.parametrize("steps", [
    [], STEPS * 3, [STEPS[1]], [dict(STEPS[0], target="body *")],
    [dict(STEPS[0], action="evaluate")], [dict(STEPS[2], value="Meta+L")],
    [dict(STEPS[0], expect={})], [dict(STEPS[0], url="https://example.invalid/")],
    [dict(STEPS[0], expect={"total": 8})],
])
def test_freeze_refuses_ambiguous_or_unsafe_steps(steps):
    with pytest.raises(ValueError):
        freeze_delivery(dict(SPEC, interactions=steps))


@pytest.mark.asyncio
async def test_all_views_recover_and_keep_original_contract():
    need_engine(HTML)
    raw = json.loads(json.dumps(SPEC))
    spec = freeze_delivery(raw)
    raw["interactions"].clear()
    result = await check_delivery(fence(HTML, BODY), spec)
    files = result.pop("_files", {})
    assert result["status"] == "passed", result
    from brain.worker_stages.evidence import VIEWS
    assert len(result["checks"]) == len(VIEWS) * (1 + len(STEPS))
    assert len(files) == 5 + len(STEPS) + 3
    assert files["375-light-step-3.png"] != files["375-light-step-5.png"]
    assert spec == SPEC


@pytest.mark.asyncio
@pytest.mark.parametrize("old,new,expected", [
    ("n*get('unit').value", "n", "实际 '4'"),
    ("hidden=!(n>0)", "hidden=false", "#total 预期 None"),
    ("get('error').hidden=n>0", "if(n<0)get('error').hidden=false", "#error 预期 None"),
    ("get('unit').onchange=calc", "get('unit').onchange=()=>{throw Error('x')}", "脚本异常"),
    ("get('unit').onchange=calc", "get('unit').onchange=()=>{calc();fetch('/data')}", "受限操作"),
    ("<script>", "<script>document.body.style.minWidth='1100px';", "横向溢出"),
    ("<script>", "<script>if(matchMedia('(prefers-color-scheme:dark)').matches)document.body.style.minWidth='1100px';", "375-dark"),
    ("<script>", "<script>document.querySelectorAll=()=>[];document.body.style.minWidth='1100px';", "横向溢出"),
])
async def test_browser_detects_broken_transitions(old, new, expected):
    need_engine(HTML)
    result = await check_delivery(fence(HTML, BODY.replace(old, new)), SPEC)
    assert result["status"] == "rejected" and expected in result["issue"], result
    assert "_files" not in result


@pytest.mark.asyncio
async def test_no_change_cannot_prove_action():
    need_engine(HTML)
    spec = dict(SPEC, interactions=[STEPS[-1]])
    result = await check_delivery(fence(HTML, BODY), spec)
    assert result["status"] == "rejected" and "状态变化" in result["issue"]


@pytest.mark.asyncio
async def test_failed_dispatch_cannot_drop_interactions():
    runner = SimpleNamespace(submit=AsyncMock())
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=AppConfig(),
                               task_runner=runner, dispatch_input="生成并验证交互页面")
    tool = TaskDispatchTool()
    for delivery in [dict(SPEC, interactions=[]), HTML]:
        result = await tool.execute(dict(goal="验收", include_request=True, delivery_check=delivery), ctx)
        assert not result.ok
    runner.submit.assert_not_awaited()
