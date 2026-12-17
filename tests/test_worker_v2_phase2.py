from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig
from brain.hub.core import Hub
from brain.llm_router import LLMRouter, LLMUsage, ToolCallRequest, LLMCompletionResult
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.task_runner import BackgroundTaskRunner
from brain.tickets import SubscriptionRef, TicketMandate
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from brain.tools.executor import ToolExecutor
from brain.tools.registry import ToolRegistry
from protocol.models import WorkspaceContextRef


def _mock_cfg(tmp_path: Path) -> AppConfig:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "memory.db")
    cfg.profiles["mock_local"] = ProfileConfig(
        name="mock_local",
        label="Mock Local",
        provider="mock",
        model="qimingxing-mock-v1",
    )
    cfg.tools.enabled = True
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    return cfg


class _EchoTool(Tool):
    name = "echo_step"
    description = "Simple test tool"
    parameters_schema = {"type": "object", "properties": {"tag": {"type": "string"}}}
    default_risk = "safe"

    def __init__(self, *, on_call=None) -> None:
        self.calls: List[str] = []
        self._on_call = on_call

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        tag = str(arguments.get("tag") or "")
        self.calls.append(tag)
        if self._on_call is not None:
            self._on_call(tag)
        return ToolResult(ok=True, output=f"echo:{tag}", summary=f"ok:{tag}")


@pytest.mark.asyncio
async def test_executor_mid_round_steer_interrupts_remaining_tools_and_pivots(tmp_path: Path) -> None:
    cfg = _mock_cfg(tmp_path)
    steer_queue: List[str] = []
    seen_messages: List[List[Dict[str, Any]]] = []

    def _inject_steer_after_first(tag: str) -> None:
        if tag == "first":
            steer_queue.append("停下，改用简洁方案直接回答")

    tool = _EchoTool(on_call=_inject_steer_after_first)
    registry = ToolRegistry()
    registry.register(tool)

    class _SteerRouter(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.round = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.round += 1
            seen_messages.append([dict(m) for m in messages])
            if self.round == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(id="c1", name="echo_step", arguments_json='{"tag":"first"}'),
                        ToolCallRequest(id="c2", name="echo_step", arguments_json='{"tag":"second"}'),
                    ],
                    usage=LLMUsage(prompt_tokens=50, completion_tokens=10, total_tokens=60),
                )
            return LLMCompletionResult(
                content="已按纠偏指令直接给出简洁方案。",
                tool_calls=[],
                usage=LLMUsage(prompt_tokens=60, completion_tokens=15, total_tokens=75),
            )

    def _pop_steers() -> List[str]:
        items = list(steer_queue)
        steer_queue.clear()
        return items

    executor = ToolExecutor(_SteerRouter(cfg))
    ctx = ToolExecutionContext(
        turn_id="t_steer",
        session_id="s_steer",
        config=cfg,
        pop_steer_messages=_pop_steers,
    )
    res = await executor.run(
        messages=[{"role": "user", "content": "执行两步"}],
        registry=registry,
        ctx=ctx,
    )

    # First tool ran; second tool in the SAME round was skipped due to mid-flight steer.
    assert tool.calls == ["first"]
    assert res.stopped_reason == "completed"
    assert "简洁方案" in res.final_text
    # Round 2 messages must contain the SKIPPED placeholder (preserving tool_call_id pairing)
    # and the injected [实时纠偏指令/steer] system message.
    round2 = seen_messages[1]
    assert any(
        m.get("role") == "tool" and m.get("tool_call_id") == "c2" and "SKIPPED" in str(m.get("content"))
        for m in round2
    )
    assert any(
        m.get("role") == "system" and "[实时纠偏指令/steer]" in str(m.get("content"))
        for m in round2
    )


@pytest.mark.asyncio
async def test_executor_two_step_escalation_gate_triggers_on_third_step_only(tmp_path: Path) -> None:
    cfg = _mock_cfg(tmp_path)
    tool = _EchoTool()
    registry = ToolRegistry()
    registry.register(tool)

    class _MultiStepRouter(LLMRouter):
        def __init__(self, config: AppConfig, tool_rounds: int) -> None:
            super().__init__(config)
            self.tool_rounds = tool_rounds
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.calls += 1
            if self.calls <= self.tool_rounds:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id=f"c_{self.calls}",
                            name="echo_step",
                            arguments_json=json.dumps({"tag": f"step{self.calls}"}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=40, completion_tokens=10, total_tokens=50),
                )
            return LLMCompletionResult(
                content="前台两步内直接搞定。",
                tool_calls=[],
                usage=LLMUsage(prompt_tokens=40, completion_tokens=10, total_tokens=50),
            )

    # 2 tool steps + final answer -> completes in foreground without escalation.
    ctx_ok = ToolExecutionContext(turn_id="t_2", session_id="s", config=cfg)
    res_ok = await ToolExecutor(_MultiStepRouter(cfg, tool_rounds=2)).run(
        messages=[{"role": "user", "content": "两步查询"}],
        registry=registry,
        ctx=ctx_ok,
        escalate_after_steps=2,
    )
    assert res_ok.stopped_reason == "completed"
    assert "前台两步内直接搞定" in res_ok.final_text

    # 3+ tool steps -> hard structural escalation before running step 3's tool.
    tool.calls.clear()
    ctx_esc = ToolExecutionContext(turn_id="t_3", session_id="s", config=cfg)
    res_esc = await ToolExecutor(_MultiStepRouter(cfg, tool_rounds=4)).run(
        messages=[{"role": "user", "content": "复杂多步任务"}],
        registry=registry,
        ctx=ctx_esc,
        escalate_after_steps=2,
    )
    assert res_esc.stopped_reason == "escalated"
    assert tool.calls == ["step1", "step2"]
    assert "step1" in res_esc.escalation_context
    assert "step2" in res_esc.escalation_context


class _DummyWS:
    def __init__(self) -> None:
        self.sent: List[Dict[str, Any]] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


@pytest.mark.asyncio
async def test_turns_two_step_escalation_dispatches_background_ticket(tmp_path: Path) -> None:
    cfg = _mock_cfg(tmp_path)

    class _ThreeStepRouter(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.calls += 1
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"ws_{self.calls}",
                        name="wiki_search",
                        arguments_json=json.dumps({"query": f"q{self.calls}"}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=40, completion_tokens=10, total_tokens=50),
            )

    @dataclass
    class _StubTask:
        task_id: str = "bg_escalated_1"
        title: str = "复杂分析"

    class _StubTaskRunner:
        def __init__(self) -> None:
            self.submitted: List[Dict[str, Any]] = []

        async def list_tasks(self, limit: int = 8):
            return []

        async def submit(self, **kwargs):
            self.submitted.append(kwargs)
            return _StubTask(title=kwargs.get("title", "后台任务"))

    runner = _StubTaskRunner()
    hub = Hub(llm_router=_ThreeStepRouter(cfg), config=cfg, task_runner=runner)
    ws = _DummyWS()
    conn = hub.register(ws)
    conn.role = "body"

    await hub._run_turn(conn, "turn_esc_1", "帮我深度调研三个竞品并做全套对比")

    assert len(runner.submitted) == 1
    assert runner.submitted[0]["origin"] == "router_escalated"
    goal = runner.submitted[0]["goal_prompt"]
    assert goal.startswith("帮我深度调研三个竞品并做全套对比\n\n")
    evidence, continuation = goal.split("【待继续步骤与剩余预算】", 1)
    assert "【已完成证据与观测】" in evidence
    assert "- 第 1 步 `wiki_search` (ok): Wiki 中没有匹配页面。" in evidence
    assert "- 第 2 步 `wiki_search` (ok):" in evidence
    assert "拟继续调用: wiki_search" in continuation
    text_deltas = "".join(
        str(m["payload"].get("delta") or "")
        for m in ws.sent
        if m.get("type") == "output.text_delta"
    )
    assert "bg_escalated_1" in text_deltas


@pytest.mark.asyncio
async def test_turns_subscription_owner_bypass_skips_router_llm(tmp_path: Path) -> None:
    cfg = _mock_cfg(tmp_path)
    llm_called = False

    class _NoCallRouter(LLMRouter):
        async def stream_chat(self, messages, **kwargs):
            nonlocal llm_called
            llm_called = True
            yield "should not run"

        async def complete_with_tools(self, messages, tools, **kwargs):
            nonlocal llm_called
            llm_called = True
            return LLMCompletionResult(content="should not run")

    backend = SQLiteMemoryStore(cfg.memory.sqlite_path)
    await backend.initialize()
    try:
        runner = BackgroundTaskRunner(
            backend=backend,
            llm_router=_NoCallRouter(cfg),
            config=cfg,
            tool_registry=ToolRegistry(),
            artifact_dir=tmp_path / "artifacts",
        )
        # Create an active background task + Ticket owning docs/weekly.md
        from brain.memory.models import BackgroundTaskRecord

        task_id = "bg_owner_1"
        await backend.add_background_task(
            BackgroundTaskRecord(
                task_id=task_id,
                title="竞品周报",
                goal_prompt="写周报",
                status="running",
            )
        )
        runner.ticket_store.create_ticket(
            ticket_id=task_id,
            title="竞品周报",
            mandate=TicketMandate(worker_slug="weekly", goal="写周报"),
            subscriptions=[SubscriptionRef(kind="live_doc", ref="docs/weekly.md", mode="owner")],
        )

        hub = Hub(llm_router=_NoCallRouter(cfg), config=cfg, task_runner=runner)
        ws = _DummyWS()
        conn = hub.register(ws)
        conn.role = "body"

        await hub._run_turn(
            conn,
            "turn_bypass_1",
            "顺便把 Q4 价格对比也补上",
            context_refs=[WorkspaceContextRef(kind="live_doc", ref="docs/weekly.md")],
        )

        # Router LLM must NOT have been invoked at all!
        assert llm_called is False
        inbox = await backend.consume_task_inbox(task_id)
        assert len(inbox) == 1
        assert "Q4 价格对比" in inbox[0].content
        events = runner.ticket_store.load_events(task_id)
        assert any(ev.kind == "user_followup" for ev in events)
    finally:
        await backend.close()


@pytest.mark.asyncio
async def test_task_runner_git_worktree_lifecycle_diff_merge_and_revert(tmp_path: Path) -> None:
    cfg = _mock_cfg(tmp_path)
    workspace = tmp_path / "workspace"
    backend = SQLiteMemoryStore(cfg.memory.sqlite_path)
    await backend.initialize()

    class _WriteInWorktreeTool(Tool):
        name = "write_doc"
        description = "Write a file inside the ticket worktree"
        parameters_schema = {"type": "object", "properties": {"content": {"type": "string"}}}
        default_risk = "safe"

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            wt_path = Path((ctx.worker_record.checkpoint or {}).get("worktree_path") or "")
            assert wt_path.is_dir()
            target = wt_path / "notes.md"
            target.write_text(str(arguments.get("content") or ""), encoding="utf-8")
            return ToolResult(ok=True, output="written", summary="wrote notes.md")

    class _SingleWriteRouter(LLMRouter):
        def __init__(self, config: AppConfig) -> None:
            super().__init__(config)
            self.step = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> LLMCompletionResult:
            self.step += 1
            if self.step == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="w1",
                            name="write_doc",
                            arguments_json=json.dumps({"content": "v2 from worker\n"}),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=30, completion_tokens=10, total_tokens=40),
                )
            return LLMCompletionResult(
                content="已完成 notes.md 更新。",
                tool_calls=[],
                usage=LLMUsage(prompt_tokens=30, completion_tokens=10, total_tokens=40),
            )

    try:
        reg = ToolRegistry()
        reg.register(_WriteInWorktreeTool())
        runner = BackgroundTaskRunner(
            backend=backend,
            llm_router=_SingleWriteRouter(cfg),
            config=cfg,
            tool_registry=reg,
            artifact_dir=tmp_path / "artifacts",
        )
        await runner.git_engine.ensure_workspace_repo(workspace)
        (workspace / "notes.md").write_text("v1 original\n", encoding="utf-8")
        await runner.git_engine.checkpoint_commit(workspace, "seed v1")

        rec = await runner.submit(
            title="更新文档",
            goal_prompt="更新 notes.md",
            repo_root=workspace,
        )
        task = runner._tasks.get(rec.task_id)
        if task is not None:
            await asyncio.wait_for(task, timeout=10.0)

        # Before merge, main workspace is untouched (still v1)!
        assert (workspace / "notes.md").read_text(encoding="utf-8") == "v1 original\n"

        diff = await runner.get_ticket_diff(rec.task_id)
        assert diff is not None
        assert diff["has_changes"] is True
        assert [f["path"] for f in diff["files"]] == ["notes.md"]
        assert runner.get_ticket_git_state(rec.task_id)["can_revert"] is False

        merged = await runner.merge_ticket(rec.task_id)
        assert merged["ok"] is True
        assert (workspace / "notes.md").read_text(encoding="utf-8") == "v2 from worker\n"
        merged_state = runner.get_ticket_git_state(rec.task_id)
        assert merged_state["can_revert"] is True
        assert merged_state["merged_commit"] == merged["merged_commit"]

        reverted = await runner.revert_ticket(rec.task_id)
        assert reverted["ok"] is True
        assert (workspace / "notes.md").read_text(encoding="utf-8") == "v1 original\n"
        reverted_state = runner.get_ticket_git_state(rec.task_id)
        assert reverted_state["can_revert"] is False
        assert reverted_state["merged_commit"] == ""
        assert reverted_state["reverted_commit"] == reverted["reverted_commit"]
    finally:
        await runner.shutdown()
        await backend.close()
