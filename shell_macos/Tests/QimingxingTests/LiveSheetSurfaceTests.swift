import XCTest
@testable import QimingxingUI

@MainActor
final class LiveSheetSurfaceTests: XCTestCase {
    func testOfflineLiveSheetBundleExistsAndIsSelfContained() throws {
        let url = try XCTUnwrap(
            LiveSheetTableResources.indexHTMLURL(),
            "Expected bundled LiveSheetTable/index.html resource"
        )
        let html = try String(contentsOf: url, encoding: .utf8)
        XCTAssertTrue(html.contains("QMXSheet"))
        XCTAssertTrue(html.contains("sheet.load"))
        XCTAssertFalse(html.contains("<script src=\"http"))
        XCTAssertFalse(html.contains("<link rel=\"stylesheet\" href=\"http"))
    }

    func testSheetOpenSetsPendingRequestAndFocusRequiresMountedView() async {
        let bridge = LiveSheetSurfaceBridge()

        let open = await bridge.handleSurfaceAction(
            action: "sheet.open",
            args: ["sheet_path": "projects.qtable.json", "focus_row_id": "r000001"],
            timeoutMs: 3000
        )
        XCTAssertTrue(open.ok)
        XCTAssertEqual(open.status, "opened")
        XCTAssertEqual(bridge.pendingOpenRequest?.sheetPath, "projects.qtable.json")
        XCTAssertEqual(bridge.pendingOpenRequest?.focusRowId, "r000001")

        let focus = await bridge.handleSurfaceAction(
            action: "sheet.focus_row",
            args: ["row_id": "r000001"],
            timeoutMs: 1000
        )
        XCTAssertFalse(focus.ok)
        XCTAssertEqual(focus.errorCode, "not_open")

        let propose = await bridge.handleSurfaceAction(
            action: "sheet.propose_diff",
            args: ["sheet_path": "projects.qtable.json"],
            timeoutMs: 1000
        )
        XCTAssertFalse(propose.ok)
        XCTAssertEqual(propose.errorCode, "not_supported")

        let unknown = await bridge.handleSurfaceAction(
            action: "sheet.delete_table",
            args: [:],
            timeoutMs: 1000
        )
        XCTAssertFalse(unknown.ok)
        XCTAssertEqual(unknown.errorCode, "not_supported")
    }

    func testSheetContextChangedAndClearUseLiveSheetSurface() {
        let bridge = LiveSheetSurfaceBridge()
        var payloads: [[String: Any]] = []
        bridge.onSendSurfaceContext = { payloads.append($0) }

        bridge.sendContextChanged([
            "type": "sheet.context_changed",
            "sheet_path": "projects.qtable.json",
            "sheet_revision": "abc123def456",
        ])
        XCTAssertEqual(payloads.count, 1)
        XCTAssertEqual(payloads[0]["surface_id"] as? String, "workspace_live_sheet")
        XCTAssertEqual(payloads[0]["surface_type"] as? String, "live_sheet")
        XCTAssertEqual(payloads[0]["active"] as? Bool, true)
        XCTAssertNil(payloads[0]["type"])
        XCTAssertEqual(bridge.activeSheetPath, "projects.qtable.json")

        bridge.sendClearContext()
        XCTAssertEqual(payloads.count, 2)
        XCTAssertEqual(payloads[1]["active"] as? Bool, false)
        XCTAssertEqual(payloads[1]["surface_type"] as? String, "live_sheet")
        XCTAssertEqual(bridge.activeSheetPath, "")
    }

    func testSheetSummaryParserKeepsListMetadata() {
        let summary = BrainClient.sheetSummary(from: [
            "path": "projects.qtable.json",
            "title": "项目跟踪",
            "revision": "abc123def456",
            "row_count": 42,
            "column_count": 9,
        ])
        XCTAssertEqual(summary?.path, "projects.qtable.json")
        XCTAssertEqual(summary?.title, "项目跟踪")
        XCTAssertEqual(summary?.rowCount, 42)
        XCTAssertEqual(summary?.columnCount, 9)
    }
}
