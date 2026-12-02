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

    func testNotesSearchAndCreateContractsClampLimitValidateArgsAndMapDenied() async {
        let backing = MockAutomationScriptBacking()
        backing.nextResult = AutomationScriptResult(
            exitCode: 0,
            stdout: #"[{"name":"周会纪要","body":"对齐 Host Capabilities 12/12"}]"#,
            stderr: ""
        )
        let dispatcher = HostCapabilityDispatcher(
            providers: [AutomationHostCapabilityProvider(backing: backing)]
        )

        let searchRes = await dispatcher.dispatchToPayload(
            requestId: "req_notes_search",
            capability: "notes.search",
            rawArgs: ["query": "周会", "limit": 99]
        )
        XCTAssertEqual(searchRes["ok"] as? Bool, true)
        XCTAssertEqual(backing.calls.last?.arguments, ["周会", "30"])
        let items = (searchRes["data"] as? [String: Any])?["items"] as? [[String: Any]]
        XCTAssertEqual(items?.first?["name"] as? String, "周会纪要")

        // notes.create rejects empty title fail-fast
        let prevCount = backing.calls.count
        let badCreate = await dispatcher.dispatchToPayload(
            requestId: "req_notes_bad",
            capability: "notes.create",
            rawArgs: ["title": "   ", "body": "正文"]
        )
        XCTAssertEqual(badCreate["ok"] as? Bool, false)
        XCTAssertEqual(badCreate["error_code"] as? String, "invalid_args")
        XCTAssertEqual(backing.calls.count, prevCount)

        // notes.create succeeds and returns title + folder
        backing.nextResult = AutomationScriptResult(
            exitCode: 0,
            stdout: #"{"ok":true,"title":"项目备忘","folder":"工作"}"#,
            stderr: ""
        )
        let createRes = await dispatcher.dispatchToPayload(
            requestId: "req_notes_create",
            capability: "notes.create",
            rawArgs: ["title": "项目备忘", "body": "第一行\n第二行", "folder": "工作"]
        )
        XCTAssertEqual(createRes["ok"] as? Bool, true)
        XCTAssertEqual(backing.calls.last?.arguments, ["项目备忘", "第一行\n第二行", "工作"])
        let createData = createRes["data"] as? [String: Any]
        XCTAssertEqual(createData?["title"] as? String, "项目备忘")
        XCTAssertEqual(createData?["folder"] as? String, "工作")

        // -1743 maps to permission_denied
        backing.nextResult = AutomationScriptResult(
            exitCode: 1,
            stdout: "",
            stderr: "Error -1743: Not authorized to send Apple events to Notes."
        )
        let deniedRes = await dispatcher.dispatchToPayload(
            requestId: "req_notes_denied",
            capability: "notes.search",
            rawArgs: ["query": "test"]
        )
        XCTAssertEqual(deniedRes["ok"] as? Bool, false)
        XCTAssertEqual(deniedRes["error_code"] as? String, "permission_denied")
        XCTAssertTrue((deniedRes["error_message"] as? String ?? "").contains("备忘录"))
    }

    func testMailSearchAndDraftContractsEnforceZeroAutoSendRedLine() async {
        // Hard security invariant: mail.draft JXA must NEVER invoke .send() / send()
        let draftScript = AutomationHostCapabilityProvider.mailDraftJXA.lowercased()
        XCTAssertFalse(draftScript.contains(".send("), "mail.draft JXA must never call .send()")
        XCTAssertFalse(draftScript.contains("send()"), "mail.draft JXA must never call send()")
        XCTAssertTrue(draftScript.contains("visible: true"), "mail.draft must open a visible draft window")

        let backing = MockAutomationScriptBacking()
        backing.nextResult = AutomationScriptResult(
            exitCode: 0,
            stdout: #"[{"subject":"发票核对","sender":"finance@example.com","date":"2026-12-03T01:00:00Z","snippet":"请核对附件"}]"#,
            stderr: ""
        )
        let dispatcher = HostCapabilityDispatcher(
            providers: [AutomationHostCapabilityProvider(backing: backing)]
        )

        let searchRes = await dispatcher.dispatchToPayload(
            requestId: "req_mail_search",
            capability: "mail.search",
            rawArgs: ["query": "发票", "limit": 50]
        )
        XCTAssertEqual(searchRes["ok"] as? Bool, true)
        XCTAssertEqual(backing.calls.last?.arguments, ["发票", "20"])
        let items = (searchRes["data"] as? [String: Any])?["items"] as? [[String: Any]]
        XCTAssertEqual(items?.first?["subject"] as? String, "发票核对")

        // mail.draft rejects missing subject
        let prevCount = backing.calls.count
        let badDraft = await dispatcher.dispatchToPayload(
            requestId: "req_mail_bad",
            capability: "mail.draft",
            rawArgs: ["to": "alice@example.com", "subject": "", "body": "Hi"]
        )
        XCTAssertEqual(badDraft["ok"] as? Bool, false)
        XCTAssertEqual(badDraft["error_code"] as? String, "invalid_args")
        XCTAssertEqual(backing.calls.count, prevCount)

        // mail.draft creates visible local draft
        backing.nextResult = AutomationScriptResult(
            exitCode: 0,
            stdout: #"{"ok":true,"draft_created":true,"to":"alice@example.com","subject":"周报"}"#,
            stderr: ""
        )
        let draftRes = await dispatcher.dispatchToPayload(
            requestId: "req_mail_draft",
            capability: "mail.draft",
            rawArgs: [
                "to": "alice@example.com",
                "subject": "周报",
                "body": "本周已完成 12/12 迁移",
                "cc": "bob@example.com"
            ]
        )
        XCTAssertEqual(draftRes["ok"] as? Bool, true)
        XCTAssertEqual(
            backing.calls.last?.arguments,
            ["alice@example.com", "周报", "本周已完成 12/12 迁移", "bob@example.com"]
        )
        let draftData = draftRes["data"] as? [String: Any]
        XCTAssertEqual(draftData?["draft_created"] as? Bool, true)
        XCTAssertEqual(draftData?["to"] as? String, "alice@example.com")
        XCTAssertEqual(draftData?["subject"] as? String, "周报")

        // -1743 maps to permission_denied
        backing.nextResult = AutomationScriptResult(
            exitCode: 1,
            stdout: "",
            stderr: "execution error: Mail got an error: Application isn’t permitted (-1743)"
        )
        let deniedRes = await dispatcher.dispatchToPayload(
            requestId: "req_mail_denied",
            capability: "mail.draft",
            rawArgs: ["subject": "周报", "body": "内容"]
        )
        XCTAssertEqual(deniedRes["ok"] as? Bool, false)
        XCTAssertEqual(deniedRes["error_code"] as? String, "permission_denied")
        XCTAssertTrue((deniedRes["error_message"] as? String ?? "").contains("邮件"))
    }
}
