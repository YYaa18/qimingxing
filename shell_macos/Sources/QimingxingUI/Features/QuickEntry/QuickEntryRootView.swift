import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

enum QuickEntryPromoteMode: String, CaseIterable, Identifiable {
    case liveDoc = "文档"
    case newSheet = "新智能表"
    case appendSheet = "追加至现有表"

    var id: String { rawValue }
}

private enum QuickEntrySlashItem: Equatable, Identifiable {
    case quickCommand(PluginCommandItem)
    case skill(DiscoverableSkill)

    var id: String {
        switch self {
        case let .quickCommand(command): return "command:\(command.id)"
        case let .skill(skill): return "skill:\(skill.skillId)"
        }
    }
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
    var onDesiredHeightChange: (CGFloat, Bool) -> Void = { _, _ in }
    var previewShowModelDrawer: Bool = false
    var previewShowContextPicker: Bool = false
    var previewShowSkillDrawer: Bool = false
    var previewShowPromoteDrawer: Bool = false
    var previewShowFilesDrawer: Bool = false

    @AppStorage("qmx.answerFontSize") private var answerFontSize: Double = 15.5
    @AppStorage("qmx.answerMaxLines") private var answerMaxLines: Int = 30
    @State private var appeared = QMXTheme.isHeadlessDump
    @State private var answerContentHeight: CGFloat = 0
    @State private var cardsContentHeight: CGFloat = 0
    @State private var expandedPrompt = false
    @State private var answerRevealFinished = QMXTheme.isHeadlessDump
    @State private var caughtUpAnswerCount = -1
    @State private var copiedAnswer = false
    @State private var promotedAnswer = false
    @State private var answerRating: String?
    @State private var isDropTargeted = false

    // Structurally mutually exclusive drawer state
    @State private var activeDrawer: QuickEntryDrawer = .none
    @State private var showSourcesDrawer = false
    @State private var showEarlierTurnsDrawer = false
    @State private var isReasoningExpanded = false

    // Hover & focus states
    @State private var isAtButtonHovered = false
    @State private var isSkillButtonHovered = false
    @State private var isEscButtonHovered = false
    @State private var isOpenWorkspaceHovered = false
    @State private var isModelButtonHovered = false
    @State private var hoveredModelProfileName: String? = nil
    @State private var hoveredContextCandidateId: String? = nil
    @State private var hoveredSlashItemId: String? = nil
    @State private var hoveredDismissChipId: String? = nil

    // Files drawer state
    @State private var filesFilterQuery = ""

    private enum ContextPickerMode: String, CaseIterable {
        case assignWorker = "派给助手"
        case referenceResource = "引用资料"
    }

    // @ Resource & Worker picker state
    @State private var contextPickerMode: ContextPickerMode = .referenceResource
    @State private var contextPickerQuery = ""
    @State private var contextCategoryFilter = "all"
    @State private var contextCandidates: [QuickEntryContextCandidate] = []
    @State private var contextPickerLoading = false
    @State private var contextPickerSelectedIndex = 0
    @State private var contextPickerKeyMonitor: Any?
    @State private var paletteSearchFocusToken = UUID()
    @State private var isPaletteSearchFieldFocused = false

    // / Skill & 0-Token Quick Command drawer state
    @State private var skillQuery = ""
    @State private var skillCandidates: [DiscoverableSkill] = []
    @State private var pluginCommands: [PluginCommandItem] = []
    @State private var skillSelectedIndex = 0
    @State private var isLoadingSkills = false
    @State private var skillsLoadError: String? = nil

    // Promote drawer state
    @State private var promoteMode: QuickEntryPromoteMode = .liveDoc
    @State private var promoteTitle = ""
    @State private var promoteTargetSheet = ""
    @State private var promoteTargetColumns: [String] = []
    @State private var promoteTargetSchema: [[String: Any]] = []
    @State private var promoteTargetRevision = ""
    @State private var promoteBusy = false
    @State private var promoteNote = ""
    @State private var promoteNoteIsError = false

    // Turn & history state
    @State private var cachedLatestTurn: LiveTurn?
    @State private var turnStartedAt: Date?
    @State private var lastToolLabel: String = ""
    @State private var foldedStatusSummary: String?
    @State private var copiedEarlierTurnID: String? = nil
    @State private var isSyncingQuickEntryDraft = false
    @State private var recalledHistoryCursor: Int? = nil
    @State private var isApplyingHistoryRecall = false

    @StateObject private var scrollController = SmartAutoScrollController()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorScheme) private var colorScheme

    private var effectiveDrawer: QuickEntryDrawer {
        if activeDrawer != .none { return activeDrawer }
        if previewShowContextPicker { return .contextPicker }
        if previewShowSkillDrawer { return .skill }
        if previewShowModelDrawer { return .model }
        if previewShowPromoteDrawer { return .promote }
        if previewShowFilesDrawer { return .files }
        return .none
    }

    private var isContextPickerVisible: Bool { effectiveDrawer == .contextPicker }
    private var isSkillDrawerVisible: Bool { effectiveDrawer == .skill }
    private var isModelDrawerVisible: Bool { effectiveDrawer == .model && !brainClient.profiles.isEmpty }
    private var isPromoteDrawerVisible: Bool { effectiveDrawer == .promote }
    private var isFilesDrawerVisible: Bool { effectiveDrawer == .files && inputState.totalAttachedFileCount > 0 }

    // Keep the lifecycle modifiers in their original nesting order. These
    // opaque View boundaries keep older Swift compilers from inferring the
    // entire surface and all observer closures as one generic expression.
    var body: some View { panelWithDrawerObservers }

    private var panelContent: some View {
        ZStack {
            QMXTheme.surface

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
                    .transition(QMXMotion.drawerTransition(edge: .trailing, reduceMotion: reduceMotion))
                }
            }
            .animation(
                QMXMotion.animation(
                    inputState.isWorkspaceWingOpen ? .qmxGlide : .qmxExit,
                    reduceMotion: reduceMotion
                ),
                value: inputState.isWorkspaceWingOpen
            )
        }
    }

    private var panelChrome: some View {
        panelContent
            .frame(
                width: QuickEntryLayout.chatWidth + (inputState.isWorkspaceWingOpen ? QuickEntryLayout.wingWidth : 0)
            )
            .frame(maxHeight: .infinity)
            .clipShape(RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous))
            .overlay(alignment: .top) {
                if colorScheme == .dark {
                    LinearGradient(
                        colors: [QMXTheme.canvasTopHighlight, .clear],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .frame(height: 1.5)
                    .clipShape(RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous))
                    .allowsHitTesting(false)
                }
            }
            .overlay(HairlineBorderOverlay(cornerRadius: QMXTheme.commandRadius))
            .overlay(
                AmbientRimLight(
                    isActive: brainClient.isGenerating,
                    cornerRadius: QMXTheme.commandRadius
                )
            )
            .overlay {
                if isDropTargeted {
                    dropTargetOverlay
                }
            }
            .onDrop(of: [UTType.fileURL], isTargeted: $isDropTargeted) { providers in
                handleFileDrop(providers)
            }
            .ignoresSafeArea()
            .scaleEffect(appeared ? 1.0 : 0.96)
            .opacity(appeared ? 1.0 : 0.0)
    }

    private var panelWithConversationObservers: some View {
        panelChrome
            .onAppear { handleAppear() }
            .onDisappear { removeContextPickerKeyMonitor() }
            .onReceive(brainClient.$messages) { messages in
                cachedLatestTurn = ConversationTurnProjection.latestTurn(
                    from: messages,
                    workspaceStore: workspaceStore,
                    currentThreadId: brainClient.currentThreadId
                )
                if hasAnswer && foldedStatusSummary == nil, let started = turnStartedAt {
                    let elapsed = max(0.1, Date().timeIntervalSince(started))
                    let summary = brainClient.dispatchStatus.isEmpty
                        ? Self.completedStatusSummary(toolLabel: lastToolLabel, elapsedSec: elapsed)
                        : brainClient.dispatchStatus
                    if reduceMotion || QMXTheme.isHeadlessDump {
                        foldedStatusSummary = summary
                    } else {
                        withAnimation(.easeOut(duration: 0.16)) {
                            foldedStatusSummary = summary
                        }
                    }
                }
            }
            .onChange(of: workspaceStore.activeBrainThreadID) { _ in
                showEarlierTurnsDrawer = false
                isReasoningExpanded = false
                recalledHistoryCursor = nil
                cachedLatestTurn = ConversationTurnProjection.latestTurn(
                    from: brainClient.messages,
                    workspaceStore: workspaceStore,
                    currentThreadId: brainClient.currentThreadId
                )
                syncDraftFromKernel()
                onDesiredHeightChange(chatHeight, true)
            }
            .onReceive(brainClient.$currentThreadId) { _ in
                cachedLatestTurn = ConversationTurnProjection.latestTurn(
                    from: brainClient.messages,
                    workspaceStore: workspaceStore,
                    currentThreadId: brainClient.currentThreadId
                )
            }
            .onChange(of: workspaceStore.items) { _ in
                cachedLatestTurn = ConversationTurnProjection.latestTurn(
                    from: brainClient.messages,
                    workspaceStore: workspaceStore,
                    currentThreadId: brainClient.currentThreadId
                )
            }
            .onChange(of: workspaceStore.composerDrafts) { _ in
                syncDraftFromKernel()
            }
    }

    private var panelWithSizingObservers: some View {
        panelWithConversationObservers
            .onChange(of: brainClient.dispatchStatus) { status in
                if !status.isEmpty, foldedStatusSummary != nil {
                    foldedStatusSummary = status
                }
            }
            .onChange(of: brainClient.toolStatusText) { newStatus in
                let trimmed = newStatus.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty {
                    lastToolLabel = trimmed
                }
            }
            .onChange(of: chatHeight) { height in
                onDesiredHeightChange(height, !brainClient.isGenerating && answerRevealFinished)
            }
            .onChange(of: cardsContentHeight) { _ in
                if !brainClient.isGenerating {
                    onDesiredHeightChange(chatHeight, true)
                }
            }
            .onChange(of: brainClient.isGenerating) { generating in
                if generating {
                    answerRevealFinished = QMXTheme.isHeadlessDump
                    caughtUpAnswerCount = -1
                    if turnStartedAt == nil {
                        turnStartedAt = Date()
                    }
                    if !hasAnswer {
                        foldedStatusSummary = nil
                    }
                    onDesiredHeightChange(chatHeight, false)
                } else {
                    inputState.focusRequestToken = UUID()
                }
                if !inputState.isExpanded {
                    onDesiredHeightChange(QuickEntryLayout.idleHeight, true)
                } else if reduceMotion || QMXTheme.isHeadlessDump {
                    answerRevealFinished = true
                    onDesiredHeightChange(chatHeight, !generating)
                } else {
                    completeRevealIfReady()
                }
            }
            .onChange(of: inputState.isExpanded) { expanded in
                if !expanded {
                    turnStartedAt = nil
                    lastToolLabel = ""
                    foldedStatusSummary = nil
                    isReasoningExpanded = false
                    onDesiredHeightChange(QuickEntryLayout.idleHeight, true)
                }
            }
    }

    private var panelWithDraftObservers: some View {
        panelWithSizingObservers
            .onChange(of: inputState.layoutToken) { _ in
                onDesiredHeightChange(chatHeight, false)
            }
            .onChange(of: latestTurn?.id) { _ in
                expandedPrompt = false
                answerContentHeight = 0
                cardsContentHeight = 0
                answerRevealFinished = reduceMotion || QMXTheme.isHeadlessDump
                caughtUpAnswerCount = -1
                copiedAnswer = false
                promotedAnswer = false
                showSourcesDrawer = false
                isReasoningExpanded = false
                answerRating = nil
                turnStartedAt = brainClient.isGenerating ? Date() : nil
                lastToolLabel = ""
                foldedStatusSummary = nil
                scrollController.resetForNewTurn()
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: answerFontSize) { _ in
                answerContentHeight = 0
                cardsContentHeight = 0
            }
            .onChange(of: inputState.text) { _ in
                if !isApplyingHistoryRecall {
                    recalledHistoryCursor = nil
                }
                persistDraftToKernel()
                onDesiredHeightChange(chatHeight, false)
            }
            .onChange(of: inputState.stagedAttachments) { _ in
                if inputState.totalAttachedFileCount == 0 && activeDrawer == .files {
                    activeDrawer = .none
                }
                persistDraftToKernel()
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: inputState.contextRefs) { _ in
                persistDraftToKernel()
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: inputState.selectedSkillIDs) { _ in
                persistDraftToKernel()
                onDesiredHeightChange(chatHeight, true)
            }
    }

    private var panelWithDrawerObservers: some View {
        panelWithDraftObservers
            .onChange(of: activeDrawer) { nextDrawer in
                let isPalette = nextDrawer == .skill || nextDrawer == .contextPicker
                inputState.isPaletteDrawerOpen = isPalette
                if !isPalette { removeContextPickerKeyMonitor() }
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: showSourcesDrawer) { _ in
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: showEarlierTurnsDrawer) { _ in
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: isReasoningExpanded) { _ in
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: inputState.linkedLiveDoc) { _ in
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: inputState.uploadingNames.count) { _ in
                onDesiredHeightChange(chatHeight, true)
            }
            .onChange(of: brainClient.errorBannerText) { _ in
                onDesiredHeightChange(chatHeight, true)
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

    // MARK: - Lifecycle & Drop

    private func handleAppear() {
        seedPreviewFixturesIfNeeded()
        cachedLatestTurn = ConversationTurnProjection.latestTurn(
            from: brainClient.messages,
            workspaceStore: workspaceStore,
            currentThreadId: brainClient.currentThreadId
        )
        syncDraftFromKernel()
        if reduceMotion {
            appeared = true
        } else {
            withAnimation(.qmxGlide) {
                appeared = true
            }
        }
        if reduceMotion || QMXTheme.isHeadlessDump {
            answerRevealFinished = true
        }
        onDesiredHeightChange(chatHeight, false)
    }

    private func seedPreviewFixturesIfNeeded() {
        if previewShowContextPicker && contextCandidates.isEmpty {
            contextCandidates = [
                QuickEntryContextCandidate(
                    kind: "worker",
                    ref: "doc_secretary",
                    title: "办公文档秘书",
                    subtitle: "专职助手 · @文档秘书",
                    revision: nil
                ),
                QuickEntryContextCandidate(
                    kind: "live_sheet",
                    ref: "sheets/projects.qtable.json",
                    title: "Q4 渠道投放台账",
                    subtitle: "智能表 · 42 行 · 9 列",
                    revision: "abc123def456"
                ),
                QuickEntryContextCandidate(
                    kind: "live_sheet",
                    ref: "sheets/procurement.qtable.json",
                    title: "11月采购与合同台账",
                    subtitle: "智能表 · 18 行 · 7 列",
                    revision: "def456abc123"
                ),
                QuickEntryContextCandidate(
                    kind: "live_doc",
                    ref: "docs/q4-channel-review.md",
                    title: "Q4 渠道复盘",
                    subtitle: "文档 · AI 产出",
                    revision: nil
                ),
                QuickEntryContextCandidate(
                    kind: "topic",
                    ref: "topics/procurement-compliance.md",
                    title: "采购合规与法务风控",
                    subtitle: "主题库 · 12 个双链",
                    revision: nil
                ),
            ]
        }
        if previewShowSkillDrawer && skillCandidates.isEmpty && pluginCommands.isEmpty {
            pluginCommands = [
                PluginCommandItem(
                    name: "daily-brief",
                    description: "汇总今日日程、待办与关键信号",
                    inputHint: "[日期]",
                    pluginId: "feishu-suite",
                    core: false
                ),
                PluginCommandItem(
                    name: "port-scan",
                    description: "检查本机监听端口与占用进程",
                    inputHint: "<端口号>",
                    pluginId: "dev-tools",
                    core: false
                ),
            ]
            skillCandidates = [
                DiscoverableSkill(
                    skillId: "code-review",
                    name: "code-review",
                    description: "按团队规范与变更目标双轴审查代码",
                    source: "managed",
                    readOnly: false,
                    userInvocable: true,
                    argumentHint: "",
                    compatibility: "",
                    fingerprint: "fp1",
                    kind: "procedure",
                    status: "active",
                    integrityOK: true,
                    securityRiskLevel: "low",
                    securityBlocked: false,
                    path: ""
                ),
                DiscoverableSkill(
                    skillId: "weekly-synthesis",
                    name: "周报提炼",
                    description: "从多轮对话和智能表提炼结构化进展",
                    source: "learned",
                    readOnly: false,
                    userInvocable: true,
                    argumentHint: "",
                    compatibility: "",
                    fingerprint: "fp2",
                    kind: "procedure",
                    status: "active",
                    integrityOK: true,
                    securityRiskLevel: "low",
                    securityBlocked: false,
                    path: ""
                ),
                DiscoverableSkill(
                    skillId: "design-critique",
                    name: "design-critique",
                    description: "审视排版、对比度与交互状态一致性",
                    source: "claude",
                    readOnly: true,
                    userInvocable: true,
                    argumentHint: "",
                    compatibility: "",
                    fingerprint: "fp3",
                    kind: "procedure",
                    status: "active",
                    integrityOK: true,
                    securityRiskLevel: "low",
                    securityBlocked: false,
                    path: ""
                ),
            ]
        }
        if previewShowPromoteDrawer && promoteTitle.isEmpty {
            promoteMode = .newSheet
            promoteTitle = "端口检查结果"
        }
    }

    private var dropTargetOverlay: some View {
        ZStack {
            RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                .fill(QMXTheme.accent.opacity(0.06))
            RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                .strokeBorder(QMXTheme.accent.opacity(0.75), lineWidth: 1.5)
            VStack(spacing: QMXSpacing.xs) {
                Image(systemName: "arrow.down.doc")
                    .font(QMXTypography.pageTitle)
                Text("松开以添加 PDF / 表格 / 文档")
                    .font(QMXTypography.label)
            }
            .foregroundStyle(QMXTheme.accent)
            .padding(.horizontal, QMXSpacing.md)
            .padding(.vertical, QMXSpacing.ms)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .fill(QMXTheme.surfaceRaised.opacity(0.96))
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
        }
        .allowsHitTesting(false)
    }

    private func handleFileDrop(_ providers: [NSItemProvider]) -> Bool {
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
                    let name = url.lastPathComponent
                    inputState.uploadingNames.append(name)
                    if let attachment = await brainClient.uploadArtifact(fileURL: url) {
                        inputState.stagedAttachments.append(attachment)
                    }
                    inputState.uploadingNames.removeAll { $0 == name }
                }
            }
        }
        return true
    }

    // MARK: - Main Column

    private var chatColumn: some View {
        VStack(spacing: 0) {
            inputRow
                .layoutPriority(2)

            if contextStripHeight > 0 {
                Divider().opacity(0.55)
                silentContextStrip
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if isFilesDrawerVisible {
                Divider().opacity(0.55)
                filesManagementDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if isContextPickerVisible {
                Divider().opacity(0.55)
                contextPickerDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if isSkillDrawerVisible {
                Divider().opacity(0.55)
                skillDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if errorBannerHeight > 0 {
                errorBanner
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if inputState.isExpanded {
                Divider().opacity(0.55)
                liveStage
                    .frame(minHeight: 0, maxHeight: .infinity, alignment: .topLeading)
                    .clipped()
                    .layoutPriority(0)
                    .transition(
                        reduceMotion
                            ? .opacity
                            : .asymmetric(insertion: .opacity.combined(with: .offset(y: 4)), removal: .opacity)
                    )
            } else {
                Spacer(minLength: 0)
            }

            if isPromoteDrawerVisible {
                Divider().opacity(0.55)
                promoteDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .bottom, reduceMotion: reduceMotion))
            }

            if isModelDrawerVisible {
                Divider().opacity(0.55)
                modelPickerDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .bottom, reduceMotion: reduceMotion))
            }

            Divider().opacity(0.55)
            footer
                .background(QMXTheme.listSurface)
                .layoutPriority(2)
        }
        .frame(width: QuickEntryLayout.chatWidth)
        .frame(maxHeight: .infinity, alignment: .top)
        // Only the controller holds a streaming peak. Draft and chrome changes
        // rebase it even while the model is still producing the answer.
        .onChange(of: inputExtraHeight) { _ in onDesiredHeightChange(chatHeight, true) }
        .onChange(of: expandedPrompt) { _ in onDesiredHeightChange(chatHeight, true) }
    }

    // MARK: - Input Row (Unified 20pt Chrome Rail + Optically Centered 17pt Input)

    private var inputRow: some View {
        let isPaletteLocked = isSkillDrawerVisible || isContextPickerVisible
        return HStack(alignment: .top, spacing: QMXSpacing.ms) {
            MorningStarMark(
                size: 19,
                color: brainClient.isGenerating
                    ? QMXTheme.accent
                    : (isPaletteLocked ? QMXTheme.textTertiary : QMXTheme.textPrimary)
            )
            .padding(.top, 24.5)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.2), value: brainClient.isGenerating)

            ChineseIMETextView(
                text: $inputState.text,
                focusToken: inputState.focusRequestToken,
                fontSize: 17,
                placeholder: isPaletteLocked
                    ? "正在搜索，点此继续编辑草稿…"
                    : "问启明星任何问题；@ 引用资料，/ 使用技能…",
                isInputLocked: isPaletteLocked,
                onSubmit: { submitMessage() },
                onEscape: { handleEscapeAction() },
                onKeyCommand: { key in handleInputKeyCommand(key) },
                onExplicitPaletteTrigger: { mode in
                    switch mode {
                    case .resourceMention:
                        openContextPicker(query: "")
                    case .skillInvocation:
                        openSkillDrawer(query: "")
                    }
                },
                onLockedClick: {
                    closeActiveDrawer(restoreInputFocus: true)
                },
                onPasteImage: { data in
                    Task { await uploadPastedImage(data) }
                }
            )
            .frame(
                maxWidth: .infinity,
                minHeight: QuickEntryLayout.inputHeight + inputExtraHeight,
                maxHeight: QuickEntryLayout.inputHeight + inputExtraHeight
            )

            HStack(spacing: 6) {
                inputTriggerPill(
                    symbol: "@",
                    count: inputState.contextRefs.count + (inputState.targetWorkerSlug != nil ? 1 : 0),
                    isActive: isContextPickerVisible,
                    isHovered: isAtButtonHovered,
                    help: "派给专职助手或引用工作区资料 (@)"
                ) {
                    if isContextPickerVisible { closeActiveDrawer() } else { openContextPicker() }
                }
                .onHover { isAtButtonHovered = $0 }

                inputTriggerPill(
                    symbol: "/",
                    count: inputState.selectedSkillIDs.count,
                    isActive: isSkillDrawerVisible,
                    isHovered: isSkillButtonHovered,
                    help: "运行快捷指令或挂载技能 (/)"
                ) {
                    if isSkillDrawerVisible { closeActiveDrawer() } else { openSkillDrawer() }
                }
                .onHover { isSkillButtonHovered = $0 }

                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(width: 0.5, height: 14)
                    .padding(.horizontal, 2)

                Button(action: handleEscapeAction) {
                    Text("esc")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(isEscButtonHovered ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(isEscButtonHovered ? QMXTheme.quickEntryPillFill : .clear)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                        )
                        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
                .buttonStyle(.plain)
                .onHover { isEscButtonHovered = $0 }
                .accessibilityLabel("关闭面板或收起抽屉")
                .help("关闭当前面板或收起抽屉 (Esc)")
            }
            .padding(.top, 21)
        }
        .padding(.horizontal, QuickEntryLayout.chromeInset)
        .frame(height: QuickEntryLayout.inputHeight + inputExtraHeight)
        .background(isPaletteLocked ? QMXTheme.quickEntryStripSurface : Color.clear)
        .overlay(alignment: .bottom) {
            if isPaletteLocked {
                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(height: 0.5)
            }
        }
    }

    private func inputTriggerPill(
        symbol: String,
        count: Int,
        isActive: Bool,
        isHovered: Bool,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        let hasCount = count > 0
        let fg: Color = {
            if isActive { return QMXTheme.accent }
            if hasCount { return QMXTheme.textPrimary }
            return isHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary
        }()
        let bg: Color = {
            if isActive { return QMXTheme.accentSoft }
            if hasCount { return QMXTheme.quickEntryPillFill }
            return isHovered ? QMXTheme.quickEntryPillFill : QMXTheme.quickEntryKeycapFill
        }()
        return Button(action: action) {
            HStack(spacing: QMXSpacing.xs) {
                Text(symbol)
                    .font(QMXTypography.monoLabel)
                    .fontWeight(.semibold)
                if hasCount {
                    Text("\(count)")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(isActive ? QMXTheme.accent : QMXTheme.textSecondary)
                        .monospacedDigit()
                }
            }
            .foregroundStyle(fg)
            .padding(.horizontal, hasCount ? 8 : 0)
            .frame(minWidth: 28, minHeight: 26, maxHeight: 26)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(bg)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(isActive ? QMXTheme.accent.opacity(0.30) : QMXTheme.hairline, lineWidth: 0.5)
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private func handleEscapeAction() {
        let action = QuickEntryLayout.resolveEscapeAction(
            activeDrawer: activeDrawer,
            showSourcesDrawer: showSourcesDrawer,
            showEarlierTurnsDrawer: showEarlierTurnsDrawer,
            isWorkspaceWingOpen: inputState.isWorkspaceWingOpen
        )
        switch action {
        case .closeDrawer:
            closeActiveDrawer()
        case .closeSources:
            withAnimation(QMXMotion.animation(.qmxExit, reduceMotion: reduceMotion)) {
                showSourcesDrawer = false
            }
        case .closeEarlierTurns:
            withAnimation(QMXMotion.animation(.qmxExit, reduceMotion: reduceMotion)) {
                showEarlierTurnsDrawer = false
            }
        case .closeWing:
            onCloseWing()
        case .closePanel:
            onClose()
        }
    }

    private func closeActiveDrawer(restoreInputFocus: Bool = true) {
        let wasPalette = activeDrawer == .contextPicker || activeDrawer == .skill
        removeContextPickerKeyMonitor()
        withAnimation(QMXMotion.animation(.qmxExit, reduceMotion: reduceMotion)) {
            activeDrawer = .none
        }
        isPaletteSearchFieldFocused = false
        inputState.isPaletteDrawerOpen = false
        if wasPalette || restoreInputFocus {
            NSApp.keyWindow?.makeFirstResponder(nil)
            inputState.focusRequestToken = UUID()
        }
        onDesiredHeightChange(chatHeight, true)
    }

    // MARK: - Unified Single-Row Context Strip (Zero Dead-Space Gap)

    private var contextStripHeight: CGFloat {
        inputState.hasVisibleContextStrip ? QuickEntryLayout.contextStripHeight : 0
    }

    private var resolvedWorkerDisplayName: String? {
        guard let slug = inputState.targetWorkerSlug, !slug.isEmpty else { return nil }
        if let explicit = inputState.targetWorkerDisplayName, !explicit.isEmpty {
            return explicit
        }
        if let matched = contextCandidates.first(where: { $0.kind == "worker" && $0.ref == slug }) {
            return matched.title
        }
        return slug
    }

    private var silentContextStrip: some View {
        HStack(spacing: QMXSpacing.sm) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    if let workerName = resolvedWorkerDisplayName {
                        contextChip(
                            id: "worker:\(workerName)",
                            icon: "person.crop.circle.badge.checkmark",
                            iconColor: QMXTheme.accent,
                            label: "派给 · \(workerName)",
                            fill: QMXTheme.accentSoft,
                            border: QMXTheme.accent.opacity(0.22),
                            dismissHelp: "取消指派\(workerName)",
                            dismissAccessibilityLabel: "取消指派\(workerName)"
                        ) {
                            removeInsertedWorkerMention()
                            inputState.targetWorkerSlug = nil
                            inputState.targetWorkerDisplayName = nil
                            inputState.suppressWorkerMentionFallback = true
                            onDesiredHeightChange(chatHeight, true)
                        }
                    }

                    ForEach(inputState.selectedSkillIDs, id: \.self) { skillID in
                        let name = skillCandidates.first { $0.skillId == skillID }?.name ?? skillID
                        contextChip(
                            id: "skill:\(skillID)",
                            icon: "sparkles",
                            iconColor: QMXTheme.accent,
                            label: "/ \(name)",
                            fill: QMXTheme.accentSoft,
                            border: QMXTheme.accent.opacity(0.20),
                            dismissHelp: "移除技能 \(name)"
                        ) {
                            inputState.selectedSkillIDs.removeAll { $0 == skillID }
                            onDesiredHeightChange(chatHeight, true)
                        }
                    }

                    ForEach(inputState.contextRefs) { ref in
                        contextChip(
                            id: "ref:\(ref.id)",
                            icon: contextKindIcon(ref.kind),
                            iconColor: contextKindColor(ref.kind),
                            label: "@ \(ref.displayLabel)",
                            fill: QMXTheme.quickEntryPillFill,
                            border: QMXTheme.hairline,
                            dismissHelp: "移除 @ \(ref.displayLabel)",
                            onTapBody: {
                                if isContextPickerVisible {
                                    closeActiveDrawer()
                                } else {
                                    openContextPicker()
                                }
                            },
                            onDismiss: {
                                removeContextRef(ref)
                            }
                        )
                    }

                    if let doc = inputState.linkedLiveDoc {
                        contextChip(
                            id: "doc:\(doc.path)",
                            icon: "doc.text",
                            iconColor: QMXTheme.spaceDocs,
                            label: doc.summaryLabel,
                            fill: QMXTheme.accentSoft,
                            border: QMXTheme.accent.opacity(0.18),
                            dismissHelp: "取消关联当前文档"
                        ) {
                            inputState.linkedLiveDoc = nil
                            onDesiredHeightChange(chatHeight, true)
                        }
                    } else if let sel = inputState.capturedSelection {
                        contextChip(
                            id: "selection",
                            icon: "text.cursor",
                            iconColor: QMXTheme.accent,
                            label: sel.summaryLabel,
                            fill: QMXTheme.quickEntryPillFill,
                            border: QMXTheme.hairline,
                            dismissHelp: "取消引用选区"
                        ) {
                            inputState.capturedSelection = nil
                            onDesiredHeightChange(chatHeight, true)
                        }
                    } else if inputState.showsInsertChip {
                        contextChip(
                            id: "insert",
                            icon: "text.insert",
                            iconColor: QMXTheme.accent,
                            label: "\(inputState.sourceContext?.appName ?? "当前应用") · 光标插入",
                            fill: QMXTheme.quickEntryPillFill,
                            border: QMXTheme.hairline,
                            dismissHelp: "取消插入模式"
                        ) {
                            resetActiveTurnContext()
                            onDesiredHeightChange(chatHeight, true)
                        }
                    } else if inputState.totalAttachedFileCount > 0
                                && resolvedWorkerDisplayName == nil
                                && inputState.selectedSkillIDs.isEmpty
                                && inputState.contextRefs.isEmpty {
                        HStack(spacing: 6) {
                            if inputState.isUploadingAttachments {
                                QMXRingSpinner(size: 11, lineWidth: 1.5, color: QMXTheme.accent)
                            } else {
                                Image(systemName: "paperclip")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.accent)
                            }
                            Text(inputState.attachmentContextSummary)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textSecondary)
                                .lineLimit(1)
                        }
                    }
                }
                .padding(.trailing, 16)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .mask(
                HStack(spacing: 0) {
                    Rectangle().fill(Color.black)
                    LinearGradient(colors: [.black, .clear], startPoint: .leading, endPoint: .trailing)
                        .frame(width: 14)
                }
            )

            if inputState.totalAttachedFileCount > 0 {
                Button {
                    let opening = activeDrawer != .files
                    withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
                        activeDrawer = opening ? .files : .none
                    }
                } label: {
                    HStack(spacing: 5) {
                        if inputState.isUploadingAttachments {
                            QMXRingSpinner(size: 11, lineWidth: 1.5, color: isFilesDrawerVisible ? QMXTheme.primaryText : QMXTheme.accent)
                        } else {
                            Image(systemName: "paperclip")
                                .font(QMXTypography.caption)
                        }
                        Text(inputState.attachmentButtonBadge)
                            .font(QMXTypography.monoLabel)
                            .monospacedDigit()
                        Image(systemName: isFilesDrawerVisible ? "chevron.up" : "chevron.down")
                            .font(QMXTypography.caption)
                    }
                    .foregroundStyle(isFilesDrawerVisible ? QMXTheme.primaryText : QMXTheme.accent)
                    .padding(.horizontal, QMXSpacing.sm)
                    .frame(height: 24)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(isFilesDrawerVisible ? QMXTheme.accent : QMXTheme.accentSoft)
                    )
                }
                .buttonStyle(.plain)
                .help("展开/收起已附加文件")
            }

            if let mode = inputState.activeTurnMode {
                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(width: 0.5, height: 12)
                Button {
                    resetActiveTurnContext()
                } label: {
                    Text("\(mode.label)模式")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .help("点击重置当前模式上下文")
            }
        }
        .padding(.horizontal, QuickEntryLayout.chromeInset)
        .frame(height: QuickEntryLayout.contextStripHeight)
        .background(QMXTheme.quickEntryStripSurface)
    }

    private func contextChip(
        id: String,
        icon: String,
        iconColor: Color,
        label: String,
        fill: Color,
        border: Color,
        dismissHelp: String,
        dismissAccessibilityLabel: String? = nil,
        onTapBody: (() -> Void)? = nil,
        onDismiss: @escaping () -> Void
    ) -> some View {
        let dismissHovered = hoveredDismissChipId == id
        return HStack(spacing: 5) {
            Group {
                if let onTapBody {
                    Button(action: onTapBody) {
                        HStack(spacing: 5) {
                            Image(systemName: icon)
                                .font(QMXTypography.caption)
                                .foregroundStyle(iconColor)
                            Text(label)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(1)
                        }
                    }
                    .buttonStyle(.plain)
                } else {
                    HStack(spacing: 5) {
                        Image(systemName: icon)
                            .font(QMXTypography.caption)
                            .foregroundStyle(iconColor)
                        Text(label)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                    }
                }
            }

            Button(action: onDismiss) {
                Image(systemName: "xmark")
                    .font(QMXTypography.caption)
                    .foregroundStyle(dismissHovered ? QMXTheme.textPrimary : QMXTheme.textTertiary)
                    .frame(width: 16, height: 16)
                    .background(
                        Circle()
                            .fill(dismissHovered ? QMXTheme.quickEntryRowHover : .clear)
                    )
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .onHover { hoveredDismissChipId = $0 ? id : (hoveredDismissChipId == id ? nil : hoveredDismissChipId) }
            .accessibilityLabel(dismissAccessibilityLabel ?? dismissHelp)
            .help(dismissHelp)
        }
        .padding(.leading, 8)
        .padding(.trailing, 5)
        .frame(height: 24)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(fill)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(border, lineWidth: 0.5)
        )
    }

    // MARK: - / Skill & 0-Token Plugin Command Drawer

    private var filteredSkills: [DiscoverableSkill] {
        ComposerPaletteModel.skills(skillCandidates, query: skillQuery)
    }

    private var orderedSkills: [DiscoverableSkill] {
        ComposerPaletteModel.orderedSkills(filteredSkills)
    }

    private var hasCompactableConversationHistory: Bool {
        !earlierTurnsInCurrentThread.isEmpty || latestTurn != nil
    }

    private var filteredBuiltinCommands: [PluginCommandItem] {
        let base = ComposerPaletteModel.builtinCommands(pluginCommands, query: skillQuery)
        guard !hasCompactableConversationHistory else { return base }
        // In 0-token / empty conversations, demote /compact below immediately useful commands.
        return base.sorted { lhs, rhs in
            let lhsCompact = lhs.name.lowercased() == "compact"
            let rhsCompact = rhs.name.lowercased() == "compact"
            if lhsCompact != rhsCompact { return !lhsCompact }
            return lhs.name.lowercased() < rhs.name.lowercased()
        }
    }

    private var filteredPluginCommands: [PluginCommandItem] {
        ComposerPaletteModel.pluginCommands(pluginCommands, query: skillQuery)
    }

    private var orderedSlashItems: [QuickEntrySlashItem] {
        filteredBuiltinCommands.map { .quickCommand($0) }
            + filteredPluginCommands.map { .quickCommand($0) }
            + orderedSkills.map { .skill($0) }
    }

    private var skillDrawer: some View {
        let builtins = filteredBuiltinCommands
        let commands = filteredPluginCommands
        let groups = ComposerPaletteModel.skillGroups(filteredSkills)
        let highlightedID = orderedSlashItems.indices.contains(skillSelectedIndex)
            ? orderedSlashItems[skillSelectedIndex].id
            : nil

        let slashHint = orderedSlashItems.isEmpty && !isLoadingSkills && skillsLoadError == nil
            ? "修改关键词 · Esc 关闭"
            : "↑↓ 选择 · ↵ 插入或挂载 · 已选 \(inputState.selectedSkillIDs.count)"

        return VStack(spacing: 0) {
            drawerHeader(
                icon: "sparkles",
                title: "/ 命令与技能",
                hint: slashHint,
                trailingAction: {
                    Button {
                        Task { await loadSkills(forceRefresh: true) }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(width: 22, height: 22)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("刷新命令与技能列表")
                },
                onClose: { closeActiveDrawer() }
            )

            paletteSearchField(
                placeholder: "搜索内置命令、插件指令或技能（如 插件 /plugins）…",
                text: $skillQuery,
                onSubmit: { acceptHighlightedSlashItem() }
            )
            .onChange(of: skillQuery) { _ in skillSelectedIndex = 0 }

            if isLoadingSkills {
                ProgressView()
                    .controlSize(.small)
                    .padding(.vertical, QMXSpacing.lg)
                Spacer(minLength: 0)
            } else if builtins.isEmpty && commands.isEmpty && groups.isEmpty {
                if let errorMessage = skillsLoadError {
                    VStack(spacing: QMXSpacing.sm) {
                        Text(errorMessage)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.danger)
                            .multilineTextAlignment(.center)
                        Button("重试刷新") {
                            Task { await loadSkills(forceRefresh: true) }
                        }
                        .buttonStyle(.qmxSecondary)
                    }
                    .padding(.vertical, QMXSpacing.lg)
                    .padding(.horizontal, QuickEntryLayout.chromeInset)
                    Spacer(minLength: 0)
                } else {
                    Text("没有匹配的内置命令、插件指令或技能")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.vertical, QMXSpacing.lg)
                    Spacer(minLength: 0)
                }
            } else {
                if let errorMessage = skillsLoadError {
                    HStack(spacing: QMXSpacing.sm) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.warning)
                        Text(errorMessage)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(1)
                        Spacer(minLength: 0)
                        Button("重试") {
                            Task { await loadSkills(forceRefresh: true) }
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.accent)
                    }
                    .padding(.horizontal, QuickEntryLayout.chromeInset)
                    .padding(.bottom, QMXSpacing.xs)
                }
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 2) {
                            if !builtins.isEmpty {
                                drawerSectionLabel(ComposerPaletteModel.builtinCommandGroupTitle)
                                ForEach(builtins) { command in
                                    let rowID = QuickEntrySlashItem.quickCommand(command).id
                                    pluginCommandRow(command, isHighlighted: highlightedID == rowID)
                                        .id(rowID)
                                }
                            }

                            if !commands.isEmpty {
                                drawerSectionLabel(ComposerPaletteModel.pluginCommandGroupTitle)
                                ForEach(commands) { command in
                                    let rowID = QuickEntrySlashItem.quickCommand(command).id
                                    pluginCommandRow(command, isHighlighted: highlightedID == rowID)
                                        .id(rowID)
                                }
                            }

                            ForEach(groups, id: \.source) { group in
                                drawerSectionLabel(group.source)
                                ForEach(group.items) { skill in
                                    let rowID = QuickEntrySlashItem.skill(skill).id
                                    skillDrawerRow(skill, isHighlighted: highlightedID == rowID)
                                        .id(rowID)
                                }
                            }
                        }
                        .padding(.horizontal, QuickEntryLayout.chromeInset)
                        .padding(.bottom, QMXSpacing.sm)
                    }
                    .frame(maxHeight: 184)
                    .onChange(of: skillSelectedIndex) { _ in
                        if let highlightedID {
                            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.12)) {
                                proxy.scrollTo(highlightedID, anchor: .center)
                            }
                        }
                    }
                }
                .overlay(alignment: .bottom) {
                    if orderedSlashItems.count > 4 {
                        drawerBottomFade(color: QMXTheme.quickEntryStripSurface)
                    }
                }
            }
        }
        .background(QMXTheme.quickEntryStripSurface)
        .onDisappear {
            hoveredSlashItemId = nil
        }
    }

    private func pluginCommandRow(_ command: PluginCommandItem, isHighlighted: Bool) -> some View {
        let rowID = QuickEntrySlashItem.quickCommand(command).id
        let isHovered = hoveredSlashItemId == rowID
        let isEmptyCompact = command.core && command.name.lowercased() == "compact" && !hasCompactableConversationHistory
        return Button {
            acceptPluginCommand(command)
        } label: {
            HStack(spacing: QMXSpacing.sm) {
                Image(systemName: command.core ? "terminal" : "bolt.fill")
                    .font(QMXTypography.caption)
                    .foregroundStyle(isEmptyCompact ? QMXTheme.textTertiary : (command.core ? QMXTheme.accent : QMXTheme.warning))
                    .frame(width: 16)

                Text(command.invocationText)
                    .font(QMXTypography.bodyMono)
                    .fontWeight(.medium)
                    .foregroundStyle(isEmptyCompact ? QMXTheme.textSecondary : QMXTheme.textPrimary)
                    .lineLimit(1)
                    .layoutPriority(1)

                Text(
                    isEmptyCompact
                        ? "当前无对话历史可压缩（0 Token）"
                        : (command.description.isEmpty ? (command.core ? "系统内置命令" : "插件 \(command.pluginId ?? "")") : command.description)
                )
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)

                Spacer(minLength: QMXSpacing.sm)

                if !command.inputHint.isEmpty {
                    Text(command.inputHint)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }

                Text(isEmptyCompact ? "暂无历史" : (command.core ? "内置" : "即时"))
                    .font(QMXTypography.caption)
                    .foregroundStyle(isEmptyCompact ? QMXTheme.textTertiary : (command.core ? QMXTheme.textSecondary : QMXTheme.success))

                if isHighlighted {
                    returnKeycap
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 36)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill((isHighlighted || isHovered) ? QMXTheme.quickEntryRowHover : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            if inside {
                hoveredSlashItemId = rowID
            } else if hoveredSlashItemId == rowID {
                hoveredSlashItemId = nil
            }
        }
    }

    private func skillDrawerRow(_ skill: DiscoverableSkill, isHighlighted: Bool) -> some View {
        let rowID = QuickEntrySlashItem.skill(skill).id
        let selected = inputState.selectedSkillIDs.contains(skill.skillId)
        let isHovered = hoveredSlashItemId == rowID
        return Button {
            toggleSkill(skill)
        } label: {
            HStack(spacing: QMXSpacing.sm) {
                Image(systemName: "sparkles")
                    .font(QMXTypography.caption)
                    .foregroundStyle(selected || isHighlighted ? QMXTheme.accent : QMXTheme.textTertiary)
                    .frame(width: 16)

                Text(skill.name)
                    .font(QMXTypography.body)
                    .fontWeight(selected ? .medium : .regular)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .layoutPriority(1)

                Text(skill.displayDescription)
                    .font(QMXTypography.caption)
                    .foregroundStyle(selected ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                    .lineLimit(1)

                if skill.readOnly {
                    Text("只读")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }

                Spacer(minLength: QMXSpacing.sm)

                HStack(spacing: 6) {
                    if selected {
                        Image(systemName: "checkmark")
                            .font(QMXTypography.caption)
                            .fontWeight(.semibold)
                            .foregroundStyle(QMXTheme.accent)
                    }
                    if isHighlighted {
                        returnKeycap
                    }
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 36)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(
                        selected
                            ? QMXTheme.quickEntryRowSelected
                            : ((isHighlighted || isHovered) ? QMXTheme.quickEntryRowHover : .clear)
                    )
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.5)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            if inside {
                hoveredSlashItemId = rowID
            } else if hoveredSlashItemId == rowID {
                hoveredSlashItemId = nil
            }
        }
    }

    private func openSkillDrawer(query: String = "") {
        guard !QMXTheme.isHeadlessDump else { return }
        skillQuery = query
        skillSelectedIndex = 0
        inputState.isPaletteDrawerOpen = true
        withAnimation(QMXMotion.animation(.qmxGlide, reduceMotion: reduceMotion)) {
            activeDrawer = .skill
        }
        paletteSearchFocusToken = UUID()
        installContextPickerKeyMonitor()
        onDesiredHeightChange(chatHeight, true)
        Task { await loadSkills() }
    }

    private func loadSkills(forceRefresh: Bool = false) async {
        if !forceRefresh && (!skillCandidates.isEmpty || !pluginCommands.isEmpty) && skillsLoadError == nil { return }
        isLoadingSkills = true
        skillsLoadError = nil
        defer { isLoadingSkills = false }
        async let skillsResult = brainClient.fetchDiscoverableSkillsResult(forceRefresh: forceRefresh)
        async let commandsResult = brainClient.fetchPluginCommandsResult()
        let (skills, commands) = await (skillsResult, commandsResult)

        var failures: [String] = []
        switch skills {
        case let .success(items):
            skillCandidates = items
        case .failure:
            failures.append("技能列表")
        }
        switch commands {
        case let .success(items):
            pluginCommands = items
        case .failure:
            failures.append("命令列表")
        }
        if !failures.isEmpty {
            skillsLoadError = "刷新\(failures.joined(separator: "与"))失败，请检查本地服务连接后重试"
        }
    }

    private func acceptHighlightedSlashItem() {
        let items = orderedSlashItems
        guard !items.isEmpty else { return }
        let clamped = min(max(0, skillSelectedIndex), items.count - 1)
        switch items[clamped] {
        case let .quickCommand(command):
            acceptPluginCommand(command)
        case let .skill(skill):
            toggleSkill(skill)
        }
    }

    private func acceptPluginCommand(_ command: PluginCommandItem) {
        let insertion = command.invocationText + " "
        let trimmed = inputState.text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            inputState.text = insertion
        } else {
            let needsSpace = inputState.text.last?.isWhitespace == false
            inputState.text += (needsSpace ? " " : "") + insertion
        }
        closeActiveDrawer(restoreInputFocus: true)
    }

    private func toggleSkill(_ skill: DiscoverableSkill) {
        if let index = inputState.selectedSkillIDs.firstIndex(of: skill.skillId) {
            inputState.selectedSkillIDs.remove(at: index)
        } else {
            inputState.selectedSkillIDs.append(skill.skillId)
        }
        onDesiredHeightChange(chatHeight, true)
    }

    // MARK: - @ Context & Worker Picker Drawer

    private static let resourceCategories: [(key: String, label: String)] = [
        ("all", "全部"),
        ("vein", "脉络"),
        ("sheet", "智能表"),
        ("doc", "文档"),
        ("topic", "主题"),
    ]

    private var workerCandidates: [QuickEntryContextCandidate] {
        contextCandidates.filter { $0.kind == "worker" }
    }

    private var resourceCandidates: [QuickEntryContextCandidate] {
        contextCandidates.filter { $0.kind != "worker" }
    }

    private func contextCategoryCount(_ key: String) -> Int {
        switch key {
        case "all": return resourceCandidates.count
        case "vein": return resourceCandidates.filter { $0.kind == "vein" || $0.kind == "vein_node" }.count
        case "sheet": return resourceCandidates.filter { $0.kind == "live_sheet" || $0.kind == "sheet" }.count
        case "doc": return resourceCandidates.filter { $0.kind == "live_doc" || $0.kind == "doc" }.count
        case "topic": return resourceCandidates.filter { $0.kind == "topic" }.count
        default: return 0
        }
    }

    private var visibleContextCategories: [(key: String, label: String, count: Int)] {
        guard contextPickerMode == .referenceResource else { return [] }
        let nonZero = Self.resourceCategories.compactMap { cat -> (String, String, Int)? in
            let count = contextCategoryCount(cat.key)
            guard cat.key == "all" || count > 0 else { return nil }
            return (cat.key, cat.label, count)
        }
        // Only display category filter bar when at least 2 concrete kinds exist.
        return nonZero.count >= 3 ? nonZero : []
    }

    private var filteredContextCandidates: [QuickEntryContextCandidate] {
        let needle = contextPickerQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let pool: [QuickEntryContextCandidate]
        switch contextPickerMode {
        case .assignWorker:
            pool = workerCandidates
        case .referenceResource:
            pool = resourceCandidates.filter { candidate in
                switch contextCategoryFilter {
                case "vein": return candidate.kind == "vein" || candidate.kind == "vein_node"
                case "sheet": return candidate.kind == "live_sheet" || candidate.kind == "sheet"
                case "doc": return candidate.kind == "live_doc" || candidate.kind == "doc"
                case "topic": return candidate.kind == "topic"
                default: return true
                }
            }
        }
        guard !needle.isEmpty else { return pool }
        return pool.filter {
            $0.title.lowercased().contains(needle)
                || $0.ref.lowercased().contains(needle)
                || $0.subtitle.lowercased().contains(needle)
        }
    }

    private var contextPickerDrawer: some View {
        let items = filteredContextCandidates
        let categories = visibleContextCategories
        let highlightedID = items.indices.contains(contextPickerSelectedIndex)
            ? items[contextPickerSelectedIndex].id
            : nil
        let assignedCount = inputState.targetWorkerSlug == nil ? 0 : 1
        let headerHint: String = {
            if items.isEmpty && !contextPickerLoading {
                return "修改关键词 · Esc 关闭"
            }
            switch contextPickerMode {
            case .assignWorker:
                return "↑↓ 选择 · ↵ 指派或取消 · \(assignedCount > 0 ? "已指派 1" : "未指派")"
            case .referenceResource:
                return "↑↓ 选择 · ↵ 勾选 · 可选 \(items.count) 项 · 引用 \(inputState.contextRefs.count)/8"
            }
        }()

        return VStack(spacing: 0) {
            drawerHeader(
                icon: nil,
                title: "@ \(contextPickerMode.rawValue)",
                hint: headerHint,
                trailingAction: { EmptyView() },
                onClose: { closeActiveDrawer() }
            )

            // Two explicit top-level action modes: single-select worker assignment vs multi-select resource references.
            HStack(spacing: 6) {
                contextModeTab(
                    mode: .assignWorker,
                    icon: "person.crop.circle.badge.checkmark",
                    badge: assignedCount > 0 ? "已指派 1" : "\(workerCandidates.count)"
                )
                contextModeTab(
                    mode: .referenceResource,
                    icon: "doc.text.magnifyingglass",
                    badge: "引用 \(inputState.contextRefs.count)/8"
                )
                Spacer(minLength: 0)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .padding(.bottom, QMXSpacing.sm)

            paletteSearchField(
                placeholder: contextPickerMode == .assignWorker
                    ? "搜索专职助手…"
                    : "搜索脉络、智能表、文档或主题…",
                text: $contextPickerQuery,
                onSubmit: { toggleHighlightedContextCandidate() }
            )
            .onChange(of: contextPickerQuery) { _ in
                contextPickerSelectedIndex = 0
            }

            if !categories.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(categories, id: \.key) { cat in
                            let selected = contextCategoryFilter == cat.key
                            Button {
                                contextCategoryFilter = cat.key
                                contextPickerSelectedIndex = 0
                            } label: {
                                HStack(spacing: QMXSpacing.xs) {
                                    Text(cat.label)
                                        .font(QMXTypography.caption)
                                        .fontWeight(selected ? .medium : .regular)
                                    Text("\(cat.count)")
                                        .font(QMXTypography.monoLabel)
                                        .monospacedDigit()
                                        .opacity(0.75)
                                }
                                .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textTertiary)
                                .padding(.horizontal, QMXSpacing.sm)
                                .frame(height: 22)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(selected ? QMXTheme.quickEntryPillFillActive : .clear)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .strokeBorder(selected ? QMXTheme.borderSubtle : QMXTheme.hairline, lineWidth: 0.5)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, QuickEntryLayout.chromeInset)
                }
                .padding(.bottom, QMXSpacing.sm)
            }

            if contextPickerLoading {
                ProgressView()
                    .controlSize(.small)
                    .padding(.vertical, QMXSpacing.lg)
                Spacer(minLength: 0)
            } else if items.isEmpty {
                Text("没有匹配的工作区内容")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.vertical, QMXSpacing.lg)
                Spacer(minLength: 0)
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 2) {
                            ForEach(Array(items.enumerated()), id: \.element.id) { index, candidate in
                                contextCandidateRow(candidate, isHighlighted: index == contextPickerSelectedIndex)
                                    .id(candidate.id)
                            }
                        }
                        .padding(.horizontal, QuickEntryLayout.chromeInset)
                        .padding(.bottom, QMXSpacing.sm)
                    }
                    .frame(maxHeight: categories.isEmpty ? 160 : 146)
                    .onChange(of: contextPickerSelectedIndex) { _ in
                        if let highlightedID {
                            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.12)) {
                                proxy.scrollTo(highlightedID, anchor: .center)
                            }
                        }
                    }
                }
                .overlay(alignment: .bottom) {
                    if items.count > 4 {
                        drawerBottomFade(color: QMXTheme.quickEntryStripSurface)
                    }
                }
            }
        }
        .background(QMXTheme.quickEntryStripSurface)
        .onDisappear {
            hoveredContextCandidateId = nil
        }
    }

    private func contextCandidateRow(_ candidate: QuickEntryContextCandidate, isHighlighted: Bool) -> some View {
        let selected = candidate.kind == "worker"
            ? inputState.targetWorkerSlug == candidate.ref
            : inputState.contextRefs.contains { $0.id == candidate.id }
        let isHovered = hoveredContextCandidateId == candidate.id
        return Button {
            toggleContextCandidate(candidate)
        } label: {
            HStack(spacing: QMXSpacing.sm) {
                Image(systemName: contextKindIcon(candidate.kind))
                    .font(QMXTypography.label)
                    .foregroundStyle(
                        selected || isHighlighted || isHovered
                            ? contextKindColor(candidate.kind)
                            : QMXTheme.textTertiary
                    )
                    .frame(width: 16)

                Text(candidate.title)
                    .font(QMXTypography.body)
                    .fontWeight(selected ? .medium : .regular)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .layoutPriority(1)

                Text(candidate.subtitle)
                    .font(QMXTypography.caption)
                    .foregroundStyle(selected ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                    .lineLimit(1)

                Spacer(minLength: QMXSpacing.sm)

                HStack(spacing: 6) {
                    if selected {
                        Image(systemName: "checkmark")
                            .font(QMXTypography.caption)
                            .fontWeight(.semibold)
                            .foregroundStyle(QMXTheme.accent)
                    }
                    if isHighlighted {
                        returnKeycap
                    }
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 36)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(
                        selected
                            ? QMXTheme.quickEntryRowSelected
                            : ((isHighlighted || isHovered) ? QMXTheme.quickEntryRowHover : .clear)
                    )
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.5)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            if inside {
                hoveredContextCandidateId = candidate.id
            } else if hoveredContextCandidateId == candidate.id {
                hoveredContextCandidateId = nil
            }
        }
    }

    private func contextModeTab(mode: ContextPickerMode, icon: String, badge: String) -> some View {
        let selected = contextPickerMode == mode
        return Button {
            contextPickerMode = mode
            contextPickerSelectedIndex = 0
            paletteSearchFocusToken = UUID()
        } label: {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(QMXTypography.caption)
                Text(mode.rawValue)
                    .font(QMXTypography.label)
                    .fontWeight(selected ? .semibold : .regular)
                Text(badge)
                    .font(QMXTypography.monoLabel)
                    .monospacedDigit()
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textTertiary)
            }
            .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
            .padding(.horizontal, 10)
            .frame(height: 26)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.quickEntryPillFillActive : .clear)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(selected ? QMXTheme.accent.opacity(0.35) : QMXTheme.hairline, lineWidth: 0.5)
            )
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(mode.rawValue)，\(badge)")
    }

    private func openContextPicker(query: String = "") {
        guard !QMXTheme.isHeadlessDump else { return }
        contextPickerQuery = query
        contextCategoryFilter = "all"
        contextPickerSelectedIndex = 0
        inputState.isPaletteDrawerOpen = true
        withAnimation(QMXMotion.animation(.qmxGlide, reduceMotion: reduceMotion)) {
            activeDrawer = .contextPicker
        }
        paletteSearchFocusToken = UUID()
        installContextPickerKeyMonitor()
        onDesiredHeightChange(chatHeight, true)
        Task { await loadContextCandidates() }
    }

    private func toggleHighlightedContextCandidate() {
        let items = filteredContextCandidates
        guard !items.isEmpty else { return }
        let clamped = min(max(0, contextPickerSelectedIndex), items.count - 1)
        toggleContextCandidate(items[clamped])
    }

    // MARK: - Palette & Prompt History Keyboard Routing

    private var recallablePrompts: [String] {
        var list = earlierTurnsInCurrentThread
            .map { $0.prompt.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        if let latest = latestTurn?.prompt.trimmingCharacters(in: .whitespacesAndNewlines),
           !latest.isEmpty,
           list.last != latest {
            list.append(latest)
        }
        return list
    }

    private func handleInputKeyCommand(_ key: ComposerPaletteKey) -> Bool {
        if isSkillDrawerVisible {
            switch key {
            case .up, .down:
                skillSelectedIndex = ComposerPaletteModel.movedHighlight(
                    skillSelectedIndex, delta: key == .up ? -1 : 1, count: orderedSlashItems.count
                )
                return true
            case .enter:
                acceptHighlightedSlashItem()
                return true
            case .escape:
                closeActiveDrawer()
                return true
            }
        }
        if isContextPickerVisible {
            switch key {
            case .up, .down:
                contextPickerSelectedIndex = ComposerPaletteModel.movedHighlight(
                    contextPickerSelectedIndex, delta: key == .up ? -1 : 1, count: filteredContextCandidates.count
                )
                return true
            case .enter:
                toggleHighlightedContextCandidate()
                return true
            case .escape:
                closeActiveDrawer()
                return true
            }
        }
        // Spotlight/Terminal-grade prompt history recall when input is empty or cycling history.
        if activeDrawer == .none {
            let prompts = recallablePrompts
            guard !prompts.isEmpty else { return false }
            if key == .up && (inputState.text.isEmpty || recalledHistoryCursor != nil) {
                let nextIndex: Int
                if let cursor = recalledHistoryCursor {
                    nextIndex = max(0, cursor - 1)
                } else {
                    nextIndex = prompts.count - 1
                }
                applyRecalledPrompt(prompts[nextIndex], cursor: nextIndex)
                return true
            }
            if key == .down, let cursor = recalledHistoryCursor {
                if cursor + 1 < prompts.count {
                    applyRecalledPrompt(prompts[cursor + 1], cursor: cursor + 1)
                } else {
                    applyRecalledPrompt("", cursor: nil)
                }
                return true
            }
        }
        return false
    }

    private func applyRecalledPrompt(_ prompt: String, cursor: Int?) {
        isApplyingHistoryRecall = true
        recalledHistoryCursor = cursor
        inputState.text = prompt
        isApplyingHistoryRecall = false
    }

    private func installContextPickerKeyMonitor() {
        // Own one monitor for the whole palette session, not each animated drawer.
        // The outgoing drawer can disappear after the incoming one has taken focus.
        guard contextPickerKeyMonitor == nil else { return }
        contextPickerKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard activeDrawer == .contextPicker || activeDrawer == .skill,
                  let panel = event.window as? FloatingQuickEntryPanel,
                  panel.isKeyWindow
            else { return event }
            let hasMarkedText = (panel.firstResponder as? NSTextInputClient)?.hasMarkedText() ?? false
            guard ComposerPaletteModel.shouldHandlePaletteKeyEvent(
                hasMarkedText: hasMarkedText,
                modifiers: event.modifierFlags
            ) else { return event }
            switch event.keyCode {
            case 125: // Down arrow
                _ = handleInputKeyCommand(.down)
                return nil
            case 126: // Up arrow
                _ = handleInputKeyCommand(.up)
                return nil
            case 36, 76: // Return / Enter — consume even when empty so draft never submits
                _ = handleInputKeyCommand(.enter)
                return nil
            case 53: // Escape
                _ = handleInputKeyCommand(.escape)
                return nil
            default:
                return event
            }
        }
    }

    private func removeContextPickerKeyMonitor() {
        if let monitor = contextPickerKeyMonitor {
            NSEvent.removeMonitor(monitor)
            contextPickerKeyMonitor = nil
        }
    }

    private func loadContextCandidates() async {
        contextPickerLoading = true
        defer { contextPickerLoading = false }
        async let veins = brainClient.fetchVeinsList()
        async let sheets = brainClient.fetchSheetIndex()
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        async let workers = brainClient.fetchWorkers()
        let (veinItems, sheetItems, docItems, topicItems, workerItems) = await (veins, sheets, docs, topics, workers)

        contextCandidates = workerItems
            .filter(\.spec.identity.enabled)
            .map { item in
                QuickEntryContextCandidate(
                    kind: "worker",
                    ref: item.slug,
                    title: item.spec.identity.name,
                    subtitle: "专职助手 · \(WorkersStore.callAlias(for: item.spec))",
                    revision: nil
                )
            }
            + veinItems.map { item in
                QuickEntryContextCandidate(
                    kind: "vein",
                    ref: item.id,
                    title: item.title,
                    subtitle: "脉络 · \(item.stats.branchCount) 分支 · \(item.stats.nodeCount) 节点",
                    revision: nil
                )
            }
            + sheetItems.map { item in
                QuickEntryContextCandidate(
                    kind: "live_sheet",
                    ref: item.path,
                    title: item.title,
                    subtitle: "智能表 · \(item.rowCount) 行 · \(item.columnCount) 列",
                    revision: item.revision
                )
            }
            + docItems.map { item in
                QuickEntryContextCandidate(
                    kind: "live_doc",
                    ref: item.path,
                    title: item.title,
                    subtitle: "文档 · \(item.originLabel)",
                    revision: nil
                )
            }
            + topicItems.map { item in
                QuickEntryContextCandidate(
                    kind: "topic",
                    ref: item.path,
                    title: item.title,
                    subtitle: "主题库 · \(item.linkCount) 个双链",
                    revision: nil
                )
            }
    }

    private func removeInsertedWorkerMention() {
        guard let mention = inputState.insertedWorkerMention,
              let length = inputState.insertedWorkerMentionLength,
              inputState.text.hasPrefix(mention) else {
            inputState.insertedWorkerMention = nil
            inputState.insertedWorkerMentionLength = nil
            return
        }
        let end = inputState.text.index(inputState.text.startIndex, offsetBy: length)
        inputState.text.removeSubrange(inputState.text.startIndex..<end)
        if inputState.text.hasPrefix(" ") {
            inputState.text.removeFirst()
        }
        inputState.insertedWorkerMention = nil
        inputState.insertedWorkerMentionLength = nil
    }

    private func toggleContextCandidate(_ candidate: QuickEntryContextCandidate) {
        if candidate.kind == "worker" {
            // Single-select worker assignment: update state only without mutating draft text or search query.
            if inputState.targetWorkerSlug == candidate.ref {
                inputState.targetWorkerSlug = nil
                inputState.targetWorkerDisplayName = nil
                inputState.suppressWorkerMentionFallback = true
            } else {
                inputState.targetWorkerSlug = candidate.ref
                inputState.targetWorkerDisplayName = candidate.title
                inputState.suppressWorkerMentionFallback = false
            }
            onDesiredHeightChange(chatHeight, true)
            return
        }
        if let index = inputState.contextRefs.firstIndex(where: { $0.id == candidate.id }) {
            inputState.contextRefs.remove(at: index)
        } else if inputState.contextRefs.count < 8 {
            inputState.contextRefs.append(candidate.asRef)
        } else {
            brainClient.errorBannerText = "最多引用 8 项工作区上下文。"
        }
        onDesiredHeightChange(chatHeight, true)
    }

    private func removeContextRef(_ ref: QuickEntryContextRef) {
        inputState.contextRefs.removeAll { $0.id == ref.id }
        onDesiredHeightChange(chatHeight, true)
    }

    private func contextKindIcon(_ kind: String) -> String {
        switch kind {
        case "live_sheet", "sheet": return "tablecells"
        case "live_doc", "doc": return "doc.text"
        case "topic": return "books.vertical"
        case "journal": return "calendar"
        case "source": return "link"
        case "recipe": return "terminal"
        case "vein", "vein_node": return "point.3.connected.trianglepath.dotted"
        case "worker": return "person.crop.circle.badge.checkmark"
        default: return "at"
        }
    }

    private func contextKindColor(_ kind: String) -> Color {
        switch kind {
        case "live_sheet", "sheet": return QMXTheme.spaceSheets
        case "live_doc", "doc": return QMXTheme.spaceDocs
        case "topic": return QMXTheme.spaceConversations
        case "journal": return QMXTheme.spaceToday
        case "source": return QMXTheme.spaceArtifacts
        case "vein", "vein_node": return QMXTheme.spaceVeins
        case "worker": return QMXTheme.accent
        default: return QMXTheme.textPrimary
        }
    }

    // MARK: - Files Management Drawer

    private var filesManagementDrawer: some View {
        let needle = filesFilterQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filteredFiles = needle.isEmpty
            ? inputState.stagedAttachments
            : inputState.stagedAttachments.filter { $0.filename.lowercased().contains(needle) }

        return VStack(spacing: 0) {
            HStack(spacing: QMXSpacing.ms) {
                Text(inputState.filesDrawerHeaderTitle)
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)

                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                    TextField("筛选文件名…", text: $filesFilterQuery)
                        .textFieldStyle(.plain)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textPrimary)
                }
                .padding(.horizontal, QMXSpacing.sm)
                .frame(width: 176, height: 24)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(QMXTheme.surface)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                )

                Spacer()

                Button("清空全部") {
                    inputState.stagedAttachments.removeAll()
                    filesFilterQuery = ""
                    closeActiveDrawer()
                }
                .buttonStyle(.plain)
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.danger)

                Button {
                    closeActiveDrawer()
                } label: {
                    HStack(spacing: QMXSpacing.xs) {
                        Text("收起")
                            .font(QMXTypography.label)
                        Image(systemName: "chevron.up")
                            .font(QMXTypography.caption)
                    }
                    .foregroundStyle(QMXTheme.textSecondary)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .frame(height: 38)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.55)

            // Merged Thinking Depth Quick Bar (reduces bottom bar clutter while keeping 1-click access)
            HStack(spacing: QMXSpacing.sm) {
                Text("思考深度")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                HStack(spacing: 4) {
                    ForEach(
                        [("off", "极速"), ("auto", "自动"), ("deep", "深度思考")],
                        id: \.0
                    ) { option in
                        let selected = brainClient.thinkingMode.lowercased() == option.0
                            || (option.0 == "auto" && brainClient.thinkingMode.lowercased() != "off" && brainClient.thinkingMode.lowercased() != "deep")
                        Button {
                            brainClient.setThinkingMode(option.0)
                        } label: {
                            Text(option.1)
                                .font(QMXTypography.caption)
                                .fontWeight(selected ? .medium : .regular)
                                .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(
                                    Capsule(style: .continuous)
                                        .fill(selected ? QMXTheme.quickEntryRowSelected : .clear)
                                )
                                .overlay(
                                    Capsule(style: .continuous)
                                        .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.5)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .frame(height: 36)
            .background(QMXTheme.surface)

            Divider().opacity(0.4)

            ScrollView {
                LazyVGrid(
                    columns: [
                        GridItem(.flexible(), spacing: QMXSpacing.md),
                        GridItem(.flexible(), spacing: QMXSpacing.md),
                    ],
                    spacing: 2
                ) {
                    ForEach(filteredFiles) { attachment in
                        HStack(spacing: QMXSpacing.sm) {
                            Image(systemName: attachmentSymbol(attachment.kind))
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.accent)
                            Text(attachment.filename)
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Spacer(minLength: QMXSpacing.xs)
                            Button {
                                inputState.stagedAttachments.removeAll { $0.id == attachment.id }
                            } label: {
                                Image(systemName: "xmark")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .frame(width: 20, height: 20)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .help("移除 \(attachment.filename)")
                        }
                        .padding(.horizontal, QMXSpacing.sm)
                        .frame(height: 32)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.quickEntryKeycapFill)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                        )
                    }

                    ForEach(inputState.uploadingNames, id: \.self) { name in
                        HStack(spacing: QMXSpacing.sm) {
                            QMXRingSpinner(size: 11, lineWidth: 1.5, color: QMXTheme.accent)
                            Text(name)
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                                .lineLimit(1)
                            Spacer(minLength: QMXSpacing.xs)
                        }
                        .padding(.horizontal, QMXSpacing.sm)
                        .frame(height: 32)
                    }
                }
                .padding(.horizontal, QuickEntryLayout.chromeInset)
                .padding(.vertical, QMXSpacing.sm)
            }
            .frame(maxHeight: 130)
            .background(QMXTheme.surface)
        }
    }

    // MARK: - Model Picker 2-Column Drawer (Aligned Rails, Zero Divider Clutter)

    private var modelDrawerColumns: (left: [ProfileMeta], right: [ProfileMeta], hasLocalSplit: Bool) {
        let all = brainClient.profiles
        let cloud = all.filter { !$0.isLocal }
        let local = all.filter { $0.isLocal }
        if !cloud.isEmpty && !local.isEmpty {
            return (cloud, local, true)
        }
        let mid = (all.count + 1) / 2
        return (Array(all.prefix(mid)), Array(all.dropFirst(mid)), false)
    }

    private var modelPickerDrawer: some View {
        let cols = modelDrawerColumns
        return VStack(spacing: 0) {
            HStack(spacing: QMXSpacing.ms) {
                Text("切换推理模型")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button("模型设置 →") {
                    closeActiveDrawer(restoreInputFocus: false)
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "routing")
                }
                .buttonStyle(.plain)
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.accent)

                Button {
                    closeActiveDrawer()
                } label: {
                    HStack(spacing: QMXSpacing.xs) {
                        Text("收起")
                            .font(QMXTypography.label)
                        Image(systemName: "chevron.down")
                            .font(QMXTypography.caption)
                    }
                    .foregroundStyle(QMXTheme.textSecondary)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .frame(height: 38)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.55)

            // Merged Thinking Depth Quick Bar (reduces bottom bar clutter while keeping 1-click access)
            HStack(spacing: QMXSpacing.sm) {
                Text("思考深度")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                HStack(spacing: 4) {
                    ForEach(
                        [("off", "极速"), ("auto", "自动"), ("deep", "深度思考")],
                        id: \.0
                    ) { option in
                        let selected = brainClient.thinkingMode.lowercased() == option.0
                            || (option.0 == "auto" && brainClient.thinkingMode.lowercased() != "off" && brainClient.thinkingMode.lowercased() != "deep")
                        Button {
                            brainClient.setThinkingMode(option.0)
                        } label: {
                            Text(option.1)
                                .font(QMXTypography.caption)
                                .fontWeight(selected ? .medium : .regular)
                                .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(
                                    Capsule(style: .continuous)
                                        .fill(selected ? QMXTheme.quickEntryRowSelected : .clear)
                                )
                                .overlay(
                                    Capsule(style: .continuous)
                                        .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.5)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .frame(height: 36)
            .background(QMXTheme.surface)

            Divider().opacity(0.4)

            ScrollView {
                HStack(alignment: .top, spacing: QMXSpacing.lg) {
                    modelPickerColumn(
                        cols.left,
                        headerTitle: cols.hasLocalSplit ? "云端模型" : nil,
                        footerNote: nil
                    )
                    if !cols.right.isEmpty || cols.hasLocalSplit {
                        modelPickerColumn(
                            cols.right,
                            headerTitle: cols.hasLocalSplit ? "本地离线" : nil,
                            footerNote: cols.hasLocalSplit ? "本地模型已就绪 · 数据零外发" : nil
                        )
                    }
                }
                .padding(.horizontal, QuickEntryLayout.chromeInset)
                .padding(.vertical, QMXSpacing.ms)
            }
            .frame(maxHeight: 176)
            .background(QMXTheme.surface)
        }
    }

    private func modelPickerColumn(
        _ items: [ProfileMeta],
        headerTitle: String?,
        footerNote: String?
    ) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            if let headerTitle {
                Text(headerTitle)
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.horizontal, 10)
                    .padding(.bottom, 3)
            }
            ForEach(items) { profile in
                modelPickerRow(profile)
            }
            if let footerNote {
                HStack(spacing: 6) {
                    StatusDot(color: QMXTheme.success, size: 5)
                    Text(footerNote)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.horizontal, 10)
                .padding(.top, 6)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func modelPickerRow(_ profile: ProfileMeta) -> some View {
        let isActive = profile.name == brainClient.activeProfile
        let isHovered = hoveredModelProfileName == profile.name
        let modelName = profile.displayModelName
        let metaTag = profile.capabilityTag
        return Button {
            brainClient.setActiveProfile(profile.name)
            closeActiveDrawer()
        } label: {
            HStack(spacing: QMXSpacing.sm) {
                Text(modelName)
                    .font(QMXTypography.body)
                    .fontWeight(isActive ? .semibold : .regular)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .layoutPriority(1)

                Spacer(minLength: QMXSpacing.sm)

                Text(metaTag)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(
                        isActive
                            ? QMXTheme.accent
                            : (profile.isLocal ? QMXTheme.success : QMXTheme.textTertiary)
                    )
                    .monospacedDigit()
                    .lineLimit(1)
                    .fixedSize()

                Image(systemName: "checkmark")
                    .font(QMXTypography.caption)
                    .fontWeight(.semibold)
                    .foregroundStyle(isActive ? QMXTheme.accent : .clear)
                    .frame(width: 14)
            }
            .padding(.horizontal, 10)
            .frame(height: 34)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(
                        isActive
                            ? QMXTheme.accentSoft
                            : (isHovered ? QMXTheme.quickEntryRowHover : .clear)
                    )
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(isActive ? QMXTheme.accent.opacity(0.24) : .clear, lineWidth: 0.5)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            if inside {
                hoveredModelProfileName = profile.name
            } else if hoveredModelProfileName == profile.name {
                hoveredModelProfileName = nil
            }
        }
        .help("\(modelName) · \(metaTag)")
    }

    // MARK: - Error Banner

    private var errorBanner: some View {
        let msg = brainClient.errorBannerText
        let needsRouting = msg.contains("VISION")
            || msg.contains("模型")
            || msg.contains("400")
            || msg.contains("API")
            || msg.contains("视觉")
        return HStack(spacing: QMXSpacing.sm) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.warning)
            Text(msg)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)
            Spacer(minLength: 0)
            if needsRouting {
                Button("模型设置") {
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "routing")
                }
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.accent)
                .buttonStyle(.plain)
            }
            Button {
                brainClient.errorBannerText = ""
            } label: {
                Image(systemName: "xmark")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(width: 20, height: 20)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, QMXSpacing.ms)
        .frame(height: 32)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.warningSoft)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.warning.opacity(0.30), lineWidth: 0.5)
        )
        .padding(.horizontal, QuickEntryLayout.chromeInset)
        .frame(height: errorBannerHeight)
    }

    // MARK: - Shared Drawer Primitives

    private func drawerHeader<Trailing: View>(
        icon: String?,
        title: String,
        hint: String,
        @ViewBuilder trailingAction: () -> Trailing,
        onClose: @escaping () -> Void
    ) -> some View {
        HStack(spacing: QMXSpacing.sm) {
            if let icon {
                Image(systemName: icon)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.accent)
            }
            Text(title)
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer()
            Text(hint)
                .font(QMXTypography.monoLabel)
                .monospacedDigit()
                .foregroundStyle(QMXTheme.textTertiary)
            trailingAction()
            Button(action: onClose) {
                Image(systemName: "xmark")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(width: 22, height: 22)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("关闭抽屉")
            .help("关闭 (Esc)")
        }
        .padding(.horizontal, QuickEntryLayout.chromeInset)
        .frame(height: 36)
    }

    private func paletteSearchField(
        placeholder: String,
        text: Binding<String>,
        onSubmit: @escaping () -> Void
    ) -> some View {
        HStack(spacing: 7) {
            Image(systemName: "magnifyingglass")
                .font(QMXTypography.caption)
                .foregroundStyle(isPaletteSearchFieldFocused ? QMXTheme.accent : QMXTheme.textTertiary)
            QMXPaletteSearchField(
                placeholder: placeholder,
                text: text,
                focusToken: paletteSearchFocusToken,
                onSubmit: onSubmit,
                onFocusChange: { focused in
                    isPaletteSearchFieldFocused = focused
                }
            )
            .frame(maxWidth: .infinity, minHeight: 20, maxHeight: 20)
            if !text.wrappedValue.isEmpty {
                Button {
                    text.wrappedValue = ""
                    paletteSearchFocusToken = UUID()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("清除搜索")
                .help("清除搜索")
            }
        }
        .padding(.horizontal, 10)
        .frame(height: 30)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(
                    isPaletteSearchFieldFocused ? QMXTheme.accent.opacity(0.75) : QMXTheme.borderSubtle,
                    lineWidth: isPaletteSearchFieldFocused ? 1 : 0.5
                )
        )
        .padding(.horizontal, QuickEntryLayout.chromeInset)
        .padding(.bottom, QMXSpacing.sm)
    }

    private func drawerSectionLabel(_ title: String) -> some View {
        Text(title)
            .font(QMXTypography.label)
            .foregroundStyle(QMXTheme.textTertiary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 10)
            .padding(.top, 6)
            .padding(.bottom, 2)
    }

    private var returnKeycap: some View {
        Text("↵")
            .font(QMXTypography.monoLabel)
            .foregroundStyle(QMXTheme.textSecondary)
            .frame(width: 20, height: 20)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                    .fill(QMXTheme.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
    }

    private func drawerBottomFade(color: Color) -> some View {
        LinearGradient(
            colors: [color.opacity(0), color],
            startPoint: .top,
            endPoint: .bottom
        )
        .frame(height: 16)
        .allowsHitTesting(false)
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

    // MARK: - Live Stage (Editorial Reading Flow)

    private var liveStage: some View {
        let historyTurns = earlierTurnsInCurrentThread
        return ScrollView(.vertical, showsIndicators: false) {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                if !historyTurns.isEmpty {
                    earlierTurnsStrip(historyTurns)
                }

                if let turn = latestTurn, !turn.prompt.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(turn.prompt)
                            .font(QMXTypography.sectionTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineSpacing(2)
                            .lineLimit(expandedPrompt ? nil : 3)
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                        if promptLines > 3 {
                            Button(expandedPrompt ? "收起问题" : "展开完整问题") {
                                expandedPrompt.toggle()
                            }
                            .buttonStyle(.plain)
                            .foregroundStyle(QMXTheme.textSecondary)
                        }

                        if let summary = foldedStatusSummary, !isThinking, !turn.answer.isEmpty {
                            if let task = brainClient.backgroundTasks.first(where: {
                                !$0.originTurnID.isEmpty && $0.originTurnID == turn.id
                            }) {
                                Button {
                                    NotificationCenter.default.post(name: .qmxOpenWorkspace, object: task.taskId)
                                } label: {
                                    HStack {
                                        if task.isActive { ProgressView().controlSize(.small) }
                                        Text(task.dispatchLabel)
                                        Text(task.title).foregroundStyle(QMXTheme.textSecondary).lineLimit(1)
                                        Image(systemName: "arrow.up.right")
                                    }
                                    .font(.callout)
                                }
                                .buttonStyle(.plain)
                                .help("在工作区查看任务和交付物")
                            } else {
                                TurnStatusLane(
                                    phase: .completed,
                                    reasoningText: turn.reasoningText,
                                    reasoningElapsedSec: turn.reasoningElapsedSec,
                                    foldedSummary: summary,
                                    compact: true,
                                    onReasoningExpandedChange: { expanded in
                                        isReasoningExpanded = expanded
                                    }
                                )
                                .transition(reduceMotion ? .identity : .opacity)
                            }
                        }
                    }
                    .padding(.bottom, 2)
                }

                if isThinking {
                    if let turn = latestTurn {
                        let livePhase = ConversationTurnPhase.resolve(
                            status: turn.isStreaming ? "streaming" : "waiting",
                            isLive: true,
                            hasAnswer: !turn.answer.isEmpty,
                            hasCards: !turn.cards.isEmpty,
                            isReasoning: turn.isReasoningStreaming || !turn.reasoningText.isEmpty,
                            toolStatusText: brainClient.toolStatusText
                        )
                        TurnStatusLane(
                            phase: livePhase,
                            toolStatusText: brainClient.toolStatusText,
                            reasoningText: turn.reasoningText,
                            reasoningElapsedSec: turn.reasoningElapsedSec,
                            compact: true,
                            onReasoningExpandedChange: { expanded in
                                isReasoningExpanded = expanded
                            }
                        )
                    } else {
                        TurnStatusLane(
                            phase: .thinking,
                            toolStatusText: brainClient.toolStatusText,
                            compact: true
                        )
                    }
                } else if let turn = latestTurn, !turn.answer.isEmpty {
                    if foldedStatusSummary == nil && !turn.reasoningText.isEmpty {
                        TurnStatusLane(
                            phase: .completed,
                            reasoningText: turn.reasoningText,
                            reasoningElapsedSec: turn.reasoningElapsedSec,
                            compact: true,
                            onReasoningExpandedChange: { expanded in
                                isReasoningExpanded = expanded
                            }
                        )
                    }
                    answerView(turn)

                    if !turn.cards.isEmpty {
                        cardsView(turn)
                            .layoutPriority(0)
                    }

                    let stripMedia = qmxMediaWithoutInlineTables(
                        turn.media, answer: turn.answer, cards: turn.cards
                    )
                    if !turn.sources.isEmpty || !stripMedia.isEmpty {
                        sourcesAndMediaStrip(sources: turn.sources, media: stripMedia, turn: turn)
                            .layoutPriority(1)
                    }
                } else if let turn = latestTurn,
                          !turn.cards.isEmpty || !turn.media.isEmpty || !turn.sources.isEmpty {
                    if !turn.cards.isEmpty {
                        cardsView(turn)
                    }
                    let stripMedia = qmxMediaWithoutInlineTables(
                        turn.media, answer: turn.answer, cards: turn.cards
                    )
                    if !turn.sources.isEmpty || !stripMedia.isEmpty {
                        sourcesAndMediaStrip(sources: turn.sources, media: stripMedia, turn: turn)
                            .layoutPriority(1)
                    }
                } else if !brainClient.errorBannerText.isEmpty {
                    HStack(spacing: QMXSpacing.sm) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(QMXTypography.rowTitle)
                            .foregroundStyle(QMXTheme.warning)
                        Text(brainClient.errorBannerText)
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    Text("…")
                        .font(QMXTypography.pageTitle)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .padding(.horizontal, QuickEntryLayout.stageInset)
            .padding(.vertical, 18)
            .frame(maxWidth: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: latestTurn?.sources.isEmpty ?? true)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: latestTurn?.media.isEmpty ?? true)
    }

    private func sourcesAndMediaStrip(
        sources: [SourceItem],
        media: [MediaItem],
        turn: LiveTurn
    ) -> some View {
        var parts: [String] = []
        if !sources.isEmpty {
            parts.append("参考 \(sources.count) 处来源")
        }
        if !media.isEmpty {
            parts.append("附 \(media.count) 项媒体")
        }
        let summaryLabel = parts.joined(separator: " · ")

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            Divider().opacity(0.55)
            HStack(spacing: 10) {
                Button {
                    let opening = !showSourcesDrawer
                    withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
                        showSourcesDrawer.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "link")
                            .font(QMXTypography.caption)
                            .foregroundStyle(showSourcesDrawer ? QMXTheme.accent : QMXTheme.textTertiary)
                        Text(summaryLabel)
                            .font(QMXTypography.caption)
                        Image(systemName: showSourcesDrawer ? "chevron.up" : "chevron.down")
                            .font(QMXTypography.caption)
                    }
                    .foregroundStyle(showSourcesDrawer ? QMXTheme.accent : QMXTheme.textSecondary)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                Spacer(minLength: QMXSpacing.sm)

                if let firstMedia = media.first {
                    Button {
                        MediaViewerLauncher.open(
                            items: media,
                            selectedID: firstMedia.mediaId,
                            title: firstMedia.title.isEmpty ? "本轮媒体" : firstMedia.title,
                            contextLabel: "本轮回答",
                            prefersLargeWindow: firstMedia.isMarkdownTable
                        )
                    } label: {
                        Text(firstMedia.isMarkdownTable ? "预览大表 →" : "查看附件 →")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.accent)
                    }
                    .buttonStyle(.plain)
                }
            }

            if showSourcesDrawer {
                VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                    if !sources.isEmpty {
                        SourceChipsView(sources: sources)
                    }
                    if !media.isEmpty {
                        MediaStripView(media: media, contextTitle: "本轮回答")
                    }
                }
                .padding(.top, 2)
                .transition(.opacity)
            }
        }
    }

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

    private func cardsView(_ turn: LiveTurn) -> some View {
        let maxH = maxCardsContentHeight
        let needsScroll = cardsContentHeight > maxH + 0.5
        return ScrollView(.vertical, showsIndicators: needsScroll) {
            VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                ForEach(turn.cards) { card in
                    QMXOutputCardView(
                        card: card,
                        isBusy: brainClient.isGenerating,
                        onOpenTable: { table in openCardTable(table, turn: turn) },
                        onCopy: { copyText($0) },
                        onCollapsedChange: { _ in
                            DispatchQueue.main.async {
                                onDesiredHeightChange(chatHeight, true)
                            }
                        },
                        onAction: { action in
                            switch CardActionRouter.route(action) {
                            case .remote:
                                brainClient.sendCardAction(
                                    cardId: card.cardId,
                                    action: CardActionRouter.remoteActionName(action),
                                    turnId: turn.id,
                                    data: CardActionRouter.data(for: action)
                                )
                            case .local:
                                if action.id == "copy" {
                                    copyText(card.contentMarkdown)
                                }
                            case .ignore:
                                break
                            }
                        },
                        onSurfaceAction: { actionId, data in
                            brainClient.sendCardAction(
                                cardId: card.cardId,
                                action: actionId,
                                turnId: turn.id,
                                data: data
                            )
                        }
                    )
                }
            }
            .background(
                GeometryReader { geo in
                    Color.clear.preference(key: CardsHeightKey.self, value: geo.size.height)
                }
            )
        }
        .scrollDisabled(!needsScroll)
        .frame(
            minHeight: needsScroll ? min(120, maxH) : 0,
            idealHeight: cardsContentHeight > 0 ? min(cardsContentHeight, maxH) : nil,
            maxHeight: maxH,
            alignment: .topLeading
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
            contentHeight: answerContentHeight,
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

    // MARK: - Promote Drawer (QMXSegmentedControl + Unified 20pt Rail)

    private func primaryPayload(_ turn: LiveTurn) -> String {
        let mode = inputState.activeTurnMode
        return TurnExportFormatter.format(
            prompt: turn.prompt,
            body: turn.answer,
            cards: turn.cards,
            sources: turn.sources,
            isRewriteOrInsert: mode == .rewrite || mode == .insert
        ).plainCopyText
    }

    private func copyResult(_ turn: LiveTurn) {
        copyText(primaryPayload(turn))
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

    private func promoteResultToLiveDoc(_ turn: LiveTurn) {
        let mode = inputState.activeTurnMode
        let customTitle = promoteTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        let exported = TurnExportFormatter.format(
            prompt: turn.prompt,
            body: turn.answer,
            cards: turn.cards,
            sources: turn.sources,
            customTitle: customTitle.isEmpty ? nil : customTitle,
            isRewriteOrInsert: mode == .rewrite || mode == .insert
        )
        guard !exported.markdown.isEmpty else { return }
        Task { @MainActor in
            if await workspaceStore.createWikiPage(
                title: exported.title,
                kind: "doc",
                markdown: exported.markdown,
                origin: exported.origin
            ) != nil {
                promotedAnswer = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.8) {
                    promotedAnswer = false
                }
            }
        }
    }

    private var promoteSourceText: String {
        guard let turn = latestTurn else { return "" }
        return primaryPayload(turn)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var promoteSourceTable: QMXMarkdownTable? {
        QMXMarkdownTables.scan(promoteSourceText).first
    }

    private var promoteSourceColumns: [String] {
        if let table = promoteSourceTable, !table.columns.isEmpty {
            return table.columns
        }
        return ["内容"]
    }

    private var defaultPromoteTitle: String {
        let raw = latestTurn?.prompt.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !raw.isEmpty else { return "对话沉淀" }
        return raw.count <= 48 ? raw : String(raw.prefix(48))
    }

    private func openPromoteDrawer(_ turn: LiveTurn) {
        _ = turn
        promoteMode = promoteSourceTable != nil ? .newSheet : .liveDoc
        promoteTitle = defaultPromoteTitle
        promoteNote = ""
        promoteNoteIsError = false
        promoteTargetSheet = workspaceStore.sheetSummaries.first?.path ?? ""
        promoteTargetColumns = []
        promoteTargetSchema = []
        promoteTargetRevision = ""
        promoteBusy = false
        withAnimation(QMXMotion.animation(.qmxGlide, reduceMotion: reduceMotion)) {
            activeDrawer = .promote
        }
        onDesiredHeightChange(chatHeight, true)
        Task {
            if workspaceStore.sheetSummaries.isEmpty {
                await workspaceStore.loadSheetIndex()
            }
            if promoteTargetSheet.isEmpty,
               let first = workspaceStore.sheetSummaries.first {
                promoteTargetSheet = first.path
            }
            if !promoteTargetSheet.isEmpty {
                await loadPromoteTargetColumns(path: promoteTargetSheet)
            }
        }
    }

    private func closePromoteDrawer() {
        promoteNote = ""
        closeActiveDrawer()
    }

    private func loadPromoteTargetColumns(path: String) async {
        promoteTargetColumns = []
        promoteTargetSchema = []
        promoteTargetRevision = ""
        guard !path.isEmpty,
              let payload = await brainClient.fetchSheetPayload(path: path),
              let schema = payload["schema"] as? [String: Any],
              let columns = schema["columns"] as? [[String: Any]] else { return }
        promoteTargetSchema = columns
        promoteTargetRevision = (payload["revision"] as? String) ?? ""
        promoteTargetColumns = columns.compactMap { column in
            (column["name"] as? String) ?? (column["column_id"] as? String)
        }
    }

    private func confirmPromote() {
        guard let turn = latestTurn else { return }
        switch promoteMode {
        case .liveDoc:
            promoteResultToLiveDoc(turn)
            closePromoteDrawer()
        case .newSheet:
            Task { @MainActor in
                await createSheetFromPromote()
            }
        case .appendSheet:
            Task { @MainActor in
                await appendToPromoteSheet()
            }
        }
    }

    private func createSheetFromPromote() async {
        guard !promoteBusy else { return }
        let draft = QuickEntrySheetPromote.newSheetDraft(
            title: promoteTitle,
            sourceText: promoteSourceText,
            table: promoteSourceTable,
            existingPaths: Set(workspaceStore.sheetSummaries.map(\.path))
        )
        guard let draft else {
            promoteNote = "没有可写入的表格内容。"
            promoteNoteIsError = true
            return
        }
        promoteBusy = true
        promoteNoteIsError = false
        promoteNote = "正在创建智能表…"
        let result = await brainClient.writeSheet(
            path: draft.path,
            baseRevision: "",
            table: draft.payload
        )
        promoteBusy = false
        guard result.ok else {
            promoteNote = result.message
            promoteNoteIsError = true
            return
        }
        await workspaceStore.loadSheetIndex()
        finishPromotion("已创建智能表：\(result.path)")
    }

    private func appendToPromoteSheet() async {
        guard !promoteBusy else { return }
        guard !promoteTargetSheet.isEmpty else {
            promoteNote = "请先选择目标智能表。"
            promoteNoteIsError = true
            return
        }
        if promoteTargetRevision.isEmpty {
            await loadPromoteTargetColumns(path: promoteTargetSheet)
        }
        guard !promoteTargetRevision.isEmpty, !promoteTargetSchema.isEmpty else {
            promoteNote = "读取目标表结构失败，请刷新后重试。"
            promoteNoteIsError = true
            return
        }
        guard let plan = QuickEntrySheetPromote.appendPlan(
            sourceText: promoteSourceText,
            table: promoteSourceTable,
            targetColumns: promoteTargetSchema
        ) else {
            promoteNote = "没有可追加的表格内容。"
            promoteNoteIsError = true
            return
        }
        promoteBusy = true
        promoteNoteIsError = false
        promoteNote = "正在追加 \(plan.sourceRows) 行…"
        let result = await brainClient.writeSheet(
            path: promoteTargetSheet,
            baseRevision: promoteTargetRevision,
            ops: plan.ops
        )
        promoteBusy = false
        guard result.ok else {
            promoteNote = result.message
            promoteNoteIsError = true
            if !result.revision.isEmpty {
                await loadPromoteTargetColumns(path: promoteTargetSheet)
            }
            return
        }
        promoteTargetRevision = result.revision
        if (workspaceStore.sheetPayload?["sheet_path"] as? String) == promoteTargetSheet {
            await workspaceStore.loadSheet(path: promoteTargetSheet)
        }
        await workspaceStore.loadSheetIndex()
        let added = plan.addedColumns > 0 ? "，新增 \(plan.addedColumns) 列" : ""
        finishPromotion("已追加 \(plan.sourceRows) 行\(added)。")
    }

    private func finishPromotion(_ message: String) {
        promoteNote = message
        promoteNoteIsError = false
        promotedAnswer = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
            closePromoteDrawer()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) {
            promotedAnswer = false
        }
    }

    private var promoteDrawer: some View {
        VStack(spacing: 0) {
            HStack(spacing: QMXSpacing.sm) {
                Image(systemName: "tray.and.arrow.down")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.accent)
                Text("沉淀结果")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)

                QMXSegmentedControl(
                    options: QuickEntryPromoteMode.allCases.map { ($0, $0.rawValue) },
                    selection: $promoteMode
                )
                .disabled(promoteBusy)

                Spacer()

                Text(promoteSourceTable?.summary ?? "纯文本")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)

                Button {
                    closePromoteDrawer()
                } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 22, height: 22)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(promoteBusy)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .frame(height: 44)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.55)

            // Merged Thinking Depth Quick Bar (reduces bottom bar clutter while keeping 1-click access)
            HStack(spacing: QMXSpacing.sm) {
                Text("思考深度")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                HStack(spacing: 4) {
                    ForEach(
                        [("off", "极速"), ("auto", "自动"), ("deep", "深度思考")],
                        id: \.0
                    ) { option in
                        let selected = brainClient.thinkingMode.lowercased() == option.0
                            || (option.0 == "auto" && brainClient.thinkingMode.lowercased() != "off" && brainClient.thinkingMode.lowercased() != "deep")
                        Button {
                            brainClient.setThinkingMode(option.0)
                        } label: {
                            Text(option.1)
                                .font(QMXTypography.caption)
                                .fontWeight(selected ? .medium : .regular)
                                .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(
                                    Capsule(style: .continuous)
                                        .fill(selected ? QMXTheme.quickEntryRowSelected : .clear)
                                )
                                .overlay(
                                    Capsule(style: .continuous)
                                        .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.5)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .frame(height: 36)
            .background(QMXTheme.surface)

            Divider().opacity(0.4)

            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text("名称")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 44, alignment: .leading)
                        TextField("产物名称", text: $promoteTitle)
                            .textFieldStyle(.plain)
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .padding(.horizontal, 10)
                            .frame(height: 28)
                            .qmxField()
                    }

                    if promoteMode == .appendSheet {
                        HStack(spacing: QMXSpacing.sm) {
                            Text("目标表")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                                .frame(width: 44, alignment: .leading)
                            Menu {
                                ForEach(workspaceStore.sheetSummaries) { sheet in
                                    Button(sheet.title) {
                                        promoteTargetSheet = sheet.path
                                        Task { await loadPromoteTargetColumns(path: sheet.path) }
                                    }
                                }
                            } label: {
                                HStack(spacing: 5) {
                                    Text(
                                        workspaceStore.sheetSummaries.first(where: { $0.path == promoteTargetSheet })?.title
                                            ?? (promoteTargetSheet.isEmpty ? "选择智能表" : promoteTargetSheet)
                                    )
                                    .font(QMXTypography.label)
                                    .lineLimit(1)
                                    Image(systemName: "chevron.down")
                                        .font(QMXTypography.caption)
                                }
                                .foregroundStyle(QMXTheme.accent)
                                .padding(.horizontal, 10)
                                .frame(height: 28)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(QMXTheme.accentSoft)
                                )
                            }
                            .menuStyle(.borderlessButton)
                            .fixedSize()
                        }
                    }

                    if promoteMode == .liveDoc {
                        Text(promoteSourceText.isEmpty ? "没有可沉淀的正文。" : String(promoteSourceText.prefix(240)))
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineSpacing(3)
                            .lineLimit(4)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(QMXSpacing.sm)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(QMXTheme.listSurface)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                            )
                    } else if promoteMode == .newSheet {
                        promoteTablePreview
                    } else {
                        promoteMappingPreview
                    }
                }
                .padding(.horizontal, QuickEntryLayout.chromeInset)
                .padding(.top, QMXSpacing.ms)
                .padding(.bottom, QMXSpacing.ms)
            }
            .frame(maxHeight: 168)
            .background(QMXTheme.surface)
            .disabled(promoteBusy)

            if !promoteNote.isEmpty {
                Text(promoteNote)
                    .font(QMXTypography.caption)
                    .foregroundStyle(promoteNoteIsError ? QMXTheme.warning : QMXTheme.success)
                    .padding(.horizontal, QuickEntryLayout.chromeInset)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(QMXTheme.surface)
            }

            Divider().opacity(0.55)
            HStack(spacing: QMXSpacing.sm) {
                Spacer()
                Button("取消") {
                    closePromoteDrawer()
                }
                .buttonStyle(.qmxSecondary)
                .disabled(promoteBusy)

                Button(promoteButtonTitle) {
                    confirmPromote()
                }
                .buttonStyle(.qmxProminent)
                .disabled(promoteBusy)
            }
            .padding(.horizontal, QuickEntryLayout.chromeInset)
            .frame(height: 44)
            .background(QMXTheme.listSurface)
        }
    }

    private var promoteButtonTitle: String {
        if promoteBusy {
            return promoteMode == .liveDoc ? "正在沉淀…" : "正在写入…"
        }
        switch promoteMode {
        case .liveDoc: return "保存为文档"
        case .newSheet: return "创建智能表"
        case .appendSheet: return "追加到表格"
        }
    }

    private var promoteTablePreview: some View {
        Group {
            if let table = promoteSourceTable {
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 0) {
                        ForEach(Array(table.columns.prefix(5).enumerated()), id: \.offset) { _, column in
                            Text(column)
                                .font(QMXTypography.label)
                                .foregroundStyle(QMXTheme.textSecondary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.horizontal, QMXSpacing.sm)
                                .padding(.vertical, 6)
                        }
                    }
                    .background(QMXTheme.listSurface)

                    Divider().opacity(0.55)

                    ForEach(Array(table.rows.prefix(3).enumerated()), id: \.offset) { rowIdx, row in
                        HStack(spacing: 0) {
                            ForEach(Array(table.columns.prefix(5).indices), id: \.self) { colIdx in
                                let cell = colIdx < row.count ? row[colIdx] : ""
                                Text(cell.isEmpty ? "—" : cell)
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.horizontal, QMXSpacing.sm)
                                    .padding(.vertical, 5)
                            }
                        }
                        if rowIdx < min(table.rows.count, 3) - 1 {
                            Divider().opacity(0.4)
                        }
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.5)
                )
                if table.totalRows > table.rows.count {
                    Text("表格超过 100 行，本次仅写入前 \(table.rows.count) 行。")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.warning)
                }
            } else {
                Text("未检测到 Markdown 表格；将按单列「内容」生成。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
    }

    private var promoteMappingPreview: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            ForEach(promoteSourceColumns.prefix(6), id: \.self) { source in
                let matched = promoteTargetColumns.first {
                    $0.caseInsensitiveCompare(source) == .orderedSame
                }
                HStack(spacing: QMXSpacing.sm) {
                    Text(source)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Image(systemName: "arrow.right")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(matched ?? "新建列")
                        .font(QMXTypography.caption)
                        .foregroundStyle(matched == nil ? QMXTheme.warning : QMXTheme.accent)
                        .lineLimit(1)
                    Spacer()
                    Text(matched == nil ? "+ 新建列" : "映射")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.vertical, 3)
            }
            if let table = promoteSourceTable, table.totalRows > table.rows.count {
                Text("表格超过 100 行，本次仅追加前 \(table.rows.count) 行。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.warning)
                    .padding(.top, 3)
            }
        }
    }

    // MARK: - Unified 48pt Precision Footer

    private var footer: some View {
        let activeTurn = inputState.isExpanded ? latestTurn : nil
        let hasResult = activeTurn.map {
            !$0.answer.isEmpty || !$0.cards.isEmpty || !$0.media.isEmpty || !$0.sources.isEmpty
        } ?? false
        let actionsEnabled = activeTurn.map { !$0.isStreaming && !brainClient.isGenerating } ?? false

        return HStack(spacing: QMXSpacing.sm) {
            // Left: Result actions or Workspace handoff
            if let turn = activeTurn, hasResult {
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
                                .font(QMXTypography.label)
                            Text("⌘↩")
                                .font(QMXTypography.monoLabel)
                                .opacity(0.75)
                        }
                        .foregroundStyle(QMXTheme.primaryText)
                        .padding(.horizontal, 10)
                        .frame(height: 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.primaryFill)
                        )
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(!actionsEnabled)
                    .opacity(actionsEnabled ? 1 : 0.5)
                    .qmxTooltip(isInsert ? "插入到原应用光标处 (⌘↩)" : "覆盖写回原应用选区 (⌘↩)")
                }

                TurnActionBar(
                    isCopied: copiedAnswer,
                    isPromoted: promotedAnswer,
                    rating: answerRating,
                    promoteLabel: "沉淀",
                    workspaceButtonLabel: "工作区 →",
                    enabled: actionsEnabled,
                    compact: true,
                    onCopy: { copyResult(turn) },
                    onPromote: { openPromoteDrawer(turn) },
                    onRate: !turn.answer.isEmpty ? { rating in rateAnswer(rating, turn: turn) } : nil,
                    onOpenWorkspace: { openCurrentThreadInWorkspace(anchorTurnID: turn.id) }
                )
                .padding(.leading, inputState.ghostWriteTurnId == turn.id ? 0 : -6)
            } else {
                Button {
                    openCurrentThreadInWorkspace(anchorTurnID: latestTurn?.id)
                } label: {
                    Text("打开工作区 →")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .padding(.horizontal, QMXSpacing.sm)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(isOpenWorkspaceHovered ? QMXTheme.accentSoft : .clear)
                        )
                        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
                .buttonStyle(.plain)
                .padding(.leading, -QMXSpacing.sm)
                .onHover { isOpenWorkspaceHovered = $0 }
                .help("在主工作区打开当前对话")
            }

            Spacer(minLength: QMXSpacing.sm)

            // Right: Permission | Merged Model & Thinking | Attach & Send
            HStack(spacing: 5) {
                permissionModeButton

                if brainClient.profiles.isEmpty {
                    Button {
                        NotificationCenter.default.post(name: .qmxOpenSettings, object: "routing")
                    } label: {
                        Text("配置模型")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.accent)
                            .padding(.horizontal, QMXSpacing.sm)
                            .frame(height: 26)
                    }
                    .buttonStyle(.plain)
                    .help("先连接模型服务商并选择对话模型")
                } else {
                    Button {
                        let opening = activeDrawer != .model
                        withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
                            activeDrawer = opening ? .model : .none
                        }
                    } label: {
                        let isOpen = isModelDrawerVisible
                        HStack(spacing: QMXSpacing.xs) {
                            Text(activeModelAndThinkingLabel)
                                .font(QMXTypography.label)
                                .lineLimit(1)
                                .truncationMode(.tail)
                            Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                                .font(QMXTypography.caption)
                                .opacity(0.75)
                        }
                        .foregroundStyle(
                            isOpen
                                ? QMXTheme.accent
                                : (isModelButtonHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        )
                        .padding(.horizontal, 9)
                        .frame(height: 28)
                        .background(
                            Capsule(style: .continuous)
                                .fill(isOpen ? QMXTheme.accentSoft : (isModelButtonHovered ? QMXTheme.quickEntryRowHover : .clear))
                        )
                        .contentShape(Capsule(style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .layoutPriority(0)
                    .onHover { hovering in
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                            isModelButtonHovered = hovering
                        }
                    }
                    .help("切换推理模型与思考深度：\(activeModelAndThinkingLabel)")
                }

                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(width: 0.5, height: 14)
                    .padding(.horizontal, 2)

                QMXDropdownButton(
                    variant: .icon,
                    options: [
                        QMXDropdownOption(
                            id: "attach_file",
                            title: "添加本地文件…",
                            icon: "paperclip"
                        ) {
                            pickAttachmentFile()
                        },
                        QMXDropdownOption(
                            id: "spatial_lasso",
                            title: "屏幕圈选问答",
                            icon: "viewfinder",
                            isDividerBefore: true
                        ) {
                            NotificationCenter.default.post(name: .qmxStartSpatialLasso, object: nil)
                        },
                        QMXDropdownOption(
                            id: "voice_input",
                            title: "语音输入",
                            subtitle: "或长按 ⌥Space",
                            icon: "mic",
                            isDividerBefore: true
                        ) {
                            NotificationCenter.default.post(name: .qmxToggleWalkieTalkie, object: nil)
                        },
                        QMXDropdownOption(
                            id: "toggle_tts",
                            title: brainClient.ttsEnabled ? "关闭朗读回答" : "开启朗读回答",
                            icon: brainClient.ttsEnabled ? "speaker.wave.2.fill" : "speaker.slash"
                        ) {
                            brainClient.setTTSEnabled(!brainClient.ttsEnabled)
                        },
                    ],
                    arrowEdge: .top,
                    minMenuWidth: 196,
                    showChevron: false
                ) {
                    Image(systemName: "paperclip")
                        .font(QMXTypography.body)
                }
                .help("添加文件、屏幕圈选或切换语音工具")

                Button(action: startNewConversation) {
                    Image(systemName: "square.and.pencil")
                        .font(QMXTypography.body)
                }
                .buttonStyle(.qmxIcon)
                .keyboardShortcut("n", modifiers: .command)
                .help("新对话 (⌘N)")

                if brainClient.isGenerating {
                    Button {
                        brainClient.cancelActiveTurn()
                    } label: {
                        Image(systemName: "stop.fill")
                            .font(QMXTypography.caption)
                            .frame(width: 28, height: 28)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(QMXTheme.dangerSoft)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .strokeBorder(QMXTheme.danger.opacity(0.35), lineWidth: 0.75)
                            )
                            .foregroundStyle(QMXTheme.danger)
                    }
                    .buttonStyle(TactileButtonStyle(haptic: .generic))
                    .accessibilityLabel("停止生成")
                    .help("停止生成")
                } else {
                    Button(action: submitMessage) {
                        Image(systemName: "arrow.up")
                            .font(QMXTypography.label)
                            .fontWeight(.bold)
                            .frame(width: 28, height: 28)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(canSend ? QMXTheme.primaryFill : QMXTheme.surfaceRaised)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .strokeBorder(canSend ? .clear : QMXTheme.hairline, lineWidth: 0.5)
                            )
                            .foregroundStyle(canSend ? QMXTheme.primaryText : QMXTheme.textTertiary)
                    }
                    .buttonStyle(TactileButtonStyle(haptic: .generic))
                    .disabled(!canSend)
                    .accessibilityLabel("发送消息")
                    .accessibilityHint(canSend ? "发送当前消息" : "请输入内容后再发送")
                    .help("发送 (⏎)")
                }
            }
        }
        .padding(.horizontal, QuickEntryLayout.chromeInset)
        .frame(height: QuickEntryLayout.footerHeight)
    }

    private var activeModelAndThinkingLabel: String {
        let mode = brainClient.thinkingMode.lowercased()
        switch mode {
        case "off": return "\(activeModelLabel) · 极速"
        case "deep": return "\(activeModelLabel) · 思考"
        default: return activeModelLabel
        }
    }

    private var permissionModeButton: some View {
        let mode = brainClient.permissionMode
        let isHigh = mode.isHighPrivilege
        // High-privilege mode ("完全访问") gets a distinct, persistently visible badge
        // with warning accent + icon + concise scope text (never green, never color-only).
        let tint: Color = isHigh ? QMXTheme.warning : QMXTheme.textSecondary
        let fill: Color = isHigh ? QMXTheme.warningSoft : Color.clear
        let hoverFill: Color = isHigh ? QMXTheme.warningSoft.opacity(1.35) : QMXTheme.quickEntryRowHover
        return QMXDropdownButton(
            variant: .secondary,
            options: AgentPermissionMode.allCases.map { option in
                QMXDropdownOption(
                    id: option.rawValue,
                    title: "\(option.label) · \(option.scopeSummary)",
                    icon: option.icon,
                    iconColor: option.isHighPrivilege ? QMXTheme.warning : nil,
                    isSelected: mode == option
                ) {
                    brainClient.setPermissionMode(option)
                }
            },
            arrowEdge: .top,
            minMenuWidth: 268,
            customTint: tint,
            customFill: fill,
            showBorder: isHigh,
            useCapsule: true,
            hoverFill: hoverFill
        ) {
            HStack(spacing: 5) {
                Image(systemName: mode.icon)
                    .font(QMXTypography.caption)
                Text(mode.label)
                    .font(QMXTypography.label)
                    .fontWeight(isHigh ? .semibold : .regular)
                    .lineLimit(1)
                if isHigh {
                    Text("高权限 · 免确认")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.warning)
                        .lineLimit(1)
                }
            }
        }
        .layoutPriority(isHigh ? 2 : 1)
        .help("Agent 权限范围：\(mode.label)（\(mode.scopeSummary)）")
        .accessibilityLabel("Agent 权限范围：\(mode.label)，\(mode.scopeSummary)")
    }

    private var thinkingModeButton: some View {
        let mode = brainClient.thinkingMode.lowercased()
        let label: String
        let icon: String
        let tint: Color
        let hoverFill: Color
        switch mode {
        case "off":
            label = "极速"
            icon = "bolt.fill"
            tint = QMXTheme.warning
            hoverFill = QMXTheme.warningSoft
        case "deep":
            label = "思考"
            icon = "brain"
            tint = QMXTheme.accent
            hoverFill = QMXTheme.accentSoft
        default:
            label = "自动"
            icon = "sparkles"
            tint = QMXTheme.textSecondary
            hoverFill = QMXTheme.quickEntryRowHover
        }
        let options: [QMXDropdownOption] = [
            QMXDropdownOption(
                id: "off",
                title: "极速",
                subtitle: "关闭深度思考，最快响应",
                icon: "bolt.fill",
                isSelected: mode == "off"
            ) {
                brainClient.setThinkingMode("off")
            },
            QMXDropdownOption(
                id: "auto",
                title: "自动",
                subtitle: "按问题复杂度自动平衡",
                icon: "sparkles",
                isSelected: mode != "off" && mode != "deep"
            ) {
                brainClient.setThinkingMode("auto")
            },
            QMXDropdownOption(
                id: "deep",
                title: "思考",
                subtitle: "深度推理，适合复杂任务",
                icon: "brain",
                isSelected: mode == "deep"
            ) {
                brainClient.setThinkingMode("deep")
            },
        ]
        return QMXDropdownButton(
            variant: .secondary,
            options: options,
            arrowEdge: .top,
            minMenuWidth: 204,
            customTint: tint,
            customFill: Color.clear,
            showBorder: false,
            useCapsule: true,
            hoverFill: hoverFill
        ) {
            HStack(spacing: QMXSpacing.xs) {
                Image(systemName: icon)
                    .font(QMXTypography.caption)
                Text(label)
                    .font(QMXTypography.label)
                    .lineLimit(1)
            }
        }
        .help("切换推理速度与思考深度：极速、自动或思考")
        .accessibilityLabel("思考模式")
    }

    // MARK: - Height Budget & Layout Math

    private var answerLineHeight: CGFloat {
        ceil(CGFloat(answerFontSize) * 1.4) + 3
    }

    private var filesDrawerHeight: CGFloat {
        isFilesDrawerVisible ? 168 : 0
    }

    private var contextPickerDrawerHeight: CGFloat {
        guard isContextPickerVisible else { return 0 }
        return visibleContextCategories.isEmpty ? 276 : 292
    }

    private var skillDrawerHeight: CGFloat {
        isSkillDrawerVisible ? 256 : 0
    }

    private var promoteDrawerHeight: CGFloat {
        isPromoteDrawerVisible ? 268 : 0
    }

    private var modelDrawerHeight: CGFloat {
        guard isModelDrawerVisible else { return 0 }
        let cols = modelDrawerColumns
        let rightCount = cols.right.count + (cols.hasLocalSplit ? 1 : 0)
        let maxRows = max(1, min(4, max(cols.left.count, rightCount)))
        return 39 + 37 + CGFloat(maxRows) * 37 + 28
    }

    private var earlierTurnsExtraHeight: CGFloat {
        let count = earlierTurnsInCurrentThread.count
        guard count > 0 else { return 0 }
        let baseStrip: CGFloat = 34
        guard showEarlierTurnsDrawer else { return baseStrip }
        return baseStrip + min(CGFloat(count) * 104, 240)
    }

    private var reasoningExpandedHeight: CGFloat {
        isReasoningExpanded ? 156 : 0
    }

    private var sourceBarHeight: CGFloat {
        guard let turn = latestTurn else { return 0 }
        let stripMedia = qmxMediaWithoutInlineTables(turn.media, answer: turn.answer, cards: turn.cards)
        guard !turn.sources.isEmpty || !stripMedia.isEmpty else { return 0 }
        if !showSourcesDrawer {
            return 34
        }
        var expanded: CGFloat = 42
        if !turn.sources.isEmpty { expanded += 36 }
        if !stripMedia.isEmpty { expanded += 96 }
        return expanded
    }

    private var cardsBarHeight: CGFloat {
        guard let turn = latestTurn, !turn.cards.isEmpty else { return 0 }
        let rawHeight: CGFloat
        if cardsContentHeight > 0 {
            rawHeight = cardsContentHeight
        } else {
            rawHeight = turn.cards.reduce(CGFloat(0)) { total, card in
                let lineCount = max(1, card.contentMarkdown.components(separatedBy: "\n").count)
                let body = CGFloat(min(lineCount, 12)) * 18
                let tableExtra: CGFloat = card.contentMarkdown.contains("|") ? 40 : 0
                let actions: CGFloat = card.actions.isEmpty ? 0 : 30
                return total + 12 + 20 + 8 + body + tableExtra + actions + 12 + 8
            }
        }
        return min(rawHeight, maxCardsContentHeight)
    }

    private var maxCardsContentHeight: CGFloat {
        let visibleHeight = NSScreen.main?.visibleFrame.height ?? 960
        let prompt = promptBlockHeight
        let promptSpacing: CGFloat = prompt > 0 ? 10 : 0
        let sourceGap: CGFloat = sourceBarHeight > 0 ? 10 : 0
        let answerCap = max(
            120,
            min(CGFloat(answerMaxLines) * answerLineHeight, visibleHeight * 0.35)
        )
        let answerBlock: CGFloat = answerContentHeight > 0 ? (min(answerContentHeight, answerCap) + 10) : 0
        let budget = visibleHeight - 24 - QuickEntryLayout.panelChrome - inputExtraHeight
            - contextStripHeight - filesDrawerHeight - contextPickerDrawerHeight - skillDrawerHeight
            - promoteDrawerHeight - modelDrawerHeight - errorBannerHeight - earlierTurnsExtraHeight - reasoningExpandedHeight
            - 36 - prompt - promptSpacing - foldedStatusHeight - answerBlock
            - sourceBarHeight - sourceGap - 24
        return max(160, floor(budget))
    }

    private var errorBannerHeight: CGFloat {
        brainClient.errorBannerText.isEmpty ? 0 : 40
    }

    private var inputExtraHeight: CGFloat {
        let raw = QuickEntryLayout.inputExtraHeight(for: inputState.text)
        // While a palette drawer is open, keep the locked draft compact so small screens
        // prioritize candidate list scrolling instead of expanding both regions simultaneously.
        if isSkillDrawerVisible || isContextPickerVisible {
            return min(raw, 24)
        }
        return raw
    }

    private var promptLines: Int {
        guard let prompt = latestTurn?.prompt, !prompt.isEmpty else { return 0 }
        let font = NSFont.systemFont(ofSize: 16, weight: .semibold)
        let size = (prompt as NSString).boundingRect(
            with: NSSize(width: QuickEntryLayout.answerWidth, height: CGFloat.greatestFiniteMagnitude),
            options: [.usesLineFragmentOrigin, .usesFontLeading], attributes: [.font: font]
        )
        return max(1, Int(ceil(size.height / (font.ascender - font.descender + font.leading))))
    }

    private var promptBlockHeight: CGFloat {
        let lines = promptLines
        guard lines > 0 else { return 0 }
        return CGFloat(min(lines, expandedPrompt ? 6 : 3)) * 24 + 8 + (lines > 3 ? 24 : 0)
    }

    private var foldedStatusHeight: CGFloat {
        (foldedStatusSummary != nil && hasAnswer) ? 24 : 0
    }

    private var maxLinesContentHeight: CGFloat {
        let visibleHeight = NSScreen.main?.visibleFrame.height ?? 960
        let prompt = promptBlockHeight
        let promptSpacing: CGFloat = prompt > 0 ? 12 : 0
        let sourceGap: CGFloat = sourceBarHeight > 0 ? 12 : 0
        let cardsGap: CGFloat = cardsBarHeight > 0 ? 12 : 0
        let screenCap = max(
            160,
            visibleHeight - 24 - QuickEntryLayout.panelChrome - inputExtraHeight - 36 - prompt - promptSpacing
                - foldedStatusHeight - contextStripHeight - filesDrawerHeight - contextPickerDrawerHeight - skillDrawerHeight
                - promoteDrawerHeight - modelDrawerHeight - earlierTurnsExtraHeight - reasoningExpandedHeight
                - sourceBarHeight - sourceGap - cardsBarHeight - cardsGap - errorBannerHeight
        )
        return min(CGFloat(answerMaxLines) * answerLineHeight, screenCap)
    }

    private var drawerChromeHeight: CGFloat {
        filesDrawerHeight
            + contextPickerDrawerHeight
            + skillDrawerHeight
            + promoteDrawerHeight
            + modelDrawerHeight
            + reasoningExpandedHeight
            + (showEarlierTurnsDrawer ? max(0, earlierTurnsExtraHeight - 34) : 0)
            + (showSourcesDrawer ? max(0, sourceBarHeight - 34) : 0)
    }

    private var baseSourceBarHeight: CGFloat {
        guard let turn = latestTurn else { return 0 }
        let stripMedia = qmxMediaWithoutInlineTables(turn.media, answer: turn.answer, cards: turn.cards)
        return (!turn.sources.isEmpty || !stripMedia.isEmpty) ? 34 : 0
    }

    private var naturalAnswerChatHeight: CGFloat {
        let baseChrome = contextStripHeight + errorBannerHeight
        let historyHeader: CGFloat = earlierTurnsInCurrentThread.isEmpty ? 0 : 34
        let thinkingBase = QuickEntryLayout.compactThinkingHeight(
            promptHeight: promptBlockHeight + historyHeader,
            attachmentBarHeight: baseChrome,
            inputExtraHeight: inputExtraHeight
        )
        let measured = answerContentHeight
        guard measured > 0 || cardsBarHeight > 0 else {
            return thinkingBase
        }
        let promptBlock = promptBlockHeight
        let promptSpacing: CGFloat = promptBlock > 0 ? 12 : 0
        let sourceGap: CGFloat = baseSourceBarHeight > 0 ? 12 : 0
        let cardsGap: CGFloat = cardsBarHeight > 0 ? 12 : 0
        let capped = min(measured, maxLinesContentHeight)
        let answerBlock: CGFloat = capped > 0 ? (capped + 12) : 0
        let stage = 36 + historyHeader + promptBlock + promptSpacing + foldedStatusHeight + answerBlock
            + baseSourceBarHeight + sourceGap + cardsBarHeight + cardsGap
            + baseChrome
        return max(
            thinkingBase,
            QuickEntryLayout.panelChrome + inputExtraHeight + stage
        )
    }

    private var chatHeight: CGFloat {
        let baseChrome = contextStripHeight + errorBannerHeight
        if !inputState.isExpanded {
            return QuickEntryLayout.idleHeight + baseChrome + drawerChromeHeight + inputExtraHeight
        }
        let historyHeader: CGFloat = earlierTurnsInCurrentThread.isEmpty ? 0 : 34
        let thinkingBase = QuickEntryLayout.compactThinkingHeight(
            promptHeight: promptBlockHeight + historyHeader,
            attachmentBarHeight: baseChrome,
            inputExtraHeight: inputExtraHeight
        )
        let hasCards = !(latestTurn?.cards.isEmpty ?? true)
        if isThinking || ((latestTurn?.answer.isEmpty ?? true) && !hasCards) {
            return thinkingBase + drawerChromeHeight
        }
        let natural = naturalAnswerChatHeight
        return max(thinkingBase, natural) + drawerChromeHeight
    }

    private func completeRevealIfReady() {
        guard !brainClient.isGenerating else { return }
        let count = latestTurn?.answer.count ?? -1
        guard count >= 0, caughtUpAnswerCount == count else { return }
        answerRevealFinished = true
        onDesiredHeightChange(chatHeight, true)
    }

    static func completedStatusSummary(toolLabel: String, elapsedSec: Double) -> String {
        let sec = String(format: "%.1fs", max(0.1, elapsedSec))
        let trimmed = toolLabel
            .trimmingCharacters(in: CharacterSet(charactersIn: "…. "))
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return "已完成 · \(sec)"
        }
        let withoutPrefix = trimmed.hasPrefix("正在")
            ? String(trimmed.dropFirst(2)).trimmingCharacters(in: .whitespaces)
            : trimmed
        let completedPhrase: String
        if withoutPrefix.contains("思考与调度") || withoutPrefix == "思考" {
            completedPhrase = "已完成思考"
        } else if withoutPrefix.contains("联网检索") || withoutPrefix.contains("搜索") {
            completedPhrase = "已\(withoutPrefix)"
        } else if withoutPrefix.hasPrefix("已") {
            completedPhrase = withoutPrefix
        } else {
            completedPhrase = "已完成\(withoutPrefix)"
        }
        return "\(completedPhrase) · \(sec)"
    }

    // MARK: - Unified Conversation Projection & History

    private var latestTurn: LiveTurn? {
        if let cachedLatestTurn {
            return cachedLatestTurn
        }
        if QMXTheme.isHeadlessDump {
            return ConversationTurnProjection.latestTurn(
                from: brainClient.messages,
                workspaceStore: workspaceStore,
                currentThreadId: brainClient.currentThreadId
            )
        }
        return nil
    }

    private var activeQuickEntryThreadID: String? {
        ConversationTurnProjection.activeThreadID(
            workspaceStore: workspaceStore,
            currentThreadId: brainClient.currentThreadId
        )
    }

    private var earlierTurnsInCurrentThread: [WorkspaceItem] {
        ConversationTurnProjection.earlierTurns(
            workspaceStore: workspaceStore,
            currentThreadId: brainClient.currentThreadId,
            latestTurnID: latestTurn?.id
        )
    }

    @ViewBuilder
    private func earlierTurnsStrip(_ turns: [WorkspaceItem]) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(spacing: QMXSpacing.sm) {
                Button {
                    withAnimation(QMXMotion.animation(showEarlierTurnsDrawer ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion)) {
                        showEarlierTurnsDrawer.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "clock.arrow.circlepath")
                            .font(QMXTypography.caption)
                            .foregroundStyle(showEarlierTurnsDrawer ? QMXTheme.accent : QMXTheme.textTertiary)
                        Text("前 \(turns.count) 轮历史")
                            .font(QMXTypography.label)
                            .monospacedDigit()
                        Image(systemName: showEarlierTurnsDrawer ? "chevron.up" : "chevron.down")
                            .font(QMXTypography.caption)
                    }
                    .foregroundStyle(showEarlierTurnsDrawer ? QMXTheme.accent : QMXTheme.textSecondary)
                    .padding(.horizontal, QMXSpacing.sm)
                    .frame(height: 24)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(showEarlierTurnsDrawer ? QMXTheme.accentSoft : QMXTheme.quickEntryKeycapFill)
                    )
                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
                .buttonStyle(.plain)

                Spacer(minLength: QMXSpacing.sm)

                Button {
                    openCurrentThreadInWorkspace(anchorTurnID: turns.first?.id)
                } label: {
                    Text("在工作区查看全部 →")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.accent)
                }
                .buttonStyle(.plain)
            }

            if showEarlierTurnsDrawer {
                VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                    ForEach(turns) { item in
                        VStack(alignment: .leading, spacing: 6) {
                            if !item.prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                Text(item.prompt)
                                    .font(QMXTypography.cardTitle)
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(3)
                            }
                            if !item.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                TurnRenderer(
                                    text: item.body,
                                    turnID: item.id,
                                    isStreaming: false,
                                    settledOnly: true,
                                    density: .compact,
                                    fontSize: 13.5,
                                    tableMedia: (item.media ?? []).filter(\.isMarkdownTable)
                                )
                            }
                            HStack(spacing: QMXSpacing.ms) {
                                Button {
                                    copyText(QMXCardMarkers.strip(item.body))
                                    copiedEarlierTurnID = item.id
                                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                                        if copiedEarlierTurnID == item.id { copiedEarlierTurnID = nil }
                                    }
                                } label: {
                                    Text(copiedEarlierTurnID == item.id ? "已复制" : "复制")
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(copiedEarlierTurnID == item.id ? QMXTheme.success : QMXTheme.textTertiary)
                                }
                                .buttonStyle(.plain)

                                Button {
                                    openCurrentThreadInWorkspace(anchorTurnID: item.id)
                                } label: {
                                    Text("定位到此轮 →")
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(QMXTheme.accent)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(QMXSpacing.ms)
                        .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
                    }
                }
                .transition(reduceMotion ? .identity : .opacity)
            }
            Divider().opacity(0.45)
        }
    }

    private func openCurrentThreadInWorkspace(anchorTurnID: String?) {
        let tid = workspaceStore.ensureActiveBrainThreadID()
        let handoff = WorkspaceHandoff(
            threadID: tid,
            anchorTurnID: anchorTurnID,
            source: "quick_entry"
        )
        NotificationCenter.default.post(name: .qmxOpenWorkspace, object: handoff)
    }

    private func syncDraftFromKernel() {
        guard let tid = activeQuickEntryThreadID else { return }
        let draft = workspaceStore.draft(for: tid)
        isSyncingQuickEntryDraft = true
        if inputState.text != draft.text { inputState.text = draft.text }
        if inputState.stagedAttachments != draft.attachments { inputState.stagedAttachments = draft.attachments }
        if inputState.contextRefs != draft.contextRefs { inputState.contextRefs = draft.contextRefs }
        if inputState.selectedSkillIDs != draft.selectedSkillIDs { inputState.selectedSkillIDs = draft.selectedSkillIDs }
        isSyncingQuickEntryDraft = false
    }

    private func persistDraftToKernel() {
        guard !isSyncingQuickEntryDraft else { return }
        guard let tid = activeQuickEntryThreadID else { return }
        workspaceStore.updateDraft(for: tid) { draft in
            draft.text = inputState.text
            draft.attachments = inputState.stagedAttachments
            draft.contextRefs = inputState.contextRefs
            draft.selectedSkillIDs = inputState.selectedSkillIDs
        }
    }

    private var hasAnswer: Bool {
        !(latestTurn?.answer.isEmpty ?? true)
    }

    private var isThinking: Bool {
        let hasCards = !(latestTurn?.cards.isEmpty ?? true)
        return brainClient.isGenerating && !hasAnswer && !hasCards
    }

    private var activeModelLabel: String {
        let raw: String
        if let profile = brainClient.profiles.first(where: { $0.name == brainClient.activeProfile }) {
            raw = profile.displayModelName
        } else {
            raw = brainClient.activeProfile.isEmpty ? "未选择模型" : brainClient.activeProfile
        }
        return raw.count > 22 ? String(raw.prefix(21)) + "…" : raw
    }

    private var canSend: Bool {
        brainClient.phase == .connected &&
        !brainClient.profiles.isEmpty &&
        inputState.uploadingNames.isEmpty &&
        (!inputState.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
         !inputState.stagedAttachments.isEmpty ||
         !inputState.selectedSkillIDs.isEmpty)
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

    private func startNewConversation() {
        answerContentHeight = 0
        turnStartedAt = nil
        lastToolLabel = ""
        foldedStatusSummary = nil
        showEarlierTurnsDrawer = false
        showSourcesDrawer = false
        isReasoningExpanded = false
        recalledHistoryCursor = nil
        answerRevealFinished = reduceMotion || QMXTheme.isHeadlessDump
        caughtUpAnswerCount = -1
        copiedAnswer = false
        answerRating = nil
        inputState.forceExpanded = false
        isSyncingQuickEntryDraft = true
        inputState.resetForNewMessage()
        isSyncingQuickEntryDraft = false
        inputState.uploadingNames = []
        inputState.ghostWriteTurnId = nil
        inputState.activeTurnMode = nil
        inputState.activeSourceText = nil
        inputState.activeSourceAt = nil
        inputState.sourceContext = nil
        activeDrawer = .none
        removeContextPickerKeyMonitor()
        contextPickerQuery = ""
        contextCategoryFilter = "all"
        _ = workspaceStore.startNewBrainThread()
        cachedLatestTurn = nil
        scrollController.resetForNewTurn()
        inputState.focusRequestToken = UUID()
        onDesiredHeightChange(QuickEntryLayout.idleHeight, true)
    }

    private func submitMessage() {
        let text = inputState.text
        let attachments = inputState.stagedAttachments
        let selectedSkillIDs = inputState.selectedSkillIDs
        let selectionContext = inputState.capturedSelection
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                || !attachments.isEmpty || !selectedSkillIDs.isEmpty else {
            return
        }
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
        var contextRefsPayload = inputState.contextRefs.map(\.payload)
        if let doc = inputState.linkedLiveDoc,
           !contextRefsPayload.contains(where: {
               ($0["kind"] as? String) == "live_doc" && ($0["ref"] as? String) == doc.path
           }) {
            var ref: [String: Any] = [
                "kind": "live_doc",
                "ref": doc.path,
                "mode": "explicit",
            ]
            if !doc.revision.isEmpty {
                ref["revision"] = doc.revision
            }
            contextRefsPayload.append(ref)
        }

        let outgoingPrompt: String
        if let selectionContext {
            outgoingPrompt = GhostWriteEngine.formatPromptWithSelection(userPrompt: text, selection: selectionContext)
        } else if let doc = inputState.linkedLiveDoc,
                  !doc.selectedText.isEmpty,
                  !text.contains(doc.selectedText) {
            outgoingPrompt = "选中段落：\n> \(doc.selectedText.replacingOccurrences(of: "\n", with: "\n> "))\n\n" + text
        } else {
            outgoingPrompt = text
        }

        let workerSlug = inputState.targetWorkerSlug
        let isWorkerTest = inputState.isWorkerTest
        let allowWorkerMentionFallback = !inputState.suppressWorkerMentionFallback

        inputState.forceExpanded = true
        isSyncingQuickEntryDraft = true
        inputState.resetForNewMessage()
        isSyncingQuickEntryDraft = false
        recalledHistoryCursor = nil
        closeActiveDrawer(restoreInputFocus: false)

        let activeThreadID = workspaceStore.ensureActiveBrainThreadID()
        workspaceStore.clearDraft(for: activeThreadID)
        let turnId = brainClient.sendText(
            outgoingPrompt,
            attachments: attachments,
            turnMode: effectiveMode,
            sourceText: effectiveSource,
            contextRefs: contextRefsPayload,
            skillIDs: selectedSkillIDs,
            workerSlug: workerSlug,
            allowWorkerMentionFallback: allowWorkerMentionFallback,
            threadId: activeThreadID
        )
        if let turnId {
            workspaceStore.registerTurn(turnId, inThread: activeThreadID, displayPrompt: outgoingPrompt)
        }
        if isWorkerTest {
            brainClient.armWorkerTestTurn(turnId)
        }
        inputState.isWorkerTest = false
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
            onDesiredHeightChange(chatHeight, false)
            Task {
                for url in urls {
                    let attachment = await brainClient.uploadArtifact(fileURL: url)
                    inputState.uploadingNames.removeAll { $0 == url.lastPathComponent }
                    if let attachment {
                        inputState.stagedAttachments.append(attachment)
                    }
                    onDesiredHeightChange(chatHeight, true)
                }
            }
        }
        inputState.focusRequestToken = UUID()
    }

    private func uploadPastedImage(_ data: Data) async {
        let name = "粘贴图片-\(UUID().uuidString.prefix(4)).png"
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx_paste_\(UUID().uuidString.prefix(8)).png")
        inputState.uploadingNames.append(name)
        onDesiredHeightChange(chatHeight, false)
        try? data.write(to: tmp)
        if let attachment = await brainClient.uploadArtifact(fileURL: tmp) {
            inputState.stagedAttachments.append(attachment)
        }
        inputState.uploadingNames.removeAll { $0 == name }
        try? FileManager.default.removeItem(at: tmp)
        onDesiredHeightChange(chatHeight, true)
    }
}
