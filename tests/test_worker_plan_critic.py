from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from brain.config import (
    AppConfig,
    ProfileConfig,
    get_sanitized_settings,
    load_config,
    save_settings_to_yaml,
)
from brain.config_models import ProviderConfig, SlotRouteConfig
from brain.llm_router import (
    LLMCompletionResult,
    LLMRouter,
    LLMUsage,
    ToolCallRequest,
)
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.task_runner import BackgroundTaskRunner
from brain.worker_runner import build_rework_messages
from brain.tools import ToolExecutionContext, ToolRegistry
from brain.worker_plan import (
    PlanMilestone,
    PlanUpdateTool,
    WorkerPlan,
    parse_worker_plan,
)
from brain.worker_verifier import (
    SemanticVerdict,
    build_artifact_previews,
    verify_file_paths,
    verify_semantic,
)
from brain.worker import verify_delivery
from brain.worker_bundle import (
    artifact_state,
    describe_deliverable_disk_state,
    verify_rework_disk_change,
)
from brain.tools.base import ToolTraceStep


class _ScriptedRouter(LLMRouter):
    def __init__(
        self,
        config: AppConfig,
        *,
        content: str = "",
        raise_error: bool = False,
    ) -> None:
        super().__init__(config)
        self.content = content
        self.raise_error = raise_error
        self.profile_names: List[Optional[str]] = []
        self.recorded_messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
    ) -> LLMCompletionResult:
        self.profile_names.append(profile_name)
        self.recorded_messages.append([dict(message) for message in messages])
        if self.raise_error:
            raise RuntimeError("judge offline")
        return LLMCompletionResult(
            content=self.content,
            usage=LLMUsage(
                prompt_tokens=12,
                completion_tokens=6,
                total_tokens=18,
                estimated_cost_cny=0.0001,
            ),
        )


def _real_config(tmp_path: Path) -> AppConfig:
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
            "deepseek": ProviderConfig(
                name="deepseek",
                label="DeepSeek",
                base_url="https://api.deepseek.com",
                auth_required=False,
                models=["worker-model", "planner-model", "critic-model"],
            )
        },
        has_explicit_routing=True,
    )
    cfg.memory.sqlite_path = str(tmp_path / "plan.db")
    cfg.model_routing.worker = SlotRouteConfig("deepseek", "worker-model")
    return cfg


def test_planner_critic_config_yaml_roundtrip(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "profiles": {
                    "main": {
                        "label": "Main",
                        "provider": "openai_compatible",
                        "model": "main-model",
                        "base_url": "https://example.invalid/v1",
                    }
                },
                "providers": {
                    "deepseek": {
                        "label": "DeepSeek",
                        "protocol": "openai_compatible",
                        "base_url": "https://api.deepseek.com",
                        "auth_required": False,
                        "models": [
                            "worker-model",
                            "planner-model",
                            "critic-model",
                        ],
                    }
                },
                "model_routing": {
                    "chat": {"provider": "deepseek", "model": "deepseek-chat"},
                    "worker": {"provider": "deepseek", "model": "worker-model"},
                    "worker_planner": {
                        "provider": "deepseek",
                        "model": "planner-model",
                    },
                    "worker_critic": {
                        "provider": "deepseek",
                        "model": "critic-model",
                    },
                },
                "background_tasks": {
                    "plan_enabled": False,
                    "critic_enabled": False,
                    "parallel_readonly_tools": False,
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.model_routing.worker_planner.model == "planner-model"
    assert cfg.model_routing.worker_critic.model == "critic-model"
    assert cfg.background_tasks.plan_enabled is False
    assert cfg.background_tasks.critic_enabled is False
    assert cfg.background_tasks.parallel_readonly_tools is False

    settings = get_sanitized_settings(cfg)
    assert settings["model_routing"]["worker_planner"]["model"] == "planner-model"
    assert settings["model_routing"]["worker_critic"]["model"] == "critic-model"

    save_settings_to_yaml(
        {
            "model_routing": {
                "worker_planner": {"provider": "", "model": ""},
                "worker_critic": {
                    "provider": "deepseek",
                    "model": "critic-model-2",
                },
            },
            "background_tasks": {
                "plan_enabled": True,
                "critic_enabled": True,
                "parallel_readonly_tools": True,
            },
        },
        config_path=config_path,
    )
    reloaded = load_config(config_path)
    assert reloaded.model_routing.worker_planner.model == ""
    assert reloaded.model_routing.worker_critic.model == "critic-model-2"
    assert reloaded.background_tasks.plan_enabled is True


def test_rework_messages_keep_strict_role_alternation() -> None:
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "原始目标"},
    ]
    built = build_rework_messages(
        messages,
        "上一版交付草稿",
        "请修正 Critic 指出的问题",
    )
    assert [message["role"] for message in built] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert built[2]["content"] == "上一版交付草稿"
    assert built[3]["content"] == "请修正 Critic 指出的问题"
    assert built[0] == messages[0] and built[1] == messages[1]


def test_worker_plan_parse_progress_and_resume_hint() -> None:
    raw = json.dumps(
        {
            "goal_summary": "核对发票并交付差异表",
            "acceptance_criteria": ["差异金额正确", "Excel 可打开"],
            "milestones": [
                {"title": "读取两份发票"},
                {"title": "核对差异"},
                {"title": "生成交付文件"},
            ],
            "discovered_facts": ["INV-002 相差 500"],
        }
    )
    plan = parse_worker_plan(raw, "核对发票")
    assert plan is not None
    assert plan.progress_label() == "[1/3] 读取两份发票"
    assert plan.update_milestone("M1", "done") is True
    assert plan.update_milestone("M2", "in_progress") is True
    assert plan.progress_label() == "[2/3] 核对差异"
    assert "INV-002" in plan.reminder_text()
    assert "读取两份发票" in plan.resume_hint()
    assert plan.add_fact("INV-002 相差 500") is False
    assert plan.add_fact("交付目录已确认") is True


def test_worker_plan_accepts_fenced_json_and_rejects_garbage() -> None:
    plan = parse_worker_plan(
        '```json\n{"milestones":[{"title":"做 A"},{"title":"做 B"}],'
        '"acceptance_criteria":["A 完成"]}\n```',
        "目标",
    )
    assert plan is not None
    assert len(plan.milestones) == 2
    assert plan.goal_summary == "目标"
    assert parse_worker_plan("not json", "目标") is None


async def test_plan_update_tool_persists_checkpoint_and_progress(tmp_path: Path) -> None:
    cfg = _real_config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _ScriptedRouter(cfg)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry(), artifact_dir=tmp_path / "artifacts"
    )
    plan = WorkerPlan(
        goal_summary="目标",
        acceptance_criteria=["完成"],
        milestones=[
            PlanMilestone("M1", "第一步"),
            PlanMilestone("M2", "第二步"),
        ],
    )
    record = BackgroundTaskRecord(
        task_id="task_plan",
        title="计划任务",
        goal_prompt="目标",
        status="running",
        checkpoint={"plan": plan.to_dict()},
    )
    await backend.add_background_task(record)
    ctx = ToolExecutionContext(
        turn_id="task_plan",
        session_id="s1",
        config=cfg,
        task_runner=runner,
        worker_record=record,
    )
    try:
        result = await PlanUpdateTool().execute(
            {"action": "milestone", "milestone_id": "M1", "status": "done"},
            ctx,
        )
        assert result.ok is True
        latest = await backend.get_background_task("task_plan")
        assert latest is not None
        assert latest.checkpoint["plan"]["milestones"][0]["status"] == "done"
        assert latest.checkpoint["plan"]["revision"] == 2
        assert latest.current_step.startswith("[2/2]")
        assert record.checkpoint["plan"]["milestones"][0]["status"] == "done"
    finally:
        await runner.shutdown()
        await backend.close()


def test_verifier_deep_checks_catch_structural_failures(tmp_path: Path) -> None:
    from openpyxl import Workbook

    good = tmp_path / "good.csv"
    good.write_text("a,b\n1,2\n", encoding="utf-8")
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("a,b\n1\n", encoding="utf-8")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{oops", encoding="utf-8")
    bad_xlsx = tmp_path / "bad.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["x", "y"])
    sheet.append([1, "#REF!"])
    workbook.save(bad_xlsx)
    empty_xlsx = tmp_path / "empty.xlsx"
    Workbook().save(empty_xlsx)

    assert verify_file_paths([str(good)])[0] is True
    ok, issues = verify_file_paths(
        [str(bad_csv), str(bad_json), str(bad_xlsx), str(empty_xlsx)]
    )
    assert ok is False
    joined = "\n".join(issues)
    assert "列数" in joined
    assert "JSON 语法错误" in joined
    assert "#REF!" in joined
    assert "工作表为空" in joined


def test_disk_ground_truth_lists_real_artifacts(tmp_path: Path) -> None:
    path = tmp_path / "summary.md"
    path.write_text("汇总 12300", encoding="utf-8")
    trace = [
        ToolTraceStep(
            step=1,
            tool_name="doc_generate",
            arguments={"output_path": str(path)},
            risk_level="confirm",
            status="ok",
            summary="ok",
            media_paths=[str(path)],
        )
    ]
    facts = describe_deliverable_disk_state(trace)
    assert "Ground Truth" in facts
    assert "summary.md" in facts
    assert "存在" in facts
    assert "严禁否认已落盘文件" in facts

    empty = describe_deliverable_disk_state([])
    assert "未检测到任何已落盘的交付文件" in empty


def test_rework_without_disk_change_cannot_claim_an_update(tmp_path: Path) -> None:
    path = tmp_path / "summary.md"
    path.write_text("旧版本", encoding="utf-8")
    pre_state = artifact_state([str(path)])
    ok, issue = verify_rework_disk_change(
        pre_state, [str(path)], "已修正 summary.md 的内容。"
    )
    assert ok is False
    assert "mtime 与大小均未变化" in issue

    ok, issue = verify_rework_disk_change(
        pre_state, [str(path)], "无法修正，需要用户补充信息。"
    )
    assert ok is True
    assert issue == ""

    path.write_text("新版本内容更长", encoding="utf-8")
    ok, issue = verify_rework_disk_change(
        pre_state, [str(path)], "已重新生成 summary.md。"
    )
    assert ok is True


def test_artifact_preview_keeps_head_and_tail_of_long_reports(
    tmp_path: Path,
) -> None:
    path = tmp_path / "long.md"
    path.write_text(
        "# 报告\n\n" + ("正文段落。\n" * 1200) + "TAIL-SOURCE: https://example.com/source\n",
        encoding="utf-8",
    )
    preview = build_artifact_previews([str(path)])
    assert "# 报告" in preview
    assert "TAIL-SOURCE: https://example.com/source" in preview
    assert "头尾抽样" in preview


def test_verify_delivery_delegates_to_deep_checks(tmp_path: Path) -> None:
    from openpyxl import Workbook

    path = tmp_path / "output.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Result"
    sheet.append(["x"])
    sheet.append(["#VALUE!"])
    workbook.save(path)

    ok, issues = verify_delivery(
        summary=f"已生成 {path}", artifact_paths=[], mandate=None
    )
    assert ok is False
    assert any("#VALUE!" in issue for issue in issues)


def test_planner_and_critic_slots_cascade_to_worker_then_chat(tmp_path: Path) -> None:
    cfg = _real_config(tmp_path)
    assert cfg.resolve_slot_profile("worker_planner").model == "worker-model"
    assert cfg.resolve_slot_profile("worker_critic").model == "worker-model"

    cfg.model_routing.worker_planner = SlotRouteConfig("deepseek", "planner-model")
    cfg.model_routing.worker_critic = SlotRouteConfig("deepseek", "critic-model")
    assert cfg.resolve_slot_profile("worker_planner").model == "planner-model"
    assert cfg.resolve_slot_profile("worker_critic").model == "critic-model"

    cfg.model_routing.worker = SlotRouteConfig("", "")
    cfg.model_routing.worker_planner = SlotRouteConfig("", "")
    cfg.model_routing.worker_critic = SlotRouteConfig("", "")
    assert cfg.resolve_slot_profile("worker_planner").model == "deepseek-chat"


async def test_phase_profile_selection_and_planner_call(tmp_path: Path) -> None:
    cfg = _real_config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _ScriptedRouter(
        cfg,
        content=json.dumps(
            {
                "goal_summary": "目标",
                "acceptance_criteria": ["完成"],
                "milestones": [{"title": "第一步"}, {"title": "第二步"}],
            }
        ),
    )
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry(), artifact_dir=tmp_path / "artifacts"
    )
    record = BackgroundTaskRecord(
        task_id="task_phase", title="t", goal_prompt="做一个任务", status="running"
    )
    try:
        assert runner._resolve_worker_phase_profile("plan") == "@slot:worker"
        assert runner._resolve_worker_phase_profile("critic") == "@slot:worker"
        cfg.model_routing.worker_planner = SlotRouteConfig("deepseek", "planner-model")
        cfg.model_routing.worker_critic = SlotRouteConfig("deepseek", "critic-model")
        assert runner._resolve_worker_phase_profile("plan") == "@slot:worker_planner"
        assert runner._resolve_worker_phase_profile("critic") == "@slot:worker_critic"

        plan, usage = await runner._create_worker_plan(
            record, "上下文", max_steps=12
        )
        assert plan is not None and len(plan.milestones) == 2
        assert usage is not None
        assert router.profile_names[-1] == "@slot:worker_planner"
    finally:
        await runner.shutdown()
        await backend.close()


async def test_usage_ledger_records_cognition_slots(tmp_path: Path) -> None:
    cfg = _real_config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    router = _ScriptedRouter(cfg)
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry(), artifact_dir=tmp_path / "artifacts"
    )
    try:
        await runner._record_bg_usage(
            "s1",
            "task_usage",
            [LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)],
            slot="worker_plan",
        )
        await runner._record_bg_usage(
            "s1",
            "task_usage",
            [LLMUsage(prompt_tokens=20, completion_tokens=8, total_tokens=28)],
            slot="worker_critic",
        )
        usages = await backend.list_usage_records(limit=10)
        slots = {usage.slot for usage in usages if usage.turn_id == "task_usage"}
        assert slots == {"worker_plan", "worker_critic"}
    finally:
        await runner.shutdown()
        await backend.close()


class _PhaseRouter(LLMRouter):
    """Scripts planner -> 3 doc_inspect steps -> failing critic -> rework -> pass."""

    def __init__(self, config: AppConfig, source_file: Path) -> None:
        super().__init__(config)
        self.source_file = source_file
        self.planner_calls = 0
        self.critic_calls = 0
        self.exec_tool_calls = 0
        self.rework_seen = False
        self.executor_messages: List[List[Dict[str, Any]]] = []

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta=None,
    ) -> LLMCompletionResult:
        joined = "\n".join(str(message.get("content") or "") for message in messages)
        usage = LLMUsage(
            prompt_tokens=20,
            completion_tokens=10,
            total_tokens=30,
            estimated_cost_cny=0.0002,
        )
        if "规划器" in joined:
            self.planner_calls += 1
            return LLMCompletionResult(
                content=json.dumps(
                    {
                        "goal_summary": "完成三份文件读取",
                        "acceptance_criteria": ["三次读取都真实发生", "总结不编造"],
                        "milestones": [
                            {"title": "读取文件"},
                            {"title": "核对结果"},
                            {"title": "交付总结"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                usage=usage,
            )
        if "独立交付验收 Critic" in joined:
            self.critic_calls += 1
            if self.critic_calls == 1:
                return LLMCompletionResult(
                    content=json.dumps(
                        {
                            "passed": False,
                            "issues": ["总结没有给出可核对的文件名"],
                            "rework_hint": "在总结中写明读取的文件名并说明结果",
                        },
                        ensure_ascii=False,
                    ),
                    usage=usage,
                )
            return LLMCompletionResult(
                content=json.dumps(
                    {"passed": True, "issues": [], "rework_hint": ""},
                    ensure_ascii=False,
                ),
                usage=usage,
            )
        if "交付验收发现以下问题" in joined:
            self.rework_seen = True
            return LLMCompletionResult(
                content=f"已修正总结：读取了 {self.source_file.name}，三次核对均成功。",
                usage=usage,
            )
        self.executor_messages.append([dict(message) for message in messages])
        tool_count = sum(1 for message in messages if message.get("role") == "tool")
        if tool_count < 3:
            self.exec_tool_calls += 1
            return LLMCompletionResult(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id=f"inspect_{tool_count + 1}",
                        name="doc_inspect",
                        arguments_json=json.dumps(
                            {"path": str(self.source_file)}
                        ),
                    )
                ],
                usage=usage,
            )
        return LLMCompletionResult(content="核对完成。", usage=usage)


async def test_worker_runs_plan_execute_critic_and_bounded_rework(
    tmp_path: Path,
) -> None:
    from brain.tools import build_default_tool_registry

    cfg = _real_config(tmp_path)
    cfg.background_tasks.max_steps = 10
    cfg.background_tasks.timeout_sec = 120
    cfg.model_routing.worker_planner = SlotRouteConfig("deepseek", "planner-model")
    cfg.model_routing.worker_critic = SlotRouteConfig("deepseek", "critic-model")
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    source = tmp_path / "invoice.txt"
    source.write_text("INV-001 1000\nINV-002 2500\n", encoding="utf-8")
    router = _PhaseRouter(cfg, source)
    runner = BackgroundTaskRunner(
        backend,
        router,
        cfg,
        build_default_tool_registry(cfg),
        artifact_dir=tmp_path / "artifacts",
    )
    try:
        record = await runner.submit(
            title="核对文件",
            goal_prompt="读取发票文件三次并核对结果",
            source_session_id="s1",
            packs=["doc_office"],
            mandate={
                "origin": "explicit_user",
                "writable_paths": [str(tmp_path)],
                "max_steps": 10,
                "max_reworks": 1,
                "max_wall_seconds": 120,
            },
        )
        for _ in range(120):
            current = await runner.get_task(record.task_id)
            if current is not None and current.status in (
                "completed",
                "failed",
                "cancelled",
            ):
                break
            await asyncio.sleep(0.05)

        current = await runner.get_task(record.task_id)
        assert current is not None and current.status == "failed"
        assert "验收未通过" in current.current_step
        assert router.planner_calls == 1
        assert router.critic_calls == 2
        assert router.rework_seen is True
        assert current.checkpoint.get("plan")
        assert "已修正总结" in current.result_summary

        plan_messages = [
            message
            for batch in router.executor_messages
            for message in batch
            if message.get("role") == "system"
            and "【执行计划】" in str(message.get("content", ""))
        ]
        assert plan_messages

        usages = await backend.list_usage_records(limit=100)
        slots = {
            usage.slot
            for usage in usages
            if usage.turn_id == record.task_id
        }
        assert {"worker_plan", "worker_exec", "worker_critic"}.issubset(slots)
        critic_records = [
            usage
            for usage in usages
            if usage.turn_id == record.task_id
            and usage.slot == "worker_critic"
        ]
        # Two Critic passes; the second must not re-record the first call.
        assert len(critic_records) == 2
    finally:
        await runner.shutdown()
        await backend.close()


async def test_resumed_worker_skips_replanning_and_injects_done_milestones(
    tmp_path: Path,
) -> None:
    cfg = _real_config(tmp_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()

    class _ResumeWithCriticRouter(_ScriptedRouter):
        async def complete_with_tools(
            self,
            messages: List[Dict[str, Any]],
            tools: List[Dict[str, Any]],
            *,
            profile_name: Optional[str] = None,
            on_text_delta=None,
        ) -> LLMCompletionResult:
            joined = "\n".join(str(m.get("content") or "") for m in messages)
            if "独立交付验收 Critic" in joined:
                self.profile_names.append(profile_name)
                return LLMCompletionResult(
                    content=json.dumps(
                        {"passed": True, "issues": [], "rework_hint": ""}
                    ),
                    usage=LLMUsage(
                        prompt_tokens=10,
                        completion_tokens=5,
                        total_tokens=15,
                    ),
                )
            return await super().complete_with_tools(
                messages,
                tools,
                profile_name=profile_name,
                on_text_delta=on_text_delta,
            )

    router = _ResumeWithCriticRouter(cfg, content="断点续接完成。")
    runner = BackgroundTaskRunner(
        backend, router, cfg, ToolRegistry(), artifact_dir=tmp_path / "artifacts"
    )
    plan = WorkerPlan(
        goal_summary="继续核对",
        acceptance_criteria=["完成核对"],
        milestones=[
            PlanMilestone("M1", "读取文件", status="done"),
            PlanMilestone("M2", "核对结果", status="in_progress"),
            PlanMilestone("M3", "交付总结", status="pending"),
        ],
        discovered_facts=["INV-002 相差 500"],
    )
    record = BackgroundTaskRecord(
        task_id="task_resume",
        title="恢复任务",
        goal_prompt="继续核对",
        status="queued",
        worker_session_id="sess_resume",
        mandate={
            "allowed_packs": ["doc_office"],
            "writable_paths": [str(tmp_path / "workspace")],
            "max_steps": 10,
        },
        checkpoint={"plan": plan.to_dict()},
    )
    await backend.add_background_task(record)
    try:
        await runner._run_task(record, asyncio.Event())
        latest = await backend.get_background_task("task_resume")
        assert latest is not None and latest.status == "completed"
        assert router.profile_names == [] or all(
            name != "@slot:worker_planner" for name in router.profile_names
        )
        first = router.recorded_messages[0]
        joined = "\n".join(str(message.get("content") or "") for message in first)
        assert "【断点续接】" in joined
        assert "读取文件" in joined
        assert "INV-002 相差 500" in joined
        assert latest.checkpoint.get("plan")
    finally:
        await runner.shutdown()
        await backend.close()


async def test_semantic_critic_parses_strict_json(tmp_path: Path) -> None:
    cfg = _real_config(tmp_path)
    router = _ScriptedRouter(
        cfg,
        content=json.dumps(
            {
                "passed": False,
                "issues": ["总结声称生成了 PDF，但产物中没有"],
                "rework_hint": "重新生成 PDF 并在总结中只引用真实产物",
            }
        ),
    )
    verdict = await verify_semantic(
        goal_prompt="生成 PDF",
        acceptance_criteria=["PDF 存在且可解析"],
        summary="已生成 PDF",
        artifact_paths=[],
        router=router,
        profile_name="@slot:worker_critic",
        timeout_sec=5.0,
    )
    assert isinstance(verdict, SemanticVerdict)
    assert verdict.passed is False
    assert "PDF" in verdict.issues[0]
    assert "重新生成" in verdict.rework_hint
    assert router.profile_names[-1] == "@slot:worker_critic"


async def test_semantic_critic_degrades_without_blocking(tmp_path: Path) -> None:
    cfg = _real_config(tmp_path)
    router = _ScriptedRouter(cfg, raise_error=True)
    verdict = await verify_semantic(
        goal_prompt="目标",
        acceptance_criteria=["完成"],
        summary="总结",
        artifact_paths=[],
        router=router,
        profile_name=None,
        timeout_sec=5.0,
    )
    assert isinstance(verdict, SemanticVerdict)
    assert verdict.passed is False
    assert verdict.status == "unverified"
    assert verdict.issues
    assert "judge offline" in verdict.error
