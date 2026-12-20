from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.prompts import current_local_time_anchor
from brain.workers.team import SCHEMA as TEAM_SCHEMA
from brain.tools.base import (
    Tool,
    ToolExecutionContext,
    ToolResult,
    current_tool_trace,
    finish_trace_span,
    trace_span_id,
)
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.orchestration")


def _runner(ctx: ToolExecutionContext):
    return ctx.task_runner


_WORKER_RECIPE_MARKERS = (
    "\n步骤要求", "\n执行步骤", "\n操作步骤", "\n步骤：", "\n步骤:",
    "\n第一步", "\n1. ", "\n1、",
)
_TOOL_RECIPE_HINTS = (
    "doc_match_rename", "doc_generate", "sheet_transform", "pdf_ops",
    "table_path", "sequence_column", "match_columns", "output_dir",
)


def compact_dispatch_goal(goal: str) -> str:
    """Keep only the business objective when the Router writes a tool recipe.

    A natural request ("rename these invoices by the Excel 序号 and tell me
    which are missing") must reach the Worker as a goal, not as a step list
    naming tools and parameters. The first paragraph already carries the
    input/output locations and read-only constraints.
    """
    text = str(goal or "").strip()
    if not any(hint in text for hint in _TOOL_RECIPE_HINTS):
        return text
    for marker in _WORKER_RECIPE_MARKERS:
        index = text.find(marker)
        if 40 <= index <= 600:
            head = text[:index].strip()
            if len(head) >= 20:
                return head
    return text


class TaskDispatchTool(Tool):
    name = "task_dispatch"
    description = (
        "委派可独立核验的分析、情景推演、复杂核算或长时交付。纯推理传 packs=[]，提供完整输入、约束和验收依据，"
        "无需 Shell 或联网。仅在回执含 task_id 时报告已派发，完成前不可声称核验通过。"
        "将需要后台执行、多步文件加工、本地 Shell（dev_ops）、办公文档批量处理（doc_office）"
        "或浏览器自动化（browser_auto）的任务委派给隔离后台 Worker，并立即返回 task_id。"
        "能力与边界：写入本地文件须在 writable_paths 声明允许写入的目录；"
        "浏览器自动化默认 browser_mode=isolated，仅在需复用已登录主浏览器时使用 live 并指定 allowed_domains，"
        "且不依赖屏幕录制权限。若用户明确要求留在当前对话且任务仅需前台已有能力，可直接在当前回合完成。"
    )
    default_risk: RiskLevel = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "goal": {
                "type": "string",
                "description": (
                    "业务目标（1-2 句，含输入位置与期望结果）；"
                    "不要写分步步骤、工具名或参数配方，具体工具由 Worker 选择"
                ),
            },
            "delivery_check": {
                "type": "object", "additionalProperties": False,
                "description": (
                    "用户授权隔离验证时，packs=[] 和 include_request=true 放在派发顶层，不得放入 delivery_check。先独立给定验收数据。"
                    "python 纯函数 solve(data) 只传 kind 与 cases（1–8 组，逐项从原始输入独立复算各输出字段，勿将中间值与最终值混用）；input 直接是 data 值，expected 直接是返回值，严禁擅自加对象外壳。列表求和示例 cases=[{\"input\":[2,3],\"expected\":5}]。explore 仅限 HTML。excel 公式复算填 expected 和变更 variations，"
                    "键用 Sheet!B2；html 离线页面填初始必显文字 required_text，用户允许交互验证时增加 interactions，系统会将各视图的页面截图送至视觉模型评审。与 sqlite_replay 互斥。"
                ),
                "properties": {
                    "kind": {"type": "string", "enum": ["python", "excel", "html"]},
                    "cases": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "object", "properties": {
                        "input": {}, "expected": {}}, "required": ["input", "expected"]}},
                    "expected": {"type": "object"},
                    "variations": {"type": "array", "items": {"type": "object", "properties": {
                        "inputs": {"type": "object"}, "expected": {"type": "object"}}}},
                    "required_text": {"type": "array", "items": {"type": "string"}},
                    "explore": {"type": "boolean", "description": "交互验收默认由 Worker 追加探索测试。用户只允许指定步骤时设 false。"},
                    "interactions": {
                        "type": "array",
                        "description": "按需求设计 1–12 步真实操作，含正常、异常和恢复。target 是控件 id，不带 #。"
                        "expect 为输出元素 id 到完整可见文字的映射，null 表示消失。每次断言须有变化。"
                        "填值或选择后若还需提交，可省略该步 expect。select 使用选项值，press 如 Enter。",
                        "items": {"type": "object", "properties": {
                            "action": {"type": "string", "enum": ["click", "fill", "select", "press"]},
                            "target": {"type": "string"}, "value": {"type": "string"},
                            "expect": {"type": "object"},
                        }, "required": ["action", "target"]},
                    },
                }, "required": ["kind"],
            },
            "sqlite_replay": {
                "type": "object",
                "description": (
                    "用户允许隔离验证单表 SQLite 正向与撤销脚本时使用。只传模拟数据，"
                    "packs=[]、include_request=true。按目标先独立给定预期，首列唯一，"
                    "before/after 为同序行数组，1–8 行，仅字符串、整数或 null。禁止执行时勿用。"
                ),
                "properties": {
                    "table": {"type": "string"},
                    "columns": {"type": "array", "items": {"type": "string"}},
                    "before": {"type": "array", "items": {"type": "array", "items": {}}},
                    "after": {"type": "array", "items": {"type": "array", "items": {}}},
                },
                "required": ["table", "columns", "before", "after"],
                "additionalProperties": False,
            },
            "include_request": {
                "type": "boolean",
                "description": "纯推理时附上本轮用户原文用于精确复核，免抄数据。不含历史或附件。",
            },
            "title": {"type": "string", "description": "可选短标题"},
            "packs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "省略或 [] 表示纯推理，禁止工具与外部检索。能力包：web_research / dev_ops / macos_office / media_studio / doc_office / browser_auto / mcp:<server>",
            },
            "writable_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "允许 Worker 写入的本地路径根目录；只读任务可留空",
            },
            "browser_mode": {
                "type": "string",
                "enum": ["isolated", "live"],
                "description": "浏览器模式；默认 isolated，live 需同时给出 allowed_domains",
            },
            "allowed_domains": {
                "type": "array",
                "items": {"type": "string"},
                "description": "live 模式下允许接管的域名（必填且非空）",
            },
            "allow_downloads": {"type": "boolean"},
            "max_page_actions": {"type": "integer", "minimum": 1, "maximum": 200},
            "worker_slug": {
                "type": "string",
                "description": (
                    "根据本轮 Worker 分工证据选主责，未匹配用 general。纯推理不选必须联网的调研员。可选专职代理 slug（如 research_analyst / doc_secretary / sheet_architect / code_craftsman / browser_scout 或自定义 slug）"
                ),
            },
            "subtasks": TEAM_SCHEMA,
            "consultant": {"type":"string", "description":"可选。互补复核 Worker 的 slug，不能与主责相同。仅推理，不能操作工具。"},
            "consult_goal": {"type":"string", "description":"协作者独立分析的具体部分，主责将综合其意见。", "maxLength":500},
            "routing_reason": {"type":"string", "description":"简述主责与可选协作者的选择依据，勿重复用户内容。"},
            "profile_id": {
                "type": "string",
                "description": (
                    "可选 WorkerProfile id（如 doc_office_strict / browser_readonly）；"
                    "留空使用默认运行配置"
                ),
            },
            "priority": {"type": "string", "enum": ["low", "normal", "high"]},
        },
        "required": ["goal"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在派发后台任务：{str(arguments.get('goal') or '')[:26]}…"

    def classify_risk(self, arguments: Dict[str, Any]) -> RiskLevel:
        packs = arguments.get("packs")
        writable = arguments.get("writable_paths")
        if (
            (isinstance(packs, list) and "dev_ops" in [str(p) for p in packs])
            or (isinstance(writable, list) and any(str(p).strip() for p in writable))
            or str(arguments.get("browser_mode") or "") == "live"
        ):
            return "confirm"
        return "safe"

    def approval_scope_key(self, arguments: Dict[str, Any]) -> str | None:
        # Never cache a shell/write mandate approval for the whole session.
        return None

    def format_approval_summary(self, arguments: Dict[str, Any]) -> str:
        packs = arguments.get("packs") if isinstance(arguments.get("packs"), list) else []
        writable = arguments.get("writable_paths") if isinstance(arguments.get("writable_paths"), list) else []
        return (
            f"派发后台 Worker：{str(arguments.get('goal') or '')[:60]}"
            f"（能力包 {', '.join(str(p) for p in packs) or '纯推理'}"
            f"；写入根 {', '.join(str(p) for p in writable) or '无'}"
            f"；浏览器 {str(arguments.get('browser_mode') or 'isolated')}"
            f"{' / ' + ', '.join(str(d) for d in (arguments.get('allowed_domains') or [])) if arguments.get('browser_mode') == 'live' else ''}）"
        )

    def format_approval_details(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "goal": str(arguments.get("goal") or "")[:500],
            "packs": arguments.get("packs") or [],
            "writable_paths": arguments.get("writable_paths") or [],
            "browser_mode": str(arguments.get("browser_mode") or "isolated"),
            "allowed_domains": arguments.get("allowed_domains") or [],
            "origin": "explicit_user",
        }

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        if getattr(ctx, "forbid_background_handoff", False):
            return ToolResult(
                ok=False,
                output=(
                    "用户明确要求本轮留在当前对话、不要转后台，因此已阻止派发后台任务。"
                    "请直接用当前前台已授权工具继续完成；若确需后台独有能力（如 Shell 或多文件批量处理），"
                    "请向用户说明原因并等待用户确认后再派单。"
                ),
                summary="已按用户要求阻止后台派单",
                status="blocked",
                metadata={"error_kind": "blocked_by_user_constraint"},
            )
        runner = _runner(ctx)
        if runner is None or not hasattr(runner, "submit"):
            return ToolResult(ok=False, output="后台 Worker 未就绪。", summary="Worker 未挂载", status="error")
        raw_goal = str(arguments.get("goal") or "").strip()
        goal = compact_dispatch_goal(raw_goal)
        if not goal:
            return ToolResult(ok=False, output="goal 不能为空。", summary="缺少目标", status="error")
        title = str(arguments.get("title") or goal[:40]).strip()[:120]
        packs = arguments.get("packs", [])
        if not isinstance(packs, list):
            return ToolResult(ok=False, output="packs 必须为数组", status="error")
        accepted = {
            "web_research", "dev_ops", "macos_office", "media_studio",
            "doc_office", "knowledge_wiki", "browser_auto", "external_skills",
        }
        clean_packs = [
            str(p).strip() for p in packs
            if str(p).strip() in accepted or str(p).strip().startswith("mcp:")
        ]
        if len(clean_packs) != len(packs):
            return ToolResult(ok=False, output="包含未知能力包，请核对后重试", status="error")
        handoff_turn = bool(arguments.get("handoff_turn") is True)
        reasoning_only = not clean_packs
        if ctx.delivery_check_required and "delivery_check" not in arguments:
            return ToolResult(ok=False, status="blocked", output="重试时请保留独立验收数据")
        if "delivery_check" in arguments:
            from brain.worker_stages.delivery_check import freeze_delivery
            ctx.delivery_check_required = True
            spec = arguments["delivery_check"]
            if isinstance(spec, dict) and "interactions" in spec:
                ctx.interactions_required = True
            elif ctx.interactions_required:
                return ToolResult(ok=False, status="blocked", output="重试时请保留页面交互验收")
            if ("sqlite_replay" in arguments or not reasoning_only or handoff_turn
                    or arguments.get("include_request") is not True):
                return ToolResult(ok=False, status="blocked", output="请独立派发，空能力包并引用本轮原文")
            try:
                delivery = freeze_delivery(arguments["delivery_check"])
            except ValueError as exc:
                return ToolResult(ok=False, status="error", output=f"请修正验收数据：{exc}")
        if ctx.sqlite_replay_required and "sqlite_replay" not in arguments:
            return ToolResult(ok=False, status="blocked", output="不能在重试时移除已要求的隔离回放，请修正样本")
        if "sqlite_replay" in arguments:
            from brain.worker_stages.sqlite_replay import freeze_fixture

            ctx.sqlite_replay_required = True
            if not reasoning_only or handoff_turn or arguments.get("include_request") is not True:
                return ToolResult(ok=False, status="blocked", output="隔离回放需独立派发、空能力包和本轮原文")
            try:
                fixture = freeze_fixture(arguments["sqlite_replay"])
            except ValueError as exc:
                return ToolResult(ok=False, status="error", output=f"请修正模拟验收数据：{exc}")
        if arguments.get("include_request") is True:
            if not reasoning_only or not ctx.dispatch_input or ctx.worker_mandate is not None:
                return ToolResult(ok=False, output="仅前台纯推理派发可引用当轮原文", status="error")
            goal = f"{goal}\n\n【本轮用户原文，保留全部约束与数据】\n{ctx.dispatch_input}"
        if reasoning_only and (arguments.get("writable_paths") or arguments.get("browser_mode") == "live"):
            return ToolResult(ok=False, output="写入或浏览器操作需要明确授权对应能力包", status="error")
        inherited_skills = [
            str(item).strip()
            for item in (getattr(ctx, "selected_skill_ids", None) or [])
            if str(item).strip()
        ]
        if not reasoning_only and inherited_skills and "external_skills" not in clean_packs:
            if any(sid.startswith(("compat:", "ext_")) for sid in inherited_skills):
                clean_packs.append("external_skills")
        writable = arguments.get("writable_paths")
        if not isinstance(writable, list):
            writable = []
        writable_paths = [str(p).strip() for p in writable if str(p).strip()]
        if goal != raw_goal and writable_paths:
            # The recipe we dropped named the approved output folder; carry
            # just that fact into the compact business goal.
            goal = f"{goal}\n输出目录：{writable_paths[0]}"
        browser_mode = str(arguments.get("browser_mode") or "isolated").strip().lower()
        if browser_mode not in ("isolated", "live"):
            browser_mode = "isolated"
        allowed_domains = arguments.get("allowed_domains")
        if not isinstance(allowed_domains, list):
            allowed_domains = []
        allowed_domains = [str(d).strip().lower() for d in allowed_domains if str(d).strip()]
        if "browser_auto" in clean_packs and browser_mode == "live" and not allowed_domains:
            return ToolResult(
                ok=False,
                output="live 模式必须提供非空 allowed_domains（绑定允许接管的域名）。",
                summary="live 模式缺少域名白名单",
                status="error",
            )
        mandate = {
            "origin": "router_escalated" if handoff_turn else "explicit_user",
            "dispatch_kind": "turn_handoff" if handoff_turn else "new_subtask",
            "allowed_packs": clean_packs,
            "reasoning_only": reasoning_only,
            "allow_network": not reasoning_only,
            "writable_paths": writable_paths,
            "browser_mode": browser_mode if "browser_auto" in clean_packs else "isolated",
            "allowed_domains": allowed_domains if "browser_auto" in clean_packs else [],
            "allow_downloads": bool(arguments.get("allow_downloads", False)),
            "max_page_actions": int(arguments.get("max_page_actions") or 40),
            "profile_id": str(arguments.get("profile_id") or "").strip()[:80],
        }
        worker_slug = str(arguments.get("worker_slug") or "").strip().lower() or "general"
        if reasoning_only:
            from brain.workers.spec import BUILTIN_WORKERS

            spec = BUILTIN_WORKERS.get(worker_slug)
            if spec is not None and spec.verifier.require_source_urls:
                return ToolResult(
                    ok=False, status="blocked", summary="专职助手需要外部来源",
                    output="该助手要求真实来源链接。仅核算用户提供的数据请改用 general 和 packs=[]，不要新增联网权限。",
                )
        from brain.workers.routing import selection
        try:
            routing = selection(runner, ctx, arguments, worker_slug, clean_packs, handoff_turn)
        except ValueError as exc:
            return ToolResult(ok=False, status="blocked", output=str(exc))
        if "delivery_check" in arguments:
            from brain.worker_stages.replan import check_draft
            issue = await check_draft(ctx, delivery)
            if issue or ctx.cancel_event.is_set():
                return ToolResult(ok=False, status="blocked", output=issue or "任务已取消，未派发")
        from brain.autonomy_flags import durable_hub_turn_mode

        turn_runtime = getattr(ctx, "turn_runtime", None)
        if (
            handoff_turn
            and turn_runtime is not None
            and ctx.memory_backend is not None
            and durable_hub_turn_mode() == "on"
        ):
            from brain.hub.handoff import execute_durable_handoff
            from brain.memory.hub_turns_store import ExecutionFacts
            from brain.plugins.scope import serialize_scope_set

            ho_res = await execute_durable_handoff(
                runtime=turn_runtime,
                memory=ctx.memory_backend,
                task_runner=runner,
                turn_id=str(ctx.turn_id or ""),
                thread_id=str(ctx.session_id or ""),
                title=title,
                goal_prompt=goal,
                step_index=int(getattr(ctx, "durable_step_index", 0) or 0),
                trace_id=str(ctx.trace_id or ""),
                parent_span_id=str(ctx.parent_span_id or ""),
                worker_slug=worker_slug,
                packs=clean_packs,
                mandate=mandate,
                origin="router_escalated",
                selected_skill_ids=inherited_skills or None,
                execution_facts=ExecutionFacts(pending_items=[goal[:240]]),
                forbid_background_handoff=bool(getattr(ctx, "forbid_background_handoff", False)),
                trace_emitter=ctx.trace_emitter,
                plugin_scope=(
                    serialize_scope_set(ctx.plugin_scope)
                    if getattr(ctx, "plugin_scope", None) is not None
                    else None
                ),
            )
            if not ho_res.ok or not str(ho_res.task_id or "").strip():
                return ToolResult(
                    ok=False,
                    output=f"转交后台执行失败：{ho_res.reason}",
                    summary=f"转交失败({ho_res.reason})",
                    status="blocked",
                    metadata={"reason": ho_res.reason, "handoff_id": ho_res.handoff_id},
                )
            setattr(ctx, "active_executor", "background")
            return ToolResult(
                ok=True,
                output=(
                    f"已将当前轮次执行权转交后台 Worker 任务 `{ho_res.task_id}`（{title}），"
                    f"handoff_id={ho_res.handoff_id}。后台接手推进，前台不再继续写入。"
                ),
                summary=f"已转交 Worker {ho_res.task_id}",
                status="ok",
                metadata={
                    "task_id": ho_res.task_id,
                    "handoff_id": ho_res.handoff_id,
                    "dispatch_kind": "turn_handoff",
                    "packs": clean_packs,
                },
            )

        submit_kwargs: Dict[str, Any] = {
            "title": title,
            "goal_prompt": goal,
            "source_session_id": ctx.session_id,
            "packs": clean_packs,
            "mandate": mandate,
            "origin": "explicit_user",
            "worker_slug": worker_slug,
        }
        if ctx.trace_id:
            submit_kwargs["trace_id"] = ctx.trace_id
        if ctx.turn_id:
            submit_kwargs["origin_turn_id"] = ctx.turn_id
        if inherited_skills:
            submit_kwargs["selected_skill_ids"] = inherited_skills
        if "sqlite_replay" in arguments:
            submit_kwargs["sqlite_replay"] = fixture
        if "delivery_check" in arguments:
            submit_kwargs["delivery_check"] = delivery
        if routing:
            submit_kwargs["routing"] = routing
        record = await runner.submit(**submit_kwargs)
        task_id = str(getattr(record, "task_id", "") or "").strip()
        # A transport response alone cannot prove a durable dispatch.
        lookup = getattr(runner, "get_task", None)
        confirmed = record
        if task_id and callable(lookup):
            try:
                confirmed = await lookup(task_id)
            except Exception:
                confirmed = None
        if (not task_id or getattr(confirmed, "task_id", None) != task_id
                or getattr(confirmed, "source_session_id", ctx.session_id) != ctx.session_id):
            return ToolResult(
                ok=False, status="error", summary="派发未确认",
                output="无法确认后台任务回执，请先查任务列表，不要重复提交或声称派发成功。",
                metadata={"error_kind": "dispatch_unconfirmed"},
            )
        ctx.sqlite_replay_required = False
        ctx.delivery_check_required = False
        ctx.draft_inputs = None
        ctx.interactions_required = False
        scope = f"能力包: {', '.join(clean_packs) or '纯推理'}"
        steps = submit_kwargs.get("delivery_check", {}).get("interactions")
        if steps:
            scope = f"将在四种视图中分别执行 {len(steps)} 步离线交互验收"
        return ToolResult(
            ok=True,
            output=(
                f"已派发隔离 Worker 任务 `{record.task_id}`（{record.title}），"
                f"{scope}。完成后会汇报摘要与 Ref。"
            ),
            summary=f"已派发 Worker {record.task_id}",
            status="ok",
            metadata={
                "task_id": record.task_id,
                "worker_slug": worker_slug,
                "consultant": (routing or {}).get("consultant", ""),
                "subtask_count": len((routing or {}).get("subtasks", [])),
                "dispatch_kind": "new_subtask",
                "packs": clean_packs,
            },
        )


class TaskFollowupTool(Tool):
    name = "task_followup"
    description = "向正在运行的后台 Worker 投递补充约束或变更要求，不重启任务。"
    default_risk: RiskLevel = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "instruction": {"type": "string", "description": "简洁、可执行的新约束"},
        },
        "required": ["task_id", "instruction"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在转告后台任务 {arguments.get('task_id', '')}…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        runner = _runner(ctx)
        if runner is None or not hasattr(runner, "followup"):
            return ToolResult(ok=False, output="后台 Worker 未就绪。", summary="Worker 未挂载", status="error")
        task_id = str(arguments.get("task_id") or "").strip()
        instruction = str(arguments.get("instruction") or "").strip()
        ok, msg = await runner.followup(task_id, instruction)
        return ToolResult(ok=ok, output=msg, summary="已转告补充要求" if ok else "转告失败",
                          status="ok" if ok else "error", metadata={"task_id": task_id})


class TaskInspectTool(Tool):
    name = "task_inspect"
    description = (
        "查看后台任务列表或单个任务详情、失败原因与产物 Ref。"
        "传 task_id 查指定任务详情；不传 task_id 时按可选 status（如 failed/running/completed）列出近期后台任务及报错信息。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "可选后台任务 ID；留空时列出近期后台任务",
            },
            "ref_id": {"type": "string", "description": "可选产物 Ref，如 ref:task_42:report"},
            "status": {
                "type": "string",
                "enum": [
                    "queued",
                    "running",
                    "waiting_approval",
                    "waiting_input",
                    "completed",
                    "failed",
                    "cancelled",
                    "interrupted",
                ],
                "description": "留空 task_id 时可选按状态筛选（如 failed）",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 30,
                "description": "留空 task_id 时的返回数量上限，默认 10",
            },
        },
        "required": [],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        tid = str(arguments.get("task_id") or "").strip()
        if tid:
            return f"正在查看后台任务 {tid}…"
        status = str(arguments.get("status") or "").strip()
        return f"正在查询后台任务（{status}）…" if status else "正在查询近期后台任务…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        runner = _runner(ctx)
        if runner is None:
            return ToolResult(ok=False, output="后台 Worker 未就绪。", summary="Worker 未挂载", status="error")
        redact = ctx.config.redact_secrets if ctx.config is not None else (lambda s: s)
        task_id = str(arguments.get("task_id") or "").strip()
        if not task_id:
            status = str(arguments.get("status") or "").strip() or None
            limit = max(1, min(30, int(arguments.get("limit") or 10)))
            tasks = await runner.list_tasks(status=status, limit=limit)
            if not tasks:
                return ToolResult(
                    ok=True,
                    output="当前没有匹配的后台任务记录。",
                    summary="无后台任务",
                    status="ok",
                    metadata={"count": 0, "status": status or ""},
                )
            lines = [f"近期后台任务（共 {len(tasks)} 条）："]
            for t in tasks:
                line = f"- `{t.task_id}` | {t.title} | 状态: {t.status} ({t.progress_pct}%)"
                if t.current_step:
                    line += f" | 步骤: {t.current_step}"
                trace_id = str((t.checkpoint or {}).get("trace_id") or "").strip()
                if trace_id:
                    line += f" | trace_id: `{trace_id}`"
                if t.error_message:
                    line += f" | 错误: {redact(str(t.error_message))[:240]}"
                elif t.result_summary and t.status in ("failed", "interrupted", "cancelled"):
                    line += f" | 摘要: {redact(str(t.result_summary))[:160]}"
                if t.artifact_path:
                    line += f" | 产物: {t.artifact_path}"
                lines.append(line)
            return ToolResult(
                ok=True,
                output="\n".join(lines),
                summary=f"共 {len(tasks)} 条后台任务",
                status="ok",
                metadata={"count": len(tasks), "status": status or ""},
            )
        task = await runner.get_task(task_id)
        if task is None:
            return ToolResult(ok=False, output="未找到该后台任务。", summary="任务不存在", status="error")
        ref_id = str(arguments.get("ref_id") or "").strip()
        if ref_id and ref_id in task.result_refs and task.artifact_path:
            try:
                content = Path(task.artifact_path).read_text(encoding="utf-8")
                return ToolResult(ok=True, output=content[:12000], summary="已读取任务产物",
                                  status="ok", metadata={"task_id": task.task_id, "ref_id": ref_id})
            except OSError:
                pass
        step_match = re.search(r"step[_-]?(\d+)", ref_id, re.IGNORECASE)
        if step_match:
            try:
                works = await runner.backend.list_work_history(limit=100)
                work = next((w for w in works if w.turn_id == task.task_id), None)
                if work is not None:
                    steps = json.loads(work.trace_json or "[]")
                    idx = int(step_match.group(1))
                    picked = [
                        s for s in steps
                        if int(s.get("step") or 0) == idx
                    ] if isinstance(steps, list) else []
                    if picked:
                        return ToolResult(
                            ok=True,
                            output=json.dumps(picked, ensure_ascii=False, indent=2)[:12000],
                            summary=f"已读取第 {idx} 步现场",
                            status="ok",
                            metadata={"task_id": task.task_id, "ref_id": ref_id},
                        )
            except Exception:
                pass
        parts = [
            f"任务 `{task.task_id}` | {task.title}",
            f"状态: {task.status} ({task.progress_pct}%)",
            f"步骤: {task.current_step}",
        ]
        trace_id = str((task.checkpoint or {}).get("trace_id") or "").strip()
        if trace_id:
            parts.append(f"Trace ID: {trace_id}")
        if task.result_summary:
            parts.append(f"摘要: {redact(str(task.result_summary))}")
        if task.result_refs:
            parts.append("Refs: " + ", ".join(task.result_refs))
        if task.error_message:
            parts.append(f"错误: {redact(str(task.error_message))}")
        return ToolResult(ok=True, output="\n".join(parts), summary="已读取后台任务",
                          status="ok", metadata={"task_id": task.task_id, "trace_id": trace_id})


class TaskCancelTool(Tool):
    name = "task_cancel"
    description = "取消指定的后台 Worker 任务。"
    default_risk: RiskLevel = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["task_id"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return f"正在取消后台任务 {arguments.get('task_id', '')}…"

    async def execute(self, arguments: Dict[str, Any], ctx: ToolExecutionContext) -> ToolResult:
        runner = _runner(ctx)
        if runner is None:
            return ToolResult(ok=False, output="后台 Worker 未就绪。", summary="Worker 未挂载", status="error")
        ok, msg = await runner.cancel(str(arguments.get("task_id") or "").strip())
        return ToolResult(ok=ok, output=msg, summary="已取消" if ok else "取消失败",
                          status="ok" if ok else "error")


MAX_SUBAGENT_DEPTH = 1
MAX_SUBAGENT_CONCURRENCY = 3
MAX_SUBAGENT_STEPS = 8
DEFAULT_SUBAGENT_STEPS = 4

_SUBAGENT_EXCLUDED_TOOLS = frozenset(
    {
        "subagent_explore",
        "batch_map",
        "task_dispatch",
        "task_followup",
        "task_inspect",
        "task_cancel",
        "bg_task_submit",
        "ask_user",
        "plan_update",
        "tool_expand",
    }
)

_SUBAGENT_SYSTEM_PROMPT = (
    "你是启明星后台 Worker 派出的轻量只读探索子代理（Read-Only Explorer Subagent）。"
    "你拥有独立的上下文窗口，只能读取、检索、查证和归纳事实，严禁修改任何文件或外部状态。"
    "请聚焦当前分配的子问题，高效调用只读工具获取一手依据，最后输出精炼、结构化的发现摘要"
    "（包含关键文件路径、行号、数据或来源链接，不要寒暄或重复任务说明）。"
)


def build_readonly_subagent_mandate(
    parent_mandate: Any,
    *,
    max_steps: int = DEFAULT_SUBAGENT_STEPS,
) -> Any:
    """Derive a strictly read-only WorkerMandate for an exploration subagent."""
    from brain.worker import WorkerMandate

    parent = (
        parent_mandate
        if isinstance(parent_mandate, WorkerMandate)
        else WorkerMandate.from_dict(parent_mandate if isinstance(parent_mandate, dict) else {})
    )
    bounded_steps = max(1, min(MAX_SUBAGENT_STEPS, int(max_steps), int(parent.max_steps)))
    shell_policy = "deny" if parent.shell_policy == "deny" else "safe_only"
    return WorkerMandate(
        origin=parent.origin,
        allowed_packs=list(parent.allowed_packs),
        writable_paths=[],
        allow_network=bool(parent.allow_network),
        shell_policy=shell_policy,
        surface_write_policy="read_only",
        max_steps=bounded_steps,
        max_reworks=0,
        max_cost_cny=float(parent.max_cost_cny),
        max_prompt_tokens_total=int(parent.max_prompt_tokens_total),
        max_wall_seconds=max(15, min(90, int(parent.max_wall_seconds))),
        browser_mode="isolated",
        allowed_domains=[],
        allow_downloads=False,
        allow_private_browser=False,
        max_page_actions=min(10, int(parent.max_page_actions)),
        profile_id=parent.profile_id,
        require_approval_risks=["confirm", "high", "destructive"],
    )


def build_readonly_subagent_registry(
    parent_registry: Any,
    mandate: Any,
) -> Any:
    """Build a read-only subset of the parent's registry; never expands capabilities."""
    from brain.tools.registry import ToolRegistry
    from brain.worker import (
        _NATIVE_NETWORK_TOOLS,
        _NETWORK_TOOLS,
        _SURFACE_PERSISTENT_WRITE_TOOLS,
        _SURFACE_PROPOSAL_TOOLS,
    )

    sub = ToolRegistry()
    if parent_registry is None:
        return sub
    blocked_names = (
        _SUBAGENT_EXCLUDED_TOOLS
        | _SURFACE_PERSISTENT_WRITE_TOOLS
        | _SURFACE_PROPOSAL_TOOLS
    )
    for tool in parent_registry.list_tools():
        name = tool.name
        if name in blocked_names:
            continue
        is_plugin_tool = bool(getattr(tool, "plugin_id", None)) or (
            "__" in name and not name.startswith("mcp__")
        )
        if (
            name.startswith("mcp__")
            or "mcp" in name.lower()
            or bool(getattr(tool, "dynamic", False))
            or bool(getattr(tool, "is_dynamic", False))
        ) and not is_plugin_tool:
            continue
        if is_plugin_tool and not (
            getattr(tool, "default_risk", "confirm") == "safe"
            and bool(getattr(tool, "read_only", False))
        ):
            continue
        if name == "shell_exec" and getattr(mandate, "shell_policy", "deny") == "deny":
            continue
        if not getattr(mandate, "allow_network", True) and (
            name in _NETWORK_TOOLS or name in _NATIVE_NETWORK_TOOLS
        ):
            continue
        if getattr(tool, "default_risk", "confirm") == "blocked":
            continue
        sub.register(tool, deferred=False)
    return sub


class SubagentExploreTool(Tool):
    """Worker-only bounded read-only subagent fan-out tool (depth <= 1, concurrency <= 3)."""

    name = "subagent_explore"
    description = (
        "在后台 Worker 内部并行派出 1–3 个轻量只读探索子代理（独立上下文窗口），"
        "用于同时调研多个模块、代码路径、文档或外部资料并汇总发现。"
        "硬约束：仅限只读探索（writable_paths 为空）、最大嵌套深度 1、单次最多 3 路并发、共享父任务预算。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_SUBAGENT_CONCURRENCY,
                "description": "要并行探索的子任务列表（1–3 项）",
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {
                            "type": "string",
                            "description": "可选短标签，用于标识本路探索主题",
                        },
                        "goal": {
                            "type": "string",
                            "description": "该子代理需要查证或探索的具体目标（含路径、关键词或问题）",
                        },
                        "max_steps": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": MAX_SUBAGENT_STEPS,
                            "description": "可选最大探索步数（1–8，默认 4）",
                        },
                    },
                    "required": ["goal"],
                },
            },
        },
        "required": ["tasks"],
    }

    def __init__(
        self,
        parent_registry: Any = None,
        *,
        profile_name: Optional[str] = None,
    ) -> None:
        self._parent_registry = parent_registry
        self._profile_name = profile_name

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        tasks = arguments.get("tasks")
        count = len(tasks) if isinstance(tasks, list) else 0
        return f"正在并发派出 {count} 路只读探索子代理…" if count else "正在派出只读探索子代理…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        if ctx.worker_mandate is None:
            return ToolResult(
                ok=False,
                output="BLOCKED: subagent_explore 仅允许在后台 Worker 中调用，前台对话不可使用。",
                summary="仅限后台 Worker",
                status="blocked",
            )
        if int(getattr(ctx, "subagent_depth", 0)) >= MAX_SUBAGENT_DEPTH:
            return ToolResult(
                ok=False,
                output=(
                    f"BLOCKED: 已达到子代理最大嵌套深度（max_depth={MAX_SUBAGENT_DEPTH}），"
                    "禁止子代理再派生子代理。"
                ),
                summary="超出子代理最大深度",
                status="blocked",
            )
        raw_tasks = arguments.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            return ToolResult(
                ok=False,
                output="tasks 必须为非空数组（1–3 项）。",
                summary="缺少探索子任务",
                status="error",
            )
        if len(raw_tasks) > MAX_SUBAGENT_CONCURRENCY:
            return ToolResult(
                ok=False,
                output=(
                    f"单次并发子代理数量超过上限（收到 {len(raw_tasks)} 个，最多 {MAX_SUBAGENT_CONCURRENCY} 个）。"
                    "请合并或分批探索。"
                ),
                summary="超出并发上限",
                status="error",
            )
        normalized_tasks: List[Dict[str, Any]] = []
        for idx, item in enumerate(raw_tasks, start=1):
            if not isinstance(item, dict):
                return ToolResult(
                    ok=False,
                    output=f"tasks[{idx - 1}] 必须是对象。",
                    summary="子任务格式无效",
                    status="error",
                )
            goal = str(item.get("goal") or "").strip()
            if not goal:
                return ToolResult(
                    ok=False,
                    output=f"tasks[{idx - 1}].goal 不能为空。",
                    summary="子任务缺少 goal",
                    status="error",
                )
            label = str(item.get("label") or f"探索-{idx}").strip()[:60]
            raw_steps = item.get("max_steps")
            try:
                steps = int(raw_steps) if raw_steps is not None else DEFAULT_SUBAGENT_STEPS
            except (TypeError, ValueError):
                steps = DEFAULT_SUBAGENT_STEPS
            steps = max(1, min(MAX_SUBAGENT_STEPS, steps))
            normalized_tasks.append({"index": idx, "label": label, "goal": goal, "max_steps": steps})

        if ctx.llm_router is None:
            return ToolResult(
                ok=False,
                output="LLM Router 未挂载，无法启动探索子代理。",
                summary="Router 未就绪",
                status="error",
            )

        from brain.tools.executor import ToolExecutor

        parent_span = current_tool_trace().get("parent_span_id") or ctx.parent_span_id
        semaphore = asyncio.Semaphore(MAX_SUBAGENT_CONCURRENCY)

        async def _run_one(spec: Dict[str, Any]) -> Dict[str, Any]:
            idx = spec["index"]
            label = spec["label"]
            goal = spec["goal"]
            sub_mandate = build_readonly_subagent_mandate(
                ctx.worker_mandate,
                max_steps=spec["max_steps"],
            )
            sub_registry = build_readonly_subagent_registry(
                self._parent_registry,
                sub_mandate,
            )
            sub_handle = ctx.start_trace_span(
                component="subagent:explore",
                phase="execute",
                parent_span_id=parent_span,
                summary=f"只读子代理：{label}",
                input_preview=goal,
            )
            sub_span_id = trace_span_id(sub_handle)
            started = time.perf_counter()
            async with semaphore:
                if ctx.is_cancelled():
                    finish_trace_span(
                        ctx.config,
                        sub_handle,
                        outcome="error",
                        summary=f"只读子代理已取消：{label}",
                        metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
                    )
                    raise asyncio.CancelledError("Parent task cancelled during subagent_explore")
                sub_ctx = ToolExecutionContext(
                    turn_id=f"{ctx.turn_id}:sub{idx}",
                    session_id=ctx.session_id,
                    config=ctx.config,
                    llm_router=ctx.llm_router,
                    memory_backend=ctx.memory_backend,
                    context_store=ctx.context_store,
                    cancel_event=ctx.cancel_event,
                    session_approved_tools=set(),
                    on_status=None,
                    on_approval=None,
                    on_ask_user=None,
                    on_ui_command=None,
                    on_host_capability=ctx._on_host_capability,
                    on_surface_action=None,
                    usage_collector=ctx.usage_collector,
                    task_runner=None,
                    allowed_tools={t.name for t in sub_registry.list_tools()},
                    worker_mandate=sub_mandate,
                    worker_record=ctx.worker_record,
                    tool_argument_narrowing=ctx.tool_argument_narrowing,
                    trace_emitter=ctx.trace_emitter,
                    trace_id=ctx.trace_id,
                    origin_turn_id=ctx.origin_turn_id,
                    ticket_id=ctx.ticket_id,
                    branch=ctx.branch,
                    run_mode=ctx.run_mode,
                    injected_skill_ids=list(ctx.injected_skill_ids),
                    parent_span_id=sub_span_id,
                    subagent_depth=int(getattr(ctx, "subagent_depth", 0)) + 1,
                    plugin_scope=getattr(ctx, "plugin_scope", None),
                    plugin_hook_bus=getattr(ctx, "plugin_hook_bus", None),
                )
                sub_messages = [
                    {"role": "system", "content": _SUBAGENT_SYSTEM_PROMPT},
                    {"role": "system", "content": current_local_time_anchor()},
                    {"role": "user", "content": goal},
                ]
                sub_executor = ToolExecutor(ctx.llm_router)
                try:
                    loop_res = await asyncio.wait_for(
                        sub_executor.run(
                            messages=sub_messages,
                            registry=sub_registry,
                            ctx=sub_ctx,
                            profile_name=self._profile_name,
                            max_steps=sub_mandate.max_steps,
                        ),
                        timeout=float(sub_mandate.max_wall_seconds),
                    )
                except asyncio.CancelledError:
                    finish_trace_span(
                        ctx.config,
                        sub_handle,
                        outcome="error",
                        summary=f"只读子代理已取消：{label}",
                        metrics={"duration_ms": int((time.perf_counter() - started) * 1000)},
                    )
                    raise
                except asyncio.TimeoutError:
                    elapsed_ms = int((time.perf_counter() - started) * 1000)
                    err = f"子代理超时（>{sub_mandate.max_wall_seconds}s）"
                    finish_trace_span(
                        ctx.config,
                        sub_handle,
                        outcome="error",
                        summary=f"只读子代理超时：{label}",
                        output_preview=err,
                        metrics={"duration_ms": elapsed_ms},
                    )
                    return {
                        "label": label,
                        "ok": False,
                        "steps": 0,
                        "stopped_reason": "timeout",
                        "span_id": sub_span_id,
                        "output": err,
                    }
                except Exception as exc:
                    elapsed_ms = int((time.perf_counter() - started) * 1000)
                    safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
                    logger.debug("Subagent %s failed: %s", label, safe_err, exc_info=True)
                    finish_trace_span(
                        ctx.config,
                        sub_handle,
                        outcome="error",
                        summary=f"只读子代理异常：{label}",
                        output_preview=safe_err,
                        metrics={"duration_ms": elapsed_ms},
                    )
                    return {
                        "label": label,
                        "ok": False,
                        "steps": 0,
                        "stopped_reason": "error",
                        "span_id": sub_span_id,
                        "output": f"执行异常: {safe_err}",
                    }

                elapsed_ms = int((time.perf_counter() - started) * 1000)
                ok = loop_res.stopped_reason not in ("budget_exceeded", "circuit_breaker")
                prompt_tokens = sum(int(getattr(u, "prompt_tokens", 0) or 0) for u in loop_res.usages)
                completion_tokens = sum(int(getattr(u, "completion_tokens", 0) or 0) for u in loop_res.usages)
                cost_cny = sum(float(getattr(u, "estimated_cost_cny", 0.0) or 0.0) for u in loop_res.usages)
                finish_trace_span(
                    ctx.config,
                    sub_handle,
                    outcome="ok" if ok else "error",
                    summary=f"只读子代理完成：{label}（{len(loop_res.trace_steps)} 步）",
                    output_preview=loop_res.final_text,
                    metrics={
                        "duration_ms": elapsed_ms,
                        "steps": len(loop_res.trace_steps),
                        "stopped_reason": loop_res.stopped_reason,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "estimated_cost_cny": cost_cny,
                    },
                )
                return {
                    "label": label,
                    "ok": ok,
                    "steps": len(loop_res.trace_steps),
                    "stopped_reason": loop_res.stopped_reason,
                    "span_id": sub_span_id,
                    "output": (loop_res.final_text or "").strip() or "（子代理未返回文本结论）",
                }

        gathered = await asyncio.gather(
            *(_run_one(spec) for spec in normalized_tasks),
            return_exceptions=True,
        )
        results: List[Dict[str, Any]] = []
        for spec, item in zip(normalized_tasks, gathered):
            if isinstance(item, BaseException):
                if isinstance(item, asyncio.CancelledError):
                    raise item
                safe_err = ctx.config.redact_secrets(f"{type(item).__name__}: {item}")
                results.append(
                    {
                        "label": spec["label"],
                        "ok": False,
                        "steps": 0,
                        "stopped_reason": "error",
                        "span_id": "",
                        "output": f"执行异常: {safe_err}",
                    }
                )
            else:
                results.append(item)

        succeeded = sum(1 for r in results if r["ok"])
        sections: List[str] = []
        for r in results:
            status_tag = "完成" if r["ok"] else f"失败/{r['stopped_reason']}"
            sections.append(
                f"### [{r['label']}] ({status_tag}, {r['steps']} 步)\n{r['output']}"
            )
        all_budget_exceeded = all(r["stopped_reason"] == "budget_exceeded" for r in results)
        return ToolResult(
            ok=succeeded > 0,
            output="\n\n".join(sections),
            summary=f"子代理探索完成（成功 {succeeded}/{len(results)}）",
            status="ok" if succeeded > 0 else ("blocked" if all_budget_exceeded else "error"),
            metadata={
                "subagents": [
                    {
                        "label": r["label"],
                        "ok": r["ok"],
                        "steps": r["steps"],
                        "stopped_reason": r["stopped_reason"],
                        "span_id": r["span_id"],
                    }
                    for r in results
                ]
            },
        )
