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
    var bundlePath: String? = nil
    var wikiTopicPath: String? = nil
    var wikiTopicTitle: String? = nil
}

struct WikiPageSummary: Identifiable, Equatable, Sendable {
    let path: String
    let title: String
    let kind: String
    let summary: String
    let tags: [String]
    let updatedAt: Date
    let isPrivate: Bool
    let linkCount: Int

    var id: String { path }
}

struct WikiNeighborItem: Identifiable, Equatable, Sendable {
    let path: String
    let relation: String
    let weight: Double

    var id: String { "\(path)|\(relation)" }
}

struct WikiPageDetail: Equatable, Sendable {
    let path: String
    let title: String
    let kind: String
    let markdown: String
    let isPrivate: Bool
    let fileURL: String
    let topics: [WikiNeighborItem]
    let sources: [WikiNeighborItem]
    let pitfalls: [WikiNeighborItem]
}
