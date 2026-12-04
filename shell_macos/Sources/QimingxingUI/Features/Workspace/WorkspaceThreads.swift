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

    var displayTitle: String {
        let trivialSignOffs: Set<String> = [
            "好的", "好", "谢谢", "感谢", "收到", "明白", "嗯", "哦", "ok", "okay",
            "晚安", "睡了", "睡了，明天再说", "明天见", "拜拜", "再见"
        ]
        let nonEmpty = turns
            .map { $0.prompt.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        if let meaningful = nonEmpty.last(where: { prompt in
            let lower = prompt.lowercased()
            return prompt.count > 10 && !trivialSignOffs.contains(lower)
        }) {
            return meaningful
        }
        return nonEmpty.last ?? "对话"
    }

    static func isStaleWaiting(_ item: WorkspaceItem, now: Date = Date()) -> Bool {
        item.status == "waiting" && now.timeIntervalSince(item.updatedAt) > 600
    }

    var preview: String {
        guard let lastWithBody = turns.last(where: { !$0.body.isEmpty }) else {
            if let last = turns.last, last.status == "waiting" {
                return Self.isStaleWaiting(last) ? "未完成" : "等待回复…"
            }
            return ""
        }
        var flat = lastWithBody.body
            .components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first(where: { !$0.isEmpty && !$0.hasPrefix("```") }) ?? ""
        for token in ["**", "`", "## ", "# ", "- "] {
            flat = flat.replacingOccurrences(of: token, with: "")
        }
        return flat.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var isStreaming: Bool {
        turns.last?.status == "streaming"
    }

    var isGeneratingReply: Bool {
        guard let last = turns.last else { return false }
        if last.status == "streaming" { return true }
        if last.status == "waiting" && !Self.isStaleWaiting(last) { return true }
        return false
    }

    static func group(_ answers: [WorkspaceItem]) -> [WorkspaceThread] {
        let calendar = Calendar.current
        let ordered = answers.sorted { $0.createdAt < $1.createdAt }
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyyMMdd"

        var buckets: [String: [WorkspaceItem]] = [:]
        for item in ordered {
            let key: String
            if let explicit = item.threadId?.trimmingCharacters(in: .whitespacesAndNewlines),
               !explicit.isEmpty {
                key = explicit
            } else {
                let day = calendar.startOfDay(for: item.createdAt)
                key = "thread_\(formatter.string(from: day))"
            }
            buckets[key, default: []].append(item)
        }

        return buckets.compactMap { key, turns -> WorkspaceThread? in
            guard let firstTurn = turns.first else { return nil }
            let day = calendar.startOfDay(for: firstTurn.createdAt)
            return WorkspaceThread(
                id: key,
                day: day,
                turns: turns
            )
        }
        .sorted { $0.updatedAt > $1.updatedAt }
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
