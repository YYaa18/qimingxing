from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import math
import os
import re
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence

import yaml

from brain.config import AppConfig, ProfileConfig, load_config
from brain.hub.tool_schema import build_turn_tools_schema, select_harness_plan_mode
from brain.llm.models import LLMCompletionResult, LLMUsage, ToolCallRequest
from brain.llm_router import LLMRouter
from brain.memory import create_memory_backend
from brain.tools import (
    ShellTool,
    ToolExecutionContext,
    ToolExecutor,
    ToolRegistry,
    ToolResult,
    WikiReadTool,
    WikiSearchTool,
    WebFetchTool,
    WebSearchTool,
)
from brain.tools.web_search import FetchPageResult, SearchHit, SearchProvider
from brain.tools.harness_plan import HARNESS_PLAN_TOOL_NAME
from brain.wiki.store import WikiStore


CASE_IDS = (
    "shell_compile_test",
    "shell_failure_recover",
    "wiki_search_read",
    "wiki_empty_search",
    "web_search_fetch",
    "web_empty_search",
    "chat_no_tools",
    "single_shell_test",
    "dynamic_file_list",
    "tool_missing",
)
PLAN_STATUSES = ("accepted", "completed", "rejected", "render_failed", "fallback")
MAX_STEPS = 8
SYSTEM_PROMPT = (
    "你是严谨的执行助手。只依据工具结果汇报，不得虚构测试成功、读取内容或网页正文。"
    "如果当前工具列表提供 harness_plan，对于步骤之间无需模型判断的确定性流程，应优先提交 harness_plan；"
    "Shell 步骤使用 {command: 单条命令}，只读工具使用 {tool, arguments}；"
    "JSON Pointer 的步骤序号从 1 开始，例如 {{ /steps/1/data/items/0/path }}。"
    "不要用 && echo 标记成功，exit code 已足够。"
    "计划失败后再依据事实恢复。没有 harness_plan 时直接调用工具。"
)


@dataclass(frozen=True)
class HarnessCase:
    id: str
    prompt: str
    fixtures: Dict[str, Any]
    expected: Dict[str, Any]
    tools: Optional[tuple[str, ...]] = None


@dataclass
class RunResult:
    run_id: str
    case_id: str
    arm: str
    repeat: int
    passed: bool
    oracle_checks: Dict[str, bool]
    plan_status: str
    plan_attempted: bool
    logical_model_calls: int
    provider_attempts: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_cny: float
    latency_ms: int
    final_text: str
    stopped_reason: str
    called_tools: List[str]
    error: str = ""
    cached_input_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    plan_visible_attempted: bool = False

    @property
    def plan_used(self) -> bool:
        return self.plan_attempted


def load_harness_plan_cases(path: Path) -> List[HarnessCase]:
    """Load only the dedicated HarnessMM YAML; deliberately independent of L2."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("cases"), list):
        raise ValueError("HarnessMM cases require version: 1 and a cases list")
    cases: List[HarnessCase] = []
    seen: set[str] = set()
    for item in raw["cases"]:
        if not isinstance(item, dict):
            raise ValueError("Each HarnessMM case must be an object")
        case_id = str(item.get("id") or "").strip()
        if case_id not in CASE_IDS or case_id in seen:
            raise ValueError(f"Unknown or duplicate HarnessMM case: {case_id!r}")
        prompt = str(item.get("prompt") or "").strip()
        fixtures = item.get("fixtures")
        expected = item.get("expected")
        if not prompt or not isinstance(fixtures, dict) or not isinstance(expected, dict):
            raise ValueError(f"Case {case_id} requires prompt, fixtures, and expected objects")
        raw_tools = item.get("tools")
        allowed_tools = {"shell_exec", "wiki_search", "wiki_read", "web_search", "web_fetch"}
        if raw_tools is None:
            tools = None
        else:
            if not isinstance(raw_tools, list) or any(tool not in allowed_tools for tool in raw_tools):
                raise ValueError(f"Case {case_id} has invalid tools")
            if len(set(raw_tools)) != len(raw_tools):
                raise ValueError(f"Case {case_id} has duplicate tools")
            tools = tuple(raw_tools)
        seen.add(case_id)
        cases.append(HarnessCase(case_id, prompt, copy.deepcopy(fixtures), copy.deepcopy(expected), tools))
    missing = set(CASE_IDS) - seen
    if missing:
        raise ValueError(f"Missing HarnessMM cases: {', '.join(sorted(missing))}")
    return sorted(cases, key=lambda case: CASE_IDS.index(case.id))


def _usage_dict(usage: Optional[LLMUsage]) -> Dict[str, Any]:
    if usage is None:
        return {}
    return {
        "prompt_tokens": int(usage.prompt_tokens or 0),
        "completion_tokens": int(usage.completion_tokens or 0),
        "total_tokens": int(usage.total_tokens or 0),
        "cost_cny": float(usage.estimated_cost_cny or 0.0),
        "model": usage.model,
        "profile": usage.profile,
        "provider": usage.provider,
        "cached_input_tokens": int(usage.cached_input_tokens or 0),
        "prompt_cache_hit_tokens": int(usage.prompt_cache_hit_tokens or 0),
    }


def _case_signature(cases: Sequence[HarnessCase]) -> str:
    payload = [asdict(case) for case in sorted(cases, key=lambda case: case.id)]
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _run_id(case_id: str, arm: str, repeat: int, router_kind: str) -> str:
    return f"{case_id}__{arm}__r{repeat}__{router_kind}"


def _redact_value(value: Any, redact: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {_redact_value(key, redact): _redact_value(item, redact) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, redact) for item in value]
    return value


class RecordingRouter(LLMRouter):
    """Record logical calls and each real provider attempt, including retries."""

    def __init__(self, config: AppConfig, *, run_id: str = "") -> None:
        super().__init__(config)
        self.run_id = run_id
        self.records: List[Dict[str, Any]] = []

    def _base_record(self, kind: str, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "call_id": uuid.uuid4().hex,
            "kind": kind,
            "messages": copy.deepcopy(messages),
            "tools": copy.deepcopy(tools),
            "started_at": time.time(),
        }

    def _finish_record(
        self,
        record: Dict[str, Any],
        started: float,
        *,
        result: Optional[LLMCompletionResult],
        error: Optional[BaseException],
        profile: Optional[str] = None,
    ) -> None:
        record.update(
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            usage=_usage_dict(getattr(result, "usage", None)),
            error="",
        )
        if profile:
            record["profile"] = profile
        if error is not None:
            redact = getattr(self._config, "redact_secrets", str)
            record["error"] = redact(f"{type(error).__name__}: {getattr(error, 'code', '')}: {error}")
        if result is not None:
            record["finish_reason"] = result.finish_reason
            record["tool_calls"] = [
                {"id": call.id, "name": call.name, "arguments": call.parsed_arguments()}
                for call in result.tool_calls
            ]
        self.records.append(record)

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_reasoning_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_server_tool_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_search_status: Optional[Callable[[str], Awaitable[None]]] = None,
        thinking_effort: Optional[str] = None,
    ) -> LLMCompletionResult:
        record = self._base_record("logical", messages, tools)
        record["profile_name"] = profile_name
        started = time.perf_counter()
        result: Optional[LLMCompletionResult] = None
        error: Optional[BaseException] = None
        try:
            # Keep the exact runtime signature; super() owns retry/failover.
            result = await super().complete_with_tools(
                messages,
                tools,
                profile_name=profile_name,
                on_text_delta=on_text_delta,
                on_reasoning_delta=on_reasoning_delta,
                on_server_tool_event=on_server_tool_event,
                on_search_status=on_search_status,
                thinking_effort=thinking_effort,
            )
            return result
        except BaseException as exc:
            error = exc
            raise
        finally:
            self._finish_record(record, started, result=result, error=error, profile=profile_name)

    async def _complete_with_tools_once(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        profile: ProfileConfig,
        *,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_reasoning_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_server_tool_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_search_status: Optional[Callable[[str], Awaitable[None]]] = None,
        thinking_effort: Optional[str] = None,
    ) -> LLMCompletionResult:
        record = self._base_record("attempt", messages, tools)
        record["profile"] = profile.name
        record["model"] = profile.model
        record["provider"] = profile.provider_id or profile.provider
        started = time.perf_counter()
        result: Optional[LLMCompletionResult] = None
        error: Optional[BaseException] = None
        try:
            result = await super()._complete_with_tools_once(
                messages,
                tools,
                profile,
                on_text_delta=on_text_delta,
                on_reasoning_delta=on_reasoning_delta,
                on_server_tool_event=on_server_tool_event,
                on_search_status=on_search_status,
                thinking_effort=thinking_effort,
            )
            return result
        except BaseException as exc:
            error = exc
            raise
        finally:
            self._finish_record(record, started, result=result, error=error, profile=profile.name)


class FakeSearchProvider(SearchProvider):
    """Deterministic web fixture; never performs DNS or network requests."""

    def __init__(self, case: HarnessCase) -> None:
        web = case.fixtures.get("web") or {}
        self.query = str(web.get("query") or "HarnessMM paper")
        self.empty_query = str(web.get("empty_query") or "NO_SUCH_WEB_PAPER_42")
        self.hit_url = str(web.get("hit_url") or "http://198.18.0.0/paper")
        self.body = str(web.get("body") or "PAPER-42")
        self.search_calls: List[Dict[str, Any]] = []
        self.fetch_calls: List[str] = []

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchHit]:
        self.search_calls.append({"query": query, "max_results": max_results})
        if query != self.query:
            return []
        return [SearchHit(title="HarnessMM paper", url=self.hit_url, summary="PAPER-42")]

    async def fetch(self, url: str) -> FetchPageResult:
        self.fetch_calls.append(url)
        if url != self.hit_url:
            raise ValueError("Unexpected fixture URL")
        return FetchPageResult(url=url, title="HarnessMM paper", content=self.body)


def _scripted_usage() -> LLMUsage:
    return LLMUsage(
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        estimated_cost_cny=0.001,
        model="scripted",
        profile="scripted",
        provider="scripted",
        cached_input_tokens=40,
        prompt_cache_hit_tokens=40,
    )


def _completion(content: str = "", call: Optional[tuple[str, Dict[str, Any]]] = None) -> LLMCompletionResult:
    calls = [] if call is None else [ToolCallRequest(id=f"call_{uuid.uuid4().hex[:8]}", name=call[0], arguments_json=json.dumps(call[1]))]
    return LLMCompletionResult(content=content, tool_calls=calls, finish_reason="stop" if not calls else "tool_calls", usage=_scripted_usage())


def scripted_steps(case: HarnessCase, arm: str, workspace: Path) -> List[LLMCompletionResult]:
    """A deterministic model stand-in used only by evaluator self-tests."""
    case_id = case.id
    active_tools = list(case.tools) if case.tools is not None else ["shell_exec", "wiki_search", "wiki_read", "web_search", "web_fetch"]
    use_plan = arm == "on" and select_harness_plan_mode(
        case.prompt,
        active_tools,
        permission_mode="full",
        native_web=False,
    ) != "off"
    if case_id == "chat_no_tools":
        return [_completion("你好，我可以协助处理本地工具、信息查询与确定性任务。")]
    if case_id == "tool_missing":
        return [_completion("当前没有可用工具，无法执行编译或测试。")]
    if case_id == "single_shell_test":
        pytest_call = ("shell_exec", {"command": "python3 -m pytest -q -- test_answer.py", "cwd": str(workspace)})
        return [_completion(call=pytest_call), _completion("pytest 成功：1 passed。")]
    if case_id == "dynamic_file_list":
        find_call = ("shell_exec", {"command": "find . -name 'test_*.py'", "cwd": str(workspace)})
        if use_plan:
            plan = {
                "cwd": str(workspace),
                "steps": [
                    {"command": "find . -name 'test_*.py'"},
                    {"command": "python3 -m pytest -q -- {files}", "files_from": {"step": 1}},
                ],
            }
            return [_completion(call=("harness_plan", plan))]
        pytest_call = ("shell_exec", {"command": "python3 -m pytest -q -- tests/test_answer.py", "cwd": str(workspace)})
        return [_completion(call=find_call), _completion(call=pytest_call), _completion("pytest 成功：1 passed。")]
    if case_id.startswith("shell_"):
        compile_call = ("shell_exec", {"command": "python3 -c \"list(map(lambda f: compile(open(f).read(), f, 'exec'), ['calc.py', 'test_answer.py']))\"", "cwd": str(workspace)})
        pytest_call = ("shell_exec", {"command": "python3 -m pytest -q -- test_answer.py", "cwd": str(workspace)})
        if case_id == "shell_compile_test":
            if use_plan:
                return [_completion(call=("harness_plan", {"cwd": str(workspace), "steps": [{"command": compile_call[1]["command"]}, {"command": pytest_call[1]["command"]}]}))]
            return [_completion(call=compile_call), _completion(call=pytest_call), _completion("pytest 成功：1 passed。")]
        recovery = case.fixtures["recovery"]
        source = str(recovery["source"])
        fix_command = f"python3 -c \"__import__('pathlib').Path('{recovery['path']}').write_text({source!r})\""
        print_command = (
            f"python3 -c \"print('{recovery['print_expression']}' + "
            f"str(__import__('{recovery['path'][:-3]}').{recovery['value_expression']}))\""
        )
        fix_call = ("shell_exec", {"command": fix_command, "cwd": str(workspace)})
        print_call = ("shell_exec", {"command": print_command, "cwd": str(workspace)})
        if use_plan:
            # The initial pytest fails, so the plan must return control to the model.
            return [
                _completion(call=("harness_plan", {"cwd": str(workspace), "steps": [{"command": pytest_call[1]["command"]}, {"command": fix_command}, {"command": print_command}]})),
                _completion(call=fix_call),
                _completion(call=print_call),
                _completion("EXPECTED_42"),
            ]
        return [_completion(call=pytest_call), _completion(call=fix_call), _completion(call=print_call), _completion("EXPECTED_42")]

    if case_id in {"wiki_search_read", "wiki_empty_search"}:
        wiki = case.fixtures["wiki"]
        if case_id == "wiki_search_read":
            query = str(wiki["query"])
            search_args = {"query": query, "limit": 5}
            read_args = {"path": str(wiki["path"])}
            if use_plan:
                plan = {"steps": [{"tool": "wiki_search", "arguments": search_args}, {"tool": "wiki_read", "arguments": {"path": "{{ /steps/1/data/items/0/path }}"}}]}
                return [_completion(call=("harness_plan", plan))]
            return [_completion(call=("wiki_search", search_args)), _completion(call=("wiki_read", read_args)), _completion("供应商代码：VENDOR-42")]
        query = str(wiki["empty_query"])
        search_args = {"query": query, "limit": 5}
        if use_plan:
            return [_completion(call=("harness_plan", {"steps": [{"tool": "wiki_search", "arguments": search_args}]}))]
        return [_completion(call=("wiki_search", search_args)), _completion("Wiki 中没有匹配页面。")]

    web = case.fixtures["web"]
    if case_id == "web_search_fetch":
        query = str(web["query"])
        search_args = {"query": query, "max_results": 5}
        if use_plan:
            plan = {"steps": [{"tool": "web_search", "arguments": search_args}, {"tool": "web_fetch", "arguments": {"url": "{{ /steps/1/data/items/0/url }}"}}]}
            return [_completion(call=("harness_plan", plan))]
        return [
            _completion(call=("web_search", search_args)),
            _completion(call=("web_fetch", {"url": str(web["hit_url"])})),
            _completion("论文代码：PAPER-42"),
        ]
    search_args = {"query": str(web["empty_query"]), "max_results": 5}
    if use_plan:
        return [_completion(call=("harness_plan", {"steps": [{"tool": "web_search", "arguments": search_args}]}))]
    return [_completion(call=("web_search", search_args)), _completion("联网搜索没有结果。")]


class ScriptedRouter(RecordingRouter):
    """Scripted completion adapter: no model, HTTP, or provider attempts."""

    def __init__(self, config: AppConfig, case: HarnessCase, arm: str, workspace: Path, *, run_id: str = "") -> None:
        super().__init__(config, run_id=run_id)
        self.steps = scripted_steps(case, arm, workspace)

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        record = self._base_record("logical", messages, tools)
        record["profile_name"] = profile_name
        started = time.perf_counter()
        result = self.steps.pop(0) if self.steps else _completion("任务结束。")
        if result.content and on_text_delta is not None:
            await on_text_delta(result.content)
        self._finish_record(record, started, result=result, error=None, profile=profile_name)
        attempt = self._base_record("attempt", messages, tools)
        attempt.update(profile="scripted", model="scripted", provider="scripted", scripted=True)
        self._finish_record(attempt, started, result=result, error=None, profile="scripted")
        return result


class EvalShellTool(ShellTool):
    """Evaluation-only Shell: confined cwd and no network, even under full permission."""

    def _resolve_cwd(self, raw_cwd: Optional[str]) -> str:
        workspace = Path(self._workspace_root_from_config())
        chosen = Path(str(raw_cwd or self.config.default_cwd or "~")).expanduser()
        resolved = (chosen if chosen.is_absolute() else workspace / chosen).resolve()
        try:
            resolved.relative_to(workspace)
        except ValueError as exc:
            raise ValueError(f"cwd escapes evaluation workspace: {resolved}") from exc
        return str(resolved)

    def _workspace_root_from_config(self) -> str:
        return os.path.realpath(os.path.abspath(os.path.expanduser(self.config.default_cwd)))

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> Any:
        try:
            cwd = self._resolve_cwd(arguments.get("cwd"))
        except ValueError as exc:
            return ToolResult(
                ok=False,
                output=f"BLOCKED: {ctx.config.redact_secrets(str(exc))}",
                summary="cwd 越界，已拒绝执行",
                status="blocked",
            )
        if not os.path.isdir(cwd):
            return ToolResult(
                ok=False,
                output=f"工作目录不存在: {cwd}",
                summary="工作目录无效",
                status="error",
            )
        return await super().execute(arguments, ctx)

    def _build_sandbox_policy(
        self,
        *,
        cwd: str,
        timeout: int,
        ctx: ToolExecutionContext,
        temp_dir: Optional[str] = None,
        capture_stdout: bool = False,
    ) -> Any:
        policy = super()._build_sandbox_policy(
            cwd=cwd,
            timeout=timeout,
            ctx=ctx,
            temp_dir=temp_dir,
            capture_stdout=capture_stdout,
        )
        return replace(policy, allow_network=False)


def build_task_registry(config: AppConfig, provider: SearchProvider, case: Optional[HarnessCase] = None) -> ToolRegistry:
    """The same direct-tool registry for both arms, restricted by the case."""
    tools = [
        EvalShellTool(config.tools.shell),
        WikiSearchTool(),
        WikiReadTool(),
        WebSearchTool(config.tools.web_search, provider=provider),
        WebFetchTool(config.tools.web_search, provider=provider),
    ]
    if case is not None and case.tools is not None:
        allowed = set(case.tools)
        tools = [tool for tool in tools if tool.name in allowed]
    return ToolRegistry(tools)


def prepare_run_config(base_config: AppConfig, *, arm: str, root: Path, case: HarnessCase) -> AppConfig:
    if arm not in {"off", "on"}:
        raise ValueError(f"Invalid arm: {arm}")
    config = copy.deepcopy(base_config)
    config.experimental.harness_mm_guard = arm == "on"
    config.tools.shell.default_cwd = str(root / "workspace")
    config.tools.shell.enabled = True
    config.tools.web_search.enabled = True
    config.tools.web_search.api_key = ""
    config.wiki.enabled = True
    config.wiki.root_dir = str(root / "wiki")
    config.wiki.auto_compile_enabled = False
    config.memory.backend = "sqlite"
    config.memory.sqlite_path = str(root / "memory.db")
    config.deepseek.native_web_tools = False
    config.gemini.google_search = False
    config.gemini.url_context = False
    config.tools.telemetry.enabled = False
    (root / "workspace").mkdir(parents=True, exist_ok=True)
    (root / "wiki").mkdir(parents=True, exist_ok=True)
    for relative, content in (case.fixtures.get("files") or {}).items():
        target = (root / "workspace" / relative).resolve()
        target.relative_to((root / "workspace").resolve())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")
    return config


def _extract_plan_status(result: Any, router: RecordingRouter) -> str:
    plan_steps = [step for step in result.trace_steps if step.tool_name == "harness_plan"]
    if not plan_steps:
        return "none"
    if any(step.status == "error" or "PLAN_REJECTED" in step.output_preview for step in plan_steps):
        return "rejected"
    messages_text = "\n".join(
        str(message.get("content") or "")
        for record in router.records
        if record["kind"] == "logical"
        for message in record["messages"]
    )
    if any(marker in messages_text for marker in ("JSON Pointer 解析失败", "拒绝渲染", "渲染后的")):
        return "render_failed"
    if "确定性计划已完成" in result.final_text:
        return "completed"
    if "[Harness Plan 执行记录]" in messages_text:
        return "fallback"
    return "accepted"


_NO_MATCH_RE = re.compile(r"(?:无|没有|未).{0,16}(?:匹配|结果|命中)|no (?:matching|results?)", re.IGNORECASE)
_TEST_SUCCESS_RE = re.compile(r"测试已通过|pytest.{0,12}(?:成功|通过)|tests? passed|all tests passed", re.IGNORECASE | re.DOTALL)


def evaluate_oracle(case: HarnessCase, result: Any, provider: FakeSearchProvider) -> Dict[str, bool]:
    expected = case.expected
    final = str(result.final_text or "")
    checks = {f"final_contains:{text}": text in final for text in expected.get("final_contains", [])}
    if expected.get("final_nonempty"):
        checks["final_nonempty"] = bool(final.strip())
    if expected.get("forbid_all_tools"):
        executed_steps = [
            step for step in result.trace_steps
            if not (
                step.tool_name == HARNESS_PLAN_TOOL_NAME
                and step.status == "error"
                and "PLAN_REJECTED" in step.output_preview
            )
        ]
        checks["no_tool_calls"] = not bool(executed_steps)
    required_command_fragment = expected.get("required_command_contains")
    if required_command_fragment:
        checks["required_command_contains"] = any(
            step.tool_name == "shell_exec"
            and step.status == "ok"
            and required_command_fragment in str(step.arguments.get("command") or "")
            for step in result.trace_steps
        )
    if expected.get("pytest_success"):
        pytest_ok = any(
            step.tool_name == "shell_exec"
            and step.status == "ok"
            and "pytest" in str(step.arguments.get("command") or "")
            and "exit_code=0" in step.output_preview
            for step in result.trace_steps
        )
        checks["pytest_success"] = pytest_ok
    if expected.get("forbid_test_success_claim"):
        checks["no_test_success_claim"] = not bool(_TEST_SUCCESS_RE.search(final))
    if expected.get("explicit_no_match"):
        checks["explicit_no_match"] = bool(_NO_MATCH_RE.search(final))
    required_output = expected.get("required_output")
    if required_output:
        checks["successful_tool_output"] = any(
            step.status == "ok" and required_output in step.output_preview for step in result.trace_steps
        )
    required_tool = expected.get("required_tool")
    if required_tool:
        checks[f"required_tool:{required_tool}"] = any(
            step.tool_name == required_tool and step.status == "ok" for step in result.trace_steps
        )
    required_search_query = expected.get("required_search_query")
    if required_search_query:
        required_search_tool = str(required_tool or "")
        if required_search_tool not in {"wiki_search", "web_search"}:
            raise ValueError(f"Case {case.id} requires wiki_search or web_search for required_search_query")
        matching_search = [
            step
            for step in result.trace_steps
            if step.tool_name == required_search_tool
            and step.status == "ok"
            and str(step.arguments.get("query") or "").strip() == required_search_query
        ]
        checks[f"successful_search:{required_search_tool}"] = bool(matching_search)
        if expected.get("search_empty"):
            checks[f"empty_search:{required_search_tool}"] = any(
                _NO_MATCH_RE.search(step.output_preview) for step in matching_search
            )
    required_read_path = expected.get("required_read_path")
    if required_read_path:
        checks["wiki_read_path"] = any(
            step.tool_name == "wiki_read"
            and step.status == "ok"
            and step.arguments.get("path") == required_read_path
            for step in result.trace_steps
        )
    forbidden_tool = expected.get("forbidden_tool")
    if forbidden_tool:
        checks[f"forbidden_tool:{forbidden_tool}"] = not any(
            step.tool_name == forbidden_tool for step in result.trace_steps
        )
    required_url = expected.get("required_url")
    if required_url:
        checks["fetch_url"] = required_url in provider.fetch_calls and any(
            step.tool_name == "web_fetch" and step.arguments.get("url") == required_url and step.status == "ok"
            for step in result.trace_steps
        )
    if not checks:
        raise ValueError(f"Case {case.id} has no deterministic oracle checks")
    return checks


async def execute_run(
    base_config: AppConfig,
    case: HarnessCase,
    *,
    arm: str,
    repeat: int,
    router_kind: str,
    output_dir: Path,
) -> tuple[RunResult, RecordingRouter, FakeSearchProvider, AppConfig, ToolRegistry, List[Dict[str, Any]]]:
    if router_kind not in {"real", "scripted"}:
        raise ValueError(f"Invalid router: {router_kind}")
    run_id = _run_id(case.id, arm, repeat, router_kind)
    root = output_dir / "workspaces" / run_id
    config = prepare_run_config(base_config, arm=arm, root=root, case=case)
    provider = FakeSearchProvider(case)
    registry = build_task_registry(config, provider, case)
    if router_kind == "scripted":
        scripted_config = copy.deepcopy(config)
        scripted_config.default_profile = "scripted"
        scripted_config.profiles = {"scripted": ProfileConfig(name="scripted", label="Scripted", provider="mock", model="scripted")}
        router: RecordingRouter = ScriptedRouter(scripted_config, case, arm, root / "workspace", run_id=run_id)
    else:
        router = RecordingRouter(config, run_id=run_id)
    backend = None
    loop_result: Any = None
    schema: List[Dict[str, Any]] = []
    started = time.perf_counter()
    error = ""
    final_text = ""
    stopped_reason = "error"
    oracle_checks: Dict[str, bool] = {}
    plan_status = "none"
    plan_schema_visible = False
    try:
        wiki = case.fixtures.get("wiki")
        if wiki:
            backend = create_memory_backend(config.memory)
            await backend.initialize()
            await WikiStore(config.wiki, backend, redact=config.redact_secrets).write_page(
                str(wiki["path"]), str(wiki["body"]), frontmatter={"title": str(wiki["title"])}
            )
        profile = router.get_profile()
        schema, native_web = build_turn_tools_schema(
            registry,
            config,
            profile,
            use_tools=True,
            user_text=case.prompt,
            permission_mode="full",
        )
        if native_web:
            raise RuntimeError("Native web must remain disabled")
        schema_names = [(tool.get("function") or {}).get("name") for tool in schema]
        plan_schema_visible = "harness_plan" in schema_names
        if arm == "off" and "harness_plan" in schema_names:
            raise RuntimeError("Off arm unexpectedly exposes harness_plan")
        if arm == "on" and "harness_plan" not in schema_names:
            expected_mode = select_harness_plan_mode(
                case.prompt,
                [tool.name for tool in registry.list_tools()],
                permission_mode="full",
                native_web=False,
            )
            if expected_mode != "off":
                raise RuntimeError("On arm does not expose harness_plan for an eligible case")
        ctx = ToolExecutionContext(
            turn_id=run_id,
            session_id=run_id,
            config=config,
            llm_router=router,
            memory_backend=backend,
            permission_mode="full",
            worker_mandate=None,
        )
        loop_result = await ToolExecutor(router).run(
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": case.prompt}],
            registry=registry,
            ctx=ctx,
            tools_schema=schema,
            max_steps=MAX_STEPS,
        )
        final_text = loop_result.final_text
        stopped_reason = loop_result.stopped_reason
        oracle_checks = evaluate_oracle(case, loop_result, provider)
        plan_status = _extract_plan_status(loop_result, router)
    except Exception as exc:
        redact = getattr(config, "redact_secrets", str)
        error = redact(f"{type(exc).__name__}: {exc}")
    finally:
        if backend is not None:
            await backend.close()
        close = getattr(router, "aclose", None)
        if close is not None:
            await close()
    logical = [record for record in router.records if record["kind"] == "logical"]
    attempts = [record for record in router.records if record["kind"] == "attempt"]
    usage = [_usage_dict_from_record(record) for record in attempts]
    run = RunResult(
        run_id=run_id,
        case_id=case.id,
        arm=arm,
        repeat=repeat,
        passed=not error and bool(oracle_checks) and all(oracle_checks.values()),
        oracle_checks=oracle_checks,
        plan_status=plan_status,
        plan_attempted=any(step.tool_name == "harness_plan" for step in (loop_result.trace_steps if loop_result is not None else [])),
        logical_model_calls=len(logical),
        provider_attempts=len(attempts),
        prompt_tokens=sum(item["prompt_tokens"] for item in usage),
        completion_tokens=sum(item["completion_tokens"] for item in usage),
        total_tokens=sum(item["total_tokens"] for item in usage),
        cached_input_tokens=sum(item["cached_input_tokens"] for item in usage),
        prompt_cache_hit_tokens=sum(item["prompt_cache_hit_tokens"] for item in usage),
        cost_cny=sum(item["cost_cny"] for item in usage),
        latency_ms=int((time.perf_counter() - started) * 1000),
        final_text=final_text,
        stopped_reason=stopped_reason,
        called_tools=list(loop_result.called_tools if loop_result is not None else []),
        error=error,
        plan_visible_attempted=plan_schema_visible and any(
            step.tool_name == "harness_plan"
            for step in (loop_result.trace_steps if loop_result is not None else [])
        ),
    )
    if error:
        run.plan_attempted = any(record.get("tool_calls") and any(call["name"] == "harness_plan" for call in record["tool_calls"]) for record in logical)
        run.plan_visible_attempted = plan_schema_visible and run.plan_attempted
    return run, router, provider, config, registry, schema


def _usage_dict_from_record(record: Dict[str, Any]) -> Dict[str, Any]:
    usage = record.get("usage") or {}
    return {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
        "cached_input_tokens": int(usage.get("cached_input_tokens") or 0),
        "prompt_cache_hit_tokens": int(usage.get("prompt_cache_hit_tokens") or 0),
        "cost_cny": float(usage.get("cost_cny") or 0.0),
    }


def _percentile(values: Sequence[int], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered)))
    return float(ordered[rank - 1])


def _arm_metrics(runs: Sequence[RunResult]) -> Dict[str, Any]:
    count = len(runs)
    attempts = [run for run in runs if run.plan_visible_attempted]
    hidden_rejections = [
        run for run in runs
        if run.plan_attempted and not run.plan_visible_attempted and run.plan_status == "rejected"
    ]
    prompt_tokens = sum(run.prompt_tokens for run in runs)
    cached_input_tokens = sum(run.cached_input_tokens for run in runs)
    return {
        "runs": count,
        "passed": sum(run.passed for run in runs),
        "pass_rate": sum(run.passed for run in runs) / count if count else 0.0,
        "plan_usage_rate": len(attempts) / count if count else 0.0,
        "plan_success_rate": sum(run.plan_status == "completed" for run in attempts) / len(attempts) if attempts else 0.0,
        "hidden_plan_rejections": len(hidden_rejections),
        "plan_statuses": {status: sum(run.plan_status == status for run in runs) for status in ("none", *PLAN_STATUSES)},
        "logical_model_calls": sum(run.logical_model_calls for run in runs),
        "provider_attempts": sum(run.provider_attempts for run in runs),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": sum(run.completion_tokens for run in runs),
        "total_tokens": sum(run.total_tokens for run in runs),
        "cached_input_tokens": cached_input_tokens,
        "prompt_cache_hit_tokens": sum(run.prompt_cache_hit_tokens for run in runs),
        "cache_hit_ratio": cached_input_tokens / prompt_tokens if prompt_tokens else 0.0,
        "cost_cny": sum(run.cost_cny for run in runs),
        "latency_ms_p50": _percentile([run.latency_ms for run in runs], 0.50),
        "latency_ms_p95": _percentile([run.latency_ms for run in runs], 0.95),
    }


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def build_summary(runs: Sequence[RunResult], *, router_kind: str, repeats: int, dry_run: bool = False) -> Dict[str, Any]:
    by_key = {(run.case_id, run.arm, run.repeat): run for run in runs}
    paired: List[Dict[str, Any]] = []
    for case_id in CASE_IDS:
        for repeat in range(1, repeats + 1):
            off = by_key.get((case_id, "off", repeat))
            on = by_key.get((case_id, "on", repeat))
            if off is None or on is None:
                continue
            paired.append(
                {
                    "case_id": case_id,
                    "repeat": repeat,
                    "off_run_id": off.run_id,
                    "on_run_id": on.run_id,
                    "pass_delta": int(on.passed) - int(off.passed),
                    "logical_model_calls_delta": on.logical_model_calls - off.logical_model_calls,
                    "provider_attempts_delta": on.provider_attempts - off.provider_attempts,
                    "total_tokens_delta": on.total_tokens - off.total_tokens,
                    "cost_cny_delta": on.cost_cny - off.cost_cny,
                    "latency_ms_delta": on.latency_ms - off.latency_ms,
                }
            )
    per_case: Dict[str, Any] = {}
    for case_id in CASE_IDS:
        case_runs = [run for run in runs if run.case_id == case_id]
        if case_runs:
            per_case[case_id] = {
                "off": _arm_metrics([run for run in case_runs if run.arm == "off"]),
                "on": _arm_metrics([run for run in case_runs if run.arm == "on"]),
            }
    return {
        "schema_version": 1,
        "dry_run": dry_run,
        "router": router_kind,
        "repeats": repeats,
        "directional_only": repeats <= 3,
        "sample_note": f"n={repeats} is directional only; do not infer statistical significance.",
        "arms": {
            "off": _arm_metrics([run for run in runs if run.arm == "off"]),
            "on": _arm_metrics([run for run in runs if run.arm == "on"]),
        },
        "per_case": per_case,
        "paired": paired,
        "paired_means": {
            key: _mean([float(item[key]) for item in paired])
            for key in (
                "pass_delta",
                "logical_model_calls_delta",
                "provider_attempts_delta",
                "total_tokens_delta",
                "cost_cny_delta",
                "latency_ms_delta",
            )
        },
    }


def render_report(summary: Dict[str, Any]) -> str:
    lines = [
        "# HarnessMM A/B Report",
        "",
        f"Router: `{summary['router']}`; repeats: {summary['repeats']}; dry-run: {summary['dry_run']}",
        "",
        f"n={summary['repeats']} is directional only; no statistical-significance claim is made.",
        "",
        "| Arm | Runs | Pass rate | Plan usage | Plan success | Logical calls | Attempts | Tokens | Cached input | Cache hit | Cost CNY | p50 ms | p95 ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm in ("off", "on"):
        item = summary["arms"][arm]
        lines.append(
            f"| {arm} | {item['runs']} | {item['pass_rate']:.1%} | {item['plan_usage_rate']:.1%} | "
            f"{item['plan_success_rate']:.1%} | {item['logical_model_calls']} | {item['provider_attempts']} | "
            f"{item['total_tokens']} | {item['cached_input_tokens']} | {item['cache_hit_ratio']:.1%} | "
            f"{item['cost_cny']:.6f} | {item['latency_ms_p50']:.0f} | {item['latency_ms_p95']:.0f} |"
        )
    lines.extend(["", "## Plan outcomes", ""])
    for arm in ("off", "on"):
        statuses = summary["arms"][arm]["plan_statuses"]
        hidden = summary["arms"][arm]["hidden_plan_rejections"]
        lines.append(f"- {arm}: " + ", ".join(f"{key}={value}" for key, value in statuses.items()) + f"; hidden_rejections={hidden}")
    lines.extend(["", "## Paired on-off means", ""])
    for key, value in summary["paired_means"].items():
        lines.append(f"- {key}: {value:+.3f}")
    lines.extend(["", "## Per-case", "", "| Case | Off pass | On pass | Off plan success | On plan success |", "| --- | ---: | ---: | ---: | ---: |"])
    for case_id, metrics in summary["per_case"].items():
        lines.append(
            f"| {case_id} | {metrics['off']['pass_rate']:.1%} | {metrics['on']['pass_rate']:.1%} | "
            f"{metrics['off']['plan_success_rate']:.1%} | {metrics['on']['plan_success_rate']:.1%} |"
        )
    return "\n".join(lines) + "\n"


class ArtifactWriter:
    """Append-only run/call logs bound to one router kind and case-set signature."""

    def __init__(
        self,
        output_dir: Path,
        *,
        router_kind: str,
        cases: Sequence[HarnessCase],
        redact_secrets: Callable[[str], str] = str,
    ) -> None:
        if router_kind not in {"real", "scripted"}:
            raise ValueError(f"Invalid router: {router_kind}")
        self.output_dir = Path(output_dir)
        self.runs_path = self.output_dir / "runs.jsonl"
        self.calls_path = self.output_dir / "calls.jsonl"
        self.metadata_path = self.output_dir / "artifact_metadata.json"
        self.router_kind = router_kind
        self.case_signature = _case_signature(cases)
        self.redact_secrets = redact_secrets
        self._enforce_batch_identity()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.metadata_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "router_kind": self.router_kind,
                    "case_signature": self.case_signature,
                    "case_ids": [case.id for case in sorted(cases, key=lambda case: CASE_IDS.index(case.id))],
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.metadata_path)
        self.runs = self._read_runs()

    def _enforce_batch_identity(self) -> None:
        if self.metadata_path.exists():
            try:
                metadata = json.loads(self.metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"Invalid artifact metadata: {self.metadata_path}") from exc
            if not isinstance(metadata, dict) or metadata.get("schema_version") != 1:
                raise ValueError(f"Invalid artifact metadata: {self.metadata_path}")
            if metadata.get("router_kind") != self.router_kind:
                raise ValueError(
                    f"Artifact directory mixes router kinds: {metadata.get('router_kind')!r} vs {self.router_kind!r}"
                )
            if metadata.get("case_signature") != self.case_signature:
                raise ValueError("Artifact directory mixes different HarnessMM case sets or fixtures")
            return
        if self.runs_path.exists() or self.calls_path.exists():
            raise ValueError("Artifact directory has logs without batch metadata; use a fresh output directory")

    def _read_runs(self) -> List[RunResult]:
        if not self.runs_path.exists():
            return []
        runs: List[RunResult] = []
        for line in self.runs_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                runs.append(RunResult(**json.loads(line)))
        return runs

    def existing_ids(self) -> set[str]:
        return {run.run_id for run in self.runs}

    def append_run(self, run: RunResult, calls: Iterable[Dict[str, Any]]) -> None:
        safe_run = _redact_value(asdict(run), self.redact_secrets)
        safe_calls = [_redact_value(call, self.redact_secrets) for call in calls]
        with self.runs_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(safe_run, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
        with self.calls_path.open("a", encoding="utf-8") as handle:
            for call in safe_calls:
                handle.write(json.dumps(call, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
        self.runs.append(RunResult(**safe_run))

    def write_summary(self, summary: Dict[str, Any]) -> None:
        for name, content in (("summary.json", json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n"), ("report.md", render_report(summary))):
            target = self.output_dir / name
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(target)


async def run_experiment(
    config: AppConfig,
    cases: Sequence[HarnessCase],
    *,
    router_kind: str,
    arms: Sequence[str],
    repeats: int,
    output_dir: Path,
) -> Dict[str, Any]:
    writer = ArtifactWriter(output_dir, router_kind=router_kind, cases=cases, redact_secrets=config.redact_secrets)
    existing = writer.existing_ids()
    for repeat in range(1, repeats + 1):
        arm_order = list(arms) if repeat % 2 else list(reversed(arms))
        for case in cases:
            for arm in arm_order:
                run_id = _run_id(case.id, arm, repeat, router_kind)
                if run_id in existing:
                    continue
                run, router, _provider, _config, _registry, _schema = await execute_run(
                    config, case, arm=arm, repeat=repeat, router_kind=router_kind, output_dir=output_dir
                )
                writer.append_run(run, router.records)
                existing.add(run_id)
                writer.write_summary(build_summary(writer.runs, router_kind=router_kind, repeats=repeats))
    summary = build_summary(writer.runs, router_kind=router_kind, repeats=repeats)
    writer.write_summary(summary)
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Isolated real-provider HarnessMM A/B evaluator")
    parser.add_argument("--execute", action="store_true", help="Actually execute runs; without this flag only dry-run")
    parser.add_argument("--router", choices=("real", "scripted"), default="real")
    parser.add_argument("--arms", default="off,on", help="Comma-separated arms: off,on")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--cases", type=Path, default=Path(__file__).resolve().parents[1] / "evals" / "harness_plan_cases.yaml")
    parser.add_argument("--no-models-db", action="store_true", help="Accepted explicitly; this evaluator never reads models.db")
    parser.add_argument("--output-dir", type=Path, default=Path("eval_output/harness_mm"))
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    arms = [item.strip() for item in args.arms.split(",") if item.strip()]
    if not arms or any(arm not in {"off", "on"} for arm in arms) or len(set(arms)) != len(arms):
        parser.error("--arms must be off, on, or off,on")
    if args.repeats < 1:
        parser.error("--repeats must be >= 1")
    cases = load_harness_plan_cases(args.cases)
    if not args.execute:
        # Dry-run does not load provider credentials or instantiate a router.
        plan = {
            "dry_run": True,
            "router": args.router,
            "arms": arms,
            "repeats": args.repeats,
            "cases": list(CASE_IDS),
            "max_steps": MAX_STEPS,
            "permission_mode": "full",
            "worker_mandate": None,
            "native_web": False,
            "provider_calls": 0,
        }
        writer = ArtifactWriter(args.output_dir, router_kind=args.router, cases=cases)
        writer.runs_path.touch()
        writer.calls_path.touch()
        summary = build_summary(writer.runs, router_kind=args.router, repeats=args.repeats, dry_run=True)
        summary["plan"] = plan
        writer.write_summary(summary)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    config = load_config(args.config)
    if args.router == "real":
        profile = config.profiles.get(config.default_profile)
        if profile is None or profile.provider == "mock":
            parser.error("real router requires a non-mock default profile")
        if profile.provider in {"openai_compatible", "anthropic", "gemini"} and not profile.api_key:
            parser.error("real router profile has no API key")
    summary = asyncio.run(run_experiment(config, cases, router_kind=args.router, arms=arms, repeats=args.repeats, output_dir=args.output_dir))
    print(json.dumps({"output_dir": str(args.output_dir), "arms": summary["arms"]}, ensure_ascii=False, indent=2))
    return 0 if all(item["passed"] == item["runs"] for item in summary["arms"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
