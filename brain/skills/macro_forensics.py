from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from brain.skills.profile_merge import validate_components
from brain.skills.redaction_gate import redact_text

_MAX_TRACE_STEPS = 80
_MAX_TRACE_CHARS = 512 * 1024
_WRITE_ARG_KEYS = (
    "path",
    "output_path",
    "dest",
    "destination",
    "artifact_path",
    "target_path",
    "output_dir",
    "directory",
)


def _clip(text: Any, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean[:limit]


def _stable_id(kind: str, *parts: str) -> str:
    digest = hashlib.sha1(
        "\x1f".join([kind, *parts]).encode("utf-8", errors="replace")
    ).hexdigest()[:10]
    return f"{kind}_{digest}"


@dataclass
class ToolAggregate:
    tool_name: str
    calls: int = 0
    failures: int = 0
    blocked: int = 0
    success: int = 0
    error_previews: List[str] = field(default_factory=list)
    error_types: Dict[str, int] = field(default_factory=dict)

    @property
    def failure_rate(self) -> float:
        return self.failures / self.calls if self.calls else 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "calls": self.calls,
            "success": self.success,
            "failures": self.failures,
            "blocked": self.blocked,
            "failure_rate": round(self.failure_rate, 3),
            "error_previews": list(self.error_previews[:3]),
            "error_types": [
                {"signature": signature, "count": count}
                for signature, count in sorted(
                    self.error_types.items(), key=lambda item: item[1], reverse=True
                )[:5]
            ],
        }


@dataclass
class EvolutionProposal:
    proposal_id: str
    kind: str
    title: str
    rationale: str
    target_profile_id: str = ""
    components: Dict[str, Any] = field(default_factory=dict)
    skill_ids: List[str] = field(default_factory=list)
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0
    status: str = "proposed"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "kind": self.kind,
            "title": self.title,
            "rationale": self.rationale,
            "target_profile_id": self.target_profile_id,
            "components": self.components,
            "skill_ids": list(self.skill_ids),
            "evidence": list(self.evidence),
            "confidence": round(self.confidence, 3),
            "status": self.status,
        }


@dataclass
class ForensicsReport:
    window_days: int
    sampled_work: int
    sampled_feedback: int
    sampled_skills: int
    tool_stats: List[ToolAggregate] = field(default_factory=list)
    frequent_output_dirs: List[Dict[str, Any]] = field(default_factory=list)
    negative_feedback_clusters: List[Dict[str, Any]] = field(default_factory=list)
    proposals: List[EvolutionProposal] = field(default_factory=list)
    generated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "window_days": self.window_days,
            "sampled_work": self.sampled_work,
            "sampled_feedback": self.sampled_feedback,
            "sampled_skills": self.sampled_skills,
            "tool_stats": [item.to_dict() for item in self.tool_stats],
            "frequent_output_dirs": list(self.frequent_output_dirs),
            "negative_feedback_clusters": list(self.negative_feedback_clusters),
            "proposals": [proposal.to_dict() for proposal in self.proposals],
            "generated_at": self.generated_at,
        }


def _parse_trace(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, str) and len(raw) > _MAX_TRACE_CHARS:
        return []
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)][:_MAX_TRACE_STEPS]


def _tool_name(step: Dict[str, Any]) -> str:
    return str(step.get("tool_name") or step.get("tool") or "").strip()


def _tool_status(step: Dict[str, Any]) -> str:
    return str(step.get("status") or "").strip().lower()


def _arguments(step: Dict[str, Any]) -> Dict[str, Any]:
    value = step.get("arguments")
    if isinstance(value, dict):
        return value
    fallback = step.get("args")
    return fallback if isinstance(fallback, dict) else {}


def _output_dir(arguments: Dict[str, Any]) -> str:
    for key in _WRITE_ARG_KEYS:
        raw = str(arguments.get(key) or "").strip()
        if not raw:
            continue
        path = Path(raw).expanduser()
        if key == "output_dir" or key == "directory":
            return str(path)
        return str(path.parent if path.suffix else path)
    return ""


class MacroForensics:
    """Bounded, deterministic cross-session pattern mining.

    The class never sends raw traces to a model. It aggregates counts in
    Python, keeps only a few representative steps, and masks local paths,
    private hosts and credentials before evidence leaves the process.
    """

    def __init__(
        self,
        backend: Any,
        *,
        redact: Optional[Callable[[str], str]] = None,
        deny_terms: Optional[Sequence[str]] = None,
    ) -> None:
        self.backend = backend
        self._deny_terms = list(deny_terms or [])
        custom = redact or (lambda text: text)
        # Even a caller-provided secret scrubber still goes through the
        # deterministic path/IP/credential gate.
        self._redact = lambda text: redact_text(
            custom(text), deny_terms=self._deny_terms
        ).clean_text

    def _safe(self, value: Any, limit: int = 240) -> str:
        return self._redact(_clip(value, limit))

    async def scan(
        self,
        *,
        window_days: int = 30,
        limit: int = 500,
        target_profile_id: str = "evolved",
        max_evidence_per_tool: int = 3,
    ) -> ForensicsReport:
        days = max(1, min(365, int(window_days)))
        cap = max(1, min(2000, int(limit)))
        since = time.time() - days * 86400
        works = await self.backend.list_work_history(since_ts=since, limit=cap)
        feedback = await self.backend.list_feedback(since_ts=since, limit=cap)
        skills = await self.backend.list_skills(status=None, limit=cap)

        aggregates: Dict[str, ToolAggregate] = {}
        evidence: Dict[str, List[Dict[str, Any]]] = {}
        output_dirs: Dict[str, int] = {}
        for work in works:
            for step in _parse_trace(work.trace_json):
                name = _tool_name(step)
                if not name:
                    continue
                agg = aggregates.setdefault(name, ToolAggregate(name))
                status = _tool_status(step)
                args = _arguments(step)
                agg.calls += 1
                if status == "ok":
                    agg.success += 1
                else:
                    agg.failures += 1
                    if status == "blocked":
                        agg.blocked += 1
                    preview = self._safe(
                        step.get("output_preview") or step.get("summary") or ""
                    )
                    if preview and preview not in agg.error_previews:
                        if len(agg.error_previews) < 10:
                            agg.error_previews.append(preview)
                    if preview:
                        signature = preview[:80]
                        if (
                            signature in agg.error_types
                            or len(agg.error_types) < 50
                        ):
                            agg.error_types[signature] = (
                                agg.error_types.get(signature, 0) + 1
                            )
                    bucket = evidence.setdefault(name, [])
                    if len(bucket) < max_evidence_per_tool:
                        bucket.append(
                            {
                                "turn_id": work.turn_id,
                                "step": step.get("step"),
                                "status": status,
                                "arguments": self._safe(
                                    json.dumps(args, ensure_ascii=False, sort_keys=True),
                                    320,
                                ),
                                "preview": preview,
                            }
                        )
                directory = _output_dir(args)
                if directory:
                    key = self._safe(directory, 200)
                    if key in output_dirs or len(output_dirs) < 200:
                        output_dirs[key] = output_dirs.get(key, 0) + 1

        proposals: List[EvolutionProposal] = []
        for name, agg in sorted(
            aggregates.items(), key=lambda item: item[1].calls, reverse=True
        ):
            if agg.failures < 3 and not (
                agg.calls >= 4 and agg.failure_rate >= 0.4
            ):
                continue
            proposals.append(
                EvolutionProposal(
                    proposal_id=_stable_id("profile_patch", name, target_profile_id),
                    kind="profile_patch",
                    title=f"为 `{name}` 增加失败前置约束",
                    rationale=(
                        f"近 {days} 天 `{name}` 调用 {agg.calls} 次，"
                        f"失败/拦截 {agg.failures} 次（{agg.failure_rate:.0%}）。"
                        "建议把重复失败模式固化为 WorkerProfile 的提示与验收条款。"
                    ),
                    target_profile_id=target_profile_id,
                    components={
                        "instructions": {
                            "append_worker_prompt": (
                                f"调用 {name} 前先核对必填参数、路径授权与前置条件；"
                                "同一调用失败两次后停止重试，改用其他工具或向用户澄清。"
                            )
                        },
                        "verifier": {
                            "acceptance_criteria": [
                                f"不得声称 {name} 成功，除非执行轨迹中存在 ok 结果"
                            ]
                        },
                    },
                    evidence=list(evidence.get(name, [])),
                    confidence=min(0.9, 0.45 + agg.failure_rate * 0.5),
                )
            )

        clusters = self._negative_feedback_clusters(feedback)
        for cluster in clusters:
            if cluster["count"] < 3:
                continue
            key = cluster["key"]
            proposals.append(
                EvolutionProposal(
                    proposal_id=_stable_id(
                        "profile_patch", "feedback", key, target_profile_id
                    ),
                    kind="profile_patch",
                    title="为反复点踩的请求补充执行约束",
                    rationale=(
                        f"近 {days} 天有 {cluster['count']} 条相似请求被点踩。"
                        "建议先核对用户真实意图与交付边界，再执行写入。"
                    ),
                    target_profile_id=target_profile_id,
                    components={
                        "instructions": {
                            "append_worker_prompt": (
                                "遇到与历史点踩簇相似的请求时，先复述目标与不可改变的原件，"
                                "每一步写入前确认输出目录；不确定时先 ask_user。"
                            )
                        },
                        "verifier": {
                            "acceptance_criteria": [
                                "最终回复必须逐条对应用户原始约束，未完成项需明示"
                            ]
                        },
                    },
                    evidence=cluster["evidence"],
                    confidence=min(0.85, 0.4 + 0.1 * cluster["count"]),
                )
            )

        proposals.extend(self._skill_proposals(skills))
        report = ForensicsReport(
            window_days=days,
            sampled_work=len(works),
            sampled_feedback=len(feedback),
            sampled_skills=len(skills),
            tool_stats=[
                agg
                for agg in sorted(
                    aggregates.values(), key=lambda item: item.calls, reverse=True
                )
            ],
            frequent_output_dirs=[
                {"directory": key, "count": count}
                for key, count in sorted(
                    output_dirs.items(), key=lambda item: item[1], reverse=True
                )[:8]
            ],
            negative_feedback_clusters=clusters,
            proposals=proposals,
        )
        return report

    def _negative_feedback_clusters(self, feedback: Iterable[Any]) -> List[Dict[str, Any]]:
        clusters: Dict[str, Dict[str, Any]] = {}
        for record in feedback:
            if str(getattr(record, "rating", "")) != "down":
                continue
            prompt = _clip(getattr(record, "prompt", ""), 80)
            if not prompt:
                continue
            key = re.sub(r"\d+", "#", prompt.lower())
            key = re.sub(r"\s+", " ", key).strip()
            cluster = clusters.setdefault(
                key,
                {
                    "key": key,
                    "label": self._safe(prompt, 80),
                    "count": 0,
                    "evidence": [],
                },
            )
            cluster["count"] += 1
            if len(cluster["evidence"]) < 3:
                cluster["evidence"].append(
                    {
                        "turn_id": str(getattr(record, "turn_id", "")),
                        "prompt": self._safe(prompt, 160),
                        "answer": self._safe(getattr(record, "answer", ""), 200),
                        "rating": "down",
                    }
                )
        return sorted(
            clusters.values(), key=lambda item: item["count"], reverse=True
        )

    def _skill_proposals(self, skills: Iterable[Any]) -> List[EvolutionProposal]:
        proposals: List[EvolutionProposal] = []
        procedures: Dict[Tuple[str, ...], List[Any]] = {}
        for skill in skills:
            uses = int(getattr(skill, "success_count", 0)) + int(
                getattr(skill, "failure_count", 0)
            )
            failures = int(getattr(skill, "failure_count", 0))
            status = str(getattr(skill, "status", "active"))
            if (uses >= 4 and failures / uses >= 0.6) or status == "cold":
                proposals.append(
                    EvolutionProposal(
                        proposal_id=_stable_id(
                            "skill_retire", str(getattr(skill, "skill_id", ""))
                        ),
                        kind="skill_retire",
                        title=f"淘汰低效技能《{getattr(skill, 'name', '')}》",
                        rationale=(
                            f"该技能累计命中 {uses} 次、失败 {failures} 次，"
                            f"当前状态 {status}；建议从热召回中移除并保留证据。"
                        ),
                        skill_ids=[str(getattr(skill, "skill_id", ""))],
                        evidence=[
                            {
                                "skill_id": str(getattr(skill, "skill_id", "")),
                                "success_count": int(
                                    getattr(skill, "success_count", 0)
                                ),
                                "failure_count": failures,
                                "last_used_at": float(
                                    getattr(skill, "last_used_at", 0.0)
                                ),
                            }
                        ],
                        confidence=0.7,
                    )
                )
            if str(getattr(skill, "kind", "procedure")) != "procedure":
                continue
            trigger = _clip(getattr(skill, "trigger_intent", ""), 60).lower()
            if not trigger:
                continue
            tags = tuple(
                sorted(
                    str(tag).lower()
                    for tag in (getattr(skill, "pack_tags", None) or [])
                )
            )
            procedures.setdefault((trigger, *tags), []).append(skill)

        for (trigger, *_tags), group in procedures.items():
            if len(group) < 2:
                continue
            ids = [str(getattr(item, "skill_id", "")) for item in group]
            proposals.append(
                EvolutionProposal(
                    proposal_id=_stable_id("skill_merge", *ids),
                    kind="skill_merge",
                    title=f"合并触发条件重复的 {len(group)} 条技能",
                    rationale=(
                        f"这些技能共享触发意图“{self._safe(trigger, 60)}”，"
                        "建议合并为一条步骤更完整、失败证据更集中的技能。"
                    ),
                    skill_ids=ids,
                    evidence=[
                        {
                            "skill_id": str(getattr(item, "skill_id", "")),
                            "name": str(getattr(item, "name", "")),
                            "success_count": int(
                                getattr(item, "success_count", 0)
                            ),
                            "failure_count": int(
                                getattr(item, "failure_count", 0)
                            ),
                        }
                        for item in group[:5]
                    ],
                    confidence=0.5,
                )
            )
        return proposals

    def apply_profile_proposal(
        self,
        store: Any,
        proposal: EvolutionProposal,
        *,
        name: str = "",
        description: str = "",
    ) -> Any:
        """Persist a profile proposal only after explicit human approval."""
        if proposal.kind != "profile_patch":
            raise ValueError("只有 profile_patch 提案可以直接落盘")
        target = str(proposal.target_profile_id or "").strip()
        if not target:
            raise ValueError("profile_patch 缺少 target_profile_id")
        clean = validate_components(proposal.components)
        existing = None
        try:
            existing = store.load(target)
        except Exception:
            existing = None
        components = _deep_merge(
            existing.components if existing is not None else {}, clean
        )
        return store.save_profile(
            target,
            components,
            name=name or (existing.name if existing is not None else target),
            description=description
            or (existing.description if existing is not None else ""),
            version=(existing.version + 1) if existing is not None else 1,
        )


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged
