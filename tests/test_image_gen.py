from __future__ import annotations

import asyncio
import base64
import json
from io import BytesIO

import httpx
from PIL import Image

from brain.config import (
    AppConfig,
    ImageGenToolConfig,
    ModelRoutingConfig,
    ProviderConfig,
    SlotRouteConfig,
)
from brain.tools.base import ToolExecutionContext
from brain.tools.image_gen import ImageGenerationTool, resolve_image_gen_target


def _png_b64(size=(128, 128), color=(30, 120, 210)) -> str:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_generate_image_missing_provider_returns_guidance(tmp_path):
    cfg = AppConfig()
    cfg.providers = {}
    tool = ImageGenerationTool(ImageGenToolConfig(cache_dir=str(tmp_path)))
    ctx = ToolExecutionContext(turn_id="t", session_id="s", config=cfg)
    res = asyncio.run(tool.execute({"prompt": "a quiet cafe"}, ctx))
    assert res.ok is False
    assert "设置" in res.output and "图像生成" in res.output


def test_generate_image_gemini_native(tmp_path):
    b64 = _png_b64((160, 90))

    async def handler(request: httpx.Request) -> httpx.Response:
        assert "generativelanguage.googleapis.com" in str(request.url)
        assert "gemini-2.5-flash-image:generateContent" in str(request.url)
        assert request.url.params.get("key") == "gm-secret"
        payload = json.loads(request.content)
        assert payload["generationConfig"]["responseModalities"] == ["IMAGE", "TEXT"]
        assert payload["generationConfig"]["imageConfig"]["aspectRatio"] == "16:9"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"inlineData": {"mimeType": "image/png", "data": b64}},
                            ]
                        }
                    }
                ]
            },
        )

    cfg = AppConfig()
    cfg.providers = {
        "gemini": ProviderConfig(
            name="gemini",
            label="Google Gemini",
            protocol="openai_compatible",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            api_key="gm-secret",
            models=["gemini-2.5-flash-image"],
        )
    }
    tool = ImageGenerationTool(
        ImageGenToolConfig(cache_dir=str(tmp_path)),
        transport=httpx.MockTransport(handler),
    )
    res = asyncio.run(tool.execute({"prompt": "minimalist glass house", "aspect_ratio": "16:9"}, ToolExecutionContext(turn_id="t", session_id="s", config=cfg)))
    assert res.ok is True
    assert res.summary == "已生成图片"
    items = res.metadata["media_items"]
    assert len(items) == 1
    assert items[0]["kind"] == "image"
    assert items[0]["width"] == 160
    assert items[0]["height"] == 90
    assert items[0]["provider"] == "gemini"


def test_generate_image_openai_compatible_b64(tmp_path):
    b64 = _png_b64((128, 128))

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.siliconflow.cn/v1/images/generations"
        assert request.headers["authorization"] == "Bearer sf-secret"
        payload = json.loads(request.content)
        assert payload["model"] == "black-forest-labs/FLUX.1-schnell"
        assert payload["size"] == "1024x1024"
        return httpx.Response(200, json={"data": [{"b64_json": b64}]})

    cfg = AppConfig()
    cfg.providers = {
        "siliconflow": ProviderConfig(
            name="siliconflow",
            label="硅基流动",
            protocol="openai_compatible",
            base_url="https://api.siliconflow.cn/v1",
            api_key="sf-secret",
            models=["black-forest-labs/FLUX.1-schnell"],
        )
    }
    cfg.model_routing = ModelRoutingConfig(
        image_gen=SlotRouteConfig(provider="siliconflow", model="black-forest-labs/FLUX.1-schnell")
    )
    target = resolve_image_gen_target(cfg)
    assert target is not None and target.protocol == "openai_compatible"

    tool = ImageGenerationTool(
        ImageGenToolConfig(cache_dir=str(tmp_path)),
        transport=httpx.MockTransport(handler),
    )
    res = asyncio.run(tool.execute({"prompt": "autumn forest"}, ToolExecutionContext(turn_id="t", session_id="s", config=cfg)))
    assert res.ok is True
    assert res.metadata["media_items"][0]["provider"] == "siliconflow"
