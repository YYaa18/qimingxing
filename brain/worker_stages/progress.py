from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Sequence, Set, Tuple

from brain.worker import path_within
from brain.worker_stages.outcome import redact_and_clip

ProgressKind = Literal[
    "new_evidence",
    "stagnant_duplicate",
    "empty_result",
    "error_or_blocked",
    "permission_denied",
    "unconfirmed_write",
    "unknown",
]

_SIDE_EFFECT_TOOLS: frozenset[str] = frozenset(
    {
        "file_write",
        "file_edit",
        "doc_generate",
        "doc_rename",
        "doc_match_rename",
        "sheet_generate",
        "sheet_transform",
        "sheet_save_view",
        "sheet_propose_diff",
        "wiki_create_doc",
        "wiki_update_doc",
        "macos_mail_draft",
        "macos_calendar_create",
        "macos_notes_create",
        "macos_reminders_create",
        "shell_exec",
    }
)

_META_TOOLS: frozenset[str] = frozenset(
    {"plan_update", "tool_expand", "read_observation", "observation_read", "ask_user"}
)


def _content_hash(text: str) -> str:
    norm = " ".join(str(text or "").strip().split())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def _extract_step_preview(step: Any) -> Optional[str]:
    """Read real ToolTraceStep.output_preview first, falling back to output if absent."""
    preview = getattr(step, "output_preview", None)
    if preview is not None:
        return str(preview)
    output = getattr(step, "output", None)
    if output is not None:
        return str(output)
    return None


def _extract_step_sources(step: Any) -> List[str]:
    raw_sources = getattr(step, "sources", None)
    if not isinstance(raw_sources, list):
        return []
    keys: List[str] = []
    for item in raw_sources:
        if isinstance(item, dict):
            key = str(
                item.get("url")
                or item.get("uri")
                or item.get("id")
                or item.get("title")
                or ""
            ).strip()
        else:
            key = str(item or "").strip()
        if key and key not in keys:
            keys.append(key)
    return sorted(keys)


def _is_explicit_empty_collection(raw_preview: Optional[str]) -> bool:
    """Return True ONLY for explicit empty collections/nulls; numeric 0 is valid data, NOT empty."""
    if raw_preview is None:
        return False
    out = raw_preview.strip()
    if not out:
        return False
    if out in ("[]", "{}", "null", "None", '""'):
        return True
    try:
        parsed = json.loads(out)
        if parsed in ([], {}, None, ""):
            return True
        if isinstance(parsed, dict):
            for key in ("items", "results", "rows", "matches", "data"):
                if key in parsed and parsed[key] == []:
                    return True
    except Exception:
        pass
    return False


def _artifact_stat(raw_path: str) -> Optional[Tuple[str, float, int]]:
    try:
        p = Path(raw_path).expanduser().resolve()
        if not p.is_file():
            return None
        st = p.stat()
        return (str(p), round(float(st.st_mtime), 3), int(st.st_size))
    except OSError:
        return None


@dataclass
class StepProgressSignal:
    kind: ProgressKind
    has_new_evidence: bool
    content_hash: str = ""
    is_empty_result: bool = False
    reason: str = ""


class WorkerProgressTracker:
    """Task-scoped objective progress, evidence, gap, and conflict tracker (W7.1–W7.3).

    - Preserves original_goal immutably; explicit user scope changes are recorded with source.
    - Separates objective tool/artifact evidence from model self-claims (plan_update/notes).
    - Distinguishes genuine new evidence from stagnant duplicates (same output across queries,
      or A/B alternating loops with no new content) without keyword or fixed-count heuristics.
    - Tracks artifact versions and confirmed non-replayable writes for targeted rework.
    """

    def __init__(
        self,
        *,
        original_goal: str,
        acceptance_criteria: Sequence[str] = (),
        allowed_roots: Sequence[str] = (),
    ) -> None:
        self.original_goal: str = str(original_goal or "").strip()
        self.acceptance_criteria: List[str] = [
            str(c).strip() for c in (acceptance_criteria or ()) if str(c).strip()
        ][:20]
        self.allowed_roots: List[str] = [str(r) for r in (allowed_roots or ()) if str(r).strip()]

        self.version: int = 1
        self.scope_changes: List[Dict[str, str]] = []
        self.evidence_entries: List[Dict[str, Any]] = []
        self._seen_step_keys: Set[Tuple[int, str, str]] = set()
        self._seen_content_hashes: Set[str] = set()
        self._seen_source_hashes: Set[str] = set()
        self._recent_step_hashes: List[str] = []

        self.model_claims: List[Dict[str, Any]] = []
        self.gaps: List[Dict[str, str]] = []
        self.truncated_gaps_count: int = 0
        self.conflicts: List[Dict[str, str]] = []
        self.artifact_versions: Dict[str, Dict[str, Any]] = {}
        self.confirmed_writes: List[Dict[str, Any]] = []
        self._confirmed_write_keys: Set[str] = set()
        self.last_signal: Optional[StepProgressSignal] = None

    @classmethod
    def from_checkpoint(
        cls,
        checkpoint: Optional[Dict[str, Any]],
        *,
        original_goal: str,
        acceptance_criteria: Sequence[str] = (),
        allowed_roots: Sequence[str] = (),
    ) -> "WorkerProgressTracker":
        cp = checkpoint if isinstance(checkpoint, dict) else {}
        raw = cp.get("worker_progress_v1")
        data = raw if isinstance(raw, dict) else {}
        orig = str(data.get("original_goal") or original_goal or "").strip()
        criteria = (
            list(data.get("acceptance_criteria") or [])
            if isinstance(data.get("acceptance_criteria"), list) and data.get("acceptance_criteria")
            else list(acceptance_criteria or ())
        )
        tracker = cls(
            original_goal=orig,
            acceptance_criteria=criteria,
            allowed_roots=allowed_roots,
        )
        if not data:
            return tracker

        tracker.version = max(1, int(data.get("version") or 1))
        for sc in data.get("scope_changes") or []:
            if isinstance(sc, dict):
                tracker.scope_changes.append(
                    {
                        "source": str(sc.get("source") or ""),
                        "summary": str(sc.get("summary") or ""),
                    }
                )
        for ev in data.get("evidence_entries") or []:
            if isinstance(ev, dict):
                tracker.evidence_entries.append(dict(ev))
                s_idx = int(ev.get("step") or 0)
                t_name = str(ev.get("tool") or "")
                c_hash = str(ev.get("content_hash") or "")
                c_only = str(ev.get("content_only_hash") or c_hash)
                tracker._seen_step_keys.add((s_idx, t_name, c_hash))
                if c_hash:
                    tracker._recent_step_hashes.append(c_hash)
                if c_only and ev.get("status") == "ok" and not ev.get("is_empty_result"):
                    tracker._seen_content_hashes.add(c_only)
                raw_sh = ev.get("source_hashes")
                if isinstance(raw_sh, list) and raw_sh:
                    for sh in raw_sh:
                        if str(sh).strip():
                            tracker._seen_source_hashes.add(str(sh).strip())
                else:
                    for sk in ev.get("sources") or []:
                        if str(sk).strip():
                            tracker._seen_source_hashes.add(_content_hash(str(sk).strip()))
        tracker._recent_step_hashes = tracker._recent_step_hashes[-8:]
        for mc in data.get("model_claims") or []:
            if isinstance(mc, dict):
                tracker.model_claims.append(dict(mc))
        for g in data.get("gaps") or []:
            if isinstance(g, dict):
                tracker.gaps.append({str(k): str(v) for k, v in g.items()})
        tracker.truncated_gaps_count = max(0, int(data.get("truncated_gaps_count") or 0))
        for cf in data.get("conflicts") or []:
            if isinstance(cf, dict):
                tracker.conflicts.append({str(k): str(v) for k, v in cf.items()})
        for cw in data.get("confirmed_writes") or []:
            if isinstance(cw, dict):
                key = str(cw.get("key") or "")
                if key and key not in tracker._confirmed_write_keys:
                    tracker._confirmed_write_keys.add(key)
                    tracker.confirmed_writes.append(dict(cw))

        # Re-verify restored artifacts on disk; missing or revoked artifacts become open gaps.
        raw_arts = data.get("artifact_versions")
        if isinstance(raw_arts, dict):
            for path_str, meta in raw_arts.items():
                if not isinstance(meta, dict):
                    continue
                if tracker.allowed_roots and not path_within(path_str, tracker.allowed_roots):
                    tracker.add_gap(
                        code="artifact_authorization_revoked",
                        summary=f"历史产物超出当前授权目录：{Path(path_str).name}",
                        target_ref=Path(path_str).name,
                    )
                    continue
                stat = _artifact_stat(path_str)
                if stat is None:
                    tracker.add_gap(
                        code="artifact_missing_on_restore",
                        summary=f"历史产物已不存在：{Path(path_str).name}",
                        target_ref=Path(path_str).name,
                    )
                    continue
                resolved, mtime, size = stat
                tracker.artifact_versions[resolved] = {
                    "name": Path(resolved).name,
                    "mtime": mtime,
                    "size": size,
                    "version": int(meta.get("version") or 1),
                    "step": int(meta.get("step") or 0),
                }
        return tracker

    def record_user_scope_change(
        self,
        *,
        source: str,
        content: str,
        redactor: Optional[Callable[[str], str]] = None,
    ) -> None:
        cleaned = redact_and_clip(str(content or "").strip(), redactor, limit=240)
        if not cleaned:
            return
        entry = {"source": str(source or "user"), "summary": cleaned}
        if entry not in self.scope_changes:
            self.scope_changes.append(entry)
            self.scope_changes = self.scope_changes[-10:]
            self.version += 1

    def record_model_claim(
        self,
        *,
        kind: str,
        detail: str,
        redactor: Optional[Callable[[str], str]] = None,
    ) -> None:
        """Record a model self-assertion (milestone/fact/note) separately from objective evidence."""
        cleaned = redact_and_clip(str(detail or "").strip(), redactor, limit=200)
        if not cleaned:
            return
        self.model_claims.append({"kind": str(kind), "detail": cleaned})
        self.model_claims = self.model_claims[-20:]

    def add_gap(
        self,
        *,
        code: str,
        summary: str,
        target_ref: str = "",
        redactor: Optional[Callable[[str], str]] = None,
    ) -> None:
        item = {
            "code": str(code or "open_gap")[:64],
            "summary": redact_and_clip(str(summary or ""), redactor, limit=200),
            "target_ref": redact_and_clip(str(target_ref or ""), redactor, limit=80),
        }
        if any(
            g.get("code") == item["code"] and g.get("summary") == item["summary"]
            for g in self.gaps
        ):
            return
        if len(self.gaps) >= 20:
            self.truncated_gaps_count += 1
            return
        self.gaps.append(item)

    def resolve_gap(self, *, code: Optional[str] = None, target_ref: Optional[str] = None) -> None:
        before = len(self.gaps)
        self.gaps = [
            g
            for g in self.gaps
            if not (
                (code is None or g.get("code") == code)
                and (target_ref is None or g.get("target_ref") == target_ref)
            )
        ]
        if len(self.gaps) != before:
            self.version += 1

    def add_conflict(
        self,
        *,
        summary: str,
        sources: Sequence[str] = (),
        redactor: Optional[Callable[[str], str]] = None,
    ) -> None:
        safe_sources = [
            redact_and_clip(str(s), redactor, limit=80)
            for s in sources[:4]
            if str(s).strip()
        ]
        item = {
            "summary": redact_and_clip(str(summary or ""), redactor, limit=200),
            "sources": ",".join(safe_sources),
        }
        if item not in self.conflicts and len(self.conflicts) < 10:
            self.conflicts.append(item)
            self.version += 1

    def record_step(
        self,
        step_idx: int,
        step: Any,
        *,
        artifact_paths: Iterable[str] = (),
        redactor: Optional[Callable[[str], str]] = None,
    ) -> StepProgressSignal:
        """Observe a completed ToolTraceStep idempotently and classify progress vs stagnation."""
        tool_name = str(getattr(step, "tool_name", "") or "tool").strip()
        status = str(getattr(step, "status", "") or "unknown").strip().lower()
        summary = str(getattr(step, "summary", "") or "")
        raw_preview = _extract_step_preview(step)
        output = raw_preview if raw_preview is not None else ""
        source_keys = _extract_step_sources(step)
        source_hashes = [_content_hash(s) for s in source_keys]
        redacted_sources = [
            redact_and_clip(s, redactor, limit=160) for s in source_keys[:6]
        ]
        arguments = getattr(step, "arguments", None)
        if not isinstance(arguments, dict):
            arguments = {}

        # P0-2 / P1-2: Keep stable dedup hashes separate from redacted display sources.
        has_preview_text = bool(output.strip())
        payload_for_hash = output if has_preview_text else summary
        c_hash = _content_hash(
            f"{status}:{payload_for_hash}:sources={','.join(source_hashes)}"
        )
        content_only_hash = _content_hash(f"{status}:{payload_for_hash}")
        step_key = (int(step_idx), tool_name, c_hash)

        # Idempotency guard for repeated callbacks
        if step_key in self._seen_step_keys:
            return self.last_signal or StepProgressSignal(
                kind="unknown", has_new_evidence=False, content_hash=c_hash, reason="duplicate_callback"
            )
        self._seen_step_keys.add(step_key)

        # Update artifact versions and detect any new or modified deliverable
        artifact_updated = False
        for raw_p in artifact_paths or ():
            if self.allowed_roots and not path_within(str(raw_p), self.allowed_roots):
                continue
            stat = _artifact_stat(str(raw_p))
            if stat is None:
                continue
            resolved, mtime, size = stat
            prev = self.artifact_versions.get(resolved)
            if prev is None or prev.get("mtime") != mtime or prev.get("size") != size:
                next_ver = (int(prev.get("version") or 0) + 1) if prev is not None else 1
                self.artifact_versions[resolved] = {
                    "name": Path(resolved).name,
                    "mtime": mtime,
                    "size": size,
                    "version": next_ver,
                    "step": int(step_idx),
                }
                artifact_updated = True
                self.resolve_gap(code="artifact_missing_on_restore", target_ref=Path(resolved).name)

        # Track confirmed non-replayable side-effect writes
        if tool_name in _SIDE_EFFECT_TOOLS and status == "ok":
            target_hint = str(
                arguments.get("path")
                or arguments.get("file_path")
                or arguments.get("output_path")
                or arguments.get("title")
                or ""
            ).strip()
            write_key = f"{tool_name}:{target_hint or c_hash}"
            if write_key not in self._confirmed_write_keys:
                self._confirmed_write_keys.add(write_key)
                self.confirmed_writes.append(
                    {
                        "key": redact_and_clip(write_key, redactor, limit=120),
                        "tool": tool_name,
                        "step": int(step_idx),
                        "target": redact_and_clip(
                            Path(target_hint).name if target_hint else "",
                            redactor,
                            limit=80,
                        ),
                    }
                )
                self.confirmed_writes = self.confirmed_writes[-20:]

        # Classify objective progress signal (W7.2a, P0-2, P1-2)
        is_empty = status == "ok" and _is_explicit_empty_collection(raw_preview)
        new_independent_sources = [
            sh for sh in source_hashes if sh not in self._seen_source_hashes
        ]
        is_perm_denied = status == "denied" or (
            status in ("error", "blocked")
            and any(
                tok in (summary + " " + output).lower()
                for tok in ("permission_denied", "approval_denied", "unauthorized", "forbidden", "权限拒绝", "未获授权")
            )
        )

        if is_perm_denied:
            signal = StepProgressSignal(
                kind="permission_denied",
                has_new_evidence=False,
                content_hash=c_hash,
                reason=redact_and_clip(summary or "permission_denied", redactor, limit=120),
            )
            self.add_gap(
                code="permission_denied",
                summary=f"{tool_name} 被权限策略拒绝",
                target_ref=tool_name,
                redactor=redactor,
            )
        elif status in ("error", "failed", "blocked", "timeout"):
            if tool_name in _SIDE_EFFECT_TOOLS and status == "timeout":
                signal = StepProgressSignal(
                    kind="unconfirmed_write",
                    has_new_evidence=False,
                    content_hash=c_hash,
                    reason=f"{tool_name} 写入回执不明（timeout）",
                )
                self.add_gap(
                    code="unconfirmed_write",
                    summary=f"{tool_name} 写入超时，回执未确认，禁止盲目重试",
                    target_ref=tool_name,
                    redactor=redactor,
                )
            else:
                signal = StepProgressSignal(
                    kind="error_or_blocked",
                    has_new_evidence=False,
                    content_hash=c_hash,
                    reason=redact_and_clip(summary or status, redactor, limit=120),
                )
        elif tool_name in _META_TOOLS:
            signal = StepProgressSignal(
                kind="unknown",
                has_new_evidence=False,
                content_hash=c_hash,
                reason="meta_tool",
            )
        elif artifact_updated:
            self._seen_content_hashes.add(content_only_hash)
            self._seen_source_hashes.update(source_hashes)
            self._recent_step_hashes.append(c_hash)
            self._recent_step_hashes = self._recent_step_hashes[-8:]
            signal = StepProgressSignal(
                kind="new_evidence",
                has_new_evidence=True,
                content_hash=c_hash,
                is_empty_result=False,
                reason="artifact_updated",
            )
            self.version += 1
        elif is_empty:
            is_repeat_empty = c_hash in self._recent_step_hashes
            self._recent_step_hashes.append(c_hash)
            self._recent_step_hashes = self._recent_step_hashes[-8:]
            signal = StepProgressSignal(
                kind="stagnant_duplicate" if is_repeat_empty else "empty_result",
                has_new_evidence=False,
                content_hash=c_hash,
                is_empty_result=True,
                reason="repeated_empty_result" if is_repeat_empty else "empty_result",
            )
        elif not has_preview_text and not source_hashes and not summary.strip():
            # Missing preview with no summary and no sources -> unknown (not falsely empty)
            signal = StepProgressSignal(
                kind="unknown",
                has_new_evidence=False,
                content_hash=c_hash,
                is_empty_result=False,
                reason="missing_output_preview",
            )
        elif new_independent_sources:
            self._seen_content_hashes.add(content_only_hash)
            self._seen_source_hashes.update(source_hashes)
            self._recent_step_hashes.append(c_hash)
            self._recent_step_hashes = self._recent_step_hashes[-8:]
            signal = StepProgressSignal(
                kind="new_evidence",
                has_new_evidence=True,
                content_hash=c_hash,
                is_empty_result=False,
                reason="new_independent_source",
            )
            self.version += 1
        elif content_only_hash in self._seen_content_hashes:
            self._recent_step_hashes.append(c_hash)
            self._recent_step_hashes = self._recent_step_hashes[-8:]
            signal = StepProgressSignal(
                kind="stagnant_duplicate",
                has_new_evidence=False,
                content_hash=c_hash,
                is_empty_result=False,
                reason="identical_content_no_new_evidence",
            )
        else:
            self._seen_content_hashes.add(content_only_hash)
            self._seen_source_hashes.update(source_hashes)
            self._recent_step_hashes.append(c_hash)
            self._recent_step_hashes = self._recent_step_hashes[-8:]
            signal = StepProgressSignal(
                kind="new_evidence",
                has_new_evidence=True,
                content_hash=c_hash,
                is_empty_result=False,
                reason="new_content_observed",
            )
            self.version += 1

        # Append bounded evidence entry with redacted display sources + stable hashes
        entry = {
            "step": int(step_idx),
            "tool": tool_name,
            "status": status,
            "kind": signal.kind,
            "content_hash": c_hash,
            "content_only_hash": content_only_hash,
            "is_empty_result": is_empty,
            "sources": redacted_sources[:4],
            "source_hashes": source_hashes[:6],
            "preview": redact_and_clip(
                output if has_preview_text else summary, redactor, limit=160
            ),
        }
        self.evidence_entries.append(entry)
        if len(self.evidence_entries) > 40:
            self.evidence_entries = self.evidence_entries[:10] + self.evidence_entries[-30:]

        self.last_signal = signal
        return signal

    def evidence_fingerprint(self) -> str:
        raw = f"v{self.version}:ev{len(self.evidence_entries)}:gaps{len(self.gaps)}:arts{len(self.artifact_versions)}:last{self.last_signal.content_hash if self.last_signal else ''}"
        return raw

    def decision_state_fingerprint(self) -> str:
        """Stable fingerprint for routing-decision dedup (P1-1).

        Changes ONLY on meaningful state transitions (new evidence version,
        new content hash, gap changes, artifact changes, scope changes),
        NOT on raw step count or message count.
        """
        last_kind = self.last_signal.kind if self.last_signal is not None else "none"
        last_hash = self.last_signal.content_hash if self.last_signal is not None else ""
        gap_sig = ",".join(g.get("code", "") for g in self.gaps[:6])
        return (
            f"v{self.version}:sc{len(self.scope_changes)}:arts{len(self.artifact_versions)}"
            f":gaps[{gap_sig}]:{last_kind}:{last_hash}"
        )

    def build_verification_evidence_entries(
        self,
        base_refs: Sequence[str],
        *,
        trace_steps: Sequence[Any] = (),
        redactor: Optional[Callable[[str], str]] = None,
    ) -> List[Dict[str, Any]]:
        """Build the complete, retrievable evidence catalog behind the Critic index.

        Every successful non-meta tool step is retained without a fixed item
        cap. The Critic prompt only receives a compact indexed summary and can
        fetch full details/sources/archives through evidence_search/evidence_read.
        """
        entries: List[Dict[str, Any]] = []
        for meta in list(self.artifact_versions.values()):
            entries.append(
                {
                    "kind": "artifact",
                    "name": str(meta.get("name") or ""),
                    "version": int(meta.get("version") or 0),
                    "size": int(meta.get("size") or 0),
                    "step": int(meta.get("step") or 0),
                }
            )
        for gap in self.gaps:
            entries.append(
                {
                    "kind": "gap",
                    "code": str(gap.get("code") or "open_gap"),
                    "summary": redact_and_clip(
                        str(gap.get("summary") or ""), redactor, limit=240
                    ),
                    "target_ref": redact_and_clip(
                        str(gap.get("target_ref") or ""), redactor, limit=120
                    ),
                }
            )
        if int(self.truncated_gaps_count or 0) > 0:
            entries.append(
                {"kind": "gap_omitted", "count": int(self.truncated_gaps_count)}
            )
        for conflict in self.conflicts:
            entries.append(
                {
                    "kind": "conflict",
                    "summary": redact_and_clip(
                        str(conflict.get("summary") or ""), redactor, limit=240
                    ),
                    "sources": redact_and_clip(
                        str(conflict.get("sources") or ""), redactor, limit=200
                    ),
                }
            )
        if trace_steps:
            for idx, step in enumerate(trace_steps, start=1):
                if str(getattr(step, "status", "") or "") != "ok":
                    continue
                tool_name = str(getattr(step, "tool_name", "") or "").strip()
                if not tool_name or tool_name in _META_TOOLS:
                    continue
                step_num = int(getattr(step, "step", idx) or idx)
                summary_raw = str(getattr(step, "summary", "") or "")
                preview_src = _extract_step_preview(step) or ""
                text_body = preview_src if preview_src.strip() else summary_raw
                sources = [
                    redact_and_clip(src, redactor, limit=400)
                    for src in _extract_step_sources(step)
                ]
                arguments = getattr(step, "arguments", None)
                args_text = ""
                if isinstance(arguments, dict) and arguments:
                    try:
                        args_text = json.dumps(
                            arguments, ensure_ascii=False, sort_keys=True
                        )
                    except (TypeError, ValueError):
                        args_text = str(arguments)
                if args_text:
                    args_text = redact_and_clip(args_text, redactor, limit=400)
                entries.append(
                    {
                        "kind": "step",
                        "step": step_num,
                        "tool": tool_name,
                        "status": "ok",
                        "summary": redact_and_clip(
                            summary_raw, redactor, limit=240
                        ),
                        "preview": redact_and_clip(
                            text_body, redactor, limit=360
                        ),
                        "arguments": args_text,
                        "sources": [src for src in sources if src],
                        "obs_id": str(getattr(step, "obs_id", "") or ""),
                    }
                )
        else:
            for raw in base_refs or ():
                text = redact_and_clip(
                    str(raw or "").strip(), redactor, limit=400
                )
                if text:
                    entries.append({"kind": "reference", "text": text})
        return entries

    def build_verification_evidence(
        self,
        base_refs: Sequence[str],
        *,
        trace_steps: Sequence[Any] = (),
        max_items: int = 18,
        max_chars: Optional[int] = 1450,
        redactor: Optional[Callable[[str], str]] = None,
    ) -> List[str]:
        """Coverage-prioritized evidence list for Critic fitted inside max_chars (W7.3a, P0-3, P1-1, P1-2).

        ``max_chars=None`` (or <= 0) disables the character budget entirely so
        the full evidence is delivered.

        Allocation order (strictly bounded by actual rendered length `"- " + line + "\\n"`):
        1) Reserve guaranteed space for the latest tail objective step (never evicted),
        2) Fit ALL open gaps & unresolved conflicts (compressing details before dropping;
           explicitly marking omitted counts + `unverified` if genuinely over capacity),
        3) Format tail objective steps dynamically within remaining budget so multi-source
           references stay distinguishable (shrinking preview before dropping sources, and
           marking explicit `(+N src unverified)` if sources genuinely cannot fit),
        4) Fit latest artifact versions (compressed & bounded within remaining char budget),
        5) Fit earlier head steps within remaining char & item budget + omission markers.
        """
        def _fmt(line: str, limit: int = 160) -> str:
            return redact_and_clip(line, redactor, limit=limit)

        def _rendered_len(lines: Sequence[str]) -> int:
            if not lines:
                return 0
            return sum(len(ln) + 2 for ln in lines) + max(0, len(lines) - 1)

        def _compact_source_ref(src: str, limit: int) -> str:
            safe = _fmt(src, limit=max(16, len(src)))
            if len(safe) <= limit:
                return safe
            # Preserve scheme + host (or leading path identifier) for distinguishability.
            if "://" in safe:
                scheme_end = safe.find("://") + 3
                slash_pos = safe.find("/", scheme_end)
                if slash_pos > 0:
                    origin = safe[: slash_pos + 1]
                    if len(origin) + 1 <= limit:
                        tail_room = limit - len(origin) - 1
                        if tail_room > 0:
                            return origin + safe[slash_pos + 1 : slash_pos + 1 + tail_room] + "…"
                        return origin + "…"
            return _fmt(safe, limit=limit)

        def _format_step_line(
            s_num: int,
            tname: str,
            preview_text: str,
            raw_sources: Sequence[str],
            *,
            line_budget: int,
        ) -> str:
            prefix = f"step:{s_num}:{tname}"
            cap = max(80, int(line_budget))
            safe_sources = [
                _fmt(s, limit=120) for s in raw_sources if str(s).strip()
            ]
            # Try fitting full redacted preview + all sources first.
            snippet_lim = min(120, max(40, cap - len(prefix) - 10))
            snippet = _fmt(preview_text, limit=snippet_lim) if preview_text.strip() else ""

            def _compose(sn: str, srcs_list: Sequence[str], omitted_src: int = 0) -> str:
                body = f"{prefix} ({sn})" if sn else prefix
                if srcs_list or omitted_src > 0:
                    parts = list(srcs_list)
                    if omitted_src > 0:
                        parts.append(f"+{omitted_src} src unverified")
                    body += f" [src:{', '.join(parts)}]"
                return body

            if not safe_sources:
                out_ln = _compose(snippet, ())
                return _fmt(out_ln, limit=cap) if len(out_ln) > cap else out_ln

            # Pass 1: full redacted sources + full snippet
            trial = _compose(snippet, safe_sources)
            if len(trial) <= cap:
                return trial

            # Pass 2: shrink snippet (keep leading key facts like prices/IDs) to keep full sources
            min_sn_len = min(len(snippet), 44) if snippet else 0
            if snippet and len(snippet) > min_sn_len:
                short_sn = _fmt(preview_text, limit=min_sn_len)
                trial = _compose(short_sn, safe_sources)
                if len(trial) <= cap:
                    return trial
                snippet = short_sn

            # Pass 3: compact each source URL preserving scheme+host distinguishability
            base_overhead = len(f"{prefix} ({snippet})" if snippet else prefix) + len(" [src:]")
            avail_for_srcs = max(24, cap - base_overhead)
            n_src = len(safe_sources)
            per_src = max(20, (avail_for_srcs - 2 * max(0, n_src - 1)) // max(1, n_src))
            compacted = [_compact_source_ref(s, per_src) for s in safe_sources]
            trial = _compose(snippet, compacted)
            if len(trial) <= cap:
                return trial

            # Pass 4: fit as many distinguishable sources as possible + explicit omission notice
            kept: List[str] = []
            for idx_s, s in enumerate(safe_sources):
                rem_after = len(safe_sources) - (idx_s + 1)
                c_s = _compact_source_ref(s, max(24, min(48, per_src)))
                cand = _compose(snippet, [*kept, c_s], omitted_src=rem_after)
                if len(cand) <= cap:
                    kept.append(c_s)
                else:
                    break
            omitted_src = len(safe_sources) - len(kept)
            final_ln = _compose(snippet, kept, omitted_src=omitted_src)
            if len(final_ln) > cap:
                final_ln = _fmt(final_ln, limit=cap)
            return final_ln

        budget = (
            10**9
            if max_chars is None or int(max_chars) <= 0
            else max(300, int(max_chars))
        )

        # Extract raw objective step descriptors (formatting deferred until we know remaining budget!)
        raw_step_specs: List[Tuple[int, str, str, List[str]]] = []
        raw_base_lines: List[str] = []
        if trace_steps:
            for idx, st in enumerate(trace_steps, start=1):
                if str(getattr(st, "status", "") or "") != "ok":
                    continue
                tname = str(getattr(st, "tool_name", "") or "").strip()
                if not tname or tname in _META_TOOLS:
                    continue
                s_num = int(getattr(st, "step", idx) or idx)
                prev = _extract_step_preview(st) or ""
                summ = str(getattr(st, "summary", "") or "")
                text_body = prev if prev.strip() else summ
                srcs = _extract_step_sources(st)
                raw_step_specs.append((s_num, tname, text_body, srcs))
        else:
            raw_base_lines = [
                _fmt(str(r).strip(), limit=200)
                for r in (base_refs or ())
                if str(r).strip()
            ]

        # 1) Reserve guaranteed space for the latest tail objective step FIRST so crowded
        #    gaps/conflicts never evict the latest objective result.
        has_steps = bool(raw_step_specs or raw_base_lines)
        tail_reserve = 0
        if raw_step_specs:
            last_s = raw_step_specs[-1]
            # Natural size of last step with generous budget (bounded so gaps still get majority space)
            natural_last = _format_step_line(
                last_s[0], last_s[1], last_s[2], last_s[3], line_budget=min(520, budget - 80)
            )
            tail_reserve = min(max(180, len(natural_last) + 4), max(220, budget // 3))
        elif raw_base_lines:
            tail_reserve = min(len(raw_base_lines[-1]) + 4, max(160, budget // 4))

        # 2) Pack ALL open gaps & unresolved conflicts within gap_conflict_budget!
        gap_conflict_budget = max(120, budget - tail_reserve)
        gap_conflict_lines: List[str] = []
        all_gaps = list(self.gaps)
        all_conflicts = list(self.conflicts)
        omitted_gaps = int(self.truncated_gaps_count)
        omitted_conflicts = 0

        if all_gaps or all_conflicts or omitted_gaps > 0:
            # Stage A: try full detail first
            full_gc: List[str] = []
            for g in all_gaps:
                ln = _fmt(f"gap:{g['code']} - {g['summary']}", limit=160)
                if ln and ln not in full_gc:
                    full_gc.append(ln)
            for cf in all_conflicts:
                ln = _fmt(
                    f"conflict:{cf['summary']} (sources={cf.get('sources') or 'multiple'})",
                    limit=160,
                )
                if ln and ln not in full_gc:
                    full_gc.append(ln)
            if omitted_gaps > 0:
                full_gc.append(
                    _fmt(f"omitted:gaps={omitted_gaps} (unverified)", limit=120)
                )

            if _rendered_len(full_gc) <= gap_conflict_budget:
                gap_conflict_lines = full_gc
            else:
                # Stage B: proportionally compress details while keeping EVERY gap ID & status!
                notice_reserve = 68  # enough for `omitted:gaps=...,conflicts=... (unverified)`
                n_total_gc = len(all_gaps) + len(all_conflicts)
                per_item_cap = max(
                    32,
                    (gap_conflict_budget - notice_reserve - 3 * max(1, n_total_gc))
                    // max(1, n_total_gc),
                )
                # Try fitting all gaps first (compact id + status + short detail)
                gap_lines_b: List[str] = []
                kept_gaps = 0
                for idx_g, g in enumerate(all_gaps):
                    code = str(g.get("code") or "open_gap")[:40]
                    prefix_g = f"gap:{code}[open]"
                    detail_room = max(0, per_item_cap - len(prefix_g) - 3)
                    if detail_room >= 8 and str(g.get("summary") or "").strip():
                        ln = f"{prefix_g} - {_fmt(str(g.get('summary') or ''), limit=detail_room)}"
                    else:
                        ln = _fmt(prefix_g, limit=max(24, per_item_cap))
                    rem_g = len(all_gaps) - (idx_g + 1)
                    reserve_needed = notice_reserve if (rem_g > 0 or all_conflicts or omitted_gaps > 0) else 0
                    trial = [*gap_lines_b, ln]
                    if _rendered_len(trial) + reserve_needed <= gap_conflict_budget:
                        gap_lines_b.append(ln)
                        kept_gaps += 1
                    else:
                        # Retry ultra-compact `gap:{code}[open]` without detail so ID is not dropped!
                        minimal_ln = _fmt(prefix_g, limit=48)
                        trial_min = [*gap_lines_b, minimal_ln]
                        if _rendered_len(trial_min) + reserve_needed <= gap_conflict_budget:
                            gap_lines_b.append(minimal_ln)
                            kept_gaps += 1
                        else:
                            omitted_gaps += len(all_gaps) - kept_gaps
                            break

                # Fit conflicts into remaining gap_conflict_budget
                cf_lines_b: List[str] = []
                kept_cfs = 0
                for idx_c, cf in enumerate(all_conflicts):
                    src_txt = _fmt(str(cf.get("sources") or "multiple"), limit=24)
                    sum_room = max(12, per_item_cap - len(src_txt) - 18)
                    ln = _fmt(
                        f"conflict:{_fmt(str(cf.get('summary') or ''), limit=sum_room)} ({src_txt})",
                        limit=max(36, per_item_cap),
                    )
                    rem_c = len(all_conflicts) - (idx_c + 1)
                    reserve_needed = notice_reserve if (omitted_gaps > 0 or rem_c > 0) else 0
                    trial = [*gap_lines_b, *cf_lines_b, ln]
                    if _rendered_len(trial) + reserve_needed <= gap_conflict_budget:
                        cf_lines_b.append(ln)
                        kept_cfs += 1
                    else:
                        omitted_conflicts += len(all_conflicts) - kept_cfs
                        break

                gap_conflict_lines = [*gap_lines_b, *cf_lines_b]
                if omitted_gaps > 0 or omitted_conflicts > 0:
                    parts_om: List[str] = []
                    if omitted_gaps > 0:
                        parts_om.append(f"gaps={omitted_gaps}")
                    if omitted_conflicts > 0:
                        parts_om.append(f"conflicts={omitted_conflicts}")
                    gap_conflict_lines.append(
                        _fmt(f"omitted:{','.join(parts_om)} (unverified)", limit=120)
                    )

        # 3) Format tail objective steps dynamically with remaining budget (P1-1: never clip
        #    sources prematurely at 240 when overall budget has ample room!)
        tail_lines: List[str] = []
        avail_after_gc = max(120, budget - _rendered_len(gap_conflict_lines))
        if raw_step_specs:
            tail_specs = raw_step_specs[-4:]
            # Format most recent step FIRST with generous budget (up to full avail_after_gc when
            # there is only 1 step, or proportional share when multiple tail steps exist).
            n_tail = len(tail_specs)
            last_spec = tail_specs[-1]
            last_line_budget = (
                min(avail_after_gc - 4, 960)
                if n_tail == 1
                else min(max(260, avail_after_gc // 2), avail_after_gc - 4)
            )
            last_line = _format_step_line(
                last_spec[0],
                last_spec[1],
                last_spec[2],
                last_spec[3],
                line_budget=last_line_budget,
            )
            tail_lines = [last_line]
            # Add earlier tail steps (up to 3 more) within remaining tail allowance
            tail_allowance = max(_rendered_len(tail_lines), avail_after_gc - 120)
            for sp in reversed(tail_specs[:-1]):
                rem_tail_room = tail_allowance - _rendered_len(tail_lines) - 4
                if rem_tail_room < 90:
                    break
                cand_ln = _format_step_line(
                    sp[0],
                    sp[1],
                    sp[2],
                    sp[3],
                    line_budget=min(360, rem_tail_room),
                )
                trial = [cand_ln, *tail_lines]
                if _rendered_len(trial) > tail_allowance:
                    break
                tail_lines.insert(0, cand_ln)
        elif raw_base_lines:
            tail_candidates = raw_base_lines[-4:]
            tail_allowance = max(180, avail_after_gc - 120)
            for ln in reversed(tail_candidates):
                trial = [ln, *tail_lines]
                if tail_lines and _rendered_len(trial) > tail_allowance:
                    break
                tail_lines.insert(0, ln)

        # 4) Fit latest artifact versions into remaining budget (compact name if long)
        artifact_lines: List[str] = []
        omitted_artifacts = 0
        all_arts = list(self.artifact_versions.values())
        reserved_for_core = _rendered_len(gap_conflict_lines) + _rendered_len(tail_lines)
        art_budget = max(0, budget - reserved_for_core - 40)
        for meta in all_arts:
            short_name = _fmt(str(meta["name"]), limit=60)
            ln = _fmt(
                f"artifact:{short_name} (v{meta['version']}, size={meta['size']}, step={meta['step']})",
                limit=110,
            )
            trial = [*artifact_lines, ln]
            need_omitted_note = len(artifact_lines) + 1 < len(all_arts)
            extra_note = 45 if need_omitted_note else 0
            if _rendered_len(trial) + extra_note <= art_budget and len(artifact_lines) < 8:
                artifact_lines.append(ln)
            else:
                omitted_artifacts = len(all_arts) - len(artifact_lines)
                break
        if omitted_artifacts > 0:
            artifact_lines.append(f"...（其余 {omitted_artifacts} 个产物已省略）")

        # 5) Fill head earlier steps strictly within remaining char & item budget
        head_lines: List[str] = []
        total_raw_count = len(raw_step_specs) if raw_step_specs else len(raw_base_lines)
        earlier_count = max(0, total_raw_count - len(tail_lines))
        core_lines = [*artifact_lines, *gap_conflict_lines]
        omitted_steps = earlier_count
        for idx_e in range(earlier_count):
            if len(core_lines) + len(head_lines) + len(tail_lines) + 2 > max_items:
                break
            if raw_step_specs:
                sp = raw_step_specs[idx_e]
                ln = _format_step_line(sp[0], sp[1], sp[2], sp[3], line_budget=260)
            else:
                ln = raw_base_lines[idx_e]
            rem_after = earlier_count - (len(head_lines) + 1)
            marker = (
                [f"...（已省略中间 {rem_after} 条证据，保留头部与尾部最新证据）"]
                if rem_after > 0
                else []
            )
            trial_all = [*core_lines, *head_lines, ln, *marker, *tail_lines]
            if _rendered_len(trial_all) > budget:
                break
            head_lines.append(ln)
            omitted_steps = rem_after

        out: List[str] = [*artifact_lines, *gap_conflict_lines, *head_lines]
        if omitted_steps > 0:
            out.append(f"...（已省略中间 {omitted_steps} 条证据，保留头部与尾部最新证据）")
        out.extend(tail_lines)

        # 6) Final hard safety clamp to guarantee _rendered_len(out) <= budget without
        #    silently dropping any open gap/conflict or the final tail step!
        dropped_gc_count = 0
        while len(out) > 1 and _rendered_len(out) > budget:
            dropped = False
            # Drop artifacts first, then head/middle lines, then conflicts, only then gaps
            for prefix_target in ("artifact:", "...（", "step:", "conflict:", "gap:"):
                for idx_drop, ln in enumerate(out):
                    # Never drop the final tail line!
                    if idx_drop == len(out) - 1 and has_steps:
                        continue
                    if ln.startswith(prefix_target):
                        out.pop(idx_drop)
                        if prefix_target in ("gap:", "conflict:"):
                            dropped_gc_count += 1
                        dropped = True
                        break
                if dropped:
                    break
            if not dropped:
                out.pop(0)
        if dropped_gc_count > 0:
            notice = f"omitted:unresolved={dropped_gc_count} (unverified)"
            if not any("unverified" in ln for ln in out):
                insert_pos = max(0, len(out) - (1 if has_steps else 0))
                out.insert(insert_pos, notice)
                while len(out) > 2 and _rendered_len(out) > budget:
                    # Drop the line right before the notice (never the notice or final tail)
                    drop_i = max(0, insert_pos - 1)
                    if drop_i == insert_pos:
                        break
                    out.pop(drop_i)
                    insert_pos -= 1
        return out

    def build_rework_context_note(
        self,
        *,
        issues: Sequence[str],
        redactor: Optional[Callable[[str], str]] = None,
    ) -> str:
        """Targeted gap rework prompt block (W7.3b): completed items, open gaps, non-replayable writes."""
        lines: List[str] = []
        if self.artifact_versions:
            arts = ", ".join(
                f"{m['name']}(v{m['version']})" for m in list(self.artifact_versions.values())[:8]
            )
            lines.append(f"- 已保留的有效产物：{arts}")
        if self.confirmed_writes:
            writes = ", ".join(w["key"] for w in self.confirmed_writes[:8])
            lines.append(f"- 已确认外部写入（禁止重复提交）：{writes}")
        if self.gaps:
            gap_str = "; ".join(g["summary"] for g in self.gaps[:6])
            lines.append(f"- 待补齐缺口：{gap_str}")
        if self.conflicts:
            cf_str = "; ".join(c["summary"] for c in self.conflicts[:4])
            lines.append(f"- 需如实呈现的来源冲突（勿强行抹平）：{cf_str}")
        if not lines:
            return ""
        return "[精准返工证据锚点]\n" + "\n".join(
            redact_and_clip(ln, redactor, limit=220) for ln in lines
        )

    def to_checkpoint_dict(
        self,
        redactor: Optional[Callable[[str], str]] = None,
    ) -> Dict[str, Any]:
        safe_entries: List[Dict[str, Any]] = []
        for ev in self.evidence_entries[-25:]:
            safe_ev = dict(ev)
            safe_ev["preview"] = redact_and_clip(
                str(ev.get("preview") or ""), redactor, limit=160
            )
            safe_ev["sources"] = [
                redact_and_clip(str(s), redactor, limit=160)
                for s in (ev.get("sources") or [])[:4]
            ]
            safe_entries.append(safe_ev)
        safe_conflicts = [
            {
                "summary": redact_and_clip(str(c.get("summary") or ""), redactor, limit=200),
                "sources": redact_and_clip(str(c.get("sources") or ""), redactor, limit=160),
            }
            for c in self.conflicts[:10]
        ]
        return {
            "version": self.version,
            "original_goal": redact_and_clip(self.original_goal, redactor, limit=800),
            "acceptance_criteria": [
                redact_and_clip(c, redactor, limit=160) for c in self.acceptance_criteria[:15]
            ],
            "scope_changes": [
                {
                    "source": str(sc.get("source") or ""),
                    "summary": redact_and_clip(str(sc.get("summary") or ""), redactor, limit=240),
                }
                for sc in self.scope_changes[-10:]
            ],
            "evidence_entries": safe_entries,
            "model_claims": list(self.model_claims[-15:]),
            "gaps": list(self.gaps[:20]),
            "truncated_gaps_count": self.truncated_gaps_count,
            "has_unverified_gaps": bool(self.gaps or self.truncated_gaps_count > 0),
            "conflicts": safe_conflicts,
            "artifact_versions": dict(self.artifact_versions),
            "confirmed_writes": list(self.confirmed_writes[-20:]),
            "last_signal": (
                {
                    "kind": self.last_signal.kind,
                    "has_new_evidence": self.last_signal.has_new_evidence,
                    "is_empty_result": self.last_signal.is_empty_result,
                    "reason": redact_and_clip(self.last_signal.reason, redactor, limit=120),
                }
                if self.last_signal is not None
                else None
            ),
        }


_UNCOMPUTABLE_CALC_STATUSES: frozenset[str] = frozenset(
    {"undefined", "uncomputable", "not_applicable", "divide_by_zero", "null"}
)


def _is_finite_number(val: Any) -> bool:
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(float(val))
    )


def is_target_change_authorized(
    pres_source: Dict[str, Any],
    *,
    task_id: str,
    prior_target_ref: str,
    current_draft_ref: str,
) -> bool:
    """Strictly verify structured, task- & target-bound user authorization to change delivery target (R4 P0-1).

    - NEVER infers authorization from free-text user messages, substring matches, keywords,
      or a bare boolean flag (`data_presentation_target_authorized_change=True`).
    - Requires an exact match on `current_draft_ref` (no prefix/substring matches),
      consistent task/origin binding when provided, untrusted-source rejection
      (`confirmed_by` must be `"user"` when present), and zero conflicts across
      present authorization fields.
    """
    cur_ref = str(current_draft_ref or "").strip()
    prev_ref = str(prior_target_ref or "").strip()
    tid = str(task_id or "").strip()
    if not cur_ref or cur_ref == prev_ref or not isinstance(pres_source, dict):
        return False

    # Explicit denial always wins over any other field.
    if pres_source.get("data_presentation_target_authorized_change") is False:
        return False

    # Collect structured authorization candidates; ALL present authorization sources must agree
    # (any conflict, wrong task_id, wrong origin draft, or non-user confirmer rejects).
    saw_valid_grant = False

    # 1) Canonical structured grant list (`data_presentation_target_authorizations`):
    #    use latest entry for this task when provided; revoke/mismatch rejects.
    raw_grant_list = pres_source.get("data_presentation_target_authorizations")
    if raw_grant_list is not None:
        if not isinstance(raw_grant_list, list) or not raw_grant_list:
            return False
        # Filter to entries relevant to this task if task_id is specified; reject cross-task-only lists.
        latest_entry = raw_grant_list[-1]
        if not isinstance(latest_entry, dict):
            return False
        if not _validate_structured_target_grant(
            latest_entry, task_id=tid, prior_target_ref=prev_ref, current_draft_ref=cur_ref
        ):
            return False
        saw_valid_grant = True

    # 2) Canonical single structured grant (`data_presentation_target_authorization`):
    raw_grant = pres_source.get("data_presentation_target_authorization")
    if raw_grant is not None:
        if not isinstance(raw_grant, dict):
            return False
        if not _validate_structured_target_grant(
            raw_grant, task_id=tid, prior_target_ref=prev_ref, current_draft_ref=cur_ref
        ):
            return False
        saw_valid_grant = True

    # 3) Direct structured target binding (`authorized_draft_ref`):
    #    must be a strict string exact-matching `current_draft_ref` and respect optional task/origin bindings.
    if "authorized_draft_ref" in pres_source and pres_source.get("authorized_draft_ref") is not None:
        raw_auth_draft = pres_source.get("authorized_draft_ref")
        if not isinstance(raw_auth_draft, str):
            return False
        auth_draft = raw_auth_draft.strip()
        if not auth_draft or auth_draft != cur_ref:
            return False
        if "authorized_draft_task_id" in pres_source and pres_source.get("authorized_draft_task_id") is not None:
            raw_auth_tid = pres_source.get("authorized_draft_task_id")
            if not isinstance(raw_auth_tid, str) or (tid and raw_auth_tid.strip() != tid) or not raw_auth_tid.strip():
                return False
        if "authorized_from_draft_ref" in pres_source and pres_source.get("authorized_from_draft_ref") is not None:
            raw_auth_from = pres_source.get("authorized_from_draft_ref")
            if not isinstance(raw_auth_from, str) or (prev_ref and raw_auth_from.strip() != prev_ref) or not raw_auth_from.strip():
                return False
        saw_valid_grant = True

    # Bare `data_presentation_target_authorized_change=True` without an exact matching
    # structured target ref NEVER authorizes switching targets.
    return saw_valid_grant


def _validate_structured_target_grant(
    grant: Dict[str, Any],
    *,
    task_id: str,
    prior_target_ref: str,
    current_draft_ref: str,
) -> bool:
    if grant.get("approved") is not True:
        return False
    # Canonical structured grant must explicitly bind task_id when task_id is known (prevents cross-task replay).
    raw_tid = grant.get("task_id")
    if task_id:
        if not isinstance(raw_tid, str) or raw_tid.strip() != task_id:
            return False
    elif raw_tid is not None and (not isinstance(raw_tid, str) or not raw_tid.strip()):
        return False
    raw_from = grant.get("from_draft_ref")
    if raw_from is not None:
        if not isinstance(raw_from, str) or not raw_from.strip():
            return False
        if prior_target_ref and raw_from.strip() != prior_target_ref:
            return False
    if "confirmed_by" in grant:
        raw_by = grant.get("confirmed_by")
        if not isinstance(raw_by, str) or raw_by.strip().lower() != "user":
            return False
    raw_to = grant.get("to_draft_ref")
    if not isinstance(raw_to, str) or raw_to.strip() != current_draft_ref:
        return False
    return True


def _evaluate_presentation_checks(
    metrics: Dict[str, Any],
    draft_ref: Optional[str],
) -> List[Dict[str, Any]]:
    """Evaluate all deterministic data-presentation checks (unified across initial & rework, R4 P0-2)."""
    failures: List[Dict[str, Any]] = []
    has_denom = "denominator" in metrics
    has_ratio = "ratio" in metrics
    denom = metrics.get("denominator")
    ratio = metrics.get("ratio")

    denom_finite = has_denom and _is_finite_number(denom)
    if has_denom and denom is not None and not denom_finite:
        failures.append(
            {
                "check_id": "zero_denominator_ratio",
                "issue": "分母字段须为有限数值，不得为布尔值、字符串、容器或非有限数",
                "required_fields": ["denominator", "ratio"],
            }
        )

    if has_ratio:
        if denom_finite and float(denom) == 0.0:
            if ratio is None:
                calc_status = metrics.get("calculation_status")
                if (
                    calc_status is not None
                    and str(calc_status).strip().lower() not in _UNCOMPUTABLE_CALC_STATUSES
                ):
                    failures.append(
                        {
                            "check_id": "zero_denominator_ratio",
                            "issue": "分母为 0 时计算状态须为协议明确的不可计算状态",
                            "required_fields": ["denominator", "ratio"],
                        }
                    )
            elif isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
                failures.append(
                    {
                        "check_id": "zero_denominator_ratio",
                        "issue": "分母为 0 时不得输出未保护的数值比率",
                        "required_fields": ["denominator", "ratio"],
                    }
                )
            else:
                # Calculation fact (`ratio: null`) and display copy (`display_text`) must remain separated.
                failures.append(
                    {
                        "check_id": "zero_denominator_ratio",
                        "issue": "分母为 0 时比率须为结构化 null（展示文案请放 display_text），不得为字符串、布尔值或容器",
                        "required_fields": ["denominator", "ratio"],
                    }
                )
        elif denom_finite:
            # Non-zero finite denominator: ratio must be a finite number (including valid 0 / 0.0)
            # or explicit null paired with a protocol uncomputable calculation_status.
            if _is_finite_number(ratio):
                pass
            elif ratio is None:
                calc_status = str(metrics.get("calculation_status") or "").strip().lower()
                if calc_status not in _UNCOMPUTABLE_CALC_STATUSES:
                    failures.append(
                        {
                            "check_id": "ratio_type_invalid",
                            "issue": "非零分母的比率为空且未提供协议不可计算状态",
                            "required_fields": ["denominator", "ratio"],
                        }
                    )
            else:
                failures.append(
                    {
                        "check_id": "ratio_type_invalid",
                        "issue": "非零分母的比率须为有限数值（不得为布尔值、字符串、容器或非有限数）",
                        "required_fields": ["denominator", "ratio"],
                    }
                )
        else:
            # Standalone ratio without finite denominator: still enforce typed finite number or explicit null.
            if ratio is not None and not _is_finite_number(ratio):
                failures.append(
                    {
                        "check_id": "ratio_type_invalid",
                        "issue": "比率字段须为有限数值或显式 null",
                        "required_fields": ["ratio"],
                    }
                )

    if (
        metrics.get("filter_applied") is True
        and not str(metrics.get("filter_description") or "").strip()
    ):
        failures.append(
            {
                "check_id": "filter_disclosure",
                "issue": "已应用筛选但未说明筛选范围与口径",
                "required_fields": ["filter_applied", "filter_description"],
            }
        )
    if (
        metrics.get("has_missing_values") is True
        and metrics.get("missing_disclosed") is not True
    ):
        failures.append(
            {
                "check_id": "missing_values_disclosure",
                "issue": "数据存在缺失值但未如实披露",
                "required_fields": ["has_missing_values", "missing_disclosed"],
            }
        )
    if draft_ref is not None and not str(draft_ref).strip():
        failures.append(
            {
                "check_id": "draft_ref_present",
                "issue": "草稿或视图恢复标识为空",
                "required_fields": [],
            }
        )
    return failures


def _check_obligation_discharged(
    obligation: Dict[str, Any],
    metrics: Dict[str, Any],
    draft_ref: Optional[str],
) -> Tuple[bool, str]:
    """Verify whether a previously confirmed deterministic failure is positively discharged.

    Uses the exact same structured type & finite-value contract as initial verification:
    - Distinguishes explicit `ratio: None` from deleted/absent keys (`"ratio" not in metrics`).
    - Rejects arbitrary strings, booleans, containers, and non-finite floats.
    - Separates calculation facts (`ratio`, `calculation_status`) from presentation copy (`display_text`).
    """
    check_id = str(obligation.get("check_id") or "").strip()
    req_fields = [
        str(f).strip()
        for f in (obligation.get("required_fields") or [])
        if str(f).strip()
    ]
    if check_id in ("zero_denominator_ratio", "ratio_type_invalid"):
        required_keys = (
            ("denominator", "ratio")
            if (check_id == "zero_denominator_ratio" or "denominator" in req_fields)
            else ("ratio",)
        )
        missing = [f for f in required_keys if f not in metrics]
        if missing:
            return (
                False,
                f"缺少核销此前错误所需的必需字段（{', '.join(missing)}），无法区分显式不可计算与字段缺失",
            )
        ratio = metrics.get("ratio")
        if "denominator" in required_keys:
            denom = metrics.get("denominator")
            if not _is_finite_number(denom):
                return (False, "分母字段须为有限数值，无法核销此前的比率口径错误")
            if float(denom) == 0.0:
                if ratio is None:
                    calc_status = metrics.get("calculation_status")
                    if (
                        calc_status is not None
                        and str(calc_status).strip().lower() not in _UNCOMPUTABLE_CALC_STATUSES
                    ):
                        return (False, "分母为 0 时计算状态须为协议明确的不可计算状态")
                    return (True, "")
                return (
                    False,
                    "分母为 0 时比率须为结构化 null（展示文案请放 display_text），普通文本或错误类型无法核销此前失败",
                )
            # Non-zero finite denominator: require finite number (including valid 0 / 0.0)
            # or explicit null with a protocol uncomputable calculation_status.
            if _is_finite_number(ratio):
                return (True, "")
            if (
                ratio is None
                and str(metrics.get("calculation_status") or "").strip().lower()
                in _UNCOMPUTABLE_CALC_STATUSES
            ):
                return (True, "")
            return (
                False,
                "非零分母的比率须为有限数值，无法以字符串、布尔值、容器或非有限数核销此前失败",
            )
        # Ratio-only obligation
        if _is_finite_number(ratio) or ratio is None:
            return (True, "")
        return (False, "比率字段须为有限数值或显式 null")

    if check_id == "filter_disclosure":
        if "filter_applied" not in metrics:
            return (False, "缺少核销此前筛选口径错误所需的必需字段（filter_applied）")
        fa = metrics.get("filter_applied")
        if fa is False:
            return (True, "")
        if fa is True and str(metrics.get("filter_description") or "").strip():
            return (True, "")
        return (False, "已应用筛选但仍未说明筛选范围与口径")

    if check_id == "missing_values_disclosure":
        if "has_missing_values" not in metrics:
            return (False, "缺少核销此前缺失值披露错误所需的必需字段（has_missing_values）")
        hmv = metrics.get("has_missing_values")
        if hmv is False:
            return (True, "")
        if hmv is True and metrics.get("missing_disclosed") is True:
            return (True, "")
        return (False, "数据存在缺失值但仍未如实披露")

    if check_id == "draft_ref_present":
        if str(draft_ref or "").strip():
            return (True, "")
        return (False, "草稿或视图恢复标识仍为空")

    # Generic fallback for any future structured check: every declared required_field must be present.
    missing = [f for f in req_fields if f not in metrics]
    if missing:
        return (
            False,
            f"缺少核销此前验收问题所需的必需字段（{', '.join(missing)}）",
        )
    return (True, "")


def audit_data_presentation_evidence(
    *,
    metrics: Any,
    draft_ref: Optional[str] = None,
    rendered_verified: Any = False,
    task_id: str = "",
    prior_obligations: Optional[Dict[str, Any]] = None,
    authorized_target_change: bool = False,
) -> Dict[str, Any]:
    """Objective structural audit for data presentation deliverables (W7.3c, P10, P1-3, R3-P0).

    - Distinguishes passed (`True`), failed (`False`), and unverified (`None`).
    - When `prior_obligations` contains previously confirmed deterministic failures for
      this task, requires positive verification on the same target object (unless user
      explicitly authorized changing target) before discharging any prior failure:
      empty/null/non-dict metrics, irrelevant fields, deleted required keys, or
      unauthorized target switches can NEVER clear a previously confirmed error.
    - Requires strict boolean `True` for `rendered_verified` (rejects string `"false"` / `"true"`).
    - Does NOT hardcode chart layouts, colors, or domain/test names.
    """
    current_draft_ref = str(draft_ref or "").strip()
    is_visually_verified = rendered_verified is True
    visual_status = "verified" if is_visually_verified else "pending_visual_verification"

    # Extract active prior obligations scoped to the current task
    prior_checks: List[Dict[str, Any]] = []
    prior_target_ref = ""
    if isinstance(prior_obligations, dict):
        ob_task = str(prior_obligations.get("task_id") or "").strip()
        if not task_id or not ob_task or ob_task == task_id:
            raw_checks = prior_obligations.get("checks") or []
            prior_checks = [dict(c) for c in raw_checks if isinstance(c, dict) and c.get("check_id")]
            prior_target_ref = str(prior_obligations.get("target_draft_ref") or "").strip()

    # 1) Unauthorized delivery-target switch while prior confirmed obligations remain open
    if (
        prior_checks
        and prior_target_ref
        and current_draft_ref != prior_target_ref
        and not authorized_target_change
    ):
        mismatch_issue = (
            f"返工更换了交付对象（原对象 {prior_target_ref}，当前对象 "
            f"{current_draft_ref or '空'}），未经用户授权变更目标，原对象问题尚未核销"
        )
        issues = [mismatch_issue]
        for chk in prior_checks:
            iss = str(chk.get("issue") or "").strip()
            if iss and iss not in issues:
                issues.append(iss)
        return {
            "data_grounded_ok": False,
            "grounding_status": "failed",
            "issues": issues,
            "failed_checks": ["target_draft_mismatch"],
            "unresolved_checks": [
                "target_draft_mismatch",
                *[str(c["check_id"]) for c in prior_checks],
            ],
            "draft_ref": current_draft_ref,
            "target_draft_ref": prior_target_ref,
            "visual_render_status": visual_status,
            "obligations": {
                "task_id": task_id,
                "target_draft_ref": prior_target_ref,
                "checks": prior_checks,
            },
        }

    effective_target_ref = (
        current_draft_ref
        if (authorized_target_change or not prior_target_ref)
        else prior_target_ref
    )

    # 2) Missing / None / non-dict / empty metrics
    if not isinstance(metrics, dict) or not metrics:
        if prior_checks:
            issues = ["返工后缺少可核验的展示指标，此前已确认的错误尚未核销"]
            for chk in prior_checks:
                iss = str(chk.get("issue") or "").strip()
                if iss and iss not in issues:
                    issues.append(iss)
            return {
                "data_grounded_ok": None,
                "grounding_status": "unverified",
                "issues": issues,
                "failed_checks": [],
                "unresolved_checks": [str(c["check_id"]) for c in prior_checks],
                "draft_ref": current_draft_ref,
                "target_draft_ref": effective_target_ref,
                "visual_render_status": visual_status,
                "obligations": {
                    "task_id": task_id,
                    "target_draft_ref": effective_target_ref,
                    "checks": prior_checks,
                },
            }
        return {
            "data_grounded_ok": None,
            "grounding_status": "unverified",
            "issues": ["缺少可核验的结构化展示指标，无法确认数据口径"],
            "failed_checks": [],
            "unresolved_checks": [],
            "draft_ref": current_draft_ref,
            "target_draft_ref": effective_target_ref,
            "visual_render_status": "pending_visual_verification",
            "obligations": None,
        }

    # 3) Evaluate current deterministic checks
    active_failures = _evaluate_presentation_checks(metrics, draft_ref)
    active_ids = {str(f["check_id"]) for f in active_failures}

    # 4) Verify every previously confirmed failure obligation is positively discharged
    unverified_obligations: List[Dict[str, Any]] = []
    unverified_issues: List[str] = []
    for prev_chk in prior_checks:
        cid = str(prev_chk.get("check_id") or "")
        if cid in active_ids:
            # Already actively failing; covered by active_failures
            continue
        discharged, reason = _check_obligation_discharged(prev_chk, metrics, draft_ref)
        if not discharged:
            unverified_obligations.append(prev_chk)
            if reason and reason not in unverified_issues:
                unverified_issues.append(reason)
            prev_iss = str(prev_chk.get("issue") or "").strip()
            if prev_iss and prev_iss not in unverified_issues:
                unverified_issues.append(prev_iss)

    if active_failures:
        merged_checks: List[Dict[str, Any]] = list(active_failures)
        seen_cids = set(active_ids)
        for uo in unverified_obligations:
            if str(uo["check_id"]) not in seen_cids:
                merged_checks.append(uo)
                seen_cids.add(str(uo["check_id"]))
        issues = [str(f["issue"]) for f in active_failures]
        for ui in unverified_issues:
            if ui not in issues:
                issues.append(ui)
        return {
            "data_grounded_ok": False,
            "grounding_status": "failed",
            "issues": issues,
            "failed_checks": [str(f["check_id"]) for f in active_failures],
            "unresolved_checks": [str(c["check_id"]) for c in merged_checks],
            "draft_ref": current_draft_ref,
            "target_draft_ref": effective_target_ref,
            "visual_render_status": visual_status,
            "obligations": {
                "task_id": task_id,
                "target_draft_ref": effective_target_ref,
                "checks": merged_checks,
            },
        }

    if unverified_obligations:
        return {
            "data_grounded_ok": None,
            "grounding_status": "unverified",
            "issues": unverified_issues,
            "failed_checks": [],
            "unresolved_checks": [str(c["check_id"]) for c in unverified_obligations],
            "draft_ref": current_draft_ref,
            "target_draft_ref": effective_target_ref,
            "visual_render_status": visual_status,
            "obligations": {
                "task_id": task_id,
                "target_draft_ref": effective_target_ref,
                "checks": unverified_obligations,
            },
        }

    return {
        "data_grounded_ok": True,
        "grounding_status": "passed",
        "issues": [],
        "failed_checks": [],
        "unresolved_checks": [],
        "draft_ref": current_draft_ref,
        "target_draft_ref": effective_target_ref,
        "visual_render_status": visual_status,
        "obligations": None,
    }
