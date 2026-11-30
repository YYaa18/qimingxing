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
}
