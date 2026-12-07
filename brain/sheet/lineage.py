from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List

from brain.sheet.base_store import SheetStoreError
from brain.sheet.embed_service import is_workbook_path
from brain.sheet.store import SheetStore
from brain.sheet.workbook_store import WorkbookStore, rc_to_a1

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_EMBED_RE = re.compile(r"^[ \t]*:::sheet-embed\{([^}\n]*)\}:::[ \t]*$", re.MULTILINE)
_ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)\s*=\s*"([^"]*)"')
_METRIC_RE = re.compile(r"\[\[metric:([^\]\n]+)\]\]", re.IGNORECASE)
_WIKILINK_RE = re.compile(r"\[\[([^\]\n]+)\]\]")

_DOC_SUBDIRS = ("docs", "topics", "Journal", "sources")


def _strip_code_blocks(markdown: str) -> str:
    return _FENCED_CODE_RE.sub("", markdown or "")


def extract_doc_sheet_refs(markdown: str) -> Dict[str, List[Dict[str, Any]]]:
    """Parse `:::sheet-embed{...}:::` and `[[metric:...]]` references from LiveDoc markdown."""
    cleaned = _strip_code_blocks(markdown)
    embeds: List[Dict[str, Any]] = []
    metrics: List[Dict[str, Any]] = []

    for m in _EMBED_RE.finditer(cleaned):
        attrs = {k: v for k, v in _ATTR_RE.findall(m.group(1))}
        path = (attrs.get("path") or "").strip()
        if path:
            embeds.append(
                {
                    "path": path,
                    "view": attrs.get("view", ""),
                    "sheet": attrs.get("sheet", ""),
                    "range": attrs.get("range", ""),
                    "mode": attrs.get("mode", "table"),
                }
            )

    for m in _METRIC_RE.finditer(cleaned):
        expr = m.group(1).strip()
        if not expr:
            continue
        path, _, query = expr.partition("#")
        path = path.strip()
        if path:
            metrics.append({"path": path, "expr": expr, "query": query})

    return {"embedded_sheets": embeds, "embedded_metrics": metrics}


def _normalize_doc_target(raw: str) -> tuple[str, str]:
    text = str(raw or "").strip()
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2].strip()
    if "|" in text:
        target, label = text.split("|", 1)
        target, label = target.strip(), label.strip()
    else:
        target, label = text, text
    if target and not target.endswith(".md"):
        if "/" in target:
            target = f"{target}.md"
        else:
            target = f"topics/{target}.md"
    return target, label or target


def extract_sheet_doc_refs(sheets_root: Path, sheet_path: str) -> List[Dict[str, Any]]:
    """Extract outgoing LiveDoc references from a `.qtable.json` or `.qsheet.json`."""
    refs: List[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def _add(doc_path: str, title: str, location: str) -> None:
        clean = doc_path.strip()
        if not clean:
            return
        key = (clean, location)
        if key in seen:
            return
        seen.add(key)
        refs.append({"doc_path": clean, "title": title or clean, "location": location})

    try:
        if is_workbook_path(sheet_path):
            doc = WorkbookStore(sheets_root).read_workbook(sheet_path)
            for item in doc.linked_docs:
                if isinstance(item, str):
                    p, lbl = _normalize_doc_target(item)
                    _add(p, lbl, "workbook")
                elif isinstance(item, dict) and item.get("path"):
                    _add(str(item["path"]), str(item.get("title") or item["path"]), "workbook")
            for sheet in doc.sheets:
                sname = str(sheet.get("name") or sheet.get("sheet_id") or "")
                for k, cell in (sheet.get("cells") or {}).items():
                    if not isinstance(cell, dict):
                        continue
                    try:
                        r_s, c_s = k.split(":", 1)
                        a1 = f"{sname}!{rc_to_a1(int(r_s), int(c_s))}"
                    except ValueError:
                        a1 = sname
                    dref = cell.get("doc_ref")
                    if isinstance(dref, dict) and dref.get("path"):
                        _add(str(dref["path"]), str(dref.get("title") or dref["path"]), a1)
                    val_s = str(cell.get("v") or "")
                    for wm in _WIKILINK_RE.finditer(val_s):
                        if wm.group(1).lower().startswith("metric:"):
                            continue
                        p, lbl = _normalize_doc_target(wm.group(1))
                        _add(p, lbl, a1)
            return refs

        table = SheetStore(sheets_root).read_table(sheet_path)
        doc_cols = [
            col for col in table.columns
            if isinstance(col, dict) and str(col.get("type") or "") in {"wikilink", "doc"}
        ]
        for row in table.rows:
            rid = str(row.get("row_id") or "")
            for col in doc_cols:
                cid = str(col.get("column_id") or "")
                val = row.get(cid)
                if not val:
                    continue
                if isinstance(val, dict) and val.get("path"):
                    _add(str(val["path"]), str(val.get("title") or val["path"]), f"{rid}.{cid}")
                else:
                    p, lbl = _normalize_doc_target(str(val))
                    _add(p, lbl, f"{rid}.{cid}")
    except SheetStoreError:
        return refs
    return refs


def _iter_wiki_markdown_files(wiki_root: Path) -> List[tuple[str, Path]]:
    files: List[tuple[str, Path]] = []
    for sub in _DOC_SUBDIRS:
        base = wiki_root / sub
        if not base.is_dir():
            continue
        for fp in sorted(base.rglob("*.md")):
            if fp.is_file():
                rel = fp.relative_to(wiki_root).as_posix()
                files.append((rel, fp))
    return files


def _extract_doc_title(markdown: str, fallback: str) -> str:
    for line in (markdown or "").splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip() or fallback
    return fallback


def build_sheet_lineage(wiki_root: Path, sheet_path: str) -> Dict[str, Any]:
    """Build unified bidirectional lineage for a `.qtable.json` or `.qsheet.json`."""
    clean_sheet = str(sheet_path or "").strip()
    sheets_root = wiki_root / "sheets"
    linked_docs = extract_sheet_doc_refs(sheets_root, clean_sheet)
    referenced_by_docs: List[Dict[str, Any]] = []

    for rel, fp in _iter_wiki_markdown_files(wiki_root):
        try:
            content = fp.read_text(encoding="utf-8")
        except OSError:
            continue
        parsed = extract_doc_sheet_refs(content)
        matched_embeds = [e for e in parsed["embedded_sheets"] if e["path"] == clean_sheet]
        matched_metrics = [m for m in parsed["embedded_metrics"] if m["path"] == clean_sheet]
        if matched_embeds or matched_metrics:
            referenced_by_docs.append(
                {
                    "doc_path": rel,
                    "title": _extract_doc_title(content, fp.stem),
                    "embed_count": len(matched_embeds),
                    "metric_count": len(matched_metrics),
                    "embeds": matched_embeds,
                    "metrics": matched_metrics,
                }
            )

    return {
        "sheet_path": clean_sheet,
        "linked_docs": linked_docs,
        "referenced_by_docs": referenced_by_docs,
    }


def build_doc_lineage(wiki_root: Path, doc_path: str) -> Dict[str, Any]:
    """Build unified bidirectional sheet lineage for a LiveDoc."""
    clean_doc = str(doc_path or "").strip()
    doc_file = wiki_root / clean_doc
    embedded_sheets: List[Dict[str, Any]] = []
    embedded_metrics: List[Dict[str, Any]] = []
    if doc_file.is_file():
        try:
            parsed = extract_doc_sheet_refs(doc_file.read_text(encoding="utf-8"))
            embedded_sheets = parsed["embedded_sheets"]
            embedded_metrics = parsed["embedded_metrics"]
        except OSError:
            pass

    sheets_root = wiki_root / "sheets"
    referenced_by_sheets: List[Dict[str, Any]] = []
    if sheets_root.is_dir():
        for fp in sorted(sheets_root.iterdir()):
            if not fp.is_file():
                continue
            if not (fp.name.endswith(".qtable.json") or fp.name.endswith(".qsheet.json")):
                continue
            refs = extract_sheet_doc_refs(sheets_root, fp.name)
            hits = [r for r in refs if r["doc_path"] == clean_doc]
            if hits:
                referenced_by_sheets.append(
                    {
                        "sheet_path": fp.name,
                        "kind": "workbook" if fp.name.endswith(".qsheet.json") else "record",
                        "locations": [h["location"] for h in hits],
                    }
                )

    return {
        "doc_path": clean_doc,
        "embedded_sheets": embedded_sheets,
        "embedded_metrics": embedded_metrics,
        "referenced_by_sheets": referenced_by_sheets,
    }
