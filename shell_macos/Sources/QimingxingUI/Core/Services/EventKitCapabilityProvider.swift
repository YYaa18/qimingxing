import EventKit
import Foundation

/// Value-type calendar event DTO aligned with Protocol v1.0 `calendar.list`.
public struct EventKitCalendarEventItem: Sendable, Equatable {
    public let calendar: String
    public let summary: String
    public let startISO: String
    public let endISO: String
    public let location: String

    public init(calendar: String, summary: String, startISO: String, endISO: String, location: String) {
        self.calendar = calendar
        self.summary = summary
        self.startISO = startISO
        self.endISO = endISO
        self.location = location
    }

    public var jsonObject: HostCapabilityJSON {
        .object([
            "calendar": .string(calendar),
            "summary": .string(summary),
            "start": .string(startISO),
            "end": .string(endISO),
            "location": .string(location)
        ])
    }
}

/// Value-type reminder DTO aligned with Protocol v1.0 `reminders.list`.
public struct EventKitReminderItem: Sendable, Equatable {
    public let list: String
    public let name: String
    public let dueISO: String
    public let body: String

    public init(list: String, name: String, dueISO: String, body: String) {
        self.list = list
        self.name = name
        self.dueISO = dueISO
        self.body = body
    }

    public var jsonObject: HostCapabilityJSON {
        .object([
            "list": .string(list),
            "name": .string(name),
            "due": .string(dueISO),
            "body": .string(body)
        ])
    }
}

public enum EventKitBackingError: Error, Sendable, Equatable {
    case permissionDenied(String)
    case executionFailed(String)
}

/// ISO-8601 codec handling fractional seconds, timezone offsets, and naive local timestamps.
public enum EventKitDateCodec {
    public static func parseISO8601(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        let withFrac = ISO8601DateFormatter()
        withFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = withFrac.date(from: trimmed) {
            return d
        }

        let standard = ISO8601DateFormatter()
        standard.formatOptions = [.withInternetDateTime]
        if let d = standard.date(from: trimmed) {
            return d
        }

        let naive = DateFormatter()
        naive.locale = Locale(identifier: "en_US_POSIX")
        naive.timeZone = TimeZone.current
        for fmt in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd'T'HH:mm", "yyyy-MM-dd"] {
            naive.dateFormat = fmt
            if let d = naive.date(from: trimmed) {
                return d
            }
        }
        return nil
    }

    public static func formatISO8601(_ date: Date) -> String {
        let fmt = ISO8601DateFormatter()
        fmt.formatOptions = [.withInternetDateTime]
        return fmt.string(from: date)
    }
}

/// Testable EventKit store seam. Production uses `SystemEventKitBacking`.
public protocol EventKitBacking: Sendable {
    func listEvents(days: Int, calendarName: String) async throws -> [EventKitCalendarEventItem]
    func createEvent(
        title: String,
        start: Date,
        end: Date,
        calendarName: String,
        notes: String
    ) async throws -> (calendar: String, summary: String)
    func listIncompleteReminders(listName: String, limit: Int) async throws -> [EventKitReminderItem]
    func createReminder(
        title: String,
        listName: String,
        dueDate: Date?,
        notes: String
    ) async throws -> (title: String, list: String)
    func completeReminder(
        title: String,
        listName: String
    ) async throws -> (title: String, list: String)
}

/// Native macOS EventKit implementation replacing JXA for Calendar & Reminders.
public final class SystemEventKitBacking: EventKitBacking, @unchecked Sendable {
    private let store: EKEventStore

    public init(store: EKEventStore = EKEventStore()) {
        self.store = store
    }

    private func ensureEventAccess() async throws {
        let status = EKEventStore.authorizationStatus(for: .event)
        if #available(macOS 14.0, *) {
            switch status {
            case .fullAccess:
                return
            case .notDetermined:
                let granted: Bool
                do {
                    granted = try await store.requestFullAccessToEvents()
                } catch {
                    throw EventKitBackingError.permissionDenied(
                        "请求 macOS 日历（EventKit）权限失败：\(error.localizedDescription)"
                    )
                }
                guard granted else {
                    throw EventKitBackingError.permissionDenied(Self.calendarDeniedMessage)
                }
                // macOS EKEventStore created while .notDetermined can return empty
                // calendars on the very first query after approval until reset().
                store.reset()
            default:
                throw EventKitBackingError.permissionDenied(Self.calendarDeniedMessage)
            }
        } else {
            switch status {
            case .authorized:
                return
            case .notDetermined:
                let granted = try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Bool, Error>) in
                    store.requestAccess(to: .event) { ok, err in
                        if let err {
                            cont.resume(throwing: err)
                        } else {
                            cont.resume(returning: ok)
                        }
                    }
                }
                guard granted else {
                    throw EventKitBackingError.permissionDenied(Self.calendarDeniedMessage)
                }
                store.reset()
            default:
                throw EventKitBackingError.permissionDenied(Self.calendarDeniedMessage)
            }
        }
    }

    private func ensureReminderAccess() async throws {
        let status = EKEventStore.authorizationStatus(for: .reminder)
        if #available(macOS 14.0, *) {
            switch status {
            case .fullAccess:
                return
            case .notDetermined:
                let granted: Bool
                do {
                    granted = try await store.requestFullAccessToReminders()
                } catch {
                    throw EventKitBackingError.permissionDenied(
                        "请求 macOS 提醒事项（EventKit）权限失败：\(error.localizedDescription)"
                    )
                }
                guard granted else {
                    throw EventKitBackingError.permissionDenied(Self.remindersDeniedMessage)
                }
                store.reset()
            default:
                throw EventKitBackingError.permissionDenied(Self.remindersDeniedMessage)
            }
        } else {
            switch status {
            case .authorized:
                return
            case .notDetermined:
                let granted = try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Bool, Error>) in
                    store.requestAccess(to: .reminder) { ok, err in
                        if let err {
                            cont.resume(throwing: err)
                        } else {
                            cont.resume(returning: ok)
                        }
                    }
                }
                guard granted else {
                    throw EventKitBackingError.permissionDenied(Self.remindersDeniedMessage)
                }
                store.reset()
            default:
                throw EventKitBackingError.permissionDenied(Self.remindersDeniedMessage)
            }
        }
    }

    private static let calendarDeniedMessage =
        "未获得 macOS 日历（EventKit）完全访问权限。请前往「系统设置 → 隐私与安全性 → 日历」，勾选「启明星」并选择允许完全访问后重试。"

    private static let remindersDeniedMessage =
        "未获得 macOS 提醒事项（EventKit）访问权限。请前往「系统设置 → 隐私与安全性 → 提醒事项」，勾选「启明星」后重试。"

    public func listEvents(days: Int, calendarName: String) async throws -> [EventKitCalendarEventItem] {
        try await ensureEventAccess()
        let allCalendars = store.calendars(for: .event)
        let targetCalendars: [EKCalendar]
        if calendarName.isEmpty {
            targetCalendars = allCalendars
        } else {
            targetCalendars = allCalendars.filter { $0.title == calendarName }
        }
        guard !targetCalendars.isEmpty else { return [] }

        let now = Date()
        let end = now.addingTimeInterval(TimeInterval(days) * 86_400)
        let predicate = store.predicateForEvents(withStart: now, end: end, calendars: targetCalendars)
        let events = store.events(matching: predicate)
            .sorted { ($0.startDate ?? .distantFuture) < ($1.startDate ?? .distantFuture) }
            .prefix(40)

        return events.map { ev in
            EventKitCalendarEventItem(
                calendar: ev.calendar?.title ?? "",
                summary: ev.title ?? "",
                startISO: ev.startDate.map(EventKitDateCodec.formatISO8601) ?? "",
                endISO: ev.endDate.map(EventKitDateCodec.formatISO8601) ?? "",
                location: ev.location ?? ""
            )
        }
    }

    public func createEvent(
        title: String,
        start: Date,
        end: Date,
        calendarName: String,
        notes: String
    ) async throws -> (calendar: String, summary: String) {
        try await ensureEventAccess()
        let allCalendars = store.calendars(for: .event)
        var target: EKCalendar?
        if !calendarName.isEmpty {
            target = allCalendars.first { $0.title == calendarName && $0.allowsContentModifications }
        }
        if target == nil, let def = store.defaultCalendarForNewEvents, def.allowsContentModifications {
            target = def
        }
        if target == nil {
            target = allCalendars.first { $0.allowsContentModifications }
        }
        guard let writableCalendar = target else {
            throw EventKitBackingError.executionFailed("未找到可写入的日历")
        }

        let ev = EKEvent(eventStore: store)
        ev.calendar = writableCalendar
        ev.title = title
        ev.startDate = start
        ev.endDate = end
        if !notes.isEmpty {
            ev.notes = notes
        }
        do {
            try store.save(ev, span: .thisEvent, commit: true)
        } catch {
            throw EventKitBackingError.executionFailed("写入日历事件失败：\(error.localizedDescription)")
        }
        return (calendar: writableCalendar.title, summary: title)
    }

    public func listIncompleteReminders(listName: String, limit: Int) async throws -> [EventKitReminderItem] {
        try await ensureReminderAccess()
        let allLists = store.calendars(for: .reminder)
        let targetLists: [EKCalendar]
        if listName.isEmpty {
            targetLists = allLists
        } else {
            targetLists = allLists.filter { $0.title == listName }
        }
        guard !targetLists.isEmpty else { return [] }

        let predicate = store.predicateForIncompleteReminders(
            withDueDateStarting: nil,
            ending: nil,
            calendars: targetLists
        )
        return await withCheckedContinuation { (cont: CheckedContinuation<[EventKitReminderItem], Never>) in
            store.fetchReminders(matching: predicate) { reminders in
                let items = (reminders ?? []).prefix(limit).map { rem in
                    let dueISO: String
                    if let comps = rem.dueDateComponents, let d = Calendar.current.date(from: comps) {
                        dueISO = EventKitDateCodec.formatISO8601(d)
                    } else {
                        dueISO = ""
                    }
                    let body = String((rem.notes ?? "").prefix(200))
                    return EventKitReminderItem(
                        list: rem.calendar?.title ?? "",
                        name: rem.title ?? "",
                        dueISO: dueISO,
                        body: body
                    )
                }
                cont.resume(returning: items)
            }
        }
    }

    public func createReminder(
        title: String,
        listName: String,
        dueDate: Date?,
        notes: String
    ) async throws -> (title: String, list: String) {
        try await ensureReminderAccess()
        let allLists = store.calendars(for: .reminder)
        var target: EKCalendar?
        if !listName.isEmpty {
            target = allLists.first { $0.title == listName && $0.allowsContentModifications }
        }
        if target == nil, let def = store.defaultCalendarForNewReminders(), def.allowsContentModifications {
            target = def
        }
        if target == nil {
            target = allLists.first { $0.allowsContentModifications }
        }
        guard let writableList = target else {
            throw EventKitBackingError.executionFailed("未找到可写入的提醒事项列表")
        }

        let rem = EKReminder(eventStore: store)
        rem.calendar = writableList
        rem.title = title
        if !notes.isEmpty {
            rem.notes = notes
        }
        if let dueDate {
            rem.dueDateComponents = Calendar.current.dateComponents(
                [.year, .month, .day, .hour, .minute, .second, .timeZone],
                from: dueDate
            )
        }
        do {
            try store.save(rem, commit: true)
        } catch {
            throw EventKitBackingError.executionFailed("创建提醒事项失败：\(error.localizedDescription)")
        }
        return (title: title, list: writableList.title)
    }

    public func completeReminder(
        title: String,
        listName: String
    ) async throws -> (title: String, list: String) {
        try await ensureReminderAccess()
        let allLists = store.calendars(for: .reminder)
        let targetLists: [EKCalendar]
        if listName.isEmpty {
            targetLists = allLists
        } else {
            targetLists = allLists.filter { $0.title == listName }
        }
        guard !targetLists.isEmpty else {
            throw EventKitBackingError.executionFailed("未找到匹配的未完成提醒事项")
        }

        let predicate = store.predicateForIncompleteReminders(
            withDueDateStarting: nil,
            ending: nil,
            calendars: targetLists
        )
        let storeRef = self.store
        return try await withCheckedThrowingContinuation { (cont: CheckedContinuation<(title: String, list: String), Error>) in
            storeRef.fetchReminders(matching: predicate) { reminders in
                guard let match = (reminders ?? []).first(where: { ($0.title ?? "") == title }) else {
                    cont.resume(throwing: EventKitBackingError.executionFailed("未找到匹配的未完成提醒事项"))
                    return
                }
                match.isCompleted = true
                match.completionDate = Date()
                do {
                    try storeRef.save(match, commit: true)
                    cont.resume(returning: (title: title, list: match.calendar?.title ?? ""))
                } catch {
                    cont.resume(
                        throwing: EventKitBackingError.executionFailed(
                            "更新提醒事项失败：\(error.localizedDescription)"
                        )
                    )
                }
            }
        }
    }
}

/// Exposes the first 4 native macOS EventKit Host Capabilities:
/// `calendar.list`, `calendar.create`, `reminders.list`, `reminders.mutate`.
public final class EventKitCapabilityProvider: HostCapabilityProvider {
    public let supportedCapabilities: [String] = [
        "calendar.list",
        "calendar.create",
        "reminders.list",
        "reminders.mutate"
    ]

    private let backing: any EventKitBacking

    public init(backing: any EventKitBacking = SystemEventKitBacking()) {
        self.backing = backing
    }

    public func invoke(
        capability: String,
        args: [String: HostCapabilityJSON]
    ) async -> HostCapabilityOutcome {
        do {
            switch capability {
            case "calendar.list":
                let rawDays = args["days"]?.intValue ?? 7
                let days = max(1, min(30, rawDays))
                let calName = (args["calendar_name"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let items = try await backing.listEvents(days: days, calendarName: calName)
                return .success(["items": .array(items.map(\.jsonObject))])

            case "calendar.create":
                let title = (args["title"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let startRaw = (args["start_iso"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let endRaw = (args["end_iso"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let calName = (args["calendar_name"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let desc = (args["description"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)

                guard !title.isEmpty, let startDate = EventKitDateCodec.parseISO8601(startRaw) else {
                    return .failure(
                        code: .invalidArgs,
                        message: "请提供有效的日程标题 title 与 ISO-8601 开始时间 start_iso。"
                    )
                }
                let endDate: Date
                if endRaw.isEmpty {
                    endDate = startDate.addingTimeInterval(3600)
                } else if let parsedEnd = EventKitDateCodec.parseISO8601(endRaw) {
                    endDate = parsedEnd
                } else {
                    return .failure(
                        code: .invalidArgs,
                        message: "结束时间 end_iso 格式非法，请使用 ISO-8601 时间字符串。"
                    )
                }
                let created = try await backing.createEvent(
                    title: title,
                    start: startDate,
                    end: endDate,
                    calendarName: calName,
                    notes: desc
                )
                return .success([
                    "calendar": .string(created.calendar),
                    "summary": .string(created.summary)
                ])

            case "reminders.list":
                let listName = (args["list_name"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let rawLimit = args["limit"]?.intValue ?? 20
                let limit = max(1, min(50, rawLimit))
                let items = try await backing.listIncompleteReminders(listName: listName, limit: limit)
                return .success(["items": .array(items.map(\.jsonObject))])

            case "reminders.mutate":
                let rawAction = (args["action"]?.stringValue ?? "create")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                    .lowercased()
                let action = (rawAction == "complete") ? "complete" : "create"
                let title = (args["title"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let listName = (args["list_name"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let dueRaw = (args["due_iso"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let notes = (args["notes"]?.stringValue ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)

                guard !title.isEmpty else {
                    return .failure(code: .invalidArgs, message: "请提供提醒事项标题 title。")
                }

                if action == "complete" {
                    let done = try await backing.completeReminder(title: title, listName: listName)
                    return .success([
                        "action": .string("complete"),
                        "title": .string(done.title),
                        "list": .string(done.list)
                    ])
                }

                let dueDate: Date?
                if dueRaw.isEmpty {
                    dueDate = nil
                } else if let parsedDue = EventKitDateCodec.parseISO8601(dueRaw) {
                    dueDate = parsedDue
                } else {
                    return .failure(
                        code: .invalidArgs,
                        message: "截止时间 due_iso 格式非法，请使用 ISO-8601 时间字符串。"
                    )
                }

                let created = try await backing.createReminder(
                    title: title,
                    listName: listName,
                    dueDate: dueDate,
                    notes: notes
                )
                return .success([
                    "action": .string("create"),
                    "title": .string(created.title),
                    "list": .string(created.list)
                ])

            default:
                return .failure(
                    code: .notSupported,
                    message: "EventKit 提供器不支持能力 `\(capability)`。"
                )
            }
        } catch let err as EventKitBackingError {
            switch err {
            case .permissionDenied(let msg):
                return .failure(code: .permissionDenied, message: msg)
            case .executionFailed(let msg):
                return .failure(code: .executionFailed, message: msg)
            }
        } catch {
            return .failure(code: .executionFailed, message: error.localizedDescription)
        }
    }
}
