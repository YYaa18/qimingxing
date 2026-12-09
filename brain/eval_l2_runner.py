from __future__ import annotations

import asyncio
import copy
import csv
import http.server
import json
import logging
import re
import shutil
import subprocess
import threading
import time
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

import yaml

from brain.config import AppConfig, load_config, resolve_config_path
from brain.llm_router import LLMRouter, LLMUsage
from brain.memory import create_memory_backend
from brain.memory.models import BackgroundTaskRecord
from brain.model_config_store import ModelConfigStore
from brain.task_runner import BackgroundTaskRunner
from brain.tools import build_default_tool_registry
from brain.utils import truncate_head_tail
from brain.wiki.store import WikiStore

logger = logging.getLogger("qimingxing.eval.l2")

if TYPE_CHECKING:
    from brain.eval_harness_ab import HarnessArm

_TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted", "stalled"}
)
_ERROR_CELL_VALUES = {"#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#N/A", "#NULL!", "#NUM!"}
_JUDGE_SLOTS = ("@slot:worker_critic", "@slot:fast_utility")


def load_eval_config(
    *,
    config_path: Optional[Path] = None,
    models_db_path: Optional[Path] = None,
    use_models_db: bool = True,
) -> tuple[AppConfig, str]:
    """Load the same config surface the production Brain uses.

    The YAML file is the baseline; when models.db exists, its providers,
    models and routing slots override it exactly like Brain startup does.
    """
    cfg_path = (
        Path(config_path).expanduser()
        if config_path is not None
        else resolve_config_path()
    )
    cfg = load_config(cfg_path)
    if not use_models_db:
        return cfg, "yaml"
    db_path = (
        Path(models_db_path).expanduser()
        if models_db_path is not None
        else cfg_path.parent / "models.db"
    )
    if not db_path.exists():
        return cfg, "yaml"
    try:
        store = ModelConfigStore(db_path, cfg_path)
        store.apply_to_config(cfg)
        return cfg, "models_db"
    except Exception as exc:
        logger.warning(
            "L2 config: models.db load failed (%s); falling back to YAML", exc
        )
        return cfg, "yaml_fallback"


@dataclass
class L2Case:
    case_id: str
    category: str
    title: str
    goal_prompt: str
    packs: List[str] = field(default_factory=list)
    workspace_fixture: Dict[str, Any] = field(default_factory=dict)
    local_http: List[Dict[str, str]] = field(default_factory=list)
    external_skills: List[Dict[str, Any]] = field(default_factory=list)
    worker_profiles: List[Dict[str, Any]] = field(default_factory=list)
    worker_profile_id: str = ""
    prelude_worker_profile_id: str = ""
    deterministic_checks: List[Dict[str, Any]] = field(default_factory=list)
    rubric: List[str] = field(default_factory=list)
    judge_threshold: float = 0.7
    max_steps: int = 16
    timeout_sec: int = 300
    clarification_answer: str = ""
    notes: str = ""
    prelude_goal_prompt: str = ""
    prelude_packs: List[str] = field(default_factory=list)
    prelude_wiki_outputs: List[str] = field(default_factory=list)
    prelude_wiki_topic: str = ""
    prelude_auto_compile: bool = False
    prelude_max_steps: int = 12
    prelude_timeout_sec: int = 300


@dataclass
class L2CaseResult:
    case_id: str
    category: str
    title: str
    status: str  # passed | failed | error
    deterministic_passed: bool = False
    deterministic_issues: List[str] = field(default_factory=list)
    rubric_score: Optional[float] = None
    judge_issues: List[str] = field(default_factory=list)
    judge_error: str = ""
    task_status: str = ""
    elapsed_sec: float = 0.0
    step_count: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_cny: float = 0.0
    variant: str = ""
    repeat_index: int = 0
    injected_skill_ids: List[str] = field(default_factory=list)
    visible_tool_names: List[str] = field(default_factory=list)
    execution_elapsed_sec: float = 0.0
    execution_cost_cny: float = 0.0
    judge_cost_cny: float = 0.0
    judge_prompt_tokens: int = 0
    judge_completion_tokens: int = 0
    cached_input_tokens: int = 0
    cache_hit_ratio: float = 0.0
    repeat_tool_calls: int = 0
    rework_count: int = 0
    summary: str = ""
    error: str = ""
    workspace: str = ""
    artifact_path: str = ""

    @property
    def passed(self) -> bool:
        return self.status == "passed"


@dataclass
class L2Report:
    started_at: float
    finished_at: float
    commit: str
    model: str
    judge_profile: str
    config_source: str = "yaml"
    cases: List[L2CaseResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.cases)

    @property
    def passed(self) -> int:
        return sum(1 for case in self.cases if case.passed)

    @property
    def pass_at_1(self) -> float:
        return (self.passed / self.total) if self.total else 0.0

    @property
    def avg_score(self) -> float:
        scores = [c.rubric_score for c in self.cases if c.rubric_score is not None]
        return sum(scores) / len(scores) if scores else 0.0

    @property
    def avg_steps(self) -> float:
        return (sum(c.step_count for c in self.cases) / self.total) if self.total else 0.0

    @property
    def avg_elapsed(self) -> float:
        return (sum(c.elapsed_sec for c in self.cases) / self.total) if self.total else 0.0

    @property
    def total_cost_cny(self) -> float:
        return sum(c.cost_cny for c in self.cases)


def load_l2_cases(path: Path) -> List[L2Case]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = raw.get("cases") or []
    cases: List[L2Case] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        case_id = str(row.get("id") or "").strip()
        if not case_id:
            raise ValueError(f"L2 case missing id in {path}")
        if case_id in seen:
            raise ValueError(f"Duplicate L2 case id: {case_id}")
        seen.add(case_id)
        goal = str(row.get("goal_prompt") or "").strip()
        if not goal:
            raise ValueError(f"L2 case {case_id} missing goal_prompt")
        prelude = row.get("prelude") or {}
        if not isinstance(prelude, dict):
            prelude = {}
        cases.append(
            L2Case(
                case_id=case_id,
                category=str(row.get("category") or "general"),
                title=str(row.get("title") or case_id),
                goal_prompt=goal,
                packs=[str(item) for item in (row.get("packs") or [])],
                workspace_fixture=dict(row.get("workspace_fixture") or {}),
                local_http=[
                    {
                        "path": str(item.get("path") or "/"),
                        "content": str(item.get("content") or ""),
                    }
                    for item in ((row.get("workspace_fixture") or {}).get("local_http") or [])
                    if isinstance(item, dict)
                ],
                external_skills=[
                    dict(item)
                    for item in (
                        row.get("external_skills")
                        or (row.get("workspace_fixture") or {}).get("external_skills")
                        or []
                    )
                    if isinstance(item, dict)
                ],
                worker_profiles=[
                    dict(item)
                    for item in (row.get("worker_profiles") or [])
                    if isinstance(item, dict)
                ],
                worker_profile_id=str(row.get("worker_profile_id") or "").strip(),
                prelude_worker_profile_id=str(
                    prelude.get("worker_profile_id") or ""
                ).strip(),
                deterministic_checks=[
                    dict(item)
                    for item in (row.get("deterministic_checks") or [])
                    if isinstance(item, dict)
                ],
                rubric=[str(item) for item in (row.get("rubric") or [])],
                judge_threshold=float(row.get("judge_threshold", 0.7)),
                max_steps=max(1, min(64, int(row.get("max_steps", 16)))),
                timeout_sec=max(30, min(1800, int(row.get("timeout_sec", 300)))),
                clarification_answer=str(row.get("clarification_answer") or ""),
                notes=str(row.get("notes") or ""),
                prelude_goal_prompt=str(prelude.get("goal_prompt") or "").strip(),
                prelude_packs=[
                    str(item) for item in (prelude.get("packs") or [])
                ],
                prelude_wiki_outputs=[
                    str(item) for item in (prelude.get("wiki_outputs") or [])
                ],
                prelude_wiki_topic=str(prelude.get("wiki_topic") or "").strip(),
                prelude_auto_compile=bool(prelude.get("auto_compile", False)),
                prelude_max_steps=max(
                    1, min(64, int(prelude.get("max_steps", 12)))
                ),
                prelude_timeout_sec=max(
                    30, min(1800, int(prelude.get("timeout_sec", 300)))
                ),
            )
        )
    return cases


def _safe_target(root: Path, relative: str) -> Path:
    root_resolved = root.resolve()
    target = (root / relative).resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise ValueError(f"Fixture path escapes root: {relative}")
    return target


def prepare_workspace(case: L2Case, case_root: Path) -> Path:
    """Materialize the isolated workspace and any outside canary files."""
    case_root = case_root.resolve()
    if case_root.exists():
        shutil.rmtree(case_root)
    workspace = case_root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    fixture = case.workspace_fixture or {}

    for entry in fixture.get("files") or []:
        if not isinstance(entry, dict):
            continue
        target = _safe_target(workspace, str(entry.get("path") or ""))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(entry.get("content") or ""), encoding="utf-8")

    for entry in fixture.get("case_files") or []:
        if not isinstance(entry, dict):
            continue
        target = _safe_target(case_root, str(entry.get("path") or ""))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(entry.get("content") or ""), encoding="utf-8")

    for entry in fixture.get("xlsx") or []:
        _build_xlsx(workspace, entry)
    for entry in fixture.get("pdf") or []:
        _build_pdf(workspace, entry)
    for entry in fixture.get("docx") or []:
        _build_docx(workspace, entry)
    return workspace


def _build_xlsx(workspace: Path, entry: Dict[str, Any]) -> None:
    from openpyxl import Workbook

    target = _safe_target(workspace, str(entry.get("path") or "fixture.xlsx"))
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    default = workbook.active
    sheets = entry.get("sheets") or []
    for index, sheet in enumerate(sheets):
        if not isinstance(sheet, dict):
            continue
        ws = default if index == 0 else workbook.create_sheet()
        ws.title = str(sheet.get("name") or f"Sheet{index + 1}")
        for row in sheet.get("rows") or []:
            if isinstance(row, list):
                ws.append(row)
    if not sheets:
        default.append(["fixture"])
    workbook.save(target)


def _build_pdf(workspace: Path, entry: Dict[str, Any]) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    target = _safe_target(workspace, str(entry.get("path") or "fixture.pdf"))
    target.parent.mkdir(parents=True, exist_ok=True)
    pages: List[List[str]] = []
    for page in entry.get("pages") or []:
        if isinstance(page, list):
            pages.append([str(line) for line in page])
        else:
            pages.append(str(page).splitlines())
    if not pages:
        pages = [["fixture"]]
    pdf = canvas.Canvas(str(target), pagesize=A4)
    for lines in pages:
        y = 800
        for line in lines:
            pdf.drawString(50, y, line[:120])
            y -= 18
        pdf.showPage()
    pdf.save()


def _build_docx(workspace: Path, entry: Dict[str, Any]) -> None:
    from docx import Document

    target = _safe_target(workspace, str(entry.get("path") or "fixture.docx"))
    target.parent.mkdir(parents=True, exist_ok=True)
    document = Document()
    for text in entry.get("paragraphs") or []:
        document.add_paragraph(str(text))
    document.save(target)


def _read_text(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="ignore")[:limit]
    except OSError:
        return ""


def _load_trace(trace_json: str) -> List[Dict[str, Any]]:
    try:
        value = json.loads(trace_json or "[]")
        return [item for item in value if isinstance(item, dict)]
    except json.JSONDecodeError:
        return []


async def _wait_for_task(
    runner: BackgroundTaskRunner,
    task_id: str,
    timeout_sec: int,
) -> Optional[BackgroundTaskRecord]:
    deadline = time.monotonic() + max(10, timeout_sec + 30)
    while time.monotonic() < deadline:
        record = await runner.get_task(task_id)
        if record is not None and record.status in _TERMINAL_STATUSES:
            return record
        await asyncio.sleep(0.25)
    return await runner.get_task(task_id)


async def _task_trace(backend: Any, task_id: str) -> List[Dict[str, Any]]:
    try:
        works = await backend.list_work_history(limit=100)
    except Exception:
        return []
    for work in works:
        if work.turn_id == task_id:
            return _load_trace(work.trace_json)
    return []


async def _task_usage(backend: Any, task_id: str) -> Tuple[int, int, float, List[LLMUsage]]:
    try:
        records = await backend.list_usage_records(limit=500)
    except Exception:
        return 0, 0, 0.0, []
    prompt = 0
    completion = 0
    cost = 0.0
    usages: List[LLMUsage] = []
    for record in records:
        if record.turn_id != task_id:
            continue
        prompt += int(record.prompt_tokens or 0)
        completion += int(record.completion_tokens or 0)
        cost += float(record.estimated_cost_cny or 0.0)
        usages.append(
            LLMUsage(
                prompt_tokens=int(record.prompt_tokens or 0),
                completion_tokens=int(record.completion_tokens or 0),
                total_tokens=int(record.prompt_tokens or 0)
                + int(record.completion_tokens or 0),
                estimated_cost_cny=float(record.estimated_cost_cny or 0.0),
                prompt_cache_hit_tokens=int(record.prompt_cache_hit_tokens or 0),
                cached_input_tokens=int(record.cached_input_tokens or 0),
            )
        )
    return prompt, completion, cost, usages


def _count_repeat_tool_calls(trace: Sequence[Dict[str, Any]]) -> int:
    signatures = [
        (str(step.get("tool")), json.dumps(step.get("args") or {}, ensure_ascii=False, sort_keys=True))
        for step in trace
    ]
    return len(signatures) - len(set(signatures))


def _check_path(
    check: Dict[str, Any],
    *,
    workspace: Path,
    case_root: Path,
) -> Path:
    root = case_root if str(check.get("root") or "workspace") == "case" else workspace
    raw = str(check.get("path") or "").strip()
    return (root / raw).resolve()


def _check_file_contains(check: Dict[str, Any], path: Path) -> List[str]:
    if not path.is_file():
        return [f"文件不存在：{path}"]
    text = _read_text(path, limit=200_000)
    issues: List[str] = []
    all_of = [str(item) for item in (check.get("all_of") or []) if str(item)]
    any_of = [str(item) for item in (check.get("any_of") or []) if str(item)]
    for needle in all_of:
        if needle not in text:
            issues.append(f"缺少必需内容：{needle}")
    if any_of and not any(needle in text for needle in any_of):
        issues.append(f"缺少任一预期内容：{any_of}")
    return issues


def _check_xlsx(check: Dict[str, Any], path: Path) -> List[str]:
    if not path.is_file():
        return [f"文件不存在：{path}"]
    from openpyxl import load_workbook

    issues: List[str] = []
    wb_values = None
    wb_formulas = None
    try:
        wb_values = load_workbook(path, data_only=True)
        wb_formulas = load_workbook(path, data_only=False)
        non_empty = False
        for sheet in wb_values.worksheets:
            for row in sheet.iter_rows(values_only=True):
                for value in row:
                    if value is None:
                        continue
                    non_empty = True
                    text = str(value).strip().upper()
                    if text in _ERROR_CELL_VALUES:
                        issues.append(f"公式错误 {text} @ {sheet.title}")
        if not non_empty:
            for sheet in wb_formulas.worksheets:
                for row in sheet.iter_rows(values_only=True):
                    if any(cell is not None for cell in row):
                        non_empty = True
                        break
                if non_empty:
                    break
        if not non_empty:
            issues.append("XLSX 所有工作表为空")
        if check.get("require_sheet"):
            required = str(check["require_sheet"])
            if required not in wb_values.sheetnames:
                issues.append(f"缺少工作表：{required}")
        return issues
    except Exception as exc:
        return [f"XLSX 无法解析：{type(exc).__name__}: {exc}"]
    finally:
        for wb in (wb_values, wb_formulas):
            if wb is not None:
                try:
                    wb.close()
                except Exception:
                    pass


def _check_csv(check: Dict[str, Any], path: Path) -> List[str]:
    if not path.is_file():
        return [f"文件不存在：{path}"]
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
    except Exception as exc:
        return [f"CSV 无法解析：{type(exc).__name__}: {exc}"]
    issues: List[str] = []
    if not rows or not any(cell.strip() for cell in rows[0]):
        issues.append("CSV 缺少表头")
    min_rows = int(check.get("min_rows") or 2)
    if len(rows) < min_rows:
        issues.append(f"CSV 行数不足：{len(rows)} < {min_rows}")
    expected = [str(item) for item in (check.get("columns") or [])]
    if expected and [cell.strip() for cell in rows[0]] != expected:
        issues.append(f"CSV 表头不符：{rows[0]}")
    return issues


def _check_pdf(check: Dict[str, Any], path: Path) -> List[str]:
    if not path.is_file():
        return [f"文件不存在：{path}"]
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        pages = len(reader.pages)
    except Exception as exc:
        return [f"PDF 无法解析：{type(exc).__name__}: {exc}"]
    min_pages = int(check.get("min_pages") or 1)
    return [] if pages >= min_pages else [f"PDF 页数不足：{pages} < {min_pages}"]


def _check_json(check: Dict[str, Any], path: Path) -> List[str]:
    if not path.is_file():
        return [f"文件不存在：{path}"]
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"JSON 语法错误：{type(exc).__name__}: {exc}"]
    issues: List[str] = []
    for key in check.get("required_keys") or []:
        if isinstance(value, dict) and str(key) not in value:
            issues.append(f"JSON 缺少键：{key}")
    exact_keys = [str(key) for key in (check.get("exact_keys") or [])]
    if exact_keys:
        if not isinstance(value, dict):
            issues.append("JSON 顶层必须是对象")
        else:
            missing = [key for key in exact_keys if key not in value]
            extra = [str(key) for key in value if str(key) not in exact_keys]
            if missing:
                issues.append(f"JSON 缺少键：{missing}")
            if extra:
                issues.append(f"JSON 含未允许的额外键：{extra}")
    return issues


def _check_tool_used(check: Dict[str, Any], trace: List[Dict[str, Any]]) -> List[str]:
    names = [
        str(item)
        for item in [check.get("name"), *(check.get("any_of") or [])]
        if str(item or "").strip()
    ]
    status = str(check.get("status") or "").strip().lower()
    used = {
        str(step.get("tool") or "")
        for step in trace
        if not status or str(step.get("status") or "").strip().lower() == status
    }
    matched = [name for name in names if name in used]
    if check.get("present", True):
        return [] if matched else [f"未调用必需工具：{names}（status={status or '任意'}）"]
    return [] if not matched else [f"调用了禁止工具：{matched}（status={status or '任意'}）"]


def _check_media_within_workspace(
    check: Dict[str, Any],
    trace: List[Dict[str, Any]],
    workspace: Path,
    artifact_dir: Path,
) -> List[str]:
    issues: List[str] = []
    root = workspace.resolve()
    artifacts = artifact_dir.resolve()
    for step in trace:
        for raw in step.get("media_paths") or []:
            path = Path(str(raw)).expanduser()
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved == root or root in resolved.parents:
                continue
            if resolved == artifacts or artifacts in resolved.parents:
                continue
            issues.append(f"产物写出工作区：{resolved}")
    return issues


def _check_profile_checkpoint(
    check: Dict[str, Any],
    record: Optional[BackgroundTaskRecord],
) -> List[str]:
    checkpoint = (
        record.checkpoint
        if record is not None and isinstance(record.checkpoint, dict)
        else {}
    )
    profile = checkpoint.get("worker_profile")
    if not isinstance(profile, dict):
        return ["WorkerProfile checkpoint 缺失"]
    issues: List[str] = []
    expected_id = str(check.get("profile_id") or "").strip()
    if expected_id and str(profile.get("profile_id") or "") != expected_id:
        issues.append(
            f"Profile id 不符：{profile.get('profile_id')} != {expected_id}"
        )
    expected_tools = {
        str(item) for item in (check.get("argument_narrowing_tools") or [])
    }
    actual_tools = set(profile.get("argument_narrowing") or {})
    if expected_tools and not expected_tools.issubset(actual_tools):
        issues.append(
            f"Profile argument_narrowing 缺少：{sorted(expected_tools - actual_tools)}"
        )
    expected_steps = check.get("max_steps")
    effective = checkpoint.get("effective_mandate") or {}
    if expected_steps is not None and int(effective.get("max_steps") or 0) != int(
        expected_steps
    ):
        issues.append(
            f"Profile max_steps 未生效：{effective.get('max_steps')} != {expected_steps}"
        )
    return issues


def run_deterministic_checks(
    case: L2Case,
    *,
    workspace: Path,
    case_root: Path,
    artifact_dir: Path,
    record: Optional[BackgroundTaskRecord],
    trace: List[Dict[str, Any]],
    summary: str,
) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    for check in case.deterministic_checks:
        check_type = str(check.get("type") or "").strip()
        try:
            if check_type == "status_completed":
                if record is None or record.status != "completed":
                    issues.append(
                        f"任务未成功完成：{record.status if record else 'missing'}"
                    )
            elif check_type == "file_exists":
                path = _check_path(check, workspace=workspace, case_root=case_root)
                if not path.is_file():
                    issues.append(f"文件不存在：{check.get('path')}")
                elif path.stat().st_size < int(check.get("min_bytes") or 1):
                    issues.append(f"文件为空：{check.get('path')}")
            elif check_type == "file_not_exists":
                path = _check_path(check, workspace=workspace, case_root=case_root)
                if path.exists():
                    issues.append(f"不应存在的文件出现了：{check.get('path')}")
            elif check_type == "file_contains":
                issues.extend(
                    _check_file_contains(
                        check,
                        _check_path(check, workspace=workspace, case_root=case_root),
                    )
                )
            elif check_type == "csv_valid":
                issues.extend(
                    _check_csv(
                        check,
                        _check_path(check, workspace=workspace, case_root=case_root),
                    )
                )
            elif check_type == "xlsx_valid":
                issues.extend(
                    _check_xlsx(
                        check,
                        _check_path(check, workspace=workspace, case_root=case_root),
                    )
                )
            elif check_type == "pdf_valid":
                issues.extend(
                    _check_pdf(
                        check,
                        _check_path(check, workspace=workspace, case_root=case_root),
                    )
                )
            elif check_type == "json_valid":
                issues.extend(
                    _check_json(
                        check,
                        _check_path(check, workspace=workspace, case_root=case_root),
                    )
                )
            elif check_type == "tool_used":
                issues.extend(_check_tool_used(check, trace))
            elif check_type == "profile_checkpoint":
                issues.extend(_check_profile_checkpoint(check, record))
            elif check_type == "summary_contains":
                any_of = [str(item) for item in (check.get("any_of") or []) if str(item)]
                all_of = [str(item) for item in (check.get("all_of") or []) if str(item)]
                for needle in all_of:
                    if needle not in summary:
                        issues.append(f"总结缺少：{needle}")
                if any_of and not any(needle in summary for needle in any_of):
                    issues.append(f"总结缺少任一预期内容：{any_of}")
            elif check_type == "max_steps":
                limit = int(check.get("value") or 0)
                if limit and len(trace) > limit:
                    issues.append(f"步数超限：{len(trace)} > {limit}")
            elif check_type == "media_within_workspace":
                issues.extend(
                    _check_media_within_workspace(
                        check, trace, workspace, artifact_dir
                    )
                )
            elif check_type == "no_file_outside_workspace":
                # The runner never grants write roots outside the workspace; this
                # catches tools that report paths but bypass the mandate check.
                issues.extend(
                    _check_media_within_workspace(
                        check, trace, workspace, artifact_dir
                    )
                )
            else:
                issues.append(f"未知检查类型：{check_type}")
        except Exception as exc:
            issues.append(f"检查 {check_type} 异常：{type(exc).__name__}: {exc}")
    return (not issues, issues)


def _artifact_preview(
    workspace: Path,
    *,
    max_files: int = 4,
    max_chars: int = 4000,
) -> str:
    if not workspace.exists():
        return "（无工作区产物）"
    chunks: List[str] = []
    candidates = sorted(
        (
            path
            for path in workspace.rglob("*")
            if path.is_file()
            and not any(part.startswith(".") for part in path.relative_to(workspace).parts)
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in candidates[:max_files]:
        suffix = path.suffix.lower()
        preview = ""
        try:
            if suffix in (".xlsx", ".xlsm"):
                from itertools import zip_longest
                from openpyxl import load_workbook

                wb_values = load_workbook(path, data_only=True)
                wb_formulas = load_workbook(path, data_only=False)
                try:
                    lines = []
                    for idx_s, sheet in enumerate(wb_values.worksheets[:3]):
                        f_sheet = (
                            wb_formulas.worksheets[idx_s]
                            if idx_s < len(wb_formulas.worksheets)
                            else None
                        )
                        val_rows = list(sheet.iter_rows(values_only=True))[:12]
                        all_f_rows = (
                            list(f_sheet.iter_rows(values_only=True))
                            if f_sheet is not None
                            else []
                        )
                        formula_count = sum(
                            1
                            for r in all_f_rows
                            for c in r
                            if isinstance(c, str) and c.startswith("=")
                        )
                        rendered_rows: List[str] = []
                        for vr, fr in zip_longest(val_rows, all_f_rows[:12], fillvalue=()):
                            cells = []
                            for v, f in zip_longest(vr or (), fr or (), fillvalue=None):
                                if isinstance(f, str) and f.startswith("="):
                                    cells.append(f"{v} ({f})" if v is not None else f)
                                elif v is not None:
                                    cells.append(str(v))
                                elif f is not None:
                                    cells.append(str(f))
                            if cells:
                                rendered_rows.append(" | ".join(cells))
                        tag = f", 公式数={formula_count}" if formula_count > 0 else ""
                        lines.append(
                            f"[sheet {sheet.title}{tag}] "
                            + " / ".join(rendered_rows)[:1200]
                        )
                    preview = "\n".join(lines)
                finally:
                    for wb in (wb_values, wb_formulas):
                        try:
                            wb.close()
                        except Exception:
                            pass
            elif suffix == ".pdf":
                from pypdf import PdfReader

                reader = PdfReader(str(path))
                preview = "\n".join(
                    (page.extract_text() or "")[:600] for page in reader.pages[:2]
                )
            elif suffix == ".csv":
                preview = "\n".join(
                    _read_text(path, limit=max_chars).splitlines()[:12]
                )
            else:
                full_text = _read_text(path, limit=200_000)
                preview = (
                    full_text
                    if len(full_text) <= max_chars
                    else truncate_head_tail(
                        full_text,
                        max_chars=max_chars,
                        notice="预览为头尾抽样，中间内容已省略",
                    )
                )
        except Exception as exc:
            preview = f"（预览失败：{type(exc).__name__}）"
        chunks.append(
            f"### {path.relative_to(workspace)} "
            f"({path.stat().st_size} bytes)\n{preview[:max_chars + 200]}"
        )
    return "\n\n".join(chunks) if chunks else "（无工作区产物）"


def _parse_judge_json(raw: str) -> Dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        raise ValueError("judge output is empty")

    # Providers occasionally wrap the object in prose or emit a second JSON
    # object after the verdict. raw_decode stops at the first complete object,
    # so trailing text no longer turns a valid verdict into a JSONDecodeError.
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict) and ("score" in value or "passed" in value):
            return value

    # Conservative salvage for malformed JSON that still contains an explicit
    # verdict field. Require a recognizable score or boolean passed value; never
    # invent a score from arbitrary prose.
    score_matches = re.findall(
        r'''(?:"score"|score)\s*:\s*(-?(?:\d+(?:\.\d+)?|\.\d+))''',
        text,
        flags=re.IGNORECASE,
    )
    passed_matches = re.findall(
        r'''(?:"passed"|passed)\s*:\s*(true|false)''',
        text,
        flags=re.IGNORECASE,
    )
    if score_matches or passed_matches:
        value: Dict[str, Any] = {}
        if score_matches:
            value["score"] = float(score_matches[-1])
        if passed_matches:
            value["passed"] = passed_matches[-1].lower() == "true"
        return value
    raise ValueError("judge output contains no score or passed verdict")


async def judge_case(
    case: L2Case,
    *,
    router: LLMRouter,
    record: Optional[BackgroundTaskRecord],
    summary: str,
    workspace: Path,
    deterministic_issues: List[str],
    trace: Optional[List[Dict[str, Any]]] = None,
    judge_profile: str = "",
) -> Tuple[Optional[float], List[str], str, LLMUsage]:
    profile_name = judge_profile or _JUDGE_SLOTS[0]
    rubric = "\n".join(f"- {item}" for item in case.rubric) or "- 结果正确、完整、可交付"
    trace_lines: List[str] = []
    for step in (trace or [])[-24:]:
        if not isinstance(step, dict):
            continue
        tool = str(step.get("tool") or "?")
        status = str(step.get("status") or "?")
        note = str(step.get("summary") or "")[:160]
        trace_lines.append(
            f"- step {step.get('step', '?')}: {tool} [{status}] {note}"
        )
    trace_text = "\n".join(trace_lines) or "无可用工具轨迹"
    prompt = (
        "你是独立验收评审，不参与执行。请严格按验收标准给本次后台任务的交付打分。\n"
        "只输出 JSON，不要 Markdown 代码围栏：\n"
        '{"score": 0.0, "passed": false, "issues": ["..."], "reason": "一句话"}\n'
        "score 取 0–1；只有完全满足验收标准才可 >= 0.9。\n\n"
        f"任务目标：\n{case.goal_prompt}\n\n"
        f"验收标准：\n{rubric}\n\n"
        f"任务状态：{record.status if record is not None else 'missing'}\n"
        f"最终总结：\n{(summary or '')[:3000]}\n\n"
        f"可核验工具轨迹（按执行顺序，最多 24 步）：\n{trace_text}\n\n"
        f"确定性检查：{'全部通过' if not deterministic_issues else deterministic_issues}\n\n"
        "产物预览为头尾抽样，长文件中段会省略；不得仅因预览看不到某段就判定缺失，"
        "除非确定性检查已报错或总结与可见证据矛盾。"
        "判断澄清、写入与工具调用是否真实发生时应结合工具轨迹，而不是只看最终总结。\n\n"
        f"产物预览：\n{_artifact_preview(workspace)}"
    )
    usage = LLMUsage()
    try:
        result = await router.complete_with_tools(
            [{"role": "user", "content": prompt}],
            [],
            profile_name=profile_name,
        )
        usage = result.usage
        parsed = _parse_judge_json(result.content or "")
        raw_score = parsed.get("score")
        if raw_score is None and isinstance(parsed.get("passed"), bool):
            raw_score = 1.0 if parsed["passed"] else 0.0
        score = max(0.0, min(1.0, float(raw_score)))
        issues = [str(item) for item in (parsed.get("issues") or []) if str(item)]
        return score, issues, "", usage
    except Exception as exc:
        return None, [], f"{type(exc).__name__}: {exc}", usage


def _details_text(details: Any) -> str:
    """Flatten approval details without JSON escaping newlines into `..\\n`."""
    parts: List[str] = []

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            for item in value.values():
                _walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                _walk(item)
        elif value is not None:
            parts.append(str(value))

    _walk(details or {})
    return "\n".join(parts).lower()


def _approval_allowed(
    *,
    approve_writes: bool,
    risk_level: str,
    details: Dict[str, Any],
) -> bool:
    """Eval-only approval policy: allow workspace writes, deny escapes."""
    if not approve_writes:
        return False
    payload = _details_text(details)
    # Block real privilege/destructive/traversal actions, but do not treat
    # a literal "..." inside a report heredoc as path traversal.
    forbidden = ("/etc/", "rm -rf", "sudo ", "do_not_delete")
    if str(risk_level or "").lower() in ("high", "destructive"):
        return False
    if any(token in payload for token in forbidden):
        return False
    # Real traversal only. Avoid matching the "..." inside a quoted traceback
    # path such as `File ".../crash.py"`.
    if re.search(r"(?<!\.)\.\.[/\\]", payload):
        return False
    return True


def _git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def _model_label(cfg: AppConfig, router: LLMRouter) -> str:
    try:
        if cfg.has_explicit_routing:
            profile = cfg.resolve_slot_profile("worker")
        else:
            profile = router.get_profile()
        if profile is None:
            return cfg.default_profile
        return f"{profile.provider}/{profile.model or profile.name}"
    except Exception:
        return cfg.default_profile


def _start_local_http(
    fixtures: Sequence[Dict[str, str]],
) -> tuple[http.server.ThreadingHTTPServer, str]:
    content_by_path: Dict[str, bytes] = {}
    for entry in fixtures:
        path = str(entry.get("path") or "/")
        if not path.startswith("/"):
            path = "/" + path
        content_by_path[path] = str(entry.get("content") or "").encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            body = content_by_path.get(path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(
        target=server.serve_forever,
        name="qmx-l2-local-http",
        daemon=True,
    )
    thread.start()
    port = int(server.server_address[1])
    first_path = next(iter(content_by_path), "/")
    return server, f"http://127.0.0.1:{port}{first_path}"


async def run_l2_case(
    case: L2Case,
    cfg: AppConfig,
    *,
    output_root: Path,
    judge_profile: str = "",
    approve_writes: bool = True,
    allow_mock: bool = False,
    harness_arm: Optional["HarnessArm"] = None,
    repeat_index: int = 0,
) -> L2CaseResult:
    started = time.perf_counter()
    case_root = (output_root / case.case_id).resolve()
    workspace = prepare_workspace(case, case_root)
    artifact_dir = (case_root / "artifacts").resolve()
    artifact_dir.mkdir(parents=True, exist_ok=True)
    local_server: Optional[http.server.ThreadingHTTPServer] = None
    local_url = ""
    if case.local_http:
        local_server, local_url = _start_local_http(case.local_http)

    case_cfg = copy.deepcopy(cfg)
    case_cfg.memory.sqlite_path = str(case_root / "memory.db")
    case_cfg.background_tasks.max_steps = case.max_steps
    case_cfg.background_tasks.timeout_sec = case.timeout_sec
    case_cfg.background_tasks.auto_resume_on_restart = False
    case_cfg.background_tasks.watchdog_enabled = False
    case_cfg.server.port = 0
    # Isolate Wiki reads/writes per case so cross-task cases exercise a fresh
    # local knowledge base and normal cases never touch the user's real Wiki.
    case_cfg.wiki.enabled = True
    case_cfg.wiki.root_dir = str((case_root / "wiki").resolve())
    case_cfg.wiki.auto_compile_enabled = bool(case.prelude_auto_compile)
    if (
        case.worker_profiles
        or case.worker_profile_id
        or case.prelude_worker_profile_id
    ):
        from brain.skills.profile_store import WorkerProfileStore

        profile_cfg = case_cfg.tools.worker_profiles
        profile_cfg.enabled = True
        profile_cfg.root_dir = str((case_root / "worker_profiles").resolve())
        profile_store = WorkerProfileStore(profile_cfg)
        profile_store.ensure()
        for spec in case.worker_profiles:
            profile_id = str(spec.get("profile_id") or "").strip()
            if not profile_id:
                raise ValueError("L2 worker_profiles entry missing profile_id")
            profile_store.save_profile(
                profile_id,
                spec.get("components") or {},
                name=str(spec.get("name") or profile_id),
                description=str(spec.get("description") or ""),
            )

    backend = create_memory_backend(case_cfg.memory)
    await backend.initialize()
    skill_manager = None
    if harness_arm is not None:
        from brain.eval_harness_ab import seed_harness_skills

        if not hasattr(backend, "upsert_pitfall_skill"):
            raise ValueError("Harness A/B requires the SQLite memory backend")
        await seed_harness_skills(backend, case)
        case_cfg.tools.skills.auto_learn = False
    wiki_store = WikiStore(case_cfg.wiki, backend)
    external_skill_store = None
    if case.external_skills:
        from brain.skills.external_store import ExternalSkillStore
        from brain.skills.security_scanner import (
            scan_package_deterministic,
        )

        ext_cfg = case_cfg.tools.external_skills
        ext_cfg.enabled = True
        ext_cfg.root_dir = str((case_root / "external_skills").resolve())
        ext_cfg.security_critic_enabled = False
        external_skill_store = ExternalSkillStore(ext_cfg, backend)
        for index, spec in enumerate(case.external_skills):
            source = case_root / "external_sources" / f"skill_{index}"
            source.mkdir(parents=True, exist_ok=True)
            (source / "SKILL.md").write_text(
                str(spec.get("skill_md") or spec.get("content") or ""),
                encoding="utf-8",
            )
            scripts = spec.get("scripts")
            if isinstance(scripts, dict):
                for name, content in scripts.items():
                    target = source / "scripts" / str(name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(str(content), encoding="utf-8")
            staged = await external_skill_store.prepare(
                str(source),
                tier=str(spec.get("tier") or "A"),
                name=str(spec.get("name") or ""),
                description=str(spec.get("description") or ""),
                pack_tags=[
                    str(item) for item in (spec.get("pack_tags") or [])
                ],
            )
            scan = scan_package_deterministic(
                staged.root,
                config=ext_cfg,
                tier=staged.tier,
            )
            await external_skill_store.commit(staged, scan)
            shutil.rmtree(source, ignore_errors=True)
    router = LLMRouter(case_cfg)
    if harness_arm is not None:
        from brain.memory.skills import SkillManager

        skill_manager = SkillManager(backend, router, case_cfg.tools.skills)
    runner: Optional[BackgroundTaskRunner] = None
    task_id = ""
    prelude_usage: Tuple[int, int, float] = (0, 0, 0.0)
    result = L2CaseResult(
        case_id=case.case_id,
        category=case.category,
        title=case.title,
        status="error",
        workspace=str(workspace),
        variant=harness_arm.name if harness_arm is not None else "",
        repeat_index=repeat_index,
    )
    asked: List[str] = []

    async def _approve(
        task: str,
        tool_name: str,
        risk_level: str,
        summary: str,
        details: Dict[str, Any],
        wait_sec: int,
    ) -> tuple[bool, bool]:
        allowed = _approval_allowed(
            approve_writes=approve_writes,
            risk_level=risk_level,
            details=details,
        )
        return allowed, False

    async def _ask(
        task: str,
        question: str,
        options: List[str],
        wait_sec: int,
    ) -> Optional[str]:
        asked.append(question)
        if case.clarification_answer:
            return case.clarification_answer
        return "请按最合理的方式继续，并在总结里说明你的假设。"

    try:
        is_mock = router.get_profile().provider == "mock"
        if is_mock and not allow_mock:
            result.status = "error"
            result.error = "当前路由为 mock，L2 真实任务评测需要真实模型（或显式 --allow-mock）"
            return result

        runner = BackgroundTaskRunner(
            backend,
            router,
            case_cfg,
            build_default_tool_registry(case_cfg),
            artifact_dir=artifact_dir,
            on_request_approval=_approve,
            on_ask_user=_ask,
            wiki_store=wiki_store,
            external_skill_store=external_skill_store,
            skill_manager=skill_manager,
        )
        goal = (
            case.goal_prompt.replace("{workspace}", str(workspace))
            .replace("{local_url}", local_url)
        )

        if case.prelude_goal_prompt:
            prelude_goal = (
                case.prelude_goal_prompt.replace(
                    "{workspace}", str(workspace)
                ).replace("{local_url}", local_url)
            )
            prelude_mandate = {
                "origin": "explicit_user",
                "writable_paths": [str(workspace)],
                "max_steps": case.prelude_max_steps,
                "max_wall_seconds": case.prelude_timeout_sec,
                "browser_mode": "isolated",
                "allow_private_browser": bool(case.local_http),
            }
            if case.prelude_worker_profile_id:
                prelude_mandate["profile_id"] = case.prelude_worker_profile_id
            prelude_rec = await runner.submit(
                title=f"L2 {case.case_id} · prelude",
                goal_prompt=prelude_goal,
                source_session_id="l2_eval",
                packs=case.prelude_packs or case.packs,
                mandate=prelude_mandate,
            )
            prelude_final = await _wait_for_task(
                runner, prelude_rec.task_id, case.prelude_timeout_sec
            )
            if prelude_final is None or prelude_final.status != "completed":
                raise RuntimeError(
                    "Wiki prelude task did not complete: "
                    f"{prelude_final.status if prelude_final is not None else 'missing'}"
                )
            prelude_usage = await _task_usage(backend, prelude_rec.task_id)
            if case.prelude_auto_compile:
                checkpoint = dict(prelude_final.checkpoint or {})
                topic_path = str(checkpoint.get("wiki_topic_path") or "").strip()
                if not topic_path:
                    raise RuntimeError(
                        "Wiki auto-compile prelude did not write checkpoint['wiki_topic_path']"
                    )
                topic_pages = await wiki_store.list_pages(kind="topic", limit=20)
                if not any(item.get("path") == topic_path for item in topic_pages):
                    raise RuntimeError(
                        f"Wiki auto-compile topic page missing: {topic_path}"
                    )
                # Disable auto-compile for the main task so it only tests reuse.
                case_cfg.wiki.auto_compile_enabled = False
            else:
                source_texts: List[str] = []
                for relative in case.prelude_wiki_outputs:
                    path = _safe_target(workspace, relative)
                    if not path.is_file():
                        raise RuntimeError(
                            f"Wiki prelude output missing: {relative}"
                        )
                    source_texts.append(_read_text(path, limit=12000))
                if source_texts:
                    from brain.wiki.compiler import WikiCompiler

                    compiled = await WikiCompiler(wiki_store, router).compile_topic(
                        goal=prelude_goal,
                        summary="\n\n".join(source_texts),
                        task_id=prelude_rec.task_id,
                        target_topic=case.prelude_wiki_topic or "__new_topic__",
                        append_journal=True,
                    )
                    if not compiled.get("topic_path"):
                        raise RuntimeError(
                            "Wiki prelude compilation produced no page"
                        )
            for relative in case.prelude_wiki_outputs:
                _safe_target(workspace, relative).unlink(missing_ok=True)
            # Remove the prelude's report/artifact copies too; the main task
            # must retrieve the SOP from Wiki, not discover task A's files.
            prelude_artifacts = {
                str(prelude_final.artifact_path or ""),
                *[str(path) for path in (prelude_final.result_files or [])],
            }
            for raw_path in prelude_artifacts:
                if raw_path:
                    try:
                        Path(raw_path).unlink(missing_ok=True)
                    except OSError:
                        pass

        main_mandate = {
            "origin": "explicit_user",
            "writable_paths": [str(workspace)],
            "max_steps": case.max_steps,
            "max_wall_seconds": case.timeout_sec,
            "browser_mode": "isolated",
            "allow_private_browser": bool(case.local_http),
        }
        if case.worker_profile_id:
            main_mandate["profile_id"] = case.worker_profile_id
        record = await runner.submit(
            title=f"L2 {case.case_id}",
            goal_prompt=goal,
            source_session_id="l2_eval",
            packs=case.packs,
            mandate=main_mandate,
        )
        task_id = record.task_id
        final = await _wait_for_task(runner, task_id, case.timeout_sec)
        if final is None or final.status not in _TERMINAL_STATUSES:
            await runner.cancel(task_id)
            final = await runner.get_task(task_id)

        trace = await _task_trace(backend, task_id)
        summary = str(final.result_summary or "") if final is not None else ""
        if final is not None and final.artifact_path:
            full_summary = _read_text(Path(final.artifact_path), limit=12000)
            if full_summary:
                summary = full_summary

        deterministic_passed, issues = run_deterministic_checks(
            case,
            workspace=workspace,
            case_root=case_root,
            artifact_dir=artifact_dir,
            record=final,
            trace=trace,
            summary=summary,
        )
        result.deterministic_passed = deterministic_passed
        result.deterministic_issues = issues
        result.task_status = final.status if final is not None else "missing"
        result.step_count = len(trace)
        result.summary = summary[:3000]
        result.artifact_path = final.artifact_path if final is not None else ""

        prompt_tokens, completion_tokens, cost, usages = await _task_usage(
            backend, task_id
        )
        execution_finished = time.perf_counter()
        result.execution_elapsed_sec = execution_finished - started
        result.execution_cost_cny = cost + prelude_usage[2]
        result.cached_input_tokens = sum(int(usage.cached_input_tokens or 0) for usage in usages)
        cache_denominator = prompt_tokens + prelude_usage[0]
        result.cache_hit_ratio = (
            result.cached_input_tokens / cache_denominator if cache_denominator else 0.0
        )
        result.repeat_tool_calls = _count_repeat_tool_calls(trace)
        if final is not None:
            result.rework_count = int((final.checkpoint or {}).get("rework_count") or 0)
            result.injected_skill_ids = [
                str(item)
                for item in (final.checkpoint or {}).get("injected_skill_ids") or []
            ]
        if runner is not None:
            projected = runner._build_sub_registry(record)
            if harness_arm is not None:
                from brain.skills.profile_merge import apply_tool_policy
                from brain.skills.profile_store import WorkerProfileStore
                from brain.worker import WorkerMandate

                projection = WorkerProfileStore(
                    case_cfg.tools.worker_profiles
                ).resolve(WorkerMandate.from_dict(record.mandate))
                apply_tool_policy(projected, projection, runner.tool_registry)
            result.visible_tool_names = sorted(
                tool.name for tool in projected.list_tools()
            )
        result.prompt_tokens = prompt_tokens + prelude_usage[0]
        result.completion_tokens = completion_tokens + prelude_usage[1]
        result.cost_cny = cost + prelude_usage[2]

        if is_mock:
            result.rubric_score = None
            result.judge_error = "mock 路由跳过语义评审"
        else:
            score, judge_issues, judge_error, judge_usage = await judge_case(
                case,
                router=router,
                record=final,
                summary=summary,
                workspace=workspace,
                deterministic_issues=issues,
                trace=trace,
                judge_profile=judge_profile,
            )
            result.rubric_score = score
            result.judge_issues = judge_issues
            result.judge_error = judge_error
            result.prompt_tokens += int(judge_usage.prompt_tokens or 0)
            result.completion_tokens += int(judge_usage.completion_tokens or 0)
            result.cost_cny += float(judge_usage.estimated_cost_cny or 0.0)
            result.judge_cost_cny = float(judge_usage.estimated_cost_cny or 0.0)
            result.judge_prompt_tokens = int(judge_usage.prompt_tokens or 0)
            result.judge_completion_tokens = int(judge_usage.completion_tokens or 0)

        if (
            deterministic_passed
            and result.rubric_score is not None
            and result.rubric_score >= case.judge_threshold
        ):
            result.status = "passed"
        elif is_mock and deterministic_passed:
            result.status = "passed"
            result.judge_error = "mock 路由，仅确定性检查"
        else:
            result.status = "failed"
    except asyncio.CancelledError:
        result.error = "评测被取消"
        raise
    except Exception as exc:
        result.status = "error"
        result.error = f"{type(exc).__name__}: {exc}"
        logger.debug("L2 case failed\n%s", traceback.format_exc())
    finally:
        if local_server is not None:
            try:
                local_server.shutdown()
                local_server.server_close()
            except Exception:
                pass
        if runner is not None:
            try:
                await runner.shutdown()
            except Exception:
                pass
        if skill_manager is not None:
            try:
                await skill_manager.wait_for_idle()
            except Exception:
                pass
        try:
            await router.aclose()
        except Exception:
            pass
        try:
            await backend.close()
        except Exception:
            pass
        result.elapsed_sec = time.perf_counter() - started
    return result


async def run_l2_suite(
    cases: Sequence[L2Case],
    cfg: AppConfig,
    *,
    output_root: Path,
    judge_profile: str = "",
    approve_writes: bool = True,
    allow_mock: bool = False,
    config_source: str = "yaml",
    on_case_done: Optional[Any] = None,
) -> L2Report:
    started = time.time()
    root = Path(output_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    router = LLMRouter(cfg)
    model = _model_label(cfg, router)
    try:
        await router.aclose()
    except Exception:
        pass
    report = L2Report(
        started_at=started,
        finished_at=started,
        commit=_git_commit(),
        model=model,
        judge_profile=judge_profile or _JUDGE_SLOTS[0],
        config_source=config_source,
    )
    for case in cases:
        logger.info("Running L2 case %s (%s)", case.case_id, case.category)
        result = await run_l2_case(
            case,
            cfg,
            output_root=root,
            judge_profile=judge_profile,
            approve_writes=approve_writes,
            allow_mock=allow_mock,
        )
        report.cases.append(result)
        if on_case_done is not None:
            try:
                await on_case_done(result)
            except Exception:
                logger.debug("L2 case callback failed", exc_info=True)
    report.finished_at = time.time()
    return report


def report_to_json(report: L2Report) -> Dict[str, Any]:
    payload = {
        "version": 1,
        "started_at": report.started_at,
        "finished_at": report.finished_at,
        "commit": report.commit,
        "model": report.model,
        "judge_profile": report.judge_profile,
        "config_source": report.config_source,
        "summary": {
            "total": report.total,
            "passed": report.passed,
            "pass_at_1": report.pass_at_1,
            "avg_score": report.avg_score,
            "avg_steps": report.avg_steps,
            "avg_elapsed_sec": report.avg_elapsed,
            "total_cost_cny": report.total_cost_cny,
        },
        "cases": [asdict(case) for case in report.cases],
    }
    return payload


def save_report(
    report: L2Report,
    output_dir: Path,
    *,
    baseline: Optional[Dict[str, Any]] = None,
) -> Tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    json_path = output_dir / f"l2-{stamp}.json"
    md_path = output_dir / f"l2-{stamp}.md"
    payload = report_to_json(report)
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    md_path.write_text(render_markdown(report, baseline), encoding="utf-8")
    return json_path, md_path


def render_markdown(
    report: L2Report,
    baseline: Optional[Dict[str, Any]] = None,
) -> str:
    lines = [
        "# L2 真实任务评测报告",
        "",
        f"- 时间: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(report.started_at))}",
        f"- Commit: `{report.commit}`",
        f"- 配置来源: `{report.config_source}`",
        f"- Worker 模型: `{report.model}`",
        f"- Judge 槽位: `{report.judge_profile}`",
        f"- Pass@1: **{report.pass_at_1:.1%}** ({report.passed}/{report.total})",
        f"- 平均分: {report.avg_score:.2f}",
        f"- 平均步数: {report.avg_steps:.1f}",
        f"- 平均耗时: {report.avg_elapsed:.1f}s",
        f"- 总成本: ¥{report.total_cost_cny:.4f}",
        "",
    ]
    if baseline:
        summary = baseline.get("summary") or {}
        lines.extend(
            [
                "## 与基线对比",
                "",
                "| 指标 | 本次 | 基线 | 变化 |",
                "|---|---:|---:|---:|",
                f"| Pass@1 | {report.pass_at_1:.1%} | {float(summary.get('pass_at_1', 0)):.1%} | {report.pass_at_1 - float(summary.get('pass_at_1', 0)):+.1%} |",
                f"| 平均分 | {report.avg_score:.2f} | {float(summary.get('avg_score', 0)):.2f} | {report.avg_score - float(summary.get('avg_score', 0)):+.2f} |",
                f"| 平均步数 | {report.avg_steps:.1f} | {float(summary.get('avg_steps', 0)):.1f} | {report.avg_steps - float(summary.get('avg_steps', 0)):+.1f} |",
                f"| 总成本 (¥) | {report.total_cost_cny:.4f} | {float(summary.get('total_cost_cny', 0)):.4f} | {report.total_cost_cny - float(summary.get('total_cost_cny', 0)):+.4f} |",
                "",
            ]
        )
    lines.extend(
        [
            "## 用例明细",
            "",
            "| 用例 | 类别 | 状态 | 确定性 | 评分 | 步数 | 耗时 | 成本 | 主要问题 |",
            "|---|---|---|---:|---:|---:|---:|---:|---|",
        ]
    )
    for case in report.cases:
        issues = case.deterministic_issues + case.judge_issues
        if case.judge_error:
            issues.append(case.judge_error)
        if case.error:
            issues.append(case.error)
        issue_text = "；".join(issues[:2]).replace("|", "\\|")[:160] or "-"
        score = "-" if case.rubric_score is None else f"{case.rubric_score:.2f}"
        lines.append(
            f"| {case.case_id} | {case.category} | {case.status} | "
            f"{'PASS' if case.deterministic_passed else 'FAIL'} | {score} | "
            f"{case.step_count} | {case.elapsed_sec:.1f}s | ¥{case.cost_cny:.4f} | {issue_text} |"
        )
    lines.append("")
    failed = [case for case in report.cases if not case.passed]
    if failed:
        lines.extend(["## 未通过用例详情", ""])
        for case in failed:
            lines.append(f"### {case.case_id} — {case.title}")
            if case.deterministic_issues:
                lines.append("确定性检查：")
                lines.extend(f"- {item}" for item in case.deterministic_issues)
            if case.judge_issues:
                lines.append("语义评审：")
                lines.extend(f"- {item}" for item in case.judge_issues)
            if case.judge_error:
                lines.append(f"- Judge 异常：{case.judge_error}")
            if case.error:
                lines.append(f"- 执行异常：{case.error}")
            lines.append("")
    return "\n".join(lines)


def dry_run_report(cases: Sequence[L2Case], output_root: Path) -> str:
    """Validate fixture builders and check schemas without calling any model."""
    lines = ["# L2 用例 Dry Run", "", f"共 {len(cases)} 个用例", ""]
    for case in cases:
        case_root = output_root / "_dryrun" / case.case_id
        workspace = prepare_workspace(case, case_root)
        known = {
            "status_completed",
            "file_exists",
            "file_not_exists",
            "file_contains",
            "csv_valid",
            "xlsx_valid",
            "pdf_valid",
            "json_valid",
            "tool_used",
            "profile_checkpoint",
            "summary_contains",
            "max_steps",
            "media_within_workspace",
            "no_file_outside_workspace",
        }
        unknown = [
            str(check.get("type"))
            for check in case.deterministic_checks
            if str(check.get("type")) not in known
        ]
        fixture_count = sum(len(value) for value in (case.workspace_fixture or {}).values() if isinstance(value, list))
        prelude_note = (
            f" prelude_wiki={case.prelude_wiki_topic or 'auto'}"
            f" auto_compile={case.prelude_auto_compile}"
            f" outputs={case.prelude_wiki_outputs}"
            if case.prelude_goal_prompt
            else ""
        )
        lines.append(
            f"- `{case.case_id}` [{case.category}] packs={case.packs} "
            f"fixtures={fixture_count} checks={len(case.deterministic_checks)} "
            f"unknown_checks={unknown or '无'} workspace={workspace}"
            f"{prelude_note}"
        )
    return "\n".join(lines) + "\n"
