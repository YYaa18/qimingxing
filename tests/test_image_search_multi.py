from __future__ import annotations

import asyncio
import json

import httpx

from brain.config import ImageSearchToolConfig
from brain.tools.image_search import (
    CompositeImageSearchProvider,
    OpenverseImageProvider,
    TavilyImageSearchProvider,
    WikimediaCommonsImageProvider,
)


def test_wikimedia_commons_provider_parses_hits():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert "commons.wikimedia.org/w/api.php" in str(request.url)
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "index": 1,
                            "title": "File:Hulunbuir_Grassland.jpg",
                            "imageinfo": [
                                {
                                    "mime": "image/jpeg",
                                    "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a1/Hulunbuir.jpg/1200px-Hulunbuir.jpg",
                                    "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/Hulunbuir.jpg",
                                    "descriptionurl": "https://commons.wikimedia.org/wiki/File:Hulunbuir_Grassland.jpg",
                                    "extmetadata": {
                                        "ObjectName": {"value": "Hulunbuir Grassland"},
                                        "LicenseShortName": {"value": "CC BY-SA 4.0"},
                                        "Artist": {"value": '<a href="https://example.com">Zhang San</a>'},
                                    },
                                }
                            ],
                        },
                        "2": {
                            "index": 2,
                            "title": "File:Vector_Logo.svg",
                            "imageinfo": [
                                {
                                    "mime": "image/svg+xml",
                                    "url": "https://upload.wikimedia.org/wikipedia/commons/b/b2/Logo.svg",
                                }
                            ],
                        },
                    }
                }
            },
        )

    provider = WikimediaCommonsImageProvider(
        ImageSearchToolConfig(provider="wikimedia"),
        transport=httpx.MockTransport(handler),
    )
    hits = asyncio.run(provider.search("Hulunbuir", max_results=4, safe_search=True))
    assert len(hits) == 1
    assert hits[0].provider == "wikimedia"
    assert hits[0].title == "Hulunbuir Grassland"
    assert hits[0].license == "CC BY-SA 4.0"
    assert hits[0].attribution == "Zhang San"
    assert "1200px-Hulunbuir.jpg" in hits[0].image_url


def test_openverse_provider_parses_hits():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert "api.openverse.org/v1/images/" in str(request.url)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Mountain Lake",
                        "url": "https://images.example.org/lake.jpg",
                        "thumbnail": "https://images.example.org/lake_thumb.jpg",
                        "foreign_landing_url": "https://openverse.org/image/123",
                        "source": "flickr",
                        "license": "by",
                        "creator": "Li Si",
                    }
                ]
            },
        )

    provider = OpenverseImageProvider(
        ImageSearchToolConfig(provider="openverse"),
        transport=httpx.MockTransport(handler),
    )
    hits = asyncio.run(provider.search("mountain lake", max_results=3, safe_search=True))
    assert len(hits) == 1
    assert hits[0].provider == "openverse"
    assert hits[0].license == "BY"
    assert hits[0].attribution == "Li Si"
    assert hits[0].image_url == "https://images.example.org/lake.jpg"


def test_composite_auto_keyless_and_fallback():
    async def wm_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "index": 1,
                            "title": "File:Cat.jpg",
                            "imageinfo": [
                                {
                                    "mime": "image/jpeg",
                                    "thumburl": "https://upload.wikimedia.org/cat.jpg",
                                    "descriptionurl": "https://commons.wikimedia.org/wiki/File:Cat.jpg",
                                }
                            ],
                        }
                    }
                }
            },
        )

    async def ov_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Cat 2",
                        "url": "https://images.example.org/cat2.png",
                        "foreign_landing_url": "https://openverse.org/image/2",
                    }
                ]
            },
        )

    async def failing_tavily(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=json.dumps({"error": "invalid key"}))

    cfg_no_key = ImageSearchToolConfig(provider="auto", api_key="")
    comp_no_key = CompositeImageSearchProvider(
        cfg_no_key,
        tavily=TavilyImageSearchProvider(cfg_no_key, transport=httpx.MockTransport(failing_tavily)),
        wikimedia=WikimediaCommonsImageProvider(cfg_no_key, transport=httpx.MockTransport(wm_handler)),
        openverse=OpenverseImageProvider(cfg_no_key, transport=httpx.MockTransport(ov_handler)),
    )
    hits_no_key = asyncio.run(comp_no_key.search("cat", max_results=4, safe_search=True))
    assert [h.provider for h in hits_no_key] == ["wikimedia", "openverse"]

    cfg_bad_key = ImageSearchToolConfig(provider="auto", api_key="tvly-bad")
    comp_fallback = CompositeImageSearchProvider(
        cfg_bad_key,
        tavily=TavilyImageSearchProvider(cfg_bad_key, transport=httpx.MockTransport(failing_tavily)),
        wikimedia=WikimediaCommonsImageProvider(cfg_bad_key, transport=httpx.MockTransport(wm_handler)),
        openverse=OpenverseImageProvider(cfg_bad_key, transport=httpx.MockTransport(ov_handler)),
    )
    hits_fallback = asyncio.run(comp_fallback.search("cat", max_results=2, safe_search=True))
    assert [h.provider for h in hits_fallback] == ["wikimedia", "openverse"]
