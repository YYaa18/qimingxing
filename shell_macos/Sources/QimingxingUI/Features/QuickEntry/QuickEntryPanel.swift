import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

enum QuickEntryLayout {
    static let chatWidth: CGFloat = 760
    static let wingWidth: CGFloat = 380
    static let answerWidth: CGFloat = 696
    static let inputHeight: CGFloat = 68
    static let footerHeight: CGFloat = 48
    static let idleHeight: CGFloat = 120       // 68 input + 4 breathing + 48 footer
    static let statusBarHeight: CGFloat = 28
    static let thinkingHeight: CGFloat = 248   // Legacy reference only; live panel uses compactThinkingHeight
    static let answeringHeight: CGFloat = 520
    static let wingMinHeight: CGFloat = 430
    static let panelChrome: CGFloat = inputHeight + 2 + footerHeight // 118

    static func compactThinkingHeight(
        promptHeight: CGFloat,
        attachmentBarHeight: CGFloat,
        inputExtraHeight: CGFloat
    ) -> CGFloat {
        let stagePadding: CGFloat = 40
        let promptSpacing: CGFloat = promptHeight > 0 ? 10 : 0
        return panelChrome + inputExtraHeight + attachmentBarHeight + stagePadding + promptHeight + promptSpacing + statusBarHeight
    }

    static func attachmentBarHeight(stagedCount: Int, uploadingCount: Int) -> CGFloat {
        (stagedCount == 0 && uploadingCount == 0) ? 0 : 38
    }

    static func inputExtraHeight(for text: String) -> CGFloat {
        guard !text.isEmpty else { return 0 }
        let charsPerLine = 28
        var lines = 0
        for line in text.components(separatedBy: "\n") {
            lines += max(1, Int(ceil(Double(line.count) / Double(charsPerLine))))
        }
        return CGFloat(min(max(lines - 1, 0), 8)) * 24
    }
}

@MainActor
final class FloatingQuickEntryPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
    var onEscapePressed: (() -> Void)?

    override func cancelOperation(_ sender: Any?) {
        onEscapePressed?()
    }
}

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

        Publishers.CombineLatest3(
            inputState.$forceExpanded,
            brainClient.$isGenerating,
            brainClient.$messages.map { !$0.isEmpty }
        )
        .map { forceExpanded, isGenerating, hasMessages in
            forceExpanded || isGenerating || hasMessages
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

    private var idleContentHeight: CGFloat {
        let errorH: CGFloat = brainClient.errorBannerText.isEmpty ? 0 : 40
        let showsInsert = inputState.activeTurnMode == .insert && inputState.sourceContext != nil
        let ghostH: CGFloat = (inputState.capturedSelection == nil && !showsInsert) ? 0 : 34
        return QuickEntryLayout.idleHeight
            + ghostH
            + QuickEntryLayout.attachmentBarHeight(
                stagedCount: inputState.stagedAttachments.count,
                uploadingCount: inputState.uploadingNames.count
            )
            + errorH
            + QuickEntryLayout.inputExtraHeight(for: inputState.text)
    }

    private func refreshExpansion() {
        let expanded = inputState.forceExpanded
            || brainClient.isGenerating
            || !brainClient.messages.isEmpty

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

    func show() {
        let wasVisible = isVisible
        if let front = NSWorkspace.shared.frontmostApplication,
           front.bundleIdentifier != Bundle.main.bundleIdentifier {
            previousApp = front
        }
        if !wasVisible && inputState.capturedSelection == nil && inputState.activeTurnMode == nil && !brainClient.isGenerating {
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
        brainClient.sendText(trimmed, attachments: [], includeScreen: false)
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
        brainClient.sendText(prompt, turnMode: mode, sourceText: context.selectedText)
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
            TaskToastController.shared.show(
                title: "无法插入",
                message: "请先把光标放在可编辑文本中（需要辅助功能权限）",
                style: .info,
                actionTitle: nil,
                route: .quickEntry,
                mirrorToSystem: false,
                dismissAfter: 4
            )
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
            onDesiredHeightChange: { [weak self] height in
                self?.resize(toContentHeight: height)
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

    func resize(toContentHeight height: CGFloat, forceReset: Bool = false) {
        if forceReset {
            heightEngine.reset()
        }
        let maxAllowed = panel.map { maxAllowedPanelHeight(for: $0) } ?? 880
        let evaluation = heightEngine.evaluate(
            measured: height,
            maxAllowed: maxAllowed,
            currentHeight: panel?.frame.height ?? currentAnimatedHeight,
            isExpanded: inputState.isExpanded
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

enum AuxiliaryWingTab: String, CaseIterable, Identifiable {
    case workspace
    case media

    var id: String { rawValue }
    var label: String { self == .workspace ? "工作区" : "媒体" }
}

@MainActor
final class QuickEntryInputState: ObservableObject {
    @Published var text: String = ""
    @Published var includeScreen: Bool = false
    @Published var stagedAttachments: [StagedAttachment] = []
    @Published var uploadingNames: [String] = []
    @Published var capturedSelection: CapturedSelectionContext? = nil
    @Published var sourceContext: TurnSourceContext? = nil
    @Published var ghostWriteTurnId: String? = nil
    @Published var activeTurnMode: TurnMode? = nil
    @Published var activeSourceText: String? = nil
    @Published var activeSourceAt: Date? = nil
    @Published var focusRequestToken: UUID = UUID()
    @Published var isExpanded: Bool = false
    @Published var forceExpanded: Bool = false
    @Published var isWorkspaceWingOpen: Bool = false
    @Published var auxiliaryTab: AuxiliaryWingTab = .workspace
    @Published var layoutToken: UUID = UUID()
}

struct QuickEntryRootView: View {
    @ObservedObject var brainClient: BrainClient
    let desktopActions: DesktopActions
    @ObservedObject var workspaceStore: WorkspaceStore
    @ObservedObject var inputState: QuickEntryInputState
    let onClose: () -> Void
    var onCloseWing: () -> Void = {}
    var onSplitWing: () -> Void = {}
    var onSplitMedia: () -> Void = {}
    var onGhostWriteReplace: (String) -> Void = { _ in }
    var onGhostWriteInsert: (String) -> Void = { _ in }
    var onDesiredHeightChange: (CGFloat) -> Void = { _ in }

    @AppStorage("qmx.answerFontSize") private var answerFontSize: Double = 16
    @AppStorage("qmx.answerMaxLines") private var answerMaxLines: Int = 30
    @State private var appeared = QMXTheme.isHeadlessDump
    @State private var answerContentHeight: CGFloat = 0
    @State private var cardsContentHeight: CGFloat = 0
    @State private var auxiliaryCollapsed = false
    @State private var turnPeakHeight: CGFloat = 0
    @State private var answerRevealFinished = QMXTheme.isHeadlessDump
    @State private var caughtUpAnswerCount = -1
    @State private var copiedAnswer = false
    @State private var answerRating: String?
    @State private var isDropTargeted = false
    @State private var cachedLatestTurn: LiveTurn?
    @State private var turnStartedAt: Date?
    @State private var lastToolLabel: String = ""
    @State private var foldedStatusSummary: String?
    @StateObject private var scrollController = SmartAutoScrollController()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ZStack {
            VisualEffectBlur(
                material: .popover,
                blendingMode: .behindWindow,
                cornerRadius: QMXTheme.commandRadius
            )

            HStack(spacing: 0) {
                chatColumn

                if inputState.isWorkspaceWingOpen {
                    Divider().opacity(0.5)
                    AuxiliaryWingView(
                        store: workspaceStore,
                        desktopActions: desktopActions,
                        inputState: inputState,
                        onSplitWorkspace: onSplitWing,
                        onSplitMedia: onSplitMedia,
                        onClose: onCloseWing
                    )
                    .frame(width: QuickEntryLayout.wingWidth)
                    .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            }
            .animation(.easeOut(duration: 0.20), value: inputState.isWorkspaceWingOpen)
        }
        .frame(
            width: QuickEntryLayout.chatWidth + (inputState.isWorkspaceWingOpen ? QuickEntryLayout.wingWidth : 0)
        )
        .frame(maxHeight: .infinity)
        .clipShape(RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous))
        .overlay(HairlineBorderOverlay(cornerRadius: QMXTheme.commandRadius))
        .overlay(
            AmbientRimLight(
                isActive: brainClient.isGenerating,
                cornerRadius: QMXTheme.commandRadius
            )
        )
        .overlay {
            if isDropTargeted {
                ZStack {
                    RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                        .strokeBorder(QMXTheme.accent.opacity(0.75), lineWidth: 1.5)
                    VStack(spacing: 6) {
                        Image(systemName: "arrow.down.doc")
                            .font(.system(size: 22, weight: .light))
                        Text("松开以添加 PDF / 表格 / 文档")
                            .font(.system(size: 11, weight: .medium))
                    }
                    .foregroundStyle(QMXTheme.accent)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .background(RoundedRectangle(cornerRadius: 10).fill(QMXTheme.surfaceRaised.opacity(0.94)))
                }
                .allowsHitTesting(false)
            }
        }
        .onDrop(of: [UTType.fileURL], isTargeted: $isDropTargeted) { providers in
            for provider in providers {
                provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                    var url: URL?
                    if let data = item as? Data {
                        url = URL(dataRepresentation: data, relativeTo: nil)
                    } else if let itemURL = item as? URL {
                        url = itemURL
                    }
                    guard let url else { return }
                    Task { @MainActor in
                        if let attachment = await brainClient.uploadArtifact(fileURL: url) {
                            inputState.stagedAttachments.append(attachment)
                        }
                    }
                }
            }
            return true
        }
        .ignoresSafeArea()
        .scaleEffect(appeared ? 1.0 : 0.96)
        .opacity(appeared ? 1.0 : 0.0)
        .onAppear {
            cachedLatestTurn = Self.makeLatestTurn(from: brainClient.messages)
            if reduceMotion {
                appeared = true
            } else {
                withAnimation(.spring(response: 0.32, dampingFraction: 0.84)) {
                    appeared = true
                }
            }
            if reduceMotion || QMXTheme.isHeadlessDump {
                answerRevealFinished = true
            }
            onDesiredHeightChange(chatHeight)
        }
        .onReceive(brainClient.$messages) { messages in
            cachedLatestTurn = Self.makeLatestTurn(from: messages)
            if hasAnswer && foldedStatusSummary == nil, let started = turnStartedAt {
                let elapsed = max(0.1, Date().timeIntervalSince(started))
                let sec = String(format: "%.1fs", elapsed)
                let cleanedTool = lastToolLabel.trimmingCharacters(in: CharacterSet(charactersIn: "….")).trimmingCharacters(in: .whitespaces)
                let summary = cleanedTool.isEmpty ? "已思考 · \(sec)" : "已完成：\(cleanedTool) · \(sec)"
                if reduceMotion || QMXTheme.isHeadlessDump {
                    foldedStatusSummary = summary
                } else {
                    withAnimation(.easeOut(duration: 0.16)) {
                        foldedStatusSummary = summary
                    }
                }
            }
        }
        .onChange(of: brainClient.toolStatusText) { newStatus in
            let trimmed = newStatus.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                lastToolLabel = trimmed
            }
        }
        .onChange(of: chatHeight) { height in
            onDesiredHeightChange(height)
        }
        .onChange(of: brainClient.isGenerating) { generating in
            if generating {
                answerRevealFinished = QMXTheme.isHeadlessDump
                caughtUpAnswerCount = -1
                if turnStartedAt == nil {
                    turnStartedAt = Date()
                }
                if !hasAnswer {
                    turnPeakHeight = 0
                    foldedStatusSummary = nil
                }
                onDesiredHeightChange(chatHeight)
            } else {
                // The answer is done: keep the caret in the composer so the
                // next question can be typed immediately.
                inputState.focusRequestToken = UUID()
            }
            if !inputState.isExpanded {
                onDesiredHeightChange(QuickEntryLayout.idleHeight)
            } else if reduceMotion || QMXTheme.isHeadlessDump {
                answerRevealFinished = true
                onDesiredHeightChange(chatHeight)
            } else {
                completeRevealIfReady()
            }
        }
        .onChange(of: inputState.isExpanded) { expanded in
            if !expanded {
                turnPeakHeight = 0
                turnStartedAt = nil
                lastToolLabel = ""
                foldedStatusSummary = nil
                onDesiredHeightChange(QuickEntryLayout.idleHeight)
            }
        }
        .onChange(of: inputState.layoutToken) { _ in
            onDesiredHeightChange(chatHeight)
        }
        .onChange(of: latestTurn?.id) { _ in
            answerContentHeight = 0
            cardsContentHeight = 0
            auxiliaryCollapsed = false
            turnPeakHeight = 0
            answerRevealFinished = reduceMotion || QMXTheme.isHeadlessDump
            caughtUpAnswerCount = -1
            copiedAnswer = false
            answerRating = nil
            turnStartedAt = brainClient.isGenerating ? Date() : nil
            lastToolLabel = ""
            foldedStatusSummary = nil
            scrollController.resetForNewTurn()
            onDesiredHeightChange(chatHeight)
        }
        .onChange(of: answerFontSize) { _ in
            answerContentHeight = 0
            cardsContentHeight = 0
            turnPeakHeight = 0
        }
        .onChange(of: inputState.text) { _ in
            onDesiredHeightChange(chatHeight)
        }
        .onChange(of: inputState.stagedAttachments.count) { _ in
            onDesiredHeightChange(chatHeight)
        }
        .onChange(of: inputState.uploadingNames.count) { _ in
            onDesiredHeightChange(chatHeight)
        }
        .onChange(of: brainClient.errorBannerText) { _ in
            onDesiredHeightChange(chatHeight)
        }
        .onChange(of: latestTurn?.media.map(\.mediaId)) { _ in
            guard !MediaViewerWindowController.shared.isVisible else { return }
            guard inputState.isWorkspaceWingOpen else { return }
            guard let turn = latestTurn, !turn.media.isEmpty else { return }
            let viewer = MediaViewerModel.shared
            guard viewer.contextLabel == "本轮回答", !viewer.items.isEmpty else { return }
            viewer.offerPending(items: turn.media, title: turn.prompt)
        }
    }

    private var chatColumn: some View {
        VStack(spacing: 0) {
            inputRow

            if ghostCapsuleHeight > 0 {
                ghostSelectionBar
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }

            if attachmentBarHeight > 0 {
                attachmentBar
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }

            if errorBannerHeight > 0 {
                errorBanner
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }

            if inputState.isExpanded {
                Divider().opacity(0.5)
                liveStage
                    .transition(.opacity.combined(with: .offset(y: 4)))
                Divider().opacity(0.5)
            } else {
                Spacer(minLength: 0)
            }

            footer
        }
        .frame(width: QuickEntryLayout.chatWidth)
        .frame(maxHeight: .infinity, alignment: .top)
        .onChange(of: answerContentHeight) { _ in
            let current = naturalAnswerChatHeight
            if current > turnPeakHeight {
                turnPeakHeight = current
            }
        }
    }

    // MARK: Input

    private var inputRow: some View {
        HStack(spacing: 14) {
            MorningStarMark(size: 20, color: QMXTheme.textPrimary)
                .padding(.leading, 2)

            ChineseIMETextView(
                text: $inputState.text,
                focusToken: inputState.focusRequestToken,
                fontSize: 22,
                placeholder: "问启明星，或搜索工作区…",
                onSubmit: { submitMessage() },
                onEscape: { onClose() },
                onPasteImage: { data in
                    Task { await uploadPastedImage(data) }
                }
            )
            .frame(
                maxWidth: .infinity,
                minHeight: QuickEntryLayout.inputHeight + inputExtraHeight,
                maxHeight: QuickEntryLayout.inputHeight + inputExtraHeight
            )

            HStack(spacing: 10) {
                Button(action: onClose) {
                    Text("esc")
                        .font(.system(size: 11, weight: .medium, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .help("关闭 (Esc)")
            }
        }
        .padding(.horizontal, 20)
        .frame(height: QuickEntryLayout.inputHeight + inputExtraHeight)
    }

    private var attachmentBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 7) {
                ForEach(inputState.stagedAttachments) { attachment in
                    HStack(spacing: 6) {
                        Image(systemName: attachmentSymbol(attachment.kind))
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(QMXTheme.accent)
                        Text(attachment.filename)
                            .font(.system(size: 11.5))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                        Button {
                            inputState.stagedAttachments.removeAll { $0.id == attachment.id }
                            onDesiredHeightChange(chatHeight)
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 8.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .frame(width: 14, height: 14)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 9)
                    .frame(height: 26)
                    .background(Capsule().fill(QMXTheme.surfaceRaised))
                    .overlay(Capsule().strokeBorder(QMXTheme.hairline, lineWidth: 0.5))
                }

                ForEach(inputState.uploadingNames, id: \.self) { name in
                    HStack(spacing: 6) {
                        ProgressView()
                            .controlSize(.mini)
                            .scaleEffect(0.65)
                            .frame(width: 12, height: 12)
                        Text(name)
                            .font(.system(size: 11.5))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }
                    .padding(.horizontal, 9)
                    .frame(height: 26)
                    .background(Capsule().fill(QMXTheme.surfaceMuted))
                }
            }
            .padding(.horizontal, 20)
        }
        .frame(height: attachmentBarHeight)
    }

    private var showsInsertChip: Bool {
        inputState.activeTurnMode == .insert && inputState.sourceContext != nil
    }

    private var ghostCapsuleHeight: CGFloat {
        (inputState.capturedSelection == nil && !showsInsertChip) ? 0 : 34
    }

    private var ghostSelectionBar: some View {
        HStack(spacing: 8) {
            if let sel = inputState.capturedSelection {
                HStack(spacing: 6) {
                    Image(systemName: "text.cursor")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.accent)
                    Text(sel.summaryLabel)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Button {
                        inputState.capturedSelection = nil
                        onDesiredHeightChange(chatHeight)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 8.5, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 14, height: 14)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("取消引用选区")
                }
                .padding(.horizontal, 10)
                .frame(height: 26)
                .background(Capsule().fill(QMXTheme.accent.opacity(0.12)))
                .overlay(Capsule().strokeBorder(QMXTheme.accent.opacity(0.32), lineWidth: 0.5))
            } else if showsInsertChip {
                HStack(spacing: 6) {
                    Image(systemName: "text.insert")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.accent)
                    Text("插入 · \(inputState.sourceContext?.appName ?? "当前应用") 光标处")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Button {
                        inputState.activeTurnMode = nil
                        inputState.activeSourceText = nil
                        inputState.activeSourceAt = nil
                        inputState.sourceContext = nil
                        onDesiredHeightChange(chatHeight)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 8.5, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 14, height: 14)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("取消插入模式")
                }
                .padding(.horizontal, 10)
                .frame(height: 26)
                .background(Capsule().fill(QMXTheme.accent.opacity(0.12)))
                .overlay(Capsule().strokeBorder(QMXTheme.accent.opacity(0.32), lineWidth: 0.5))
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 20)
        .frame(height: ghostCapsuleHeight)
    }

    private var errorBanner: some View {
        let msg = brainClient.errorBannerText
        let needsRouting = msg.contains("VISION")
            || msg.contains("模型")
            || msg.contains("400")
            || msg.contains("API")
            || msg.contains("视觉")
        return HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.warning)
            Text(msg)
                .font(.system(size: 11.5))
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)
            Spacer(minLength: 0)
            if needsRouting {
                Button("模型设置") {
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "routing")
                }
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(QMXTheme.accent)
                .buttonStyle(.plain)
            }
            Button {
                brainClient.errorBannerText = ""
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(width: 18, height: 18)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 12)
        .frame(height: 32)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(QMXTheme.warning.opacity(0.12))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(QMXTheme.warning.opacity(0.32), lineWidth: 0.5)
        )
        .padding(.horizontal, 20)
        .frame(height: errorBannerHeight)
    }

    private func attachmentSymbol(_ kind: String) -> String {
        switch kind.lowercased() {
        case "image": return "photo"
        case "audio": return "waveform"
        case "video": return "film"
        case "pdf": return "doc.richtext"
        default: return "doc"
        }
    }

    // MARK: Live stage

    private var liveStage: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let turn = latestTurn, !turn.prompt.isEmpty {
                Text(turn.prompt)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(8)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if isThinking {
                HStack(spacing: 8) {
                    GlobeSpinner(size: 20, color: QMXTheme.textSecondary)
                    Text(brainClient.toolStatusText.isEmpty ? "正在思考与调度…" : brainClient.toolStatusText)
                        .font(.system(size: 14, weight: .regular))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                }
                .frame(height: QuickEntryLayout.statusBarHeight, alignment: .leading)
                Spacer(minLength: 0)
            } else if let turn = latestTurn, !turn.answer.isEmpty {
                if let summary = foldedStatusSummary {
                    HStack(spacing: 5) {
                        Image(systemName: "checkmark.circle")
                            .font(.system(size: 11, weight: .medium))
                        Text(summary)
                            .font(.system(size: 11.5))
                            .lineLimit(1)
                    }
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(height: 18, alignment: .leading)
                    .transition(reduceMotion ? .identity : .opacity)
                }

                resultActionBar(turn, isEnabled: !turn.isStreaming && !brainClient.isGenerating)
                answerView(turn)

                if !auxiliaryCollapsed, !turn.cards.isEmpty {
                    cardsView(turn)
                }

                if !auxiliaryCollapsed, !turn.sources.isEmpty {
                    SourceChipsView(sources: turn.sources)
                        .transition(reduceMotion ? .identity : .opacity)
                }
                let stripMedia = qmxMediaWithoutInlineTables(
                    turn.media, answer: turn.answer, cards: turn.cards
                )
                if !auxiliaryCollapsed, !stripMedia.isEmpty {
                    MediaStripView(media: stripMedia, contextTitle: "本轮回答")
                        .transition(reduceMotion ? .identity : .opacity)
                }
                workspaceLink
            } else if let turn = latestTurn,
                      !turn.cards.isEmpty || !turn.media.isEmpty || !turn.sources.isEmpty {
                // Card-only answers have no spoken text; the card is the answer.
                resultActionBar(turn, isEnabled: !turn.isStreaming && !brainClient.isGenerating)
                if !auxiliaryCollapsed, !turn.cards.isEmpty {
                    cardsView(turn)
                }
                if !auxiliaryCollapsed, !turn.sources.isEmpty {
                    SourceChipsView(sources: turn.sources)
                        .transition(reduceMotion ? .identity : .opacity)
                }
                let stripMedia = qmxMediaWithoutInlineTables(
                    turn.media, answer: turn.answer, cards: turn.cards
                )
                if !auxiliaryCollapsed, !stripMedia.isEmpty {
                    MediaStripView(media: stripMedia, contextTitle: "本轮回答")
                        .transition(reduceMotion ? .identity : .opacity)
                }
                workspaceLink
            } else if !brainClient.errorBannerText.isEmpty {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(QMXTheme.warning)
                    Text(brainClient.errorBannerText)
                        .font(.system(size: 13))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 0)
            } else {
                Text("…")
                    .font(.system(size: 22))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer(minLength: 0)
            }
        }
        .padding(.horizontal, 32)
        .padding(.vertical, 20)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: latestTurn?.sources.isEmpty ?? true)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: latestTurn?.media.isEmpty ?? true)
    }

    /// Card tables are deduped out of the media strip, so the notice inside
    /// the card is the only entry point. Prefer the brain media twin (full
    /// payload); fall back to the parsed table.
    private func openCardTable(_ table: QMXMarkdownTable, turn: LiveTurn) {
        let signature = table.dedupeSignature
        if let media = turn.media.first(where: {
            $0.isMarkdownTable
                && QMXTableDedupe.signature(
                    columns: $0.previewColumns,
                    rows: $0.previewRows
                ) == signature
        }) {
            MediaViewerLauncher.open(
                items: [media],
                selectedID: media.mediaId,
                title: media.title.isEmpty ? "表格" : media.title,
                contextLabel: "本轮回答",
                prefersLargeWindow: true
            )
            return
        }
        let fallback = table.asMediaItem(
            id: "card_table_\(table.id)_\(turn.id)",
            contextTitle: "本轮回答"
        )
        MediaViewerLauncher.open(
            items: [fallback],
            selectedID: fallback.mediaId,
            title: fallback.title,
            contextLabel: "本轮回答",
            prefersLargeWindow: true
        )
    }

    @ViewBuilder
    private func cardsView(_ turn: LiveTurn) -> some View {        VStack(alignment: .leading, spacing: 8) {
            ForEach(turn.cards) { card in
                QMXOutputCardView(
                    card: card,
                    isBusy: brainClient.isGenerating,
                    onOpenTable: { table in openCardTable(table, turn: turn) },
                    onCopy: { copyText($0) }
                ) { action in
                    switch CardActionRouter.route(action.id) {
                    case .remote:
                        brainClient.sendCardAction(
                            cardId: card.cardId,
                            action: action.id,
                            turnId: turn.id
                        )
                    case .local:
                        if action.id == "copy" {
                            copyText(card.contentMarkdown)
                        }
                    case .ignore:
                        break
                    }
                }
            }
        }
        .background(
            GeometryReader { geo in
                Color.clear.preference(key: CardsHeightKey.self, value: geo.size.height)
            }
        )
        .onPreferenceChange(CardsHeightKey.self) { height in
            if abs(cardsContentHeight - height) > 0.5 {
                cardsContentHeight = height
            }
        }
    }

    private func answerView(_ turn: LiveTurn) -> some View {
        let maxH = maxLinesContentHeight
        let scrollable = answerContentHeight > maxH + 0.5
        return SmartAnswerScrollView(
            text: turn.answer,
            fontSize: CGFloat(answerFontSize),
            turnID: turn.id,
            width: QuickEntryLayout.answerWidth,
            maxHeight: maxH,
            isServerStreaming: turn.isStreaming || brainClient.isGenerating,
            isScrollable: scrollable,
            scrollController: scrollController,
            tableMedia: turn.media.filter(\.isMarkdownTable),
            onContentHeightChange: { height in
                if abs(answerContentHeight - height) > 0.5 {
                    answerContentHeight = height
                }
            },
            onOpenTable: { index, parsedTable in
                let items = turn.media.filter(\.isMarkdownTable)
                if items.indices.contains(index) {
                    MediaViewerLauncher.open(
                        items: items,
                        selectedID: items[index].mediaId,
                        title: items[index].title.isEmpty ? "表格" : items[index].title,
                        contextLabel: "本轮回答",
                        prefersLargeWindow: true
                    )
                } else if let parsedTable {
                    let fallback = MediaItem(
                        mediaId: "inline_table_\(turn.id)_\(index)",
                        kind: "file",
                        title: parsedTable.title,
                        mimeType: "text/markdown",
                        sourceTitle: "本轮回答",
                        provider: "qimingxing",
                        fileExt: "md-table",
                        summaryBadge: parsedTable.summary,
                        previewColumns: parsedTable.columns,
                        previewRows: parsedTable.rows
                    )
                    MediaViewerLauncher.open(
                        items: [fallback],
                        selectedID: fallback.mediaId,
                        title: fallback.title,
                        contextLabel: "本轮回答",
                        prefersLargeWindow: true
                    )
                }
            },
            onFinish: {
                caughtUpAnswerCount = latestTurn?.answer.count ?? -1
                completeRevealIfReady()
            }
        )
    }

    private func resultActionBar(_ turn: LiveTurn, isEnabled: Bool) -> some View {
        HStack(spacing: 8) {
            resultAction("复制", systemImage: "doc.on.doc", isEnabled: isEnabled) {
                copyResult(turn)
            }
            resultAction("保存", systemImage: "square.and.arrow.down", isEnabled: isEnabled) {
                saveResult(turn)
            }
            resultAction("工作区", systemImage: "arrow.up.right.square") {
                NotificationCenter.default.post(name: .qmxOpenWorkspace, object: nil)
            }

            if inputState.ghostWriteTurnId == turn.id,
               !turn.answer.isEmpty,
               inputState.sourceContext?.isEditable != false {
                let isInsert = inputState.activeTurnMode == .insert
                Button {
                    if isInsert {
                        onGhostWriteInsert(turn.answer)
                    } else {
                        onGhostWriteReplace(turn.answer)
                    }
                } label: {
                    HStack(spacing: 5) {
                        Text(isInsert ? "插入" : "原位替换")
                        Text("⌘↩")
                            .font(.system(size: 10, weight: .semibold, design: .rounded))
                            .opacity(0.75)
                    }
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.primaryText)
                    .padding(.horizontal, 10)
                    .frame(height: 24)
                    .background(QMXTheme.primaryFill, in: Capsule())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(!isEnabled)
                .opacity(isEnabled ? 1 : 0.5)
                .qmxTooltip(isInsert ? "插入到原应用光标处 (⌘↩)" : "覆盖写回原应用选区 (⌘↩)")
            }

            if hasAuxiliary(turn) {
                resultAction(
                    auxiliaryCollapsed ? "展开" : "收起",
                    systemImage: auxiliaryCollapsed ? "chevron.down" : "chevron.up"
                ) {
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) {
                        auxiliaryCollapsed.toggle()
                    }
                }
            }

            Spacer(minLength: 0)
        }
        .frame(height: 24, alignment: .leading)
    }

    private func resultAction(
        _ title: String,
        systemImage: String,
        isEnabled: Bool = true,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Image(systemName: systemImage)
                    .font(.system(size: 10.5, weight: .medium))
                Text(title)
                    .font(.system(size: 11.5, weight: .medium))
            }
            .foregroundStyle(QMXTheme.textSecondary)
            .padding(.horizontal, 9)
            .frame(height: 24)
            .background(QMXTheme.surfaceMuted.opacity(0.7), in: Capsule())
        }
        .buttonStyle(.plain)
        .disabled(!isEnabled)
        .opacity(isEnabled ? 1 : 0.5)
    }

    private func hasAuxiliary(_ turn: LiveTurn) -> Bool {
        !turn.cards.isEmpty || !turn.sources.isEmpty || !turn.media.isEmpty
    }

    private func primaryPayload(_ turn: LiveTurn) -> String {
        let raw: String
        if !turn.answer.isEmpty {
            raw = turn.answer
        } else {
            raw = turn.cards.map(\.contentMarkdown).joined(separator: "\n\n")
        }
        let mode = inputState.activeTurnMode
        return (mode == .rewrite || mode == .insert) ? qmxCleanRewritePayload(raw) : raw
    }

    private func copyResult(_ turn: LiveTurn) {
        copyText(QMXCardMarkers.strip(primaryPayload(turn)))
    }

    private func copyText(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        pasteboard.setString(text, forType: .string)
        copiedAnswer = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
            copiedAnswer = false
        }
    }

    private func resetActiveTurnContext() {
        inputState.activeTurnMode = nil
        inputState.activeSourceText = nil
        inputState.activeSourceAt = nil
        inputState.sourceContext = nil
    }

    private func saveResult(_ turn: LiveTurn) {
        let body = QMXCardMarkers.strip(primaryPayload(turn))
        guard !body.isEmpty else { return }
        let panel = NSSavePanel()
        panel.canCreateDirectories = true
        panel.nameFieldStringValue = "启明星回答.md"
        if let markdown = UTType(filenameExtension: "md") {
            panel.allowedContentTypes = [markdown]
        }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        try? body.write(to: url, atomically: true, encoding: .utf8)
    }

    private var workspaceLink: some View {
        Button {
            NotificationCenter.default.post(name: .qmxOpenWorkspace, object: nil)
        } label: {
            HStack(spacing: 4) {
                Text("完整记录已放入工作区")
                Image(systemName: "arrow.right")
            }
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(QMXTheme.textSecondary)
        }
        .buttonStyle(.plain)
    }

    // MARK: Footer

    private var footer: some View {
        HStack(spacing: 10) {
            if brainClient.profiles.isEmpty {
                Button {
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "routing")
                } label: {
                    Text("配置模型")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.accent)
                }
                .buttonStyle(.plain)
                .help("先连接 DeepSeek 或 Gemini，并选择对话模型")
            } else {
                Menu {
                    ForEach(brainClient.profiles) { profile in
                        Button {
                            brainClient.setActiveProfile(profile.name)
                        } label: {
                            if profile.name == brainClient.activeProfile {
                                Label(profile.label.isEmpty ? profile.name : profile.label, systemImage: "checkmark")
                            } else {
                                Text(profile.label.isEmpty ? profile.name : profile.label)
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(activeModelLabel)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textSecondary)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 8, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
            }

            EmotionBadge(emotion: brainClient.emotion)

            if let mode = inputState.activeTurnMode {
                Button {
                    resetActiveTurnContext()
                } label: {
                    HStack(spacing: 3) {
                        Text("承接\(mode.label)")
                        Text("· 重置")
                    }
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .help("继续基于上一轮选中文本；点此开启新上下文")
            }

            if let turn = latestTurn, !turn.answer.isEmpty, !turn.isStreaming {
                HStack(spacing: 2) {
                    Button {
                        copyAnswer(turn.answer)
                    } label: {
                        Image(systemName: copiedAnswer ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(copiedAnswer ? QMXTheme.success : QMXTheme.textSecondary)
                            .frame(width: 26, height: 26)
                    }
                    .buttonStyle(.qmxIcon)
                    .qmxTooltip(copiedAnswer ? "已复制" : "复制回答")

                    feedbackButton(
                        symbol: "hand.thumbsup",
                        active: answerRating == "up",
                        help: "有帮助",
                        action: { rateAnswer("up", turn: turn) }
                    )
                    feedbackButton(
                        symbol: "hand.thumbsdown",
                        active: answerRating == "down",
                        help: "没帮助",
                        action: { rateAnswer("down", turn: turn) }
                    )
                }
                .transition(reduceMotion ? .identity : .opacity)
            }

            Spacer()

            Button {
                NotificationCenter.default.post(name: .qmxToggleWalkieTalkie, object: nil)
            } label: {
                Image(systemName: "mic")
                    .font(.system(size: 13, weight: .medium))
            }
            .buttonStyle(.qmxIcon)
            .help("语音输入（或长按 ⌥Space 说话）")
            .accessibilityLabel("语音输入")

            Button {
                brainClient.setTTSEnabled(!brainClient.ttsEnabled)
            } label: {
                Image(systemName: brainClient.ttsEnabled ? "speaker.wave.2.fill" : "speaker.slash")
                    .font(.system(size: 13, weight: .medium))
            }
            .buttonStyle(QMXButtonStyle(variant: .icon, isActive: brainClient.ttsEnabled))
            .help(brainClient.ttsEnabled ? "关闭朗读回答" : "朗读回答")
            .accessibilityLabel(brainClient.ttsEnabled ? "关闭朗读回答" : "朗读回答")

            Button {
                pickAttachmentFile()
            } label: {
                Image(systemName: "paperclip")
                    .font(.system(size: 13, weight: .medium))
            }
            .buttonStyle(.qmxIcon)
            .help("添加文件")

            Button {
                inputState.includeScreen.toggle()
            } label: {
                Image(systemName: inputState.includeScreen ? "display.and.arrow.down" : "display")
                    .font(.system(size: 13, weight: .medium))
            }
            .buttonStyle(.qmxIcon)
            .foregroundStyle(inputState.includeScreen ? QMXTheme.accent : QMXTheme.textSecondary)
            .help("看屏（右键可选择圈选问答 ⌥⇧Space）")
            .contextMenu {
                Button("屏幕圈选问答 (⌥⇧Space)") {
                    NotificationCenter.default.post(name: .qmxStartSpatialLasso, object: nil)
                }
            }

            Button(action: startNewConversation) {
                Image(systemName: "square.and.pencil")
                    .font(.system(size: 13, weight: .medium))
            }
            .buttonStyle(.qmxIcon)
            .help("新对话")

            if brainClient.isGenerating {
                Button {
                    brainClient.cancelActiveTurn()
                } label: {
                    Image(systemName: "stop.fill")
                        .font(.system(size: 11, weight: .bold))
                        .frame(width: 28, height: 28)
                        .background(Circle().fill(QMXTheme.danger))
                        .foregroundStyle(.white)
                }
                .buttonStyle(TactileButtonStyle(haptic: .generic))
                .help("停止")
            } else {
                Button(action: submitMessage) {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 12, weight: .bold))
                        .frame(width: 28, height: 28)
                        .background(Circle().fill(canSend ? QMXTheme.primaryFill : QMXTheme.surfaceMuted))
                        .foregroundStyle(canSend ? QMXTheme.primaryText : QMXTheme.textTertiary)
                }
                .buttonStyle(TactileButtonStyle(haptic: .generic))
                .disabled(!canSend)
                .help("发送 (⏎)")
            }
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 10)
        .frame(height: QuickEntryLayout.footerHeight)
    }

    // MARK: Data

    private struct LiveTurn {
        let id: String
        var prompt: String = ""
        var answer: String = ""
        var isStreaming: Bool = false
        var sources: [SourceItem] = []
        var media: [MediaItem] = []
        var cards: [OutputCardItem] = []
    }

    private var answerLineHeight: CGFloat {
        ceil(CGFloat(answerFontSize) * 1.4) + 3
    }

    /// Content height allowed before the panel switches to a fixed height.
    /// The screen height is a hard upper bound so a tall setting can never
    /// push the window off the display.
    private var sourceBarHeight: CGFloat {
        guard !auxiliaryCollapsed, let turn = latestTurn, !turn.sources.isEmpty else { return 0 }
        return 36
    }

    private var mediaBarHeight: CGFloat {
        guard !auxiliaryCollapsed, let turn = latestTurn, !turn.media.isEmpty else { return 0 }
        return 94
    }

    private var cardsBarHeight: CGFloat {
        guard !auxiliaryCollapsed, let turn = latestTurn, !turn.cards.isEmpty else { return 0 }
        if cardsContentHeight > 0 { return cardsContentHeight }
        // Headless dumps render synchronously and may not receive the
        // GeometryReader preference before the second pass.
        return turn.cards.reduce(CGFloat(0)) { total, card in
            let lineCount = max(1, card.contentMarkdown.components(separatedBy: "\n").count)
            let body = CGFloat(min(lineCount, 12)) * 18
            let tableExtra: CGFloat = card.contentMarkdown.contains("|") ? 40 : 0
            let actions: CGFloat = card.actions.isEmpty ? 0 : 30
            return total + 12 + 20 + 8 + body + tableExtra + actions + 12 + 8
        }
    }

    private var attachmentBarHeight: CGFloat {
        QuickEntryLayout.attachmentBarHeight(
            stagedCount: inputState.stagedAttachments.count,
            uploadingCount: inputState.uploadingNames.count
        )
    }

    private var errorBannerHeight: CGFloat {
        brainClient.errorBannerText.isEmpty ? 0 : 40
    }

    /// Let the composer grow up to eight extra lines so a pasted multi-line
    /// instruction stays readable instead of hiding behind a one-line frame.
    private var inputExtraHeight: CGFloat {
        QuickEntryLayout.inputExtraHeight(for: inputState.text)
    }

    private var promptBlockHeight: CGFloat {
        guard let prompt = latestTurn?.prompt, !prompt.isEmpty else { return 0 }
        let charsPerLine = 56
        var lines = 0
        for line in prompt.components(separatedBy: "\n") {
            lines += max(1, Int(ceil(Double(line.count) / Double(charsPerLine))))
        }
        return CGFloat(min(max(lines, 1), 8)) * 17 + 8
    }

    private var foldedStatusHeight: CGFloat {
        (foldedStatusSummary != nil && hasAnswer) ? 28 : 0
    }

    private var resultActionBarHeight: CGFloat {
        guard let turn = latestTurn,
              !turn.answer.isEmpty || !turn.cards.isEmpty
        else { return 0 }
        // 24pt bar + 10pt VStack spacing. Reserved during streaming so the
        // panel does not jump when the actions become enabled.
        return 34
    }

    private var maxLinesContentHeight: CGFloat {
        let visibleHeight = NSScreen.main?.visibleFrame.height ?? 960
        let prompt = promptBlockHeight
        let promptSpacing: CGFloat = prompt > 0 ? 10 : 0
        let sourceGap: CGFloat = sourceBarHeight > 0 ? 10 : 0
        let mediaGap: CGFloat = mediaBarHeight > 0 ? 10 : 0
        let cardsGap: CGFloat = cardsBarHeight > 0 ? 10 : 0
        let screenCap = max(
            160,
            visibleHeight - 24 - QuickEntryLayout.panelChrome - inputExtraHeight - 40 - prompt - promptSpacing
                - foldedStatusHeight - 26 - 10
                - sourceBarHeight - sourceGap - mediaBarHeight - mediaGap - cardsBarHeight - cardsGap
                - resultActionBarHeight - attachmentBarHeight - errorBannerHeight
        )
        return min(CGFloat(answerMaxLines) * answerLineHeight, screenCap)
    }

    private var naturalAnswerChatHeight: CGFloat {
        let thinkingBase = QuickEntryLayout.compactThinkingHeight(
            promptHeight: promptBlockHeight,
            attachmentBarHeight: attachmentBarHeight + errorBannerHeight,
            inputExtraHeight: inputExtraHeight
        )
        let measured = answerContentHeight
        guard measured > 0 || cardsBarHeight > 0 || resultActionBarHeight > 0 else {
            return thinkingBase
        }
        let promptBlock = promptBlockHeight
        let promptSpacing: CGFloat = promptBlock > 0 ? 10 : 0
        let sourceGap: CGFloat = sourceBarHeight > 0 ? 10 : 0
        let mediaGap: CGFloat = mediaBarHeight > 0 ? 10 : 0
        let cardsGap: CGFloat = cardsBarHeight > 0 ? 10 : 0
        let capped = min(measured, maxLinesContentHeight)
        let stage = 40 + promptBlock + promptSpacing + foldedStatusHeight + capped
            + sourceBarHeight + sourceGap + mediaBarHeight + mediaGap + cardsBarHeight + cardsGap
            + resultActionBarHeight
            + ghostCapsuleHeight + attachmentBarHeight + errorBannerHeight + 26 + 10
        return max(
            thinkingBase,
            QuickEntryLayout.panelChrome + inputExtraHeight + stage
        )
    }

    /// Pure chat-column height. Monotonically non-decreasing within a turn
    /// (including after generation completes) so footer controls never jump
    /// under the user's cursor. Resets only on collapse / New Chat.
    private var chatHeight: CGFloat {
        if !inputState.isExpanded {
            return QuickEntryLayout.idleHeight + ghostCapsuleHeight + attachmentBarHeight + errorBannerHeight + inputExtraHeight
        }
        let thinkingBase = QuickEntryLayout.compactThinkingHeight(
            promptHeight: promptBlockHeight,
            attachmentBarHeight: ghostCapsuleHeight + attachmentBarHeight + errorBannerHeight,
            inputExtraHeight: inputExtraHeight
        )
        let hasCards = !(latestTurn?.cards.isEmpty ?? true)
        if isThinking || ((latestTurn?.answer.isEmpty ?? true) && !hasCards) {
            return max(turnPeakHeight, thinkingBase)
        }
        let natural = naturalAnswerChatHeight
        return max(thinkingBase, turnPeakHeight, natural)
    }

    private func completeRevealIfReady() {
        guard !brainClient.isGenerating else { return }
        let count = latestTurn?.answer.count ?? -1
        guard count >= 0, caughtUpAnswerCount == count else { return }
        answerRevealFinished = true
        onDesiredHeightChange(chatHeight)
    }

    /// Cached derived state: recomputed once per messages publish (and only for
    /// the last turn) instead of on every body evaluation. The live panel is
    /// 60Hz; recomputing this from the whole history per frame was the main
    /// streaming jank source in long sessions.
    private var latestTurn: LiveTurn? {
        if let cachedLatestTurn {
            return cachedLatestTurn
        }
        // Headless snapshot hosts never run onReceive/onAppear; derive directly.
        if QMXTheme.isHeadlessDump {
            return Self.makeLatestTurn(from: brainClient.messages)
        }
        return nil
    }

    private static func makeLatestTurn(from messages: [ChatEntry]) -> LiveTurn? {
        guard let last = messages.last else { return nil }
        let turnId = last.turnId
        var turn = LiveTurn(id: turnId)
        // Do not assume a turn's entries are contiguous: mirrored or reordered
        // messages can interleave. Scan by turnId, still only for the last turn.
        for message in messages where message.turnId == turnId {
            if message.isUser {
                turn.prompt = message.text
            } else {
                turn.answer = qmxCleanAssistantText(message.text)
                turn.isStreaming = message.isStreaming
                turn.sources = message.sources
                turn.media = message.media
                turn.cards = message.cards
            }
        }
        return turn
    }

    private var hasAnswer: Bool {
        !(latestTurn?.answer.isEmpty ?? true)
    }

    private var isThinking: Bool {
        let hasCards = !(latestTurn?.cards.isEmpty ?? true)
        return brainClient.isGenerating && !hasAnswer && !hasCards
    }

    private var activeModelLabel: String {
        if let profile = brainClient.profiles.first(where: { $0.name == brainClient.activeProfile }) {
            return profile.label.isEmpty ? profile.name : profile.label
        }
        return brainClient.activeProfile.isEmpty ? "未选择模型" : brainClient.activeProfile
    }

    private var canSend: Bool {
        brainClient.phase == .connected &&
        !brainClient.profiles.isEmpty &&
        inputState.uploadingNames.isEmpty &&
        (!inputState.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
         !inputState.stagedAttachments.isEmpty)
    }

    private func copyAnswer(_ text: String) {
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        pasteboard.setString(QMXMarkdownTables.strippingTables(from: text), forType: .string)
        copiedAnswer = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
            copiedAnswer = false
        }
    }

    private func rateAnswer(_ rating: String, turn: LiveTurn) {
        answerRating = rating
        Task {
            await brainClient.sendFeedback(
                turnId: turn.id,
                rating: rating,
                prompt: turn.prompt,
                answer: turn.answer
            )
        }
    }

    private func feedbackButton(
        symbol: String,
        active: Bool,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: active ? "\(symbol).fill" : symbol)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(active ? QMXTheme.accent : QMXTheme.textSecondary)
                .frame(width: 26, height: 26)
        }
        .buttonStyle(.qmxIcon)
        .qmxTooltip(help)
    }

    private func startNewConversation() {
        answerContentHeight = 0
        turnPeakHeight = 0
        turnStartedAt = nil
        lastToolLabel = ""
        foldedStatusSummary = nil
        answerRevealFinished = reduceMotion || QMXTheme.isHeadlessDump
        caughtUpAnswerCount = -1
        copiedAnswer = false
        answerRating = nil
        inputState.forceExpanded = false
        inputState.stagedAttachments = []
        inputState.uploadingNames = []
        inputState.capturedSelection = nil
        inputState.ghostWriteTurnId = nil
        inputState.activeTurnMode = nil
        inputState.activeSourceText = nil
        inputState.activeSourceAt = nil
        inputState.sourceContext = nil
        brainClient.clearHistory()
        scrollController.resetForNewTurn()
        inputState.focusRequestToken = UUID()
        onDesiredHeightChange(QuickEntryLayout.idleHeight)
    }

    private func submitMessage() {
        let text = inputState.text
        let attachments = inputState.stagedAttachments
        let withScreen = inputState.includeScreen
        let selectionContext = inputState.capturedSelection
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !attachments.isEmpty else {
            return
        }
        // The send button honors canSend, but Enter must too: without a
        // connected Brain / configured model the turn would be rejected and
        // leave the panel in a generating state.
        guard brainClient.phase == .connected else {
            brainClient.errorBannerText = "Brain 尚未连接，请稍候或检查后端日志。"
            return
        }
        guard !brainClient.profiles.isEmpty else {
            brainClient.errorBannerText = "还没有配置可用模型，请先打开设置完成配置。"
            return
        }
        guard inputState.uploadingNames.isEmpty else {
            brainClient.errorBannerText = "附件还在上传，请稍候再发送。"
            return
        }
        let now = Date()
        let inheritedValid = inputState.activeSourceAt.map { now.timeIntervalSince($0) < 300 } ?? false
        let inheritedMode = inheritedValid ? inputState.activeTurnMode : nil
        let inheritedSource = inheritedValid ? inputState.activeSourceText : nil
        let effectiveMode: TurnMode?
        let effectiveSource: String?
        if let selectionContext {
            effectiveMode = .rewrite
            effectiveSource = selectionContext.text
            inputState.activeTurnMode = .rewrite
            inputState.activeSourceText = selectionContext.text
            inputState.activeSourceAt = now
        } else if let inheritedMode {
            effectiveMode = inheritedMode
            effectiveSource = inheritedSource
        } else {
            effectiveMode = nil
            effectiveSource = nil
            if !inheritedValid {
                inputState.activeTurnMode = nil
                inputState.activeSourceText = nil
                inputState.activeSourceAt = nil
                inputState.sourceContext = nil
            }
        }
        let outgoingPrompt: String
        if let selectionContext {
            outgoingPrompt = GhostWriteEngine.formatPromptWithSelection(userPrompt: text, selection: selectionContext)
        } else {
            outgoingPrompt = text
        }
        inputState.forceExpanded = true
        inputState.text = ""
        inputState.stagedAttachments = []
        inputState.capturedSelection = nil
        brainClient.sendText(
            outgoingPrompt,
            attachments: attachments,
            includeScreen: withScreen,
            turnMode: effectiveMode,
            sourceText: effectiveSource
        )
        if selectionContext != nil || effectiveMode == .rewrite || effectiveMode == .insert {
            inputState.ghostWriteTurnId = brainClient.currentTurnId
        } else {
            inputState.ghostWriteTurnId = nil
        }
    }

    private func pickAttachmentFile() {
        let chooser = NSOpenPanel()
        chooser.allowsMultipleSelection = true
        chooser.canChooseDirectories = false
        chooser.canChooseFiles = true
        chooser.level = .floating
        // The quick-entry panel is a floating non-activating panel; left in
        // place it keeps key status and the file chooser cannot be clicked.
        let host = NSApp.windows.first(where: { $0 is FloatingQuickEntryPanel })
        host?.orderOut(nil)
        NSApp.activate(ignoringOtherApps: true)
        let response = chooser.runModal()
        host?.makeKeyAndOrderFront(nil)
        host?.makeKey()
        NSApp.activate(ignoringOtherApps: true)
        if response == .OK {
            let urls = chooser.urls
            for url in urls {
                inputState.uploadingNames.append(url.lastPathComponent)
            }
            onDesiredHeightChange(chatHeight)
            Task {
                for url in urls {
                    let attachment = await brainClient.uploadArtifact(fileURL: url)
                    inputState.uploadingNames.removeAll { $0 == url.lastPathComponent }
                    if let attachment {
                        inputState.stagedAttachments.append(attachment)
                    }
                    onDesiredHeightChange(chatHeight)
                }
            }
        }
        // The modal panel steals key status; put the caret back in the input.
        inputState.focusRequestToken = UUID()
    }

    private func uploadPastedImage(_ data: Data) async {
        let name = "粘贴图片-\(UUID().uuidString.prefix(4)).png"
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx_paste_\(UUID().uuidString.prefix(8)).png")
        inputState.uploadingNames.append(name)
        onDesiredHeightChange(chatHeight)
        try? data.write(to: tmp)
        if let attachment = await brainClient.uploadArtifact(fileURL: tmp) {
            inputState.stagedAttachments.append(attachment)
        }
        inputState.uploadingNames.removeAll { $0 == name }
        try? FileManager.default.removeItem(at: tmp)
        onDesiredHeightChange(chatHeight)
    }
}

private struct CardsHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

private struct ChatAnswerHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

private struct SmartAnswerScrollView: View {
    let text: String
    let fontSize: CGFloat
    let turnID: String
    let width: CGFloat
    let maxHeight: CGFloat
    let isServerStreaming: Bool
    let isScrollable: Bool
    @ObservedObject var scrollController: SmartAutoScrollController
    var tableMedia: [MediaItem] = []
    var onContentHeightChange: (CGFloat) -> Void
    var onOpenTable: (Int, QMXMarkdownTable?) -> Void
    var onFinish: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            if QMXTheme.isHeadlessDump {
                // Static headless snapshot renderers do not pump the RunLoop for
                // nested NSHostingView async frame updates.
                ScrollView {
                    answerContent
                        .background(
                            GeometryReader { geo in
                                Color.clear.preference(
                                    key: ChatAnswerHeightKey.self,
                                    value: geo.size.height
                                )
                            }
                        )
                }
                .scrollIndicators(isScrollable ? .visible : .hidden)
                .onPreferenceChange(ChatAnswerHeightKey.self) { height in
                    onContentHeightChange(height)
                }
            } else {
                QMXNativeAnswerScrollView(
                    width: width,
                    maxHeight: maxHeight,
                    turnID: turnID,
                    isScrollable: isScrollable,
                    controller: scrollController,
                    onContentHeightChange: onContentHeightChange,
                    contentSignature: contentSignature
                ) {
                    answerContent
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .overlay(alignment: .bottomTrailing) {
            if !scrollController.isPinnedToBottom && (isServerStreaming || scrollController.hasUnreadContentBelow) {
                Button {
                    scrollController.scrollToBottomAnimated()
                } label: {
                    Image(systemName: "arrow.down")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .frame(width: 28, height: 28)
                        .background(Circle().fill(QMXTheme.surfaceRaised))
                        .overlay(Circle().strokeBorder(QMXTheme.hairline, lineWidth: 0.5))
                        .shadow(color: .black.opacity(0.18), radius: 4, y: 2)
                }
                .buttonStyle(TactileButtonStyle(haptic: .alignment))
                .padding(.trailing, 14)
                .padding(.bottom, 12)
                .transition(reduceMotion ? .identity : .opacity)
                .help("回到底部")
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: scrollController.isPinnedToBottom)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: scrollController.hasUnreadContentBelow)
    }

    /// Cheap identity of the rendered answer. Used by the native scroll host to
    /// skip rebuilding its hosting view when a SwiftUI update changed nothing
    /// the answer view actually depends on.
    private var contentSignature: String {
        let media = tableMedia.map(\.mediaId).joined(separator: ",")
        return "\(turnID)|\(fontSize)|\(isServerStreaming)|\(text.count)|\(text.hashValue)|\(media)"
    }

    private var answerContent: some View {
        StreamingAnswerContentView(
            text: text,
            fontSize: fontSize,
            turnID: turnID,
            isServerStreaming: isServerStreaming,
            tableMedia: tableMedia,
            onOpenTable: onOpenTable,
            onRevealProgress: {
                scrollController.syncToBottomIfPinned()
            },
            onFinish: {
                scrollController.syncToBottomIfPinned()
                onFinish()
            }
        )
        .frame(width: width, alignment: .leading)
    }
}

private struct StreamingAnswerContentView: View {
    let text: String
    let fontSize: CGFloat
    let turnID: String
    let isServerStreaming: Bool
    var tableMedia: [MediaItem] = []
    var onOpenTable: (Int, QMXMarkdownTable?) -> Void = { _, _ in }
    var onRevealProgress: () -> Void = {}
    var onFinish: () -> Void = {}

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @StateObject private var revealer = AdaptiveStreamRevealer()
    @State private var tailOpacity: Double = 1.0

    private var codeFontSize: CGFloat {
        max(12, (fontSize * 0.72).rounded())
    }

    private var activeRawText: String {
        if QMXTheme.isHeadlessDump || reduceMotion {
            return text
        }
        return revealer.revealedText
    }

    private var isFullyFinished: Bool {
        if QMXTheme.isHeadlessDump || reduceMotion {
            return !isServerStreaming
        }
        return !isServerStreaming && !revealer.isRevealing && revealer.revealedCount >= revealer.totalCharacterCount
    }

    var body: some View {
        let parsed = StreamingBlockParser.parse(
            activeRawText,
            turnId: turnID,
            isFinished: isFullyFinished
        )

        VStack(alignment: .leading, spacing: 12) {
            if !parsed.settled.isEmpty {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(parsed.settled) { block in
                        blockView(block, isTail: false)
                    }
                }
                .textSelection(.enabled)
            }

            if let tail = parsed.activeTail {
                blockView(tail, isTail: true)
                    .opacity(tailOpacity)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onAppear {
            revealer.reset(turnId: turnID, onFinish: onFinish)
            revealer.updateFullText(text, turnId: turnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: turnID)
            }
        }
        .onChange(of: turnID) { newTurnID in
            revealer.reset(turnId: newTurnID, onFinish: onFinish)
            revealer.updateFullText(text, turnId: newTurnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: newTurnID)
            }
        }
        .onChange(of: text) { newText in
            if revealer.activeTurnId != turnID {
                revealer.reset(turnId: turnID, onFinish: onFinish)
            }
            revealer.updateFullText(newText, turnId: turnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: turnID)
            }
            if reduceMotion || QMXTheme.isHeadlessDump {
                onRevealProgress()
                if !isServerStreaming {
                    onFinish()
                }
            }
        }
        .onChange(of: isServerStreaming) { streaming in
            if !streaming {
                revealer.markServerTurnEnded(turnId: turnID)
                if reduceMotion || QMXTheme.isHeadlessDump {
                    onFinish()
                }
            }
        }
        .onChange(of: revealer.revealedText) { _ in
            if !reduceMotion && !QMXTheme.isHeadlessDump {
                tailOpacity = 0.92
                withAnimation(.easeOut(duration: 0.08)) {
                    tailOpacity = 1.0
                }
            }
            onRevealProgress()
        }
        .onDisappear {
            revealer.stop()
        }
    }

    @ViewBuilder
    private func blockView(_ block: MarkdownBlock, isTail: Bool) -> some View {
        switch block.kind {
        case .paragraph(let content):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(content) : content
            if !display.isEmpty {
                InlineMarkdownText(
                    text: display,
                    fontSize: fontSize,
                    lineSpacing: 3,
                    selectable: !isTail || !isServerStreaming
                )
                .foregroundStyle(QMXTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            }

        case .heading(let level, let title):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(title) : title
            let headingSize: CGFloat = level <= 1 ? fontSize + 3 : (level == 2 ? fontSize + 1.5 : fontSize)
            InlineMarkdownText(
                text: display,
                fontSize: headingSize,
                lineSpacing: 3,
                weight: .semibold,
                selectable: !isTail || !isServerStreaming
            )
            .foregroundStyle(QMXTheme.textPrimary)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)

        case .listItem(let prefix, let itemText):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(itemText) : itemText
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(prefix)
                    .font(.system(size: fontSize, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                InlineMarkdownText(
                    text: display,
                    fontSize: fontSize,
                    lineSpacing: 3,
                    selectable: !isTail || !isServerStreaming
                )
                .foregroundStyle(QMXTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            }

        case .blockquote(let quote):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(quote) : quote
            HStack(alignment: .top, spacing: 10) {
                RoundedRectangle(cornerRadius: 1)
                    .fill(QMXTheme.hairline.opacity(1.8))
                    .frame(width: 2.5)
                InlineMarkdownText(
                    text: display,
                    fontSize: fontSize,
                    lineSpacing: 3,
                    selectable: !isTail || !isServerStreaming
                )
                .foregroundStyle(QMXTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            }

        case .codeBlock(let language, let code, let isClosed):
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    if !language.isEmpty {
                        Text(language)
                            .font(.system(size: 10, weight: .medium, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    Spacer(minLength: 0)
                    if isClosed, !code.isEmpty, !QMXTheme.isHeadlessDump {
                        QMXDragOutHandle(payload: .code(language: language, code: code))
                            .frame(width: 22, height: 22)
                    }
                }
                Text(code.isEmpty ? " " : code)
                    .font(.system(size: codeFontSize, design: .monospaced))
                    .lineSpacing(2)
                    .modifier(QMXTextSelectable(enabled: !isTail || !isServerStreaming))
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(14)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.primary.opacity(0.05))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )

        case .inlineTable(
            let tableIndex,
            let title,
            let headers,
            let rows,
            let totalRowCount,
            let isStreaming,
            let isTruncated,
            let rawMarkdown
        ):
            let parsed = QMXMarkdownTables.scan(rawMarkdown).first
            let openAction: () -> Void = {
                let fallback = parsed ?? QMXMarkdownTable(
                    id: tableIndex,
                    startLine: 0,
                    endLine: 0,
                    raw: rawMarkdown,
                    title: title,
                    columns: headers,
                    rows: rows,
                    totalRows: totalRowCount,
                    totalColumns: headers.count
                )
                onOpenTable(tableIndex, fallback)
            }
            InlineMarkdownTableView(
                title: title,
                headers: headers,
                rows: rows,
                totalRowCount: totalRowCount,
                isStreaming: isStreaming,
                isTruncated: isTruncated,
                fontSize: fontSize,
                selectable: !isTail || !isServerStreaming,
                onOpen: openAction
            )

        case .tableNotice(
            let tableIndex,
            let title,
            let colCount,
            let rowCount,
            let isStreaming,
            let rawMarkdown
        ):
            let media = tableMedia.indices.contains(tableIndex) ? tableMedia[tableIndex] : nil
            let parsed = QMXMarkdownTables.scan(rawMarkdown).first
            QMXTableNotice(
                title: title,
                colCount: colCount,
                rowCount: rowCount,
                isStreaming: isStreaming,
                rawMarkdown: rawMarkdown,
                media: media,
                onOpen: (media != nil || !isStreaming) ? { onOpenTable(tableIndex, parsed) } : nil
            )
        }
    }
}

// MARK: - Native composer (IME-safe)

private struct ChineseIMETextView: NSViewRepresentable {
    @Binding var text: String
    let focusToken: UUID
    let fontSize: CGFloat
    let placeholder: String
    let onSubmit: () -> Void
    let onEscape: () -> Void
    let onPasteImage: (Data) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = true
        scroll.hasHorizontalScroller = false
        scroll.autohidesScrollers = true
        scroll.verticalScrollElasticity = .none

        let tv = QMXTextView()
        tv.delegate = context.coordinator
        tv.isRichText = false
        tv.allowsUndo = true
        tv.font = NSFont.systemFont(ofSize: fontSize)
        tv.textColor = .labelColor
        tv.insertionPointColor = .clear
        tv.drawsBackground = false
        tv.isEditable = true
        tv.isSelectable = true
        tv.isVerticallyResizable = true
        tv.isHorizontallyResizable = false
        tv.autoresizingMask = [.width]
        // Keep one stable optical inset. Recomputing it from the live height
        // made the whole text block move on every keystroke and panel resize.
        tv.textContainerInset = NSSize(width: 0, height: 20)
        tv.textContainer?.lineFragmentPadding = 0
        tv.textContainer?.widthTracksTextView = true
        tv.textContainer?.containerSize = NSSize(
            width: 0,
            height: CGFloat.greatestFiniteMagnitude
        )
        tv.minSize = NSSize(width: 0, height: 68)
        tv.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        tv.frame = NSRect(x: 0, y: 0, width: 560, height: 68)
        tv.placeholder = placeholder
        tv.onSubmit = onSubmit
        tv.onEscape = onEscape
        tv.onPasteImage = onPasteImage

        scroll.documentView = tv
        context.coordinator.textView = tv
        context.coordinator.focusObserver = NotificationCenter.default.addObserver(
            forName: .qmxFocusComposer,
            object: nil,
            queue: .main
        ) { [weak tv] _ in
            Task { @MainActor [weak tv] in
                guard let tv, let window = tv.window else { return }
                NSApp.activate(ignoringOtherApps: true)
                window.makeKey()
                window.makeFirstResponder(tv)
            }
        }
        return scroll
    }

    func updateNSView(_ nsView: NSScrollView, context: Context) {
        guard let tv = context.coordinator.textView else { return }

        if tv.font?.pointSize != fontSize {
            tv.font = NSFont.systemFont(ofSize: fontSize)
            tv.needsDisplay = true
        }
        if !tv.hasMarkedText() && tv.string != text {
            tv.string = text
            tv.needsDisplay = true
        }
        tv.placeholder = placeholder
        tv.onSubmit = onSubmit
        tv.onEscape = onEscape
        tv.onPasteImage = onPasteImage

        let width = nsView.contentSize.width
        let height = max(68, nsView.contentSize.height)
        if width > 0,
           abs(tv.frame.width - width) > 0.5 || abs(tv.frame.height - height) > 0.5 {
            tv.frame = NSRect(x: 0, y: 0, width: width, height: height)
            tv.textContainer?.containerSize = NSSize(
                width: width,
                height: CGFloat.greatestFiniteMagnitude
            )
        }

        if context.coordinator.lastFocusToken != focusToken {
            context.coordinator.lastFocusToken = focusToken
            DispatchQueue.main.async { [weak tv] in
                guard let tv, let window = tv.window else { return }
                window.makeFirstResponder(tv)
            }
        }
    }

    static func dismantleNSView(_ nsView: NSScrollView, coordinator: Coordinator) {
        if let observer = coordinator.focusObserver {
            NotificationCenter.default.removeObserver(observer)
        }
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: ChineseIMETextView
        weak var textView: QMXTextView?
        var lastFocusToken: UUID = UUID()
        var focusObserver: NSObjectProtocol?

        init(_ parent: ChineseIMETextView) {
            self.parent = parent
        }

        func textDidChange(_ notification: Notification) {
            guard let tv = textView else { return }
            tv.needsDisplay = true
            tv.scrollRangeToVisible(tv.selectedRange())
            guard !tv.hasMarkedText() else { return }
            parent.text = tv.string
        }
    }
}

private final class QMXTextView: NSTextView {
    var onSubmit: (() -> Void)?
    var onEscape: (() -> Void)?
    var onPasteImage: ((Data) -> Void)?
    var placeholder: String = "" {
        didSet { needsDisplay = true }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        guard flags.contains(.command),
              let key = event.charactersIgnoringModifiers?.lowercased()
        else {
            return super.performKeyEquivalent(with: event)
        }
        switch key {
        case "c":
            copy(nil)
            return true
        case "v":
            paste(nil)
            return true
        case "x":
            cut(nil)
            return true
        case "a":
            selectAll(nil)
            return true
        case "z":
            if flags.contains(.shift) {
                undoManager?.redo()
            } else {
                undoManager?.undo()
            }
            return true
        default:
            return super.performKeyEquivalent(with: event)
        }
    }

    override func keyDown(with event: NSEvent) {
        if hasMarkedText() {
            super.keyDown(with: event)
            return
        }
        if event.keyCode == 53 { // Esc
            onEscape?()
            return
        }
        if (event.keyCode == 36 || event.keyCode == 76) && !event.modifierFlags.contains(.shift) {
            onSubmit?()
            return
        }
        super.keyDown(with: event)
        needsDisplay = true
    }

    override func didChangeText() {
        super.didChangeText()
        needsDisplay = true
        startCaretBlink()
    }

    override func layout() {
        super.layout()
        invalidateCaret()
    }

    private var caretTimer: Timer?
    private var caretVisible = false

    private var caretLineHeight: CGFloat {
        ceil((font ?? NSFont.systemFont(ofSize: 22)).boundingRectForFont.height)
    }

    /// AppKit's insertion rect for a multi-line composer can point at the
    /// first line (or above it). Locate the glyph at the caret and derive the
    /// line rect from the layout manager instead.
    private func caretRectInView() -> NSRect? {
        let origin = textContainerOrigin
        let lineHeight = caretLineHeight
        let length = textStorage?.length ?? 0
        let location = selectedRange().location
        var x = origin.x
        var y = origin.y
        var height = lineHeight

        if length > 0, location >= 0,
           let manager = layoutManager, let container = textContainer {
            if location < length {
                let glyph = manager.glyphIndexForCharacter(at: location)
                let rect = manager.boundingRect(
                    forGlyphRange: NSRange(location: glyph, length: 1),
                    in: container
                )
                x = origin.x + rect.minX
                y = origin.y + rect.minY
                height = max(rect.height, lineHeight)
            } else {
                let text = string as NSString
                if location > 0, text.character(at: location - 1) == 10 {
                    let extra = manager.extraLineFragmentRect
                    if extra.height > 0 {
                        y = origin.y + extra.minY
                        height = max(extra.height, lineHeight)
                    } else {
                        y = origin.y + manager.usedRect(for: container).maxY
                    }
                } else if location > 0 {
                    let glyph = manager.glyphIndexForCharacter(at: location - 1)
                    let rect = manager.boundingRect(
                        forGlyphRange: NSRange(location: glyph, length: 1),
                        in: container
                    )
                    x = origin.x + rect.maxX
                    y = origin.y + rect.minY
                    height = max(rect.height, lineHeight)
                }
            }
        }

        return NSRect(x: x - 1, y: y, width: 3, height: height)
    }

    private func invalidateCaret() {
        guard let rect = caretRectInView() else { return }
        setNeedsDisplay(rect.insetBy(dx: -4, dy: -1))
    }

    private func startCaretBlink() {
        caretTimer?.invalidate()
        caretVisible = true
        invalidateCaret()
        let timer = Timer(
            timeInterval: 0.5,
            repeats: true
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.blinkCaret()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        caretTimer = timer
    }

    private func stopCaretBlink() {
        caretTimer?.invalidate()
        caretTimer = nil
        caretVisible = false
        invalidateCaret()
    }

    private func blinkCaret() {
        caretVisible.toggle()
        invalidateCaret()
    }

    private var shouldDrawCaret: Bool {
        caretVisible
            && window?.isKeyWindow == true
            && selectedRange().length == 0
    }

    override func drawInsertionPoint(in rect: NSRect, color: NSColor, turnedOn flag: Bool) {
        // Custom caret is drawn in draw(_:) so it can be widened, snapped to
        // the text baseline and blinked independently of AppKit's 1pt bar.
    }

    override func becomeFirstResponder() -> Bool {
        let accepted = super.becomeFirstResponder()
        if accepted { startCaretBlink() }
        return accepted
    }

    override func resignFirstResponder() -> Bool {
        stopCaretBlink()
        return super.resignFirstResponder()
    }

    override func mouseDown(with event: NSEvent) {
        super.mouseDown(with: event)
        startCaretBlink()
    }

    override func setSelectedRange(
        _ charRange: NSRange,
        affinity: NSSelectionAffinity,
        stillSelecting stillSelectingFlag: Bool
    ) {
        super.setSelectedRange(charRange, affinity: affinity, stillSelecting: stillSelectingFlag)
        startCaretBlink()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window == nil {
            stopCaretBlink()
        } else {
            invalidateCaret()
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        if string.isEmpty, !placeholder.isEmpty {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: font ?? NSFont.systemFont(ofSize: 22),
                .foregroundColor: NSColor.tertiaryLabelColor
            ]
            // The text container inset is what centers an empty single-line
            // composer, so the placeholder shares the caret's baseline.
            (placeholder as NSString).draw(at: textContainerOrigin, withAttributes: attrs)
        }
        if shouldDrawCaret, let caret = caretRectInView() {
            NSColor.labelColor.setFill()
            NSBezierPath(roundedRect: caret, xRadius: 1, yRadius: 1).fill()
        }
    }

    override func paste(_ sender: Any?) {
        let pb = NSPasteboard.general
        if let img = NSImage(pasteboard: pb),
           let tiff = img.tiffRepresentation,
           let rep = NSBitmapImageRep(data: tiff),
           let png = rep.representation(using: .png, properties: [:]) {
            onPasteImage?(png)
            return
        }
        super.paste(sender)
        scrollRangeToVisible(selectedRange())
    }
}
