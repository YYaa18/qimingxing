from __future__ import annotations

from pathlib import Path

BUNDLE_DIR = (
    Path(__file__).resolve().parent.parent
    / "shell_macos"
    / "Sources"
    / "QimingxingUI"
    / "Resources"
    / "LiveSheetTable"
)
BUNDLE = BUNDLE_DIR / "index.html"
# v2.4 Smart Sheet + Workbook single-file bundle. Keep a raw-byte ceiling so
# generated assets cannot silently balloon; 336 KiB leaves modest headroom.
MAX_RAW_BYTES = 336 * 1024


def test_sheet_web_bundle_is_committed_and_under_raw_budget() -> None:
    assert BUNDLE.is_file(), "Run `npm run build` in sheet_web before committing."
    assert BUNDLE.stat().st_size <= MAX_RAW_BYTES


def test_sheet_web_bundle_is_a_single_self_contained_html() -> None:
    files = sorted(path.name for path in BUNDLE_DIR.iterdir() if path.is_file())
    assert files == ["index.html"]

    html = BUNDLE.read_text(encoding="utf-8")
    assert html.lstrip().startswith("<!doctype html>")
    assert "Qimingxing AI Smart Table" in html
    assert "QMXSheet" in html
    assert "sheet.ready" in html
    assert "sheet.load" in html
    assert "sheet.context_changed" in html
    assert "sheet.ask_ai" in html

    # The bundle must not depend on network assets; it is loaded via loadFileURL.
    assert "<script src=" not in html
    assert '<link rel="stylesheet"' not in html
