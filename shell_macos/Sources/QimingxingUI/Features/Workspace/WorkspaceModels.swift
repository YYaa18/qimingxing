import AppKit
import Combine
import SwiftUI

// MARK: - Model

enum WorkspaceKind: String, Codable, CaseIterable {
    case answer
    case task
    case artifact
    case note

    var label: String {
        switch self {
        case .answer: return "回答"
        case .task: return "任务"
        case .artifact: return "产物"
        case .note: return "笔记"
        }
    }

    var icon: String {
        switch self {
        case .answer: return "bubble.left"
        case .task: return "clock"
        case .artifact: return "doc.richtext"
        case .note: return "note.text"
        }
    }
}

struct WorkspaceItem: Identifiable, Codable, Equatable, Sendable {
    var id: String
    var kind: WorkspaceKind
    var title: String
    var prompt: String
    var body: String
    var status: String
    var progress: Int
    var path: String
    var createdAt: Date
    var updatedAt: Date
    var sources: [SourceItem]? = nil
    var media: [MediaItem]? = nil
    var cards: [OutputCardItem]? = nil
    var resultRefs: [String]? = nil
    var bundlePath: String? = nil
    var wikiTopicPath: String? = nil
    var wikiTopicTitle: String? = nil
    var reworkCount: Int? = nil
    var sandboxUsed: Bool? = nil
    var blockReason: String? = nil
    var watchdogReason: String? = nil
    var verificationStatus: String? = nil
    var verificationIssues: [String]? = nil
    var origin: String? = nil
    var threadId: String? = nil
    var resultBody: String? = nil

    var effectiveOrigin: String {
        if let origin, origin == "user" || origin == "ai" || origin == "system" {
            return origin
        }
        return kind == .note ? "user" : "ai"
    }

    var originLabel: String {
        switch effectiveOrigin {
        case "user": return "人工创建"
        case "system": return "系统命令"
        default: return "AI 产出"
        }
    }

    var isAIOrigin: Bool {
        effectiveOrigin == "ai"
    }
}

struct WikiPageSummary: Identifiable, Equatable, Sendable {
    let path: String
    let title: String
    let kind: String
    let origin: String
    let summary: String
    let tags: [String]
    let updatedAt: Date
    let isPrivate: Bool
    let linkCount: Int

    var id: String { path }

    var originLabel: String {
        switch origin {
        case "user": return "人工创建"
        case "system": return "系统命令"
        default: return "AI 产出"
        }
    }

    var isAIOrigin: Bool {
        origin == "ai"
    }

    init(
        path: String,
        title: String,
        kind: String,
        origin: String? = nil,
        summary: String,
        tags: [String],
        updatedAt: Date,
        isPrivate: Bool,
        linkCount: Int
    ) {
        self.path = path
        self.title = title
        self.kind = kind
        if let origin, origin == "user" || origin == "ai" || origin == "system" {
            self.origin = origin
        } else {
            self.origin = path.hasPrefix("docs/") ? "user" : "ai"
        }
        self.summary = summary
        self.tags = tags
        self.updatedAt = updatedAt
        self.isPrivate = isPrivate
        self.linkCount = linkCount
    }
}

struct WikiNeighborItem: Identifiable, Equatable, Sendable {
    let path: String
    let relation: String
    let weight: Double
    var title: String = ""
    var summary: String = ""
    var antiPatterns: [String] = []
    var packTags: [String] = []

    var id: String { "\(path)|\(relation)" }

    var isSkill: Bool {
        path.hasPrefix("skill:") || path.hasPrefix("pitfall:")
    }

    var displayLabel: String {
        if !title.isEmpty { return title }
        if path.hasPrefix("skill:") || path.hasPrefix("pitfall:") {
            return String(path.split(separator: ":", maxSplits: 1).last ?? "")
        }
        var name = path
        if let slash = name.lastIndex(of: "/") {
            name = String(name[name.index(after: slash)...])
        }
        if name.hasSuffix(".md") {
            name.removeLast(3)
        }
        return name
    }
}

enum WikiSaveState: Equatable, Sendable {
    case idle
    case dirty
    case saving
    case saved
    case conflict(currentRevision: String)
    case failed(String)
}

struct WikiPageDetail: Equatable, Sendable {
    let path: String
    let title: String
    let kind: String
    let origin: String
    let summary: String
    let tags: [String]
    let markdown: String
    let revision: String
    let isPrivate: Bool
    let fileURL: String
    let topics: [WikiNeighborItem]
    let sources: [WikiNeighborItem]
    let pitfalls: [WikiNeighborItem]

    var originLabel: String {
        switch origin {
        case "user": return "人工创建"
        case "system": return "系统命令"
        default: return "AI 产出"
        }
    }

    var isAIOrigin: Bool {
        origin == "ai"
    }

    init(
        path: String,
        title: String,
        kind: String,
        origin: String? = nil,
        summary: String = "",
        tags: [String] = [],
        markdown: String,
        revision: String = "",
        isPrivate: Bool,
        fileURL: String,
        topics: [WikiNeighborItem],
        sources: [WikiNeighborItem],
        pitfalls: [WikiNeighborItem]
    ) {
        self.path = path
        self.title = title
        self.kind = kind
        if let origin, origin == "user" || origin == "ai" || origin == "system" {
            self.origin = origin
        } else {
            self.origin = path.hasPrefix("docs/") ? "user" : "ai"
        }
        self.summary = summary
        self.tags = tags
        self.markdown = markdown
        self.revision = revision
        self.isPrivate = isPrivate
        self.fileURL = fileURL
        self.topics = topics
        self.sources = sources
        self.pitfalls = pitfalls
    }
}

/// Drops a tag selection when the current result set no longer contains it.
func reconciledWikiTag(
    _ selected: String,
    pages: [WikiPageSummary]
) -> String {
    guard !selected.isEmpty else { return "" }
    return pages.contains(where: { $0.tags.contains(selected) }) ? selected : ""
}

/// Keeps task block reasons human-readable and drops Python stack frames.
func sanitizedTaskReason(_ raw: String) -> String {
    let ignoredPrefixes = [
        "Traceback (most recent call last):",
        "During handling of the above exception",
        "The above exception was the direct cause",
        "File \"",
        "^",
    ]
    let lines = raw
        .components(separatedBy: .newlines)
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { line in
            !line.isEmpty && !ignoredPrefixes.contains(where: { line.hasPrefix($0) })
        }
    guard let first = lines.first(where: { !$0.hasPrefix("raise ") }) ?? lines.first else {
        return ""
    }
    let redacted = first.replacingOccurrences(
        of: #"(?<![\w])/(?:[^\s'"]+/)+[^\s'"]*"#,
        with: "<路径>",
        options: .regularExpression
    )
    return String(redacted.prefix(240))
}
