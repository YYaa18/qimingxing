import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

@MainActor
final class QuickEntryController: NSObject, NSWindowDelegate {
    static let wingWidth: CGFloat = QuickEntryLayout.wingWidth

    private var panel: FloatingQuickEntryPanel?
    private weak var previousApp: NSRunningApplication?
    private let brainClient: BrainClient
    private let desktopActions: DesktopActions
    private let workspaceStore: WorkspaceStore
    private let windowCoordinator: WindowCoordinator?
    private let focusArbitrator: FocusArbitrator?
    private var windowLease: WindowLease?
    /// Last non-Qimingxing app that became frontmost. Services are delivered
    /// after macOS activates this app, so the handler cannot read it live.
    private var lastExternalApp: NSRunningApplication?
    private let inputState = QuickEntryInputState()
    private var cancellables = Set<AnyCancellable>()
    private var preWingOriginX: CGFloat?
    /// Stable chat height reported by the view. The wing is a display-layer
    /// modifier and must never overwrite this value.
    private var lastChatHeight: CGFloat?
    private var targetChatHeight: CGFloat = QuickEntryLayout.idleHeight
    private var currentAnimatedHeight: CGFloat = QuickEntryLayout.idleHeight
    private var heightVelocity: CGFloat = 0
    private let heightDisplayLink = DisplayLinkDriver()
    private var heightEngine = MonotonicPanelHeightEngine(baseHeight: QuickEntryLayout.idleHeight)
    private var lastTurnIDForHeight: String?
    private var focusObservers: [NSObjectProtocol] = []

    var debugPanel: FloatingQuickEntryPanel? { panel }
    var debugInputState: QuickEntryInputState { inputState }

    init(
        brainClient: BrainClient,
        desktopActions: DesktopActions,
        workspaceStore: WorkspaceStore,
        windowCoordinator: WindowCoordinator? = nil,
        focusArbitrator: FocusArbitrator? = nil
    ) {
        self.brainClient = brainClient
        self.desktopActions = desktopActions
        self.workspaceStore = workspaceStore
        self.windowCoordinator = windowCoordinator
        self.focusArbitrator = focusArbitrator
        super.init()
        wireExpansion()
        installFocusRecovery()
        NSWorkspace.shared.notificationCenter.addObserver(
            self,
            selector: #selector(handleAppActivation(_:)),
            name: NSWorkspace.didActivateApplicationNotification,
            object: nil
        )
        inputState.$isWorkspaceWingOpen
            .removeDuplicates()
            .sink { [weak self] open in self?.layoutWing(open: open) }
            .store(in: &cancellables)
    }

    @objc private func handleAppActivation(_ note: Notification) {
        guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
              app.bundleIdentifier != Bundle.main.bundleIdentifier
        else { return }
        lastExternalApp = app
    }

    /// Auxiliary windows (settings, workspace, media viewer) can take key
    /// status and never hand it back. The panel then looks focused but swallows
    /// no keystrokes. Re-key it when the app becomes active or another app
    /// window closes.
    private func installFocusRecovery() {
        let center = NotificationCenter.default
        focusObservers.append(
            center.addObserver(
                forName: NSWindow.willCloseNotification,
                object: nil,
                queue: .main
            ) { [weak self] note in
                let closingObjectID = (note.object as AnyObject?).map(ObjectIdentifier.init)
                Task { @MainActor [weak self] in
                    guard let self,
                          let panel = self.panel,
                          closingObjectID != ObjectIdentifier(panel)
                    else { return }
                    // While suspended (Settings/Workspace/Media owns the key)
                    // recovery must not fight the coordinator.
                    if let coordinator = self.windowCoordinator,
                       coordinator.keyOwner != .quickEntry {
                        return
                    }
                    try? await Task.sleep(nanoseconds: 120_000_000)
                    guard panel.isVisible else { return }
                    guard NSApp.keyWindow == nil || NSApp.keyWindow === panel else { return }
                    panel.makeKeyAndOrderFront(nil)
                    self.inputState.focusRequestToken = UUID()
                    NotificationCenter.default.post(name: .qmxFocusComposer, object: nil)
                }
            }
        )
        focusObservers.append(
            center.addObserver(
                forName: NSApplication.didBecomeActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    guard let self,
                          let panel = self.panel,
                          panel.isVisible,
                          !panel.isKeyWindow
                    else { return }
                    if let coordinator = self.windowCoordinator,
                       coordinator.keyOwner != .quickEntry {
                        return
                    }
                    panel.makeKey()
                    self.inputState.focusRequestToken = UUID()
                    NotificationCenter.default.post(name: .qmxFocusComposer, object: nil)
                }
            }
        )
    }

    private var panelWidth: CGFloat {
        QuickEntryLayout.chatWidth + (inputState.isWorkspaceWingOpen ? QuickEntryLayout.wingWidth : 0)
    }

    func showWorkspaceWing() {
        if !isVisible { show() }
        inputState.auxiliaryTab = .workspace
        inputState.isWorkspaceWingOpen = true
    }

    func showMediaViewer() {
        if !isVisible { show() }
        inputState.auxiliaryTab = .media
        inputState.isWorkspaceWingOpen = true
    }

    /// A large table viewer needs the whole screen. Hide the floating chat
    /// instead of letting it sit on top of the table.
    func hideWorkspaceWing() {
        inputState.isWorkspaceWingOpen = false
        NotificationCenter.default.post(name: .qmxStopMediaPlayback, object: nil)
    }

    func detachWorkspace() {
        inputState.isWorkspaceWingOpen = false
        NotificationCenter.default.post(name: .qmxDetachWorkspace, object: nil)
    }

    func detachMediaViewer() {
        inputState.isWorkspaceWingOpen = false
        NotificationCenter.default.post(name: .qmxStopMediaPlayback, object: nil)
        MediaViewerWindowController.shared.show()
    }


    private func layoutWing(open: Bool) {
        guard let panel, panel.isVisible else { return }
        stopHeightDriver()
        let screen = panel.screen ?? NSScreen.main
        let visible = screen?.visibleFrame ?? panel.frame
        let width = QuickEntryLayout.chatWidth + (open ? QuickEntryLayout.wingWidth : 0)
        var frame = panel.frame
        let topEdge = frame.maxY
        let chatHeight = lastChatHeight ?? frame.height
        let height = open ? max(chatHeight, QuickEntryLayout.wingMinHeight) : chatHeight
        currentAnimatedHeight = height

        if open, preWingOriginX == nil {
            preWingOriginX = frame.origin.x
            if frame.origin.x + width > visible.maxX - 8 {
                frame.origin.x = max(visible.minX + 8, visible.maxX - width - 8)
            }
        } else if !open, let restoreX = preWingOriginX {
            frame.origin.x = restoreX
            preWingOriginX = nil
        }

        frame.size.width = width
        frame.size.height = height
        frame.origin.y = topEdge - height
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            panel.setFrame(frame, display: true)
            panel.invalidateShadow()
        } else {
            NSAnimationContext.runAnimationGroup({ context in
                context.duration = 0.24
                context.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().setFrame(frame, display: true)
            }, completionHandler: { [weak self] in
                Task { @MainActor [weak self] in
                    self?.panel?.invalidateShadow()
                }
            })
        }
    }

    var isVisible: Bool {
        panel?.isVisible ?? false
    }

    var visiblePanelFrame: NSRect? {
        guard let panel, panel.isVisible else { return nil }
        return panel.frame
    }

    private func wireExpansion() {
        brainClient.$messages
            .sink { [weak self] messages in
                guard let self else { return }
                let turnId = messages.last?.turnId
                if let turnId, let prev = self.lastTurnIDForHeight, turnId != prev {
                    self.heightEngine.reset()
                }
                self.lastTurnIDForHeight = turnId
                if !messages.isEmpty, self.inputState.forceExpanded {
                    self.inputState.forceExpanded = false
                }
            }
            .store(in: &cancellables)

        Publishers.CombineLatest4(
            inputState.$forceExpanded,
            brainClient.$isGenerating,
            brainClient.$messages,
            workspaceStore.$activeBrainThreadID
        )
        .combineLatest(workspaceStore.$items)
        .map { [weak self] combined, _ in
            let (forceExpanded, isGenerating, messages, activeThreadID) = combined
            if forceExpanded || isGenerating { return true }
            if let self {
                return self.hasProjectableTurn(messages: messages, activeThreadID: activeThreadID)
            }
            return !messages.isEmpty
        }
        .removeDuplicates()
        .sink { [weak self] expanded in
            guard let self else { return }
            self.inputState.isExpanded = expanded
            if !expanded {
                self.resize(toContentHeight: QuickEntryLayout.idleHeight, forceReset: true)
            }
        }
        .store(in: &cancellables)
    }

    private func hasProjectableTurn(messages: [ChatEntry], activeThreadID: String?) -> Bool {
        if let activeID = ConversationThreadID.normalize(activeThreadID) {
            if !workspaceStore.turns(for: activeID).isEmpty {
                return true
            }
            let matchingMessages = messages.filter {
                $0.threadId == activeID
                    || ($0.threadId == nil && brainClient.currentThreadId == activeID)
            }
            return !matchingMessages.isEmpty
        }
        return !messages.isEmpty
    }

    private var idleContentHeight: CGFloat {
        let errorH: CGFloat = brainClient.errorBannerText.isEmpty ? 0 : 40
        let showsInsert = inputState.activeTurnMode == .insert && inputState.sourceContext != nil
        let hasFiles = !inputState.stagedAttachments.isEmpty || !inputState.uploadingNames.isEmpty
        // 1A unified single-line 36pt silent context strip (merges selection/doc + files)
        let contextStripH: CGFloat = (inputState.capturedSelection != nil || showsInsert || inputState.linkedLiveDoc != nil || hasFiles) ? 36 : 0
        return QuickEntryLayout.idleHeight
            + contextStripH
            + errorH
            + QuickEntryLayout.inputExtraHeight(for: inputState.text)
    }

    private func refreshExpansion() {
        let expanded = inputState.forceExpanded
            || brainClient.isGenerating
            || hasProjectableTurn(
                messages: brainClient.messages,
                activeThreadID: workspaceStore.activeBrainThreadID
            )

        inputState.isExpanded = expanded
        if !expanded {
            heightEngine.reset()
            let target = idleContentHeight
            lastChatHeight = target
            targetChatHeight = target
        }
    }

    /// The last turn already has visible text -> answering layout; otherwise
    /// we are still waiting on the first token.
    private var lastTurnHasAnswer: Bool {
        guard let turnID = brainClient.messages.last?.turnId else { return false }
        return brainClient.messages.contains {
            $0.turnId == turnID && !$0.isUser && !$0.text.isEmpty
        }
    }

    private var desiredPanelHeight: CGFloat {
        guard inputState.isExpanded else { return idleContentHeight }
        if lastTurnHasAnswer {
            return QuickEntryLayout.answeringHeight
        }
        return QuickEntryLayout.compactThinkingHeight(
            promptHeight: 25,
            attachmentBarHeight: QuickEntryLayout.attachmentBarHeight(
                stagedCount: inputState.stagedAttachments.count,
                uploadingCount: inputState.uploadingNames.count
            ),
            inputExtraHeight: QuickEntryLayout.inputExtraHeight(for: inputState.text)
        )
    }

    func toggle() {
        if isVisible {
            hideAndRestoreFocus()
        } else {
            show()
        }
    }

    func showWorkerTest(prefillText: String, targetWorkerSlug: String) {
        inputState.capturedSelection = nil
        inputState.sourceContext = nil
        inputState.activeTurnMode = nil
        inputState.activeSourceText = nil
        inputState.activeSourceAt = nil
        inputState.linkedLiveDoc = nil
        inputState.contextRefs = []
        inputState.stagedAttachments = []
        inputState.suppressNextSourceCaptureOnce = true
        show(prefillText: prefillText)
        inputState.suppressNextSourceCaptureOnce = false
        inputState.targetWorkerSlug = targetWorkerSlug
        inputState.insertedWorkerMention = prefillText.split(whereSeparator: \.isWhitespace).first.map(String.init)
        inputState.insertedWorkerMentionLength = inputState.insertedWorkerMention?.count
        inputState.suppressWorkerMentionFallback = false
        inputState.isWorkerTest = true
    }

    func show(prefillText: String? = nil, linkedLiveDoc: LinkedLiveDocContext? = nil) {
        inputState.isWorkerTest = false
        inputState.targetWorkerSlug = nil
        inputState.insertedWorkerMention = nil
        inputState.insertedWorkerMentionLength = nil
        inputState.suppressWorkerMentionFallback = false
        let wasVisible = isVisible
        if let linkedLiveDoc {
            inputState.linkedLiveDoc = linkedLiveDoc
            inputState.capturedSelection = nil
        }
        if let prefillText, !prefillText.isEmpty {
            inputState.text = prefillText
        }
        if let front = NSWorkspace.shared.frontmostApplication,
           front.bundleIdentifier != Bundle.main.bundleIdentifier {
            previousApp = front
        }
        if !wasVisible
            && !inputState.suppressNextSourceCaptureOnce
            && inputState.linkedLiveDoc == nil
            && inputState.capturedSelection == nil
            && inputState.activeTurnMode == nil
            && !brainClient.isGenerating {
            if let context = GhostWriteEngine.captureTurnSource(from: previousApp) {
                inputState.sourceContext = context
                inputState.capturedSelection = CapturedSelectionContext.make(
                    text: context.selectedText,
                    appName: context.appName,
                    bundleId: context.bundleId
                )
            } else {
                inputState.capturedSelection = nil
            }
        }
        ensurePanel()
        guard let panel else { return }
        presentAsWindow()
        refreshExpansion()
        resizePanel(animated: false)
        positionPanel()
        panel.makeKeyAndOrderFront(nil)
        panel.makeKey()
        inputState.focusRequestToken = UUID()
        inputState.layoutToken = UUID()

        DispatchQueue.main.async { [weak panel] in
            panel?.makeKey()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self, weak panel] in
            guard let self, let panel, panel.isVisible else { return }
            // The coordinator already activated the app on present. Only the
            // no-coordinator path (previews) still needs the manual fallback:
            // a panel can be key while the app is inactive and swallow keys.
            if self.windowCoordinator == nil {
                guard !NSApp.isActive || !panel.isKeyWindow else { return }
                NSApp.activate(ignoringOtherApps: true)
            }
            panel.makeKey()
        }
    }

    private func presentAsWindow() {
        guard let windowCoordinator else { return }
        windowLease = windowCoordinator.present(
            WindowRequest(role: .quickEntry, activation: .required)
        )
    }

    /// Coordinator says this role owns the key: make it real.
    func focusIfVisible() {
        guard let panel, panel.isVisible, !panel.isKeyWindow else { return }
        panel.makeKey()
    }

    /// Hide the panel without destroying it or its draft (coordinator suspend).
    func orderOutForSuspend() {
        stopHeightDriver()
        // The wing is part of the panel; hiding the panel hides the wing too.
        inputState.isWorkspaceWingOpen = false
        panel?.orderOut(nil)
    }

    /// Bring a suspended panel back without re-running `show()`'s side effects.
    func restoreFromSuspend() {
        guard let panel else { return }
        if windowCoordinator?.keyOwner == .quickEntry {
            panel.makeKeyAndOrderFront(nil)
            panel.makeKey()
            inputState.focusRequestToken = UUID()
            NotificationCenter.default.post(name: .qmxFocusComposer, object: nil)
        } else {
            // Another content window kept the key; show the panel without
            // stealing focus from it.
            panel.orderFront(nil)
        }
    }

    func openWithStagedItems(attachments: [StagedAttachment], textSnippets: [String]) {
        for attachment in attachments where !inputState.stagedAttachments.contains(where: { $0.artifactId == attachment.artifactId }) {
            inputState.stagedAttachments.append(attachment)
        }
        let joined = textSnippets
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
            .joined(separator: "\n")
        if !joined.isEmpty {
            if inputState.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                inputState.text = joined
            } else {
                inputState.text += "\n" + joined
            }
        }
        show()
    }

    func submitPromptText(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if brainClient.phase != .connected {
            brainClient.errorBannerText = "Brain 尚未连接，请稍候或检查后端日志。"
            show()
            return
        }
        if brainClient.profiles.isEmpty {
            brainClient.errorBannerText = "还没有配置可用模型，请先打开设置完成配置。"
            show()
            return
        }
        inputState.forceExpanded = true
        inputState.text = ""
        show()
        let activeThreadID = workspaceStore.ensureActiveBrainThreadID()
        workspaceStore.clearDraft(for: activeThreadID)
        if let turnId = brainClient.sendText(trimmed, attachments: [], threadId: activeThreadID) {
            workspaceStore.registerTurn(turnId, inThread: activeThreadID, displayPrompt: trimmed)
        }
    }

    /// Entry point for the three NSServices actions. Captures the source app
    /// and immediately starts the rewrite/explain/summarize turn.
    func beginServiceTurn(text: String, mode: TurnMode, sourceApp: NSRunningApplication?) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let resolvedSource: NSRunningApplication? = {
            if let sourceApp, sourceApp.bundleIdentifier != Bundle.main.bundleIdentifier {
                return sourceApp
            }
            return lastExternalApp ?? previousApp
        }()
        let context = GhostWriteEngine.captureTurnSource(from: resolvedSource)
            ?? TurnSourceContext(
                appName: resolvedSource?.localizedName ?? "当前应用",
                bundleId: resolvedSource?.bundleIdentifier ?? "",
                pid: resolvedSource?.processIdentifier ?? 0,
                selectedText: trimmed,
                isEditable: false
            )
        previousApp = resolvedSource ?? previousApp
        inputState.sourceContext = context
        inputState.capturedSelection = CapturedSelectionContext.make(
            text: context.selectedText,
            appName: context.appName,
            bundleId: context.bundleId
        )
        inputState.activeTurnMode = mode
        inputState.activeSourceText = context.selectedText
        inputState.activeSourceAt = Date()
        inputState.forceExpanded = true
        inputState.text = ""
        show()
        guard let selection = inputState.capturedSelection else { return }

        let instruction: String
        switch mode {
        case .rewrite: instruction = "请改写这段文字"
        case .explain: instruction = "请解释这段文字"
        case .summarize: instruction = "请总结这段文字"
        case .insert: instruction = "请在这里插入文本"
        case .default: instruction = trimmed
        }
        let prompt = GhostWriteEngine.formatPromptWithSelection(
            userPrompt: instruction,
            selection: selection
        )
        let activeThreadID = workspaceStore.ensureActiveBrainThreadID()
        if let turnId = brainClient.sendText(
            prompt,
            turnMode: mode,
            sourceText: context.selectedText,
            threadId: activeThreadID
        ) {
            workspaceStore.registerTurn(turnId, inThread: activeThreadID, displayPrompt: prompt)
        }
        if mode == .rewrite {
            inputState.ghostWriteTurnId = brainClient.currentTurnId
        }
    }

    /// Menu-bar entry for "insert at cursor": capture an editable insertion
    /// point, arm insert mode, and let the user type the instruction. Unlike
    /// Services we never auto-send, because there is no selected text to act on.
    func beginInsertEntry() {
        let candidate: NSRunningApplication? = {
            if let prev = previousApp, !prev.isTerminated { return prev }
            if let last = lastExternalApp, !last.isTerminated { return last }
            return NSWorkspace.shared.frontmostApplication
        }()
        guard let source = candidate,
              source.bundleIdentifier != Bundle.main.bundleIdentifier,
              let context = GhostWriteEngine.captureInsertionSource(from: source)
        else {
            if !AXIsProcessTrusted() {
                TaskToastController.shared.show(
                    title: "需要辅助功能权限",
                    message: "授权后即可从任意输入框一键唤起并回插",
                    style: .error,
                    actionTitle: "去拖放授权",
                    route: .quickEntry,
                    mirrorToSystem: false,
                    dismissAfter: 5,
                    onOpen: {
                        PermissionGuideController.shared.show(for: .accessibility, openSettings: true)
                    }
                )
            } else {
                TaskToastController.shared.show(
                    title: "未检测到文本光标",
                    message: "请先在目标应用的输入框中点击定位光标后再试",
                    style: .warning,
                    actionTitle: nil,
                    route: .quickEntry,
                    mirrorToSystem: false,
                    dismissAfter: 4
                )
            }
            return
        }
        previousApp = source
        inputState.sourceContext = context
        inputState.capturedSelection = nil
        inputState.activeTurnMode = .insert
        inputState.activeSourceText = context.selectedText
        inputState.activeSourceAt = Date()
        inputState.forceExpanded = true
        inputState.text = ""
        show()
    }

    func performGhostWriteReplace(answer: String) {
        let targetApp = previousApp
        if let source = inputState.sourceContext {
            let front = NSWorkspace.shared.frontmostApplication
            let allowed = GhostWriteFocusPolicy.canWrite(
                frontmostBundleId: front?.bundleIdentifier,
                frontmostPid: front?.processIdentifier,
                selfBundleId: Bundle.main.bundleIdentifier,
                sourcePid: source.pid,
                isEditable: source.isEditable
            )
            guard allowed else {
                let pasteboard = NSPasteboard.general
                pasteboard.clearContents()
                pasteboard.setString(answer, forType: .string)
                TaskToastController.shared.show(
                    title: "已复制结果",
                    message: source.isEditable
                        ? "你已经切换到其他应用，未自动写回"
                        : "目标区域不可编辑，结果已复制",
                    style: .info,
                    actionTitle: "查看结果",
                    route: .quickEntry,
                    mirrorToSystem: false
                ) {
                    self.show()
                }
                return
            }
        }
        let originalText = inputState.activeSourceText ?? inputState.capturedSelection?.text ?? ""
        inputState.ghostWriteTurnId = nil
        hideAndRestoreFocus()
        GhostWriteEngine.replaceSelection(
            with: answer,
            originalText: originalText,
            targetApp: targetApp
        ) { [weak self] snapshot in
            guard let self, let snapshot else { return }
            self.inputState.activeTurnMode = nil
            self.inputState.activeSourceText = nil
            self.inputState.activeSourceAt = nil
            self.inputState.sourceContext = nil
            TaskToastController.shared.show(
                title: "已原位替换",
                message: "10 秒内可撤销",
                style: .success,
                actionTitle: "撤销替换",
                route: .quickEntry,
                mirrorToSystem: false,
                dismissAfter: 10
            ) {
                let undone = GhostWriteEngine.undoReplacement(snapshot)
                TaskToastController.shared.show(
                    title: undone ? "已撤销替换" : "原文已复制",
                    message: undone
                        ? "已恢复目标应用原文"
                        : "当前应用不支持自动撤销，原文已复制到剪贴板",
                    style: undone ? .success : .info,
                    actionTitle: undone ? nil : "查看结果",
                    route: .quickEntry,
                    mirrorToSystem: false,
                    dismissAfter: 3
                ) {
                    self.show()
                }
            }
        }
    }

    func performGhostWriteInsert(answer: String) {
        let targetApp = previousApp
        if let source = inputState.sourceContext {
            let front = NSWorkspace.shared.frontmostApplication
            let allowed = GhostWriteFocusPolicy.canWrite(
                frontmostBundleId: front?.bundleIdentifier,
                frontmostPid: front?.processIdentifier,
                selfBundleId: Bundle.main.bundleIdentifier,
                sourcePid: source.pid,
                isEditable: source.isEditable
            )
            guard allowed else {
                let pasteboard = NSPasteboard.general
                pasteboard.clearContents()
                pasteboard.setString(answer, forType: .string)
                TaskToastController.shared.show(
                    title: "已复制结果",
                    message: source.isEditable
                        ? "你已经切换到其他应用，未自动插入"
                        : "目标区域不可编辑，结果已复制",
                    style: .info,
                    actionTitle: "查看结果",
                    route: .quickEntry,
                    mirrorToSystem: false
                ) {
                    self.show()
                }
                return
            }
        }
        inputState.ghostWriteTurnId = nil
        hideAndRestoreFocus()
        GhostWriteEngine.insertAtCursor(
            with: answer,
            targetApp: targetApp
        ) { [weak self] snapshot in
            guard let self, let snapshot else { return }
            self.inputState.activeTurnMode = nil
            self.inputState.activeSourceText = nil
            self.inputState.activeSourceAt = nil
            self.inputState.sourceContext = nil
            TaskToastController.shared.show(
                title: "已插入",
                message: "10 秒内可撤销",
                style: .success,
                actionTitle: "撤销插入",
                route: .quickEntry,
                mirrorToSystem: false,
                dismissAfter: 10
            ) {
                let undone = GhostWriteEngine.undoInsertion(snapshot)
                TaskToastController.shared.show(
                    title: undone ? "已撤销插入" : "插入内容已保留",
                    message: undone
                        ? "已删除本次插入的文本"
                        : "超过撤销窗口或目标应用不支持自动撤销",
                    style: undone ? .success : .info,
                    actionTitle: nil,
                    route: .quickEntry,
                    mirrorToSystem: false,
                    dismissAfter: 3
                )
            }
        }
    }

    func hideAndRestoreFocus() {
        stopHeightDriver()
        inputState.isWorkspaceWingOpen = false
        if let lease = windowLease, let windowCoordinator {
            windowCoordinator.dismiss(lease)
        }
        windowLease = nil
        panel?.orderOut(nil)
        // A resumed content window (e.g. Settings) keeps focus in-app; only
        // hand focus back to the external app when nothing else owns the key.
        if windowCoordinator?.keyOwner == nil {
            focusArbitrator?.restoreIfAppropriate()
        }
        if focusArbitrator == nil, let prev = previousApp, !prev.isTerminated {
            prev.activate(options: [])
        }
        previousApp = nil
    }

    private func ensurePanel() {
        if panel != nil { return }
        let p = FloatingQuickEntryPanel(
            contentRect: NSRect(
                x: 0,
                y: 0,
                width: QuickEntryLayout.chatWidth,
                height: QuickEntryLayout.idleHeight
            ),
            styleMask: [.nonactivatingPanel, .borderless],
            backing: .buffered,
            defer: false
        )
        p.title = "启明星"
        p.isFloatingPanel = true
        p.level = .floating
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        p.isMovableByWindowBackground = true
        p.hidesOnDeactivate = false
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = true
        p.delegate = self
        p.onEscapePressed = { [weak self] in self?.hideAndRestoreFocus() }

        let rootView = QuickEntryRootView(
            brainClient: brainClient,
            desktopActions: desktopActions,
            workspaceStore: workspaceStore,
            inputState: inputState,
            onClose: { [weak self] in self?.hideAndRestoreFocus() },
            onCloseWing: { [weak self] in self?.hideWorkspaceWing() },
            onSplitWing: { [weak self] in self?.detachWorkspace() },
            onSplitMedia: { [weak self] in self?.detachMediaViewer() },
            onGhostWriteReplace: { [weak self] answer in
                self?.performGhostWriteReplace(answer: answer)
            },
            onGhostWriteInsert: { [weak self] answer in
                self?.performGhostWriteInsert(answer: answer)
            },
            onDesiredHeightChange: { [weak self] height, allowShrink in
                self?.resize(toContentHeight: height, allowShrink: allowShrink)
            }
        )
        let hosting = NSHostingController(rootView: rootView)
        // The window frame is owned by QuickEntryController. Without this,
        // NSHostingController feeds the SwiftUI intrinsic height back into the
        // window while text streams, producing a continuous zoom.
        hosting.sizingOptions = []
        if #available(macOS 13.3, *) {
            hosting.safeAreaRegions = []
        }
        hosting.view.wantsLayer = true
        hosting.view.layer?.backgroundColor = NSColor.clear.cgColor
        hosting.view.frame = NSRect(
            x: 0,
            y: 0,
            width: QuickEntryLayout.chatWidth,
            height: QuickEntryLayout.idleHeight
        )
        p.contentViewController = hosting
        p.setContentSize(NSSize(
            width: QuickEntryLayout.chatWidth,
            height: QuickEntryLayout.idleHeight
        ))
        self.panel = p
    }

    func shiftHorizontally(by dx: CGFloat) {
        guard let panel, abs(dx) > 0.5 else { return }
        var frame = panel.frame
        frame.origin.x += dx
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            panel.setFrame(frame, display: true)
        } else {
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.24
                context.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().setFrame(frame, display: true)
            }
        }
    }

    private func stopHeightDriver() {
        heightDisplayLink.stop()
        heightVelocity = 0
    }

    private func resolvedPanelHeight(forChatHeight chatHeight: CGFloat) -> CGFloat {
        inputState.isWorkspaceWingOpen
            ? max(chatHeight, QuickEntryLayout.wingMinHeight)
            : chatHeight
    }

    private func maxAllowedPanelHeight(for panel: FloatingQuickEntryPanel) -> CGFloat {
        let visible = (panel.screen ?? NSScreen.main)?.visibleFrame
        guard let visible else { return 880 }
        return max(QuickEntryLayout.idleHeight, visible.height - 24)
    }

    private func applyPanelHeight(_ height: CGFloat, to panel: FloatingQuickEntryPanel, display: Bool = true) {
        let scale = max(1.0, panel.backingScaleFactor)
        let snapped = (height * scale).rounded() / scale
        var frame = panel.frame
        var topEdge = frame.maxY
        if let screen = panel.screen ?? NSScreen.main {
            let visible = screen.visibleFrame
            let minTop = visible.minY + 8 + snapped
            let maxTop = visible.maxY - 16
            topEdge = min(max(topEdge, minTop), maxTop)
        }
        let nextSize = NSSize(width: panelWidth, height: snapped)
        let nextOriginY = topEdge - snapped
        guard abs(frame.width - nextSize.width) >= 0.25 ||
              abs(frame.height - nextSize.height) >= 0.25 ||
              abs(frame.origin.y - nextOriginY) >= 0.25 else {
            return
        }
        frame.size = nextSize
        frame.origin.y = nextOriginY
        panel.setFrame(frame, display: display)
    }

    private func startHeightDriverIfNeeded() {
        guard !heightDisplayLink.isRunning, let panel else { return }
        currentAnimatedHeight = panel.frame.height
        heightDisplayLink.start { [weak self] rawDt in
            guard let self, let panel = self.panel, panel.isVisible else {
                self?.stopHeightDriver()
                return
            }

            let omega: CGFloat = 20.0
            let dt = CGFloat(rawDt)
            let target = self.resolvedPanelHeight(forChatHeight: self.targetChatHeight)
            let delta = self.currentAnimatedHeight - target
            let decay = exp(-omega * dt)
            let nextHeight = target + (delta + (self.heightVelocity + omega * delta) * dt) * decay
            let nextVelocity = (self.heightVelocity - omega * (self.heightVelocity + omega * delta) * dt) * decay

            if abs(nextHeight - target) < 0.5 && abs(nextVelocity) < 4.0 {
                self.currentAnimatedHeight = target
                self.heightVelocity = 0
                self.applyPanelHeight(target, to: panel)
                panel.invalidateShadow()
                self.stopHeightDriver()
                return
            }

            self.currentAnimatedHeight = nextHeight
            self.heightVelocity = nextVelocity
            self.applyPanelHeight(nextHeight, to: panel, display: false)
        }
    }

    func resize(toContentHeight height: CGFloat, forceReset: Bool = false, allowShrink: Bool = false) {
        if forceReset {
            heightEngine.reset()
        }
        let maxAllowed = panel.map { maxAllowedPanelHeight(for: $0) } ?? 880
        let evaluation = heightEngine.evaluate(
            measured: height,
            maxAllowed: maxAllowed,
            currentHeight: panel?.frame.height ?? currentAnimatedHeight,
            isExpanded: inputState.isExpanded,
            allowShrink: allowShrink
        )

        let chatHeight = evaluation.target
        lastChatHeight = chatHeight
        targetChatHeight = chatHeight
        guard let panel, panel.isVisible else { return }
        let target = resolvedPanelHeight(forChatHeight: chatHeight)

        if QMXTheme.isHeadlessDump || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            stopHeightDriver()
            currentAnimatedHeight = target
            applyPanelHeight(target, to: panel)
            panel.invalidateShadow()
            return
        }

        if !heightDisplayLink.isRunning &&
           !evaluation.shouldUpdate &&
           abs(panel.frame.height - target) <= 4.0 &&
           abs(panel.frame.width - panelWidth) <= 0.5 {
            return
        }

        if !heightDisplayLink.isRunning &&
           abs(panel.frame.height - target) <= 0.5 &&
           abs(panel.frame.width - panelWidth) <= 0.5 {
            currentAnimatedHeight = target
            return
        }

        startHeightDriverIfNeeded()
    }

    private func resizePanel(animated: Bool) {
        guard let panel else { return }
        stopHeightDriver()
        let chatHeight = lastChatHeight ?? desiredPanelHeight
        targetChatHeight = chatHeight
        let height = resolvedPanelHeight(forChatHeight: chatHeight)
        currentAnimatedHeight = height
        guard abs(panel.frame.height - height) > 0.5 || abs(panel.frame.width - panelWidth) > 0.5 else { return }
        var frame = panel.frame
        let topEdge = frame.maxY
        frame.size = NSSize(width: panelWidth, height: height)
        frame.origin.y = topEdge - height

        if animated && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            NSAnimationContext.runAnimationGroup({ context in
                context.duration = 0.24
                context.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().setFrame(frame, display: true)
            }, completionHandler: { [weak self] in
                Task { @MainActor [weak self] in
                    self?.panel?.invalidateShadow()
                }
            })
        } else {
            panel.setFrame(frame, display: true)
            panel.invalidateShadow()
        }
    }

    private func positionPanel() {
        guard let panel, let screen = NSScreen.main ?? NSScreen.screens.first else { return }
        let visible = screen.visibleFrame
        let height = panel.frame.height
        let x = visible.midX - panelWidth / 2
        let y = visible.maxY - height - 120
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        hideAndRestoreFocus()
        return false
    }
}
