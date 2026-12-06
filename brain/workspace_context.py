from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, List, Optional, Sequence

from brain.context_builder import truncate_to_tokens
from brain.sheet.store import SheetStore
from brain.wiki.store import WikiStore
from protocol.models import WorkspaceContextRef

logger = logging.getLogger("qimingxing.workspace_context")

_MAX_REFS = 8
_MAX_PAGE_CHARS = 1200
_MAX_CELL_CHARS = 160
_MAX_SHEET_ROWS = 5
_MAX_RECIPE_CHARS = 1000

_SHEET_KINDS = {"live_sheet", "sheet"}
_DOC_KINDS = {"live_doc", "doc"}
_WIKI_KINDS = {"topic", "journal", "source"}


class WorkspaceContextAssembler:
    """Renders bounded, redacted L3 summaries for QuickEntry `context_refs`."""

    def __init__(self, config: Any, memory_backend: Any = None) -> None:
        self.config = config
        self.memory_backend = memory_backend
        self.redact = getattr(config, "redact_secrets", lambda text: text)
        self.max_tokens = max(
            200,
            int(getattr(config.context_budget, "l3_context_refs_tokens", 2000) or 2000),
        )

    def normalize_refs(
        self, refs: Optional[Sequence[Any]]
    ) -> List[WorkspaceContextRef]:
        """Return a bounded, deterministic copy safe to freeze in a checkpoint."""
        normalized: List[WorkspaceContextRef] = []
        for ref in refs or []:
            if isinstance(ref, WorkspaceContextRef):
                normalized.append(ref.model_copy(deep=True))
            elif isinstance(ref, dict):
                normalized.append(WorkspaceContextRef.model_validate(ref))
            else:
                raise ValueError("context_refs 必须是 WorkspaceContextRef 对象")
        return self._normalize(normalized)

    async def build(self, refs: Optional[Sequence[WorkspaceContextRef]]) -> str:
        normalized = self._normalize(refs)
        if not normalized:
            return ""

        blocks: List[str] = []
        for index, ref in enumerate(normalized):
            try:
                rendered = await self._render(ref)
            except Exception as exc:  # fail closed: a bad ref must not break the turn
                logger.info("context_ref read failed kind=%s ref=%s: %s", ref.kind, ref.ref, exc)
                rendered = (
                    f"【工作区上下文 {index + 1} · {ref.kind}】\n"
                    f"- 路径: {ref.ref}\n"
                    f"- 读取失败: {self.redact(str(exc))[:240]}"
                )
            if rendered:
                blocks.append(rendered)

        if not blocks:
            return ""
        return truncate_to_tokens("\n\n".join(blocks), self.max_tokens)

    def _normalize(
        self, refs: Optional[Sequence[WorkspaceContextRef]]
    ) -> List[WorkspaceContextRef]:
        seen: set[tuple[str, str]] = set()
        items: List[WorkspaceContextRef] = []
        for ref in refs or []:
            kind = str(ref.kind or "").strip().lower()
            path = str(ref.ref or "").strip()
            if not kind or not path:
                continue
            key = (kind, path)
            if key in seen:
                continue
            seen.add(key)
            items.append(
                WorkspaceContextRef(
                    kind=kind,
                    ref=path,
                    revision=ref.revision,
                    view_id=ref.view_id,
                    mode=ref.mode or "explicit",
                )
            )
        items.sort(key=lambda item: (item.kind, item.ref))
        return items[:_MAX_REFS]

    async def _render(self, ref: WorkspaceContextRef) -> str:
        kind = ref.kind
        label = self._mode_label(ref.mode)
        if kind in _SHEET_KINDS:
            return self._render_sheet(ref, label)
        if kind in _DOC_KINDS or kind in _WIKI_KINDS:
            return await self._render_wiki(ref, label)
        if kind == "recipe":
            return self._render_recipe(ref, label)
        return (
            f"【工作区上下文 · {kind}】\n"
            f"- 引用: {ref.ref}\n"
            f"- 该上下文类型暂未接入（支持 live_sheet / live_doc / topic / journal / source / recipe）。"
        )

    def _render_sheet(self, ref: WorkspaceContextRef, label: str) -> str:
        root = Path(str(self.config.wiki.root_dir)).expanduser() / "sheets"
        table = SheetStore(root).read_table(ref.ref)
        columns = [
            f"{column.get('name') or column.get('column_id')}"
            f"({column.get('type') or 'text'})"
            for column in table.columns[:_MAX_SHEET_ROWS * 6]
            if isinstance(column, dict)
        ]
        sample_rows = []
        for row in table.rows[:_MAX_SHEET_ROWS]:
            sample_rows.append(
                {
                    str(key): self._clip(value)
                    for key, value in row.items()
                }
            )
        lines = [
            f"【工作区上下文 · 智能表】({label})",
            f"- 路径: {table.path}",
            f"- 标题: {self.redact(table.title)}",
            f"- 修订号: {table.revision}",
        ]
        if ref.revision and ref.revision != table.revision:
            lines.append(
                f"- 注意: 引用修订号 {ref.revision} 与当前 {table.revision} 不一致，以当前磁盘内容为准。"
            )
        lines.append(f"- 行数: {table.row_count}")
        if columns:
            lines.append(f"- 列 ({len(table.columns)}): " + "、".join(columns))
        if sample_rows:
            lines.append("- 样例行（最多 5 行）:")
            lines.append(
                "```json\n"
                + self.redact(json.dumps(sample_rows, ensure_ascii=False, indent=2))
                + "\n```"
            )
        return "\n".join(lines)

    async def _render_wiki(self, ref: WorkspaceContextRef, label: str) -> str:
        store = WikiStore(
            self.config.wiki,
            self.memory_backend,
            redact=self.redact,
        )
        page = await store.read_page(ref.ref)
        if page.get("private") and (ref.mode or "explicit") == "auto":
            return (
                f"【工作区上下文 · {ref.kind}】({label})\n"
                f"- 路径: {page.get('path')}\n"
                f"- 该文档已标记私密，自动召回时跳过；请用户显式引用。"
            )
        body = str(page.get("markdown") or "")
        if len(body) > _MAX_PAGE_CHARS:
            body = body[:_MAX_PAGE_CHARS] + "…"
        lines = [
            f"【工作区上下文 · {ref.kind}】({label})",
            f"- 路径: {page.get('path')}",
            f"- 标题: {self.redact(str(page.get('title') or ''))}",
            f"- 修订号: {page.get('revision') or ''}",
        ]
        tags = [str(tag) for tag in (page.get("tags") or []) if str(tag).strip()]
        if tags:
            lines.append("- 标签: " + "、".join(tags[:8]))
        if body:
            lines.append("- 正文摘录:")
            lines.append("```markdown\n" + self.redact(body) + "\n```")
        return "\n".join(lines)

    def _render_recipe(self, ref: WorkspaceContextRef, label: str) -> str:
        root = (Path(str(self.config.wiki.root_dir)).expanduser() / "sheets" / "_recipes").resolve()
        parts = [part for part in str(ref.ref).split("/") if part]
        if not parts or any(part in (".", "..") for part in parts):
            raise ValueError("非法配方路径")
        target = (root / Path(*parts) / "recipe.json").resolve()
        if target != root and root not in target.parents:
            raise ValueError("配方路径越界")
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("recipe.json 必须是对象")
        payload = json.dumps(raw, ensure_ascii=False, indent=2)
        if len(payload) > _MAX_RECIPE_CHARS:
            payload = payload[:_MAX_RECIPE_CHARS] + "…"
        return (
            f"【工作区上下文 · 配方】({label})\n"
            f"- 路径: {ref.ref}\n"
            f"- 元数据:\n```json\n{self.redact(payload)}\n```"
        )

    def _clip(self, value: Any) -> Any:
        if isinstance(value, str):
            text = self.redact(value)
            return text if len(text) <= _MAX_CELL_CHARS else text[:_MAX_CELL_CHARS] + "…"
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        try:
            text = self.redact(json.dumps(value, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            text = self.redact(str(value))
        return text if len(text) <= _MAX_CELL_CHARS else text[:_MAX_CELL_CHARS] + "…"

    @staticmethod
    def _mode_label(mode: str) -> str:
        return {
            "auto": "自动召回",
            "pinned": "固定引用",
            "explicit": "用户引用",
        }.get(str(mode or "explicit"), "用户引用")
