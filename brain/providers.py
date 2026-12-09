from __future__ import annotations

import datetime as _dt
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from brain.config import AppConfig, ProfileConfig, is_local_provider
from brain.gemini_native import GEMINI_API_ROOT, build_request as build_gemini_request, is_gemini_native_profile


def is_deepseek_profile(profile: ProfileConfig) -> bool:
    return (
        (profile.provider_id or "").strip().lower() == "deepseek"
        or "api.deepseek.com" in (profile.base_url or "").lower()
    )


def is_stepfun_profile(profile: ProfileConfig) -> bool:
    return (
        (profile.provider_id or "").strip().lower() == "stepfun"
        or "api.stepfun.com" in (profile.base_url or "").lower()
    )


def normalize_stepfun_effort(model: str, effort: str) -> str:
    normalized = (effort or "").strip().lower()
    if normalized in ("", "none", "auto"):
        return ""
    if normalized not in ("low", "medium", "high", "xhigh", "max"):
        return ""
    model_id = (model or "").strip().lower()
    if model_id == "step-5":
        return normalized
    if model_id == "step-3.5-flash-2603":
        return "high" if normalized in ("medium", "xhigh", "max") else normalized
    return "high" if normalized in ("xhigh", "max") else normalized


def stepfun_body_extras(
    config: AppConfig,
    profile: ProfileConfig,
    *,
    thinking_effort: Optional[str] = None,
) -> Dict[str, Any]:
    override = (thinking_effort or "").strip().lower()
    if override == "off":
        effort = normalize_stepfun_effort(profile.model, "low")
    elif override in ("low", "medium", "high"):
        effort = normalize_stepfun_effort(profile.model, override)
    else:
        slot_effort = (getattr(profile, "reasoning_effort", "") or "").strip().lower()
        effort = normalize_stepfun_effort(profile.model, slot_effort or config.stepfun.reasoning_effort)
    return {"reasoning_effort": effort} if effort else {}


def _with_latest_reminder(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not messages:
        return messages
    last_user = -1
    for idx, msg in enumerate(messages):
        if msg.get("role") == "user":
            last_user = idx
    if last_user < 0:
        return messages
    if last_user > 0 and messages[last_user - 1].get("role") == "latest_reminder":
        return messages
    now = _dt.datetime.now().astimezone()
    weekday = "一二三四五六日"[now.weekday()]
    reminder = f"{now:%Y-%m-%d},星期{weekday},本地,App,中文"
    prepared = [dict(m) for m in messages]
    prepared.insert(last_user, {"role": "latest_reminder", "content": reminder})
    return prepared


def deepseek_body_extras(
    config: AppConfig,
    profile: ProfileConfig,
    *,
    json_mode: bool = False,
    thinking_effort: Optional[str] = None,
) -> Dict[str, Any]:
    ds = config.deepseek
    extras: Dict[str, Any] = {}
    if json_mode:
        extras["thinking"] = {"type": "disabled"}
        extras["response_format"] = {"type": "json_object"}
        if ds.user_id:
            extras["user_id"] = ds.user_id
        return extras
    override = (thinking_effort or "").strip().lower()
    if override == "off":
        extras["thinking"] = {"type": "disabled"}
        if ds.safety_check:
            extras["safety_check"] = {"level": "high"}
        if ds.user_id:
            extras["user_id"] = ds.user_id
        return extras
    if override in ("low", "medium", "high"):
        extras["thinking"] = {"type": "enabled"}
        extras["reasoning_effort"] = override
        if ds.safety_check:
            extras["safety_check"] = {"level": "high"}
        if ds.user_id:
            extras["user_id"] = ds.user_id
        return extras
    thinking = (ds.thinking or "auto").strip().lower()
    slot_effort = (getattr(profile, "reasoning_effort", "") or "").strip().lower()
    effort = slot_effort or (ds.reasoning_effort or "").strip().lower()
    if slot_effort == "none":
        extras["thinking"] = {"type": "disabled"}
        if ds.user_id:
            extras["user_id"] = ds.user_id
        return extras
    if thinking == "disabled":
        extras["thinking"] = {"type": "disabled"}
    elif thinking == "enabled" or effort:
        extras["thinking"] = {"type": "enabled"}
    if effort and thinking != "disabled":
        extras["reasoning_effort"] = effort
    if ds.safety_check:
        extras["safety_check"] = {"level": "high"}
    if ds.user_id:
        extras["user_id"] = ds.user_id
    return extras


def deepseek_thinking_active(config: AppConfig, thinking_effort: Optional[str] = None) -> bool:
    override = (thinking_effort or "").strip().lower()
    if override == "off":
        return False
    if override in ("low", "medium", "high"):
        return True
    return (config.deepseek.thinking or "auto").strip().lower() != "disabled"


def normalize_cached_input_tokens(usage: Dict[str, Any], prompt_tokens: int) -> int:
    if not isinstance(usage, dict):
        return 0
    details = usage.get("prompt_tokens_details") or {}
    for raw in (
        usage.get("prompt_cache_hit_tokens"),
        details.get("cached_tokens") if isinstance(details, dict) else None,
        usage.get("cache_read_input_tokens"),
    ):
        try:
            value = int(raw or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return max(0, min(int(prompt_tokens or 0), value))
    return 0


@dataclass
class ProviderRequest:
    url: str
    headers: Dict[str, str]
    body: Dict[str, Any]
    style: str = "openai"


class ProviderAdapter:
    """Protocol-specific request builder and usage normalizer.

    Streaming/tool parsing stays in LLMRouter for now, but new providers can
    be added by subclassing this and registering it in resolve_provider_adapter.
    """

    style = "openai"

    def build_request(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        profile: ProfileConfig,
        config: AppConfig,
        *,
        json_mode: bool = False,
        thinking_effort: Optional[str] = None,
    ) -> ProviderRequest:
        raise NotImplementedError

    def cached_input_tokens(self, usage: Dict[str, Any], prompt_tokens: int) -> int:
        return normalize_cached_input_tokens(usage, prompt_tokens)

    def timeout_seconds(self, profile: ProfileConfig) -> float:
        return float(profile.timeout_seconds or 30.0)


class OpenAICompatibleAdapter(ProviderAdapter):
    style = "openai"

    def _api_key(self, profile: ProfileConfig) -> str:
        key = profile.api_key
        if not key and is_local_provider(profile.provider_id, profile.base_url, profile.provider):
            key = "ollama"
        return key

    def build_request(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        profile: ProfileConfig,
        config: AppConfig,
        *,
        json_mode: bool = False,
        thinking_effort: Optional[str] = None,
    ) -> ProviderRequest:
        key = self._api_key(profile)
        if not key:
            raise ValueError(f"模型配置 {profile.name} ({profile.model}) 未设置 API Key。")
        if not profile.base_url:
            raise ValueError(f"模型配置 {profile.name} 缺少 base_url。")
        body: Dict[str, Any] = {
            "model": profile.model,
            "messages": messages,
            "temperature": profile.temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        # Official OpenAI API supports `prompt_cache_key` for sticky shard routing
        # across multi-turn agent loops without affecting third-party proxies.
        if "api.openai.com" in (profile.base_url or "").lower() and messages:
            key_seed = "|".join(
                str(m.get("content", ""))[:240]
                for m in messages[:2]
                if isinstance(m, dict)
            )
            if key_seed:
                digest = hashlib.sha256(key_seed.encode("utf-8", errors="ignore")).hexdigest()[:24]
                body["prompt_cache_key"] = f"qmx-{digest}"
        return ProviderRequest(
            url=f"{profile.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            body=body,
            style="openai",
        )


class DeepSeekAdapter(OpenAICompatibleAdapter):
    def build_request(self, messages, tools, profile, config, *, json_mode=False, thinking_effort=None):
        request = super().build_request(
            messages, tools, profile, config, json_mode=json_mode, thinking_effort=thinking_effort
        )
        request_messages = (
            messages if json_mode else _with_latest_reminder(messages)
        )
        body = dict(request.body)
        body["messages"] = request_messages
        body.update(
            deepseek_body_extras(
                config,
                profile,
                json_mode=json_mode,
                thinking_effort=thinking_effort,
            )
        )
        if not deepseek_thinking_active(config, thinking_effort=thinking_effort):
            body["temperature"] = profile.temperature
        else:
            body.pop("temperature", None)
        return ProviderRequest(
            url=request.url, headers=request.headers, body=body, style="openai"
        )

    def timeout_seconds(self, profile: ProfileConfig) -> float:
        return max(float(profile.timeout_seconds or 0), 120.0)


class StepFunAdapter(OpenAICompatibleAdapter):
    def build_request(self, messages, tools, profile, config, *, json_mode=False, thinking_effort=None):
        request = super().build_request(
            messages, tools, profile, config, json_mode=json_mode, thinking_effort=thinking_effort
        )
        body = dict(request.body)
        body.update(stepfun_body_extras(config, profile, thinking_effort=thinking_effort))
        return ProviderRequest(
            url=request.url, headers=request.headers, body=body, style="openai"
        )

    def timeout_seconds(self, profile: ProfileConfig) -> float:
        return max(float(profile.timeout_seconds or 0), 120.0)


class GeminiNativeAdapter(ProviderAdapter):
    style = "gemini"

    def build_request(self, messages, tools, profile, config, *, json_mode=False, thinking_effort=None):
        if not profile.api_key:
            raise ValueError(f"模型配置 {profile.name} ({profile.model}) 未设置 API Key。")
        body = build_gemini_request(
            messages, tools, profile, config, json_mode=json_mode, thinking_effort=thinking_effort
        )
        return ProviderRequest(
            url=(
                f"{GEMINI_API_ROOT}/models/{profile.model}:streamGenerateContent"
                "?alt=sse"
            ),
            headers={
                "x-goog-api-key": profile.api_key,
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            body=body,
            style="gemini",
        )

    def cached_input_tokens(self, usage: Dict[str, Any], prompt_tokens: int) -> int:
        raw = (usage or {}).get("cachedContentTokenCount", 0) if isinstance(usage, dict) else 0
        try:
            value = int(raw or 0)
        except (TypeError, ValueError):
            value = 0
        return max(0, min(int(prompt_tokens or 0), value))

    def timeout_seconds(self, profile: ProfileConfig) -> float:
        return max(float(profile.timeout_seconds or 0), 120.0)


class AnthropicAdapter(ProviderAdapter):
    style = "anthropic"

    @staticmethod
    def _convert_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        converted: List[Dict[str, Any]] = []
        for item in tools or []:
            if not isinstance(item, dict):
                continue
            fn = item.get("function") if item.get("type") == "function" else item
            if not isinstance(fn, dict) or not fn.get("name"):
                continue
            converted.append(
                {
                    "name": str(fn["name"]),
                    "description": str(fn.get("description") or ""),
                    "input_schema": fn.get("parameters")
                    or fn.get("input_schema")
                    or {"type": "object", "properties": {}},
                }
            )
        if converted:
            converted[-1] = {**converted[-1], "cache_control": {"type": "ephemeral"}}
        return converted

    def build_request(
        self, messages, tools, profile, config, *, json_mode=False, thinking_effort=None
    ):
        if not profile.api_key:
            raise ValueError(f"模型配置 {profile.name} ({profile.model}) 未设置 API Key。")
        base_url = (profile.base_url or "https://api.anthropic.com").rstrip("/")
        system_parts: List[str] = []
        chat_messages: List[Dict[str, Any]] = []
        seen_non_system = False

        for msg in messages:
            role = msg.get("role")
            if role == "system":
                text = str(msg.get("content", "")).strip()
                if not text:
                    continue
                if not seen_non_system:
                    system_parts.append(text)
                else:
                    # Mid-loop system nudges / steer messages MUST stay at the
                    # tail as a user <system-reminder> block instead of being
                    # hoisted into Token-0 `system`, which would invalidate 100%
                    # of the Anthropic prefix KV-cache.
                    reminder_block = {
                        "type": "text",
                        "text": f"<system-reminder>\n{text}\n</system-reminder>",
                    }
                    if chat_messages and chat_messages[-1].get("role") == "user":
                        prev_content = chat_messages[-1].get("content")
                        if isinstance(prev_content, list):
                            prev_content.append(reminder_block)
                        else:
                            chat_messages[-1]["content"] = [
                                {"type": "text", "text": str(prev_content or "")},
                                reminder_block,
                            ]
                    else:
                        chat_messages.append({"role": "user", "content": [reminder_block]})
                continue
            seen_non_system = True

            if role == "tool":
                tool_result_block = {
                    "type": "tool_result",
                    "tool_use_id": str(msg.get("tool_call_id") or ""),
                    "content": str(msg.get("content", "")),
                }
                if (
                    chat_messages
                    and chat_messages[-1].get("role") == "user"
                    and isinstance(chat_messages[-1].get("content"), list)
                    and chat_messages[-1]["content"]
                    and chat_messages[-1]["content"][0].get("type") == "tool_result"
                ):
                    chat_messages[-1]["content"].append(tool_result_block)
                else:
                    chat_messages.append({"role": "user", "content": [tool_result_block]})
                continue

            if role == "assistant" and msg.get("tool_calls"):
                blocks: List[Dict[str, Any]] = []
                text = str(msg.get("content") or "").strip()
                if text:
                    blocks.append({"type": "text", "text": text})
                for tc in msg.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_input = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except (TypeError, ValueError):
                        parsed_input = {}
                    if not isinstance(parsed_input, dict):
                        parsed_input = {}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": str(tc.get("id") or ""),
                            "name": str(fn.get("name") or ""),
                            "input": parsed_input,
                        }
                    )
                chat_messages.append({"role": "assistant", "content": blocks})
                continue

            raw_content = msg.get("content", "")
            if isinstance(raw_content, list):
                blocks = []
                for part in raw_content:
                    if part.get("type") == "text":
                        blocks.append({"type": "text", "text": str(part.get("text", ""))})
                    elif part.get("type") == "image_url":
                        url_val = str((part.get("image_url") or {}).get("url", ""))
                        if url_val.startswith("data:") and ";base64," in url_val:
                            header_part, b64_data = url_val.split(";base64,", 1)
                            media_type = header_part[5:] or "image/jpeg"
                            blocks.append(
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": media_type,
                                        "data": b64_data,
                                    },
                                }
                            )
                chat_messages.append({"role": role or "user", "content": blocks})
            else:
                chat_messages.append({"role": role or "user", "content": str(raw_content)})

        anthropic_tools = self._convert_tools(tools)
        joined_system = "\n\n".join(system_parts)
        use_cache_blocks = bool(anthropic_tools) or len(joined_system) >= 1024
        if use_cache_blocks and len(system_parts) >= 2:
            # Two-tier system cache breakpoints:
            # 1) Block 0: globally static L0 system prompt (reused across all tasks)
            # 2) Block 1: task/session-specific system blocks (reused across all turns of this task)
            system_payload: Any = [
                {
                    "type": "text",
                    "text": system_parts[0],
                    "cache_control": {"type": "ephemeral"},
                },
                {
                    "type": "text",
                    "text": "\n\n".join(system_parts[1:]),
                    "cache_control": {"type": "ephemeral"},
                },
            ]
        elif use_cache_blocks and joined_system:
            system_payload = [
                {
                    "type": "text",
                    "text": joined_system,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        else:
            system_payload = joined_system

        # Mark the penultimate message as a prompt-cache breakpoint on multi-turn loops.
        if use_cache_blocks and len(chat_messages) >= 3:
            target = chat_messages[-2]
            content = target.get("content")
            if isinstance(content, list) and content:
                content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}
            elif isinstance(content, str) and content:
                target["content"] = [
                    {
                        "type": "text",
                        "text": content,
                        "cache_control": {"type": "ephemeral"},
                    }
                ]

        req_max = int(
            getattr(profile, "request_max_tokens", 0)
            or getattr(getattr(config, "context_budget", None), "request_max_tokens", 0)
            or 4096
        )
        body: Dict[str, Any] = {
            "model": profile.model,
            "max_tokens": max(1024, req_max),
            "system": system_payload,
            "messages": chat_messages,
            "temperature": profile.temperature,
            "stream": True,
        }
        if anthropic_tools:
            body["tools"] = anthropic_tools
        return ProviderRequest(
            url=f"{base_url}/v1/messages",
            headers={
                "x-api-key": profile.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            body=body,
            style="anthropic",
        )

    def timeout_seconds(self, profile: ProfileConfig) -> float:
        return max(float(profile.timeout_seconds or 0), 120.0)


def resolve_provider_adapter(profile: ProfileConfig) -> ProviderAdapter:
    if is_gemini_native_profile(profile):
        return GeminiNativeAdapter()
    if (profile.provider or "").strip().lower() == "anthropic":
        return AnthropicAdapter()
    if is_deepseek_profile(profile):
        return DeepSeekAdapter()
    if is_stepfun_profile(profile):
        return StepFunAdapter()
    return OpenAICompatibleAdapter()
