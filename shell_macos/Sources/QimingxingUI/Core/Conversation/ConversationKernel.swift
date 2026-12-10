import Foundation
import CoreGraphics

// MARK: - Thread ID Helpers

enum ConversationThreadID {
    static let ephemeralSurfacePrefix = "surface_"

    static func generate() -> String {
        let hex = UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(12).lowercased()
        return "th_\(hex)"
    }

    static func normalize(_ raw: String?) -> String? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty || trimmed.lowercased() == "default" {
            return nil
        }
        return trimmed
    }

    static func isEphemeralSurface(_ raw: String?) -> Bool {
        guard let normalized = normalize(raw) else { return false }
        return normalized.hasPrefix(ephemeralSurfacePrefix)
    }

    static func surfaceThreadID(surface: String, scopeID: String) -> String {
        let safeSurface = surface.replacingOccurrences(of: "[^A-Za-z0-9_-]", with: "_", options: .regularExpression)
        let safeScope = scopeID.replacingOccurrences(of: "[^A-Za-z0-9_-]", with: "_", options: .regularExpression)
        let trimmedScope = String(safeScope.prefix(36))
        return "\(ephemeralSurfacePrefix)\(safeSurface)_\(trimmedScope.isEmpty ? "default" : trimmedScope)"
    }
}

// MARK: - Turn ID Helpers

/// Canonical turn identity across BrainClient, WorkspaceStore, and QuickEntry projection.
/// Stored workspace item IDs always use exactly one `turn_` prefix.
enum ConversationTurnID {
    static let prefix = "turn_"

    static func normalize(_ raw: String?) -> String? {
        guard let raw else { return nil }
        var value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while value.hasPrefix(prefix) {
            value.removeFirst(prefix.count)
        }
        return value.isEmpty ? nil : value
    }

    static func storageID(_ raw: String?) -> String? {
        guard let normalized = normalize(raw) else { return nil }
        return prefix + normalized
    }

    static func isSame(_ lhs: String?, _ rhs: String?) -> Bool {
        guard let lhs = normalize(lhs), let rhs = normalize(rhs) else { return false }
        return lhs == rhs
    }
}

// MARK: - Handoff Contract (H1 / H2)

/// Typed handoff payload carried on `.qmxOpenWorkspace` when jumping from QuickEntry
/// (or another surface) into a specific conversation thread & turn anchor in Workspace.
struct WorkspaceHandoff: Equatable, Sendable {
    let threadID: String
    let anchorTurnID: String?
    let source: String

    init(threadID: String, anchorTurnID: String? = nil, source: String = "quick_entry") {
        self.threadID = threadID
        self.anchorTurnID = anchorTurnID
        self.source = source
    }

    static func fromNotification(_ note: Notification) -> WorkspaceHandoff? {
        if let direct = note.object as? WorkspaceHandoff {
            return direct
        }
        if let info = note.userInfo,
           let threadID = info["threadID"] as? String,
           !threadID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return WorkspaceHandoff(
                threadID: threadID,
                anchorTurnID: info["anchorTurnID"] as? String,
                source: (info["source"] as? String) ?? "unknown"
            )
        }
        return nil
    }
}

// MARK: - Unified Turn Phase Model

enum ConversationTurnPhase: String, Equatable, Sendable {
    case queued
    case thinking
    case tooling
    case streaming
    case completed
    case cancelled
    case error

    var isActive: Bool {
        switch self {
        case .queued, .thinking, .tooling, .streaming:
            return true
        case .completed, .cancelled, .error:
            return false
        }
    }

    static func resolve(
        status: String,
        isLive: Bool,
        hasAnswer: Bool,
        hasCards: Bool,
        isReasoning: Bool,
        toolStatusText: String,
        isStale: Bool = false
    ) -> ConversationTurnPhase {
        let normalizedStatus = status.lowercased()
        if normalizedStatus == "cancelled" { return .cancelled }
        if normalizedStatus == "error" || normalizedStatus == "failed" { return .error }

        if isLive {
            let trimmedTool = toolStatusText.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmedTool.isEmpty {
                return .tooling
            }
            if hasAnswer || hasCards {
                return .streaming
            }
            if isReasoning || normalizedStatus == "streaming" {
                return .thinking
            }
            return .queued
        }

        if normalizedStatus == "streaming" {
            return hasAnswer || hasCards ? .streaming : .thinking
        }
        if normalizedStatus == "waiting" {
            return isStale ? .cancelled : .queued
        }
        return .completed
    }
}

// MARK: - Shared Per-Thread Composer Draft (H3)

struct ComposerDraft: Equatable {
    var text: String = ""
    var attachments: [StagedAttachment] = []
    var contextRefs: [QuickEntryContextRef] = []
    var selectedSkillIDs: [String] = []

    var isEmpty: Bool {
        text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && attachments.isEmpty
            && contextRefs.isEmpty
            && selectedSkillIDs.isEmpty
    }
}

// MARK: - Workspace Sticky-Bottom Scroll State Machine (P0 / F10)

/// Pure state machine governing bottom-follow streaming scroll in Workspace ThreadDetail.
/// Auto-scroll only fires when the user is within `bottomSnapThreshold` (24pt) of the bottom.
struct StickyBottomScrollState: Equatable, Sendable {
    static let bottomSnapThreshold: CGFloat = 24.0

    private(set) var isPinnedToBottom: Bool = true
    private(set) var hasUnreadBelow: Bool = false

    mutating func updateDistanceFromBottom(_ distance: CGFloat) {
        let clamped = max(0, distance)
        let pinned = clamped <= Self.bottomSnapThreshold
        isPinnedToBottom = pinned
        if pinned {
            hasUnreadBelow = false
        }
    }

    /// Returns true if the caller should auto-scroll to the bottom anchor.
    @discardableResult
    mutating func handleStreamGrowth() -> Bool {
        if isPinnedToBottom {
            return true
        }
        hasUnreadBelow = true
        return false
    }

    /// Force-anchors to bottom (used when user explicitly submits a new turn or taps "回到底部").
    mutating func forceAnchorToBottom() {
        isPinnedToBottom = true
        hasUnreadBelow = false
    }

    /// Detaches from bottom anchor (used when handoff jumps to an explicit anchorTurnID).
    mutating func detachForAnchorJump() {
        isPinnedToBottom = false
        hasUnreadBelow = false
    }
}

// MARK: - Brain REST API DTOs (/api/threads)

struct ThreadSummaryDTO: Equatable, Sendable, Identifiable {
    let threadId: String
    let title: String
    let status: String
    let startedAt: Date
    let updatedAt: Date
    let rollingSummary: String
    let turnCount: Int
    let messageCount: Int
    let preview: String

    var id: String { threadId }

    init?(dict: [String: Any]) {
        guard let tid = dict["thread_id"] as? String, !tid.isEmpty else { return nil }
        self.threadId = tid
        self.title = (dict["title"] as? String) ?? ""
        self.status = (dict["status"] as? String) ?? "active"
        self.startedAt = Date(timeIntervalSince1970: (dict["started_at"] as? Double) ?? Date().timeIntervalSince1970)
        self.updatedAt = Date(timeIntervalSince1970: (dict["updated_at"] as? Double) ?? Date().timeIntervalSince1970)
        self.rollingSummary = (dict["rolling_summary"] as? String) ?? ""
        self.turnCount = (dict["turn_count"] as? Int) ?? 0
        self.messageCount = (dict["message_count"] as? Int) ?? 0
        self.preview = (dict["preview"] as? String) ?? ""
    }
}

struct ThreadTurnDTO: Equatable, Sendable, Identifiable {
    let turnId: String
    let prompt: String
    let answer: String
    let createdAt: Date
    let updatedAt: Date
    let sources: [SourceItem]
    let media: [MediaItem]
    let cards: [OutputCardItem]

    var id: String { turnId }

    init?(dict: [String: Any]) {
        guard let tid = dict["turn_id"] as? String, !tid.isEmpty else { return nil }
        self.turnId = tid
        self.prompt = (dict["prompt"] as? String) ?? ""
        self.answer = (dict["answer"] as? String) ?? ""
        self.createdAt = Date(timeIntervalSince1970: (dict["created_at"] as? Double) ?? Date().timeIntervalSince1970)
        self.updatedAt = Date(timeIntervalSince1970: (dict["updated_at"] as? Double) ?? Date().timeIntervalSince1970)
        self.sources = ((dict["sources"] as? [[String: Any]]) ?? []).compactMap(SourceItem.init(dict:))
        self.media = ((dict["media"] as? [[String: Any]]) ?? []).compactMap(MediaItem.init(dict:))
        self.cards = ((dict["cards"] as? [[String: Any]]) ?? []).compactMap(OutputCardItem.init(dict:))
    }
}

struct ThreadDetailDTO: Equatable, Sendable {
    let threadId: String
    let title: String
    let status: String
    let startedAt: Date
    let updatedAt: Date
    let rollingSummary: String
    let turns: [ThreadTurnDTO]

    init?(dict: [String: Any]) {
        guard let tid = dict["thread_id"] as? String, !tid.isEmpty else { return nil }
        self.threadId = tid
        self.title = (dict["title"] as? String) ?? ""
        self.status = (dict["status"] as? String) ?? "active"
        self.startedAt = Date(timeIntervalSince1970: (dict["started_at"] as? Double) ?? Date().timeIntervalSince1970)
        self.updatedAt = Date(timeIntervalSince1970: (dict["updated_at"] as? Double) ?? Date().timeIntervalSince1970)
        self.rollingSummary = (dict["rolling_summary"] as? String) ?? ""
        self.turns = ((dict["turns"] as? [[String: Any]]) ?? []).compactMap(ThreadTurnDTO.init(dict:))
    }
}
