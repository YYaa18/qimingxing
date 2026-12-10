import Foundation

/// Shared, testable projection from BrainClient messages + WorkspaceStore into
/// the single conversation turn rendered by QuickEntry and its history strip.
@MainActor
enum ConversationTurnProjection {
    static func activeThreadID(
        workspaceStore: WorkspaceStore,
        currentThreadId: String?
    ) -> String? {
        ConversationThreadID.normalize(workspaceStore.activeBrainThreadID)
            ?? ConversationThreadID.normalize(currentThreadId)
    }

    static func latestTurn(
        from messages: [ChatEntry],
        workspaceStore: WorkspaceStore,
        currentThreadId: String?
    ) -> LiveTurn? {
        guard let activeID = activeThreadID(
            workspaceStore: workspaceStore,
            currentThreadId: currentThreadId
        ) else {
            return makeLatestTurn(from: messages)
        }

        let matching = messages.filter { message in
            if let threadID = ConversationThreadID.normalize(message.threadId) {
                return threadID == activeID
            }
            return ConversationThreadID.normalize(currentThreadId) == activeID
        }
        if let live = makeLatestTurn(from: matching) {
            return live
        }
        if let item = workspaceStore.turns(for: activeID).last {
            return LiveTurn(
                id: ConversationTurnID.storageID(item.id) ?? item.id,
                prompt: item.prompt,
                answer: item.body,
                isStreaming: item.status == "streaming",
                sources: item.sources ?? [],
                media: item.media ?? [],
                cards: item.cards ?? []
            )
        }

        // An explicitly selected empty thread must never project a sibling
        // thread's latest message.
        return nil
    }

    static func earlierTurns(
        workspaceStore: WorkspaceStore,
        currentThreadId: String?,
        latestTurnID: String?,
        limit: Int = 20
    ) -> [WorkspaceItem] {
        guard let activeID = activeThreadID(
            workspaceStore: workspaceStore,
            currentThreadId: currentThreadId
        ) else { return [] }
        let allTurns = workspaceStore.turns(for: activeID)
        guard allTurns.count > 1 else { return [] }
        let filtered = allTurns.filter { item in
            guard let latestTurnID else { return true }
            return !ConversationTurnID.isSame(item.id, latestTurnID)
        }
        return Array(filtered.suffix(max(0, limit)))
    }

    private static func makeLatestTurn(from messages: [ChatEntry]) -> LiveTurn? {
        guard let last = messages.last else { return nil }
        let turnID = ConversationTurnID.storageID(last.turnId) ?? last.turnId
        var turn = LiveTurn(id: turnID)
        for message in messages where ConversationTurnID.isSame(message.turnId, turnID) {
            if message.isUser {
                turn.prompt = message.text
            } else {
                turn.answer = qmxCleanAssistantText(message.text)
                turn.isStreaming = message.isStreaming
                turn.reasoningText = message.reasoningText
                turn.isReasoningStreaming = message.isReasoningStreaming
                turn.reasoningElapsedSec = message.reasoningElapsedSec
                turn.sources = message.sources
                turn.media = message.media
                turn.cards = message.cards
            }
        }
        return turn
    }
}

struct LiveTurn {
    let id: String
    var prompt: String = ""
    var answer: String = ""
    var isStreaming: Bool = false
    var reasoningText: String = ""
    var isReasoningStreaming: Bool = false
    var reasoningElapsedSec: Double = 0
    var sources: [SourceItem] = []
    var media: [MediaItem] = []
    var cards: [OutputCardItem] = []
}
