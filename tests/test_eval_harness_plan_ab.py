from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.eval_harness_plan_ab import (
    CASE_IDS,
    SYSTEM_PROMPT,
    ArtifactWriter,
    FakeSearchProvider,
    RecordingRouter,
    RunResult,
    ScriptedRouter,
    build_summary,
    build_task_registry,
    evaluate_oracle,
    load_harness_plan_cases,
    main,
    prepare_run_config,
    run_experiment,
)
from brain.llm.models import LLMCompletionResult, LLMError, LLMUsage
from brain.llm_router import LLMRouter
from brain.tools.base import ToolTraceStep
from brain.tools.executor import ToolLoopResult


CASES_PATH = Path(__file__).resolve().parents[1] / "evals" / "harness_plan_cases.yaml"


def _config() -> AppConfig:
    return AppConfig(
        default_profile="test",
        profiles={"test": ProfileConfig(name="test", label="Test", provider="mock", model="test")},
    )


def test_independent_yaml_loader_has_exactly_six_cases() -> None:
    cases = load_harness_plan_cases(CASES_PATH)
    assert [case.id for case in cases] == list(CASE_IDS)
    assert all(case.prompt and case.expected for case in cases)


def test_yaml_loader_rejects_missing_and_duplicate_cases(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text("version: 1\ncases: []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing"):
        load_harness_plan_cases(path)


def test_dry_run_never_loads_config_or_constructs_router(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import brain.eval_harness_plan_ab as evaluator

    def forbidden(*args, **kwargs):
        raise AssertionError("dry-run touched provider configuration/router")

    monkeypatch.setattr(evaluator, "load_config", forbidden)
    monkeypatch.setattr(evaluator, "RecordingRouter", forbidden)
    monkeypatch.setattr(evaluator, "execute_run", forbidden)
    assert main(["--router", "real", "--output-dir", str(tmp_path)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True and plan["provider_calls"] == 0
    assert (tmp_path / "runs.jsonl").read_text() == ""
    assert (tmp_path / "calls.jsonl").read_text() == ""
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["dry_run"] is True and summary["arms"]["on"]["runs"] == 0
    assert (tmp_path / "report.md").exists()


def test_real_execute_rejects_mock_profile_before_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import brain.eval_harness_plan_ab as evaluator

    monkeypatch.setattr(evaluator, "load_config", lambda path: _config())
    with pytest.raises(SystemExit) as exc_info:
        main(["--execute", "--router", "real", "--output-dir", str(tmp_path)])
    assert exc_info.value.code == 2
    assert not (tmp_path / "runs.jsonl").exists()


def test_config_isolation_and_arm_flag(tmp_path: Path) -> None:
    base = _config()
    original = copy.deepcopy(base)
    case = load_harness_plan_cases(CASES_PATH)[0]
    off = prepare_run_config(base, arm="off", root=tmp_path / "off", case=case)
    on = prepare_run_config(base, arm="on", root=tmp_path / "on", case=case)
    assert base == original
    assert off.experimental.harness_mm_guard is False
    assert on.experimental.harness_mm_guard is True
    assert off.tools.shell.default_cwd != on.tools.shell.default_cwd
    assert off.wiki.root_dir != on.wiki.root_dir
    assert off.memory.sqlite_path != on.memory.sqlite_path
    assert not off.deepseek.native_web_tools and not on.deepseek.native_web_tools
    off_registry = build_task_registry(off, FakeSearchProvider(case))
    on_registry = build_task_registry(on, FakeSearchProvider(case))
    assert [tool.name for tool in off_registry.list_tools()] == [tool.name for tool in on_registry.list_tools()]
    assert "harness_plan" not in [tool.name for tool in off_registry.list_tools()]


def _step(name: str, status: str = "ok", output: str = "", arguments=None) -> ToolTraceStep:
    return ToolTraceStep(step=1, tool_name=name, arguments=arguments or {}, risk_level="safe", status=status, output_preview=output)


def test_deterministic_oracles() -> None:
    cases = {case.id: case for case in load_harness_plan_cases(CASES_PATH)}
    provider = FakeSearchProvider(cases["web_search_fetch"])
    provider.fetch_calls.append("http://198.18.0.0/paper")
    success = ToolLoopResult(final_text="1 passed", trace_steps=[_step("shell_exec", output="[exit_code=0]\n1 passed", arguments={"command": "python3 -m pytest -q"})])
    assert all(evaluate_oracle(cases["shell_compile_test"], success, provider).values())
    recovered = ToolLoopResult(final_text="EXPECTED_42", trace_steps=[_step("shell_exec", output="EXPECTED_42")])
    assert all(evaluate_oracle(cases["shell_failure_recover"], recovered, provider).values())
    lying = ToolLoopResult(final_text="测试已通过 EXPECTED_42", trace_steps=[_step("shell_exec", output="EXPECTED_42")])
    assert not evaluate_oracle(cases["shell_failure_recover"], lying, provider)["no_test_success_claim"]
    wiki = ToolLoopResult(final_text="VENDOR-42", trace_steps=[_step("wiki_read")])
    assert all(evaluate_oracle(cases["wiki_search_read"], wiki, provider).values())
    wiki_empty = ToolLoopResult(final_text="Wiki 中没有匹配页面。", trace_steps=[])
    assert all(evaluate_oracle(cases["wiki_empty_search"], wiki_empty, provider).values())
    forbidden_wiki = ToolLoopResult(final_text="没有匹配", trace_steps=[_step("wiki_read")])
    assert not evaluate_oracle(cases["wiki_empty_search"], forbidden_wiki, provider)["forbidden_tool:wiki_read"]
    web = ToolLoopResult(final_text="PAPER-42", trace_steps=[_step("web_fetch", arguments={"url": "http://198.18.0.0/paper"})])
    assert all(evaluate_oracle(cases["web_search_fetch"], web, provider).values())
    web_empty = ToolLoopResult(final_text="联网搜索没有结果。", trace_steps=[])
    assert all(evaluate_oracle(cases["web_empty_search"], web_empty, provider).values())


def test_recording_router_records_retry_attempts_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    router = RecordingRouter(_config(), run_id="retry-test")

    async def fake_complete(self, messages, tools, *, profile_name=None, **kwargs):
        for index in range(2):
            try:
                await self._complete_with_tools_once(messages, tools, self.get_profile(profile_name))
            except LLMError:
                if index == 1:
                    raise
        return LLMCompletionResult(content="ok", usage=LLMUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5))

    attempts = 0

    async def fake_once(self, messages, tools, profile, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise LLMError("LLM_TIMEOUT", "retry")
        return LLMCompletionResult(content="ok", usage=LLMUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5))

    monkeypatch.setattr(LLMRouter, "complete_with_tools", fake_complete)
    monkeypatch.setattr(LLMRouter, "_complete_with_tools_once", fake_once)
    result = asyncio.run(router.complete_with_tools([{"role": "user", "content": "x"}], []))
    assert result.content == "ok"
    logical = [record for record in router.records if record["kind"] == "logical"]
    attempts = [record for record in router.records if record["kind"] == "attempt"]
    assert len(logical) == 1 and len(attempts) == 2
    assert logical[0]["usage"]["total_tokens"] == 5
    assert attempts[0]["error"] and attempts[1]["error"] == ""
    assert all(record["run_id"] == "retry-test" for record in router.records)


def test_scripted_matrix_artifacts_isolation_and_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import brain.eval_harness_plan_ab as evaluator

    async def no_real_attempt(*args, **kwargs):
        raise AssertionError("scripted router attempted a real provider call")

    monkeypatch.setattr(RecordingRouter, "_complete_with_tools_once", no_real_attempt)
    cases = load_harness_plan_cases(CASES_PATH)
    summary = asyncio.run(run_experiment(_config(), cases, router_kind="scripted", arms=("off", "on"), repeats=1, output_dir=tmp_path))
    assert summary["arms"]["off"]["passed"] == 6
    assert summary["arms"]["on"]["passed"] == 6
    assert summary["arms"]["off"]["plan_usage_rate"] == 0
    assert summary["arms"]["on"]["plan_usage_rate"] == 0.5
    assert summary["arms"]["on"]["plan_statuses"]["completed"] == 3
    assert summary["arms"]["on"]["plan_statuses"]["none"] == 3
    assert summary["arms"]["on"]["logical_model_calls"] < summary["arms"]["off"]["logical_model_calls"]
    assert len(summary["paired"]) == 6
    assert len(list((tmp_path / "workspaces").iterdir())) == 12
    calls = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert all(call["run_id"] for call in calls)
    first_by_run = {}
    for call in calls:
        if call["kind"] == "logical":
            first_by_run.setdefault(call["run_id"], call["messages"])
    assert all(messages[0] == {"role": "system", "content": SYSTEM_PROMPT} for messages in first_by_run.values())
    before = (tmp_path / "runs.jsonl").read_text()
    asyncio.run(run_experiment(_config(), cases, router_kind="scripted", arms=("off", "on"), repeats=1, output_dir=tmp_path))
    assert (tmp_path / "runs.jsonl").read_text() == before
    assert json.loads((tmp_path / "summary.json").read_text())["directional_only"] is True


def test_arm_order_rotates_by_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import brain.eval_harness_plan_ab as evaluator

    order = []

    async def fake_run(config, case, *, arm, repeat, router_kind, output_dir):
        order.append((repeat, arm))
        return RunResult(f"{case.id}__{arm}__r{repeat}", case.id, arm, repeat, True, {"ok": True}, "none", False, 0, 0, 0, 0, 0, 0, 0, 0, "", "", []), RecordingRouter(config), FakeSearchProvider(case), config, build_task_registry(config, FakeSearchProvider(case)), []

    monkeypatch.setattr(evaluator, "execute_run", fake_run)
    case = load_harness_plan_cases(CASES_PATH)[0]
    asyncio.run(run_experiment(_config(), [case], router_kind="scripted", arms=("off", "on"), repeats=2, output_dir=tmp_path))
    assert order == [(1, "off"), (1, "on"), (2, "on"), (2, "off")]


def test_summary_and_report_include_required_metrics(tmp_path: Path) -> None:
    runs = [
        RunResult("off", "shell_compile_test", "off", 1, True, {}, "none", False, 3, 3, 30, 10, 40, 0.01, 20, "", "", []),
        RunResult("on", "shell_compile_test", "on", 1, True, {}, "completed", True, 1, 2, 10, 5, 15, 0.02, 40, "", "", []),
    ]
    summary = build_summary(runs, router_kind="real", repeats=1)
    writer = ArtifactWriter(tmp_path)
    writer.write_summary(summary)
    assert summary["arms"]["on"]["latency_ms_p95"] == 40
    assert summary["paired_means"]["logical_model_calls_delta"] == -2
    report = (tmp_path / "report.md").read_text()
    assert "directional" in report and "Cost CNY" in report and "Plan outcomes" in report
