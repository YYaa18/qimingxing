from __future__ import annotations

import io
import logging
import re
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Literal, Optional, Tuple

from brain.utils import truncate_head_tail

logger = logging.getLogger("qimingxing.artifact_store")

DEFAULT_MAX_ARTIFACT_BYTES = 25 * 1024 * 1024  # 25 MB
DEFAULT_TTL_SECONDS = 300  # 5 minutes

ArtifactKind = Literal["image", "text", "pdf", "office"]

# Artifact ids are server-generated (`art_<hex>`), but `delete` is reachable
# from a client-supplied id over the WebSocket, so validate before globbing.
_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".bmp", ".tif", ".tiff"}
_PDF_EXTS = {".pdf"}
_OFFICE_EXTS = {".docx", ".xlsx", ".xlsm", ".pptx"}
_OFFICE_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel.sheet.macroenabled.12",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_TEXT_EXTS = {
    ".txt",
    ".md",
    ".markdown",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".log",
    ".csv",
    ".tsv",
    ".rtf",
    ".sh",
    ".zsh",
    ".bash",
    ".sql",
    ".html",
    ".css",
    ".xml",
    ".ini",
    ".conf",
    ".cfg",
    ".rs",
    ".go",
    ".java",
    ".swift",
    ".kt",
    ".kts",
    ".rb",
    ".php",
    ".vue",
    ".svelte",
    ".m",
    ".mm",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
    ".plist",
    ".svg",
    ".graphql",
    ".proto",
    ".env",
    ".cmake",
    ".gradle",
}


def classify_artifact_kind(filename: str = "", content_type: str = "") -> ArtifactKind:
    """Classify an uploaded temporary artifact as image, text/code, pdf, or office."""
    ext = Path(filename or "").suffix.lower()
    ctype = (content_type or "").lower().split(";")[0].strip()

    if ext in _IMAGE_EXTS or ctype.startswith("image/"):
        return "image"
    if ext in _PDF_EXTS or ctype == "application/pdf":
        return "pdf"
    if ext in _OFFICE_EXTS or ctype in _OFFICE_MIMES:
        return "office"
    if (
        ext in _TEXT_EXTS
        or ctype.startswith("text/")
        or ctype in (
            "application/json",
            "application/x-yaml",
            "application/xml",
            "application/javascript",
            "image/svg+xml",
        )
    ):
        return "text"
    raise ValueError(f"不支持的文件类型: filename={filename!r}, content_type={content_type!r}")


def _pick_extension(kind: ArtifactKind, filename: str, content_type: str) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext and len(ext) <= 10 and ext.startswith("."):
        return ext
    if kind == "pdf":
        return ".pdf"
    if kind == "office":
        ctype = (content_type or "").lower()
        if "spreadsheetml" in ctype or "macroenabled" in ctype:
            return ".xlsx"
        if "presentationml" in ctype:
            return ".pptx"
        return ".docx"
    if kind == "text":
        return ".txt"
    return ".png" if "png" in (content_type or "").lower() else ".jpg"


def _normalize_content_type(
    kind: ArtifactKind, filename: str, content_type: str, data: bytes
) -> str:
    """Ensure image and office artifacts always carry a canonical MIME type."""
    ctype = (content_type or "").lower().split(";")[0].strip()
    if kind != "image":
        if kind == "pdf" and ctype != "application/pdf":
            return "application/pdf"
        if kind == "office":
            ext = Path(filename or "").suffix.lower()
            office_map = {
                ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".xlsm": "application/vnd.ms-excel.sheet.macroenabled.12",
                ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            }
            if ext in office_map:
                return office_map[ext]
        return ctype or "application/octet-stream"
    if ctype.startswith("image/"):
        return ctype
    ext = Path(filename or "").suffix.lower()
    ext_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".heic": "image/heic",
    }
    if ext in ext_map:
        return ext_map[ext]
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


@dataclass
class ArtifactRecord:
    artifact_id: str
    path: Path
    content_type: str
    size_bytes: int
    created_at: float
    expires_at: float
    kind: ArtifactKind = "image"
    filename: str = ""


class ArtifactStore:
    """Local temporary artifact store (image/text/pdf) with burn-after-reading and TTL fallback."""

    def __init__(
        self,
        base_dir: Optional[Path] = None,
        *,
        max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._owns_dir = base_dir is None
        self.base_dir = Path(base_dir) if base_dir is not None else Path(
            tempfile.mkdtemp(prefix="qimingxing_artifacts_")
        )
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.ttl_seconds = ttl_seconds
        self._records: Dict[str, ArtifactRecord] = {}

    def save(
        self,
        data: bytes,
        content_type: str = "image/jpeg",
        *,
        filename: str = "",
    ) -> ArtifactRecord:
        if not data:
            raise ValueError("Artifact payload cannot be empty")
        if len(data) > self.max_bytes:
            raise ValueError(
                f"Artifact size {len(data)} bytes exceeds limit of {self.max_bytes} bytes"
            )

        kind = classify_artifact_kind(filename, content_type)
        normalized_ctype = _normalize_content_type(kind, filename, content_type, data)
        artifact_id = f"art_{uuid.uuid4().hex[:14]}"
        ext = _pick_extension(kind, filename, normalized_ctype)
        file_path = self.base_dir / f"{artifact_id}{ext}"
        file_path.write_bytes(data)

        now = time.time()
        record = ArtifactRecord(
            artifact_id=artifact_id,
            path=file_path,
            content_type=normalized_ctype,
            size_bytes=len(data),
            created_at=now,
            expires_at=now + self.ttl_seconds,
            kind=kind,
            filename=filename or file_path.name,
        )
        self._records[artifact_id] = record
        logger.debug("Saved temporary artifact %s (%s, %d bytes)", artifact_id, kind, len(data))
        return record

    def get_record(self, artifact_id: str) -> Optional[ArtifactRecord]:
        rec = self._records.get(artifact_id)
        if rec is None:
            return None
        if not rec.path.exists():
            self._records.pop(artifact_id, None)
            return None
        return rec

    def get_path(self, artifact_id: str) -> Optional[Path]:
        rec = self.get_record(artifact_id)
        return rec.path if rec is not None else None

    def read_bytes(self, artifact_id: str) -> Optional[Tuple[bytes, str]]:
        rec = self.get_record(artifact_id)
        if rec is None:
            return None
        return rec.path.read_bytes(), rec.content_type

    def extract_text(
        self,
        artifact_id: str,
        *,
        max_chars: int = 8000,
        redact_fn: Optional[Callable[[str], str]] = None,
    ) -> Tuple[str, Optional[str]]:
        """Extract UTF-8 text or PDF pages with secret redaction and head+tail truncation."""
        rec = self.get_record(artifact_id)
        if rec is None:
            return "", "临时附件不存在或已过期清理"
        data = rec.path.read_bytes()

        if rec.kind == "text":
            text = data.replace(b"\x00", b"").decode("utf-8", errors="replace").strip()
            if redact_fn is not None:
                text = redact_fn(text)
            if not text:
                return "（文件内容为空）", None
            return truncate_head_tail(text, max_chars, notice="超长附件文本已按预算截断"), None

        if rec.kind == "pdf":
            try:
                from pypdf import PdfReader

                reader = PdfReader(io.BytesIO(data))
                if getattr(reader, "is_encrypted", False):
                    return "", f"PDF 文件「{rec.filename}」已加密，无法直接提取文字"
                pages: list[str] = []
                for idx, page in enumerate(reader.pages, start=1):
                    page_txt = (page.extract_text() or "").strip()
                    if page_txt:
                        pages.append(f"[第 {idx} 页]\n{page_txt}")
                joined = "\n\n".join(pages).strip()
                if redact_fn is not None:
                    joined = redact_fn(joined)
                if not joined:
                    return f"（PDF「{rec.filename}」共 {len(reader.pages)} 页，未提取到可选中文本，可能是纯扫描件）", None
                return (
                    truncate_head_tail(joined, max_chars, notice="超长 PDF 文本已按预算截断"),
                    None,
                )
            except Exception as exc:
                logger.warning("Failed to parse PDF artifact=%s: %s", artifact_id, exc)
                return "", f"PDF「{rec.filename}」解析失败（文件可能已损坏: {type(exc).__name__}）"

        if rec.kind == "office":
            suffix = Path(rec.filename or rec.path.name).suffix.lower()
            if suffix in {".docx", ".xlsx", ".xlsm"}:
                try:
                    from brain.doc_office import inspect_document, inspect_text_summary

                    inspected = inspect_document(rec.path, max_rows=30)
                    summary = inspect_text_summary(inspected, max_chars=max_chars)
                    if redact_fn is not None:
                        summary = redact_fn(summary)
                    if not summary.strip():
                        return f"（文档「{rec.filename}」未包含可提取内容）", None
                    return truncate_head_tail(summary, max_chars, notice="超长文档内容已按预算截断"), None
                except Exception as exc:
                    logger.warning("Failed to parse Office artifact=%s: %s", artifact_id, exc)
                    return "", f"Office 文档「{rec.filename}」解析失败（{type(exc).__name__}）"

            if suffix == ".pptx":
                try:
                    import xml.etree.ElementTree as ET
                    import zipfile

                    slide_texts: list[str] = []
                    with zipfile.ZipFile(io.BytesIO(data)) as zf:
                        slide_names = sorted(
                            (
                                name
                                for name in zf.namelist()
                                if name.startswith("ppt/slides/slide") and name.endswith(".xml")
                            ),
                            key=lambda s: (
                                int(m.group(1)) if (m := re.search(r"slide(\d+)\.xml$", s)) else 0,
                                s,
                            ),
                        )
                        for idx, slide_name in enumerate(slide_names, start=1):
                            root = ET.fromstring(zf.read(slide_name))
                            runs = [
                                elem.text.strip()
                                for elem in root.iter()
                                if elem.tag.endswith("}t") and elem.text and elem.text.strip()
                            ]
                            if runs:
                                slide_texts.append(f"[第 {idx} 页]\n" + "\n".join(runs))
                    joined = "\n\n".join(slide_texts).strip()
                    if redact_fn is not None:
                        joined = redact_fn(joined)
                    if not joined:
                        return f"（PPT「{rec.filename}」未提取到可选中文本）", None
                    return truncate_head_tail(joined, max_chars, notice="超长 PPT 文本已按预算截断"), None
                except Exception as exc:
                    logger.warning("Failed to parse PPTX artifact=%s: %s", artifact_id, exc)
                    return "", f"PPT「{rec.filename}」解析失败（{type(exc).__name__}）"

        return "", "图片附件应走视觉/OCR 通路，不支持直接提取文本"

    def delete(self, artifact_id: str) -> bool:
        """Physically remove a temporary artifact file immediately after use."""
        if not artifact_id or not _ARTIFACT_ID_RE.fullmatch(str(artifact_id)):
            logger.warning("Rejected artifact delete with invalid id: %r", artifact_id)
            return False
        rec = self._records.pop(artifact_id, None)
        removed = False
        base_dir = self.base_dir.resolve()
        if rec is not None and rec.path.exists():
            rec.path.unlink(missing_ok=True)
            removed = True
        else:
            for candidate in self.base_dir.glob(f"{artifact_id}.*"):
                try:
                    resolved = candidate.resolve()
                except OSError:
                    continue
                # `Path.glob` accepts `..`; containment must be re-checked
                # after resolution, not inferred from the pattern.
                if resolved.parent != base_dir:
                    logger.warning("Skipped artifact delete outside root: %s", candidate)
                    continue
                resolved.unlink(missing_ok=True)
                removed = True
        if removed:
            logger.debug("Deleted temporary artifact %s", artifact_id)
        return removed

    def cleanup_expired(self, *, now: Optional[float] = None) -> int:
        current = now if now is not None else time.time()
        expired_ids = [
            aid for aid, rec in self._records.items() if rec.expires_at <= current
        ]
        count = 0
        for aid in expired_ids:
            if self.delete(aid):
                count += 1
        return count

    def cleanup_all(self) -> None:
        for aid in list(self._records.keys()):
            self.delete(aid)
        if self._owns_dir and self.base_dir.exists():
            try:
                for p in self.base_dir.iterdir():
                    p.unlink(missing_ok=True)
                self.base_dir.rmdir()
            except OSError:
                pass
