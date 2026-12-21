import AVFoundation
import Combine
import Foundation

/// Exponential backoff policy for Brain WebSocket reconnection.
public struct ReconnectPolicy: Sendable, Equatable {
    public let baseDelay: TimeInterval
    public let maxDelay: TimeInterval
    public private(set) var attempt: Int = 0

    public init(baseDelay: TimeInterval = 1.0, maxDelay: TimeInterval = 5.0) {
        self.baseDelay = max(0.05, baseDelay)
        self.maxDelay = max(self.baseDelay, maxDelay)
    }

    public mutating func nextDelay() -> TimeInterval {
        attempt += 1
        let exponent = min(attempt - 1, 30)
        return min(maxDelay, baseDelay * pow(2.0, Double(exponent)))
    }

    public mutating func reset() {
        attempt = 0
    }
}

enum AgentPermissionMode: String, CaseIterable {
    case plan
    case confirm
    case autonomous
    case full

    var label: String {
        switch self {
        case .plan: return "计划模式"
        case .confirm: return "变更前确认"
        case .autonomous: return "自主模式"
        case .full: return "完全访问"
        }
    }

    var icon: String {
        switch self {
        case .plan: return "list.bullet"
        case .confirm: return "hand.raised"
        case .autonomous: return "sparkles"
        case .full: return "lock.open.trianglebadge.exclamationmark"
        }
    }

    var isHighPrivilege: Bool {
        self == .full
    }

    var scopeSummary: String {
        switch self {
        case .plan: return "仅规划，不执行修改"
        case .confirm: return "变更前逐项确认"
        case .autonomous: return "自动执行常规操作"
        case .full: return "免确认 · 可读写文件与执行命令"
        }
    }
}

@MainActor
final class BrainClient: ObservableObject {
    @Published var phase: AppConnectionPhase = .starting
    @Published var activeProfile: String = ""
    @Published var profiles: [ProfileMeta] = []
    @Published var privacyMode: String = "meta_only"
    @Published var sensesConnected: Bool = false
    @Published var activeWindowSummary: String = ""
    @Published var permissionHint: String = ""
    @Published var permissionMode: AgentPermissionMode = .confirm

    @Published var earconsEnabled: Bool = true
    @Published var roamEnabled: Bool = true
    @Published var ambientEnabled: Bool = false

    @Published var messages: [ChatEntry] = []
    @Published var isGenerating: Bool = false
    @Published var emotion: String = "neutral"
    @Published var ttsEnabled: Bool = (UserDefaults.standard.object(forKey: "qmx.ttsEnabled") as? Bool) ?? true
    @Published var thinkingMode: String = UserDefaults.standard.string(forKey: "qmx.thinkingMode") ?? "auto"
    @Published var currentTurnId: String?
    @Published var currentThreadId: String?
    @Published var toolStatusText: String = ""
    @Published private(set) var dispatchStatus: String = ""
    @Published var errorBannerText: String = ""

    @Published var backgroundTasks: [BackgroundTaskItem] = []
    @Published var workerCount: Int = 0
    @Published var taskFollowupAcks: [String: String] = [:]
    @Published var taskWatchdogAlerts: [String: String] = [:]
    @Published var pendingApprovals: [PendingApprovalItem] = []
    @Published var artifactCapsules: [ArtifactCapsuleItem] = []
    @Published var chatInputHotkey: String = "option+space"
    @Published var settingsHotkey: String = ""
    @Published var cancelHotkey: String = ""
    @Published var insertAtCursorHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.insertAtCursorDefaultsKey) ?? ""
    @Published var dropPocketHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.dropPocketDefaultsKey) ?? ""
    @Published var spatialLassoHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.spatialLassoDefaultsKey) ?? ""
    @Published var workspaceHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.workspaceDefaultsKey) ?? "option+w"
    private var terminalTaskStatuses: [String: String] = [:]
    private var pendingWorkerTestTurnID: String?
    private var discoverableSkillsCache: [DiscoverableSkill] = []
    private var discoverableSkillsCachedAt: Date?
    private static let discoverableSkillsTTL: TimeInterval = 30

    var onShortcutsSynced: ((String, String, String) -> Void)?
    var onPendingApprovalsUpdated: (([PendingApprovalItem]) -> Void)?
    var onApprovalResolved: ((String) -> Void)?
    var onTraceResync: (() -> Void)?
    let traceEventSubject = PassthroughSubject<TraceSpanEvent, Never>()

    private let httpBase: String
    var apiBase: String { httpBase }
    private let wsURL: URL
    let urlSession: URLSession
    private let appVersion: String
    private let desktopActions: DesktopActions
    private let audioPlayer: AudioStreamPlayer
    private let hostCapabilityDispatcher: HostCapabilityDispatcher
    let liveDocBridge: LiveDocSurfaceBridge
    let liveSheetBridge: LiveSheetSurfaceBridge
    private var audioStreamActive = false

    private var webSocketTask: URLSessionWebSocketTask?
    private var reconnectPolicy = ReconnectPolicy()
    private var reconnectTask: Task<Void, Never>?
    private var pingTask: Task<Void, Never>?
    private var turnAckTask: Task<Void, Never>?
    private var acknowledgedTurnId: String?
    private var shouldRun = false
    private let clientInstanceId: String

    init(
        httpBase: String,
        wsURLString: String,
        appVersion: String,
        desktopActions: DesktopActions,
        audioPlayer: AudioStreamPlayer,
        hostCapabilityDispatcher: HostCapabilityDispatcher? = nil,
        liveDocBridge: LiveDocSurfaceBridge? = nil,
        liveSheetBridge: LiveSheetSurfaceBridge? = nil,
        urlSession: URLSession = .shared
    ) {
        self.httpBase = httpBase
        self.wsURL = URL(string: wsURLString) ?? URL(string: "ws://127.0.0.1:18790/ws")!
        self.urlSession = urlSession
        self.appVersion = appVersion
        self.desktopActions = desktopActions
        self.audioPlayer = audioPlayer
        self.hostCapabilityDispatcher = hostCapabilityDispatcher ?? HostCapabilityDispatcher(
            providers: [
                EventKitCapabilityProvider(),
                DesktopHostCapabilityProvider(desktopActions: desktopActions),
                AutomationHostCapabilityProvider()
            ]
        )
        self.liveDocBridge = liveDocBridge ?? LiveDocSurfaceBridge()
        self.liveSheetBridge = liveSheetBridge ?? LiveSheetSurfaceBridge()
        let key = "qmx.clientInstanceId"
        if let existing = UserDefaults.standard.string(forKey: key), !existing.isEmpty {
            self.clientInstanceId = existing
        } else {
            let generated = UUID().uuidString
            UserDefaults.standard.set(generated, forKey: key)
            self.clientInstanceId = generated
        }
        let savedPermissionMode = UserDefaults.standard.string(forKey: "qmx.agentPermissionMode") ?? "confirm"
        self.permissionMode = AgentPermissionMode(rawValue: savedPermissionMode) ?? .confirm
        UserDefaults.standard.removeObject(forKey: "qmx.screenPermissionMode")
        self.liveDocBridge.onSendSurfaceContext = { [weak self] payload in
            self?.sendSurfaceContextChanged(payload)
        }
        self.liveSheetBridge.onSendSurfaceContext = { [weak self] payload in
            self?.sendSurfaceContextChanged(payload)
        }
    }

    var activeBgTaskCount: Int {
        backgroundTasks.filter(\.isActive).count
    }

    func start() {
        shouldRun = true
        connect()
    }

    func stop() {
        shouldRun = false
        reconnectTask?.cancel()
        turnAckTask?.cancel()
        turnAckTask = nil
        pingTask?.cancel()
        webSocketTask?.cancel(with: .goingAway, reason: nil)
        webSocketTask = nil
    }

    var declaredHostCapabilities: [String] {
        hostCapabilityDispatcher.declaredCapabilities
    }

    func buildHelloPayload() -> [String: Any] {
        [
            "client_name": "qimingxing-macos",
            "role": "body",
            "client_type": "body_macos",
            "platform": "macos",
            "app_version": appVersion,
            "client_instance_id": clientInstanceId,
            "capabilities": [
                "mirror_turns": true,
                "native_approvals": true,
                "native_desktop": true,
                "audio_output": true,
                "ui_cards": ["markdown", "spoiler_steps", "metrics", "timeline", "comparison", "interactive_html"],
                "host_capabilities": hostCapabilityDispatcher.declaredCapabilities,
                "surfaces": ["live_doc", "live_sheet"]
            ]
        ]
    }

    private func connect() {
        guard shouldRun else { return }
        reconnectTask?.cancel()
        pingTask?.cancel()
        webSocketTask?.cancel(with: .goingAway, reason: nil)

        let task = urlSession.webSocketTask(with: wsURL)
        self.webSocketTask = task
        task.resume()

        sendEnvelope(type: "system.hello", payload: buildHelloPayload())

        startPingLoop()
        receiveLoop(for: task)
    }

    private func startPingLoop() {
        pingTask?.cancel()
        pingTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 15_000_000_000)
                guard let self, !Task.isCancelled else { break }
                self.sendEnvelope(type: "system.ping", payload: [
                    "client_ts": Int(Date().timeIntervalSince1970 * 1000)
                ])
            }
        }
    }

    private func scheduleReconnect() {
        guard shouldRun else { return }
        phase = .offline
        isGenerating = false
        turnAckTask?.cancel()
        turnAckTask = nil
        reconnectTask?.cancel()
        let delay = reconnectPolicy.nextDelay()
        reconnectTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
            guard let self, !Task.isCancelled, self.shouldRun else { return }
            self.connect()
        }
    }

    private func receiveLoop(for task: URLSessionWebSocketTask) {
        task.receive { [weak self] result in
            Task { @MainActor [weak self] in
                guard let self, self.webSocketTask === task else { return }
                switch result {
                case .success(let message):
                    if case .string(let text) = message, let data = text.data(using: .utf8) {
                        self.handleIncoming(data)
                    } else if case .data(let data) = message {
                        self.handleIncoming(data)
                    }
                    self.receiveLoop(for: task)
                case .failure:
                    self.scheduleReconnect()
                }
            }
        }
    }

    func sendEnvelope(type: String, payload: [String: Any], turnId: String? = nil) {
        guard let task = webSocketTask else { return }
        var env: [String: Any] = [
            "v": "1.0",
            "id": "evt_\(UUID().uuidString.prefix(12).lowercased())",
            "ts": Int(Date().timeIntervalSince1970 * 1000),
            "source": "body",
            "type": type,
            "payload": payload
        ]
        if let turnId {
            env["turn_id"] = turnId
        }
        guard let data = try? JSONSerialization.data(withJSONObject: env),
              let text = String(data: data, encoding: .utf8)
        else { return }
        task.send(.string(text)) { [weak self] err in
            if err != nil {
                Task { @MainActor [weak self] in
                    self?.scheduleReconnect()
                }
            }
        }
    }

    // MARK: - Outbound User Actions

    @discardableResult
    func sendText(
        _ text: String,
        attachments: [StagedAttachment] = [],
        turnMode: TurnMode? = nil,
        sourceText: String? = nil,
        contextRefs: [[String: Any]] = [],
        skillIDs: [String] = [],
        thinkingMode overrideThinkingMode: String? = nil,
        workerSlug: String? = nil,
        allowWorkerMentionFallback: Bool = true,
        threadId: String? = nil
    ) -> String? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty || !attachments.isEmpty || !skillIDs.isEmpty else { return nil }
        if isGenerating {
            cancelActiveTurn(reason: "superseded")
        }
        let normalizedThreadId = ConversationThreadID.normalize(threadId)
        let effectiveText = trimmed.isEmpty ? "请使用所选技能处理这项任务。" : trimmed
        let effectiveThinkingMode = overrideThinkingMode ?? self.thinkingMode
        let payload = Self.makeTextPayload(
            text: effectiveText,
            attachments: attachments,
            turnMode: turnMode,
            sourceText: sourceText,
            contextRefs: contextRefs,
            skillIDs: skillIDs,
            thinkingMode: effectiveThinkingMode,
            permissionMode: permissionMode.rawValue,
            workerSlug: workerSlug,
            allowWorkerMentionFallback: allowWorkerMentionFallback,
            threadId: normalizedThreadId
        )
        let turnId = "turn_\(UUID().uuidString.prefix(12).lowercased())"
        currentTurnId = turnId
        dispatchStatus = ""
        if let normalizedThreadId, !ConversationThreadID.isEphemeralSurface(normalizedThreadId) {
            currentThreadId = normalizedThreadId
        }
        isGenerating = true
        emotion = "thinking"
        errorBannerText = ""

        let prefix = attachments.isEmpty
            ? ""
            : attachments.map { "[附件:\($0.filename)]" }.joined(separator: " ") + " "
        messages.append(
            ChatEntry(
                id: UUID().uuidString,
                turnId: turnId,
                isUser: true,
                meta: "我",
                text: prefix + effectiveText,
                threadId: normalizedThreadId
            )
        )
        trimMessagesIfNeeded()

        sendEnvelope(type: "input.text", payload: payload, turnId: turnId)
        scheduleTurnAckWatchdog(turnId)
        return turnId
    }

    static func makeTextPayload(
        text: String,
        attachments: [StagedAttachment],
        turnMode: TurnMode?,
        sourceText: String?,
        contextRefs: [[String: Any]],
        skillIDs: [String],
        thinkingMode: String,
        permissionMode: String,
        workerSlug: String?,
        allowWorkerMentionFallback: Bool,
        threadId: String? = nil
    ) -> [String: Any] {
        var payload: [String: Any] = [
            "text": text,
            "thinking_mode": thinkingMode,
            "permission_mode": permissionMode,
        ]
        if !attachments.isEmpty { payload["attachments"] = attachments.map(\.artifactId) }
        if let turnMode { payload["turn_mode"] = turnMode.rawValue }
        if let sourceText { payload["source_text"] = sourceText }
        if let workerSlug { payload["worker_slug"] = workerSlug }
        if !allowWorkerMentionFallback { payload["allow_worker_mention_fallback"] = false }
        if !contextRefs.isEmpty { payload["context_refs"] = contextRefs }
        let selected = Array(Set(skillIDs.filter { !$0.isEmpty })).sorted()
        if !selected.isEmpty { payload["selected_skill_ids"] = selected }
        if let normalizedThreadId = ConversationThreadID.normalize(threadId) {
            payload["thread_id"] = normalizedThreadId
        }
        return payload
    }

    func armWorkerTestTurn(_ turnId: String?) {
        pendingWorkerTestTurnID = turnId
    }

    /// If Brain never acknowledges a turn (e.g. it crashed before sending
    /// turn_start), clear the generating state instead of spinning forever.
    private func scheduleTurnAckWatchdog(_ turnId: String) {
        turnAckTask?.cancel()
        turnAckTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 10_000_000_000)
            guard let self, !Task.isCancelled else { return }
            guard self.isGenerating,
                  self.currentTurnId == turnId,
                  self.acknowledgedTurnId != turnId
            else { return }
            self.isGenerating = false
            self.toolStatusText = ""
            self.errorBannerText = "后端没有确认这一轮请求，请检查 Brain 状态后重试。"
        }
    }

    func cancelActiveTurn(reason: String = "user_cancelled") {
        audioStreamActive = false
        audioPlayer.stop()
        turnAckTask?.cancel()
        turnAckTask = nil
        let tid = currentTurnId ?? ""
        sendEnvelope(type: "input.cancel", payload: ["reason": reason], turnId: tid.isEmpty ? nil : tid)
        isGenerating = false
        toolStatusText = ""
    }

    func clearHistory(threadId: String? = nil) {
        if isGenerating {
            cancelActiveTurn(reason: "clear_history")
        }
        currentTurnId = nil
        emotion = "neutral"
        toolStatusText = ""
        errorBannerText = ""
        if let normalized = ConversationThreadID.normalize(threadId) {
            messages.removeAll { $0.threadId == normalized }
            sendEnvelope(type: "input.action", payload: ["action": "clear_history", "thread_id": normalized])
        } else {
            messages.removeAll()
            artifactCapsules.removeAll()
            sendEnvelope(type: "input.action", payload: ["action": "clear_history"])
        }
    }

    /// Starts a new conversation thread without wiping or archiving sibling threads (H4).
    func startNewThread(
        previousThreadId: String?,
        newThreadId: String,
        title: String = "",
        archivePrevious: Bool = false
    ) {
        if isGenerating {
            cancelActiveTurn(reason: "thread_new")
        }
        currentTurnId = nil
        currentThreadId = newThreadId
        emotion = "neutral"
        toolStatusText = ""
        errorBannerText = ""
        var payload: [String: Any] = [
            "action": "thread_new",
            "data": [
                "new_thread_id": newThreadId,
                "title": title,
                "archive_previous": archivePrevious,
            ],
        ]
        if let prev = ConversationThreadID.normalize(previousThreadId) {
            payload["thread_id"] = prev
        }
        sendEnvelope(type: "input.action", payload: payload)
    }

    func resumeThread(_ threadId: String) {
        guard let normalized = ConversationThreadID.normalize(threadId),
              !ConversationThreadID.isEphemeralSurface(normalized) else { return }
        currentThreadId = normalized
        sendEnvelope(
            type: "input.action",
            payload: ["action": "thread_resume", "thread_id": normalized]
        )
    }

    func setTTSEnabled(_ enabled: Bool) {
        ttsEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: "qmx.ttsEnabled")
        if !enabled {
            audioStreamActive = false
            audioPlayer.stop()
        }
        Task {
            _ = await saveSettings(["audio": ["tts": ["enabled": enabled]]])
        }
    }

    func setThinkingMode(_ mode: String) {
        let normalized: String
        switch mode.lowercased() {
        case "off", "auto", "deep":
            normalized = mode.lowercased()
        default:
            normalized = "auto"
        }
        thinkingMode = normalized
        UserDefaults.standard.set(normalized, forKey: "qmx.thinkingMode")
    }

    func setPrivacyMode(_ mode: String) {
        sendEnvelope(type: "system.privacy_set", payload: ["mode": mode])
    }

    func setActiveProfile(_ profileName: String) {
        sendEnvelope(type: "system.config_set", payload: ["profile": profileName])
    }

    func setUIStatePatch(_ patch: [String: Any]) {
        sendEnvelope(type: "ui.set_state", payload: ["origin": "shell_macos", "patch": patch])
    }

    func setPermissionMode(_ mode: AgentPermissionMode) {
        permissionMode = mode
        UserDefaults.standard.set(mode.rawValue, forKey: "qmx.agentPermissionMode")
    }

    func respondToApproval(
        approvalId: String,
        turnId: String,
        approved: Bool,
        rememberForSession: Bool = false,
        answerText: String = ""
    ) {
        pendingApprovals.removeAll { $0.approvalId == approvalId }
        onApprovalResolved?(approvalId)
        sendEnvelope(
            type: "tool.approval_response",
            payload: [
                "approval_id": approvalId,
                "turn_id": turnId,
                "approved": approved,
                "remember_for_session": rememberForSession,
                "answer_text": answerText
            ],
            turnId: turnId
        )
    }

    // MARK: - Inbound Event Dispatch

    func handleIncoming(_ data: Data) {
        guard let env = JSONHelper.dict(from: data),
              let type = env["type"] as? String
        else { return }
        let payload = (env["payload"] as? [String: Any]) ?? [:]
        let turnId = (env["turn_id"] as? String) ?? ""

        switch type {
        case "system.welcome":
            phase = .connected
            reconnectPolicy.reset()
            activeProfile = (payload["active_profile"] as? String) ?? activeProfile
            if let rawProfs = payload["profiles"] as? [[String: Any]] {
                profiles = rawProfs.map {
                    ProfileMeta(
                        name: ($0["name"] as? String) ?? "",
                        label: ($0["label"] as? String) ?? "",
                        provider: ($0["provider"] as? String) ?? "",
                        model: ($0["model"] as? String) ?? "",
                        supportsVision: ($0["supports_vision"] as? Bool) ?? false,
                        contextWindow: ($0["context_window"] as? Int) ?? 0,
                        isLocal: ($0["is_local"] as? Bool) ?? false
                    )
                }
            }
            if let sc = payload["shortcuts"] as? [String: Any] {
                let chatHk = (sc["chat_input_hotkey"] as? String) ?? "option+space"
                let settingsHk = (sc["settings_hotkey"] as? String) ?? ""
                let cancelHk = (sc["cancel_hotkey"] as? String) ?? ""
                chatInputHotkey = chatHk
                settingsHotkey = settingsHk
                cancelHotkey = cancelHk
                onShortcutsSynced?(chatHk, settingsHk, cancelHk)
            }
            Task { await refreshTasks() }
            onTraceResync?()

        case "trace.span_event":
            // The envelope is already parsed for dispatch; decode the compact
            // typed payload off the main actor before publishing it.
            guard let eventData = try? JSONSerialization.data(withJSONObject: payload) else { break }
            Task.detached(priority: .utility) { [weak self] in
                guard let event = try? JSONDecoder().decode(TraceSpanEvent.self, from: eventData),
                      !event.spanID.isEmpty else { return }
                await MainActor.run { [weak self] in
                    self?.traceEventSubject.send(event)
                }
            }

        case "system.shortcuts_sync":
            let chatHk = (payload["chat_input_hotkey"] as? String) ?? "option+space"
            let settingsHk = (payload["settings_hotkey"] as? String) ?? ""
            let cancelHk = (payload["cancel_hotkey"] as? String) ?? ""
            chatInputHotkey = chatHk
            settingsHotkey = settingsHk
            cancelHotkey = cancelHk
            onShortcutsSynced?(chatHk, settingsHk, cancelHk)

        case "system.privacy_state":
            privacyMode = (payload["mode"] as? String) ?? privacyMode
            sensesConnected = (payload["senses_connected"] as? Bool) ?? false
            activeWindowSummary = (payload["active_window_summary"] as? String) ?? ""
            permissionHint = (payload["permission_hint"] as? String) ?? ""

        case "ui.state":
            earconsEnabled = (payload["earcons"] as? Bool) ?? earconsEnabled
            roamEnabled = (payload["roam"] as? Bool) ?? roamEnabled
            ambientEnabled = (payload["ambient"] as? Bool) ?? ambientEnabled
            if let mode = payload["privacy_mode"] as? String {
                privacyMode = mode
            }
            if let rawPending = payload["pending_approvals"] as? [[String: Any]] {
                for reqDict in rawPending {
                    if let item = parseApprovalRequest(reqDict, fallbackTurnId: turnId) {
                        upsertPendingApproval(item)
                    }
                }
                onPendingApprovalsUpdated?(pendingApprovals)
            }

        case "task.status":
            if let taskId = payload["task_id"] as? String, !taskId.isEmpty {
                let existing = backgroundTasks.first(where: { $0.taskId == taskId })
                let incomingStatus = (payload["status"] as? String) ?? "queued"
                let rawPct = (payload["progress_pct"] as? Int) ?? existing?.progressPct ?? 0
                let mergedPct = Self.monotonicTaskProgress(
                    existing: existing,
                    incomingStatus: incomingStatus,
                    incomingPct: rawPct
                )
                let item = BackgroundTaskItem(
                    taskId: taskId,
                    title: (payload["title"] as? String) ?? existing?.title ?? taskId,
                    status: incomingStatus,
                    progressPct: mergedPct,
                    currentStep: (payload["current_step"] as? String) ?? "",
                    resultSummary: (payload["result_summary"] as? String) ?? existing?.resultSummary ?? "",
                    artifactPath: (payload["artifact_path"] as? String) ?? existing?.artifactPath ?? "",
                    errorMessage: (payload["error_message"] as? String) ?? existing?.errorMessage ?? "",
                    blockReason: existing?.blockReason ?? "",
                    watchdogReason: existing?.watchdogReason ?? taskWatchdogAlerts[taskId] ?? "",
                    followupAck: existing?.followupAck ?? taskFollowupAcks[taskId] ?? "",
                    resultRefs: existing?.resultRefs ?? [],
                    bundlePath: (payload["bundle_path"] as? String) ?? existing?.bundlePath ?? "",
                    resultMedia: Self.mediaItems(from: payload["result_media"])
                        ?? existing?.resultMedia ?? [],
                    wikiTopicPath: (payload["wiki_topic_path"] as? String) ?? existing?.wikiTopicPath ?? "",
                    wikiTopicTitle: (payload["wiki_topic_title"] as? String) ?? existing?.wikiTopicTitle ?? "",
                    reworkCount: (payload["rework_count"] as? Int) ?? existing?.reworkCount ?? 0,
                    sandboxUsed: (payload["sandbox_used"] as? Bool) ?? existing?.sandboxUsed ?? false,
                    verificationStatus: (payload["verification_status"] as? String) ?? existing?.verificationStatus ?? "",
                    verificationIssues: (payload["verification_issues"] as? [String]) ?? existing?.verificationIssues ?? [],
                    originTurnID: (payload["origin_turn_id"] as? String).flatMap { $0.isEmpty ? nil : $0 }
                        ?? existing?.originTurnID ?? "",
                    resultBody: (payload["result_body"] as? String) ?? existing?.resultBody ?? ""
                )
                upsertBackgroundTask(item)
                if incomingStatus == "queued",
                   let originTurnId = payload["origin_turn_id"] as? String,
                   originTurnId == pendingWorkerTestTurnID {
                    pendingWorkerTestTurnID = nil
                    NotificationCenter.default.post(name: .qmxOpenWorkspace, object: taskId)
                }
                synthesizeTaskResultIfNeeded(taskId: taskId)
            }

        case "task.state_changed":
            if let taskId = payload["task_id"] as? String, !taskId.isEmpty {
                let existing = backgroundTasks.first(where: { $0.taskId == taskId })
                let incomingStatus = (payload["status"] as? String) ?? existing?.status ?? "queued"
                let rawPct = (payload["progress_pct"] as? Int) ?? existing?.progressPct ?? 0
                let mergedPct = Self.monotonicTaskProgress(
                    existing: existing,
                    incomingStatus: incomingStatus,
                    incomingPct: rawPct
                )
                let item = BackgroundTaskItem(
                    taskId: taskId,
                    title: (payload["title"] as? String) ?? existing?.title ?? taskId,
                    status: incomingStatus,
                    progressPct: mergedPct,
                    currentStep: (payload["current_step"] as? String) ?? existing?.currentStep ?? "",
                    resultSummary: existing?.resultSummary ?? "",
                    artifactPath: existing?.artifactPath ?? "",
                    errorMessage: existing?.errorMessage ?? "",
                    blockReason: (payload["block_reason"] as? String) ?? "",
                    watchdogReason: (payload["watchdog_reason"] as? String)
                        ?? existing?.watchdogReason ?? "",
                    followupAck: existing?.followupAck ?? "",
                    resultRefs: (payload["result_refs"] as? [String]) ?? existing?.resultRefs ?? [],
                    bundlePath: (payload["bundle_path"] as? String) ?? existing?.bundlePath ?? "",
                    resultMedia: Self.mediaItems(from: payload["result_media"])
                        ?? existing?.resultMedia ?? [],
                    wikiTopicPath: (payload["wiki_topic_path"] as? String) ?? existing?.wikiTopicPath ?? "",
                    wikiTopicTitle: (payload["wiki_topic_title"] as? String) ?? existing?.wikiTopicTitle ?? "",
                    reworkCount: (payload["rework_count"] as? Int) ?? existing?.reworkCount ?? 0,
                    sandboxUsed: (payload["sandbox_used"] as? Bool) ?? existing?.sandboxUsed ?? false,
                    verificationStatus: (payload["verification_status"] as? String) ?? existing?.verificationStatus ?? "",
                    verificationIssues: (payload["verification_issues"] as? [String]) ?? existing?.verificationIssues ?? [],
                    originTurnID: (payload["origin_turn_id"] as? String).flatMap { $0.isEmpty ? nil : $0 }
                        ?? existing?.originTurnID ?? "",
                    resultBody: (payload["result_body"] as? String) ?? existing?.resultBody ?? ""
                )
                upsertBackgroundTask(item)
                let previous = terminalTaskStatuses[taskId]
                terminalTaskStatuses[taskId] = item.status
                if ["completed", "failed"].contains(item.status), previous != item.status {
                    let message = friendlyTaskMessage(item)
                    let isFailure = (item.status == "failed")
                    let toastTitle = isFailure
                        ? "任务失败 · \(item.title)"
                        : "任务完成 · \(item.title)"
                    TaskToastController.shared.show(
                        title: toastTitle,
                        message: message,
                        style: isFailure ? .error : .success,
                        actionTitle: "查看结果",
                        route: .workspace(taskId: item.taskId),
                        mirrorToSystem: true
                    ) {
                        NotificationCenter.default.post(name: .qmxOpenWorkspace, object: item.taskId)
                    }
                }
                synthesizeTaskResultIfNeeded(taskId: taskId)
            }

        case "task.followup_acked":
            if let taskId = payload["task_id"] as? String, !taskId.isEmpty,
               let message = payload["message"] as? String, !message.isEmpty {
                taskFollowupAcks[taskId] = message
                if let idx = backgroundTasks.firstIndex(where: { $0.taskId == taskId }) {
                    backgroundTasks[idx].followupAck = message
                }
            }

        case "task.watchdog_alert":
            if let taskId = payload["task_id"] as? String, !taskId.isEmpty {
                let action = (payload["action"] as? String) ?? "nudge"
                let reason = (payload["reason"] as? String) ?? ""
                taskWatchdogAlerts[taskId] = reason
                if let idx = backgroundTasks.firstIndex(where: { $0.taskId == taskId }) {
                    backgroundTasks[idx].watchdogReason = reason
                    backgroundTasks[idx].blockReason = reason
                    if action == "abort" {
                        backgroundTasks[idx].status = "failed"
                    } else if action == "escalate" {
                        backgroundTasks[idx].status = "waiting_input"
                    }
                }
            }

        case "output.turn_start":
            acknowledgedTurnId = turnId
            turnAckTask?.cancel()
            turnAckTask = nil
            if currentTurnId != turnId {
                // Mirrored turn from another client, including another macOS body.
                currentTurnId = turnId
            }
            let serverThreadId = ConversationThreadID.normalize(payload["thread_id"] as? String)
            if let serverThreadId, !ConversationThreadID.isEphemeralSurface(serverThreadId) {
                currentThreadId = serverThreadId
            }
            isGenerating = true
            dispatchStatus = ""
            emotion = "thinking"
            if let serverThreadId {
                for idx in messages.indices where messages[idx].turnId == turnId {
                    messages[idx].threadId = serverThreadId
                }
            }
            if let userText = payload["user_text"] as? String,
               !userText.isEmpty,
               !messages.contains(where: { $0.turnId == turnId && $0.isUser }) {
                messages.append(
                    ChatEntry(
                        id: UUID().uuidString,
                        turnId: turnId,
                        isUser: true,
                        meta: "我",
                        text: userText,
                        threadId: serverThreadId ?? currentThreadId
                    )
                )
            }
            let prof = (payload["profile"] as? String) ?? ""
            let mod = (payload["model"] as? String) ?? ""
            let meta = prof.isEmpty ? "启明星" : "启明星 · \(prof) (\(mod))"
            ensureAssistantMessage(turnId: turnId, meta: meta, threadId: serverThreadId ?? currentThreadId)

        case "output.card":
            guard let card = OutputCardItem(dict: payload) else { break }
            let targetTurn = turnId.isEmpty ? (currentTurnId ?? "") : turnId
            guard !targetTurn.isEmpty else { break }
            ensureAssistantMessage(turnId: targetTurn, meta: "启明星")
            if let idx = messages.lastIndex(where: { !$0.isUser && $0.turnId == targetTurn }),
               !messages[idx].cards.contains(where: { $0.cardId == card.cardId }) {
                messages[idx].cards.append(card)
            }

        case "output.reasoning_delta":
            let delta = (payload["delta"] as? String) ?? ""
            let isFinal = (payload["is_final"] as? Bool) ?? false
            appendReasoningDelta(turnId: turnId, delta: delta, isFinal: isFinal)

        case "output.text_delta":
            let delta = (payload["delta"] as? String) ?? ""
            if !delta.isEmpty {
                finishReasoningIfStreaming(turnId: turnId)
                appendDelta(turnId: turnId, delta: delta)
            }

        case "output.turn_end":
            let isCurrentTurn = turnId.isEmpty || turnId == currentTurnId
            let serverThreadId = ConversationThreadID.normalize(payload["thread_id"] as? String)
            if let serverThreadId {
                for idx in messages.indices where messages[idx].turnId == turnId {
                    messages[idx].threadId = serverThreadId
                }
                if !ConversationThreadID.isEphemeralSurface(serverThreadId) && isCurrentTurn {
                    currentThreadId = serverThreadId
                }
            }
            finishReasoningIfStreaming(turnId: turnId)
            if let idx = messages.lastIndex(where: { !$0.isUser && $0.turnId == turnId }) {
                let wasStreaming = messages[idx].isStreaming
                messages[idx].isStreaming = false
                if let rawSources = payload["sources"] as? [[String: Any]] {
                    messages[idx].sources = rawSources.compactMap(SourceItem.init(dict:))
                }
                if let rawMedia = payload["media"] as? [[String: Any]] {
                    messages[idx].media = rawMedia.compactMap(MediaItem.init(dict:))
                }
                if (payload["finish_reason"] as? String) == "cancelled", wasStreaming {
                    messages[idx].meta += " · [已中断]"
                }
            }
            // A late turn_end for a previous turn (e.g. its TTS was still
            // playing when the next turn started) must not unlock the current
            // turn or cancel its ack watchdog.
            if isCurrentTurn {
                isGenerating = false
                toolStatusText = ""
                turnAckTask?.cancel()
                turnAckTask = nil
            }

        case "output.tool_status":
            guard turnId.isEmpty || turnId == currentTurnId else { break }
            let status = (payload["status"] as? String) ?? ""
            let label = (payload["label"] as? String) ?? ""
            let tool = (payload["tool"] as? String) ?? ""
            if tool == "foreground_only" {
                dispatchStatus = "仅对话 · 未派发任务"
            } else if tool == "task_dispatch" {
                switch status {
                case "completed", "done": dispatchStatus = "已交给后台"
                case "error": dispatchStatus = "派发未确认"
                default: dispatchStatus = "正在请求后台处理"
                }
            }
            toolStatusText = status == "running" ? (label.isEmpty ? "执行 \(tool)…" : label) : ""

        case "output.proactive_notice":
            let title = (payload["title"] as? String) ?? "启明星通知"
            let content = (payload["content"] as? String) ?? ""
            let taskId = (payload["task_id"] as? String) ?? ""
            desktopActions.showProactiveNotification(title: title, body: content, taskId: taskId)

        case "output.artifact_capsule":
            let path = (payload["path"] as? String) ?? ""
            if !path.isEmpty {
                let cap = ArtifactCapsuleItem(
                    id: UUID().uuidString,
                    turnId: (payload["turn_id"] as? String) ?? turnId,
                    title: (payload["title"] as? String) ?? URL(fileURLWithPath: path).lastPathComponent,
                    path: path,
                    mediaType: (payload["media_type"] as? String) ?? "file",
                    actions: (payload["actions"] as? [String]) ?? ["quick_look", "copy_file", "reveal"]
                )
                artifactCapsules.insert(cap, at: 0)
            }

        case "tool.approval_request":
            if let item = parseApprovalRequest(payload, fallbackTurnId: turnId) {
                upsertPendingApproval(item)
                onPendingApprovalsUpdated?(pendingApprovals)
            }

        case "tool.approval_resolved":
            if let aid = payload["approval_id"] as? String {
                pendingApprovals.removeAll { $0.approvalId == aid }
                onApprovalResolved?(aid)
            }

        case "audio.output_start":
            guard ttsEnabled else { break }
            audioStreamActive = true
            let sr = (payload["sample_rate"] as? Double) ?? Double((payload["sample_rate"] as? Int) ?? 24000)
            let ch = AVAudioChannelCount((payload["channels"] as? Int) ?? 1)
            audioPlayer.startStream(sampleRate: sr, channels: ch)

        case "audio.output_chunk":
            guard ttsEnabled && audioStreamActive else { break }
            if let b64 = payload["data_b64"] as? String,
               let pcm = Data(base64Encoded: b64) {
                audioPlayer.enqueuePCM16LE(pcm)
            }

        case "audio.output_end":
            audioStreamActive = false
            guard ttsEnabled else { break }
            let reason = (payload["finish_reason"] as? String) ?? "completed"
            if reason == "cancelled" {
                audioPlayer.stop()
            } else {
                audioPlayer.finishStream()
            }

        case "avatar.state":
            if let value = payload["emotion"] as? String, !value.isEmpty {
                let activity = (payload["activity"] as? String) ?? ""
                // The turn-end idle/neutral reset should not erase the emotion
                // of the answer the user is still reading.
                if !(value == "neutral" && activity == "idle") {
                    emotion = value
                }
            }

        case "ui.command":
            handleUICommand(payload)

        case "host.capability_invoke":
            handleHostCapabilityInvoke(payload, turnId: turnId)

        case "surface.action":
            handleSurfaceAction(payload, turnId: turnId)

        case "system.error":
            let msg = (payload["message"] as? String) ?? "发生未知错误"
            errorBannerText = msg
            if (payload["code"] as? String) != "USAGE_SOFT_ALERT" {
                isGenerating = false
            }

        default:
            break
        }
    }

    private func handleUICommand(_ payload: [String: Any]) {
        let cmdId = (payload["command_id"] as? String) ?? ""
        let action = (payload["action"] as? String) ?? ""
        let args = (payload["args"] as? [String: Any]) ?? [:]
        let path = (args["path"] as? String) ?? ""

        var ok = false
        var err = ""
        switch action {
        case "reveal_path":
            (ok, err) = desktopActions.revealPath(path)
        case "open_path":
            (ok, err) = desktopActions.openPath(path)
        case "copy_file":
            (ok, err) = desktopActions.copyFile(path)
        case "quick_look":
            (ok, err) = desktopActions.quickLook(path)
        case "show_pin_image":
            let title = (args["title"] as? String) ?? "启明星钉图"
            (ok, err) = desktopActions.showPinImage(path, title: title)
        case "show_notification":
            let title = (args["title"] as? String) ?? "启明星"
            let body = (args["body"] as? String) ?? ""
            desktopActions.showProactiveNotification(title: title, body: body)
            ok = true
        case "open_quick_entry":
            NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
            ok = true
        case "open_settings":
            NotificationCenter.default.post(name: .qmxOpenSettings, object: args["tab"])
            ok = true
        case "open_workspace":
            NotificationCenter.default.post(name: .qmxOpenWorkspace, object: nil)
            ok = true
        case "detach_workspace":
            NotificationCenter.default.post(name: .qmxDetachWorkspace, object: nil)
            ok = true
        case "close_workspace":
            NotificationCenter.default.post(name: .qmxCloseWorkspaceWing, object: nil)
            ok = true
        case "hide_quick_entry":
            NotificationCenter.default.post(name: .qmxHideQuickEntry, object: nil)
            ok = true
        default:
            err = "unsupported_action"
        }

        if !cmdId.isEmpty {
            sendEnvelope(type: "ui.command_result", payload: [
                "command_id": cmdId,
                "ok": ok,
                "error": err,
                "data": [:]
            ])
        }
    }

    private func handleHostCapabilityInvoke(_ payload: [String: Any], turnId: String) {
        let requestId = (payload["request_id"] as? String) ?? ""
        let capability = (payload["capability"] as? String) ?? ""
        guard !requestId.isEmpty, !capability.isEmpty else { return }
        let rawArgs = (payload["args"] as? [String: Any]) ?? [:]
        let parsedArgs = HostCapabilityJSON.fromDictionary(rawArgs)
        let timeoutMs = (payload["timeout_ms"] as? Int) ?? 8000
        let dispatcher = hostCapabilityDispatcher
        let activeSocket = webSocketTask
        let optionalTurnId: String? = turnId.isEmpty ? nil : turnId

        Task.detached(priority: .userInitiated) { [weak self] in
            let outcome = await dispatcher.dispatch(
                capability: capability,
                args: parsedArgs,
                timeoutMs: timeoutMs
            )
            await MainActor.run { [weak self] in
                guard let self, self.webSocketTask === activeSocket else { return }
                let resultPayload = outcome.toResultPayload(
                    requestId: requestId,
                    capability: capability
                )
                self.sendEnvelope(
                    type: "host.capability_result",
                    payload: resultPayload,
                    turnId: optionalTurnId
                )
            }
        }
    }

    func sendSurfaceContextChanged(_ payload: [String: Any]) {
        sendEnvelope(type: "surface.context_changed", payload: payload)
    }

    private func handleSurfaceAction(_ payload: [String: Any], turnId: String) {
        let requestId = (payload["request_id"] as? String) ?? ""
        let surfaceType = (payload["surface_type"] as? String) ?? "live_doc"
        let action = (payload["action"] as? String) ?? ""
        guard !requestId.isEmpty, !action.isEmpty else { return }
        let args = (payload["args"] as? [String: Any]) ?? [:]
        let timeoutMs = (payload["timeout_ms"] as? Int) ?? 8000
        let activeSocket = webSocketTask
        let optionalTurnId: String? = turnId.isEmpty ? nil : turnId
        let docBridge = liveDocBridge
        let sheetBridge = liveSheetBridge

        Task { @MainActor [weak self] in
            let outcome: SurfaceActionOutcome
            switch surfaceType {
            case "live_doc":
                outcome = await docBridge.handleSurfaceAction(
                    action: action,
                    args: args,
                    timeoutMs: timeoutMs
                )
            case "live_sheet":
                outcome = await sheetBridge.handleSurfaceAction(
                    action: action,
                    args: args,
                    timeoutMs: timeoutMs
                )
            default:
                outcome = .failure(
                    errorCode: "not_supported",
                    message: "不支持的协同表面：\(surfaceType)"
                )
            }
            guard let self, self.webSocketTask === activeSocket else { return }
            self.sendEnvelope(
                type: "surface.action_result",
                payload: outcome.toResultPayload(
                    requestId: requestId,
                    surfaceType: surfaceType,
                    action: action
                ),
                turnId: optionalTurnId
            )
        }
    }

    private func parseApprovalRequest(_ payload: [String: Any], fallbackTurnId: String) -> PendingApprovalItem? {
        guard let aid = payload["approval_id"] as? String, !aid.isEmpty else { return nil }
        let detailsRaw = (payload["details"] as? [String: Any]) ?? [:]
        var detailStrings: [String: String] = [:]
        for (k, v) in detailsRaw {
            detailStrings[k] = JSONHelper.stringified(v)
        }
        if let scan = payload["plugin_install_scan"] as? [String: Any] {
            for (key, value) in scan {
                detailStrings[key] = JSONHelper.stringified(value)
            }
            if let permissions = scan["permissions"] as? [String: Any] {
                for key in ["readable_paths", "writable_paths", "allowed_domains", "host_capabilities"] {
                    if let value = permissions[key] {
                        detailStrings[key] = JSONHelper.stringified(value)
                    }
                }
            }
        }
        let isClarify = ((payload["tool_name"] as? String) == "ask_user") || ((detailsRaw["kind"] as? String) == "clarification")
        let opts = (detailsRaw["options"] as? [String]) ?? []
        let allowRemember = (detailsRaw["allow_remember"] as? Bool) ?? true
        return PendingApprovalItem(
            approvalId: aid,
            turnId: (payload["turn_id"] as? String) ?? fallbackTurnId,
            toolName: (payload["tool_name"] as? String) ?? "tool",
            riskLevel: (payload["risk_level"] as? String) ?? "confirm",
            summary: (payload["summary"] as? String) ?? "请确认是否允许执行",
            details: detailStrings,
            options: opts,
            isClarification: isClarify,
            allowRemember: allowRemember,
            timeoutSec: (payload["timeout_sec"] as? Int) ?? 60
        )
    }

    private func upsertPendingApproval(_ item: PendingApprovalItem) {
        if !pendingApprovals.contains(where: { $0.approvalId == item.approvalId }) {
            pendingApprovals.append(item)
        }
    }

    func sendCardAction(
        cardId: String,
        action: String,
        turnId: String,
        data: [String: Any] = [:],
        threadId: String? = nil
    ) {
        var payload: [String: Any] = ["action": action, "card_id": cardId]
        if !data.isEmpty {
            payload["data"] = data
        }
        if let normalized = ConversationThreadID.normalize(threadId) {
            payload["thread_id"] = normalized
        }
        sendEnvelope(
            type: "input.action",
            payload: payload,
            turnId: turnId.isEmpty ? nil : turnId
        )
    }

    private func ensureAssistantMessage(turnId: String, meta: String, threadId: String? = nil) {
        if let idx = messages.lastIndex(where: { !$0.isUser && $0.turnId == turnId }) {
            messages[idx].isStreaming = true
            if let threadId, messages[idx].threadId == nil {
                messages[idx].threadId = threadId
            }
            return
        }
        messages.append(
            ChatEntry(
                id: UUID().uuidString,
                turnId: turnId,
                isUser: false,
                meta: meta,
                text: "",
                isStreaming: true,
                threadId: threadId
            )
        )
        trimMessagesIfNeeded()
    }

    private func appendDelta(turnId: String, delta: String) {
        if let idx = messages.lastIndex(where: { !$0.isUser && $0.turnId == turnId }) {
            messages[idx].text += delta
        } else {
            messages.append(
                ChatEntry(id: UUID().uuidString, turnId: turnId, isUser: false, meta: "启明星", text: delta, isStreaming: true)
            )
        }
        trimMessagesIfNeeded()
    }

    private func appendReasoningDelta(turnId: String, delta: String, isFinal: Bool) {
        let targetTurn = turnId.isEmpty ? (currentTurnId ?? "") : turnId
        guard !targetTurn.isEmpty else { return }
        if messages.lastIndex(where: { !$0.isUser && $0.turnId == targetTurn }) == nil {
            ensureAssistantMessage(turnId: targetTurn, meta: "启明星")
        }
        guard let idx = messages.lastIndex(where: { !$0.isUser && $0.turnId == targetTurn }) else { return }
        if messages[idx].reasoningStartedAt == nil && !delta.isEmpty {
            messages[idx].reasoningStartedAt = Date()
        }
        if !delta.isEmpty {
            messages[idx].reasoningText += delta
            messages[idx].isReasoningStreaming = !isFinal
        }
        if let started = messages[idx].reasoningStartedAt {
            messages[idx].reasoningElapsedSec = max(0, Date().timeIntervalSince(started))
        }
        if isFinal {
            messages[idx].isReasoningStreaming = false
        }
    }

    private func finishReasoningIfStreaming(turnId: String) {
        let targetTurn = turnId.isEmpty ? (currentTurnId ?? "") : turnId
        guard !targetTurn.isEmpty,
              let idx = messages.lastIndex(where: { !$0.isUser && $0.turnId == targetTurn }),
              messages[idx].isReasoningStreaming
        else { return }
        messages[idx].isReasoningStreaming = false
        if let started = messages[idx].reasoningStartedAt {
            messages[idx].reasoningElapsedSec = max(0, Date().timeIntervalSince(started))
        }
    }

    /// The live panel only needs the recent tail; workspaces keep the full
    /// history. Bounding this array prevents per-update cost from growing
    /// without limit across multi-day sessions.
    private func trimMessagesIfNeeded() {
        let maxInMemoryMessages = 400
        if messages.count > maxInMemoryMessages {
            messages.removeFirst(messages.count - maxInMemoryMessages)
        }
    }

    private func upsertBackgroundTask(_ item: BackgroundTaskItem) {
        if let idx = backgroundTasks.firstIndex(where: { $0.taskId == item.taskId }) {
            backgroundTasks[idx] = item
        } else {
            backgroundTasks.insert(item, at: 0)
        }
    }

    static func mediaItems(from value: Any?) -> [MediaItem]? {
        guard let raw = value as? [[String: Any]] else { return nil }
        return raw.compactMap(MediaItem.init(dict:))
    }

    /// Short human-facing line for the completion banner. It never falls back
    /// to error_message: users should not see HTTP codes or stack traces here.
    private func friendlyTaskMessage(_ item: BackgroundTaskItem) -> String {
        var raw = item.resultSummary.trimmingCharacters(in: .whitespacesAndNewlines)
        if raw.isEmpty {
            return item.status == "completed"
                ? "任务已完成，产物见下方附件。"
                : "任务没有完成，详情可在工作区查看。"
        }
        raw = raw
            .replacingOccurrences(of: "**", with: "")
            .replacingOccurrences(of: "`", with: "")
            .replacingOccurrences(of: "^#{1,4}\\s*", with: "", options: .regularExpression)
        let lines = raw
            .components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        let headings: Set<String> = ["关键数字", "结论", "结果", "摘要", "交付结果", "完成"]
        var first = lines.first ?? raw
        if headings.contains(first), lines.count > 1 {
            first = lines.dropFirst().prefix(2).joined(separator: " · ")
        }
        var text = first.hasPrefix("- ") ? String(first.dropFirst(2)) : first
        text = text.replacingOccurrences(of: " · - ", with: " · ")
        if text.count > 96 {
            let cut = text.index(text.startIndex, offsetBy: 96)
            text = String(text[..<cut]) + "…"
        }
        return text
    }

    /// A finished background task becomes a real conversation turn so its
    /// produced files appear as attachments, not as a bare path. The entry is
    /// keyed by task id, so repeated status events update it instead of
    /// stacking duplicates.
    private func synthesizeTaskResultIfNeeded(taskId: String) {
        guard let item = backgroundTasks.first(where: { $0.taskId == taskId }) else { return }
        guard item.status == "completed" || item.status == "failed" else { return }
        let text: String
        if item.status == "completed" {
            if !item.resultSummary.isEmpty {
                text = item.resultSummary
            } else {
                text = item.resultMedia.isEmpty ? "任务已完成。" : "任务已完成，产物见下方附件。"
            }
        } else {
            text = item.resultSummary.isEmpty
                ? "任务没有完成，详情可在工作区查看。"
                : item.resultSummary
        }
        let turnId = "task_\(taskId)"
        if let idx = messages.firstIndex(where: { $0.turnId == turnId && !$0.isUser }) {
            guard messages[idx].text != text || messages[idx].media != item.resultMedia else {
                return
            }
            messages[idx].text = text
            messages[idx].media = item.resultMedia
            return
        }
        guard !text.isEmpty || !item.resultMedia.isEmpty else { return }
        messages.append(
            ChatEntry(
                id: "task_\(taskId)_result",
                turnId: turnId,
                isUser: false,
                meta: item.status == "completed" ? "启明星 · 后台任务已完成" : "启明星 · 后台任务失败",
                text: text,
                isStreaming: false,
                media: item.resultMedia
            )
        )
    }

    private nonisolated static let activeTaskStatuses: Set<String> = [
        "planning", "running", "waiting_input", "waiting_approval", "verifying"
    ]

    nonisolated static func monotonicTaskProgress(
        existing: BackgroundTaskItem?,
        incomingStatus: String,
        incomingPct: Int
    ) -> Int {
        let clamped = max(0, min(100, incomingPct))
        if incomingStatus == "completed" {
            return 100
        }
        if incomingStatus == "queued" {
            return clamped
        }
        guard let existing,
              activeTaskStatuses.contains(existing.status),
              activeTaskStatuses.contains(incomingStatus) else {
            return clamped
        }
        return max(existing.progressPct, clamped)
    }

    // MARK: - HTTP REST APIs

    func refreshTasks() async {
        guard let url = URL(string: "\(httpBase)/api/tasks") else { return }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            if let obj = JSONHelper.dict(from: data), let list = obj["tasks"] as? [[String: Any]] {
                let existingById = Dictionary(uniqueKeysWithValues: backgroundTasks.map { ($0.taskId, $0) })
                backgroundTasks = list.compactMap { t in
                    guard let tid = t["task_id"] as? String else { return nil }
                    let existing = existingById[tid]
                    let incomingStatus = (t["status"] as? String) ?? "queued"
                    let rawPct = (t["progress_pct"] as? Int) ?? existing?.progressPct ?? 0
                    let mergedPct = Self.monotonicTaskProgress(
                        existing: existing,
                        incomingStatus: incomingStatus,
                        incomingPct: rawPct
                    )
                    return BackgroundTaskItem(
                        taskId: tid,
                        title: (t["title"] as? String) ?? tid,
                        status: incomingStatus,
                        progressPct: mergedPct,
                        currentStep: (t["current_step"] as? String) ?? "",
                        resultSummary: (t["result_summary"] as? String) ?? "",
                        artifactPath: (t["artifact_path"] as? String) ?? "",
                        errorMessage: (t["error_message"] as? String) ?? "",
                        blockReason: (t["block_reason"] as? String) ?? "",
                        watchdogReason: (t["watchdog_reason"] as? String) ?? "",
                        bundlePath: (t["bundle_path"] as? String) ?? "",
                        resultMedia: Self.mediaItems(from: t["result_media"]) ?? [],
                        wikiTopicPath: (t["wiki_topic_path"] as? String) ?? "",
                        wikiTopicTitle: (t["wiki_topic_title"] as? String) ?? "",
                        reworkCount: (t["rework_count"] as? Int) ?? 0,
                        sandboxUsed: (t["sandbox_used"] as? Bool) ?? false,
                        verificationStatus: (t["verification_status"] as? String) ?? "",
                        verificationIssues: (t["verification_issues"] as? [String]) ?? [],
                        triggerProvenance: TriggerProvenanceInfo.parse(t["trigger_provenance"]),
                        pendingApproval: AsyncParkedApprovalInfo.parse(
                            t["pending_approval"],
                            recoveryFallback: t["recovery_approval"],
                            taskApprovalId: t["approval_id"] as? String
                        ),
                        originTurnID: (t["origin_turn_id"] as? String) ?? existing?.originTurnID ?? "",
                        resultBody: (t["result_body"] as? String) ?? existing?.resultBody ?? ""
                    )
                }
            }
        } catch {}
    }

    func cancelBackgroundTask(taskId: String) async {
        guard let url = URL(string: "\(httpBase)/api/tasks/\(taskId)/cancel") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        _ = try? await URLSession.shared.data(for: req)
        await refreshTasks()
    }

    func uploadArtifact(fileURL: URL) async -> StagedAttachment? {
        await uploadArtifactDetailed(fileURL: fileURL).attachment
    }

    func uploadArtifactDetailed(fileURL: URL) async -> (attachment: StagedAttachment?, errorMessage: String?) {
        let filename = fileURL.lastPathComponent
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: fileURL.path, isDirectory: &isDir), isDir.boolValue {
            return (nil, "暂不支持直接投喂文件夹，请拖入具体文件")
        }
        guard let url = URL(string: "\(httpBase)/api/artifacts") else {
            return (nil, "本地服务地址无效")
        }
        guard let fileData = try? Data(contentsOf: fileURL) else {
            return (nil, "无法读取文件「\(filename)」，请检查文件权限")
        }
        guard !fileData.isEmpty else {
            return (nil, "文件「\(filename)」内容为空")
        }

        let boundary = "Boundary-\(UUID().uuidString)"
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

        var body = Data()
        let safeFilename = filename
            .replacingOccurrences(of: "\r", with: "")
            .replacingOccurrences(of: "\n", with: "")
            .replacingOccurrences(of: "\"", with: "_")
        let partContentType = Self.mimeType(for: fileURL)
        body.append("--\(boundary)\r\n".data(using: .utf8)!)
        body.append("Content-Disposition: form-data; name=\"file\"; filename=\"\(safeFilename)\"\r\n".data(using: .utf8)!)
        body.append("Content-Type: \(partContentType)\r\n\r\n".data(using: .utf8)!)
        body.append(fileData)
        body.append("\r\n--\(boundary)--\r\n".data(using: .utf8)!)
        req.httpBody = body

        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse else {
                return (nil, "上传响应异常")
            }
            let obj = JSONHelper.dict(from: data)
            guard http.statusCode == 200 else {
                let serverDetail = (obj?["detail"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if http.statusCode == 413 {
                    return (nil, "文件「\(filename)」超过单次上传大小上限（25 MB）")
                }
                if !serverDetail.isEmpty {
                    return (nil, serverDetail)
                }
                return (nil, "文件「\(filename)」上传失败（HTTP \(http.statusCode)）")
            }
            guard let obj, let aid = obj["artifact_id"] as? String else {
                return (nil, "上传返回缺少 artifact_id")
            }
            let att = StagedAttachment(
                artifactId: aid,
                filename: (obj["filename"] as? String) ?? filename,
                kind: (obj["kind"] as? String) ?? "file"
            )
            return (att, nil)
        } catch {
            return (nil, "无法连接本地 Brain 服务：\(error.localizedDescription)")
        }
    }

    private static func mimeType(for fileURL: URL) -> String {
        switch fileURL.pathExtension.lowercased() {
        case "png": return "image/png"
        case "jpg", "jpeg": return "image/jpeg"
        case "webp": return "image/webp"
        case "gif": return "image/gif"
        case "heic": return "image/heic"
        case "bmp": return "image/bmp"
        case "tif", "tiff": return "image/tiff"
        case "svg": return "image/svg+xml"
        case "pdf": return "application/pdf"
        case "docx": return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        case "xlsx": return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        case "xlsm": return "application/vnd.ms-excel.sheet.macroenabled.12"
        case "pptx": return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        case "csv": return "text/csv"
        case "tsv": return "text/tab-separated-values"
        case "html": return "text/html"
        case "css": return "text/css"
        case "xml": return "application/xml"
        case "yaml", "yml": return "application/x-yaml"
        case "js": return "application/javascript"
        case "txt", "md", "markdown", "log", "swift", "py", "ts", "rtf": return "text/plain"
        case "json": return "application/json"
        default: return "application/octet-stream"
        }
    }

    // MARK: - Wiki REST APIs

    private static func wikiSummary(_ item: [String: Any]) -> WikiPageSummary? {
        guard let path = item["path"] as? String, !path.isEmpty else { return nil }
        let updated = (item["updated_at"] as? Double)
            ?? Double((item["updated_at"] as? Int) ?? 0)
        return WikiPageSummary(
            path: path,
            title: (item["title"] as? String) ?? path,
            kind: (item["kind"] as? String) ?? "topic",
            origin: item["origin"] as? String,
            summary: (item["summary"] as? String) ?? "",
            tags: (item["tags"] as? [String]) ?? [],
            updatedAt: Date(timeIntervalSince1970: updated),
            isPrivate: (item["private"] as? Bool) ?? false,
            linkCount: (item["link_count"] as? Int) ?? 0
        )
    }

    private static func wikiNeighbors(_ raw: Any?) -> [WikiNeighborItem] {
        guard let list = raw as? [[String: Any]] else { return [] }
        return list.compactMap { item in
            guard let path = item["path"] as? String, !path.isEmpty else { return nil }
            return WikiNeighborItem(
                path: path,
                relation: (item["relation"] as? String) ?? "mentions",
                weight: (item["weight"] as? Double) ?? 1.0,
                title: (item["title"] as? String) ?? "",
                summary: (item["summary"] as? String) ?? "",
                antiPatterns: (item["anti_patterns"] as? [String]) ?? [],
                packTags: (item["pack_tags"] as? [String]) ?? []
            )
        }
    }

    func fetchWikiIndex(kind: String) async -> [WikiPageSummary] {
        var components = URLComponents(string: "\(httpBase)/api/wiki/index")
        components?.queryItems = [
            URLQueryItem(name: "kind", value: kind),
            URLQueryItem(name: "limit", value: "200")
        ]
        guard let url = components?.url else { return [] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data),
                  let items = obj["items"] as? [[String: Any]] else { return [] }
            return items.compactMap(Self.wikiSummary)
        } catch {
            return []
        }
    }

    func searchWiki(query: String) async -> [WikiPageSummary] {
        var components = URLComponents(string: "\(httpBase)/api/wiki/search")
        components?.queryItems = [
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "limit", value: "50")
        ]
        guard let url = components?.url else { return [] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data),
                  let items = obj["items"] as? [[String: Any]] else { return [] }
            return items.compactMap(Self.wikiSummary)
        } catch {
            return []
        }
    }

    static func sheetSummary(from obj: [String: Any]) -> SheetSummary? {
        let path = (obj["path"] as? String) ?? (obj["sheet_path"] as? String) ?? ""
        guard !path.isEmpty else { return nil }
        return SheetSummary(
            path: path,
            title: (obj["title"] as? String) ?? path,
            revision: (obj["revision"] as? String) ?? "",
            rowCount: (obj["row_count"] as? Int)
                ?? (obj["row_count"] as? NSNumber)?.intValue ?? 0,
            columnCount: (obj["column_count"] as? Int)
                ?? (obj["column_count"] as? NSNumber)?.intValue ?? 0
        )
    }

    func fetchSheetIndex() async -> [SheetSummary] {
        var components = URLComponents(string: "\(httpBase)/api/sheet/index")
        components?.queryItems = [URLQueryItem(name: "limit", value: "200")]
        guard let url = components?.url else { return [] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data),
                  let items = obj["items"] as? [[String: Any]] else { return [] }
            return items.compactMap(Self.sheetSummary)
        } catch {
            return []
        }
    }

    func fillAIColumn(
        path: String,
        baseRevision: String,
        columnId: String,
        rowIds: [String],
        limit: Int = 20
    ) async -> (ok: Bool, message: String, proposalId: String, filled: Int) {
        guard let url = URL(string: "\(httpBase)/api/sheet/ai_fill") else {
            return (false, "接口地址无效", "", 0)
        }
        let payload: [String: Any] = [
            "path": path,
            "base_revision": baseRevision,
            "column_id": columnId,
            "row_ids": rowIds,
            "limit": limit,
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "AI 列参数无法序列化", "", 0)
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 {
                return (
                    (obj["ok"] as? Bool) ?? true,
                    (obj["message"] as? String) ?? "",
                    (obj["proposal_id"] as? String) ?? "",
                    (obj["filled"] as? Int) ?? 0
                )
            }
            let detail = (obj["detail"] as? String) ?? "AI 列生成失败"
            return (false, detail, "", 0)
        } catch {
            return (false, error.localizedDescription, "", 0)
        }
    }

    func writeSheet(
        path: String,
        baseRevision: String,
        table: [String: Any]? = nil,
        ops: [[String: Any]]? = nil
    ) async -> (ok: Bool, message: String, path: String, revision: String) {
        guard let url = URL(string: "\(httpBase)/api/sheet") else {
            return (false, "接口地址无效", path, "")
        }
        var payload: [String: Any] = [
            "path": path,
            "base_revision": baseRevision,
        ]
        if let table {
            payload["table"] = table
        } else if let ops {
            payload["ops"] = ops
        } else {
            return (false, "没有可写入的表格内容", path, "")
        }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "表格内容无法序列化", path, "")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "PUT"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 {
                return (
                    true,
                    "",
                    (obj["sheet_path"] as? String) ?? path,
                    (obj["revision"] as? String) ?? ""
                )
            }
            if status == 409 {
                let current = (obj["current_revision"] as? String) ?? ""
                return (
                    false,
                    current.isEmpty
                        ? "表格已被其他操作修改，请刷新后重试。"
                        : "表格已被其他操作修改（当前 \(current)），请刷新后重试。",
                    path,
                    current
                )
            }
            let detail = (obj["detail"] as? String) ?? "写入表格失败"
            return (false, detail, path, "")
        } catch {
            return (false, error.localizedDescription, path, "")
        }
    }

    func fetchSheetPayload(path: String) async -> [String: Any]? {
        var components = URLComponents(string: "\(httpBase)/api/sheet")
        components?.queryItems = [URLQueryItem(name: "path", value: path)]
        guard let url = components?.url else { return nil }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            return JSONHelper.dict(from: data)
        } catch {
            return nil
        }
    }

    func createSheet(title: String) async -> (ok: Bool, message: String, path: String) {
        guard let url = URL(string: "\(httpBase)/api/sheet/create") else {
            return (false, "接口地址无效", "")
        }
        guard let body = try? JSONSerialization.data(withJSONObject: ["title": title]) else {
            return (false, "表格名称无法序列化", "")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 || status == 201 {
                return (
                    true,
                    "",
                    (obj["sheet_path"] as? String) ?? ""
                )
            }
            return (false, (obj["detail"] as? String) ?? "新建表格失败", "")
        } catch {
            return (false, error.localizedDescription, "")
        }
    }

    func deleteSheet(path: String) async -> (ok: Bool, message: String) {
        var components = URLComponents(string: "\(httpBase)/api/sheet")
        components?.queryItems = [URLQueryItem(name: "path", value: path)]
        guard let url = components?.url else {
            return (false, "接口地址无效")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (true, "")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "删除表格失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func importSheet(
        fileURL: URL
    ) async -> (ok: Bool, message: String, path: String, title: String) {
        guard let url = URL(string: "\(httpBase)/api/sheet/import") else {
            return (false, "接口地址无效", "", "")
        }
        let accessing = fileURL.startAccessingSecurityScopedResource()
        defer {
            if accessing { fileURL.stopAccessingSecurityScopedResource() }
        }
        guard let fileData = try? Data(contentsOf: fileURL) else {
            return (false, "无法读取所选文件", "", "")
        }
        guard fileData.count <= 32 * 1024 * 1024 else {
            return (false, "文件超过 32 MB 上限", "", "")
        }
        let filename = fileURL.lastPathComponent
        let ext = fileURL.pathExtension.lowercased()
        let mime: String
        switch ext {
        case "csv":
            mime = "text/csv"
        case "txt":
            mime = "text/plain"
        case "xlsx", "xlsm":
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        default:
            return (false, "仅支持 CSV、TXT、XLSX、XLSM", "", "")
        }
        let safeFilename = filename
            .replacingOccurrences(of: "\r", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
            .replacingOccurrences(of: "\"", with: "'")
        let rawTitle = fileURL.deletingPathExtension().lastPathComponent
        let safeTitle = rawTitle
            .replacingOccurrences(of: "\r", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
        let boundary = "Boundary-\(UUID().uuidString)"
        var body = Data()
        func append(_ text: String) {
            body.append(Data(text.utf8))
        }
        append("--\(boundary)\r\n")
        append("Content-Disposition: form-data; name=\"file\"; filename=\"\(safeFilename)\"\r\n")
        append("Content-Type: \(mime)\r\n\r\n")
        body.append(fileData)
        append("\r\n")
        append("--\(boundary)\r\n")
        append("Content-Disposition: form-data; name=\"title\"\r\n\r\n")
        append("\(safeTitle)\r\n")
        append("--\(boundary)--\r\n")

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue(
            "multipart/form-data; boundary=\(boundary)",
            forHTTPHeaderField: "Content-Type"
        )
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 || status == 201 {
                return (
                    true,
                    "",
                    (obj["sheet_path"] as? String) ?? "",
                    (obj["title"] as? String) ?? safeTitle
                )
            }
            let detail = (obj["detail"] as? String) ?? "导入表格失败"
            return (false, detail, "", "")
        } catch {
            return (false, error.localizedDescription, "", "")
        }
    }

    func exportSheet(
        path: String,
        format: String
    ) async -> (ok: Bool, message: String, data: Data, filename: String) {
        var components = URLComponents(string: "\(httpBase)/api/sheet/export")
        components?.queryItems = [
            URLQueryItem(name: "path", value: path),
            URLQueryItem(name: "format", value: format),
        ]
        guard let url = components?.url else {
            return (false, "接口地址无效", Data(), "")
        }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard status == 200 else {
                let detail = (JSONHelper.dict(from: data)?["detail"] as? String)
                    ?? "导出表格失败"
                return (false, detail, Data(), "")
            }
            let stem = path
                .replacingOccurrences(of: ".qtable.json", with: "")
                .replacingOccurrences(of: ".json", with: "")
            let name = URL(fileURLWithPath: stem).lastPathComponent
            let suffix = format == "xlsx" ? ".xlsx" : ".csv"
            return (true, "", data, "\(name)\(suffix)")
        } catch {
            return (false, error.localizedDescription, Data(), "")
        }
    }

    func uploadSheetAsset(
        fileURL: URL,
        sheetPath: String
    ) async -> (ok: Bool, message: String, asset: [String: Any]?) {
        guard let url = URL(string: "\(httpBase)/api/sheet/asset") else {
            return (false, "接口地址无效", nil)
        }
        let accessing = fileURL.startAccessingSecurityScopedResource()
        defer {
            if accessing { fileURL.stopAccessingSecurityScopedResource() }
        }
        guard let fileData = try? Data(contentsOf: fileURL) else {
            return (false, "无法读取所选附件", nil)
        }
        guard fileData.count <= 50 * 1024 * 1024 else {
            return (false, "附件超过 50 MB 上限", nil)
        }
        let filename = fileURL.lastPathComponent
            .replacingOccurrences(of: "\r", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
            .replacingOccurrences(of: "\"", with: "'")
        let boundary = "Boundary-\(UUID().uuidString)"
        var body = Data()
        func append(_ text: String) {
            body.append(Data(text.utf8))
        }
        append("--\(boundary)\r\n")
        append("Content-Disposition: form-data; name=\"path\"\r\n\r\n")
        append("\(sheetPath)\r\n")
        append("--\(boundary)\r\n")
        append("Content-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\n")
        append("Content-Type: application/octet-stream\r\n\r\n")
        body.append(fileData)
        append("\r\n")
        append("--\(boundary)--\r\n")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue(
            "multipart/form-data; boundary=\(boundary)",
            forHTTPHeaderField: "Content-Type"
        )
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 || status == 201 {
                return (true, "", obj)
            }
            return (
                false,
                (obj["detail"] as? String) ?? "上传附件失败",
                nil
            )
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }

    func downloadSheetAsset(
        assetId: String
    ) async -> (ok: Bool, message: String, data: Data) {
        guard let encoded = assetId.addingPercentEncoding(
            withAllowedCharacters: .urlPathAllowed
        ),
              let url = URL(string: "\(httpBase)/api/sheet/asset/\(encoded)") else {
            return (false, "附件地址无效", Data())
        }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard status == 200 else {
                return (false, "打开附件失败", Data())
            }
            return (true, "", data)
        } catch {
            return (false, error.localizedDescription, Data())
        }
    }

    func fetchSheetProposals(path: String) async -> [[String: Any]] {
        var components = URLComponents(string: "\(httpBase)/api/sheet/proposals")
        components?.queryItems = [URLQueryItem(name: "path", value: path)]
        guard let url = components?.url else { return [] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data),
                  let items = obj["items"] as? [[String: Any]] else { return [] }
            return items
        } catch {
            return []
        }
    }

    func applySheetProposal(proposalId: String) async -> (ok: Bool, message: String) {
        guard let encoded = proposalId.addingPercentEncoding(
            withAllowedCharacters: .urlPathAllowed
        ),
              let url = URL(string: "\(httpBase)/api/sheet/proposals/\(encoded)/apply")
        else {
            return (false, "提案 ID 无效")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (true, "")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "应用提案失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func fetchSheetScripts(path: String) async -> [String: Any] {
        var components = URLComponents(string: "\(httpBase)/api/sheet/scripts")
        components?.queryItems = [URLQueryItem(name: "path", value: path)]
        guard let url = components?.url else { return [:] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            return JSONHelper.dict(from: data) ?? [:]
        } catch {
            return [:]
        }
    }

    func runSheetScript(
        path: String,
        baseRevision: String,
        scriptId: String,
        recipeSlug: String,
        parameters: [String: Any] = [:]
    ) async -> [String: Any] {
        guard let url = URL(string: "\(httpBase)/api/sheet/run_script") else {
            return ["ok": false, "message": "接口地址无效"]
        }
        let payload: [String: Any] = [
            "path": path,
            "base_revision": baseRevision,
            "script_id": scriptId,
            "recipe_slug": recipeSlug,
            "timeout_sec": 60,
            "parameters": parameters,
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return ["ok": false, "message": "脚本参数无法序列化"]
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            var result = JSONHelper.dict(from: data) ?? [:]
            if status != 200 {
                result["ok"] = false
                if result["message"] == nil {
                    result["message"] = (result["output"] as? String)
                        ?? (result["detail"] as? String)
                        ?? "脚本运行失败"
                }
            }
            return result
        } catch {
            return ["ok": false, "message": error.localizedDescription]
        }
    }

    func promoteSheetScript(
        path: String,
        scriptId: String,
        recipeSlug: String,
        expectedColumns: [String]
    ) async -> (ok: Bool, message: String) {
        guard let url = URL(string: "\(httpBase)/api/sheet/scripts/promote") else {
            return (false, "接口地址无效")
        }
        let payload: [String: Any] = [
            "path": path,
            "script_id": scriptId,
            "recipe_slug": recipeSlug,
            "expected_columns": expectedColumns,
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "配方参数无法序列化")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (true, "已升级为复用配方")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "升级配方失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func saveSheetScript(
        path: String,
        scriptId: String,
        name: String,
        code: String,
        description: String,
        expectedColumns: [String]
    ) async -> (ok: Bool, message: String) {
        guard let url = URL(string: "\(httpBase)/api/sheet/scripts") else {
            return (false, "接口地址无效")
        }
        let payload: [String: Any] = [
            "path": path,
            "script_id": scriptId,
            "scope": "script",
            "name": name,
            "description": description,
            "code": code,
            "expected_columns": expectedColumns,
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "脚本参数无法序列化")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 {
                return (true, (obj["summary"] as? String) ?? "脚本已保存")
            }
            return ((obj["ok"] as? Bool) ?? false, (obj["output"] as? String) ?? "保存脚本失败")
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func deleteSheetScript(
        path: String,
        scriptId: String,
        recipeSlug: String
    ) async -> (ok: Bool, message: String) {
        var components = URLComponents(string: "\(httpBase)/api/sheet/scripts")
        var items = [URLQueryItem(name: "path", value: path)]
        if recipeSlug.isEmpty {
            items.append(URLQueryItem(name: "script_id", value: scriptId))
        } else {
            items.append(URLQueryItem(name: "recipe_slug", value: recipeSlug))
        }
        components?.queryItems = items
        guard let url = components?.url else {
            return (false, "接口地址无效")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (true, "已删除脚本")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "删除脚本失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func approveSheetScript(
        path: String,
        scriptId: String,
        recipeSlug: String
    ) async -> (ok: Bool, message: String) {
        guard let url = URL(string: "\(httpBase)/api/sheet/scripts/approve") else {
            return (false, "接口地址无效")
        }
        var payload: [String: Any] = ["path": path]
        if recipeSlug.isEmpty {
            payload["script_id"] = scriptId
        } else {
            payload["recipe_slug"] = recipeSlug
        }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "审批参数无法序列化")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (true, "已审批脚本")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "审批脚本失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func rejectSheetProposal(proposalId: String) async -> (ok: Bool, message: String) {
        guard let encoded = proposalId.addingPercentEncoding(
            withAllowedCharacters: .urlPathAllowed
        ),
              let url = URL(string: "\(httpBase)/api/sheet/proposals/\(encoded)")
        else {
            return (false, "提案 ID 无效")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (true, "")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "拒绝提案失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    enum WikiSaveResult: Sendable {
        case saved(WikiPageDetail)
        case conflict(currentRevision: String)
        case failed(String)
    }

    static func parseWikiPageDetail(from obj: [String: Any]) -> WikiPageDetail? {
        guard let pagePath = obj["path"] as? String else { return nil }
        let neighbors = obj["neighbors"] as? [String: Any] ?? [:]
        return WikiPageDetail(
            path: pagePath,
            title: (obj["title"] as? String) ?? pagePath,
            kind: (obj["kind"] as? String) ?? "topic",
            origin: obj["origin"] as? String,
            summary: (obj["summary"] as? String) ?? "",
            tags: (obj["tags"] as? [String]) ?? [],
            markdown: (obj["markdown"] as? String) ?? "",
            revision: (obj["revision"] as? String) ?? "",
            isPrivate: (obj["private"] as? Bool) ?? false,
            fileURL: (obj["file_url"] as? String) ?? "",
            topics: Self.wikiNeighbors(neighbors["topics"]),
            sources: Self.wikiNeighbors(neighbors["sources"]),
            pitfalls: Self.wikiNeighbors(neighbors["pitfalls"])
        )
    }

    func fetchWikiPage(path: String) async -> WikiPageDetail? {
        var components = URLComponents(string: "\(httpBase)/api/wiki/page")
        components?.queryItems = [URLQueryItem(name: "path", value: path)]
        guard let url = components?.url else { return nil }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data) else { return nil }
            return Self.parseWikiPageDetail(from: obj)
        } catch {
            return nil
        }
    }

    func saveWikiPage(
        path: String,
        markdown: String,
        baseRevision: String,
        title: String? = nil,
        tags: [String]? = nil
    ) async -> WikiSaveResult {
        guard let url = URL(string: "\(httpBase)/api/wiki/page") else {
            return .failed("保存地址无效")
        }
        var body: [String: Any] = [
            "path": path,
            "markdown": markdown,
            "base_revision": baseRevision,
        ]
        if let title, !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            body["title"] = title
        }
        if let tags {
            body["tags"] = tags
        }
        var req = URLRequest(url: url)
        req.httpMethod = "PUT"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 409 {
                let obj = JSONHelper.dict(from: data) ?? [:]
                let currentRev = (obj["current_revision"] as? String) ?? ""
                return .conflict(currentRevision: currentRev)
            }
            guard (200..<300).contains(status),
                  let obj = JSONHelper.dict(from: data),
                  let updated = Self.parseWikiPageDetail(from: obj)
            else {
                let obj = JSONHelper.dict(from: data) ?? [:]
                let detail = (obj["detail"] as? String) ?? "HTTP \(status)"
                return .failed(detail)
            }
            return .saved(updated)
        } catch {
            return .failed(error.localizedDescription)
        }
    }

    func createWikiPage(
        title: String = "",
        kind: String = "doc",
        markdown: String = "",
        tags: [String]? = nil,
        origin: String = ""
    ) async -> WikiPageDetail? {
        guard let url = URL(string: "\(httpBase)/api/wiki/page") else { return nil }
        var body: [String: Any] = [
            "title": title,
            "kind": kind,
            "markdown": markdown,
        ]
        if !origin.isEmpty {
            body["origin"] = origin
        }
        if let tags {
            body["tags"] = tags
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard (200..<300).contains(status),
                  let obj = JSONHelper.dict(from: data)
            else { return nil }
            return Self.parseWikiPageDetail(from: obj)
        } catch {
            return nil
        }
    }

    struct WikiUploadedAsset: Sendable {
        let path: String
        let url: String
        let mediaType: String
        let filename: String
    }

    var wikiAssetBaseURL: String {
        "\(httpBase)/api/wiki/asset"
    }

    func uploadWikiAsset(filename: String, dataBase64: String) async -> WikiUploadedAsset? {
        guard let url = URL(string: "\(httpBase)/api/wiki/asset") else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(
            withJSONObject: [
                "filename": filename,
                "data_base64": dataBase64,
            ]
        )
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard (200..<300).contains(status),
                  let obj = JSONHelper.dict(from: data),
                  let path = obj["path"] as? String
            else { return nil }
            return WikiUploadedAsset(
                path: path,
                url: (obj["url"] as? String) ?? "",
                mediaType: (obj["media_type"] as? String) ?? "image",
                filename: (obj["filename"] as? String) ?? filename
            )
        } catch {
            return nil
        }
    }

    func uploadWikiAsset(fileURL: URL) async -> WikiUploadedAsset? {
        guard let data = try? Data(contentsOf: fileURL), !data.isEmpty else { return nil }
        let b64 = data.base64EncodedString()
        return await uploadWikiAsset(filename: fileURL.lastPathComponent, dataBase64: b64)
    }

    func deleteWikiPage(path: String) async -> Bool {
        var components = URLComponents(string: "\(httpBase)/api/wiki/page")
        components?.queryItems = [URLQueryItem(name: "path", value: path)]
        guard let url = components?.url else { return false }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard (200..<300).contains(status) else { return false }
            if let obj = JSONHelper.dict(from: data), let deleted = obj["deleted"] as? Bool {
                return deleted
            }
            return true
        } catch {
            return false
        }
    }

    // MARK: - Workspace Trash & Backup REST APIs

    struct WorkspaceTrashItem: Identifiable, Equatable, Sendable {
        let kind: String // "doc" or "sheet"
        let trashName: String
        let title: String
        let summary: String
        let deletedAt: Date
        var id: String { "\(kind):\(trashName)" }
    }

    func fetchTrashItems() async -> [WorkspaceTrashItem] {
        guard let url = URL(string: "\(httpBase)/api/workspace/trash") else { return [] }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard status == 200,
                  let obj = JSONHelper.dict(from: data),
                  let items = obj["items"] as? [[String: Any]]
            else { return [] }
            return items.compactMap { raw in
                guard let kind = raw["kind"] as? String,
                      let trashName = raw["trash_name"] as? String,
                      !trashName.isEmpty
                else { return nil }
                let deletedTs = (raw["deleted_at"] as? Double)
                    ?? Double((raw["deleted_at"] as? Int) ?? 0)
                return WorkspaceTrashItem(
                    kind: kind,
                    trashName: trashName,
                    title: (raw["title"] as? String) ?? trashName,
                    summary: (raw["summary"] as? String) ?? "",
                    deletedAt: Date(timeIntervalSince1970: deletedTs)
                )
            }
        } catch {
            return []
        }
    }

    func restoreTrashItem(kind: String, trashName: String) async -> (ok: Bool, message: String, path: String) {
        guard let url = URL(string: "\(httpBase)/api/workspace/trash/restore"),
              let body = try? JSONSerialization.data(withJSONObject: [
                  "kind": kind,
                  "trash_name": trashName,
              ])
        else { return (false, "参数无效", "") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if (200..<300).contains(status) {
                return (true, "已恢复「\((obj["title"] as? String) ?? trashName)」", (obj["path"] as? String) ?? "")
            }
            return (false, (obj["detail"] as? String) ?? "恢复失败", "")
        } catch {
            return (false, error.localizedDescription, "")
        }
    }

    func purgeTrash(kind: String? = nil, trashName: String? = nil) async -> (ok: Bool, purged: Int, message: String) {
        var components = URLComponents(string: "\(httpBase)/api/workspace/trash")
        var queryItems: [URLQueryItem] = []
        if let kind, !kind.isEmpty {
            queryItems.append(URLQueryItem(name: "kind", value: kind))
        }
        if let trashName, !trashName.isEmpty {
            queryItems.append(URLQueryItem(name: "trash_name", value: trashName))
        }
        if !queryItems.isEmpty {
            components?.queryItems = queryItems
        }
        guard let url = components?.url else { return (false, 0, "地址无效") }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if (200..<300).contains(status) {
                let count = (obj["purged"] as? Int) ?? 0
                return (true, count, "已彻底清理 \(count) 项")
            }
            return (false, 0, (obj["detail"] as? String) ?? "清理失败")
        } catch {
            return (false, 0, error.localizedDescription)
        }
    }

    func downloadWorkspaceBackup() async -> (ok: Bool, data: Data, filename: String, message: String) {
        guard let url = URL(string: "\(httpBase)/api/workspace/backup") else {
            return (false, Data(), "", "备份地址无效")
        }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            let http = response as? HTTPURLResponse
            let status = http?.statusCode ?? 0
            guard status == 200, !data.isEmpty else {
                let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "导出备份失败"
                return (false, Data(), "", detail)
            }
            let formatter = DateFormatter()
            formatter.dateFormat = "yyyyMMdd-HHmmss"
            let filename = "qimingxing-backup-\(formatter.string(from: Date())).zip"
            return (true, data, filename, "已生成本地知识库备份")
        } catch {
            return (false, Data(), "", error.localizedDescription)
        }
    }

    /// Streams an ephemeral in-document AI assist response via SSE with full
    /// QuickEntry-parity context (L1/L2/skills/recent session + tools) without
    /// polluting the main conversation thread history.
    func streamInlineAssist(
        docPath: String,
        docTitle: String,
        markdown: String,
        selectedText: String,
        instruction: String,
        preset: String,
        history: [[String: String]],
        onMeta: (@MainActor (Int, Int, Int, Bool) -> Void)? = nil,
        onStatus: (@MainActor (String, String, String) -> Void)? = nil,
        onChunk: @escaping @MainActor (String) -> Void,
        onDone: @escaping @MainActor (String, Bool) -> Void,
        onError: @escaping @MainActor (String) -> Void
    ) async {
        guard let url = URL(string: "\(httpBase)/api/wiki/inline-assist") else {
            onError("行内协作服务地址无效。")
            return
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        let payload: [String: Any] = [
            "doc_path": docPath,
            "doc_title": docTitle,
            "markdown": markdown,
            "selected_text": selectedText,
            "instruction": instruction,
            "preset": preset,
            "history": history,
        ]
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)

        do {
            let (bytes, response) = try await URLSession.shared.bytes(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard (200..<300).contains(status) else {
                onError("行内协作服务返回 HTTP \(status)")
                return
            }
            var accumulated = ""
            var finished = false
            for try await rawLine in bytes.lines {
                if Task.isCancelled { return }
                let line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
                guard line.hasPrefix("data:") else { continue }
                let jsonStr = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                guard let data = jsonStr.data(using: .utf8),
                      let obj = JSONHelper.dict(from: data),
                      let type = obj["type"] as? String
                else { continue }

                switch type {
                case "meta":
                    let facts = (obj["facts_count"] as? Int) ?? 0
                    let memories = (obj["memories_count"] as? Int) ?? 0
                    let wiki = (obj["wiki_count"] as? Int) ?? 0
                    let tools = (obj["tools_enabled"] as? Bool) ?? false
                    onMeta?(facts, memories, wiki, tools)
                case "status":
                    let st = (obj["status"] as? String) ?? "running"
                    let tool = (obj["tool"] as? String) ?? ""
                    let label = (obj["label"] as? String) ?? ""
                    onStatus?(st, tool, label)
                case "delta":
                    if let chunk = obj["text"] as? String, !chunk.isEmpty {
                        accumulated += chunk
                        onChunk(chunk)
                    }
                case "done":
                    finished = true
                    let finalText = (obj["text"] as? String) ?? accumulated
                    let diffStaged = (obj["diff_staged"] as? Bool) ?? false
                    onDone(finalText, diffStaged)
                    return
                case "error":
                    finished = true
                    let msg = (obj["message"] as? String) ?? "行内协作生成失败。"
                    onError(msg)
                    return
                default:
                    break
                }
            }
            if !finished && !Task.isCancelled {
                onDone(accumulated, false)
            }
        } catch is CancellationError {
            return
        } catch {
            if !Task.isCancelled {
                onError(error.localizedDescription)
            }
        }
    }

    func streamSheetAssist(
        sheetPath: String,
        baseRevision: String,
        prompt: String,
        selection: [String: Any],
        dataScope: [String: Any] = [:],
        requestId: String = "",
        activeView: String,
        history: [[String: String]],
        onMeta: (@MainActor (Int, Int, Int, Bool) -> Void)? = nil,
        onStatus: (@MainActor (String, String, String) -> Void)? = nil,
        onChunk: @escaping @MainActor (String) -> Void,
        onDone: @escaping @MainActor (String, Bool, [String: Any]?, String) -> Void,
        onError: @escaping @MainActor (String) -> Void
    ) async {
        guard let url = URL(string: "\(httpBase)/api/sheet/assist") else {
            onError("智能表协作服务地址无效。")
            return
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        var payload: [String: Any] = [
            "path": sheetPath,
            "base_revision": baseRevision,
            "prompt": prompt,
            "selection": selection,
            "active_view": activeView,
            "history": history,
        ]
        if !requestId.isEmpty {
            payload["request_id"] = requestId
        }
        if !dataScope.isEmpty {
            payload["data_scope"] = dataScope
        }
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)

        do {
            let (bytes, response) = try await URLSession.shared.bytes(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard (200..<300).contains(status) else {
                onError("智能表协作服务返回 HTTP \(status)")
                return
            }
            var accumulated = ""
            var finished = false
            for try await rawLine in bytes.lines {
                if Task.isCancelled { return }
                let line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
                guard line.hasPrefix("data:") else { continue }
                let jsonStr = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                guard let data = jsonStr.data(using: .utf8),
                      let obj = JSONHelper.dict(from: data),
                      let type = obj["type"] as? String
                else { continue }

                switch type {
                case "meta":
                    let facts = (obj["facts_count"] as? Int) ?? 0
                    let memories = (obj["memories_count"] as? Int) ?? 0
                    let wiki = (obj["wiki_count"] as? Int) ?? 0
                    let tools = (obj["tools_enabled"] as? Bool) ?? false
                    onMeta?(facts, memories, wiki, tools)
                case "status":
                    let st = (obj["status"] as? String) ?? "running"
                    let tool = (obj["tool"] as? String) ?? ""
                    let label = (obj["label"] as? String) ?? ""
                    onStatus?(st, tool, label)
                case "delta":
                    if let chunk = obj["text"] as? String, !chunk.isEmpty {
                        accumulated += chunk
                        onChunk(chunk)
                    }
                case "done":
                    finished = true
                    let finalText = (obj["text"] as? String) ?? accumulated
                    let diffStaged = (obj["diff_staged"] as? Bool) ?? false
                    let presentation = obj["presentation"] as? [String: Any]
                    let doneRevision = (obj["revision"] as? String) ?? baseRevision
                    onDone(finalText, diffStaged, presentation, doneRevision)
                    return
                case "error":
                    finished = true
                    let msg = (obj["message"] as? String) ?? "智能表协作生成失败。"
                    onError(msg)
                    return
                default:
                    break
                }
            }
            if !finished && !Task.isCancelled {
                onDone(accumulated, false, nil, baseRevision)
            }
        } catch is CancellationError {
            return
        } catch {
            if !Task.isCancelled {
                onError(error.localizedDescription)
            }
        }
    }

    func setWikiPrivate(path: String, isPrivate: Bool) async -> Bool {
        guard let url = URL(string: "\(httpBase)/api/wiki/privacy") else { return false }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(
            withJSONObject: ["path": path, "private": isPrivate]
        )
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            if let obj = JSONHelper.dict(from: data) {
                return (obj["private"] as? Bool) ?? isPrivate
            }
        } catch {}
        return false
    }

    func fetchTodayUsage() async -> TodayUsageSnapshot? {
        guard let url = URL(string: "\(httpBase)/api/memory/debug") else { return nil }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data),
                  let usage = obj["today_usage"] as? [String: Any] else { return nil }
            return TodayUsageSnapshot(
                calls: (usage["calls"] as? Int) ?? 0,
                promptTokens: (usage["prompt_tokens"] as? Int) ?? 0,
                cachedInputTokens: (usage["cached_input_tokens"] as? Int) ?? 0,
                completionTokens: (usage["completion_tokens"] as? Int) ?? 0,
                totalCostCny: (usage["total_cost_cny"] as? Double) ?? 0,
                cacheHitRate: (usage["cache_hit_rate"] as? Double) ?? 0
            )
        } catch {
            return nil
        }
    }

    func fetchStepPlanUsage() async -> StepPlanUsageSnapshot? {
        guard let url = URL(string: "\(httpBase)/api/config/stepfun/usage") else { return nil }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
                  let obj = JSONHelper.dict(from: data) else { return nil }
            return StepPlanUsageSnapshot.parse(obj)
        } catch {
            return nil
        }
    }

    func fetchDeepSeekBalance() async -> DeepSeekBalanceSnapshot? {
        guard let url = URL(string: "\(httpBase)/api/config/deepseek/balance") else { return nil }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
                  let obj = JSONHelper.dict(from: data) else { return nil }
            return DeepSeekBalanceSnapshot.parse(obj)
        } catch {
            return nil
        }
    }

    // MARK: - Skills & scheduled tasks

    private static func skillItem(_ raw: [String: Any]) -> SkillListItem? {
        guard let skillId = raw["skill_id"] as? String, !skillId.isEmpty else {
            return nil
        }
        let updated = (raw["updated_at"] as? Double) ?? 0
        let lastUsed = (raw["last_used_at"] as? Double) ?? 0
        let security = (raw["security"] as? [String: Any]) ?? [:]
        return SkillListItem(
            skillId: skillId,
            name: (raw["name"] as? String) ?? skillId,
            kind: (raw["kind"] as? String) ?? "procedure",
            status: (raw["status"] as? String) ?? "active",
            triggerIntent: (raw["trigger_intent"] as? String) ?? "",
            prerequisites: (raw["prerequisites"] as? String) ?? "",
            steps: (raw["steps"] as? [String]) ?? [],
            antiPatterns: (raw["anti_patterns"] as? [String]) ?? [],
            packTags: (raw["pack_tags"] as? [String]) ?? [],
            successCount: (raw["success_count"] as? Int) ?? 0,
            failureCount: (raw["failure_count"] as? Int) ?? 0,
            useCount: (raw["use_count"] as? Int) ?? 0,
            successRate: (raw["success_rate"] as? Double) ?? 1,
            updatedAt: Date(timeIntervalSince1970: updated),
            source: (raw["source"] as? String) ?? "learned",
            sourceTier: (raw["source_tier"] as? String) ?? "",
            overlay: SkillOverlay.parse(raw["overlay"]),
            path: (raw["path"] as? String) ?? "",
            integrityOK: (raw["integrity_ok"] as? Bool) ?? true,
            detailText: (raw["description"] as? String) ?? "",
            sourceURL: (raw["source_url"] as? String) ?? "",
            lastUsedAt: lastUsed > 0
                ? Date(timeIntervalSince1970: lastUsed)
                : nil,
            reworks: (raw["reworks"] as? Int) ?? 0,
            avgSteps: (raw["avg_steps"] as? Double) ?? 0,
            securityRiskLevel: (security["risk_level"] as? String) ?? "low",
            securityBlocked: (security["blocked"] as? Bool) ?? false,
            securityFindingsCount: (security["findings_count"] as? Int) ?? 0
        )
    }

    func fetchDiscoverableSkills(forceRefresh: Bool = false) async -> [DiscoverableSkill] {
        switch await fetchDiscoverableSkillsResult(forceRefresh: forceRefresh) {
        case let .success(items):
            return items
        case .failure:
            return discoverableSkillsCache
        }
    }

    func fetchDiscoverableSkillsResult(forceRefresh: Bool = false) async -> Result<[DiscoverableSkill], Error> {
        if !forceRefresh,
           let cachedAt = discoverableSkillsCachedAt,
           Date().timeIntervalSince(cachedAt) < Self.discoverableSkillsTTL {
            return .success(discoverableSkillsCache)
        }
        guard let url = URL(string: "\(httpBase)/api/skills/discover") else {
            return .failure(URLError(.badURL))
        }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
                let code = (response as? HTTPURLResponse)?.statusCode ?? -1
                return .failure(NSError(domain: "BrainClient.Skills", code: code, userInfo: [NSLocalizedDescriptionKey: "技能服务返回 HTTP \(code)"]))
            }
            guard let object = JSONHelper.dict(from: data),
                  let rawItems = object["items"] as? [[String: Any]] else {
                return .failure(NSError(domain: "BrainClient.Skills", code: -2, userInfo: [NSLocalizedDescriptionKey: "技能列表响应格式无效"]))
            }
            let items = rawItems.compactMap(Self.discoverableSkill)
            discoverableSkillsCache = items
            discoverableSkillsCachedAt = Date()
            return .success(items)
        } catch {
            return .failure(error)
        }
    }

    private static func discoverableSkill(_ raw: [String: Any]) -> DiscoverableSkill? {
        guard let skillId = raw["skill_id"] as? String, !skillId.isEmpty else { return nil }
        return DiscoverableSkill(
            skillId: skillId,
            name: (raw["name"] as? String) ?? skillId,
            description: (raw["description"] as? String) ?? "",
            source: (raw["source"] as? String) ?? "managed",
            readOnly: (raw["read_only"] as? Bool) ?? false,
            userInvocable: (raw["user_invocable"] as? Bool) ?? true,
            argumentHint: (raw["argument_hint"] as? String) ?? "",
            compatibility: (raw["compatibility"] as? String) ?? "",
            fingerprint: (raw["fingerprint"] as? String) ?? "",
            kind: (raw["kind"] as? String) ?? "procedure",
            status: (raw["status"] as? String) ?? "active",
            integrityOK: (raw["integrity_ok"] as? Bool) ?? true,
            securityRiskLevel: (raw["security_risk_level"] as? String) ?? "low",
            securityBlocked: (raw["security_blocked"] as? Bool) ?? false,
            path: (raw["path"] as? String) ?? "",
            disabledByUser: (raw["disabled_by_user"] as? Bool) ?? false,
            securityReason: (raw["security_reason"] as? String) ?? ""
        )
    }

    func fetchSkills() async -> SkillsSnapshot? {
        guard let url = URL(string: "\(httpBase)/api/skills") else { return nil }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data) else { return nil }
            let items = (obj["items"] as? [[String: Any]] ?? []).compactMap(Self.skillItem)
            let external = (obj["external"] as? [[String: Any]] ?? []).compactMap(Self.skillItem)
            let clientSkills = (obj["client_skills"] as? [[String: Any]] ?? []).compactMap(Self.discoverableSkill)
            return SkillsSnapshot(
                autoLearn: (obj["auto_learn"] as? Bool) ?? true,
                items: items,
                external: external,
                compatEnabled: (obj["compat_enabled"] as? Bool) ?? true,
                compatExtraRoots: (obj["compat_extra_roots"] as? [String]) ?? [],
                compatDisabledIDs: (obj["compat_disabled_ids"] as? [String]) ?? [],
                clientSkills: clientSkills
            )
        } catch {
            return nil
        }
    }

    func fetchPluginCommands() async -> [PluginCommandItem] {
        switch await fetchPluginCommandsResult() {
        case let .success(items):
            return items
        case .failure:
            return []
        }
    }

    func fetchPluginCommandsResult() async -> Result<[PluginCommandItem], Error> {
        guard let url = URL(string: "\(httpBase)/api/plugins") else {
            return .failure(URLError(.badURL))
        }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
                let code = (response as? HTTPURLResponse)?.statusCode ?? -1
                return .failure(NSError(domain: "BrainClient.Commands", code: code, userInfo: [NSLocalizedDescriptionKey: "指令服务返回 HTTP \(code)"]))
            }
            guard let object = JSONHelper.dict(from: data),
                  let rawCommands = object["commands"] as? [[String: Any]] else {
                return .failure(NSError(domain: "BrainClient.Commands", code: -2, userInfo: [NSLocalizedDescriptionKey: "指令列表响应格式无效"]))
            }
            let items: [PluginCommandItem] = rawCommands.compactMap { raw in
                guard let name = raw["name"] as? String, !name.isEmpty else { return nil }
                return PluginCommandItem(
                    name: name,
                    description: raw["description"] as? String ?? "",
                    inputHint: raw["input_hint"] as? String ?? "",
                    risk: raw["risk"] as? String ?? "safe",
                    pluginId: raw["plugin_id"] as? String,
                    core: raw["core"] as? Bool ?? false
                )
            }
            return .success(items)
        } catch {
            return .failure(error)
        }
    }

    func toggleSkill(skillId: String, enabled: Bool) async -> (Bool, String) {
        guard let encoded = skillId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(httpBase)/api/skills/\(encoded)/toggle") else {
            return (false, "技能 id 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["enabled": enabled])
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 { return (true, "") }
            let detail = JSONHelper.dict(from: data).flatMap { $0["detail"] as? String }
            return (false, detail ?? "更新技能状态失败（HTTP \(status)）")
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func deleteSkill(skillId: String) async -> (Bool, String) {
        guard let encoded = skillId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(httpBase)/api/skills/\(encoded)") else {
            return (false, "技能 id 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 { return (true, "") }
            let detail = JSONHelper.dict(from: data).flatMap { $0["detail"] as? String }
            return (false, detail ?? "删除技能失败（HTTP \(status)）")
        } catch {
            return (false, error.localizedDescription)
        }
    }

    private func skillMutation(
        skillId: String,
        suffix: String
    ) async -> (SkillListItem?, String) {
        guard let encoded = skillId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(httpBase)/api/skills/\(encoded)/\(suffix)") else {
            return (nil, "技能 id 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("{}".utf8)
        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard status == 200,
                  let obj = JSONHelper.dict(from: data),
                  let raw = obj["item"] as? [String: Any] else {
                let detail = JSONHelper.dict(from: data).flatMap { $0["detail"] as? String }
                return (nil, detail ?? "技能操作失败（HTTP \(status)）")
            }
            return (Self.skillItem(raw), "")
        } catch {
            return (nil, error.localizedDescription)
        }
    }

    func revalidateSkill(skillId: String) async -> (SkillListItem?, String) {
        await skillMutation(skillId: skillId, suffix: "revalidate")
    }

    func resetSkillOverlay(skillId: String) async -> (SkillListItem?, String) {
        await skillMutation(skillId: skillId, suffix: "overlay/reset")
    }

    func saveSkillAutoLearn(_ enabled: Bool) async -> Bool {
        let (ok, _) = await saveSettings(["skills": ["auto_learn": enabled]])
        return ok
    }

    func saveCompatSkillsSettings(
        enabled: Bool? = nil,
        extraReadonlyRoots: [String]? = nil,
        disabledSkillIDs: [String]? = nil
    ) async -> (Bool, String) {
        var patch: [String: Any] = [:]
        if let enabled { patch["enabled"] = enabled }
        if let extraReadonlyRoots { patch["extra_readonly_roots"] = extraReadonlyRoots }
        if let disabledSkillIDs { patch["disabled_skill_ids"] = disabledSkillIDs }
        let result = await saveSettings(["compat_skills": patch])
        if result.0 {
            discoverableSkillsCachedAt = nil
        }
        return result
    }

    private static func scheduledTaskItem(_ raw: [String: Any]) -> ScheduledTaskListItem? {
        guard let taskId = raw["task_id"] as? String, !taskId.isEmpty else {
            return nil
        }
        let next = (raw["next_run_at"] as? Double) ?? 0
        let last = (raw["last_run_at"] as? Double) ?? 0
        let created = (raw["created_at"] as? Double) ?? 0
        return ScheduledTaskListItem(
            taskId: taskId,
            title: (raw["title"] as? String) ?? taskId,
            taskType: (raw["task_type"] as? String) ?? "reminder",
            scheduleKind: (raw["schedule_kind"] as? String) ?? "once",
            scheduleExpr: (raw["schedule_expr"] as? String) ?? "",
            nextRunAt: next > 0 ? Date(timeIntervalSince1970: next) : nil,
            lastRunAt: last > 0 ? Date(timeIntervalSince1970: last) : nil,
            status: (raw["status"] as? String) ?? "active",
            createdAt: Date(timeIntervalSince1970: created)
        )
    }

    func fetchScheduledTasks() async -> [ScheduledTaskListItem] {
        guard let url = URL(string: "\(httpBase)/api/scheduled_tasks") else { return [] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data),
                  let items = obj["tasks"] as? [[String: Any]] else { return [] }
            return items.compactMap(Self.scheduledTaskItem)
        } catch {
            return []
        }
    }

    func toggleScheduledTask(taskId: String, enabled: Bool) async -> Bool {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(httpBase)/api/scheduled_tasks/\(encoded)/toggle") else {
            return false
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["enabled": enabled])
        do {
            let (_, response) = try await URLSession.shared.data(for: req)
            return (response as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }

    func cancelScheduledTask(taskId: String) async -> Bool {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(httpBase)/api/scheduled_tasks/\(encoded)") else {
            return false
        }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        do {
            let (_, response) = try await URLSession.shared.data(for: req)
            return (response as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }

    func fetchSettings() async -> [String: Any]? {
        guard let url = URL(string: "\(httpBase)/api/config/settings") else { return nil }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            return JSONHelper.dict(from: data)
        } catch {
            return nil
        }
    }

    func fetchBrowserStatus() async -> [String: Any]? {
        guard let url = URL(string: "\(httpBase)/api/browser/status") else { return nil }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            return JSONHelper.dict(from: data)
        } catch {
            return nil
        }
    }

    func testBrowserCDP(endpoint: String) async -> [String: Any]? {
        guard let url = URL(string: "\(httpBase)/api/browser/test_cdp"),
              let body = try? JSONSerialization.data(withJSONObject: ["endpoint": endpoint])
        else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            return JSONHelper.dict(from: data)
        } catch {
            return nil
        }
    }

    func clearBrowserProfile() async -> [String: Any]? {
        guard let url = URL(string: "\(httpBase)/api/browser/clear_profile") else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            return JSONHelper.dict(from: data)
        } catch {
            return nil
        }
    }

    func saveSettings(_ updates: [String: Any]) async -> (Bool, String) {
        guard let url = URL(string: "\(httpBase)/api/config/settings"),
              let body = try? JSONSerialization.data(withJSONObject: updates)
        else { return (false, "参数序列化失败") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let obj = JSONHelper.dict(from: data)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                return (true, "设置已保存并热生效")
            }
            return (false, (obj?["detail"] as? String) ?? "保存失败")
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func sendFeedback(turnId: String, rating: String, prompt: String, answer: String) async {
        guard let url = URL(string: "\(httpBase)/api/feedback") else { return }
        let payload: [String: Any] = [
            "turn_id": turnId,
            "rating": rating,
            "profile": activeProfile,
            "prompt": prompt,
            "answer": answer,
            "source": "shell_macos"
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        _ = try? await URLSession.shared.data(for: req)
    }

    func discoverModels(providerId: String, apiKey: String = "") async -> (Bool, String, Int) {
        guard let url = URL(string: "\(httpBase)/api/models/discover") else {
            return (false, "无效的 Brain 地址", 0)
        }
        var payload: [String: Any] = ["provider_id": providerId]
        if !apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            payload["api_key"] = apiKey
        }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "参数序列化失败", 0)
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let obj = JSONHelper.dict(from: data)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                let count = (obj?["count"] as? Int) ?? 0
                return (true, "已同步 \(count) 个模型", count)
            }
            return (false, (obj?["detail"] as? String) ?? "刷新模型失败", 0)
        } catch {
            return (false, error.localizedDescription, 0)
        }
    }

    func testProvider(_ payload: [String: Any]) async -> (Bool, String) {
        guard let url = URL(string: "\(httpBase)/api/config/test_provider"),
              let body = try? JSONSerialization.data(withJSONObject: payload)
        else { return (false, "参数错误") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            if let obj = JSONHelper.dict(from: data) {
                let ok = (obj["ok"] as? Bool) ?? false
                let msg = (obj["message"] as? String) ?? (ok ? "连通正常" : "连通失败")
                return (ok, msg)
            }
            return (false, "响应解析失败")
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func fetchMCPServers() async -> [MCPServerViewModel] {
        guard let url = URL(string: "\(httpBase)/api/mcp/servers") else { return [] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            guard let obj = JSONHelper.dict(from: data),
                  let rawList = obj["servers"] as? [[String: Any]]
            else { return [] }
            return rawList.map { s in
                MCPServerViewModel(
                    name: (s["name"] as? String) ?? "",
                    enabled: (s["enabled"] as? Bool) ?? true,
                    transport: (s["transport"] as? String) ?? "stdio",
                    command: (s["command"] as? String) ?? "",
                    args: (s["args"] as? [String]) ?? [],
                    url: (s["url"] as? String) ?? "",
                    authMode: (s["auth_mode"] as? String) ?? "none",
                    safeTools: (s["safe_tools"] as? [String]) ?? [],
                    status: (s["status"] as? String) ?? "offline",
                    error: (s["error"] as? String) ?? "",
                    hasOAuthToken: (s["has_oauth_token"] as? Bool) ?? false
                )
            }
        } catch {
            return []
        }
    }

    func upsertMCPServer(_ bodyDict: [String: Any]) async -> (Bool, String) {
        guard let url = URL(string: "\(httpBase)/api/mcp/servers"),
              let body = try? JSONSerialization.data(withJSONObject: bodyDict)
        else { return (false, "参数序列化失败") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let obj = JSONHelper.dict(from: data)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                return (true, "MCP 服务已保存并重载")
            }
            return (false, (obj?["detail"] as? String) ?? "保存失败")
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func deleteMCPServer(name: String) async {
        guard let encoded = name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(httpBase)/api/mcp/servers/\(encoded)")
        else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        _ = try? await URLSession.shared.data(for: req)
    }

    func authorizeMCPServer(name: String) async -> (Bool, String, String?) {
        guard let encoded = name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(httpBase)/api/mcp/servers/\(encoded)/authorize")
        else { return (false, "无效服务名", nil) }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            let obj = JSONHelper.dict(from: data) ?? [:]
            let ok = (obj["ok"] as? Bool) ?? false
            let msg = (obj["message"] as? String) ?? (ok ? "请在浏览器完成授权" : "授权启动失败")
            let authURL = obj["authorize_url"] as? String
            return (ok, msg, authURL)
        } catch {
            return (false, error.localizedDescription, nil)
        }
    }
}

extension Notification.Name {
    static let qmxOpenQuickEntry = Notification.Name("com.qimingxing.openQuickEntry")
    static let qmxOpenSettings = Notification.Name("com.qimingxing.openSettings")
    static let qmxFocusSkill = Notification.Name("com.qimingxing.focusSkill")
}
