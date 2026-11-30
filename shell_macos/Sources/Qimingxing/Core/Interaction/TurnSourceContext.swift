import Foundation

/// The intent of a selected-text turn. `default` is an ordinary question;
/// `insert` is a cursor-entry turn whose result is inserted at the target
/// app's insertion point; the rest are produced by Services / hotkey entries.
enum TurnMode: String, Codable, CaseIterable, Sendable {
    case `default`
    case rewrite
    case explain
    case summarize
    case insert

    var label: String {
        switch self {
        case .default: return "普通"
        case .rewrite: return "改写"
        case .explain: return "解释"
        case .summarize: return "总结"
        case .insert: return "插入"
        }
    }
}

/// Everything needed to write a result back to the app that supplied the
/// selection. Captured when the entry fires; validated again before writing.
struct TurnSourceContext: Equatable, Sendable {
    let appName: String
    let bundleId: String
    let pid: pid_t
    let windowTitle: String?
    let selectedText: String
    let isEditable: Bool
    let capturedAt: Date
    let selectionRange: NSRange?

    init(
        appName: String,
        bundleId: String,
        pid: pid_t,
        windowTitle: String? = nil,
        selectedText: String,
        isEditable: Bool,
        capturedAt: Date = Date(),
        selectionRange: NSRange? = nil
    ) {
        self.appName = appName
        self.bundleId = bundleId
        self.pid = pid
        self.windowTitle = windowTitle
        self.selectedText = selectedText
        self.isEditable = isEditable
        self.capturedAt = capturedAt
        self.selectionRange = selectionRange
    }
}

/// Snapshot kept for the 10-second local undo. The target app's own undo
/// stack is not assumed to contain AX writes.
struct UndoReplacementSnapshot: Equatable, Sendable {
    let targetPid: pid_t
    let bundleId: String
    let originalText: String
    let insertedText: String
    let startLocationUTF16: Int?
    let writtenAt: Date

    init(
        targetPid: pid_t,
        bundleId: String,
        originalText: String,
        insertedText: String,
        startLocationUTF16: Int? = nil,
        writtenAt: Date = Date()
    ) {
        self.targetPid = targetPid
        self.bundleId = bundleId
        self.originalText = originalText
        self.insertedText = insertedText
        self.startLocationUTF16 = startLocationUTF16
        self.writtenAt = writtenAt
    }
}

/// Snapshot kept for the 10-second local undo of an insertion. There is no
/// original text to restore; undo removes the exact range we inserted after
/// re-selecting and verifying it.
struct UndoInsertionSnapshot: Equatable, Sendable {
    let targetPid: pid_t
    let bundleId: String
    let insertedText: String
    let startLocationUTF16: Int?
    let writtenAt: Date

    init(
        targetPid: pid_t,
        bundleId: String,
        insertedText: String,
        startLocationUTF16: Int? = nil,
        writtenAt: Date = Date()
    ) {
        self.targetPid = targetPid
        self.bundleId = bundleId
        self.insertedText = insertedText
        self.startLocationUTF16 = startLocationUTF16
        self.writtenAt = writtenAt
    }
}

/// Write-back is allowed when the frontmost app is the source app or this app
/// (clicking the QE action moves focus to Qimingxing). A third app means the
/// user moved on; copy instead of writing.
enum GhostWriteFocusPolicy {
    static func canWrite(
        frontmostBundleId: String?,
        frontmostPid: pid_t?,
        selfBundleId: String?,
        sourcePid: pid_t?,
        isEditable: Bool
    ) -> Bool {
        guard isEditable,
              let frontmostBundleId,
              let frontmostPid
        else { return false }
        if let selfBundleId, frontmostBundleId == selfBundleId {
            return true
        }
        return frontmostPid == sourcePid
    }
}

enum CardActionRoute: Equatable, Sendable {
    case local
    case remote
    case ignore
}

/// Client-side whitelist. Local actions never leave the app; only
/// `more_hint` is allowed to open a new Brain turn.
enum CardActionRouter {
    static let localActions: Set<String> = [
        "dismiss", "copy", "insert", "replace", "save", "open",
    ]
    static let remoteActions: Set<String> = ["more_hint"]

    static func route(_ actionId: String) -> CardActionRoute {
        if localActions.contains(actionId) { return .local }
        if remoteActions.contains(actionId) { return .remote }
        return .ignore
    }
}
