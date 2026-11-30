import XCTest
@testable import QimingxingUI

final class TurnSourceContextTests: XCTestCase {
    func testTurnModeRawValues() {
        XCTAssertEqual(TurnMode.default.rawValue, "default")
        XCTAssertEqual(TurnMode(rawValue: "rewrite"), .rewrite)
        XCTAssertEqual(TurnMode(rawValue: "explain"), .explain)
        XCTAssertEqual(TurnMode(rawValue: "summarize"), .summarize)
        XCTAssertEqual(TurnMode(rawValue: "insert"), .insert)
        XCTAssertEqual(TurnMode.insert.label, "插入")
        XCTAssertNil(TurnMode(rawValue: "chat"))
    }

    func testUndoInsertionSnapshotKeepsRangeWithoutOriginalText() {
        let writtenAt = Date(timeIntervalSince1970: 1_700_000_200)
        let snapshot = UndoInsertionSnapshot(
            targetPid: 42,
            bundleId: "com.apple.TextEdit",
            insertedText: "插入的正文",
            startLocationUTF16: 11,
            writtenAt: writtenAt
        )

        XCTAssertEqual(snapshot.insertedText, "插入的正文")
        XCTAssertEqual(snapshot.startLocationUTF16, 11)
        XCTAssertEqual(snapshot.writtenAt, writtenAt)
        XCTAssertEqual(snapshot.targetPid, 42)
    }

    func testTurnSourceContextCarriesSelectionAndEditability() {
        let capturedAt = Date(timeIntervalSince1970: 1_700_000_000)
        let context = TurnSourceContext(
            appName: "Notes",
            bundleId: "com.apple.Notes",
            pid: 42,
            windowTitle: "Note",
            selectedText: "原文",
            isEditable: true,
            capturedAt: capturedAt,
            selectionRange: NSRange(location: 3, length: 2)
        )

        XCTAssertEqual(context.appName, "Notes")
        XCTAssertEqual(context.bundleId, "com.apple.Notes")
        XCTAssertEqual(context.pid, 42)
        XCTAssertEqual(context.windowTitle, "Note")
        XCTAssertEqual(context.selectedText, "原文")
        XCTAssertTrue(context.isEditable)
        XCTAssertEqual(context.capturedAt, capturedAt)
        XCTAssertEqual(context.selectionRange, NSRange(location: 3, length: 2))
    }

    func testUndoSnapshotKeepsOriginalAndInsertedText() {
        let writtenAt = Date(timeIntervalSince1970: 1_700_000_100)
        let snapshot = UndoReplacementSnapshot(
            targetPid: 42,
            bundleId: "com.apple.TextEdit",
            originalText: "原文",
            insertedText: "改写",
            startLocationUTF16: 7,
            writtenAt: writtenAt
        )

        XCTAssertEqual(snapshot.originalText, "原文")
        XCTAssertEqual(snapshot.insertedText, "改写")
        XCTAssertEqual(snapshot.startLocationUTF16, 7)
        XCTAssertEqual(snapshot.writtenAt, writtenAt)
    }

    func testCardActionRouterUsesLocalWhitelist() {
        XCTAssertEqual(CardActionRouter.route("dismiss"), .local)
        XCTAssertEqual(CardActionRouter.route("copy"), .local)
        XCTAssertEqual(CardActionRouter.route("insert"), .local)
        XCTAssertEqual(CardActionRouter.route("replace"), .local)
        XCTAssertEqual(CardActionRouter.route("save"), .local)
        XCTAssertEqual(CardActionRouter.route("open"), .local)
    }

    func testCardActionRouterOnlySendsMoreHintRemotely() {
        XCTAssertEqual(CardActionRouter.route("more_hint"), .remote)
        XCTAssertEqual(CardActionRouter.route("delete_everything"), .ignore)
        XCTAssertEqual(CardActionRouter.route(""), .ignore)
    }

    func testRewritePayloadStripsOneOuterFence() {
        XCTAssertEqual(qmxCleanRewritePayload("```\n改写后的正文\n```"), "改写后的正文")
    }

    func testRewritePayloadKeepsPlainText() {
        XCTAssertEqual(qmxCleanRewritePayload("普通改写结果"), "普通改写结果")
    }

    func testRewritePayloadUnwrapsCodeResult() {
        let text = """
        ```swift
        let x = 1
        ```
        """
        XCTAssertEqual(qmxCleanRewritePayload(text), "let x = 1")
    }

    func testFocusPolicyAllowsSelfOrSourceApp() {
        XCTAssertTrue(
            GhostWriteFocusPolicy.canWrite(
                frontmostBundleId: "com.qimingxing.desktop",
                frontmostPid: 10,
                selfBundleId: "com.qimingxing.desktop",
                sourcePid: 42,
                isEditable: true
            )
        )
        XCTAssertTrue(
            GhostWriteFocusPolicy.canWrite(
                frontmostBundleId: "com.apple.TextEdit",
                frontmostPid: 42,
                selfBundleId: "com.qimingxing.desktop",
                sourcePid: 42,
                isEditable: true
            )
        )
    }

    func testFocusPolicyBlocksThirdAppAndReadOnlySelection() {
        XCTAssertFalse(
            GhostWriteFocusPolicy.canWrite(
                frontmostBundleId: "com.apple.Safari",
                frontmostPid: 99,
                selfBundleId: "com.qimingxing.desktop",
                sourcePid: 42,
                isEditable: true
            )
        )
        XCTAssertFalse(
            GhostWriteFocusPolicy.canWrite(
                frontmostBundleId: "com.apple.Safari",
                frontmostPid: 42,
                selfBundleId: "com.qimingxing.desktop",
                sourcePid: 42,
                isEditable: false
            )
        )
    }
}
