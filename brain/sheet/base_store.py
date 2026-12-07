from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_TABLE_BYTES = 32 * 1024 * 1024
MAX_SNAPSHOTS = 20


class SheetStoreError(ValueError):
    """Base error for malformed tables and invalid sheet operations."""


class SheetPathError(SheetStoreError):
    """Raised when a sheet path escapes the store root or is malformed."""


class SheetNotFoundError(FileNotFoundError):
    """Raised when a requested sheet file does not exist."""


class SheetRevisionConflict(SheetStoreError):
    """Raised when a write's base revision no longer matches disk."""

    def __init__(self, current_revision: str) -> None:
        self.current_revision = current_revision
        super().__init__(
            f"智能表修订号冲突（当前 {current_revision or '不存在'}）"
        )


class BaseSheetStore:
    """Shared persistence primitives for `.qtable.json` and `.qsheet.json` stores.

    Provides path traversal / symlink guards, atomic file writes, rolling
    `.snapshots/` backups, and `.trash/` soft-delete recovery so concrete stores
    stay focused on their domain models.
    """

    file_suffix: str = ".qtable.json"
    reserved_roots: frozenset[str] = frozenset({".snapshots", "_recipes", ".trash"})

    def __init__(self, root_dir: Path | str) -> None:
        self.root = Path(root_dir).expanduser().resolve()

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for name in (".snapshots", "_recipes"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    @classmethod
    def slug_from_path(cls, relative: str) -> str:
        name = Path(str(relative or "")).name
        if name.endswith(cls.file_suffix):
            return name[: -len(cls.file_suffix)]
        return Path(name).stem

    @staticmethod
    def _title_slug(title: str) -> str:
        allowed = set("-_")
        output: List[str] = []
        last_dash = False
        for char in str(title or "").strip():
            if char.isalnum() or char in allowed:
                output.append(char)
                last_dash = False
            elif not last_dash:
                output.append("-")
                last_dash = True
        slug = "".join(output).strip("-_")
        return (slug or f"table-{int(time.time())}")[:48]

    def _path(self, relative: str, *, must_exist: bool = True) -> Path:
        raw = str(relative or "").strip().replace("\\", "/").lstrip("/")
        parts = [part for part in raw.split("/") if part]
        if not parts or any(part in (".", "..") for part in parts):
            raise SheetPathError("非法表格路径")
        if any(any(ord(char) < 32 for char in part) for part in parts):
            raise SheetPathError("表格路径包含控制字符")
        if parts[0] in self.reserved_roots or parts[0].startswith("."):
            raise SheetPathError("表格路径不能指向保留目录")
        if not parts[-1].endswith(self.file_suffix):
            raise SheetPathError(f"表格路径必须以 {self.file_suffix} 结尾")

        raw_target = self.root / Path(*parts)
        probe = raw_target
        while probe != self.root:
            if probe.is_symlink():
                raise SheetPathError("表格路径包含符号链接")
            probe = probe.parent
        target = raw_target.resolve()
        if target != self.root and self.root not in target.parents:
            raise SheetPathError("表格路径越界")
        if must_exist and not target.is_file():
            raise SheetNotFoundError(f"智能表不存在: {relative}")
        return target

    def _relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    def _load_raw(self, path: Path) -> Dict[str, Any]:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise SheetNotFoundError(f"智能表不存在: {path.name}") from exc
        if size > MAX_TABLE_BYTES:
            raise SheetStoreError(
                f"智能表超过大小上限 {MAX_TABLE_BYTES} 字节: {path.name}"
            )
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            raise SheetStoreError(f"读取智能表失败: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise SheetStoreError(f"智能表不是合法 JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise SheetStoreError("智能表根节点必须是 JSON 对象")
        return raw

    def _snapshot(self, path: Path, relative: str, revision: str) -> None:
        if not revision:
            return
        snapshot_dir = self.root / ".snapshots" / self.slug_from_path(relative)
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        target = snapshot_dir / f"{revision}{self.file_suffix}"
        try:
            target.write_text(path.read_text(encoding="utf-8-sig"), encoding="utf-8")
            os.chmod(target, 0o600)
        except OSError:
            return
        snapshots = sorted(
            snapshot_dir.glob(f"*{self.file_suffix}"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for old in snapshots[MAX_SNAPSHOTS:]:
            old.unlink(missing_ok=True)

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    def delete_table(self, relative: str) -> str:
        path = self._path(relative, must_exist=True)
        trash = (self.root / ".trash").resolve()
        trash.mkdir(parents=True, exist_ok=True)
        target = trash / f"{self.slug_from_path(relative)}.{int(time.time() * 1000)}{self.file_suffix}"
        os.replace(path, target)
        return target.relative_to(self.root).as_posix()

    def _trash_summary(self, raw: Dict[str, Any]) -> str:
        rows = raw.get("rows")
        row_count = len(rows) if isinstance(rows, list) else 0
        schema = raw.get("schema")
        cols = schema.get("columns") if isinstance(schema, dict) else []
        col_count = len(cols) if isinstance(cols, list) else 0
        return f"{row_count} 行 · {col_count} 列"

    def list_trash(self) -> List[Dict[str, Any]]:
        """List soft-deleted sheets currently in ``sheets/.trash``."""
        self.ensure()
        trash_dir = (self.root / ".trash").resolve()
        if not trash_dir.is_dir():
            return []
        items: List[Dict[str, Any]] = []
        for path in trash_dir.glob(f"*{self.file_suffix}"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                raw = self._load_raw(path)
                deleted_at = path.stat().st_mtime
            except (SheetStoreError, SheetNotFoundError, OSError):
                continue
            slug = re.sub(r"\.\d{10,16}$", "", self.slug_from_path(path.name)) or self.slug_from_path(path.name)
            title = str(raw.get("title") or "").strip() or slug
            items.append(
                {
                    "kind": "sheet",
                    "trash_name": path.name,
                    "title": title,
                    "summary": self._trash_summary(raw),
                    "deleted_at": deleted_at,
                }
            )
        items.sort(key=lambda item: item["deleted_at"], reverse=True)
        return items

    def restore_from_trash(self, trash_name: str) -> Dict[str, Any]:
        """Restore a soft-deleted sheet from ``sheets/.trash``."""
        self.ensure()
        clean_name = Path(str(trash_name or "").strip()).name
        if not clean_name or clean_name != str(trash_name or "").strip() or not clean_name.endswith(self.file_suffix):
            raise SheetPathError("非法回收站表格文件名")
        trash_dir = (self.root / ".trash").resolve()
        source = (trash_dir / clean_name).resolve()
        if trash_dir not in source.parents or source.is_symlink() or not source.is_file():
            raise SheetNotFoundError(f"回收站中不存在智能表: {clean_name}")
        raw = self._load_raw(source)
        slug = re.sub(r"\.\d{10,16}$", "", self.slug_from_path(clean_name)) or "restored"
        candidate = f"{slug}{self.file_suffix}"
        suffix = 2
        while (self.root / candidate).exists():
            candidate = f"{slug}-restored-{suffix}{self.file_suffix}"
            suffix += 1
        dest = self._path(candidate, must_exist=False)
        os.replace(source, dest)
        title = str(raw.get("title") or "").strip() or slug
        return {"restored": True, "kind": "sheet", "path": candidate, "title": title}

    def purge_trash(self, trash_name: Optional[str] = None) -> Dict[str, Any]:
        """Permanently delete one trashed sheet or empty ``sheets/.trash``."""
        self.ensure()
        trash_dir = (self.root / ".trash").resolve()
        if not trash_dir.is_dir():
            return {"purged": 0}
        if trash_name:
            clean_name = Path(str(trash_name).strip()).name
            if not clean_name or clean_name != str(trash_name).strip() or not clean_name.endswith(self.file_suffix):
                raise SheetPathError("非法回收站表格文件名")
            target = (trash_dir / clean_name).resolve()
            if trash_dir not in target.parents or target.is_symlink() or not target.is_file():
                raise SheetNotFoundError(f"回收站中不存在智能表: {clean_name}")
            target.unlink(missing_ok=True)
            return {"purged": 1}
        count = 0
        for path in list(trash_dir.glob(f"*{self.file_suffix}")):
            if path.is_file() and not path.is_symlink():
                path.unlink(missing_ok=True)
                count += 1
        return {"purged": count}


__all__ = [
    "BaseSheetStore",
    "MAX_SNAPSHOTS",
    "MAX_TABLE_BYTES",
    "SheetNotFoundError",
    "SheetPathError",
    "SheetRevisionConflict",
    "SheetStoreError",
]
