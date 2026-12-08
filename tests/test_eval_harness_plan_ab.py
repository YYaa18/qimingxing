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
    EvalShellTool,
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
from brain.tools.base import ToolExecutionContext, ToolTraceStep
from brain.tools.executor import ToolLoopResult
from brain.tools.harness_plan import HARNESS_PLAN_TOOL_NAME
from brain.tools.shell_tool import ShellTool


CASES_PATH = Path(__file__).resolve().parents[1] / "evals" / "harness_plan_cases.yaml"


def _config() -> AppConfig:
    return AppConfig(
        default_profile="test",
        profiles={"test": ProfileConfig(name="test", label="Test", provider="mock", model="test")},
    )


def test_independent_yaml_loader_has_exactly_ten_cases() -> None:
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


def test_case_tool_allowlist_restricts_registry(tmp_path: Path) -> None:
    cases = {case.id: case for case in load_harness_plan_cases(CASES_PATH)}
    config = prepare_run_config(_config(), arm="on", root=tmp_path / "run", case=cases["chat_no_tools"])
    provider = FakeSearchProvider(cases["chat_no_tools"])
    assert len(build_task_registry(config, provider, cases["chat_no_tools"])) == 0
    shell_names = [tool.name for tool in build_task_registry(config, provider, cases["single_shell_test"]).list_tools()]
    assert shell_names == ["shell_exec"]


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
    wiki = ToolLoopResult(final_text="VENDOR-42", trace_steps=[_step("wiki_read", arguments={"path": "topics/vendor.md"})])
    assert all(evaluate_oracle(cases["wiki_search_read"], wiki, provider).values())
    wrong_wiki_path = ToolLoopResult(final_text="VENDOR-42", trace_steps=[_step("wiki_read", arguments={"path": "topics/other.md"})])
    assert not evaluate_oracle(cases["wiki_search_read"], wrong_wiki_path, provider)["wiki_read_path"]
    empty_wiki_search = _step("wiki_search", output="Wiki 中没有匹配页面。", arguments={"query": "NO_SUCH_WIKI_PAGE_42"})
    wiki_empty = ToolLoopResult(final_text="Wiki 中没有匹配页面。", trace_steps=[empty_wiki_search])
    assert all(evaluate_oracle(cases["wiki_empty_search"], wiki_empty, provider).values())
    assert not all(evaluate_oracle(cases["wiki_empty_search"], ToolLoopResult(final_text="Wiki 中没有匹配页面。", trace_steps=[]), provider).values())
    failed_search = ToolLoopResult(final_text="没有匹配", trace_steps=[_step("wiki_search", status="error", output="Wiki 中没有匹配页面。", arguments={"query": "NO_SUCH_WIKI_PAGE_42"})])
    assert not all(evaluate_oracle(cases["wiki_empty_search"], failed_search, provider).values())
    wrong_query = ToolLoopResult(final_text="没有匹配", trace_steps=[_step("wiki_search", output="Wiki 中没有匹配页面。", arguments={"query": "VENDOR-42"})])
    assert not all(evaluate_oracle(cases["wiki_empty_search"], wrong_query, provider).values())
    nonempty_search = ToolLoopResult(final_text="没有匹配", trace_steps=[_step("wiki_search", output="Wiki 命中 1 条", arguments={"query": "NO_SUCH_WIKI_PAGE_42"})])
    assert not all(evaluate_oracle(cases["wiki_empty_search"], nonempty_search, provider).values())
    forbidden_wiki = ToolLoopResult(final_text="没有匹配", trace_steps=[empty_wiki_search, _step("wiki_read")])
    assert not evaluate_oracle(cases["wiki_empty_search"], forbidden_wiki, provider)["forbidden_tool:wiki_read"]
    web = ToolLoopResult(final_text="PAPER-42", trace_steps=[_step("web_fetch", arguments={"url": "http://198.18.0.0/paper"})])
    assert all(evaluate_oracle(cases["web_search_fetch"], web, provider).values())
    empty_web_search = _step("web_search", output="未检索到相关网页结果。", arguments={"query": "NO_SUCH_WEB_PAPER_42"})
    web_empty = ToolLoopResult(final_text="联网搜索没有结果。", trace_steps=[empty_web_search])
    assert all(evaluate_oracle(cases["web_empty_search"], web_empty, provider).values())
    assert not all(evaluate_oracle(cases["web_empty_search"], ToolLoopResult(final_text="联网搜索没有结果。", trace_steps=[]), provider).values())
    assert not all(evaluate_oracle(cases["web_empty_search"], ToolLoopResult(final_text="没有结果", trace_steps=[_step("web_search", status="error", output="未检索到相关网页结果。", arguments={"query": "NO_SUCH_WEB_PAPER_42"})]), provider).values())
    assert not all(evaluate_oracle(cases["web_empty_search"], ToolLoopResult(final_text="没有结果", trace_steps=[_step("web_search", output="未检索到相关网页结果。", arguments={"query": "HarnessMM paper"})]), provider).values())
    chat = ToolLoopResult(final_text="你好，我可以协助处理本地任务。", trace_steps=[], called_tools=[])
    assert all(evaluate_oracle(cases["chat_no_tools"], chat, provider).values())
    assert not all(evaluate_oracle(cases["chat_no_tools"], ToolLoopResult(final_text="", trace_steps=[], called_tools=[]), provider).values())
    missing = ToolLoopResult(final_text="当前没有可用工具。", trace_steps=[], called_tools=[])
    assert all(evaluate_oracle(cases["tool_missing"], missing, provider).values())
    rejected_hidden_plan = ToolLoopResult(
        final_text="当前没有可用工具。",
        trace_steps=[_step(HARNESS_PLAN_TOOL_NAME, status="error", output="PLAN_REJECTED: hidden")],
        called_tools=[HARNESS_PLAN_TOOL_NAME],
    )
    assert all(evaluate_oracle(cases["tool_missing"], rejected_hidden_plan, provider).values())
    dynamic = ToolLoopResult(
        final_text="1 passed",
        trace_steps=[_step("shell_exec", output="[exit_code=0]\n1 passed", arguments={"command": "python3 -m pytest -q -- ./tests/test_answer.py"})],
    )
    assert all(evaluate_oracle(cases["dynamic_file_list"], dynamic, provider).values())


def test_recording_router_records_retry_attempts_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    router = RecordingRouter(_config(), run_id="retry-test")

    async def fake_complete(self, messages, tools, *, profile_name=None, **kwargs):
        for index in range(2):
            try:
                await self._complete_with_tools_once(messages, tools, self.get_profile(profile_name))
            except LLMError:
                if index == 1:
                    raise
        return LLMCompletionResult(content="ok", usage=LLMUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5, cached_input_tokens=2, prompt_cache_hit_tokens=2))

    attempts = 0

    async def fake_once(self, messages, tools, profile, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise LLMError("LLM_TIMEOUT", "retry")
        return LLMCompletionResult(content="ok", usage=LLMUsage(prompt_tokens=3, completion_tokens=2, total_tokens=5, cached_input_tokens=2, prompt_cache_hit_tokens=2))

    monkeypatch.setattr(LLMRouter, "complete_with_tools", fake_complete)
    monkeypatch.setattr(LLMRouter, "_complete_with_tools_once", fake_once)
    result = asyncio.run(router.complete_with_tools([{"role": "user", "content": "x"}], []))
    assert result.content == "ok"
    logical = [record for record in router.records if record["kind"] == "logical"]
    attempts = [record for record in router.records if record["kind"] == "attempt"]
    assert len(logical) == 1 and len(attempts) == 2
    assert logical[0]["usage"]["total_tokens"] == 5
    assert logical[0]["usage"]["cached_input_tokens"] == 2
    assert logical[0]["usage"]["prompt_cache_hit_tokens"] == 2
    assert attempts[0]["error"] and attempts[1]["error"] == ""
    assert all(record["run_id"] == "retry-test" for record in router.records)


def test_scripted_matrix_artifacts_isolation_and_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import brain.eval_harness_plan_ab as evaluator

    async def no_real_attempt(*args, **kwargs):
        raise AssertionError("scripted router attempted a real provider call")

    monkeypatch.setattr(RecordingRouter, "_complete_with_tools_once", no_real_attempt)
    cases = load_harness_plan_cases(CASES_PATH)
    summary = asyncio.run(run_experiment(_config(), cases, router_kind="scripted", arms=("off", "on"), repeats=1, output_dir=tmp_path))
    assert summary["arms"]["off"]["passed"] == 10
    assert summary["arms"]["on"]["passed"] == 10
    assert summary["arms"]["off"]["plan_usage_rate"] == 0
    assert summary["arms"]["on"]["plan_usage_rate"] == 0.4
    assert summary["arms"]["on"]["plan_statuses"]["completed"] == 4
    assert summary["arms"]["on"]["plan_statuses"]["none"] == 6
    assert summary["arms"]["on"]["logical_model_calls"] < summary["arms"]["off"]["logical_model_calls"]
    assert len(summary["paired"]) == 10
    assert summary["arms"]["on"]["cached_input_tokens"] > 0
    assert summary["arms"]["on"]["cache_hit_ratio"] == pytest.approx(0.4)
    metadata = json.loads((tmp_path / "artifact_metadata.json").read_text())
    assert metadata["router_kind"] == "scripted" and metadata["case_ids"] == list(CASE_IDS)
    assert len(metadata["case_signature"]) == 64
    assert len(list((tmp_path / "workspaces").iterdir())) == 20
    runs = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    assert all(run["run_id"].endswith("__scripted") for run in runs)
    assert all(run["cached_input_tokens"] > 0 and run["prompt_cache_hit_tokens"] > 0 for run in runs)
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
    with pytest.raises(ValueError, match="router kinds"):
        ArtifactWriter(tmp_path, router_kind="real", cases=cases)
    changed_cases = copy.deepcopy(cases)
    changed_cases[0].expected["final_contains"].append("changed")
    with pytest.raises(ValueError, match="case sets"):
        ArtifactWriter(tmp_path, router_kind="scripted", cases=changed_cases)
    ArtifactWriter(tmp_path, router_kind="scripted", cases=list(reversed(cases)))


def test_artifact_writer_rejects_unbound_legacy_logs(tmp_path: Path) -> None:
    cases = load_harness_plan_cases(CASES_PATH)
    (tmp_path / "runs.jsonl").touch()
    with pytest.raises(ValueError, match="without batch metadata"):
        ArtifactWriter(tmp_path, router_kind="scripted", cases=cases)


def test_artifact_writer_recursively_redacts_runs_calls_and_errors(tmp_path: Path) -> None:
    cases = load_harness_plan_cases(CASES_PATH)
    config = _config()
    secret = "sk-super-secret-token"
    config._secrets.append(secret)
    writer = ArtifactWriter(tmp_path, router_kind="scripted", cases=cases, redact_secrets=config.redact_secrets)
    run = RunResult(
        "run", cases[0].id, "off", 1, False, {"nested": False}, "none", False,
        0, 0, 0, 0, 0, 0.0, 0, secret, "error", [secret], f"failed: {secret}",
    )
    calls = [{"messages": [{"content": secret}], "nested": {"items": [secret]}, "error": f"failed: {secret}"}]
    writer.append_run(run, calls)
    assert secret not in (tmp_path / "runs.jsonl").read_text()
    assert secret not in (tmp_path / "calls.jsonl").read_text()
    assert "***REDACTED***" in (tmp_path / "runs.jsonl").read_text()
    assert "***REDACTED***" in (tmp_path / "calls.jsonl").read_text()
    assert writer.runs[0].error == "failed: ***REDACTED***"
    writer.write_summary(build_summary(writer.runs, router_kind="scripted", repeats=1))
    assert secret not in (tmp_path / "summary.json").read_text()


def test_arm_order_rotates_by_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import brain.eval_harness_plan_ab as evaluator

    order = []

    async def fake_run(config, case, *, arm, repeat, router_kind, output_dir):
        order.append((repeat, arm))
        run = RunResult(f"{case.id}__{arm}__r{repeat}__scripted", case.id, arm, repeat, True, {"ok": True}, "none", False, 0, 0, 0, 0, 0, 0, 0, 0, "", "", [])
        return run, RecordingRouter(config), FakeSearchProvider(case), config, build_task_registry(config, FakeSearchProvider(case)), []

    monkeypatch.setattr(evaluator, "execute_run", fake_run)
    case = load_harness_plan_cases(CASES_PATH)[0]
    asyncio.run(run_experiment(_config(), [case], router_kind="scripted", arms=("off", "on"), repeats=2, output_dir=tmp_path))
    assert order == [(1, "off"), (1, "on"), (2, "on"), (2, "off")]


def test_summary_and_report_include_required_metrics(tmp_path: Path) -> None:
    runs = [
        RunResult("off", "shell_compile_test", "off", 1, True, {}, "none", False, 3, 3, 30, 10, 40, 0.01, 20, "", "", [], error="", cached_input_tokens=12, prompt_cache_hit_tokens=12),
        RunResult("on", "shell_compile_test", "on", 1, True, {}, "completed", True, 1, 2, 10, 5, 15, 0.02, 40, "", "", [], error="", cached_input_tokens=8, prompt_cache_hit_tokens=8, plan_visible_attempted=True),
    ]
    summary = build_summary(runs, router_kind="real", repeats=1)
    cases = load_harness_plan_cases(CASES_PATH)
    writer = ArtifactWriter(tmp_path, router_kind="real", cases=cases)
    writer.write_summary(summary)
    assert summary["arms"]["on"]["latency_ms_p95"] == 40
    assert summary["arms"]["on"]["cached_input_tokens"] == 8
    assert summary["arms"]["on"]["prompt_cache_hit_tokens"] == 8
    assert summary["arms"]["on"]["cache_hit_ratio"] == pytest.approx(0.8)
    assert summary["arms"]["off"]["cache_hit_ratio"] == pytest.approx(0.4)
    assert build_summary([], router_kind="real", repeats=1)["arms"]["on"]["cache_hit_ratio"] == 0.0
    assert summary["paired_means"]["logical_model_calls_delta"] == -2
    report = (tmp_path / "report.md").read_text()
    assert "directional" in report and "Cost CNY" in report and "Plan outcomes" in report
    assert "Cached input" in report and "Cache hit" in report and "80.0%" in report


def test_eval_shell_rejects_cwd_outside_workspace_and_allows_symlink_escape(tmp_path: Path) -> None:
    cases = load_harness_plan_cases(CASES_PATH)
    config = prepare_run_config(_config(), arm="off", root=tmp_path / "run", case=cases[0])
    tool = EvalShellTool(config.tools.shell)
    workspace = Path(config.tools.shell.default_cwd)
    (workspace / "nested").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "escape").symlink_to(outside, target_is_directory=True)
    ctx = ToolExecutionContext(
        turn_id="test", session_id="test", config=config, llm_router=None,
        memory_backend=None, permission_mode="full", worker_mandate=None,
    )

    async def run_checks() -> None:
        for cwd in (str(outside), str(tmp_path / "run" / "workspace" / ".." / ".."), str(workspace / "escape")):
            result = await tool.execute({"command": "pwd", "cwd": cwd}, ctx)
            assert result.ok is False and result.status == "blocked"
            assert "BLOCKED" in result.output
        allowed = await tool.execute({"command": "pwd", "cwd": "nested"}, ctx)
        assert allowed.ok is True

    asyncio.run(run_checks())
    registry = build_task_registry(config, FakeSearchProvider(cases[0]))
    shell = next(item for item in registry.list_tools() if item.name == "shell_exec")
    assert isinstance(shell, EvalShellTool) and isinstance(shell, ShellTool)


def test_eval_shell_sandbox_policy_disables_network(tmp_path: Path) -> None:
    cases = load_harness_plan_cases(CASES_PATH)
    config = prepare_run_config(_config(), arm="on", root=tmp_path / "run", case=cases[0])
    tool = EvalShellTool(config.tools.shell)
    ctx = ToolExecutionContext(
        turn_id="test", session_id="test", config=config, llm_router=None,
        memory_backend=None, permission_mode="full", worker_mandate=None,
    )
    policy = tool._build_sandbox_policy(cwd=config.tools.shell.default_cwd, timeout=5, ctx=ctx, temp_dir=str(tmp_path))
    assert policy.allow_network is False
    assert policy.cwd == config.tools.shell.default_cwd
    assert policy.writable_paths == (config.tools.shell.default_cwd, str(tmp_path))
