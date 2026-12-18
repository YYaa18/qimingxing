from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence

import pytest

from brain.config import AppConfig, ProfileConfig, SlotRouteConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor, ToolLoopResult
from brain.tools.registry import ToolRegistry
from brain.worker_stages import build_durable_checkpoint_snapshot
from brain.worker_verifier import SemanticVerdict, verify_semantic


def _non_mock_config(
    tmp_path: Path,
    *,
    critic_enabled: bool = True,
    telemetry_enabled: bool = False,
    timeout_sec: int = 300,
) -> AppConfig:
    cfg = AppConfig(
        default_profile="worker_real",
        profiles={
            "worker_real": ProfileConfig(
                name="worker_real",
                label="Worker Real",
                provider="deepseek",
                model="deepseek-chat",
                api_key="sk-test-secret-key-999999",
            )
        },
    )
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.memory.extraction.enabled = False
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = critic_enabled
    cfg.background_tasks.watchdog_enabled = False
    cfg.background_tasks.timeout_sec = timeout_sec
    cfg.background_tasks.max_steps = 12
    cfg.tools.telemetry.enabled = telemetry_enabled
    cfg.wiki.enabled = False
    return cfg


class _TrackingSkillManager:
    def __init__(self, *, fail_feedback: bool = False) -> None:
        self.fail_feedback = fail_feedback
        self.feedback_calls: List[tuple[str, bool]] = []
        self.learn_calls: List[Dict[str, Any]] = []
        self.pitfall_calls: List[Dict[str, Any]] = []

    async def record_feedback(self, skill_id: str, *, success: bool) -> None:
        self.feedback_calls.append((skill_id, success))
        if self.fail_feedback:
            raise RuntimeError("feedback service unavailable")

    def schedule_learn_from_trace(self, **kwargs: Any) -> None:
        self.learn_calls.append(kwargs)

    def schedule_learn_pitfall(self, **kwargs: Any) -> None:
        self.pitfall_calls.append(kwargs)


class _TrackingWikiOrganizer:
    def __init__(self) -> None:
        self.enqueued: List[Dict[str, Any]] = []

    async def enqueue(self, **kwargs: Any) -> None:
        self.enqueued.append(kwargs)


class _FakeWriteTool(Tool):
    name = "doc_generate"
    description = "Simulated deliverable writer"
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["path", "content"],
    }
    default_risk = "safe"

    def __init__(self) -> None:
        self.write_count = 0
        self.written_paths: List[str] = []

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        target = Path(str(arguments["path"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(arguments.get("content") or "")
        target.write_text(content, encoding="utf-8")
        self.write_count += 1
        self.written_paths.append(str(target))
        return ToolResult(
            ok=True,
            output=f"wrote {target.name} ({len(content)} chars)",
            summary=f"已写入 {target.name}",
        )


class _FakeLookupTool(Tool):
    name = "web_search"
    description = "Simulated lookup tool"
    parameters_schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }
    default_risk = "safe"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.queries: List[str] = []

    async def execute(
        self, arguments: Dict[str, Any], ctx: ToolExecutionContext
    ) -> ToolResult:
        q = str(arguments.get("query") or "")
        self.queries.append(q)
        if self.fail:
            return ToolResult(ok=False, error=f"lookup failed for {q}", summary=f"查询失败: {q}")
        return ToolResult(
            ok=True,
            output=f"verified_fact({q}): 价格=199元, 评分=4.8",
            summary=f"已核实 {q}",
        )


class _ScriptedWorkerRouter(LLMRouter):
    """Scripted router dispatching executor vs critic vs rework calls."""

    def __init__(
        self,
        config: AppConfig,
        *,
        exec_handler: Callable[[List[Dict[str, Any]], int], LLMCompletionResult],
        critic_handler: Optional[Callable[[List[Dict[str, Any]], int], Any]] = None,
    ) -> None:
        super().__init__(config)
        self.exec_handler = exec_handler
        self.critic_handler = critic_handler
        self.exec_calls = 0
        self.critic_calls = 0
        self.critic_prompts: List[str] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "独立交付验收 Critic" in joined:
            self.critic_calls += 1
            self.critic_prompts.append(joined)
            if self.critic_handler is None:
                return LLMCompletionResult(
                    content=json.dumps({"passed": True, "issues": [], "rework_hint": ""}),
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                )
            res = self.critic_handler(messages, self.critic_calls)
            if asyncio.iscoroutine(res):
                return await res
            return res
        self.exec_calls += 1
        res = self.exec_handler(messages, self.exec_calls)
        if asyncio.iscoroutine(res):
            return await res
        return res


async def _run_real_worker(
    *,
    tmp_path: Path,
    cfg: AppConfig,
    router: LLMRouter,
    tools: Optional[Sequence[Tool]] = None,
    goal_prompt: str,
    title: str = "测试任务",
    mandate: Optional[Dict[str, Any]] = None,
    checkpoint: Optional[Dict[str, Any]] = None,
    skill_manager: Optional[_TrackingSkillManager] = None,
    wiki_organizer: Optional[_TrackingWikiOrganizer] = None,
    decision_router: Any = None,
    backend_override: Any = None,
    record_mutator: Optional[Callable[[BackgroundTaskRecord], None]] = None,
    cancel_ev: Optional[asyncio.Event] = None,
) -> Dict[str, Any]:
    backend = backend_override or create_memory_backend(cfg.memory)
    if backend_override is None:
        await backend.initialize()
    registry = ToolRegistry(list(tools or []))
    notices: List[Any] = []
    capsules: List[Any] = []

    async def _on_notice(payload: Any) -> None:
        notices.append(payload)

    async def _on_capsule(payload: Any) -> None:
        capsules.append(payload)

    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        registry,
        artifact_dir=tmp_path / "artifacts",
        skill_manager=skill_manager,
        decision_router=decision_router,
        on_notice=_on_notice,
        on_artifact_capsule=_on_capsule,
    )
    if wiki_organizer is not None:
        runner.wiki_organizer = wiki_organizer

    base_mandate = {
        "origin": "explicit_user",
        "allowed_packs": ["doc_office", "web_research"],
        "writable_paths": [str(tmp_path)],
        "max_steps": 12,
        "max_reworks": 1,
        "max_wall_seconds": cfg.background_tasks.timeout_sec,
        "max_cost_cny": 10.0,
    }
    if mandate:
        base_mandate.update(mandate)
    cp = {"injected_skill_ids": ["skill_test_1"]}
    if checkpoint:
        cp.update(checkpoint)

    record = BackgroundTaskRecord(
        task_id=f"task_{int(time.time() * 1000)}_{abs(hash(title)) % 10000}",
        title=title,
        goal_prompt=goal_prompt,
        source_session_id="sess_t",
        status="queued",
        mandate=base_mandate,
        checkpoint=cp,
    )
    await backend.add_background_task(record)
    if record_mutator is not None:
        record_mutator(record)

    ev = cancel_ev or asyncio.Event()
    try:
        await runner._run_task(record, ev)
    except asyncio.CancelledError:
        pass

    final_task = await backend.get_background_task(record.task_id)
    histories = await backend.list_work_history(limit=20)
    task_histories = [h for h in histories if h.turn_id == record.task_id]
    ticket = runner.ticket_store.get_ticket(record.task_id) if runner.ticket_store else None
    result = {
        "task": final_task,
        "histories": task_histories,
        "notices": notices,
        "capsules": capsules,
        "ticket": ticket,
        "runner": runner,
        "backend": backend,
    }
    return result


# ---------------------------------------------------------------------------
# T01: 对比两款，零步，预算耗尽 -> 非完成，保留原原因，无成功学习
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t01_compare_two_zero_steps_budget_exceeded(tmp_path: Path) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    wiki_org = _TrackingWikiOrganizer()

    # Budget is 0.0 on a paid non-local provider -> ToolExecutor stops immediately with budget_exceeded (0 steps)
    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=lambda msgs, n: LLMCompletionResult(content="不应被调用"),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="对比产品A和产品B的核心参数与价格",
        title="T01 预算耗尽",
        mandate={"max_cost_cny": 0.0},
        skill_manager=skill_mgr,
        wiki_organizer=wiki_org,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        wo = task.checkpoint["worker_outcome"]
        assert wo["kind"] == "failed"
        assert wo["stop_reason"] == "budget_exceeded"
        assert wo["verification"] == "unverified"
        assert "max_cost_cny=0" in wo["reason"] or "预算" in wo["reason"]
        assert router.exec_calls == 0
        assert router.critic_calls == 0
        assert len(skill_mgr.learn_calls) == 0
        assert len(skill_mgr.feedback_calls) == 0  # budget exhaustion must NOT blame skills
        assert len(wiki_org.enqueued) == 0
        assert len(res["notices"]) == 0
        assert res["histories"] and res["histories"][0].status == "error"
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T02: 对比两款只查到一款，0～2 步，无文件 -> 识别缺项，不能因短任务放行
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t02_compare_two_only_one_found_short_run_not_skipped(tmp_path: Path) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    lookup = _FakeLookupTool()

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c1",
                        name="web_search",
                        arguments_json=json.dumps({"query": "产品A"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(
            content="已调研产品A（199元，评分4.8），对比完成。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    def _critic(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        return LLMCompletionResult(
            content=json.dumps(
                {
                    "passed": False,
                    "issues": ["仅核实了产品A，缺少产品B的对比信息"],
                    "rework_hint": "请补充调研产品B并完成两款对比",
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec, critic_handler=_critic)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[lookup],
        goal_prompt="对比产品A和产品B的价格与评分",
        title="T02 短任务缺项",
        mandate={"max_reworks": 0},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert len(lookup.queries) == 1  # < 3 steps, no files
        assert router.critic_calls == 1  # MUST NOT skip Critic!
        assert task.status == "failed"
        assert task.progress_pct < 100
        wo = task.checkpoint["worker_outcome"]
        assert wo["verification"] == "rejected"
        assert any("产品B" in iss for iss in wo["issues"])
        assert len(skill_mgr.learn_calls) == 0
        assert len(res["notices"]) == 0
        assert res["histories"] and res["histories"][0].status == "error"
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T03: Critic 否决，剩 90 秒，允许返工 -> 不清除否决，时间不足时明确缺口
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t03_critic_reject_with_90s_left_preserves_rejection(tmp_path: Path) -> None:
    cfg = _non_mock_config(tmp_path, timeout_sec=90)
    skill_mgr = _TrackingSkillManager()

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=lambda msgs, n: LLMCompletionResult(
            content="初步对比结果（缺少产品B）。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        ),
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps(
                {
                    "passed": False,
                    "issues": ["缺少产品B的实测数据"],
                    "rework_hint": "补齐产品B数据",
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="对比产品A和产品B",
        title="T03 剩90秒否决",
        mandate={"max_reworks": 2, "max_wall_seconds": 90},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        assert router.exec_calls == 1  # rework skipped due to <110s left
        assert router.critic_calls == 1
        wo = task.checkpoint["worker_outcome"]
        assert wo["verification"] == "rejected"
        assert any("产品B" in iss for iss in wo["issues"])
        assert any("剩余时间不足" in iss for iss in wo["issues"])
        assert len(skill_mgr.learn_calls) == 0
        assert len(res["notices"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()



# ---------------------------------------------------------------------------
# T04: 返工后剩 89 秒，无法复验 -> 未解决问题仍在，无成功事件
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t04_post_rework_89s_left_cannot_reverify_stays_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _non_mock_config(tmp_path, timeout_sec=200)
    skill_mgr = _TrackingSkillManager()

    # Fake wall-clock: starts at 1000.0; during rework advances by 111s so 89s remain after rework.
    fake_now = {"t": 1000.0}
    monkeypatch.setattr("brain.worker_stages.verify.time.time", lambda: fake_now["t"])
    monkeypatch.setattr("brain.worker_runner.time.time", lambda: fake_now["t"])

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 2:
            # Rework consumed 111s -> only 89s remaining out of 200s!
            fake_now["t"] += 111.0
            return LLMCompletionResult(
                content="已补充产品B数据：价格299元，评分4.9。",
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(
            content="仅查到产品A。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps(
                {
                    "passed": False,
                    "issues": ["缺少产品B数据"],
                    "rework_hint": "补充产品B",
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="对比产品A和产品B",
        title="T04 返工后剩89秒",
        mandate={"max_reworks": 1, "max_wall_seconds": 200},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        assert router.exec_calls == 2  # initial + 1 rework
        assert router.critic_calls == 1  # could not run post-rework critic
        wo = task.checkpoint["worker_outcome"]
        assert wo["verification"] == "unverified"
        assert any("产品B" in iss for iss in wo["issues"])
        assert any("剩余时间不足" in iss for iss in wo["issues"])
        assert len(res["notices"]) == 0
        assert len(skill_mgr.learn_calls) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T05: Critic 超时、离线、非法 JSON、字符串 "false"、缺字段 -> 拒绝或未验证，脱敏，不崩溃
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    ["timeout", "offline", "invalid_json", "string_false", "missing_passed"],
)
async def test_t05_critic_faults_never_pass_and_redact_secrets(
    tmp_path: Path, mode: str
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()

    def _critic(msgs: List[Dict[str, Any]], call_no: int) -> Any:
        if mode == "timeout":
            raise asyncio.TimeoutError("critic timed out with sk-supersecret1234567890")
        if mode == "offline":
            raise RuntimeError("503 offline api_key=sk-supersecret1234567890")
        if mode == "invalid_json":
            return LLMCompletionResult(content="NOT A JSON RESPONSE AT ALL")
        if mode == "string_false":
            return LLMCompletionResult(
                content=json.dumps({"passed": "false", "issues": ["bad"]})
            )
        return LLMCompletionResult(
            content=json.dumps({"issues": ["no passed key"]})
        )

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=lambda msgs, n: LLMCompletionResult(
            content="对比结果完成。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        ),
        critic_handler=_critic,
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="对比两款产品的优缺点",
        title=f"T05-{mode}",
        mandate={"max_reworks": 2},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        # W2.3: must NOT blindly rework when Critic is unavailable/unverified
        assert router.exec_calls == 1
        assert router.critic_calls == 1
        wo = task.checkpoint["worker_outcome"]
        assert wo["verification"] == "unverified"
        serialized = json.dumps(wo, ensure_ascii=False) + (task.error_message or "")
        assert "sk-supersecret1234567890" not in serialized
        assert len(skill_mgr.learn_calls) == 0
        # Critic unavailable must NOT blame skills
        assert len(skill_mgr.feedback_calls) == 0
        assert len(res["notices"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T06: 简单确定性任务，已完整核验 -> 可快速完成，无额外模型开销
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t06_simple_deterministic_task_fast_completes_without_critic(
    tmp_path: Path,
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "metrics.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {
                                "path": str(out_file),
                                "content": json.dumps({"ok": True, "count": 42}),
                            }
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(
            content=f"已生成指标文件 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f'请将 JSON `{{"ok": true, "count": 42}}` 原样保存到 `{out_file}`',
        title="T06 简单确定性任务",
        checkpoint={
            "verification_contract": {
                "mode": "verbatim_json",
                "coverage": "full",
                "targets": [
                    {"path": str(out_file), "expected_json": {"ok": True, "count": 42}}
                ],
            }
        },
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "completed"
        assert task.progress_pct == 100
        assert router.critic_calls == 0  # zero extra Critic model cost!
        wo = task.checkpoint["worker_outcome"]
        assert wo["kind"] == "complete"
        assert wo["verification"] == "passed"
        assert out_file.is_file()
        assert skill_mgr.feedback_calls == [("skill_test_1", True)]
        assert len(skill_mgr.learn_calls) == 1
        assert len(res["notices"]) == 1
        assert res["histories"] and res["histories"][0].status == "completed"
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T07: 首次否决，补齐缺项，复验通过 -> 只成功一次，保留两轮证据
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t07_first_reject_rework_reverify_pass_keeps_two_rounds(
    tmp_path: Path,
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    lookup = _FakeLookupTool()

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="s1",
                        name="web_search",
                        arguments_json=json.dumps({"query": "产品A"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        if call_no == 2:
            return LLMCompletionResult(
                content="产品A价格199元。",
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        if call_no == 3:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="s2",
                        name="web_search",
                        arguments_json=json.dumps({"query": "产品B"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(
            content="产品A（199元，评分4.8）与产品B（199元，评分4.8）均已核实对比。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    def _critic(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content=json.dumps(
                    {
                        "passed": False,
                        "issues": ["缺少产品B的核实信息"],
                        "rework_hint": "请查询产品B并补充对比",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25),
            )
        return LLMCompletionResult(
            content=json.dumps({"passed": True, "issues": [], "rework_hint": ""}),
            usage=LLMUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25),
        )

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec, critic_handler=_critic)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[lookup],
        goal_prompt="对比产品A和产品B的价格与评分",
        title="T07 返工复验通过",
        mandate={"max_reworks": 1},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "completed"
        assert task.progress_pct == 100
        assert router.critic_calls == 2
        # Round 2 critic prompt must include the round 1 rejection issue to re-verify
        assert "缺少产品B的核实信息" in router.critic_prompts[1]
        rounds = task.checkpoint["verification"]["rounds"]
        assert len(rounds) == 2
        assert rounds[0]["verification"] == "rejected"
        assert any("产品B" in i for i in rounds[0]["issues"])
        assert rounds[1]["verification"] == "passed"
        # Exactly one success learning / feedback / notice
        assert skill_mgr.feedback_calls == [("skill_test_1", True)]
        assert len(skill_mgr.learn_calls) == 1
        assert len(res["notices"]) == 1
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T08: 缺文件、空文件、返工未落盘、只有错误报告 -> 不通过，即使模型宣称完成
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["missing_file", "empty_file", "rework_no_disk_change", "error_report_only"],
)
async def test_t08_hard_checks_reject_missing_empty_stale_or_error_only(
    tmp_path: Path, case: str
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    target = tmp_path / "deliverable.csv"

    if case == "empty_file":
        target.write_text("", encoding="utf-8")
    elif case == "rework_no_disk_change":
        # Existing file with broken CSV (only header, no data rows)
        target.write_text("col1,col2\n", encoding="utf-8")

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if case == "missing_file":
            return LLMCompletionResult(
                content=f"已成功生成最终报告 `{target}`。",
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        if case == "empty_file":
            return LLMCompletionResult(
                content=f"已生成 `{target}` 并完成全部内容。",
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        if case == "rework_no_disk_change":
            return LLMCompletionResult(
                content=f"已修正并更新 `{target}`。",
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        # error_report_only: model writes nothing valid, claims done with error text
        return LLMCompletionResult(
            content="",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    # Even if Critic says passed=True, Layer-1 hard checks MUST NOT be bypassed!
    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": True, "issues": [], "rework_hint": ""}),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    )
    goal = (
        f"请整理数据并输出到 `{target}`"
        if case != "error_report_only"
        else "请完成数据处理并输出报告"
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=goal,
        title=f"T08-{case}",
        mandate={"max_reworks": 1 if case == "rework_no_disk_change" else 0},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        assert len(skill_mgr.learn_calls) == 0
        assert len(res["notices"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()



# ---------------------------------------------------------------------------
# T09: 有 7/10 条可信成果后耗尽预算 -> 可取回部分结果，剩余 3 条清楚，无假续跑
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t09_partial_7_of_10_results_then_budget_exceeded(tmp_path: Path) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    lookup = _FakeLookupTool()
    writer = _FakeWriteTool()
    table_path = tmp_path / "companies_partial.csv"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        # 7 lookups + 1 partial csv write, then on call 8 cost exceeds max_cost_cny=0.50
        if call_no <= 7:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"c_{call_no}",
                        name="web_search",
                        arguments_json=json.dumps({"query": f"公司{call_no}"}),
                    )
                ],
                usage=LLMUsage(
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                    estimated_cost_cny=0.05,
                ),
            )
        return LLMCompletionResult(
            content="",
            tool_calls=[
                ToolCallRequest(
                    id="save_partial",
                    name="doc_generate",
                    arguments_json=json.dumps(
                        {
                            "path": str(table_path),
                            "content": "company,status\n"
                            + "\n".join(f"公司{i},已核实" for i in range(1, 8))
                            + "\n",
                        }
                    ),
                )
            ],
            usage=LLMUsage(
                prompt_tokens=50,
                completion_tokens=20,
                total_tokens=70,
                estimated_cost_cny=0.25,  # total reaches 0.60 >= 0.50 -> next round budget_exceeded!
            ),
        )

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[lookup, writer],
        goal_prompt="调研 10 家公司的核心指标并输出对比表（已核实 7 家，剩余 3 家待核实）",
        title="T09 部分成果预算耗尽",
        mandate={"max_cost_cny": 0.50, "max_steps": 15},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        wo = task.checkpoint["worker_outcome"]
        assert wo["kind"] == "partial"
        assert wo["stop_reason"] == "budget_exceeded"
        assert wo["verification"] == "unverified"
        assert any("companies_partial.csv" in ref for ref in wo["evidence_refs"])
        assert len([r for r in wo["evidence_refs"] if r.startswith("step:")]) >= 7
        assert wo["remaining"]
        assert "一键续跑" not in wo["next_action"]
        assert any("companies_partial.csv" in f for f in (task.result_files or []))
        assert table_path.is_file()
        assert len(skill_mgr.learn_calls) == 0
        assert len(skill_mgr.feedback_calls) == 0  # budget exhaustion does not blame skills
        assert len(res["notices"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T10: 步数上限、断路器、插件拒绝、升级、未知停止值 -> 逐项断言，无默认成功或重复派单
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_reason,expected_kind",
    [
        ("max_steps", "failed"),
        ("circuit_breaker", "failed"),
        ("plugin_rejected", "blocked"),
        ("escalated", "blocked"),
        ("mystery_stop_xyz", "failed"),
    ],
)
async def test_t10_abnormal_stop_reasons_never_default_to_completed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stop_reason: str,
    expected_kind: str,
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()

    async def _fake_run(self, **kwargs: Any) -> ToolLoopResult:
        return ToolLoopResult(
            final_text="阶段性总结：模型宣称可以结束了。",
            trace_steps=[],
            usages=[LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)],
            stopped_reason=stop_reason,
        )

    monkeypatch.setattr(ToolExecutor, "run", _fake_run)
    router = _ScriptedWorkerRouter(
        cfg, exec_handler=lambda msgs, n: LLMCompletionResult(content="unused")
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="执行复杂任务",
        title=f"T10-{stop_reason}",
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        wo = task.checkpoint["worker_outcome"]
        assert wo["kind"] == expected_kind
        assert wo["stop_reason"] == stop_reason
        assert wo["verification"] == "unverified"
        assert router.critic_calls == 0
        assert len(skill_mgr.learn_calls) == 0
        assert len(res["notices"]) == 0
        assert res["histories"] and res["histories"][0].status == "error"
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# T11: 超时、取消抢先、晚到成功、反馈失败 -> 终态不反转，不重复成功反馈
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t11_timeout_cancel_preemption_and_feedback_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 11a: Timeout
    cfg_t = _non_mock_config(tmp_path / "t11a", timeout_sec=10)
    skill_t = _TrackingSkillManager()

    async def _timeout_run(self, **kwargs: Any) -> ToolLoopResult:
        raise asyncio.TimeoutError()

    monkeypatch.setattr(ToolExecutor, "run", _timeout_run)
    router_t = _ScriptedWorkerRouter(
        cfg_t, exec_handler=lambda msgs, n: LLMCompletionResult(content="unused")
    )
    res_t = await _run_real_worker(
        tmp_path=tmp_path / "t11a",
        cfg=cfg_t,
        router=router_t,
        goal_prompt="耗时任务",
        title="T11a 超时",
        skill_manager=skill_t,
    )
    try:
        task_t = res_t["task"]
        assert task_t is not None
        assert task_t.status == "failed"
        assert task_t.progress_pct < 100
        assert task_t.checkpoint["worker_outcome"]["stop_reason"] == "timeout"
        assert len(skill_t.learn_calls) == 0
        assert len(skill_t.feedback_calls) == 0  # timeout does not blame skills
        assert len(res_t["notices"]) == 0
    finally:
        await res_t["runner"].shutdown()
        await res_t["backend"].close()

    # 11b: Cancel preempts late-arriving success
    cfg_c = _non_mock_config(tmp_path / "t11b")
    skill_c = _TrackingSkillManager()
    cancel_ev = asyncio.Event()

    async def _late_success_run(self, **kwargs: Any) -> ToolLoopResult:
        # Simulate user cancelling while executor is finishing
        cancel_ev.set()
        return ToolLoopResult(
            final_text="晚到的成功输出",
            trace_steps=[],
            usages=[LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)],
            stopped_reason="completed",
        )

    monkeypatch.setattr(ToolExecutor, "run", _late_success_run)
    router_c = _ScriptedWorkerRouter(
        cfg_c, exec_handler=lambda msgs, n: LLMCompletionResult(content="unused")
    )
    res_c = await _run_real_worker(
        tmp_path=tmp_path / "t11b",
        cfg=cfg_c,
        router=router_c,
        goal_prompt="容易被取消的任务",
        title="T11b 取消抢先",
        skill_manager=skill_c,
        cancel_ev=cancel_ev,
    )
    try:
        task_c = res_c["task"]
        assert task_c is not None
        assert task_c.status == "cancelled"
        assert task_c.progress_pct < 100
        assert task_c.checkpoint["worker_outcome"]["kind"] == "cancelled"
        assert len(skill_c.learn_calls) == 0
        assert len(skill_c.feedback_calls) == 0
        assert len(res_c["notices"]) == 0
    finally:
        await res_c["runner"].shutdown()
        await res_c["backend"].close()

    # 11c: Feedback service failure after committed success must NOT reverse terminal status
    monkeypatch.undo()
    cfg_f = _non_mock_config(tmp_path / "t11c")
    skill_f = _TrackingSkillManager(fail_feedback=True)
    writer = _FakeWriteTool()
    out_file = tmp_path / "t11c" / "done.json"

    def _exec_f(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="wf1",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": '{"status":"ok"}'}
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )
        return LLMCompletionResult(content=f"完成 `{out_file}`")

    router_f = _ScriptedWorkerRouter(cfg_f, exec_handler=_exec_f)
    res_f = await _run_real_worker(
        tmp_path=tmp_path / "t11c",
        cfg=cfg_f,
        router=router_f,
        tools=[writer],
        goal_prompt=f"输出 JSON 到 `{out_file}`",
        title="T11c 反馈失败不反转",
        skill_manager=skill_f,
    )
    try:
        task_f = res_f["task"]
        assert task_f is not None
        assert task_f.status == "completed"
        assert task_f.progress_pct == 100
        assert len(skill_f.feedback_calls) == 1  # attempted once, no duplicate
        assert len(skill_f.learn_calls) == 1
    finally:
        await res_f["runner"].shutdown()
        await res_f["backend"].close()


# ---------------------------------------------------------------------------
# T12: 恢复后再次停止，Trace 开关切换，检查点有并发更新 -> 保留其他字段，执行结果一致
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("telemetry_enabled", [False, True])
async def test_t12_resume_stop_trace_toggle_and_concurrent_checkpoint(
    tmp_path: Path, telemetry_enabled: bool
) -> None:
    sub = tmp_path / f"trace_{telemetry_enabled}"
    cfg = _non_mock_config(sub, telemetry_enabled=telemetry_enabled)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    durable_snap = build_durable_checkpoint_snapshot(
        next_step=3,
        working_messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "继续完成分析"},
        ],
        usages=[LLMUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70, estimated_cost_cny=0.40)],
    )

    # Inject a concurrent checkpoint update during execution
    orig_update = backend.update_background_task
    injected = {"done": False}

    async def _wrapped_update(task_id: str, **kwargs: Any) -> Any:
        res = await orig_update(task_id, **kwargs)
        if not injected["done"] and kwargs.get("status") == "running":
            injected["done"] = True
            cur = await backend.get_background_task(task_id)
            cp = dict((cur.checkpoint if cur else {}) or {})
            cp["concurrent_marker"] = "preserved_v1"
            await orig_update(task_id, checkpoint=cp)
        return res

    backend.update_background_task = _wrapped_update  # type: ignore[method-assign]

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=lambda msgs, n: LLMCompletionResult(content="不应调用"),
    )
    res = await _run_real_worker(
        tmp_path=sub,
        cfg=cfg,
        router=router,
        goal_prompt="恢复后继续调研两款产品",
        title=f"T12-trace-{telemetry_enabled}",
        mandate={"max_cost_cny": 0.30},  # restored usage 0.40 >= 0.30 -> stops with budget_exceeded
        checkpoint={"durable_state": durable_snap, "custom_plugin_flag": True},
        backend_override=backend,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        wo = task.checkpoint["worker_outcome"]
        assert wo["stop_reason"] == "budget_exceeded"
        assert wo["verification"] == "unverified"
        assert task.checkpoint.get("concurrent_marker") == "preserved_v1"
        assert task.checkpoint.get("custom_plugin_flag") is True
    finally:
        await res["runner"].shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# T13: 关闭 Critic、预算不足、9 项条件只验证前 8 项 -> 不伪称全量验收，硬条件无遗漏
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t13_critic_disabled_budget_and_nine_criteria_decision_fastpass(
    tmp_path: Path,
) -> None:
    # 13a: Critic explicitly disabled on semantic task -> never calls Critic, marks unverified
    cfg_off = _non_mock_config(tmp_path / "t13a", critic_enabled=False)
    router_off = _ScriptedWorkerRouter(
        cfg_off,
        exec_handler=lambda msgs, n: LLMCompletionResult(
            content="对比分析完成。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        ),
    )
    res_off = await _run_real_worker(
        tmp_path=tmp_path / "t13a",
        cfg=cfg_off,
        router=router_off,
        goal_prompt="对比产品A和产品B",
        title="T13a 关闭Critic",
    )
    try:
        task_off = res_off["task"]
        assert task_off is not None
        assert router_off.critic_calls == 0  # MUST NOT secretly call Critic
        assert task_off.checkpoint["verification"]["status"] == "unverified"
        assert task_off.checkpoint["worker_outcome"]["verification"] == "unverified"
        assert task_off.status == "failed"
    finally:
        await res_off["runner"].shutdown()
        await res_off["backend"].close()

    # 13b: Critic skipped due to insufficient budget -> marks unverified, does not pass
    cfg_b = _non_mock_config(tmp_path / "t13b", critic_enabled=True)
    router_b = _ScriptedWorkerRouter(
        cfg_b,
        exec_handler=lambda msgs, n: LLMCompletionResult(
            content="对比分析完成。",
            usage=LLMUsage(
                prompt_tokens=20,
                completion_tokens=10,
                total_tokens=30,
                estimated_cost_cny=0.50,  # exhausts budget before Critic!
            ),
        ),
    )
    res_b = await _run_real_worker(
        tmp_path=tmp_path / "t13b",
        cfg=cfg_b,
        router=router_b,
        goal_prompt="对比产品A和产品B",
        title="T13b Critic预算不足",
        mandate={"max_cost_cny": 0.50},
    )
    try:
        task_b = res_b["task"]
        assert task_b is not None
        assert router_b.critic_calls == 0
        assert task_b.checkpoint["worker_outcome"]["verification"] == "unverified"
        assert task_b.status == "failed"
    finally:
        await res_b["runner"].shutdown()
        await res_b["backend"].close()

    # 13c: 9 acceptance criteria where Decision router only answers first 8 -> MUST NOT fast-pass!
    cfg_9 = _non_mock_config(tmp_path / "t13c", critic_enabled=True)

    class _Partial8DecisionRouter:
        available = True

        async def decide(self, *, state, questions, timeout_sec):
            # Intentionally only answer c0..c7 (missing c8!)
            answers = {
                f"c{i}": SimpleNamespace(noul=0.99, score=None)
                for i in range(8)
            }
            answers["overall"] = SimpleNamespace(noul=None, score=5.0)
            return answers, LLMUsage(prompt_tokens=5, completion_tokens=5, total_tokens=10), "real_decision"

    critic_called = {"count": 0}

    def _critic_9(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        critic_called["count"] += 1
        return LLMCompletionResult(
            content=json.dumps(
                {
                    "passed": False,
                    "issues": ["第 9 项验收条件未满足"],
                    "rework_hint": "补齐第 9 项",
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    router_9 = _ScriptedWorkerRouter(
        cfg_9,
        exec_handler=lambda msgs, n: LLMCompletionResult(content="unused"),
        critic_handler=_critic_9,
    )
    verdict = await verify_semantic(
        goal_prompt="满足全部 9 项条件",
        acceptance_criteria=[f"条件{i}" for i in range(1, 10)],
        summary="已完成前 8 项",
        artifact_paths=[],
        router=router_9,
        profile_name=None,
        decision_router=_Partial8DecisionRouter(),
    )
    assert critic_called["count"] == 1  # did NOT fast-pass on 8/9!
    assert verdict.passed is False
    assert verdict.status == "rejected"
    assert any("第 9 项" in i for i in verdict.issues)


# ---------------------------------------------------------------------------
# T14: 终态落库失败与成功后历史异常分别注入 -> 不提前成功学习，不重复写外部目标
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t14_terminal_commit_failure_and_post_commit_history_failure(
    tmp_path: Path,
) -> None:
    # 14a: Terminal commit fails -> NO premature success learning/feedback/notice, NO duplicate write
    cfg_a = _non_mock_config(tmp_path / "t14a")
    backend_a = create_memory_backend(cfg_a.memory)
    await backend_a.initialize()
    orig_update = backend_a.update_background_task
    commit_fail_injected = {"done": False}

    async def _fail_terminal_commit(task_id: str, **kwargs: Any) -> Any:
        if kwargs.get("status") == "completed" and not commit_fail_injected["done"]:
            commit_fail_injected["done"] = True
            raise RuntimeError("sqlite disk I/O error on terminal commit")
        return await orig_update(task_id, **kwargs)

    backend_a.update_background_task = _fail_terminal_commit  # type: ignore[method-assign]

    skill_a = _TrackingSkillManager()
    wiki_a = _TrackingWikiOrganizer()
    writer_a = _FakeWriteTool()
    out_a = tmp_path / "t14a" / "out.json"

    def _exec_a(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_a",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_a), "content": '{"v":1}'}
                        ),
                    )
                ],
            )
        return LLMCompletionResult(content=f"已输出 `{out_a}`")

    router_a = _ScriptedWorkerRouter(cfg_a, exec_handler=_exec_a)
    res_a = await _run_real_worker(
        tmp_path=tmp_path / "t14a",
        cfg=cfg_a,
        router=router_a,
        tools=[writer_a],
        goal_prompt=f"输出 JSON 到 `{out_a}`",
        title="T14a 终态落库失败",
        skill_manager=skill_a,
        wiki_organizer=wiki_a,
        backend_override=backend_a,
    )
    try:
        task_a = res_a["task"]
        assert task_a is not None
        assert task_a.status == "failed"
        assert writer_a.write_count == 1  # external target NOT written twice!
        assert len(skill_a.learn_calls) == 0  # NO premature success learning!
        assert all(not ok for _, ok in skill_a.feedback_calls)  # NO positive feedback!
        assert len(wiki_a.enqueued) == 0
        assert len(res_a["notices"]) == 0
    finally:
        await res_a["runner"].shutdown()
        await backend_a.close()

    # 14b: Post-commit work_history failure -> committed completed status MUST NOT flip to failed
    cfg_b = _non_mock_config(tmp_path / "t14b")
    backend_b = create_memory_backend(cfg_b.memory)
    await backend_b.initialize()

    async def _fail_history(rec: Any) -> None:
        raise RuntimeError("work_history table locked")

    backend_b.add_work_history = _fail_history  # type: ignore[method-assign]

    skill_b = _TrackingSkillManager()
    writer_b = _FakeWriteTool()
    out_b = tmp_path / "t14b" / "out.json"

    def _exec_b(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_b",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_b), "content": '{"v":2}'}
                        ),
                    )
                ],
            )
        return LLMCompletionResult(content=f"已输出 `{out_b}`")

    router_b = _ScriptedWorkerRouter(cfg_b, exec_handler=_exec_b)
    res_b = await _run_real_worker(
        tmp_path=tmp_path / "t14b",
        cfg=cfg_b,
        router=router_b,
        tools=[writer_b],
        goal_prompt=f"输出 JSON 到 `{out_b}`",
        title="T14b 成功后历史异常",
        skill_manager=skill_b,
        backend_override=backend_b,
    )
    try:
        task_b = res_b["task"]
        assert task_b is not None
        assert task_b.status == "completed"
        assert task_b.progress_pct == 100
        assert writer_b.write_count == 1
        assert skill_b.feedback_calls == [("skill_test_1", True)]
        assert len(skill_b.learn_calls) == 1
    finally:
        await res_b["runner"].shutdown()
        await backend_b.close()


# ---------------------------------------------------------------------------
# R1-P0-1: 内容明显错误（20+30 写成 42）不得走快速路径放行；正确内容可验收通过
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("written_value,expect_pass", [(42, False), (50, True)])
async def test_r1_p0_1_computed_file_content_requires_semantic_critic(
    tmp_path: Path, written_value: int, expect_pass: bool
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "calc.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_calc",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {
                                "path": str(out_file),
                                "content": json.dumps(
                                    {"ok": True, "count": written_value}
                                ),
                            }
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(
            content=f"已写入计算结果到 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    def _critic(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if '"count": 50' in joined or '"count":50' in joined:
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": [], "rework_hint": ""}),
                usage=LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20),
            )
        return LLMCompletionResult(
            content=json.dumps(
                {"passed": False, "issues": ["count 应为 50"], "rework_hint": "修正 count 为 50"},
                ensure_ascii=False,
            ),
            usage=LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20),
        )

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec, critic_handler=_critic)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f"请将 20 加 30 的结果写到 count 字段，保存到 `{out_file}`",
        title=f"R1-P0-1-{written_value}",
        mandate={"max_reworks": 0},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert router.critic_calls == 1
        assert str(written_value) in router.critic_prompts[0]
        if expect_pass:
            assert task.status == "completed"
            assert task.progress_pct == 100
            assert len(skill_mgr.learn_calls) == 1
        else:
            assert task.status == "failed"
            assert task.progress_pct < 100
            assert task.checkpoint["worker_outcome"]["verification"] == "rejected"
            assert len(skill_mgr.learn_calls) == 0
            assert len(res["notices"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R1-P0-2: 终态落库返回 None（未确认）时不得触发成功学习、正向反馈、Wiki 归档或 Ticket 成功
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r1_p0_2_missing_commit_ack_blocks_all_success_side_effects(
    tmp_path: Path,
) -> None:
    cfg = _non_mock_config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    orig_update = backend.update_background_task
    swallowed = {"done": False}

    async def _return_none_on_complete(task_id: str, **kwargs: Any) -> Any:
        if kwargs.get("status") == "completed" and not swallowed["done"]:
            swallowed["done"] = True
            return None
        return await orig_update(task_id, **kwargs)

    backend.update_background_task = _return_none_on_complete  # type: ignore[method-assign]

    skill_mgr = _TrackingSkillManager()
    wiki_org = _TrackingWikiOrganizer()
    writer = _FakeWriteTool()
    out_file = tmp_path / "out.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_ack",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": '{"v":1}'}
                        ),
                    )
                ],
            )
        return LLMCompletionResult(content=f"已输出 `{out_file}`")

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f"输出 JSON 到 `{out_file}`",
        title="R1-P0-2 未确认落库",
        skill_manager=skill_mgr,
        wiki_organizer=wiki_org,
        backend_override=backend,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status in ("running", "verifying")
        assert writer.write_count == 1
        assert len(skill_mgr.learn_calls) == 0
        assert len(skill_mgr.feedback_calls) == 0
        assert len(wiki_org.enqueued) == 0
        assert len(res["notices"]) == 0
        assert all(h.status != "completed" for h in res["histories"])
    finally:
        await res["runner"].shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R1-P1-1: 超时前已生成合法成果可从 result_files 直接打开核对，且未授权路径不入成果
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r1_p1_1_timeout_preserves_authorized_deliverable_and_filters_unauthorized(
    tmp_path: Path,
) -> None:
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    out_file = allowed_dir / "metrics.json"
    outside_file = outside_dir / "leak.json"

    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_ok",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {
                                "path": str(out_file),
                                "content": json.dumps({"ok": True, "count": 50}),
                            }
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        # Create an outside file manually to ensure unauthorized paths never enter result_files
        outside_file.write_text('{"leak": true}', encoding="utf-8")
        raise asyncio.TimeoutError()

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f"请将 20 加 30 的结果写到 count 字段，保存到 `{out_file}`",
        title="R1-P1-1 超时保留成果",
        mandate={"writable_paths": [str(allowed_dir)]},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        assert task.checkpoint["worker_outcome"]["kind"] == "partial"
        assert task.checkpoint["worker_outcome"]["stop_reason"] == "timeout"
        assert task.result_files
        json_results = [p for p in task.result_files if p.endswith("metrics.json")]
        assert json_results, f"expected metrics.json in {task.result_files}"
        loaded = json.loads(Path(json_results[0]).read_text(encoding="utf-8"))
        assert loaded["count"] == 50
        assert not any("leak.json" in p for p in task.result_files)
        assert "metrics.json" in (task.result_summary or "")
        assert len(skill_mgr.learn_calls) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R1-P1-2: 报告生成后、终态提交前晚到取消 -> 摘要、报告、历史与 Ticket 全部同步为取消
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r1_p1_2_late_cancel_at_report_syncs_summary_report_history_and_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import brain.worker_runner as mod

    cancel_ev = asyncio.Event()
    orig_write = mod.write_report_artifact

    def _late_cancel(*args: Any, **kwargs: Any) -> str:
        path = orig_write(*args, **kwargs)
        cancel_ev.set()
        return path

    monkeypatch.setattr(mod, "write_report_artifact", _late_cancel)
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "metrics.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_lc",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {
                                "path": str(out_file),
                                "content": json.dumps({"ok": True, "count": 42}),
                            }
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(
            content=f"已生成指标文件 `{out_file}`。",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    registry = ToolRegistry([writer])
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        registry,
        artifact_dir=tmp_path / "artifacts",
        skill_manager=skill_mgr,
    )
    record = BackgroundTaskRecord(
        task_id="task_r1_p1_2_ticket",
        title="R1-P1-2 晚到取消",
        goal_prompt=f'请将 JSON `{{"ok": true, "count": 42}}` 原样保存到 `{out_file}`',
        source_session_id="sess_t",
        status="queued",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path)],
            "max_steps": 8,
            "max_reworks": 1,
            "max_wall_seconds": 300,
            "max_cost_cny": 10.0,
        },
        checkpoint={"injected_skill_ids": ["skill_test_1"]},
    )
    await backend.add_background_task(record)
    from brain.tickets.models import TicketMandate

    runner.ticket_store.create_ticket(
        ticket_id=record.task_id,
        title=record.title,
        mandate=TicketMandate(goal=record.goal_prompt),
        origin_session_id=record.source_session_id,
        is_git_backed=False,
    )
    try:
        await runner._run_task(record, cancel_ev)
        task = await backend.get_background_task(record.task_id)
        ticket = runner.ticket_store.get_ticket(record.task_id)
        histories = [
            h
            for h in await backend.list_work_history(limit=20)
            if h.turn_id == record.task_id
        ]
        assert task is not None
        assert task.status == "cancelled"
        assert task.progress_pct < 100
        assert task.checkpoint["worker_outcome"]["kind"] == "cancelled"
        assert "取消" in (task.result_summary or "")
        assert "metrics.json" in (task.result_summary or "")
        assert task.artifact_path
        report_text = Path(task.artifact_path).read_text(encoding="utf-8")
        assert "取消" in report_text
        assert ticket is not None and ticket.status == "cancelled"
        assert histories and histories[0].status == "cancelled"
        assert len(skill_mgr.learn_calls) == 0
        assert len(skill_mgr.feedback_calls) == 0
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R2: 无关键词正则的基于证据验收（自然中文/英文/同义改写/隐含计算/未见领域）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_id,goal_tpl,wrong_payload",
    [
        (
            "cn_paraphrase_implicit_math",
            "把周一二十件、周二三十件的销量合计写入 count，保存到 `{path}`",
            {"count": 42},
        ),
        (
            "en_spelled_math",
            "Put the sum of twenty and thirty into `{path}`",
            {"count": 42},
        ),
        (
            "unseen_domain_cryo",
            "Record the boiling point of liquid nitrogen in Kelvin to `{path}`",
            {"kelvin": 100},
        ),
    ],
)
async def test_r2_multilingual_paraphrase_and_unseen_domain_enter_semantic_critic(
    tmp_path: Path,
    case_id: str,
    goal_tpl: str,
    wrong_payload: Dict[str, Any],
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "output.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"w_{case_id}",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {
                                "path": str(out_file),
                                "content": json.dumps(wrong_payload),
                            }
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(
            content=f"Done writing `{out_file}`.",
            usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps(
                {"passed": False, "issues": ["数值与目标不符"], "rework_hint": "修正数值"},
                ensure_ascii=False,
            ),
            usage=LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=goal_tpl.format(path=out_file),
        title=f"R2-{case_id}",
        mandate={"max_reworks": 0},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert router.critic_calls == 1
        assert task.status == "failed"
        assert task.checkpoint["worker_outcome"]["verification"] == "rejected"
        assert len(skill_mgr.learn_calls) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R2: 文件名含语义关键词但属精确字面 JSON 保存 -> 零额外 Critic 调用快速通过
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r2_filename_with_semantic_keywords_still_fast_passes_exact_literal(
    tmp_path: Path,
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "compare_statistics_report.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_fn",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {
                                "path": str(out_file),
                                "content": json.dumps({"enabled": True, "nested": [1, True]}),
                            }
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25),
            )
        return LLMCompletionResult(content=f"Saved `{out_file}`.")

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f'Save `{{"enabled": true, "nested": [1, true]}}` to `{out_file}`',
        title="R2 文件名含关键词快速通过",
        checkpoint={
            "verification_contract": {
                "mode": "verbatim_json",
                "coverage": "full",
                "targets": [
                    {
                        "path": str(out_file),
                        "expected_json": {"enabled": True, "nested": [1, True]},
                    }
                ],
            }
        },
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "completed"
        assert task.progress_pct == 100
        assert router.critic_calls == 0
        assert len(skill_mgr.learn_calls) == 1
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R2: 字面 JSON 类型/值不匹配硬校验 -> Critic 误放行也不可推翻，返工修正后可通过
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_payload",
    [{"enabled": 1}, {"enabled": False}, {"enabled": "true"}],
)
async def test_r2_literal_json_type_and_value_hard_check_cannot_be_overturned_by_critic(
    tmp_path: Path, bad_payload: Dict[str, Any]
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "flags.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_bad",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": json.dumps(bad_payload)}
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=15, completion_tokens=10, total_tokens=25),
            )
        return LLMCompletionResult(content=f"已写入 `{out_file}`。")

    # Critic mistakenly says passed=True, but deterministic hard check MUST reject!
    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": True, "issues": [], "rework_hint": ""}),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f'请原样保存 `{{"enabled": true}}` 到 `{out_file}`',
        title="R2 字面JSON硬校验",
        mandate={"max_reworks": 0},
        checkpoint={
            "verification_contract": {
                "mode": "verbatim_json",
                "targets": [{"path": str(out_file), "expected_json": {"enabled": True}}],
            }
        },
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        assert task.checkpoint["worker_outcome"]["verification"] == "rejected"
        assert len(skill_mgr.learn_calls) == 0
        assert len(res["notices"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()



# ---------------------------------------------------------------------------
# R2: 终态冲突（库返回 cancelled 行）与已落库缺回执正例
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r2_terminal_conflict_reconciles_history_and_commit_then_none_succeeds_once(
    tmp_path: Path,
) -> None:
    # 1) Conflict: DB returns cancelled row when completed is requested
    cfg_c = _non_mock_config(tmp_path / "conflict")
    backend_c = create_memory_backend(cfg_c.memory)
    await backend_c.initialize()
    orig_update_c = backend_c.update_background_task

    async def _return_cancelled_conflict(task_id: str, **kwargs: Any) -> Any:
        if kwargs.get("status") == "completed":
            return await orig_update_c(
                task_id,
                status="cancelled",
                progress_pct=50,
                current_step="任务已取消",
                finished_at=time.time(),
            )
        return await orig_update_c(task_id, **kwargs)

    backend_c.update_background_task = _return_cancelled_conflict  # type: ignore[method-assign]
    skill_c = _TrackingSkillManager()
    writer_c = _FakeWriteTool()
    out_c = tmp_path / "conflict" / "out.json"

    def _exec_c(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_c",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_c), "content": '{"enabled": true}'}
                        ),
                    )
                ],
            )
        return LLMCompletionResult(content=f"已输出 `{out_c}`")

    router_c = _ScriptedWorkerRouter(cfg_c, exec_handler=_exec_c)
    res_c = await _run_real_worker(
        tmp_path=tmp_path / "conflict",
        cfg=cfg_c,
        router=router_c,
        tools=[writer_c],
        goal_prompt=f'请原样保存 `{{"enabled": true}}` 到 `{out_c}`',
        title="R2 终态冲突",
        skill_manager=skill_c,
        backend_override=backend_c,
    )
    try:
        task_c = res_c["task"]
        assert task_c is not None
        assert task_c.status == "cancelled"
        assert res_c["histories"] and res_c["histories"][0].status == "cancelled"
        assert len(skill_c.learn_calls) == 0
        assert len(skill_c.feedback_calls) == 0
        assert len(res_c["notices"]) == 0
    finally:
        await res_c["runner"].shutdown()
        await backend_c.close()

    # 2) Positive control: DB write actually commits completed, but update returns None -> read-back confirms, learns once
    cfg_ok = _non_mock_config(tmp_path / "commit_none")
    backend_ok = create_memory_backend(cfg_ok.memory)
    await backend_ok.initialize()
    orig_update_ok = backend_ok.update_background_task

    async def _commit_but_return_none(task_id: str, **kwargs: Any) -> Any:
        rec = await orig_update_ok(task_id, **kwargs)
        if kwargs.get("status") == "completed":
            return None
        return rec

    backend_ok.update_background_task = _commit_but_return_none  # type: ignore[method-assign]
    skill_ok = _TrackingSkillManager()
    writer_ok = _FakeWriteTool()
    out_ok = tmp_path / "commit_none" / "out.json"

    def _exec_ok(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_ok",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_ok), "content": '{"enabled": true}'}
                        ),
                    )
                ],
            )
        return LLMCompletionResult(content=f"已输出 `{out_ok}`")

    router_ok = _ScriptedWorkerRouter(cfg_ok, exec_handler=_exec_ok)
    res_ok = await _run_real_worker(
        tmp_path=tmp_path / "commit_none",
        cfg=cfg_ok,
        router=router_ok,
        tools=[writer_ok],
        goal_prompt=f'请原样保存 `{{"enabled": true}}` 到 `{out_ok}`',
        title="R2 落库缺回执正例",
        skill_manager=skill_ok,
        backend_override=backend_ok,
    )
    try:
        task_ok = res_ok["task"]
        assert task_ok is not None
        assert task_ok.status == "completed"
        assert res_ok["histories"] and res_ok["histories"][0].status == "completed"
        assert skill_ok.feedback_calls == [("skill_test_1", True)]
        assert len(skill_ok.learn_calls) == 1
        assert len(res_ok["notices"]) == 1
    finally:
        await res_ok["runner"].shutdown()
        await backend_ok.close()


# ---------------------------------------------------------------------------
# R3: DecisionRouter 区分 JSON 用途（原样保存长短句 / 转换输入 / 决策不可用）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_id,role,written,critic_passes,expect_completed,expect_critic_calls",
    [
        # DecisionRouter says verbatim_target + exact match -> 0 Critic calls, completed!
        ("verbatim_long_exact", "verbatim_target", {"enabled": True}, False, True, 0),
        # DecisionRouter says verbatim_target + mismatch -> hard reject even if Critic says passed=True!
        ("verbatim_long_mismatch", "verbatim_target", {"enabled": False}, True, False, 0),
        # DecisionRouter says transform_target + correct transform -> passes via Critic!
        ("short_transform_correct", "transform_target", {"enabled": False}, True, True, 1),
        # DecisionRouter says input + lazy copy -> rejected by Critic!
        ("short_input_lazy_copy", "input", {"enabled": True}, False, False, 1),
    ],
)
async def test_r3_decision_router_json_role_contract_without_heuristics(
    tmp_path: Path,
    case_id: str,
    role: str,
    written: Dict[str, Any],
    critic_passes: bool,
    expect_completed: bool,
    expect_critic_calls: int,
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "metrics.json"

    class _RoleDecisionRouter:
        available = True

        def __init__(self) -> None:
            self.calls = 0

        async def decide(self, *, state, questions, timeout_sec):
            self.calls += 1
            if "json_role" in questions:
                return (
                    {
                        "json_role": SimpleNamespace(choice=role, value=role),
                        "deterministic_coverage": SimpleNamespace(
                            choice="full" if role == "verbatim_target" else "unknown",
                            value="full" if role == "verbatim_target" else "unknown",
                        ),
                    },
                    LLMUsage(prompt_tokens=8, completion_tokens=4, total_tokens=12),
                    "real_decision",
                )
            # For semantic pre-screen, return fast_utility so generative Critic runs
            return {}, LLMUsage(), "fast_utility"

    dec_router = _RoleDecisionRouter()

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"w_{case_id}",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": json.dumps(written)}
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(content=f"已写入 `{out_file}`。")

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps(
                {
                    "passed": critic_passes,
                    "issues": [] if critic_passes else ["内容不符"],
                    "rework_hint": "",
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20),
        ),
    )
    goal = (
        f'请遵守以下要求并务必确认写入文件时不会改变我所提供的任何键名、数据类型、层级和对应的值，原样保存 JSON {{"enabled": true}} 到 `{out_file}`'
        if "long" in case_id
        else f'输入 {{"enabled": true}}，将 enabled 取反，结果保存到 `{out_file}`'
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=goal,
        title=f"R3-{case_id}",
        mandate={"max_reworks": 0},
        decision_router=dec_router,
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert dec_router.calls >= 1
        assert (task.status == "completed") is expect_completed
        assert router.critic_calls == expect_critic_calls
        assert len(skill_mgr.learn_calls) == (1 if expect_completed else 0)
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R3: 有无 WorkerSpec 对照（同一输入、同一错误输出均不得免验）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("with_spec", [False, True])
async def test_r3_worker_spec_never_exempts_semantic_verification(
    tmp_path: Path, with_spec: bool
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=lambda msgs, n: LLMCompletionResult(content="共卖出 42 件。"),
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": False, "issues": ["应为 50 件"]})
        ),
    )
    cp: Dict[str, Any] = {}
    if with_spec:
        cp = {
            "worker_slug": "qa",
            "worker_spec": {
                "identity": {"slug": "qa", "name": "QA"},
                "mandate": {"allowed_paths": [str(tmp_path)]},
                "tools": {"allowed_packs": ["doc_office"]},
            },
        }
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="周一卖了二十件，周二卖了三十件。这两天一共卖了多少件？",
        title=f"R3-spec-{with_spec}",
        mandate={"max_reworks": 0},
        checkpoint=cp,
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert router.critic_calls == 1
        assert task.status == "failed"
        assert len(skill_mgr.learn_calls) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R3: 终态冲突后同步磁盘 report.md，保留真实成果，不覆盖权威 DB 终态
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r3_conflict_syncs_disk_report_and_preserves_deliverable(
    tmp_path: Path,
) -> None:
    cfg = _non_mock_config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    orig_update = backend.update_background_task
    conflict_injected = {"done": False}

    async def _conflict_to_cancelled(task_id: str, **kwargs: Any) -> Any:
        if kwargs.get("status") == "completed" and not conflict_injected["done"]:
            conflict_injected["done"] = True
            return await orig_update(
                task_id, status="cancelled", finished_at=time.time()
            )
        return await orig_update(task_id, **kwargs)

    backend.update_background_task = _conflict_to_cancelled  # type: ignore[method-assign]
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "out.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_conf",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": '{"v": 1}'}
                        ),
                    )
                ],
            )
        return LLMCompletionResult(content=f"已输出 `{out_file}`")

    router = _ScriptedWorkerRouter(cfg, exec_handler=_exec)
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f"输出 JSON 到 `{out_file}`",
        title="R3 冲突报告同步",
        skill_manager=skill_mgr,
        backend_override=backend,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "cancelled"
        assert writer.write_count == 1
        assert out_file.is_file()
        reports = list(tmp_path.rglob("report.md"))
        assert reports and all("取消" in r.read_text(encoding="utf-8") for r in reports)
        assert all(h.status != "completed" for h in res["histories"])
        assert len(skill_mgr.learn_calls) == 0
        assert len(skill_mgr.feedback_calls) == 0
    finally:
        await res["runner"].shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# R4-P0-1: 穿透真实 DecisionRouter 序列化与 httpx.MockTransport，验证 options/criteria 与预算门禁
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r4_p0_1_real_decision_router_wire_criteria_and_budget_guard(
    tmp_path: Path,
) -> None:
    import httpx
    from brain.config_models import ProviderConfig
    from brain.decision_router import DecisionRouter
    from brain.worker import WorkerMandate
    from brain.worker_stages.verify import resolve_verification_contract

    seen_payloads: List[Dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "answers": {
                    "json_role": {"choice": "verbatim_target", "confidence": 0.98},
                    "deterministic_coverage": {"choice": "full", "confidence": 0.97},
                }
            },
        )

    cfg = AppConfig(
        default_profile="main",
        profiles={
            "main": ProfileConfig(
                name="main",
                label="Main",
                provider="openai_compatible",
                model="main-model",
                base_url="https://example.invalid/v1",
            )
        },
        providers={
            "gemini": ProviderConfig(
                name="gemini",
                label="Gemini",
                protocol="openai_compatible",
                base_url="https://generativelanguage.googleapis.com",
                api_key="decision-key",
                auth_required=False,
                models=["gemini-decision-2"],
            )
        },
        has_explicit_routing=True,
    )
    cfg.model_routing.decision = SlotRouteConfig("gemini", "gemini-decision-2")
    dr = DecisionRouter(
        cfg, LLMRouter(cfg), transport=httpx.MockTransport(_handler)
    )

    async def _noop_usage(*args: Any, **kwargs: Any) -> None:
        return None

    out_file = tmp_path / "demo.json"
    try:
        # 1) Normal budget: sends BOTH json_role (5 options) and deterministic_coverage (3 options) in ONE request
        contract = await resolve_verification_contract(
            goal_prompt=f'原样写入 {{"enabled": true}} 到 `{out_file}`',
            checkpoint={},
            mandate=WorkerMandate(writable_paths=[str(tmp_path)], max_cost_cny=1.0),
            artifact_paths=[str(out_file)],
            decision_router=dr,
            is_mock=False,
            usages=[],
            record=SimpleNamespace(task_id="t_wire", source_session_id="s_wire"),
            record_bg_usage=_noop_usage,
        )
        assert len(seen_payloads) == 1
        q_map = seen_payloads[0]["questions"]
        assert set(q_map["json_role"]["criteria"].keys()) == {
            "verbatim_target",
            "input",
            "example",
            "transform_target",
            "uncertain",
        }
        assert set(q_map["deterministic_coverage"]["criteria"].keys()) == {
            "full",
            "partial",
            "unknown",
        }
        assert contract["mode"] == "verbatim_json"
        assert contract["coverage"] == "full"

        # 2) Exhausted budget: DecisionRouter MUST NOT be called at all
        contract_budget = await resolve_verification_contract(
            goal_prompt=f'原样写入 {{"enabled": true}} 到 `{out_file}`',
            checkpoint={},
            mandate=WorkerMandate(writable_paths=[str(tmp_path)], max_cost_cny=0.10),
            artifact_paths=[str(out_file)],
            decision_router=dr,
            is_mock=False,
            usages=[LLMUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150, estimated_cost_cny=0.20)],
            record=SimpleNamespace(task_id="t_budget", source_session_id="s_budget"),
            record_bg_usage=_noop_usage,
        )
        assert len(seen_payloads) == 1  # no new HTTP call!
        assert contract_budget["source"] == "budget_skipped"
        assert contract_budget["coverage"] == "unknown"
    finally:
        await dr.aclose()


# ---------------------------------------------------------------------------
# R4-P0-2: 目标覆盖度区分 full / partial / unknown（部分覆盖时保留硬校验并继续 Critic 验剩余要求）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "coverage,expect_completed,expect_critic_calls",
    [
        ("full", True, 0),
        ("partial", False, 1),
        ("unknown", False, 1),
        (None, False, 1),  # missing coverage must NEVER default to full!
    ],
)
async def test_r4_p0_2_deterministic_coverage_gates_fast_pass(
    tmp_path: Path,
    coverage: Optional[str],
    expect_completed: bool,
    expect_critic_calls: int,
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "metrics.json"

    class _CovDecisionRouter:
        available = True

        async def decide(self, *, state, questions, timeout_sec):
            if "json_role" in questions:
                ans: Dict[str, Any] = {
                    "json_role": SimpleNamespace(choice="verbatim_target")
                }
                if coverage is not None:
                    ans["deterministic_coverage"] = SimpleNamespace(choice=coverage)
                return ans, LLMUsage(prompt_tokens=8, completion_tokens=4, total_tokens=12), "real_decision"
            return {}, LLMUsage(), "fast_utility"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_cov",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": json.dumps({"enabled": True})}
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(content=f"已写入 `{out_file}`。")

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": False, "issues": ["未解释开启此开关的风险"]}),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`，并在最终回复中解释开启此开关的风险。',
        title=f"R4-P0-2-{coverage}",
        mandate={"max_reworks": 0},
        decision_router=_CovDecisionRouter(),
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert (task.status == "completed") is expect_completed
        assert router.critic_calls == expect_critic_calls
        assert len(skill_mgr.learn_calls) == (1 if expect_completed else 0)
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R4-P0-3: 契约路径绑定校验（陈旧旧文件、同名不同目录、越权路径、跨任务契约、多目标遗漏）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case_id",
    [
        "stale_old_file",
        "same_name_wrong_dir",
        "unauthorized_path",
        "cross_task_id",
        "multi_target_omission",
    ],
)
async def test_r4_p0_3_contract_binding_rejects_stale_wrong_dir_unauth_and_omitted_targets(
    tmp_path: Path, case_id: str
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    sub_dir = allowed / "sub"
    sub_dir.mkdir()

    out_file = allowed / "metrics.json"
    second_file = allowed / "second.json"
    old_file = allowed / "old.json"
    old_file.write_text(json.dumps({"enabled": True}), encoding="utf-8")
    same_name_other = sub_dir / "metrics.json"
    same_name_other.write_text(json.dumps({"enabled": True}), encoding="utf-8")
    unauth_file = other_dir / "metrics.json"
    unauth_file.write_text(json.dumps({"enabled": True}), encoding="utf-8")

    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()

    if case_id == "stale_old_file":
        contract = {
            "mode": "verbatim_json",
            "targets": [{"path": str(old_file), "expected_json": {"enabled": True}}],
        }
        goal = f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`'
        written_content = {"enabled": False}
    elif case_id == "same_name_wrong_dir":
        contract = {
            "mode": "verbatim_json",
            "targets": [{"path": str(same_name_other), "expected_json": {"enabled": True}}],
        }
        goal = f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`'
        written_content = {"enabled": False}
    elif case_id == "unauthorized_path":
        contract = {
            "mode": "verbatim_json",
            "targets": [{"path": str(unauth_file), "expected_json": {"enabled": True}}],
        }
        goal = f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`'
        written_content = {"enabled": False}
    elif case_id == "cross_task_id":
        contract = {
            "mode": "verbatim_json",
            "task_id": "task_other_stale_999",
            "targets": [{"path": str(out_file), "expected_json": {"enabled": True}}],
        }
        goal = f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`'
        written_content = {"enabled": True}
    else:  # multi_target_omission
        contract = {
            "mode": "verbatim_json",
            "targets": [{"path": str(out_file), "expected_json": {"enabled": True}}],
        }
        goal = f'原样保存 JSON {{"enabled": true}} 到 `{out_file}` 和 `{second_file}`'
        written_content = {"enabled": True}

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"w_{case_id}",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": json.dumps(written_content)}
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(content=f"已输出 `{out_file}`。")

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": True, "issues": []}),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=goal,
        title=f"R4-P0-3-{case_id}",
        mandate={"writable_paths": [str(allowed)], "max_reworks": 0},
        checkpoint={"verification_contract": contract},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.progress_pct < 100
        assert len(skill_mgr.learn_calls) == 0
        assert len(res["notices"]) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R5-P0-1: 预设 verification_contract 缺少/非法 coverage 默认 unknown，不得跳过 Critic
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("cov_value", [None, "", "invalid_cov", "partial", "unknown"])
async def test_r5_p0_1_prestructured_contract_missing_or_non_full_coverage_requires_critic(
    tmp_path: Path, cov_value: Optional[str]
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "metrics.json"

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_cp",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": json.dumps({"enabled": True})}
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(content=f"已写入 `{out_file}`。")

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": False, "issues": ["未解释开启开关的风险"]}),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    )
    contract: Dict[str, Any] = {
        "mode": "verbatim_json",
        "targets": [{"path": str(out_file), "expected_json": {"enabled": True}}],
    }
    if cov_value is not None:
        contract["coverage"] = cov_value

    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`，并解释开启开关的风险。',
        title=f"R5-P0-1-{cov_value}",
        mandate={"max_reworks": 0},
        checkpoint={"verification_contract": contract},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert router.critic_calls == 1
        assert task.status == "failed"
        assert len(skill_mgr.learn_calls) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R5-P0-2: 长目标（要求在开头、中间、末尾）完整送达决策与 Critic，不因 2000 字符截断漏检
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("position", ["start", "middle", "end"])
async def test_r5_p0_2_long_goal_preserves_requirements_at_start_middle_and_end(
    tmp_path: Path, position: str
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()
    writer = _FakeWriteTool()
    out_file = tmp_path / "metrics.json"
    filler = "背景说明：" + ("数据归档规范与上下文背景。" * 180)  # > 2200 chars
    extra_req = "【关键附加要求：必须在最终回复中说明开启该开关的回滚方案】"

    if position == "start":
        goal = f'{extra_req}\n{filler}\n原样保存 JSON {{"enabled": true}} 到 `{out_file}`'
    elif position == "middle":
        half = len(filler) // 2
        goal = (
            f'{filler[:half]}\n{extra_req}\n{filler[half:]}\n'
            f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`'
        )
    else:
        goal = f'原样保存 JSON {{"enabled": true}} 到 `{out_file}`\n{filler}\n{extra_req}'

    class _GoalInspectingDecisionRouter:
        available = True

        def __init__(self) -> None:
            self.seen_goals: List[str] = []

        async def decide(self, *, state, questions, timeout_sec):
            received_goal = str(state.get("goal") or "")
            self.seen_goals.append(received_goal)
            if "json_role" in questions:
                # Only sees extra_req if goal was NOT truncated!
                cov = "partial" if extra_req in received_goal else "full"
                return (
                    {
                        "json_role": SimpleNamespace(choice="verbatim_target"),
                        "deterministic_coverage": SimpleNamespace(choice=cov),
                    },
                    LLMUsage(prompt_tokens=20, completion_tokens=5, total_tokens=25),
                    "real_decision",
                )
            return {}, LLMUsage(), "fast_utility"

    dec_router = _GoalInspectingDecisionRouter()

    def _exec(msgs: List[Dict[str, Any]], call_no: int) -> LLMCompletionResult:
        if call_no == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_long",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {"path": str(out_file), "content": json.dumps({"enabled": True})}
                        ),
                    )
                ],
                usage=LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return LLMCompletionResult(content=f"已保存 `{out_file}`。")

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=_exec,
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": False, "issues": ["缺少回滚方案说明"]}),
            usage=LLMUsage(prompt_tokens=15, completion_tokens=5, total_tokens=20),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        tools=[writer],
        goal_prompt=goal,
        title=f"R5-P0-2-{position}",
        mandate={"max_reworks": 0},
        decision_router=dec_router,
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert dec_router.seen_goals and extra_req in dec_router.seen_goals[0]
        assert router.critic_calls == 1
        assert extra_req in router.critic_prompts[0]
        assert task.status == "failed"
        assert len(skill_mgr.learn_calls) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


# ---------------------------------------------------------------------------
# R5-P0-3: 按实际 DecisionRouter 模型核验预算（零预算本地 Critic + 远程 DecisionRouter 不发远程请求）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "critic_local,max_cost,spent,expect_remote_calls,expect_mode",
    [
        (True, 0.0, 0.0, 0, "semantic"),   # local critic + remote decision + 0 budget -> 0 remote calls!
        (False, 0.0, 0.0, 0, "semantic"),  # remote critic + remote decision + 0 budget -> 0 remote calls!
        (False, 1.0, 1.0, 0, "semantic"),  # exhausted budget -> 0 remote calls!
        (False, 1.0, 0.0, 1, "verbatim_json"),  # sufficient budget -> 1 remote call!
    ],
)
async def test_r5_p0_3_decision_router_budget_uses_actual_decision_profile(
    tmp_path: Path,
    critic_local: bool,
    max_cost: float,
    spent: float,
    expect_remote_calls: int,
    expect_mode: str,
) -> None:
    import httpx
    from brain.config_models import ProviderConfig
    from brain.decision_router import DecisionRouter
    from brain.worker import WorkerMandate
    from brain.worker_stages.verify import resolve_verification_contract

    remote_hits: List[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        remote_hits.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "answers": {
                    "json_role": {"choice": "verbatim_target", "confidence": 0.99},
                    "deterministic_coverage": {"choice": "full", "confidence": 0.99},
                }
            },
        )

    critic_base = "http://127.0.0.1:11434/v1" if critic_local else "https://api.deepseek.com/v1"
    cfg = AppConfig(
        default_profile="critic_prof",
        profiles={
            "critic_prof": ProfileConfig(
                name="critic_prof",
                label="Critic",
                provider="ollama" if critic_local else "deepseek",
                provider_id="ollama" if critic_local else "deepseek",
                model="qwen-local" if critic_local else "deepseek-chat",
                base_url=critic_base,
            )
        },
        providers={
            "gemini": ProviderConfig(
                name="gemini",
                label="Gemini",
                protocol="openai_compatible",
                base_url="https://generativelanguage.googleapis.com",
                api_key="decision-key",
                auth_required=False,
                models=["gemini-decision-2"],
            )
        },
        has_explicit_routing=True,
    )
    cfg.model_routing.decision = SlotRouteConfig("gemini", "gemini-decision-2")
    llm_router = LLMRouter(cfg)
    dr = DecisionRouter(cfg, llm_router, transport=httpx.MockTransport(_handler))

    recorded_usages: List[Any] = []

    async def _rec_usage(sess: str, tid: str, us: Any, *, slot: str = "") -> None:
        recorded_usages.append((slot, list(us)))

    out_file = tmp_path / "demo.json"
    prior_usages = (
        [LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=spent)]
        if spent > 0
        else []
    )
    try:
        contract = await resolve_verification_contract(
            goal_prompt=f'原样写入 {{"enabled": true}} 到 `{out_file}`',
            checkpoint={},
            mandate=WorkerMandate(writable_paths=[str(tmp_path)], max_cost_cny=max_cost),
            artifact_paths=[str(out_file)],
            decision_router=dr,
            is_mock=False,
            usages=prior_usages,
            record=SimpleNamespace(task_id="t_bud", source_session_id="s_bud"),
            record_bg_usage=_rec_usage,
            llm_router=llm_router,
            resolve_phase_profile=lambda phase: "critic_prof",
        )
        assert len(remote_hits) == expect_remote_calls
        assert contract["mode"] == expect_mode
        if expect_remote_calls == 1:
            assert any(slot == "decision" for slot, _ in recorded_usages)
        else:
            assert len(recorded_usages) == 0
    finally:
        await dr.aclose()


# ---------------------------------------------------------------------------
# R6-P0 / P1: 验收阶段逐次预算检查与无损用量记账（预筛耗尽、分段耗尽、二段异常/超时）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r6_prescreen_exhausts_budget_stops_critic_and_records_decision_usage(
    tmp_path: Path,
) -> None:
    cfg = _non_mock_config(tmp_path)
    skill_mgr = _TrackingSkillManager()

    class _CostlyPrescreenDecisionRouter:
        available = True

        def __init__(self) -> None:
            self.calls = 0

        async def decide(self, *, state, questions, timeout_sec):
            self.calls += 1
            # Pre-screen does not pass fast-pass (low score) AND exhausts the 1.0 CNY budget
            answers = {
                k: SimpleNamespace(noul=0.4, score=2.0) for k in questions
            }
            return (
                answers,
                LLMUsage(
                    prompt_tokens=30,
                    completion_tokens=10,
                    total_tokens=40,
                    estimated_cost_cny=1.0,
                    slot="decision",
                ),
                "gemini_decisions",
            )

    dec_router = _CostlyPrescreenDecisionRouter()
    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=lambda msgs, n: LLMCompletionResult(
            content="已完成调研总结。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.0),
        ),
        critic_handler=lambda msgs, n: LLMCompletionResult(
            content=json.dumps({"passed": True, "issues": []}),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=1.0),
        ),
    )
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt="分析两款产品的核心差异",
        title="R6 预筛耗尽预算",
        mandate={"max_cost_cny": 1.0, "max_reworks": 1},
        decision_router=dec_router,
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert dec_router.calls == 1
        assert router.critic_calls == 0  # MUST NOT invoke Critic after pre-screen exhausted budget!
        assert task.status == "failed"
        assert task.checkpoint["worker_outcome"]["verification"] == "unverified"
        assert len(skill_mgr.learn_calls) == 0
        usage_rows = [
            u for u in await res["backend"].list_usage_records(limit=50)
            if u.turn_id == task.task_id
        ]
        decision_rows = [u for u in usage_rows if u.slot == "decision"]
        critic_rows = [u for u in usage_rows if u.slot == "worker_critic"]
        assert len(decision_rows) == 1
        assert pytest.approx(decision_rows[0].estimated_cost_cny) == 1.0
        assert len(critic_rows) == 0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault_mode", ["invalid_json", "timeout", "budget_exhausted"])
async def test_r6_segmented_critic_preserves_usage_and_enforces_per_segment_budget(
    tmp_path: Path, fault_mode: str
) -> None:
    cfg = _non_mock_config(tmp_path)
    # Use a small context window (4096 tokens -> 6144 chars/segment) so a ~7000 char goal splits into 2 segments.
    cfg.profiles["worker_real"].context_window = 4096  # type: ignore[attr-defined]
    skill_mgr = _TrackingSkillManager()

    def _critic(msgs: List[Dict[str, Any]], call_no: int) -> Any:
        if call_no == 1:
            return LLMCompletionResult(
                content=json.dumps({"passed": True, "issues": []}),
                usage=LLMUsage(prompt_tokens=50, completion_tokens=10, total_tokens=60, estimated_cost_cny=1.0),
            )
        if fault_mode == "invalid_json":
            return LLMCompletionResult(
                content="NOT JSON AT ALL",
                usage=LLMUsage(prompt_tokens=50, completion_tokens=10, total_tokens=60, estimated_cost_cny=1.0),
            )
        if fault_mode == "timeout":
            raise asyncio.TimeoutError("segment 2 timed out")
        return LLMCompletionResult(
            content=json.dumps({"passed": True, "issues": []}),
            usage=LLMUsage(prompt_tokens=50, completion_tokens=10, total_tokens=60, estimated_cost_cny=1.0),
        )

    router = _ScriptedWorkerRouter(
        cfg,
        exec_handler=lambda msgs, n: LLMCompletionResult(
            content="已完成两段任务内容。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.0),
        ),
        critic_handler=_critic,
    )
    long_goal = "请核验以下完整需求：" + ("详细条款内容说明。" * 800)  # > 7000 chars -> 2 segments
    max_cost = 1.0 if fault_mode == "budget_exhausted" else 10.0
    res = await _run_real_worker(
        tmp_path=tmp_path,
        cfg=cfg,
        router=router,
        goal_prompt=long_goal,
        title=f"R6-seg-{fault_mode}",
        mandate={"max_cost_cny": max_cost, "max_reworks": 1},
        skill_manager=skill_mgr,
    )
    try:
        task = res["task"]
        assert task is not None
        assert task.status == "failed"
        assert task.checkpoint["worker_outcome"]["verification"] == "unverified"
        assert len(skill_mgr.learn_calls) == 0

        critic_rows = [
            u
            for u in await res["backend"].list_usage_records(limit=50)
            if u.turn_id == task.task_id and u.slot == "worker_critic"
        ]
        total_critic_cost = sum(float(u.estimated_cost_cny or 0.0) for u in critic_rows)
        if fault_mode == "invalid_json":
            assert router.critic_calls == 2
            assert pytest.approx(total_critic_cost) == 2.0
        elif fault_mode == "timeout":
            assert router.critic_calls == 2
            assert pytest.approx(total_critic_cost) == 1.0
        else:  # budget_exhausted
            assert router.critic_calls == 1
            assert pytest.approx(total_critic_cost) == 1.0
    finally:
        await res["runner"].shutdown()
        await res["backend"].close()
