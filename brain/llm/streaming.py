from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx

from brain.config import AppConfig, ProfileConfig, is_local_provider
from brain.gemini_native import is_gemini_native_profile
from brain.providers import resolve_provider_adapter

from brain.llm.gateway import (
    ProviderHealthTracker,
    discover_auto_fallbacks,
    iter_sse_lines_with_timeouts,
    resolve_stream_timeout_policy,
)
from brain.llm.message_sanitizer import sanitize_messages_for_llm
from brain.llm.models import (
    LLMCompletionResult,
    LLMError,
    LLMUsage,
    ToolCallRequest,
    _parse_usage,
    _upstream_error_message,
    parse_dsml_tool_calls,
)

logger = logging.getLogger("qimingxing.llm.streaming")

_ADVISOR_OPEN_PREFIX = "[Advisor consultation #"
_ADVISOR_OPEN_RE = re.compile(r"^\[Advisor consultation #\d+\]")
_ADVISOR_CLOSE_PREFIX = "[End of advisor consultation #"
_ADVISOR_CLOSE_RE = re.compile(r"\[End of advisor consultation #\d+\]")


class _AdvisorStreamFilter:
    """Split StepFun internal `[Advisor consultation #N]` blocks out of visible text.

    Routes internal advisor review blocks to reasoning deltas so they never leak
    into user-facing chat bubbles or assistant message history, while passing
    ordinary text through with zero buffering overhead.
    """

    def __init__(self) -> None:
        self._in_advisor = False
        self._buf = ""
        self._trim_leading_ws = False

    def feed(self, chunk: str) -> Tuple[str, str]:
        """Return `(visible_text, reasoning_text)` for an incoming content chunk."""
        if not chunk:
            return "", ""
        visible_parts: List[str] = []
        reasoning_parts: List[str] = []
        data = self._buf + chunk
        self._buf = ""

        while data:
            if self._in_advisor:
                m = _ADVISOR_CLOSE_RE.search(data)
                if m is not None:
                    reasoning_parts.append(data[: m.end()])
                    data = data[m.end() :]
                    self._in_advisor = False
                    self._trim_leading_ws = True
                    continue
                # Hold back only a possible partial closing tag at the tail.
                hold = data.rfind("[")
                if hold >= 0 and len(data) - hold < 40:
                    tail = data[hold:]
                    if _ADVISOR_CLOSE_PREFIX.startswith(tail) or tail.startswith(_ADVISOR_CLOSE_PREFIX):
                        if hold > 0:
                            reasoning_parts.append(data[:hold])
                        self._buf = tail
                        break
                reasoning_parts.append(data)
                break

            if self._trim_leading_ws:
                stripped = data.lstrip("\r\n")
                if not stripped:
                    break
                data = stripped
                self._trim_leading_ws = False

            bracket = data.find("[")
            if bracket < 0:
                visible_parts.append(data)
                break
            if bracket > 0:
                visible_parts.append(data[:bracket])
                data = data[bracket:]

            m_open = _ADVISOR_OPEN_RE.match(data)
            if m_open is not None:
                self._in_advisor = True
                reasoning_parts.append(data[: m_open.end()])
                data = data[m_open.end() :]
                continue

            if len(data) < 36 and (
                _ADVISOR_OPEN_PREFIX.startswith(data)
                or (data.startswith(_ADVISOR_OPEN_PREFIX) and "]" not in data)
            ):
                self._buf = data
                break

            visible_parts.append("[")
            data = data[1:]

        return "".join(visible_parts), "".join(reasoning_parts)

    def finish(self) -> Tuple[str, str]:
        """Flush any residual buffer at stream end."""
        if not self._buf:
            return "", ""
        tail = self._buf
        self._buf = ""
        if self._in_advisor:
            return "", tail
        return tail, ""


class OpenAIStreamMixin:
    """OpenAI-compatible streaming and tool completion (moved verbatim)."""

    async def _stream_openai_compatible(
        self,
        messages: List[Dict[str, Any]],
        profile: ProfileConfig,
        *,
        json_mode: bool = False,
        thinking_effort: Optional[str] = None,
        on_reasoning_delta: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> AsyncIterator[str]:
        adapter = resolve_provider_adapter(profile)
        messages, _ = sanitize_messages_for_llm(messages)
        try:
            request = adapter.build_request(
                messages,
                [],
                profile,
                self._config,
                json_mode=json_mode,
                thinking_effort=thinking_effort,
            )
        except ValueError as exc:
            code = "MISSING_API_KEY" if "API Key" in str(exc) else "INVALID_CONFIG"
            raise LLMError(code, str(exc)) from exc
        url = request.url
        headers = request.headers
        body = request.body
        self.last_usage = None

        routing = getattr(self._config, "model_routing", None)
        timeout_policy = resolve_stream_timeout_policy(
            profile,
            adapter.timeout_seconds(profile),
            routing=routing,
            has_fallback=False,
        )
        timeout = timeout_policy.httpx_timeout()
        logged_reasoning = False
        finish_reason = "stop"
        refusal = ""
        emitted_content = False
        advisor_filter = _AdvisorStreamFilter()
        async with self._client_ctx(timeout) as client:
            async with client.stream("POST", url, headers=headers, json=body, timeout=timeout) as resp:
                if resp.status_code >= 400:
                    raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                    raise LLMError(
                        f"UPSTREAM_HTTP_{resp.status_code}",
                        _upstream_error_message(self._config, resp.status_code, raw_err),
                    )
                async for line in iter_sse_lines_with_timeouts(
                    resp,
                    ttft_timeout=timeout_policy.ttft_timeout,
                    idle_timeout=timeout_policy.idle_timeout,
                ):
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk.get("error"), dict):
                        err_msg = str(chunk["error"].get("message") or chunk["error"])
                        raise LLMError(
                            "UPSTREAM_STREAM_ERROR",
                            self._config.redact_secrets(err_msg[:300]),
                        )
                    if isinstance(chunk.get("usage"), dict):
                        self.last_usage = _parse_usage(
                            chunk["usage"], profile.model, profile.name, profile=profile
                        )
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])
                    delta = choice.get("delta") or {}
                    if delta.get("refusal"):
                        refusal = str(delta["refusal"])
                    reasoning_tok = delta.get("reasoning_content")
                    if reasoning_tok:
                        if on_reasoning_delta is not None:
                            await on_reasoning_delta(str(reasoning_tok))
                        elif not logged_reasoning:
                            logged_reasoning = True
                            logger.debug(
                                "Ignoring reasoning_content stream from profile=%s model=%s",
                                profile.name,
                                profile.model,
                            )
                    content = delta.get("content")
                    if content:
                        vis_tok, adv_reason = advisor_filter.feed(str(content))
                        if adv_reason and on_reasoning_delta is not None:
                            await on_reasoning_delta(adv_reason)
                        if vis_tok:
                            emitted_content = True
                            yield vis_tok
        vis_tail, adv_tail = advisor_filter.finish()
        if adv_tail and on_reasoning_delta is not None:
            await on_reasoning_delta(adv_tail)
        if vis_tail:
            emitted_content = True
            yield vis_tail
        if not emitted_content:
            if refusal:
                yield f"（内容安全策略拒绝了这次请求：{refusal}）"
            else:
                finish_notes = {
                    "insufficient_system_resource": "（DeepSeek 当前资源紧张，这次没有完成生成，请稍后重试。）",
                    "aborted": "（本次生成被中止，请重试。）",
                    "content_filter": "（内容安全策略拦截了这次回答。）",
                    "length": "（回答达到长度上限，未能完整生成。）",
                }
                note = finish_notes.get(finish_reason, "")
                if note:
                    yield note

    @staticmethod
    def _is_retryable_llm_error(exc: LLMError) -> bool:
        return exc.code in {
            "UPSTREAM_HTTP_408",
            "UPSTREAM_HTTP_429",
            "UPSTREAM_HTTP_500",
            "UPSTREAM_HTTP_502",
            "UPSTREAM_HTTP_503",
            "UPSTREAM_HTTP_504",
            "LLM_TIMEOUT",
            "LLM_NETWORK_ERROR",
        }

    @classmethod
    def _is_failover_llm_error(cls, exc: LLMError) -> bool:
        return cls._is_retryable_llm_error(exc) or exc.code in {
            "UPSTREAM_HTTP_401",
            "UPSTREAM_HTTP_402",
            "MISSING_API_KEY",
        }

    def _resolve_failover_candidates(
        self,
        profile_name: Optional[str],
    ) -> List[ProfileConfig]:
        """Build ordered deduplicated [primary, fallback1, ...] profile candidates."""
        primary = self.get_profile(profile_name)
        candidates: List[ProfileConfig] = [primary]
        seen = {(primary.provider, primary.provider_id, primary.model, primary.base_url)}

        routing = getattr(self._config, "model_routing", None)
        raw_fallbacks: List[str] = []
        if routing is not None:
            if profile_name and profile_name.startswith("@slot:"):
                slot = profile_name[6:].strip().lower()
                route = getattr(routing, slot, None)
                if route is not None:
                    raw_fallbacks.extend(getattr(route, "fallback_slots", []) or [])
                fb_map = getattr(routing, "fallback_routes", None) or {}
                raw_fallbacks.extend(fb_map.get(slot, []) or [])
                raw_fallbacks.extend(fb_map.get(profile_name, []) or [])
            else:
                fb_map = getattr(routing, "fallback_routes", None) or {}
                key = profile_name or self.active_profile
                raw_fallbacks.extend(fb_map.get(key, []) or [])
                if getattr(primary, "slot", ""):
                    route = getattr(routing, primary.slot, None)
                    if route is not None:
                        raw_fallbacks.extend(getattr(route, "fallback_slots", []) or [])
                    raw_fallbacks.extend(fb_map.get(primary.slot, []) or [])

        for item in raw_fallbacks:
            target = str(item or "").strip()
            if not target:
                continue
            lookup = target
            if (
                not target.startswith("@slot:")
                and target not in self._config.profiles
                and routing is not None
                and hasattr(routing, target)
            ):
                lookup = f"@slot:{target}"
            try:
                cand = self.get_profile(lookup)
            except Exception:
                continue
            if cand is None or not cand.model:
                continue
            sig = (cand.provider, cand.provider_id, cand.model, cand.base_url)
            if sig in seen:
                continue
            seen.add(sig)
            candidates.append(cand)
        candidates.extend(discover_auto_fallbacks(self._config, self, primary, seen))
        health = getattr(self, "_health", None)
        if health is not None:
            return health.order_candidates(candidates)
        return candidates

    def _get_health_tracker(self) -> ProviderHealthTracker:
        tracker = getattr(self, "_health", None)
        if tracker is None:
            cooldown = float(
                getattr(
                    getattr(self._config, "model_routing", None),
                    "circuit_breaker_cooldown_sec",
                    60.0,
                )
                or 60.0
            )
            tracker = ProviderHealthTracker(base_cooldown_sec=cooldown)
            self._health = tracker
        return tracker

    async def _complete_with_tools_once(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        profile: ProfileConfig,
        *,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_reasoning_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_server_tool_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_search_status: Optional[Callable[[str], Awaitable[None]]] = None,
        thinking_effort: Optional[str] = None,
        has_fallback: bool = False,
    ) -> LLMCompletionResult:
        try:
            if profile.provider == "mock":
                chunks: List[str] = []
                async for tok in self._stream_mock(messages, profile):
                    chunks.append(tok)
                    if on_text_delta is not None:
                        await on_text_delta(tok)
                full = "".join(chunks)
                usage = LLMUsage(
                    model=profile.model,
                    profile=profile.name,
                    provider=profile.provider_id or profile.provider,
                    slot=profile.slot or "chat",
                )
                self.last_usage = usage
                return LLMCompletionResult(content=full, finish_reason="stop", usage=usage)

            if profile.provider == "openai_compatible" and is_gemini_native_profile(profile):
                res = await self._complete_gemini_with_tools(
                    messages,
                    tools,
                    profile,
                    on_text_delta=on_text_delta,
                    on_reasoning_delta=on_reasoning_delta,
                    on_search_status=on_search_status,
                    thinking_effort=thinking_effort,
                    has_fallback=has_fallback,
                )
                self.last_usage = res.usage
                return res
            if profile.provider == "openai_compatible":
                res = await self._complete_openai_with_tools(
                    messages,
                    tools,
                    profile,
                    on_text_delta=on_text_delta,
                    on_reasoning_delta=on_reasoning_delta,
                    on_server_tool_event=on_server_tool_event,
                    thinking_effort=thinking_effort,
                    has_fallback=has_fallback,
                )
                self.last_usage = res.usage
                return res

            if profile.provider == "anthropic":
                res = await self._complete_anthropic_with_tools(
                    messages,
                    tools,
                    profile,
                    on_text_delta=on_text_delta,
                    thinking_effort=thinking_effort,
                    has_fallback=has_fallback,
                )
                self.last_usage = res.usage
                return res

            # Fallback for unknown providers: stream text cleanly
            chunks = []
            async for tok in self.stream_chat(messages, profile_name=profile.name):
                chunks.append(tok)
                if on_text_delta is not None:
                    await on_text_delta(tok)
            usage = self.last_usage or LLMUsage(
                model=profile.model,
                profile=profile.name,
                provider=profile.provider_id or profile.provider,
                slot=profile.slot or "chat",
            )
            return LLMCompletionResult(content="".join(chunks), finish_reason="stop", usage=usage)
        except asyncio.CancelledError:
            raise
        except LLMError:
            raise
        except httpx.TimeoutException as exc:
            safe_msg = self._config.redact_secrets(f"上游模型请求超时 ({profile.model}): {exc}")
            raise LLMError("LLM_TIMEOUT", safe_msg) from exc
        except httpx.HTTPError as exc:
            safe_msg = self._config.redact_secrets(f"上游模型网络错误 ({profile.model}): {exc}")
            raise LLMError("LLM_NETWORK_ERROR", safe_msg) from exc
        except Exception as exc:
            safe_msg = self._config.redact_secrets(f"上游模型调用异常 ({profile.model}): {exc}")
            raise LLMError("LLM_INTERNAL_ERROR", safe_msg) from exc

    async def complete_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        *,
        profile_name: Optional[str] = None,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_reasoning_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_server_tool_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_search_status: Optional[Callable[[str], Awaitable[None]]] = None,
        thinking_effort: Optional[str] = None,
        on_request_error: Optional[Callable[[Dict[str, Any], int, str], Awaitable[Any]]] = None,
    ) -> LLMCompletionResult:
        """Execute a single chat completion round with retry backoff and slot failover."""
        candidates = self._resolve_failover_candidates(profile_name)
        routing = getattr(self._config, "model_routing", None)
        max_retries = max(0, int(getattr(routing, "retry_max_attempts", 2) or 0))
        base_delay = max(0.0, float(getattr(routing, "retry_base_delay_sec", 0.8) or 0.0))
        max_delay = max(base_delay, float(getattr(routing, "retry_max_delay_sec", 8.0) or 8.0))

        health = self._get_health_tracker()
        started = time.perf_counter()
        last_error: Optional[LLMError] = None
        used_profile = candidates[0]

        try:
            for cand_idx, profile in enumerate(candidates):
                used_profile = profile
                has_next = cand_idx + 1 < len(candidates)
                attempt = 0
                while True:
                    emitted_any_delta = False
                    attempt_started = time.perf_counter()

                    async def _guarded_delta(tok: str) -> None:
                        nonlocal emitted_any_delta
                        emitted_any_delta = True
                        if on_text_delta is not None:
                            await on_text_delta(tok)

                    delta_cb = _guarded_delta if on_text_delta is not None else None
                    try:
                        res = await self._complete_with_tools_once(
                            messages,
                            tools,
                            profile,
                            on_text_delta=delta_cb,
                            on_reasoning_delta=on_reasoning_delta,
                            on_server_tool_event=on_server_tool_event,
                            on_search_status=on_search_status,
                            thinking_effort=thinking_effort,
                            has_fallback=has_next,
                        )
                        health.record_success(
                            profile,
                            ttft_ms=(time.perf_counter() - attempt_started) * 1000.0,
                        )
                        return res
                    except asyncio.CancelledError:
                        raise
                    except LLMError as exc:
                        last_error = exc
                        attempt_elapsed = time.perf_counter() - attempt_started
                        # Never replay or fail over once partial tokens reached the caller.
                        if emitted_any_delta:
                            raise
                        recovery_hint = None
                        if on_request_error is not None:
                            try:
                                recovery_hint = await on_request_error(
                                    {
                                        "code": exc.code,
                                        "message": self._config.redact_secrets(exc.message),
                                        "profile": profile.name,
                                        "model": profile.model,
                                    },
                                    attempt,
                                    profile.name,
                                )
                            except Exception:
                                recovery_hint = None
                        # If a slow timeout already burned >=15s and a healthy fallback exists,
                        # fail over immediately instead of stacking multiple slow retries.
                        skip_retry_for_slow_timeout = (
                            exc.code == "LLM_TIMEOUT"
                            and has_next
                            and attempt_elapsed >= 15.0
                        )
                        if (
                            not skip_retry_for_slow_timeout
                            and self._is_retryable_llm_error(exc)
                            and attempt < max_retries
                        ):
                            delay = min(max_delay, base_delay * (2 ** attempt))
                            retry_after_ms = getattr(recovery_hint, "retry_after_ms", 0)
                            if isinstance(retry_after_ms, int) and retry_after_ms > 0:
                                delay = max(delay, min(max_delay, retry_after_ms / 1000.0))
                            attempt += 1
                            logger.warning(
                                "Retrying LLM call after %s (profile=%s model=%s attempt=%d/%d delay=%.2fs)",
                                exc.code,
                                profile.name,
                                profile.model,
                                attempt,
                                max_retries,
                                delay,
                            )
                            if delay > 0:
                                await asyncio.sleep(delay)
                            continue
                        if has_next and self._is_failover_llm_error(exc):
                            health.record_failure(
                                profile, exc.code, open_immediately=True
                            )
                            nxt = candidates[cand_idx + 1]
                            logger.warning(
                                "LLM failover: %s (%s) -> %s (%s) due to %s",
                                profile.name,
                                profile.model,
                                nxt.name,
                                nxt.model,
                                exc.code,
                            )
                            break
                        if self._is_failover_llm_error(exc):
                            health.record_failure(
                                profile, exc.code, open_immediately=False
                            )
                        raise
            assert last_error is not None
            raise last_error
        finally:
            logger.debug(
                "complete_with_tools profile=%s elapsed_ms=%d",
                used_profile.name,
                int((time.perf_counter() - started) * 1000),
            )

    async def _complete_openai_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        profile: ProfileConfig,
        *,
        on_text_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_reasoning_delta: Optional[Callable[[str], Awaitable[None]]] = None,
        on_server_tool_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        thinking_effort: Optional[str] = None,
        has_fallback: bool = False,
    ) -> LLMCompletionResult:
        adapter = resolve_provider_adapter(profile)
        messages, _ = sanitize_messages_for_llm(messages)
        try:
            request = adapter.build_request(
                messages, tools, profile, self._config, thinking_effort=thinking_effort
            )
        except ValueError as exc:
            code = "MISSING_API_KEY" if "API Key" in str(exc) else "INVALID_CONFIG"
            raise LLMError(code, str(exc)) from exc
        url = request.url
        headers = request.headers
        body = request.body
        routing = getattr(self._config, "model_routing", None)
        timeout_policy = resolve_stream_timeout_policy(
            profile,
            adapter.timeout_seconds(profile),
            routing=routing,
            has_fallback=has_fallback,
        )
        timeout = timeout_policy.httpx_timeout()
        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        annotations: List[Dict[str, Any]] = []
        server_tool_calls: List[Dict[str, Any]] = []
        response_title = ""
        refusal = ""
        tc_acc: Dict[int, Dict[str, Any]] = {}
        finish_reason = "stop"
        advisor_filter = _AdvisorStreamFilter()
        usage = LLMUsage(
            model=profile.model,
            profile=profile.name,
            provider=profile.provider_id or profile.provider,
            slot=profile.slot or "chat",
        )

        async with self._client_ctx(timeout) as client:
            async with client.stream("POST", url, headers=headers, json=body, timeout=timeout) as resp:
                if resp.status_code >= 400:
                    raw_err = (await resp.aread()).decode("utf-8", errors="replace")
                    raise LLMError(
                        f"UPSTREAM_HTTP_{resp.status_code}",
                        _upstream_error_message(self._config, resp.status_code, raw_err),
                    )
                async for line in iter_sse_lines_with_timeouts(
                    resp,
                    ttft_timeout=timeout_policy.ttft_timeout,
                    idle_timeout=timeout_policy.idle_timeout,
                ):
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk.get("error"), dict):
                        err_msg = str(chunk["error"].get("message") or chunk["error"])
                        raise LLMError(
                            "UPSTREAM_STREAM_ERROR",
                            self._config.redact_secrets(err_msg[:300]),
                        )
                    if isinstance(chunk.get("usage"), dict):
                        usage = _parse_usage(
                            chunk["usage"], profile.model, profile.name, profile=profile
                        )
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])
                    event = choice.get("server_tool_event") or chunk.get("server_tool_event")
                    if isinstance(event, dict) and on_server_tool_event is not None:
                        try:
                            await on_server_tool_event(event)
                        except Exception:
                            logger.debug("server tool event callback failed", exc_info=True)
                    delta = choice.get("delta") or {}
                    message = choice.get("message") or {}
                    reasoning_tok = delta.get("reasoning_content") or message.get("reasoning_content")
                    if reasoning_tok:
                        rtok = str(reasoning_tok)
                        reasoning_parts.append(rtok)
                        if on_reasoning_delta is not None:
                            await on_reasoning_delta(rtok)
                    merged_annotations = delta.get("annotations") or message.get("annotations")
                    if isinstance(merged_annotations, list):
                        annotations = list(merged_annotations)
                    merged_server_calls = delta.get("server_tool_calls") or message.get("server_tool_calls")
                    if isinstance(merged_server_calls, list):
                        server_tool_calls = list(merged_server_calls)
                    merged_title = delta.get("title") or message.get("title")
                    if merged_title:
                        response_title = str(merged_title)
                    merged_refusal = delta.get("refusal") or message.get("refusal")
                    if merged_refusal:
                        refusal = str(merged_refusal)
                    text_tok = delta.get("content")
                    if text_tok:
                        vis_tok, adv_reason = advisor_filter.feed(str(text_tok))
                        if adv_reason:
                            reasoning_parts.append(adv_reason)
                            if on_reasoning_delta is not None:
                                await on_reasoning_delta(adv_reason)
                        if vis_tok:
                            content_parts.append(vis_tok)
                            if on_text_delta is not None:
                                await on_text_delta(vis_tok)
                    for tc_delta in delta.get("tool_calls") or []:
                        idx = int(tc_delta.get("index", 0))
                        entry = tc_acc.setdefault(
                            idx, {"id": "", "name": "", "arguments": []}
                        )
                        if tc_delta.get("id"):
                            entry["id"] = str(tc_delta["id"])
                        fn = tc_delta.get("function") or {}
                        if fn.get("name"):
                            entry["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            entry["arguments"].append(str(fn["arguments"]))

        vis_tail, adv_tail = advisor_filter.finish()
        if adv_tail:
            reasoning_parts.append(adv_tail)
            if on_reasoning_delta is not None:
                await on_reasoning_delta(adv_tail)
        if vis_tail:
            content_parts.append(vis_tail)
            if on_text_delta is not None:
                await on_text_delta(vis_tail)

        tool_calls = [
            ToolCallRequest(
                id=entry["id"] or f"call_{idx}",
                name=entry["name"],
                arguments_json="".join(entry["arguments"]),
            )
            for idx, entry in sorted(tc_acc.items(), key=lambda kv: kv[0])
            if entry["name"]
        ]
        full_content = "".join(content_parts)
        if not tool_calls:
            cleaned_content, dsml_calls = parse_dsml_tool_calls(full_content)
            if dsml_calls:
                tool_calls = dsml_calls
                full_content = cleaned_content
        if refusal and not full_content.strip() and not tool_calls:
            refusal_note = f"（内容安全策略拒绝了这次请求：{refusal}）"
            full_content = refusal_note
            content_parts.append(refusal_note)
            if on_text_delta is not None:
                await on_text_delta(refusal_note)
        if not full_content.strip() and not tool_calls:
            finish_notes = {
                "insufficient_system_resource": "（DeepSeek 当前资源紧张，这次没有完成生成，请稍后重试。）",
                "aborted": "（本次生成被中止，请重试。）",
                "content_filter": "（内容安全策略拦截了这次回答。）",
                "length": "（回答达到长度上限，未能完整生成。）",
            }
            fallback = finish_notes.get(finish_reason, "")
            if fallback:
                full_content = fallback
                content_parts.append(fallback)
                if on_text_delta is not None:
                    await on_text_delta(fallback)
        return LLMCompletionResult(
            content=full_content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            reasoning_content="".join(reasoning_parts),
            annotations=annotations,
            server_tool_calls=server_tool_calls,
            title=response_title,
            refusal=refusal,
        )


async def probe_provider_connectivity(
    config: AppConfig,
    *,
    provider_id: str,
    base_url: str = "",
    api_key: str = "",
    protocol: str = "openai_compatible",
    model: str = "",
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Dict[str, Any]:
    """Send a lightweight connectivity check (`GET /models` or minimal completion) to a provider."""
    saved_prov = config.providers.get(provider_id)
    target_url = (base_url or (saved_prov.base_url if saved_prov else "") or "").strip().rstrip("/")
    target_proto = (protocol or (saved_prov.protocol if saved_prov else "openai_compatible")).strip()
    local = is_local_provider(provider_id, target_url, target_proto)

    resolved_key = (api_key or "").strip()
    if (not resolved_key or "****" in resolved_key or "***REDACTED***" in resolved_key) and saved_prov:
        resolved_key = saved_prov.api_key
    if not resolved_key and local:
        resolved_key = "ollama"

    if not target_url or not (target_url.startswith("http://") or target_url.startswith("https://")):
        return {
            "ok": False,
            "provider_id": provider_id,
            "latency_ms": 0,
            "models": [],
            "message": "请先填写有效的以 http:// 或 https:// 开头的 Base URL",
            "error": "INVALID_URL",
        }

    if not resolved_key and not local:
        return {
            "ok": False,
            "provider_id": provider_id,
            "latency_ms": 0,
            "models": [],
            "message": "尚未配置该服务商的 API Key",
            "error": "MISSING_API_KEY",
        }

    headers: Dict[str, str] = {}
    if resolved_key:
        headers["Authorization"] = f"Bearer {resolved_key}"
    if target_proto == "anthropic":
        headers = {"x-api-key": resolved_key, "anthropic-version": "2023-06-01"}

    client_kwargs: Dict[str, Any] = {"timeout": httpx.Timeout(8.0, connect=5.0)}
    if transport is not None:
        client_kwargs["transport"] = transport

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            models_url = f"{target_url}/v1/models" if target_proto == "anthropic" else f"{target_url}/models"
            resp = await client.get(models_url, headers=headers)
            if resp.status_code in (404, 405) and model and target_proto == "openai_compatible":
                resp = await client.post(
                    f"{target_url}/chat/completions",
                    headers={**headers, "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": "ping"}],
                        "max_tokens": 1,
                    },
                )
            latency_ms = max(1, int((time.perf_counter() - started) * 1000))
            if resp.status_code >= 400:
                safe_err = config.redact_secrets(resp.text[:240])
                if resolved_key and len(resolved_key) >= 4:
                    safe_err = safe_err.replace(resolved_key, "***REDACTED***")
                return {
                    "ok": False,
                    "provider_id": provider_id,
                    "latency_ms": latency_ms,
                    "models": [],
                    "message": f"连通失败 (HTTP {resp.status_code}): {safe_err}",
                    "error": f"HTTP_{resp.status_code}",
                }
            models_found: List[str] = []
            try:
                data = resp.json()
                raw_data = data.get("data") if isinstance(data, dict) else None
                if isinstance(raw_data, list):
                    for item in raw_data[:30]:
                        if isinstance(item, dict) and item.get("id"):
                            models_found.append(str(item["id"]))
            except Exception:
                pass
            return {
                "ok": True,
                "provider_id": provider_id,
                "latency_ms": latency_ms,
                "models": models_found,
                "message": f"连通成功 · {latency_ms}ms"
                + (f"（发现 {len(models_found)} 个可用模型）" if models_found else ""),
                "error": "",
            }
    except Exception as exc:
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))
        safe_err = config.redact_secrets(f"{type(exc).__name__}: {exc}")
        if resolved_key and len(resolved_key) >= 4:
            safe_err = safe_err.replace(resolved_key, "***REDACTED***")
        return {
            "ok": False,
            "provider_id": provider_id,
            "latency_ms": latency_ms,
            "models": [],
            "message": f"连接异常: {safe_err}",
            "error": type(exc).__name__,
        }
