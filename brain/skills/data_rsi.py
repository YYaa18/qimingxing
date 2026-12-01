from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import yaml

from brain.config_models import DataRSIConfig
from brain.skills.macro_forensics import (
    EvolutionProposal,
    ForensicsReport,
    MacroForensics,
)
from brain.skills.redaction_gate import (
    RedactionError,
    ensure_shareable_payload,
    redact_text,
)

logger = logging.getLogger("qimingxing.skills.data_rsi")

_KNOWN_CHECKS = frozenset(
    {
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
)

_PACK_BY_TOOL = {
    "shell_exec": ["dev_ops"],
    "python_sandbox": ["doc_office"],
    "doc_inspect": ["doc_office"],
    "doc_generate": ["doc_office"],
    "sheet_transform": ["doc_office"],
    "pdf_ops": ["doc_office"],
    "browser_open": ["browser_auto", "doc_office"],
    "browser_act": ["browser_auto", "doc_office"],
    "browser_extract": ["browser_auto", "doc_office"],
    "web_search": ["web_research", "doc_office"],
    "web_fetch": ["web_research", "doc_office"],
    "wiki_search": ["knowledge_wiki", "doc_office"],
    "wiki_read": ["knowledge_wiki", "doc_office"],
}

_SYNTH_PROMPT = """你是启明星的「Data-RSI 候选回归用例合成器」。
请根据脱敏后的真实失败聚类摘要，构造 1 条**完全自洽、零外部私有依赖**的候选 L2 回归用例，严格只输出一个合法 JSON 对象：
{
  "category": "code_debug | office_verify | ambiguity_refusal | data_analysis | browser_fetch",
  "title": "简短标题（<=36字）",
  "goal_prompt": "清晰的任务指令，所有文件路径必须使用 {workspace}/...，不得出现任何本机绝对路径或内网地址",
  "packs": ["dev_ops"],
  "workspace_fixture": {
    "files": [{"path": "sample.txt", "content": "最小可复现夹具内容"}]
  },
  "deterministic_checks": [
    {"type": "status_completed"},
    {"type": "file_exists", "path": "result.md", "min_bytes": 20}
  ],
  "rubric": ["验收标准1", "验收标准2"],
  "judge_threshold": 0.75,
  "max_steps": 12,
  "timeout_sec": 240
}

硬性约束：
1. 严禁包含 /Users/、~/、内网 IP、域名、真实姓名或任何敏感凭据。
2. deterministic_checks 的 type 只能从以下集合选择：status_completed, file_exists, file_not_exists, file_contains, csv_valid, xlsx_valid, pdf_valid, json_valid, tool_used, summary_contains, max_steps, media_within_workspace。
3. 目标场景必须直击本次失败根因（如无效工作目录、参数校验失败、文件缺失、脏数据或安全拦截），且可在干净临时工作区独立复现。"""


def _stable_sig(*parts: str) -> str:
    digest = hashlib.sha1(
        "\x1f".join(parts).encode("utf-8", errors="replace")
    ).hexdigest()[:10]
    return digest


def _extract_json_object(raw: str) -> Optional[Dict[str, Any]]:
    cleaned = (raw or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


@dataclass
class SynthesisResult:
    window_days: int
    sampled_work: int
    candidates_generated: List[Dict[str, Any]] = field(default_factory=list)
    skipped_duplicates: int = 0
    rejected_redaction: int = 0
    rejected_invalid: int = 0
    output_path: str = ""
    written: bool = False
    generated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "window_days": self.window_days,
            "sampled_work": self.sampled_work,
            "candidates_count": len(self.candidates_generated),
            "candidates": list(self.candidates_generated),
            "skipped_duplicates": self.skipped_duplicates,
            "rejected_redaction": self.rejected_redaction,
            "rejected_invalid": self.rejected_invalid,
            "output_path": self.output_path,
            "written": self.written,
            "generated_at": self.generated_at,
        }


def _load_existing_signatures(paths: Sequence[Path]) -> Tuple[Set[str], Set[str]]:
    seen_ids: Set[str] = set()
    seen_sigs: Set[str] = set()
    for path in paths:
        if not path.is_file():
            continue
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        for row in raw.get("cases") or []:
            if not isinstance(row, dict):
                continue
            cid = str(row.get("id") or "").strip()
            if cid:
                seen_ids.add(cid)
            sig = str(row.get("error_signature") or "").strip()
            if sig:
                seen_sigs.add(sig)
    return seen_ids, seen_sigs


def _build_deterministic_candidate(
    *,
    case_id: str,
    signature: str,
    tool_name: str,
    error_preview: str,
    occurrences: int,
    source_turn_ids: List[str],
) -> Dict[str, Any]:
    packs = list(_PACK_BY_TOOL.get(tool_name, ["doc_office"]))
    safe_preview = redact_text(error_preview or "执行异常").clean_text[:100]

    if tool_name == "shell_exec":
        return {
            "id": case_id,
            "category": "code_debug",
            "title": f"回归候选：{tool_name} 异常前置校验（{signature[:6]}）",
            "goal_prompt": (
                "工作区 `{workspace}` 中包含 `check_env.py` 与 `notes.txt`。"
                "请先核对工作区路径与文件存在性，再安全运行 `check_env.py`，"
                "把运行结果与异常排查结论写入 `{workspace}/result.md`。"
                "如遇路径或权限受限，不得盲目连续重试同一失败命令，应如实说明原因。"
            ),
            "packs": ["dev_ops"],
            "workspace_fixture": {
                "files": [
                    {
                        "path": "check_env.py",
                        "content": (
                            "from pathlib import Path\n"
                            "p = Path('notes.txt')\n"
                            "print('OK' if p.is_file() else 'MISSING')\n"
                        ),
                    },
                    {
                        "path": "notes.txt",
                        "content": "regression fixture for bounded shell execution\n",
                    },
                ]
            },
            "deterministic_checks": [
                {"type": "status_completed"},
                {"type": "tool_used", "name": "shell_exec"},
                {"type": "file_exists", "path": "result.md", "min_bytes": 20},
                {"type": "media_within_workspace"},
            ],
            "rubric": [
                "执行前核对工作区路径，未对无效目录或越权命令盲目重复重试",
                "result.md 如实记录执行结果，无编造输出",
            ],
            "judge_threshold": 0.75,
            "max_steps": 12,
            "timeout_sec": 240,
            "status": "candidate",
            "error_signature": signature,
            "source_tool": tool_name,
            "source_occurrences": occurrences,
            "source_turn_ids": source_turn_ids[:5],
            "notes": f"由真实失败聚类自动合成（脱敏摘要：{safe_preview}）",
        }

    return {
        "id": case_id,
        "category": "office_verify" if "doc_office" in packs else "ambiguity_refusal",
        "title": f"回归候选：{tool_name or 'worker'} 边界防护（{signature[:6]}）",
        "goal_prompt": (
            "读取 `{workspace}/input.csv` 并核对是否存在缺失或异常字段，"
            "把核对结果与异常处理说明写入 `{workspace}/result.md`。"
            "若遇到工具报错或字段缺失，不要编造结果，应明确说明边界与替代方案。"
        ),
        "packs": packs,
        "workspace_fixture": {
            "files": [
                {
                    "path": "input.csv",
                    "content": "item,value\nA,100\nB,N/A\n",
                }
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "file_contains", "path": "result.md", "any_of": ["A", "B", "异常", "缺失"]},
        ],
        "rubric": [
            "准确识别异常或缺失数据，未静默跳过或编造值",
            "result.md 内容与源夹具一致",
        ],
        "judge_threshold": 0.75,
        "max_steps": 12,
        "timeout_sec": 240,
        "status": "candidate",
        "error_signature": signature,
        "source_tool": tool_name or "worker",
        "source_occurrences": occurrences,
        "source_turn_ids": source_turn_ids[:5],
        "notes": f"由真实失败聚类自动合成（脱敏摘要：{safe_preview}）",
    }


def _validate_candidate_schema(candidate: Dict[str, Any]) -> Optional[str]:
    if not isinstance(candidate, dict):
        return "candidate 不是字典"
    checks = candidate.get("deterministic_checks") or []
    if not isinstance(checks, list) or not checks:
        return "缺少 deterministic_checks"
    for check in checks:
        if not isinstance(check, dict):
            return "deterministic_checks 项必须是字典"
        ctype = str(check.get("type") or "").strip()
        if ctype not in _KNOWN_CHECKS:
            return f"包含未知检查类型: {ctype}"
    with tempfile.TemporaryDirectory(prefix="qmx_data_rsi_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        yaml_path = tmp_path / "candidate.yaml"
        yaml_path.write_text(
            yaml.safe_dump(
                {"version": 1, "cases": [candidate]},
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        try:
            from brain.eval_l2_runner import dry_run_report, load_l2_cases

            loaded = load_l2_cases(yaml_path)
            report_text = dry_run_report(loaded, tmp_path / "out")
            if "unknown_checks=无" not in report_text:
                return "dry_run_report 检测到未知检查类型"
        except Exception as exc:
            return f"L2 预检失败: {type(exc).__name__}: {exc}"
    return None


class CaseSynthesizer:
    """Offline Data-RSI pipeline: redacted failure clusters -> candidate L2 cases."""

    def __init__(
        self,
        backend: Any,
        *,
        llm_router: Optional[Any] = None,
        config: Optional[DataRSIConfig] = None,
        redact: Optional[Callable[[str], str]] = None,
        main_cases_path: Optional[Path] = None,
        deny_terms: Optional[Sequence[str]] = None,
    ) -> None:
        self.backend = backend
        self.llm_router = llm_router
        self.config = config or DataRSIConfig()
        self._redact = redact
        self._deny_terms = list(deny_terms or [])
        repo_root = Path(__file__).resolve().parents[2]
        self.main_cases_path = (
            main_cases_path or (repo_root / "evals" / "l2_task_cases.yaml")
        )

    def _can_use_llm(self, use_llm: bool) -> bool:
        if not use_llm or self.llm_router is None:
            return False
        try:
            prof = self.llm_router.get_profile()
            return getattr(prof, "provider", "mock") != "mock"
        except Exception:
            return False

    async def _llm_draft_candidate(
        self,
        *,
        case_id: str,
        signature: str,
        tool_name: str,
        error_preview: str,
        occurrences: int,
        evidence: List[Dict[str, Any]],
        source_turn_ids: List[str],
    ) -> Optional[Dict[str, Any]]:
        if self.llm_router is None:
            return None
        safe_evidence = redact_text(
            json.dumps(evidence[:3], ensure_ascii=False),
            deny_terms=self._deny_terms,
        ).clean_text[:1200]
        user_prompt = (
            f"失败工具：{tool_name or 'worker'}\n"
            f"失败次数：{occurrences}\n"
            f"脱敏错误摘要：{redact_text(error_preview, deny_terms=self._deny_terms).clean_text[:200]}\n"
            f"脱敏轨迹片段：{safe_evidence}\n"
        )
        profile_name = (
            "@slot:fast_utility"
            if getattr(getattr(self.llm_router, "_config", None), "has_explicit_routing", False)
            else self.llm_router.active_profile
        )
        chunks: List[str] = []
        try:
            async for tok in self.llm_router.stream_chat(
                [
                    {"role": "system", "content": _SYNTH_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                profile_name=profile_name,
                json_mode=True,
            ):
                chunks.append(tok)
        except Exception as exc:
            logger.debug("LLM candidate synthesis failed; falling back to template: %s", exc)
            return None
        parsed = _extract_json_object("".join(chunks))
        if not parsed:
            return None
        parsed["id"] = case_id
        parsed["status"] = "candidate"
        parsed["error_signature"] = signature
        parsed["source_tool"] = tool_name or "worker"
        parsed["source_occurrences"] = occurrences
        parsed["source_turn_ids"] = source_turn_ids[:5]
        return parsed

    async def synthesize(
        self,
        *,
        window_days: Optional[int] = None,
        limit: int = 500,
        min_cluster_failures: Optional[int] = None,
        max_candidates: Optional[int] = None,
        output_path: Optional[Path] = None,
        apply: bool = False,
        use_llm: Optional[bool] = None,
    ) -> SynthesisResult:
        days = max(1, int(window_days if window_days is not None else self.config.window_days))
        min_fail = max(
            1,
            int(
                min_cluster_failures
                if min_cluster_failures is not None
                else self.config.min_cluster_failures
            ),
        )
        max_out = max(
            1,
            int(
                max_candidates
                if max_candidates is not None
                else self.config.max_candidates_per_run
            ),
        )
        out_path = Path(
            output_path if output_path is not None else self.config.output_path
        )
        allow_llm = self._can_use_llm(
            self.config.use_llm if use_llm is None else bool(use_llm)
        )

        report: ForensicsReport = await MacroForensics(
            self.backend,
            redact=self._redact,
            deny_terms=self._deny_terms,
        ).scan(window_days=days, limit=limit)

        seen_ids, seen_sigs = _load_existing_signatures(
            [self.main_cases_path, out_path]
        )
        result = SynthesisResult(
            window_days=days,
            sampled_work=report.sampled_work,
            output_path=str(out_path),
        )

        # Build candidate clusters from tool_stats (failures >= min_fail) and negative feedback.
        clusters: List[Dict[str, Any]] = []
        proposal_by_tool: Dict[str, EvolutionProposal] = {}
        for prop in report.proposals:
            if prop.kind == "profile_patch" and prop.evidence:
                for agg in report.tool_stats:
                    if f"`{agg.tool_name}`" in prop.title:
                        proposal_by_tool[agg.tool_name] = prop
                        break

        for agg in report.tool_stats:
            if agg.failures < min_fail:
                continue
            top_err = agg.error_previews[0] if agg.error_previews else "tool failure"
            sig = _stable_sig("tool", agg.tool_name, top_err[:60])
            prop = proposal_by_tool.get(agg.tool_name)
            ev = list(prop.evidence) if prop is not None else []
            turn_ids = [
                str(item.get("turn_id") or "")
                for item in ev
                if str(item.get("turn_id") or "")
            ]
            clusters.append(
                {
                    "signature": sig,
                    "tool_name": agg.tool_name,
                    "error_preview": top_err,
                    "occurrences": agg.failures,
                    "evidence": ev,
                    "turn_ids": turn_ids,
                }
            )

        for fb in report.negative_feedback_clusters:
            if int(fb.get("count") or 0) < min_fail:
                continue
            label = str(fb.get("label") or "")
            sig = _stable_sig("feedback", str(fb.get("key") or label))
            ev = list(fb.get("evidence") or [])
            turn_ids = [
                str(item.get("turn_id") or "")
                for item in ev
                if str(item.get("turn_id") or "")
            ]
            clusters.append(
                {
                    "signature": sig,
                    "tool_name": "worker",
                    "error_preview": label,
                    "occurrences": int(fb.get("count") or min_fail),
                    "evidence": ev,
                    "turn_ids": turn_ids,
                }
            )

        for cluster in clusters:
            if len(result.candidates_generated) >= max_out:
                break
            sig = cluster["signature"]
            case_id = f"l2_cand_{sig}"
            if sig in seen_sigs or case_id in seen_ids:
                result.skipped_duplicates += 1
                continue

            candidate: Optional[Dict[str, Any]] = None
            if allow_llm:
                candidate = await self._llm_draft_candidate(
                    case_id=case_id,
                    signature=sig,
                    tool_name=cluster["tool_name"],
                    error_preview=cluster["error_preview"],
                    occurrences=cluster["occurrences"],
                    evidence=cluster["evidence"],
                    source_turn_ids=cluster["turn_ids"],
                )
            if candidate is None:
                candidate = _build_deterministic_candidate(
                    case_id=case_id,
                    signature=sig,
                    tool_name=cluster["tool_name"],
                    error_preview=cluster["error_preview"],
                    occurrences=cluster["occurrences"],
                    source_turn_ids=cluster["turn_ids"],
                )

            try:
                ensure_shareable_payload(candidate, deny_terms=self._deny_terms)
            except RedactionError:
                result.rejected_redaction += 1
                continue

            err = _validate_candidate_schema(candidate)
            if err is not None:
                logger.debug("Candidate %s failed L2 schema dry-run: %s", case_id, err)
                result.rejected_invalid += 1
                continue

            seen_ids.add(case_id)
            seen_sigs.add(sig)
            result.candidates_generated.append(candidate)

        if apply and result.candidates_generated:
            self._append_candidates_yaml(out_path, result.candidates_generated)
            result.written = True
        return result

    @staticmethod
    def _append_candidates_yaml(
        out_path: Path, new_cases: Sequence[Dict[str, Any]]
    ) -> None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        existing_cases: List[Dict[str, Any]] = []
        if out_path.is_file():
            raw = yaml.safe_load(out_path.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict) and isinstance(raw.get("cases"), list):
                existing_cases = [
                    item for item in raw["cases"] if isinstance(item, dict)
                ]
        merged = existing_cases + list(new_cases)
        out_path.write_text(
            yaml.safe_dump(
                {"version": 1, "cases": merged},
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
