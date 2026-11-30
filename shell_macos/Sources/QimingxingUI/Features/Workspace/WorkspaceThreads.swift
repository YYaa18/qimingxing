import AppKit
import Combine
import SwiftUI

// MARK: - Conversation threads

/// Answers are stored one row per turn, but the workspace presents them the way
/// people read them: one continuous conversation per day, with tasks and
/// artifacts kept as separate cards.
struct WorkspaceThread: Identifiable {
    let id: String
    let day: Date
    var turns: [WorkspaceItem]

    var startedAt: Date { turns.first?.createdAt ?? day }
    var updatedAt: Date { turns.map(\.updatedAt).max() ?? day }
    var turnCount: Int { turns.count }

    var lastPrompt: String {
        turns.last(where: { !$0.prompt.isEmpty })?.prompt ?? "对话"
    }

    var preview: String {
        guard let body = turns.last(where: { !$0.body.isEmpty })?.body else {
            return turns.last?.status == "waiting" ? "等待回复…" : ""
        }
        let flat = body
            .components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first(where: { !$0.isEmpty }) ?? ""
        return flat
    }

    var isStreaming: Bool {
        turns.last?.status == "streaming"
    }

    static func group(_ answers: [WorkspaceItem]) -> [WorkspaceThread] {
        let calendar = Calendar.current
        let ordered = answers.sorted { $0.createdAt < $1.createdAt }
        var buckets: [Date: [WorkspaceItem]] = [:]
        for item in ordered {
            let day = calendar.startOfDay(for: item.createdAt)
            buckets[day, default: []].append(item)
        }
        return buckets.keys.sorted(by: >).map { day in
            let formatter = DateFormatter()
            formatter.dateFormat = "yyyyMMdd"
            return WorkspaceThread(
                id: "thread_\(formatter.string(from: day))",
                day: day,
                turns: buckets[day, default: []]
            )
        }
    }
}

enum WorkspaceEntry: Identifiable {
    case thread(WorkspaceThread)
    case item(WorkspaceItem)

    var id: String {
        switch self {
        case .thread(let thread): return thread.id
        case .item(let item): return item.id
        }
    }

    var updatedAt: Date {
        switch self {
        case .thread(let thread): return thread.updatedAt
        case .item(let item): return item.updatedAt
        }
    }
}
