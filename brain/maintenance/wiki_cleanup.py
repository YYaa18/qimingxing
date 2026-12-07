from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.config import load_config
from brain.memory import create_memory_backend
from brain.wiki.store import WikiStore, split_frontmatter

_TEST_FINGERPRINTS = (
    "pytest-of-",
    "/pytest-",
    "审批后台测试",
    "WorkerSyncMeeting",
    "qa_main_sheet",
    "qa_rel_projects",
    "qa_sheet_attach",
    "真实应用验收-2026-12-03",
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _matches(text: str) -> List[str]:
    return [fingerprint for fingerprint in _TEST_FINGERPRINTS if fingerprint in text]


def _journal_without_test_bullets(body: str) -> tuple[str, int]:
    kept: List[str] = []
    removed = 0
    for line in body.splitlines():
        if _matches(line):
            removed += 1
            continue
        kept.append(line)
    cleaned = "\n".join(kept).strip() + "\n"
    return cleaned, removed


def build_cleanup_plan(root: Path) -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []
    for path in sorted(root.rglob("*.md")):
        if not path.is_file() or path.is_symlink() or ".trash" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig", errors="replace")
        meta, body = split_frontmatter(text)
        matched = _matches(text)
        if not matched:
            continue
        if rel.startswith("Journal/"):
            cleaned, removed = _journal_without_test_bullets(body)
            action = "remove_bullets" if removed and cleaned.strip() else "trash_file"
        else:
            cleaned = ""
            removed = 0
            action = "trash_file"
        entries.append(
            {
                "path": rel,
                "sha256": _sha256_bytes(raw),
                "matched_rules": matched,
                "suggested_action": action,
                "removed_blocks": removed,
                "private": bool(meta.get("private", False)),
                "cleaned_sha256": _sha256_bytes(cleaned.encode("utf-8")) if cleaned else "",
            }
        )
    manifest = {
        "version": 1,
        "created_at": time.time(),
        "wiki_root": str(root.resolve()),
        "entries": entries,
    }
    encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    manifest["manifest_sha256"] = _sha256_bytes(encoded)
    return manifest


def _verify_manifest(manifest: Dict[str, Any], confirm: str) -> None:
    expected = str(manifest.get("manifest_sha256") or "")
    if not expected or confirm != expected:
        raise ValueError("Manifest hash confirmation does not match")
    for entry in manifest.get("entries") or []:
        path = Path(str(entry["path"]))
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"Unsafe manifest path: {path}")


def apply_cleanup_plan(root: Path, manifest: Dict[str, Any], confirm: str) -> Dict[str, Any]:
    _verify_manifest(manifest, confirm)
    entries: List[Dict[str, Any]] = manifest.get("entries") or []
    for entry in entries:
        path = root / str(entry["path"])
        if not path.is_file():
            raise FileNotFoundError(path)
        if _sha256_bytes(path.read_bytes()) != entry["sha256"]:
            raise ValueError(f"Wiki file changed after planning: {entry['path']}")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_root = root.parent / f"wiki-backup-{stamp}"
    shutil.copytree(root, backup_root)
    trash_root = root / ".trash" / stamp
    trash_root.mkdir(parents=True, exist_ok=True)
    cleaned_files: List[str] = []
    for entry in entries:
        path = root / str(entry["path"])
        action = str(entry.get("suggested_action") or "trash_file")
        if action == "remove_bullets":
            text = path.read_text(encoding="utf-8-sig")
            meta, body = split_frontmatter(text)
            cleaned, removed = _journal_without_test_bullets(body)
            from brain.wiki.store import render_frontmatter

            path.write_text(render_frontmatter(meta, cleaned), encoding="utf-8")
            cleaned_files.append(str(entry["path"]))
        else:
            target = trash_root / str(entry["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
    return {
        "backup_path": str(backup_root),
        "trash_path": str(trash_root),
        "cleaned_files": cleaned_files,
        "trashed_files": [str(e["path"]) for e in entries if e.get("suggested_action") == "trash_file"],
    }


async def _reindex(config_path: Path) -> None:
    cfg = load_config(config_path)
    backend = create_memory_backend(cfg.memory)
    await backend.initialize()
    try:
        store = WikiStore(cfg.wiki, backend)
        await store.reindex()
    finally:
        await backend.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Preview and apply explicit Wiki test-data cleanup")
    parser.add_argument("--config", required=True, help="Qimingxing config YAML")
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--output", required=True, help="Manifest JSON output path")
    apply = sub.add_parser("apply")
    apply.add_argument("--manifest", required=True)
    apply.add_argument("--confirm", required=True, help="manifest_sha256 from plan output")
    args = parser.parse_args(argv)

    cfg = load_config(Path(args.config))
    root = Path(cfg.wiki.root_dir).expanduser()
    if args.command == "plan":
        manifest = build_cleanup_plan(root)
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    result = apply_cleanup_plan(root, manifest, args.confirm)
    asyncio.run(_reindex(Path(args.config)))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
