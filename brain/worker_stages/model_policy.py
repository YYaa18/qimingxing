from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Sequence

from brain.llm.gateway import is_chat_capable_model_name
from brain.llm_router import LLMUsage
from brain.worker import WorkerMandate
from brain.worker_stages.budget import (
    PolicyMode,
    TaskBudgetManager,
    _is_local_or_mock_profile,
)
from brain.worker_stages.outcome import redact_and_clip

logger = logging.getLogger("qimingxing.worker.stages.model_policy")

_DISALLOWED_UPGRADE_REASONS = frozenset(
    {
        "permission_denied",
        "approval_denied",
        "user_cancelled",
        "missing_evidence",
        "unconfirmed_write",
        "in_flight_side_effect",
    }
)


def resolve_routing_mode(env_value: Optional[str] = None) -> PolicyMode:
    """Resolve QMX_WORKER_ROUTING once per task start; invalid values fall back to legacy."""
    raw = (
        env_value
        if env_value is not None
        else os.environ.get("QMX_WORKER_ROUTING", "legacy")
    )
    cleaned = str(raw or "").strip().lower()
    return "adaptive" if cleaned == "adaptive" else "legacy"


def _profile_endpoint_key(profile: Any) -> tuple[str, str, str, str]:
    return (
        str(getattr(profile, "provider", "") or "").strip().lower(),
        str(getattr(profile, "provider_id", "") or "").strip().lower(),
        str(getattr(profile, "model", "") or "").strip().lower(),
        str(getattr(profile, "base_url", "") or "").strip().lower(),
    )


def _profile_context_window(profile: Any) -> int:
    raw = (
        getattr(profile, "max_context_tokens", None)
        or getattr(profile, "context_window", None)
        or getattr(profile, "max_input_tokens", None)
    )
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def _profile_supports_tools(profile: Any) -> bool:
    if getattr(profile, "supports_tools", True) is False:
        return False
    model = str(getattr(profile, "model", "") or "")
    if model and not is_chat_capable_model_name(model):
        return False
    return True


def _profile_supports_vision(profile: Any) -> bool:
    return getattr(profile, "supports_vision", True) is not False


@dataclass
class ModelCandidate:
    candidate_id: str
    profile_ref: Optional[str]
    model: str
    provider: str
    provider_id: str
    base_url: str
    is_local: bool
    supports_tools: bool
    supports_vision: bool
    context_window: int
    profile: Any = None
    aliases: List[str] = field(default_factory=list)


class WorkerModelPolicy:
    """Task-scoped model candidate registry, compatibility checker, and controlled switcher.

    - Preserves explicit WorkerSpec.model.profile_name and explicit complete worker slot.
    - Deduplicates candidates by canonical (provider, provider_id, model, base_url).
    - Never uses natural-language keywords, text length, or fixed failure counts to escalate.
    - Performs async routing checks at safe step boundaries; synchronous resolver reads state.
    """

    def __init__(
        self,
        *,
        config: Any,
        llm_router: Any,
        mandate: WorkerMandate,
        initial_profile_name: Optional[str],
        worker_spec: Any = None,
        checkpoint: Optional[Dict[str, Any]] = None,
        mode: Optional[PolicyMode] = None,
        max_upgrades: int = 1,
        privacy_local_only: bool = False,
        redactor: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.config = config
        self.llm_router = llm_router
        self.mandate = mandate
        self.mode: PolicyMode = mode or resolve_routing_mode()
        self.max_upgrades: int = max(0, int(max_upgrades))
        self.privacy_local_only: bool = bool(privacy_local_only)
        self.redactor = redactor

        self.initial_profile_name: Optional[str] = initial_profile_name
        self.active_profile_name: Optional[str] = initial_profile_name
        self.upgrades_used: int = 0
        self.failed_candidates: Dict[str, str] = {}
        self.events: List[Dict[str, Any]] = []
        self.actual_observations: List[Dict[str, Any]] = []
        self._observed_usage_ids: set[int] = set()

        self.is_fixed, self.fixed_reason = self._detect_fixed_selection(
            config=config,
            worker_spec=worker_spec,
        )
        self.candidates: List[ModelCandidate] = []
        self.deduped_aliases: Dict[str, str] = {}
        self._build_candidate_table(checkpoint=checkpoint or {})

    @staticmethod
    def _detect_fixed_selection(
        *, config: Any, worker_spec: Any
    ) -> tuple[bool, str]:
        if worker_spec is not None:
            spec_model = getattr(worker_spec, "model", None)
            if spec_model is not None and str(getattr(spec_model, "profile_name", "") or "").strip():
                return True, "worker_spec"
        if getattr(config, "has_explicit_routing", False):
            routing = getattr(config, "model_routing", None)
            worker_route = getattr(routing, "worker", None) if routing is not None else None
            if (
                worker_route is not None
                and str(getattr(worker_route, "provider", "") or "").strip()
                and str(getattr(worker_route, "model", "") or "").strip()
            ):
                return True, "explicit_worker_slot"
        return False, ""

    def _build_candidate_table(self, *, checkpoint: Dict[str, Any]) -> None:
        raw_refs: List[Optional[str]] = [self.initial_profile_name]
        if not self.is_fixed:
            if getattr(self.config, "has_explicit_routing", False):
                for slot_ref in ("@slot:worker", "@slot:worker_planner", "@slot:chat"):
                    if slot_ref not in raw_refs:
                        raw_refs.append(slot_ref)
            extra_allowed = checkpoint.get("allowed_model_candidates")
            if isinstance(extra_allowed, list):
                for item in extra_allowed:
                    ref = str(item or "").strip()
                    if ref and ref not in raw_refs:
                        raw_refs.append(ref)

        seen_keys: Dict[tuple[str, str, str, str], ModelCandidate] = {}
        for idx, ref in enumerate(raw_refs):
            try:
                prof = self.llm_router.get_profile(ref)
            except Exception:
                continue
            if prof is None:
                continue
            model_name = str(getattr(prof, "model", "") or "").strip()
            if not model_name:
                continue
            key = _profile_endpoint_key(prof)
            label = str(ref or getattr(prof, "name", None) or model_name)
            if key in seen_keys:
                existing = seen_keys[key]
                if label != existing.candidate_id and label not in existing.aliases:
                    existing.aliases.append(label)
                    self.deduped_aliases[label] = existing.candidate_id
                continue
            cand = ModelCandidate(
                candidate_id=label,
                profile_ref=ref,
                model=model_name,
                provider=str(getattr(prof, "provider", "") or ""),
                provider_id=str(getattr(prof, "provider_id", "") or ""),
                base_url=str(getattr(prof, "base_url", "") or ""),
                is_local=_is_local_or_mock_profile(prof),
                supports_tools=_profile_supports_tools(prof),
                supports_vision=_profile_supports_vision(prof),
                context_window=_profile_context_window(prof),
                profile=prof,
            )
            seen_keys[key] = cand
            self.candidates.append(cand)

    @property
    def candidate_status(self) -> Literal["none", "single", "multiple"]:
        if not self.candidates:
            return "none"
        if len(self.candidates) == 1:
            return "single"
        return "multiple"

    def active_candidate(self) -> Optional[ModelCandidate]:
        for cand in self.candidates:
            if cand.profile_ref == self.active_profile_name or cand.candidate_id == self.active_profile_name:
                return cand
        return self.candidates[0] if self.candidates else None

    def find_candidate(self, target_ref: Optional[str]) -> Optional[ModelCandidate]:
        if target_ref is None:
            return None
        cleaned = str(target_ref).strip()
        if not cleaned:
            return None
        for cand in self.candidates:
            if (
                cand.candidate_id == cleaned
                or cand.profile_ref == cleaned
                or cleaned in cand.aliases
            ):
                return cand
        return None

    def validate_candidate_switch(
        self,
        *,
        target_ref: str,
        budget_manager: TaskBudgetManager,
        reason_code: str = "",
        required_context_tokens: int = 0,
        has_multimodal: bool = False,
        has_in_flight_side_effect: bool = False,
        evidence_signature: str = "",
    ) -> tuple[Optional[ModelCandidate], Optional[str]]:
        """Check whether switching to target_ref is authorized, safe, and compatible."""
        if self.mode != "adaptive":
            return None, "routing_mode_legacy"
        if self.is_fixed:
            return None, f"fixed_model:{self.fixed_reason}"
        if has_in_flight_side_effect:
            return None, "in_flight_side_effect_unconfirmed"
        if str(reason_code or "").strip().lower() in _DISALLOWED_UPGRADE_REASONS:
            return None, f"disallowed_reason:{reason_code}"
        if self.upgrades_used >= self.max_upgrades:
            return None, "upgrade_limit_reached"

        cand = self.find_candidate(target_ref)
        if cand is None:
            return None, "unauthorized_or_unknown_candidate"

        cur = self.active_candidate()
        if cur is not None and _profile_endpoint_key(cur.profile) == _profile_endpoint_key(cand.profile):
            return None, "same_underlying_model_alias"

        if not cand.supports_tools:
            return None, "candidate_lacks_tool_support"
        if has_multimodal and not cand.supports_vision:
            return None, "candidate_lacks_vision_support"
        if (
            cand.context_window > 0
            and required_context_tokens > 0
            and cand.context_window < required_context_tokens
        ):
            return None, "context_window_too_small"
        if (self.privacy_local_only or budget_manager.max_cost_cny == 0.0) and not cand.is_local:
            return None, "privacy_or_zero_budget_local_only"

        prev_fail_sig = self.failed_candidates.get(cand.candidate_id)
        if prev_fail_sig is not None and prev_fail_sig == evidence_signature:
            return None, "candidate_previously_failed_same_evidence"

        budget_rej = budget_manager.budget_rejection(profile=cand.profile)
        if budget_rej:
            return None, f"budget_rejected:{redact_and_clip(budget_rej, self.redactor, limit=120)}"

        return cand, None

    def mark_candidate_failed(
        self, candidate_ref: Optional[str], *, evidence_signature: str = ""
    ) -> None:
        cand = self.find_candidate(candidate_ref)
        if cand is not None:
            self.failed_candidates[cand.candidate_id] = evidence_signature

    def _record_event(
        self,
        *,
        phase: str,
        step: int,
        from_slot: str,
        to_slot: str,
        reason_code: str,
        applied: bool,
        budget_before_cny: float,
        budget_after_cny: float,
        requested_model: str,
        actual_model: str = "unknown",
        provider_fallback: bool = False,
    ) -> None:
        if len(self.events) >= 20:
            return
        self.events.append(
            {
                "phase": phase,
                "step": int(step),
                "from_slot": redact_and_clip(from_slot, self.redactor, limit=64),
                "to_slot": redact_and_clip(to_slot, self.redactor, limit=64),
                "reason_code": redact_and_clip(reason_code, self.redactor, limit=80),
                "applied": bool(applied),
                "budget_before_cny": round(float(budget_before_cny), 6),
                "budget_after_cny": round(float(budget_after_cny), 6),
                "requested_model": redact_and_clip(requested_model, self.redactor, limit=80),
                "actual_model": redact_and_clip(actual_model or "unknown", self.redactor, limit=80),
                "provider_fallback": bool(provider_fallback),
            }
        )

    def record_actual_usage(
        self,
        *,
        phase: str,
        step: int,
        requested_profile_ref: Optional[str],
        usage: Optional[LLMUsage],
    ) -> None:
        """Record actual returned model from usage; detect provider-internal fallback vs missing usage."""
        if usage is not None:
            uid = id(usage)
            if uid in self._observed_usage_ids:
                return
            self._observed_usage_ids.add(uid)
        req_model = ""
        try:
            prof = self.llm_router.get_profile(requested_profile_ref)
            if prof is not None:
                req_model = str(getattr(prof, "model", "") or "")
        except Exception:
            req_model = ""
        actual_model = (
            str(getattr(usage, "model", "") or "").strip() if usage is not None else ""
        ) or "unknown"
        provider_fallback = bool(
            actual_model != "unknown"
            and req_model
            and actual_model.lower() != req_model.lower()
        )
        if len(self.actual_observations) < 30:
            self.actual_observations.append(
                {
                    "phase": phase,
                    "step": int(step),
                    "requested_slot": str(requested_profile_ref or "default"),
                    "requested_model": redact_and_clip(req_model or "unknown", self.redactor, limit=80),
                    "actual_model": redact_and_clip(actual_model, self.redactor, limit=80),
                    "provider_fallback": provider_fallback,
                }
            )

    def apply_suggestion(
        self,
        *,
        target_ref: str,
        reason_code: str,
        step: int,
        phase: str,
        budget_manager: TaskBudgetManager,
        required_context_tokens: int = 0,
        has_multimodal: bool = False,
        has_in_flight_side_effect: bool = False,
        evidence_signature: str = "",
    ) -> tuple[bool, str]:
        """Validate and apply an explicit model switch suggestion at a safe step boundary."""
        before_rem = budget_manager.remaining_cost_cny()
        cur = self.active_candidate()
        from_slot = str(self.active_profile_name or (cur.candidate_id if cur else "default"))

        cand, reject_reason = self.validate_candidate_switch(
            target_ref=target_ref,
            budget_manager=budget_manager,
            reason_code=reason_code,
            required_context_tokens=required_context_tokens,
            has_multimodal=has_multimodal,
            has_in_flight_side_effect=has_in_flight_side_effect,
            evidence_signature=evidence_signature,
        )
        if cand is None or reject_reason is not None:
            self._record_event(
                phase=phase,
                step=step,
                from_slot=from_slot,
                to_slot=str(target_ref),
                reason_code=reject_reason or "rejected",
                applied=False,
                budget_before_cny=before_rem,
                budget_after_cny=budget_manager.remaining_cost_cny(),
                requested_model=cur.model if cur else "unknown",
            )
            return False, reject_reason or "rejected"

        self.active_profile_name = cand.profile_ref
        self.upgrades_used += 1
        self._record_event(
            phase=phase,
            step=step,
            from_slot=from_slot,
            to_slot=cand.candidate_id,
            reason_code=reason_code or "model_suggestion",
            applied=True,
            budget_before_cny=before_rem,
            budget_after_cny=budget_manager.remaining_cost_cny(),
            requested_model=cand.model,
        )
        return True, "switched"

    async def evaluate_with_decision_router(
        self,
        *,
        step: int,
        goal_prompt: str,
        evidence_summary: str,
        budget_manager: TaskBudgetManager,
        decision_router: Any,
        on_usage: Optional[Callable[[LLMUsage, str], Awaitable[None]]] = None,
        required_context_tokens: int = 0,
        has_multimodal: bool = False,
        has_in_flight_side_effect: bool = False,
        evidence_signature: str = "",
    ) -> tuple[bool, str]:
        """Optional DecisionRouter check when multiple real candidates exist and review is requested.

        Never called on simple tasks, fixed models, or single-candidate tasks.
        """
        if (
            self.mode != "adaptive"
            or self.is_fixed
            or len(self.candidates) <= 1
            or self.upgrades_used >= self.max_upgrades
            or has_in_flight_side_effect
            or decision_router is None
            or not getattr(decision_router, "available", False)
        ):
            return False, "skipped"

        # Check DecisionRouter budget (and fast_utility fallback under max_cost_cny=0) BEFORE calling.
        from brain.worker_stages.verify import _decision_router_budget_rejection

        dr_rej = _decision_router_budget_rejection(
            self.mandate,
            budget_manager.all_usages,
            decision_router,
            llm_router=self.llm_router,
        )
        if dr_rej is None:
            dr_rej = budget_manager.budget_rejection(
                profile=getattr(decision_router, "profile", None)
            )
        if dr_rej:
            return False, "decision_budget_rejected"

        cur = self.active_candidate()
        from_slot = str(self.active_profile_name or (cur.candidate_id if cur else "default"))
        cur_key = _profile_endpoint_key(cur.profile) if cur is not None else None
        upgrade_candidates = [
            c
            for c in self.candidates
            if cur_key is None or _profile_endpoint_key(c.profile) != cur_key
        ]
        upgrade_ids = [c.candidate_id for c in upgrade_candidates]
        if not upgrade_ids:
            return False, "no_distinct_upgrade_candidate"

        before_rem = budget_manager.remaining_cost_cny()
        options = ["keep_current", "replan", "stop_and_explain", *upgrade_ids]
        try:
            answers, usage, backend = await decision_router.decide(
                state={
                    "goal": redact_and_clip(str(goal_prompt or ""), self.redactor, limit=2000),
                    "current_model": cur.candidate_id if cur else "default",
                    "current_model_info": {
                        "model": cur.model if cur else "unknown",
                        "is_local": cur.is_local if cur else False,
                        "supports_tools": cur.supports_tools if cur else True,
                        "supports_vision": cur.supports_vision if cur else True,
                        "context_window": cur.context_window if cur else 0,
                    },
                    "candidate_capabilities": [
                        {
                            "id": c.candidate_id,
                            "model": c.model,
                            "is_local": c.is_local,
                            "supports_tools": c.supports_tools,
                            "supports_vision": c.supports_vision,
                            "context_window": c.context_window,
                        }
                        for c in upgrade_candidates
                    ],
                    "evidence_summary": redact_and_clip(
                        str(evidence_summary or ""), self.redactor, limit=1500
                    ),
                    "remaining_cost_cny": round(budget_manager.remaining_cost_cny(), 6),
                    "remaining_steps": budget_manager.remaining_steps(),
                },
                questions={
                    "routing_action": {
                        "type": "choice",
                        "options": options,
                        "question": (
                            "Based on current execution evidence, gaps, candidate capabilities, "
                            "and remaining budget, should the Worker keep_current model, replan, "
                            "stop_and_explain, or switch to one of the listed candidate models?"
                        ),
                    }
                },
                timeout_sec=2.0,
            )
            if usage is not None and on_usage is not None:
                await on_usage(usage, "decision")
            if backend == "fast_utility":
                self._record_event(
                    phase="execute",
                    step=step,
                    from_slot=from_slot,
                    to_slot=from_slot,
                    reason_code="decision_fast_utility_fallback",
                    applied=False,
                    budget_before_cny=before_rem,
                    budget_after_cny=budget_manager.remaining_cost_cny(),
                    requested_model=cur.model if cur else "unknown",
                )
                return False, "decision_fast_utility_fallback"
            ans = answers.get("routing_action")
            choice = str(
                getattr(ans, "choice", None) or getattr(ans, "value", None) or ""
            ).strip()
            if choice in ("", "keep_current", "replan", "stop_and_explain"):
                resolved_choice = choice or "keep_current"
                self._record_event(
                    phase="execute",
                    step=step,
                    from_slot=from_slot,
                    to_slot=resolved_choice if resolved_choice != "keep_current" else from_slot,
                    reason_code=f"decision_{resolved_choice}",
                    applied=True,
                    budget_before_cny=before_rem,
                    budget_after_cny=budget_manager.remaining_cost_cny(),
                    requested_model=cur.model if cur else "unknown",
                )
                return False, resolved_choice
            if choice not in upgrade_ids:
                self._record_event(
                    phase="execute",
                    step=step,
                    from_slot=from_slot,
                    to_slot=choice,
                    reason_code="decision_hallucinated_candidate",
                    applied=False,
                    budget_before_cny=before_rem,
                    budget_after_cny=budget_manager.remaining_cost_cny(),
                    requested_model=cur.model if cur else "unknown",
                )
                return False, "decision_hallucinated_candidate"
            return self.apply_suggestion(
                target_ref=choice,
                reason_code="decision_router_upgrade",
                step=step,
                phase="execute",
                budget_manager=budget_manager,
                required_context_tokens=required_context_tokens,
                has_multimodal=has_multimodal,
                has_in_flight_side_effect=has_in_flight_side_effect,
                evidence_signature=evidence_signature,
            )
        except Exception as exc:
            logger.debug("Model routing DecisionRouter unavailable: %s", exc)
            return False, "decision_unavailable"

    def to_snapshot(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "is_fixed": self.is_fixed,
            "fixed_reason": self.fixed_reason,
            "candidate_status": self.candidate_status,
            "initial_profile": str(self.initial_profile_name or "default"),
            "active_profile": str(self.active_profile_name or "default"),
            "upgrades_used": self.upgrades_used,
            "max_upgrades": self.max_upgrades,
            "candidates": [
                {
                    "id": c.candidate_id,
                    "model": c.model,
                    "provider": c.provider,
                    "is_local": c.is_local,
                    "supports_tools": c.supports_tools,
                    "supports_vision": c.supports_vision,
                    "context_window": c.context_window,
                    "aliases": list(c.aliases),
                }
                for c in self.candidates
            ],
            "deduped_aliases": dict(self.deduped_aliases),
            "events": list(self.events),
            "actual_observations": list(self.actual_observations),
        }
