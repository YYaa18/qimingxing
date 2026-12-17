from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

from brain.tools.base import ToolResult

logger = logging.getLogger("qimingxing.tools.result_cache")

# Strict allowlist of deterministic-within-TTL read-only tools: (ttl_seconds, domain)
_CACHEABLE_TOOLS: Dict[str, Tuple[float, str]] = {
    "web_search": (300.0, "web"),
    "web_fetch": (600.0, "web"),
    "wiki_search": (45.0, "wiki"),
    "wiki_read": (60.0, "wiki"),
    "wiki_neighbors": (60.0, "wiki"),
    "doc_inspect": (120.0, "fs"),
    "sheet_read": (60.0, "sheet"),
    "sheet_aggregate": (60.0, "sheet"),
    "sheet_query": (60.0, "sheet"),
    "memory_search": (30.0, "memory"),
}

_PATH_ARG_KEYS = ("path", "file_path", "doc_path", "sheet_path")

_WRITE_DOMAIN_MAP: Dict[str, Set[str]] = {
    "wiki_create_doc": {"wiki"},
    "wiki_update_doc": {"wiki"},
    "wiki_compile": {"wiki"},
    "journal_append": {"wiki"},
    "doc_propose_diff": {"wiki"},
    "sheet_propose_diff": {"sheet"},
    "sheet_transform": {"sheet", "fs"},
    "sheet_run_script": {"sheet"},
    "sheet_script_save": {"sheet"},
    "sheet_save_view": {"sheet"},
    "sheet_create_task_board": {"sheet"},
    "sheet_link_doc": {"sheet", "wiki"},
    "workbook_propose_edits": {"sheet", "fs"},
    "workbook_convert_mode": {"sheet", "fs"},
    "doc_generate": {"fs"},
    "doc_rename": {"fs"},
    "doc_match_rename": {"fs"},
    "pdf_ops": {"fs"},
    "file_organize": {"fs"},
    "shell_exec": {"fs", "wiki", "sheet"},
    "python_sandbox": {"fs", "wiki", "sheet"},
}


def _file_fingerprint(
    tool_name: str,
    arguments: Dict[str, Any],
    *,
    wiki_root: Optional[Path] = None,
) -> str:
    """Include local file mtime+size in the cache key when the tool inspects a file."""
    for key in _PATH_ARG_KEYS:
        raw = str(arguments.get(key) or "").strip()
        if not raw:
            continue
        candidates = [Path(os.path.expanduser(raw))]
        if wiki_root is not None and not candidates[0].is_absolute():
            candidates.insert(0, wiki_root / raw)
        for cand in candidates:
            try:
                st = cand.stat()
                return f"{cand.resolve()}:{st.st_mtime_ns}:{st.st_size}"
            except OSError:
                continue
    return ""


def _serialize_result(result: ToolResult) -> Dict[str, Any]:
    # Every field crossing the cache boundary is detached from the producer.
    return {
        "ok": bool(result.ok),
        "output": str(result.output or ""),
        "summary": str(result.summary or ""),
        "status": str(result.status or "ok"),
        "metadata": copy.deepcopy(result.metadata) if isinstance(result.metadata, dict) else {},
        "structured_value": copy.deepcopy(result.structured_value),
        "card_intent": copy.deepcopy(result.card_intent),
    }


def _deserialize_result(data: Any) -> Optional[ToolResult]:
    try:
        if not isinstance(data, dict) or not data.get("ok"):
            return None
        meta = copy.deepcopy(data.get("metadata") or {})
        meta["cache_hit"] = True
        return ToolResult(
            ok=True,
            output=str(data.get("output") or ""),
            summary=str(data.get("summary") or ""),
            status=str(data.get("status") or "ok"),
            metadata=meta,
            structured_value=copy.deepcopy(data.get("structured_value")),
            card_intent=copy.deepcopy(data.get("card_intent")),
        )
    except Exception:
        return None


class ToolResultCache:
    """Two-tier (in-memory LRU + atomic JSON persistence) cache for read-only tool results.

    Features:
    - Strict read-only allowlist with per-tool TTL.
    - Automatic file mtime/size fingerprinting for local document/wiki/sheet reads.
    - Domain-scoped write-barrier invalidation so writes never leave stale reads.
    - Zero direct sqlite3 dependency (honors repository SQLite storage discipline).
    """

    def __init__(
        self,
        *,
        persist_path: Optional[Path] = None,
        max_memory_entries: int = 256,
    ) -> None:
        self._max_entries = max(16, int(max_memory_entries))
        self._lock = threading.RLock()
        self._mem: "OrderedDict[str, Tuple[str, float, Dict[str, Any]]]" = OrderedDict()
        self._epochs: Dict[str, int] = {}
        self._persist_path: Optional[Path] = (
            Path(persist_path).expanduser().resolve() if persist_path is not None else None
        )
        self._disk_mtime_ns: int = 0
        if self._persist_path is not None:
            self._load_from_disk()

    @staticmethod
    def is_cacheable(tool_name: str, *, plugin_id: Optional[str] = None) -> bool:
        # Plugin results are accepted only for explicitly read-only/concurrency-safe
        # tools by the executor; their generation/config identity is part of the key.
        return tool_name in _CACHEABLE_TOOLS or bool(plugin_id)

    def _load_from_disk(self) -> None:
        if self._persist_path is None or not self._persist_path.is_file():
            return
        try:
            st = self._persist_path.stat()
            if st.st_mtime_ns == self._disk_mtime_ns:
                return
            raw = json.loads(self._persist_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            now = time.time()
            entries = raw.get("entries")
            if isinstance(entries, dict):
                for key, item in entries.items():
                    if not isinstance(item, dict):
                        continue
                    exp = float(item.get("expires_at") or 0.0)
                    dom = str(item.get("domain") or "")
                    payload = item.get("payload")
                    if exp > now and dom and isinstance(payload, dict):
                        self._put_mem(str(key), dom, exp, payload)
            self._disk_mtime_ns = st.st_mtime_ns
        except Exception:
            logger.debug("ToolResultCache disk load skipped", exc_info=True)

    def _flush_to_disk(self) -> None:
        if self._persist_path is None:
            return
        now = time.time()
        live_entries = {
            key: {"domain": dom, "expires_at": exp, "payload": payload}
            for key, (dom, exp, payload) in self._mem.items()
            if exp > now
        }
        try:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".tool_cache_",
                suffix=".tmp",
                dir=str(self._persist_path.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(
                        {"version": 2, "entries": live_entries},
                        fh,
                        ensure_ascii=False,
                        default=str,
                    )
                os.replace(tmp_name, self._persist_path)
                self._disk_mtime_ns = self._persist_path.stat().st_mtime_ns
            finally:
                if os.path.exists(tmp_name):
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
        except Exception:
            logger.debug("ToolResultCache disk flush skipped", exc_info=True)

    def _build_key(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        domain: str,
        wiki_root: Optional[Path] = None,
        plugin_id: Optional[str] = None,
        generation_hash: str = "",
        config_epoch: Any = 0,
    ) -> str:
        epoch = self._epochs.get(domain, 0)
        fp = _file_fingerprint(tool_name, arguments, wiki_root=wiki_root)
        raw = json.dumps(
            {
                "tool": tool_name,
                "args": arguments or {},
                "fp": fp,
                "epoch": epoch,
                "cache_version": 2,
                "plugin_id": plugin_id or "",
                "generation_hash": str(generation_hash or ""),
                "config_epoch": str(config_epoch if config_epoch is not None else 0),
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()

    def get(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        wiki_root: Optional[Path] = None,
        plugin_id: Optional[str] = None,
        generation_hash: str = "",
        config_epoch: Any = 0,
    ) -> Optional[ToolResult]:
        spec = _CACHEABLE_TOOLS.get(tool_name)
        if spec is None:
            if not plugin_id:
                return None
            spec = (60.0, "fs")
        _ttl, domain = spec
        now = time.time()
        with self._lock:
            key = self._build_key(
                tool_name, arguments, domain=domain, wiki_root=wiki_root,
                plugin_id=plugin_id, generation_hash=generation_hash,
                config_epoch=config_epoch,
            )
            mem_entry = self._mem.get(key)
            if mem_entry is None and self._persist_path is not None:
                self._load_from_disk()
                mem_entry = self._mem.get(key)
            if mem_entry is not None:
                _dom, exp, payload = mem_entry
                if exp > now:
                    self._mem.move_to_end(key)
                    return _deserialize_result(payload)
                self._mem.pop(key, None)
        return None

    def put(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        result: ToolResult,
        *,
        wiki_root: Optional[Path] = None,
        plugin_id: Optional[str] = None,
        generation_hash: str = "",
        config_epoch: Any = 0,
    ) -> None:
        if not result.ok:
            return
        spec = _CACHEABLE_TOOLS.get(tool_name)
        if spec is None:
            if not plugin_id:
                return
            spec = (60.0, "fs")
        ttl, domain = spec
        exp = time.time() + ttl
        payload = _serialize_result(result)
        with self._lock:
            key = self._build_key(
                tool_name, arguments, domain=domain, wiki_root=wiki_root,
                plugin_id=plugin_id, generation_hash=generation_hash,
                config_epoch=config_epoch,
            )
            self._put_mem(key, domain, exp, payload)
            self._flush_to_disk()

    def _put_mem(self, key: str, domain: str, exp: float, payload: Dict[str, Any]) -> None:
        self._mem[key] = (domain, exp, payload)
        self._mem.move_to_end(key)
        while len(self._mem) > self._max_entries:
            self._mem.popitem(last=False)

    def invalidate_for_write(self, tool_name: str) -> None:
        domains = _WRITE_DOMAIN_MAP.get(tool_name)
        if not domains:
            if tool_name not in _CACHEABLE_TOOLS:
                domains = {"fs", "wiki", "sheet"}
            else:
                return
        with self._lock:
            for dom in domains:
                self._epochs[dom] = self._epochs.get(dom, 0) + 1
            to_drop = [k for k, (dom, _exp, _p) in self._mem.items() if dom in domains]
            for k in to_drop:
                self._mem.pop(k, None)
            self._flush_to_disk()

    def close(self) -> None:
        return None
