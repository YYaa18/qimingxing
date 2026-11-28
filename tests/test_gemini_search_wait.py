from __future__ import annotations

from brain.config import AppConfig, ProfileConfig
from brain.gemini_native import gemini_search_enabled


def _gemini_profile(
    *,
    model: str = "gemini-3-flash",
    base_url: str = "https://generativelanguage.googleapis.com",
) -> ProfileConfig:
    return ProfileConfig(
        name="gemini",
        label="Gemini",
        provider="openai_compatible",
        model=model,
        base_url=base_url,
    )


def test_search_status_is_enabled_for_native_gemini_search() -> None:
    config = AppConfig()
    config.gemini.google_search = True

    assert gemini_search_enabled(_gemini_profile(), config) is True


def test_search_status_is_disabled_when_search_is_off() -> None:
    config = AppConfig()
    config.gemini.google_search = False
    config.gemini.url_context = False

    assert gemini_search_enabled(_gemini_profile(), config) is False


def test_search_status_is_disabled_for_non_native_endpoint() -> None:
    config = AppConfig()
    config.gemini.google_search = True

    assert (
        gemini_search_enabled(
            _gemini_profile(base_url="https://gemini-proxy.example.com"),
            config,
        )
        is False
    )
