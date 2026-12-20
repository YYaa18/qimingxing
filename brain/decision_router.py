from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

import httpx

from brain.context_builder import estimate_tokens
from brain.llm_router import LLMRouter, LLMUsage
from brain.config import AppConfig

logger = logging.getLogger("qimingxing.decision")

FALLBACK_STATE_CHARS = 6000
# Avoid a second request for short messages in optional foreground preflights.
PREFLIGHT_MIN_TOKENS = 96


def preflight_eligible(request: str) -> bool:
    return len(request) <= FALLBACK_STATE_CHARS and estimate_tokens(request) >= PREFLIGHT_MIN_TOKENS


DecisionState = Union[str, Dict[str, Any], List[Dict[str, Any]]]


@dataclass
class DecisionAnswer:
    choice: Optional[str] = None
    score: Optional[float] = None
    noul: Optional[float] = None
    confidence: float = 0.0
    probabilities: Dict[str, float] = field(default_factory=dict)


def _wire_questions(
    questions: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """Translate internal question records to the System One wire schema.

    Internal callers use `question` and `options` because they are shared by
    the fast_utility fallback. Both Gemini Decisions and Jev/OpenRouter expect
    `instructions` plus `criteria`, so normalize once here.
    """
    normalized: Dict[str, Dict[str, Any]] = {}
    for key, raw in (questions or {}).items():
        if not isinstance(raw, dict):
            continue
        qtype = str(raw.get("type") or "noul").strip().lower()
        instructions = str(
            raw.get("instructions")
            or raw.get("question")
            or raw.get("prompt")
            or ""
        ).strip()
        item: Dict[str, Any] = {"type": qtype, "instructions": instructions}
        if qtype == "choice":
            criteria = raw.get("criteria")
            if not isinstance(criteria, dict) or not criteria:
                options = raw.get("options") or []
                criteria = {
                    str(option): str(option)
                    for option in options
                    if str(option).strip()
                }
            if not instructions:
                item["instructions"] = "Select exactly one option."
            item["criteria"] = criteria
        elif qtype == "score":
            criteria = raw.get("criteria")
            if not isinstance(criteria, list) or len(criteria) < 2:
                try:
                    low = int(raw.get("min", 0))
                    high = int(raw.get("max", 5))
                except (TypeError, ValueError):
                    low, high = 0, 5
                if high < low:
                    low, high = high, low
                criteria = [str(index) for index in range(low, high + 1)][:10]
            if not instructions:
                item["instructions"] = "Rate the state on this ordered scale."
            item["criteria"] = criteria
        elif qtype == "noul":
            criteria = raw.get("criteria")
            if criteria is not None:
                item["criteria"] = criteria
            if not instructions:
                item["instructions"] = "Is this statement true?"
        else:
            item["instructions"] = instructions or "Answer the question."
        normalized[str(key)] = item
    return normalized


def _apply_score_offsets(
    answers: Dict[str, DecisionAnswer],
    questions: Dict[str, Any],
) -> None:
    """Map zero-based provider score indices back onto caller min/max scales."""
    for key, raw in (questions or {}).items():
        if not isinstance(raw, dict):
            continue
        if str(raw.get("type") or "").strip().lower() != "score":
            continue
        if raw.get("criteria") is not None:
            continue
        try:
            low = float(raw.get("min", 0))
        except (TypeError, ValueError):
            low = 0.0
        answer = answers.get(str(key))
        if answer is not None and answer.score is not None:
            answer.score += low


def _json_payload(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _answers_from_payload(payload: Dict[str, Any]) -> Dict[str, DecisionAnswer]:
    raw = payload.get("answers") or payload.get("decisions") or payload
    if not isinstance(raw, dict):
        return {}
    answers: Dict[str, DecisionAnswer] = {}
    for key, value in raw.items():
        if key in ("answers", "decisions", "model", "usage"):
            continue
        if isinstance(value, dict):
            choice = value.get("choice")
            score = value.get("score")
            noul = value.get("noul")
            confidence = value.get("confidence")
            probabilities = value.get("probabilities") or {}
            probability_map = (
                {
                    str(k): float(v)
                    for k, v in probabilities.items()
                    if isinstance(v, (int, float))
                }
                if isinstance(probabilities, dict)
                else {}
            )
            if confidence is None and probability_map:
                confidence = max(probability_map.values())
            answers[str(key)] = DecisionAnswer(
                choice=str(choice) if choice is not None else None,
                score=float(score) if score is not None else None,
                noul=float(noul) if noul is not None else None,
                confidence=float(confidence or 0.0),
                probabilities=probability_map,
            )
        elif isinstance(value, (str, int, float)):
            answers[str(key)] = DecisionAnswer(
                choice=str(value), confidence=1.0
            )
    return answers


_DEFAULT_INPUT_CNY_PER_1M = {
    "gemini_decisions": 0.72,  # ~$0.10 / 1M input tokens, output free
    "jev": 0.3024,             # ~$0.042 / 1M input tokens, output free
}


def _normalize_gemini_decisions_endpoint(base_url: str) -> str:
    root = base_url.rstrip("/")
    for suffix in ("/v1beta/openai", "/v1/openai", "/openai", "/v1beta", "/v1"):
        if root.lower().endswith(suffix):
            root = root[: -len(suffix)].rstrip("/")
            break
    return f"{root}/v1beta/decisions"


def _estimate_decision_cost_cny(
    profile: Any,
    prompt_tokens: int,
    *,
    backend: str = "",
) -> float:
    if prompt_tokens <= 0:
        return 0.0
    explicit = getattr(profile, "input_cny_per_1m", None)
    if isinstance(explicit, (int, float)) and explicit >= 0:
        rate = float(explicit)
    else:
        rate = _DEFAULT_INPUT_CNY_PER_1M.get(backend, 0.0)
    if rate <= 0:
        return 0.0
    return round((prompt_tokens / 1_000_000.0) * rate, 8)


def _usage_for(
    profile: Any,
    state_text: str,
    questions: Dict[str, Any],
    *,
    backend: str = "",
    cost: Optional[float] = None,
) -> LLMUsage:
    prompt_tokens = estimate_tokens(
        state_text + "\n" + json.dumps(questions, ensure_ascii=False)
    )
    resolved_cost = (
        max(0.0, float(cost))
        if cost is not None
        else _estimate_decision_cost_cny(profile, prompt_tokens, backend=backend)
    )
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=0,
        total_tokens=prompt_tokens,
        estimated_cost_cny=resolved_cost,
        model=str(getattr(profile, "model", "") or ""),
        profile=str(getattr(profile, "name", "") or ""),
        provider=str(
            getattr(profile, "provider_id", "")
            or getattr(profile, "provider", "")
            or ""
        ),
        slot="decision",
    )


class DecisionRouter:
    """System One discriminator adapter with fast_utility fallback.

    Gemini Decisions and TypeSafe/OpenRouter Jev are protocol-specific, but
    callers only see {choice, score, noul} answers. Any error/timeout falls
    back to the existing fast_utility JSON path so callers stay branch-free.
    """

    def __init__(
        self,
        config: AppConfig,
        llm_router: LLMRouter,
        *,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self.llm_router = llm_router
        self._transport = transport
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def profile(self) -> Any:
        return self.config.resolve_slot_profile("decision")

    @property
    def available(self) -> bool:
        profile = self.profile
        return bool(
            self.config.decision.enabled
            and profile is not None
            and getattr(profile, "provider", "") != "mock"
        )

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None and not client.is_closed:
            await client.aclose()

    def _http_client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        client = self._client
        if client is None or client.is_closed:
            client = httpx.AsyncClient(
                timeout=timeout,
                transport=self._transport,
                limits=httpx.Limits(
                    max_keepalive_connections=4, keepalive_expiry=120.0
                ),
            )
            self._client = client
        return client

    def _backend(self, profile: Any) -> str:
        model = str(getattr(profile, "model", "") or "").lower()
        base = str(getattr(profile, "base_url", "") or "").lower()
        provider = str(getattr(profile, "provider_id", "") or "").lower()
        if "gemini" in model or "gemini" in provider or "generativelanguage" in base:
            return "gemini_decisions"
        if "openrouter" in provider or "openrouter" in base:
            return "jev"
        return "jev"

    async def decide(
        self,
        *,
        state: DecisionState,
        questions: Dict[str, Dict[str, Any]],
        timeout_sec: Optional[float] = None,
    ) -> Tuple[Dict[str, DecisionAnswer], LLMUsage, str]:
        state_text = (
            state
            if isinstance(state, str)
            else json.dumps(state, ensure_ascii=False, default=str)
        )
        state_text = self.config.redact_secrets(state_text)
        timeout = max(
            0.5,
            float(
                timeout_sec
                if timeout_sec is not None
                else self.config.decision.timeout_sec
            ),
        )
        profile = self.profile
        if not self.available or profile is None:
            return await self._fallback(
                state_text, questions, timeout=timeout
            )
        backend = self._backend(profile)
        wire_questions = _wire_questions(questions)
        try:
            answers = await asyncio.wait_for(
                self._call_backend(
                    profile, backend, state_text, wire_questions, timeout
                ),
                timeout=timeout,
            )
            _apply_score_offsets(answers, questions)
            return (
                answers,
                _usage_for(
                    profile, state_text, wire_questions, backend=backend
                ),
                backend,
            )
        except Exception as exc:
            logger.info(
                "Decision backend %s failed (%s); falling back to fast_utility",
                backend,
                exc,
            )
            return await self._fallback(
                state_text, questions, timeout=timeout
            )

    async def _call_backend(
        self,
        profile: Any,
        backend: str,
        state_text: str,
        questions: Dict[str, Dict[str, Any]],
        timeout: float,
    ) -> Dict[str, DecisionAnswer]:
        base = str(getattr(profile, "base_url", "") or "").rstrip("/")
        if not base:
            raise RuntimeError("decision slot has no base_url")
        if backend == "gemini_decisions":
            endpoint = _normalize_gemini_decisions_endpoint(base)
            headers = {"x-goog-api-key": str(getattr(profile, "api_key", "") or "")}
            payload = {
                "model": str(getattr(profile, "model", "") or ""),
                "input": state_text,
                "questions": questions,
            }
        elif backend == "jev" and (
            "openrouter" in str(getattr(profile, "provider_id", "") or "").lower()
            or "openrouter" in base.lower()
        ):
            endpoint = f"{base}/decisions"
            headers = {
                "Authorization": f"Bearer {getattr(profile, 'api_key', '') or ''}"
            }
            payload = {
                "model": str(getattr(profile, "model", "") or ""),
                "state": state_text,
                "questions": questions,
            }
        else:
            endpoint = (
                f"{base}/systemone"
                if base.endswith("/v1")
                else f"{base}/v1/systemone"
            )
            headers = {
                "Authorization": f"Bearer {getattr(profile, 'api_key', '') or ''}"
            }
            payload = {
                "model": str(getattr(profile, "model", "") or ""),
                "state": state_text,
                "questions": questions,
            }
        timeout_obj = httpx.Timeout(timeout, connect=min(8.0, timeout))
        client = self._http_client(timeout_obj)
        response = await client.post(
            endpoint, headers=headers, json=payload, timeout=timeout_obj
        )
        response.raise_for_status()
        return _answers_from_payload(_json_payload(response.json()))

    async def _fallback(
        self,
        state_text: str,
        questions: Dict[str, Dict[str, Any]],
        *,
        timeout: float,
    ) -> Tuple[Dict[str, DecisionAnswer], LLMUsage, str]:
        prompt = (
            "你是启明星的快速判别器。根据状态回答下列问题，只输出 JSON 对象：\n"
            '每个问题的答案形如 {"choice": "...", "score": 1, "noul": 0.0, '
            '"confidence": 0.0}。\n'
            f"问题定义：{json.dumps(questions, ensure_ascii=False)}\n\n"
            f"状态：\n{state_text[:FALLBACK_STATE_CHARS]}"
        )
        try:
            result = await asyncio.wait_for(
                self.llm_router.complete_with_tools(
                    [{"role": "user", "content": prompt}],
                    [],
                    profile_name="@slot:fast_utility",
                ),
                timeout=timeout,
            )
            usage = result.usage
            decision_usage = LLMUsage(
                prompt_tokens=usage.prompt_tokens,
                prompt_cache_hit_tokens=usage.prompt_cache_hit_tokens,
                cached_input_tokens=usage.cached_input_tokens,
                completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
                estimated_cost_cny=usage.estimated_cost_cny,
                model=usage.model,
                profile=usage.profile,
                provider=usage.provider,
                slot="decision",
            )
            return (
                _answers_from_payload(_json_payload(result.content or "")),
                decision_usage,
                "fast_utility",
            )
        except Exception as exc:
            logger.debug("Decision fallback failed: %s", exc)
            profile = self.profile
            return (
                {},
                _usage_for(profile, state_text, questions)
                if profile is not None
                else LLMUsage(slot="decision"),
                "fast_utility",
            )
