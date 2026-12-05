#!/usr/bin/env python3
"""Validate repository-local Markdown links, images, references, and anchors."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
EXCLUDED_DIRS = {".git", ".venv", "node_modules", "dist", ".build", ".pytest_cache"}
INLINE_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
REFERENCE_RE = re.compile(r"!?\[[^\]]*\]\[([^\]]+)\]")
DEFINITION_RE = re.compile(r"^\s{0,3}\[([^\]]+)\]:\s*(\S+)", re.MULTILINE)
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def markdown_files(root: Path = ROOT) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*.md"):
        if any(part in EXCLUDED_DIRS for part in path.relative_to(root).parts):
            continue
        files.append(path)
    return sorted(files)


def strip_code_blocks(text: str) -> str:
    lines: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        marker = FENCE_RE.match(line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token == fence:
                fence = None
            lines.append("")
            continue
        if fence is None:
            lines.append(line)
        else:
            lines.append("")
    return "\n".join(lines)


def heading_slugs(text: str) -> set[str]:
    slugs: set[str] = set()
    for line in strip_code_blocks(text).splitlines():
        match = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if not match:
            continue
        heading = re.sub(r"[`*_~]", "", match.group(1))
        heading = re.sub(r"<[^>]+>", "", heading).strip().lower()
        slug = "".join(
            char for char in heading
            if char.isalnum() or char in {"-", "_", " "}
        ).replace(" ", "-")
        slugs.add(slug)
    return slugs


def is_external(target: str) -> bool:
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target)) or target.startswith("//")


def resolve_target(source: Path, target: str) -> Path:
    path = unquote(target.split("#", 1)[0])
    return (source.parent / path).resolve()


def check_file(path: Path, root: Path = ROOT) -> list[str]:
    text = path.read_text(encoding="utf-8")
    cleaned = strip_code_blocks(text)
    definitions = {key: value for key, value in DEFINITION_RE.findall(cleaned)}
    targets: list[tuple[str, int]] = []
    for match in INLINE_LINK_RE.finditer(cleaned):
        targets.append((match.group(1), cleaned.count("\n", 0, match.start()) + 1))
    for match in REFERENCE_RE.finditer(cleaned):
        key = match.group(1).strip().lower()
        if key in definitions:
            targets.append((definitions[key], cleaned.count("\n", 0, match.start()) + 1))
    errors: list[str] = []
    for target, line_no in targets:
        if not target or target.startswith("#") or is_external(target):
            continue
        resolved = resolve_target(path, target)
        try:
            resolved.relative_to(root.resolve())
        except ValueError:
            errors.append(f"{path.relative_to(root)}:{line_no}: link escapes repository: {target}")
            continue
        if not resolved.exists():
            errors.append(f"{path.relative_to(root)}:{line_no}: missing link target: {target}")
            continue
        anchor = target.split("#", 1)[1] if "#" in target else ""
        if anchor and resolved.is_file() and resolved.suffix.lower() == ".md":
            if unquote(anchor) not in heading_slugs(resolved.read_text(encoding="utf-8")):
                errors.append(f"{path.relative_to(root)}:{line_no}: missing anchor: {target}")
    return errors


def check_all(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for path in markdown_files(root):
        errors.extend(check_file(path, root))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    errors = check_all(args.root.resolve())
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if errors:
        print(f"Docs link check failed with {len(errors)} error(s).", file=sys.stderr)
        return 1
    print(f"Docs link check passed ({len(markdown_files(args.root.resolve()))} Markdown files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
