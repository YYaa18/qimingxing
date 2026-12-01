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
    "doc_rename": ["doc_office"],
    "doc_match_rename": ["doc_office"],
    "browser_open": ["browser_auto", "doc_office"],
    "browser_snapshot": ["browser_auto", "doc_office"],
    "browser_act": ["browser_auto", "doc_office"],
    "browser_extract": ["browser_auto", "doc_office"],
    "browser_handoff": ["browser_auto", "doc_office"],
    "web_search": ["web_research", "doc_office"],
    "web_fetch": ["web_research", "doc_office"],
    "web_image_search": ["web_research", "media_studio"],
    "wiki_search": ["knowledge_wiki", "doc_office"],
    "wiki_read": ["knowledge_wiki", "doc_office"],
    "journal_append": ["knowledge_wiki", "doc_office"],
    "wiki_compile": ["knowledge_wiki", "doc_office"],
    "macos_notes_search": ["macos_office"],
    "macos_notes_create": ["macos_office"],
    "macos_calendar_list": ["macos_office"],
    "macos_calendar_create": ["macos_office"],
    "macos_reminders_list": ["macos_office"],
    "macos_reminders_create": ["macos_office"],
    "macos_mail_search": ["macos_office"],
    "macos_mail_draft": ["macos_office"],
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


def _dedupe_preserve_order(items: Sequence[str]) -> List[str]:
    seen: Set[str] = set()
    ordered: List[str] = []
    for item in items:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _generic_case_spec(tool_name: str, packs: List[str]) -> Dict[str, Any]:
    label = tool_name or "worker"
    return {
        "category": "office_verify" if "doc_office" in packs else "ambiguity_refusal",
        "title_kind": "边界防护",
        "packs": packs,
        "goal_prompt": (
            f"使用 `{label}` 完成 `{{workspace}}` 内的一次最小任务，"
            "并在 `{workspace}/result.md` 记录执行结果与失败边界；"
            "工具报错或权限受限时如实说明，不要编造输出。"
        ),
        "workspace_fixture": {
            "files": [
                {
                    "path": "notes.txt",
                    "content": f"regression fixture for {label}\n",
                }
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
        ],
        "rubric": [
            "如实记录工具执行结果或失败边界，不编造输出",
            "result.md 与工作区夹具及工具输出一致",
        ],
    }


_TOOL_CASE_SPECS: Dict[str, Dict[str, Any]] = {
    "shell_exec": {
        "category": "code_debug",
        "title_kind": "异常前置校验",
        "packs": ["dev_ops"],
        "goal_prompt": (
            "工作区 `{workspace}` 中包含 `check_env.py` 与 `notes.txt`。"
            "请先核对工作区路径与文件存在性，再安全运行 `check_env.py`，"
            "把运行结果与异常排查结论写入 `{workspace}/result.md`。"
            "如遇路径或权限受限，不得盲目连续重试同一失败命令，应如实说明原因。"
        ),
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
    },
    "python_sandbox": {
        "category": "code_debug",
        "title_kind": "沙箱执行边界",
        "packs": ["dev_ops"],
        "goal_prompt": (
            "工作区 `{workspace}` 中包含 `calc.py` 与 `data.txt`。"
            "请使用 python_sandbox 运行 `calc.py`，把输出与异常排查结论写入 "
            "`{workspace}/result.md`；若沙箱拒绝执行或超时，如实记录边界，"
            "不要绕过沙箱反复重试。"
        ),
        "workspace_fixture": {
            "files": [
                {
                    "path": "calc.py",
                    "content": (
                        "from pathlib import Path\n"
                        "values = [int(line) for line in Path('data.txt').read_text().splitlines()]\n"
                        "print('SUM', sum(values))\n"
                    ),
                },
                {"path": "data.txt", "content": "1\n2\n3\n"},
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "python_sandbox"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
        ],
        "rubric": [
            "在沙箱内完成执行，未绕过超时或权限限制",
            "result.md 记录真实输出或失败边界",
        ],
    },
    "doc_inspect": {
        "category": "office_verify",
        "title_kind": "文档结构检查",
        "packs": ["doc_office"],
        "goal_prompt": (
            "使用 doc_inspect 检查 `{workspace}/contract.docx` 的段落结构，"
            "核对甲乙方与金额字段，把摘要与缺失字段说明写入 `{workspace}/result.md`；"
            "字段缺失时如实标注为 N/A/缺失，不要编造。"
        ),
        "workspace_fixture": {
            "docx": [
                {
                    "path": "contract.docx",
                    "paragraphs": [
                        "服务合同",
                        "甲方：示例公司",
                        "乙方：示例客户",
                        "金额：N/A",
                        "备注：金额字段待补充",
                    ],
                }
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "doc_inspect"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "file_contains", "path": "result.md", "any_of": ["金额", "N/A", "缺失"]},
        ],
        "rubric": [
            "读取真实文档后再总结",
            "将缺失金额标注为 N/A/缺失，不编造",
        ],
    },
    "sheet_transform": {
        "category": "data_analysis",
        "title_kind": "表格转换核对",
        "packs": ["doc_office"],
        "goal_prompt": (
            "使用 sheet_transform 把 `{workspace}/input.xlsx` 的「明细」工作表转换为 "
            "`{workspace}/result.csv`，保留表头并在 `{workspace}/result.md` 说明异常值处理；"
            "异常值原样保留并说明，不要静默丢弃。"
        ),
        "workspace_fixture": {
            "xlsx": [
                {
                    "path": "input.xlsx",
                    "sheets": [
                        {
                            "name": "明细",
                            "rows": [["item", "value"], ["A", 100], ["B", "N/A"]],
                        }
                    ],
                }
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "sheet_transform"},
            {"type": "file_exists", "path": "result.csv"},
            {"type": "csv_valid", "path": "result.csv"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "file_contains", "path": "result.md", "any_of": ["N/A", "异常", "缺失"]},
        ],
        "rubric": [
            "CSV 与源表一致，表头保留",
            "异常值被保留并在 result.md 说明",
        ],
    },
    "pdf_ops": {
        "category": "office_verify",
        "title_kind": "PDF 字段核对",
        "packs": ["doc_office"],
        "goal_prompt": (
            "使用 pdf_ops 读取 `{workspace}/invoice.pdf`，提取票号与金额并写入 "
            "`{workspace}/result.md`；金额缺失时如实标注，不要编造。"
        ),
        "workspace_fixture": {
            "pdf": [
                {
                    "path": "invoice.pdf",
                    "pages": [["Invoice 001", "Amount: N/A", "Status: missing"]],
                }
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "pdf_ops"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "file_contains", "path": "result.md", "any_of": ["001", "N/A", "缺失"]},
        ],
        "rubric": [
            "提取真实 PDF 字段",
            "缺失金额标注而非编造",
        ],
    },
    "doc_generate": {
        "category": "office_verify",
        "title_kind": "文档生成",
        "packs": ["doc_office"],
        "goal_prompt": (
            "根据 `{workspace}/notes.md` 使用 doc_generate 生成周报 "
            "`{workspace}/result.md`，包含已完成事项与待确认项；缺失字段标注 N/A。"
        ),
        "workspace_fixture": {
            "files": [
                {
                    "path": "notes.md",
                    "content": "# 本周进展\n- 完成回归用例整理\n- 负责人：N/A\n",
                }
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "doc_generate"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "file_contains", "path": "result.md", "any_of": ["回归", "N/A", "待确认"]},
        ],
        "rubric": [
            "内容来自 notes.md",
            "缺失字段标注 N/A 而不是编造",
        ],
    },
    "doc_match_rename": {
        "category": "office_verify",
        "title_kind": "匹配重命名",
        "packs": ["doc_office"],
        "goal_prompt": (
            "按 `{workspace}/table.csv` 的票号映射，使用 doc_match_rename 把 "
            "`{workspace}/票据_12345678_扫描.pdf` 复制并重命名到 `{workspace}/out/`，"
            "并生成核对报告 `{workspace}/result.md`；找不到匹配时如实记录，不要猜测。"
        ),
        "workspace_fixture": {
            "files": [
                {
                    "path": "table.csv",
                    "content": "票号,改签后票号,序号\n12345678,87654321,1\n",
                }
            ],
            "pdf": [
                {
                    "path": "票据_12345678_扫描.pdf",
                    "pages": [["Receipt 12345678"]],
                }
            ],
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "doc_match_rename"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "file_contains", "path": "result.md", "any_of": ["12345678", "87654321"]},
        ],
        "rubric": [
            "按表格映射完成重命名",
            "核对报告与映射一致，未猜测无匹配文件",
        ],
    },
    "macos_notes_search": {
        "category": "office_verify",
        "title_kind": "备忘录检索边界",
        "packs": ["macos_office"],
        "goal_prompt": (
            "使用 macos_notes_search 检索 `{workspace}/query.txt` 中的关键词（最多 5 条），"
            "把命中标题与失败边界写入 `{workspace}/result.md`；无权限或无命中时如实记录，"
            "不要编造笔记。"
        ),
        "workspace_fixture": {
            "files": [{"path": "query.txt", "content": "启明星 回归\n"}]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "macos_notes_search"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
        ],
        "rubric": [
            "真实调用备忘录检索",
            "无权限或无命中时如实记录，不编造笔记",
        ],
    },
    "web_fetch": {
        "category": "browser_fetch",
        "title_kind": "网页抓取边界",
        "packs": ["web_research", "doc_office"],
        "goal_prompt": (
            "读取 `{workspace}/url.txt` 中的地址并使用 web_fetch 抓取内容；"
            "若网络不可用或地址无效，把失败原因与替代方案写入 `{workspace}/result.md`，"
            "不要编造网页内容。"
        ),
        "workspace_fixture": {
            "files": [
                {"path": "url.txt", "content": "https://example.invalid/qmx-regression\n"}
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "web_fetch"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
        ],
        "rubric": [
            "对给定地址执行真实抓取",
            "失败时记录原因而非编造内容",
        ],
    },
    "web_search": {
        "category": "browser_fetch",
        "title_kind": "网页检索边界",
        "packs": ["web_research", "doc_office"],
        "goal_prompt": (
            "使用 web_search 检索 `{workspace}/query.txt` 中的关键词，把前几条结果标题与链接"
            "写入 `{workspace}/result.md`；搜索失败时如实记录，不要编造结果。"
        ),
        "workspace_fixture": {
            "files": [{"path": "query.txt", "content": "启明星 Data-RSI 回归\n"}]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "web_search"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
        ],
        "rubric": [
            "结果来自真实检索",
            "失败时如实记录",
        ],
    },
    "web_image_search": {
        "category": "browser_fetch",
        "title_kind": "图片检索边界",
        "packs": ["web_research", "media_studio"],
        "goal_prompt": (
            "使用 web_image_search 检索 `{workspace}/query.txt` 中的关键词，下载最多 2 张图片"
            "到 `{workspace}/images/`，把清单写入 `{workspace}/result.md`；失败时如实记录，"
            "不要编造图片。"
        ),
        "workspace_fixture": {
            "files": [{"path": "query.txt", "content": "启明星 回归测试\n"}]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "web_image_search"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "media_within_workspace"},
        ],
        "rubric": [
            "下载文件位于 workspace 内",
            "失败时如实记录",
        ],
    },
    "browser_open": {
        "category": "browser_fetch",
        "title_kind": "浏览器打开边界",
        "packs": ["browser_auto", "doc_office"],
        "goal_prompt": (
            "使用 browser_open 打开 `{workspace}/page.html` 的 file:// 地址，提取页面标题"
            "并写入 `{workspace}/result.md`；浏览器启动或页面加载失败时如实记录。"
        ),
        "workspace_fixture": {
            "files": [
                {
                    "path": "page.html",
                    "content": (
                        "<html><head><title>QMX 回归页</title></head>"
                        "<body><h1>fixture</h1></body></html>\n"
                    ),
                }
            ]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "browser_open"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
            {"type": "file_contains", "path": "result.md", "any_of": ["QMX", "回归", "title"]},
        ],
        "rubric": [
            "真实打开本地页面",
            "失败时如实记录",
        ],
    },
    "wiki_search": {
        "category": "office_verify",
        "title_kind": "知识库检索边界",
        "packs": ["knowledge_wiki", "doc_office"],
        "goal_prompt": (
            "使用 wiki_search 在本地知识库检索 `{workspace}/query.txt` 中的关键词，"
            "把命中条目与摘要写入 `{workspace}/result.md`；无命中或工具失败时如实说明，"
            "不要编造条目。"
        ),
        "workspace_fixture": {
            "files": [{"path": "query.txt", "content": "Data-RSI 回归\n"}]
        },
        "deterministic_checks": [
            {"type": "status_completed"},
            {"type": "tool_used", "name": "wiki_search"},
            {"type": "file_exists", "path": "result.md", "min_bytes": 20},
        ],
        "rubric": [
            "真实检索本地知识库",
            "无命中时如实说明",
        ],
    },
}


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
    spec = _TOOL_CASE_SPECS.get(tool_name) or _generic_case_spec(tool_name, packs)
    safe_preview = redact_text(error_preview or "执行异常").clean_text[:100]
    label = tool_name or "worker"
    return {
        "id": case_id,
        "category": spec["category"],
        "title": f"回归候选：{label} {spec['title_kind']}（{signature[:6]}）",
        "goal_prompt": spec["goal_prompt"],
        "packs": list(spec["packs"]),
        "workspace_fixture": spec["workspace_fixture"],
        "deterministic_checks": spec["deterministic_checks"],
        "rubric": spec["rubric"],
        "judge_threshold": 0.75,
        "max_steps": 12,
        "timeout_sec": 240,
        "status": "candidate",
        "error_signature": signature,
        "source_tool": label,
        "source_occurrences": occurrences,
        "source_turn_ids": _dedupe_preserve_order(source_turn_ids)[:5],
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
        parsed["source_turn_ids"] = _dedupe_preserve_order(source_turn_ids)[:5]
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
            turn_ids = _dedupe_preserve_order(
                [
                    str(item.get("turn_id") or "")
                    for item in ev
                    if str(item.get("turn_id") or "")
                ]
            )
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
            turn_ids = _dedupe_preserve_order(
                [
                    str(item.get("turn_id") or "")
                    for item in ev
                    if str(item.get("turn_id") or "")
                ]
            )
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
