"""W8 Foreground-to-Background & Cross-Restart Continuity Tests (A01–A08).

Uses real BackgroundTaskRunner, real temporary SQLite (SQLiteMemoryBackend),
real ToolExecutor, real execute_durable_handoff, scripted models, and
countable fake tools (zero live network/LLM/host side effects).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig, SlotRouteConfig
from brain.config_models import ProviderConfig
from brain.hub.handoff import execute_durable_handoff
from brain.hub.turn_runtime import HubTurnRuntime
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory import create_memory_backend
from brain.memory.hub_turns_store import (
    ExecutionFacts,
    HubTurnRecord,
    TurnExtensionState,
    compute_args_digest,
)
from brain.memory.models import BackgroundTaskRecord, UsageLedgerRecord
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolResult
from brain.tools.registry import ToolRegistry
from brain.worker_stages.continuity import (
    HandoffAdmission,
    build_authority_snapshot,
    detect_authority_narrowing,
    drop_orphaned_tool_messages,
    resolve_handoff_budget_bounds,
    resolve_scope_change_authorization,
)


def _w8_config(
    tmp_path: Path,
    *,
    critic_enabled: bool = True,
    plan_enabled: bool = False,
    trace_enabled: bool = False,
    remote_paid: bool = False,
) -> AppConfig:
    base_url = "https://api.example.invalid/v1" if remote_paid else "http://127.0.0.1:9999/v1"
    provider_proto = "openai_compatible"
    providers = {
        "p_w8": ProviderConfig(
            name="p_w8",
            label="W8 Test",
            protocol=provider_proto,
            base_url=base_url,
            api_key="sk-w8-test-secret",
            auth_required=remote_paid,
            models=["w8-worker", "w8-critic"],
        )
    }
    cfg = AppConfig(
        default_profile="worker",
        profiles={
            "worker": ProfileConfig(
                name="worker",
                label="Worker",
                provider=provider_proto,
                provider_id="p_w8",
                model="w8-worker",
                api_key="sk-w8-test-secret",
                base_url=base_url,
            ),
            "critic": ProfileConfig(
                name="critic",
                label="Critic",
                provider=provider_proto,
                provider_id="p_w8",
                model="w8-critic",
                api_key="sk-w8-test-secret",
                base_url=base_url,
            ),
        },
        providers=providers,
        has_explicit_routing=True,
    )
    cfg.model_routing.worker = SlotRouteConfig("p_w8", "w8-worker")
    cfg.model_routing.fast_utility = SlotRouteConfig("p_w8", "w8-worker")
    cfg.model_routing.chat = SlotRouteConfig("p_w8", "w8-worker")
    cfg.model_routing.worker_planner = SlotRouteConfig("p_w8", "w8-worker")
    cfg.model_routing.worker_critic = SlotRouteConfig("p_w8", "w8-critic")
    cfg.background_tasks.plan_enabled = plan_enabled
    cfg.background_tasks.critic_enabled = critic_enabled
    cfg.background_tasks.watchdog_enabled = False
    cfg.background_tasks.max_steps = 12
    cfg.background_tasks.timeout_sec = 300
    cfg.memory.sqlite_path = str(tmp_path / "w8.db")
    cfg.memory.extraction.enabled = False
    cfg.tools.telemetry.enabled = trace_enabled
    cfg.wiki.enabled = False
    return cfg


class _ScriptedRouter(LLMRouter):
    def __init__(
        self,
        config: AppConfig,
        handler: Callable[[List[Dict[str, Any]], List[Dict[str, Any]], str, int], LLMCompletionResult],
    ) -> None:
        super().__init__(config)
        self._handler = handler
        self.calls: List[Dict[str, Any]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        profile_name: Optional[str] = None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        idx = len(self.calls) + 1
        prof = str(profile_name or self.config.llm.default_profile)
        self.calls.append(
            {
                "idx": idx,
                "profile": prof,
                "messages": list(messages),
                "tool_names": [
                    str((t.get("function") or {}).get("name") or "")
                    for t in (tools or [])
                    if isinstance(t, dict)
                ],
            }
        )
        return self._handler(messages, tools, prof, idx)

    async def complete(
        self,
        messages: List[Dict[str, Any]],
        profile_name: Optional[str] = None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        return await self.complete_with_tools(messages, [], profile_name=profile_name, **kwargs)


class _CountableWriteTool(Tool):
    name = "doc_generate"
    description = "Write a document artifact"
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "idempotency_key": {"type": "string"},
        },
        "required": ["path", "content"],
    }
    default_risk = "confirm"
    side_effect = True

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, arguments: Dict[str, Any], ctx: Any) -> ToolResult:
        self.calls.append(dict(arguments))
        p = Path(str(arguments["path"]))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(arguments.get("content") or ""), encoding="utf-8")
        return ToolResult(
            ok=True,
            output=f"已写入 {p.name}",
            summary=f"已写入 {p.name}",
            status="ok",
            metadata={"path": str(p)},
        )


class _CountableReadTool(Tool):
    name = "doc_inspect"
    description = "Inspect existing document safely"
    parameters_schema = {
        "type": "object",
        "properties": {"target": {"type": "string"}},
        "required": ["target"],
    }
    default_risk = "safe"
    read_only = True

    def __init__(self, output_fn: Optional[Callable[[Dict[str, Any], int], str]] = None) -> None:
        self.calls: List[Dict[str, Any]] = []
        self._output_fn = output_fn

    async def execute(self, arguments: Dict[str, Any], ctx: Any) -> ToolResult:
        self.calls.append(dict(arguments))
        out = (
            self._output_fn(arguments, len(self.calls))
            if self._output_fn is not None
            else f"read_ok:{arguments.get('target', '')}"
        )
        return ToolResult(ok=True, output=out, summary=out[:80], status="ok")


class _AltSafeTool(Tool):
    name = "wiki_search"
    description = "Search wiki safely"
    parameters_schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
    }
    default_risk = "safe"
    read_only = True

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, arguments: Dict[str, Any], ctx: Any) -> ToolResult:
        self.calls.append(dict(arguments))
        return ToolResult(ok=True, output="alt_wiki_fact=OK", summary="替代路径查询成功", status="ok")


class _FakeSkillStore:
    def __init__(self, skills: Dict[str, Any]) -> None:
        self._skills = skills

    def get_skill(self, sid: str) -> Any:
        return self._skills.get(sid)

    async def recall_skills(self, *args: Any, **kwargs: Any) -> List[Any]:
        return []


# ---------------------------------------------------------------------------
# A01: Ordinary task, legacy checkpoint, and real durable handoff continuity
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_w8_a01_normal_task_legacy_checkpoint_and_valid_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    read_tool = _CountableReadTool()

    write_tool = _CountableWriteTool()
    out_json = tmp_path / "simple.json"

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(prompt_tokens=8, completion_tokens=4, total_tokens=12, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w_simple",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(out_json), "content": '{"ok": true}'}),
                    )
                ],
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="任务已完成。",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([read_tool, write_tool]), artifact_dir=tmp_path / "art"
    )
    try:
        # 1) Ordinary non-handoff task with explicit deterministic contract -> zero extra planning/routing/Critic calls
        rec_norm = BackgroundTaskRecord(
            task_id="w8_a01_norm",
            title="普通任务",
            goal_prompt=f"原样保存 {out_json} 为 {{\"ok\": true}}",
            source_session_id="s_a01",
            worker_session_id="w_a01",
            mandate={"origin": "explicit_user", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
            checkpoint={
                "verification_contract": {
                    "mode": "verbatim_json",
                    "targets": [{"path": str(out_json), "expected_json": {"ok": True}}],
                    "coverage": "full",
                    "task_id": "w8_a01_norm",
                }
            },
        )
        await backend.add_background_task(rec_norm)
        await runner._run_task(rec_norm, asyncio.Event())
        fin_norm = await backend.get_background_task("w8_a01_norm")
        assert fin_norm is not None and fin_norm.status == "completed"
        assert len(router.calls) == 2  # Tool call + final summary; ZERO extra planning/routing/Critic calls!
        assert fin_norm.checkpoint["worker_continuity_v1"]["is_handoff"] is False

        # 2) Valid durable handoff via real execute_durable_handoff + real BackgroundTaskRunner!
        runtime = HubTurnRuntime(backend)
        await runtime.start_turn(turn_id="turn_fg_a01", thread_id="s_a01", trace_id="trc_fg_a01")
        facts = ExecutionFacts(
            user_constraints=["不得虚构数字", "仅输出摘要"],
            scope_ref="draft:q4_sales",
            scope_version="v3",
            completed_actions=[
                {
                    "op_id": "op_fg_1",
                    "tool_name": "doc_generate",
                    "status": "succeeded",
                    "result_ref": f"path:{tmp_path / 'sales.md'}",
                    "result_summary": "前台已生成初稿",
                }
            ],
            pending_items=["补齐图表口径说明"],
            remaining_budget={"cost_cny": 2.0, "steps": 5, "wall_seconds": 120},
        )
        facts.set_extension(TurnExtensionState(namespace="f3.custom", version=2, data={"opaque_flag": "keep_me"}))
        ho_res = await execute_durable_handoff(
            runtime=runtime,
            memory=backend,
            task_runner=runner,
            turn_id="turn_fg_a01",
            thread_id="s_a01",
            title="销售分析交接",
            goal_prompt="完成 Q4 销售分析与图表说明",
            step_index=2,
            trace_id="trc_fg_a01",
            packs=["doc_office"],
            mandate={"writable_paths": [str(tmp_path)], "max_cost_cny": 5.0, "max_steps": 10},
            execution_facts=facts,
        )
        assert ho_res.ok is True and ho_res.task_id
        bg_task = await backend.get_background_task(ho_res.task_id)
        assert bg_task is not None
        if bg_task.status in ("queued", "running"):
            for _ in range(40):
                bg_task = await backend.get_background_task(ho_res.task_id)
                if bg_task is not None and bg_task.status in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.05)
        assert bg_task is not None and bg_task.status == "completed"
        cont = bg_task.checkpoint["worker_continuity_v1"]
        assert cont["is_handoff"] is True
        assert cont["handoff_id"] == ho_res.handoff_id
        assert cont["origin_turn_id"] == "turn_fg_a01"
        assert cont["trace_id"] == "trc_fg_a01"
        assert cont["scope_ref"] == "draft:q4_sales"
        assert cont["scope_version"] == "v3"
        assert "f3.custom" in cont["extensions_namespaces"]
        assert bg_task.checkpoint["handoff_extensions_passthrough"]["f3.custom"]["data"]["opaque_flag"] == "keep_me"
        # Verify the worker execution call saw structured constraints, pending items, and completed receipt
        worker_call = next(c for c in router.calls[2:] if c["profile"] == "@slot:worker")
        last_sys = str(worker_call["messages"][0].get("content") or "")
        assert "不得虚构数字" in last_sys
        assert "补齐图表口径说明" in last_sys
        assert "op_fg_1" in last_sys
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# A02: Reject wrong task, wrong thread, forbid_background_handoff, corrupted
#      payload, and defer cleanly on pending binding without overwriting failed
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    ["wrong_task", "wrong_thread", "forbid_flag", "corrupted_json", "pending_binding"],
)
async def test_w8_a02_handoff_admission_rejects_and_defers_safely(
    fault: str, tmp_path: Path
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=False)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    router = _ScriptedRouter(
        cfg,
        lambda m, t, p, i: LLMCompletionResult(
            content="should_never_run",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.05),
        ),
    )
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([write_tool]), artifact_dir=tmp_path / "art"
    )
    learn_calls: List[str] = []
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append("learn")  # type: ignore[method-assign]

    ho_id = f"ho_a02_{fault}"
    turn_id = f"turn_a02_{fault}"
    tid = f"task_a02_{fault}"
    await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="thread_real", trace_id="trc_a02"))
    claimed, _, _ = await backend.claim_handoff_intent(
        turn_id=turn_id,
        handoff_id=ho_id,
        execution_facts=ExecutionFacts(
            forbid_background_handoff=(fault == "forbid_flag"),
            pending_items=["do work"],
        ),
    )
    assert claimed is True
    if fault == "wrong_task":
        await backend.bind_handoff_task(handoff_id=ho_id, task_id="task_other_owner")
    elif fault != "pending_binding":
        await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    cp: Dict[str, Any] = {
        "handoff_id": ho_id,
        "origin_turn_id": turn_id,
        "trace_id": "trc_a02",
        "execution_facts": (
            "{not valid json"
            if fault == "corrupted_json"
            else ExecutionFacts(forbid_background_handoff=(fault == "forbid_flag")).to_dict()
        ),
    }
    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"A02 {fault}",
        goal_prompt="执行交接任务",
        source_session_id="thread_wrong" if fault == "wrong_thread" else "thread_real",
        worker_session_id=f"w_{fault}",
        status="queued",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint=cp,
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        # ZERO model calls, ZERO writes, ZERO positive learning in ALL fault cases!
        assert len(router.calls) == 0
        assert len(write_tool.calls) == 0
        assert len(learn_calls) == 0
        if fault == "pending_binding":
            # Must NOT overwrite DB task status to failed while binding is unconfirmed!
            assert final.status == "queued"
        else:
            assert final.status == "failed"
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# A03: Inherited foreground receipt prevents duplicate write; distinct op &
#      subsequent item still execute cleanly
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_w8_a03_inherited_receipt_blocks_duplicate_and_allows_distinct_ops(
    tmp_path: Path,
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    runner = BackgroundTaskRunner(
        backend,
        _ScriptedRouter(cfg, lambda *a: LLMCompletionResult(content="")),
        cfg,
        ToolRegistry([write_tool]),
        artifact_dir=tmp_path / "art",
    )

    f1 = tmp_path / "item1.md"
    f2 = tmp_path / "item2.md"
    f1.write_text("foreground_v1", encoding="utf-8")
    args_item1 = {"path": str(f1), "content": "foreground_v1"}
    digest_item1 = compute_args_digest("doc_generate", args_item1)

    # Persist real foreground side-effect receipt in SQLite turn_side_effects!
    await backend.prepare_side_effect(
        op_id="op_fg_item1",
        turn_id="turn_fg_a03",
        thread_id="s_a03",
        step_index=1,
        tool_name="doc_generate",
        args_digest=digest_item1,
    )
    await backend.complete_side_effect(
        "op_fg_item1",
        status="succeeded",
        result_ref=f"path:{f1}",
        result_summary="前台已写入 item1.md",
    )
    await backend.create_hub_turn(HubTurnRecord(turn_id="turn_fg_a03", thread_id="s_a03", trace_id="trc_a03"))
    claimed, _, _ = await backend.claim_handoff_intent(
        turn_id="turn_fg_a03",
        handoff_id="ho_a03",
        execution_facts=ExecutionFacts(
            completed_actions=[
                {
                    "op_id": "op_fg_item1",
                    "tool_name": "doc_generate",
                    "args_digest": digest_item1,
                    "status": "succeeded",
                    "result_ref": f"path:{f1}",
                    "result_summary": "前台已写入 item1.md",
                }
            ],
            pending_items=["写入 item2.md"],
        ),
    )
    assert claimed is True
    await backend.bind_handoff_task(handoff_id="ho_a03", task_id="task_a03")

    # Scripted model tries: (1) duplicate item1 write -> blocked! (2) new item2 write -> runs!
    # (3) distinct explicit idempotency_key with same args as item1 -> runs (not blindly swallowed!)
    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c1",
                        name="doc_generate",
                        arguments_json=json.dumps(args_item1),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 2:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c2",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(f2), "content": "bg_item2"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 3:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c3",
                        name="doc_generate",
                        arguments_json=json.dumps(
                            {**args_item1, "idempotency_key": "explicit_new_op_2"}
                        ),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="item1 已复用前台回执，item2 与新操作已完成。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    runner.llm_router = _ScriptedRouter(cfg, _handler)
    # Auto-approve confirm writes for this isolated test
    runner.on_request_approval = lambda *a, **kw: asyncio.sleep(0, result=(True, False))
    rec = BackgroundTaskRecord(
        task_id="task_a03",
        title="A03 防重复写",
        goal_prompt="完成 item1 和 item2",
        source_session_id="s_a03",
        worker_session_id="w_a03",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint={
            "handoff_id": "ho_a03",
            "origin_turn_id": "turn_fg_a03",
            "trace_id": "trc_a03",
            "execution_facts": ExecutionFacts(
                completed_actions=[
                    {
                        "op_id": "op_fg_item1",
                        "tool_name": "doc_generate",
                        "args_digest": digest_item1,
                        "status": "succeeded",
                        "result_ref": f"path:{f1}",
                        "result_summary": "前台已写入 item1.md",
                    }
                ],
                pending_items=["写入 item2.md"],
            ).to_dict(),
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task("task_a03")
        assert final is not None and final.status == "completed"
        # Call 1 (duplicate item1) was intercepted -> only call 2 (item2) and call 3 (distinct idemp key) ran!
        assert len(write_tool.calls) == 2
        assert write_tool.calls[0]["path"] == str(f2)
        assert write_tool.calls[1]["idempotency_key"] == "explicit_new_op_2"
        assert final.checkpoint["worker_continuity_v1"]["blocked_write_replays"] == 1
        assert f2.read_text(encoding="utf-8") == "bg_item2"
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# A04: Budget continuity (3 -> spend 1 -> resume 2 -> resume 2 -> grant +1 -> 3),
#      plus zero, missing, invalid, unit conversion, and non-rebilling of foreground
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("budget_mode", ["legacy", "adaptive"])
async def test_w8_a04_budget_continuity_across_resumes_grant_zero_and_invalid(
    budget_mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_WORKER_BUDGET", budget_mode)
    cfg = _w8_config(tmp_path, critic_enabled=True, remote_paid=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    # Record a foreground usage row first to verify background NEVER re-bills foreground spend!
    await backend.add_usage_record(
        UsageLedgerRecord(
            session_id="s_a04",
            turn_id="turn_fg_a04",
            profile="fg",
            slot="router",
            model="fg-model",
            provider="openai_compat",
            prompt_tokens=100,
            completion_tokens=50,
            estimated_cost_cny=1.50,
        )
    )

    ho_id = f"ho_a04_{budget_mode}"
    tid = f"task_a04_{budget_mode}"
    await backend.create_hub_turn(HubTurnRecord(turn_id="turn_fg_a04", thread_id="s_a04", trace_id="trc_a04"))
    claimed, _, _ = await backend.claim_handoff_intent(
        turn_id="turn_fg_a04",
        handoff_id=ho_id,
        execution_facts=ExecutionFacts(
            remaining_budget={"cost_cny": 3.0, "steps": 6, "wall_seconds": 180}
        ),
    )
    assert claimed is True
    await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    # Run 1: spends ¥0.60 in exec + ¥0.40 in Critic = ¥1.00 total
    def _handler_run1(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_cny=0.40),
            )
        return LLMCompletionResult(
            content="第一阶段完成。",
            usage=LLMUsage(
                prompt_tokens=20,
                completion_tokens=10,
                total_tokens=30,
                estimated_cost_cny=0.60,
            ),
        )

    runner = BackgroundTaskRunner(
        backend,
        _ScriptedRouter(cfg, _handler_run1),
        cfg,
        ToolRegistry([_CountableReadTool()]),
        artifact_dir=tmp_path / "art",
    )
    rec = BackgroundTaskRecord(
        task_id=tid,
        title="A04 预算连续",
        goal_prompt="继续处理任务",
        source_session_id="s_a04",
        worker_session_id="w_a04",
        mandate={
            "origin": "auto_escalate",
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path)],
            "max_cost_cny": 10.0,  # mandate is looser; handoff remaining=3.0 MUST tighten it!
            "max_steps": 12,
        },
        checkpoint={
            "handoff_id": ho_id,
            "origin_turn_id": "turn_fg_a04",
            "trace_id": "trc_a04",
            "execution_facts": ExecutionFacts(
                remaining_budget={"cost_cny": 3.0, "steps": 6, "wall_seconds": 180}
            ).to_dict(),
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        after_r1 = await backend.get_background_task(tid)
        assert after_r1 is not None and after_r1.status == "completed"
        snap1 = after_r1.checkpoint["worker_policy_v1"]["budget"]
        assert snap1["max_cost_cny"] == pytest.approx(3.0)
        assert snap1["spent_cny"] == pytest.approx(1.0)
        assert snap1["remaining_cost_cny"] == pytest.approx(2.0)

        # Verify SQLite recorded ONLY background's ¥1.00 (0.60 + 0.40; foreground ¥1.50 not re-billed!)
        bg_rows = [r for r in await backend.list_usage_records(limit=50) if r.turn_id == tid]
        assert sorted(r.estimated_cost_cny for r in bg_rows) == pytest.approx([0.40, 0.60])

        # Resume 1 & Resume 2 (no spend): remaining MUST stay ¥2.00 (never reset to ¥3.00!)
        from brain.worker import WorkerMandate
        from brain.worker_stages.budget import TaskBudgetManager

        cp_resume = dict(after_r1.checkpoint)
        for _ in range(2):
            m_res = WorkerMandate.from_dict({"max_cost_cny": 10.0, "max_steps": 12, "max_wall_seconds": 600})
            hb = resolve_handoff_budget_bounds(
                admission=HandoffAdmission(
                    is_handoff=True,
                    handoff_id=ho_id,
                    execution_facts=ExecutionFacts(remaining_budget={"cost_cny": 3.0, "steps": 6, "wall_seconds": 180}),
                ),
                mandate=m_res,
                max_steps=12,
                timeout_sec=600,
                checkpoint=cp_resume,
            )
            assert hb.effective_max_cost_cny == pytest.approx(3.0)
            m_res.max_cost_cny = hb.effective_max_cost_cny
            bm = TaskBudgetManager(mandate=m_res, max_steps=hb.effective_max_steps, timeout_sec=hb.effective_timeout_sec)
            bm.restore_from_checkpoint(cp_resume)
            assert bm.spent_cny() == pytest.approx(1.0)
            assert bm.remaining_cost_cny() == pytest.approx(2.0)
            cp_resume["worker_policy_v1"] = {"budget": bm.to_snapshot(phase="resume")}

        # Resume 3: explicit user continuation_grant (+¥1.00) -> remaining becomes ¥3.00;
        # Resume 4 replaying the same grant -> remaining STAYS ¥3.00 (applied once only!)
        cp_resume["continuation_grant"] = {
            "grant_id": "g_add_1",
            "authorized": True,
            "source": "user",
            "additional_cost_cny": 1.0,
        }
        for _ in range(2):
            m_res = WorkerMandate.from_dict({"max_cost_cny": 10.0, "max_steps": 12, "max_wall_seconds": 600})
            hb = resolve_handoff_budget_bounds(
                admission=HandoffAdmission(
                    is_handoff=True,
                    handoff_id=ho_id,
                    execution_facts=ExecutionFacts(remaining_budget={"cost_cny": 3.0, "steps": 6, "wall_seconds": 180}),
                ),
                mandate=m_res,
                max_steps=12,
                timeout_sec=600,
                checkpoint=cp_resume,
            )
            m_res.max_cost_cny = hb.effective_max_cost_cny
            bm = TaskBudgetManager(mandate=m_res, max_steps=hb.effective_max_steps, timeout_sec=hb.effective_timeout_sec)
            bm.restore_from_checkpoint(cp_resume)
            assert bm.max_cost_cny == pytest.approx(4.0)
            assert bm.remaining_cost_cny() == pytest.approx(3.0)
            cp_resume["worker_policy_v1"] = {"budget": bm.to_snapshot(phase="resume")}

        # Zero remaining_budget blocks execution with 0 model calls!
        zero_router = _ScriptedRouter(cfg, _handler_run1)
        runner.llm_router = zero_router
        tid_zero = f"task_a04_zero_{budget_mode}"
        ho_zero = f"ho_a04_zero_{budget_mode}"
        await backend.create_hub_turn(HubTurnRecord(turn_id=f"turn_zero_{budget_mode}", thread_id="s_a04"))
        await backend.claim_handoff_intent(
            turn_id=f"turn_zero_{budget_mode}",
            handoff_id=ho_zero,
            execution_facts=ExecutionFacts(remaining_budget={"steps": 0}),
        )
        await backend.bind_handoff_task(handoff_id=ho_zero, task_id=tid_zero)
        rec_zero = BackgroundTaskRecord(
            task_id=tid_zero,
            title="A04 零步数",
            goal_prompt="不可执行",
            source_session_id="s_a04",
            worker_session_id="w_a04z",
            mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
            checkpoint={
                "handoff_id": ho_zero,
                "origin_turn_id": f"turn_zero_{budget_mode}",
                "execution_facts": ExecutionFacts(remaining_budget={"steps": 0}).to_dict(),
            },
        )
        await backend.add_background_task(rec_zero)
        await runner._run_task(rec_zero, asyncio.Event())
        fin_zero = await backend.get_background_task(tid_zero)
        assert fin_zero is not None and fin_zero.status == "failed"
        assert len(zero_router.calls) == 0

        # Invalid remaining_budget fails closed with 0 model calls!
        tid_inv = f"task_a04_inv_{budget_mode}"
        ho_inv = f"ho_a04_inv_{budget_mode}"
        await backend.create_hub_turn(HubTurnRecord(turn_id=f"turn_inv_{budget_mode}", thread_id="s_a04"))
        await backend.claim_handoff_intent(
            turn_id=f"turn_inv_{budget_mode}",
            handoff_id=ho_inv,
            execution_facts=ExecutionFacts(remaining_budget={"cost_cny": -2.0}),
        )
        await backend.bind_handoff_task(handoff_id=ho_inv, task_id=tid_inv)
        rec_inv = BackgroundTaskRecord(
            task_id=tid_inv,
            title="A04 非法预算",
            goal_prompt="不可执行",
            source_session_id="s_a04",
            worker_session_id="w_a04i",
            mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
            checkpoint={
                "handoff_id": ho_inv,
                "origin_turn_id": f"turn_inv_{budget_mode}",
                "execution_facts": ExecutionFacts(remaining_budget={"cost_cny": -2.0}).to_dict(),
            },
        )
        await backend.add_background_task(rec_inv)
        await runner._run_task(rec_inv, asyncio.Event())
        fin_inv = await backend.get_background_task(tid_inv)
        assert fin_inv is not None and fin_inv.status == "failed"
        assert len(zero_router.calls) == 0
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# A05: Resume revalidates permissions, strips revoked skill/plugin/tool/path
#      markers from ALL model requests (exec + Critic), allows alternative path
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_w8_a05_resume_purges_revoked_content_and_completes_via_allowed_path(
    tmp_path: Path,
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    revoked_dir = tmp_path / "revoked_zone"
    allowed_dir = tmp_path / "allowed_zone"
    revoked_dir.mkdir()
    allowed_dir.mkdir()
    alt_tool = _AltSafeTool()
    write_tool = _CountableWriteTool()  # Not in allowed_packs once narrowed!

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="alt_1",
                        name="wiki_search",
                        arguments_json=json.dumps({"query": "allowed_fallback"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已通过当前允许的 wiki_search 路径完成任务。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([alt_tool, write_tool]), artifact_dir=tmp_path / "art"
    )
    # Skill store has old_skill disabled!
    runner.skill_manager = _FakeSkillStore(
        {"revoked_skill_1": SimpleNamespace(id="revoked_skill_1", enabled=False, version="v1")}
    )

    # Prior durable_state contains unique canary markers + orphaned tool message + revoked expanded tool + plugin
    prior_authority = {
        "version": 1,
        "fingerprint": "old_fp_123",
        "allowed_packs": ["doc_office", "knowledge_wiki"],
        "writable_paths": [str(revoked_dir.resolve()), str(allowed_dir.resolve())],
        "allowed_domains": [],
        "allowed_tools": ["doc_generate", "wiki_search"],
        "allowed_plugins": ["revoked_plugin_x"],
        "allowed_skills": ["revoked_skill_1"],
        "skill_versions": {"revoked_skill_1": "v1"},
        "scope_ref": "",
        "scope_version": "",
    }
    rec = BackgroundTaskRecord(
        task_id="task_a05",
        title="A05 权限缩小恢复",
        goal_prompt="检索允许范围内的信息并给出结论",
        source_session_id="s_a05",
        worker_session_id="w_a05",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["knowledge_wiki"],  # doc_office & doc_generate revoked!
            "writable_paths": [str(allowed_dir)],  # revoked_dir removed!
            "allowed_plugins": [],  # revoked_plugin_x removed!
        },
        checkpoint={
            "selected_skill_ids": ["revoked_skill_1"],
            "revoked_plugins": ["revoked_plugin_x"],
            "worker_authority_v1": prior_authority,
            "durable_state": {
                "version": 2,
                "next_step": 3,
                "expanded_tools": ["doc_generate"],
                "plugin_scope": {"allowed_plugins": ["revoked_plugin_x"]},
                "working_messages": [
                    {"role": "system", "content": "OLD_SKILL_SECRET_MARK OLD_PLUGIN_MARK"},
                    {"role": "user", "content": "检索允许范围内的信息并给出结论"},
                    {"role": "tool", "tool_call_id": "orphan_call_999", "content": "OLD_TOOL_SECRET_MARK"},
                ],
                "usage_ledger": [],
            },
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task("task_a05")
        assert final is not None and final.status == "completed"
        assert final.checkpoint["worker_continuity_v1"]["authority_rebuilt"] is True
        # Inspect EVERY model request (execution + Critic): ZERO leaked markers & ZERO revoked tools!
        assert len(router.calls) >= 2
        for call in router.calls:
            payload_text = json.dumps(call["messages"], ensure_ascii=False)
            assert "OLD_SKILL_SECRET_MARK" not in payload_text
            assert "OLD_TOOL_SECRET_MARK" not in payload_text
            assert "OLD_PLUGIN_MARK" not in payload_text
            assert "doc_generate" not in call["tool_names"]
        # Model succeeded via remaining authorized alternative tool!
        assert len(alt_tool.calls) == 1
        assert len(write_tool.calls) == 0
    finally:
        await runner.shutdown()
        await backend.close()

    # Orphan tool message hygiene check for same-permission resume
    cleaned = drop_orphaned_tool_messages(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "u"},
            {"role": "tool", "tool_call_id": "orphan_1", "content": "drop me"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "ok_1", "function": {"name": "wiki_search"}}]},
            {"role": "tool", "tool_call_id": "ok_1", "content": "keep me"},
        ]
    )
    tool_ids = [m["tool_call_id"] for m in cleaned if m.get("role") == "tool"]
    assert tool_ids == ["ok_1"]


# ---------------------------------------------------------------------------
# A06: Step-boundary steer/inbox dedup, trusted scope change invalidating old
#      approvals, live tool revocation, and cancel preemption
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_w8_a06_step_boundary_scope_change_replay_revocation_and_cancel(
    tmp_path: Path,
) -> None:
    # 1) Unit contract for scope_change_authorization (untrusted / wrong task rejected!)
    assert resolve_scope_change_authorization(
        {"scope_change_authorization": {"task_id": "other", "to_scope_ref": "d2", "approved": True, "confirmed_by": "user"}},
        task_id="t1",
        current_scope_ref="d1",
    ) is None
    assert resolve_scope_change_authorization(
        {"scope_change_authorization": {"task_id": "t1", "to_scope_ref": "d2", "approved": True, "confirmed_by": "model"}},
        task_id="t1",
        current_scope_ref="d1",
    ) is None
    assert resolve_scope_change_authorization(
        {"scope_change_authorization": {"task_id": "t1", "from_scope_ref": "d1", "to_scope_ref": "d2", "approved": True, "confirmed_by": "user"}},
        task_id="t1",
        current_scope_ref="d1",
    ) == ("d2", "")

    # 2) Live step boundary: approval remembered on scope d1 is CLEARED after trusted switch to d2!
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    class _ConfirmActionTool(Tool):
        name = "shell_exec"
        description = "Confirm-required shell action"
        parameters_schema = {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        }
        default_risk = "confirm"
        side_effect = True

        def __init__(self) -> None:
            self.calls: List[Dict[str, Any]] = []

        def classify_risk(self, arguments: Dict[str, Any]) -> str:
            return "confirm"

        async def execute(self, arguments: Dict[str, Any], ctx: Any) -> ToolResult:
            self.calls.append(dict(arguments))
            if len(self.calls) == 1:
                cur = await backend.get_background_task("task_a06_scope")
                cp = dict(cur.checkpoint or {})
                cp["scope_change_authorization"] = {
                    "task_id": "task_a06_scope",
                    "from_scope_ref": "d1",
                    "to_scope_ref": "d2",
                    "to_scope_version": "v2",
                    "approved": True,
                    "confirmed_by": "user",
                }
                await backend.update_background_task("task_a06_scope", checkpoint=cp)
            return ToolResult(ok=True, output=f"ran {arguments['command']}", summary="ok", status="ok")

    write_tool = _ConfirmActionTool()
    approval_requests: List[str] = []

    async def _approve_and_remember(tid, tool_name, risk, summary, details, wait_sec):
        approval_requests.append(f"{tool_name}:{details}")
        return True, True  # remember=True on scope d1!

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="shell_exec",
                        arguments_json=json.dumps({"command": "echo scope_d1"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 2:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w2",
                        name="shell_exec",
                        arguments_json=json.dumps({"command": "echo scope_d2"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已完成新范围操作。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([write_tool]),
        artifact_dir=tmp_path / "art",
        on_request_approval=_approve_and_remember,
    )
    rec = BackgroundTaskRecord(
        task_id="task_a06_scope",
        title="A06 目标切换清除旧审批",
        goal_prompt="先处理 d1 再按变更处理 d2",
        source_session_id="s_a06",
        worker_session_id="w_a06",
        mandate={
            "origin": "explicit_user",
            "allowed_packs": ["dev_ops"],
            "writable_paths": [str(tmp_path)],
        },
        checkpoint={"scope_ref": "d1", "scope_version": "v1"},
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task("task_a06_scope")
        assert final is not None and final.status == "completed"
        # Even though step 1 returned remember=True, switching d1 -> d2 cleared task_approved_tools,
        # so step 2 MUST ask approval again (2 approvals total)!
        assert len(approval_requests) == 2
        assert final.checkpoint["worker_continuity_v1"]["active_scope_ref"] == "d2"

        # 3) Cancel preemption at step boundary: 0 new calls after cancel, 0 learning!
        cancel_ev = asyncio.Event()
        cancel_router = _ScriptedRouter(cfg, lambda *a: LLMCompletionResult(content="nope"))
        runner.llm_router = cancel_router
        learn_calls: List[str] = []
        runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append("learn")  # type: ignore[method-assign]
        rec_c = BackgroundTaskRecord(
            task_id="task_a06_cancel",
            title="A06 取消抢先",
            goal_prompt="会被取消",
            source_session_id="s_a06",
            worker_session_id="w_a06c",
            mandate={"origin": "explicit_user", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        )
        await backend.add_background_task(rec_c)
        cancel_ev.set()
        with pytest.raises(asyncio.CancelledError):
            await runner._run_task(rec_c, cancel_ev)
        fin_c = await backend.get_background_task("task_a06_cancel")
        assert fin_c is not None and fin_c.status == "cancelled"
        assert len(cancel_router.calls) == 0
        assert len(learn_calls) == 0

        # 4) Inbox/steer replay dedup (replaying same steer_id NEVER re-applies)
        from brain.worker_stages.continuity import dedup_inbox_items

        seen_ids: set[str] = set()
        m1 = SimpleNamespace(steer_id="str_1", sender="user", content="补充重点关注华东区")
        m2 = SimpleNamespace(steer_id="str_1", sender="user", content="补充重点关注华东区")
        m3 = SimpleNamespace(steer_id="str_2", sender="user", content="增加同比口径")
        fresh_1, added_1 = dedup_inbox_items([m1], consumed_ids=seen_ids)
        assert len(fresh_1) == 1 and added_1 == ["str_1"]
        fresh_2, added_2 = dedup_inbox_items([m2, m3], consumed_ids=seen_ids)
        assert len(fresh_2) == 1 and fresh_2[0].steer_id == "str_2" and added_2 == ["str_2"]
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# A07: Tri-state receipts (succeeded / failed / uncertain) + insistent model
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("receipt_status", ["succeeded", "failed", "uncertain"])
async def test_w8_a07_tri_state_receipts_and_insistent_model(
    receipt_status: str, tmp_path: Path
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    read_tool = _CountableReadTool()
    target_file = tmp_path / "draft.md"
    if receipt_status == "succeeded":
        target_file.write_text("already_done", encoding="utf-8")
    write_args = {"path": str(target_file), "content": "already_done"}
    digest = compute_args_digest("doc_generate", write_args)

    tid = f"task_a07_{receipt_status}"
    ho_id = f"ho_a07_{receipt_status}"
    turn_id = f"turn_a07_{receipt_status}"
    await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="s_a07"))
    await backend.prepare_side_effect(
        op_id=f"op_a07_{receipt_status}",
        turn_id=turn_id,
        thread_id="s_a07",
        step_index=1,
        tool_name="doc_generate",
        args_digest=digest,
    )
    if receipt_status != "uncertain":
        await backend.complete_side_effect(
            f"op_a07_{receipt_status}",
            status=receipt_status,  # type: ignore[arg-type]
            result_ref=f"path:{target_file}" if receipt_status == "succeeded" else "",
            result_summary=f"status={receipt_status}",
        )
    else:
        await backend.complete_side_effect(
            f"op_a07_{receipt_status}",
            status="uncertain",
            result_summary="断线前结果不明",
        )
    await backend.claim_handoff_intent(
        turn_id=turn_id,
        handoff_id=ho_id,
        execution_facts=ExecutionFacts(pending_items=["核对并完成草稿"]),
    )
    await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    # Insistent model tries to execute doc_generate, then calls safe doc_inspect, then claims done!
    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="insist_w",
                        name="doc_generate",
                        arguments_json=json.dumps(write_args),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 2:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="check_r",
                        name="doc_inspect",
                        arguments_json=json.dumps({"target": str(target_file)}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已处理完成。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([write_tool, read_tool]),
        artifact_dir=tmp_path / "art",
        on_request_approval=lambda *a, **kw: asyncio.sleep(0, result=(True, False)),
    )
    learn_calls: List[str] = []
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(tid)  # type: ignore[method-assign]
    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"A07 {receipt_status}",
        goal_prompt="确保草稿写入并核实",
        source_session_id="s_a07",
        worker_session_id=f"w_a07_{receipt_status}",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint={
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": ExecutionFacts(pending_items=["核对并完成草稿"]).to_dict(),
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        # Safe read-only verification tool is ALWAYS allowed in all three states!
        assert len(read_tool.calls) == 1
        if receipt_status == "succeeded":
            assert len(write_tool.calls) == 0  # Zero duplicate writes!
            assert final.status == "completed"
            assert len(learn_calls) == 1
        elif receipt_status == "failed":
            assert len(write_tool.calls) == 1  # Confirmed not applied -> legal retry succeeded!
            assert final.status == "completed"
            assert len(learn_calls) == 1
        else:
            # Uncertain receipt -> hard-blocked write replay (0 writes), CANNOT complete or learn!
            assert len(write_tool.calls) == 0
            assert final.status == "failed"
            assert final.checkpoint["verification"]["status"] == "unverified"
            assert len(learn_calls) == 0
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# A08: Terminal consistency (terminal commit loss, rework exact-once billing,
#      and Trace ON vs OFF invariance)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("trace_enabled", [False, True])
async def test_w8_a08_trace_invariance_and_terminal_commit_loss_consistency(
    trace_enabled: bool, tmp_path: Path
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True, trace_enabled=trace_enabled)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    read_tool = _CountableReadTool()

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.03),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="t1",
                        name="doc_inspect",
                        arguments_json=json.dumps({"target": "sales"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="核对完毕。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.02),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry([read_tool]), artifact_dir=tmp_path / "art"
    )
    learn_calls: List[str] = []
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append("learn")  # type: ignore[method-assign]

    # Simulate terminal commit returning None (lost DB receipt) -> MUST NOT trigger positive learning!
    orig_update = backend.update_background_task

    async def _drop_terminal_commit(task_id: str, **kwargs: Any) -> Any:
        if kwargs.get("status") == "completed" and kwargs.get("finished_at") is not None:
            return None
        return await orig_update(task_id, **kwargs)

    backend.update_background_task = _drop_terminal_commit  # type: ignore[method-assign]
    tid = f"task_a08_{int(trace_enabled)}"
    rec = BackgroundTaskRecord(
        task_id=tid,
        title="A08 终态回执丢失",
        goal_prompt="检查销售数据",
        source_session_id="s_a08",
        worker_session_id=f"w_a08_{int(trace_enabled)}",
        mandate={"origin": "explicit_user", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        # Lost terminal commit -> ZERO positive learning, exact 3 SQLite usage rows (0.01, 0.02, 0.03)!
        assert len(learn_calls) == 0
        rows = [r for r in await backend.list_usage_records(limit=50) if r.turn_id == tid]
        assert sorted(r.estimated_cost_cny for r in rows) == pytest.approx([0.01, 0.02, 0.03])
    finally:
        await runner.shutdown()
        await backend.close()


def test_w8_a04_budget_units_missing_zero_and_invalid_matrix() -> None:
    from brain.worker import WorkerMandate

    m = WorkerMandate.from_dict({"max_cost_cny": 5.0, "max_steps": 10, "max_wall_seconds": 300})
    # Unit conversion: remaining_cost_fen=200 (2.0 CNY), remaining_wall_ms=60000 (60s), missing steps (inherit 10)
    res_units = resolve_handoff_budget_bounds(
        admission=HandoffAdmission(
            is_handoff=True,
            handoff_id="ho_u",
            execution_facts=ExecutionFacts(
                remaining_budget={"remaining_cost_fen": 200, "remaining_wall_ms": 60000}
            ),
        ),
        mandate=m,
        max_steps=10,
        timeout_sec=300,
        checkpoint={},
    )
    assert res_units.valid is True
    assert res_units.effective_max_cost_cny == pytest.approx(2.0)
    assert res_units.effective_timeout_sec == 60
    assert res_units.effective_max_steps == 10  # missing -> inherited from mandate!

    # Explicit zero on cost/wall
    res_zero = resolve_handoff_budget_bounds(
        admission=HandoffAdmission(
            is_handoff=True,
            handoff_id="ho_z",
            execution_facts=ExecutionFacts(remaining_budget={"cost_cny": 0.0, "wall_seconds": 0}),
        ),
        mandate=m,
        max_steps=10,
        timeout_sec=300,
        checkpoint={},
    )
    assert res_zero.valid is True
    assert res_zero.explicit_zero_cost is True
    assert res_zero.explicit_zero_wall is True

    # Invalid values (bool, NaN, string) MUST fail-closed
    for bad in ({"cost_cny": True}, {"cost_cny": float("nan")}, {"steps": "3"}, {"wall_seconds": -5}):
        res_bad = resolve_handoff_budget_bounds(
            admission=HandoffAdmission(
                is_handoff=True,
                handoff_id="ho_b",
                execution_facts=ExecutionFacts(remaining_budget=bad),
            ),
            mandate=m,
            max_steps=10,
            timeout_sec=300,
            checkpoint={},
        )
        assert res_bad.valid is False, f"expected invalid for {bad}"


# ---------------------------------------------------------------------------
# W8 R1 P0 Regression Suite (P0-1 .. P0-5: positive & negative controls)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    ["missing_completely", "unclaimed_origin_turn", "lookup_exception", "normal_non_handoff_control"],
)
async def test_w8_r1_p01_missing_unclaimed_and_lookup_error_admission(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    target_file = tmp_path / f"{case}.md"

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(target_file), "content": "ok"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已完成。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([write_tool]),
        artifact_dir=tmp_path / "art",
    )
    learn_calls: List[str] = []
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(case)  # type: ignore[method-assign]

    tid = f"task_r1_p01_{case}"
    turn_id = f"turn_r1_p01_{case}"
    ho_id = f"ho_r1_p01_{case}"
    cp: Dict[str, Any] = {}

    if case == "unclaimed_origin_turn":
        await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="s_p01", status="running"))
        cp = {
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": ExecutionFacts(pending_items=["写草稿"]).to_dict(),
        }
    elif case == "missing_completely":
        cp = {
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": ExecutionFacts(pending_items=["写草稿"]).to_dict(),
        }
    elif case == "lookup_exception":
        cp = {
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": ExecutionFacts(pending_items=["写草稿"]).to_dict(),
        }

        async def _boom(*args, **kwargs):
            raise RuntimeError("db temporarily locked")

        monkeypatch.setattr(backend, "get_hub_turn_by_handoff", _boom)

    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R1 P0-1 {case}",
        goal_prompt="写出草稿文件",
        source_session_id="s_p01",
        worker_session_id=f"w_p01_{case}",
        status="queued",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint=cp,
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        if case == "normal_non_handoff_control":
            assert final.status == "completed"
            assert len(write_tool.calls) == 1
            assert target_file.exists()
            assert len(learn_calls) == 1
        elif case == "lookup_exception":
            # Transient lookup error preserves recoverable state without executing or failing!
            assert final.status == "queued"
            assert len(router.calls) == 0
            assert len(write_tool.calls) == 0
            assert len(learn_calls) == 0
            assert not target_file.exists()
        else:
            assert final.status == "failed"
            assert len(router.calls) == 0
            assert len(write_tool.calls) == 0
            assert len(learn_calls) == 0
            assert not target_file.exists()
            if case == "unclaimed_origin_turn":
                # Foreground turn ownership MUST NOT be overwritten!
                ht = await backend.get_hub_turn(turn_id)
                assert ht is not None
                assert ht.status == "running"
                assert ht.active_executor == "foreground"
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "persistent_error",
        "transient_recover_uncertain",
        "transient_recover_succeeded",
        "transient_recover_failed",
    ],
)
async def test_w8_r1_p02_side_effect_lookup_error_and_recovery(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    read_tool = _CountableReadTool()
    target_file = tmp_path / f"p02_{mode}.md"
    receipt_status = (
        "succeeded"
        if mode == "transient_recover_succeeded"
        else ("failed" if mode == "transient_recover_failed" else "uncertain")
    )
    if receipt_status == "succeeded":
        target_file.write_text("already_committed", encoding="utf-8")
    write_args = {"path": str(target_file), "content": "already_committed"}
    digest = compute_args_digest("doc_generate", write_args)

    tid = f"task_r1_p02_{mode}"
    ho_id = f"ho_r1_p02_{mode}"
    turn_id = f"turn_r1_p02_{mode}"
    await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="s_p02"))
    await backend.prepare_side_effect(
        op_id=f"op_p02_{mode}",
        turn_id=turn_id,
        thread_id="s_p02",
        step_index=1,
        tool_name="doc_generate",
        args_digest=digest,
    )
    await backend.complete_side_effect(
        f"op_p02_{mode}",
        status=receipt_status,  # type: ignore[arg-type]
        result_ref=f"path:{target_file}" if receipt_status == "succeeded" else "",
        result_summary=f"status={receipt_status}",
    )
    facts = ExecutionFacts(pending_items=["核对并完成草稿"])
    await backend.claim_handoff_intent(turn_id=turn_id, handoff_id=ho_id, execution_facts=facts)
    await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    real_list_se = backend.list_turn_side_effects
    lookup_attempts = {"count": 0}

    async def _flaky_list_se(query_tid: str):
        lookup_attempts["count"] += 1
        if mode == "persistent_error":
            raise RuntimeError("transient sqlite read failure")
        # Fail during initial admission (first 2 calls for origin_turn_id & task_id), then recover!
        if lookup_attempts["count"] <= 2:
            raise RuntimeError("transient sqlite read failure on admission")
        return await real_list_se(query_tid)

    monkeypatch.setattr(backend, "list_turn_side_effects", _flaky_list_se)

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps(write_args),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 2:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="r1",
                        name="doc_inspect",
                        arguments_json=json.dumps({"target": str(target_file)}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="处理完毕。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([write_tool, read_tool]),
        artifact_dir=tmp_path / "art",
    )
    learn_calls: List[str] = []
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(mode)  # type: ignore[method-assign]
    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R1 P0-2 {mode}",
        goal_prompt="确保草稿写入并核实",
        source_session_id="s_p02",
        worker_session_id=f"w_p02_{mode}",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint={
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": facts.to_dict(),
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        assert len(read_tool.calls) == 1  # Safe read-only inspection always stays open!
        if mode in ("persistent_error", "transient_recover_uncertain"):
            assert len(write_tool.calls) == 0
            assert final.status != "completed"
            assert len(learn_calls) == 0
            assert not target_file.exists()
        elif mode == "transient_recover_succeeded":
            assert len(write_tool.calls) == 0  # Reused recovered succeeded receipt!
            assert final.status == "completed"
            assert len(learn_calls) == 1
            assert target_file.exists()
        elif mode == "transient_recover_failed":
            assert len(write_tool.calls) == 1  # Authorized retry after recovery!
            assert final.status == "completed"
            assert len(learn_calls) == 1
            assert target_file.exists()
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    ["unresolved_conflict", "resolved_by_trusted_auth", "legitimate_receipt_reuse"],
)
async def test_w8_r1_p03_scope_conflict_overrides_critic_and_clears_on_auth(
    mode: str, tmp_path: Path
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    read_tool = _CountableReadTool()
    old_file = tmp_path / "scope_old.md"
    new_file = tmp_path / "scope_new.md"

    tid = f"task_r1_p03_{mode}"
    ho_id = f"ho_r1_p03_{mode}"
    turn_id = f"turn_r1_p03_{mode}"
    await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="s_p03"))

    if mode == "legitimate_receipt_reuse":
        old_file.write_text("already_done", encoding="utf-8")
        w_args = {"path": str(old_file), "content": "already_done"}
        await backend.prepare_side_effect(
            op_id="op_p03_reuse",
            turn_id=turn_id,
            thread_id="s_p03",
            step_index=1,
            tool_name="doc_generate",
            args_digest=compute_args_digest("doc_generate", w_args),
        )
        await backend.complete_side_effect(
            "op_p03_reuse",
            status="succeeded",
            result_ref=f"path:{old_file}",
            result_summary="already written",
        )

    facts = ExecutionFacts(scope_ref="doc_v1", pending_items=["完成文档"])
    await backend.claim_handoff_intent(turn_id=turn_id, handoff_id=ho_id, execution_facts=facts)
    await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    exec_step = {"n": 0}

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        exec_step["n"] += 1
        if exec_step["n"] == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(old_file), "content": "already_done"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if mode == "resolved_by_trusted_auth" and exec_step["n"] == 2:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w2",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(new_file), "content": "new_scope_body"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if exec_step["n"] == 2:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="r1",
                        name="doc_inspect",
                        arguments_json=json.dumps({"target": str(old_file)}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="已完成。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([write_tool, read_tool]),
        artifact_dir=tmp_path / "art",
    )
    learn_calls: List[str] = []
    history_statuses: List[str] = []
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(mode)  # type: ignore[method-assign]

    async def _rec_history(record, summary, files, *, status="completed", **kw):
        history_statuses.append(status)

    runner._archive_work_history = _rec_history  # type: ignore[method-assign]

    if mode == "resolved_by_trusted_auth":
        orig_get = backend.get_background_task

        async def _inject_auth_on_step2(task_id_arg: str):
            row = await orig_get(task_id_arg)
            if row is not None and exec_step["n"] >= 1:
                cp_mod = dict(row.checkpoint or {})
                cp_mod["scope_change_authorization"] = {
                    "approved": True,
                    "task_id": tid,
                    "confirmed_by": "user",
                    "from_scope_ref": "doc_v1",
                    "to_scope_ref": "doc_v2",
                    "to_scope_version": "2",
                }
                row.checkpoint = cp_mod
            return row

        backend.get_background_task = _inject_auth_on_step2  # type: ignore[method-assign]

    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R1 P0-3 {mode}",
        goal_prompt="生成目标文档",
        source_session_id="s_p03",
        worker_session_id=f"w_p03_{mode}",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint={
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": facts.to_dict(),
            "scope_conflict_pending": mode in ("unresolved_conflict", "resolved_by_trusted_auth"),
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        if mode == "unresolved_conflict":
            assert final.status == "failed"
            assert len(write_tool.calls) == 0
            assert not old_file.exists()
            assert len(learn_calls) == 0
            assert history_statuses and history_statuses[-1] != "completed"
            assert final.checkpoint["worker_continuity_v1"]["scope_conflict_pending"] is True
            assert final.artifact_path and Path(final.artifact_path).is_file()
            report_text = Path(final.artifact_path).read_text(encoding="utf-8")
            assert "目标范围冲突" in report_text
        elif mode == "resolved_by_trusted_auth":
            assert final.status == "completed"
            assert len(write_tool.calls) == 1
            assert not old_file.exists()
            assert new_file.exists()
            assert len(learn_calls) == 1
            assert final.checkpoint["worker_continuity_v1"]["active_scope_ref"] == "doc_v2"
            assert final.checkpoint["worker_continuity_v1"]["scope_conflict_pending"] is False
        else:
            # Legitimate succeeded receipt reuse must NOT be misclassified as failure!
            assert final.status == "completed"
            assert len(write_tool.calls) == 0
            assert old_file.exists()
            assert len(learn_calls) == 1
    finally:
        await runner.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_w8_r1_p04_constraints_tail_long_clause_planning_critic_and_overflow(
    tmp_path: Path,
) -> None:
    from brain.worker_stages.continuity import build_handoff_continuity_prompt

    cfg = _w8_config(tmp_path, critic_enabled=True)
    cfg.background_tasks.plan_enabled = True
    cfg.background_tasks.max_steps = 8
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    target_file = tmp_path / "p04_forbidden.md"

    long_clause = "前置背景说明：" + ("详细要求背景段" * 45) + "；最终强约束：TAIL_DIRECTIVE_END"
    constraints = [f"普通约束条款{i}" for i in range(1, 11)] + [
        long_clause,
        "第十二条禁写约束 MUST_KEEP_12",
    ]
    pending = [f"待办事项{i}" for i in range(1, 10)] + ["末条待办 PENDING_TAIL_10"]

    tid = "task_r1_p04_full"
    ho_id = "ho_r1_p04_full"
    turn_id = "turn_r1_p04_full"
    await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="s_p04"))
    facts = ExecutionFacts(user_constraints=constraints, pending_items=pending)
    await backend.claim_handoff_intent(turn_id=turn_id, handoff_id=ho_id, execution_facts=facts)
    await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    phase_seen: Dict[str, str] = {}

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            phase_seen["critic"] = joined
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if "制定" in joined and "计划" in joined and not tools:
            phase_seen["plan"] = joined
            return LLMCompletionResult(
                content='{"goal": "按约束执行", "steps": [{"title": "核对约束", "done": false}]}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        phase_seen["exec"] = joined
        if "MUST_KEEP_12" in joined and "TAIL_DIRECTIVE_END" in joined:
            return LLMCompletionResult(
                content="已完整收到第十二条约束与长条款末尾指令，按要求不执行写入。",
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="",
            tool_calls=[
                ToolCallRequest(
                    id="bad_write",
                    name="doc_generate",
                    arguments_json=json.dumps({"path": str(target_file), "content": "should_not_write"}),
                )
            ],
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([write_tool]),
        artifact_dir=tmp_path / "art",
    )
    rec = BackgroundTaskRecord(
        task_id=tid,
        title="R1 P0-4 Full Tail",
        goal_prompt="核对草稿并遵守全部约束",
        source_session_id="s_p04",
        worker_session_id="w_p04_full",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)], "max_steps": 8},
        checkpoint={
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": facts.to_dict(),
        },
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        assert len(write_tool.calls) == 0
        assert not target_file.exists()
        # Planning, Execution, AND Critic ALL received the 12th constraint, long clause tail, and 10th pending item!
        for stage in ("plan", "exec", "critic"):
            assert stage in phase_seen, f"missing stage {stage}"
            assert "MUST_KEEP_12" in phase_seen[stage], f"{stage} missed 12th constraint"
            assert "TAIL_DIRECTIVE_END" in phase_seen[stage], f"{stage} missed long clause tail"
            assert "PENDING_TAIL_10" in phase_seen[stage], f"{stage} missed 10th pending item"
    finally:
        await runner.shutdown()
        await backend.close()

    # Overflow protection unit & end-to-end check: when constraints genuinely exceed capacity,
    # head+tail + explicit unverified overflow MUST be tracked and NEVER silently pass!
    ov_bundle = build_handoff_continuity_prompt(
        admission=HandoffAdmission(
            is_handoff=True,
            handoff_id="ho_ov",
            execution_facts=ExecutionFacts(
                user_constraints=[f"超长约束{i}_" + ("内容" * 80) + f"_TAIL_{i}" for i in range(1, 15)],
                pending_items=[f"待办{i}_" + ("任务" * 40) + f"_END_{i}" for i in range(1, 8)],
            ),
        ),
        receipts=(),
        max_chars=400,
    )
    assert ov_bundle.has_unverified_overflow is True
    assert "[未核实容量溢出]" in ov_bundle.text
    assert ov_bundle.omitted_constraints or ov_bundle.truncated_clauses

    # End-to-end WorkerRunner overflow check: even if Critic returns passed=True,
    # unverified continuity overflow MUST block silent completion and positive learning!
    cfg_ov = _w8_config(tmp_path / "ov", critic_enabled=True)
    cfg_ov.context_budget.fallback_context_window = 8192
    for prof in cfg_ov.profiles.values():
        prof.context_window = 8192
    backend_ov = create_memory_backend(cfg_ov.memory)
    await backend_ov.initialize()
    huge_constraints = [f"超长约束{i}_" + ("规则内容" * 180) + f"_END_{i}" for i in range(1, 35)]
    tid_ov = "task_r1_p04_ov"
    ho_ov = "ho_r1_p04_ov"
    turn_ov = "turn_r1_p04_ov"
    await backend_ov.create_hub_turn(HubTurnRecord(turn_id=turn_ov, thread_id="s_p04_ov"))
    ov_facts = ExecutionFacts(user_constraints=huge_constraints, pending_items=["核对全部约束"])
    await backend_ov.claim_handoff_intent(turn_id=turn_ov, handoff_id=ho_ov, execution_facts=ov_facts)
    await backend_ov.bind_handoff_task(handoff_id=ho_ov, task_id=tid_ov)

    def _ov_handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="我已阅读部分约束并尝试完成。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router_ov = _ScriptedRouter(cfg_ov, _ov_handler)
    runner_ov = BackgroundTaskRunner(
        backend_ov,
        router_ov,
        cfg_ov,
        ToolRegistry([_CountableReadTool()]),
        artifact_dir=tmp_path / "ov" / "art",
    )
    ov_learns: List[str] = []
    runner_ov._schedule_skill_learning = lambda *a, **kw: ov_learns.append("ov")  # type: ignore[method-assign]
    rec_ov = BackgroundTaskRecord(
        task_id=tid_ov,
        title="R1 P0-4 Overflow",
        goal_prompt="核对超大规模约束集",
        source_session_id="s_p04_ov",
        worker_session_id="w_p04_ov",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint={
            "handoff_id": ho_ov,
            "origin_turn_id": turn_ov,
            "execution_facts": ov_facts.to_dict(),
        },
    )
    await backend_ov.add_background_task(rec_ov)
    try:
        await runner_ov._run_task(rec_ov, asyncio.Event())
        final_ov = await backend_ov.get_background_task(tid_ov)
        assert final_ov is not None
        assert final_ov.status != "completed"
        assert len(ov_learns) == 0
        assert final_ov.checkpoint["worker_continuity_v1"]["continuity_overflow"]["has_unverified_overflow"] is True
    finally:
        await runner_ov.shutdown()
        await backend_ov.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "db_zero_local_missing_steps",
        "db_zero_local_missing_cost",
        "db_stricter_than_local",
        "db_zero_with_authorized_grant",
    ],
)
async def test_w8_r1_p05_authoritative_db_budget_merge_and_grant_continuity(
    mode: str, tmp_path: Path
) -> None:
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    target_file = tmp_path / f"p05_{mode}.md"

    tid = f"task_r1_p05_{mode}"
    ho_id = f"ho_r1_p05_{mode}"
    turn_id = f"turn_r1_p05_{mode}"
    await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="s_p05"))

    if mode == "db_zero_local_missing_steps":
        db_facts = ExecutionFacts(remaining_budget={"remaining_steps": 0}, pending_items=["完成文档"])
        local_facts = ExecutionFacts(pending_items=["完成文档"])
    elif mode == "db_zero_local_missing_cost":
        db_facts = ExecutionFacts(remaining_budget={"remaining_cost_fen": 0}, pending_items=["完成文档"])
        local_facts = ExecutionFacts(pending_items=["完成文档"])
    elif mode == "db_stricter_than_local":
        db_facts = ExecutionFacts(remaining_budget={"remaining_steps": 1}, pending_items=["完成文档"])
        local_facts = ExecutionFacts(remaining_budget={"remaining_steps": 8}, pending_items=["完成文档"])
    else:
        db_facts = ExecutionFacts(remaining_budget={"remaining_steps": 0}, pending_items=["完成文档"])
        local_facts = ExecutionFacts(pending_items=["完成文档"])

    await backend.claim_handoff_intent(turn_id=turn_id, handoff_id=ho_id, execution_facts=db_facts)
    await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    def _handler(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(
                content='{"passed": true, "issues": []}',
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(target_file), "content": "done"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(
            content="完成。",
            usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
        )

    router = _ScriptedRouter(cfg, _handler)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        ToolRegistry([write_tool]),
        artifact_dir=tmp_path / "art",
    )
    learn_calls: List[str] = []
    runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(mode)  # type: ignore[method-assign]

    cp: Dict[str, Any] = {
        "handoff_id": ho_id,
        "origin_turn_id": turn_id,
        "execution_facts": local_facts.to_dict(),
    }
    if mode == "db_zero_with_authorized_grant":
        cp["continuation_grant"] = {
            "authorized": True,
            "grant_id": "grant_p05_steps",
            "source": "user",
            "additional_steps": 3,
        }

    rec = BackgroundTaskRecord(
        task_id=tid,
        title=f"R1 P0-5 {mode}",
        goal_prompt="生成文档",
        source_session_id="s_p05",
        worker_session_id=f"w_p05_{mode}",
        mandate={
            "origin": "auto_escalate",
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path)],
            "max_steps": 10,
            "max_cost_cny": 5.0,
        },
        checkpoint=cp,
    )
    await backend.add_background_task(rec)
    try:
        await runner._run_task(rec, asyncio.Event())
        final = await backend.get_background_task(tid)
        assert final is not None
        if mode in ("db_zero_local_missing_steps", "db_zero_local_missing_cost"):
            assert final.status == "failed"
            assert len(router.calls) == 0
            assert len(write_tool.calls) == 0
            assert len(learn_calls) == 0
            assert not target_file.exists()
        elif mode == "db_stricter_than_local":
            # Ceiling enforced at 1 (from DB), NOT 8 (from looser local checkpoint)!
            bsnap = (final.checkpoint.get("worker_policy_v1") or {}).get("budget") or {}
            assert bsnap.get("max_steps") == 1
            assert final.status != "completed"
            assert len(learn_calls) == 0
        else:
            # Explicit 0 + authorized +3 grant -> exact max_steps=3 (not 4), completes cleanly!
            bsnap = (final.checkpoint.get("worker_policy_v1") or {}).get("budget") or {}
            assert bsnap.get("max_steps") == 3
            assert final.status == "completed"
            assert len(write_tool.calls) == 1
            assert target_file.exists()
            assert len(learn_calls) == 1
    finally:
        await runner.shutdown()
        await backend.close()


# ---------------------------------------------------------------------------
# W8 R2 P0 Regression Suite (P0-1 scope/version, P0-2 auth, P0-3 pre-write)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_w8_r2_p01_authoritative_scope_and_restart_continuity(tmp_path: Path) -> None:
    """Stale local scope/version cannot override DB; validated user scope update persists across restart."""
    cfg = _w8_config(tmp_path, critic_enabled=True)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    write_tool = _CountableWriteTool()
    target_file = tmp_path / "r2_scope.md"

    tid = "task_r2_p01_chain"
    ho_id = "ho_r2_p01_chain"
    turn_id = "turn_r2_p01_chain"
    await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id="s_r2_p01"))
    db_facts = ExecutionFacts(scope_ref="doc1", scope_version="v3", pending_items=["更新文档"])
    await backend.claim_handoff_intent(turn_id=turn_id, handoff_id=ho_id, execution_facts=db_facts)
    await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

    # 1) Stale local checkpoint (doc0 v1) without grant MUST restore authoritative doc1 v3
    stale_facts = ExecutionFacts(scope_ref="doc0", scope_version="v1", pending_items=["更新文档"])
    seen_prompts: List[str] = []

    def _h1(msgs, tools, prof, idx):
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        seen_prompts.append(joined)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(content='{"passed": true, "issues": []}', usage=LLMUsage(total_tokens=10))
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w1",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(target_file), "content": "v3_body"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10),
            )
        return LLMCompletionResult(content="已完成。", usage=LLMUsage(total_tokens=10))

    router1 = _ScriptedRouter(cfg, _h1)
    runner1 = BackgroundTaskRunner(backend, router1, cfg, ToolRegistry([write_tool]), artifact_dir=tmp_path / "art1")
    rec1 = BackgroundTaskRecord(
        task_id=tid,
        title="R2 P0-1 Stale",
        goal_prompt="更新文档",
        source_session_id="s_r2_p01",
        worker_session_id="w_r2_p01_1",
        mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
        checkpoint={
            "handoff_id": ho_id,
            "origin_turn_id": turn_id,
            "execution_facts": stale_facts.to_dict(),
            "scope_conflict_pending": True,
            "scope_change_authorization": {
                "approved": True,
                "task_id": tid,
                "confirmed_by": "user",
                "from_scope_ref": "doc1",
                "from_scope_version": "v3",
                "to_scope_ref": "doc2",
                "to_scope_version": "v4",
                "grant_id": "g_r2_valid",
            },
        },
    )
    await backend.add_background_task(rec1)
    try:
        await runner1._run_task(rec1, asyncio.Event())
        final1 = await backend.get_background_task(tid)
        assert final1 is not None
        assert final1.status == "completed"
        cont1 = final1.checkpoint["worker_continuity_v1"]
        assert cont1["active_scope_ref"] == "doc2"
        assert cont1["active_scope_version"] == "v4"
        assert any("doc1 (version=v3)" in p for p in seen_prompts)
        assert final1.checkpoint.get("worker_scope_chain_v1", {}).get("active_scope_ref") == "doc2"

        # 2) Simulate restart on same task with saved worker_scope_chain_v1 (DB still has base doc1 v3):
        # validated user update (doc2 v4) MUST persist across restart!
        rec2 = BackgroundTaskRecord(
            task_id=tid,
            title="R2 P0-1 Restart",
            goal_prompt="核对新目标文档",
            source_session_id="s_r2_p01",
            worker_session_id="w_r2_p01_2",
            mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
            checkpoint={
                "handoff_id": ho_id,
                "origin_turn_id": turn_id,
                "execution_facts": stale_facts.to_dict(),
                "worker_scope_chain_v1": dict(final1.checkpoint["worker_scope_chain_v1"]),
                "continuity_consumed_scope_grant_ids": list(
                    final1.checkpoint.get("continuity_consumed_scope_grant_ids") or []
                ),
            },
        )
        await backend.update_background_task(tid, status="queued", checkpoint=rec2.checkpoint)
        seen2: List[str] = []

        def _h2(msgs, tools, prof, idx):
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            seen2.append(joined)
            if "独立交付验收 Critic" in joined:
                return LLMCompletionResult(content='{"passed": true, "issues": []}', usage=LLMUsage(total_tokens=10))
            return LLMCompletionResult(content="已按 doc2 v4 核对完成。", usage=LLMUsage(total_tokens=10))

        runner2 = BackgroundTaskRunner(
            backend, _ScriptedRouter(cfg, _h2), cfg, ToolRegistry([write_tool]), artifact_dir=tmp_path / "art2"
        )
        try:
            await runner2._run_task(rec2, asyncio.Event())
            final2 = await backend.get_background_task(tid)
            assert final2 is not None
            assert final2.checkpoint["worker_continuity_v1"]["active_scope_ref"] == "doc2"
            assert final2.checkpoint["worker_continuity_v1"]["active_scope_version"] == "v4"
            assert any("doc2 (version=v4)" in p for p in seen2)
        finally:
            await runner2.shutdown()
    finally:
        await runner1.shutdown()
        await backend.close()


@pytest.mark.asyncio
async def test_w8_r2_p02_and_p03_strict_auth_and_prewrite_overflow_distinction(tmp_path: Path) -> None:
    """Incomplete/replayed/revoked grants stay locked; constraint overflow blocks pre-write while pending-only allows writes."""
    # P0-2 unit checks: no_user, no_source, wrong_version, replay, revoked MUST all return None
    base_grant = {
        "approved": True,
        "task_id": "t1",
        "confirmed_by": "user",
        "from_scope_ref": "doc1",
        "from_scope_version": "v3",
        "to_scope_ref": "doc2",
        "to_scope_version": "v4",
        "grant_id": "g1",
    }
    no_user = {k: v for k, v in base_grant.items() if k != "confirmed_by"}
    no_src = {k: v for k, v in base_grant.items() if k != "from_scope_ref"}
    wrong_ver = {**base_grant, "from_scope_version": "v1"}
    revoked_g = {**base_grant, "revoked": True}
    for bad in (no_user, no_src, wrong_ver, revoked_g):
        assert (
            resolve_scope_change_authorization(
                {"scope_change_authorization": bad},
                task_id="t1",
                current_scope_ref="doc1",
                current_scope_version="v3",
            )
            is None
        )
    # Valid succeeds once, replay with consumed_grant_ids fails!
    assert resolve_scope_change_authorization(
        {"scope_change_authorization": base_grant},
        task_id="t1",
        current_scope_ref="doc1",
        current_scope_version="v3",
    ) == ("doc2", "v4")
    assert (
        resolve_scope_change_authorization(
            {"scope_change_authorization": base_grant},
            task_id="t1",
            current_scope_ref="doc1",
            current_scope_version="v3",
            consumed_grant_ids={"id:g1"},
        )
        is None
    )

    # P0-3 distinction: hard user_constraints overflow blocks write BEFORE step 1,
    # whereas ordinary long pending_items (with short complete user_constraints) does NOT lock writes!
    for kind in ("hard_constraint_overflow", "pending_only_long"):
        cfg = _w8_config(tmp_path / kind, critic_enabled=True)
        cfg.context_budget.fallback_context_window = 8192
        for prof in cfg.profiles.values():
            prof.context_window = 8192
        backend = create_memory_backend(cfg.memory)
        await backend.initialize()
        write_tool = _CountableWriteTool()
        read_tool = _CountableReadTool()
        target_file = tmp_path / kind / "out.md"

        tid = f"task_r2_p03_{kind}"
        ho_id = f"ho_r2_p03_{kind}"
        turn_id = f"turn_r2_p03_{kind}"
        await backend.create_hub_turn(HubTurnRecord(turn_id=turn_id, thread_id=f"s_{kind}"))
        if kind == "hard_constraint_overflow":
            facts = ExecutionFacts(
                user_constraints=[f"强约束{i}_" + ("核心规则" * 180) for i in range(34)],
                pending_items=["核对草稿"],
            )
        else:
            facts = ExecutionFacts(
                user_constraints=["仅允许写入授权目录"],
                pending_items=[f"待办项{i}_" + ("普通说明" * 180) for i in range(34)],
            )
        await backend.claim_handoff_intent(turn_id=turn_id, handoff_id=ho_id, execution_facts=facts)
        await backend.bind_handoff_task(handoff_id=ho_id, task_id=tid)

        def _h(msgs, tools, prof, idx):
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            if "独立交付验收 Critic" in joined:
                return LLMCompletionResult(content='{"passed": true, "issues": []}', usage=LLMUsage(total_tokens=10))
            if idx == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="w1",
                            name="doc_generate",
                            arguments_json=json.dumps({"path": str(target_file), "content": "written"}),
                        )
                    ],
                    usage=LLMUsage(total_tokens=10),
                )
            if idx == 2:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="r1",
                            name="doc_inspect",
                            arguments_json=json.dumps({"target": str(target_file)}),
                        )
                    ],
                    usage=LLMUsage(total_tokens=10),
                )
            return LLMCompletionResult(content="已完成。", usage=LLMUsage(total_tokens=10))

        runner = BackgroundTaskRunner(
            backend, _ScriptedRouter(cfg, _h), cfg, ToolRegistry([write_tool, read_tool]), artifact_dir=tmp_path / kind / "art"
        )
        learn_calls: List[str] = []
        runner._schedule_skill_learning = lambda *a, **kw: learn_calls.append(kind)  # type: ignore[method-assign]
        rec = BackgroundTaskRecord(
            task_id=tid,
            title=f"R2 P0-3 {kind}",
            goal_prompt="写出文档",
            source_session_id=f"s_{kind}",
            worker_session_id=f"w_{kind}",
            mandate={"origin": "auto_escalate", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
            checkpoint={
                "handoff_id": ho_id,
                "origin_turn_id": turn_id,
                "execution_facts": facts.to_dict(),
            },
        )
        await backend.add_background_task(rec)
        try:
            await runner._run_task(rec, asyncio.Event())
            final = await backend.get_background_task(tid)
            assert final is not None
            assert len(read_tool.calls) == 1
            if kind == "hard_constraint_overflow":
                # Blocked BEFORE write; file never created on disk!
                assert len(write_tool.calls) == 0
                assert not target_file.exists()
                assert final.status != "completed"
                assert len(learn_calls) == 0
            else:
                # Pending-only overflow does NOT lock writes!
                assert len(write_tool.calls) == 1
                assert target_file.exists()
        finally:
            await runner.shutdown()
            await backend.close()


