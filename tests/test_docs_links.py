from __future__ import annotations

from pathlib import Path

from scripts import check_docs_links


def test_repository_docs_links_are_valid() -> None:
    assert check_docs_links.check_all(check_docs_links.ROOT) == []


def test_docs_link_checker_handles_links_images_references_and_code(tmp_path: Path) -> None:
    (tmp_path / "target.md").write_text("# Target\n\n## Section\n", encoding="utf-8")
    (tmp_path / "image.png").write_bytes(b"png")
    (tmp_path / "doc.md").write_text(
        "# Doc\n\n"
        "[ok](target.md)\n"
        "![image](image.png)\n"
        "[ref][target]\n"
        "[external](https://example.com)\n"
        "```md\n[broken](missing.md)\n```\n"
        "[target]: target.md#section\n",
        encoding="utf-8",
    )
    assert check_docs_links.check_file(tmp_path / "doc.md", tmp_path) == []


def test_docs_link_checker_reports_missing_target_and_anchor(tmp_path: Path) -> None:
    (tmp_path / "target.md").write_text("# Target\n", encoding="utf-8")
    (tmp_path / "doc.md").write_text(
        "# Doc\n\n[missing](missing.md)\n[anchor](target.md#missing)\n",
        encoding="utf-8",
    )
    errors = check_docs_links.check_file(tmp_path / "doc.md", tmp_path)
    assert any("missing link target" in error for error in errors)
    assert any("missing anchor" in error for error in errors)
