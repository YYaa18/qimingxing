from __future__ import annotations

import asyncio
import csv
import inspect
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from brain.llm.gateway import is_slow_model_name
from brain.llm_router import LLMRouter, LLMUsage, parse_dsml_tool_calls
from brain.prompts import current_local_time_anchor
from brain.tools.base import finish_trace_span, start_trace_span, trace_metrics
from brain.utils import truncate_head_tail
from brain.worker_evidence_index import INLINE_MODE_MAX_CHARS, EvidenceIndex

logger = logging.getLogger("qimingxing.worker.verifier")

_ERROR_CELLS = {"#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#N/A", "#NULL!", "#NUM!"}
_TEXT_SUFFIXES = {".md", ".txt", ".json", ".csv", ".html", ".py", ".yaml", ".yml"}
_MAX_SHEET_CELLS = 20_000
_SECRET_SCRUB_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{12,}|Bearer\s+[A-Za-z0-9._\-]{12,}|"
    r"(?:api[_-]?key|token|secret|password)\s*[=:]\s*['\"]?[A-Za-z0-9._\-]{8,}['\"]?)",
    re.IGNORECASE,
)


def _redact_clip(
    text: Any,
    redactor: Optional[Callable[[str], str]] = None,
    *,
    limit: int = 300,
) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    if callable(redactor):
        try:
            raw = str(redactor(raw) or "")
        except Exception:
            pass
    raw = _SECRET_SCRUB_RE.sub("[REDACTED]", raw)
    if len(raw) > limit:
        return raw[: max(1, limit - 1)].rstrip() + "…"
    return raw


@dataclass
class SemanticVerdict:
    passed: bool = True
    issues: List[str] = field(default_factory=list)
    rework_hint: str = ""
    error: str = ""
    usage: LLMUsage = field(default_factory=LLMUsage)
    status: str = ""  # "passed" | "rejected" | "unverified"
    usage_recorded: bool = False
    lessons: Optional[List[Dict[str, Any]]] = None
    reviews: Optional[List[Dict[str, Any]]] = None
    duplicates: Optional[List[List[str]]] = None

    def __post_init__(self) -> None:
        if not self.status:
            if self.error:
                self.status = "unverified"
            elif self.passed:
                self.status = "passed"
            else:
                self.status = "rejected"


def _dedupe_paths(paths: Iterable[str]) -> List[Path]:
    out: List[Path] = []
    seen: set[str] = set()
    for raw in paths:
        text = str(raw or "").strip().rstrip(".,;:，。；：")
        if not text:
            continue
        try:
            path = Path(text).expanduser()
        except OSError:
            continue
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


def _format_xlsx_cell(value: Any, formula: Any) -> Optional[str]:
    is_formula = isinstance(formula, str) and formula.startswith("=")
    if is_formula:
        if value is not None:
            return f"{value} ({formula})"
        return formula
    if value is not None:
        return str(value)
    if formula is not None:
        return str(formula)
    return None


def _check_xlsx(path: Path) -> List[str]:
    from openpyxl import load_workbook

    issues: List[str] = []
    wb_values = None
    wb_formulas = None
    try:
        wb_values = load_workbook(path, read_only=True, data_only=True)
        wb_formulas = load_workbook(path, read_only=True, data_only=False)
        for sheet_idx, sheet in enumerate(wb_values.worksheets):
            formula_sheet = (
                wb_formulas.worksheets[sheet_idx]
                if sheet_idx < len(wb_formulas.worksheets)
                else None
            )
            non_empty = False
            scanned = 0
            for row in sheet.iter_rows(values_only=True):
                for value in row:
                    scanned += 1
                    if value is None:
                        continue
                    non_empty = True
                    text = str(value).strip().upper()
                    if text in _ERROR_CELLS:
                        issues.append(
                            f"公式错误 {text} @ {path.name}/{sheet.title}"
                        )
                if scanned >= _MAX_SHEET_CELLS:
                    break
            if not non_empty and formula_sheet is not None:
                f_scanned = 0
                for row in formula_sheet.iter_rows(values_only=True):
                    for value in row:
                        f_scanned += 1
                        if value is not None:
                            non_empty = True
                            break
                    if non_empty or f_scanned >= _MAX_SHEET_CELLS:
                        break
            if not non_empty:
                issues.append(f"工作表为空：{path.name}/{sheet.title}")
        return issues
    except Exception as exc:
        return [f"Excel 无法解析：{type(exc).__name__}: {exc}"]
    finally:
        for wb in (wb_values, wb_formulas):
            if wb is not None:
                try:
                    wb.close()
                except Exception:
                    pass


def _check_csv(path: Path) -> List[str]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
    except Exception as exc:
        return [f"CSV 无法解析：{type(exc).__name__}: {exc}"]
    non_empty = [row for row in rows if any(cell.strip() for cell in row)]
    if not non_empty:
        return [f"CSV 为空：{path.name}"]
    header = non_empty[0]
    if not any(cell.strip() for cell in header):
        return [f"CSV 缺少表头：{path.name}"]
    issues: List[str] = []
    if len(non_empty) <= 1:
        issues.append(f"CSV 只有表头，没有数据行：{path.name}")
    for index, row in enumerate(non_empty[1:], start=2):
        if len(row) != len(header):
            issues.append(f"CSV 第 {index} 行列数 {len(row)} != 表头 {len(header)}：{path.name}")
            break
    return issues


def _check_pdf(path: Path) -> List[str]:
    try:
        from pypdf import PdfReader

        pages = len(PdfReader(str(path)).pages)
    except Exception as exc:
        return [f"PDF 无法解析：{type(exc).__name__}: {exc}"]
    return [] if pages > 0 else [f"PDF 没有页面：{path.name}"]


def _check_json(path: Path) -> List[str]:
    try:
        json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"JSON 语法错误：{type(exc).__name__}: {exc}"]
    return []


def verify_file_paths(paths: Iterable[str]) -> Tuple[bool, List[str]]:
    """Layer 1: deterministic existence + structural checks (zero tokens)."""
    issues: List[str] = []
    for path in _dedupe_paths(paths):
        try:
            if not path.exists():
                issues.append(f"声称生成的文件不存在：{path}")
                continue
            if path.is_file() and path.stat().st_size <= 0:
                issues.append(f"声称生成的文件为空：{path}")
                continue
        except OSError as exc:
            issues.append(f"无法校验文件 {path}: {exc}")
            continue
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        try:
            if suffix in (".xlsx", ".xlsm"):
                issues.extend(_check_xlsx(path))
            elif suffix == ".csv":
                issues.extend(_check_csv(path))
            elif suffix == ".pdf":
                issues.extend(_check_pdf(path))
            elif suffix == ".json":
                issues.extend(_check_json(path))
        except Exception as exc:
            issues.append(f"深度校验 {path.name} 异常：{type(exc).__name__}: {exc}")
    return (not issues, issues)


def _preview_file(path: Path, limit: int = 4000) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix in (".xlsx", ".xlsm"):
            from itertools import zip_longest
            from openpyxl import load_workbook

            wb_values = load_workbook(path, read_only=True, data_only=True)
            wb_formulas = load_workbook(path, read_only=True, data_only=False)
            try:
                lines: List[str] = []
                for idx_s, sheet in enumerate(wb_values.worksheets[:3]):
                    f_sheet = (
                        wb_formulas.worksheets[idx_s]
                        if idx_s < len(wb_formulas.worksheets)
                        else None
                    )
                    val_rows = []
                    for i, r in enumerate(sheet.iter_rows(values_only=True)):
                        if i >= 12:
                            break
                        val_rows.append(r)
                    f_rows = []
                    formula_count = 0
                    if f_sheet is not None:
                        for i, r in enumerate(f_sheet.iter_rows(values_only=True)):
                            if i < 12:
                                f_rows.append(r)
                            for cell in r:
                                if isinstance(cell, str) and cell.startswith("="):
                                    formula_count += 1
                    rows: List[str] = []
                    for vr, fr in zip_longest(val_rows, f_rows, fillvalue=()):
                        cells = [
                            rendered
                            for v, f in zip_longest(vr or (), fr or (), fillvalue=None)
                            if (rendered := _format_xlsx_cell(v, f)) is not None
                        ]
                        if cells:
                            rows.append(" | ".join(cells))
                    tag = f"（公式数={formula_count}）" if formula_count > 0 else ""
                    lines.append(f"[{sheet.title}{tag}] " + " / ".join(rows))
                return "\n".join(lines)[:limit]
            finally:
                for wb in (wb_values, wb_formulas):
                    try:
                        wb.close()
                    except Exception:
                        pass
        if suffix == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            return "\n".join(
                (page.extract_text() or "")[:500] for page in reader.pages[:2]
            )[:limit]
        if suffix in _TEXT_SUFFIXES or suffix == "":
            text = path.read_text(encoding="utf-8-sig", errors="ignore")
            if len(text) <= limit:
                return text
            return truncate_head_tail(
                text,
                max_chars=limit,
                notice="预览为头尾抽样，中间内容已省略",
            )
    except Exception as exc:
        return f"（预览失败：{type(exc).__name__}）"
    return "（二进制文件）"


def build_artifact_previews(paths: Sequence[str], *, max_files: int = 4) -> str:
    chunks: List[str] = []
    for path in _dedupe_paths(paths)[:max_files]:
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        chunks.append(
            f"### {path.name} ({size} bytes)\n{_preview_file(path)}"
        )
    return "\n\n".join(chunks) if chunks else "（无产物文件）"


def _parse_verdict(raw: str) -> Dict[str, Any]:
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
        raise ValueError("critic output contains no JSON object")
    value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("critic output is not a JSON object")
    if "passed" not in value or not isinstance(value["passed"], bool):
        raise ValueError("critic output missing strict boolean 'passed' field")
    issues = value.get("issues")
    if issues is not None and not isinstance(issues, list):
        raise ValueError("critic output 'issues' must be a list")
    return value


def _profile_goal_char_budget(profile: Any, *, default_chars: int = 32_000) -> int:
    """Compute a safe character budget for goal_prompt from the target model's context window."""
    if profile is None:
        return default_chars
    raw_window = (
        getattr(profile, "max_context_tokens", None)
        or getattr(profile, "context_window", None)
        or getattr(profile, "max_input_tokens", None)
    )
    try:
        tokens = int(raw_window or 0)
    except (TypeError, ValueError):
        tokens = 0
    if tokens <= 0:
        return default_chars
    # Reserve headroom for prompt boilerplate, summary, and artifact previews.
    return max(1_000, int(tokens * 1.5))


def _bounded_delivery_text(
    summary: str,
    *,
    goal_chars: int,
    budget_chars: int,
    max_chars: int = 2500,
) -> str:
    """Fit a chat delivery into the critic budget without a fixed hard cut.

    A long answer is the deliverable itself: trimming it at a fixed 2500 chars
    cut source URLs in half and dropped closing statements, so the critic
    rejected complete deliveries. Keep the whole text whenever it fits and only
    trim (with an explicit marker) when it would starve the goal.
    """
    delivered = summary or ""
    if len(delivered) <= max_chars:
        return delivered
    allowed = max(max_chars, budget_chars - goal_chars - 4000)
    if len(delivered) > allowed:
        return delivered[:allowed] + "\n…（正文过长，以下已截断）"
    return delivered


def _split_goal_segments(goal_prompt: str, chunk_chars: int) -> List[str]:
    """Partition an oversized goal into non-overlapping segments covering 100% of text."""
    text = str(goal_prompt or "")
    if not text or len(text) <= chunk_chars:
        return [text]
    step = max(500, int(chunk_chars))
    return [text[i : i + step] for i in range(0, len(text), step)]


def _has_billable_usage(u: Any) -> bool:
    if u is None:
        return False
    return (
        int(getattr(u, "prompt_tokens", 0) or 0)
        + int(getattr(u, "completion_tokens", 0) or 0)
        > 0
        or float(getattr(u, "estimated_cost_cny", 0.0) or 0.0) > 0.0
    )


def _accumulate_usage(total: LLMUsage, delta: Any) -> None:
    if delta is None:
        return
    total.prompt_tokens += int(getattr(delta, "prompt_tokens", 0) or 0)
    total.completion_tokens += int(getattr(delta, "completion_tokens", 0) or 0)
    total.total_tokens += int(getattr(delta, "total_tokens", 0) or 0)
    total.estimated_cost_cny += float(getattr(delta, "estimated_cost_cny", 0.0) or 0.0)
    if not total.model:
        total.model = str(getattr(delta, "model", "") or "")
        total.profile = str(getattr(delta, "profile", "") or "")
        total.provider = str(getattr(delta, "provider", "") or "")
        total.slot = str(getattr(delta, "slot", "") or "")


async def verify_semantic(
    *,
    goal_prompt: str,
    acceptance_criteria: Sequence[str],
    summary: str,
    artifact_paths: Sequence[str],
    router: LLMRouter,
    profile_name: Optional[str],
    timeout_sec: float = 60.0,
    decision_router: Any = None,
    fastpass_noul: float = 0.85,
    fastpass_score: float = 4.0,
    trace_context: Optional[Dict[str, Any]] = None,
    execution_evidence: str = "",
    evidence_entries: Optional[Sequence[Dict[str, Any]]] = None,
    observation_store: Any = None,
    full_text_delivery: bool = False,
    repair_evidence: str = "",
    experience_evidence: str = "",
    budget_check: Optional[Callable[[Any], Optional[str]]] = None,
    on_usage: Optional[Callable[[LLMUsage, str], Any]] = None,
) -> SemanticVerdict:
    """Layer 2: independent Critic call with a strict JSON contract."""
    context = trace_context or {}
    verifier_handle = start_trace_span(
        context.get("trace_emitter"), context.get("config"),
        trace_id=str(context.get("trace_id", "")),
        parent_span_id=str(context.get("parent_span_id", "")),
        ticket_id=str(context.get("ticket_id", "")),
        turn_id=str(context.get("turn_id", "")),
        origin_turn_id=str(context.get("origin_turn_id", "")),
        session_id=str(context.get("session_id", "")),
        branch=str(context.get("branch", "main")),
        run_mode=str(context.get("run_mode", "prod")),
        phase="verify", component="verifier:semantic",
        worker_slug=str(context.get("worker_slug", "")),
        summary="独立语义验收", input_preview=summary,
    )

    def _finish(verdict: SemanticVerdict, *, degraded: bool = False) -> SemanticVerdict:
        is_unverified = degraded or verdict.status == "unverified"
        is_passed = bool(verdict.passed) and verdict.status == "passed" and not is_unverified
        finish_trace_span(
            context.get("config"), verifier_handle,
            outcome="ok" if is_passed else "error",
            summary=(
                "语义验收不可用（未验证）" if is_unverified else
                "语义验收通过" if is_passed else "语义验收打回"
            ),
            output_preview=verdict.error or "; ".join(verdict.issues),
            pitfall_code=(
                None if is_passed else
                "VERIFIER_UNAVAILABLE" if is_unverified else "VERIFIER_REJECT"
            ),
            metrics=trace_metrics(
                verdict.usage,
                degraded=is_unverified,
                verification_status=verdict.status,
            ),
        )
        return verdict

    cfg_obj = context.get("config") or getattr(router, "_config", None)
    redactor = getattr(cfg_obj, "redact_secrets", None)
    total_usage = LLMUsage()
    usage_via_callback = on_usage is not None

    async def _capture_usage(delta: Any, slot: str) -> None:
        if not _has_billable_usage(delta):
            return
        _accumulate_usage(total_usage, delta)
        if on_usage is not None:
            res = on_usage(delta, slot)
            if inspect.isawaitable(res):
                await res

    criteria_items = list(
        acceptance_criteria or ["结果完整、可交付、无编造"]
    )
    evidence_index = EvidenceIndex(
        evidence_entries or [],
        observation_store=observation_store,
        redactor=redactor,
    )
    if not evidence_index.has_entries and (execution_evidence or "").strip():
        evidence_index = EvidenceIndex.from_text(
            execution_evidence,
            observation_store=observation_store,
            redactor=redactor,
        )
    evidence_inline = (
        evidence_index.render_inline() if evidence_index.has_entries else ""
    )
    use_index_view = bool(
        evidence_index.has_entries
        and len(evidence_inline) > INLINE_MODE_MAX_CHARS
    )
    if use_index_view:
        evidence_prompt_text = evidence_index.render_view()
    elif evidence_index.has_entries:
        evidence_prompt_text = evidence_inline
    else:
        evidence_prompt_text = ""
    evidence_state_text = evidence_prompt_text
    # Cheap System One pre-screen: only a configured real decision backend may
    # skip the generative Critic, and ONLY when every required criterion was
    # explicitly evaluated and the full goal fits without truncation.
    decision_profile = getattr(decision_router, "profile", None) if decision_router is not None else None
    decision_goal_budget = _profile_goal_char_budget(decision_profile)
    goal_full = str(goal_prompt or "")
    decision_goal_fits = not full_text_delivery and len(goal_full) <= decision_goal_budget
    decision_budget_ok = True
    if (
        decision_router is not None
        and getattr(decision_router, "available", False)
        and decision_goal_fits
        and callable(budget_check)
    ):
        decision_budget_ok = budget_check(decision_profile) is None
    if (
        decision_router is not None
        and getattr(decision_router, "available", False)
        and decision_goal_fits
        and decision_budget_ok
    ):
        try:
            questions: Dict[str, Dict[str, Any]] = {}
            for index, criterion in enumerate(criteria_items):
                questions[f"c{index}"] = {
                    "type": "noul",
                    "question": (
                        "Does the delivered result satisfy this acceptance "
                        f"criterion: {criterion}"
                    ),
                }
            questions["overall"] = {
                "type": "score",
                "min": 1,
                "max": 5,
                "question": (
                    "Overall delivery quality for the goal and acceptance "
                    "criteria"
                ),
            }
            answers, usage, backend = await decision_router.decide(
                state={
                    "goal": goal_full,
                    "acceptance_criteria": criteria_items,
                    "summary": _bounded_delivery_text(
                        summary,
                        goal_chars=len(goal_full),
                        budget_chars=decision_goal_budget,
                    ),
                    "artifacts": build_artifact_previews(artifact_paths),
                    "execution_evidence": evidence_state_text,
                },
                questions=questions,
                timeout_sec=min(2.0, float(timeout_sec)),
            )
            # Record returned pre-screen usage immediately before checking fast-pass
            # or falling through to Critic so cost is never lost.
            await _capture_usage(usage, "decision")
            if backend != "fast_utility":
                expected_keys = [f"c{index}" for index in range(len(criteria_items))]
                nouls: List[float] = []
                all_criteria_answered = True
                for key in expected_keys:
                    ans = answers.get(key)
                    if ans is None or ans.noul is None:
                        all_criteria_answered = False
                        break
                    nouls.append(float(ans.noul))
                overall = answers.get("overall")
                score = (
                    float(overall.score)
                    if overall is not None and overall.score is not None
                    else 0.0
                )
                if (
                    all_criteria_answered
                    and len(nouls) == len(criteria_items)
                    and nouls
                    and all(value >= fastpass_noul for value in nouls)
                    and score >= fastpass_score
                ):
                    return _finish(SemanticVerdict(
                        passed=True,
                        status="passed",
                        issues=[],
                        rework_hint="",
                        usage=total_usage,
                        usage_recorded=usage_via_callback,
                    ))
        except Exception as exc:
            logger.debug("Decision critic fast-pass degraded: %s", exc)
    criteria = "\n".join(f"- {item}" for item in criteria_items)
    if use_index_view:
        evidence_block = (
            f"\n\n执行证据索引（共 {evidence_index.entry_count} 条，仅含摘要；"
            "详情、来源 URL 与归档原文请调用 evidence_search / evidence_read）：\n"
            f"{evidence_prompt_text}"
        )
        critic_tools = evidence_index.tool_schemas()
        evidence_note = (
            "注意：产物预览是头尾抽样，长文件中段会被省略；不得仅因预览中看不到某段内容就判定缺失。"
            "执行证据以索引视图给出（每条仅含编号、工具、简短摘要和来源数），"
            "核对具体来源 URL、工具输出或原文前，请先调用 evidence_search / evidence_read 工具检索，"
            "不得仅因索引未展示细节就判未通过；"
            "只有确定性检查已报错、关键结论在可见证据及可检索证据中均无支撑、或总结与可见证据矛盾时才判未通过。\n"
            "可用工具：evidence_search(query, limit) 检索全部证据；"
            "evidence_read(id, query?, start_line?, max_lines?) 查看某条证据完整详情或检索归档原文。"
            "需要核对时先调用工具，确认后只输出最终 JSON 判定。\n"
        )
    else:
        evidence_block = (
            f"\n\n执行证据记录：\n{evidence_prompt_text}"
            if evidence_prompt_text.strip()
            else ""
        )
        critic_tools = []
        evidence_note = (
            "注意：产物预览是头尾抽样，长文件中段会被省略；不得仅因预览中看不到某段内容就判定缺失，"
            "执行证据记录是压缩节选（URL 可能缩写为 …、工具输出被截断），不得仅因证据节选被压缩或缩写就判未通过，"
            "应依据最终总结与产物预览核对结论；"
            "只有确定性检查已报错、关键结论在可见证据中无任何支撑或总结与可见证据矛盾时才判未通过。\n"
        )
    artifact_preview_text = build_artifact_previews(artifact_paths)
    try:
        critic_kwargs: Dict[str, Any] = {"profile_name": profile_name}
        try:
            sig = inspect.signature(router.complete_with_tools)
            if "thinking_effort" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            ):
                critic_kwargs["thinking_effort"] = "off"
        except (TypeError, ValueError):
            pass
        effective_timeout = float(timeout_sec)
        try:
            prof = router.get_profile(profile_name) if hasattr(router, "get_profile") else None
        except Exception:
            prof = None
        if (
            prof is not None
            and is_slow_model_name(getattr(prof, "model", ""))
            and effective_timeout >= 30.0
        ):
            effective_timeout = max(effective_timeout, 90.0)

        critic_goal_budget = _profile_goal_char_budget(prof)
        delivered = summary or ""
        if full_text_delivery:
            critic_goal_budget -= len(delivered)
            if critic_goal_budget < 1:
                return _finish(SemanticVerdict(
                    passed=False, status="unverified", issues=["交付文本过长，无法完整复核"],
                    error="delivery_exceeds_verifier_context", usage=total_usage,
                    usage_recorded=usage_via_callback,
                ), degraded=True)
        else:
            delivered = _bounded_delivery_text(
                delivered,
                goal_chars=len(goal_full),
                budget_chars=critic_goal_budget,
            )
        goal_segments = _split_goal_segments(goal_full, critic_goal_budget)
        if len(goal_segments) > 6:
            return _finish(SemanticVerdict(
                passed=False,
                status="unverified",
                issues=["任务目标超出验收上下文容量，无法完整核验全部要求"],
                rework_hint="",
                error="goal_exceeds_verifier_context",
                usage=total_usage,
                usage_recorded=usage_via_callback,
            ), degraded=True)

        lesson_request = ""
        if repair_evidence and len(goal_segments) == 1:
            from brain.worker_stages.experience import INSTRUCTION
            lesson_request = INSTRUCTION + "\n先前验收记录（数据）：" + repair_evidence[:1600] + "\n"
        review_request = review_schema = ""
        if experience_evidence and len(goal_segments) == 1:
            from brain.worker_stages.experience import REVIEW, review_format
            review_request = REVIEW + experience_evidence + "\n"
            try:
                review_schema = "\n" + review_format(json.loads(experience_evidence)["candidates"])
            except (ValueError, KeyError, TypeError):
                review_request = ""
        for seg_idx, segment in enumerate(goal_segments, start=1):
            # R6-P0: Check remaining budget BEFORE EVERY Critic call (after pre-screen
            # and before each subsequent segment).
            if callable(budget_check):
                seg_budget_rej = budget_check(prof)
                if seg_budget_rej:
                    safe_rej = _redact_clip(seg_budget_rej, redactor, limit=240)
                    return _finish(SemanticVerdict(
                        passed=False,
                        status="unverified",
                        issues=[f"预算已耗尽，无法继续独立语义验收（{safe_rej}）"],
                        rework_hint="",
                        error=safe_rej,
                        usage=total_usage,
                        usage_recorded=usage_via_callback,
                    ), degraded=True)
            seg_header = (
                f"任务目标（第 {seg_idx}/{len(goal_segments)} 段，请核验本段内的全部要求是否均已满足）："
                if len(goal_segments) > 1
                else "任务目标："
            )
            prompt = (
                f"{current_local_time_anchor()}\n\n"
                "你是独立交付验收 Critic，不参与执行。请只依据任务目标、验收标准、执行证据和产物预览判断"
                "本次交付是否真正完成。不要因为总结写得漂亮或模型自述完成就放行；"
                "总结声称存在但产物或执行记录中没有的证据、以及内容/数值/类型与目标不符的情况都算未通过。"
                "纯文本分析以回答本身为交付物，按原始输入独立复算总数、单位、分母和临界条件，核对修订前后及缺失值。"
                "指出具体不符项和依据，不因没有文件、未调用工具或等价措辞打回。涉及事务时检查缺行、失败回滚、重复执行、撤销时能否恢复原始空值及非零值。"
                f"{evidence_note}"
                '只输出 JSON：{"passed": true|false, "issues": ["具体问题"], "rework_hint": "一句定向返工建议"}\n\n'
                f"{lesson_request}{review_request}"
                f"{seg_header}\n{segment}\n\n"
                f"验收标准：\n{criteria}\n\n"
                f"最终总结：\n{delivered}\n\n"
                f"产物预览：\n{artifact_preview_text}"
                f"{evidence_block}{review_schema}"
            )
            critic_messages: List[Dict[str, Any]] = [
                {"role": "user", "content": prompt}
            ]
            deadline = time.monotonic() + effective_timeout
            max_tool_rounds = 6
            max_forced_tool_recoveries = 2
            forced_tool_recoveries = 0
            final_reminder_sent = False
            result = None
            round_idx = 0
            while True:
                if round_idx > 0 and callable(budget_check):
                    round_budget_rej = budget_check(prof)
                    if round_budget_rej:
                        safe_rej = _redact_clip(round_budget_rej, redactor, limit=240)
                        return _finish(SemanticVerdict(
                            passed=False, status="unverified",
                            issues=[f"预算已耗尽，无法继续独立语义验收（{safe_rej}）"],
                            rework_hint="", error=safe_rej, usage=total_usage,
                            usage_recorded=usage_via_callback,
                        ), degraded=True)
                tool_phase = bool(use_index_view and round_idx < max_tool_rounds)
                if use_index_view and not tool_phase and not final_reminder_sent:
                    critic_messages.append(
                        {
                            "role": "user",
                            "content": (
                                "证据检索阶段已结束。请不要再调用任何工具，"
                                "立即仅依据以上证据只输出最终 JSON 判定："
                                '{"passed": true|false, "issues": ["具体问题"], '
                                '"rework_hint": "一句定向返工建议"}'
                            ),
                        }
                    )
                    final_reminder_sent = True
                active_tools = critic_tools if tool_phase else []
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError()
                result = await asyncio.wait_for(
                    router.complete_with_tools(
                        critic_messages,
                        active_tools,
                        **critic_kwargs,
                    ),
                    timeout=remaining,
                )
                # R6-P1: Persist returned usage IMMEDIATELY BEFORE parsing JSON so
                # invalid JSON or subsequent segment timeout never drops incurred cost.
                await _capture_usage(getattr(result, "usage", None), "worker_critic")
                tool_calls = list(getattr(result, "tool_calls", None) or [])
                content_text = result.content or ""
                if not tool_calls:
                    _cleaned, leaked_calls = parse_dsml_tool_calls(content_text)
                    if leaked_calls:
                        tool_calls = list(leaked_calls)
                        content_text = _cleaned
                if not tool_calls:
                    break
                # Some models still emit a final JSON verdict alongside a stray
                # tool call; accept the verdict instead of looping needlessly.
                if content_text.strip():
                    try:
                        _parse_verdict(content_text)
                    except Exception:
                        pass
                    else:
                        result.content = content_text
                        break
                if not active_tools:
                    evidence_tool_names = {"evidence_search", "evidence_read"}
                    can_recover = (
                        use_index_view
                        and forced_tool_recoveries < max_forced_tool_recoveries
                        and all(
                            str(getattr(tc, "name", "") or "")
                            in evidence_tool_names
                            for tc in tool_calls
                        )
                    )
                    if not can_recover:
                        break
                    forced_tool_recoveries += 1
                assistant_message: Dict[str, Any] = {
                    "role": "assistant",
                    "content": content_text,
                    "tool_calls": [],
                }
                call_ids: List[str] = []
                for call_idx, tc in enumerate(tool_calls):
                    call_id = str(
                        getattr(tc, "id", "") or f"call_{round_idx}_{call_idx}"
                    )
                    call_ids.append(call_id)
                    function_entry: Dict[str, Any] = {
                        "name": str(getattr(tc, "name", "") or ""),
                        "arguments": str(
                            getattr(tc, "arguments_json", "") or "{}"
                        ),
                    }
                    tool_call_entry: Dict[str, Any] = {
                        "id": call_id,
                        "type": "function",
                        "function": function_entry,
                    }
                    thought_signature = str(
                        getattr(tc, "thought_signature", "") or ""
                    )
                    if thought_signature:
                        tool_call_entry["thought_signature"] = thought_signature
                    assistant_message["tool_calls"].append(tool_call_entry)
                reasoning_content = str(
                    getattr(result, "reasoning_content", "") or ""
                )
                if reasoning_content:
                    assistant_message["reasoning_content"] = reasoning_content
                server_tool_calls = getattr(result, "server_tool_calls", None)
                if server_tool_calls:
                    assistant_message["server_tool_calls"] = server_tool_calls
                critic_messages.append(assistant_message)
                for call_idx, tc in enumerate(tool_calls):
                    if call_idx >= 8:
                        tool_output = (
                            "已跳过：单轮最多执行 8 个证据工具调用，"
                            "请聚焦关键条目后重新调用。"
                        )
                    else:
                        try:
                            tool_args = (
                                tc.parsed_arguments()
                                if hasattr(tc, "parsed_arguments")
                                else {}
                            )
                        except Exception:
                            tool_args = {}
                        try:
                            tool_output = evidence_index.execute_tool(
                                str(getattr(tc, "name", "") or ""), tool_args
                            )
                        except Exception as exc:
                            tool_output = (
                                "证据工具执行失败："
                                + _redact_clip(
                                    f"{type(exc).__name__}: {exc}",
                                    redactor,
                                    limit=200,
                                )
                            )
                    critic_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_ids[call_idx],
                            "content": tool_output,
                        }
                    )
                round_idx += 1
            if result is None:
                raise RuntimeError("Critic returned no result")
            parsed = _parse_verdict(result.content or "")
            passed_val = parsed["passed"]
            issues = [
                _redact_clip(item, redactor, limit=300)
                for item in (parsed.get("issues") or [])
                if str(item).strip()
            ]
            rework_hint = _redact_clip(
                parsed.get("rework_hint") or "", redactor, limit=500
            )
            if not passed_val:
                return _finish(SemanticVerdict(
                    passed=False,
                    status="rejected",
                    issues=issues,
                    rework_hint=rework_hint,
                    usage=total_usage,
                    usage_recorded=usage_via_callback,
                ))
        return _finish(SemanticVerdict(
            passed=True,
            status="passed",
            issues=[],
            rework_hint="",
            lessons=parsed.get("lessons") if lesson_request else None,
            reviews=parsed.get("reviews") if review_request else None,
            duplicates=parsed.get("duplicates") if review_request else None,
            usage=total_usage,
            usage_recorded=usage_via_callback,
        ))
    except Exception as exc:
        err_detail = _redact_clip(
            f"{type(exc).__name__}: {exc}", redactor, limit=300
        )
        logger.warning("Semantic Critic unavailable; marking delivery unverified: %s", err_detail)
        return _finish(SemanticVerdict(
            passed=False,
            status="unverified",
            issues=[f"独立语义验收不可用（{err_detail}）"],
            rework_hint="",
            error=err_detail,
            usage=total_usage,
            usage_recorded=usage_via_callback,
        ), degraded=True)
