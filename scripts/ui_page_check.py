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
TRANSPARENT_VIEWS = {
    "AnyView",
    "Group",
    "VStack",
    "HStack",
    "ZStack",
    "ScrollView",
    "GeometryReader",
}
NON_RENDER_MODIFIERS = (
    "onAppear", "onChange", "onReceive", "onHover", "onTapGesture", "onDrop",
    "onSubmit", "onExitCommand", "onMoveCommand", "contextMenu", "overlay",
    "background", "popover", "toolbar", "alert", "confirmationDialog",
    "task", "onKeyPress", "onContinuousClick",
)
MAX_MOUNT_DEPTH = 16
SWIFT_KEYWORDS = {
    "if", "else", "switch", "case", "default", "return", "guard", "for", "while",
    "repeat", "do", "catch", "defer", "in", "where", "as", "is", "try", "await",
    "throw", "throws", "rethrows", "some", "any", "self", "Self", "super",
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


@dataclass(frozen=True)
class TypeDecl:
    name: str
    path: str
    start: int
    end: int
    is_view: bool


@dataclass(frozen=True)
class MemberDecl:
    owner: str
    name: str
    kind: str
    path: str
    start: int
    body_start: int
    body_end: int
    signature: str


@dataclass
class SwiftIndex:
    sources: dict[str, str] = field(default_factory=dict)
    render_sources: dict[str, str] = field(default_factory=dict)
    types: dict[str, list[TypeDecl]] = field(default_factory=dict)
    extensions: dict[str, list[tuple[str, int, int]]] = field(default_factory=dict)
    members: dict[tuple[str, str], list[MemberDecl]] = field(default_factory=dict)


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


def mask_non_render_closures(text: str) -> str:
    """Blank action/lifecycle closures that cannot declare a mounted page."""
    chars = list(text)

    def blank(start: int, end: int) -> None:
        for index in range(start, end):
            if chars[index] not in "\r\n":
                chars[index] = " "

    for modifier in NON_RENDER_MODIFIERS:
        for match in re.finditer(rf"\.{modifier}\s*\(", text):
            body = call_body_range(text, match.start())
            if body:
                blank(*body)
        for match in re.finditer(rf"\.{modifier}\s*\{{", text):
            close = matching_delimiter(text, match.end() - 1, "{", "}")
            if close >= 0:
                blank(match.end() - 1, close + 1)

    for match in re.finditer(r"\bButton\s*\(", text):
        open_paren = text.find("(", match.start())
        close_paren = matching_delimiter(text, open_paren, "(", ")")
        if close_paren < 0:
            continue
        action_open = text.find("{", open_paren + 1, close_paren)
        if action_open >= 0:
            action_close = matching_delimiter(text, action_open, "{", "}")
            if action_close >= 0:
                blank(action_open, action_close + 1)

    for match in re.finditer(r"\bButton\s*\{", text):
        close = matching_delimiter(text, match.end() - 1, "{", "}")
        if close >= 0:
            blank(match.end() - 1, close + 1)

    for match in re.finditer(r"\bTask\s*\{", text):
        close = matching_delimiter(text, match.end() - 1, "{", "}")
        if close >= 0:
            blank(match.end() - 1, close + 1)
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


def call_body_range(text: str, call_start: int) -> tuple[int, int] | None:
    name = re.match(r"\.\w+", text[call_start:])
    cursor = call_start + name.end() if name else call_start
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor < len(text) and text[cursor] == "{":
        close_brace = matching_delimiter(text, cursor, "{", "}")
        return (cursor + 1, close_brace) if close_brace >= 0 else None
    open_paren = text.find("(", cursor)
    if open_paren < 0:
        return None
    close_paren = matching_delimiter(text, open_paren, "(", ")")
    if close_paren < 0:
        return None
    cursor = close_paren + 1
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor >= len(text) or text[cursor] != "{":
        return None
    close_brace = matching_delimiter(text, cursor, "{", "}")
    return (cursor + 1, close_brace) if close_brace >= 0 else None


def call_body(text: str, call_start: int) -> str:
    """Return the first closure body after a balanced call argument list."""
    body = call_body_range(text, call_start)
    return text[body[0]:body[1]] if body else ""


def _direct_members(
    code: str, path: str, owner: str, body_start: int, body_end: int,
) -> list[MemberDecl]:
    members: list[MemberDecl] = []
    pattern = re.compile(r"\b(var|func)\s+([a-z]\w*)\b")
    for match in pattern.finditer(code, body_start, body_end):
        depth = 0
        for index in range(body_start, match.start()):
            if code[index] == "{":
                depth += 1
            elif code[index] == "}":
                depth -= 1
        if depth != 0:
            continue
        cursor = match.end()
        if match.group(1) == "func":
            open_paren = code.find("(", cursor, body_end)
            if open_paren < 0:
                continue
            close_paren = matching_delimiter(code, open_paren, "(", ")")
            if close_paren < 0:
                continue
            cursor = close_paren + 1
        else:
            line_end = code.find("\n", cursor, body_end)
            if line_end < 0:
                line_end = body_end
            next_brace = code.find("{", cursor, body_end)
            next_equals = code.find("=", cursor, line_end)
            if next_brace < 0 or next_brace > line_end:
                # Stored properties have no same-line computed body. Without
                # this guard the scanner attributes the next View's braces to a
                # @State property and expands an exponential false mount graph.
                continue
            if next_equals >= 0 and next_equals < next_brace:
                continue
        body_open = code.find("{", cursor, body_end)
        if body_open < 0:
            continue
        body_close = matching_delimiter(code, body_open, "{", "}")
        if body_close < 0:
            continue
        members.append(MemberDecl(
            owner=owner,
            name=match.group(2),
            kind=match.group(1),
            path=path,
            start=match.start(),
            body_start=body_open + 1,
            body_end=body_close,
            signature=code[match.start():body_open],
        ))
    return members


def build_swift_index(root: Path) -> SwiftIndex:
    index = SwiftIndex()
    source_root = root / "shell_macos/Sources/QimingxingUI"
    for path in source_root.rglob("*.swift"):
        if "Preview" in path.parts or "Tests" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        code = mask_swift_non_code(path.read_text(encoding="utf-8"))
        index.sources[relative] = code
        index.render_sources[relative] = mask_non_render_closures(code)

        for match in re.finditer(r"\b(?:struct|class)\s+([A-Z]\w*)\b[^{}]*\{", code):
            body_open = code.find("{", match.start(), match.end())
            body_close = matching_delimiter(code, body_open, "{", "}")
            if body_close < 0:
                continue
            header = code[match.start():body_open]
            declaration = TypeDecl(
                name=match.group(1),
                path=relative,
                start=match.start(),
                end=body_close + 1,
                is_view=re.search(r":\s*[^{}]*\bView\b", header) is not None,
            )
            index.types.setdefault(declaration.name, []).append(declaration)
            for member in _direct_members(code, relative, declaration.name, body_open + 1, body_close):
                index.members.setdefault((declaration.name, member.name), []).append(member)

        for match in re.finditer(r"\bextension\s+([A-Z]\w*)\b[^{}]*\{", code):
            body_open = code.find("{", match.start(), match.end())
            body_close = matching_delimiter(code, body_open, "{", "}")
            if body_close < 0:
                continue
            owner = match.group(1)
            index.extensions.setdefault(owner, []).append((relative, match.start(), body_close + 1))
            for member in _direct_members(code, relative, owner, body_open + 1, body_close):
                index.members.setdefault((owner, member.name), []).append(member)
    return index


def swift_symbol_index(root: Path) -> dict[str, Path]:
    index = build_swift_index(root)
    return {name: root / declarations[0].path for name, declarations in index.types.items()}


def type_declaration(code: str, symbol: str) -> bool:
    pattern = rf"\b(?:struct|class)\s+{re.escape(symbol)}\b[^{{}}]*?:\s*[^{{}}]*\bView\b[^{{}}]*\{{"
    return re.search(pattern, code) is not None


def _line_at(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _invocation_span(code: str, identifier_end: int) -> tuple[int, int, int] | None:
    cursor = identifier_end
    while cursor < len(code) and code[cursor].isspace():
        cursor += 1
    if cursor >= len(code) or code[cursor] not in "({":
        return None
    opening = code[cursor]
    closing = ")" if opening == "(" else "}"
    close = matching_delimiter(code, cursor, opening, closing)
    if close < 0:
        return None
    inner_start = cursor + 1
    inner_end = close
    end = close + 1
    if opening == "(":
        cursor = end
        while cursor < len(code) and code[cursor].isspace():
            cursor += 1
        if cursor < len(code) and code[cursor] == "{":
            trailing_close = matching_delimiter(code, cursor, "{", "}")
            if trailing_close >= 0:
                inner_start = cursor + 1
                inner_end = trailing_close
                end = trailing_close + 1
    return inner_start, inner_end, end


def _argument_count(expression: str) -> int:
    depth = 0
    count = 0
    has_text = False
    for char in expression:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            count += 1
            has_text = False
        elif not char.isspace():
            has_text = True
    return count + (1 if has_text else 0)


def _parameter_count(signature: str) -> int | None:
    open_paren = signature.find("(")
    if open_paren < 0:
        return None
    close_paren = matching_delimiter(signature, open_paren, "(", ")")
    if close_paren < 0:
        return None
    return _argument_count(signature[open_paren + 1:close_paren])


def _looks_like_page(symbol: str) -> bool:
    return symbol.endswith((
        "PageView", "Page", "Pane", "RootView", "CenterView", "Sheet", "EditorView", "HubView",
    ))


def _owner_at(index: SwiftIndex, path: str, offset: int) -> str | None:
    for declarations in index.types.values():
        for declaration in declarations:
            if declaration.path == path and declaration.start <= offset < declaration.end:
                return declaration.name
    for owner, spans in index.extensions.items():
        for span_path, start, end in spans:
            if span_path == path and start <= offset < end:
                return owner
    return None


def _enclosing_member(index: SwiftIndex, path: str, offset: int) -> MemberDecl | None:
    candidates = [
        member
        for members in index.members.values()
        for member in members
        if member.path == path and member.body_start <= offset < member.body_end
    ]
    return min(candidates, key=lambda member: member.body_end - member.body_start) if candidates else None


def _labeled_argument_range(code: str, call_start: int, label: str) -> tuple[int, int] | None:
    open_paren = code.find("(", call_start)
    if open_paren < 0:
        return None
    close_paren = matching_delimiter(code, open_paren, "(", ")")
    if close_paren < 0:
        return None
    match = re.search(rf"\b{re.escape(label)}\s*:\s*", code[open_paren + 1:close_paren])
    if not match:
        return None
    start = open_paren + 1 + match.end()
    depth = 0
    for index in range(start, close_paren):
        char = code[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == "," and depth == 0:
            return start, index
    return start, close_paren


def _assignment_expressions(code: str, scope_start: int, scope_end: int, name: str) -> list[tuple[int, int]]:
    expressions: list[tuple[int, int]] = []
    patterns = [
        re.compile(rf"\b(?:let|var)\s+{re.escape(name)}\s*=(?!=)"),
        re.compile(rf"\b{re.escape(name)}\s*=(?!=)"),
    ]
    for pattern in patterns:
        for match in pattern.finditer(code, scope_start, scope_end):
            start = match.end()
            end = code.find("\n", start, scope_end)
            if end < 0:
                end = scope_end
            expressions.append((start, end))
    return expressions


def _scan_render(
    index: SwiftIndex,
    path: str,
    start: int,
    end: int,
    owner: str | None,
    chain: list[str],
    active: set[tuple[str, str, str, int]],
    depth: int,
    mounted: dict[str, set[str]],
    resolved: set[str],
    depth_warnings: set[str],
    *,
    indirect: bool,
) -> None:
    if depth > MAX_MOUNT_DEPTH:
        depth_warnings.add(" -> ".join(chain))
        return
    code = index.render_sources[path]
    identifier = re.compile(r"\b([A-Za-z_]\w*)\b")
    cursor = start
    while cursor < end:
        match = identifier.search(code, cursor, end)
        if not match:
            return
        name = match.group(1)
        is_member_access = match.start() > 0 and code[match.start() - 1] == "."
        span = None if name in SWIFT_KEYWORDS or is_member_access else _invocation_span(code, match.end())
        if span is not None and name[0].islower():
            call_prefix = code[match.end():span[0]].lstrip()
            has_function_member = any(
                member.kind == "func" for member in index.members.get((owner, name), [])
            ) if owner else False
            if call_prefix.startswith("{") and not has_function_member:
                span = None
        if span is None:
            if name[0].islower() and owner and name not in SWIFT_KEYWORDS and not is_member_access:
                for member in index.members.get((owner, name), []):
                    _resolve_member(
                        index, member, chain, active, depth, mounted, resolved,
                        depth_warnings, indirect=indirect,
                    )
            cursor = match.end()
            continue

        inner_start, inner_end, invocation_end = span
        if name in TRANSPARENT_VIEWS:
            _scan_render(
                index, path, inner_start, inner_end, owner, chain, active,
                depth + 1, mounted, resolved, depth_warnings, indirect=indirect,
            )
        elif name[0].isupper():
            declarations = [
                declaration for declaration in index.types.get(name, [])
                if declaration.is_view and "Features" in Path(declaration.path).parts
            ]
            if declarations and (not indirect or _looks_like_page(name)):
                declaration = declarations[0]
                location = (
                    f"{declaration.path}:"
                    f"{_line_at(index.sources[declaration.path], declaration.start)}:{name}"
                )
                mounted.setdefault(name, set()).add(" -> ".join(chain + [location]))
        elif owner:
            call_count = _argument_count(code[inner_start:inner_end])
            candidates = []
            for member in index.members.get((owner, name), []):
                if member.kind == "var":
                    candidates.append(member)
                    continue
                parameter_count = _parameter_count(member.signature)
                if parameter_count is not None and call_count <= parameter_count:
                    candidates.append(member)
            for member in candidates:
                _resolve_member(
                    index, member, chain, active, depth, mounted, resolved,
                    depth_warnings, indirect=True,
                )
        cursor = invocation_end


def _resolve_member(
    index: SwiftIndex,
    member: MemberDecl,
    chain: list[str],
    active: set[tuple[str, str, str, int]],
    depth: int,
    mounted: dict[str, set[str]],
    resolved: set[str],
    depth_warnings: set[str],
    *,
    indirect: bool,
) -> None:
    key = (member.path, member.owner, member.name, member.start)
    if key in active:
        return
    code = index.render_sources[member.path]
    location = f"{member.path}:{_line_at(code, member.start)}:{member.name}"
    resolved.add(member.name)
    next_active = set(active)
    next_active.add(key)
    _scan_render(
        index, member.path, member.body_start, member.body_end, member.owner,
        chain + [location], next_active, depth + 1, mounted, resolved,
        depth_warnings, indirect=indirect,
    )


def _normalize_expression(expression: str, limit: int = 160) -> str:
    normalized = re.sub(r"\s+", " ", expression).strip()
    return normalized if len(normalized) <= limit else normalized[:limit - 1] + "…"


def _unknown_render_calls(expression: str, resolved: set[str]) -> list[str]:
    calls: list[str] = []
    for match in re.finditer(r"\b([a-z]\w*)\s*\(", expression):
        name = match.group(1)
        if name in SWIFT_KEYWORDS or name == "content" or name in resolved:
            continue
        if match.start() > 0 and expression[match.start() - 1] == ".":
            continue
        calls.append(name)
    return calls


def _mount_warning(
    path: str, line: int, seam: str, reason: str, expression: str, hint: str,
) -> str:
    return (
        f"PAGE-003 {path}:{line}: reason={reason} seam={seam} "
        f"unresolved={_normalize_expression(expression) or '<unknown>'} hint={hint}"
    )


def _explicit_sheet_content(code: str, call_start: int) -> tuple[tuple[int, int] | None, str]:
    argument = _labeled_argument_range(code, call_start, "content")
    if not argument:
        return None, ""
    start, end = argument
    cursor = start
    while cursor < end and code[cursor].isspace():
        cursor += 1
    if cursor < end and code[cursor] == "{":
        close = matching_delimiter(code, cursor, "{", "}")
        if close >= 0:
            return (cursor + 1, close), code[start:end]
    return None, code[start:end]


def discover_mount_diagnostics(
    root: Path, symbols: dict[str, Path],
) -> tuple[dict[str, set[str]], list[str]]:
    """Find mounted pages and report real seams that could not be classified."""
    index = build_swift_index(root)
    mounted: dict[str, set[str]] = {}
    unresolved: set[str] = set()
    hints = {
        "dynamic-factory": "register the page or expose a statically resolvable ViewBuilder",
        "cross-scope-root": "assign the root in the hosting function or register the page contract",
        "unresolved-identifier": "replace the dynamic identifier with a concrete mounted View",
        "anyview-generic": "use AnyView(ConcretePageView(...)) or register the page contract",
        "sheet-explicit-content": "use a trailing sheet closure or register the dynamic sheet page",
        "mount-depth-exceeded": "flatten the mount wrapper or register the page contract",
    }

    def scan_seam(
        path: str, start: int, end: int, owner: str | None, seam: str,
        expression: str, *, indirect: bool = False, line: int = 1,
    ) -> None:
        local_mounted: dict[str, set[str]] = {}
        resolved: set[str] = set()
        depth_warnings: set[str] = set()
        _scan_render(
            index, path, start, end, owner, [seam], set(), 0,
            local_mounted, resolved, depth_warnings, indirect=indirect,
        )
        for symbol, chains in local_mounted.items():
            mounted.setdefault(symbol, set()).update(chains)
        if local_mounted or "Features" not in Path(path).parts:
            return
        reason = None
        if depth_warnings:
            reason = "mount-depth-exceeded"
        elif re.search(r"\bAnyView\s*<", expression):
            reason = "anyview-generic"
        elif _unknown_render_calls(expression, resolved):
            reason = "dynamic-factory"
        elif re.fullmatch(r"[a-z]\w*", expression.strip()) and expression.strip() not in resolved:
            reason = "unresolved-identifier"
        if reason:
            unresolved.add(_mount_warning(path, line, seam, reason, expression, hints[reason]))

    for member in index.members.get(("WorkspaceRootView", "detail"), []):
        code = index.render_sources[member.path]
        seam = f"{member.path}:{_line_at(code, member.start)}:WorkspaceRootView.detail"
        scan_seam(
            member.path, member.body_start, member.body_end, "WorkspaceRootView", seam,
            code[member.body_start:member.body_end], line=_line_at(code, member.start),
        )

    hosting_pattern = re.compile(r"\bNSHosting(?:Controller|View)\s*\(")
    for path, code in index.sources.items():
        for match in hosting_pattern.finditer(code):
            expression_range = _labeled_argument_range(code, match.start(), "rootView")
            if not expression_range:
                continue
            seam = f"{path}:{_line_at(code, match.start())}:rootView"
            owner = _owner_at(index, path, match.start())
            start, end = expression_range
            stripped = code[start:end].strip()
            if re.fullmatch(r"[a-z]\w*", stripped):
                member = _enclosing_member(index, path, match.start())
                scope_start = member.body_start if member else 0
                assignments = _assignment_expressions(code, scope_start, match.start(), stripped)
                if not assignments and "Features" in Path(path).parts:
                    unresolved.add(_mount_warning(
                        path, _line_at(code, match.start()), "rootView", "cross-scope-root",
                        stripped, hints["cross-scope-root"],
                    ))
                for assignment_start, assignment_end in assignments:
                    local = f"{path}:{_line_at(code, assignment_start)}:local {stripped}"
                    scan_seam(
                        path, assignment_start, assignment_end, owner, f"{seam} -> {local}",
                        code[assignment_start:assignment_end], line=_line_at(code, assignment_start),
                    )
            else:
                scan_seam(
                    path, start, end, owner, seam, stripped,
                    line=_line_at(code, match.start()),
                )

        for match in re.finditer(r"\.sheet\s*(?=[({])", code):
            seam = f"{path}:{_line_at(code, match.start())}:sheet"
            owner = _owner_at(index, path, match.start())
            body = call_body_range(code, match.start())
            if body:
                scan_seam(
                    path, body[0], body[1], owner, seam, code[body[0]:body[1]],
                    line=_line_at(code, match.start()),
                )
                continue
            explicit_body, explicit_expression = _explicit_sheet_content(code, match.start())
            if explicit_body:
                scan_seam(
                    path, explicit_body[0], explicit_body[1], owner, seam,
                    explicit_expression, line=_line_at(code, match.start()),
                )
            elif "Features" in Path(path).parts:
                unresolved.add(_mount_warning(
                    path, _line_at(code, match.start()), "sheet", "sheet-explicit-content",
                    explicit_expression, hints["sheet-explicit-content"],
                ))
    return mounted, sorted(unresolved)


def discover_mounted_pages(root: Path, symbols: dict[str, Path]) -> dict[str, set[str]]:
    """Find project pages mounted directly or through bounded ViewBuilder aliases."""
    mounted, _ = discover_mount_diagnostics(root, symbols)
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
    mounted, unresolved = discover_mount_diagnostics(root, symbols)
    result.warnings.extend(unresolved)

    for symbol, mounts in sorted(mounted.items()):
        if not any(contract_symbol == symbol for _, contract_symbol in contracts):
            result.drifts.append(
                f"PAGE-001 {symbol}: mounted page has no page contract ({' | '.join(sorted(mounts))})"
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
