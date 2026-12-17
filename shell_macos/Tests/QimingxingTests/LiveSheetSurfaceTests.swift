import AppKit
import SwiftUI
import XCTest
import WebKit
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

    func testSmartTableWebViewIsNotWrappedInNativeScrollView() throws {
        let pane = WorkspaceSmartTablePane(
            payload: ["sheet_path": "test.qtable.json", "revision": "r1"],
            bridge: LiveSheetSurfaceBridge(),
            onFetchProposals: { _ in [] },
            onApplyProposal: { _ in (true, "") },
            onRejectProposal: { _ in (true, "") },
            onFetchScripts: { _ in [:] },
            onRunScript: { _, _, _, _, _ in [:] },
            onPromoteScript: { _, _, _, _ in (true, "") },
            onAskAI: { _, _, _, _, _, _, _, _ in },
            onSaveOps: { _, _, _ in (true, "", "r2") },
            onAIFill: { _, _, _, _, _ in (true, "", "p1", 0) },
            onApproveScript: { _, _, _ in (true, "") },
            onSaveScript: { _, _, _, _, _, _ in (true, "") },
            onDeleteScript: { _, _, _ in (true, "") },
            onUploadAttachment: { _, _ in (true, "", nil) },
            onDownloadAttachment: { _ in (true, "", Data()) },
            onProposalApplied: {}
        )
        let host = NSHostingView(rootView: pane)
        host.frame = NSRect(x: 0, y: 0, width: 900, height: 600)
        host.layoutSubtreeIfNeeded()

        let webView = try XCTUnwrap(Self.findWKWebView(in: host))
        XCTAssertNil(webView.enclosingScrollView, "Native outer scrolling causes the blue focus ring and overlapping content")
        XCTAssertEqual(webView.focusRingType.rawValue, 0)
    }

    private static func findWKWebView(in view: NSView) -> WKWebView? {
        if let webView = view as? WKWebView { return webView }
        for subview in view.subviews {
            if let found = findWKWebView(in: subview) { return found }
        }
        return nil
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

        let workbook = BrainClient.sheetSummary(from: [
            "sheet_path": "budget.qsheet.json",
            "title": "预算",
            "revision": "wb123",
            "row_count": 30,
            "column_count": 12,
        ])
        XCTAssertEqual(workbook?.path, "budget.qsheet.json")
        XCTAssertEqual(workbook?.rowCount, 30)
        XCTAssertEqual(workbook?.columnCount, 12)
    }

    func testApplySavedSheetPayloadUpdatesMatchingWorkbookInPlace() {
        let store = WorkspaceStore(
            previewSheetSummaries: [],
            sheetPayload: [
                "kind": "workbook",
                "sheet_path": "budget.qsheet.json",
                "title": "Q4 预算",
                "revision": "rev1",
                "active_sheet": "s1",
            ]
        )

        store.applySavedSheetPayload(
            path: "other.qsheet.json",
            table: ["title": "不应覆盖", "active_sheet": "s2"],
            revision: "rev_other"
        )
        XCTAssertEqual(store.sheetPayload?["revision"] as? String, "rev1")
        XCTAssertEqual(store.sheetPayload?["title"] as? String, "Q4 预算")

        store.applySavedSheetPayload(
            path: "budget.qsheet.json",
            table: ["title": "Q4 预算（已修）", "active_sheet": "s2"],
            revision: "rev2"
        )
        XCTAssertEqual(store.sheetPayload?["revision"] as? String, "rev2")
        XCTAssertEqual(store.sheetPayload?["title"] as? String, "Q4 预算（已修）")
        XCTAssertEqual(store.sheetPayload?["active_sheet"] as? String, "s2")
    }

    func testToolbarStateTracksWorkbookHighlightAndReadOnly() {
        let bridge = LiveSheetSurfaceBridge()
        bridge.updateToolbarState([
            "kind": "workbook",
            "read_only": true,
            "highlight_active": true,
            "highlight_label": "已高亮 2 处超支区域",
        ])
        XCTAssertEqual(bridge.toolbarState.kind, "workbook")
        XCTAssertTrue(bridge.toolbarState.readOnly)
        XCTAssertTrue(bridge.toolbarState.wbHighlightActive)
        XCTAssertEqual(bridge.toolbarState.wbHighlightLabel, "已高亮 2 处超支区域")

        bridge.updateToolbarState([
            "kind": "workbook",
            "highlight_active": false,
            "highlight_label": "",
        ])
        XCTAssertFalse(bridge.toolbarState.wbHighlightActive)
        XCTAssertEqual(bridge.toolbarState.wbHighlightLabel, "")
    }
}
