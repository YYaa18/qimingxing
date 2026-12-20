from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from brain.prompts import current_local_time_anchor
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel

PLAN_TOOL_NAME = "plan_update"
PLAN_STATUSES = {"pending", "in_progress", "done", "blocked"}

PLAN_SYSTEM_PROMPT = (
    "你是启明星后台任务的规划器。先为任务制定 2-4 个可验证的里程碑，再交给执行器。"
    "涉及“今天/明天/近期/最新”等时间要求时，严格以消息中的【当前本地时间】为准，"
    "不得被参考上下文里的历史日期误导。"
    "不要调用工具，不要输出解释或 Markdown；只输出一个 JSON 对象。"
)

_PLAN_EXAMPLE = {
    "goal_summary": "一句话概括用户真正要的交付",
    "acceptance_criteria": ["可客观检查的验收标准 1", "验收标准 2"],
    "milestones": [
        {"title": "先核实输入与约束", "status": "pending"},
        {"title": "完成核心处理并生成产物", "status": "pending"},
        {"title": "核对关键数字与交付完整性", "status": "pending"},
    ],
}


@dataclass
class PlanMilestone:
    milestone_id: str
    title: str
    status: str = "pending"
    note: str = ""

    @classmethod
    def from_dict(cls, raw: Dict[str, Any], index: int) -> "PlanMilestone":
        status = str(raw.get("status") or "pending").strip().lower()
        if status not in PLAN_STATUSES:
            status = "pending"
        return cls(
            milestone_id=str(raw.get("milestone_id") or raw.get("id") or f"M{index}"),
            title=str(raw.get("title") or raw.get("name") or f"里程碑 {index}").strip()[:120],
            status=status,
            note=str(raw.get("note") or "")[:300],
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "milestone_id": self.milestone_id,
            "title": self.title,
            "status": self.status,
            "note": self.note,
        }


@dataclass
class WorkerPlan:
    goal_summary: str = ""
    acceptance_criteria: List[str] = field(default_factory=list)
    milestones: List[PlanMilestone] = field(default_factory=list)
    discovered_facts: List[str] = field(default_factory=list)
    revision: int = 1
    proposed_subtasks: Optional[List[Dict[str, Any]]] = field(default=None, repr=False)

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> Optional["WorkerPlan"]:
        if not isinstance(raw, dict):
            return None
        milestones_raw = raw.get("milestones")
        if not isinstance(milestones_raw, list) or not milestones_raw:
            return None
        milestones: List[PlanMilestone] = []
        for index, item in enumerate(milestones_raw[:6], start=1):
            if isinstance(item, dict):
                milestone = PlanMilestone.from_dict(item, index)
            elif isinstance(item, str) and item.strip():
                milestone = PlanMilestone(f"M{index}", item.strip()[:120])
            else:
                continue
            milestones.append(milestone)
        if not milestones:
            return None
        criteria = [
            str(item).strip()[:200]
            for item in (raw.get("acceptance_criteria") or [])
            if str(item).strip()
        ][:6]
        facts = [
            str(item).strip()[:300]
            for item in (raw.get("discovered_facts") or [])
            if str(item).strip()
        ][-12:]
        return cls(
            goal_summary=str(raw.get("goal_summary") or "")[:200],
            acceptance_criteria=criteria,
            milestones=milestones,
            discovered_facts=facts,
            revision=max(1, int(raw.get("revision") or 1)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_summary": self.goal_summary,
            "acceptance_criteria": list(self.acceptance_criteria),
            "milestones": [milestone.to_dict() for milestone in self.milestones],
            "discovered_facts": list(self.discovered_facts),
            "revision": self.revision,
        }

    def completed_milestones(self) -> List[PlanMilestone]:
        return [item for item in self.milestones if item.status == "done"]

    def current_milestone(self) -> Optional[PlanMilestone]:
        for milestone in self.milestones:
            if milestone.status == "in_progress":
                return milestone
        for milestone in self.milestones:
            if milestone.status == "pending":
                return milestone
        return None

    def progress_label(self) -> str:
        total = len(self.milestones)
        if total <= 0:
            return ""
        current = self.current_milestone()
        if current is None:
            return f"[{total}/{total}] 全部里程碑已完成"
        index = self.milestones.index(current) + 1
        return f"[{index}/{total}] {current.title}"

    def reminder_text(self) -> str:
        """3-5 line reminder appended to the dynamic tail, never the prefix."""
        current = self.current_milestone()
        if current is None:
            return "[计划提醒] 所有里程碑已完成，请聚焦最终交付与自检。"
        lines = [f"[计划提醒] 当前里程碑：{self.progress_label()}"]
        pending = [
            item.title
            for item in self.milestones
            if item.status == "pending" and item is not current
        ]
        if pending:
            lines.append("后续：" + "；".join(pending[:2]))
        if self.acceptance_criteria:
            lines.append("验收：" + "；".join(self.acceptance_criteria[:2]))
        if self.discovered_facts:
            lines.append("已确认事实：" + "；".join(self.discovered_facts[-2:]))
        return "\n".join(lines[:5])

    def render_for_prompt(self) -> str:
        lines = ["【执行计划】"]
        if self.goal_summary:
            lines.append(f"目标摘要：{self.goal_summary}")
        if self.acceptance_criteria:
            lines.append("验收标准：")
            lines.extend(f"- {item}" for item in self.acceptance_criteria)
        lines.append("里程碑：")
        for milestone in self.milestones:
            mark = {
                "pending": "待开始",
                "in_progress": "进行中",
                "done": "已完成",
                "blocked": "受阻",
            }.get(milestone.status, milestone.status)
            line = f"- [{milestone.milestone_id}] {milestone.title}（{mark}）"
            if milestone.note:
                line += f"：{milestone.note[:120]}"
            lines.append(line)
        if self.discovered_facts:
            lines.append("已发现事实：")
            lines.extend(f"- {item}" for item in self.discovered_facts[-6:])
        return "\n".join(lines)

    def resume_hint(self) -> str:
        done = [item.title for item in self.milestones if item.status == "done"]
        remaining = [
            item.title
            for item in self.milestones
            if item.status in ("pending", "in_progress", "blocked")
        ]
        lines = ["【断点续接】这是重启后恢复的任务，不要从头重跑。"]
        lines.append("已完成：" + ("；".join(done[:4]) if done else "无"))
        lines.append("待完成：" + ("；".join(remaining[:4]) if remaining else "无"))
        if self.discovered_facts:
            lines.append("已确认事实：" + "；".join(self.discovered_facts[-4:]))
        return "\n".join(lines)

    def update_milestone(
        self,
        milestone_id: str,
        status: str,
        note: str = "",
    ) -> bool:
        status_clean = (status or "").strip().lower()
        if status_clean not in PLAN_STATUSES:
            return False
        target = None
        wanted = (milestone_id or "").strip().lower()
        for milestone in self.milestones:
            if milestone.milestone_id.lower() == wanted:
                target = milestone
                break
        if target is None and wanted:
            for milestone in self.milestones:
                if wanted in milestone.title.lower():
                    target = milestone
                    break
        if target is None:
            current = self.current_milestone()
            if current is None:
                return False
            target = current
        changed = target.status != status_clean
        target.status = status_clean
        if note:
            if target.note != note[:300]:
                changed = True
            target.note = note[:300]
        if status_clean == "in_progress":
            for milestone in self.milestones:
                if milestone is not target and milestone.status == "in_progress":
                    milestone.status = "pending"
        return changed

    def add_fact(self, fact: str) -> bool:
        clean = " ".join(str(fact or "").split())[:300]
        if not clean or clean in self.discovered_facts:
            return False
        self.discovered_facts.append(clean)
        if len(self.discovered_facts) > 12:
            self.discovered_facts = self.discovered_facts[-12:]
        return True


def _extract_json_object(raw: str) -> Optional[Dict[str, Any]]:
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def parse_worker_plan(raw: str, goal_prompt: str) -> Optional[WorkerPlan]:
    payload = _extract_json_object(raw)
    if payload is None:
        return None
    plan = WorkerPlan.from_dict(payload)
    if plan is None:
        return None
    # Transient only. The runner freezes and persists accepted assignments separately.
    if isinstance(payload.get("subtasks"), list):
        plan.proposed_subtasks = payload["subtasks"]
    if not plan.goal_summary:
        plan.goal_summary = " ".join(goal_prompt.split())[:160]
    if not plan.acceptance_criteria:
        plan.acceptance_criteria = ["完成用户目标并交付可验证结果"]
    return plan


def build_plan_messages(
    goal_prompt: str,
    context_text: str = "",
    *,
    now: Optional[_dt.datetime] = None,
    planning_roles: Optional[Dict[str, str]] = None,
) -> List[Dict[str, str]]:
    example = _PLAN_EXAMPLE
    if planning_roles and len(planning_roles) >= 2:
        first, second = list(planning_roles)[:2]
        example = {
            "routing_reason": "列出各结果真正依赖的输入。若选择单人，说明为什么不能独立核验或协作不划算",
            "subtasks": [
                {"id": "first", "worker_slug": first, "goal": "第一项独立结果及核验标准", "depends_on": []},
                {"id": "second", "worker_slug": second, "goal": "第二项独立结果及核验标准", "depends_on": []},
            ],
            **example,
        }
    user = (
        f"{current_local_time_anchor(now)}\n\n"
        "为下面的后台任务制定执行计划。只输出 JSON，格式示例：\n"
        f"{json.dumps(example, ensure_ascii=False, indent=2)}\n\n"
        "要求：\n"
        "1. milestones 2-4 个，按执行顺序排列，每个都可用工具结果验证；\n"
        "2. acceptance_criteria 2-4 条，必须覆盖用户真正要的交付；\n"
        "3. 不要写具体工具调用参数，也不要输出计划之外的文字；\n"
        "4. 涉及“今天/明天/最新”等相对时间时，严格以【当前本地时间】为准，不要沿用历史上下文中的旧日期。\n\n"
        f"任务目标：\n{goal_prompt.strip()}"
    )
    if context_text:
        user += f"\n\n可参考的历史上下文（可能为空或部分相关，日期仅供历史参考）：\n{context_text[:1800]}"
    return [
        {"role": "system", "content": PLAN_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


class PlanUpdateTool(Tool):
    """Zero-side-effect internal tool: lets the Worker maintain its own plan."""

    name = PLAN_TOOL_NAME
    description = (
        "更新当前后台任务的执行计划：推进/完成/阻塞某个里程碑，或记录已确认事实。"
        "在里程碑完成、发现关键事实或需要调整路径时调用；不要用它替代实际交付。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = False
    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["milestone", "fact", "note"],
                "description": "milestone=更新里程碑；fact=记录已确认事实；note=给当前里程碑加备注",
            },
            "milestone_id": {
                "type": "string",
                "description": "里程碑 ID，如 M1；留空则作用于当前里程碑",
            },
            "status": {
                "type": "string",
                "enum": ["pending", "in_progress", "done", "blocked"],
                "description": "里程碑新状态",
            },
            "fact": {"type": "string", "description": "已确认的关键事实"},
            "note": {"type": "string", "description": "里程碑备注"},
        },
        "required": ["action"],
    }

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        return "正在更新执行计划…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        runner = ctx.task_runner
        updater = getattr(runner, "apply_plan_update", None)
        if updater is None:
            return ToolResult(
                ok=False,
                output="当前任务没有可用的执行计划。",
                summary="计划更新不可用",
                status="error",
            )
        return await updater(
            ctx.turn_id,
            arguments,
            record=getattr(ctx, "worker_record", None),
        )
