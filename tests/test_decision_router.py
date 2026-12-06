from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from brain.config import AppConfig, ProfileConfig
from brain.config_models import ProviderConfig, SlotRouteConfig
from brain.decision_router import DecisionAnswer, DecisionRouter
from brain.llm_router import (
    LLMCompletionResult,
    LLMRouter,
    LLMUsage,
    ToolCallRequest,
)
from brain.memory.models import RetrievedMemory
from brain.memory.sqlite_store import SQLiteMemoryStore
from brain.worker_context import build_worker_context
from brain.worker_verifier import verify_semantic


def _decision_config() -> AppConfig:
    cfg = AppConfig(
        default_profile="main",
        profiles={
            "main": ProfileConfig(
                name="main",
                label="Main",
                provider="openai_compatible",
                model="main-model",
                base_url="https://example.invalid/v1",
            )
        },
        providers={
            "gemini": ProviderConfig(
                name="gemini",
                label="Gemini",
                protocol="openai_compatible",
                base_url="https://generativelanguage.googleapis.com",
                api_key="decision-key",
                auth_required=False,
                models=["gemini-decision-1"],
            )
        },
        has_explicit_routing=True,
    )
    cfg.model_routing.decision = SlotRouteConfig(
        "gemini", "gemini-decision-1"
    )
    return cfg


async def test_gemini_decisions_protocol_and_answer_parsing() -> None:
    seen: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/v1beta/decisions"):
            return httpx.Response(
                200,
                json={
                    "answers": {
                        "action": {
                            "choice": "nudge",
                            "confidence": 0.91,
                            "probabilities": {"continue": 0.09, "nudge": 0.91},
                        },
                        "stalled": {"noul": 0.82},
                    }
                },
            )
        return httpx.Response(404)

    cfg = _decision_config()
    router = LLMRouter(cfg)
    decision = DecisionRouter(
        cfg, router, transport=httpx.MockTransport(handler)
    )
    answers, usage, backend = await decision.decide(
        state={"goal": "x", "signals": {"repeat": 3}},
        questions={
            "action": {
                "type": "choice",
                "options": ["continue", "nudge", "escalate", "abort"],
            },
            "stalled": {"type": "noul", "question": "stuck?"},
        },
    )
    assert backend == "gemini_decisions"
    assert answers["action"].choice == "nudge"
    assert answers["action"].confidence == pytest.approx(0.91)
    assert answers["stalled"].noul == pytest.approx(0.82)
    assert usage.slot == "decision"
    assert usage.estimated_cost_cny > 0
    assert seen and seen[0].headers["x-goog-api-key"] == "decision-key"
    body = json.loads(seen[0].content)
    assert body["model"] == "gemini-decision-1"
    assert "input" in body and "state" not in body
    action_q = body["questions"]["action"]
    assert action_q["type"] == "choice"
    assert action_q["instructions"]
    assert action_q["criteria"] == {
        "abort": "abort",
        "continue": "continue",
        "escalate": "escalate",
        "nudge": "nudge",
    }
    assert "options" not in action_q and "question" not in action_q
    stalled_q = body["questions"]["stalled"]
    assert stalled_q["instructions"] == "stuck?"
    assert "question" not in stalled_q
    await decision.aclose()
    await router.aclose()


async def test_gemini_decisions_strips_openai_compat_base_url() -> None:
    seen: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1beta/decisions":
            return httpx.Response(
                200,
                json={"answers": {"ok": {"noul": 0.95}}},
            )
        return httpx.Response(404)

    cfg = _decision_config()
    cfg.providers["gemini"].base_url = (
        "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    router = LLMRouter(cfg)
    decision = DecisionRouter(
        cfg, router, transport=httpx.MockTransport(handler)
    )
    answers, usage, backend = await decision.decide(
        state="check",
        questions={"ok": {"type": "noul", "instructions": "pass?"}},
    )
    assert backend == "gemini_decisions"
    assert answers["ok"].noul == pytest.approx(0.95)
    assert usage.estimated_cost_cny > 0
    assert seen and seen[0].url.path == "/v1beta/decisions"
    body = json.loads(seen[0].content)
    assert body["input"] == "check"
    assert "state" not in body
    await decision.aclose()
    await router.aclose()


async def test_gemini_score_criteria_and_offset_restore_min_scale() -> None:
    seen: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"answers": {"quality": {"score": 3.25, "confidence": 0.8}}},
        )

    cfg = _decision_config()
    router = LLMRouter(cfg)
    decision = DecisionRouter(
        cfg, router, transport=httpx.MockTransport(handler)
    )
    answers, usage, backend = await decision.decide(
        state={"goal": "x"},
        questions={
            "quality": {
                "type": "score",
                "min": 1,
                "max": 5,
                "question": "Overall quality",
            }
        },
    )
    assert backend == "gemini_decisions"
    assert answers["quality"].score == pytest.approx(4.25)
    body = json.loads(seen[0].content)
    quality_q = body["questions"]["quality"]
    assert quality_q["instructions"] == "Overall quality"
    assert quality_q["criteria"] == ["1", "2", "3", "4", "5"]
    assert "min" not in quality_q and "max" not in quality_q
    await decision.aclose()
    await router.aclose()


async def test_typesafe_jev_protocol_uses_state_and_estimates_cost() -> None:
    seen: List[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/systemone":
            return httpx.Response(
                200,
                json={"answers": {"route": {"choice": "fast", "confidence": 0.88}}},
            )
        return httpx.Response(404)

    cfg = AppConfig(
        default_profile="main",
        profiles={
            "main": ProfileConfig(
                name="main",
                label="Main",
                provider="openai_compatible",
                model="main-model",
                base_url="https://example.invalid/v1",
            )
        },
        providers={
            "typesafe": ProviderConfig(
                name="typesafe",
                label="TypeSafe",
                protocol="openai_compatible",
                base_url="https://api.typesafe.ai",
                api_key="ts-key",
                auth_required=False,
                models=["jev-1.14"],
            )
        },
        has_explicit_routing=True,
    )
    cfg.model_routing.decision = SlotRouteConfig("typesafe", "jev-1.14")
    router = LLMRouter(cfg)
    decision = DecisionRouter(
        cfg, router, transport=httpx.MockTransport(handler)
    )
    answers, usage, backend = await decision.decide(
        state="route me",
        questions={"route": {"type": "choice", "options": ["fast", "deep"]}},
    )
    assert backend == "jev"
    assert answers["route"].choice == "fast"
    assert usage.estimated_cost_cny > 0
    assert seen and seen[0].url.path == "/v1/systemone"
    assert seen[0].headers["authorization"] == "Bearer ts-key"
    body = json.loads(seen[0].content)
    assert body["state"] == "route me"
    assert "input" not in body
    route_q = body["questions"]["route"]
    assert route_q["instructions"]
    assert route_q["criteria"] == {"fast": "fast", "deep": "deep"}
    assert "options" not in route_q
    await decision.aclose()
    await router.aclose()


async def test_decision_falls_back_to_fast_utility_when_unconfigured() -> None:
    cfg = AppConfig(
        default_profile="mock_local",
        profiles={
            "mock_local": ProfileConfig(
                name="mock_local", label="Mock", provider="mock", model="m"
            )
        },
    )

    class _FallbackRouter(LLMRouter):
        async def complete_with_tools(
            self,
            messages,
            tools,
            *,
            profile_name=None,
            on_text_delta=None,
        ) -> LLMCompletionResult:
            assert profile_name == "@slot:fast_utility"
            return LLMCompletionResult(
                content=json.dumps(
                    {
                        "action": {
                            "choice": "escalate",
                            "confidence": 0.8,
                        }
                    }
                ),
                usage=LLMUsage(
                    prompt_tokens=20,
                    completion_tokens=5,
                    total_tokens=25,
                    estimated_cost_cny=0.0001,
                ),
            )

    router = _FallbackRouter(cfg)
    decision = DecisionRouter(cfg, router)
    answers, usage, backend = await decision.decide(
        state="worker state",
        questions={"action": {"type": "choice", "options": ["continue", "escalate"]}},
    )
    assert backend == "fast_utility"
    assert answers["action"].choice == "escalate"
    assert usage.slot == "decision"
    assert usage.prompt_tokens == 20


class _FakeDecision:
    def __init__(
        self,
        answers: Dict[str, DecisionAnswer],
        *,
        backend: str = "jev",
        available: bool = True,
    ) -> None:
        self.answers = answers
        self.backend = backend
        self.available = available
        self.calls = 0

    async def decide(self, *, state, questions, timeout_sec=None):
        self.calls += 1
        return (
            self.answers,
            LLMUsage(prompt_tokens=10, total_tokens=10, slot="decision"),
            self.backend,
        )


async def test_critic_fastpass_skips_generative_critic() -> None:
    class _MustNotRunRouter(LLMRouter):
        async def complete_with_tools(self, *args, **kwargs):
            raise AssertionError("generative critic should be skipped")

    cfg = _decision_config()
    router = _MustNotRunRouter(cfg)
    fake = _FakeDecision(
        {
            "c0": DecisionAnswer(noul=0.92),
            "c1": DecisionAnswer(noul=0.88),
            "overall": DecisionAnswer(score=4.6),
        }
    )
    verdict = await verify_semantic(
        goal_prompt="goal",
        acceptance_criteria=["A", "B"],
        summary="done",
        artifact_paths=[],
        router=router,
        profile_name=None,
        decision_router=fake,
        fastpass_noul=0.85,
        fastpass_score=4.0,
    )
    assert verdict.passed is True
    assert fake.calls == 1


async def test_critic_fastpass_falls_through_on_low_confidence() -> None:
    calls = {"n": 0}

    class _GenerativeRouter(LLMRouter):
        async def complete_with_tools(self, *args, **kwargs):
            calls["n"] += 1
            return LLMCompletionResult(
                content=json.dumps(
                    {"passed": False, "issues": ["missing"], "rework_hint": "fix"}
                )
            )

    cfg = _decision_config()
    fake = _FakeDecision(
        {
            "c0": DecisionAnswer(noul=0.40),
            "overall": DecisionAnswer(score=2.0),
        }
    )
    verdict = await verify_semantic(
        goal_prompt="goal",
        acceptance_criteria=["A"],
        summary="done",
        artifact_paths=[],
        router=_GenerativeRouter(cfg),
        profile_name=None,
        decision_router=fake,
    )
    assert calls["n"] == 1
    assert verdict.passed is False
    assert "missing" in verdict.issues


async def test_watchdog_uses_confidence_and_conservative_fallback() -> None:
    from brain.worker_watchdog import WatchdogMixin

    class _Harness(WatchdogMixin):
        pass

    cfg = _decision_config()
    cfg.decision.watchdog_min_confidence = 0.70
    harness = _Harness()
    harness.config = cfg
    harness.llm_router = LLMRouter(cfg)

    high = _FakeDecision(
        {
            "action": DecisionAnswer(choice="nudge", confidence=0.92),
            "stalled": DecisionAnswer(noul=0.81),
        }
    )
    harness.decision_router = high
    raw = await harness._semantic_watchdog_verdict({"goal": "x"})
    assert json.loads(raw)["action"] == "nudge"

    low = _FakeDecision(
        {
            "action": DecisionAnswer(choice="abort", confidence=0.40),
            "stalled": DecisionAnswer(noul=0.50),
        }
    )
    harness.decision_router = low
    raw = await harness._semantic_watchdog_verdict({"goal": "x"})
    assert json.loads(raw)["action"] == "continue"


async def test_context_recall_decision_filter(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.memory.sqlite_path = str(tmp_path / "ctx.db")
    backend = SQLiteMemoryStore(tmp_path / "ctx.db")
    await backend.initialize()

    class _Retriever:
        async def search(self, query, *, top_k=5, min_score=0.0):
            return (
                [
                    RetrievedMemory(
                        item_id="m1",
                        item_type="episode",
                        content="HIGH relevant memory",
                        category="work_log",
                        importance=0.8,
                        score=0.5,
                        updated_at=0.0,
                    ),
                    RetrievedMemory(
                        item_id="m2",
                        item_type="episode",
                        content="LOW noise memory",
                        category="work_log",
                        importance=0.2,
                        score=0.1,
                        updated_at=0.0,
                    ),
                ],
               1.0,
            )

    fake = _FakeDecision(
        {
            "m0": DecisionAnswer(noul=0.91),
            "m1": DecisionAnswer(noul=0.20),
        }
    )
    bundle = await build_worker_context(
        goal_prompt="find useful context",
        backend=backend,
        memory_retriever=_Retriever(),
        decision_router=fake,
        recall_min_noul=0.65,
        allowed_packs=["knowledge_wiki"],
    )
    assert "HIGH relevant memory" in bundle.text
    assert "LOW noise memory" not in bundle.text
    await backend.close()


def test_decision_slot_models_db_roundtrip(tmp_path: Path) -> None:
    from brain.model_config_store import ModelConfigStore

    cfg = _decision_config()
    config_path = tmp_path / "config.yaml"
    config_path.write_text("profiles: {}\n", encoding="utf-8")
    store = ModelConfigStore(tmp_path / "models.db", config_path)
    store.initialize(cfg)
    loaded = AppConfig()
    store.apply_to_config(loaded)
    assert loaded.model_routing.decision.provider == "gemini"
    assert loaded.model_routing.decision.model == "gemini-decision-1"
    default_cfg = AppConfig()
    assert default_cfg.resolve_slot_profile("decision") is None


def test_decision_config_yaml_parsing(tmp_path: Path) -> None:
    import yaml
    from brain.config import load_config

    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "profiles": {
                    "main": {
                        "label": "Main",
                        "provider": "openai_compatible",
                        "model": "main",
                        "base_url": "https://example.invalid/v1",
                    }
                },
                "model_routing": {
                    "decision": {
                        "provider": "gemini",
                        "model": "gemini-decision-1",
                    }
                },
                "decision": {
                    "enabled": True,
                    "watchdog_min_confidence": 0.8,
                },
                "wiki": {
                    "enabled": True,
                    "root_dir": str(tmp_path / "wiki"),
                    "read_min_noul": 0.72,
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.model_routing.decision.model == "gemini-decision-1"
    assert cfg.decision.watchdog_min_confidence == pytest.approx(0.8)
    assert cfg.wiki.read_min_noul == pytest.approx(0.72)


async def test_watchdog_and_recall_decision_usages_recorded_in_ledger(
    tmp_path: Path,
) -> None:
    import asyncio
    from brain.memory.models import BackgroundTaskRecord
    from brain.task_runner import BackgroundTaskRunner
    from brain.tools.registry import ToolRegistry

    cfg = _decision_config()
    cfg.memory.sqlite_path = str(tmp_path / "ledger.db")
    cfg.background_tasks.plan_enabled = False
    cfg.background_tasks.critic_enabled = False
    cfg.wiki.enabled = False
    backend = SQLiteMemoryStore(tmp_path / "ledger.db")
    await backend.initialize()

    class _DoneLLM(LLMRouter):
        async def complete_with_tools(
            self,
            messages,
            tools,
            *,
            profile_name=None,
            on_text_delta=None,
            **kwargs,
        ) -> LLMCompletionResult:
            return LLMCompletionResult(
                content="任务完成。",
                usage=LLMUsage(
                    prompt_tokens=30,
                    completion_tokens=10,
                    total_tokens=40,
                    estimated_cost_cny=0.0001,
                    model="main-model",
                    profile="main",
                    provider="openai_compatible",
                ),
            )

    class _Retriever:
        async def search(self, query, *, top_k=5, min_score=0.0):
            return (
                [
                    RetrievedMemory(
                        item_id="m1",
                        item_type="episode",
                        content="Relevant recall item",
                        category="work_log",
                        importance=0.8,
                        score=0.5,
                        updated_at=0.0,
                    )
                ],
                1.0,
            )

    class _TrackedDecision:
        available = True

        async def decide(self, *, state, questions, timeout_sec=None):
            answers = {
                key: (
                    DecisionAnswer(choice="nudge", confidence=0.92)
                    if spec.get("type") == "choice"
                    else DecisionAnswer(noul=0.91, confidence=0.91)
                )
                for key, spec in questions.items()
            }
            return (
                answers,
                LLMUsage(
                    prompt_tokens=120,
                    completion_tokens=0,
                    total_tokens=120,
                    estimated_cost_cny=0.000086,
                    model="gemini-decision-1",
                    profile="slot_decision",
                    provider="gemini",
                    slot="decision",
                ),
                "gemini_decisions",
            )

    runner = BackgroundTaskRunner(
        backend,
        _DoneLLM(cfg),
        cfg,
        ToolRegistry(),
        artifact_dir=tmp_path / "artifacts",
        memory_retriever=_Retriever(),
        decision_router=_TrackedDecision(),
    )
    # 1. Watchdog decision usage is written to usage_ledger with slot="decision"
    await backend.add_background_task(
        BackgroundTaskRecord(
            task_id="bg_wd_1",
            title="Watchdog test",
            goal_prompt="test",
            source_session_id="sess_wd",
            status="running",
        )
    )
    verdict_raw = await runner._semantic_watchdog_verdict(
        {"task_id": "bg_wd_1", "goal": "test"}
    )
    assert json.loads(verdict_raw)["action"] == "nudge"

    # 2. Worker recall filtering decision usage is written to usage_ledger
    rec = await runner.submit(
        title="Recall ledger test",
        goal_prompt="find relevant context",
        source_session_id="sess_rc",
        packs=["knowledge_wiki"],
    )
    for _ in range(50):
        cur = await runner.get_task(rec.task_id)
        if cur and cur.status == "completed":
            break
        await asyncio.sleep(0.02)

    records = await backend.list_usage_records(limit=20)
    decision_records = [r for r in records if r.slot == "decision"]
    assert any(
        r.turn_id == "bg_wd_1"
        and r.session_id == "sess_wd"
        and r.prompt_tokens == 120
        for r in decision_records
    )
    assert any(
        r.turn_id == rec.task_id
        and r.session_id == "sess_rc"
        and r.prompt_tokens == 120
        for r in decision_records
    )
    await backend.close()
