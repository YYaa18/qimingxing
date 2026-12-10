import XCTest
@testable import QimingxingUI

@MainActor
final class ConversationKernelTests: XCTestCase {

    func testThreadIDGenerationNormalizationAndSurfaceDetection() {
        let generated = ConversationThreadID.generate()
        XCTAssertTrue(generated.hasPrefix("th_"))
        XCTAssertEqual(generated.count, 15)

        XCTAssertNil(ConversationThreadID.normalize(nil))
        XCTAssertNil(ConversationThreadID.normalize(""))
        XCTAssertNil(ConversationThreadID.normalize("   "))
        XCTAssertNil(ConversationThreadID.normalize("default"))
        XCTAssertNil(ConversationThreadID.normalize("DEFAULT"))
        XCTAssertEqual(ConversationThreadID.normalize("  th_abc123  "), "th_abc123")

        let sheetThread = ConversationThreadID.surfaceThreadID(surface: "sheet", scopeID: "sheets/sales.qtable.json")
        XCTAssertTrue(ConversationThreadID.isEphemeralSurface(sheetThread))
        XCTAssertFalse(ConversationThreadID.isEphemeralSurface(generated))
    }

    func testWorkspaceHandoffDecodesDirectObjectAndUserInfo() {
        let handoff = WorkspaceHandoff(threadID: "th_0123456789ab", anchorTurnID: "turn_99", source: "quick_entry")
        let directNote = Notification(name: .qmxOpenWorkspace, object: handoff)
        XCTAssertEqual(WorkspaceHandoff.fromNotification(directNote), handoff)

        let infoNote = Notification(
            name: .qmxOpenWorkspace,
            object: nil,
            userInfo: [
                "threadID": "th_0123456789ab",
                "anchorTurnID": "turn_99",
                "source": "quick_entry",
            ]
        )
        XCTAssertEqual(WorkspaceHandoff.fromNotification(infoNote), handoff)

        let legacyTaskNote = Notification(name: .qmxOpenWorkspace, object: "bg_task_1")
        XCTAssertNil(WorkspaceHandoff.fromNotification(legacyTaskNote))
    }

    func testStickyBottomScrollStateHonors24ptThreshold() {
        var state = StickyBottomScrollState()
        XCTAssertTrue(state.isPinnedToBottom)
        XCTAssertFalse(state.hasUnreadBelow)

        // Within <= 24pt stays pinned and auto-scrolls on stream growth
        state.updateDistanceFromBottom(20)
        XCTAssertTrue(state.isPinnedToBottom)
        XCTAssertTrue(state.handleStreamGrowth())
        XCTAssertFalse(state.hasUnreadBelow)

        // Scrolling up > 24pt detaches auto-scroll and flags unread on growth
        state.updateDistanceFromBottom(120)
        XCTAssertFalse(state.isPinnedToBottom)
        XCTAssertFalse(state.handleStreamGrowth())
        XCTAssertTrue(state.hasUnreadBelow)

        // Returning within <= 24pt re-pins and clears unread badge
        state.updateDistanceFromBottom(12)
        XCTAssertTrue(state.isPinnedToBottom)
        XCTAssertFalse(state.hasUnreadBelow)

        // Explicit anchor jump detaches without unread badge; forceAnchorToBottom re-pins
        state.detachForAnchorJump()
        XCTAssertFalse(state.isPinnedToBottom)
        XCTAssertFalse(state.hasUnreadBelow)
        state.forceAnchorToBottom()
        XCTAssertTrue(state.isPinnedToBottom)
    }

    func testTurnPhaseResolutionCoversLifecycle() {
        XCTAssertEqual(
            ConversationTurnPhase.resolve(
                status: "waiting",
                isLive: true,
                hasAnswer: false,
                hasCards: false,
                isReasoning: false,
                toolStatusText: ""
            ),
            .queued
        )
        XCTAssertEqual(
            ConversationTurnPhase.resolve(
                status: "waiting",
                isLive: true,
                hasAnswer: false,
                hasCards: false,
                isReasoning: true,
                toolStatusText: ""
            ),
            .thinking
        )
        XCTAssertEqual(
            ConversationTurnPhase.resolve(
                status: "streaming",
                isLive: true,
                hasAnswer: false,
                hasCards: false,
                isReasoning: false,
                toolStatusText: "检索本地资料…"
            ),
            .tooling
        )
        XCTAssertEqual(
            ConversationTurnPhase.resolve(
                status: "streaming",
                isLive: true,
                hasAnswer: true,
                hasCards: false,
                isReasoning: false,
                toolStatusText: ""
            ),
            .streaming
        )
        XCTAssertEqual(
            ConversationTurnPhase.resolve(
                status: "completed",
                isLive: false,
                hasAnswer: true,
                hasCards: false,
                isReasoning: false,
                toolStatusText: ""
            ),
            .completed
        )
        XCTAssertEqual(
            ConversationTurnPhase.resolve(
                status: "cancelled",
                isLive: false,
                hasAnswer: false,
                hasCards: false,
                isReasoning: false,
                toolStatusText: ""
            ),
            .cancelled
        )
    }

    func testMakeTextPayloadIncludesExplicitThreadIDAndOmitsDefault() {
        let explicit = BrainClient.makeTextPayload(
            text: "追问",
            attachments: [],
            turnMode: nil,
            sourceText: nil,
            contextRefs: [],
            skillIDs: [],
            thinkingMode: "auto",
            permissionMode: "confirm",
            workerSlug: nil,
            allowWorkerMentionFallback: true,
            threadId: "th_aabbccddeeff"
        )
        XCTAssertEqual(explicit["thread_id"] as? String, "th_aabbccddeeff")

        let omitted = BrainClient.makeTextPayload(
            text: "默认",
            attachments: [],
            turnMode: nil,
            sourceText: nil,
            contextRefs: [],
            skillIDs: [],
            thinkingMode: "auto",
            permissionMode: "confirm",
            workerSlug: nil,
            allowWorkerMentionFallback: true,
            threadId: "default"
        )
        XCTAssertNil(omitted["thread_id"])
    }

    func testWorkspaceStorePerThreadDraftsNonAmnesiaAndSurfaceIsolation() {
        let now = Date()
        let itemA = WorkspaceItem(
            id: "turn_a1",
            kind: .answer,
            title: "线程 A",
            prompt: "线程 A 问题",
            body: "线程 A 回答",
            status: "completed",
            progress: 0,
            path: "",
            createdAt: now.addingTimeInterval(-60),
            updatedAt: now.addingTimeInterval(-50),
            threadId: "th_alpha000001"
        )
        let store = WorkspaceStore(previewItems: [itemA])

        // Activating existing thread
        store.activateBrainThread("th_alpha000001", notifyBrain: false)
        XCTAssertEqual(store.activeBrainThreadID, "th_alpha000001")

        // H3: Per-thread draft sync
        store.updateDraft(for: "th_alpha000001") { draft in
            draft.text = "尚未发送的草稿"
        }
        XCTAssertEqual(store.draft(for: "th_alpha000001").text, "尚未发送的草稿")
        XCTAssertTrue(store.draft(for: "th_other").isEmpty)

        // Surface ephemeral threads must NOT overwrite activeBrainThreadID
        let sheetThread = ConversationThreadID.surfaceThreadID(surface: "sheet", scopeID: "budget")
        store.activateBrainThread(sheetThread, notifyBrain: false)
        XCTAssertEqual(store.activeBrainThreadID, "th_alpha000001")
        store.registerTurn("t_sheet_1", inThread: sheetThread, displayPrompt: "表内公式")
        XCTAssertEqual(store.activeBrainThreadID, "th_alpha000001")
        XCTAssertNil(store.items.first(where: { $0.id == "turn_t_sheet_1" }))

        // H4: Starting a new thread keeps prior thread intact
        let fresh = store.startNewBrainThread(title: "新话题")
        XCTAssertEqual(store.activeBrainThreadID, fresh.id)
        XCTAssertNotEqual(fresh.id, "th_alpha000001")
        XCTAssertEqual(store.turns(for: "th_alpha000001").count, 1)
    }

    func testRegisterTurnCanonicalizesSinglePrefixStorageID() {
        let store = WorkspaceStore(previewItems: [])
        store.registerTurn("turn_abc123", inThread: "th_alpha000001", displayPrompt: "问题")
        XCTAssertEqual(store.items.first?.id, "turn_abc123")
        XCTAssertEqual(store.turns(for: "th_alpha000001").count, 1)
    }

    func testProjectionNeverFallsBackToSiblingThreadWhenSelectionIsEmpty() {
        let store = WorkspaceStore(previewItems: [])
        store.activateBrainThread("th_alpha000001", notifyBrain: false)
        let messages = [
            ChatEntry(id: "b-user", turnId: "turn_b1", isUser: true, meta: "我", text: "B 问题", threadId: "th_beta0000002"),
            ChatEntry(id: "b-answer", turnId: "turn_b1", isUser: false, meta: "启明星", text: "B 回答", threadId: "th_beta0000002"),
        ]

        XCTAssertNil(ConversationTurnProjection.latestTurn(
            from: messages,
            workspaceStore: store,
            currentThreadId: "th_beta0000002"
        ))
    }

    func testHistoryExcludesLatestTurnAcrossLegacyIDFormats() {
        let now = Date()
        func item(_ id: String, offset: TimeInterval) -> WorkspaceItem {
            WorkspaceItem(
                id: id,
                kind: .answer,
                title: id,
                prompt: id,
                body: id,
                status: "completed",
                progress: 0,
                path: "",
                createdAt: now.addingTimeInterval(offset),
                updatedAt: now.addingTimeInterval(offset),
                threadId: "th_alpha000001"
            )
        }
        let store = WorkspaceStore(previewItems: [
            item("turn_turn_old", offset: -20),
            item("turn_turn_new", offset: -10),
        ])
        store.activateBrainThread("th_alpha000001", notifyBrain: false)

        let history = ConversationTurnProjection.earlierTurns(
            workspaceStore: store,
            currentThreadId: nil,
            latestTurnID: "turn_new"
        )
        XCTAssertEqual(history.map(\.id), ["turn_turn_old"])
    }

    @MainActor
    func testBackgroundThreadIngestionDoesNotStealExplicitSelection() {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "test",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        let store = WorkspaceStore(brainClient: client, fileURL: nil)
        store.activateBrainThread("th_alpha000001", notifyBrain: false)

        client.messages = [
            ChatEntry(id: "b-user", turnId: "turn_b1", isUser: true, meta: "我", text: "B 问题", threadId: "th_beta0000002"),
            ChatEntry(id: "b-answer", turnId: "turn_b1", isUser: false, meta: "启明星", text: "B 回答", threadId: "th_beta0000002"),
        ]

        XCTAssertEqual(store.activeBrainThreadID, "th_alpha000001")
        XCTAssertEqual(store.turns(for: "th_beta0000002").count, 1)
    }
}
