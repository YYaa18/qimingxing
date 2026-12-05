from __future__ import annotations

from collections import Counter, defaultdict
from typing import Iterable, List, Literal

from brain.context_builder import estimate_tokens, truncate_to_tokens
from brain.telemetry.models import TraceSpan


def _hard_truncate(text: str, budget: int) -> str:
    if budget <= 0:
        return ""
    result = truncate_to_tokens(text, budget)
    # The shared helper may leave an ellipsis just over very small budgets.
    while result and estimate_tokens(result) > budget:
        result = truncate_to_tokens(result, max(1, budget - 1))
        if estimate_tokens(result) > budget:
            result = result[: max(1, int(len(result) * budget / estimate_tokens(result)))]
    return result


def _one_line(value: str, limit: int = 120) -> str:
    cleaned = " ".join(value.split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _overview(spans: List[TraceSpan]) -> str:
    if not spans:
        return "Trace overview\nNo spans recorded."
    by_trace = defaultdict(list)
    for span in spans:
        by_trace[span.trace_id].append(span)
    lines = []
    for trace_id, records in by_trace.items():
        modes = sorted({record.run_mode for record in records})
        branches = sorted({record.branch for record in records})
        outcomes = Counter(record.outcome for record in records)
        # Root duration covers the whole trace; leaf durations must not be summed.
        parent_ids = {record.parent_span_id for record in records}
        roots = [record for record in records if record.span_id not in parent_ids]
        duration = sum(record.duration_ms for record in roots) or max(
            record.duration_ms for record in records
        )
        prompt = sum(record.prompt_tokens for record in records)
        cached = sum(record.cached_tokens for record in records)
        completion = sum(record.completion_tokens for record in records)
        cost = sum(record.estimated_cost_cny for record in records)
        hit_rate = cached / prompt * 100 if prompt else 0.0
        lines.append(
            f"Trace overview [{trace_id}] mode={','.join(modes)} "
            f"branches={','.join(branches)} steps={len(records)} "
            f"duration={duration}ms tokens={prompt + completion} "
            f"(prompt={prompt}, cached={cached}, completion={completion}, "
            f"cache_hit={hit_rate:.1f}%) cost_cny={cost:.6f} "
            f"outcomes={dict(outcomes)}"
        )
    return "\n".join(lines)


def _pitfalls(spans: List[TraceSpan]) -> str:
    groups = defaultdict(list)
    for span in spans:
        if span.pitfall_code is not None:
            groups[span.pitfall_code.value].append(span)
    if not groups:
        return "Pitfalls\nNone recorded."
    lines = ["Pitfalls (aggregated by code)"]
    ranked = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    for code, records in ranked[:10]:
        components = Counter(record.component for record in records)
        resolved = sum(record.resolved or bool(record.recovery_span_id) for record in records)
        duration = sum(record.duration_ms for record in records)
        lines.append(
            f"- {code}: count={len(records)} resolved={resolved} "
            f"wasted_ms={duration} components={dict(components)}"
        )
        for record in records[:2]:
            detail = record.summary or record.output_preview or record.input_preview
            lines.append(
                f"  {record.span_id} {_one_line(detail)} "
                f"input={_one_line(record.input_preview, 80)} "
                f"error={_one_line(record.output_preview, 80)}"
            )
    return "\n".join(lines)


def _branches(spans: List[TraceSpan]) -> str:
    abandoned = [span for span in spans if span.is_abandoned]
    recovery_ids = {span.recovery_span_id for span in spans if span.recovery_span_id}
    recoveries = [span for span in spans if span.span_id in recovery_ids or span.recovery_span_id]
    final = [
        span for span in spans
        if not span.is_abandoned and (span.outcome == "ok" or span.resolved)
    ]
    if not abandoned and not recoveries and len({span.branch for span in spans}) <= 1:
        return ""
    lines = ["Branch comparison"]
    if abandoned:
        lines.append("Abandoned branch failure points:")
        for span in abandoned[:8]:
            lines.append(
                f"- {span.span_id} branch={span.branch} "
                f"pitfall={span.pitfall_code.value if span.pitfall_code else 'none'} "
                f"{_one_line(span.summary or span.output_preview)}"
            )
    if recoveries:
        lines.append("Recovery path:")
        for span in recoveries[:8]:
            lines.append(
                f"- {span.span_id} branch={span.branch} outcome={span.outcome} "
                f"recovers={span.recovery_span_id or 'see linked recovery'} "
                f"{_one_line(span.summary or span.output_preview)}"
            )
    if final:
        lines.append("Final successful branch:")
        for span in final[-5:]:
            lines.append(
                f"- {span.span_id} branch={span.branch} {_one_line(span.summary)}"
            )
    return "\n".join(lines)


def build_model_trace_digest(
    spans: Iterable[TraceSpan],
    *,
    budget_tokens: int = 1500,
    focus: Literal["pitfalls", "branches", "overview"] = "pitfalls",
) -> str:
    """Build a deterministic, redacted-by-storage trace digest within a hard budget."""
    records: List[TraceSpan] = []
    for item in spans:
        if isinstance(item, TraceSpan):
            records.append(item)
        else:
            try:
                records.append(TraceSpan.model_validate(item))
            except Exception:
                continue
    budget = max(0, int(budget_tokens))
    if budget == 0:
        return ""
    sections = {
        "overview": _overview(records),
        "pitfalls": _pitfalls(records),
        "branches": _branches(records),
    }
    order = ["overview", "pitfalls", "branches"]
    if focus == "branches":
        order = ["overview", "branches", "pitfalls"]
    elif focus == "overview":
        order = ["overview", "pitfalls", "branches"]
    sections = {key: value for key, value in sections.items() if value}
    # Reserve space for section headers, then give each section a fair share.
    selected: List[str] = []
    remaining = budget
    for index, key in enumerate(order):
        value = sections.get(key, "")
        if not value or remaining <= 0:
            continue
        share = remaining if index == len(order) - 1 else max(1, remaining // 2)
        part = _hard_truncate(value, share)
        if part:
            selected.append(part)
            remaining -= estimate_tokens(part)
    return _hard_truncate("\n\n".join(selected), budget)
