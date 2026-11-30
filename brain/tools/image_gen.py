from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

import httpx

from brain.config import AppConfig, ImageGenToolConfig, ProviderConfig, is_local_provider
from brain.gemini_native import GEMINI_API_ROOT
from brain.http_client import PooledHTTPClientMixin
from brain.media_cache import MediaCache, MediaDownloadError
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel

logger = logging.getLogger("qimingxing.tools.image_gen")

_ASPECT_TO_OPENAI_SIZE = {
    "1:1": "1024x1024",
    "16:9": "1792x1024",
    "9:16": "1024x1792",
    "4:3": "1024x768",
    "3:4": "768x1024",
}


@dataclass
class ImageGenTarget:
    protocol: str  # "gemini_native" | "openai_compatible"
    provider_id: str
    base_url: str
    api_key: str
    model: str


def _provider_has_access(prov: ProviderConfig) -> bool:
    if not prov.auth_required or is_local_provider(prov.name, prov.base_url, prov.protocol):
        return True
    return bool((prov.api_key or "").strip())


def _is_gemini_host(base_url: str) -> bool:
    return "generativelanguage.googleapis.com" in (base_url or "").lower()


def resolve_image_gen_target(config: AppConfig) -> Optional[ImageGenTarget]:
    """Resolve explicit `model_routing.image_gen` or auto-detect an available image generator."""
    route = getattr(config.model_routing, "image_gen", None)
    if route is not None and route.provider and route.model:
        prov = config.providers.get(route.provider)
        if prov is not None and _provider_has_access(prov):
            protocol = "gemini_native" if _is_gemini_host(prov.base_url) else "openai_compatible"
            return ImageGenTarget(
                protocol=protocol,
                provider_id=prov.name,
                base_url=prov.base_url.rstrip("/"),
                api_key=prov.api_key or ("ollama" if is_local_provider(prov.name, prov.base_url, prov.protocol) else ""),
                model=route.model,
            )

    # Auto-detect 1: official Gemini provider with API key
    for prov in config.providers.values():
        if _is_gemini_host(prov.base_url) and _provider_has_access(prov):
            image_models = [
                m for m in prov.models
                if any(tok in m.lower() for tok in ("image", "imagen"))
            ]
            model = image_models[0] if image_models else "gemini-2.5-flash-image"
            return ImageGenTarget(
                protocol="gemini_native",
                provider_id=prov.name,
                base_url=GEMINI_API_ROOT,
                api_key=prov.api_key,
                model=model,
            )

    # Auto-detect 2: OpenAI-compatible provider listing an explicit image-generation model
    for prov in config.providers.values():
        if not _provider_has_access(prov):
            continue
        for model in prov.models:
            lower = model.lower()
            if any(tok in lower for tok in ("image", "imagen", "flux", "kolors", "dall-e", "recraft")):
                return ImageGenTarget(
                    protocol="openai_compatible",
                    provider_id=prov.name,
                    base_url=prov.base_url.rstrip("/"),
                    api_key=prov.api_key or "local",
                    model=model,
                )

    return None


class ImageGenerationTool(PooledHTTPClientMixin, Tool):
    name = "generate_image"
    description = (
        "根据文本描述生成原创图片、插画、海报或概念示意图，并直接展示在回答下方媒体条。"
        "当用户要求“画一张/生成图片/做个配图/设计概念图”，或搜图难以表达抽象创意时调用。"
    )
    default_risk: RiskLevel = "safe"
    parameters_schema = {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "清晰的画面描述（建议英文或中英结合，包含主体、构图、光线与风格）",
            },
            "aspect_ratio": {
                "type": "string",
                "enum": ["1:1", "16:9", "4:3", "3:4", "9:16"],
                "description": "画幅比例，默认 1:1",
            },
            "style": {
                "type": "string",
                "description": "可选风格标签，例如 minimal、illustration、diagram、photo",
            },
        },
        "required": ["prompt"],
    }

    def __init__(
        self,
        config: ImageGenToolConfig,
        *,
        cache: Optional[MediaCache] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self._transport = transport
        self.cache = cache or MediaCache(
            config.cache_dir,
            max_bytes=config.max_bytes,
            timeout_seconds=min(20.0, config.timeout_seconds),
            transport=transport,
        )

    def update_config(self, config: ImageGenToolConfig) -> None:
        self.config = config
        self.cache = MediaCache(
            config.cache_dir,
            max_bytes=config.max_bytes,
            timeout_seconds=min(20.0, config.timeout_seconds),
            transport=self._transport,
        )

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        prompt = str(arguments.get("prompt") or "")[:24]
        return f"正在生成图片：{prompt}…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        prompt = str(arguments.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(ok=False, output="prompt 不能为空", summary="缺少画面描述", status="error")

        aspect_ratio = str(arguments.get("aspect_ratio") or "1:1").strip()
        if aspect_ratio not in _ASPECT_TO_OPENAI_SIZE:
            aspect_ratio = "1:1"
        style = str(arguments.get("style") or "").strip()
        full_prompt = f"{prompt}\nStyle: {style}" if style else prompt

        target = resolve_image_gen_target(ctx.config)
        if target is None:
            return ToolResult(
                ok=False,
                output=(
                    "当前未配置支持文生图的模型，请在「设置 → 模型与路由 → 图像生成」指定厂商与模型"
                    "（支持 Gemini 图像模型或 OpenAI 兼容 /images/generations 接口）。"
                ),
                summary="未配置文生图模型",
                status="error",
            )

        timeout = httpx.Timeout(self.config.timeout_seconds, connect=10.0)
        client = self._pooled_client(timeout)
        title = " ".join(prompt.split())[:64]

        try:
            if target.protocol == "gemini_native":
                raw_bytes = await self._call_gemini(client, target, full_prompt, aspect_ratio, timeout)
                media = await self.cache.save_bytes(raw_bytes, title=title, provider=target.provider_id)
            else:
                b64_bytes, image_url = await self._call_openai_compat(
                    client, target, full_prompt, aspect_ratio, timeout
                )
                if b64_bytes is not None:
                    media = await self.cache.save_bytes(b64_bytes, title=title, provider=target.provider_id)
                elif image_url:
                    media = await self.cache.download(
                        image_url,
                        title=title,
                        provider=target.provider_id,
                    )
                else:
                    raise RuntimeError("文生图接口未返回图像内容")
        except (MediaDownloadError, RuntimeError, httpx.HTTPError, ValueError) as exc:
            safe_err = ctx.config.redact_secrets(f"{type(exc).__name__}: {exc}")
            logger.warning("generate_image failed (%s/%s): %s", target.provider_id, target.model, safe_err)
            return ToolResult(
                ok=False,
                output=f"图片生成失败: {safe_err}",
                summary="图片生成失败",
                status="error",
            )

        item = media.as_media_item()
        return ToolResult(
            ok=True,
            output=f"已使用 {target.model} 生成图片（{media.width}×{media.height}），已放入回答下方媒体条。",
            summary="已生成图片",
            status="ok",
            metadata={
                "media_paths": [media.local_path],
                "media_items": [item],
                "model": target.model,
                "provider": target.provider_id,
            },
        )

    async def _call_gemini(
        self,
        client: httpx.AsyncClient,
        target: ImageGenTarget,
        prompt: str,
        aspect_ratio: str,
        timeout: httpx.Timeout,
    ) -> bytes:
        model_id = target.model.removeprefix("models/")
        endpoint = f"{GEMINI_API_ROOT}/models/{model_id}:generateContent"
        payload: Dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE", "TEXT"],
                "imageConfig": {"aspectRatio": aspect_ratio},
            },
        }
        resp = await client.post(
            endpoint,
            params={"key": target.api_key},
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        for cand in data.get("candidates") or []:
            parts = ((cand.get("content") or {}).get("parts") or []) if isinstance(cand, dict) else []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData") or part.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    return base64.b64decode(str(inline["data"]))
        raise RuntimeError("Gemini 未返回图像数据（请确认所选模型支持图像输出）")

    async def _call_openai_compat(
        self,
        client: httpx.AsyncClient,
        target: ImageGenTarget,
        prompt: str,
        aspect_ratio: str,
        timeout: httpx.Timeout,
    ) -> tuple[Optional[bytes], str]:
        endpoint = f"{target.base_url.rstrip('/')}/images/generations"
        payload = {
            "model": target.model,
            "prompt": prompt,
            "size": _ASPECT_TO_OPENAI_SIZE.get(aspect_ratio, "1024x1024"),
            "n": 1,
        }
        headers = {"Content-Type": "application/json"}
        if target.api_key:
            headers["Authorization"] = f"Bearer {target.api_key}"
        resp = await client.post(endpoint, headers=headers, json=payload, timeout=timeout)
        resp.raise_for_status()
        body = resp.json()
        entries = body.get("data") or []
        if not entries or not isinstance(entries[0], dict):
            raise RuntimeError("文生图接口返回为空")
        first = entries[0]
        if first.get("b64_json"):
            return base64.b64decode(str(first["b64_json"])), ""
        url = str(first.get("url") or "").strip()
        if url:
            return None, url
        raise RuntimeError("文生图接口未返回 b64_json 或 url")
