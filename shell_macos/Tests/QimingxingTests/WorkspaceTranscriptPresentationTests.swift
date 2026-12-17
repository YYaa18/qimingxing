import XCTest
@testable import QimingxingUI

final class WorkspaceTranscriptPresentationTests: XCTestCase {
    func testPlainPromptPreservesFullUserWordsWithoutInventingChips() {
        let question = "  比较 A 与 B，保留原样 /draft 和 @draft。\n再说明 [[计划]]。"
        let prompt = WorkspaceTranscriptPrompt(recorded: question)
        XCTAssertEqual(prompt.body, question)
        XCTAssertTrue(prompt.hasBody)
        XCTAssertTrue(prompt.isVisible)
        XCTAssertTrue(prompt.badges.isEmpty)

        XCTAssertFalse(WorkspaceTranscriptPrompt(recorded: "  \n ").isVisible)
    }

    func testRecordedAttachmentsKeepFullFilenamesAndStaySeparateFromPrompt() {
        let name = "跨团队交付—" + String(repeating: "Q4Release", count: 24) + ".xlsx"
        let prompt = WorkspaceTranscriptPrompt(recorded: "[附件:\(name)] [附带屏幕] 比较两份数据")
        XCTAssertEqual(prompt.body, "比较两份数据")
        XCTAssertEqual(prompt.badges.map(\.label), [name, "附带屏幕"])
        XCTAssertEqual(prompt.badges.map(\.icon), ["paperclip", "display"])

        let inputsOnly = WorkspaceTranscriptPrompt(recorded: "[附件:\(name)]")
        XCTAssertFalse(inputsOnly.hasBody)
        XCTAssertTrue(inputsOnly.isVisible)
    }

    func testLiveAttachmentMetadataDoesNotReplaceStoredPrompt() {
        let prompt = WorkspaceTranscriptPrompt(
            recorded: "用户原话\n第二行",
            liveUserText: "[附件:example.txt] 本地回退文案"
        )
        XCTAssertEqual(prompt.body, "用户原话\n第二行")
        XCTAssertEqual(prompt.badges.map(\.label), ["example.txt"])
        XCTAssertEqual(WorkspaceTranscriptPrompt(
            recorded: "[附件:saved.txt] 原话",
            liveUserText: "[附件:live.txt] 内容"
        ).badges.map(\.label), ["saved.txt"])
    }

    func testWaitingAndStreamingTurnsKeepStatusButDoNotOfferSettledActions() {
        for phase in [ConversationTurnPhase.queued, .thinking, .tooling, .streaming] {
            let pending = WorkspaceTranscriptTurnPresentation(
                phase: phase, isStreaming: phase == .streaming, hasAnswer: true, hasCards: true, hasReasoning: false
            )
            XCTAssertTrue(pending.showsStatus, phase.rawValue)
            XCTAssertFalse(pending.showsActions, phase.rawValue)
            XCTAssertFalse(pending.showsCompletedFallback, phase.rawValue)
        }
    }

    func testCompletedPlainAndCardOnlyTurnsShowActionsWithoutActiveStatus() {
        for (text, cards) in [(true, false), (false, true), (true, true)] {
            let complete = WorkspaceTranscriptTurnPresentation(
                phase: .completed, isStreaming: false, hasAnswer: text, hasCards: cards, hasReasoning: false
            )
            XCTAssertFalse(complete.showsStatus)
            XCTAssertTrue(complete.showsActions)
            XCTAssertFalse(complete.showsCompletedFallback)
        }
    }

    func testCancelledAndFailedTurnsKeepStatusAndOnlyExportExistingContent() {
        for phase in [ConversationTurnPhase.cancelled, .error] {
            let partial = WorkspaceTranscriptTurnPresentation(
                phase: phase, isStreaming: false, hasAnswer: true, hasCards: false, hasReasoning: false
            )
            XCTAssertTrue(partial.hasAnswer)
            XCTAssertTrue(partial.showsStatus)
            XCTAssertTrue(partial.showsActions)
            XCTAssertFalse(partial.showsCompletedFallback)

            let empty = WorkspaceTranscriptTurnPresentation(
                phase: phase, isStreaming: false, hasAnswer: false, hasCards: false, hasReasoning: false
            )
            XCTAssertTrue(empty.showsStatus)
            XCTAssertFalse(empty.showsActions)
            XCTAssertFalse(empty.showsCompletedFallback)
        }
    }
}
