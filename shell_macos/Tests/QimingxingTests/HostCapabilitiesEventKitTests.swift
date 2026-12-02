import XCTest
@testable import QimingxingUI

private final class MockEventKitBacking: EventKitBacking, @unchecked Sendable {
    var nextError: EventKitBackingError?
    var events: [EventKitCalendarEventItem] = []
    var reminders: [EventKitReminderItem] = []

    var lastListEventsArgs: (days: Int, calendarName: String)?
    var lastCreateEventArgs: (title: String, start: Date, end: Date, calendarName: String, notes: String)?
    var lastListRemindersArgs: (listName: String, limit: Int)?
    var lastCreateReminderArgs: (title: String, listName: String, dueDate: Date?, notes: String)?
    var lastCompleteReminderArgs: (title: String, listName: String)?

    func listEvents(days: Int, calendarName: String) async throws -> [EventKitCalendarEventItem] {
        lastListEventsArgs = (days, calendarName)
        if let err = nextError { throw err }
        return events
    }

    func createEvent(
        title: String,
        start: Date,
        end: Date,
        calendarName: String,
        notes: String
    ) async throws -> (calendar: String, summary: String) {
        lastCreateEventArgs = (title, start, end, calendarName, notes)
        if let err = nextError { throw err }
        return (calendar: calendarName.isEmpty ? "工作" : calendarName, summary: title)
    }

    func listIncompleteReminders(listName: String, limit: Int) async throws -> [EventKitReminderItem] {
        lastListRemindersArgs = (listName, limit)
        if let err = nextError { throw err }
        return Array(reminders.prefix(limit))
    }

    func createReminder(
        title: String,
        listName: String,
        dueDate: Date?,
        notes: String
    ) async throws -> (title: String, list: String) {
        lastCreateReminderArgs = (title, listName, dueDate, notes)
        if let err = nextError { throw err }
        return (title: title, list: listName.isEmpty ? "默认" : listName)
    }

    func completeReminder(
        title: String,
        listName: String
    ) async throws -> (title: String, list: String) {
        lastCompleteReminderArgs = (title, listName)
        if let err = nextError { throw err }
        return (title: title, list: listName.isEmpty ? "默认" : listName)
    }
}

private struct NonCancellableHangingProvider: HostCapabilityProvider {
    let supportedCapabilities = ["hang.op"]

    func invoke(capability: String, args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome {
        // Simulates an ObjC callback wrapped in withCheckedContinuation that ignores Task.cancel()
        await withCheckedContinuation { (_: CheckedContinuation<HostCapabilityOutcome, Never>) in
            // Intentionally never resumed
        }
    }
}

private final class MockClipboardBacking: ClipboardCapabilityBacking, @unchecked Sendable {
    var text: String = ""
    func readPlainText() async -> String { text }
}

private final class MockDesktopActionBacking: DesktopActionCapabilityBacking, @unchecked Sendable {
    var calls: [(action: String, path: String)] = []
    var nextResult: (ok: Bool, error: String) = (true, "")

    func perform(action: String, path: String) async -> (ok: Bool, error: String) {
        calls.append((action, path))
        return nextResult
    }
}

private struct SlowProvider: HostCapabilityProvider {
    let supportedCapabilities = ["slow.op"]

    func invoke(capability: String, args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome {
        try? await Task.sleep(nanoseconds: 2_000_000_000)
        return .success(["done": .bool(true)])
    }
}

final class HostCapabilitiesEventKitTests: XCTestCase {
    func testDispatcherDeclaresOrderedUniqueCapabilitiesAndHandlesUnknownAndTimeout() async {
        let backing = MockEventKitBacking()
        let eventKit = EventKitCapabilityProvider(backing: backing)
        let dispatcher = HostCapabilityDispatcher(providers: [eventKit, SlowProvider()])

        XCTAssertEqual(
            dispatcher.declaredCapabilities,
            ["calendar.list", "calendar.create", "reminders.list", "reminders.mutate", "slow.op"]
        )

        let unknown = await dispatcher.dispatchToPayload(
            requestId: "req_unknown",
            capability: "notes.search",
            rawArgs: [:]
        )
        XCTAssertEqual(unknown["request_id"] as? String, "req_unknown")
        XCTAssertEqual(unknown["capability"] as? String, "notes.search")
        XCTAssertEqual(unknown["ok"] as? Bool, false)
        XCTAssertEqual(unknown["error_code"] as? String, "not_supported")
        XCTAssertNotNil(unknown["data"] as? [String: Any])

        let timedOut = await dispatcher.dispatch(
            capability: "slow.op",
            args: [:],
            timeoutMs: 120
        )
        XCTAssertFalse(timedOut.ok)
        XCTAssertEqual(timedOut.errorCode, .timeout)

        // Non-cancellable continuation must NOT block timeout return
        let hangDispatcher = HostCapabilityDispatcher(providers: [NonCancellableHangingProvider()])
        let start = Date()
        let hung = await hangDispatcher.dispatch(capability: "hang.op", args: [:], timeoutMs: 120)
        let elapsed = Date().timeIntervalSince(start)
        XCTAssertFalse(hung.ok)
        XCTAssertEqual(hung.errorCode, .timeout)
        XCTAssertLessThan(elapsed, 0.8)
    }

    func testClipboardAndDesktopActionHostCapabilities() async {
        let clip = MockClipboardBacking()
        clip.text = "Hello Pasteboard"
        let desk = MockDesktopActionBacking()
        let provider = DesktopHostCapabilityProvider(
            clipboardBacking: clip,
            desktopActionBacking: desk
        )
        let dispatcher = HostCapabilityDispatcher(providers: [provider])
        XCTAssertEqual(dispatcher.declaredCapabilities, ["clipboard.read", "desktop.action"])

        let clipPayload = await dispatcher.dispatchToPayload(
            requestId: "req_clip",
            capability: "clipboard.read",
            rawArgs: [:]
        )
        XCTAssertEqual(clipPayload["ok"] as? Bool, true)
        XCTAssertEqual((clipPayload["data"] as? [String: Any])?["text"] as? String, "Hello Pasteboard")

        let revealPayload = await dispatcher.dispatchToPayload(
            requestId: "req_desk_ok",
            capability: "desktop.action",
            rawArgs: ["action": "reveal", "path": "/tmp/demo.md"]
        )
        XCTAssertEqual(revealPayload["ok"] as? Bool, true)
        XCTAssertEqual((revealPayload["data"] as? [String: Any])?["status"] as? String, "ok")
        XCTAssertEqual(desk.calls.count, 1)
        XCTAssertEqual(desk.calls.first?.action, "reveal")

        let badAction = await dispatcher.dispatchToPayload(
            requestId: "req_desk_bad",
            capability: "desktop.action",
            rawArgs: ["action": "rm_rf", "path": "/tmp/demo.md"]
        )
        XCTAssertEqual(badAction["ok"] as? Bool, false)
        XCTAssertEqual(badAction["error_code"] as? String, "invalid_args")

        desk.nextResult = (false, "dangerous_executable_blocked")
        let blocked = await dispatcher.dispatchToPayload(
            requestId: "req_desk_block",
            capability: "desktop.action",
            rawArgs: ["action": "open_external", "path": "/tmp/run.sh"]
        )
        XCTAssertEqual(blocked["ok"] as? Bool, false)
        XCTAssertEqual(blocked["error_code"] as? String, "permission_denied")
    }

    func testCalendarListAndCreateContracts() async {
        let backing = MockEventKitBacking()
        backing.events = [
            EventKitCalendarEventItem(
                calendar: "工作",
                summary: "架构评审",
                startISO: "2026-12-03T10:00:00Z",
                endISO: "2026-12-03T11:00:00Z",
                location: "3F-A"
            )
        ]
        let dispatcher = HostCapabilityDispatcher(
            providers: [EventKitCapabilityProvider(backing: backing)]
        )

        let listPayload = await dispatcher.dispatchToPayload(
            requestId: "req_cal_list",
            capability: "calendar.list",
            rawArgs: ["days": 99, "calendar_name": "工作"]
        )
        XCTAssertEqual(listPayload["ok"] as? Bool, true)
        XCTAssertEqual(backing.lastListEventsArgs?.days, 30)
        XCTAssertEqual(backing.lastListEventsArgs?.calendarName, "工作")
        let data = listPayload["data"] as? [String: Any]
        let items = data?["items"] as? [[String: Any]]
        XCTAssertEqual(items?.count, 1)
        XCTAssertEqual(items?.first?["summary"] as? String, "架构评审")
        XCTAssertEqual(items?.first?["location"] as? String, "3F-A")

        // Create with timezone offset and default +1h end time
        let createPayload = await dispatcher.dispatchToPayload(
            requestId: "req_cal_create",
            capability: "calendar.create",
            rawArgs: [
                "title": "版本发布会",
                "start_iso": "2026-12-04T15:00:00+08:00",
                "description": "EventKit 验收"
            ]
        )
        XCTAssertEqual(createPayload["ok"] as? Bool, true)
        XCTAssertEqual(backing.lastCreateEventArgs?.title, "版本发布会")
        if let createdArgs = backing.lastCreateEventArgs {
            XCTAssertEqual(createdArgs.end.timeIntervalSince(createdArgs.start), 3600, accuracy: 1.0)
        }
        let createdData = createPayload["data"] as? [String: Any]
        XCTAssertEqual(createdData?["calendar"] as? String, "工作")
        XCTAssertEqual(createdData?["summary"] as? String, "版本发布会")

        // Invalid start_iso -> invalid_args
        let badCreate = await dispatcher.dispatchToPayload(
            requestId: "req_cal_bad",
            capability: "calendar.create",
            rawArgs: ["title": "无效日程", "start_iso": "not-a-date"]
        )
        XCTAssertEqual(badCreate["ok"] as? Bool, false)
        XCTAssertEqual(badCreate["error_code"] as? String, "invalid_args")
    }

    func testRemindersListMutateAndPermissionDeniedMapping() async {
        let backing = MockEventKitBacking()
        backing.reminders = [
            EventKitReminderItem(
                list: "工作",
                name: "提交 EventKit PR",
                dueISO: "2026-12-03T18:00:00Z",
                body: "补齐测试"
            )
        ]
        let dispatcher = HostCapabilityDispatcher(
            providers: [EventKitCapabilityProvider(backing: backing)]
        )

        let listRes = await dispatcher.dispatchToPayload(
            requestId: "req_rem_list",
            capability: "reminders.list",
            rawArgs: ["list_name": "工作", "limit": 100]
        )
        XCTAssertEqual(listRes["ok"] as? Bool, true)
        XCTAssertEqual(backing.lastListRemindersArgs?.limit, 50)
        let remItems = (listRes["data"] as? [String: Any])?["items"] as? [[String: Any]]
        XCTAssertEqual(remItems?.first?["name"] as? String, "提交 EventKit PR")

        let createRes = await dispatcher.dispatchToPayload(
            requestId: "req_rem_create",
            capability: "reminders.mutate",
            rawArgs: [
                "action": "create",
                "title": "核对发布包",
                "due_iso": "2026-12-04T09:00:00Z",
                "notes": "检查签名"
            ]
        )
        XCTAssertEqual(createRes["ok"] as? Bool, true)
        XCTAssertEqual(backing.lastCreateReminderArgs?.title, "核对发布包")
        XCTAssertNotNil(backing.lastCreateReminderArgs?.dueDate)

        let completeRes = await dispatcher.dispatchToPayload(
            requestId: "req_rem_done",
            capability: "reminders.mutate",
            rawArgs: ["action": "complete", "title": "提交 EventKit PR"]
        )
        XCTAssertEqual(completeRes["ok"] as? Bool, true)
        XCTAssertEqual((completeRes["data"] as? [String: Any])?["action"] as? String, "complete")

        // Permission denied maps to standard permission_denied error_code
        backing.nextError = .permissionDenied("用户拒绝访问提醒事项")
        let deniedRes = await dispatcher.dispatchToPayload(
            requestId: "req_rem_denied",
            capability: "reminders.list",
            rawArgs: [:]
        )
        XCTAssertEqual(deniedRes["ok"] as? Bool, false)
        XCTAssertEqual(deniedRes["error_code"] as? String, "permission_denied")
        XCTAssertEqual(deniedRes["error_message"] as? String, "用户拒绝访问提醒事项")
    }

    @MainActor
    func testBrainClientHelloDeclaresObjectFormEventKitCapabilities() {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "1.8.0",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        let hello = client.buildHelloPayload()
        XCTAssertEqual(hello["client_type"] as? String, "body_macos")
        let caps = hello["capabilities"] as? [String: Any]
        XCTAssertNotNil(caps)
        XCTAssertEqual(caps?["native_desktop"] as? Bool, true)
        XCTAssertEqual(caps?["mirror_turns"] as? Bool, true)
        XCTAssertEqual(caps?["native_approvals"] as? Bool, true)
        XCTAssertEqual(caps?["audio_output"] as? Bool, true)
        XCTAssertEqual(
            caps?["host_capabilities"] as? [String],
            [
                "calendar.list",
                "calendar.create",
                "reminders.list",
                "reminders.mutate",
                "clipboard.read",
                "desktop.action",
                "desktop.get_selection",
                "browser.tabs",
                "notes.search",
                "notes.create",
                "mail.search",
                "mail.draft"
            ]
        )
    }
}
