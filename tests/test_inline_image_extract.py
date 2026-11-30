from __future__ import annotations

import asyncio
from io import BytesIO

import httpx
from PIL import Image

import brain.media_cache as media_cache_module
from brain.media_cache import MediaCache
from brain.rich.images import extract_inline_image_media


def _png_bytes(size=(96, 96)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (40, 90, 140)).save(buf, format="PNG")
    return buf.getvalue()


def test_extract_inline_image_media_caches_and_strips(tmp_path, monkeypatch):
    async def fake_public(_url: str) -> None:
        return None

    monkeypatch.setattr(media_cache_module, "_assert_public_url", fake_public)
    png = _png_bytes()

    async def handler(request: httpx.Request) -> httpx.Response:
        if "ok.png" in str(request.url):
            return httpx.Response(200, headers={"content-type": "image/png"}, content=png)
        return httpx.Response(404)

    cache = MediaCache(tmp_path, transport=httpx.MockTransport(handler))
    raw = "\n".join([
        "这是现场照片：",
        "![日落草原](https://cdn.example.com/ok.png)",
        "```markdown",
        "![代码里的示例](https://cdn.example.com/ignored.png)",
        "```",
        "![失效图片](https://cdn.example.com/missing.png)",
    ])
    cleaned, items = asyncio.run(extract_inline_image_media(raw, cache=cache))
    assert len(items) == 1
    assert items[0]["kind"] == "image"
    assert items[0]["title"] == "日落草原"
    assert "https://cdn.example.com/ok.png" not in cleaned
    # Code fence example stays untouched
    assert "https://cdn.example.com/ignored.png" in cleaned
    # Failed image tag stays as fallback text
    assert "https://cdn.example.com/missing.png" in cleaned
    asyncio.run(cache.aclose())
