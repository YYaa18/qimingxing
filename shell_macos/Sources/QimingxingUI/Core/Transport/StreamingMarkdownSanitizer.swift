import AppKit
import CoreVideo
import Foundation
import SwiftUI

// MARK: - Streaming Markdown Sanitizer

/// Non-destructive O(n) pre-completion for an active streaming paragraph so
/// partial `**bold`, `` `code ``, `~~strike~~`, and `[link](url` never flash
/// raw markdown punctuation mid-stream.
enum StreamingMarkdownSanitizer {
    static func sanitizeInline(_ raw: String) -> String {
        guard !raw.isEmpty else { return raw }

        // 1. Strip/resolve incomplete trailing link or image syntax
        var text = stripIncompleteTrailingLink(raw)

        // 2. Single-pass scan for inline code backticks and emphasis tokens
        var inInlineCode = false
        var codeTickCount = 0
        var lastCodeOpenIndex: Int?
        var styleStack: [String] = []

        let chars = Array(text)
        var i = 0
        while i < chars.count {
            let ch = chars[i]

            if ch == "\\" && i + 1 < chars.count {
                i += 2
                continue
            }

            if ch == "`" {
                var count = 0
                while i + count < chars.count && chars[i + count] == "`" {
                    count += 1
                }
                if !inInlineCode {
                    inInlineCode = true
                    codeTickCount = count
                    lastCodeOpenIndex = i
                } else if count == codeTickCount {
                    inInlineCode = false
                    codeTickCount = 0
                    lastCodeOpenIndex = nil
                }
                i += count
                continue
            }

            if inInlineCode {
                i += 1
                continue
            }

            if let token = matchStyleToken(chars: chars, at: i) {
                if styleStack.last == token {
                    styleStack.removeLast()
                } else {
                    styleStack.append(token)
                }
                i += token.count
                continue
            }

            i += 1
        }

        // 3. Hide dangling just-opened backticks at the very end (e.g. "执行 `" with no code body yet)
        if inInlineCode, let openIdx = lastCodeOpenIndex, openIdx + codeTickCount == chars.count {
            text.removeLast(codeTickCount)
            inInlineCode = false
            codeTickCount = 0
        }

        // 4. Hide dangling just-opened emphasis marker at the very end (e.g. "关键是 **")
        if !inInlineCode, let lastToken = styleStack.last, text.hasSuffix(lastToken) {
            text.removeLast(lastToken.count)
            styleStack.removeLast()
        }

        // Also trim a trailing lone line-start "-" or "*" that hasn't become a list item yet
        if let lastNewline = text.lastIndex(of: "\n") {
            let tail = text[text.index(after: lastNewline)...]
            if tail == "-" || tail == "*" {
                text = String(text[...lastNewline])
            }
        } else if text == "-" || text == "*" {
            text = ""
        }

        // 5. Close open inline code span
        if inInlineCode, codeTickCount > 0 {
            text += String(repeating: "`", count: codeTickCount)
        }

        // 6. Close remaining emphasis markers in LIFO order
        for token in styleStack.reversed() {
            text += token
        }

        return text
    }

    private static func matchStyleToken(chars: [Character], at i: Int) -> String? {
        let ch = chars[i]
        // Do not treat list bullet "* " at line start as italic
        if ch == "*" && (i == 0 || chars[i - 1] == "\n") && (i + 1 < chars.count && chars[i + 1] == " ") {
            return nil
        }
        // Do not treat lone "*" at line start with no following character as italic
        if ch == "*" && (i == 0 || chars[i - 1] == "\n") && i + 1 == chars.count {
            return nil
        }
        if i + 1 < chars.count {
            let pair = String([ch, chars[i + 1]])
            if pair == "**" || pair == "__" || pair == "~~" {
                return pair
            }
        }
        if ch == "*" {
            return "*"
        }
        return nil
    }

    private static func stripIncompleteTrailingLink(_ input: String) -> String {
        // Incomplete ![alt](url... or [label](url...
        let urlPattern = #"!?\[([^\]]*)\]\([^)\n]*$"#
        if let range = input.range(of: urlPattern, options: .regularExpression) {
            let matched = String(input[range])
            if matched.hasPrefix("!") {
                return String(input[..<range.lowerBound])
            }
            if let closeBracket = matched.firstIndex(of: "]") {
                let labelStart = matched.index(after: matched.startIndex)
                let label = String(matched[labelStart..<closeBracket])
                return String(input[..<range.lowerBound]) + label
            }
        }
        // Incomplete ![alt or [label before "](" arrives
        let bracketPattern = #"!?\[([^\]\n]*)$"#
        if let range = input.range(of: bracketPattern, options: .regularExpression) {
            let matched = String(input[range])
            if matched.hasPrefix("!") {
                return String(input[..<range.lowerBound])
            }
            let label = String(matched.dropFirst())
            return String(input[..<range.lowerBound]) + label
        }
        return input
    }
}
