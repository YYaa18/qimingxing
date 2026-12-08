import WebKit
import XCTest
@testable import QimingxingUI

@MainActor
final class LiveDocSurfaceTests: XCTestCase {
    func testBrainClientHelloDeclaresBothCollaborativeSurfaces() {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "1.9.0",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        let hello = client.buildHelloPayload()
        let caps = hello["capabilities"] as? [String: Any]
        let surfaces = caps?["surfaces"] as? [String]
        XCTAssertEqual(surfaces, ["live_doc", "live_sheet"])
    }

    func testOfflineLiveDocEditorBundleExistsAndHasNoExternalCDN() throws {
        let url = try XCTUnwrap(
            LiveDocEditorResources.indexHTMLURL(),
            "Expected bundled LiveDocEditor/index.html resource"
        )
        let html = try String(contentsOf: url, encoding: .utf8)
        XCTAssertTrue(html.contains("QMXEditor") || html.contains("editor-mount"))
        XCTAssertFalse(html.contains("<script src=\"http"))
        XCTAssertFalse(html.contains("<link rel=\"stylesheet\" href=\"http"))
    }

    func testLiveDocSurfaceBridgeDocOpenProposeDiffAndContext() async {
        let bridge = LiveDocSurfaceBridge()
        var sentPayloads: [[String: Any]] = []
        bridge.onSendSurfaceContext = { payload in
            sentPayloads.append(payload)
        }

        // doc.open sets pendingOpenRequest and returns opened
        let openOutcome = await bridge.handleSurfaceAction(
            action: "doc.open",
            args: ["doc_path": "topics/arch.md", "focus_heading": "协议"],
            timeoutMs: 3000
        )
        XCTAssertTrue(openOutcome.ok)
        XCTAssertEqual(openOutcome.status, "opened")
        XCTAssertEqual(bridge.pendingOpenRequest?.docPath, "topics/arch.md")
        XCTAssertEqual(bridge.pendingOpenRequest?.focusHeading, "协议")

        // doc.propose_diff without mounted WebView fails cleanly with not_open
        let diffOutcome = await bridge.handleSurfaceAction(
            action: "doc.propose_diff",
            args: ["doc_path": "topics/arch.md", "base_revision": "abc123def456"],
            timeoutMs: 1000
        )
        XCTAssertFalse(diffOutcome.ok)
        XCTAssertEqual(diffOutcome.errorCode, "not_open")

        // Unsupported action fails cleanly with not_supported
        let unknown = await bridge.handleSurfaceAction(
            action: "doc.delete_everything",
            args: [:],
            timeoutMs: 1000
        )
        XCTAssertFalse(unknown.ok)
        XCTAssertEqual(unknown.errorCode, "not_supported")

        // Context changed & clear context
        bridge.sendContextChanged([
            "type": "editor.context_changed",
            "doc_path": "topics/arch.md",
            "doc_revision": "abc123def456",
        ])
        XCTAssertEqual(sentPayloads.count, 1)
        XCTAssertEqual(sentPayloads[0]["surface_type"] as? String, "live_doc")
        XCTAssertEqual(sentPayloads[0]["active"] as? Bool, true)
        XCTAssertNil(sentPayloads[0]["type"])

        bridge.sendClearContext()
        XCTAssertEqual(sentPayloads.count, 2)
        XCTAssertEqual(sentPayloads[1]["active"] as? Bool, false)

        // Self-saved revision tracking prevents cursor-reset reloads
        bridge.markSaved(revision: "rev999888777")
        XCTAssertTrue(bridge.consumeSelfSavedRevision("rev999888777"))
        XCTAssertFalse(bridge.consumeSelfSavedRevision("rev999888777"))

        bridge.markSaved(revision: "rev_external_candidate")
        bridge.prepareForExplicitOpen()
        XCTAssertFalse(bridge.consumeSelfSavedRevision("rev_external_candidate"))
    }

    func testSheetAPIBridgeOnlyAllowsLoopbackSheetRoutes() {
        let base = LiveDocSurfaceBridge.apiOrigin(
            from: "http://127.0.0.1:18790/api/wiki/asset"
        )
        XCTAssertEqual(base, "http://127.0.0.1:18790")
        XCTAssertTrue(
            LiveDocSurfaceBridge.isAllowedSheetAPIURL(
                "http://127.0.0.1:18790/api/sheet/index?limit=100",
                baseURL: base
            )
        )
        XCTAssertTrue(
            LiveDocSurfaceBridge.isAllowedSheetAPIURL(
                "http://127.0.0.1:18790/api/sheet/embed/cell",
                baseURL: base
            )
        )
        XCTAssertFalse(
            LiveDocSurfaceBridge.isAllowedSheetAPIURL(
                "http://127.0.0.1:18790/api/wiki/page",
                baseURL: base
            )
        )
        XCTAssertFalse(
            LiveDocSurfaceBridge.isAllowedSheetAPIURL(
                "http://example.com/api/sheet/index",
                baseURL: base
            )
        )
    }

    func testParseWikiPageDetailIncludesRevision() {
        let parsed = BrainClient.parseWikiPageDetail(from: [
            "path": "topics/demo.md",
            "title": "Demo",
            "kind": "topic",
            "markdown": "# Demo\n",
            "revision": "123456abcdef",
            "private": false,
            "file_url": "file:///tmp/demo.md",
            "neighbors": [:],
        ])
        XCTAssertEqual(parsed?.revision, "123456abcdef")
        XCTAssertEqual(parsed?.path, "topics/demo.md")
    }

    func testLinkedLiveDocSummaryLabel() {
        let docOnly = LinkedLiveDocContext(
            path: "topics/plan.md",
            title: "架构方案",
            revision: "abc123def456",
            selectedText: ""
        )
        XCTAssertEqual(docOnly.summaryLabel, "关联文档 · 架构方案")

        let withSelection = LinkedLiveDocContext(
            path: "topics/plan.md",
            title: "架构方案",
            revision: "abc123def456",
            selectedText: "第一段正文"
        )
        XCTAssertEqual(withSelection.summaryLabel, "关联文档 · 架构方案（已选 5 字）")
    }

    func testPreferredWorkspaceWindowSizeFollowsDesignTokensV21() {
        let fallback = WorkspaceWindowController.preferredWindowSize(for: nil)
        XCTAssertEqual(fallback.width, 1200)
        XCTAssertEqual(fallback.height, 780)

        let laptop = WorkspaceWindowController.preferredWindowSize(
            for: NSRect(x: 0, y: 0, width: 1512, height: 945)
        )
        XCTAssertEqual(laptop.width, 1200)
        XCTAssertEqual(laptop.height, 780)

        let ultrawide = WorkspaceWindowController.preferredWindowSize(
            for: NSRect(x: 0, y: 0, width: 2560, height: 1400)
        )
        XCTAssertEqual(ultrawide.width, 1360)
        XCTAssertEqual(ultrawide.height, 880)
    }

    func testBridgeIgnoresStaleWebViewReadyAndDetachDuringTabSwitch() {
        let bridge = LiveDocSurfaceBridge()
        let webViewA = WKWebView(frame: .zero)
        let webViewB = WKWebView(frame: .zero)

        bridge.attach(webView: webViewA)
        bridge.loadDocument(
            docPath: "docs/a.md",
            title: "Doc A",
            markdown: "# Doc A\nHello A",
            revision: "rev-a",
            theme: "light"
        )
        bridge.markEditorReady(from: webViewA)

        // Rapid tab switch mounts webViewB while webViewA is still dismantling.
        bridge.attach(webView: webViewB)
        XCTAssertTrue(bridge.isAttached(to: webViewB))
        XCTAssertFalse(bridge.isAttached(to: webViewA))

        bridge.loadDocument(
            docPath: "docs/b.md",
            title: "Doc B",
            markdown: "# Doc B\nHello B",
            revision: "rev-b",
            theme: "light"
        )

        // Stale ready/detach from outgoing webViewA must NOT hijack or drop webViewB.
        bridge.markEditorReady(from: webViewA)
        bridge.detach(webView: webViewA)
        XCTAssertTrue(bridge.hasAttachedWebView)
        XCTAssertTrue(bridge.isAttached(to: webViewB))
        XCTAssertEqual(bridge.activeDocPath, "docs/b.md")

        // Real ready from webViewB succeeds cleanly.
        bridge.markEditorReady(from: webViewB)
        XCTAssertTrue(bridge.isAttached(to: webViewB))
    }
}
