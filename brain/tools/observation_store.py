from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from brain.context_builder import estimate_tokens
from brain.tools.base import Tool, ToolExecutionContext, ToolResult
from protocol.models import RiskLevel

_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_DEFAULT_INLINE_ARCHIVE_CHARS = 2800
_MAX_CACHED_REFS = 1024
_MAX_CACHED_CONTENT_HASHES = 1024


def _fallback_redact(text: str) -> str:
    """Conservative fallback for standalone stores without an AppConfig."""
    sanitized = re.sub(r"Bearer\s+[A-Za-z0-9._\-]{8,}", "Bearer ***REDACTED***", text)
    sanitized = re.sub(r"\bsk-[A-Za-z0-9_\-]{8,}\b", "***REDACTED***", sanitized)
    sanitized = re.sub(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "***REDACTED***", sanitized)
    sanitized = re.sub(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b",
        "***REDACTED***",
        sanitized,
    )
    sanitized = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "***REDACTED***", sanitized)
    sanitized = re.sub(r"\bAIza[0-9A-Za-z_\-]{35}\b", "***REDACTED***", sanitized)
    return re.sub(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        "***REDACTED***",
        sanitized,
        flags=re.DOTALL,
    )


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
        threshold_chars: Optional[int] = None,
        threshold_tokens: int = 4000,
        head_chars: int = 450,
        tail_chars: int = 250,
        redactor: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.root_dir = Path(root_dir).expanduser().resolve()
        # Explicit character thresholds retain the historical per-tool policy.
        # Production callers omit it and share the token-based Phase 4 limit.
        self.threshold_chars = (
            max(200, int(threshold_chars)) if threshold_chars is not None else None
        )
        self.threshold_tokens = max(1, int(threshold_tokens))
        self.head_chars = max(100, int(head_chars))
        self.tail_chars = max(80, int(tail_chars))
        self._redactor = redactor or _fallback_redact
        self._lock = threading.RLock()
        self._seq = 0
        self._refs: OrderedDict[str, ObservationRef] = OrderedDict()
        self._content_hashes: OrderedDict[str, str] = OrderedDict()
        self._ref_cache_limit = _MAX_CACHED_REFS
        self._content_hash_cache_limit = _MAX_CACHED_CONTENT_HASHES
        self._initialized = False

    def _cache_ref(self, ref: ObservationRef) -> None:
        self._refs[ref.obs_id] = ref
        self._refs.move_to_end(ref.obs_id)
        while len(self._refs) > self._ref_cache_limit:
            self._refs.popitem(last=False)

    def _cache_content_hash(self, digest: str, obs_id: str) -> None:
        if digest not in self._content_hashes:
            self._content_hashes[digest] = obs_id
        self._content_hashes.move_to_end(digest)
        while len(self._content_hashes) > self._content_hash_cache_limit:
            self._content_hashes.popitem(last=False)

    def _ensure_initialized(self) -> None:
        """Create private storage only when the first observation is written."""
        with self._lock:
            if self._initialized:
                return
            self.root_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.root_dir, 0o700)
            self._scan_existing()
            self._initialized = True

    def _ensure_existing(self) -> None:
        """Recover existing state without creating directories for read-only turns."""
        if not self._initialized and self.root_dir.exists():
            self._ensure_initialized()

    @staticmethod
    def scoped_root(root_dir: Path, *parts: str) -> Path:
        """Build a traversal-safe private scope path for a session or task."""
        safe_parts = [
            _SAFE_NAME_RE.sub("_", str(part or "")).strip("_")[:80] or "scope"
            for part in parts
        ]
        return Path(root_dir).expanduser().resolve().joinpath(*safe_parts)

    def redact(self, text: str) -> str:
        """Apply the unified secret redactor before rendering or persistence."""
        return str(self._redactor(str(text or "")) or "")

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
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass

    @property
    def next_seq(self) -> int:
        self._ensure_existing()
        with self._lock:
            return self._seq + 1

    def restore_seq(self, value: int) -> None:
        """Advance the durable sequence from a checkpoint without reusing IDs."""
        with self._lock:
            self._seq = max(self._seq, int(value or 0))
            self._ensure_existing()

    @staticmethod
    def _content_digest(output: str) -> str:
        normalized = re.sub(r"\s+", " ", str(output or "").strip())
        return hashlib.sha256(normalized.encode("utf-8", errors="ignore")).hexdigest()

    def find_duplicate(self, tool_name: str, output: str) -> Optional[ObservationRef]:
        """Return an existing ObservationRef when a large tool output repeats prior content."""
        if tool_name == ReadObservationTool.name:
            return None
        self._ensure_existing()
        text = self.redact(output)
        if len(text) < 1200:
            return None
        digest = self._content_digest(text)
        with self._lock:
            obs_id = self._content_hashes.get(digest)
            if obs_id is not None:
                self._content_hashes.move_to_end(digest)
        if not obs_id:
            return None
        try:
            return self.get_ref(obs_id)
        except KeyError:
            with self._lock:
                self._content_hashes.pop(digest, None)
            return None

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
        text = self.redact(output)
        if self.threshold_chars is not None:
            # Preserve the historical explicit character thresholds, including
            # their web/shell minimums, for callers that opt into them.
            if self.threshold_chars < 2800:
                return len(text) > self.threshold_chars
            if tool_name in ("web_search", "web_fetch"):
                return len(text) > max(self.threshold_chars, 14000)
            if tool_name in (
                "shell_exec",
                "clipboard_read",
                "workbook_read_range",
                "workbook_inspect_layout",
            ) or str(tool_name).startswith(("mcp_", "macos_")):
                return len(text) > max(self.threshold_chars, 10000)
            return len(text) > self.threshold_chars
        return estimate_tokens(text) > self.threshold_tokens

    def should_archive_inline_reference(self, tool_name: str, output: str) -> bool:
        """Archive medium inline outputs losslessly so Stage-0 compaction can fold by reference."""
        if tool_name == ReadObservationTool.name:
            return False
        text = self.redact(output)
        threshold = self.threshold_chars or _DEFAULT_INLINE_ARCHIVE_CHARS
        return len(text) >= threshold and not self.should_externalize(tool_name, text)

    def format_inline_with_ref(self, ref: ObservationRef, output: str) -> str:
        """Keep full output inline for the current turn while attaching a lossless obs_id handle."""
        safe_output = self.redact(output)
        header = (
            f"[引用归档: {ref.obs_id} | 工具: {ref.tool_name} | "
            f"共 {ref.total_chars} 字符 / {ref.total_lines} 行 | "
            f"后续上下文压缩时将折叠为引用卡，可随时用 observation_read(obs_id=\"{ref.obs_id}\") 精确回查]"
        )
        return f"{header}\n{safe_output}"

    def store(
        self,
        tool_name: str,
        output: str,
        *,
        summary: str = "",
    ) -> ObservationRef:
        text = self.redact(output)
        safe_tool = (
            _SAFE_NAME_RE.sub("_", self.redact(str(tool_name or "tool")))
            .strip("_")[:40]
            or "tool"
        )
        self._ensure_initialized()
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
                summary=self.redact(summary),
            )
            self._cache_ref(ref)
            if len(text) >= 1200:
                self._cache_content_hash(self._content_digest(text), obs_id)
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
        text = self.redact(output)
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
                    self._cache_ref(ref)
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
        self._ensure_existing()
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

    def __init__(self, store: Optional[ObservationStore] = None) -> None:
        self._store = store

    def _store_for(self, ctx: ToolExecutionContext) -> ObservationStore:
        store = self._store or getattr(ctx, "observation_store", None)
        if store is None:
            raise RuntimeError("ObservationStore is not available for this execution context")
        return store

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
        try:
            store = self._store_for(ctx)
        except RuntimeError as exc:
            return ToolResult(ok=False, output=str(exc), summary="归档不可用", status="error")
        obs_id = str(arguments.get("obs_id") or "").strip()
        if not obs_id:
            avail = ", ".join(r.obs_id for r in store.list_refs())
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
            content = store.read(
                obs_id,
                query=query,
                start_line=start_line,
                max_lines=max_lines,
            )
        except KeyError:
            avail = ", ".join(r.obs_id for r in store.list_refs())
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
