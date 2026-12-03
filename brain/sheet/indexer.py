from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Tuple

from brain.sheet.store import SheetTable

logger = logging.getLogger("qimingxing.sheet.indexer")

_WIKILINK_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")
_MAX_SEARCH_TEXT = 20_000
_MAX_CELL_TEXT = 200


class SheetIndexer:
    """Builds the disposable FTS/link index for a saved Smart Table."""

    @staticmethod
    def search_text(table: SheetTable) -> str:
        parts: List[str] = [table.title]
        for column in table.columns:
            if isinstance(column, dict):
                parts.append(str(column.get("name") or column.get("column_id") or ""))
        total = sum(len(part) for part in parts)
        for row in table.rows:
            if total > _MAX_SEARCH_TEXT:
                break
            for value in row.values():
                text = SheetIndexer._cell_text(value)
                if text:
                    parts.append(text)
                    total += len(text)
                    if total > _MAX_SEARCH_TEXT:
                        break
        joined = "\n".join(part for part in parts if part)
        return joined[:_MAX_SEARCH_TEXT]

    @staticmethod
    def links(table: SheetTable) -> List[Tuple[str, str, float]]:
        found: Dict[str, Tuple[str, str, float]] = {}
        for row in table.rows:
            for value in row.values():
                text = SheetIndexer._cell_text(value)
                for match in _WIKILINK_RE.findall(text):
                    target = match.split("|", 1)[0].strip()
                    if target and target not in found:
                        found[target] = (target, "sheet_wikilink", 1.0)
        return list(found.values())

    @staticmethod
    async def index_table(backend: Any, table: SheetTable) -> None:
        if backend is None:
            return
        try:
            if hasattr(backend, "upsert_sheet_index"):
                await backend.upsert_sheet_index(
                    table.path,
                    table.title,
                    SheetIndexer.search_text(table),
                )
            if hasattr(backend, "replace_sheet_links"):
                await backend.replace_sheet_links(
                    table.path,
                    SheetIndexer.links(table),
                )
        except Exception:
            logger.warning("Smart Table index update failed path=%s", table.path, exc_info=True)

    @staticmethod
    async def remove_table(backend: Any, path: str) -> None:
        if backend is None or not hasattr(backend, "delete_sheet_index"):
            return
        try:
            await backend.delete_sheet_index(path)
        except Exception:
            logger.warning("Smart Table index delete failed path=%s", path, exc_info=True)

    @staticmethod
    def _cell_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float, str)):
            return str(value)[:_MAX_CELL_TEXT]
        try:
            return json.dumps(value, ensure_ascii=False, default=str)[:_MAX_CELL_TEXT]
        except (TypeError, ValueError):
            return str(value)[:_MAX_CELL_TEXT]
