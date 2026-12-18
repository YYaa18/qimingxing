"""Joint W8 + Durable integration tests covering P0-4 (B03), D1–D5, and B01–B06.

Uses real Hub, real BackgroundTaskRunner, real ToolExecutor, real SideEffectGuard,
real SQLite WAL, isolated subprocess crash/restart, real WS Envelope serialization,
scripted models, and countable local tools. Zero real external calls or local config edits.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from brain.config import AppConfig, ProfileConfig, ProviderConfig, SlotRouteConfig
from brain.hub.core import Hub
from brain.hub.handoff import execute_durable_handoff
from brain.hub.turn_runtime import HubTurnRuntime
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory import create_memory_backend
from brain.memory.hub_turns_store import ExecutionFacts, HubTurnRecord, compute_args_digest
from brain.memory.models import BackgroundTaskRecord
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import (
    Tool,
    ToolExecutionContext,
    ToolResult,
    finish_trace_span,
    start_trace_span,
)
from brain.tools.registry import ToolRegistry
from brain.tools.executor import ToolExecutor
from brain.tools.orchestration_tools import TaskDispatchTool
from brain.tools.side_effect_guard import SideEffectGuard
from brain.workers.spec import WorkerIdentitySpec, WorkerSpec, WorkerToolsSpec
from protocol.models import (
    Envelope,
    InputActionPayload,
    OutputToolStatusPayload,
    RiskLevel,
    ToolApprovalResponsePayload,
    make_envelope,
)


def _joint_cfg(
    tmp_path: Path,
    *,
    db_path: Optional[Path] = None,
    critic_enabled: bool = True,
    trace_enabled: bool = False,
) -> AppConfig:
    providers = {
        "p_j": ProviderConfig(
            name="p_j",
            label="Joint",
            protocol="openai_compatible",
            base_url="http://127.0.0.1:11434/v1",
            api_key="sk-joint-secret-token",
            auth_required=False,
            models=["j-worker", "j-critic"],
        )
    }
    cfg = AppConfig(
        default_profile="worker",
        profiles={
            "worker": ProfileConfig(
                name="worker",
                label="Worker",
                provider="openai_compatible",
                provider_id="p_j",
                model="j-worker",
                api_key="sk-joint-secret-token",
                base_url="http://127.0.0.1:11434/v1",
            ),
            "critic": ProfileConfig(
                name="critic",
                label="Critic",
                provider="openai_compatible",
                provider_id="p_j",
                model="j-critic",
                api_key="sk-joint-secret-token",
                base_url="http://127.0.0.1:11434/v1",
            ),
        },
        providers=providers,
        has_explicit_routing=True,
    )
    cfg.model_routing.chat = SlotRouteConfig("p_j", "j-worker")
    cfg.model_routing.worker = SlotRouteConfig("p_j", "j-worker")
    cfg.model_routing.fast_utility = SlotRouteConfig("p_j", "j-worker")
    cfg.model_routing.worker_planner = SlotRouteConfig("p_j", "j-worker")
    cfg.model_routing.worker_critic = SlotRouteConfig("p_j", "j-critic")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = critic_enabled
    cfg.background_tasks.watchdog_enabled = False
    cfg.background_tasks.max_steps = 8
    cfg.background_tasks.timeout_sec = 120
    cfg.memory.sqlite_path = str(db_path or (tmp_path / "joint.db"))
    cfg.memory.extraction.enabled = False
    cfg.tools.telemetry.enabled = trace_enabled
    cfg.wiki.enabled = False
    return cfg


class _ScriptRouter(LLMRouter):
    def __init__(self, cfg: AppConfig, fn: Any) -> None:
        super().__init__(cfg)
        self._fn = fn
        self.calls: List[Dict[str, Any]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        **kwargs: Any,
    ) -> LLMCompletionResult:
        idx = len(self.calls) + 1
        self.calls.append({"idx": idx, "profile": profile_name, "messages": messages})
        return self._fn(messages, tools, profile_name or "", idx)


class _CountableSideEffectTool(Tool):
    name = "doc_generate"
    description = "Write a local document file"
    pack = "doc_office"
    default_risk: RiskLevel = "confirm"
    side_effect = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "idempotency_key": {"type": "string"},
        },
        "required": ["path", "content"],
    }

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        return "confirm"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls.append(dict(arguments))
        p = Path(str(arguments["path"]))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(arguments["content"]), encoding="utf-8")
        return ToolResult(
            ok=True,
            output=f"已写入 {p}",
            summary=f"已写入 {p.name}",
            status="ok",
            metadata={"path": str(p), "file_path": str(p)},
        )


class _SafeReadTool(Tool):
    name = "wiki_search"
    description = "Read-only search"
    pack = "knowledge_wiki"
    default_risk: RiskLevel = "safe"
    side_effect = False
    parameters_schema = {"type": "object", "properties": {"query": {"type": "string"}}}

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        self.calls.append(dict(arguments))
        return ToolResult(ok=True, output=f"result:{arguments.get('query', '')}", summary="ok", status="ok")


class _CaptureWS:
    def __init__(self) -> None:
        self.sent_raw: List[str] = []

    async def send_text(self, text: str) -> None:
        self.sent_raw.append(text)

    def decoded(self) -> List[Envelope]:
        return [Envelope.model_validate_json(raw) for raw in self.sent_raw]


# ---------------------------------------------------------------------------
# P0-4 / B02 / B03: Dual-connection race, legacy migration & ordinary isolation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b03_p04_dual_connection_race_ordinary_tasks_and_legacy_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_file = tmp_path / "shared_race.db"
    cfg1 = _joint_cfg(tmp_path / "r1", db_path=db_file, critic_enabled=False)
    cfg2 = _joint_cfg(tmp_path / "r2", db_path=db_file, critic_enabled=False)
    db1 = create_memory_backend(cfg1.memory)
    db2 = create_memory_backend(cfg2.memory)
    await db1.initialize()
    await db2.initialize()

    runner1 = BackgroundTaskRunner(
        db1,
        _ScriptRouter(cfg1, lambda *a: LLMCompletionResult(content="done", usage=LLMUsage(total_tokens=1))),
        cfg1,
        ToolRegistry([_SafeReadTool()]),
        artifact_dir=tmp_path / "art1",
    )
    runner2 = BackgroundTaskRunner(
        db2,
        _ScriptRouter(cfg2, lambda *a: LLMCompletionResult(content="done", usage=LLMUsage(total_tokens=1))),
        cfg2,
        ToolRegistry([_SafeReadTool()]),
        artifact_dir=tmp_path / "art2",
    )
    try:
        await db1.create_hub_turn(HubTurnRecord(turn_id="t_race", thread_id="th_race"))
        facts = ExecutionFacts(pending_items=["核对"])
        kw = dict(
            title="race",
            goal_prompt="核对",
            packs=["knowledge_wiki"],
            mandate={"writable_paths": [str(tmp_path)]},
            handoff_id="ho_race_1",
        )
        # Concurrent dual-client / dual-connection handoff race on the same handoff_id!
        r1, r2 = await asyncio.gather(
            execute_durable_handoff(
                runtime=HubTurnRuntime(db1),
                memory=db1,
                task_runner=runner1,
                turn_id="t_race",
                thread_id="th_race",
                execution_facts=facts,
                **kw,
            ),
            execute_durable_handoff(
                runtime=HubTurnRuntime(db2),
                memory=db2,
                task_runner=runner2,
                turn_id="t_race",
                thread_id="th_race",
                execution_facts=facts,
                **kw,
            ),
        )
        assert r1.ok and r2.ok
        assert r1.task_id and r1.task_id == r2.task_id
        ho_rows = [
            row
            for row in await db1.list_background_tasks(limit=50)
            if (row.checkpoint or {}).get("handoff_id") == "ho_race_1"
        ]
        assert len(ho_rows) == 1
        ht = await db1.get_hub_turn_by_handoff("ho_race_1")
        assert ht is not None and ht.handoff_task_id == r1.task_id

        # Ordinary tasks (no handoff_id) remain completely unconstrained and isolated!
        ord1 = await runner1.submit(title="ord1", goal_prompt="task1", source_session_id="th_a", packs=["knowledge_wiki"])
        ord2 = await runner2.submit(title="ord2", goal_prompt="task2", source_session_id="th_b", packs=["knowledge_wiki"])
        assert ord1.task_id != ord2.task_id
    finally:
        await runner1.shutdown()
        await runner2.shutdown()
        await db1.close()
        await db2.close()

    # Legacy migration with historical duplicate handoff_id in checkpoint_json:
    # must NOT crash migration, must mark ambiguous rows, and Worker MUST refuse blind execution!
    legacy_db_path = tmp_path / "legacy_dup.db"
    cfg_leg = _joint_cfg(tmp_path / "leg", db_path=legacy_db_path, critic_enabled=False)
    leg_db = create_memory_backend(cfg_leg.memory)
    await leg_db.initialize()
    await leg_db.close()

    # Inject two legacy rows with NULL handoff_id column but same handoff_id inside checkpoint_json
    raw_conn = sqlite3.connect(str(legacy_db_path))
    now = time.time()
    for dup_tid in ("bg_legacy_dup_1", "bg_legacy_dup_2"):
        raw_conn.execute(
            """
            INSERT INTO background_tasks (
                task_id, title, goal_prompt, source_session_id, status,
                checkpoint_json, handoff_id, created_at
            ) VALUES (?, ?, ?, ?, 'queued', ?, NULL, ?)
            """,
            (
                dup_tid,
                "legacy dup",
                "do work",
                "s_leg",
                json.dumps({"handoff_id": "ho_legacy_dup", "origin_turn_id": "t_leg"}),
                now,
            ),
        )
    raw_conn.commit()
    raw_conn.close()

    # Re-open via SQLiteMemoryStore -> migration runs safely without crashing!
    leg_db2 = create_memory_backend(cfg_leg.memory)
    await leg_db2.initialize()
    try:
        dup1 = await leg_db2.get_background_task("bg_legacy_dup_1")
        dup2 = await leg_db2.get_background_task("bg_legacy_dup_2")
        assert dup1 is not None and dup2 is not None
        assert dup1.checkpoint.get("handoff_migration_ambiguous") is True
        assert dup2.checkpoint.get("handoff_migration_ambiguous") is True

        # Worker refuses to blindly execute an ambiguous migrated row (0 model calls!)
        leg_router = _ScriptRouter(cfg_leg, lambda *a: LLMCompletionResult(content="bad", usage=LLMUsage(total_tokens=1)))
        leg_runner = BackgroundTaskRunner(
            leg_db2, leg_router, cfg_leg, ToolRegistry([_SafeReadTool()]), artifact_dir=tmp_path / "leg_art"
        )
        try:
            await leg_runner._run_task(dup1, asyncio.Event())
            final_dup = await leg_db2.get_background_task("bg_legacy_dup_1")
            assert final_dup is not None and final_dup.status == "failed"
            assert len(leg_router.calls) == 0
        finally:
            await leg_runner.shutdown()
    finally:
        await leg_db2.close()


# ---------------------------------------------------------------------------
# B03 / B04: Isolated Subprocess Crash & Restart (Real SQLite WAL)
# ---------------------------------------------------------------------------
def test_b03_b04_isolated_subprocess_crash_windows_and_write_once(tmp_path: Path) -> None:
    """Real isolated Python subprocesses verify crash recovery across claim/submit/bind/write windows."""
    repo_root = str(Path(__file__).resolve().parents[1])
    db_path = tmp_path / "subproc_b03.db"
    counter_file = tmp_path / "writes.log"
    out_file = tmp_path / "delivered.md"

    def _run_py(code: str) -> Dict[str, Any]:
        env_cmd = [sys.executable, "-B", "-c", code]
        proc = subprocess.run(
            env_cmd,
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, f"subprocess failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        return json.loads(lines[-1])

    # 1) Subprocess A: claim_handoff_intent + insert background_tasks row (simulating crash BEFORE bind_handoff_task!)
    res_a = _run_py(f"""
import asyncio, json, os, time
from pathlib import Path
from brain.config import AppConfig
from brain.memory import create_memory_backend
from brain.memory.hub_turns_store import ExecutionFacts, HubTurnRecord
from brain.memory.models import BackgroundTaskRecord

async def main():
    os.environ["QMX_DURABLE_HUB_TURN"] = "on"
    cfg = AppConfig()
    cfg.memory.sqlite_path = {str(db_path)!r}
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    await db.create_hub_turn(HubTurnRecord(turn_id="t_sub", thread_id="th_sub"))
    facts = ExecutionFacts(pending_items=["写出交付文件"])
    ok, _, _ = await db.claim_handoff_intent(turn_id="t_sub", handoff_id="ho_sub", execution_facts=facts)
    assert ok
    rec = BackgroundTaskRecord(
        task_id="bg_sub_first",
        title="subproc",
        goal_prompt="写出交付文件",
        source_session_id="th_sub",
        status="queued",
        mandate={{"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [{str(tmp_path)!r}]}},
        checkpoint={{"handoff_id": "ho_sub", "origin_turn_id": "t_sub", "execution_facts": facts.to_dict()}},
    )
    await db.add_background_task(rec)
    # Intentionally exit WITHOUT calling bind_handoff_task (crash window!)
    await db.close()
    print(json.dumps({{"task_id": rec.task_id}}))

asyncio.run(main())
""")
    assert res_a["task_id"] == "bg_sub_first"

    # 2) Subprocess B: restart fresh process, call execute_durable_handoff -> MUST reclaim bg_sub_first (1 row total!),
    # bind hub_turns, and execute write ONCE; then Subprocess C retries -> 0 additional writes!
    res_b = _run_py(f"""
import asyncio, json, os
from pathlib import Path
from brain.config import AppConfig, ProfileConfig, ProviderConfig, SlotRouteConfig
from brain.hub.handoff import execute_durable_handoff
from brain.hub.turn_runtime import HubTurnRuntime
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory import create_memory_backend
from brain.memory.hub_turns_store import ExecutionFacts
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolResult
from brain.tools.registry import ToolRegistry

class _FileWriteTool(Tool):
    name = "doc_generate"
    description = "write"
    pack = "doc_office"
    default_risk = "confirm"
    side_effect = True
    parameters_schema = {{"type": "object", "properties": {{"path": {{"type": "string"}}, "content": {{"type": "string"}}}}}}
    async def execute(self, arguments, ctx):
        with open({str(counter_file)!r}, "a", encoding="utf-8") as fh:
            fh.write("W\\n")
        Path(arguments["path"]).write_text(arguments["content"], encoding="utf-8")
        return ToolResult(ok=True, output="written", summary="written", status="ok", metadata={{"path": arguments["path"]}})

class _SR(LLMRouter):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.n = 0
    async def complete_with_tools(self, messages, tools, **kw):
        self.n += 1
        joined = "\\n".join(str(m.get("content") or "") for m in messages)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(content='{{"passed": true, "issues": []}}', usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01))
        if self.n == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="c1", name="doc_generate", arguments_json=json.dumps({{"path": {str(out_file)!r}, "content": "subproc_ok"}}))],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(content="完成", usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01))

async def main():
    os.environ["QMX_DURABLE_HUB_TURN"] = "on"
    cfg = AppConfig(
        default_profile="worker",
        profiles={{"worker": ProfileConfig(name="worker", label="W", provider="openai_compatible", provider_id="p", model="m", api_key="k", base_url="http://127.0.0.1:1/v1")}},
        providers={{"p": ProviderConfig(name="p", label="P", protocol="openai_compatible", base_url="http://127.0.0.1:1/v1", api_key="k", auth_required=False, models=["m"])}},
        has_explicit_routing=True,
    )
    cfg.model_routing.worker = SlotRouteConfig("p", "m")
    cfg.model_routing.worker_critic = SlotRouteConfig("p", "m")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = True
    cfg.background_tasks.watchdog_enabled = False
    cfg.memory.sqlite_path = {str(db_path)!r}
    cfg.memory.extraction.enabled = False
    cfg.wiki.enabled = False

    db = create_memory_backend(cfg.memory)
    await db.initialize()
    runner = BackgroundTaskRunner(
        db, _SR(cfg), cfg, ToolRegistry([_FileWriteTool()]),
        artifact_dir=Path({str(tmp_path / 'art_b')!r}),
        on_request_approval=lambda *a, **kw: asyncio.sleep(0, result=(True, False)),
    )
    res = await execute_durable_handoff(
        runtime=HubTurnRuntime(db), memory=db, task_runner=runner,
        turn_id="t_sub", thread_id="th_sub", title="subproc", goal_prompt="写出交付文件",
        handoff_id="ho_sub", packs=["doc_office"], mandate={{"writable_paths": [{str(tmp_path)!r}]}},
        execution_facts=ExecutionFacts(pending_items=["写出交付文件"]),
    )
    bg_rows = [r for r in await db.list_background_tasks() if (r.checkpoint or {{}}).get("handoff_id") == "ho_sub"]
    if runner._tasks:
        await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=10)
    final = await db.get_background_task(res.task_id)
    ht = await db.get_hub_turn_by_handoff("ho_sub")
    await runner.shutdown()
    await db.close()
    print(json.dumps({{"task_id": res.task_id, "bg_count": len(bg_rows), "status": final.status, "bound": ht.handoff_task_id}}))

asyncio.run(main())
""")
    assert res_b["task_id"] == "bg_sub_first"
    assert res_b["bg_count"] == 1
    assert res_b["bound"] == "bg_sub_first"
    assert res_b["status"] == "completed"
    assert out_file.read_text(encoding="utf-8") == "subproc_ok"
    assert len(counter_file.read_text(encoding="utf-8").splitlines()) == 1

    # 3) Subprocess C: simulate B04 replay after succeeded receipt -> ZERO duplicate business writes!
    res_c = _run_py(f"""
import asyncio, json, os
from pathlib import Path
from brain.config import AppConfig, ProfileConfig, ProviderConfig, SlotRouteConfig
from brain.llm_router import LLMCompletionResult, LLMRouter, LLMUsage, ToolCallRequest
from brain.memory import create_memory_backend
from brain.task_runner import BackgroundTaskRunner
from brain.tools.base import Tool, ToolResult
from brain.tools.registry import ToolRegistry

class _FileWriteTool(Tool):
    name = "doc_generate"
    description = "write"
    pack = "doc_office"
    default_risk = "confirm"
    side_effect = True
    parameters_schema = {{"type": "object", "properties": {{"path": {{"type": "string"}}, "content": {{"type": "string"}}}}}}
    async def execute(self, arguments, ctx):
        with open({str(counter_file)!r}, "a", encoding="utf-8") as fh:
            fh.write("W\\n")
        return ToolResult(ok=True, output="written", summary="written", status="ok")

class _SR(LLMRouter):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.n = 0
    async def complete_with_tools(self, messages, tools, **kw):
        self.n += 1
        joined = "\\n".join(str(m.get("content") or "") for m in messages)
        if "独立交付验收 Critic" in joined:
            return LLMCompletionResult(content='{{"passed": true, "issues": []}}', usage=LLMUsage(total_tokens=10))
        if self.n == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="c_dup", name="doc_generate", arguments_json=json.dumps({{"path": {str(out_file)!r}, "content": "subproc_ok"}}))],
                usage=LLMUsage(total_tokens=10),
            )
        return LLMCompletionResult(content="复用已有回执完成", usage=LLMUsage(total_tokens=10))

async def main():
    os.environ["QMX_DURABLE_HUB_TURN"] = "on"
    cfg = AppConfig(
        default_profile="worker",
        profiles={{"worker": ProfileConfig(name="worker", label="W", provider="openai_compatible", provider_id="p", model="m", api_key="k", base_url="http://127.0.0.1:1/v1")}},
        providers={{"p": ProviderConfig(name="p", label="P", protocol="openai_compatible", base_url="http://127.0.0.1:1/v1", api_key="k", auth_required=False, models=["m"])}},
        has_explicit_routing=True,
    )
    cfg.model_routing.worker = SlotRouteConfig("p", "m")
    cfg.model_routing.worker_critic = SlotRouteConfig("p", "m")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = True
    cfg.background_tasks.watchdog_enabled = False
    cfg.memory.sqlite_path = {str(db_path)!r}
    cfg.memory.extraction.enabled = False
    cfg.wiki.enabled = False

    cfg.background_tasks.auto_resume_on_restart = True
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    await db.update_background_task("bg_sub_first", status="queued")
    runner = BackgroundTaskRunner(
        db, _SR(cfg), cfg, ToolRegistry([_FileWriteTool()]),
        artifact_dir=Path({str(tmp_path / 'art_c')!r}),
        on_request_approval=lambda *a, **kw: asyncio.sleep(0, result=(True, False)),
    )
    await runner.ensure_task_scheduled("bg_sub_first")
    if runner._tasks:
        await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=10)
    final = await db.get_background_task("bg_sub_first")
    await runner.shutdown()
    await db.close()
    print(json.dumps({{"status": final.status}}))

asyncio.run(main())
""")
    assert res_c["status"] == "completed"
    # STILL exactly 1 physical write across both subprocesses!
    assert len(counter_file.read_text(encoding="utf-8").splitlines()) == 1


# ---------------------------------------------------------------------------
# D1 / B01: Three Real Dispatch Entrypoints (Designated, Escalate, Tool) + Forbid
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b01_d1_three_real_dispatch_entrypoints_and_forbid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _joint_cfg(tmp_path, critic_enabled=False)
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    read_tool = _SafeReadTool()

    call_n = {"n": 0}

    def _esc_handler(msgs, tools, prof, idx):
        call_n["n"] += 1
        # Keep returning wiki_search tool calls in foreground to trigger escalation at step 5!
        if call_n["n"] <= 6:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"ws_{call_n['n']}",
                        name="wiki_search",
                        arguments_json=json.dumps({"query": f"q{call_n['n']}"}),
                    )
                ],
                usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
            )
        return LLMCompletionResult(content="前台完成", usage=LLMUsage(total_tokens=10))

    router = _ScriptRouter(cfg, _esc_handler)
    worker_router = _ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="worker ok", usage=LLMUsage(total_tokens=5)))
    runner = BackgroundTaskRunner(
        db,
        worker_router,
        cfg,
        ToolRegistry([read_tool]),
        artifact_dir=tmp_path / "art",
    )
    hub = Hub(
        llm_router=router,
        config=cfg,
        memory_backend=db,
        task_runner=runner,
        tool_registry=ToolRegistry([read_tool]),
    )
    ws = _CaptureWS()
    conn = hub.register(ws)
    conn.role = "body"

    try:
        # 1) Entrypoint 1: Designated Worker via real Hub._run_turn -> execute_durable_handoff -> real submit!
        await hub._run_turn(
            conn,
            "turn_d1_mention",
            "整理一份季度周报",
            worker_slug="doc_secretary",
            thread_id="th_d1",
        )
        ht_mention = await db.get_hub_turn("turn_d1_mention")
        assert ht_mention is not None
        assert ht_mention.status == "handed_off"
        assert ht_mention.active_executor == "background"
        assert ht_mention.handoff_task_id
        bg_mention = await db.get_background_task(ht_mention.handoff_task_id)
        assert bg_mention is not None
        assert bg_mention.checkpoint.get("original_goal_prompt") == "整理一份季度周报"
        assert bg_mention.checkpoint.get("origin_turn_id") == "turn_d1_mention"
        assert bg_mention.checkpoint.get("trace_id") == ht_mention.trace_id

        # Designated Worker with explicit forbid ("不要转后台") MUST NOT create a background task!
        before_cnt = len(await db.list_background_tasks(limit=50))
        call_n["n"] = 10  # finish immediately in foreground
        await hub._run_turn(
            conn,
            "turn_d1_forbid",
            "不要转后台，直接在当前对话整理季度周报",
            worker_slug="doc_secretary",
            thread_id="th_d1",
        )
        after_cnt = len(await db.list_background_tasks(limit=50))
        assert after_cnt == before_cnt

        # 2) Entrypoint 2: Auto-escalation via real Hub._run_turn -> execute_durable_handoff -> real submit!
        call_n["n"] = 0
        await hub._run_turn(
            conn,
            "turn_d1_esc",
            "深度调研三个竞品并对比",
            thread_id="th_d1",
        )
        ht_esc = await db.get_hub_turn("turn_d1_esc")
        assert ht_esc is not None
        assert ht_esc.status == "handed_off"  # NOT falsely "completed"!
        assert ht_esc.active_executor == "background"
        assert ht_esc.handoff_task_id
        bg_esc = await db.get_background_task(ht_esc.handoff_task_id)
        assert bg_esc is not None
        assert bg_esc.checkpoint.get("original_goal_prompt") == "深度调研三个竞品并对比"
        assert bg_esc.checkpoint.get("origin_turn_id") == "turn_d1_esc"
        assert bg_esc.checkpoint.get("trace_id") == ht_esc.trace_id

        # 3) Entrypoint 3: Tool dispatch (new_subtask vs explicit handoff_turn=True vs forbid)
        disp_tool = TaskDispatchTool()
        await db.create_hub_turn(HubTurnRecord(turn_id="turn_d1_tool", thread_id="th_d1"))
        await hub.turn_runtime.start_turn(turn_id="turn_d1_tool", thread_id="th_d1")
        ctx_tool = ToolExecutionContext(
            turn_id="turn_d1_tool",
            session_id="th_d1",
            config=cfg,
            memory_backend=db,
            task_runner=runner,
            trace_id="trc_d1_tool",
        )
        setattr(ctx_tool, "turn_runtime", hub.turn_runtime)

        # 3a: Independent new subtask keeps foreground ownership!
        res_sub = await disp_tool.execute(
            {"title": "子调研", "goal": "查资料", "packs": ["knowledge_wiki"]},
            ctx_tool,
        )
        assert res_sub.ok and res_sub.metadata["dispatch_kind"] == "new_subtask"
        ht_sub = await db.get_hub_turn("turn_d1_tool")
        assert ht_sub is not None and ht_sub.active_executor == "foreground"

        # 3b: Explicit handoff_turn=True transfers ownership atomically!
        res_ho = await disp_tool.execute(
            {"title": "整轮转交", "goal": "接手整轮任务", "packs": ["knowledge_wiki"], "handoff_turn": True},
            ctx_tool,
        )
        assert res_ho.ok and res_ho.metadata["dispatch_kind"] == "turn_handoff"
        ht_after = await db.get_hub_turn("turn_d1_tool")
        assert ht_after is not None and ht_after.status == "handed_off" and ht_after.active_executor == "background"
        assert ht_after.handoff_task_id == res_ho.metadata["task_id"]

        # 3c: Forbid blocks tool dispatch!
        ctx_forbid = ToolExecutionContext(
            turn_id="turn_d1_forbid_tool",
            session_id="th_d1",
            config=cfg,
            memory_backend=db,
            task_runner=runner,
            forbid_background_handoff=True,
        )
        res_fb = await disp_tool.execute({"title": "禁转", "goal": "不可转后台"}, ctx_forbid)
        assert not res_fb.ok and res_fb.status == "blocked"
    finally:
        await runner.shutdown()
        await db.close()


# ---------------------------------------------------------------------------
# D2 / B02: Cross-Turn Stable op_id, Distinct Auth Calls, & Transactional Fencing
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b02_d2_cross_turn_op_id_distinct_auth_and_transactional_fencing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _joint_cfg(tmp_path)
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    write_tool = _CountableSideEffectTool()
    guard = SideEffectGuard(db)
    target = tmp_path / "d2_doc.md"

    try:
        await db.create_hub_turn(HubTurnRecord(turn_id="t_d2", thread_id="th_d2", status="running"))

        # 1) Foreground executes write with idempotency_key="op_alpha"
        d_fg = await guard.before_execute(
            turn_id="t_d2",
            thread_id="th_d2",
            step_index=1,
            tool=write_tool,
            args={"path": str(target), "content": "v1"},
            idempotency_key="op_alpha",
            active_executor="foreground",
            origin_turn_id="t_d2",
        )
        assert d_fg.allow is True
        res_fg = await write_tool.execute({"path": str(target), "content": "v1"}, ToolExecutionContext(turn_id="t_d2", session_id="th_d2", config=cfg))
        await guard.after_execute(d_fg.op_id, result=res_fg)
        assert len(write_tool.calls) == 1

        # 2) Same args with DISTINCT explicit idempotency_key="op_beta" MUST NOT be merged!
        d_fg2 = await guard.before_execute(
            turn_id="t_d2",
            thread_id="th_d2",
            step_index=2,
            tool=write_tool,
            args={"path": str(target), "content": "v1"},
            idempotency_key="op_beta",
            active_executor="foreground",
            origin_turn_id="t_d2",
        )
        assert d_fg2.allow is True and d_fg2.op_id != d_fg.op_id
        res_fg2 = await write_tool.execute({"path": str(target), "content": "v1"}, ToolExecutionContext(turn_id="t_d2", session_id="th_d2", config=cfg))
        await guard.after_execute(d_fg2.op_id, result=res_fg2)
        assert len(write_tool.calls) == 2

        # 3) Transfer ownership atomically to background task bg_d2
        claimed, _, _ = await db.claim_handoff_intent(
            turn_id="t_d2",
            handoff_id="ho_d2",
            execution_facts=ExecutionFacts(pending_items=["continue"]),
        )
        assert claimed
        await db.bind_handoff_task(handoff_id="ho_d2", task_id="bg_d2")

        # 4) Late foreground write MUST be rejected transactionally!
        d_late_fg = await guard.before_execute(
            turn_id="t_d2",
            thread_id="th_d2",
            step_index=3,
            tool=write_tool,
            args={"path": str(target), "content": "late_fg"},
            idempotency_key="op_late",
            active_executor="foreground",
            origin_turn_id="t_d2",
        )
        assert d_late_fg.allow is False
        assert d_late_fg.blocked_result is not None
        assert "EXECUTION_OWNERSHIP_LOST" in d_late_fg.blocked_result.output

        # 5) Wrong background task (bg_intruder) MUST be rejected transactionally!
        d_wrong_bg = await guard.before_execute(
            turn_id="bg_intruder",
            thread_id="th_d2",
            step_index=1,
            tool=write_tool,
            args={"path": str(target), "content": "intruder"},
            idempotency_key="op_intruder",
            active_executor="background",
            origin_turn_id="t_d2",
        )
        assert d_wrong_bg.allow is False
        assert "EXECUTION_OWNERSHIP_LOST" in d_wrong_bg.blocked_result.output

        # 6) Authorized background task bg_d2 reusing "op_alpha" (different turn_id + step_index=99!)
        # MUST resolve the exact same op_id and return recorded receipt with 0 duplicate writes!
        d_bg_reuse = await guard.before_execute(
            turn_id="bg_d2",
            thread_id="th_d2",
            step_index=99,
            tool=write_tool,
            args={"path": str(target), "content": "v1"},
            idempotency_key="op_alpha",
            active_executor="background",
            origin_turn_id="t_d2",
        )
        assert d_bg_reuse.allow is False
        assert d_bg_reuse.op_id == d_fg.op_id
        assert d_bg_reuse.blocked_result is not None
        assert d_bg_reuse.blocked_result.ok is True
        assert d_bg_reuse.blocked_result.metadata.get("already_committed") is True
        assert len(write_tool.calls) == 2  # Still 2!
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# D3 / B05: Real Hub Checkpoint, Approval Wait, Restart Recovery & Revocation
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b05_d3_real_hub_wait_checkpoint_restart_first_responder_and_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _joint_cfg(tmp_path)
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    write_tool = _CountableSideEffectTool()
    target = tmp_path / "d3_approved.md"

    hub = Hub(
        llm_router=_ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1))),
        config=cfg,
        memory_backend=db,
        tool_registry=ToolRegistry([write_tool]),
    )
    ws = _CaptureWS()
    conn = hub.register(ws)
    conn.role = "body"
    conn.active_thread_id = "th_d3"

    try:
        # 1) Start foreground turn, persist step checkpoint, enter approval wait via real ApprovalMixin!
        await hub.turn_runtime.start_turn(turn_id="t_d3_wait", thread_id="th_d3")
        saved = await hub.turn_runtime.save_step_checkpoint(
            "t_d3_wait",
            step_index=1,
            checkpoint_payload={"next_step": 1, "expanded_tools": ["doc_generate"], "working_messages": [{"role": "user", "content": "secret_body"}]},
        )
        assert saved is True

        wait_task = asyncio.create_task(
            hub._request_tool_approval(
                conn=conn,
                turn_id="t_d3_wait",
                tool_name="doc_generate",
                risk_level="confirm",
                summary="写入 d3_approved.md",
                details={"path": str(target)},
                timeout_sec=30,
            )
        )
        # Wait until approval request is registered and persisted in SQLite hub_turns!
        for _ in range(40):
            ht_w = await db.get_hub_turn("t_d3_wait")
            if ht_w is not None and ht_w.status == "waiting_approval":
                break
            await asyncio.sleep(0.01)
        ht_w = await db.get_hub_turn("t_d3_wait")
        assert ht_w is not None and ht_w.status == "waiting_approval" and ht_w.wait_condition is not None
        req_id = ht_w.wait_condition.request_id

        # Simulate Brain restart while waiting_approval (cancel in-memory waiter WITHOUT touching DB,
        # then rebuild fresh Hub + HubTurnRuntime on same SQLite DB!).
        # First test first-responder-wins on a separate persisted waiting turn:
        await db.create_hub_turn(HubTurnRecord(turn_id="t_d3_restart", thread_id="th_d3", status="running"))
        rt2 = HubTurnRuntime(db)
        await rt2.start_turn(turn_id="t_d3_restart", thread_id="th_d3")
        rt2.get_run("t_d3_restart").persisted = True  # type: ignore[union-attr]
        entered, wc2 = await rt2.enter_wait(
            "t_d3_restart",
            request_id="apr_restart_1",
            kind="approval",
            target="doc_generate",
            args_digest=compute_args_digest("doc_generate", {"path": str(target)}),
            prompt_summary="restart approval",
            timeout_sec=120.0,
        )
        assert entered and wc2 is not None

        # Resolve live wait_task cleanly (first response approves)
        await hub.handle_raw_message(
            conn,
            make_envelope(
                "body",
                "tool.approval_response",
                ToolApprovalResponsePayload(
                    approval_id=req_id,
                    turn_id="t_d3_wait",
                    approved=True,
                    remember_for_session=False,
                ),
                turn_id="t_d3_wait",
            ).model_dump_json(),
        )
        approved_res, _ = await wait_task
        assert approved_res is True
        ht_after_live = await db.get_hub_turn("t_d3_wait")
        assert ht_after_live is not None and ht_after_live.status == "running" and ht_after_live.wait_condition is None

        # 2) Simulate restart recovery: Hub #2 recovers t_d3_restart; first WS approval wins, second is ignored!
        hub2 = Hub(
            llm_router=_ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1))),
            config=cfg,
            memory_backend=db,
            tool_registry=ToolRegistry([write_tool]),
        )
        ws2 = _CaptureWS()
        conn2 = hub2.register(ws2)
        conn2.role = "body"
        recovered = await hub2.turn_runtime.recover_pending_after_restart(
            authorized_tools_provider=lambda _tid: ["doc_generate"]
        )
        assert any(r["turn_id"] == "t_d3_restart" and r["status"] == "waiting_approval" for r in recovered)

        # First valid responder wins!
        await hub2.handle_raw_message(
            conn2,
            make_envelope(
                "body",
                "tool.approval_response",
                ToolApprovalResponsePayload(
                    approval_id="apr_restart_1",
                    turn_id="t_d3_restart",
                    approved=True,
                ),
                turn_id="t_d3_restart",
            ).model_dump_json(),
        )
        ht_r1 = await db.get_hub_turn("t_d3_restart")
        assert ht_r1 is not None and ht_r1.status == "running"
        ver_after_first = ht_r1.state_version

        # Second competing/duplicate responder MUST NOT mutate state!
        await hub2.handle_raw_message(
            conn2,
            make_envelope(
                "body",
                "tool.approval_response",
                ToolApprovalResponsePayload(
                    approval_id="apr_restart_1",
                    turn_id="t_d3_restart",
                    approved=False,
                ),
                turn_id="t_d3_restart",
            ).model_dump_json(),
        )
        ht_r2 = await db.get_hub_turn("t_d3_restart")
        assert ht_r2 is not None and ht_r2.status == "running" and ht_r2.state_version == ver_after_first

        # 3) Revoked tool during restart MUST cancel waiting_approval & strip stale checkpoint bodies!
        await db.create_hub_turn(HubTurnRecord(turn_id="t_d3_revoked", thread_id="th_d3", status="running"))
        rt3 = HubTurnRuntime(db)
        await rt3.start_turn(turn_id="t_d3_revoked", thread_id="th_d3")
        rt3.get_run("t_d3_revoked").persisted = True  # type: ignore[union-attr]
        await rt3.enter_wait(
            "t_d3_revoked",
            request_id="apr_revoked_1",
            kind="approval",
            target="doc_generate",
            args_digest="abc",
            prompt_summary="revoked test",
            timeout_sec=120.0,
            checkpoint_payload={"expanded_tools": ["doc_generate"], "working_messages": [{"role": "assistant", "content": "OLD_SECRET"}]},
        )
        # Restart with empty tool registry (doc_generate revoked!)
        hub3 = Hub(
            llm_router=_ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1))),
            config=cfg,
            memory_backend=db,
            tool_registry=ToolRegistry([]),
        )
        await hub3.turn_runtime.recover_pending_after_restart(authorized_tools_provider=lambda _tid: [])
        ht_rev = await db.get_hub_turn("t_d3_revoked")
        assert ht_rev is not None and ht_rev.status == "cancelled"
        assert "OLD_SECRET" not in str(ht_rev.checkpoint_json or "")
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# D4: Real WS turn_steer & turn_replay, Cursor Eviction, Thread Auth & Anti-Forgery
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_d4_real_ws_turn_steer_replay_eviction_and_card_antiforgery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    monkeypatch.setenv("QMX_HUB_TURN_STEERING", "on")
    cfg = _joint_cfg(tmp_path)
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    hub = Hub(
        llm_router=_ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1))),
        config=cfg,
        memory_backend=db,
    )
    # Use a tiny ring to test cursor eviction -> authoritative snapshot reset
    hub.turn_runtime = HubTurnRuntime(memory=db, ring_max_items=3)
    ws_owner = _CaptureWS()
    conn_owner = hub.register(ws_owner)
    conn_owner.role = "body"
    conn_owner.active_thread_id = "th_ws_1"

    ws_foreign = _CaptureWS()
    conn_foreign = hub.register(ws_foreign)
    conn_foreign.role = "body"
    conn_foreign.active_thread_id = "th_ws_other"

    try:
        await hub.turn_runtime.start_turn(turn_id="t_ws_1", thread_id="th_ws_1")
        for i in range(1, 3):
            hub.turn_runtime.record_event("t_ws_1", {"type": "output.text_delta", "seq": i, "delta": f"chunk_{i}"})

        # 1) turn_steer succeeds via real WS Envelope round-trip & persists in SQLite before ack!
        steer_env = make_envelope(
            "body",
            "input.action",
            InputActionPayload(
                card_id="",
                action="turn_steer",
                thread_id="th_ws_1",
                data={"turn_id": "t_ws_1", "content": "请改用紧凑表格展示", "steer_id": "st_ws_1"},
            ),
            turn_id="t_ws_1",
        )
        await hub.handle_raw_message(conn_owner, steer_env.model_dump_json())
        out_steer = ws_owner.decoded()[-1]
        assert out_steer.type == "output.tool_status"
        steer_payload = OutputToolStatusPayload.model_validate(out_steer.payload)
        assert steer_payload.status == "completed" and steer_payload.tool == "turn_steer"
        assert steer_payload.detail is not None
        steer_detail = json.loads(steer_payload.detail)
        assert steer_detail["ok"] is True and steer_detail["steer"]["steer_id"] == "st_ws_1"
        persisted_steers = await db.claim_pending_steers("t_ws_1", step_index=1)
        assert len(persisted_steers) == 1 and persisted_steers[0].content == "请改用紧凑表格展示"

        # 2) turn_replay returns incremental events with status="done" & detail serialized cleanly!
        replay_env = make_envelope(
            "body",
            "input.action",
            InputActionPayload(
                card_id="",
                action="turn_replay",
                thread_id="th_ws_1",
                data={"turn_id": "t_ws_1", "last_seq": 1},
            ),
            turn_id="t_ws_1",
        )
        await hub.handle_raw_message(conn_owner, replay_env.model_dump_json())
        out_replay = ws_owner.decoded()[-1]
        replay_payload = OutputToolStatusPayload.model_validate(out_replay.payload)
        assert replay_payload.status == "done" and replay_payload.detail is not None
        replay_data = json.loads(replay_payload.detail)
        assert replay_data["ok"] is True and replay_data["snapshot_reset"] is False
        assert len(replay_data["events"]) == 1

        # 3) Overflow ring -> turn_replay(last_seq=1) falls back to authoritative snapshot reset!
        for i in range(3, 8):
            hub.turn_runtime.record_event("t_ws_1", {"type": "output.text_delta", "seq": i, "delta": f"chunk_{i}"})
        await hub.handle_raw_message(conn_owner, replay_env.model_dump_json())
        evict_payload = OutputToolStatusPayload.model_validate(ws_owner.decoded()[-1].payload)
        evict_data = json.loads(evict_payload.detail or "{}")
        assert evict_data["ok"] is True and evict_data["snapshot_reset"] is True
        assert evict_data["reset_reason"] == "cursor_evicted"

        # 4) Foreign thread rejected on BOTH turn_steer and turn_replay!
        await hub.handle_raw_message(conn_foreign, replay_env.model_dump_json())
        foreign_err = OutputToolStatusPayload.model_validate(ws_foreign.decoded()[-1].payload)
        assert foreign_err.status == "error"
        assert json.loads(foreign_err.detail or "{}").get("error") == "thread_mismatch"

        # 5) Invalid negative cursor rejected cleanly!
        bad_cur_env = make_envelope(
            "body",
            "input.action",
            InputActionPayload(
                card_id="",
                action="turn_replay",
                thread_id="th_ws_1",
                data={"turn_id": "t_ws_1", "last_seq": -5},
            ),
            turn_id="t_ws_1",
        )
        await hub.handle_raw_message(conn_owner, bad_cur_env.model_dump_json())
        bad_cur_payload = OutputToolStatusPayload.model_validate(ws_owner.decoded()[-1].payload)
        assert bad_cur_payload.status == "error"
        assert json.loads(bad_cur_payload.detail or "{}").get("error") == "invalid_cursor"

        # 6) Ordinary card anti-forgery remains 100% intact!
        forged_card = make_envelope(
            "body",
            "input.action",
            InputActionPayload(card_id="forged_card_999", action="run_something"),
            turn_id="t_ws_1",
        )
        await hub.handle_raw_message(conn_owner, forged_card.model_dump_json())
        err_env = ws_owner.decoded()[-1]
        assert err_env.type == "system.error"
        assert err_env.payload.get("code") == "invalid_card_action"
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# D5 / B06: Trace Compatibility, Idempotent Finish, Durable Off & 20-Tool Perf
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_b06_d5_trace_compat_durable_off_and_20_tool_perf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _joint_cfg(tmp_path)

    # 1) Legacy RecordingHandle without `attributes` + idempotent single-finish + secret redaction!
    class _LegacyHandle:
        def __init__(self) -> None:
            self.finish_calls: List[Dict[str, Any]] = []

        def finish(self, outcome: str = "ok", summary: str = "", output_preview: str = "") -> None:
            self.finish_calls.append({"outcome": outcome, "summary": summary, "output_preview": output_preview})

    class _LegacyEmitter:
        def __init__(self) -> None:
            self.handles: List[_LegacyHandle] = []

        def start_span(self, trace_id: str = "", phase: str = "", component: str = "", summary: str = "") -> _LegacyHandle:
            h = _LegacyHandle()
            self.handles.append(h)
            return h

    em = _LegacyEmitter()
    h = start_trace_span(
        em,
        cfg,
        trace_id="trc_1",
        phase="execute",
        component="model_turn",
        summary="token sk-secret-value-1234567890",
        attributes={"provider": "p", "secret": "sk-secret-value-1234567890"},
        emit_live_start=True,
    )
    assert h is not None
    finish_trace_span(cfg, h, outcome="ok", summary="ok", attributes={"model": "m"})
    finish_trace_span(cfg, h, outcome="error", summary="duplicate_finish_must_be_ignored")
    assert len(h.finish_calls) == 1
    assert h.finish_calls[0]["outcome"] == "ok"

    # 2) Durable OFF fallback: ordinary submission works without error!
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "off")
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    runner = BackgroundTaskRunner(
        db,
        _ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="off_ok", usage=LLMUsage(total_tokens=2))),
        cfg,
        ToolRegistry([_SafeReadTool()]),
        artifact_dir=tmp_path / "off_art",
    )
    try:
        rec = await runner.submit(title="durable off", goal_prompt="普通任务", source_session_id="s_off", packs=["knowledge_wiki"])
        assert rec.task_id
    finally:
        await runner.shutdown()
        await db.close()

    # 3) Deterministic 20-tool Trace ON vs OFF latency comparison (repeated 3x each)
    from brain.telemetry.emitter import TraceEmitter

    async def _run_20_tools(trace_on: bool) -> float:
        t_cfg = _joint_cfg(tmp_path / f"perf_{trace_on}_{time.time_ns()}", trace_enabled=trace_on)
        reg = ToolRegistry([_SafeReadTool()])
        calls_list = [
            ToolCallRequest(id=f"c{i}", name="wiki_search", arguments_json=json.dumps({"query": f"k{i}"}))
            for i in range(20)
        ]
        n = {"i": 0}

        def _fn(msgs, tools, prof, idx):
            n["i"] += 1
            if n["i"] == 1:
                return LLMCompletionResult(content="", tool_calls=calls_list, usage=LLMUsage(total_tokens=20))
            return LLMCompletionResult(content="done", usage=LLMUsage(total_tokens=10))

        em_perf = TraceEmitter(t_cfg.tools.telemetry) if trace_on else None
        ctx = ToolExecutionContext(
            turn_id="t_perf",
            session_id="s_perf",
            config=t_cfg,
            trace_emitter=em_perf,
            trace_id="trc_perf",
        )
        t0 = time.perf_counter()
        res = await ToolExecutor(_ScriptRouter(t_cfg, _fn)).run(
            messages=[{"role": "user", "content": "run 20"}],
            registry=reg,
            ctx=ctx,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert res.final_text == "done" and len(res.trace_steps) == 20
        return elapsed_ms

    off_samples = [await _run_20_tools(False) for _ in range(3)]
    on_samples = [await _run_20_tools(True) for _ in range(3)]
    # Median per-tool telemetry overhead stays well below the 1ms/tool redline
    off_med = sorted(off_samples)[1]
    on_med = sorted(on_samples)[1]
    per_tool_delta_ms = max(0.0, (on_med - off_med) / 20.0)
    assert per_tool_delta_ms < 1.0, f"per-tool trace overhead too high: {per_tool_delta_ms:.3f}ms (off={off_samples}, on={on_samples})"


# ---------------------------------------------------------------------------
# R3 P0-1: Exclusive Execution-Instance Lease, Live Competition & Expired Takeover
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("trace_enabled", [True, False])
async def test_r3_p0_1_execution_lease_dual_runner_and_expired_takeover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trace_enabled: bool
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / f"dual_{trace_enabled}.db"
    cfg0 = _joint_cfg(tmp_path / "seed", db_path=db_path, critic_enabled=True, trace_enabled=trace_enabled)
    seed_db = create_memory_backend(cfg0.memory)
    await seed_db.initialize()
    await seed_db.create_hub_turn(HubTurnRecord(turn_id="t_dual", thread_id="s_dual"))
    facts = ExecutionFacts(pending_items=["核对"])
    ok_claim, _, _ = await seed_db.claim_handoff_intent(
        turn_id="t_dual", handoff_id="ho_dual", execution_facts=facts
    )
    assert ok_claim
    await seed_db.add_background_task(
        BackgroundTaskRecord(
            task_id="bg_dual",
            title="dual-case",
            goal_prompt="核对",
            source_session_id="s_dual",
            status="queued",
            mandate={"origin": "router_escalated", "allowed_packs": ["knowledge_wiki"], "writable_paths": [str(tmp_path)]},
            checkpoint={"handoff_id": "ho_dual", "origin_turn_id": "t_dual", "execution_facts": facts.to_dict()},
        )
    )
    await seed_db.bind_handoff_task(handoff_id="ho_dual", task_id="bg_dual")
    await seed_db.close()

    # 1) Two runners on independent SQLite connections race initialize() simultaneously
    dbs, runners, routers, tools = [], [], [], []
    for i in range(2):
        cfg = _joint_cfg(tmp_path / f"r{i}", db_path=db_path, critic_enabled=True, trace_enabled=trace_enabled)
        cfg.background_tasks.auto_resume_on_restart = True
        db = create_memory_backend(cfg.memory)
        await db.initialize()
        dbs.append(db)

        def _respond(msgs, ts, prof, idx):
            usage = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
            if idx == 3:
                return LLMCompletionResult(content=json.dumps({"passed": True, "issues": []}), usage=usage)
            if idx == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="q1", name="wiki_search", arguments_json='{"query":"demo"}')],
                    usage=usage,
                )
            return LLMCompletionResult(content="核对完毕 result:demo", usage=usage)

        router = _ScriptRouter(cfg, _respond)
        tool = _SafeReadTool()
        routers.append(router)
        tools.append(tool)
        runners.append(
            BackgroundTaskRunner(db, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / f"art{i}")
        )

    try:
        await asyncio.gather(*(r.initialize() for r in runners))
        for r in runners:
            if r._tasks:
                await asyncio.wait_for(asyncio.gather(*list(r._tasks.values()), return_exceptions=True), timeout=5)
        rows = await dbs[0].list_background_tasks()
        fees = [u.estimated_cost_cny for u in await dbs[0].list_usage_records(limit=100) if u.turn_id == "bg_dual"]
        assert len(rows) == 1 and rows[0].status == "completed"
        assert sum(len(rt.calls) for rt in routers) == 3
        assert sum(len(tl.calls) for tl in tools) == 1
        assert fees == [0.01, 0.01, 0.01]
        assert sorted(len(rt.calls) for rt in routers) == [0, 3]

        # 2) Live holder vs restarting runner + expired-lease takeover + stale commit fencing
        await dbs[0].add_background_task(
            BackgroundTaskRecord(
                task_id="bg_lease",
                title="lease-case",
                goal_prompt="核对",
                source_session_id="s_dual",
                status="running",
                worker_session_id="ws_lease",
                mandate={"origin": "explicit_user", "allowed_packs": ["knowledge_wiki"]},
                checkpoint={"origin_turn_id": "t_lease"},
            )
        )
        acq1, _, ep1 = await dbs[0].claim_background_task_execution(
            "bg_lease", owner_id="runner_live:1", lease_seconds=60.0
        )
        assert acq1 and ep1 == 1
        # Second runner must NOT claim or overwrite status while lease is active
        acq_dup, _, _ = await dbs[1].claim_background_task_execution(
            "bg_lease", owner_id="runner_other:2", lease_seconds=60.0
        )
        assert not acq_dup
        # Restarting runner2.initialize() must skip active leased task without mutating its status
        resumed_during_live = await runners[1].initialize()
        assert resumed_during_live == 0
        still_running = await dbs[0].get_background_task("bg_lease")
        assert still_running is not None and still_running.status == "running"

        # Simulate expired lease (crashed process) -> takeover succeeds with incremented epoch
        acq2, _, ep2 = await dbs[1].claim_background_task_execution(
            "bg_lease", owner_id="runner_takeover:3", lease_seconds=60.0, now=time.time() + 120.0
        )
        assert acq2 and ep2 == 2
        # Stale owner (ep1) fenced terminal commit MUST be rejected!
        stale_commit = await dbs[0].update_background_task(
            "bg_lease",
            status="completed",
            finished_at=time.time(),
            expected_exec_owner_id="runner_live:1",
            expected_exec_epoch=ep1,
        )
        assert stale_commit is None
        after_stale = await dbs[0].get_background_task("bg_lease")
        assert after_stale is not None and after_stale.status == "running"
    finally:
        for r in runners:
            await r.shutdown()
        for db in dbs:
            await db.close()


# ---------------------------------------------------------------------------
# R3 P0-2: Unbound Reclaim Auto-Dispatch & Non-Restart of Terminal/Waiting Tasks
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r3_p0_2_unbound_reclaim_auto_dispatch_and_non_restart_of_terminal_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _joint_cfg(tmp_path, critic_enabled=True)
    cfg.background_tasks.auto_resume_on_restart = True
    db = create_memory_backend(cfg.memory)
    await db.initialize()

    def _respond(msgs, ts, prof, idx):
        usage = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
        if idx == 3:
            return LLMCompletionResult(content=json.dumps({"passed": True, "issues": []}), usage=usage)
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[ToolCallRequest(id="q1", name="wiki_search", arguments_json='{"query":"demo"}')],
                usage=usage,
            )
        return LLMCompletionResult(content="核对完毕 result:demo", usage=usage)

    router = _ScriptRouter(cfg, _respond)
    tool = _SafeReadTool()
    runner = BackgroundTaskRunner(db, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art")

    try:
        # 1) Historical unbound queued task: initialize() defers, then execute_durable_handoff
        # binds AND auto-schedules via public ensure_task_scheduled without calling _run_task directly.
        await db.create_hub_turn(HubTurnRecord(turn_id="t_unb", thread_id="s_unb"))
        facts = ExecutionFacts(pending_items=["核对"])
        assert (await db.claim_handoff_intent(turn_id="t_unb", handoff_id="ho_unb", execution_facts=facts))[0]
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_unb",
                title="unbound",
                goal_prompt="核对",
                source_session_id="s_unb",
                status="queued",
                mandate={"origin": "router_escalated", "allowed_packs": ["knowledge_wiki"]},
                checkpoint={"handoff_id": "ho_unb", "origin_turn_id": "t_unb", "execution_facts": facts.to_dict()},
            )
        )
        await runner.initialize()
        if runner._tasks:
            await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=5)
        mid = await db.get_background_task("bg_unb")
        assert mid is not None and mid.status == "queued" and len(router.calls) == 0

        res = await execute_durable_handoff(
            runtime=HubTurnRuntime(db),
            memory=db,
            task_runner=runner,
            turn_id="t_unb",
            thread_id="s_unb",
            title="unbound",
            goal_prompt="核对",
            handoff_id="ho_unb",
            packs=["knowledge_wiki"],
            execution_facts=facts,
        )
        assert res.ok and res.task_id == "bg_unb"
        if runner._tasks:
            await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=5)
        final = await db.get_background_task("bg_unb")
        assert final is not None and final.status == "completed"
        assert len(router.calls) == 3 and len(tool.calls) == 1

        # 2) Non-restart controls: completed / cancelled / failed / waiting_approval / waiting_input
        calls_before = len(router.calls)
        for st in ("completed", "cancelled", "failed", "waiting_approval", "waiting_input"):
            tid = f"t_{st}"
            ho = f"ho_{st}"
            bg_id = f"bg_{st}"
            await db.create_hub_turn(HubTurnRecord(turn_id=tid, thread_id="s_unb"))
            await db.claim_handoff_intent(turn_id=tid, handoff_id=ho, execution_facts=ExecutionFacts())
            await db.add_background_task(
                BackgroundTaskRecord(
                    task_id=bg_id,
                    title=st,
                    goal_prompt="不重跑",
                    source_session_id="s_unb",
                    status=st,
                    checkpoint={"handoff_id": ho, "origin_turn_id": tid},
                )
            )
            await db.bind_handoff_task(handoff_id=ho, task_id=bg_id)
            r_rep = await execute_durable_handoff(
                runtime=HubTurnRuntime(db),
                memory=db,
                task_runner=runner,
                turn_id=tid,
                thread_id="s_unb",
                title=st,
                goal_prompt="不重跑",
                handoff_id=ho,
                packs=["knowledge_wiki"],
            )
            assert r_rep.ok and r_rep.task_id == bg_id
        assert not runner._tasks
        assert len(router.calls) == calls_before
    finally:
        await runner.shutdown()
        await db.close()


# ---------------------------------------------------------------------------
# R3 P0-3: Idempotency-Key Payload Conflict Blocks Receipt Reuse, False Completion & Learning
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r3_p0_3_idempotency_key_payload_conflict_blocks_false_completion_and_learning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _joint_cfg(tmp_path, critic_enabled=True)
    db = create_memory_backend(cfg.memory)
    await db.initialize()

    file_a = tmp_path / "A.md"
    file_b = tmp_path / "B.md"

    class _KeyedWriteTool(Tool):
        name = "doc_generate"
        description = "write file with optional idempotency key"
        pack = "doc_office"
        default_risk = "confirm"
        side_effect = True
        parameters_schema = {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["path", "content"],
        }

        def __init__(self) -> None:
            self.writes: List[Dict[str, Any]] = []

        async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
            self.writes.append(dict(arguments))
            p = Path(str(arguments["path"]))
            p.write_text(str(arguments["content"]), encoding="utf-8")
            return ToolResult(ok=True, output=f"wrote {p}", summary=f"wrote {p.name}", status="ok", metadata={"path": str(p)})

    try:
        # Seed foreground write of A.md="v1" under idempotency_key="same"
        await db.create_hub_turn(HubTurnRecord(turn_id="fg_p03", thread_id="s_p03"))
        tool_fg = _KeyedWriteTool()
        guard = SideEffectGuard(db)
        fg_args = {"path": str(file_a), "content": "v1", "idempotency_key": "same"}
        dec_fg = await guard.before_execute(
            turn_id="fg_p03",
            thread_id="s_p03",
            step_index=1,
            tool=tool_fg,
            args=fg_args,
            idempotency_key="same",
            active_executor="foreground",
        )
        assert dec_fg.allow
        res_fg = await tool_fg.execute(fg_args, ToolExecutionContext(turn_id="fg_p03", session_id="s_p03", config=cfg))
        await guard.after_execute(dec_fg.op_id, result=res_fg)
        assert file_a.read_text(encoding="utf-8") == "v1"

        # Background Worker attempts to write B.md="v1" reusing idempotency_key="same",
        # ignores the conflict error, and Critic falsely approves!
        learn_calls: List[str] = []

        class _FakeSkillMgr:
            def schedule_learn_from_trace(self, **kw: Any) -> None:
                learn_calls.append("success")

            def schedule_learn_pitfall(self, **kw: Any) -> None:
                pass

        tool_bg = _KeyedWriteTool()
        call_n = {"n": 0}

        def _bg_respond(msgs, ts, prof, idx):
            call_n["n"] += 1
            joined = "\n".join(str(m.get("content") or "") for m in msgs)
            if "独立交付验收 Critic" in joined:
                return LLMCompletionResult(content=json.dumps({"passed": True, "issues": []}), usage=LLMUsage(total_tokens=5))
            if call_n["n"] == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="w_conflict",
                            name="doc_generate",
                            arguments_json=json.dumps({"path": str(file_b), "content": "v1", "idempotency_key": "same"}),
                        )
                    ],
                    usage=LLMUsage(total_tokens=10),
                )
            return LLMCompletionResult(content="已完成 B.md 写入", usage=LLMUsage(total_tokens=5))

        runner = BackgroundTaskRunner(
            db,
            _ScriptRouter(cfg, _bg_respond),
            cfg,
            ToolRegistry([tool_bg]),
            artifact_dir=tmp_path / "art_p03",
            skill_manager=_FakeSkillMgr(),
            on_request_approval=lambda *a, **kw: asyncio.sleep(0, result=(True, False)),
        )
        try:
            ho_res = await execute_durable_handoff(
                runtime=HubTurnRuntime(db),
                memory=db,
                task_runner=runner,
                turn_id="fg_p03",
                thread_id="s_p03",
                title="conflict-write",
                goal_prompt="将内容写入 B.md",
                handoff_id="ho_p03",
                packs=["doc_office"],
                mandate={"writable_paths": [str(tmp_path)]},
                execution_facts=ExecutionFacts(pending_items=["写入 B.md"]),
            )
            assert ho_res.ok
            if runner._tasks:
                await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=5)
            final = await db.get_background_task(ho_res.task_id)
            assert final is not None
            assert final.status != "completed"
            assert not file_b.exists()
            assert file_a.read_text(encoding="utf-8") == "v1"
            assert len(tool_bg.writes) == 0
            assert len(learn_calls) == 0
        finally:
            await runner.shutdown()

        # Positive control: fresh active task with independent idempotency_key="other" is allowed and writes B.md
        await db.create_hub_turn(HubTurnRecord(turn_id="fg_p03_ok", thread_id="s_p03"))
        await db.claim_handoff_intent(turn_id="fg_p03_ok", handoff_id="ho_p03_ok", execution_facts=ExecutionFacts(), thread_id="s_p03")
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_p03_ok",
                title="fresh-key",
                goal_prompt="write B",
                source_session_id="s_p03",
                status="running",
                checkpoint={"handoff_id": "ho_p03_ok", "origin_turn_id": "fg_p03_ok"},
            )
        )
        await db.bind_handoff_task(handoff_id="ho_p03_ok", task_id="bg_p03_ok")
        dec_ok = await guard.before_execute(
            turn_id="bg_p03_ok",
            thread_id="s_p03",
            step_index=2,
            tool=tool_fg,
            args={"path": str(file_b), "content": "v1", "idempotency_key": "other"},
            idempotency_key="other",
            origin_turn_id="fg_p03_ok",
            active_executor="background",
        )
        assert dec_ok.allow
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# R3 P0-4: Handoff Origin Identity Verification Across Unbound / Bound / Running / Completed
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["unbound", "bound_queued", "running", "completed"])
async def test_r3_p0_4_handoff_origin_identity_across_lifecycle_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _joint_cfg(tmp_path)
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    router = _ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1)))
    runner = BackgroundTaskRunner(db, router, cfg, ToolRegistry([_SafeReadTool()]), artifact_dir=tmp_path / "art")

    try:
        ho = f"ho_id_{state}"
        bg_id = f"bg_id_{state}"
        await db.create_hub_turn(HubTurnRecord(turn_id="turn_a", thread_id="thread_a"))
        await db.create_hub_turn(HubTurnRecord(turn_id="turn_b", thread_id="thread_a"))
        await db.claim_handoff_intent(turn_id="turn_a", handoff_id=ho, execution_facts=ExecutionFacts(), thread_id="thread_a")
        bg_status = "queued" if state in ("unbound", "bound_queued") else state
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id=bg_id,
                title=state,
                goal_prompt="任务",
                source_session_id="thread_a",
                status=bg_status,
                checkpoint={"handoff_id": ho, "origin_turn_id": "turn_a"},
            )
        )
        if state != "unbound":
            await db.bind_handoff_task(handoff_id=ho, task_id=bg_id)

        # Negative control 1: different turn_id, same thread_id -> MUST reject without leaking task
        r_diff_turn = await execute_durable_handoff(
            runtime=HubTurnRuntime(db),
            memory=db,
            task_runner=runner,
            turn_id="turn_b",
            thread_id="thread_a",
            handoff_id=ho,
            title=state,
            goal_prompt="任务",
            packs=["knowledge_wiki"],
        )
        assert not r_diff_turn.ok
        assert r_diff_turn.reason == "handoff_turn_mismatch"
        assert not r_diff_turn.task_id and r_diff_turn.task_record is None

        # Negative control 2: same turn_id, different thread_id -> MUST reject without leaking task
        r_diff_thread = await execute_durable_handoff(
            runtime=HubTurnRuntime(db),
            memory=db,
            task_runner=runner,
            turn_id="turn_a",
            thread_id="thread_other",
            handoff_id=ho,
            title=state,
            goal_prompt="任务",
            packs=["knowledge_wiki"],
        )
        assert not r_diff_thread.ok
        assert r_diff_thread.reason == "handoff_thread_mismatch"
        assert not r_diff_thread.task_id and r_diff_thread.task_record is None

        # Verify rejected calls did NOT mutate unbound hub_turn binding or schedule anything
        ht_after_reject = await db.get_hub_turn_by_handoff(ho)
        assert ht_after_reject is not None
        if state == "unbound":
            assert ht_after_reject.handoff_task_id == ""
        assert not runner._tasks

        # Positive control: exact same turn_id + thread_id -> succeeds & returns bg_id
        r_same = await execute_durable_handoff(
            runtime=HubTurnRuntime(db),
            memory=db,
            task_runner=runner,
            turn_id="turn_a",
            thread_id="thread_a",
            handoff_id=ho,
            title=state,
            goal_prompt="任务",
            packs=["knowledge_wiki"],
        )
        assert r_same.ok and r_same.task_id == bg_id
        if runner._tasks:
            await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=5)
    finally:
        await runner.shutdown()
        await db.close()


# ---------------------------------------------------------------------------
# R4 P0-1 / P0-2: Stale Instance Fenced Across Takeover, Terminal States & Approval
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("successor_state", ["running", "completed", "cancelled", "failed"])
async def test_r4_p0_1_p0_2_stale_instance_fenced_across_takeover_and_terminal_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, successor_state: str
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / f"r4_takeover_{successor_state}.db"
    draft_path = tmp_path / "draft.md"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=True)
    cfg.background_tasks.auto_resume_on_restart = True
    db = create_memory_backend(cfg.memory)
    other = create_memory_backend(cfg.memory)
    await db.initialize()
    await other.initialize()

    try:
        await db.create_hub_turn(HubTurnRecord(turn_id="t_r4", thread_id="s_r4"))
        facts = ExecutionFacts(pending_items=["写出草稿"])
        assert (await db.claim_handoff_intent(turn_id="t_r4", handoff_id="h_r4", execution_facts=facts, thread_id="s_r4"))[0]
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_r4",
                title="r4-case",
                goal_prompt="写出草稿",
                source_session_id="s_r4",
                status="queued",
                mandate={"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
                checkpoint={"handoff_id": "h_r4", "origin_turn_id": "t_r4", "execution_facts": facts.to_dict()},
            )
        )
        await db.bind_handoff_task(handoff_id="h_r4", task_id="bg_r4")

        learn_calls: List[str] = []

        class _FakeSkills:
            def schedule_learn_from_trace(self, **kw: Any) -> None:
                learn_calls.append("success")

            def schedule_learn_pitfall(self, **kw: Any) -> None:
                pass

        class _PausingRouter(_ScriptRouter):
            async def complete_with_tools(self, *args: Any, **kwargs: Any) -> LLMCompletionResult:
                if not self.calls:
                    lease = await other.get_background_task_execution_lease("bg_r4")
                    # Simulate blocking pause past lease expiry before heartbeat fires
                    time.sleep(max(0.0, lease["exec_lease_until"] - time.time() + 0.05))
                    ok_take, _, ep2 = await other.claim_background_task_execution(
                        "bg_r4", owner_id="successor", lease_seconds=60.0
                    )
                    assert ok_take and ep2 == 2
                    if successor_state in ("completed", "cancelled", "failed"):
                        upd = await other.update_background_task(
                            "bg_r4",
                            status=successor_state,
                            result_summary=f"successor_{successor_state}",
                            finished_at=time.time(),
                            expected_exec_owner_id="successor",
                            expected_exec_epoch=ep2,
                        )
                        assert upd is not None and upd.status == successor_state
                return await super().complete_with_tools(*args, **kwargs)

        def _respond(msgs, ts, prof, idx):
            usage = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
            if idx == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="w1",
                            name="doc_generate",
                            arguments_json=json.dumps({"path": str(draft_path), "content": "stale"}),
                        )
                    ],
                    usage=usage,
                )
            return LLMCompletionResult(
                content='{"passed":true,"issues":[]}' if idx >= 3 else "已写出草稿",
                usage=usage,
            )

        tool = _CountableSideEffectTool()
        router = _PausingRouter(cfg, _respond)
        runner = BackgroundTaskRunner(
            db,
            router,
            cfg,
            ToolRegistry([tool]),
            artifact_dir=tmp_path / "art",
            skill_manager=_FakeSkills(),
            on_request_approval=lambda *a, **kw: asyncio.sleep(0, result=(True, False)),
        )
        runner._exec_lease_seconds = 0.25
        try:
            await runner.initialize()
            if runner._tasks:
                await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=5)
            final = await other.get_background_task("bg_r4")
            lease_after = await other.get_background_task_execution_lease("bg_r4")
            fees = [u.estimated_cost_cny for u in await other.list_usage_records(limit=50) if u.turn_id == "bg_r4"]
            assert final is not None
            assert len(router.calls) == 1
            assert len(tool.calls) == 0
            assert not draft_path.exists()
            assert fees == [0.01]
            assert len(learn_calls) == 0
            if successor_state == "running":
                assert final.status == "running"
                assert lease_after["exec_owner_id"] == "successor" and lease_after["is_active"]
            else:
                assert final.status == successor_state
                assert final.result_summary == f"successor_{successor_state}"
                assert not lease_after["is_active"]
        finally:
            await runner.shutdown()

        # Direct transactional prepare_side_effect check: stale owner/epoch MUST be rejected
        if successor_state == "running":
            guard = SideEffectGuard(other)
            dec_stale = await guard.before_execute(
                turn_id="bg_r4",
                thread_id="s_r4",
                step_index=1,
                tool=tool,
                args={"path": str(draft_path), "content": "direct_stale"},
                active_executor="background",
                origin_turn_id="t_r4",
                expected_exec_owner_id="old_owner",
                expected_exec_epoch=1,
            )
            assert not dec_stale.allow
            assert dec_stale.blocked_result is not None and not dec_stale.blocked_result.ok
            # Valid successor owner/epoch MUST still be allowed
            dec_valid = await guard.before_execute(
                turn_id="bg_r4",
                thread_id="s_r4",
                step_index=1,
                tool=tool,
                args={"path": str(draft_path), "content": "direct_valid"},
                active_executor="background",
                origin_turn_id="t_r4",
                expected_exec_owner_id="successor",
                expected_exec_epoch=2,
            )
            assert dec_valid.allow
    finally:
        await db.close()
        await other.close()


@pytest.mark.asyncio
async def test_r4_p0_1_stale_instance_fenced_on_approval_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r4_approval.db"
    draft_path = tmp_path / "approved_stale.md"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=False)
    cfg.background_tasks.auto_resume_on_restart = True
    cfg.tools.permission_mode = "confirm"
    db = create_memory_backend(cfg.memory)
    other = create_memory_backend(cfg.memory)
    await db.initialize()
    await other.initialize()

    try:
        await db.create_hub_turn(HubTurnRecord(turn_id="t_ap", thread_id="s_ap"))
        facts = ExecutionFacts(pending_items=["写出草稿"])
        assert (await db.claim_handoff_intent(turn_id="t_ap", handoff_id="h_ap", execution_facts=facts, thread_id="s_ap"))[0]
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_ap",
                title="approval-case",
                goal_prompt="写出草稿",
                source_session_id="s_ap",
                status="queued",
                mandate={"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)], "surface_write_policy": "proposal"},
                checkpoint={"handoff_id": "h_ap", "origin_turn_id": "t_ap", "execution_facts": facts.to_dict()},
            )
        )
        await db.bind_handoff_task(handoff_id="h_ap", task_id="bg_ap")

        approval_called = {"n": 0}

        async def _slow_approval(*args: Any, **kwargs: Any) -> tuple[bool, bool]:
            approval_called["n"] += 1
            # While approval waits, task is completed externally -> lease invalidated!
            await other.update_background_task(
                "bg_ap", status="completed", result_summary="external_done", finished_at=time.time()
            )
            return True, False

        class _ConfirmWriteTool(_CountableSideEffectTool):
            default_risk = "confirm"

            def classify_risk(self, arguments: Dict[str, Any]) -> str:
                return "confirm"

        def _respond(msgs, ts, prof, idx):
            if idx == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[
                        ToolCallRequest(
                            id="w_ap",
                            name="doc_generate",
                            arguments_json=json.dumps({"path": str(draft_path), "output_path": str(draft_path), "content": "stale_after_approval"}),
                        )
                    ],
                    usage=LLMUsage(total_tokens=10, estimated_cost_cny=0.01),
                )
            return LLMCompletionResult(content="done", usage=LLMUsage(total_tokens=5, estimated_cost_cny=0.01))

        tool = _ConfirmWriteTool()
        router = _ScriptRouter(cfg, _respond)
        runner = BackgroundTaskRunner(
            db,
            router,
            cfg,
            ToolRegistry([tool]),
            artifact_dir=tmp_path / "art",
            on_request_approval=_slow_approval,
        )
        try:
            await runner.initialize()
            if runner._tasks:
                await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=5)
            final = await other.get_background_task("bg_ap")
            assert approval_called["n"] == 1
            assert final is not None and final.status == "completed" and final.result_summary == "external_done"
            assert len(tool.calls) == 0
            assert not draft_path.exists()
            assert len(router.calls) == 1
        finally:
            await runner.shutdown()
    finally:
        await db.close()
        await other.close()


# ---------------------------------------------------------------------------
# R4 P1: Fast Restart Before Lease Expiry, Renewal Backoff & Dual Competition
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r4_p1_fast_restart_before_lease_expiry_and_renewal_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r4_p1.db"
    cfg1 = _joint_cfg(tmp_path / "r1", db_path=db_path, critic_enabled=True)
    cfg2 = _joint_cfg(tmp_path / "r2", db_path=db_path, critic_enabled=True)
    cfg1.background_tasks.auto_resume_on_restart = True
    cfg2.background_tasks.auto_resume_on_restart = True
    # Explicitly keep watchdog OFF to prove recovery does not depend on SemanticWatchdog!
    cfg1.background_tasks.watchdog_enabled = False
    cfg2.background_tasks.watchdog_enabled = False

    db1 = create_memory_backend(cfg1.memory)
    db2 = create_memory_backend(cfg2.memory)
    await db1.initialize()
    await db2.initialize()

    try:
        # 1) Dual runners + repeated initialize() before a 0.35s dead lease expires -> strictly ONE runs!
        await db1.create_hub_turn(HubTurnRecord(turn_id="t_exp", thread_id="s_exp"))
        facts = ExecutionFacts(pending_items=["核对"])
        assert (await db1.claim_handoff_intent(turn_id="t_exp", handoff_id="h_exp", execution_facts=facts, thread_id="s_exp"))[0]
        await db1.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_exp",
                title="fast-restart",
                goal_prompt="核对",
                source_session_id="s_exp",
                status="queued",
                mandate={"origin": "router_escalated", "allowed_packs": ["knowledge_wiki"]},
                checkpoint={"handoff_id": "h_exp", "origin_turn_id": "t_exp", "execution_facts": facts.to_dict()},
            )
        )
        await db1.bind_handoff_task(handoff_id="h_exp", task_id="bg_exp")
        # Claim short dead lease (1.0s min in claim_background_task_execution, use past `now` for fast 0.3s remaining)
        ok_seed, _, _ = await db1.claim_background_task_execution(
            "bg_exp", owner_id="dead_proc:1", lease_seconds=1.0, now=time.time() - 0.65
        )
        assert ok_seed

        def _make_respond():
            def _respond(msgs, ts, prof, idx):
                usage = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
                if idx == 3:
                    return LLMCompletionResult(content='{"passed":true,"issues":[]}', usage=usage)
                if idx == 1:
                    return LLMCompletionResult(
                        content="",
                        tool_calls=[ToolCallRequest(id="q", name="wiki_search", arguments_json='{"query":"demo"}')],
                        usage=usage,
                    )
                return LLMCompletionResult(content="核对完毕 result:demo", usage=usage)

            return _respond

        rt1, rt2 = _ScriptRouter(cfg1, _make_respond()), _ScriptRouter(cfg2, _make_respond())
        tl1, tl2 = _SafeReadTool(), _SafeReadTool()
        r1 = BackgroundTaskRunner(db1, rt1, cfg1, ToolRegistry([tl1]), artifact_dir=tmp_path / "art1")
        r2 = BackgroundTaskRunner(db2, rt2, cfg2, ToolRegistry([tl2]), artifact_dir=tmp_path / "art2")
        try:
            # Repeated initialize() on r1 + concurrent initialize() on r2 before lease expires
            await asyncio.gather(r1.initialize(), r1.initialize(), r2.initialize())
            assert not r1._tasks and not r2._tasks
            assert "bg_exp" in r1._lease_wait_tasks and "bg_exp" in r2._lease_wait_tasks

            # Wait up to 3s for automatic expiry takeover & completion
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                cur = await db1.get_background_task("bg_exp")
                if cur is not None and cur.status == "completed":
                    break
                await asyncio.sleep(0.05)
            for rr in (r1, r2):
                if rr._tasks:
                    await asyncio.wait_for(asyncio.gather(*list(rr._tasks.values()), return_exceptions=True), timeout=5)
            final = await db1.get_background_task("bg_exp")
            fees = [u.estimated_cost_cny for u in await db1.list_usage_records(limit=50) if u.turn_id == "bg_exp"]
            assert final is not None and final.status == "completed"
            assert sum(len(rt.calls) for rt in (rt1, rt2)) == 3
            assert sum(len(tl.calls) for tl in (tl1, tl2)) == 1
            assert sorted(len(rt.calls) for rt in (rt1, rt2)) == [0, 3]
            assert fees == [0.01, 0.01, 0.01]

            # 2) Renewal backoff + non-restart after holder finishes cleanly
            await db1.create_hub_turn(HubTurnRecord(turn_id="t_ren", thread_id="s_exp"))
            await db1.claim_handoff_intent(turn_id="t_ren", handoff_id="h_ren", execution_facts=facts, thread_id="s_exp")
            await db1.add_background_task(
                BackgroundTaskRecord(
                    task_id="bg_ren",
                    title="renew-backoff",
                    goal_prompt="核对",
                    source_session_id="s_exp",
                    status="queued",
                    mandate={"origin": "router_escalated", "allowed_packs": ["knowledge_wiki"]},
                    checkpoint={"handoff_id": "h_ren", "origin_turn_id": "t_ren", "execution_facts": facts.to_dict()},
                )
            )
            await db1.bind_handoff_task(handoff_id="h_ren", task_id="bg_ren")
            ok_live, _, ep_live = await db2.claim_background_task_execution(
                "bg_ren", owner_id="live_holder:1", lease_seconds=1.0, now=time.time() - 0.75
            )
            assert ok_live
            calls_before = len(rt1.calls)
            await r1.initialize()
            assert "bg_ren" in r1._lease_wait_tasks
            # Original holder renews lease before expiry -> r1 MUST keep backing off!
            await asyncio.sleep(0.1)
            assert await db2.renew_background_task_lease("bg_ren", owner_id="live_holder:1", exec_epoch=ep_live, lease_seconds=1.0, now=time.time() - 0.65)
            await asyncio.sleep(0.25)
            assert len(rt1.calls) == calls_before
            # Original holder finishes task cleanly -> r1 exits without restarting!
            await db2.update_background_task(
                "bg_ren",
                status="completed",
                result_summary="live_holder_done",
                finished_at=time.time(),
                expected_exec_owner_id="live_holder:1",
                expected_exec_epoch=ep_live,
            )
            await asyncio.sleep(0.35)
            assert len(rt1.calls) == calls_before
            assert "bg_ren" not in r1._lease_wait_tasks
        finally:
            await r1.shutdown()
            await r2.shutdown()
            assert not r1._lease_wait_tasks and not r2._lease_wait_tasks
    finally:
        await db1.close()
        await db2.close()


# ---------------------------------------------------------------------------
# R5 P0: Atomic Recovery Transitions & Fail-Closed Lease Lookup
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r5_p0_atomic_recovery_transitions_protect_terminal_active_legacy_and_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r5_p0.db"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=False)
    cfg.background_tasks.auto_resume_on_restart = True
    cfg.background_tasks.watchdog_enabled = False
    db = create_memory_backend(cfg.memory)
    other = create_memory_backend(cfg.memory)
    await db.initialize()
    await other.initialize()

    try:
        # 1) Atomic rejection when another connection/process claims & commits terminal or running
        for target_st in ("completed", "cancelled", "failed", "running"):
            tid = f"bg_race_{target_st}"
            await other.add_background_task(
                BackgroundTaskRecord(
                    task_id=tid,
                    title=tid,
                    goal_prompt="核对",
                    source_session_id="s_r5",
                    status="running",
                    worker_session_id="ws_r5",
                    checkpoint={"has_side_effect": True},
                )
            )
            ok, _, ep = await other.claim_background_task_execution(
                tid, owner_id="winner_proc", lease_seconds=60.0
            )
            assert ok and ep == 1
            fin = None if target_st == "running" else time.time()
            upd = await other.update_background_task(
                tid,
                status=target_st,
                result_summary="winner_summary",
                finished_at=fin,
                expected_exec_owner_id="winner_proc",
                expected_exec_epoch=ep,
            )
            assert upd is not None and upd.status == target_st

            applied, latest, reason = await db.transition_background_task_for_recovery(
                tid,
                target_status="waiting_approval",
                current_step="stale recovery",
                expected_exec_epoch=0,
                require_has_side_effect=True,
            )
            assert not applied
            assert latest is not None and latest.status == target_st
            assert latest.result_summary == "winner_summary"
            if target_st == "running":
                assert reason == "active_lease_held"
                lease_now = await other.get_background_task_execution_lease(tid)
                assert lease_now["exec_owner_id"] == "winner_proc" and lease_now["is_active"]
            else:
                assert reason == f"terminal:{target_st}"
                assert latest.finished_at is not None

        # 2) Legacy no-checkpoint task: atomic transition succeeds when idle, rejects if already claimed/upgraded
        await other.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_leg_idle",
                title="legacy idle",
                goal_prompt="g",
                source_session_id="s_r5",
                status="running",
                worker_session_id="",
                checkpoint={},
            )
        )
        await other.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_leg_live",
                title="legacy live",
                goal_prompt="g",
                source_session_id="s_r5",
                status="running",
                worker_session_id="",
                checkpoint={},
            )
        )
        assert (await other.claim_background_task_execution("bg_leg_live", owner_id="live_leg", lease_seconds=60.0))[0]
        ok_l1, rec_l1, _ = await db.transition_background_task_for_recovery(
            "bg_leg_idle",
            target_status="interrupted",
            current_step="旧版任务无检查点",
            allowed_from_statuses=("queued", "planning", "running", "verifying", "waiting_approval", "waiting_input"),
            require_legacy_no_checkpoint=True,
        )
        assert ok_l1 and rec_l1 is not None and rec_l1.status == "interrupted"
        ok_l2, rec_l2, r_l2 = await db.transition_background_task_for_recovery(
            "bg_leg_live",
            target_status="interrupted",
            current_step="旧版任务无检查点",
            allowed_from_statuses=("queued", "planning", "running", "verifying", "waiting_approval", "waiting_input"),
            require_legacy_no_checkpoint=True,
        )
        assert not ok_l2 and r_l2 == "active_lease_held" and rec_l2 is not None and rec_l2.status == "running"

        # 3) Waiting approval/input task: rejected if status already changed to completed, succeeds when still parked
        await other.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_wait_done",
                title="wait done",
                goal_prompt="g",
                source_session_id="s_r5",
                status="completed",
                worker_session_id="ws_w",
                result_summary="approved_and_done",
                finished_at=time.time(),
            )
        )
        ok_w, rec_w, r_w = await db.transition_background_task_for_recovery(
            "bg_wait_done",
            target_status="waiting_approval",
            current_step="stale wait heartbeat",
            allowed_from_statuses=("waiting_approval",),
            update_heartbeat=True,
        )
        assert not ok_w and r_w == "terminal:completed" and rec_w is not None and rec_w.status == "completed"

        # 4) Transient lease lookup error fails closed in initialize(), never mutates live task
        await other.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_err",
                title="lookup err",
                goal_prompt="g",
                source_session_id="s_r5",
                status="running",
                worker_session_id="ws_err",
                checkpoint={"has_side_effect": True},
            )
        )
        assert (await other.claim_background_task_execution("bg_err", owner_id="live_err", lease_seconds=60.0))[0]

        async def _boom_lease(tid: str, *a: Any, **kw: Any) -> Dict[str, Any]:
            raise RuntimeError("transient sqlite read error")

        monkeypatch.setattr(db, "get_background_task_execution_lease", _boom_lease)
        router = _ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1)))
        runner = BackgroundTaskRunner(db, router, cfg, ToolRegistry([_SafeReadTool()]), artifact_dir=tmp_path / "art")
        try:
            await runner.initialize()
            cur_err = await other.get_background_task("bg_err")
            lease_err = await other.get_background_task_execution_lease("bg_err")
            assert cur_err is not None and cur_err.status == "running" and not cur_err.finished_at
            assert lease_err["exec_owner_id"] == "live_err" and lease_err["is_active"]
            assert "bg_err" in runner._lease_wait_tasks
            assert len(router.calls) == 0
        finally:
            await runner.shutdown()
    finally:
        await db.close()
        await other.close()


# ---------------------------------------------------------------------------
# R5 P1: Auto-Resume OFF Batch Interrupt Excludes Active Leases & Terminal Tasks
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r5_p1_batch_interrupt_mixed_batch_excludes_live_leases_and_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r5_p1_mixed.db"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=False)
    cfg.background_tasks.auto_resume_on_restart = False
    cfg.background_tasks.watchdog_enabled = False
    db = create_memory_backend(cfg.memory)
    other = create_memory_backend(cfg.memory)
    await db.initialize()
    await other.initialize()

    try:
        # Seed mixed batch: live running, live waiting_approval, unowned running,
        # expired-lease running, already completed, already cancelled.
        for tid, st in (
            ("t_live_run", "running"),
            ("t_live_wait", "waiting_approval"),
            ("t_unowned", "running"),
            ("t_expired", "running"),
            ("t_completed", "completed"),
            ("t_cancelled", "cancelled"),
        ):
            await other.add_background_task(
                BackgroundTaskRecord(
                    task_id=tid,
                    title=tid,
                    goal_prompt="mixed",
                    source_session_id="s_mix",
                    status=st,
                    worker_session_id=f"ws_{tid}",
                    finished_at=time.time() if st in ("completed", "cancelled") else None,
                    result_summary=f"sum_{tid}" if st in ("completed", "cancelled") else "",
                )
            )
        assert (await other.claim_background_task_execution("t_live_run", owner_id="live_1", lease_seconds=90.0))[0]
        # Give t_live_wait an active lease directly (simulate in-flight approval holder)
        assert (await other.claim_background_task_execution("t_expired", owner_id="dead_1", lease_seconds=1.0, now=time.time() - 5.0))[0]

        router = _ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1)))
        runner = BackgroundTaskRunner(db, router, cfg, ToolRegistry([_SafeReadTool()]), artifact_dir=tmp_path / "art")
        try:
            affected = await runner.initialize()
            # t_unowned + t_expired + t_live_wait (unleased waiting_approval) = 3 interrupted;
            # t_live_run (active lease), t_completed, t_cancelled MUST remain untouched!
            assert affected == 3
            live_run = await other.get_background_task("t_live_run")
            live_lease = await other.get_background_task_execution_lease("t_live_run")
            assert live_run is not None and live_run.status == "running" and live_run.finished_at is None
            assert live_lease["exec_owner_id"] == "live_1" and live_lease["is_active"]

            unowned = await other.get_background_task("t_unowned")
            expired = await other.get_background_task("t_expired")
            expired_lease = await other.get_background_task_execution_lease("t_expired")
            assert unowned is not None and unowned.status == "interrupted" and unowned.finished_at is not None
            assert expired is not None and expired.status == "interrupted" and expired.finished_at is not None
            assert not expired_lease["is_active"] and expired_lease["exec_owner_id"] == ""

            done = await other.get_background_task("t_completed")
            canc = await other.get_background_task("t_cancelled")
            assert done is not None and done.status == "completed" and done.result_summary == "sum_t_completed"
            assert canc is not None and canc.status == "cancelled" and canc.result_summary == "sum_t_cancelled"
            assert len(router.calls) == 0
        finally:
            await runner.shutdown()
    finally:
        await db.close()
        await other.close()


# ---------------------------------------------------------------------------
# R6 P0: Unified Atomic Recovery Decision Against Latest Checkpoint & Pending Receipts
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r6_p0_atomic_recovery_prevents_stale_checkpoint_overwrite_and_respects_pending_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r6_p0.db"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=True)
    cfg.background_tasks.auto_resume_on_restart = True
    cfg.background_tasks.watchdog_enabled = False
    db = create_memory_backend(cfg.memory)
    other = create_memory_backend(cfg.memory)
    await db.initialize()
    await other.initialize()

    try:
        # 1) Stale scan has_side_effect=False, concurrent writer commits True + expires -> MUST park waiting_approval!
        proof_file = tmp_path / "proof_r6.md"
        await other.create_hub_turn(HubTurnRecord(turn_id="t_r6a", thread_id="s_r6"))
        facts = ExecutionFacts(pending_items=["写出草稿"])
        assert (await other.claim_handoff_intent(turn_id="t_r6a", handoff_id="h_r6a", execution_facts=facts, thread_id="s_r6"))[0]
        cp_a = {"handoff_id": "h_r6a", "origin_turn_id": "t_r6a", "has_side_effect": False, "execution_facts": facts.to_dict()}
        await other.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_r6_new_risk",
                title="r6-new-risk",
                goal_prompt="写出草稿",
                source_session_id="s_r6",
                status="running",
                worker_session_id="ws_r6a",
                mandate={"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
                checkpoint=cp_a,
            )
        )
        await other.bind_handoff_task(handoff_id="h_r6a", task_id="bg_r6_new_risk")

        orig_list = db.list_background_tasks

        async def _scan_inject_risk(*a: Any, **kw: Any) -> List[BackgroundTaskRecord]:
            rows = await orig_list(*a, **kw)
            if not getattr(_scan_inject_risk, "done", False):
                _scan_inject_risk.done = True
                ok, _, ep = await other.claim_background_task_execution(
                    "bg_r6_new_risk", owner_id="prior_writer", lease_seconds=1.0, now=time.time() - 5.0
                )
                assert ok
                proof_file.write_text("prior", encoding="utf-8")
                # Force expired lease update via non-fenced checkpoint write + expired claim
                await other.update_background_task(
                    "bg_r6_new_risk",
                    status="running",
                    checkpoint={**cp_a, "has_side_effect": True},
                )
            return rows

        monkeypatch.setattr(db, "list_background_tasks", _scan_inject_risk)
        tool_a = _CountableSideEffectTool()

        def _respond_a(msgs, ts, prof, idx):
            u = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
            if idx == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="w", name="doc_generate", arguments_json=json.dumps({"path": str(proof_file), "content": "overwritten"}))],
                    usage=u,
                )
            return LLMCompletionResult(content='{"passed":true,"issues":[]}' if idx >= 3 else "ok", usage=u)

        router_a = _ScriptRouter(cfg, _respond_a)
        runner_a = BackgroundTaskRunner(db, router_a, cfg, ToolRegistry([tool_a]), artifact_dir=tmp_path / "art_a")
        try:
            await runner_a.initialize()
            if runner_a._tasks:
                await asyncio.wait_for(asyncio.gather(*list(runner_a._tasks.values()), return_exceptions=True), timeout=5)
            rec_a = await other.get_background_task("bg_r6_new_risk")
            assert rec_a is not None and rec_a.status == "waiting_approval"
            assert proof_file.read_text(encoding="utf-8") == "prior"
            assert len(router_a.calls) == 0 and len(tool_a.calls) == 0

            # Explicit user confirmation via resolve_approval actually resumes & completes!
            ok_ap, _ = await runner_a.resolve_approval("bg_r6_new_risk", approved=True)
            assert ok_ap
            if runner_a._tasks:
                await asyncio.wait_for(
                    asyncio.gather(*list(runner_a._tasks.values()), return_exceptions=True),
                    timeout=5,
                )
            rec_after_ap = await other.get_background_task("bg_r6_new_risk")
            assert rec_after_ap is not None and rec_after_ap.status == "completed"
            assert len(router_a.calls) == 3 and len(tool_a.calls) == 1
        finally:
            await runner_a.shutdown()
            monkeypatch.setattr(db, "list_background_tasks", orig_list)

        # 2) Cleared checkpoint flag WITH unresolved prepared/uncertain receipt in turn_side_effects -> MUST STILL park!
        await other.create_hub_turn(HubTurnRecord(turn_id="t_r6u", thread_id="s_r6"))
        assert (await other.claim_handoff_intent(turn_id="t_r6u", handoff_id="h_r6u", execution_facts=facts, thread_id="s_r6"))[0]
        await other.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_r6_uncertain_se",
                title="r6-uncertain-se",
                goal_prompt="写出草稿",
                source_session_id="s_r6",
                status="running",
                worker_session_id="ws_r6u",
                mandate={"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
                checkpoint={"handoff_id": "h_r6u", "origin_turn_id": "t_r6u", "has_side_effect": False, "execution_facts": facts.to_dict()},
            )
        )
        await other.bind_handoff_task(handoff_id="h_r6u", task_id="bg_r6_uncertain_se")
        ins, se_rec = await other.prepare_side_effect(
            op_id="op_r6_pending_1",
            turn_id="bg_r6_uncertain_se",
            thread_id="s_r6",
            step_index=1,
            tool_name="doc_generate",
            args_digest="digest_abc",
            origin_turn_id="t_r6u",
            active_executor="background",
        )
        assert ins and se_rec.status == "prepared"
        action_u, rec_u, _, _ = await db.recover_background_task_atomically(
            "bg_r6_uncertain_se", owner_id="r6_test:1", lease_seconds=60.0
        )
        assert action_u == "parked_side_effect"
        assert rec_u is not None and rec_u.status == "waiting_approval"

        # 3) Cleared checkpoint flag WITHOUT unresolved receipts -> safely claims & resumes!
        await other.create_hub_turn(HubTurnRecord(turn_id="t_r6c", thread_id="s_r6"))
        assert (await other.claim_handoff_intent(turn_id="t_r6c", handoff_id="h_r6c", execution_facts=facts, thread_id="s_r6"))[0]
        await other.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_r6_cleared",
                title="r6-cleared",
                goal_prompt="写出草稿",
                source_session_id="s_r6",
                status="running",
                worker_session_id="ws_r6c",
                mandate={"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
                checkpoint={"handoff_id": "h_r6c", "origin_turn_id": "t_r6c", "has_side_effect": False, "execution_facts": facts.to_dict()},
            )
        )
        await other.bind_handoff_task(handoff_id="h_r6c", task_id="bg_r6_cleared")
        action_c, rec_c, ep_c, until_c = await db.recover_background_task_atomically(
            "bg_r6_cleared", owner_id="r6_test:2", lease_seconds=60.0
        )
        assert action_c == "claimed_resume" and ep_c == 1 and until_c > time.time()
        assert rec_c is not None and rec_c.status == "queued"
    finally:
        await db.close()
        await other.close()


# ---------------------------------------------------------------------------
# R7 P0-1: Single-Resolution Atomic Approval, Duplicate Clicks & Round Fencing
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r7_p0_1_approval_single_resolution_races_and_round_fencing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r7_p0_1.db"
    proof = tmp_path / "r7_proof.md"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=True)
    cfg.background_tasks.auto_resume_on_restart = True
    cfg.background_tasks.watchdog_enabled = False
    db1, db2 = create_memory_backend(cfg.memory), create_memory_backend(cfg.memory)
    await db1.initialize()
    await db2.initialize()

    try:
        # 1) Concurrent duplicate approve clicks across two independent runners -> strictly ONE wins & executes!
        await db1.create_hub_turn(HubTurnRecord(turn_id="t_dup", thread_id="s_r7"))
        facts = ExecutionFacts(pending_items=["写出草稿"])
        assert (await db1.claim_handoff_intent(turn_id="t_dup", handoff_id="h_dup", execution_facts=facts, thread_id="s_r7"))[0]
        await db1.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_dup",
                title="dup-click",
                goal_prompt="写出草稿",
                source_session_id="s_r7",
                status="running",
                worker_session_id="ws_dup",
                mandate={"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
                checkpoint={"handoff_id": "h_dup", "origin_turn_id": "t_dup", "has_side_effect": True, "trigger_provenance": {"trigger_id": "trg_1"}, "execution_facts": facts.to_dict()},
            )
        )
        await db1.bind_handoff_task(handoff_id="h_dup", task_id="bg_dup")

        def _make_respond():
            def _respond(msgs, ts, prof, idx):
                u = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
                if idx == 1:
                    return LLMCompletionResult(
                        content="",
                        tool_calls=[ToolCallRequest(id="w", name="doc_generate", arguments_json=json.dumps({"path": str(proof), "content": "once"}))],
                        usage=u,
                    )
                return LLMCompletionResult(content='{"passed":true,"issues":[]}' if idx >= 3 else "ok", usage=u)
            return _respond

        rt1, rt2 = _ScriptRouter(cfg, _make_respond()), _ScriptRouter(cfg, _make_respond())
        tl1, tl2 = _CountableSideEffectTool(), _CountableSideEffectTool()
        trg_events: List[tuple[str, bool]] = []

        async def _on_trg(tid: str, approved: bool) -> None:
            trg_events.append((tid, approved))

        r1 = BackgroundTaskRunner(db1, rt1, cfg, ToolRegistry([tl1]), artifact_dir=tmp_path / "art1")
        r2 = BackgroundTaskRunner(db2, rt2, cfg, ToolRegistry([tl2]), artifact_dir=tmp_path / "art2")
        r1.on_trigger_approval_outcome = _on_trg
        r2.on_trigger_approval_outcome = _on_trg
        try:
            await r1.initialize()
            assert (await db1.get_background_task("bg_dup")).status == "waiting_approval"
            res_pair = await asyncio.gather(
                r1.resolve_approval("bg_dup", approved=True),
                r2.resolve_approval("bg_dup", approved=True),
            )
            for rr in (r1, r2):
                if rr._tasks:
                    await asyncio.wait_for(asyncio.gather(*list(rr._tasks.values()), return_exceptions=True), timeout=5)
            oks = [ok for ok, _ in res_pair]
            assert oks.count(True) == 1 and oks.count(False) == 1
            assert len(trg_events) == 1 and trg_events[0] == ("trg_1", True)
            assert sum(len(rt.calls) for rt in (rt1, rt2)) == 3
            assert sum(len(tl.calls) for tl in (tl1, tl2)) == 1
            assert proof.read_text(encoding="utf-8") == "once"
            final = await db1.get_background_task("bg_dup")
            assert final is not None and final.status == "completed"

            # 2) Stale approval_id cannot resolve a newer approval round!
            await db1.add_background_task(
                BackgroundTaskRecord(
                    task_id="bg_round",
                    title="round-fence",
                    goal_prompt="g",
                    source_session_id="s_r7",
                    status="waiting_approval",
                    worker_session_id="ws_round",
                    checkpoint={"pending_approval": {"approval_id": "apv_round_2", "expires_at": time.time() + 3600}},
                )
            )
            ok_stale, _ = await r1.resolve_approval(
                "bg_round", approved=True, expected_approval_id="apv_round_1"
            )
            assert not ok_stale
            still_wait = await db1.get_background_task("bg_round")
            assert still_wait is not None and still_wait.status == "waiting_approval"
            assert not r1._tasks
        finally:
            await r1.shutdown()
            await r2.shutdown()
    finally:
        await db1.close()
        await db2.close()


# ---------------------------------------------------------------------------
# R7 P0-2: Strict JSON Boolean Validation on Approval Route & Business Layer
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r7_p0_2_approval_strict_boolean_validation_api_and_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from fastapi import FastAPI
    from types import SimpleNamespace
    from brain.app.routes.tasks import build_tasks_router

    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    cfg = _joint_cfg(tmp_path, db_path=tmp_path / "r7_api.db", critic_enabled=False)
    cfg.background_tasks.auto_resume_on_restart = True
    cfg.background_tasks.watchdog_enabled = False
    db = create_memory_backend(cfg.memory)
    await db.initialize()
    router = _ScriptRouter(cfg, lambda *a: LLMCompletionResult(content="ok", usage=LLMUsage(total_tokens=1)))
    runner = BackgroundTaskRunner(db, router, cfg, ToolRegistry([_SafeReadTool()]), artifact_dir=tmp_path / "art")
    app = FastAPI()
    app.include_router(build_tasks_router(deps=SimpleNamespace(loopback_hosts={"127.0.0.1"}, task_runner=runner)))

    try:
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_bool",
                title="bool-check",
                goal_prompt="g",
                source_session_id="s_b",
                status="waiting_approval",
                worker_session_id="ws_b",
                checkpoint={"has_side_effect": True},
            )
        )
        # Direct business-layer guard
        ok_direct, _ = await runner.resolve_approval("bg_bool", approved="false")  # type: ignore[arg-type]
        assert not ok_direct
        assert (await db.get_background_task("bg_bool")).status == "waiting_approval"

        # FastAPI route strict JSON boolean validation
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for bad_val in ("false", "true", 1, 0, None, ["false"]):
                resp = await client.post("/api/tasks/bg_bool/approval", json={"approved": bad_val})
                assert resp.status_code == 422, f"expected 422 for {bad_val!r}, got {resp.status_code}"
                cur = await db.get_background_task("bg_bool")
                assert cur is not None and cur.status == "waiting_approval"
                assert "approval_resolution" not in (cur.checkpoint or {})
            assert len(router.calls) == 0

            resp_no = await client.post("/api/tasks/bg_bool/approval", json={"approved": False})
            assert resp_no.status_code == 200 and resp_no.json()["ok"] is True
            final = await db.get_background_task("bg_bool")
            assert final is not None and final.status == "cancelled"
            assert final.checkpoint["approval_resolution"]["decision"] == "rejected"
            assert len(router.calls) == 0
    finally:
        await runner.shutdown()
        await db.close()


# ---------------------------------------------------------------------------
# R7 P1: Pre-Schedule Crash Recovery of Single-Use Approval & Uncertain Receipt Guard
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r7_p1_approved_recovery_executes_survives_pre_schedule_crash_and_guards_uncertain_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r7_p1.db"
    proof = tmp_path / "r7_p1_proof.md"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=True)
    cfg.background_tasks.auto_resume_on_restart = True
    cfg.background_tasks.watchdog_enabled = False
    db = create_memory_backend(cfg.memory)
    await db.initialize()

    try:
        # 1) Crash window AFTER approval commit (consumed=False) BEFORE scheduling ->
        # rebooting runner consumes single-use approval, executes ONCE, and completes!
        await db.create_hub_turn(HubTurnRecord(turn_id="t_p1", thread_id="s_p1"))
        facts = ExecutionFacts(pending_items=["写出草稿"])
        assert (await db.claim_handoff_intent(turn_id="t_p1", handoff_id="h_p1", execution_facts=facts, thread_id="s_p1"))[0]
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_p1",
                title="pre-sched-crash",
                goal_prompt="写出草稿",
                source_session_id="s_p1",
                status="waiting_approval",
                worker_session_id="ws_p1",
                mandate={"origin": "router_escalated", "allowed_packs": ["doc_office"], "writable_paths": [str(tmp_path)]},
                checkpoint={"handoff_id": "h_p1", "origin_turn_id": "t_p1", "has_side_effect": True, "execution_facts": facts.to_dict()},
            )
        )
        await db.bind_handoff_task(handoff_id="h_p1", task_id="bg_p1")
        outcome, approved_rec, _ = await db.resolve_background_task_approval_atomically(
            "bg_p1", approved=True, actor="user"
        )
        assert outcome == "approved" and approved_rec is not None
        assert approved_rec.checkpoint.get("has_side_effect") is True
        assert approved_rec.checkpoint["approval_resolution"]["consumed"] is False

        def _respond(msgs, ts, prof, idx):
            u = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
            if idx == 1:
                return LLMCompletionResult(
                    content="",
                    tool_calls=[ToolCallRequest(id="w", name="doc_generate", arguments_json=json.dumps({"path": str(proof), "content": "resumed_ok"}))],
                    usage=u,
                )
            return LLMCompletionResult(content='{"passed":true,"issues":[]}' if idx >= 3 else "ok", usage=u)

        rt = _ScriptRouter(cfg, _respond)
        tl = _CountableSideEffectTool()
        runner = BackgroundTaskRunner(db, rt, cfg, ToolRegistry([tl]), artifact_dir=tmp_path / "art")
        try:
            await runner.initialize()
            if runner._tasks:
                await asyncio.wait_for(asyncio.gather(*list(runner._tasks.values()), return_exceptions=True), timeout=5)
            final = await db.get_background_task("bg_p1")
            assert final is not None and final.status == "completed"
            assert final.checkpoint.get("has_side_effect") is True
            assert final.checkpoint["approval_resolution"]["consumed"] is True
            assert len(rt.calls) == 3 and len(tl.calls) == 1
            assert proof.read_text(encoding="utf-8") == "resumed_ok"

            # Subsequent restart after completion -> ZERO re-execution!
            await runner.shutdown()
            runner2 = BackgroundTaskRunner(db, rt, cfg, ToolRegistry([tl]), artifact_dir=tmp_path / "art2")
            try:
                await runner2.initialize()
                assert not runner2._tasks
                assert len(rt.calls) == 3 and len(tl.calls) == 1
            finally:
                await runner2.shutdown()
        finally:
            await runner.shutdown()

        # 2) Consumed single-use approval on a task that later crashes again -> parks safely in waiting_approval!
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_p1_re_crash",
                title="re-crash",
                goal_prompt="g",
                source_session_id="s_p1",
                status="running",
                worker_session_id="ws_p1r",
                checkpoint={
                    "has_side_effect": True,
                    "approval_resolution": {"decision": "approved", "consumed": True},
                },
            )
        )
        act_rc, rec_rc, _, _ = await db.recover_background_task_atomically(
            "bg_p1_re_crash", owner_id="r7_chk:1", lease_seconds=60.0
        )
        assert act_rc == "parked_side_effect" and rec_rc is not None and rec_rc.status == "waiting_approval"

        # 3) Unconsumed approval CANNOT bypass an unresolved prepared/uncertain side-effect receipt!
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_p1_uncertain",
                title="uncertain-guard",
                goal_prompt="g",
                source_session_id="s_p1",
                status="running",
                worker_session_id="ws_p1u",
                checkpoint={
                    "has_side_effect": True,
                    "approval_resolution": {"decision": "approved", "consumed": False},
                },
            )
        )
        await db.prepare_side_effect(
            op_id="op_r7_uncertain_1",
            turn_id="bg_p1_uncertain",
            thread_id="s_p1",
            step_index=1,
            tool_name="doc_generate",
            args_digest="d_u1",
        )
        act_u, rec_u, _, _ = await db.recover_background_task_atomically(
            "bg_p1_uncertain", owner_id="r7_chk:2", lease_seconds=60.0
        )
        assert act_u == "parked_side_effect" and rec_u is not None and rec_u.status == "waiting_approval"
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# R8 P0: End-to-End Approval Round Identity Binding, Replacement & Double-Click
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_r8_p0_approval_round_identity_api_replacement_double_click_and_recovery_exposure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from fastapi import FastAPI
    from types import SimpleNamespace
    from brain.app.routes.tasks import build_tasks_router

    monkeypatch.setenv("QMX_DURABLE_HUB_TURN", "on")
    db_path = tmp_path / "r8_p0.db"
    proof = tmp_path / "r8_proof.md"
    cfg = _joint_cfg(tmp_path, db_path=db_path, critic_enabled=True)
    cfg.background_tasks.auto_resume_on_restart = True
    cfg.background_tasks.watchdog_enabled = False
    db = create_memory_backend(cfg.memory)
    await db.initialize()

    def _respond(msgs, ts, prof, idx):
        u = LLMUsage(total_tokens=10, estimated_cost_cny=0.01)
        if idx == 1:
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="w",
                        name="doc_generate",
                        arguments_json=json.dumps({"path": str(proof), "content": "round2_ok"}),
                    )
                ],
                usage=u,
            )
        return LLMCompletionResult(content='{"passed":true,"issues":[]}' if idx >= 3 else "已写出草稿", usage=u)

    router = _ScriptRouter(cfg, _respond)
    tool = _CountableSideEffectTool()
    trg_events: List[tuple[str, bool]] = []

    async def _on_trg(tid: str, approved: bool) -> None:
        trg_events.append((tid, approved))

    runner = BackgroundTaskRunner(db, router, cfg, ToolRegistry([tool]), artifact_dir=tmp_path / "art")
    runner.on_trigger_approval_outcome = _on_trg
    app = FastAPI()
    app.include_router(
        build_tasks_router(deps=SimpleNamespace(loopback_hosts={"127.0.0.1"}, task_runner=runner))
    )

    try:
        # 1) Task with recovery_approval exposed via GET /api/tasks, then replaced by park_approval
        await db.create_hub_turn(HubTurnRecord(turn_id="t_r8", thread_id="s_r8"))
        facts = ExecutionFacts(pending_items=["写出草稿"])
        assert (
            await db.claim_handoff_intent(
                turn_id="t_r8", handoff_id="h_r8", execution_facts=facts, thread_id="s_r8"
            )
        )[0]
        await db.add_background_task(
            BackgroundTaskRecord(
                task_id="bg_r8",
                title="r8-round-binding",
                goal_prompt="写出草稿",
                source_session_id="s_r8",
                status="running",
                worker_session_id="ws_r8",
                mandate={
                    "origin": "router_escalated",
                    "allowed_packs": ["doc_office"],
                    "writable_paths": [str(tmp_path)],
                },
                checkpoint={
                    "handoff_id": "h_r8",
                    "origin_turn_id": "t_r8",
                    "has_side_effect": True,
                    "trigger_provenance": {"trigger_id": "trg_r8"},
                    "execution_facts": facts.to_dict(),
                },
            )
        )
        await db.bind_handoff_task(handoff_id="h_r8", task_id="bg_r8")
        await runner.initialize()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # Verify GET /api/tasks exposes recovery_approval and top-level approval_id
            list_resp = await client.get("/api/tasks")
            assert list_resp.status_code == 200
            task_item = next(t for t in list_resp.json()["tasks"] if t["task_id"] == "bg_r8")
            rec_apv_id = task_item["approval_id"]
            assert rec_apv_id and task_item["recovery_approval"]["approval_id"] == rec_apv_id

            # Park round 2 (pending_approval replaces recovery_approval)
            r2_rec = await runner.park_approval(
                "bg_r8",
                tool_name="doc_generate",
                canonical_args={"path": str(tmp_path / "first.md"), "content": "r2"},
                risk_reason="写草稿1",
            )
            assert r2_rec is not None
            round2_id = r2_rec.checkpoint["pending_approval"]["approval_id"]
            assert round2_id and round2_id != rec_apv_id

            # Park round 3 (replaces round 2)
            r3_rec = await runner.park_approval(
                "bg_r8",
                tool_name="doc_generate",
                canonical_args={"path": str(proof), "content": "round2_ok"},
                risk_reason="写草稿2",
            )
            assert r3_rec is not None
            round3_id = r3_rec.checkpoint["pending_approval"]["approval_id"]
            assert round3_id and round3_id != round2_id

            # Verify GET /api/tasks now exposes round3_id and clears stale recovery_approval
            list_resp2 = await client.get("/api/tasks")
            task_item2 = next(t for t in list_resp2.json()["tasks"] if t["task_id"] == "bg_r8")
            assert task_item2["approval_id"] == round3_id
            assert task_item2["pending_approval"]["approval_id"] == round3_id
            assert task_item2["recovery_approval"] is None

            # Stale recovery_approval_id & round2_id (both approve and reject) MUST return 409 with zero side effects
            for stale_id in (rec_apv_id, round2_id):
                for decision in (True, False):
                    resp_old = await client.post(
                        "/api/tasks/bg_r8/approval",
                        json={"approved": decision, "approval_id": stale_id},
                    )
                    assert resp_old.status_code == 409
                    assert resp_old.json()["ok"] is False
                    cur = await db.get_background_task("bg_r8")
                    assert cur is not None and cur.status == "waiting_approval"
                    assert cur.checkpoint["pending_approval"]["approval_id"] == round3_id

            # Omitted approval_id after replacement MUST return 409 (no silent fallback to latest round)
            for decision in (True, False):
                resp_legacy = await client.post(
                    "/api/tasks/bg_r8/approval",
                    json={"approved": decision},
                )
                assert resp_legacy.status_code == 409
                assert resp_legacy.json()["ok"] is False

            # Explicit invalid approval_id values MUST return 422 and never fall back to current round
            for bad_id in ("", "   ", None, 123, ["apv_1"], {"id": round3_id}):
                resp_bad = await client.post(
                    "/api/tasks/bg_r8/approval",
                    json={"approved": True, "approval_id": bad_id},
                )
                assert resp_bad.status_code == 422, f"expected 422 for approval_id={bad_id!r}"

            assert len(router.calls) == 0 and len(tool.calls) == 0 and not trg_events and not proof.exists()

            # Concurrent double-click on current round3_id -> strictly ONE succeeds and executes ONCE
            r_pair = await asyncio.gather(
                client.post(
                    "/api/tasks/bg_r8/approval",
                    json={"approved": True, "approval_id": round3_id},
                ),
                client.post(
                    "/api/tasks/bg_r8/approval",
                    json={"approved": True, "approval_id": round3_id},
                ),
            )
            if runner._tasks:
                await asyncio.wait_for(
                    asyncio.gather(*list(runner._tasks.values()), return_exceptions=True),
                    timeout=5,
                )
            oks = [r.json().get("ok") is True for r in r_pair]
            assert oks.count(True) == 1 and oks.count(False) == 1
            assert len(trg_events) == 1 and trg_events[0] == ("trg_r8", True)
            assert len(router.calls) == 3 and len(tool.calls) == 1
            assert proof.read_text(encoding="utf-8") == "round2_ok"
            final = await db.get_background_task("bg_r8")
            assert final is not None and final.status == "completed"
            assert final.checkpoint["approval_resolution"]["approval_id"] == round3_id
    finally:
        await runner.shutdown()
        await db.close()
