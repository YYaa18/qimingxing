import Foundation
import SwiftUI

/// Fast, zero-dependency multi-language syntax highlighter for code fences in
/// conversations and cards. Produces theme-calibrated `AttributedString` values
/// cached by `(isDark, language, code)` so streaming & scrolling stay 60fps.
@MainActor
enum QMXCodeSyntaxHighlighter {
    private final class Box: NSObject {
        let value: AttributedString
        init(_ value: AttributedString) { self.value = value }
    }

    private static let cache: NSCache<NSString, Box> = {
        let c = NSCache<NSString, Box>()
        c.countLimit = 96
        return c
    }()

    private struct Palette {
        let plain: Color
        let comment: Color
        let string: Color
        let keyword: Color
        let type: Color
        let number: Color
        let property: Color
        let function: Color
        let diffAdd: Color
        let diffDel: Color
        let diffHunk: Color

        private static func rgb(_ hex: UInt32) -> Color {
            Color(
                red: Double((hex >> 16) & 0xFF) / 255.0,
                green: Double((hex >> 8) & 0xFF) / 255.0,
                blue: Double(hex & 0xFF) / 255.0
            )
        }

        static func forScheme(isDark: Bool) -> Palette {
            if isDark {
                return Palette(
                    plain: rgb(0xE6EDF3),
                    comment: rgb(0x7D8590),
                    string: rgb(0x7EE787),
                    keyword: rgb(0xFF7B72),
                    type: rgb(0x79C0FF),
                    number: rgb(0xD2A8FF),
                    property: rgb(0xA5D6FF),
                    function: rgb(0xD2A8FF),
                    diffAdd: rgb(0x7EE787),
                    diffDel: rgb(0xFF7B72),
                    diffHunk: rgb(0x79C0FF)
                )
            } else {
                return Palette(
                    plain: rgb(0x1F2328),
                    comment: rgb(0x6E7781),
                    string: rgb(0x0A6B4A),
                    keyword: rgb(0xB4235A),
                    type: rgb(0x1D4ED8),
                    number: rgb(0xB45309),
                    property: rgb(0x0F5E7A),
                    function: rgb(0x6D28D9),
                    diffAdd: rgb(0x116329),
                    diffDel: rgb(0xB91C1C),
                    diffHunk: rgb(0x1D4ED8)
                )
            }
        }
    }

    private enum LangFamily {
        case diff
        case html
        case css
        case json
        case yaml
        case sql
        case shell
        case python
        case swift
        case js
        case cLike
        case generic
    }

    static func highlight(_ code: String, language: String, isDark: Bool) -> AttributedString {
        guard !code.isEmpty else { return AttributedString(" ") }
        let normLang = normalizeLanguage(language)
        let cacheKey = "\(isDark ? "d" : "l")|\(normLang)|\(code)" as NSString
        if let hit = cache.object(forKey: cacheKey) {
            return hit.value
        }

        let palette = Palette.forScheme(isDark: isDark)
        let family = detectFamily(normLang, code: code)
        let result: AttributedString
        switch family {
        case .diff:
            result = highlightDiff(code, palette: palette)
        case .html:
            result = highlightHTML(code, palette: palette)
        case .css:
            result = highlightCSS(code, palette: palette)
        case .json:
            result = highlightJSON(code, palette: palette)
        case .yaml:
            result = highlightYAML(code, palette: palette)
        default:
            result = highlightCode(code, family: family, palette: palette)
        }

        cache.setObject(Box(result), forKey: cacheKey)
        return result
    }

    static func displayLanguageName(_ language: String) -> String {
        let norm = normalizeLanguage(language)
        switch norm {
        case "": return "text"
        case "js": return "javascript"
        case "ts": return "typescript"
        case "py": return "python"
        case "sh": return "bash"
        case "yml": return "yaml"
        case "rs": return "rust"
        case "kt": return "kotlin"
        case "rb": return "ruby"
        case "md": return "markdown"
        default: return norm
        }
    }

    private static func normalizeLanguage(_ raw: String) -> String {
        raw.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .components(separatedBy: .whitespaces)
            .first ?? ""
    }

    private static func detectFamily(_ lang: String, code: String) -> LangFamily {
        switch lang {
        case "diff", "patch":
            return .diff
        case "html", "htm", "xml", "svg", "xhtml":
            return .html
        case "css", "scss", "sass", "less":
            return .css
        case "json", "jsonc", "jsonl":
            return .json
        case "yaml", "yml", "toml", "ini":
            return .yaml
        case "sql", "sqlite", "postgres", "postgresql", "mysql":
            return .sql
        case "bash", "sh", "zsh", "shell", "console", "terminal":
            return .shell
        case "python", "py", "py3":
            return .python
        case "swift":
            return .swift
        case "javascript", "js", "jsx", "typescript", "ts", "tsx", "mjs", "cjs":
            return .js
        case "c", "h", "cpp", "c++", "cc", "cxx", "hpp", "objc", "objective-c", "m", "mm",
             "java", "kotlin", "kt", "go", "golang", "rust", "rs", "csharp", "cs", "php", "dart":
            return .cLike
        case "":
            let trimmed = code.trimmingCharacters(in: .whitespacesAndNewlines)
            if (trimmed.hasPrefix("{") && trimmed.hasSuffix("}")) || (trimmed.hasPrefix("[") && trimmed.hasSuffix("]")) {
                if trimmed.contains("\":") { return .json }
            }
            if trimmed.hasPrefix("<!DOCTYPE") || trimmed.hasPrefix("<html") || trimmed.hasPrefix("<div") {
                return .html
            }
            if trimmed.hasPrefix("def ") || trimmed.hasPrefix("import ") || trimmed.contains("\ndef ") {
                return .python
            }
            if trimmed.hasPrefix("func ") || trimmed.contains("struct ") && trimmed.contains(": View") {
                return .swift
            }
            return .generic
        default:
            return .generic
        }
    }

    // MARK: - Helpers

    private static func appendSegment(
        _ out: inout AttributedString,
        _ text: Substring,
        color: Color,
        italic: Bool = false
    ) {
        guard !text.isEmpty else { return }
        var seg = AttributedString(String(text))
        seg.foregroundColor = color
        if italic {
            seg.inlinePresentationIntent = .emphasized
        }
        out.append(seg)
    }

    private static func isIdentStart(_ ch: Character) -> Bool {
        ch.isLetter || ch == "_" || ch == "$"
    }

    private static func isIdentContinue(_ ch: Character) -> Bool {
        ch.isLetter || ch.isNumber || ch == "_" || ch == "$"
    }

    private static func isHexDigit(_ ch: Character) -> Bool {
        ch.isNumber || ("a"..."f").contains(ch) || ("A"..."F").contains(ch)
    }

    private static func nextNonSpaceChar(in str: String, from index: String.Index) -> Character? {
        var i = index
        while i < str.endIndex {
            let ch = str[i]
            if ch != " " && ch != "\t" {
                return ch
            }
            i = str.index(after: i)
        }
        return nil
    }

    // MARK: - Diff

    private static func highlightDiff(_ code: String, palette: Palette) -> AttributedString {
        var out = AttributedString()
        let lines = code.split(separator: "\n", omittingEmptySubsequences: false)
        for (idx, line) in lines.enumerated() {
            let color: Color
            if line.hasPrefix("+++") || line.hasPrefix("---") || line.hasPrefix("diff ") || line.hasPrefix("index ") {
                color = palette.comment
            } else if line.hasPrefix("@@") {
                color = palette.diffHunk
            } else if line.hasPrefix("+") {
                color = palette.diffAdd
            } else if line.hasPrefix("-") {
                color = palette.diffDel
            } else {
                color = palette.plain
            }
            appendSegment(&out, line, color: color)
            if idx + 1 < lines.count {
                appendSegment(&out, "\n"[...], color: palette.plain)
            }
        }
        return out
    }

    // MARK: - JSON

    private static func highlightJSON(_ code: String, palette: Palette) -> AttributedString {
        var out = AttributedString()
        var i = code.startIndex
        var plainStart = i

        func flushPlain(upTo end: String.Index) {
            if plainStart < end {
                appendSegment(&out, code[plainStart..<end], color: palette.plain)
            }
        }

        while i < code.endIndex {
            let ch = code[i]

            if ch == "/" {
                let next = code.index(after: i)
                if next < code.endIndex && code[next] == "/" {
                    flushPlain(upTo: i)
                    let start = i
                    while i < code.endIndex && code[i] != "\n" {
                        i = code.index(after: i)
                    }
                    appendSegment(&out, code[start..<i], color: palette.comment, italic: true)
                    plainStart = i
                    continue
                }
            }

            if ch == "\"" {
                flushPlain(upTo: i)
                let start = i
                i = code.index(after: i)
                var escaped = false
                while i < code.endIndex {
                    let c = code[i]
                    i = code.index(after: i)
                    if escaped {
                        escaped = false
                    } else if c == "\\" {
                        escaped = true
                    } else if c == "\"" {
                        break
                    }
                }
                let isKey = nextNonSpaceChar(in: code, from: i) == ":"
                appendSegment(&out, code[start..<i], color: isKey ? palette.property : palette.string)
                plainStart = i
                continue
            }

            if ch.isNumber || (ch == "-" && code.index(after: i) < code.endIndex && code[code.index(after: i)].isNumber) {
                flushPlain(upTo: i)
                let start = i
                i = code.index(after: i)
                while i < code.endIndex {
                    let c = code[i]
                    if c.isNumber || c == "." || c == "e" || c == "E" || c == "+" || c == "-" {
                        i = code.index(after: i)
                    } else {
                        break
                    }
                }
                appendSegment(&out, code[start..<i], color: palette.number)
                plainStart = i
                continue
            }

            if ch.isLetter {
                flushPlain(upTo: i)
                let start = i
                while i < code.endIndex && code[i].isLetter {
                    i = code.index(after: i)
                }
                let word = code[start..<i]
                let color = (word == "true" || word == "false" || word == "null") ? palette.keyword : palette.plain
                appendSegment(&out, word, color: color)
                plainStart = i
                continue
            }

            i = code.index(after: i)
        }
        flushPlain(upTo: code.endIndex)
        return out
    }

    // MARK: - YAML / TOML

    private static func highlightYAML(_ code: String, palette: Palette) -> AttributedString {
        var out = AttributedString()
        let lines = code.split(separator: "\n", omittingEmptySubsequences: false)
        for (idx, lineSub) in lines.enumerated() {
            let line = String(lineSub)
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("#") {
                appendSegment(&out, line[...], color: palette.comment, italic: true)
            } else if let colonIdx = line.firstIndex(of: ":"),
                      !trimmed.hasPrefix("\"") && !trimmed.hasPrefix("'") {
                let keyPart = line[..<colonIdx]
                let rest = line[colonIdx...]
                appendSegment(&out, keyPart, color: palette.property)
                out.append(highlightCode(String(rest), family: .python, palette: palette))
            } else {
                out.append(highlightCode(line, family: .python, palette: palette))
            }
            if idx + 1 < lines.count {
                appendSegment(&out, "\n"[...], color: palette.plain)
            }
        }
        return out
    }

    // MARK: - HTML / XML

    private static func highlightHTML(_ code: String, palette: Palette) -> AttributedString {
        var out = AttributedString()
        var i = code.startIndex
        var plainStart = i

        func flushPlain(upTo end: String.Index) {
            if plainStart < end {
                appendSegment(&out, code[plainStart..<end], color: palette.plain)
            }
        }

        while i < code.endIndex {
            if code[i] == "<" {
                flushPlain(upTo: i)
                if code[i...].hasPrefix("<!--") {
                    let start = i
                    if let endRange = code.range(of: "-->", range: code.index(i, offsetBy: 4)..<code.endIndex) {
                        i = endRange.upperBound
                    } else {
                        i = code.endIndex
                    }
                    appendSegment(&out, code[start..<i], color: palette.comment, italic: true)
                    plainStart = i
                    continue
                }
                // Tag opening: < or </ or <!
                var tagEnd = code.index(after: i)
                if tagEnd < code.endIndex && (code[tagEnd] == "/" || code[tagEnd] == "!" || code[tagEnd] == "?") {
                    tagEnd = code.index(after: tagEnd)
                }
                appendSegment(&out, code[i..<tagEnd], color: palette.plain)
                i = tagEnd
                // Tag name
                let nameStart = i
                while i < code.endIndex && (code[i].isLetter || code[i].isNumber || code[i] == "-" || code[i] == ":") {
                    i = code.index(after: i)
                }
                appendSegment(&out, code[nameStart..<i], color: palette.keyword)

                // Attributes until '>'
                while i < code.endIndex && code[i] != ">" {
                    let c = code[i]
                    if c == "\"" || c == "'" {
                        let q = c
                        let s = i
                        i = code.index(after: i)
                        while i < code.endIndex && code[i] != q {
                            i = code.index(after: i)
                        }
                        if i < code.endIndex { i = code.index(after: i) }
                        appendSegment(&out, code[s..<i], color: palette.string)
                    } else if c.isLetter || c == "-" || c == "@" || c == ":" {
                        let s = i
                        while i < code.endIndex && (code[i].isLetter || code[i].isNumber || code[i] == "-" || code[i] == "_" || code[i] == ":" || code[i] == "@" || code[i] == ".") {
                            i = code.index(after: i)
                        }
                        appendSegment(&out, code[s..<i], color: palette.property)
                    } else {
                        let next = code.index(after: i)
                        appendSegment(&out, code[i..<next], color: palette.plain)
                        i = next
                    }
                }
                if i < code.endIndex && code[i] == ">" {
                    let next = code.index(after: i)
                    appendSegment(&out, code[i..<next], color: palette.plain)
                    i = next
                }
                plainStart = i
                continue
            }
            i = code.index(after: i)
        }
        flushPlain(upTo: code.endIndex)
        return out
    }

    // MARK: - CSS

    private static func highlightCSS(_ code: String, palette: Palette) -> AttributedString {
        var out = AttributedString()
        var i = code.startIndex
        var plainStart = i
        var insideBlock = false

        func flushPlain(upTo end: String.Index) {
            if plainStart < end {
                appendSegment(&out, code[plainStart..<end], color: palette.plain)
            }
        }

        while i < code.endIndex {
            let ch = code[i]
            if ch == "{" {
                insideBlock = true
                i = code.index(after: i)
                continue
            }
            if ch == "}" {
                insideBlock = false
                i = code.index(after: i)
                continue
            }
            if ch == "/" && code[i...].hasPrefix("/*") {
                flushPlain(upTo: i)
                let start = i
                if let endRange = code.range(of: "*/", range: code.index(i, offsetBy: 2)..<code.endIndex) {
                    i = endRange.upperBound
                } else {
                    i = code.endIndex
                }
                appendSegment(&out, code[start..<i], color: palette.comment, italic: true)
                plainStart = i
                continue
            }
            if ch == "\"" || ch == "'" {
                flushPlain(upTo: i)
                let q = ch
                let start = i
                i = code.index(after: i)
                while i < code.endIndex && code[i] != q {
                    if code[i] == "\\" {
                        i = code.index(after: i)
                    }
                    if i < code.endIndex { i = code.index(after: i) }
                }
                if i < code.endIndex { i = code.index(after: i) }
                appendSegment(&out, code[start..<i], color: palette.string)
                plainStart = i
                continue
            }
            if ch == "#" {
                let next = code.index(after: i)
                if next < code.endIndex && isHexDigit(code[next]) {
                    flushPlain(upTo: i)
                    let start = i
                    i = next
                    while i < code.endIndex && isHexDigit(code[i]) {
                        i = code.index(after: i)
                    }
                    appendSegment(&out, code[start..<i], color: palette.number)
                    plainStart = i
                    continue
                }
            }
            if ch == "@" {
                flushPlain(upTo: i)
                let start = i
                i = code.index(after: i)
                while i < code.endIndex && (code[i].isLetter || code[i] == "-") {
                    i = code.index(after: i)
                }
                appendSegment(&out, code[start..<i], color: palette.keyword)
                plainStart = i
                continue
            }
            if ch.isNumber {
                flushPlain(upTo: i)
                let start = i
                while i < code.endIndex && (code[i].isNumber || code[i] == "." || code[i].isLetter || code[i] == "%") {
                    i = code.index(after: i)
                }
                appendSegment(&out, code[start..<i], color: palette.number)
                plainStart = i
                continue
            }
            if ch.isLetter || ch == "-" {
                flushPlain(upTo: i)
                let start = i
                while i < code.endIndex && (code[i].isLetter || code[i].isNumber || code[i] == "-" || code[i] == "_") {
                    i = code.index(after: i)
                }
                let nextChar = nextNonSpaceChar(in: code, from: i)
                let color: Color
                if insideBlock && nextChar == ":" {
                    color = palette.property
                } else if !insideBlock {
                    color = palette.type
                } else if nextChar == "(" {
                    color = palette.function
                } else {
                    color = palette.plain
                }
                appendSegment(&out, code[start..<i], color: color)
                plainStart = i
                continue
            }
            i = code.index(after: i)
        }
        flushPlain(upTo: code.endIndex)
        return out
    }

    // MARK: - General Programming Languages

    private static func highlightCode(
        _ code: String,
        family: LangFamily,
        palette: Palette
    ) -> AttributedString {
        let keywords = keywordsFor(family)
        let constants = constantsFor(family)
        let supportsHashComment = (family == .python || family == .shell || family == .generic)
        let supportsSlashComment = (family != .python && family != .shell)
        let supportsDashComment = (family == .sql)
        let caseInsensitiveKeywords = (family == .sql)

        var out = AttributedString()
        var i = code.startIndex
        var plainStart = i

        func flushPlain(upTo end: String.Index) {
            if plainStart < end {
                appendSegment(&out, code[plainStart..<end], color: palette.plain)
            }
        }

        while i < code.endIndex {
            let ch = code[i]

            // 1. Comments
            if supportsSlashComment && ch == "/" {
                let next = code.index(after: i)
                if next < code.endIndex && code[next] == "/" {
                    flushPlain(upTo: i)
                    let start = i
                    while i < code.endIndex && code[i] != "\n" {
                        i = code.index(after: i)
                    }
                    appendSegment(&out, code[start..<i], color: palette.comment, italic: true)
                    plainStart = i
                    continue
                } else if next < code.endIndex && code[next] == "*" {
                    flushPlain(upTo: i)
                    let start = i
                    let searchStart = code.index(after: next)
                    if let endRange = code.range(of: "*/", range: searchStart..<code.endIndex) {
                        i = endRange.upperBound
                    } else {
                        i = code.endIndex
                    }
                    appendSegment(&out, code[start..<i], color: palette.comment, italic: true)
                    plainStart = i
                    continue
                }
            }

            if supportsHashComment && ch == "#" {
                flushPlain(upTo: i)
                let start = i
                while i < code.endIndex && code[i] != "\n" {
                    i = code.index(after: i)
                }
                appendSegment(&out, code[start..<i], color: palette.comment, italic: true)
                plainStart = i
                continue
            }

            if supportsDashComment && ch == "-" {
                let next = code.index(after: i)
                if next < code.endIndex && code[next] == "-" {
                    flushPlain(upTo: i)
                    let start = i
                    while i < code.endIndex && code[i] != "\n" {
                        i = code.index(after: i)
                    }
                    appendSegment(&out, code[start..<i], color: palette.comment, italic: true)
                    plainStart = i
                    continue
                }
            }

            // 2. Strings ("...", '...', `...`, """...""")
            if ch == "\"" || ch == "'" || (ch == "`" && (family == .js || family == .shell || family == .cLike || family == .generic)) {
                flushPlain(upTo: i)
                let start = i
                let triple = String(repeating: String(ch), count: 3)
                if (ch == "\"" || ch == "'") && code[i...].hasPrefix(triple) {
                    let searchStart = code.index(i, offsetBy: 3)
                    if let endRange = code.range(of: triple, range: searchStart..<code.endIndex) {
                        i = endRange.upperBound
                    } else {
                        i = code.endIndex
                    }
                } else {
                    let quote = ch
                    i = code.index(after: i)
                    var escaped = false
                    while i < code.endIndex {
                        let c = code[i]
                        if c == "\n" && quote != "`" {
                            break
                        }
                        i = code.index(after: i)
                        if escaped {
                            escaped = false
                        } else if c == "\\" {
                            escaped = true
                        } else if c == quote {
                            break
                        }
                    }
                }
                appendSegment(&out, code[start..<i], color: palette.string)
                plainStart = i
                continue
            }

            // 3. Attributes / Decorators (@State, @staticmethod)
            if ch == "@" {
                let next = code.index(after: i)
                if next < code.endIndex && isIdentStart(code[next]) {
                    flushPlain(upTo: i)
                    let start = i
                    i = next
                    while i < code.endIndex && (isIdentContinue(code[i]) || code[i] == ".") {
                        i = code.index(after: i)
                    }
                    appendSegment(&out, code[start..<i], color: palette.property)
                    plainStart = i
                    continue
                }
            }

            // 4. Numbers (0xFF, 3.14, 1_000)
            if ch.isNumber {
                flushPlain(upTo: i)
                let start = i
                i = code.index(after: i)
                if ch == "0" && i < code.endIndex && (code[i] == "x" || code[i] == "X" || code[i] == "b" || code[i] == "B") {
                    i = code.index(after: i)
                    while i < code.endIndex && (isHexDigit(code[i]) || code[i] == "_") {
                        i = code.index(after: i)
                    }
                } else {
                    while i < code.endIndex {
                        let c = code[i]
                        if c.isNumber || c == "." || c == "_" || c == "e" || c == "E" {
                            i = code.index(after: i)
                        } else {
                            break
                        }
                    }
                }
                appendSegment(&out, code[start..<i], color: palette.number)
                plainStart = i
                continue
            }

            // 5. Identifiers: keywords, constants, types, function calls
            if isIdentStart(ch) {
                flushPlain(upTo: i)
                let start = i
                let isShellVar = (family == .shell && ch == "$")
                i = code.index(after: i)
                while i < code.endIndex && isIdentContinue(code[i]) {
                    i = code.index(after: i)
                }
                let wordSub = code[start..<i]
                let word = String(wordSub)
                let lookup = caseInsensitiveKeywords ? word.uppercased() : word

                let color: Color
                if isShellVar {
                    color = palette.property
                } else if keywords.contains(lookup) {
                    color = palette.keyword
                } else if constants.contains(word) {
                    color = palette.number
                } else if let first = word.first, first.isUppercase, word.contains(where: { $0.isLowercase }) {
                    color = palette.type
                } else if nextNonSpaceChar(in: code, from: i) == "(" {
                    color = palette.function
                } else {
                    color = palette.plain
                }
                appendSegment(&out, wordSub, color: color)
                plainStart = i
                continue
            }

            i = code.index(after: i)
        }

        flushPlain(upTo: code.endIndex)
        return out
    }

    private static func constantsFor(_ family: LangFamily) -> Set<String> {
        switch family {
        case .python:
            return ["True", "False", "None", "self", "cls"]
        case .swift:
            return ["true", "false", "nil", "self", "Self", "super"]
        case .js:
            return ["true", "false", "null", "undefined", "NaN", "Infinity", "this", "super"]
        case .sql:
            return ["TRUE", "FALSE", "NULL", "true", "false", "null"]
        default:
            return ["true", "false", "nil", "null", "None", "True", "False", "self", "this", "super"]
        }
    }

    private static func keywordsFor(_ family: LangFamily) -> Set<String> {
        switch family {
        case .swift:
            return [
                "import", "struct", "class", "enum", "protocol", "extension", "actor",
                "func", "init", "deinit", "var", "let", "static", "private", "fileprivate",
                "internal", "public", "open", "final", "override", "mutating", "nonmutating",
                "if", "else", "guard", "switch", "case", "default", "for", "in", "while",
                "repeat", "break", "continue", "return", "throw", "throws", "rethrows",
                "try", "catch", "do", "defer", "async", "await", "some", "any", "where",
                "as", "is", "typealias", "associatedtype", "inout", "weak", "unowned", "lazy"
            ]
        case .python:
            return [
                "import", "from", "as", "def", "class", "return", "yield", "lambda",
                "if", "elif", "else", "for", "in", "while", "break", "continue", "pass",
                "try", "except", "finally", "raise", "with", "assert", "del", "global",
                "nonlocal", "async", "await", "and", "or", "not", "is", "match", "case"
            ]
        case .js:
            return [
                "import", "export", "from", "default", "function", "class", "extends",
                "implements", "interface", "type", "enum", "namespace", "const", "let", "var",
                "if", "else", "switch", "case", "for", "of", "in", "while", "do", "break",
                "continue", "return", "throw", "try", "catch", "finally", "new", "delete",
                "typeof", "instanceof", "void", "async", "await", "yield", "static",
                "public", "private", "protected", "readonly", "as", "keyof"
            ]
        case .sql:
            return [
                "SELECT", "FROM", "WHERE", "INSERT", "INTO", "VALUES", "UPDATE", "SET",
                "DELETE", "CREATE", "TABLE", "INDEX", "VIEW", "DROP", "ALTER", "ADD",
                "JOIN", "INNER", "LEFT", "RIGHT", "OUTER", "ON", "GROUP", "BY", "ORDER",
                "ASC", "DESC", "HAVING", "LIMIT", "OFFSET", "UNION", "ALL", "DISTINCT",
                "AS", "AND", "OR", "NOT", "IN", "IS", "LIKE", "BETWEEN", "CASE", "WHEN",
                "THEN", "ELSE", "END", "EXISTS", "PRIMARY", "KEY", "FOREIGN", "WITH"
            ]
        case .shell:
            return [
                "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while",
                "until", "case", "esac", "function", "return", "exit", "export", "local",
                "readonly", "set", "unset", "shift", "source", "echo", "printf", "cd",
                "sudo", "curl", "grep", "awk", "sed", "find", "xargs", "git", "python3", "npm"
            ]
        case .cLike:
            return [
                "include", "define", "if", "else", "switch", "case", "default", "for",
                "while", "do", "break", "continue", "return", "struct", "class", "enum",
                "union", "interface", "trait", "impl", "fn", "func", "let", "mut", "var",
                "val", "const", "static", "extern", "public", "private", "protected",
                "package", "import", "using", "namespace", "new", "delete", "try", "catch",
                "finally", "throw", "throws", "async", "await", "defer", "go", "chan",
                "select", "match", "pub", "use", "mod", "crate", "where", "type", "typedef",
                "void", "int", "float", "double", "char", "bool", "boolean", "long", "short",
                "unsigned", "signed", "auto", "final", "override", "virtual", "sizeof"
            ]
        default:
            return [
                "import", "from", "export", "func", "function", "def", "class", "struct",
                "enum", "interface", "type", "let", "var", "const", "if", "else", "elif",
                "guard", "switch", "case", "default", "for", "in", "while", "break",
                "continue", "return", "try", "catch", "except", "finally", "throw", "raise",
                "async", "await", "new", "public", "private", "static", "where", "with"
            ]
        }
    }
}
