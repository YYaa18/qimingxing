from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
METADATA = ROOT / ".stitch" / "metadata.json"
DESIGN_MD = ROOT / ".stitch" / "DESIGN.md"
DESIGNS_DIR = ROOT / ".stitch" / "designs"
CORE_TOKENS = ("#FFFDF9", "#2F4F7F")


def _metadata() -> dict:
    return json.loads(METADATA.read_text(encoding="utf-8"))


def test_all_32_design_exports_are_tracked_and_numbered() -> None:
    files = sorted(DESIGNS_DIR.glob("*.html"))
    assert len(files) == 32
    assert [path.name[:2] for path in files] == [f"{index:02d}" for index in range(1, 33)]


def test_metadata_has_a_local_html_for_every_screen() -> None:
    metadata = _metadata()
    screens = metadata["screens"]
    assert len(screens) == 32
    assert metadata["localDesigns"]["format"] == "DESIGN_V2_HTML"
    assert metadata["localDesigns"]["count"] == 32
    assert metadata["localDesigns"]["selfContained"] is False

    local_paths = []
    for screen in screens:
        expected = f".stitch/designs/{screen['slug']}.html"
        assert screen["localHtml"] == expected
        path = ROOT / expected
        assert path.is_file(), f"Missing design export: {expected}"
        assert path.stat().st_size > 0
        local_paths.append(expected)
    assert len(set(local_paths)) == 32


def test_design_md_inventory_matches_metadata_and_local_files() -> None:
    metadata = _metadata()
    markdown = DESIGN_MD.read_text(encoding="utf-8")
    assert "| # | Category | Screen Title | Dimensions | Stitch Screen ID | 本地 HTML |" in markdown
    assert len(re.findall(r"^\| \d{2} \|", markdown, re.MULTILINE)) == 32

    for screen in metadata["screens"]:
        assert f"`{screen['id']}`" in markdown
        assert f"`{screen['localHtml']}`" in markdown


def test_each_design_export_keeps_the_embedded_tailwind_config_and_core_tokens() -> None:
    for screen in _metadata()["screens"]:
        text = (ROOT / screen["localHtml"]).read_text(encoding="utf-8")
        assert "<title>" in text
        assert 'id="tailwind-config"' in text
        upper = text.upper()
        for token in CORE_TOKENS:
            assert token in upper, f"{screen['localHtml']} is missing {token}"
