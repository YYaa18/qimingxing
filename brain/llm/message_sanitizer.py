from __future__ import annotations

import copy
import json
import logging
from typing import Any, Dict, List, Tuple

logger = logging.getLogger("qimingxing.llm.sanitizer")

_SYNTHETIC_TOOL_REPLY = (
    "[系统自动修复] 该工具调用结果因中断或截断缺失，已自动补齐占位以继续任务。"
)
_CONTINUATION_USER_MSG = "请基于以上进展继续完成任务并输出最终结果。"


def _normalize_tool_call(raw_tc: Any, fallback_idx: int) -> Tuple[Dict[str, Any], bool]:
    changed = False
    tc = copy.deepcopy(raw_tc) if isinstance(raw_tc, dict) else {}
    if not isinstance(raw_tc, dict):
        changed = True
    tc_id = str(tc.get("id") or "").strip()
    if not tc_id:
        tc_id = f"repaired_call_{fallback_idx}"
        tc["id"] = tc_id
        changed = True
    if tc.get("type") != "function":
        tc["type"] = "function"
        changed = True
    fn = tc.get("function")
    if not isinstance(fn, dict):
        fn = {"name": str(tc.get("name") or "unknown_tool"), "arguments": "{}"}
        tc["function"] = fn
        changed = True
    if not str(fn.get("name") or "").strip():
        fn["name"] = "unknown_tool"
        changed = True
    raw_args = fn.get("arguments")
    if isinstance(raw_args, dict):
        fn["arguments"] = json.dumps(raw_args, ensure_ascii=False)
        changed = True
    elif not isinstance(raw_args, str):
        fn["arguments"] = "{}"
        changed = True
    else:
        stripped = raw_args.strip()
        if not stripped:
            if raw_args != "{}":
                fn["arguments"] = "{}"
                changed = True
        else:
            try:
                parsed = json.loads(stripped)
                if not isinstance(parsed, dict):
                    fn["arguments"] = json.dumps({"value": parsed}, ensure_ascii=False)
                    changed = True
            except (TypeError, ValueError):
                fn["arguments"] = "{}"
                changed = True
    return tc, changed


def sanitize_messages_for_llm(
    messages: List[Dict[str, Any]],
    *,
    allow_trailing_assistant: bool = False,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Validate and auto-repair common OpenAI/DeepSeek/StepFun HTTP 400 protocol errors.

    Fixes:
    1. Orphaned `role=="tool"` messages without a preceding `assistant.tool_calls` match.
    2. Missing `role=="tool"` responses after `assistant.tool_calls` (injects placeholder).
    3. Duplicate `tool_call_id` responses for the same assistant turn.
    4. Malformed `tool_calls[*].function.arguments` JSON strings or missing IDs.
    5. Trailing `role=="assistant"` message without `prefix: true`.

    Returns `(messages_out, repair_notes)`. When input is already protocol-valid,
    returns the original list untouched with an empty `repair_notes`.
    """
    if not messages:
        return messages, []

    repaired: List[Dict[str, Any]] = []
    notes: List[str] = []
    changed = False
    i = 0
    total = len(messages)
    synth_counter = 0

    while i < total:
        msg = messages[i]
        if not isinstance(msg, dict):
            notes.append(f"dropped_non_dict_message@{i}")
            changed = True
            i += 1
            continue

        role = str(msg.get("role") or "").strip()
        if not role:
            notes.append(f"dropped_roleless_message@{i}")
            changed = True
            i += 1
            continue

        if role == "tool":
            # Any `tool` message reached here was NOT paired with an immediately
            # preceding assistant `tool_calls` turn. Drop orphan to prevent 400.
            notes.append(f"dropped_orphan_tool@{i}")
            changed = True
            i += 1
            continue

        raw_tcs = msg.get("tool_calls") if role == "assistant" else None
        if role == "assistant" and isinstance(raw_tcs, list) and raw_tcs:
            norm_tcs: List[Dict[str, Any]] = []
            expected_ids: List[str] = []
            seen_tc_ids: set[str] = set()
            asst_changed = False
            for raw_tc in raw_tcs:
                synth_counter += 1
                ntc, tc_changed = _normalize_tool_call(raw_tc, synth_counter)
                if tc_changed:
                    asst_changed = True
                    notes.append(f"normalized_tool_call:{ntc['id']}")
                tc_id = ntc["id"]
                if tc_id in seen_tc_ids:
                    tc_id = f"{tc_id}_{synth_counter}"
                    ntc["id"] = tc_id
                    asst_changed = True
                    notes.append(f"deduped_tool_call_id:{tc_id}")
                seen_tc_ids.add(tc_id)
                expected_ids.append(tc_id)
                norm_tcs.append(ntc)

            asst_msg = copy.deepcopy(msg) if asst_changed else msg
            if asst_changed:
                asst_msg["tool_calls"] = norm_tcs
                changed = True
            repaired.append(asst_msg)

            # Consume all immediately following role=="tool" messages and align
            # them strictly to `expected_ids`.
            j = i + 1
            matched_tools: Dict[str, Dict[str, Any]] = {}
            while j < total and isinstance(messages[j], dict) and messages[j].get("role") == "tool":
                tmsg = messages[j]
                tid = str(tmsg.get("tool_call_id") or "").strip()
                if tid in seen_tc_ids and tid not in matched_tools:
                    matched_tools[tid] = tmsg
                elif tid in matched_tools:
                    notes.append(f"dropped_duplicate_tool_reply:{tid}")
                    changed = True
                else:
                    notes.append(f"dropped_unmatched_tool_reply:{tid or j}")
                    changed = True
                j += 1

            # Check if original order already matched expected_ids 1:1
            orig_slice = messages[i + 1 : j]
            if (
                len(orig_slice) != len(expected_ids)
                or [str(m.get("tool_call_id") or "") for m in orig_slice] != expected_ids
            ):
                changed = True

            for tid in expected_ids:
                existing = matched_tools.get(tid)
                if existing is not None:
                    repaired.append(existing)
                else:
                    notes.append(f"synthesized_missing_tool_reply:{tid}")
                    changed = True
                    repaired.append(
                        {
                            "role": "tool",
                            "tool_call_id": tid,
                            "content": _SYNTHETIC_TOOL_REPLY,
                        }
                    )
            i = j
            continue

        repaired.append(msg)
        i += 1

    # Guard against trailing `assistant` message (DeepSeek/OpenAI beta prefix 400).
    if (
        not allow_trailing_assistant
        and repaired
        and repaired[-1].get("role") == "assistant"
        and not repaired[-1].get("prefix")
    ):
        last = repaired[-1]
        has_content = bool(str(last.get("content") or "").strip())
        has_tcs = bool(last.get("tool_calls"))
        if not has_content and not has_tcs:
            repaired.pop()
            notes.append("dropped_empty_trailing_assistant")
            changed = True
        else:
            repaired.append({"role": "user", "content": _CONTINUATION_USER_MSG})
            notes.append("appended_continuation_after_trailing_assistant")
            changed = True

    if not changed:
        return messages, []

    logger.warning(
        "Auto-repaired LLM message history before request (%d fixes: %s)",
        len(notes),
        ", ".join(notes[:6]),
    )
    return repaired, notes
