"""Mechanical page-consumption checks for the native QMX workbench framework."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PAGE_STATUSES = {"reference", "migrating", "custom-shell"}
PAGE_FIELDS = {"id", "source", "entryPoint", "status", "requiredFrameworks", "reason", "expiresAt"}
FRAMEWORK_SYMBOLS = {
    "QMXPageScaffold",
    "QMXPageHeader",
    "QMXPaneHeader",
    "QMXSheetScaffold",
    "QMXCardContainer",
    "QMXPageStateView",
    "QMXInlineStatusBanner",
    "QMXSearchField",
    "QMXSegmentedControl",
    "QMXInputField",
    "QMXStepperRow",
    "QMXUserMessageBubble",
}
STYLE_RULES = ("STYLE-FONT-001", "STYLE-RADIUS-001", "STYLE-CARD-001")
STYLE_PATTERNS = {
    "STYLE-FONT-001": r"\.font\s*\(\s*\.system\s*\(",
    "STYLE-RADIUS-001": r"cornerRadius\s*:\s*\d+(?:\.\d+)?",
    "STYLE-CARD-001": r"cornerRadius\s*:\s*QMXTheme\.cardRadius\b[\s\S]{0,240}?\.fill\s*\(\s*QMXTheme\.(?:cardSurface|driveListGlassSurface)\b",
}


@dataclass
class PageCheckResult:
    errors: list[str] = field(default_factory=list)
    drifts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rows: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not self.drifts


def mask_swift_non_code(text: str) -> str:
    """Blank comments and string contents while preserving offsets and newlines."""
    chars = list(text)

    def blank(start: int, end: int) -> None:
        for index in range(start, end):
            if chars[index] not in "\r\n":
                chars[index] = " "

    index = 0
    while index < len(text):
        if text.startswith("//", index):
            end = text.find("\n", index)
            if end < 0:
                end = len(text)
            blank(index, end)
            index = end
            continue
        if text.startswith("/*", index):
            depth = 1
            end = index + 2
            while end < len(text) and depth:
                if text.startswith("/*", end):
                    depth += 1
                    end += 2
                elif text.startswith("*/", end):
                    depth -= 1
                    end += 2
                else:
                    end += 1
            blank(index, end)
            index = end
            continue
        if text.startswith('"""', index):
            end = index + 3
            while end < len(text):
                if text.startswith('"""', end):
                    end += 3
                    break
                end += 1
            blank(index, end)
            index = end
            continue
        if text[index] == '"':
            end = index + 1
            while end < len(text):
                if text[end] == "\\":
                    end += 2
                elif text[end] == '"':
                    end += 1
                    break
                else:
                    end += 1
            blank(index, end)
            index = end
            continue
        index += 1
    return "".join(chars)


def matching_delimiter(text: str, start: int, opening: str, closing: str) -> int:
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return -1


def call_body(text: str, call_start: int) -> str:
    """Return the first closure body after a balanced call argument list."""
    open_paren = text.find("(", call_start)
    if open_paren < 0:
        return ""
    close_paren = matching_delimiter(text, open_paren, "(", ")")
    if close_paren < 0:
        return ""
    cursor = close_paren + 1
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor >= len(text) or text[cursor] != "{":
        return ""
    close_brace = matching_delimiter(text, cursor, "{", "}")
    return text[cursor + 1:close_brace] if close_brace >= 0 else ""


def swift_symbol_index(root: Path) -> dict[str, Path]:
    source_root = root / "shell_macos/Sources/QimingxingUI"
    symbols: dict[str, Path] = {}
    for path in source_root.rglob("*.swift"):
        if "Preview" in path.parts or "Tests" in path.parts:
            continue
        code = mask_swift_non_code(path.read_text(encoding="utf-8"))
        for match in re.finditer(r"\b(?:struct|class)\s+([A-Z]\w*)\b", code):
            symbols[match.group(1)] = path
    return symbols


def type_declaration(code: str, symbol: str) -> bool:
    pattern = rf"\b(?:struct|class)\s+{re.escape(symbol)}\b[^{{}}]*?:\s*[^{{}}]*\bView\b[^{{}}]*\{{"
    return re.search(pattern, code) is not None


def discover_mounted_pages(root: Path, symbols: dict[str, Path]) -> dict[str, set[str]]:
    """Find project view types mounted directly at detail, window, or sheet seams."""
    source_root = root / "shell_macos/Sources/QimingxingUI"
    mounted: dict[str, set[str]] = {}

    def line_at(text: str, offset: int) -> int:
        return text.count("\n", 0, offset) + 1

    def add(symbol: str, mount: str) -> None:
        path = symbols.get(symbol)
        if path is None or "Features" not in path.parts:
            return
        mounted.setdefault(symbol, set()).add(mount)

    for path in source_root.rglob("*.swift"):
        if "Preview" in path.parts or "Tests" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        code = mask_swift_non_code(path.read_text(encoding="utf-8"))

        if path.name == "WorkspaceRootView.swift":
            match = re.search(r"\bvar\s+detail\s*:\s*some\s+View\s*\{", code)
            if match:
                close = matching_delimiter(code, match.end() - 1, "{", "}")
                if close >= 0:
                    for invocation in re.finditer(r"\b([A-Z]\w*)\s*(?:\(|\{)", code[match.end():close]):
                        add(invocation.group(1), f"{relative}:{line_at(code, match.end() + invocation.start())}:WorkspaceRootView.detail")

        for match in re.finditer(r"\bNSHosting(?:Controller|View)\s*\(\s*rootView\s*:\s*([A-Z]\w*)\s*\(", code):
            add(match.group(1), f"{relative}:{line_at(code, match.start())}:rootView")

        for match in re.finditer(r"\.sheet\s*\(", code):
            body = call_body(code, match.start())
            for invocation in re.finditer(r"\b([A-Z]\w*)\s*(?:\(|\{)", body):
                add(invocation.group(1), f"{relative}:{line_at(code, match.start())}:sheet")

    return mounted


def validate_page_contracts(manifest: dict[str, Any], root: Path) -> list[str]:
    errors: list[str] = []
    pages = manifest.get("pages", [])
    if not isinstance(pages, list):
        return ["catalog.json pages must be an array"]
    symbols = swift_symbol_index(root)
    seen: set[str] = set()
    for index, page in enumerate(pages):
        label = f"pages[{index}]"
        if not isinstance(page, dict):
            errors.append(f"{label}: expected object")
            continue
        page_id = page.get("id", label)
        label = str(page_id)
        unknown_fields = set(page) - PAGE_FIELDS
        if unknown_fields:
            errors.append(f"{label}: unknown fields {sorted(unknown_fields)}")
        if page_id in seen:
            errors.append(f"{label}: duplicate id")
        seen.add(page_id)
        if not re.fullmatch(r"page\.[a-z0-9]+(?:[.-][a-z0-9]+)*", str(page_id)):
            errors.append(f"{label}: invalid page id")
        status = page.get("status")
        if status not in PAGE_STATUSES:
            errors.append(f"{label}: invalid status {status!r}")
        source = page.get("source", {})
        if isinstance(source, dict):
            unknown_source = set(source) - {"path", "symbol"}
            if unknown_source:
                errors.append(f"{label}: source has unknown fields {sorted(unknown_source)}")
        path_value = source.get("path") if isinstance(source, dict) else None
        symbol = source.get("symbol") if isinstance(source, dict) else None
        if not isinstance(path_value, str) or not path_value:
            errors.append(f"{label}: source.path is required")
            continue
        path = root / path_value
        if not path.resolve().is_relative_to(root.resolve()):
            errors.append(f"{label}: source path escapes repository: {path_value}")
            continue
        if not path.is_file():
            errors.append(f"{label}: source does not exist: {path_value}")
            continue
        if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z]\w*", symbol):
            errors.append(f"{label}: source.symbol must be one exact type name")
            continue
        code = mask_swift_non_code(path.read_text(encoding="utf-8"))
        if not type_declaration(code, symbol):
            errors.append(f"{label}: source.symbol is not a View type: {symbol}")
        frameworks = page.get("requiredFrameworks", [])
        if not isinstance(frameworks, list) or any(not isinstance(item, str) for item in frameworks):
            errors.append(f"{label}: requiredFrameworks must be an array of symbols")
            frameworks = []
        if len(frameworks) != len(set(frameworks)):
            errors.append(f"{label}: requiredFrameworks must be unique")
        if status == "reference" and not frameworks:
            errors.append(f"{label}: reference pages require requiredFrameworks")
        for framework in frameworks:
            if framework not in FRAMEWORK_SYMBOLS:
                errors.append(f"{label}: unknown framework symbol {framework}")
        if status in {"migrating", "custom-shell"}:
            if not str(page.get("reason", "")).strip():
                errors.append(f"{label}: {status} pages require a reason")
        if status == "migrating":
            expires = page.get("expiresAt", "")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(expires)):
                errors.append(f"{label}: migrating pages require expiresAt (YYYY-MM-DD)")
        entry = page.get("entryPoint", {})
        if isinstance(entry, dict):
            unknown_entry = set(entry) - {"path", "symbol"}
            if unknown_entry:
                errors.append(f"{label}: entryPoint has unknown fields {sorted(unknown_entry)}")
        if not isinstance(entry, dict) or not entry.get("path") or not entry.get("symbol"):
            errors.append(f"{label}: entryPoint path and symbol are required")
        else:
            entry_path = root / str(entry["path"])
            entry_symbol = str(entry["symbol"])
            if not re.fullmatch(r"[A-Z]\w*", entry_symbol):
                errors.append(f"{label}: entryPoint.symbol must be one exact type name")
            elif not entry_path.resolve().is_relative_to(root.resolve()):
                errors.append(f"{label}: entryPoint path escapes repository: {entry['path']}")
            elif not entry_path.is_file():
                errors.append(f"{label}: entryPoint does not exist: {entry['path']}")
            elif entry_symbol not in symbols:
                errors.append(f"{label}: entryPoint symbol not found: {entry_symbol}")
    return errors


def count_style_rules(code: str) -> dict[str, int]:
    return {rule: len(re.findall(pattern, code)) for rule, pattern in STYLE_PATTERNS.items()}


def style_rule_lines(code: str) -> dict[str, list[int]]:
    return {
        rule: [code.count("\n", 0, match.start()) + 1 for match in re.finditer(pattern, code)]
        for rule, pattern in STYLE_PATTERNS.items()
    }


def check_pages(manifest: dict[str, Any], baseline: dict[str, Any], root: Path) -> PageCheckResult:
    result = PageCheckResult()
    result.errors.extend(validate_page_contracts(manifest, root))
    if baseline.get("version") != 1 or not isinstance(baseline.get("counts"), dict):
        result.errors.append("page-baseline.json: unsupported version or counts")
        return result
    baseline_counts = baseline["counts"]
    for rule in STYLE_RULES:
        rule_counts = baseline_counts.get(rule)
        if not isinstance(rule_counts, dict):
            result.errors.append(f"page-baseline.json: counts.{rule} must be an object")
            continue
        if any(not isinstance(count, int) or count < 0 for count in rule_counts.values()):
            result.errors.append(f"page-baseline.json: counts.{rule} values must be non-negative integers")
    if result.errors:
        return result

    pages = manifest.get("pages", [])
    contracts = {
        (page["source"]["path"], page["source"]["symbol"]): page
        for page in pages
        if isinstance(page, dict)
        and isinstance(page.get("source"), dict)
        and isinstance(page["source"].get("path"), str)
        and isinstance(page["source"].get("symbol"), str)
    }
    symbols = swift_symbol_index(root)
    mounted = discover_mounted_pages(root, symbols)

    for symbol, mounts in sorted(mounted.items()):
        if not any(contract_symbol == symbol for _, contract_symbol in contracts):
            result.drifts.append(
                f"PAGE-001 {symbol}: mounted page has no page contract ({', '.join(sorted(mounts))})"
            )

    for (path_value, symbol), page in sorted(contracts.items()):
        path = root / path_value
        if not path.is_file():
            continue
        code = mask_swift_non_code(path.read_text(encoding="utf-8"))
        page_drifts: list[str] = []
        if page.get("status") == "reference":
            for framework in page.get("requiredFrameworks", []):
                if not re.search(rf"\b{re.escape(framework)}\b", code):
                    message = f"PAGE-002 {path_value}:1:{symbol}: missing required framework {framework}"
                    result.drifts.append(message)
                    page_drifts.append(message)
        counts = count_style_rules(code)
        lines = style_rule_lines(code)
        for rule in STYLE_RULES:
            current = counts[rule]
            allowed = baseline_counts.get(rule, {}).get(path_value, 0)
            if current > allowed:
                message = (
                    f"{rule} {path_value}:{lines[rule][0]}:{symbol}: {current} occurrence(s), baseline {allowed}; "
                    "use the shared QMX framework instead"
                )
                result.drifts.append(message)
                page_drifts.append(message)
            elif current < allowed:
                result.warnings.append(
                    f"{rule} {path_value}:{symbol}: baseline {allowed} -> current {current}; update page-baseline.json"
                )
        result.rows.append(("DRIFT" if page_drifts else "OK", page["id"], f"{path_value}:{symbol}"))
    return result
