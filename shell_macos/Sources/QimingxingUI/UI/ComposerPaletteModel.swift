import Foundation

/// The composer keeps resource mentions and skill invocations as separate palettes.
enum ComposerPaletteMode: String, CaseIterable, Identifiable, Sendable {
    case resourceMention
    case skillInvocation

    var id: String { rawValue }
    var trigger: Character { self == .resourceMention ? "@" : "/" }
    var title: String { self == .resourceMention ? "引用资料" : "使用技能" }
}

struct ComposerPaletteTrigger: Equatable, Sendable {
    let mode: ComposerPaletteMode
    let query: String
    /// Half-open UTF-16 range, matching AppKit's NSTextView selection coordinates.
    let range: NSRange

    func textByRemoving(from text: String) -> String {
        guard let range = Range(range, in: text) else { return text }
        return String(text[..<range.lowerBound]) + String(text[range.upperBound...])
    }
}

/// Pure parsing, filtering, grouping and keyboard navigation for both palettes.
enum ComposerPaletteModel {
    /// The rightmost trigger token opens a palette. It must start the text or
    /// follow whitespace, and its query cannot contain a path slash. This
    /// deliberately rejects email addresses, URLs and filesystem paths.
    static func trigger(in text: String, mode: ComposerPaletteMode) -> ComposerPaletteTrigger? {
        // Scan whitespace-delimited tokens from right to left. Only the
        // trigger and its first query token belong to the replacement range;
        // any arguments that follow remain untouched when a skill is selected.
        var tokenEnd = text.endIndex
        while tokenEnd > text.startIndex {
            let precedingWhitespace = text[..<tokenEnd].lastIndex(where: \.isWhitespace)
            let tokenStart = precedingWhitespace.map(text.index(after:)) ?? text.startIndex
            if text[tokenStart] == mode.trigger {
                let query = String(text[text.index(after: tokenStart)..<tokenEnd])
                guard !query.contains("/") else { return nil }
                if mode == .skillInvocation, tokenStart != text.startIndex {
                    let previous = text[text.index(before: tokenStart)]
                    if previous == ":" || previous == "/" { return nil }
                }
                let start = tokenStart.utf16Offset(in: text)
                return ComposerPaletteTrigger(
                    mode: mode,
                    query: query,
                    range: NSRange(location: start, length: query.utf16.count + 1)
                )
            }
            guard let precedingWhitespace else { break }
            tokenEnd = precedingWhitespace
        }
        return nil
    }

    static func resources(
        _ candidates: [QuickEntryContextCandidate],
        query: String,
        category: String = "all"
    ) -> [QuickEntryContextCandidate] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return candidates.filter { candidate in
            let matchesCategory: Bool
            switch category {
            case "vein": matchesCategory = candidate.kind == "vein" || candidate.kind == "vein_node"
            case "sheet": matchesCategory = candidate.kind == "live_sheet" || candidate.kind == "sheet"
            case "doc": matchesCategory = candidate.kind == "live_doc" || candidate.kind == "doc"
            case "topic": matchesCategory = candidate.kind == "topic"
            default: matchesCategory = true
            }
            guard matchesCategory else { return false }
            return needle.isEmpty
                || candidate.title.lowercased().contains(needle)
                || candidate.ref.lowercased().contains(needle)
                || candidate.subtitle.lowercased().contains(needle)
        }
    }

    static func skills(
        _ candidates: [DiscoverableSkill],
        query: String,
        safetyBlockedIDs: Set<String> = []
    ) -> [DiscoverableSkill] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return candidates.filter { candidate in
            candidate.status == "active"
                && candidate.integrityOK
                && !candidate.securityBlocked
                && !safetyBlockedIDs.contains(candidate.skillId)
                && candidate.userInvocable
                && (needle.isEmpty
                    || candidate.name.lowercased().contains(needle)
                    || candidate.skillId.lowercased().contains(needle)
                    || candidate.displayDescription.lowercased().contains(needle)
                    || candidate.sourceLabel.lowercased().contains(needle))
        }
    }

    static func skillGroups(_ skills: [DiscoverableSkill]) -> [(source: String, items: [DiscoverableSkill])] {
        let order = ["启明星", "经验", "Claude Code", "Agent Skills", "其他来源"]
        let grouped = Dictionary(grouping: skills) { $0.sourceGroup }
        return order.compactMap { source in
            guard let items = grouped[source], !items.isEmpty else { return nil }
            return (source, items.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending })
        }
    }

    static func movedHighlight(_ index: Int, delta: Int, count: Int) -> Int {
        guard count > 0 else { return 0 }
        return ((index + delta) % count + count) % count
    }
}
