import AppKit
import CoreVideo
import Foundation
import SwiftUI

// MARK: - Incremental Block Parser & Streaming Table Detector

enum MarkdownBlockKind: Equatable {
    case paragraph(String)
    case heading(level: Int, text: String)
    case listItem(prefix: String, text: String)
    case divider
    case blockquote(String)
    case codeBlock(language: String, code: String, isClosed: Bool)
    case inlineTable(
        tableIndex: Int,
        title: String,
        headers: [String],
        rows: [[String]],
        totalRowCount: Int,
        isStreaming: Bool,
        isTruncated: Bool,
        rawMarkdown: String
    )
    case tableNotice(
        tableIndex: Int,
        title: String,
        colCount: Int,
        rowCount: Int,
        isStreaming: Bool,
        rawMarkdown: String
    )
}

struct MarkdownBlock: Identifiable, Equatable {
    let id: String
    let kind: MarkdownBlockKind
    let isSettled: Bool
    var indent: Int = 0
    var checked: Bool? = nil
}

enum StreamingBlockParser {
    static let inlineMaxColumns = 3
    static let inlineMaxRows = 6

    struct ParseResult: Equatable {
        let settled: [MarkdownBlock]
        let activeTail: MarkdownBlock?
        let hasAnyTable: Bool
    }

    static func parse(_ raw: String, turnId: String, isFinished: Bool) -> ParseResult {
        guard !raw.isEmpty else {
            return ParseResult(settled: [], activeTail: nil, hasAnyTable: false)
        }

        let normalized = raw.replacingOccurrences(of: "\r\n", with: "\n")
        let hasTrailingNewline = normalized.hasSuffix("\n")
        let lines = normalized.components(separatedBy: "\n")

        var blocks: [MarkdownBlock] = []
        var blockCounter = 0
        var tableCounter = 0
        var hasAnyTable = false

        func nextId() -> String {
            let id = "\(turnId)-b\(blockCounter)"
            blockCounter += 1
            return id
        }

        var proseLines: [String] = []
        var quoteLines: [String] = []
        var inCard = false

        var inCode = false
        var codeFenceMarker = "```"
        var codeLanguage = ""
        var codeLines: [String] = []

        var candidateHeaderLine: String?
        var candidateHeaderLineIndex: Int = 0

        var inTable = false
        var tableTitle = ""
        var tableHeaders: [String] = []
        var tableRows: [[String]] = []
        var tableRawLines: [String] = []

        func flushProse(settled: Bool) {
            let joined = proseLines
                .joined(separator: "\n")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            proseLines.removeAll()
            guard !joined.isEmpty else { return }
            blocks.append(MarkdownBlock(id: nextId(), kind: .paragraph(joined), isSettled: settled))
        }

        func flushQuote(settled: Bool) {
            let joined = quoteLines
                .joined(separator: "\n")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            quoteLines.removeAll()
            guard !joined.isEmpty else { return }
            blocks.append(MarkdownBlock(id: nextId(), kind: .blockquote(joined), isSettled: settled))
        }

        func flushTable(settled: Bool) {
            guard inTable else { return }
            hasAnyTable = true
            let idx = tableCounter
            tableCounter += 1
            let title = tableTitle.isEmpty ? "表格 \(idx + 1)" : tableTitle
            let rawMd = tableRawLines.joined(separator: "\n")
            let colCount = tableHeaders.count
            let totalRows = tableRows.count

            if colCount > inlineMaxColumns {
                blocks.append(
                    MarkdownBlock(
                        id: nextId(),
                        kind: .tableNotice(
                            tableIndex: idx,
                            title: title,
                            colCount: colCount,
                            rowCount: totalRows,
                            isStreaming: !settled,
                            rawMarkdown: rawMd
                        ),
                        isSettled: settled
                    )
                )
            } else {
                let cappedRows = Array(tableRows.prefix(inlineMaxRows)).map { row in
                    (0..<colCount).map { col in col < row.count ? row[col] : "" }
                }
                blocks.append(
                    MarkdownBlock(
                        id: nextId(),
                        kind: .inlineTable(
                            tableIndex: idx,
                            title: title,
                            headers: tableHeaders,
                            rows: cappedRows,
                            totalRowCount: totalRows,
                            isStreaming: !settled,
                            isTruncated: totalRows > inlineMaxRows,
                            rawMarkdown: rawMd
                        ),
                        isSettled: settled
                    )
                )
            }

            inTable = false
            tableTitle = ""
            tableHeaders = []
            tableRows = []
            tableRawLines = []
        }

        for index in 0..<lines.count {
            let line = lines[index]
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            let isActiveLastLine = !isFinished && !hasTrailingNewline && index == lines.count - 1

            // Skip card markers (same validity rule as the brain parser:
            // `<<<CARD` must be followed by whitespace or `>>>`). A malformed
            // tag stays visible instead of swallowing the rest of the answer.
            let upper = trimmed.uppercased()
            if let cardRange = upper.range(of: "<<<CARD") {
                let rest = upper[cardRange.upperBound...]
                if let first = rest.first, first.isWhitespace || first == ">" {
                    inCard = true
                    continue
                }
            }
            if upper.contains("<<<END_CARD>>>") {
                inCard = false
                continue
            }
            if inCard {
                continue
            }

            // Inside fenced code block
            if inCode {
                if !isActiveLastLine, isClosingFence(trimmed, marker: codeFenceMarker) {
                    let code = codeLines.joined(separator: "\n")
                    blocks.append(
                        MarkdownBlock(
                            id: nextId(),
                            kind: .codeBlock(language: codeLanguage, code: code, isClosed: true),
                            isSettled: true
                        )
                    )
                    codeLines.removeAll()
                    codeLanguage = ""
                    inCode = false
                } else {
                    codeLines.append(line)
                }
                continue
            }

            // Check candidate header resolution
            if let headerLine = candidateHeaderLine {
                if isActiveLastLine {
                    if isStreamingSeparatorMatch(trimmed, expectedCols: QMXMarkdownTables.splitRow(headerLine).count) {
                        flushProse(settled: true)
                        flushQuote(settled: true)
                        inTable = true
                        tableHeaders = Array(QMXMarkdownTables.splitRow(headerLine).prefix(15)).map { String($0.prefix(160)) }
                        tableTitle = nearestTitle(lines: lines, before: candidateHeaderLineIndex) ?? ""
                        tableRows = []
                        tableRawLines = [headerLine, line]
                        candidateHeaderLine = nil
                        continue
                    } else if couldStillBecomeSeparator(trimmed) {
                        // Hold buffered until more characters arrive
                        continue
                    } else {
                        // False positive: revert headerLine back to prose
                        proseLines.append(headerLine)
                        candidateHeaderLine = nil
                    }
                } else {
                    if QMXMarkdownTables.isSeparator(trimmed),
                       QMXMarkdownTables.splitRow(headerLine).count == QMXMarkdownTables.splitRow(trimmed).count {
                        flushProse(settled: true)
                        flushQuote(settled: true)
                        inTable = true
                        tableHeaders = Array(QMXMarkdownTables.splitRow(headerLine).prefix(15)).map { String($0.prefix(160)) }
                        tableTitle = nearestTitle(lines: lines, before: candidateHeaderLineIndex) ?? ""
                        tableRows = []
                        tableRawLines = [headerLine, line]
                        candidateHeaderLine = nil
                        continue
                    } else {
                        proseLines.append(headerLine)
                        candidateHeaderLine = nil
                    }
                }
            }

            // Inside active streaming table
            if inTable {
                if trimmed.isEmpty || !trimmed.contains("|") || trimmed.hasPrefix("```") || trimmed.hasPrefix("~~~") {
                    flushTable(settled: true)
                    // Fall through to process this line normally
                } else {
                    if QMXMarkdownTables.isSeparator(trimmed) {
                        tableRawLines.append(line)
                        continue
                    }
                    let parsedRow = QMXMarkdownTables.splitRow(trimmed)
                    // Data row debounce: wait until active last line has expected column count or newline
                    if isActiveLastLine && tableHeaders.count <= inlineMaxColumns && parsedRow.count < tableHeaders.count {
                        continue
                    }
                    tableRows.append(parsedRow.map { String($0.prefix(160)) })
                    tableRawLines.append(line)
                    continue
                }
            }

            // Partial backticks at start of active line (e.g. "`" or "``" before third "`")
            if isActiveLastLine && (trimmed == "`" || trimmed == "``" || trimmed == "~" || trimmed == "~~") {
                continue
            }

            // Code block opening fence
            if let (marker, lang) = openingFence(trimmed) {
                flushProse(settled: true)
                flushQuote(settled: true)
                inCode = true
                codeFenceMarker = marker
                codeLanguage = lang
                codeLines.removeAll()
                continue
            }

            // Potential table header line
            if trimmed.contains("|"),
               !trimmed.hasPrefix("#"),
               !trimmed.hasPrefix(">") {
                // If active line starts with "|", buffer immediately so bare pipes never flash
                if isActiveLastLine {
                    if trimmed.hasPrefix("|") {
                        candidateHeaderLine = line
                        candidateHeaderLineIndex = index
                        continue
                    }
                } else {
                    candidateHeaderLine = line
                    candidateHeaderLineIndex = index
                    continue
                }
            }

            // Blank line settles current paragraph / quote
            if trimmed.isEmpty {
                flushProse(settled: true)
                flushQuote(settled: true)
                continue
            }

            // Heading line
            if !isActiveLastLine || hasTrailingNewline, let (level, headingText) = parseHeading(trimmed) {
                flushProse(settled: true)
                flushQuote(settled: true)
                blocks.append(
                    MarkdownBlock(
                        id: nextId(),
                        kind: .heading(level: level, text: headingText),
                        isSettled: true
                    )
                )
                continue
            }

            // Blockquote line
            if trimmed.hasPrefix(">") {
                flushProse(settled: true)
                var body = String(trimmed.dropFirst())
                if body.hasPrefix(" ") { body.removeFirst() }
                quoteLines.append(body)
                continue
            } else {
                flushQuote(settled: true)
            }

            if !isActiveLastLine, trimmed.count >= 3, let marker = trimmed.first,
               "-*_".contains(marker), trimmed.allSatisfy({ $0 == marker }) {
                flushProse(settled: true)
                blocks.append(MarkdownBlock(id: nextId(), kind: .divider, isSettled: true))
                continue
            }

            // List item line (settle completed line immediately so each item caches independently)
            if !isActiveLastLine, let (prefix, itemText) = parseListItem(trimmed) {
                flushProse(settled: true)
                let marker = itemText.prefix(4).lowercased()
                let checked: Bool? = marker == "[x] " ? true : (marker == "[ ] " ? false : nil)
                let body = checked == nil ? itemText : String(itemText.dropFirst(4))
                let spaces = line.prefix(while: { $0.isWhitespace }).reduce(0) { $0 + ($1 == "\t" ? 4 : 1) }
                blocks.append(
                    MarkdownBlock(
                        id: nextId(),
                        kind: .listItem(prefix: prefix, text: body),
                        isSettled: true, indent: min(12, spaces), checked: checked
                    )
                )
                continue
            }

            proseLines.append(trimmed)
        }

        // Flush remaining open structures
        if let headerLine = candidateHeaderLine {
            if isFinished {
                proseLines.append(headerLine)
            } else if !headerLine.trimmingCharacters(in: .whitespaces).hasPrefix("|") {
                proseLines.append(headerLine)
            }
        }

        if inTable {
            flushTable(settled: isFinished)
        } else if inCode {
            let code = codeLines.joined(separator: "\n")
            blocks.append(
                MarkdownBlock(
                    id: nextId(),
                    kind: .codeBlock(language: codeLanguage, code: code, isClosed: isFinished),
                    isSettled: isFinished
                )
            )
        } else {
            flushQuote(settled: isFinished)
            flushProse(settled: isFinished)
        }

        if isFinished {
            return ParseResult(settled: blocks, activeTail: nil, hasAnyTable: hasAnyTable)
        }

        if let last = blocks.last, !last.isSettled {
            return ParseResult(
                settled: Array(blocks.dropLast()),
                activeTail: last,
                hasAnyTable: hasAnyTable
            )
        }
        return ParseResult(settled: blocks, activeTail: nil, hasAnyTable: hasAnyTable)
    }

    private static func openingFence(_ trimmed: String) -> (marker: String, language: String)? {
        if trimmed.hasPrefix("```") {
            let rest = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
            // Inline single-line code like ```foo``` is not a fenced block
            if rest.contains("```") { return nil }
            return ("```", rest)
        }
        if trimmed.hasPrefix("~~~") {
            let rest = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
            if rest.contains("~~~") { return nil }
            return ("~~~", rest)
        }
        return nil
    }

    private static func isClosingFence(_ trimmed: String, marker: String) -> Bool {
        guard trimmed.hasPrefix(marker) else { return false }
        let fenceChar = marker.first!
        let rest = trimmed.drop(while: { $0 == fenceChar })
        return rest.trimmingCharacters(in: .whitespaces).isEmpty
    }

    private static func isStreamingSeparatorMatch(_ trimmed: String, expectedCols: Int) -> Bool {
        let colCount = QMXMarkdownTables.splitRow(trimmed).count
        if QMXMarkdownTables.isSeparator(trimmed) && colCount == expectedCols {
            return true
        }
        guard trimmed.count >= 3, colCount <= expectedCols else { return false }
        // Early match when streaming separator line starts like "|---" or "|:--" or "---"
        let noSpaces = trimmed.replacingOccurrences(of: " ", with: "")
        let validChars = CharacterSet(charactersIn: "|:-")
        guard noSpaces.unicodeScalars.allSatisfy({ validChars.contains($0) }) else { return false }
        return noSpaces.contains("--") && (noSpaces.contains("|") || expectedCols == 1)
    }

    private static func couldStillBecomeSeparator(_ trimmed: String) -> Bool {
        guard trimmed.count < 4 else { return false }
        let noSpaces = trimmed.replacingOccurrences(of: " ", with: "")
        guard !noSpaces.isEmpty else { return false }
        let validChars = CharacterSet(charactersIn: "|:-")
        return noSpaces.unicodeScalars.allSatisfy { validChars.contains($0) }
    }

    private static func parseHeading(_ trimmed: String) -> (Int, String)? {
        guard trimmed.hasPrefix("#") else { return nil }
        var level = 0
        for ch in trimmed {
            guard ch == "#" else { break }
            level += 1
        }
        guard (1...6).contains(level) else { return nil }
        let after = trimmed.dropFirst(level)
        guard after.first == " " else { return nil }
        let title = String(after.dropFirst()).trimmingCharacters(in: .whitespaces)
        guard !title.isEmpty else { return nil }
        return (level, title)
    }

    private static func parseListItem(_ trimmed: String) -> (String, String)? {
        if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") || trimmed.hasPrefix("+ ") {
            let body = String(trimmed.dropFirst(2)).trimmingCharacters(in: .whitespaces)
            guard !body.isEmpty else { return nil }
            return ("•", body)
        }
        // Ordered list: "1. text"
        if let dotIdx = trimmed.firstIndex(of: "."), dotIdx > trimmed.startIndex {
            let numPart = trimmed[..<dotIdx]
            if numPart.count <= 3, numPart.allSatisfy({ $0.isNumber }) {
                let afterDot = trimmed.index(after: dotIdx)
                if afterDot < trimmed.endIndex, trimmed[afterDot] == " " {
                    let body = String(trimmed[trimmed.index(after: afterDot)...])
                        .trimmingCharacters(in: .whitespaces)
                    if !body.isEmpty {
                        return ("\(numPart).", body)
                    }
                }
            }
        }
        return nil
    }

    private static func nearestTitle(lines: [String], before index: Int) -> String? {
        let lowerBound = max(0, index - 12)
        guard index > lowerBound else { return nil }
        for cursor in stride(from: index - 1, through: lowerBound, by: -1) {
            let trimmed = lines[cursor].trimmingCharacters(in: .whitespaces)
            if let (_, title) = parseHeading(trimmed) {
                return String(title.prefix(80))
            }
            if trimmed.hasPrefix("**"), trimmed.hasSuffix("**"), trimmed.count <= 42 {
                let title = String(trimmed.dropFirst(2).dropLast(2))
                    .trimmingCharacters(in: .whitespaces)
                if !title.isEmpty, !["。", "！", "？", ".", "!", "?"].contains(String(title.suffix(1))) {
                    return String(title.prefix(80))
                }
            }
        }
        return nil
    }
}
