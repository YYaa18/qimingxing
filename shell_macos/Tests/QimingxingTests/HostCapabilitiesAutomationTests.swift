import XCTest
@testable import QimingxingUI

private final class MockAutomationScriptBacking: AutomationScriptBacking, @unchecked Sendable {
    struct Call: Equatable {
        let language: AutomationScriptLanguage
        let script: String
        let arguments: [String]
        let timeoutSeconds: TimeInterval
    }

    private let lock = NSLock()
    var calls: [Call] = []
    var nextResult: AutomationScriptResult = AutomationScriptResult(exitCode: 0, stdout: "[]", stderr: "")

    func run(
        language: AutomationScriptLanguage,
        script: String,
        arguments: [String],
        timeoutSeconds: TimeInterval
    ) async -> AutomationScriptResult {
        lock.withLock {
            calls.append(Call(language: language, script: script, arguments: arguments, timeoutSeconds: timeoutSeconds))
            return nextResult
        }
    }
}

final class HostCapabilitiesAutomationTests: XCTestCase {
    func testDesktopGetSelectionParsesPathsNormalizesSlashesAndMapsPermissionDenied() async {
        let backing = MockAutomationScriptBacking()
        backing.nextResult = AutomationScriptResult(
            exitCode: 0,
            stdout: "/Users/demo/Desktop/report.md\n/Users/demo/Folder/\n/\n  \n",
            stderr: ""
        )
        let provider = AutomationHostCapabilityProvider(backing: backing)
        let dispatcher = HostCapabilityDispatcher(providers: [provider])

        let okPayload = await dispatcher.dispatchToPayload(
            requestId: "req_sel_ok",
            capability: "desktop.get_selection",
            rawArgs: [:]
        )
        XCTAssertEqual(okPayload["ok"] as? Bool, true)
        let paths = (okPayload["data"] as? [String: Any])?["paths"] as? [String]
        XCTAssertEqual(paths, ["/Users/demo/Desktop/report.md", "/Users/demo/Folder", "/"])
        XCTAssertEqual(backing.calls.last?.language, .appleScript)

        // -1743 automation denial must map to permission_denied with Qimingxing.app guidance
        backing.nextResult = AutomationScriptResult(
            exitCode: 1,
            stdout: "",
            stderr: "execution error: Not authorized to send Apple events to Finder. (-1743)"
        )
        let deniedPayload = await dispatcher.dispatchToPayload(
            requestId: "req_sel_denied",
            capability: "desktop.get_selection",
            rawArgs: [:]
        )
        XCTAssertEqual(deniedPayload["ok"] as? Bool, false)
        XCTAssertEqual(deniedPayload["error_code"] as? String, "permission_denied")
        let errMsg = deniedPayload["error_message"] as? String ?? ""
        XCTAssertTrue(errMsg.contains("-1743"))
        XCTAssertTrue(errMsg.contains("Qimingxing.app"))
        XCTAssertTrue(errMsg.contains("访达"))

        // Timeout maps cleanly to timeout
        backing.nextResult = AutomationScriptResult(
            exitCode: 124,
            stdout: "",
            stderr: "osascript 执行超时（超过 5.0 秒）。",
            timedOut: true
        )
        let timeoutPayload = await dispatcher.dispatchToPayload(
            requestId: "req_sel_timeout",
            capability: "desktop.get_selection",
            rawArgs: [:]
        )
        XCTAssertEqual(timeoutPayload["ok"] as? Bool, false)
        XCTAssertEqual(timeoutPayload["error_code"] as? String, "timeout")
    }

    func testBrowserTabsValidatesArgsReturnsItemsAndMapsPermissionDenied() async {
        let backing = MockAutomationScriptBacking()
        backing.nextResult = AutomationScriptResult(
            exitCode: 0,
            stdout: #"[{"browser":"Chrome","title":"Qimingxing Docs","url":"https://example.com/docs"}]"#,
            stderr: ""
        )
        let provider = AutomationHostCapabilityProvider(backing: backing)
        let dispatcher = HostCapabilityDispatcher(providers: [provider])

        // Omitted browser defaults to "all"
        let defaultRes = await dispatcher.dispatchToPayload(
            requestId: "req_tabs_default",
            capability: "browser.tabs",
            rawArgs: [:]
        )
        XCTAssertEqual(defaultRes["ok"] as? Bool, true)
        XCTAssertEqual(backing.calls.last?.language, .jxa)
        XCTAssertEqual(backing.calls.last?.arguments, ["all"])
        let items = (defaultRes["data"] as? [String: Any])?["items"] as? [[String: Any]]
        XCTAssertEqual(items?.count, 1)
        XCTAssertEqual(items?.first?["browser"] as? String, "Chrome")
        XCTAssertEqual(items?.first?["url"] as? String, "https://example.com/docs")

        // Explicit browser passed through normalized lowercase
        _ = await dispatcher.dispatchToPayload(
            requestId: "req_tabs_safari",
            capability: "browser.tabs",
            rawArgs: ["browser": "Safari"]
        )
        XCTAssertEqual(backing.calls.last?.arguments, ["safari"])

        // Invalid browser rejected fail-fast before invoking script
        let prevCalls = backing.calls.count
        let badRes = await dispatcher.dispatchToPayload(
            requestId: "req_tabs_bad",
            capability: "browser.tabs",
            rawArgs: ["browser": "firefox"]
        )
        XCTAssertEqual(badRes["ok"] as? Bool, false)
        XCTAssertEqual(badRes["error_code"] as? String, "invalid_args")
        XCTAssertEqual(backing.calls.count, prevCalls)

        // -1743 maps to permission_denied
        backing.nextResult = AutomationScriptResult(
            exitCode: 1,
            stdout: "",
            stderr: "Error: 不允许发送 Apple 事件 (-1743)"
        )
        let deniedRes = await dispatcher.dispatchToPayload(
            requestId: "req_tabs_denied",
            capability: "browser.tabs",
            rawArgs: ["browser": "chrome"]
        )
        XCTAssertEqual(deniedRes["ok"] as? Bool, false)
        XCTAssertEqual(deniedRes["error_code"] as? String, "permission_denied")
    }

    func testProcessOSAScriptBackingPassesArgvWithoutShellInterpolation() async {
        let runner = ProcessOSAScriptBacking()
        let payload = "hello $(echo PWNED) `whoami` \"quoted\" 中文"
        let res = await runner.run(
            language: .jxa,
            script: "function run(argv) { return JSON.stringify(argv); }",
            arguments: [payload],
            timeoutSeconds: 3.0
        )
        XCTAssertEqual(res.exitCode, 0, "stderr=\(res.stderr)")
        XCTAssertFalse(res.timedOut)
        let trimmed = res.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
        let data = try? XCTUnwrap(trimmed.data(using: .utf8))
        let arr = (try? JSONSerialization.jsonObject(with: data ?? Data())) as? [String]
        XCTAssertEqual(arr, [payload])
    }
}
