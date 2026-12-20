import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from brain.config import AppConfig, ProfileConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import ToolExecutionContext
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.registry import ToolRegistry

from brain.worker_stages import visual_critic
from brain.worker_stages.delivery_check import check_delivery, freeze_delivery

PYTHON = {"kind": "python", "cases": [{"input": [-8, 1, 7], "expected": 0}, {"input": [4], "expected": 4}]}
EXCEL = {"kind": "excel", "expected": {"汇总!B1": 6},
         "variations": [{"inputs": {"Data!A1": -2}, "expected": {"汇总!B1": -4}}]}
HTML = {"kind": "html", "required_text": ["净额", "退款"]}
BOOK = '{"sheets":{"Data":{"A1":3},"汇总":{"B1":"=SUM(Data!A1,Data!A1)"}}}'
PAGE = '<style>body{background:white;color:black}</style><h1>净额</h1><p>退款</p>'


CLICK_SPEC = dict(HTML, explore=False, interactions=[{"action": "click", "target": "go", "expect": {"sum": "42"}}])
CLICK_PAGE = PAGE + """<button id="go">计算</button><p id="sum">0</p>
<script>document.querySelector('#go').onclick=()=>document.querySelector('#sum').textContent=42</script>"""


AUTO_SPEC = dict(HTML, interactions=[{"action": "click", "target": "go", "expect": {"sum": "1"}}])
AUTO_PAGE = PAGE + """<button id="go">增加</button><p id="sum">0</p>
<script>let n=0; document.querySelector('#go').onclick=()=>document.querySelector('#sum').textContent=Math.min(2,++n)</script>"""
AUTO_CASES = [{"name": "快速连点", "basis": "最多两件", "steps": [
    {"action": "click", "target": "go", "count": 3, "expect": {"sum": "2"}},
    {"action": "click", "target": "go", "expect": {"sum": "2"}},
]}]


def fence(spec, body):
    tag = "xlsx" if spec == EXCEL else spec["kind"]
    return f"```{tag}\n{body}\n```"


def need_engine(spec):
    if sys.platform != "darwin" and spec != HTML:
        pytest.skip("requires Seatbelt")
    if spec == EXCEL and not shutil.which("soffice") and not Path("/Applications/LibreOffice.app").exists():
        pytest.skip("requires Calc")
    if spec["kind"] == "html":
        cache = Path(os.getenv("PLAYWRIGHT_BROWSERS_PATH", Path.home() / "Library/Caches/ms-playwright"))
        if not any(cache.glob("chromium*")) and not any((Path.home()/".cache/ms-playwright").glob("chromium*")):
            pytest.skip("requires Chromium")


@pytest.mark.asyncio
@pytest.mark.parametrize("spec,bad,good,file", [
    (PYTHON, "def solve(data): return 0", "def solve(data): return sum(data)", "solution.py"),
    (EXCEL, BOOK.replace("SUM(Data!A1,Data!A1)", "6"), BOOK, "workbook.xlsx"),
    (HTML, '<div style="width:950px">净额 退款</div>', PAGE, "index.html"),
    (HTML, PAGE + "<p>错误图例</p>", PAGE, "index.html"),
    (HTML, PAGE, PAGE, "missing_receipt"),
    (AUTO_SPEC, AUTO_PAGE.replace("Math.min(2,++n)", "++n"), AUTO_PAGE, "index.html"),
    (AUTO_SPEC, AUTO_PAGE, AUTO_PAGE, "invalid_plan"),
    (CLICK_SPEC, CLICK_PAGE.replace("=42", "=12"), CLICK_PAGE, "index.html"),
])
async def test_worker_repairs_actual_artifact(tmp_path, spec, bad, good, file, monkeypatch):
    photos, designs = [], []
    monkeypatch.setattr(visual_critic, "_new_id", lambda: "923865")

    need_engine(spec)
    BAD, repair = fence(spec, bad), fence(spec, good)
    cfg = AppConfig(default_profile="work", profiles={
        "work": ProfileConfig(name="work", label="work", provider="deepseek",
                              model="deepseek-chat", api_key="offline-test", supports_vision=True)
    })
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = True
    cfg.background_tasks.watchdog_enabled = False
    cfg.wiki.enabled = False
    cfg.memory.sqlite_path = str(tmp_path / "test.db")
    backend = SQLiteMemoryStore(tmp_path / "test.db")
    await backend.initialize()
    prompts, critics = [], []

    class Router(LLMRouter):
        async def complete_with_tools(self, messages, tools, **kwargs):
            assert not tools
            if "独立探索测试员" in str(messages):
                designs.append(messages)
                payload = json.loads(messages[-1]["content"])
                assert payload["elements"]["go"]["tag"] == "button"
                assert "onclick" not in str(payload)
                plan = AUTO_CASES if file != "invalid_plan" else []
                return LLMCompletionResult(content=json.dumps({"cases": plan}),
                                           usage=LLMUsage(model="explorer", prompt_tokens=16))
            if kwargs.get("profile_name") == visual_critic.PROFILE:
                assert spec["kind"] == "html"
                photos.append([base64.b64decode(b["image_url"]["url"].split(",")[1])
                               for b in messages[-1]["content"] if b["type"] == "image_url"])
                assert len(photos[-1]) == 4
                views = [dict(view=k, id="923865", observation="净额和退款可见") for k in visual_critic.VIEWS]
                if file == "missing_receipt":
                    views.pop()
                assert not self._config.model_routing.auto_fallback_enabled
                assert len(self._resolve_failover_candidates(visual_critic.PROFILE)) == 1
                issues = []
                if "错误图例" in bad and len(photos) == 1:
                    issues.append(dict(view="375-dark", evidence="图例不符", fix="去掉多余图例"))
                return LLMCompletionResult(content=json.dumps(dict(views=views, issues=issues)),
                                           usage=LLMUsage(model="eyes", prompt_tokens=42))
            text = str(messages)
            assert "data:image" not in text
            if "独立交付验收 Critic" in text:
                critics.append(text)
                if spec == AUTO_SPEC:
                    assert "lessons 数组" in text and "实际 '3'" in messages[-1]["content"]
                    return LLMCompletionResult(content=json.dumps({"passed":True, "issues":[], "lessons":[
                        {"round":1, "problem":"快速点击越界", "test":"连续点击多次检查上限", "fix":"先比较上限再更新"}
                    ]}))
                return LLMCompletionResult(content='{"passed":true,"issues":[]}')
            prompts.append("\n".join(str(m["content"]) for m in messages))
            return LLMCompletionResult(content=repair if len(prompts) > 1 else BAD)

    runner = BackgroundTaskRunner(backend, Router(cfg), cfg, ToolRegistry(),
                                  decision_router=SimpleNamespace(available=False),
                                  artifact_dir=tmp_path / "artifacts")
    await runner.initialize()
    try:
        ctx = ToolExecutionContext(turn_id="turn", session_id="session", config=cfg,
                                   task_runner=runner, dispatch_input="生成并隔离验收")
        receipt = await TaskDispatchTool().execute(
            dict(goal="验证模拟数据", packs=[], include_request=True, delivery_check=spec), ctx)
        assert receipt.ok, receipt
        for _ in range(1600):
            row = await runner.get_task(receipt.metadata["task_id"])
            if row.finished_at:
                break
            await asyncio.sleep(.025)
        assert len(designs) == int(spec == AUTO_SPEC)
        if spec == AUTO_SPEC:
            bills = [u for u in await backend.list_usage_records(limit=50)
                     if u.turn_id == row.task_id and u.model == "explorer"]
            assert len(bills) == 1 and bills[0].slot == "worker_critic"
        if file == "invalid_plan":
            assert row.status != "completed" and row.finished_at
            assert len(prompts) == 1 and not critics and not photos
            assert row.checkpoint["verification"]["rounds"][0]["verification"] == "unverified"
            return
        if file == "missing_receipt":
            assert row.status != "completed" and row.finished_at
            assert len(prompts) == len(photos) == 1 and not critics
            assert row.checkpoint["verification"]["rounds"][0]["verification"] == "unverified"
            assert not (Path(row.bundle_path)/"index.html").exists()
            return
        assert row.status == "completed", (row.error_message, row.result_summary[:300])
        assert row.checkpoint["delivery_check"]["fixture"] == spec
        rounds = [r["delivery_check"] for r in row.checkpoint["verification"]["rounds"]]
        assert [r["status"] for r in rounds] == ["rejected", "passed"]
        assert rounds[0]["issue"] in prompts[1] and len(critics) == 1
        assert "独立执行验收通过" in critics[0] and "返工 1 次" in row.current_step
        assert file in rounds[-1]["sha256"]
        if spec == PYTHON:
            receipt = json.loads((Path(row.bundle_path)/"execution.json").read_text())
            assert receipt["source_sha256"] == rounds[-1]["sha256"]["solution.py"]
            assert receipt["outputs"] == [{"case":1,"actual":0},{"case":2,"actual":4}]
            assert "execution.json" in critics[-1] and '"actual": 4' in critics[-1]
            assert "execution.json" in row.result_summary
        for name, digest in rounds[-1]["sha256"].items():
            path = Path(row.bundle_path) / name
            assert str(path) in row.result_files
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
        if spec == EXCEL:
            from openpyxl import load_workbook
            path = Path(row.bundle_path) / file
            assert load_workbook(path, data_only=True)["汇总"]["B1"].value == 6
            assert load_workbook(path)["汇总"]["B1"].data_type == "f"
        if spec["kind"] == "html":
            assert "个视图通过视觉验收" in row.current_step
            if spec == AUTO_SPEC:
                for _ in range(40):
                    learned = await backend.list_worker_experiences("session","general","interactive_html")
                    if learned:
                        break
                    await asyncio.sleep(.025)
                assert len(learned) == 1 and learned[0]["lesson"]["fix"] == "先比较上限再更新"
                assert "1 个探索场景通过" in row.current_step
                assert "实际 '3'" in prompts[1] and "快速连点" in prompts[1]
                assert len(photos) == 1 and "visual" not in rounds[0]
                assert len(rounds[-1]["sha256"]) == 14
                plan = row.checkpoint["interaction_exploration"]
                assert plan["task_id"] == row.task_id and plan["cases"] == AUTO_CASES
                assert all(r["exploration"]["cases"] == AUTO_CASES for r in rounds)
                from brain.worker_stages.evidence import VIEWS
                assert len(rounds[-1]["exploration"]["checks"]) == len(VIEWS) * 2
            elif spec == CLICK_SPEC:
                assert "每视图 1 步交互通过" in row.current_step
                assert "实际 '12'" in prompts[1] and "#sum" in prompts[1]
                assert len(rounds[-1]["sha256"]) == 9
                assert len(photos) == 1 and "visual" not in rounds[0]
            else:
                assert len(rounds[-1]["sha256"]) == 5
            assert rounds[-1]["visual"]["status"] == "passed"
            assert "data:image" not in json.dumps(row.checkpoint)
            assert len(photos) == (2 if "错误图例" in bad else 1)
            if len(photos) == 2:
                assert photos[0] != photos[1]
                assert "去掉多余图例" in prompts[1]
                assert rounds[0]["visual"]["status"] == "rejected"
            usages = [u for u in await backend.list_usage_records(limit=50)
                      if u.turn_id == row.task_id and u.slot == "vision_ocr"]
            assert len(usages) == len(photos)
            for key, blob in zip(visual_critic.VIEWS, photos[-1]):
                with Image.open(io.BytesIO(blob)) as photo, Image.open(Path(row.bundle_path)/(key+".png")) as png:
                    assert photo.crop((0,photo.height-png.height,*photo.size)).tobytes() == png.convert("RGB").tobytes()
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.parametrize("spec", [None, {}, {"kind":"html","required_text":[]},
    {"kind":"python","cases":[{}]}, {"kind":"excel","expected":{"B2":1}}])
def test_bad_fixture(spec):
    with pytest.raises(ValueError):
        freeze_delivery(spec)


@pytest.mark.asyncio
@pytest.mark.parametrize("spec,body,reason", [
    (PYTHON, "import os\ndef solve(data): return sum(data)", "禁止"),
    (PYTHON, "def solve(data): return False", "样本"),
    (EXCEL, BOOK.replace("SUM(Data!A1,Data!A1)", "1/0"), "#DIV/0!"),
    (EXCEL, BOOK.replace("SUM", "WEBSERVICE"), "本地计算"),
    (HTML, PAGE + "<style>body{opacity:0.001}</style>", "实际截图"),
    (HTML, PAGE.replace("black","#eee"), "对比度"),
    (HTML, PAGE.replace("<p>", '<p hidden>'), "缺少"),
    (HTML, PAGE + "<script>fetch('/')</script>", "静态"),
    (HTML, PAGE + "<style>h1,p{position:absolute;top:0;margin:0}</style>", "重叠"),
    (HTML, PAGE + "<style>p{height:1px;overflow:hidden}</style>", "被裁切"),
])
async def test_real_rejection(spec, body, reason):
    need_engine(spec)
    r = await check_delivery(fence(spec, body), spec)
    assert r["status"] == "rejected" and reason in r["issue"] and "_files" not in r, r


@pytest.mark.asyncio
async def test_unavailable_never_runs_directly(monkeypatch):
    monkeypatch.setattr("brain.worker_stages.delivery_check.MacOSSeatbeltSandbox.is_available",lambda self:False)
    assert (await check_delivery(fence(PYTHON, "def solve(data): return sum(data)"), PYTHON))["status"] == "unverified"


@pytest.mark.asyncio
async def test_end_tick_and_dark_only_regression():
    need_engine(HTML)
    body = PAGE + """<style>@media(prefers-color-scheme:dark) {
        span { display:block;width:10px;overflow-wrap:anywhere; }
    }</style><span>4%</span>"""
    result = await check_delivery(fence(HTML, body), HTML)
    assert result["status"] == "rejected" and "单位断行" in result["issue"]
    assert result["checks"] == ["375-light", "1280-light"]


@pytest.mark.asyncio
async def test_python_is_fresh_for_each_sample():
    need_engine(PYTHON)
    code = """calls=[]
def solve(data):
    calls.append(1)
    assert len(calls)==1
    return sum(data)"""
    result = await check_delivery(fence(PYTHON, code), PYTHON)
    assert result["status"] == "passed", result


@pytest.mark.asyncio
async def test_bad_dispatch_cannot_drop_contract():
    runner = SimpleNamespace(submit=AsyncMock())
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=AppConfig(),
                               task_runner=runner, dispatch_input="生成并隔离验收")
    tool = TaskDispatchTool()
    for extra in [{"delivery_check": {}}, {}, {"delivery_check": HTML, "packs": ["dev_ops"]},
                  {"delivery_check": HTML, "sqlite_replay": {}}, {"delivery_check": HTML, "handoff_turn": True}]:
        assert not (await tool.execute(dict(goal="生成报告", include_request=True, **extra), ctx)).ok
    runner.submit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["budget", "timeout", "incomplete", "stale", "bad_json", "text_only", "conflict"])
async def test_visual_critic_fail_closed_and_billing(fault):

    files = {}
    for key in visual_critic.VIEWS:
        buf = io.BytesIO()
        Image.new("RGB", (int(key.split("-")[0]), 90), "white").save(buf, "PNG")
        files[key + ".png"] = buf.getvalue()
    usage = LLMUsage(model="eyes", estimated_cost_cny=0.25)
    gate = AsyncMock(return_value=(1, "预算不足" if fault == "budget" else ""))
    charge = AsyncMock()
    async def respond(**kw):
        if fault == "timeout":
            raise asyncio.TimeoutError
        rows = [dict(view=k, id="111111", observation="图例") for k in visual_critic.VIEWS]
        if fault == "incomplete":
            rows.pop()
        if fault == "stale":
            rows[-1]["id"] = "999999"
        obj = dict(views=rows, issues=[])
        if fault == "conflict":
            obj["passed"] = False
        text = {"text_only": '{"passed":true}', "bad_json": "{"}.get(fault, json.dumps(obj))
        return LLMCompletionResult(content=text, usage=usage)
    router = SimpleNamespace(complete_with_tools=AsyncMock(side_effect=respond))
    with patch.object(visual_critic, "_new_id", return_value="111111"):
        r = await visual_critic.review(files=files, goal="模拟数据", router=router,
                                       on_usage=charge, redact=str, gate=gate)
    assert r["status"] == "unverified"
    assert router.complete_with_tools.await_count == int(fault != "budget")
    if fault in ("timeout", "budget"):
        charge.assert_not_awaited()
    else:
        charge.assert_awaited_once_with(usage)


def test_checked_publication_resumes_without_clobbering_or_following_links(tmp_path):
    from brain.worker_runner import _publish_checked_file

    code, receipt = tmp_path / "solution.py", tmp_path / "execution.json"
    _publish_checked_file(code, b"first")
    inode = code.stat().st_ino
    _publish_checked_file(code, b"first")
    _publish_checked_file(receipt, b"second")
    assert code.stat().st_ino == inode and receipt.read_bytes() == b"second"
    with pytest.raises(FileExistsError):
        _publish_checked_file(code, b"other")
    assert code.read_bytes() == b"first"
    link = tmp_path / "link"
    link.symlink_to(code)
    with pytest.raises(FileExistsError):
        _publish_checked_file(link, b"first")
    assert not list(tmp_path.glob(".checked-*"))
