from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_default_wiki(tmp_path, monkeypatch):
    """Never let unit tests write to the user's real Wiki or plugin directories."""
    monkeypatch.setenv("QIMINGXING_WIKI_ROOT", str(tmp_path / "wiki"))
    monkeypatch.setenv("QIMINGXING_PLUGINS_ROOT", str(tmp_path / "plugins"))
