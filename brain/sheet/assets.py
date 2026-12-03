from __future__ import annotations

import json
import mimetypes
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from brain.sheet.store import SheetStoreError

MAX_ASSET_BYTES = 50 * 1024 * 1024
_ASSET_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_UNSAFE_NAME_RE = re.compile(r"[\x00-\x1f\x7f/\\:]+")


class SheetAssetError(SheetStoreError):
    """Raised for invalid or missing sheet attachments."""


@dataclass
class SheetAsset:
    asset_id: str
    name: str
    size: int
    mime: str
    path: str

    def public(self) -> Dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "name": self.name,
            "size": self.size,
            "mime": self.mime,
        }


class SheetAssetStore:
    def __init__(self, sheets_root: Path | str) -> None:
        self.sheets_root = Path(sheets_root).expanduser().resolve()
        self.root = (self.sheets_root / ".assets").resolve()

    def _asset_dir(self, asset_id: str) -> Path:
        key = str(asset_id or "").strip().lower()
        if not _ASSET_ID_RE.match(key):
            raise SheetAssetError("非法附件 ID")
        directory = (self.root / key).resolve()
        if directory != self.root and self.root not in directory.parents:
            raise SheetAssetError("附件路径越界")
        return directory

    def _safe_name(self, filename: str) -> str:
        name = Path(str(filename or "")).name.strip()
        name = _UNSAFE_NAME_RE.sub("_", name).strip(" ._")
        if not name:
            name = "attachment"
        return name[:120]

    def save(
        self,
        data: bytes,
        filename: str,
        *,
        mime: str = "",
        sheet_path: str = "",
    ) -> SheetAsset:
        if not data:
            raise SheetAssetError("附件为空")
        if len(data) > MAX_ASSET_BYTES:
            raise SheetAssetError(f"附件超过 {MAX_ASSET_BYTES} 字节上限")
        name = self._safe_name(filename)
        asset_id = uuid.uuid4().hex
        directory = self.root / asset_id
        directory.mkdir(parents=True, exist_ok=False)
        target = directory / name
        target.write_bytes(data)
        os.chmod(target, 0o600)
        resolved_mime = (
            str(mime or "").strip()
            or mimetypes.guess_type(name)[0]
            or "application/octet-stream"
        )
        meta = {
            "asset_id": asset_id,
            "name": name,
            "size": len(data),
            "mime": resolved_mime,
            "sheet_path": str(sheet_path or "").strip(),
            "created_at": time.time(),
        }
        (directory / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return SheetAsset(
            asset_id=asset_id,
            name=name,
            size=len(data),
            mime=resolved_mime,
            path=target.relative_to(self.sheets_root).as_posix(),
        )

    def read(self, asset_id: str) -> Tuple[Path, Dict[str, Any]]:
        directory = self._asset_dir(asset_id)
        meta_path = directory / "meta.json"
        if not meta_path.is_file() or meta_path.is_symlink():
            raise SheetAssetError("附件不存在")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SheetAssetError("附件元数据损坏") from exc
        if not isinstance(meta, dict):
            raise SheetAssetError("附件元数据损坏")
        name = self._safe_name(str(meta.get("name") or "attachment"))
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise SheetAssetError("附件文件不存在")
        if directory not in path.resolve().parents:
            raise SheetAssetError("附件路径越界")
        meta["name"] = name
        return path, meta

    def public_meta(self, asset_id: str) -> Optional[Dict[str, Any]]:
        try:
            _, meta = self.read(asset_id)
        except SheetAssetError:
            return None
        return {
            "asset_id": str(meta.get("asset_id") or asset_id),
            "name": str(meta.get("name") or "attachment"),
            "size": int(meta.get("size") or 0),
            "mime": str(meta.get("mime") or "application/octet-stream"),
        }
