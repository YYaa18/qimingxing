import AppKit
import XCTest
@testable import QimingxingUI

final class GhostWriteEngineTests: XCTestCase {
    func testCapturedSelectionContextRejectsBlankCapsLengthAndSummarizes() {
        XCTAssertNil(CapturedSelectionContext.make(text: "", appName: "Notes", bundleId: "com.apple.Notes"))
        XCTAssertNil(CapturedSelectionContext.make(text: "   \n\t  ", appName: "Notes", bundleId: "com.apple.Notes"))

        let singleLine = CapturedSelectionContext.make(text: "Hello 启明星", appName: "Safari", bundleId: "com.apple.Safari")
        XCTAssertNotNil(singleLine)
        XCTAssertEqual(singleLine?.lineCount, 1)
        XCTAssertEqual(singleLine?.summaryLabel, "已捕获 · Safari 选区 · 9 字")

        let multiLine = CapturedSelectionContext.make(text: "第一行\n第二行\n第三行", appName: "", bundleId: "")
        XCTAssertEqual(multiLine?.lineCount, 3)
        XCTAssertEqual(multiLine?.summaryLabel, "已捕获 · 当前应用 选区 · 3 行")

        let huge = String(repeating: "a", count: 20_000)
        let capped = CapturedSelectionContext.make(text: huge, appName: "Xcode", bundleId: "com.apple.dt.Xcode")
        XCTAssertEqual(capped?.text.count, 16_000)
    }

    @MainActor
    func testFormatPromptWithSelectionAndNormalization() throws {
        let ctx = try XCTUnwrap(
            CapturedSelectionContext.make(
                text: "let x = 1",
                appName: "Xcode",
                bundleId: "com.apple.dt.Xcode"
            )
        )
        let prompt = GhostWriteEngine.formatPromptWithSelection(
            userPrompt: "  补充类型注解  ",
            selection: ctx
        )
        XCTAssertTrue(prompt.contains("「Xcode」"))
        XCTAssertTrue(prompt.contains("let x = 1"))
        XCTAssertTrue(prompt.hasSuffix("补充类型注解"))

        let anonymousCtx = try XCTUnwrap(
            CapturedSelectionContext.make(text: "abc", appName: "", bundleId: "")
        )
        let anonPrompt = GhostWriteEngine.formatPromptWithSelection(userPrompt: "润色", selection: anonymousCtx)
        XCTAssertTrue(anonPrompt.contains("「当前应用」"))

        XCTAssertEqual(
            GhostWriteEngine.normalizeSelectionText("  第一行\r\n第二行\r第三行 \n"),
            "第一行\n第二行\n第三行"
        )
    }

    func testPasteboardSnapshotLosslessRoundTripOnIsolatedPasteboard() {
        let items: [PasteboardSnapshotItem] = [
            PasteboardSnapshotItem(entries: [
                PasteboardSnapshotItem.Entry(
                    typeRawValue: NSPasteboard.PasteboardType.string.rawValue,
                    data: Data("启明星剪贴板快照测试".utf8)
                ),
                PasteboardSnapshotItem.Entry(
                    typeRawValue: "com.qimingxing.custom.payload",
                    data: Data([0x01, 0x02, 0xFE, 0xFF])
                ),
            ])
        ]
        XCTAssertTrue(PasteboardSnapshot.roundTripVerify(items: items))
        XCTAssertTrue(PasteboardSnapshot.roundTripVerify(items: []))
    }

    @MainActor
    func testNilFrontAppAndExpiredUndoSnapshotsFailSafely() {
        XCTAssertNil(GhostWriteEngine.captureSelection(from: nil))
        XCTAssertNil(GhostWriteEngine.captureTurnSource(from: nil))
        XCTAssertNil(GhostWriteEngine.captureInsertionSource(from: nil))

        let expiredInsert = UndoInsertionSnapshot(
            targetPid: 999_999,
            bundleId: "com.example.app",
            insertedText: "hello",
            startLocationUTF16: 0,
            writtenAt: Date().addingTimeInterval(-15)
        )
        XCTAssertFalse(GhostWriteEngine.undoInsertion(expiredInsert))

        let missingRangeInsert = UndoInsertionSnapshot(
            targetPid: 999_999,
            bundleId: "com.example.app",
            insertedText: "hello",
            startLocationUTF16: nil,
            writtenAt: Date()
        )
        XCTAssertFalse(GhostWriteEngine.undoInsertion(missingRangeInsert))

        var replaceCalledWithNil = false
        GhostWriteEngine.replaceSelection(with: "   ", originalText: "old", targetApp: nil) { snap in
            replaceCalledWithNil = (snap == nil)
        }
        XCTAssertTrue(replaceCalledWithNil)

        var insertCalledWithNil = false
        GhostWriteEngine.insertAtCursor(with: "   ", targetApp: nil) { snap in
            insertCalledWithNil = (snap == nil)
        }
        XCTAssertTrue(insertCalledWithNil)
    }
}
