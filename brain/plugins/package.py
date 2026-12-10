"""Offline plugin package inspection, safe import, and static asset sanitization."""

from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
import stat
import struct
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Mapping

DEFAULT_MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 4096
DEFAULT_MAX_PATH_DEPTH = 16
DEFAULT_MAX_PATH_LENGTH = 240
DEFAULT_MAX_FILE_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 32 * 1024 * 1024
DEFAULT_MAX_COMPRESSION_RATIO = 200
MAX_SVG_BYTES = 128 * 1024
MAX_HTML_BYTES = 128 * 1024


class PackageSecurityError(ValueError):
    """Raised when a package violates the offline import security contract."""


@dataclass(frozen=True)
class PackageLimits:
    """Hard resource and path bounds applied before and during package import."""

    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES
    max_entries: int = DEFAULT_MAX_ENTRIES
    max_path_depth: int = DEFAULT_MAX_PATH_DEPTH
    max_path_length: int = DEFAULT_MAX_PATH_LENGTH
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES
    max_compression_ratio: int = DEFAULT_MAX_COMPRESSION_RATIO

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")


@dataclass(frozen=True)
class PackageFile:
    """One regular file in a normalized package tree."""

    path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class ImportedPackage:
    """Result of inspecting or importing a package.

    ``digest`` is a deterministic SHA-256 over sorted relative UTF-8 paths and
    file contents, independent of filesystem metadata and ZIP container bytes.
    """

    digest: str
    files: tuple[PackageFile, ...]
    total_bytes: int

    @property
    def file_count(self) -> int:
        return len(self.files)


def _validate_relative_path(name: str, limits: PackageLimits) -> tuple[str, ...]:
    """Return path components after rejecting ambiguous or escaping ZIP names."""
    if not name or name != name.strip() or len(name.encode("utf-8")) > limits.max_path_length:
        raise PackageSecurityError("package path is empty or too long")
    if "\x00" in name or "\\" in name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise PackageSecurityError("package path contains a forbidden character")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise PackageSecurityError("package path must be relative")
    parts = tuple(name.rstrip("/").split("/")) if not name.endswith("/") else tuple(name[:-1].split("/"))
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise PackageSecurityError("package path is not normalized")
    if len(parts) > limits.max_path_depth:
        raise PackageSecurityError("package path exceeds maximum depth")
    return parts


def _check_collisions(paths: list[str], *, directories: set[str] | None = None) -> None:
    directory_paths = directories or set()
    seen: dict[str, str] = {}
    all_paths = paths + sorted(directory_paths)
    for path in all_paths:
        folded = path.casefold()
        if folded in seen:
            raise PackageSecurityError(f"package path collision: {seen[folded]!r} and {path!r}")
        seen[folded] = path
    for path in all_paths:
        parts = path.split("/")
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index])
            parent_entry = seen.get(parent.casefold())
            if parent_entry in paths:
                raise PackageSecurityError(f"package file/directory collision: {parent!r}")


def _result_from_contents(contents: Mapping[str, bytes]) -> ImportedPackage:
    files: list[PackageFile] = []
    tree_hash = hashlib.sha256()
    total = 0
    for path in sorted(contents):
        data = contents[path]
        encoded = path.encode("utf-8")
        content_hash = hashlib.sha256(data).hexdigest()
        files.append(PackageFile(path=path, size_bytes=len(data), sha256=content_hash))
        tree_hash.update(struct.pack(">I", len(encoded)))
        tree_hash.update(encoded)
        tree_hash.update(struct.pack(">Q", len(data)))
        tree_hash.update(data)
        total += len(data)
    return ImportedPackage(tree_hash.hexdigest(), tuple(files), total)


def _read_regular_file(root_fd: int, name: str, limits: PackageLimits) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(name, flags, dir_fd=root_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PackageSecurityError(f"package entry is a special file: {name}")
        if info.st_size > limits.max_file_bytes:
            raise PackageSecurityError(f"package file exceeds size limit: {name}")
        chunks: list[bytes] = []
        remaining = limits.max_file_bytes + 1
        while remaining:
            chunk = os.read(fd, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > limits.max_file_bytes:
            raise PackageSecurityError(f"package file exceeds size limit: {name}")
        return data
    finally:
        os.close(fd)


def _walk_directory(root: Path, limits: PackageLimits) -> tuple[dict[str, bytes], list[str]]:
    root_info = os.lstat(root)
    if stat.S_ISLNK(root_info.st_mode):
        raise PackageSecurityError("package root must not be a symlink")
    if not stat.S_ISDIR(root_info.st_mode):
        raise PackageSecurityError("package root must be a directory")
    root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    root_fd = os.open(root, root_flags)
    contents: dict[str, bytes] = {}
    paths: list[str] = []
    total = 0
    entry_count = 0

    def visit(directory_fd: int, prefix: str) -> None:
        nonlocal total, entry_count
        with os.scandir(directory_fd) as iterator:
            entries = sorted(iterator, key=lambda item: item.name)
        for entry in entries:
            entry_count += 1
            if entry_count > limits.max_entries:
                raise PackageSecurityError("package exceeds maximum entry count")
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            _validate_relative_path(relative, limits)
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                raise PackageSecurityError(f"package symlink is forbidden: {relative}")
            if stat.S_ISDIR(info.st_mode):
                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
                child_fd = os.open(entry.name, flags, dir_fd=directory_fd)
                try:
                    visit(child_fd, relative)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(info.st_mode):
                paths.append(relative)
                total += info.st_size
                if total > limits.max_total_bytes:
                    raise PackageSecurityError("package exceeds total size limit")
                contents[relative] = _read_regular_file(directory_fd, entry.name, limits)
            else:
                raise PackageSecurityError(f"package special file is forbidden: {relative}")

    try:
        visit(root_fd, "")
    finally:
        os.close(root_fd)
    _check_collisions(paths)
    return contents, paths


def _read_zip(source: Path, limits: PackageLimits) -> tuple[dict[str, bytes], list[str]]:
    source_info = os.lstat(source)
    if not stat.S_ISREG(source_info.st_mode):
        raise PackageSecurityError("ZIP source must be a regular file")
    if source_info.st_size > limits.max_archive_bytes:
        raise PackageSecurityError("ZIP archive exceeds size limit")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(source, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PackageSecurityError("ZIP source must be a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream, zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > limits.max_entries:
                raise PackageSecurityError("ZIP exceeds maximum entry count")
            paths: list[str] = []
            directories: set[str] = set()
            total = 0
            compressed_total = 0
            for info in entries:
                name = info.orig_filename
                if name != info.filename or "\x00" in name:
                    raise PackageSecurityError("ZIP contains an ambiguous entry name")
                is_dir = info.is_dir() or name.endswith("/")
                mode = info.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if file_type == stat.S_IFLNK:
                    raise PackageSecurityError("ZIP symlink is forbidden")
                if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
                    raise PackageSecurityError("ZIP special file is forbidden")
                if file_type == stat.S_IFDIR and not is_dir:
                    raise PackageSecurityError("ZIP directory entry is malformed")
                if file_type == stat.S_IFREG and is_dir:
                    raise PackageSecurityError("ZIP regular file is marked as a directory")
                if info.flag_bits & 0x1:
                    raise PackageSecurityError("encrypted ZIP entries are forbidden")
                if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                    raise PackageSecurityError("unsupported ZIP compression method")
                parts = _validate_relative_path(name, limits)
                normalized = "/".join(parts)
                if is_dir:
                    directories.add(normalized)
                    continue
                if info.file_size > limits.max_file_bytes:
                    raise PackageSecurityError("ZIP entry exceeds per-file size limit")
                total += info.file_size
                if total > limits.max_total_bytes:
                    raise PackageSecurityError("ZIP exceeds total size limit")
                if info.file_size and info.file_size > info.compress_size * limits.max_compression_ratio:
                    raise PackageSecurityError("ZIP entry exceeds compression ratio limit")
                compressed_total += info.compress_size
                paths.append(normalized)
            if total and total > compressed_total * limits.max_compression_ratio:
                raise PackageSecurityError("ZIP exceeds aggregate compression ratio limit")
            _check_collisions(paths, directories=directories)
            contents: dict[str, bytes] = {}
            actual_total = 0
            for info, path in zip((item for item in entries if not item.is_dir() and not item.orig_filename.endswith("/")), paths):
                with archive.open(info, "r") as member:
                    data = member.read(limits.max_file_bytes + 1)
                if len(data) != info.file_size or len(data) > limits.max_file_bytes:
                    raise PackageSecurityError("ZIP entry size does not match its header")
                if data and len(data) > info.compress_size * limits.max_compression_ratio:
                    raise PackageSecurityError("ZIP entry exceeds compression ratio limit")
                actual_total += len(data)
                if actual_total > limits.max_total_bytes:
                    raise PackageSecurityError("ZIP exceeds total size limit")
                contents[path] = data
            return contents, paths
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, NotImplementedError) as exc:
        raise PackageSecurityError("invalid or unsupported ZIP archive") from exc
    finally:
        os.close(fd)


def inspect_package(source: Path, *, limits: PackageLimits = PackageLimits()) -> ImportedPackage:
    """Validate a local directory or hardened ZIP without extracting it."""
    source = Path(source)
    try:
        info = os.lstat(source)
    except OSError as exc:
        raise PackageSecurityError("package source does not exist or cannot be inspected") from exc
    if stat.S_ISLNK(info.st_mode):
        raise PackageSecurityError("package source must not be a symlink")
    if stat.S_ISDIR(info.st_mode):
        contents, _ = _walk_directory(source, limits)
    elif stat.S_ISREG(info.st_mode):
        if source.suffix.lower() != ".zip":
            raise PackageSecurityError("only .zip archives and local directories are supported")
        contents, _ = _read_zip(source, limits)
    else:
        raise PackageSecurityError("package source is a special file")
    result = _result_from_contents(contents)
    if result.total_bytes > limits.max_total_bytes:
        raise PackageSecurityError("package exceeds total size limit")
    return result


def _write_file(root_fd: int, relative: str, data: bytes) -> None:
    parts = relative.split("/")
    directory_fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, 0o700, dir_fd=directory_fd)
            except FileExistsError:
                pass
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
            next_fd = os.open(part, flags, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(parts[-1], flags, 0o600, dir_fd=directory_fd)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    finally:
        os.close(directory_fd)


def _fsync_tree(root: Path) -> None:
    for directory, _, _ in os.walk(root, topdown=False, followlinks=False):
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(directory, flags)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _materialize(root: Path, contents: Mapping[str, bytes]) -> None:
    root_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        for relative in sorted(contents):
            _write_file(root_fd, relative, contents[relative])
    finally:
        os.close(root_fd)


def import_package(
    source: Path,
    destination: Path,
    *,
    limits: PackageLimits = PackageLimits(),
) -> ImportedPackage:
    """Validate and atomically materialize a package into a new private directory.

    The destination must not exist. The completed tree is fsynced before one
    same-filesystem rename; failures remove the temporary tree and never expose
    a partially imported destination.
    """
    source = Path(source)
    destination = Path(destination)
    if os.path.lexists(destination):
        raise PackageSecurityError("package destination already exists")
    try:
        source_info = os.lstat(source)
    except OSError as exc:
        raise PackageSecurityError("package source does not exist or cannot be inspected") from exc
    if stat.S_ISDIR(source_info.st_mode):
        contents, _ = _walk_directory(source, limits)
    elif stat.S_ISREG(source_info.st_mode) and source.suffix.lower() == ".zip":
        contents, _ = _read_zip(source, limits)
    else:
        raise PackageSecurityError("only .zip archives and local directories are supported")
    result = _result_from_contents(contents)
    if result.total_bytes > limits.max_total_bytes:
        raise PackageSecurityError("package exceeds total size limit")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".import-", dir=destination.parent))
    try:
        os.chmod(temporary, 0o700)
        _materialize(temporary, contents)
        _fsync_tree(temporary)
        os.replace(temporary, destination)
        parent_fd = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise
    return result


_SVG_NAMESPACE = "http://www.w3.org/2000/svg"
_SVG_ELEMENTS = {
    "svg", "g", "defs", "title", "desc", "path", "rect", "circle", "ellipse", "line",
    "polyline", "polygon", "text", "tspan", "textPath", "use", "symbol", "linearGradient",
    "radialGradient", "stop", "clipPath", "mask", "pattern", "marker", "a",
}
_SVG_ATTRIBUTES = {
    "id", "class", "viewBox", "width", "height", "x", "y", "x1", "y1", "x2", "y2",
    "cx", "cy", "r", "rx", "ry", "d", "points", "fill", "fill-rule", "fill-opacity",
    "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-dasharray",
    "stroke-dashoffset", "stroke-opacity", "opacity", "transform", "href", "preserveAspectRatio",
    "gradientUnits", "gradientTransform", "spreadMethod", "offset", "stop-color", "stop-opacity",
    "clip-path", "clip-rule", "mask", "font-family", "font-size", "font-weight", "text-anchor",
    "dominant-baseline", "dx", "dy", "rotate", "xml:space", "role", "aria-label", "aria-hidden",
}


def _safe_svg_value(name: str, value: str) -> bool:
    if any(ord(char) < 32 and char not in "\t\n\r" for char in value):
        return False
    lowered = value.lower()
    if any(token in lowered for token in ("url(", "expression", "javascript:", "vbscript:", "@import", "\\")):
        return False
    if name in {"href"}:
        return bool(re.fullmatch(r"#[A-Za-z_][A-Za-z0-9_.:-]*", value))
    if name in {"fill", "stroke", "stop-color"} and lowered.strip() == "none":
        return True
    return True


def sanitize_svg(raw: str, *, max_bytes: int = MAX_SVG_BYTES) -> str:
    """Return a canonical static SVG subset, rejecting active or external content.

    This deliberately fails closed rather than attempting browser-specific URL or
    CSS interpretation. Scripts, foreign content, event handlers, CSS, DTDs, and
    non-fragment references are rejected.
    """
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > max_bytes:
        raise PackageSecurityError("SVG exceeds size limit or is not text")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b|\?>|<\?", raw, re.IGNORECASE):
        raise PackageSecurityError("SVG declarations and processing instructions are forbidden")
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError) as exc:
        raise PackageSecurityError("SVG is not well-formed XML") from exc
    if root.tag not in {"svg", f"{{{_SVG_NAMESPACE}}}svg"}:
        raise PackageSecurityError("SVG root element is required")
    count = 0
    for element in root.iter():
        count += 1
        if count > 1024:
            raise PackageSecurityError("SVG element count exceeds limit")
        tag = element.tag
        if tag.startswith("{"):
            namespace, local = tag[1:].split("}", 1)
            if namespace != _SVG_NAMESPACE:
                raise PackageSecurityError("SVG foreign namespace is forbidden")
            tag = local
        if tag not in _SVG_ELEMENTS:
            raise PackageSecurityError(f"SVG element is outside the static subset: {tag}")
        for name, value in element.attrib.items():
            local = name.split("}")[-1]
            if name.startswith("{") and name != f"{{{_SVG_NAMESPACE}}}href":
                raise PackageSecurityError("SVG namespaced attribute is forbidden")
            if local not in _SVG_ATTRIBUTES or local.lower().startswith("on"):
                raise PackageSecurityError(f"SVG attribute is forbidden: {local}")
            if not _safe_svg_value(local, value):
                raise PackageSecurityError(f"SVG attribute value is forbidden: {local}")
        if element.text and any(ord(char) < 32 and char not in "\t\n\r" for char in element.text):
            raise PackageSecurityError("SVG contains control characters")
    for element in root.iter():
        element.tag = element.tag.split("}")[-1] if element.tag.startswith("{") else element.tag
        element.attrib = {name.split("}")[-1]: value for name, value in element.attrib.items()}
    return ET.tostring(root, encoding="unicode", short_empty_elements=True)


_HTML_ELEMENTS = {
    "div", "span", "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "b",
    "em", "i", "u", "s", "small", "code", "pre", "blockquote", "ul", "ol", "li", "dl", "dt",
    "dd", "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "a", "abbr",
}
_HTML_VOID_ELEMENTS = {"br", "hr"}
_HTML_ATTRIBUTES = {"id", "class", "title", "colspan", "rowspan", "scope", "href", "aria-label", "aria-hidden"}


class _StaticHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.output: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _HTML_ELEMENTS:
            raise PackageSecurityError(f"HTML element is outside the static subset: {tag}")
        rendered: list[str] = []
        seen: set[str] = set()
        for name, value in attrs:
            name = name.lower()
            if name in seen:
                raise PackageSecurityError("HTML contains duplicate attributes")
            seen.add(name)
            if name.startswith("on") or name not in _HTML_ATTRIBUTES and not name.startswith(("aria-", "data-")):
                raise PackageSecurityError(f"HTML attribute is forbidden: {name}")
            value = value or ""
            if any(ord(char) < 32 and char not in "\t\n\r" for char in value):
                raise PackageSecurityError("HTML attribute contains control characters")
            if name == "href" and not re.fullmatch(r"#[A-Za-z_][A-Za-z0-9_.:-]*", value):
                raise PackageSecurityError("HTML links must be offline fragment references")
            rendered.append(f' {name}="{html.escape(value, quote=True)}"')
        self.output.append(f"<{tag}{''.join(rendered)}>")
        if tag not in _HTML_VOID_ELEMENTS:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _HTML_VOID_ELEMENTS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag not in _HTML_ELEMENTS or not self.stack or self.stack[-1] != tag:
            raise PackageSecurityError("HTML contains mismatched tags")
        self.stack.pop()
        self.output.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if any(ord(char) < 32 and char not in "\t\n\r" for char in data):
            raise PackageSecurityError("HTML contains control characters")
        self.output.append(html.escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        raise PackageSecurityError("HTML comments are forbidden")

    def handle_decl(self, decl: str) -> None:
        raise PackageSecurityError("HTML declarations are forbidden")

    def handle_pi(self, data: str) -> None:
        raise PackageSecurityError("HTML processing instructions are forbidden")

    def unknown_decl(self, data: str) -> None:
        raise PackageSecurityError("HTML declarations are forbidden")


def sanitize_html(raw: str, *, max_bytes: int = MAX_HTML_BYTES) -> str:
    """Return a canonical offline HTML fragment from a strict static subset."""
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > max_bytes:
        raise PackageSecurityError("HTML exceeds size limit or is not text")
    parser = _StaticHTMLParser()
    try:
        parser.feed(raw)
        parser.close()
    except PackageSecurityError:
        raise
    except (ValueError, AssertionError) as exc:
        raise PackageSecurityError("HTML is malformed") from exc
    if parser.stack:
        raise PackageSecurityError("HTML contains unclosed tags")
    return "".join(parser.output)
