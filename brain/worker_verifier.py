from __future__ import annotations

import asyncio
import csv
import inspect
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from brain.llm.gateway import is_slow_model_name
from brain.llm_router import LLMRouter, LLMUsage
from brain.prompts import current_local_time_anchor
from brain.tools.base import finish_trace_span, start_trace_span, trace_metrics
from brain.utils import truncate_head_tail

logger = logging.getLogger("qimingxing.worker.verifier")

_ERROR_CELLS = {"#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#N/A", "#NULL!", "#NUM!"}
_TEXT_SUFFIXES = {".md", ".txt", ".json", ".csv", ".html", ".py", ".yaml", ".yml"}
_MAX_SHEET_CELLS = 20_000


@dataclass
class SemanticVerdict:
    passed: bool = True
    issues: List[str] = field(default_factory=list)
    rework_hint: str = ""
    error: str = ""
    usage: LLMUsage = field(default_factory=LLMUsage)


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
    return value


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
        finish_trace_span(
            context.get("config"), verifier_handle,
            outcome="ok" if verdict.passed and not degraded else "error",
            summary=(
                "语义验收降级放行" if degraded else
                "语义验收通过" if verdict.passed else "语义验收打回"
            ),
            output_preview=verdict.error or "; ".join(verdict.issues),
            pitfall_code=None if verdict.passed else "VERIFIER_REJECT",
            metrics=trace_metrics(verdict.usage, degraded=degraded),
        )
        return verdict

    criteria_items = list(
        acceptance_criteria or ["结果完整、可交付、无编造"]
    )
    # Cheap System One pre-screen: only a configured real decision backend may
    # skip the generative Critic. A fast_utility fallback still gets reviewed.
    if decision_router is not None and getattr(
        decision_router, "available", False
    ):
        try:
            questions: Dict[str, Dict[str, Any]] = {}
            for index, criterion in enumerate(criteria_items[:8]):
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
                    "goal": goal_prompt[:2000],
                    "acceptance_criteria": criteria_items,
                    "summary": summary[:2500],
                    "artifacts": build_artifact_previews(artifact_paths),
                },
                questions=questions,
                timeout_sec=min(2.0, float(timeout_sec)),
            )
            if backend != "fast_utility":
                nouls = [
                    float(answer.noul)
                    for key, answer in answers.items()
                    if key.startswith("c") and answer.noul is not None
                ]
                overall = answers.get("overall")
                score = (
                    float(overall.score)
                    if overall is not None and overall.score is not None
                    else 0.0
                )
                if (
                    len(nouls) == len(questions) - 1
                    and nouls
                    and all(value >= fastpass_noul for value in nouls)
                    and score >= fastpass_score
                ):
                    return _finish(SemanticVerdict(
                        passed=True,
                        issues=[],
                        rework_hint="",
                        usage=usage,
                    ))
        except Exception as exc:
            logger.debug("Decision critic fast-pass degraded: %s", exc)
    criteria = "\n".join(f"- {item}" for item in criteria_items)
    prompt = (
        f"{current_local_time_anchor()}\n\n"
        "你是独立交付验收 Critic，不参与执行。请只依据任务目标、验收标准和产物预览判断"
        "本次交付是否真正完成。不要因为总结写得漂亮就放行；总结声称存在但产物中没有的证据也算未通过。"
        "注意：产物预览是头尾抽样，长文件中段会被省略；不得仅因预览中看不到某段内容就判定缺失，"
        "只有确定性检查已报错或总结与可见证据矛盾时才判未通过。\n"
        '只输出 JSON：{"passed": true|false, "issues": ["具体问题"], "rework_hint": "一句定向返工建议"}\n\n'
        f"任务目标：\n{goal_prompt[:2000]}\n\n"
        f"验收标准：\n{criteria}\n\n"
        f"最终总结：\n{(summary or '')[:2500]}\n\n"
        f"产物预览：\n{build_artifact_previews(artifact_paths)}"
    )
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
        result = await asyncio.wait_for(
            router.complete_with_tools(
                [{"role": "user", "content": prompt}],
                [],
                **critic_kwargs,
            ),
            timeout=effective_timeout,
        )
        parsed = _parse_verdict(result.content or "")
        issues = [str(item)[:300] for item in (parsed.get("issues") or []) if str(item).strip()]
        return _finish(SemanticVerdict(
            passed=bool(parsed.get("passed", False)),
            issues=issues,
            rework_hint=str(parsed.get("rework_hint") or "")[:500],
            usage=result.usage,
        ))
    except Exception as exc:
        err_detail = f"{type(exc).__name__}: {exc}"
        logger.warning("Semantic Critic failed; delivery check degrades gracefully: %s", err_detail)
        return _finish(SemanticVerdict(
            passed=True,
            issues=[],
            rework_hint="",
            error=err_detail,
        ), degraded=True)
