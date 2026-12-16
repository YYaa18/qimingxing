import XCTest
@testable import QimingxingUI

@MainActor
final class QuickEntryComponentAuditTests: XCTestCase {
    func testInputExtraHeightDistinguishesCJKAndASCIIVisualWidth() {
        XCTAssertEqual(QuickEntryLayout.inputExtraHeight(for: ""), 0)

        // 50 ASCII characters fit comfortably on a single 17pt spotlight line (~27 visual units <= 30)
        let asciiSingleLine = String(repeating: "a", count: 50)
        XCTAssertEqual(
            QuickEntryLayout.inputExtraHeight(for: asciiSingleLine),
            0,
            "50 ASCII chars should not falsely expand into multi-line input height"
        )

        // 65 ASCII characters wrap cleanly to 2 lines (~35.1 visual units -> 2 lines -> 24pt extra)
        let asciiTwoLines = String(repeating: "a", count: 65)
        XCTAssertEqual(QuickEntryLayout.inputExtraHeight(for: asciiTwoLines), 24)

        // 35 CJK characters exceed 30 wide units and wrap to 2 lines (24pt extra)
        let cjkTwoLines = String(repeating: "启", count: 35)
        XCTAssertEqual(QuickEntryLayout.inputExtraHeight(for: cjkTwoLines), 24)

        // Explicit newlines grow line-by-line up to the 8-extra-line cap (192pt)
        let tenLines = Array(repeating: "x", count: 12).joined(separator: "\n")
        XCTAssertEqual(QuickEntryLayout.inputExtraHeight(for: tenLines), 8 * 24)
    }

    func testEscapeCascadePrioritizesActiveDrawerThenOverlaysThenWingThenPanel() {
        XCTAssertEqual(
            QuickEntryLayout.resolveEscapeAction(
                activeDrawer: .skill,
                showSourcesDrawer: true,
                showEarlierTurnsDrawer: true,
                isWorkspaceWingOpen: true
            ),
            .closeDrawer(.skill)
        )
        XCTAssertEqual(
            QuickEntryLayout.resolveEscapeAction(
                activeDrawer: .none,
                showSourcesDrawer: true,
                showEarlierTurnsDrawer: true,
                isWorkspaceWingOpen: true
            ),
            .closeSources
        )
        XCTAssertEqual(
            QuickEntryLayout.resolveEscapeAction(
                activeDrawer: .none,
                showSourcesDrawer: false,
                showEarlierTurnsDrawer: true,
                isWorkspaceWingOpen: true
            ),
            .closeEarlierTurns
        )
        XCTAssertEqual(
            QuickEntryLayout.resolveEscapeAction(
                activeDrawer: .none,
                showSourcesDrawer: false,
                showEarlierTurnsDrawer: false,
                isWorkspaceWingOpen: true
            ),
            .closeWing
        )
        XCTAssertEqual(
            QuickEntryLayout.resolveEscapeAction(
                activeDrawer: .none,
                showSourcesDrawer: false,
                showEarlierTurnsDrawer: false,
                isWorkspaceWingOpen: false
            ),
            .closePanel
        )
    }

    func testHasVisibleContextStripCoversAllContextSources() {
        let state = QuickEntryInputState()
        XCTAssertFalse(state.hasVisibleContextStrip)

        state.contextRefs = [
            QuickEntryContextCandidate(kind: "live_doc", ref: "docs/a.md", title: "A", subtitle: "", revision: nil).asRef
        ]
        XCTAssertTrue(state.hasVisibleContextStrip)
        state.contextRefs = []
        XCTAssertFalse(state.hasVisibleContextStrip)

        state.selectedSkillIDs = ["code-review"]
        XCTAssertTrue(state.hasVisibleContextStrip)
        state.selectedSkillIDs = []
        XCTAssertFalse(state.hasVisibleContextStrip)

        state.targetWorkerSlug = "doc_secretary"
        XCTAssertTrue(state.hasVisibleContextStrip)

        state.resetForNewMessage()
        XCTAssertNil(state.targetWorkerSlug)
        XCTAssertNil(state.targetWorkerDisplayName)
        XCTAssertFalse(state.hasVisibleContextStrip)
    }

    func testCompletedStatusSummaryFormatsToolsAndFallback() {
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "", elapsedSec: 0.42),
            "已完成 · 0.4s"
        )
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "正在思考与调度…", elapsedSec: 1.26),
            "已完成思考 · 1.3s"
        )
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "正在联网检索…", elapsedSec: 2.0),
            "已联网检索 · 2.0s"
        )
    }

    func testQuickEntryLayoutWidthAlignmentInvariant() {
        XCTAssertEqual(
            QuickEntryLayout.answerWidth,
            QuickEntryLayout.chatWidth - QuickEntryLayout.stageInset * 2,
            "Answer scroll width must match chatWidth minus symmetrical stageInset"
        )
    }
}
