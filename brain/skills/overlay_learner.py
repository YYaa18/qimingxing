from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence

from brain.skills.external_store import ExternalSkillStore


class OverlayLearner:
    """Bounded overlay mutations for external skills."""

    def __init__(self, max_items: int = 5) -> None:
        self.max_items = max(1, min(10, int(max_items)))

    def merge(
        self,
        overlay: Dict[str, Any],
        *,
        when_to_use: Sequence[str] = (),
        when_not_to_use: Sequence[str] = (),
        best_practices: Sequence[str] = (),
        local_pitfalls: Sequence[str] = (),
    ) -> Dict[str, Any]:
        merged = dict(overlay or {})
        for key, values in (
            ("when_to_use", when_to_use),
            ("when_not_to_use", when_not_to_use),
            ("best_practices", best_practices),
            ("local_pitfalls", local_pitfalls),
        ):
            out: List[str] = []
            for item in [*(merged.get(key) or []), *values]:
                text = str(item).strip()[:120]
                if text and text not in out:
                    out.append(text)
                if len(out) >= self.max_items:
                    break
            merged[key] = out
        telemetry = dict(merged.get("telemetry") or {})
        telemetry["last_used_at"] = float(telemetry.get("last_used_at") or time.time())
        merged["telemetry"] = telemetry
        return merged

    async def record_and_update(
        self,
        store: ExternalSkillStore,
        skill_id: str,
        *,
        success: bool,
        rework_count: int = 0,
        step_count: int = 0,
        local_pitfalls: Sequence[str] = (),
        best_practices: Sequence[str] = (),
    ) -> Optional[Dict[str, Any]]:
        result = await store.record_outcome(
            skill_id,
            success=success,
            rework_count=rework_count,
            step_count=step_count,
        )
        if result is None or not (local_pitfalls or best_practices):
            return result
        try:
            directory = store._find_dir(skill_id)
            manifest = store._load_manifest(directory)
            overlay = store._read_json(
                store._overlay_path(directory), store._default_overlay()
            )
            updated = self.merge(
                overlay,
                local_pitfalls=local_pitfalls,
                best_practices=best_practices,
            )
            store._write_json(store._overlay_path(directory), updated)
            return store._summary(directory, manifest, updated)
        except Exception:
            return result
