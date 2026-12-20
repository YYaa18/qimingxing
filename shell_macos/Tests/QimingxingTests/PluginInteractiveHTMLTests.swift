import AppKit
import SwiftUI
import WebKit
import XCTest
@testable import QimingxingUI

@MainActor
final class PluginInteractiveHTMLTests: XCTestCase {
    func testCardPreservesAuthoredWidthsEvenForOpposingBars() async throws {
        guard ProcessInfo.processInfo.environment["QMX_RUN_WEBKIT_ACCEPTANCE"] == "1" else {
            throw XCTSkip("Set QMX_RUN_WEBKIT_ACCEPTANCE=1 for isolated real-WebKit acceptance")
        }
        let view = WKWebView(frame: NSRect(x: 0, y: 0, width: 360, height: 240))
        let html = QMXInteractiveHTMLDocumentBuilder.buildDocument(
            cardId: "comparison",
            bodyHTML: """
            <style>.track{position:relative;height:20px;width:200px}
            .track div{position:absolute;top:0;height:12px}</style>
            <section>
              <div><div class="track"><div style="right:50%;width:27.5%"></div></div></div>
              <div><div class="track"><div style="left:50%;width:55%"></div></div></div>
            </section>
            <section><div><div class="track"><div style="left:0;width:77%"></div></div></div></section>
            """,
            initialDataModelJSON: "{}", isDark: false
        )
        view.loadHTMLString(html, baseURL: nil)
        for _ in 0..<100 {
            let result = try await view.evaluateJavaScript(
                "document.readyState === 'complete' ? Array.from(document.querySelectorAll('.track div'), e=>e.offsetWidth) : []"
            )
            if let widths = result as? [Int], !widths.isEmpty {
                XCTAssertEqual(widths, [55, 110, 154])
                return
            }
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        XCTFail("Timed out loading signed bars")
    }

    func testRealWebKitExecutesCardScriptAndReturnsDeterministicAction() async throws {
        guard ProcessInfo.processInfo.environment["QMX_RUN_WEBKIT_ACCEPTANCE"] == "1" else {
            throw XCTSkip("Set QMX_RUN_WEBKIT_ACCEPTANCE=1 for isolated real-WebKit acceptance")
        }
        let actionReceived = expectation(description: "card action received")
        let view = QMXInteractiveHTMLView(
            cardId: "card_webkit_1",
            htmlContent: """
            <button id="open" onclick="window.qmx.sendAction('open_issue', {key: 'QMX-1'})">Open</button>
            """,
            dataModelJSON: "{\"key\":\"QMX-1\"}",
            heightHint: 160,
            onAction: { action, data in
                XCTAssertEqual(action, "open_issue")
                XCTAssertEqual(data["key"] as? String, "QMX-1")
                actionReceived.fulfill()
            }
        )
        let host = NSHostingView(rootView: view)
        host.frame = NSRect(x: 0, y: 0, width: 520, height: 240)
        let window = NSWindow(
            contentRect: host.frame,
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        window.contentView = host
        window.orderFront(nil)
        host.layoutSubtreeIfNeeded()

        let webView = try Self.findWebView(in: host)
        defer {
            webView.stopLoading()
            webView.navigationDelegate = nil
            host.removeFromSuperview()
            window.close()
        }
        let loaded = XCTNSPredicateExpectation(
            predicate: NSPredicate(format: "estimatedProgress >= 0.99"),
            object: webView
        )
        await fulfillment(of: [loaded], timeout: 8.0)

        _ = try await webView.evaluateJavaScript("window.qmx.sendAction('open_issue', {key: 'QMX-1'}); true")
        await fulfillment(of: [actionReceived], timeout: 3.0)
    }

    private static func findWebView(in view: NSView) throws -> WKWebView {
        if let webView = view as? WKWebView { return webView }
        for subview in view.subviews {
            if let webView = try? findWebView(in: subview) { return webView }
        }
        throw XCTSkip("WKWebView is unavailable in this test host")
    }
}
