from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel

_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")


@dataclass(frozen=True)
class ObservationRef:
    obs_id: str
    tool_name: str
    file_path: Path
    total_chars: int
    total_lines: int
    summary: str = ""


class ObservationStore:
    """Lossless per-task externalization store for oversized tool outputs.

    Writes full outputs to isolated UTF-8 files under the task's observation
    directory and hands the LLM a compact head/tail stub plus `obs_id` handle.
    Zero sqlite3 usage — pure filesystem storage.
    """

    def __init__(
        self,
        *,
        root_dir: Path,
        threshold_chars: int = 2800,
        head_chars: int = 450,
        tail_chars: int = 250,
    ) -> None:
        self.root_dir = Path(root_dir).expanduser().resolve()
        self.threshold_chars = max(200, int(threshold_chars))
        self.head_chars = max(100, int(head_chars))
        self.tail_chars = max(80, int(tail_chars))
        self._lock = threading.RLock()
        self._seq = 0
        self._refs: Dict[str, ObservationRef] = {}
        self._content_hashes: Dict[str, str] = {}
        self.root_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root_dir, 0o700)
        self._scan_existing()

    def _scan_existing(self) -> None:
        """Recover the durable sequence so resumed workers never overwrite evidence."""
        try:
            entries = list(self.root_dir.iterdir())
        except OSError:
            return
        for path in entries:
            match = re.match(r"^obs_(\d+)_", path.name)
            if match and path.is_file() and not path.is_symlink():
                self._seq = max(self._seq, int(match.group(1)))

    @property
    def next_seq(self) -> int:
        with self._lock:
            return self._seq + 1

    def restore_seq(self, value: int) -> None:
        """Advance the durable sequence from a checkpoint without reusing IDs."""
        with self._lock:
            self._seq = max(self._seq, int(value or 0))
            self._scan_existing()

    @staticmethod
    def _content_digest(output: str) -> str:
        normalized = re.sub(r"\s+", " ", str(output or "").strip())
        return hashlib.sha256(normalized.encode("utf-8", errors="ignore")).hexdigest()

    def find_duplicate(self, tool_name: str, output: str) -> Optional[ObservationRef]:
        """Return an existing ObservationRef when a large tool output repeats prior content."""
        if tool_name == ReadObservationTool.name:
            return None
        text = str(output or "")
        if len(text) < 1200:
            return None
        digest = self._content_digest(text)
        with self._lock:
            obs_id = self._content_hashes.get(digest)
            if not obs_id:
                return None
            return self._refs.get(obs_id)

    @staticmethod
    def format_duplicate_ref(ref: ObservationRef, tool_name: str) -> str:
        """Compact zero-redundancy pointer replacing duplicated large tool outputs."""
        return (
            f"[去重引用: {ref.obs_id} | 工具: {tool_name} | "
            f"内容与先前已归档的 {ref.obs_id} 完全一致（共 {ref.total_chars} 字符 / {ref.total_lines} 行），"
            f"已省略重复正文以保护上下文与前缀缓存；请直接复用已有证据或用 "
            f"observation_read(obs_id=\"{ref.obs_id}\", query=\"关键词\") 精确回查]"
        )

    def should_externalize(self, tool_name: str, output: str) -> bool:
        if tool_name == ReadObservationTool.name:
            return False
        # Preserve low explicit test thresholds (< 2800) verbatim.
        if self.threshold_chars < 2800:
            return len(output or "") > self.threshold_chars
        if tool_name in ("web_search", "web_fetch"):
            # Modern large-context models can read medium web pages (up to 14K chars)
            # inline in one turn; archive them via reference tag so later compaction
            # can fold them losslessly without blind truncation.
            return len(output or "") > max(self.threshold_chars, 14000)
        if tool_name in ("shell_exec", "clipboard_read", "workbook_read_range", "workbook_inspect_layout") or str(tool_name).startswith(("mcp_", "macos_")):
            return len(output or "") > max(self.threshold_chars, 10000)
        return len(output or "") > self.threshold_chars

    def should_archive_inline_reference(self, tool_name: str, output: str) -> bool:
        """Archive medium inline outputs losslessly so Stage-0 compaction can fold by reference."""
        if tool_name == ReadObservationTool.name:
            return False
        return len(output or "") >= self.threshold_chars and not self.should_externalize(
            tool_name, output
        )

    def format_inline_with_ref(self, ref: ObservationRef, output: str) -> str:
        """Keep full output inline for the current turn while attaching a lossless obs_id handle."""
        header = (
            f"[引用归档: {ref.obs_id} | 工具: {ref.tool_name} | "
            f"共 {ref.total_chars} 字符 / {ref.total_lines} 行 | "
            f"后续上下文压缩时将折叠为引用卡，可随时用 observation_read(obs_id=\"{ref.obs_id}\") 精确回查]"
        )
        return f"{header}\n{output}"

    def store(
        self,
        tool_name: str,
        output: str,
        *,
        summary: str = "",
    ) -> ObservationRef:
        text = str(output or "")
        safe_tool = _SAFE_NAME_RE.sub("_", str(tool_name or "tool")).strip("_")[:40] or "tool"
        with self._lock:
            while True:
                self._seq += 1
                obs_id = f"obs_{self._seq:03d}"
                file_path = self.root_dir / f"{obs_id}_{safe_tool}.txt"
                if not file_path.exists():
                    break
            fd, temporary_name = tempfile.mkstemp(prefix=f".{obs_id}-", dir=self.root_dir)
            temporary = Path(temporary_name)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
                    stream.write(text)
                    stream.flush()
                    os.fsync(fd)
                os.close(fd)
                os.replace(temporary, file_path)
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                temporary.unlink(missing_ok=True)
                raise
            total_lines = text.count("\n") + (1 if text else 0)
            ref = ObservationRef(
                obs_id=obs_id,
                tool_name=str(tool_name or ""),
                file_path=file_path,
                total_chars=len(text),
                total_lines=total_lines,
                summary=str(summary or ""),
            )
            self._refs[obs_id] = ref
            if len(text) >= 1200:
                self._content_hashes.setdefault(self._content_digest(text), obs_id)
            return ref

    @staticmethod
    def _extract_structural_outline(text: str, *, max_items: int = 8) -> List[str]:
        """Extract compact URL, Markdown headings, and table headers with line numbers."""
        outline: List[str] = []
        lines = text.splitlines()
        for idx, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            if stripped.startswith("URL: http"):
                outline.append(f"L{idx}: {stripped[:120]}")
            elif re.match(r"^#{1,3}\s+\S", stripped):
                outline.append(f"L{idx}: {stripped[:90]}")
            elif (
                stripped.startswith("|")
                and stripped.endswith("|")
                and idx < len(lines)
                and "---" in lines[idx]
            ):
                outline.append(f"L{idx} [表格]: {stripped[:100]}")
            if len(outline) >= max_items:
                break
        return outline

    def format_stub(self, ref: ObservationRef, output: str) -> str:
        text = str(output or "")
        head = text[: self.head_chars].rstrip()
        tail = text[-self.tail_chars :].lstrip() if len(text) > self.head_chars + self.tail_chars else ""
        parts = [
            f"[大输出已无损归档 | obs_id: {ref.obs_id} | 工具: {ref.tool_name} | "
            f"共 {ref.total_chars} 字符 / {ref.total_lines} 行]",
        ]
        outline = self._extract_structural_outline(text)
        if outline and len(text) > 1500:
            parts.append("结构索引（按行号定位）：\n" + "\n".join(f"- {item}" for item in outline))
        parts.append(head)
        if tail:
            parts.append("…[中间内容已无损归档至本地，未截断丢失]…")
            parts.append(tail)
        parts.append(
            f'如需查看指定行区间或检索关键词，请调用 observation_read(obs_id="{ref.obs_id}", '
            f'query="关键词") 或 observation_read(obs_id="{ref.obs_id}", start_line=1, max_lines=80)。'
        )
        return "\n".join(parts)

    def get_ref(self, obs_id: str) -> ObservationRef:
        key = str(obs_id or "").strip()
        with self._lock:
            ref = self._refs.get(key)
        if ref is None:
            ref = self._load_ref_from_disk(key)
            if ref is not None:
                with self._lock:
                    self._refs[key] = ref
        if ref is None:
            raise KeyError(f"Unknown observation id: {obs_id!r}")
        return ref

    def _load_ref_from_disk(self, obs_id: str) -> Optional[ObservationRef]:
        match = re.fullmatch(r"obs_(\d+)", obs_id)
        if not match:
            return None
        try:
            candidates = sorted(self.root_dir.glob(f"{obs_id}_*.txt"))
        except OSError:
            return None
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            tool_name = path.name[len(obs_id) + 1 : -4]
            return ObservationRef(
                obs_id=obs_id,
                tool_name=tool_name,
                file_path=path,
                total_chars=len(text),
                total_lines=text.count("\n") + (1 if text else 0),
            )
        return None

    def list_refs(self) -> List[ObservationRef]:
        with self._lock:
            return list(self._refs.values())

    def read(
        self,
        obs_id: str,
        *,
        query: str = "",
        start_line: int = 1,
        max_lines: int = 80,
        context_lines: int = 2,
    ) -> str:
        ref = self.get_ref(obs_id)
        text = ref.file_path.read_text(encoding="utf-8")
        lines = text.splitlines()
        total = len(lines)
        cap = max(1, min(200, int(max_lines or 80)))
        clean_query = str(query or "").strip()

        if clean_query:
            low_q = clean_query.lower()
            matched_indices: List[int] = []
            for idx, line in enumerate(lines):
                if low_q in line.lower():
                    matched_indices.append(idx)
            if not matched_indices:
                return f"[{ref.obs_id}] 未在全部 {total} 行中找到关键词 `{clean_query}`。"

            ctx_radius = max(0, min(5, int(context_lines)))
            selected_set: set[int] = set()
            for m_idx in matched_indices:
                for pos in range(max(0, m_idx - ctx_radius), min(total, m_idx + ctx_radius + 1)):
                    selected_set.add(pos)
                    if len(selected_set) >= cap:
                        break
                if len(selected_set) >= cap:
                    break
            ordered = sorted(selected_set)
            out_lines = [
                f"[{ref.obs_id}] 关键词 `{clean_query}` 命中 {len(matched_indices)} 行"
                f"（展示 {len(ordered)} 行 / 共 {total} 行）："
            ]
            prev = -2
            for idx in ordered:
                if prev >= 0 and idx > prev + 1:
                    out_lines.append("...")
                out_lines.append(f"{idx + 1} | {lines[idx]}")
                prev = idx
            return "\n".join(out_lines)

        start = max(1, int(start_line or 1))
        if start > total and total > 0:
            return f"[{ref.obs_id}] 起始行 {start} 超出总行数 {total}。"
        end = min(total, start + cap - 1)
        out_lines = [f"[{ref.obs_id}] 第 {start}–{end} 行（共 {total} 行）："]
        for line_no in range(start, end + 1):
            out_lines.append(f"{line_no} | {lines[line_no - 1]}")
        return "\n".join(out_lines)


class ReadObservationTool(Tool):
    """Surgical reader/searcher over lossless externalized tool observations."""

    name = "observation_read"
    description = (
        "按 obs_id 读取被自动归档的超长工具输出（无损原文）。"
        "优先传 query 做关键词检索（返回命中行及上下文），或传 start_line/max_lines 分页读取。"
    )
    default_risk: RiskLevel = "safe"
    concurrency_safe = True
    parameters_schema = {
        "type": "object",
        "properties": {
            "obs_id": {
                "type": "string",
                "description": "归档句柄 ID，例如 obs_001",
            },
            "query": {
                "type": "string",
                "description": "可选关键词（不区分大小写），传入时返回匹配行及上下 2 行上下文",
            },
            "start_line": {
                "type": "integer",
                "minimum": 1,
                "description": "分页读取的 1-based 起始行号，默认 1",
            },
            "max_lines": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "description": "最多返回行数，默认 80",
            },
        },
        "required": ["obs_id"],
    }

    def __init__(self, store: ObservationStore) -> None:
        self._store = store

    def format_status_label(self, arguments: Dict[str, Any]) -> str:
        obs_id = str(arguments.get("obs_id") or "").strip()
        q = str(arguments.get("query") or "").strip()
        if q:
            return f"正在检索归档 {obs_id}：{q[:20]}…"
        return f"正在读取归档 {obs_id}…"

    async def execute(
        self,
        arguments: Dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolResult:
        obs_id = str(arguments.get("obs_id") or "").strip()
        if not obs_id:
            avail = ", ".join(r.obs_id for r in self._store.list_refs())
            return ToolResult(
                ok=False,
                output=f"obs_id 不能为空。当前可用归档：{avail or '无'}",
                summary="缺少 obs_id",
                status="error",
            )
        query = str(arguments.get("query") or "").strip()
        try:
            start_line = int(arguments.get("start_line") or 1)
        except (TypeError, ValueError):
            start_line = 1
        try:
            max_lines = int(arguments.get("max_lines") or 80)
        except (TypeError, ValueError):
            max_lines = 80
        try:
            content = self._store.read(
                obs_id,
                query=query,
                start_line=start_line,
                max_lines=max_lines,
            )
        except KeyError:
            avail = ", ".join(r.obs_id for r in self._store.list_refs())
            return ToolResult(
                ok=False,
                output=f"未找到归档 `{obs_id}`。当前可用归档：{avail or '无'}",
                summary="归档不存在",
                status="error",
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                output=f"读取归档 `{obs_id}` 失败: {exc}",
                summary="读取归档失败",
                status="error",
            )
        return ToolResult(
            ok=True,
            output=content,
            summary=f"已读取归档 {obs_id}",
            status="ok",
            metadata={"obs_id": obs_id, "query": query},
        )
