from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

from brain.config import AppConfig, ContextBudgetConfig, ProfileConfig
from brain.context_builder import estimate_tokens
from brain.model_catalog import resolve_model_capabilities


@dataclass
class ResolvedContextBudget:
    window: int
    reserved_output: int
    tier_cap: int
    total_input: int
    l0_tokens: int
    tools_tokens: int
    available: int
    l1_cap: int
    summary_cap: int
    recent_cap: int
    recent_floor: int
    l3_total_cap: int
    recall_cap: int
    skills_cap: int
    attachments_cap: int
    context_refs_cap: int
    desktop_cap: int
    tool_loop_max: int
    compaction_trigger_tokens: int
    source: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def estimate_tools_tokens(tools_schema: Optional[List[Dict[str, Any]]]) -> int:
    if not tools_schema:
        return 0
    try:
        raw = json.dumps(tools_schema, ensure_ascii=False)
    except Exception:
        raw = str(tools_schema)
    # Schema JSON is mostly ASCII; the generic estimator already accounts for
    # mixed content. Add a small per-tool wrapper overhead.
    return estimate_tokens(raw) + 8 * len(tools_schema)


def resolve_context_budget(
    *,
    profile: ProfileConfig,
    config: AppConfig,
    system_prompt: str,
    tools_schema: Optional[List[Dict[str, Any]]] = None,
    has_facts: bool = False,
    has_summary: bool = False,
) -> ResolvedContextBudget:
    cfg: ContextBudgetConfig = config.context_budget
    caps = resolve_model_capabilities(
        profile.provider_id,
        profile.model,
        fallback_context_window=cfg.fallback_context_window,
        fallback_max_output=8192,
    )
    window = int(profile.context_window or caps.context_window or cfg.fallback_context_window)
    max_output = int(profile.max_output_tokens or caps.max_output_tokens or 0)
    request_max = int(profile.request_max_tokens or cfg.request_max_tokens or 8192)
    request_max = max(1024, request_max)
    reserved_output = max(1024, min(max_output or request_max, request_max))

    tier_cap = min(64000, max(16000, int(cfg.input_tier_tokens or 32000)))
    raw_target = min(tier_cap, max(8000, int(window * 0.25)))
    total_input = max(4096, min(raw_target, window - reserved_output - 2048))

    l0_tokens = estimate_tokens(system_prompt)
    tools_tokens = estimate_tools_tokens(tools_schema)
    available = max(512, total_input - l0_tokens - tools_tokens)

    l1_floor = min(cfg.l1_profile_floor_tokens, available) if has_facts else 0
    summary_floor = min(cfg.l2_summary_floor_tokens, available) if has_summary else 0
    recent_floor = min(cfg.l2_recent_floor_tokens, available)

    floors_total = l1_floor + summary_floor + recent_floor
    if floors_total > available:
        # Small windows cannot satisfy every floor; scale them down while
        # keeping the relative order. L3 gets nothing in this case.
        scale = available / max(1, floors_total)
        l1_cap = max(0, int(l1_floor * scale))
        summary_cap = max(0, int(summary_floor * scale))
        recent_cap = max(0, available - l1_cap - summary_cap)
        l3_total_cap = 0
        recent_floor = max(0, min(recent_floor, recent_cap))
    else:
        # Reserve the recent floor and give L1/summary their caps when room
        # allows. L3 only consumes what remains after those reservations.
        l1_cap = min(cfg.l1_profile_tokens, available - summary_floor - recent_floor) if has_facts else 0
        l1_cap = max(l1_cap, l1_floor)
        summary_cap = (
            min(cfg.l2_summary_tokens, available - l1_cap - recent_floor)
            if has_summary
            else 0
        )
        summary_cap = max(summary_cap, summary_floor)
        l3_total_cap = min(
            int(total_input * cfg.l3_total_ratio),
            max(0, available - l1_cap - summary_cap - recent_floor),
        )
        recent_cap = max(0, available - l1_cap - summary_cap - l3_total_cap)

    recall_cap = min(cfg.l3_recall_tokens, l3_total_cap)
    skills_cap = min(cfg.l3_skills_tokens, l3_total_cap)
    attachments_cap = min(cfg.l3_attachments_tokens, l3_total_cap)
    context_refs_cap = min(cfg.l3_context_refs_tokens, l3_total_cap)
    desktop_cap = min(cfg.l3_desktop_ocr_tokens, l3_total_cap)

    tool_loop_max = min(
        96000,
        max(4096, window - reserved_output - total_input - tools_tokens),
    )
    compaction_trigger_tokens = max(2048, int(tool_loop_max * 0.75))

    return ResolvedContextBudget(
        window=window,
        reserved_output=reserved_output,
        tier_cap=tier_cap,
        total_input=total_input,
        l0_tokens=l0_tokens,
        tools_tokens=tools_tokens,
        available=available,
        l1_cap=l1_cap,
        summary_cap=summary_cap,
        recent_cap=recent_cap,
        recent_floor=recent_floor,
        l3_total_cap=l3_total_cap,
        recall_cap=recall_cap,
        skills_cap=skills_cap,
        attachments_cap=attachments_cap,
        context_refs_cap=context_refs_cap,
        desktop_cap=desktop_cap,
        tool_loop_max=tool_loop_max,
        compaction_trigger_tokens=compaction_trigger_tokens,
        source=(
            caps.source
            if profile.capability_source in ("", "default")
            else profile.capability_source
        ),
    )


@dataclass(frozen=True)
class WorkerContextBudget:
    """Three-layer effective context budget for long-horizon Worker loops.

    Follows the industry pattern (Claude Code / Codex CLI / Manus):
    1. Reserve output headroom + compaction safety buffer from true model window.
    2. Cap effective working context at ``quality_cap`` to prevent Context Rot
       and prefill latency spikes on 1M-window models.
    3. Split triggers into Stage-0 soft lossless folding (72%), Stage-1 semantic
       compaction (88%), and emergency folding (96%).
    """

    window: int
    output_reserve: int
    compaction_buffer: int
    effective_limit: int
    soft_fold_tokens: int
    hard_compact_tokens: int
    emergency_tokens: int
    source: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def resolve_worker_context_budget(
    *,
    profile: Optional[ProfileConfig],
    config: AppConfig,
    quality_cap: Optional[int] = None,
) -> WorkerContextBudget:
    """Resolve model-aware Worker compaction thresholds from profile + catalog.

    Slow router/reasoning models (e.g. ``step-router-v1``, ``deepseek-v4-pro``)
    use a latency-safe ``64K`` effective cap so per-turn prefill stays inside
    TTFT limits and avoids timeout failovers that wipe KV-cache. Fast
    large-context models keep the ``160K`` anti-context-rot cap.
    """
    from brain.llm.gateway import is_slow_model_name

    cfg: ContextBudgetConfig = getattr(config, "context_budget", None) or ContextBudgetConfig()
    fallback_window = max(8_192, int(getattr(cfg, "fallback_context_window", 64_000) or 64_000))
    request_max = max(1_024, int(getattr(cfg, "request_max_tokens", 8_192) or 8_192))

    model_name = ""
    if profile is not None:
        provider_id = str(
            getattr(profile, "provider_id", "") or getattr(profile, "provider", "") or ""
        )
        model_name = str(getattr(profile, "model", "") or "")
        caps = resolve_model_capabilities(
            provider_id,
            model_name,
            fallback_context_window=fallback_window,
            fallback_max_output=request_max,
        )
        profile_window = int(getattr(profile, "context_window", 0) or 0)
        window = int(profile_window or caps.context_window or fallback_window)
        max_output = int(
            getattr(profile, "max_output_tokens", 0)
            or caps.max_output_tokens
            or getattr(profile, "request_max_tokens", 0)
            or request_max
        )
        if profile_window > 0:
            source = str(getattr(profile, "capability_source", "") or "profile")
        else:
            source = caps.source
    else:
        window = fallback_window
        max_output = request_max
        source = "fallback"

    resolved_quality_cap = (
        int(quality_cap)
        if quality_cap is not None
        else (64_000 if is_slow_model_name(model_name) else 160_000)
    )

    window = max(8_192, window)
    output_reserve = min(max(4_096, min(max_output, 32_000)), max(2_048, window // 4))
    compaction_buffer = min(24_000, max(4_096, int(window * 0.08)))
    raw_effective = max(8_000, window - output_reserve - compaction_buffer)
    effective_limit = min(raw_effective, max(16_000, resolved_quality_cap))

    soft_fold_tokens = max(4_096, int(effective_limit * 0.72))
    hard_compact_tokens = max(soft_fold_tokens + 1_024, int(effective_limit * 0.88))
    emergency_tokens = max(hard_compact_tokens + 1_024, int(effective_limit * 0.96))

    return WorkerContextBudget(
        window=window,
        output_reserve=output_reserve,
        compaction_buffer=compaction_buffer,
        effective_limit=effective_limit,
        soft_fold_tokens=soft_fold_tokens,
        hard_compact_tokens=hard_compact_tokens,
        emergency_tokens=emergency_tokens,
        source=source,
    )
