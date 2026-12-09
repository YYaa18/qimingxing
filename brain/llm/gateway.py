from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import httpx

from brain.config import AppConfig, ProfileConfig, is_local_provider

logger = logging.getLogger("qimingxing.llm.gateway")

EndpointKey = Tuple[str, str, str]

_NON_CHAT_MODEL_TOKENS = ("ocr", "embed", "embedding", "asr", "tts", "whisper", "cosyvoice", "sensevoice", "decision", "rerank", "dall-e", "imagen", "flux")
_FAST_MODEL_TOKENS = ("flash", "mini", "lite", "haiku", "turbo", "fast", "nano")
_SLOW_MODEL_TOKENS = ("router", "reasoner", "r1", "opus", "o1", "o3", "thinking")


def is_fast_model_name(model: str) -> bool:
    low = str(model or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _FAST_MODEL_TOKENS)


def is_slow_model_name(model: str) -> bool:
    low = str(model or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _SLOW_MODEL_TOKENS)


def is_chat_capable_model_name(model: str) -> bool:
    low = str(model or "").strip().lower()
    if not low:
        return False
    return not any(tok in low for tok in _NON_CHAT_MODEL_TOKENS)


@dataclass(frozen=True)
class StreamTimeoutPolicy:
    """Separates TCP connect, time-to-first-token (TTFT), and inter-chunk idle timeouts."""

    connect_timeout: float
    ttft_timeout: float
    idle_timeout: float
    write_timeout: float = 30.0
    pool_timeout: float = 10.0

    def httpx_timeout(self) -> httpx.Timeout:
        read_ceiling = max(self.ttft_timeout, self.idle_timeout) + 5.0
        return httpx.Timeout(
            connect=self.connect_timeout,
            read=read_ceiling,
            write=self.write_timeout,
            pool=self.pool_timeout,
        )


def resolve_stream_timeout_policy(
    profile: ProfileConfig,
    adapter_timeout: float,
    *,
    routing: Any = None,
    has_fallback: bool = False,
) -> StreamTimeoutPolicy:
    """Compute TTFT and per-chunk idle timeouts without prematurely cutting live streams."""
    raw_base = max(0.5, float(adapter_timeout or 30.0))
    slow_model = is_slow_model_name(getattr(profile, "model", ""))
    # Slow router/reasoning models regularly need 40-75s TTFT on large multi-tool
    # contexts; honor short unit-test timeouts (<20s) while preventing spurious
    # 30s circuit-breaker trips in production long tasks.
    base = max(raw_base, 75.0) if (slow_model and raw_base >= 20.0) else raw_base
    connect = min(10.0, base)

    configured_ttft = float(getattr(routing, "ttft_timeout_sec", 0.0) or 0.0)
    configured_idle = float(getattr(routing, "stream_idle_timeout_sec", 0.0) or 0.0)

    if configured_ttft > 0:
        ttft = min(base, configured_ttft)
    elif has_fallback:
        # When a healthy fallback candidate exists, cap TTFT wait so a hung
        # upstream fails over cleanly instead of stalling 120s, while still
        # giving slow router/reasoning models enough headroom for large prompts.
        ttft_cap = 65.0 if slow_model else 45.0
        ttft = min(base, ttft_cap)
    else:
        ttft = base

    if configured_idle > 0:
        idle = min(base, configured_idle)
    else:
        idle_cap = 50.0 if slow_model else 35.0
        idle = min(base, idle_cap)

    return StreamTimeoutPolicy(
        connect_timeout=connect,
        ttft_timeout=max(0.1, ttft),
        idle_timeout=max(0.1, idle),
    )


async def iter_sse_lines_with_timeouts(
    resp: Any,
    *,
    ttft_timeout: float,
    idle_timeout: float,
) -> AsyncIterator[str]:
    """Yield SSE lines enforcing TTFT before first line and idle timeout between lines."""
    aiter = resp.aiter_lines().__aiter__()
    seen_first = False
    try:
        while True:
            limit = idle_timeout if seen_first else ttft_timeout
            try:
                line = await asyncio.wait_for(aiter.__anext__(), timeout=limit)
            except StopAsyncIteration:
                return
            except asyncio.TimeoutError as exc:
                phase = "idle" if seen_first else "TTFT"
                raise httpx.ReadTimeout(
                    f"Stream {phase} timeout ({limit:.2f}s)"
                ) from exc
            if not seen_first and str(line).strip():
                seen_first = True
            yield line
    finally:
        aclose = getattr(aiter, "aclose", None)
        if callable(aclose):
            try:
                await aclose()
            except Exception:
                pass


@dataclass
class EndpointHealthState:
    consecutive_failures: int = 0
    trip_count: int = 0
    cooldown_until: float = 0.0
    total_successes: int = 0
    total_failures: int = 0
    ema_ttft_ms: float = 0.0
    last_error_code: str = ""
    last_failure_at: float = 0.0


class ProviderHealthTracker:
    """In-memory per-endpoint circuit breaker and latency tracker."""

    def __init__(
        self,
        *,
        failure_threshold: int = 2,
        base_cooldown_sec: float = 60.0,
        max_cooldown_sec: float = 180.0,
    ) -> None:
        self._failure_threshold = max(1, int(failure_threshold))
        self._base_cooldown_sec = max(1.0, float(base_cooldown_sec))
        self._max_cooldown_sec = max(self._base_cooldown_sec, float(max_cooldown_sec))
        self._states: Dict[EndpointKey, EndpointHealthState] = {}

    @staticmethod
    def endpoint_key(profile: ProfileConfig) -> EndpointKey:
        return (
            str(profile.provider_id or profile.provider or "").strip(),
            str(profile.model or "").strip(),
            str(profile.base_url or "").strip(),
        )

    def _state(self, profile: ProfileConfig) -> EndpointHealthState:
        key = self.endpoint_key(profile)
        state = self._states.get(key)
        if state is None:
            state = EndpointHealthState()
            self._states[key] = state
        return state

    def is_open(self, profile: ProfileConfig, *, now: Optional[float] = None) -> bool:
        state = self._states.get(self.endpoint_key(profile))
        if state is None or state.cooldown_until <= 0:
            return False
        ts = time.monotonic() if now is None else now
        return ts < state.cooldown_until

    def record_success(
        self,
        profile: ProfileConfig,
        *,
        ttft_ms: Optional[float] = None,
    ) -> None:
        state = self._state(profile)
        state.consecutive_failures = 0
        state.trip_count = 0
        state.cooldown_until = 0.0
        state.total_successes += 1
        if ttft_ms is not None and ttft_ms >= 0:
            if state.ema_ttft_ms <= 0:
                state.ema_ttft_ms = float(ttft_ms)
            else:
                state.ema_ttft_ms = 0.7 * state.ema_ttft_ms + 0.3 * float(ttft_ms)

    def record_failure(
        self,
        profile: ProfileConfig,
        error_code: str,
        *,
        open_immediately: bool = False,
        now: Optional[float] = None,
    ) -> bool:
        ts = time.monotonic() if now is None else now
        state = self._state(profile)
        state.consecutive_failures += 1
        state.total_failures += 1
        state.last_error_code = str(error_code or "")
        state.last_failure_at = ts
        if open_immediately or state.consecutive_failures >= self._failure_threshold:
            state.trip_count += 1
            cooldown = min(
                self._max_cooldown_sec,
                self._base_cooldown_sec * (2 ** min(state.trip_count - 1, 2)),
            )
            state.cooldown_until = ts + cooldown
            logger.warning(
                "LLM circuit opened for %s/%s (code=%s, cooldown=%.0fs, trips=%d)",
                profile.provider_id or profile.provider,
                profile.model,
                state.last_error_code,
                cooldown,
                state.trip_count,
            )
            return True
        return False

    def order_candidates(
        self,
        candidates: Sequence[ProfileConfig],
        *,
        now: Optional[float] = None,
    ) -> List[ProfileConfig]:
        if len(candidates) <= 1:
            return list(candidates)
        ts = time.monotonic() if now is None else now
        healthy: List[ProfileConfig] = []
        tripped: List[ProfileConfig] = []
        for cand in candidates:
            if self.is_open(cand, now=ts):
                tripped.append(cand)
            else:
                healthy.append(cand)
        return healthy + tripped

    def health_snapshot(self, *, now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
        ts = time.monotonic() if now is None else now
        out: Dict[str, Dict[str, Any]] = {}
        for (prov, model, _url), state in self._states.items():
            label = f"{prov}/{model}"
            remaining = max(0.0, state.cooldown_until - ts) if state.cooldown_until > 0 else 0.0
            out[label] = {
                "circuit_open": remaining > 0,
                "cooldown_remaining_sec": round(remaining, 1),
                "consecutive_failures": state.consecutive_failures,
                "total_successes": state.total_successes,
                "total_failures": state.total_failures,
                "ema_ttft_ms": round(state.ema_ttft_ms, 1),
                "last_error_code": state.last_error_code,
            }
        return out


def _profile_has_credentials(profile: ProfileConfig, config: AppConfig) -> bool:
    if profile.provider == "mock":
        return True
    if is_local_provider(profile.provider_id, profile.base_url, profile.provider):
        return True
    if str(profile.api_key or "").strip():
        return True
    if profile.provider_id and profile.provider_id in config.providers:
        prov = config.providers[profile.provider_id]
        if not prov.auth_required or str(prov.api_key or "").strip():
            return True
    return False


def discover_auto_fallbacks(
    config: AppConfig,
    router: Any,
    primary: ProfileConfig,
    seen: Set[Tuple[str, str, str, str]],
) -> List[ProfileConfig]:
    """Discover credentialed, chat-capable fallback slots when explicit fallbacks are empty."""
    routing = getattr(config, "model_routing", None)
    if routing is None or not getattr(config, "has_explicit_routing", False):
        return []
    if not getattr(routing, "auto_fallback_enabled", True):
        return []

    discovered: List[ProfileConfig] = []
    # Prefer fast/general slots; never pull decision/asr/tts/image_gen/ocr-only slots.
    for slot_name in ("fast_utility", "worker", "chat", "vision_ocr"):
        route = getattr(routing, slot_name, None)
        if route is None:
            continue
        prov_id = str(getattr(route, "provider", "") or "").strip()
        model_name = str(getattr(route, "model", "") or "").strip()
        if not prov_id or not model_name:
            continue
        if prov_id not in config.providers:
            continue
        if not is_chat_capable_model_name(model_name):
            continue
        try:
            cand = router.get_profile(f"@slot:{slot_name}")
        except Exception:
            continue
        if cand is None or not cand.model:
            continue
        if not _profile_has_credentials(cand, config):
            continue
        sig = (cand.provider, cand.provider_id, cand.model, cand.base_url)
        if sig in seen:
            continue
        seen.add(sig)
        discovered.append(cand)
    return discovered


def resolve_fast_worker_slot(config: AppConfig) -> Optional[str]:
    """Return `@slot:fast_utility` when worker slot is unset and fast_utility is a faster model.

    Explicitly configured `worker` slots are always respected and return None here
    so the caller keeps `@slot:worker`.
    """
    if not getattr(config, "has_explicit_routing", False):
        return None
    bg_cfg = getattr(config, "background_tasks", None)
    if bg_cfg is not None and not getattr(bg_cfg, "prefer_fast_worker_slot", True):
        return None
    routing = getattr(config, "model_routing", None)
    if routing is None:
        return None
    worker_route = getattr(routing, "worker", None)
    if worker_route is not None and worker_route.provider and worker_route.model:
        return None
    fast_route = getattr(routing, "fast_utility", None)
    chat_route = getattr(routing, "chat", None)
    if fast_route is None or not fast_route.provider or not fast_route.model:
        return None
    if fast_route.provider not in config.providers:
        return None
    if not is_chat_capable_model_name(fast_route.model):
        return None
    prov = config.providers[fast_route.provider]
    if prov.auth_required and not str(prov.api_key or "").strip():
        return None
    if chat_route is not None and (
        fast_route.provider == chat_route.provider and fast_route.model == chat_route.model
    ):
        return None
    if is_fast_model_name(fast_route.model) or (
        chat_route is not None and is_slow_model_name(chat_route.model)
    ):
        return "@slot:fast_utility"
    return None
