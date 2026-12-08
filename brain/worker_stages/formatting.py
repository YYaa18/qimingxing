from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Dict, List, Optional

from brain.llm_router import parse_dsml_tool_calls
from brain.prompts import current_local_time_anchor
from brain.worker_plan import WorkerPlan

BG_TASK_SYSTEM_PROMPT = (
    "你是启明星（Qimingxing）后台异步长任务执行引擎。\n"
    "当前运行在独立隔离上下文中，主对话不受阻塞。\n"
    "请严谨调用可用工具收集与核实信息，禁止编造未观测的结果或路径；\n"
    "如果遇到需要用户确认的操作，请正常发起工具调用以触发原生审批弹窗。\n"
    "最终输出必须结果优先：先用 1-3 句给出结论与关键数字，再说明未完成/异常。"
    "产物文件由系统以附件卡片自动呈现，正文不要罗列绝对路径或文件清单；"
    "只生成用户要求的最终交付物，不要在输出目录制造校验/中间/临时文件；"
    "办公文件的表格键值匹配重命名（如按序号/票号改名 PDF）优先用 doc_match_rename 一步完成，"
    "它已产出副本与核对报告，不要拆成 sheet_transform + doc_rename 多步；"
    "除非任务目标明确要求配图、找图或下载照片，禁止调用 web_image_search 或附带无关图片；"
    "历史记忆与过往任务默认不预注入上下文，仅当确实需要个人背景时按需调用 memory_search / work_history_inspect / wiki_search，查询实时外部信息严禁翻旧记录；"
    "若任务要求将结果整理/保存为智能文档（活文档），直接调用 wiki_create_doc 写入知识库 docs/（长任务可先建骨架再用 wiki_update_doc 分阶段更新章节），不要用 doc_generate 落本地临时文件代替；"
    "若需要批量调研或提取 3 个以上独立文件/网页/条目，优先调用 batch_map 并行扇出处理，避免在主上下文里串行消耗步数；"
    "禁止复述工具调用步骤、内心独白、‘我将/我会先…’等过程性叙述。"
)

_RESULT_HEADING_RE = re.compile(
    r"^\s*(?:#{1,4}\s*)?(?:结论|结果|交付结果|核对结果|最终结果|交付物)\s*[:：]?\s*$",
    re.MULTILINE,
)
_ADVISOR_CONSULTATION_RE = re.compile(
    r"\[Advisor consultation #\d+\].*?\[End of advisor consultation #\d+\]\s*",
    re.DOTALL,
)
_ADVISOR_UNCLOSED_RE = re.compile(
    r"\[Advisor consultation #\d+\][\s\S]*$",
)
_ADVISOR_REVIEW_RE = re.compile(r"(?m)^\[Advisor review\].*\n?")
_PROCESS_LEAD_RE = re.compile(
    r"^\s*(?:"
    r"我(?:先|会|将|已经|已|来|再)|"
    r"首先|接下来|现在|第一步|让我|下面我|先(?:列出|读取|查看|检查|扫描|枚举)"
    r")[^\n]{0,160}[。\n]",
)


def compute_worker_progress_pct(
    *,
    prev_pct: int,
    step: Optional[int],
    limit: int,
    plan: Optional[WorkerPlan] = None,
    in_rework: bool = False,
) -> int:
    """Compute a strictly monotonic, milestone-aware progress percentage."""
    floor = max(0, min(99, int(prev_pct or 0)))
    lim_val = max(1, int(limit or 1))
    if in_rework:
        step_val = max(1, int(step or 1))
        rework_pct = min(97, 93 + int(4 * step_val / lim_val))
        return max(floor, rework_pct)

    if step is not None and int(step) > 0:
        step_pct = min(85, 10 + int(75 * int(step) / lim_val))
    else:
        step_pct = floor

    plan_pct = 0
    if plan is not None and plan.milestones:
        total = len(plan.milestones)
        done = sum(1 for m in plan.milestones if m.status == "done")
        has_active = any(m.status == "in_progress" for m in plan.milestones)
        if done >= total:
            plan_pct = 86
        else:
            slice_span = 74.0 / total
            raw = 12.0 + done * slice_span
            if has_active:
                raw += 0.25 * slice_span
            plan_pct = min(85, int(raw))

    candidate = max(plan_pct, step_pct)
    return min(88, max(floor, candidate))


def clean_result_narration(text: str) -> str:
    """Drop a process preface before the real result section."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return cleaned
    cleaned = _ADVISOR_CONSULTATION_RE.sub("", cleaned)
    cleaned = _ADVISOR_UNCLOSED_RE.sub("", cleaned)
    cleaned = _ADVISOR_REVIEW_RE.sub("", cleaned).strip()
    if not cleaned:
        return ""
    cleaned, dsml_calls = parse_dsml_tool_calls(cleaned)
    if dsml_calls and not cleaned:
        cleaned = "任务已完成，但上游返回了无法解析的工具调用；建议重试。"
    elif "<｜｜DSML" in cleaned:
        cleaned = re.sub(r"<[^>]*DSML[^>]*>.*?</[^>]*DSML[^>]*>", "", cleaned, flags=re.DOTALL)
        cleaned = re.sub(r"<[^>]*DSML[^>]*>", "", cleaned).strip()
        if not cleaned:
            cleaned = "任务已完成，但上游返回了无法解析的工具调用；建议重试。"
    cleaned = re.sub(r"^\*{1,3}\s+", "", cleaned)
    match = _RESULT_HEADING_RE.search(cleaned, 0, min(len(cleaned), 400))
    if match and match.start() > 0:
        cleaned = cleaned[match.start():].lstrip()
        cleaned = re.sub(r"^#{1,4}\s*", "", cleaned, count=1).lstrip()
        heading_end = cleaned.find("\n")
        if heading_end >= 0:
            cleaned = cleaned[heading_end + 1:].lstrip()
    for _ in range(2):
        stripped = _PROCESS_LEAD_RE.sub("", cleaned, count=1)
        if stripped == cleaned:
            break
        stripped = stripped.lstrip()
        if not stripped:
            break
        cleaned = stripped
    return cleaned.strip()


def result_summary_preview(text: str, limit: int = 500) -> str:
    """Truncate for the live card at a sentence boundary, not mid-word."""
    cleaned = str(text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    head = cleaned[: max(1, limit - 2)]
    cut = max(
        head.rfind("\n"),
        head.rfind("。"),
        head.rfind("；"),
        head.rfind("！"),
        head.rfind("？"),
    )
    if cut >= int(limit * 0.55):
        return (head[: cut + 1].rstrip() + "\n…")[:limit]
    return (head.rstrip() + "…")[:limit]


def build_rework_messages(
    messages: List[Dict[str, Any]],
    summary_text: str,
    instruction: str,
) -> List[Dict[str, Any]]:
    """Add a rework turn without breaking strict user/assistant alternation."""
    draft = (summary_text or "").strip()[:12000] or "（上一版交付草稿为空）"
    return list(messages) + [
        {"role": "assistant", "content": draft},
        {"role": "user", "content": instruction},
    ]


def with_doc_key_facts(summary_text: str, trace_steps: list) -> str:
    """Guarantee the invoice workflow leads with its deterministic numbers."""
    match_fact = next(
        (
            step.summary
            for step in reversed(trace_steps)
            if getattr(step, "tool_name", "") == "doc_match_rename"
            and getattr(step, "status", "") == "ok"
            and getattr(step, "summary", "")
        ),
        "",
    )
    if match_fact and "关键数字" not in summary_text[:80]:
        return f"关键数字：{match_fact}\n\n{summary_text}"
    return summary_text


def build_worker_initial_messages(
    *,
    goal_prompt: str,
    worktree_path: Optional[str] = None,
    context_text: str = "",
    profile_id: str = "",
    profile_instructions: str = "",
    worker_slug: str = "",
    worker_instructions: str = "",
    plan: Optional[WorkerPlan] = None,
    resumed_with_plan: bool = False,
    deferred_tools_prompt: str = "",
    now: Optional[_dt.datetime] = None,
) -> List[Dict[str, Any]]:
    """Assemble the deterministic initial message prefix for a Worker run."""
    system_head = f"{BG_TASK_SYSTEM_PROMPT}\n\n{current_local_time_anchor(now)}"
    if deferred_tools_prompt:
        system_head = f"{system_head}\n\n{deferred_tools_prompt}"
    messages: List[Dict[str, Any]] = [
        {
            "role": "system",
            "content": system_head,
        },
    ]
    if worktree_path:
        messages.append(
            {
                "role": "system",
                "content": (
                    f"隔离工作目录：{worktree_path}。"
                    "所有文件写入、测试和 shell_exec 都必须在此目录内；"
                    "shell_exec 的 cwd 已默认绑定到此目录，不要覆盖为其他路径。"
                ),
            }
        )
    if context_text:
        messages.append({"role": "system", "content": context_text})
    if profile_instructions:
        messages.append(
            {
                "role": "system",
                "content": f"[WorkerProfile:{profile_id} 执行约束]\n" + profile_instructions,
            }
        )
    if worker_instructions:
        messages.append(
            {
                "role": "system",
                "content": f"[WorkerSpec:{worker_slug} 专职约束]\n" + worker_instructions,
            }
        )
    if plan is not None:
        messages.append({"role": "system", "content": plan.render_for_prompt()})
    if resumed_with_plan and plan is not None:
        messages.append({"role": "system", "content": plan.resume_hint()})
    messages.append({"role": "user", "content": goal_prompt})
    return messages
