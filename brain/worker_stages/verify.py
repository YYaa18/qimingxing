from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from brain.llm_router import LLMUsage
from brain.memory.models import BackgroundTaskRecord
from brain.skills.profile_merge import ProfileProjection
from brain.tools.base import ToolExecutionContext, finish_trace_span, trace_metrics
from brain.tools.executor import ToolExecutor, network_restricted_router
from brain.tools.registry import ToolRegistry
from brain.worker import (
    WorkerMandate,
    extract_required_output_paths,
    path_within,
    worker_budget_rejection,
)
from brain.worker_bundle import (
    artifact_state,
    describe_deliverable_disk_state,
    verify_rework_disk_change,
)
from brain.worker_plan import WorkerPlan
from brain.worker_stages.formatting import build_rework_messages
from brain.worker_stages.outcome import (
    VerificationStatus,
    classify_execution_stop,
    collect_credible_evidence,
    redact_and_clip,
)
from brain.worker_verifier import SemanticVerdict
from brain.workers.spec import WorkerSpec

logger = logging.getLogger("qimingxing.worker.stages.verify")

def _strict_json_equal(expected: Any, actual: Any) -> bool:
    """Strict JSON equality preserving types (e.g. bool != int, int != float)."""
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, dict):
        if set(expected.keys()) != set(actual.keys()):
            return False
        return all(_strict_json_equal(expected[k], actual[k]) for k in expected)
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return False
        return all(_strict_json_equal(a, b) for a, b in zip(expected, actual))
    return expected == actual


def _extract_single_literal_json(goal_prompt: str) -> Optional[Any]:
    """Parse a single syntactically valid JSON object/array embedded in goal_prompt.

    Used strictly for structured extraction (never to guess user intent on its own).
    """
    text = str(goal_prompt or "")
    decoder = json.JSONDecoder()
    found: List[Any] = []
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch in ("{", "["):
            try:
                value, end_idx = decoder.raw_decode(text, idx)
                if isinstance(value, (dict, list)):
                    found.append(value)
                    idx = end_idx
                    continue
            except Exception:
                pass
        idx += 1
    if len(found) != 1:
        return None
    return found[0]


def _normalize_coverage(raw: Any) -> str:
    """Normalize coverage identically across pre-structured contracts and DecisionRouter.

    Missing, empty, or invalid values ALWAYS resolve to `unknown` (never `full`).
    """
    val = str(raw or "").strip().lower()
    return val if val in ("full", "partial", "unknown") else "unknown"


def _decision_goal_char_budget(decision_router: Any) -> int:
    profile = getattr(decision_router, "profile", None) if decision_router is not None else None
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
        return 32_000
    return max(1_000, int(tokens * 1.5))


def _decision_router_budget_rejection(
    mandate: WorkerMandate,
    usages: List[LLMUsage],
    decision_router: Any,
    llm_router: Any = None,
) -> Optional[str]:
    """Validate budget against the ACTUAL DecisionRouter profile and its fast_utility fallback."""
    # 1. Check aggregate spent budget first.
    spent_rej = worker_budget_rejection(mandate, usages, profile=None)
    if spent_rej:
        return spent_rej

    # 2. Check the actual DecisionRouter slot profile (NOT the Critic profile!).
    decision_profile = getattr(decision_router, "profile", None)
    if decision_profile is not None:
        rej = worker_budget_rejection(mandate, usages, profile=decision_profile)
        if rej:
            return rej

    # 3. Under zero-cost mandate (max_cost_cny == 0), also ensure automatic
    # fast_utility fallback cannot invoke a remote paid model.
    if max(0.0, float(mandate.max_cost_cny)) == 0.0:
        dr_cfg = getattr(decision_router, "config", None)
        fallback_profile = None
        if dr_cfg is not None and hasattr(dr_cfg, "resolve_slot_profile"):
            try:
                fallback_profile = dr_cfg.resolve_slot_profile("fast_utility")
            except Exception:
                fallback_profile = None
        if fallback_profile is None and llm_router is not None and hasattr(llm_router, "get_profile"):
            try:
                fallback_profile = llm_router.get_profile("@slot:fast_utility")
            except Exception:
                try:
                    fallback_profile = llm_router.get_profile(None)
                except Exception:
                    fallback_profile = None
        if fallback_profile is not None:
            fb_rej = worker_budget_rejection(mandate, usages, profile=fallback_profile)
            if fb_rej:
                return fb_rej

    return None


def _normalize_prestructured_contract(
    raw_contract: Any,
) -> Optional[Dict[str, Any]]:
    """Validate an explicit structured verification_contract from caller/Planner."""
    if not isinstance(raw_contract, dict):
        return None
    mode = str(raw_contract.get("mode") or "").strip().lower()
    if mode not in ("verbatim_json", "transform", "semantic"):
        return None
    coverage = _normalize_coverage(raw_contract.get("coverage"))
    contract_task_id = str(raw_contract.get("task_id") or "").strip()
    if mode != "verbatim_json":
        return {
            "mode": mode,
            "source": "structured_contract",
            "coverage": "unknown",
            "task_id": contract_task_id,
            "targets": [],
        }
    raw_targets = raw_contract.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        return None
    targets: List[Dict[str, Any]] = []
    for item in raw_targets:
        if not isinstance(item, dict) or "expected_json" not in item:
            return None
        path_str = str(item.get("path") or "").strip()
        targets.append(
            {
                "path": path_str,
                "expected_json": item["expected_json"],
            }
        )
    return {
        "mode": "verbatim_json",
        "source": "structured_contract",
        "coverage": coverage,
        "task_id": contract_task_id,
        "targets": targets,
    }


async def resolve_verification_contract(
    *,
    goal_prompt: str,
    checkpoint: Dict[str, Any],
    mandate: WorkerMandate,
    artifact_paths: List[str],
    decision_router: Any,
    is_mock: bool,
    usages: List[LLMUsage],
    record: BackgroundTaskRecord,
    record_bg_usage: Callable[..., Awaitable[None]],
    llm_router: Any = None,
    resolve_phase_profile: Optional[Callable[[str], Optional[str]]] = None,
) -> Dict[str, Any]:
    """Resolve a structured verification contract without natural-language heuristics.

    1. Reuse an explicit trusted `checkpoint["verification_contract"]` if provided.
    2. Otherwise, if `decision_router` is available, budget allows, and a literal
       JSON payload is present in `goal_prompt`, ask `decision_router` in ONE
       request to classify both:
       - `json_role` (`options`: verbatim_target | input | example | transform_target | uncertain)
       - `deterministic_coverage` (`options`: full | partial | unknown)
    3. Never default `deterministic_coverage` to `full` when absent or uncertain.
    """
    existing = _normalize_prestructured_contract(
        (checkpoint or {}).get("verification_contract")
    )
    if existing is not None:
        return existing

    if (
        is_mock
        or decision_router is None
        or not getattr(decision_router, "available", False)
    ):
        return {"mode": "semantic", "source": "none", "coverage": "unknown", "targets": []}

    embedded_json = _extract_single_literal_json(goal_prompt)
    if embedded_json is None:
        return {"mode": "semantic", "source": "none", "coverage": "unknown", "targets": []}

    # Respect existing Worker cost budget against the ACTUAL DecisionRouter profile
    # (and its fast_utility fallback under max_cost_cny=0), NOT the Critic profile.
    budget_reason = _decision_router_budget_rejection(
        mandate, usages, decision_router, llm_router=llm_router
    )
    if budget_reason:
        logger.info(
            "DecisionRouter json_role skipped for %s due to budget: %s",
            getattr(record, "task_id", ""),
            budget_reason,
        )
        return {
            "mode": "semantic",
            "source": "budget_skipped",
            "coverage": "unknown",
            "targets": [],
        }

    required_outputs = (
        extract_required_output_paths(goal_prompt, mandate.writable_paths)
        if goal_prompt and mandate.writable_paths
        else []
    )
    goal_full = str(goal_prompt or "")
    goal_budget = _decision_goal_char_budget(decision_router)
    goal_truncated = len(goal_full) > goal_budget
    goal_for_decision = goal_full if not goal_truncated else goal_full[:goal_budget]
    try:
        answers, usage, backend = await decision_router.decide(
            state={
                "goal": goal_for_decision,
                "goal_truncated": goal_truncated,
                "embedded_json": embedded_json,
                "required_outputs": required_outputs,
            },
            questions={
                "json_role": {
                    "type": "choice",
                    "options": [
                        "verbatim_target",
                        "input",
                        "example",
                        "transform_target",
                        "uncertain",
                    ],
                    "question": (
                        "Classify the role of embedded_json in the user's goal: "
                        "is it a verbatim_target to save unchanged, or an input/example/"
                        "transform_target/uncertain?"
                    ),
                },
                "deterministic_coverage": {
                    "type": "choice",
                    "options": ["full", "partial", "unknown"],
                    "question": (
                        "If the target JSON file matches embedded_json verbatim, does that "
                        "alone cover ALL requirements in the user's goal (full), only part "
                        "with other explanations/deliverables still required (partial), or "
                        "is it uncertain (unknown)?"
                    ),
                },
            },
            timeout_sec=2.0,
        )
        if (
            usage is not None
            and (
                int(getattr(usage, "prompt_tokens", 0) or 0)
                + int(getattr(usage, "completion_tokens", 0) or 0)
                > 0
                or float(getattr(usage, "estimated_cost_cny", 0.0) or 0.0) > 0.0
            )
        ):
            if not any(existing is usage for existing in usages):
                usages.append(usage)
            await record_bg_usage(
                record.source_session_id,
                record.task_id,
                [usage],
                slot="decision",
            )
        if backend != "fast_utility":
            role_ans = answers.get("json_role")
            role_val = str(
                getattr(role_ans, "choice", None)
                or getattr(role_ans, "value", None)
                or ""
            ).strip().lower()
            cov_ans = answers.get("deterministic_coverage")
            cov_raw = (
                getattr(cov_ans, "choice", None)
                or getattr(cov_ans, "value", None)
                or ""
            )
            # Never default missing/unknown coverage to "full", and NEVER allow
            # "full" when the goal was truncated before reaching DecisionRouter.
            coverage = "unknown" if goal_truncated else _normalize_coverage(cov_raw)
            if role_val == "verbatim_target":
                json_reqs = [
                    p for p in required_outputs if Path(p).suffix.lower() == ".json"
                ]
                targets = [
                    {"path": p, "expected_json": embedded_json}
                    for p in (json_reqs or [""])
                ]
                return {
                    "mode": "verbatim_json",
                    "source": "decision_router",
                    "coverage": coverage,
                    "task_id": str(getattr(record, "task_id", "")),
                    "targets": targets,
                }
            if role_val in ("input", "example", "transform_target"):
                return {
                    "mode": "transform",
                    "source": "decision_router",
                    "coverage": "unknown",
                    "targets": [],
                }
    except Exception as exc:
        logger.debug("DecisionRouter json_role classification unavailable: %s", exc)

    return {"mode": "semantic", "source": "none", "coverage": "unknown", "targets": []}


def verify_structured_json_contract(
    *,
    contract: Dict[str, Any],
    artifact_paths: List[str],
    mandate: WorkerMandate,
    goal_prompt: str,
    task_id: str = "",
) -> tuple[bool, bool, List[str]]:
    """Layer-1 hard check for a resolved verbatim_json contract bound to this task.

    Enforces:
    - Task ID match when contract carries `task_id` (rejects cross-task stale contracts).
    - Authorized scope (`mandate.writable_paths`) BEFORE reading any file on disk.
    - Current-run artifact binding (target must be produced in this run, not a stale file).
    - User-goal alignment (target must match `required_outputs` and cover all required JSON outputs).
    - Strict type & nested value equality (`_strict_json_equal`).
    """
    if contract.get("mode") != "verbatim_json":
        return False, False, []
    targets = contract.get("targets") or []
    if not targets:
        return False, False, []

    contract_tid = str(contract.get("task_id") or "").strip()
    if contract_tid and task_id and contract_tid != task_id:
        return True, False, [f"验收契约绑定任务不一致（契约={contract_tid}，当前={task_id}）"]

    valid_files, _, _ = collect_credible_evidence([], artifact_paths)
    produced_resolved = {
        str(Path(p).expanduser().resolve()) for p in valid_files
    }
    required_outputs = (
        [
            str(Path(p).expanduser().resolve())
            for p in extract_required_output_paths(goal_prompt, mandate.writable_paths)
        ]
        if goal_prompt and mandate.writable_paths
        else []
    )
    required_json_set = {
        p for p in required_outputs if Path(p).suffix.lower() == ".json"
    }
    authorized_roots = [
        str(Path(r).expanduser().resolve())
        for r in (mandate.writable_paths or [])
        if str(r or "").strip()
    ]
    fallback_json_files = [
        p
        for p in (required_outputs or list(produced_resolved))
        if Path(p).suffix.lower() == ".json"
    ]

    issues: List[str] = []
    verified_paths: set[str] = set()
    for target in targets:
        expected = target["expected_json"]
        raw_path = str(target.get("path") or "").strip()
        candidate_paths = [raw_path] if raw_path else fallback_json_files
        if not candidate_paths:
            issues.append("未找到与字面 JSON 契约对应的目标 JSON 文件")
            continue
        for cand in candidate_paths:
            try:
                resolved = str(Path(cand).expanduser().resolve())
            except OSError:
                issues.append(f"验收契约目标路径无效：{cand}")
                continue
            if authorized_roots and not path_within(resolved, authorized_roots):
                issues.append(f"验收契约目标路径超出当前任务授权范围：{Path(resolved).name}")
                continue
            if required_json_set and resolved not in required_json_set:
                issues.append(
                    f"验收契约目标路径与用户要求目标不一致：{Path(resolved).name}"
                )
                continue
            if resolved not in produced_resolved:
                issues.append(
                    f"验收契约目标文件未由本轮任务产出（拒绝使用旧文件作为证据）：{Path(resolved).name}"
                )
                continue
            path = Path(resolved)
            if not path.is_file():
                issues.append(f"目标 JSON 文件不存在：{path.name}")
                continue
            try:
                actual = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                issues.append(f"目标 JSON 无法解析：{path.name} ({type(exc).__name__})")
                continue
            if _strict_json_equal(expected, actual):
                verified_paths.add(resolved)
            else:
                issues.append(
                    f"目标 JSON 内容或字段类型与指定字面值不一致：{path.name}"
                )

    uncovered_required = sorted(required_json_set - verified_paths)
    if uncovered_required:
        names = "、".join(Path(p).name for p in uncovered_required[:4])
        issues.append(f"验收契约未覆盖全部必需目标文件：{names}")

    if verified_paths and not issues:
        return True, True, []
    return True, False, issues or ["目标 JSON 内容或字段类型与指定字面值不一致"]


def should_run_semantic_verification(
    *,
    goal_prompt: str,
    acceptance_criteria: List[str],
    artifact_paths: List[str],
    mandate: WorkerMandate,
    plan: Optional[WorkerPlan],
    worker_spec: Optional[WorkerSpec],
    literal_json_verified: bool = False,
    contract_coverage: str = "unknown",
) -> tuple[bool, str]:
    """Evidence-based decision on whether model semantic verification is needed.

    Zero natural-language heuristics and no WorkerSpec exemption: skips semantic
    Critic ONLY when an explicit structured contract (caller/Planner/DecisionRouter)
    was deterministically verified on disk, explicitly covers ALL requirements
    (`contract_coverage == "full"`), and no extra semantic criteria exist.
    """
    if acceptance_criteria:
        return True, "explicit_acceptance_criteria"
    if plan is not None and len(getattr(plan, "milestones", []) or []) > 1:
        return True, "multi_milestone_plan"

    valid_files, _, _ = collect_credible_evidence([], artifact_paths)
    required_outputs = (
        extract_required_output_paths(goal_prompt, mandate.writable_paths)
        if goal_prompt and mandate.writable_paths
        else []
    )
    if required_outputs and not all(
        any(p == req for p in valid_files) for req in required_outputs
    ):
        return True, "required_outputs_incomplete"

    if literal_json_verified and contract_coverage == "full":
        return False, "structured_contract_full_coverage_verified"

    return True, "semantic_evidence_required"


@dataclass
class VerifyStageResult:
    summary_text: str
    verify_ok: bool
    verify_issues: List[str] = field(default_factory=list)
    artifact_paths: List[str] = field(default_factory=list)
    rework_done: bool = False
    rework_usages: List[LLMUsage] = field(default_factory=list)
    phase_routing_used: bool = False
    exec_usage_slot: str = "worker"
    checkpoint: Dict[str, Any] = field(default_factory=dict)
    verification_status: VerificationStatus = "passed"
    stop_reason: str = "completed"
    verification_rounds: List[Dict[str, Any]] = field(default_factory=list)
    semantic_error: str = ""


async def run_verify_and_rework_stage(
    *,
    record: BackgroundTaskRecord,
    messages: List[Dict[str, Any]],
    summary_text: str,
    trace_steps: List[Any],
    mandate: WorkerMandate,
    plan: Optional[WorkerPlan],
    profile_projection: Optional[ProfileProjection],
    worker_spec: Optional[WorkerSpec],
    executor: ToolExecutor,
    sub_registry: ToolRegistry,
    ctx: ToolExecutionContext,
    usages: List[LLMUsage],
    progress_state: Dict[str, Any],
    checkpoint: Dict[str, Any],
    max_steps: int,
    timeout_sec: int,
    usage_slot: str,
    exec_usage_slot: str,
    phase_routing_used: bool,
    config: Any,
    backend: Any,
    llm_router: Any,
    decision_router: Any,
    ticket_store: Any,
    trace_query_service: Any,
    trace_id: str,
    is_mock: bool,
    resolve_phase_profile: Callable[[str], Optional[str]],
    collect_artifact_paths: Callable[[], Awaitable[List[str]]],
    checkpoint_with: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
    emit_status: Callable[[BackgroundTaskRecord], Awaitable[None]],
    record_bg_usage: Callable[..., Awaitable[None]],
    start_span: Callable[..., Any],
    trace_context_fn: Callable[[], Dict[str, Any]],
    verify_delivery_fn: Callable[..., tuple[bool, List[str]]],
    verify_semantic_fn: Callable[..., Awaitable[SemanticVerdict]],
    max_context_tokens: Optional[int] = None,
    soft_compact_tokens: Optional[int] = None,
    warm_messages: Optional[List[Dict[str, Any]]] = None,
    exec_profile_name: Optional[str] = None,
    budget_manager: Any = None,
    model_policy: Any = None,
    progress_tracker: Any = None,
    update_task_fn: Optional[Callable[..., Awaitable[Optional[BackgroundTaskRecord]]]] = None,
    check_lease_fn: Optional[Callable[[], Awaitable[bool]]] = None,
    verified_outputs: Optional[Dict[str, bytes]] = None,
    experience_candidates: Optional[List[Dict[str, Any]]] = None,
    team_review: Optional[Callable[..., Awaitable[Any]]] = None,
) -> VerifyStageResult:
    """Two-layer pre-delivery verification (deterministic + semantic Critic) with bounded rework."""
    task_id = record.task_id
    rework_usages: List[LLMUsage] = []
    rework_done = False
    _update_task = update_task_fn or backend.update_background_task

    async def _lease_active() -> bool:
        if not callable(check_lease_fn):
            return True
        try:
            return bool(await check_lease_fn())
        except Exception:
            return False

    async def _record_bg_usage_tracked(
        session_id: str,
        tid: str,
        items: List[LLMUsage],
        *,
        slot: str = "worker",
    ) -> None:
        if not items:
            return
        if budget_manager is not None:
            to_persist: List[LLMUsage] = []
            seen_local: set[int] = set()
            for item in items:
                if item is None:
                    continue
                uid = id(item)
                if uid in seen_local:
                    continue
                seen_local.add(uid)
                budget_manager.record_usage(item, slot=slot, usage_collector=usages)
                if uid not in budget_manager._persisted_usage_ids:
                    to_persist.append(item)
            if not to_persist:
                return
            await record_bg_usage(session_id, tid, to_persist, slot=slot)
            budget_manager.mark_persisted(to_persist)
        else:
            await record_bg_usage(session_id, tid, items, slot=slot)
    active_warm_messages: Optional[List[Dict[str, Any]]] = (
        [dict(m) for m in warm_messages]
        if warm_messages and len(warm_messages) >= len(messages)
        else None
    )

    def _run_verify_delivery(summary: str, paths: List[str]) -> tuple[bool, List[str]]:
        kwargs: Dict[str, Any] = {
            "summary": summary,
            "artifact_paths": paths,
            "mandate": mandate,
        }
        try:
            sig = inspect.signature(verify_delivery_fn)
            if "goal_prompt" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            ):
                kwargs["goal_prompt"] = record.goal_prompt
        except (TypeError, ValueError):
            pass
        return verify_delivery_fn(**kwargs)

    raw_init_obs = checkpoint.get("data_presentation_obligations")
    open_pres_obligations: Optional[Dict[str, Any]] = (
        dict(raw_init_obs)
        if isinstance(raw_init_obs, dict)
        and (
            not raw_init_obs.get("task_id")
            or str(raw_init_obs.get("task_id")) == task_id
        )
        and isinstance(raw_init_obs.get("checks"), list)
        and len(raw_init_obs.get("checks") or []) > 0
        else None
    )

    async def _apply_data_presentation_audit(
        *, refresh_from_db: bool = False
    ) -> tuple[bool, List[str], Optional[Dict[str, Any]]]:
        """Run deterministic data presentation audit consistently on initial & rework rounds (P0-1, P1-3, R3-P0)."""
        nonlocal open_pres_obligations
        pres_source: Dict[str, Any] = dict(checkpoint)
        if refresh_from_db:
            try:
                latest_task = await backend.get_background_task(task_id)
                if latest_task is not None and isinstance(latest_task.checkpoint, dict):
                    # Use DB checkpoint as authoritative for refreshed presentation evidence so
                    # deleted keys or nullified metrics cannot fall back to stale in-memory data.
                    pres_source = dict(latest_task.checkpoint)
            except Exception:
                pass

        had_prior_obligations = bool(
            open_pres_obligations
            and isinstance(open_pres_obligations.get("checks"), list)
            and open_pres_obligations.get("checks")
        )
        has_metrics_key = "data_presentation_metrics" in pres_source
        if not has_metrics_key and not had_prior_obligations:
            return True, [], None

        raw_pres_metrics = pres_source.get("data_presentation_metrics")
        # If no prior obligation and value is absent/None (not even a dict), only audit if explicitly provided
        if not had_prior_obligations and not isinstance(raw_pres_metrics, dict):
            return True, [], None

        from brain.worker_stages.progress import (
            audit_data_presentation_evidence,
            is_target_change_authorized,
        )

        current_draft_ref = pres_source.get("data_presentation_draft_ref")
        current_draft_str = str(current_draft_ref or "").strip()
        prior_target_str = (
            str(open_pres_obligations.get("target_draft_ref") or "").strip()
            if isinstance(open_pres_obligations, dict)
            else ""
        )
        authorized_target_change = is_target_change_authorized(
            pres_source,
            task_id=task_id,
            prior_target_ref=prior_target_str,
            current_draft_ref=current_draft_str,
        )

        pres_audit = audit_data_presentation_evidence(
            metrics=raw_pres_metrics,
            draft_ref=current_draft_ref,
            rendered_verified=(
                pres_source.get("data_presentation_rendered_verified") is True
            ),
            task_id=task_id,
            prior_obligations=open_pres_obligations,
            authorized_target_change=authorized_target_change,
        )
        next_obs = pres_audit.get("obligations")
        audit_payload = {k: v for k, v in pres_audit.items() if k != "obligations"}
        checkpoint["data_presentation_audit"] = audit_payload
        if isinstance(next_obs, dict) and next_obs.get("checks"):
            open_pres_obligations = dict(next_obs)
            checkpoint["data_presentation_obligations"] = dict(next_obs)
        else:
            open_pres_obligations = None
            checkpoint["data_presentation_obligations"] = None

        if progress_tracker is not None:
            if audit_payload.get("grounding_status") == "passed":
                for g in list(getattr(progress_tracker, "gaps", ()) or ()):
                    gcode = str(g.get("code") or "")
                    if gcode.startswith("presentation:"):
                        progress_tracker.resolve_gap(code=gcode)
            elif audit_payload.get("unresolved_checks"):
                t_ref = str(audit_payload.get("target_draft_ref") or current_draft_str)
                iss_list = list(audit_payload.get("issues") or [])
                for idx_c, cid in enumerate(audit_payload.get("unresolved_checks") or []):
                    summ = iss_list[idx_c] if idx_c < len(iss_list) else (iss_list[0] if iss_list else str(cid))
                    progress_tracker.add_gap(
                        code=f"presentation:{cid}",
                        summary=summ,
                        target_ref=t_ref,
                        redactor=getattr(config, "redact_secrets", None),
                    )

        if audit_payload["data_grounded_ok"] is False:
            return False, list(audit_payload["issues"]), audit_payload
        if had_prior_obligations and audit_payload["data_grounded_ok"] is not True:
            return False, list(audit_payload["issues"]), audit_payload
        return True, [], audit_payload

    artifact_paths = await collect_artifact_paths()
    pre_rework_state = artifact_state(artifact_paths)
    verify_ok, verify_issues = _run_verify_delivery(summary_text, artifact_paths)
    pres_ok, pres_issues, _ = await _apply_data_presentation_audit(refresh_from_db=False)
    if not pres_ok:
        verify_ok = False
        for iss in pres_issues:
            if iss not in verify_issues:
                verify_issues.append(iss)
    contract_decision_router = decision_router
    if (
        contract_decision_router is not None
        and budget_manager is not None
        and budget_manager.mode == "adaptive"
        and budget_manager.budget_rejection(
            profile=getattr(contract_decision_router, "profile", None)
        )
    ):
        contract_decision_router = None
    verification_contract = await resolve_verification_contract(
        goal_prompt=record.goal_prompt,
        checkpoint=checkpoint,
        mandate=mandate,
        artifact_paths=artifact_paths,
        decision_router=contract_decision_router,
        is_mock=is_mock,
        usages=usages,
        record=record,
        record_bg_usage=_record_bg_usage_tracked,
        llm_router=llm_router,
        resolve_phase_profile=resolve_phase_profile,
    )
    has_literal_contract, literal_matched, literal_issues = (
        verify_structured_json_contract(
            contract=verification_contract,
            artifact_paths=artifact_paths,
            mandate=mandate,
            goal_prompt=record.goal_prompt,
            task_id=task_id,
        )
    )
    if has_literal_contract and not literal_matched:
        verify_ok = False
        verify_issues.extend(literal_issues)
    acceptance_criteria = list(plan.acceptance_criteria) if plan is not None else []
    if profile_projection is not None:
        for criterion in profile_projection.verifier_criteria:
            if criterion not in acceptance_criteria:
                acceptance_criteria.append(criterion)
    if worker_spec is not None:
        spec_ok, spec_issues = worker_spec.verify_output(summary_text)
        if not spec_ok:
            verify_ok = False
            verify_issues.extend(spec_issues)
        for criterion in worker_spec.effective_acceptance_criteria():
            if criterion not in acceptance_criteria:
                acceptance_criteria.append(criterion)

    redactor = getattr(config, "redact_secrets", None)
    verification_rounds: List[Dict[str, Any]] = []
    rework_stop_reason = "completed"
    semantic_error = ""

    def _emit_verifier(
        passed: bool,
        issues: List[str],
        *,
        component: str = "verifier:deterministic",
        usage: Any = None,
        verification_status: VerificationStatus = "passed",
    ) -> None:
        is_unverified = verification_status == "unverified"
        summary_label = (
            "交付验收通过"
            if passed
            else ("交付验收不可用（未验证）" if is_unverified else "交付验收未通过")
        )
        pitfall = (
            None
            if passed
            else ("VERIFIER_UNAVAILABLE" if is_unverified else "VERIFIER_REJECT")
        )
        handle = start_span(
            phase="verify",
            component=component,
            summary=summary_label,
            output_preview="; ".join(issues[:5]),
        )
        finish_trace_span(
            config,
            handle,
            outcome="ok" if passed else "error",
            summary=summary_label,
            output_preview="; ".join(issues[:5]),
            pitfall_code=pitfall,
            metrics=trace_metrics(
                usage,
                rework_count=int(checkpoint.get("rework_count") or 0),
                verification_status=verification_status,
            ),
        )

    def _remaining_wall_sec() -> Optional[float]:
        if budget_manager is not None and budget_manager.mode == "adaptive":
            return budget_manager.remaining_wall_sec()
        started = float(getattr(record, "started_at", 0.0) or 0.0)
        if started <= 0 or timeout_sec <= 0:
            return None
        return float(timeout_sec) - (time.time() - started)

    replay_key = "delivery_check" if "delivery_check" in checkpoint else "sqlite_replay"
    replay_contract = checkpoint.get(replay_key)
    if replay_key == "delivery_check" and (replay_contract is None or "sqlite_replay" in checkpoint):
        replay_contract = {}
    replay_result: Dict[str, Any] = {}

    async def _review_render(files: Dict[str, bytes]) -> Dict[str, Any]:
        from . import visual_critic as visual

        if is_mock or not config.background_tasks.critic_enabled:
            return visual.unavailable("独立评审未启用")
        try:
            profile = llm_router.get_profile(visual.PROFILE)
        except (KeyError, ValueError):
            return visual.unavailable("无法解析视觉模型配置")
        if not getattr(profile, "supports_vision", False) or profile.provider == "mock":
            return visual.unavailable("请配置可接收图片的视觉模型")
        if not await _lease_active():
            return visual.unavailable("执行租约已失效")

        async def gate():
            left = _remaining_wall_sec()
            reason = (
                budget_manager.budget_rejection(profile=profile)
                if budget_manager is not None and budget_manager.mode == "adaptive"
                else worker_budget_rejection(mandate, usages, profile=profile)
            )
            if reason or (left is not None and left <= 0):
                return 0, "剩余预算不足"
            if not await _lease_active():
                return 0, "执行租约已失效"
            return min(60.0, left) if left is not None else 60.0, ""

        async def charge(usage):
            nonlocal phase_routing_used, exec_usage_slot
            if budget_manager is not None:
                budget_manager.record_usage(usage, slot="vision_ocr", profile=profile, usage_collector=usages)
            elif not any(u is usage for u in usages):
                usages.append(usage)
            await _record_bg_usage_tracked(record.source_session_id, task_id, [usage], slot="vision_ocr")
            phase_routing_used = True
            if usage_slot == "worker":
                exec_usage_slot = "worker_exec"

        updated = await _update_task(task_id, status="verifying", current_step="正在对照手机和桌面截图进行视觉验收…")
        if updated is None or updated.status != "verifying" or updated.finished_at:
            return visual.unavailable("任务状态未确认")
        await emit_status(updated)
        router = network_restricted_router(llm_router, mandate, visual.PROFILE)
        return await visual.review(files=files, goal=record.goal_prompt, router=router,
                                   redact=redactor or str, on_usage=charge, gate=gate)

    async def _explore(files, spec, inventory):
        from . import exploration, experience
        from .visual_critic import pinned_router

        def unavailable(message):
            return {"status": "unverified", "issue": message, "checks": []}

        async def charge(usage):
            nonlocal phase_routing_used, exec_usage_slot
            if budget_manager is not None:
                budget_manager.record_usage(usage, slot="worker_critic", profile=profile, usage_collector=usages)
            elif not any(u is usage for u in usages):
                usages.append(usage)
            await _record_bg_usage_tracked(record.source_session_id, task_id, [usage], slot="worker_critic")
            phase_routing_used = True
            if usage_slot == "worker":
                exec_usage_slot = "worker_exec"

        if is_mock or not config.background_tasks.critic_enabled or not await _lease_active():
            return unavailable("独立探索不可用或执行租约已失效")
        binding = exploration.binding(task_id, spec)
        key = "interaction_exploration"
        if key in checkpoint:
            stored = checkpoint[key]
            if not isinstance(stored, dict) or any(stored.get(k) != v for k, v in binding.items()):
                return unavailable("探索用例与本任务不匹配")
            cases = stored.get("cases")
            try:
                exploration.validate_cases(cases, spec["interactions"], stored["controls"], stored.get("experience_sources") or {})
            except (ValueError, KeyError, TypeError):
                return unavailable("已保存探索用例无效")
        else:
            profile_ref = resolve_phase_profile("critic")
            profile = llm_router.get_profile(profile_ref)
            reason = (budget_manager.budget_rejection(profile=profile)
                      if budget_manager is not None and budget_manager.mode == "adaptive"
                      else worker_budget_rejection(mandate, usages, profile=profile))
            if reason:
                return unavailable("探索测试预算不足")
            updated = await _update_task(task_id, status="verifying", current_step="正在检查未覆盖的操作和边界条件…")
            if updated is None or updated.status != "verifying" or updated.finished_at:
                return unavailable("任务状态未确认")
            await emit_status(updated)
            left = _remaining_wall_sec()
            if (left is not None and left <= 0) or not await _lease_active():
                return unavailable("探索时间不足或执行租约已失效")
            router = pinned_router(network_restricted_router(llm_router, mandate, profile_ref))
            cases = await exploration.design(
                router, profile_ref, record.goal_prompt, spec, inventory, redactor or str, charge,
                min(left, 60) if left is not None else 60,
                experiences=experience.hints(experience_candidates or []))
            if not cases:
                return unavailable("未收到有效且独立的探索用例")
            controls = {k: {"tag": v["tag"], "options": v.get("options", [])} for k, v in inventory.items()}
            plan_record = {**binding, "cases": cases, "controls": controls}
            if experience_candidates:
                plan_record["experience_sources"] = {c["ref"]: c["source"] for c in experience_candidates}
            if not await _lease_active():
                return unavailable("执行租约已失效")
            cp = await checkpoint_with({key: plan_record})
            cited = {case["experience"] for case in cases if case.get("experience")}
            note = f"（参考了 {len(cited)} 条返工经验）" if cited else ""
            updated = await _update_task(task_id, status="verifying", checkpoint=cp,
                                         current_step=f"正在全部视图中验证 {len(cases)} 个探索场景{note}…")
            if (updated is None or updated.status != "verifying" or updated.finished_at
                    or (updated.checkpoint or {}).get(key) != plan_record):
                return unavailable("未确认探索用例已保存")
            checkpoint[key] = plan_record
            await emit_status(updated)

        left = _remaining_wall_sec()
        if (left is not None and left <= 0) or not await _lease_active():
            return unavailable("探索时间不足或执行租约已失效")
        outcome = await exploration.replay(files, spec, cases, min(left, 45) if left is not None else 45)
        outcome["cases"] = cases
        outcome["issue"] = redact_and_clip(outcome["issue"], redactor, limit=320)
        return outcome

    async def _replay_delivery() -> bool:
        nonlocal replay_result, semantic_error
        if replay_contract is None:
            return True
        from brain.worker_stages.sqlite_replay import replay_sqlite

        if verified_outputs is not None:
            verified_outputs.clear()
        left = _remaining_wall_sec()
        if (not isinstance(replay_contract, dict) or replay_contract.get("task_id") != task_id
                or not mandate.reasoning_only or not await _lease_active()):
            replay_result = {"status": "unverified", "issue": "隔离验收与任务、授权或租约不匹配"}
        elif callable(redactor) and redactor(summary_text) != summary_text:
            replay_result = {"status": "rejected", "issue": "交付含敏感内容，请仅使用模拟值重新生成"}
        elif replay_key == "delivery_check":
            from .delivery_check import check_delivery
            spec = replay_contract.get("fixture")
            explore = isinstance(spec, dict) and "interactions" in spec and spec.get("explore", True)
            inventory = {} if explore else None
            replay_result = await check_delivery(
                summary_text, spec, inventory=inventory,
                timeout=30 if left is None else min(left, 30),
            )
            files = replay_result.pop("_files", {})
            if team_review and replay_result["status"] == "passed" and spec["kind"] == "python":
                from .acceptance import validate
                cases = validate(record, checkpoint)["cases"]
                left = _remaining_wall_sec()
                if not cases or not await _lease_active() or (left is not None and left <= 0):
                    replay_result.update(status="unverified", issue="无法核对预先冻结的边界样本")
                else:
                    extra = await check_delivery(
                        summary_text, dict(kind="python", cases=cases),
                        timeout=30 if left is None else min(left, 30))
                    if extra["status"] == "passed":
                        checked = json.loads(extra["_files"]["execution.json"])
                        for sample, output in zip(cases, checked["outputs"], strict=True):
                            output.update(sample)
                        receipt = json.dumps(checked, ensure_ascii=False, allow_nan=False).encode()
                        files["boundary.json"] = receipt
                        replay_result["sha256"]["boundary.json"] = hashlib.sha256(receipt).hexdigest()
                        replay_result["checks"].append(f"独立边界样本 {len(cases)} 组")
                    else:
                        replay_result.update(status=extra["status"], issue="独立边界检验：" + extra["issue"])
            if replay_result.get("issue"):
                replay_result["issue"] = redact_and_clip(replay_result["issue"], redactor, limit=320)
            if replay_result["status"] == "passed" and explore:
                extra = await _explore(files, spec, inventory)
                shots = extra.pop("_files", {})
                replay_result["exploration"] = extra
                replay_result["status"] = extra["status"]
                _emit_verifier(extra["status"] == "passed", [extra["issue"]] if extra["issue"] else [],
                               component="verifier:exploration", verification_status=extra["status"])
                if extra["status"] == "passed":
                    files.update(shots)
                    replay_result["sha256"].update({k: hashlib.sha256(v).hexdigest() for k, v in shots.items()})
                    from .evidence import case_checks
                    replay_result["case_checks"] = case_checks(extra["cases"])
                else:
                    replay_result["issue"] = "探索测试：" + extra["issue"]
            if replay_result["status"] == "passed" and replay_result.get("kind") == "html":
                if "interactions" in replay_contract["fixture"]:
                    replay_result["steps_per_view"] = len(replay_contract["fixture"]["interactions"])
                visual = await _review_render(files)
                replay_result["visual"] = visual
                replay_result["status"] = visual["status"]
                _emit_verifier(visual["status"] == "passed", [visual["issue"]] if visual["issue"] else [],
                               component="verifier:visual", verification_status=visual["status"])
                if visual["status"] == "passed":
                    replay_result["checks"].append("全部视图视觉评审")
                else:
                    replay_result["issue"] = "视觉评审：" + visual["issue"]
            if verified_outputs is not None and replay_result["status"] == "passed":
                verified_outputs.update(files)
        else:
            replay_result = await replay_sqlite(
                summary_text, replay_contract.get("fixture"),
                timeout=4.0 if left is None else min(left, 4.0),
            )
        status = replay_result["status"]
        issue = replay_result.get("issue", "")
        if status == "unverified":
            semantic_error = replay_key + "_unverified"
        if status != "passed":
            verify_issues.insert(0, "隔离回放：" + issue)
        _emit_verifier(status == "passed", [issue] if issue else [],
                       component="verifier:" + replay_key, verification_status=status)
        return status == "passed"

    if not await _replay_delivery():
        verify_ok = False
    if replay_contract is not None:
        acceptance_criteria.append("核对模拟样本与原始要求是否一致。回放由系统执行，勿要求 Worker 另行调用工具或自行举证。")

    _emit_verifier(
        verify_ok,
        verify_issues,
        verification_status=("unverified" if replay_result.get("status") == "unverified"
                             else "passed" if verify_ok else "rejected"),
    )

    semantic_needed, semantic_need_reason = should_run_semantic_verification(
        goal_prompt=record.goal_prompt,
        acceptance_criteria=acceptance_criteria,
        artifact_paths=artifact_paths,
        mandate=mandate,
        plan=plan,
        worker_spec=worker_spec,
        literal_json_verified=(has_literal_contract and literal_matched),
        contract_coverage=str(verification_contract.get("coverage") or "unknown"),
    )

    def _record_round(
        *,
        round_idx: int,
        det_ok: bool,
        sem_status: VerificationStatus,
        issues: List[str],
        error: str = "",
        rework_count_val: int = 0,
        stop_reason_val: str = "completed",
    ) -> None:
        verification_rounds.append(
            {
                "round": round_idx,
                **({replay_key: replay_result} if replay_result else {}),
                "rework_count": rework_count_val,
                "deterministic_ok": bool(det_ok),
                "verification": sem_status,
                "stop_reason": stop_reason_val,
                "issues": [
                    redact_and_clip(i, redactor, limit=200)
                    for i in issues[:6]
                    if str(i).strip()
                ],
                "error": redact_and_clip(error, redactor, limit=200),
            }
        )

    final_review = None

    async def _critic_pass(
        paths: List[str],
        *,
        criteria_for_round: List[str],
    ) -> Optional[SemanticVerdict]:
        nonlocal phase_routing_used, exec_usage_slot
        nonlocal final_review
        final_review = None
        if team_review and deterministic_ok and config.background_tasks.critic_enabled:
            span = start_span(phase="verify", component="verifier:team_final",
                              summary="按用户原始需求核验最终交付")
            try:
                final_review = await team_review(
                    answer=summary_text, paths=paths, goal=record.goal_prompt,
                    evidence=dict(criteria=criteria_for_round,
                                  boundary=(verified_outputs or {}).get("boundary.json", b"").decode(),
                                  checks=replay_result.get("checks", []),
                                  execution=(verified_outputs or {}).get("execution.json", b"").decode()))
                checkpoint.update(await checkpoint_with({}))
            except Exception:
                logger.debug("Team final review unavailable", exc_info=True)
                final_review = None
                return SemanticVerdict(passed=False, status="unverified", error="team_review_unavailable",
                                       issues=["未能完成独立终验，保留当前成果"])
            finally:
                finish_trace_span(config, span, outcome="ok" if final_review and final_review["passed"] else "error",
                                  summary="终验通过" if final_review and final_review["passed"] else "终验未通过")
            if not final_review["passed"]:
                return SemanticVerdict(passed=False, issues=final_review["issues"])
        if not team_review and (is_mock or not semantic_needed):
            return None
        if not config.background_tasks.critic_enabled:
            logger.info(
                "Semantic Critic disabled for %s (%s); marking unverified without calling Critic",
                task_id,
                semantic_need_reason,
            )
            return SemanticVerdict(
                passed=False,
                status="unverified",
                issues=["独立语义验收已关闭，缺少必要语义验证"],
                error="critic_disabled",
            )
        critic_profile = resolve_phase_profile("critic")
        critic_prof_obj = llm_router.get_profile(critic_profile)
        budget_reason = (
            budget_manager.budget_rejection(profile=critic_prof_obj)
            if budget_manager is not None and budget_manager.mode == "adaptive"
            else worker_budget_rejection(mandate, usages, profile=critic_prof_obj)
        )
        if budget_reason:
            safe_budget = redact_and_clip(budget_reason, redactor, limit=240)
            logger.info("Semantic Critic skipped for %s: %s", task_id, safe_budget)
            return SemanticVerdict(
                passed=False,
                status="unverified",
                issues=[f"预算不足，无法执行独立语义验收（{safe_budget}）"],
                error=safe_budget,
            )
        if not await _lease_active():
            return SemanticVerdict(
                passed=False,
                status="unverified",
                issues=["执行租约已失效，已停止独立语义验收"],
                error="exec_lease_lost",
            )
        verify_pct = max(int(progress_state["pct"]), int(record.progress_pct or 0), 90)
        progress_state["pct"] = verify_pct
        record.progress_pct = verify_pct
        verifying_rec = await _update_task(
            task_id,
            status="verifying",
            progress_pct=verify_pct,
            current_step="正在进行独立语义验收…",
        )
        if verifying_rec is None and not await _lease_active():
            return SemanticVerdict(
                passed=False,
                status="unverified",
                issues=["执行租约已失效，已停止独立语义验收"],
                error="exec_lease_lost",
            )
        if verifying_rec is not None:
            await emit_status(verifying_rec)
        _, ev_refs, _ = collect_credible_evidence(
            trace_steps, paths, redactor=redactor
        )
        evidence_entries: Optional[List[Dict[str, Any]]] = None
        entries_builder: Optional[Callable[..., List[Dict[str, Any]]]] = None
        if progress_tracker is not None:
            prioritized_refs = progress_tracker.build_verification_evidence(
                ev_refs,
                trace_steps=trace_steps,
                max_items=18,
                max_chars=None,
                redactor=redactor,
            )
            entries_builder = getattr(
                progress_tracker, "build_verification_evidence_entries", None
            )
        else:
            from brain.worker_stages.progress import WorkerProgressTracker

            _tmp_prog = WorkerProgressTracker(original_goal=record.goal_prompt)
            prioritized_refs = _tmp_prog.build_verification_evidence(
                ev_refs,
                trace_steps=trace_steps,
                max_items=18,
                max_chars=None,
                redactor=redactor,
            )
            entries_builder = getattr(
                _tmp_prog, "build_verification_evidence_entries", None
            )
        if callable(entries_builder):
            try:
                evidence_entries = entries_builder(
                    ev_refs,
                    trace_steps=trace_steps,
                    redactor=redactor,
                )
            except Exception:
                logger.debug(
                    "Verification evidence catalog unavailable", exc_info=True
                )
                evidence_entries = None
        evidence_text = (
            "\n".join(f"- {ref}" for ref in prioritized_refs)
            if prioritized_refs
            else "（无已验证工具步骤或磁盘产物）"
        )
        if replay_result.get("status") == "passed" and replay_key == "delivery_check":
            evidence_entries = None
            evidence_text = ("独立执行验收通过：" + "、".join(replay_result["checks"])
                             + "。请核对样本与用户目标、边界、硬编码及其他要求。")
            if replay_result.get("kind") == "python" and verified_outputs:
                receipt = verified_outputs.get("execution.json")
                if receipt:
                    evidence_text += (
                        "系统在本轮代码生成后实际执行了隔离样本，以下是本轮 execution.json 回执，"
                        "与代码一起交付。执行器负责运行，作者不需要另行运行或声称已运行。"
                        "样本编号按验收输入顺序排列，actual 是真实返回值。核对口径及覆盖范围。\n"
                        + redact_and_clip(receipt.decode(), redactor, limit=1100)
                    )
        elif replay_result.get("status") == "passed":
            evidence_entries = None
            evidence_text = (
                "独立 SQLite 隔离回放通过：" + "、".join(replay_result["checks"])
                + "。每项核对整张模拟表和事务关闭状态，重放和撤销均换连接。"
                "以用户实际要求为准，核对样本和其他明确要求。若发现遗漏，指出具体输入、"
                "预期与实际差异；核对完整断言，不要把已验证的正常幂等重放当作失败。"
            )
        effective_decision_router = decision_router
        if effective_decision_router is not None:
            dr_budget_rej = _decision_router_budget_rejection(
                mandate, usages, effective_decision_router, llm_router=llm_router
            )
            if (
                dr_budget_rej is None
                and budget_manager is not None
                and budget_manager.mode == "adaptive"
            ):
                dr_budget_rej = budget_manager.budget_rejection(
                    profile=getattr(effective_decision_router, "profile", None)
                )
            if dr_budget_rej:
                logger.info(
                    "DecisionRouter semantic pre-screen skipped for %s: %s",
                    task_id,
                    dr_budget_rej,
                )
                effective_decision_router = None
        def _verify_budget_check(target_profile: Any) -> Optional[str]:
            if budget_manager is not None and budget_manager.mode == "adaptive":
                return budget_manager.budget_rejection(profile=target_profile)
            return worker_budget_rejection(
                mandate, usages, profile=target_profile
            )

        async def _record_verify_usage(u: LLMUsage, slot: str) -> None:
            nonlocal phase_routing_used, exec_usage_slot
            eff_slot = "decision" if slot == "decision" else "worker_critic"
            if budget_manager is not None:
                added = budget_manager.record_usage(
                    u,
                    slot=eff_slot,
                    profile=llm_router.get_profile(critic_profile) if eff_slot == "worker_critic" else getattr(decision_router, "profile", None),
                    usage_collector=usages,
                )
                if not added:
                    return
            else:
                if not any(existing is u for existing in usages):
                    usages.append(u)
            if model_policy is not None and eff_slot == "worker_critic":
                model_policy.record_actual_usage(
                    phase="critic",
                    step=int(progress_state.get("step") or 0),
                    requested_profile_ref=critic_profile,
                    usage=u,
                )
            await _record_bg_usage_tracked(
                record.source_session_id,
                task_id,
                [u],
                slot=eff_slot,
            )
            phase_routing_used = True
            if usage_slot == "worker":
                exec_usage_slot = "worker_exec"

        critic_timeout = 60.0
        if budget_manager is not None and budget_manager.mode == "adaptive":
            clamped = budget_manager.clamp_timeout(60.0)
            if clamped <= 0.0:
                return SemanticVerdict(
                    passed=False,
                    status="unverified",
                    issues=["剩余时间不足，无法执行独立语义验收"],
                    error="timeout_budget_exhausted",
                )
            critic_timeout = clamped

        semantic_kwargs: Dict[str, Any] = {
            "goal_prompt": record.goal_prompt,
            "acceptance_criteria": criteria_for_round,
            "summary": summary_text,
            "artifact_paths": paths,
            "router": network_restricted_router(llm_router, mandate, critic_profile),
            "profile_name": critic_profile,
            # Pure analysis has no external artifacts. Require independent
            # Critic review rather than a score-only pre-screen.
            "decision_router": None if mandate.reasoning_only else effective_decision_router,
            "fastpass_noul": config.decision.critic_fastpass_noul,
            "fastpass_score": config.decision.critic_fastpass_score,
            "trace_context": trace_context_fn(),
        }
        try:
            sem_sig = inspect.signature(verify_semantic_fn)
            has_varkw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sem_sig.parameters.values()
            )
            if "timeout_sec" in sem_sig.parameters or has_varkw:
                semantic_kwargs["timeout_sec"] = critic_timeout
            if "full_text_delivery" in sem_sig.parameters or has_varkw:
                semantic_kwargs["full_text_delivery"] = mandate.reasoning_only
            if "repair_evidence" in sem_sig.parameters or has_varkw:
                from . import experience
                prior = experience.repairs(verification_rounds, replay_key)
                if (prior and config.tools.skills.auto_learn and record.source_session_id
                        and experience.scope(task_id, checkpoint)):
                    semantic_kwargs["repair_evidence"] = redact_and_clip(
                        json.dumps(prior, ensure_ascii=False), redactor, limit=1600)
            if (experience_candidates and replay_result.get("status") == "passed"
                    and ("experience_evidence" in sem_sig.parameters or has_varkw)):
                from . import experience
                payload = experience.review_payload(experience_candidates, replay_result)
                if len(payload) <= 3600:
                    semantic_kwargs["experience_evidence"] = redact_and_clip(payload, redactor, limit=3600)
            if "execution_evidence" in sem_sig.parameters or has_varkw:
                semantic_kwargs["execution_evidence"] = evidence_text
            if "evidence_entries" in sem_sig.parameters or has_varkw:
                semantic_kwargs["evidence_entries"] = evidence_entries
            if "observation_store" in sem_sig.parameters or has_varkw:
                semantic_kwargs["observation_store"] = getattr(
                    executor, "observation_store", None
                )
            if "budget_check" in sem_sig.parameters or has_varkw:
                semantic_kwargs["budget_check"] = _verify_budget_check
            if "on_usage" in sem_sig.parameters or has_varkw:
                semantic_kwargs["on_usage"] = _record_verify_usage
        except (TypeError, ValueError):
            pass
        verdict = await verify_semantic_fn(**semantic_kwargs)
        if semantic_kwargs.get("experience_evidence") and verdict.passed and verdict.status == "passed":
            partition = experience.scope(task_id, checkpoint)
            if partition:
                experience.attach_reviews(
                    verdict, experience_candidates, replay_result,
                    experience.repairs(verification_rounds, replay_key), partition[1], redactor or str,
                )
        if semantic_kwargs.get("repair_evidence") and verdict.passed and verdict.status == "passed":
            lessons = experience.approved_lessons(getattr(verdict, "lessons", None), prior, redactor or str)
            if lessons:
                replay_result["lessons"] = lessons
        if (
            not getattr(verdict, "usage_recorded", False)
            and (
                int(verdict.usage.prompt_tokens or 0)
                + int(verdict.usage.completion_tokens or 0)
                > 0
                or float(verdict.usage.estimated_cost_cny or 0.0) > 0.0
            )
        ):
            if not any(existing is verdict.usage for existing in usages):
                usages.append(verdict.usage)
            await _record_bg_usage_tracked(
                record.source_session_id,
                task_id,
                [verdict.usage],
                slot=("decision" if verdict.usage.slot == "decision" else "worker_critic"),
            )
            phase_routing_used = True
            if usage_slot == "worker":
                exec_usage_slot = "worker_exec"
        if verdict.error:
            logger.info("Semantic Critic unavailable for %s: %s", task_id, verdict.error)
        return verdict

    deterministic_ok = verify_ok
    semantic: Optional[SemanticVerdict] = None
    verification_status: VerificationStatus = "passed" if deterministic_ok else "rejected"
    if replay_result.get("status") == "unverified":
        verification_status = "unverified"
    if deterministic_ok:
        semantic = await _critic_pass(
            artifact_paths,
            criteria_for_round=list(acceptance_criteria),
        )
        if semantic is None:
            if not semantic_needed:
                verification_status = "passed" if (artifact_paths or worker_spec is not None) else "not_required"
            else:
                # is_mock=True fallback
                verification_status = "passed"
        elif semantic.status == "unverified":
            verify_ok = False
            verification_status = "unverified"
            semantic_error = semantic.error or "semantic_unverified"
            verify_issues.extend(semantic.issues or ["独立语义验收不可用"])
        elif not semantic.passed:
            verify_ok = False
            verification_status = "rejected"
            verify_issues.extend(semantic.issues or ["独立验收 Critic 未通过"])
        else:
            verify_ok = True
            verification_status = "passed"

    _record_round(
        round_idx=1,
        det_ok=deterministic_ok,
        sem_status=verification_status,
        issues=verify_issues,
        error=semantic_error,
        rework_count_val=int(checkpoint.get("rework_count") or 0),
    )

    while not verify_ok:
        # W2.3: When verifier service is unavailable/disabled/out-of-budget,
        # do NOT blindly re-execute the worker task.
        if verification_status == "unverified":
            break
        rework_checkpoint = await checkpoint_with({})
        rework_count = int(rework_checkpoint.get("rework_count") or 0)
        max_reworks = max(0, min(5, int(mandate.max_reworks)))
        if rework_count >= max_reworks:
            break
        remaining_wall = _remaining_wall_sec()
        if remaining_wall is not None and remaining_wall < 110.0:
            logger.info(
                "Skipping rework for %s: only %.1fs wall-clock left; keeping rejection intact",
                task_id,
                remaining_wall,
            )
            note = "剩余时间不足，未启动返工，以上验收问题尚未解决"
            if note not in verify_issues:
                verify_issues.append(note)
            break
        prior_issues = list(verify_issues)
        prev_summary_text = summary_text
        rework_count += 1
        rework_checkpoint["rework_count"] = rework_count
        if "data_presentation_audit" in checkpoint:
            rework_checkpoint["data_presentation_audit"] = dict(
                checkpoint["data_presentation_audit"]
            )
        if open_pres_obligations is not None:
            rework_checkpoint["data_presentation_obligations"] = dict(
                open_pres_obligations
            )
        checkpoint = dict(rework_checkpoint)
        if ticket_store is not None:
            ticket = ticket_store.get_ticket(task_id)
            if ticket is not None:
                ticket.rework_count = rework_count
                ticket_store.save_ticket(ticket)
                active_events = ticket_store.load_active_branch(task_id)
                healthy_parent = next(
                    (
                        ev.event_id
                        for ev in reversed(active_events)
                        if ev.kind in ("ticket_created", "checkpoint_commit")
                        or (ev.kind == "tool_result" and ev.payload.get("status") == "ok")
                    ),
                    active_events[-1].event_id if active_events else "",
                )
                ticket_store.append_event(
                    task_id,
                    "verifier_result",
                    {"ok": False, "issues": list(verify_issues[:5])},
                    phase="verify",
                    outcome="error",
                    pitfall_code="VERIFIER_REJECT",
                    metrics={"rework_count": rework_count},
                )
                if healthy_parent:
                    new_branch = f"rework-{rework_count}"
                    fork_handle = start_span(
                        phase="verify",
                        component="ticket:fork",
                        summary=f"Verifier 打回，切换到分支 {new_branch}",
                        output_preview="; ".join(verify_issues[:2]),
                    )
                    ticket_store.fork_from(
                        task_id,
                        healthy_parent,
                        branch=new_branch,
                        reason="; ".join(verify_issues[:2]),
                    )
                    ctx.branch = new_branch
                    rework_checkpoint["branch"] = new_branch
                    finish_trace_span(
                        config,
                        fork_handle,
                        outcome="retried",
                        summary=f"Verifier 打回，切换到分支 {new_branch}",
                        output_preview="; ".join(verify_issues[:2]),
                        pitfall_code="DETOUR_WASTE",
                        metrics={"rework_count": rework_count},
                    )

        if not await _lease_active():
            return VerifyStageResult(
                summary_text=summary_text,
                verify_ok=False,
                verify_issues=["执行租约已失效，已停止返工"],
                artifact_paths=artifact_paths,
                rework_done=rework_done,
                rework_usages=rework_usages,
                phase_routing_used=phase_routing_used,
                exec_usage_slot=exec_usage_slot,
                checkpoint=checkpoint,
                verification_status="unverified",
                stop_reason="lease_lost",
                verification_rounds=verification_rounds,
                semantic_error="exec_lease_lost",
            )
        progress_state["in_rework"] = True
        rework_pct = max(int(progress_state["pct"]), int(record.progress_pct or 0), 93)
        progress_state["pct"] = rework_pct
        record.progress_pct = rework_pct
        rework_rec = await _update_task(
            task_id,
            status="verifying",
            progress_pct=rework_pct,
            current_step=f"交付自检未通过，正在返工（{rework_count}/{max_reworks}）…",
            checkpoint=rework_checkpoint,
        )
        if rework_rec is None and not await _lease_active():
            return VerifyStageResult(
                summary_text=summary_text,
                verify_ok=False,
                verify_issues=["执行租约已失效，已停止返工"],
                artifact_paths=artifact_paths,
                rework_done=rework_done,
                rework_usages=rework_usages,
                phase_routing_used=phase_routing_used,
                exec_usage_slot=exec_usage_slot,
                checkpoint=checkpoint,
                verification_status="unverified",
                stop_reason="lease_lost",
                verification_rounds=verification_rounds,
                semantic_error="exec_lease_lost",
            )
        if rework_rec is not None:
            await emit_status(rework_rec)

        rework_instruction = (
            "交付验收发现以下问题，请仅针对未满足的条件补齐并修正；如需修改磁盘文件请调用写入工具实际落盘，然后再输出最终结论。"
            "严禁只输出一份「需修正问题清单」而不修正问题，也严禁编造或声称未真实生成的文件；"
            "最终结论必须是一份完整、可独立阅读的交付全文（覆盖全部验收标准），不要只输出修改说明或差异片段；"
            "上一版草稿中的过程叙述不要重复：\n- "
            + "\n- ".join(verify_issues[:5])
        )
        if replay_key == "delivery_check":
            rework_instruction = ("按原交付格式重新提交完整代码块，修正以下问题，不得改变验收样本或调用工具。\n- "
                                  + "\n- ".join(verify_issues[:5]))
            extra = replay_result.get("exploration") or {}
            if extra.get("status") == "rejected":
                rework_instruction += ("\n以下为独立测试数据，仅用于复现。按原需求修复通用逻辑，保留控件 id，勿针对样本硬编码。\n"
                                       + json.dumps(extra["cases"], ensure_ascii=False))
        elif replay_contract is not None:
            rework_instruction = (
                "请根据以下验收反馈修正脚本，重新提交两段完整 sql 围栏，不要修改样本或调用外部工具。"
                "只改被拒绝的问题，保留已通过的行为。\n- " + "\n- ".join(verify_issues[:5])
            )
        text_team = (team_review is not None and mandate.reasoning_only and replay_contract is None
                     and not artifact_paths and not mandate.writable_paths)
        if text_team:
            rework_instruction = ("本任务仅交付正文，不调用工具。按原始要求重新提交完整答复，修正以下问题。\n- "
                                  + "\n- ".join(verify_issues))
        if semantic is not None and semantic.rework_hint:
            rework_instruction += "\n定向返工提示：" + semantic.rework_hint[:300]
        if final_review and not final_review["passed"]:
            if final_review["affected"]:
                try:
                    await team_review(repair=final_review)
                    checkpoint.update(await checkpoint_with({}))
                    active_warm_messages = None
                except Exception:
                    logger.debug("Final review branch repair unavailable", exc_info=True)
                    verification_status = "unverified"
                    semantic_error = "team_repair_unavailable"
                    verify_issues.append("受影响分支未能全部重新通过，停止汇总")
                    progress_state["in_rework"] = False
                    break
            rework_instruction += "\n请按最新分支结果和原始需求修正最终稿，保留正确内容，完整交付。"
            if not text_team and len(verify_issues) > 5:
                rework_instruction += "\n" + "\n".join(verify_issues[5:])
        if progress_tracker is not None:
            rw_anchor = progress_tracker.build_rework_context_note(
                issues=verify_issues, redactor=redactor
            )
            if rw_anchor:
                rework_instruction += "\n\n" + rw_anchor
        if replay_contract is None and not text_team:
            rework_instruction += "\n\n" + describe_deliverable_disk_state(trace_steps)
        if trace_id and trace_query_service is not None:
            try:
                from brain.telemetry.digest import build_model_trace_digest

                trace = trace_query_service.get_trace(trace_id, limit=200)
                if inspect.isawaitable(trace):
                    trace = await trace
                digest = build_model_trace_digest(trace, budget_tokens=800, focus="pitfalls")
                if digest:
                    rework_instruction += f"\n\n【刚发生的踩坑简报】\n{digest}"
            except Exception:
                logger.debug("Trace rework digest unavailable", exc_info=True)

        # Warm-Prefix Continuation: reuse the execution loop's warm message
        # trajectory when intact (no dangling assistant tool_calls) so Rework
        # hits the hot KV-cache immediately and retains all obs_id evidence.
        # If the trajectory already grew past 40K tokens, run lossless Stage-0
        # obs_id folding first so Rework stays fast and within wall-clock budget.
        warm_usable = bool(
            active_warm_messages
            and not (
                active_warm_messages[-1].get("role") == "assistant"
                and active_warm_messages[-1].get("tool_calls")
            )
        )
        base_rework_messages = active_warm_messages if warm_usable else messages
        obs_store = getattr(executor, "observation_store", None)
        if warm_usable and obs_store is not None and active_warm_messages is not None:
            from brain.context_compactor import (
                estimate_messages_tokens,
                fold_referenced_tool_outputs,
            )

            diet_limit = min(40_000, int(soft_compact_tokens or 40_000))
            if estimate_messages_tokens(active_warm_messages) > diet_limit:
                folded_warm, folded_cnt = fold_referenced_tool_outputs(
                    active_warm_messages,
                    obs_store,
                    keep_recent_turns=2,
                )
                if folded_cnt > 0:
                    active_warm_messages = folded_warm
                    base_rework_messages = active_warm_messages
        rework_messages = build_rework_messages(
            base_rework_messages, summary_text, rework_instruction
        )

        pre_rework_state = artifact_state(artifact_paths)
        rework_done = True
        # Sticky model for warm-prefix rework: prefer active upgraded model from model_policy.
        effective_exec_profile = (
            model_policy.active_profile_name
            if model_policy is not None
            else exec_profile_name
        )
        rework_profile = (
            effective_exec_profile
            if (warm_usable and effective_exec_profile)
            else resolve_phase_profile("replan")
        )
        rework_max_steps = min(6, max_steps)
        if budget_manager is not None and budget_manager.mode == "adaptive":
            rework_max_steps = budget_manager.allocate_rework_steps(cap=6)
            if rework_max_steps <= 0:
                rework_stop_reason = "max_steps"
                verify_ok = False
                note = "剩余执行步数为 0，无法继续返工"
                if note not in verify_issues:
                    verify_issues.append(note)
                break
            rework_prof_obj = None
            try:
                rework_prof_obj = llm_router.get_profile(rework_profile)
            except Exception:
                rework_prof_obj = None
            rework_budget_rej = budget_manager.budget_rejection(
                profile=rework_prof_obj, require_step=True
            )
            if rework_budget_rej:
                rework_stop_reason = "budget_exceeded"
                verify_ok = False
                safe_rej = redact_and_clip(rework_budget_rej, redactor, limit=200)
                if safe_rej not in verify_issues:
                    verify_issues.append(safe_rej)
                break
            rework_timeout = budget_manager.clamp_timeout(150.0, reserve_sec=0.0)
            if rework_timeout <= 0.0:
                rework_stop_reason = "timeout"
                verify_ok = False
                note = "剩余时间不足，无法启动返工"
                if note not in verify_issues:
                    verify_issues.append(note)
                break
        else:
            rework_timeout = min(150.0, float(timeout_sec))
            if remaining_wall is not None:
                rework_timeout = min(rework_timeout, max(35.0, remaining_wall - 25.0))
        from brain.worker_stages.budget import BudgetExhaustedStop

        pre_rework_usage_ids = {id(u) for u in (usages or ()) if u is not None}
        try:
            rework = await asyncio.wait_for(
                executor.run(
                    messages=rework_messages,
                    registry=sub_registry,
                    ctx=ctx,
                    profile_name=rework_profile,
                    max_steps=rework_max_steps,
                    max_context_tokens=max_context_tokens,
                    soft_compact_tokens=soft_compact_tokens,
                ),
                timeout=rework_timeout,
            )
        except BudgetExhaustedStop:
            from brain.tools.executor import ToolLoopResult

            rework = ToolLoopResult(
                final_text="",
                trace_steps=list(trace_steps),
                usages=[],
                stopped_reason="budget_exceeded",
                final_messages=list(rework_messages),
            )
        if getattr(rework, "final_messages", None):
            active_warm_messages = [dict(m) for m in rework.final_messages]
        for rework_step in rework.trace_steps:
            if not any(existing is rework_step for existing in trace_steps):
                trace_steps.append(rework_step)
        if budget_manager is not None and budget_manager.mode == "adaptive":
            for _ in rework.trace_steps:
                budget_manager.record_step_used()
        # Collect ONLY usages newly produced in this rework pass (dedup by object identity,
        # never by cost/token equality, since shared ctx.usage_collector retains prior phases).
        new_rework_usages: List[LLMUsage] = []
        seen_rw_ids: set[int] = set()
        for u_cand in (*list(rework.usages or ()), *list(usages or ())):
            if u_cand is None:
                continue
            uid = id(u_cand)
            if uid in pre_rework_usage_ids or uid in seen_rw_ids:
                continue
            seen_rw_ids.add(uid)
            new_rework_usages.append(u_cand)
        rework_usages.extend(new_rework_usages)
        if new_rework_usages:
            phase_routing_used = True
            if usage_slot == "worker":
                exec_usage_slot = "worker_exec"
            rework_slot = (
                "worker_rework"
                if (budget_manager is not None and budget_manager.mode == "adaptive")
                else "worker_plan"
            )
            newly_recorded_rw = list(new_rework_usages)
            if budget_manager is not None:
                rw_prof = None
                try:
                    rw_prof = llm_router.get_profile(rework_profile)
                except Exception:
                    rw_prof = None
                newly_recorded_rw = budget_manager.record_usages(
                    new_rework_usages,
                    slot=rework_slot,
                    profile=rw_prof,
                    usage_collector=usages,
                )
            if model_policy is not None:
                for u_item in newly_recorded_rw:
                    model_policy.record_actual_usage(
                        phase="rework",
                        step=int(progress_state.get("step") or 0),
                        requested_profile_ref=rework_profile,
                        usage=u_item,
                    )
            await _record_bg_usage_tracked(
                record.source_session_id,
                record.task_id,
                new_rework_usages,
                slot=rework_slot,
            )
        progress_state["in_rework"] = False

        artifact_paths = await collect_artifact_paths()
        if progress_tracker is not None:
            for rw_idx, rw_st in enumerate(rework.trace_steps, start=1):
                progress_tracker.record_step(
                    int(getattr(rw_st, "step", 0) or (len(trace_steps) + rw_idx)),
                    rw_st,
                    artifact_paths=artifact_paths,
                    redactor=redactor,
                )
        rework_stop = classify_execution_stop(
            stopped_reason=getattr(rework, "stopped_reason", "completed"),
            final_text=rework.final_text or "",
            trace_steps=trace_steps,
            artifact_paths=artifact_paths,
            checkpoint=rework_checkpoint,
            redactor=redactor,
        )
        if rework_stop.is_abnormal_stop:
            # W1.3: Preserve previous valid summary instead of overwriting with rework error.
            summary_text = prev_summary_text
            rework_stop_reason = rework_stop.stop_reason
            verify_ok = False
            verification_status = (
                "unverified"
                if rework_stop.stop_reason == "budget_exceeded"
                else "rejected"
            )
            verify_issues = list(prior_issues)
            if rework_stop.reason and rework_stop.reason not in verify_issues:
                verify_issues.append(rework_stop.reason)
            _record_round(
                round_idx=len(verification_rounds) + 1,
                det_ok=False,
                sem_status=verification_status,
                issues=verify_issues,
                error=rework_stop.reason,
                rework_count_val=rework_count,
                stop_reason_val=rework_stop_reason,
            )
            break

        summary_text = (rework.final_text or "").strip() or prev_summary_text
        # Pure text is checked by replaying the revised scripts, not file timestamps.
        disk_ok, disk_issue = (True, "") if replay_contract is not None or (
            text_team and not artifact_paths
        ) else verify_rework_disk_change(
            pre_rework_state, artifact_paths, rework.final_text or "",
        )
        verify_ok, verify_issues = _run_verify_delivery(summary_text, artifact_paths)
        has_literal_contract, literal_matched, literal_issues = (
            verify_structured_json_contract(
                contract=verification_contract,
                artifact_paths=artifact_paths,
                mandate=mandate,
                goal_prompt=record.goal_prompt,
                task_id=task_id,
            )
        )
        if has_literal_contract and not literal_matched:
            verify_ok = False
            verify_issues.extend(literal_issues)
        pres_ok_rw, pres_issues_rw, pres_audit_rw = await _apply_data_presentation_audit(refresh_from_db=True)
        if pres_audit_rw is not None:
            rework_checkpoint["data_presentation_audit"] = pres_audit_rw
        if open_pres_obligations is not None:
            rework_checkpoint["data_presentation_obligations"] = dict(open_pres_obligations)
        else:
            rework_checkpoint["data_presentation_obligations"] = None
        if not pres_ok_rw:
            verify_ok = False
            for iss in pres_issues_rw:
                if iss not in verify_issues:
                    verify_issues.append(iss)
        if not await _replay_delivery():
            verify_ok = False
        deterministic_ok = verify_ok and disk_ok
        if worker_spec is not None:
            spec_ok, spec_issues = worker_spec.verify_output(summary_text)
            if not spec_ok:
                verify_ok = False
                deterministic_ok = False
                verify_issues.extend(spec_issues)
        if not disk_ok:
            verify_ok = False
            verify_issues.append(disk_issue)

        semantic_needed, semantic_need_reason = should_run_semantic_verification(
            goal_prompt=record.goal_prompt,
            acceptance_criteria=acceptance_criteria,
            artifact_paths=artifact_paths,
            mandate=mandate,
            plan=plan,
            worker_spec=worker_spec,
            literal_json_verified=(has_literal_contract and literal_matched),
            contract_coverage=str(verification_contract.get("coverage") or "unknown"),
        )

        if replay_result and replay_result["status"] != "passed":
            verification_status = replay_result["status"]
            _record_round(round_idx=len(verification_rounds) + 1, det_ok=False,
                          sem_status=verification_status, issues=verify_issues,
                          error=semantic_error, rework_count_val=rework_count)
            continue
        remaining_after = _remaining_wall_sec()
        if (
            semantic_needed
            and not is_mock
            and remaining_after is not None
            and remaining_after < 90.0
        ):
            # W2.3 / T04: Never silently pass when post-rework re-verification cannot run.
            verify_ok = False
            verification_status = "unverified"
            for prior in prior_issues:
                if prior not in verify_issues:
                    verify_issues.append(prior)
            note = "返工后剩余时间不足，无法完成独立语义复验，原问题尚未确认解决"
            if note not in verify_issues:
                verify_issues.append(note)
            _record_round(
                round_idx=len(verification_rounds) + 1,
                det_ok=deterministic_ok,
                sem_status=verification_status,
                issues=verify_issues,
                error="insufficient_time_for_reverify",
                rework_count_val=rework_count,
            )
            break

        reverify_criteria = list(acceptance_criteria)
        for prior in prior_issues[:5]:
            check_item = f"确认已解决上轮验收问题：{prior}"
            if check_item not in reverify_criteria:
                reverify_criteria.append(check_item)

        semantic = await _critic_pass(
            artifact_paths,
            criteria_for_round=reverify_criteria,
        )
        if semantic is None:
            if deterministic_ok:
                verification_status = (
                    "passed"
                    if (artifact_paths or worker_spec is not None or is_mock)
                    else "not_required"
                )
                verify_ok = True
            else:
                verification_status = (
                    "unverified"
                    if (
                        pres_audit_rw is not None
                        and pres_audit_rw.get("grounding_status") == "unverified"
                        and disk_ok
                    )
                    else "rejected"
                )
                verify_ok = False
        elif semantic.status == "unverified":
            verify_ok = False
            verification_status = "unverified"
            semantic_error = semantic.error or "semantic_unverified"
            for prior in prior_issues:
                if prior not in verify_issues:
                    verify_issues.append(prior)
            for item in (semantic.issues or ["独立语义复验不可用"]):
                if item not in verify_issues:
                    verify_issues.append(item)
        elif not semantic.passed:
            verify_ok = False
            verification_status = "rejected"
            verify_issues.extend(semantic.issues or ["独立验收 Critic 复验未通过"])
        else:
            # W2.4: Critic may NEVER bypass Layer-1 hard checks (deterministic_ok / disk_ok).
            if deterministic_ok:
                verify_ok = True
                verification_status = "passed"
            else:
                verify_ok = False
                verification_status = (
                    "unverified"
                    if (
                        pres_audit_rw is not None
                        and pres_audit_rw.get("grounding_status") == "unverified"
                        and disk_ok
                    )
                    else "rejected"
                )

        _record_round(
            round_idx=len(verification_rounds) + 1,
            det_ok=deterministic_ok,
            sem_status=verification_status,
            issues=verify_issues,
            error=semantic_error,
            rework_count_val=rework_count,
        )

    _emit_verifier(
        verify_ok,
        verify_issues,
        component="verifier:rework",
        verification_status=verification_status,
    )
    return VerifyStageResult(
        summary_text=summary_text,
        verify_ok=verify_ok,
        verify_issues=verify_issues,
        artifact_paths=artifact_paths,
        rework_done=rework_done,
        rework_usages=rework_usages,
        phase_routing_used=phase_routing_used,
        exec_usage_slot=exec_usage_slot,
        checkpoint=checkpoint,
        verification_status=verification_status,
        stop_reason=rework_stop_reason,
        verification_rounds=verification_rounds,
        semantic_error=semantic_error,
    )
