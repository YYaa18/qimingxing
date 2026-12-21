from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence

from brain.config import SkillsConfig
from brain.llm_router import LLMRouter
from brain.memory.backend import MemoryBackend
from brain.memory.models import (
    MemorySkill,
    new_skill_id,
    parse_skill_list,
    tokenize_query_for_fts,
)
from brain.skills.contract_loader import load_prompt
from brain.tools.base import ToolTraceStep

logger = logging.getLogger("qimingxing.memory.skills")

_EXPLICIT_LEARN_RE = re.compile(
    r"(记住这个(操作|流程|步骤|技能)|保存为技能|以后就这样做|learn this skill)"
)
_NON_SKILL_SEARCH_TOOLS = {"web_search", "web_fetch", "memory_search", "work_history_inspect", "render_ui_surface"}

# Prompt text is single-sourced from brain/skills/contracts/*.dev.md. Editing
# the contract updates both documentation and runtime without a second copy.
_PITFALL_DISTILL_PROMPT = load_prompt("pitfall_distill")
_SKILL_DISTILL_PROMPT = load_prompt("skill_distill")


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
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _merge_unique(existing: Sequence[str], new: Sequence[str], limit: int = 5) -> List[str]:
    out: List[str] = []
    for item in [*existing, *new]:
        text = str(item).strip()[:80]
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def parse_pitfall_json(raw: str) -> Optional[Dict[str, Any]]:
    data = _extract_json_object(raw)
    if data is None:
        return None
    action = str(data.get("action") or "").upper()
    if action not in ("UPSERT_PITFALL", "MERGE_TO_SKILL", "SKIP"):
        return None
    if action == "SKIP":
        return {"action": "SKIP"}
    anti = [
        str(item).strip()[:80]
        for item in (data.get("anti_patterns") or [])
        if str(item).strip()
    ][:5]
    if not anti:
        return None
    if action == "MERGE_TO_SKILL":
        target = str(data.get("target_skill_id") or "").strip()
        if not target:
            return None
        return {
            "action": action,
            "target_skill_id": target,
            "anti_patterns": anti,
        }
    name = str(data.get("name") or "").strip()
    trigger = str(data.get("trigger_intent") or "").strip()
    if not name or not trigger:
        return None
    workaround = [
        str(item).strip()[:120]
        for item in (data.get("workaround_steps") or [])
        if str(item).strip()
    ][:5]
    return {
        "action": action,
        "name": name[:80],
        "trigger_intent": trigger[:200],
        "anti_patterns": anti,
        "workaround_steps": workaround,
    }


def infer_pack_tags(trace_steps: Sequence[ToolTraceStep]) -> List[str]:
    """Map executed tools back to Worker capability packs."""
    try:
        from brain.worker import WORKER_PACK_TOOLS

        used = {str(step.tool_name) for step in trace_steps if step.tool_name}
        tags = sorted(
            pack
            for pack, tools in WORKER_PACK_TOOLS.items()
            if used & {str(tool) for tool in tools}
        )
        return tags or ["general"]
    except Exception:
        return ["general"]


def normalize_pack_tags(raw: Optional[Sequence[str]]) -> List[str]:
    tags = [str(item).strip() for item in (raw or []) if str(item).strip()]
    return sorted(set(tags)) or ["general"]


def parse_skill_distill_json(raw: str) -> Optional[Dict[str, Any]]:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("action", "")).upper() != "UPSERT":
        return None
    name = str(data.get("name") or "").strip()
    trigger = str(data.get("trigger_intent") or "").strip()
    steps = data.get("steps") or []
    if not name or not trigger or not steps:
        return None
    return data


class SkillManager:
    """Self-learning procedural skill store & async trajectory distiller."""

    def __init__(
        self,
        backend: MemoryBackend,
        llm_router: LLMRouter,
        config: Optional[SkillsConfig] = None,
    ) -> None:
        self.backend = backend
        self.llm_router = llm_router
        self.config = config or SkillsConfig()
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()

    async def wait_for_idle(self) -> None:
        for task in list(self._bg_tasks):
            try:
                await task
            except Exception:
                pass

    async def recall_skills(
        self,
        query: str,
        *,
        limit: Optional[int] = None,
        allowed_packs: Optional[Sequence[str]] = None,
    ) -> List[MemorySkill]:
        if not query or not query.strip():
            return []
        top_k = max(1, limit if limit is not None else self.config.max_recalled_skills)
        expr = tokenize_query_for_fts(query)
        if not expr:
            return []
        packs = list(allowed_packs or []) if self.config.pack_filter_enabled else None
        return await self.backend.search_skills(
            expr,
            limit=top_k,
            min_score=self.config.min_score,
            allowed_packs=packs,
        )

    def should_learn(self, user_text: str, trace_steps: List[ToolTraceStep]) -> bool:
        if not self.config.auto_learn:
            return False
        ok_steps = [
            s
            for s in trace_steps
            if s.status == "ok" and s.tool_name not in ("work_history_inspect", "memory_search", "render_ui_surface")
        ]
        if not ok_steps:
            return False
        if _EXPLICIT_LEARN_RE.search(user_text or ""):
            return True
        # P4-03: Avoid polluting memory_skills with plain web_search/web_fetch queries unless user explicitly instructs
        action_steps = [s for s in ok_steps if s.tool_name not in _NON_SKILL_SEARCH_TOOLS]
        if len(action_steps) >= 2:
            return True
        if len(action_steps) >= 1 and len(ok_steps) >= 2:
            return True
        return False

    def schedule_worker_reflection(self, runner, task_id, budget, summary):
        """Run off the delivery path, sharing the existing bounded learner lifecycle."""
        from brain.worker_stages.reflection import learn

        async def run():
            async with self._lock:
                try:
                    await learn(runner, task_id, budget, summary)
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except Exception:
                    logger.debug("Worker reflection unavailable", exc_info=True)

        task = asyncio.create_task(run(), name=f"reflect-{task_id}")
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def schedule_learn_from_trace(
        self,
        *,
        user_text: str,
        trace_steps: List[ToolTraceStep],
        final_summary: str,
        pack_tags: Optional[Sequence[str]] = None,
    ) -> None:
        if not self.should_learn(user_text, trace_steps):
            return
        task = asyncio.create_task(
            self._safe_learn(
                user_text=user_text,
                trace_steps=list(trace_steps),
                final_summary=final_summary,
                pack_tags=list(pack_tags or []),
            )
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _safe_learn(
        self,
        *,
        user_text: str,
        trace_steps: List[ToolTraceStep],
        final_summary: str,
        pack_tags: Optional[Sequence[str]] = None,
    ) -> None:
        async with self._lock:
            try:
                await self.learn_from_trace(
                    user_text=user_text,
                    trace_steps=trace_steps,
                    final_summary=final_summary,
                    pack_tags=pack_tags,
                )
            except Exception as exc:
                logger.warning("Background skill distillation failed (isolated): %s", exc)

    def _learn_profile_name(self) -> str:
        if getattr(self.llm_router._config, "has_explicit_routing", False):
            return "@slot:fast_utility"
        profile_name = self.config.learn_profile
        if profile_name not in self.llm_router._config.profiles:
            profile_name = self.llm_router.active_profile
        return profile_name

    async def learn_from_trace(
        self,
        *,
        user_text: str,
        trace_steps: List[ToolTraceStep],
        final_summary: str,
        pack_tags: Optional[Sequence[str]] = None,
    ) -> Optional[MemorySkill]:
        ok_steps = [s for s in trace_steps if s.status == "ok"]
        if not ok_steps:
            return None

        existing = await self.backend.list_skills(status="active", limit=20)
        existing_block = (
            "\n".join(
                f"- skill_id={s.skill_id} name={s.name} trigger={s.trigger_intent}"
                for s in existing
            )
            if existing
            else "（暂无已有技能）"
        )
        steps_block = "\n".join(
            f"- step={s.step} tool={s.tool_name} args={json.dumps(s.arguments, ensure_ascii=False)} -> {s.summary}"
            for s in ok_steps
        )
        user_prompt = (
            f"【已有技能列表】\n{existing_block}\n\n"
            f"【本次用户指令】\n{user_text}\n\n"
            f"【成功执行轨迹】\n{steps_block}\n\n"
            f"【最终成果摘要】\n{final_summary[:300]}"
        )
        profile_name = self._learn_profile_name()
        pack_tags_clean = normalize_pack_tags(
            pack_tags if pack_tags is not None else infer_pack_tags(trace_steps)
        )

        chunks: List[str] = []
        async for tok in self.llm_router.stream_chat(
            [
                {"role": "system", "content": _SKILL_DISTILL_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            profile_name=profile_name,
            json_mode=True,
        ):
            chunks.append(tok)
        parsed = parse_skill_distill_json("".join(chunks))
        if not parsed:
            return None

        target_id = str(parsed.get("target_skill_id") or "").strip()
        existing_skill = await self.backend.get_skill(target_id) if target_id else None
        raw_steps = parsed.get("steps") or []
        steps_clean = [str(st).strip() for st in raw_steps if str(st).strip()][:8]
        tool_pref = str(parsed.get("tool_preference") or "hybrid").strip().lower()
        if tool_pref not in ("web_search", "shell", "hybrid"):
            tool_pref = "hybrid"

        now = time.time()
        if existing_skill is not None:
            skill = MemorySkill(
                skill_id=existing_skill.skill_id,
                name=str(parsed.get("name") or existing_skill.name)[:80],
                trigger_intent=str(parsed.get("trigger_intent") or existing_skill.trigger_intent)[:200],
                tool_preference=tool_pref,
                prerequisites=str(parsed.get("prerequisites") or existing_skill.prerequisites)[:200],
                steps_json=json.dumps(steps_clean, ensure_ascii=False),
                success_count=existing_skill.success_count + 1,
                failure_count=existing_skill.failure_count,
                status="active",
                updated_at=now,
                kind=existing_skill.kind,
                anti_patterns_json=existing_skill.anti_patterns_json,
                pack_tags_json=json.dumps(
                    normalize_pack_tags([*existing_skill.pack_tags, *pack_tags_clean]),
                    ensure_ascii=False,
                ),
            )
        else:
            skill = MemorySkill(
                skill_id=new_skill_id(),
                name=str(parsed.get("name"))[:80],
                trigger_intent=str(parsed.get("trigger_intent"))[:200],
                tool_preference=tool_pref,
                prerequisites=str(parsed.get("prerequisites") or "")[:200],
                steps_json=json.dumps(steps_clean, ensure_ascii=False),
                success_count=1,
                failure_count=0,
                status="active",
                updated_at=now,
                kind="procedure",
                anti_patterns_json="[]",
                pack_tags_json=json.dumps(pack_tags_clean, ensure_ascii=False),
            )

        await self.backend.upsert_skill(skill)
        logger.info("Upserted learned skill %s (%s)", skill.skill_id, skill.name)
        return skill

    def should_learn_pitfall(
        self,
        signal: str,
        trace_steps: List[ToolTraceStep],
    ) -> bool:
        if not self.config.auto_learn:
            return False
        failed = [
            step
            for step in trace_steps
            if step.status in ("error", "denied", "blocked")
        ]
        if signal == "detour_success":
            return bool(failed)
        if signal in ("critic_rework", "watchdog_abort", "task_failure"):
            return bool(failed or trace_steps)
        return False

    def schedule_learn_pitfall(
        self,
        *,
        user_text: str,
        trace_steps: List[ToolTraceStep],
        final_summary: str,
        signal: str,
        pack_tags: Optional[Sequence[str]] = None,
    ) -> None:
        if not self.should_learn_pitfall(signal, trace_steps):
            return
        task = asyncio.create_task(
            self._safe_learn_pitfall(
                user_text=user_text,
                trace_steps=list(trace_steps),
                final_summary=final_summary,
                signal=signal,
                pack_tags=list(pack_tags or []),
            )
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _safe_learn_pitfall(
        self,
        *,
        user_text: str,
        trace_steps: List[ToolTraceStep],
        final_summary: str,
        signal: str,
        pack_tags: Optional[Sequence[str]] = None,
    ) -> None:
        async with self._lock:
            try:
                await self.learn_pitfall_from_trace(
                    user_text=user_text,
                    trace_steps=trace_steps,
                    final_summary=final_summary,
                    signal=signal,
                    pack_tags=pack_tags,
                )
            except Exception as exc:
                logger.warning("Background pitfall distillation failed (isolated): %s", exc)

    async def learn_pitfall_from_trace(
        self,
        *,
        user_text: str,
        trace_steps: List[ToolTraceStep],
        final_summary: str,
        signal: str,
        pack_tags: Optional[Sequence[str]] = None,
    ) -> Optional[MemorySkill]:
        if not self.should_learn_pitfall(signal, trace_steps):
            return None
        failed_steps = [
            step
            for step in trace_steps
            if step.status in ("error", "denied", "blocked")
        ]
        evidence = failed_steps or trace_steps[-8:]
        failed_block = "\n".join(
            f"- step={step.step} tool={step.tool_name} "
            f"status={step.status} args="
            f"{json.dumps(step.arguments, ensure_ascii=False)[:300]} "
            f"-> {step.summary[:200]}"
            for step in evidence
        )
        existing = await self.backend.list_skills(status="active", limit=20)
        existing_block = (
            "\n".join(
                f"- skill_id={s.skill_id} kind={s.kind} name={s.name} "
                f"trigger={s.trigger_intent} "
                f"anti={json.dumps(s.anti_patterns, ensure_ascii=False)}"
                for s in existing
            )
            or "（暂无已有技能）"
        )
        user_prompt = (
            f"【触发信号】{signal}\n\n"
            f"【本次用户指令】\n{user_text}\n\n"
            f"【失败/被拒/弯路证据】\n{failed_block}\n\n"
            f"【最终结果摘要】\n{final_summary[:500]}\n\n"
            f"【已有技能列表】\n{existing_block}"
        )
        chunks: List[str] = []
        async for tok in self.llm_router.stream_chat(
            [
                {"role": "system", "content": _PITFALL_DISTILL_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            profile_name=self._learn_profile_name(),
            json_mode=True,
        ):
            chunks.append(tok)
        parsed = parse_pitfall_json("".join(chunks))
        if not parsed or parsed.get("action") == "SKIP":
            return None
        anti = [str(item).strip()[:80] for item in parsed.get("anti_patterns") or []]
        tags = normalize_pack_tags(
            pack_tags if pack_tags is not None else infer_pack_tags(trace_steps)
        )
        now = time.time()

        if parsed.get("action") == "MERGE_TO_SKILL":
            target_id = str(parsed.get("target_skill_id") or "").strip()
            target = await self.backend.get_skill(target_id) if target_id else None
            if target is None:
                return None
            merged = _merge_unique(
                parse_skill_list(target.anti_patterns_json, limit=5), anti, limit=5
            )
            target.anti_patterns_json = json.dumps(merged, ensure_ascii=False)
            target.pack_tags_json = json.dumps(
                normalize_pack_tags([*target.pack_tags, *tags]),
                ensure_ascii=False,
            )
            target.updated_at = now
            await self.backend.upsert_skill(target)
            logger.info(
                "Merged pitfall rules into skill %s (%s)",
                target.skill_id,
                target.name,
            )
            return target

        skill = MemorySkill(
            skill_id=new_skill_id(),
            name=str(parsed.get("name") or "")[:80],
            trigger_intent=str(parsed.get("trigger_intent") or "")[:200],
            tool_preference="hybrid",
            prerequisites="",
            steps_json=json.dumps(
                [str(item)[:120] for item in parsed.get("workaround_steps") or []][:5],
                ensure_ascii=False,
            ),
            success_count=0,
            failure_count=0,
            status="active",
            updated_at=now,
            kind="pitfall",
            anti_patterns_json=json.dumps(anti[:5], ensure_ascii=False),
            pack_tags_json=json.dumps(tags, ensure_ascii=False),
        )
        await self.backend.upsert_skill(skill)
        logger.info("Upserted pitfall skill %s (%s)", skill.skill_id, skill.name)
        return skill

    async def record_feedback(self, skill_id: str, *, success: bool) -> Optional[MemorySkill]:
        return await self.backend.record_skill_outcome(skill_id, success=success)
