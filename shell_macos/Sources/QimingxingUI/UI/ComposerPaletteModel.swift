import AppKit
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

    var rawToken: String { "\(mode.trigger)\(query)" }

    func textByRemoving(from text: String) -> String {
        guard let range = Range(range, in: text) else { return text }
        return String(text[..<range.lowerBound]) + String(text[range.upperBound...])
    }
}

/// Pure parsing, filtering, grouping and keyboard navigation for both palettes.
enum ComposerPaletteModel {
    static let maxDisplayedResources = 60
    static let builtinCommandGroupTitle = "内置命令"
    static let pluginCommandGroupTitle = "⚡ 快捷指令（即时执行）"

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
            if tokenStart < tokenEnd, text[tokenStart] == mode.trigger {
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

    /// Resolves the active trigger when both `@` and `/` may appear in the draft:
    /// the rightmost trigger wins so a previous mention never blocks a newer `/skill`.
    static func activeTrigger(in text: String) -> ComposerPaletteTrigger? {
        let resource = trigger(in: text, mode: .resourceMention)
        let skill = trigger(in: text, mode: .skillInvocation)
        switch (resource, skill) {
        case let (lhs?, rhs?):
            return rhs.range.location > lhs.range.location ? rhs : lhs
        case let (lhs?, nil):
            return lhs
        case let (nil, rhs?):
            return rhs
        case (nil, nil):
            return nil
        }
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

    static func displayedResources(
        _ candidates: [QuickEntryContextCandidate],
        query: String,
        category: String = "all"
    ) -> [QuickEntryContextCandidate] {
        Array(resources(candidates, query: query, category: category).prefix(maxDisplayedResources))
    }

    static func builtinCommands(
        _ candidates: [PluginCommandItem],
        query: String
    ) -> [PluginCommandItem] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        return candidates.filter { command in
            guard command.core, !command.name.isEmpty else { return false }
            return needle.isEmpty
                || command.name.lowercased().contains(needle)
                || command.invocationText.lowercased().contains(needle)
                || command.description.lowercased().contains(needle)
                || command.inputHint.lowercased().contains(needle)
        }
        .sorted { $0.name.lowercased() < $1.name.lowercased() }
    }

    static func pluginCommands(
        _ candidates: [PluginCommandItem],
        query: String
    ) -> [PluginCommandItem] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        return candidates.filter { command in
            guard !command.core,
                  let pluginId = command.pluginId,
                  !pluginId.isEmpty,
                  !command.name.isEmpty
            else { return false }
            return needle.isEmpty
                || command.name.lowercased().contains(needle)
                || command.description.lowercased().contains(needle)
                || command.inputHint.lowercased().contains(needle)
                || pluginId.lowercased().contains(needle)
        }
        .sorted {
            let lhs = $0.name.lowercased()
            let rhs = $1.name.lowercased()
            return lhs == rhs ? ($0.pluginId ?? "") < ($1.pluginId ?? "") : lhs < rhs
        }
    }

    static func skills(
        _ candidates: [DiscoverableSkill],
        query: String,
        safetyBlockedIDs: Set<String> = []
    ) -> [DiscoverableSkill] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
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
        var result: [(source: String, items: [DiscoverableSkill])] = order.compactMap { source in
            guard let items = grouped[source], !items.isEmpty else { return nil }
            return (source, items.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending })
        }
        let extraSources = grouped.keys
            .filter { !order.contains($0) }
            .sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }
        for source in extraSources {
            if let items = grouped[source], !items.isEmpty {
                result.append((source, items.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }))
            }
        }
        return result
    }

    /// Flat skill list matching the exact visual order rendered by `skillGroups(_:)`.
    static func orderedSkills(_ skills: [DiscoverableSkill]) -> [DiscoverableSkill] {
        skillGroups(skills).flatMap(\.items)
    }

    /// Ensures global key monitors never hijack active IME composition or modified shortcuts (e.g. Shift+Return).
    static func shouldHandlePaletteKeyEvent(
        hasMarkedText: Bool,
        modifiers: NSEvent.ModifierFlags
    ) -> Bool {
        guard !hasMarkedText else { return false }
        let relevant = modifiers.intersection(.deviceIndependentFlagsMask)
        return relevant.intersection([.shift, .command, .option, .control]).isEmpty
    }

    static func movedHighlight(_ index: Int, delta: Int, count: Int) -> Int {
        guard count > 0 else { return 0 }
        return ((index + delta) % count + count) % count
    }
}
