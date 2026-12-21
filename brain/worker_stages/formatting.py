from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.llm.models import strip_leaked_tool_call_markup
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
    "独立网页检索/读取、文件检查等只读操作尽量在同一轮批量并行发起工具调用，减少总轮次与重复开销；"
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
    cleaned = strip_leaked_tool_call_markup(cleaned)
    if (dsml_calls or "<tool_call" in str(text or "").lower() or "<｜｜DSML" in str(text or "")) and not cleaned:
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


def _markdown_safe_cut(text: str, limit: int) -> int:
    """Largest prefix length <= limit that does not split a markdown table/code fence."""
    if limit <= 0:
        return 0
    lines = text.splitlines(keepends=True)
    offsets: List[int] = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    cut_limit = limit
    in_fence = False
    fence_start = 0
    i = 0
    n = len(lines)
    while i < n:
        start = offsets[i]
        if start >= limit:
            break
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_fence:
                in_fence = True
                fence_start = start
            else:
                in_fence = False
            i += 1
            continue
        if stripped.startswith("|"):
            block_start = start
            j = i + 1
            while j < n and lines[j].strip().startswith("|"):
                j += 1
            block_end = offsets[j - 1] + len(lines[j - 1])
            if block_start < limit < block_end:
                cut_limit = min(cut_limit, block_start)
            i = j
            continue
        i += 1
    if in_fence and fence_start < limit:
        cut_limit = min(cut_limit, fence_start)
    return max(0, min(cut_limit, limit))


def _strip_trailing_markdown_heading(text: str) -> str:
    result = text.rstrip()
    while result:
        last_line = result.rsplit("\n", 1)[-1].strip()
        if re.match(r"^#{1,6}\s+\S", last_line):
            result = result[: len(result) - len(last_line)].rstrip()
            continue
        break
    return result


def result_summary_preview(text: str, limit: int = 500) -> str:
    """Truncate for compact cards at a clean markdown/sentence boundary."""
    cleaned = strip_leaked_tool_call_markup(str(text or "")).strip()
    if len(cleaned) <= limit:
        return cleaned
    budget = max(1, limit - 2)
    safe_limit = _markdown_safe_cut(cleaned, budget)
    if safe_limit <= 0:
        safe_limit = budget
    window = cleaned[:safe_limit].rstrip()
    para = window.rfind("\n\n")
    if para >= int(limit * 0.55):
        candidate = window[:para]
    else:
        punct = max(window.rfind(p) for p in "。；！？")
        if punct >= int(limit * 0.55):
            candidate = window[: punct + 1]
        else:
            newline = window.rfind("\n")
            if newline >= int(limit * 0.55):
                candidate = window[:newline]
            else:
                candidate = window
    candidate = _strip_trailing_markdown_heading(candidate).rstrip()
    if not candidate:
        candidate = _strip_trailing_markdown_heading(window).rstrip() or cleaned[:budget].rstrip()
    result = candidate + "\n…"
    if len(result) > limit:
        result = result[: max(1, limit - 1)].rstrip() + "…"
    return result


_UNUSABLE_SUMMARY_PLACEHOLDERS = (
    "任务已完成，但上游返回了无法解析的工具调用；建议重试。",
)


def fallback_summary_from_deliverables(
    summary_text: str,
    deliverable_paths: List[str],
    *,
    max_chars: int = 2400,
) -> str:
    """When final narration is empty or leaked markup, synthesize from primary delivered .md."""
    cleaned = str(summary_text or "").strip()
    if cleaned and cleaned not in _UNUSABLE_SUMMARY_PLACEHOLDERS:
        return cleaned
    md_candidates: List[Path] = []
    other_names: List[str] = []
    for raw in deliverable_paths or []:
        p = Path(str(raw)).expanduser()
        if not p.is_file():
            continue
        if p.suffix.lower() in (".md", ".markdown") and p.name.lower() != "report.md":
            md_candidates.append(p)
        else:
            other_names.append(p.name)
    for md_path in md_candidates:
        try:
            body = md_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if body:
            if len(body) > max_chars:
                body = body[:max_chars].rstrip() + "\n\n…"
            return body
    if other_names:
        return "任务已完成，已生成以下交付文件：" + "、".join(other_names[:6])
    return cleaned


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
    """Assemble the deterministic initial message prefix for a Worker run.

    Layered strictly by mutability into 2 system messages + user goal:
    - messages[0]: L0 Global Static (`BG_TASK_SYSTEM_PROMPT`), byte-identical
      across all Worker tasks and minutes for cross-task KV-cache reuse.
    - messages[1]: Task-scoped dynamic context ordered from least-volatile to
      most-volatile (role/pack instructions -> worktree -> context -> plan ->
      minute time anchor), stable across all turns of this Worker run.
    - messages[2]: User goal.
    """
    messages: List[Dict[str, Any]] = [
        {
            "role": "system",
            "content": BG_TASK_SYSTEM_PROMPT,
        },
    ]
    task_blocks: List[str] = []
    if profile_instructions:
        task_blocks.append(f"[WorkerProfile:{profile_id} 执行约束]\n" + profile_instructions)
    if worker_instructions:
        task_blocks.append(f"[WorkerSpec:{worker_slug} 专职约束]\n" + worker_instructions)
    if deferred_tools_prompt:
        task_blocks.append(deferred_tools_prompt)
    if worktree_path:
        task_blocks.append(
            f"隔离工作目录：{worktree_path}。"
            "所有文件写入、测试和 shell_exec 都必须在此目录内；"
            "shell_exec 的 cwd 已默认绑定到此目录，不要覆盖为其他路径。"
        )
    if context_text:
        task_blocks.append(context_text)
    if plan is not None:
        task_blocks.append(plan.render_for_prompt())
    if resumed_with_plan and plan is not None:
        task_blocks.append(plan.resume_hint())
    task_blocks.append(current_local_time_anchor(now))
    messages.append({"role": "system", "content": "\n\n".join(task_blocks)})
    messages.append({"role": "user", "content": goal_prompt})
    return messages
