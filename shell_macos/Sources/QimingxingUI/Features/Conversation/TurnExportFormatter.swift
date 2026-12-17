import Foundation

struct TurnExportDocument: Equatable, Sendable {
    let title: String
    let markdown: String
    let plainCopyText: String
    let origin: String
    let hasDynamicFallbackNotice: Bool
}

/// Shared turn-to-Markdown and whole-turn copy formatter used by both
/// QuickEntry (`promoteResultToLiveDoc` / `copyResult`) and Workspace
/// (`promoteTurnToLiveDoc` / `onCopy`).
///
/// Guarantees:
/// - Preserves summary prose, result cards, tables, and sources in original order.
/// - Deduplicates card text or source URLs already present in earlier sections.
/// - Saves static Markdown snapshots for interactive HTML cards and emits an
///   explicit notice when dynamic content cannot be converted cleanly.
/// - Tags system slash-command outputs with `origin = "system"` instead of `"ai"`.
enum TurnExportFormatter {
    private static let systemCardTypes: Set<String> = [
        "plugin_list",
        "command_result",
        "slash_command",
        "system",
    ]

    static func format(
        prompt: String,
        body: String,
        cards: [OutputCardItem],
        sources: [SourceItem],
        customTitle: String? = nil,
        isRewriteOrInsert: Bool = false
    ) -> TurnExportDocument {
        var sections: [String] = []
        var hasDynamicFallbackNotice = false

        let rawBody = isRewriteOrInsert ? qmxCleanRewritePayload(body) : body
        let cleanBody = QMXCardMarkers.strip(rawBody)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanBody.isEmpty {
            sections.append(cleanBody)
        }

        let cardEntries = cards.map { card in
            (
                card: card,
                title: card.title.trimmingCharacters(in: .whitespacesAndNewlines),
                content: QMXCardMarkers.strip(card.contentMarkdown)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
            )
        }
        var titlesByExactCardContent: [String: Set<String>] = [:]
        for entry in cardEntries where !entry.card.isInteractiveHTML && !entry.title.isEmpty {
            let tableCandidate = entry.content.replacingOccurrences(of: "\r\n", with: "\n")
            titlesByExactCardContent[tableCandidate, default: []].insert(entry.title.lowercased())
        }
        let bodyBlockEntries = parsedBodyBlocks(
            cleanBody,
            identifyBareTables: !titlesByExactCardContent.isEmpty
        )
        var emittedCards: Set<String> = []

        for (card, cardTitle, rawCardContent) in cardEntries {
            if !card.isInteractiveHTML && !rawCardContent.isEmpty {
                let normalizedCardBody = normalizeForDedup(rawCardContent)
                // Deduplicate against prose body only when a standalone block matches
                // AND its heading context does not belong to a different business section
                // (e.g. body "## 上海" table vs card "杭州" table are BOTH preserved).
                let isDuplicateOfBody = bodyBlockEntries.contains { entry in
                    guard entry.normalizedContent == normalizedCardBody else { return false }
                    if cardTitle.isEmpty { return true }
                    if let heading = entry.precedingHeading {
                        return heading.caseInsensitiveCompare(cardTitle) == .orderedSame
                    }
                    // Only one unambiguous named copy of a real, identical table
                    // may be coalesced. Bare prose and differently titled results
                    // can still describe distinct business facts.
                    let tableCandidate = rawCardContent.replacingOccurrences(of: "\r\n", with: "\n")
                    return entry.exactStandaloneTable == tableCandidate
                        && titlesByExactCardContent[tableCandidate]?.count == 1
                }
                if isDuplicateOfBody {
                    continue
                }
            }
            let rendered = renderCard(card, dynamicNoticeFlag: &hasDynamicFallbackNotice)
            guard !rendered.isEmpty else { continue }
            let normalizedRendered = normalizeForDedup(rendered)
            let bodyHasExactRendered = bodyBlockEntries.contains { $0.normalizedContent == normalizedRendered }
            if emittedCards.insert(normalizedRendered).inserted && !bodyHasExactRendered {
                sections.append(rendered)
            }
        }

        let assembledBeforeSources = sections.joined(separator: "\n\n")
        if let sourcesSection = renderSources(sources, existingText: assembledBeforeSources) {
            sections.append(sourcesSection)
        }

        let plainCopyText = sections.joined(separator: "\n\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)

        let rawTitle: String = {
            if let custom = customTitle?.trimmingCharacters(in: .whitespacesAndNewlines), !custom.isEmpty {
                return custom
            }
            let p = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
            if !p.isEmpty { return p }
            if let firstTitle = cards.first(where: { !$0.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })?.title {
                return firstTitle.trimmingCharacters(in: .whitespacesAndNewlines)
            }
            return "对话沉淀"
        }()
        let title = rawTitle.count <= 48 ? rawTitle : String(rawTitle.prefix(48))

        let markdown: String
        if plainCopyText.isEmpty {
            markdown = ""
        } else if plainCopyText.hasPrefix("# ") {
            markdown = plainCopyText + "\n"
        } else {
            markdown = "# \(title)\n\n\(plainCopyText)\n"
        }

        let origin = resolveOrigin(prompt: prompt, cards: cards)
        return TurnExportDocument(
            title: title,
            markdown: markdown,
            plainCopyText: plainCopyText,
            origin: origin,
            hasDynamicFallbackNotice: hasDynamicFallbackNotice
        )
    }

    static func resolveOrigin(prompt: String, cards: [OutputCardItem]) -> String {
        let trimmedPrompt = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmedPrompt.hasPrefix("/") {
            return "system"
        }
        if cards.contains(where: { systemCardTypes.contains($0.cardType.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) }) {
            return "system"
        }
        return "ai"
    }

    private static func renderCard(
        _ card: OutputCardItem,
        dynamicNoticeFlag: inout Bool
    ) -> String {
        let cardTitle = card.title.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanMD = QMXCardMarkers.strip(card.contentMarkdown)
            .trimmingCharacters(in: .whitespacesAndNewlines)

        if card.isInteractiveHTML {
            dynamicNoticeFlag = true
            let label = cardTitle.isEmpty ? "动态交互卡片" : cardTitle
            if !cleanMD.isEmpty {
                let bodyWithHeading = prependHeadingIfNeeded(cardTitle, to: cleanMD)
                return "\(bodyWithHeading)\n\n> 注：原动态交互卡片已保存为静态快照。"
            }
            let strippedHTML = stripHTMLSnapshot(card.htmlContent)
            if !strippedHTML.isEmpty {
                let bodyWithHeading = prependHeadingIfNeeded(cardTitle, to: strippedHTML)
                return "\(bodyWithHeading)\n\n> 注：原动态交互卡片已保存为静态文本快照；交互控件未转存。"
            }
            return "> 提示：动态交互卡片「\(label)」无法直接转为纯 Markdown，请在原对话中查看完整交互内容。"
        }

        guard !cleanMD.isEmpty else {
            if !cardTitle.isEmpty {
                return "## \(cardTitle)"
            }
            return ""
        }
        return prependHeadingIfNeeded(cardTitle, to: cleanMD)
    }

    private static func prependHeadingIfNeeded(_ title: String, to content: String) -> String {
        guard !title.isEmpty else { return content }
        let firstLine = content.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: true)
            .first
            .map(String.init) ?? ""
        let trimmedFirst = firstLine.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmedFirst.hasPrefix("#") && trimmedFirst.contains(title) {
            return content
        }
        return "## \(title)\n\n\(content)"
    }

    private static func renderSources(_ sources: [SourceItem], existingText: String) -> String? {
        guard !sources.isEmpty else { return nil }
        let existingURLs = extractExactURLs(from: existingText)
        var seen: Set<String> = []
        var lines: [String] = []
        for source in sources {
            let url = source.url.trimmingCharacters(in: .whitespacesAndNewlines)
            let title = source.title.trimmingCharacters(in: .whitespacesAndNewlines)
            let key = url.isEmpty ? title : canonicalURLKey(url)
            guard !key.isEmpty, !seen.contains(key) else { continue }
            seen.insert(key)
            if !url.isEmpty && existingURLs.contains(canonicalURLKey(url)) {
                continue
            }
            if !url.isEmpty {
                let display = title.isEmpty ? url : title
                lines.append("- [\(display)](\(url))")
            } else {
                lines.append("- \(title)")
            }
        }
        guard !lines.isEmpty else { return nil }
        return "## 参考来源\n\n" + lines.joined(separator: "\n")
    }

    /// Normalizes only scheme and host to lowercase while preserving path & query case
    /// so `/file/Qa` and `/file/qa` remain distinct sources.
    private static func canonicalURLKey(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let comps = URLComponents(string: trimmed),
              let scheme = comps.scheme, !scheme.isEmpty else {
            return trimmed
        }
        var copy = comps
        copy.scheme = scheme.lowercased()
        if let host = comps.host {
            copy.host = host.lowercased()
        }
        return copy.string ?? trimmed
    }

    /// Extracts exact URL/link targets from rendered Markdown so prefix URLs
    /// (e.g. `/file/1` vs `/file/10`) and case-distinct paths (`/file/Qa` vs `/file/qa`)
    /// never collide during source deduplication.
    private static func extractExactURLs(from text: String) -> Set<String> {
        var found: Set<String> = []
        let nsText = text as NSString
        let fullRange = NSRange(location: 0, length: nsText.length)

        // 1. Markdown link destinations: [label](destination)
        if let mdRegex = try? NSRegularExpression(pattern: "\\]\\(([^\\s)]+)\\)") {
            for match in mdRegex.matches(in: text, range: fullRange) where match.numberOfRanges > 1 {
                let target = nsText.substring(with: match.range(at: 1))
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if !target.isEmpty { found.insert(canonicalURLKey(target)) }
            }
        }

        // 2. Bare URLs or slash paths delimited by whitespace / angle brackets / quotes
        if let bareRegex = try? NSRegularExpression(pattern: "(?:^|[\\s<(\"'`])((?:https?://|file://|/)[^\\s<>)\"'`]+)") {
            for match in bareRegex.matches(in: text, range: fullRange) where match.numberOfRanges > 1 {
                let raw = nsText.substring(with: match.range(at: 1))
                    .trimmingCharacters(in: CharacterSet(charactersIn: ".,;:!?。，；：！？"))
                if !raw.isEmpty { found.insert(canonicalURLKey(raw)) }
            }
        }
        return found
    }

    private struct BodyBlockEntry {
        let normalizedContent: String
        let precedingHeading: String?
        var exactStandaloneTable: String? = nil
    }

    private static func parsedBodyBlocks(_ text: String, identifyBareTables: Bool) -> [BodyBlockEntry] {
        guard !text.isEmpty else { return [] }
        let normalized = text.replacingOccurrences(of: "\r\n", with: "\n")
        let rawBlocks = normalized.components(separatedBy: "\n\n")
        // Scan the complete body so tables inside code fences remain examples,
        // even when blank lines make them individual text blocks.
        let tables = identifyBareTables ? QMXMarkdownTables.scan(normalized) : []
        let tableAtLine = Dictionary(uniqueKeysWithValues: tables.map { ($0.startLine, $0) })
        var entries: [BodyBlockEntry] = []
        var activeHeading: String? = nil
        var nextBlockStart = 0

        for raw in rawBlocks {
            let rawLines = raw.components(separatedBy: "\n")
            let blockStart = nextBlockStart
            nextBlockStart += rawLines.count + 1
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { continue }
            let lines = trimmed.components(separatedBy: .newlines)
            if let first = lines.first?.trimmingCharacters(in: .whitespacesAndNewlines),
               first.hasPrefix("#") {
                let headingText = first.drop(while: { $0 == "#" })
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                activeHeading = headingText.isEmpty ? nil : headingText
                if lines.count == 1 {
                    entries.append(BodyBlockEntry(normalizedContent: normalizeForDedup(trimmed), precedingHeading: activeHeading))
                    continue
                }
                let remainder = lines.dropFirst().joined(separator: "\n")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                entries.append(BodyBlockEntry(normalizedContent: normalizeForDedup(trimmed), precedingHeading: activeHeading))
                if !remainder.isEmpty {
                    entries.append(BodyBlockEntry(normalizedContent: normalizeForDedup(remainder), precedingHeading: activeHeading))
                }
            } else {
                let firstNonblank = rawLines.firstIndex {
                    !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                } ?? 0
                let lastNonblank = rawLines.lastIndex {
                    !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                } ?? 0
                let table = tableAtLine[blockStart + firstNonblank]
                let standaloneTable = table?.endLine == blockStart + lastNonblank
                    ? table?.raw.trimmingCharacters(in: .whitespacesAndNewlines) : nil
                entries.append(BodyBlockEntry(
                    normalizedContent: normalizeForDedup(trimmed),
                    precedingHeading: activeHeading,
                    exactStandaloneTable: standaloneTable
                ))
            }
        }
        entries.append(BodyBlockEntry(normalizedContent: normalizeForDedup(text), precedingHeading: nil))
        return entries
    }

    private static func normalizeForDedup(_ text: String) -> String {
        text
            .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func stripHTMLSnapshot(_ html: String) -> String {
        var text = html
        text = text.replacingOccurrences(
            of: "(?is)<(script|style)[^>]*>.*?</\\1>",
            with: " ",
            options: .regularExpression
        )
        text = text.replacingOccurrences(
            of: "(?i)<(br|p|div|li|tr|h[1-6])[^>]*>",
            with: "\n",
            options: .regularExpression
        )
        text = text.replacingOccurrences(of: "<[^>]+>", with: " ", options: .regularExpression)
        text = text
            .replacingOccurrences(of: "&nbsp;", with: " ")
            .replacingOccurrences(of: "&amp;", with: "&")
            .replacingOccurrences(of: "&lt;", with: "<")
            .replacingOccurrences(of: "&gt;", with: ">")
        let lines = text
            .components(separatedBy: .newlines)
            .map { $0.replacingOccurrences(of: "[ \\t]+", with: " ", options: .regularExpression).trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        return lines.joined(separator: "\n")
    }
}
