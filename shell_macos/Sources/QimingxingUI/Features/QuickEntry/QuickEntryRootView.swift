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

    @AppStorage("qmx.answerFontSize") private var answerFontSize: Double = 16
    @AppStorage("qmx.answerMaxLines") private var answerMaxLines: Int = 30
    @State private var appeared = QMXTheme.isHeadlessDump
    @State private var answerContentHeight: CGFloat = 0
    @State private var cardsContentHeight: CGFloat = 0
    @State private var turnPeakHeight: CGFloat = 0
    @State private var answerRevealFinished = QMXTheme.isHeadlessDump
    @State private var caughtUpAnswerCount = -1
    @State private var copiedAnswer = false
    @State private var promotedAnswer = false
    @State private var answerRating: String?
    @State private var isDropTargeted = false
    @State private var showFilesDrawer = false
    @State private var filesFilterQuery = ""
    @State private var showModelDrawer = false
    @State private var isModelButtonHovered = false
    @State private var hoveredModelProfileName: String? = nil
    @State private var showSourcesDrawer = false
    @State private var showReasoningDetail = false
    @State private var showContextPicker = false
    @State private var showSkillDrawer = false
    @State private var skillQuery = ""
    @State private var skillCandidates: [DiscoverableSkill] = []
    @State private var skillSelectedIndex = 0
    @State private var isLoadingSkills = false
    @State private var isSkillButtonHovered = false
    @State private var contextPickerQuery = ""
    @State private var contextCandidates: [QuickEntryContextCandidate] = []
    @State private var contextPickerLoading = false
    @State private var contextPickerSelectedIndex = 0
    @State private var hoveredContextCandidateId: String? = nil
    @State private var isAtButtonHovered = false
    @State private var contextPickerKeyMonitor: Any?
    @FocusState private var isContextPickerFocused: Bool
    @State private var showPromoteDrawer = false
    @State private var promoteMode: QuickEntryPromoteMode = .liveDoc
    @State private var promoteTitle = ""
    @State private var promoteTargetSheet = ""
    @State private var promoteTargetColumns: [String] = []
    @State private var promoteTargetSchema: [[String: Any]] = []
    @State private var promoteTargetRevision = ""
    @State private var promoteBusy = false
    @State private var promoteNote = ""
    @State private var promoteNoteIsError = false
    @State private var cachedLatestTurn: LiveTurn?
    @State private var turnStartedAt: Date?
    @State private var lastToolLabel: String = ""
    @State private var foldedStatusSummary: String?
    @State private var showEarlierTurnsDrawer = false
    @State private var copiedEarlierTurnID: String? = nil
    @State private var isSyncingQuickEntryDraft = false
    @StateObject private var scrollController = SmartAutoScrollController()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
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
                    )
                ]
            }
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
        .onReceive(brainClient.$messages) { messages in
            cachedLatestTurn = ConversationTurnProjection.latestTurn(
                from: messages,
                workspaceStore: workspaceStore,
                currentThreadId: brainClient.currentThreadId
            )
            if hasAnswer && foldedStatusSummary == nil, let started = turnStartedAt {
                let elapsed = max(0.1, Date().timeIntervalSince(started))
                let summary = Self.completedStatusSummary(toolLabel: lastToolLabel, elapsedSec: elapsed)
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
        .onChange(of: brainClient.toolStatusText) { newStatus in
            let trimmed = newStatus.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                lastToolLabel = trimmed
            }
        }
        .onChange(of: chatHeight) { height in
            onDesiredHeightChange(height, false)
        }
        .onChange(of: cardsContentHeight) { _ in
            if !brainClient.isGenerating {
                turnPeakHeight = naturalAnswerChatHeight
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
                    turnPeakHeight = 0
                    foldedStatusSummary = nil
                }
                onDesiredHeightChange(chatHeight, false)
            } else {
                // The answer is done: keep the caret in the composer so the
                // next question can be typed immediately.
                inputState.focusRequestToken = UUID()
            }
            if !inputState.isExpanded {
                onDesiredHeightChange(QuickEntryLayout.idleHeight, true)
            } else if reduceMotion || QMXTheme.isHeadlessDump {
                answerRevealFinished = true
                if !generating {
                    turnPeakHeight = naturalAnswerChatHeight
                }
                onDesiredHeightChange(chatHeight, !generating)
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
                onDesiredHeightChange(QuickEntryLayout.idleHeight, true)
            }
        }
        .onChange(of: inputState.layoutToken) { _ in
            onDesiredHeightChange(chatHeight, false)
        }
        .onChange(of: latestTurn?.id) { _ in
            answerContentHeight = 0
            cardsContentHeight = 0
            turnPeakHeight = 0
            answerRevealFinished = reduceMotion || QMXTheme.isHeadlessDump
            caughtUpAnswerCount = -1
            copiedAnswer = false
            promotedAnswer = false
            showSourcesDrawer = false
            showReasoningDetail = false
            answerRating = nil
            turnStartedAt = brainClient.isGenerating ? Date() : nil
            lastToolLabel = ""
            foldedStatusSummary = nil
            scrollController.resetForNewTurn()
            onDesiredHeightChange(chatHeight, false)
        }
        .onChange(of: answerFontSize) { _ in
            answerContentHeight = 0
            cardsContentHeight = 0
            turnPeakHeight = 0
        }
        .onChange(of: inputState.text) { newValue in
            if let trigger = ComposerPaletteModel.trigger(in: newValue, mode: .resourceMention),
               !isContextPickerVisible {
                inputState.text = trigger.textByRemoving(from: newValue)
                openContextPicker(query: trigger.query)
            } else if let trigger = ComposerPaletteModel.trigger(in: newValue, mode: .skillInvocation),
                      !showSkillDrawer {
                inputState.text = trigger.textByRemoving(from: newValue)
                openSkillDrawer(query: trigger.query)
            }
            persistDraftToKernel()
            onDesiredHeightChange(chatHeight, false)
        }
        .onChange(of: inputState.stagedAttachments) { _ in
            persistDraftToKernel()
        }
        .onChange(of: inputState.contextRefs) { _ in
            persistDraftToKernel()
        }
        .onChange(of: inputState.selectedSkillIDs) { _ in
            persistDraftToKernel()
        }
        .onChange(of: showFilesDrawer) { _ in
            onDesiredHeightChange(chatHeight, true)
        }
        .onChange(of: showModelDrawer) { _ in
            onDesiredHeightChange(chatHeight, true)
        }
        .onChange(of: showContextPicker) { _ in
            onDesiredHeightChange(chatHeight, true)
        }
        .onChange(of: showSkillDrawer) { _ in
            onDesiredHeightChange(chatHeight, true)
        }
        .onChange(of: showPromoteDrawer) { _ in
            onDesiredHeightChange(chatHeight, true)
        }
        .onChange(of: inputState.contextRefs.count) { _ in
            onDesiredHeightChange(chatHeight, false)
        }
        .onChange(of: showSourcesDrawer) { _ in
            onDesiredHeightChange(chatHeight, true)
        }
        .onChange(of: showReasoningDetail) { _ in
            onDesiredHeightChange(chatHeight, true)
        }
        .onChange(of: inputState.stagedAttachments.count) { count in
            if count == 0 && inputState.uploadingNames.isEmpty {
                showFilesDrawer = false
            }
            onDesiredHeightChange(chatHeight, false)
        }
        .onChange(of: inputState.linkedLiveDoc) { _ in
            onDesiredHeightChange(chatHeight, false)
        }
        .onChange(of: inputState.uploadingNames.count) { _ in
            onDesiredHeightChange(chatHeight, false)
        }
        .onChange(of: brainClient.errorBannerText) { _ in
            onDesiredHeightChange(chatHeight, false)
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
                .layoutPriority(2)

            if contextStripHeight > 0 {
                Divider().opacity(0.6)
                silentContextStrip
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if showFilesDrawer && totalAttachedFileCount > 0 {
                Divider().opacity(0.6)
                filesManagementDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if isContextPickerVisible {
                Divider().opacity(0.6)
                contextPickerDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .top, reduceMotion: reduceMotion))
            }

            if showSkillDrawer {
                Divider().opacity(0.6)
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
                Divider().opacity(0.6)
                liveStage
                    .frame(minHeight: 0, maxHeight: .infinity, alignment: .topLeading)
                    .clipped()
                    .layoutPriority(0)
                    .transition(reduceMotion ? .opacity : .asymmetric(insertion: .opacity.combined(with: .offset(y: 4)), removal: .opacity))
            } else {
                Spacer(minLength: 0)
            }

            if showPromoteDrawer {
                Divider().opacity(0.6)
                promoteDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .bottom, reduceMotion: reduceMotion))
            }

            if (showModelDrawer || previewShowModelDrawer) && !brainClient.profiles.isEmpty {
                Divider().opacity(0.6)
                modelPickerDrawer
                    .layoutPriority(2)
                    .transition(QMXMotion.drawerTransition(edge: .bottom, reduceMotion: reduceMotion))
            }

            Divider().opacity(0.6)
            footer
                .background(QMXTheme.listSurface)
                .layoutPriority(2)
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

    // MARK: Input (Stitch Screen 15 · 64pt Header + Subtle esc Keycap)

    private var inputRow: some View {
        HStack(alignment: .center, spacing: 12) {
            MorningStarMark(size: 19, color: QMXTheme.textPrimary)

            ChineseIMETextView(
                text: $inputState.text,
                focusToken: inputState.focusRequestToken,
                fontSize: 17,
                placeholder: "问启明星任何问题；@ 引用资料，/ 使用技能…",
                onSubmit: { submitMessage() },
                onEscape: { handleEscapeAction() },
                onKeyCommand: { key in handlePaletteKey(key) },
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
                Button {
                    if isContextPickerVisible {
                        closeContextPicker()
                    } else {
                        openContextPicker()
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "at")
                            .font(QMXTypography.label)
                        if !inputState.contextRefs.isEmpty {
                            Text("\(inputState.contextRefs.count)")
                                .font(QMXTypography.caption)
                                .monospacedDigit()
                        }
                    }
                    .foregroundStyle(
                        isContextPickerVisible || isAtButtonHovered || !inputState.contextRefs.isEmpty
                            ? QMXTheme.textPrimary
                            : QMXTheme.textSecondary
                    )
                    .padding(.horizontal, 8)
                    .frame(height: 26)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(
                                isContextPickerVisible
                                    ? QMXTheme.quickEntryPillFillActive
                                    : (isAtButtonHovered ? QMXTheme.quickEntryPillFill : QMXTheme.quickEntryKeycapFill)
                            )
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                    )
                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
                .buttonStyle(.plain)
                .onHover { isAtButtonHovered = $0 }
                .help("引用工作区上下文 (@)")

                Button {
                    if showSkillDrawer { closeSkillDrawer() } else { openSkillDrawer() }
                } label: {
                    HStack(spacing: 4) {
                        Text("/")
                            .font(QMXTypography.monoLabel)
                            .fontWeight(.semibold)
                        if !inputState.selectedSkillIDs.isEmpty {
                            Text("\(inputState.selectedSkillIDs.count)")
                                .font(QMXTypography.caption)
                                .monospacedDigit()
                        }
                    }
                    .foregroundStyle(
                        showSkillDrawer || isSkillButtonHovered || !inputState.selectedSkillIDs.isEmpty
                            ? QMXTheme.textPrimary
                            : QMXTheme.textSecondary
                    )
                    .padding(.horizontal, 8)
                    .frame(height: 26)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(
                                showSkillDrawer
                                    ? QMXTheme.quickEntryPillFillActive
                                    : (isSkillButtonHovered ? QMXTheme.quickEntryPillFill : QMXTheme.quickEntryKeycapFill)
                            )
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                    )
                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
                .buttonStyle(.plain)
                .onHover { isSkillButtonHovered = $0 }
                .help("选择技能 (/)")

                Button(action: handleEscapeAction) {
                    Text("esc")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.quickEntryKeycapFill)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                        )
                        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
                .buttonStyle(.plain)
                .help("关闭 (Esc)")
            }
        }
        .padding(.horizontal, 20)
        .frame(height: QuickEntryLayout.inputHeight + inputExtraHeight)
    }

    private func handleEscapeAction() {
        if showSkillDrawer {
            closeSkillDrawer()
            return
        }
        if showContextPicker {
            closeContextPicker()
            return
        }
        if showPromoteDrawer {
            closePromoteDrawer()
            return
        }
        if showModelDrawer || showFilesDrawer || showSourcesDrawer {
            withAnimation(QMXMotion.animation(.qmxExit, reduceMotion: reduceMotion)) {
                showModelDrawer = false
                showFilesDrawer = false
                showSourcesDrawer = false
            }
            return
        }
        onClose()
    }

    // MARK: 1A Single-Line Silent Context Strip + Full-Width 2-Column Files Drawer (Screens 15 & 16)

    private var totalAttachedFileCount: Int {
        inputState.stagedAttachments.count + inputState.uploadingNames.count
    }

    private var showsInsertChip: Bool {
        inputState.activeTurnMode == .insert && inputState.sourceContext != nil
    }

    private var hasContextStrip: Bool {
        !inputState.contextRefs.isEmpty
            || !inputState.selectedSkillIDs.isEmpty
            || inputState.linkedLiveDoc != nil
            || inputState.capturedSelection != nil
            || showsInsertChip
            || totalAttachedFileCount > 0
    }

    private var contextStripHeight: CGFloat {
        hasContextStrip ? 36 : 0
    }

    private var filesDrawerHeight: CGFloat {
        (showFilesDrawer && totalAttachedFileCount > 0) ? 168 : 0
    }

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

    private var modelDrawerHeight: CGFloat {
        guard (showModelDrawer || previewShowModelDrawer) && !brainClient.profiles.isEmpty else { return 0 }
        let cols = modelDrawerColumns
        let rightCount = cols.right.count + (cols.hasLocalSplit ? 1 : 0)
        let maxRows = max(1, min(4, max(cols.left.count, rightCount)))
        return 37 + CGFloat(maxRows) * 34 + 16
    }

    private var silentContextStrip: some View {
        HStack(spacing: 10) {
            if !inputState.selectedSkillIDs.isEmpty {
                skillChips
            }

            if let slug = inputState.targetWorkerSlug,
               let worker = contextCandidates.first(where: { $0.kind == "worker" && $0.ref == slug }) {
                HStack(spacing: 6) {
                    Image(systemName: "person.crop.circle.badge.checkmark")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                    Text("派给：\(worker.title)")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .lineLimit(1)
                    Button {
                        removeInsertedWorkerMention()
                        inputState.targetWorkerSlug = nil
                        inputState.suppressWorkerMentionFallback = true
                        onDesiredHeightChange(chatHeight, true)
                    } label: {
                        Image(systemName: "xmark")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .buttonStyle(.plain)
                    .help("取消派给此专职助手")
                }
            }

            if !inputState.contextRefs.isEmpty {
                contextRefsChip
            }

            if let doc = inputState.linkedLiveDoc {
                HStack(spacing: 6) {
                    Image(systemName: "doc.text")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(QMXTheme.accent)
                    Text(doc.summaryLabel)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.accent)
                        .lineLimit(1)
                    Button {
                        inputState.linkedLiveDoc = nil
                        onDesiredHeightChange(chatHeight, true)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .buttonStyle(.plain)
                    .help("取消关联当前文档")
                }
            } else if let sel = inputState.capturedSelection {
                HStack(spacing: 6) {
                    Image(systemName: "text.cursor")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(QMXTheme.accent)
                    Text(sel.summaryLabel)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                    Button {
                        inputState.capturedSelection = nil
                        onDesiredHeightChange(chatHeight, true)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .buttonStyle(.plain)
                    .help("取消引用选区")
                }
            } else if showsInsertChip {
                HStack(spacing: 6) {
                    Image(systemName: "text.insert")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(QMXTheme.accent)
                    Text("\(inputState.sourceContext?.appName ?? "当前应用") · 光标插入")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                    Button {
                        resetActiveTurnContext()
                        onDesiredHeightChange(chatHeight, true)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .buttonStyle(.plain)
                    .help("取消插入模式")
                }
            } else if totalAttachedFileCount > 0 {
                HStack(spacing: 6) {
                    Image(systemName: "paperclip")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(QMXTheme.accent)
                    Text("已附加本地文件上下文")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                }
            }

            Spacer(minLength: 8)

            if totalAttachedFileCount > 0 {
                Button {
                    let opening = !showFilesDrawer
                    withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
                        showFilesDrawer.toggle()
                        if showFilesDrawer { showModelDrawer = false }
                    }
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "paperclip")
                            .font(.system(size: 11, weight: .medium))
                        Text("\(totalAttachedFileCount) 个文件 \(showFilesDrawer ? "▴" : "▾")")
                            .font(.system(size: 12, weight: .medium, design: .monospaced))
                            .monospacedDigit()
                    }
                    .foregroundStyle(showFilesDrawer ? Color.white : QMXTheme.accent)
                    .padding(.horizontal, 8)
                    .frame(height: 24)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                            .fill(showFilesDrawer ? QMXTheme.accent : QMXTheme.accentSoft)
                    )
                }
                .buttonStyle(.plain)
                .help("展开/收起多文件管理抽屉")
            }

            if let mode = inputState.activeTurnMode {
                Text("·")
                    .foregroundStyle(QMXTheme.borderSubtle)
                Button {
                    resetActiveTurnContext()
                } label: {
                    Text("\(mode.label)模式")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .help("点击重置当前模式上下文")
            }
        }
        .padding(.horizontal, 24)
        .frame(height: 36)
        .background(QMXTheme.quickEntryStripSurface)
    }

    private var skillChips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(inputState.selectedSkillIDs, id: \.self) { skillID in
                    HStack(spacing: 5) {
                        Image(systemName: "sparkles")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.accent)
                        Text("/ \(skillCandidates.first { $0.skillId == skillID }?.name ?? skillID)")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                        Button {
                            inputState.selectedSkillIDs.removeAll { $0 == skillID }
                            onDesiredHeightChange(chatHeight, true)
                        } label: {
                            Image(systemName: "xmark")
                                .font(QMXTypography.caption)
                                .fontWeight(.semibold)
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .buttonStyle(.plain)
                        .help("移除技能")
                    }
                    .padding(.horizontal, 8)
                    .frame(height: 24)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.accentSoft)
                    )
                }
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var contextRefsChip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(inputState.contextRefs) { ref in
                    HStack(spacing: 5) {
                        Button {
                            if isContextPickerVisible {
                                closeContextPicker()
                            } else {
                                openContextPicker()
                            }
                        } label: {
                            Text("@ \(ref.displayLabel)")
                                .font(.system(size: 12, weight: .regular))
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(1)
                        }
                        .buttonStyle(.plain)

                        Button {
                            removeContextRef(ref)
                        } label: {
                            Text("×")
                                .font(.system(size: 12.5, weight: .regular))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .frame(width: 14, height: 14)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help("移除 @ \(ref.displayLabel)")
                    }
                    .padding(.horizontal, 8)
                    .frame(height: 24)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.quickEntryPillFill)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                    )
                }
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private var skillDrawer: some View {
        let groups = ComposerPaletteModel.skillGroups(filteredSkills)
        return VStack(spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "sparkles")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.accent)
                Text("/ 使用技能")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Text("↑↓ 选择 · ↵ 使用 · 已选 \(inputState.selectedSkillIDs.count)")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                Button {
                    Task { await loadSkills(forceRefresh: true) }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .buttonStyle(.plain)
                .help("刷新技能列表")
                Button {
                    closeSkillDrawer()
                } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                        .fontWeight(.semibold)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 20, height: 20)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 24)
            .frame(height: 34)

            HStack(spacing: 7) {
                Image(systemName: "magnifyingglass")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("搜索技能、用途或来源…", text: $skillQuery)
                    .textFieldStyle(.plain)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .focused($isContextPickerFocused)
                    .onChange(of: skillQuery) { _ in skillSelectedIndex = 0 }
                    .onSubmit { toggleHighlightedSkill() }
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(QMXTheme.quickEntryKeycapFill)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
            .padding(.horizontal, 24)
            .padding(.bottom, 8)

            if isLoadingSkills {
                ProgressView().controlSize(.small).padding(.vertical, 28)
                Spacer(minLength: 0)
            } else if groups.isEmpty {
                Text("没有匹配的可调用技能")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.vertical, 28)
                Spacer(minLength: 0)
            } else {
                ScrollView {
                    LazyVStack(spacing: 2) {
                        ForEach(groups, id: \.source) { group in
                            Text(group.source)
                                .font(QMXTypography.caption)
                                .fontWeight(.semibold)
                                .foregroundStyle(QMXTheme.textTertiary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.horizontal, 24)
                                .padding(.top, 4)
                            ForEach(group.items) { skill in
                                skillDrawerRow(skill)
                            }
                        }
                    }
                    .padding(.bottom, 10)
                }
                .frame(maxHeight: 176)
            }
        }
        .background(QMXTheme.quickEntryStripSurface)
    }

    private var filteredSkills: [DiscoverableSkill] {
        ComposerPaletteModel.skills(skillCandidates, query: skillQuery)
    }

    private var orderedSkills: [DiscoverableSkill] {
        ComposerPaletteModel.orderedSkills(filteredSkills)
    }

    private func skillDrawerRow(_ skill: DiscoverableSkill) -> some View {
        let selected = inputState.selectedSkillIDs.contains(skill.skillId)
        let highlighted = orderedSkills.indices.contains(skillSelectedIndex)
            && orderedSkills[skillSelectedIndex].skillId == skill.skillId
        return Button {
            toggleSkill(skill)
        } label: {
            HStack(spacing: 8) {
                Image(systemName: "sparkles")
                    .font(QMXTypography.caption)
                    .foregroundStyle(selected || highlighted ? QMXTheme.accent : QMXTheme.textTertiary)
                    .frame(width: 16)
                Text(skill.name)
                    .font(QMXTypography.body)
                    .fontWeight(selected ? .medium : .regular)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .layoutPriority(1)
                Text(skill.displayDescription)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)
                if skill.readOnly {
                    Text("只读")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer(minLength: 8)
                if selected {
                    Image(systemName: "checkmark")
                        .font(QMXTypography.caption)
                        .fontWeight(.semibold)
                        .foregroundStyle(QMXTheme.textPrimary)
                }
            }
            .padding(.horizontal, 24)
            .frame(height: 36)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.quickEntryRowSelected : (highlighted ? QMXTheme.quickEntryRowHover : .clear))
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func handlePaletteKey(_ key: ComposerPaletteKey) -> Bool {
        if showSkillDrawer {
            switch key {
            case .up, .down:
                skillSelectedIndex = ComposerPaletteModel.movedHighlight(
                    skillSelectedIndex, delta: key == .up ? -1 : 1, count: orderedSkills.count
                )
                return true
            case .enter:
                toggleHighlightedSkill()
                return true
            case .escape:
                closeSkillDrawer()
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
                closeContextPicker()
                return true
            }
        }
        return false
    }

    private func openSkillDrawer(query: String = "") {
        guard !QMXTheme.isHeadlessDump else { return }
        showContextPicker = false
        showFilesDrawer = false
        showModelDrawer = false
        skillQuery = query
        skillSelectedIndex = 0
        showSkillDrawer = true
        isContextPickerFocused = true
        installContextPickerKeyMonitor()
        onDesiredHeightChange(chatHeight, true)
        Task { await loadSkills() }
    }

    private func closeSkillDrawer() {
        removeContextPickerKeyMonitor()
        showSkillDrawer = false
        isContextPickerFocused = false
        onDesiredHeightChange(chatHeight, true)
        inputState.focusRequestToken = UUID()
    }

    private func loadSkills(forceRefresh: Bool = false) async {
        if !forceRefresh && !skillCandidates.isEmpty { return }
        isLoadingSkills = true
        defer { isLoadingSkills = false }
        skillCandidates = await brainClient.fetchDiscoverableSkills(forceRefresh: forceRefresh)
    }

    private func toggleHighlightedSkill() {
        guard orderedSkills.indices.contains(skillSelectedIndex) else { return }
        toggleSkill(orderedSkills[skillSelectedIndex])
    }

    private func toggleSkill(_ skill: DiscoverableSkill) {
        if let index = inputState.selectedSkillIDs.firstIndex(of: skill.skillId) {
            inputState.selectedSkillIDs.remove(at: index)
        } else {
            inputState.selectedSkillIDs.append(skill.skillId)
        }
        onDesiredHeightChange(chatHeight, true)
    }

    private var isContextPickerVisible: Bool {
        showContextPicker || previewShowContextPicker
    }

    private var contextPickerDrawerHeight: CGFloat {
        isContextPickerVisible ? 248 : 0
    }

    private var skillDrawerHeight: CGFloat {
        showSkillDrawer ? 248 : 0
    }

    private var promoteDrawerHeight: CGFloat {
        showPromoteDrawer ? 268 : 0
    }

    private var contextPickerDrawer: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text("@ 派给代理或引用资料")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Text(
                    inputState.contextRefs.isEmpty
                        ? "↑↓ 选择 · ↵ 勾选 · 上限 8"
                        : "↑↓ 选择 · ↵ 勾选 · 已选 \(inputState.contextRefs.count)/8"
                )
                .font(.system(size: 11.5, design: .monospaced))
                .monospacedDigit()
                .foregroundStyle(QMXTheme.textTertiary)
                Button {
                    closeContextPicker()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 20, height: 20)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 24)
            .frame(height: 34)

            HStack(spacing: 7) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 12, weight: .regular))
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("搜索专职助手、智能表、文档或主题…", text: $contextPickerQuery)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .focused($isContextPickerFocused)
                    .onSubmit {
                        toggleHighlightedContextCandidate()
                    }
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(QMXTheme.quickEntryKeycapFill)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
            .padding(.horizontal, 24)
            .padding(.bottom, 8)
            .onChange(of: contextPickerQuery) { _ in
                contextPickerSelectedIndex = 0
            }

            if contextPickerLoading {
                ProgressView()
                    .controlSize(.small)
                    .padding(.vertical, 28)
                Spacer(minLength: 0)
            } else if filteredContextCandidates.isEmpty {
                Text("没有匹配的工作区内容")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.vertical, 28)
                Spacer(minLength: 0)
            } else {
                ScrollView {
                    LazyVStack(spacing: 2) {
                        ForEach(Array(filteredContextCandidates.enumerated()), id: \.element.id) { index, candidate in
                            contextCandidateRow(candidate, isHighlighted: index == contextPickerSelectedIndex)
                        }
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 10)
                }
                .frame(maxHeight: 176)
                .overlay(alignment: .bottom) {
                    if filteredContextCandidates.count > 4 {
                        LinearGradient(
                            colors: [QMXTheme.quickEntryStripSurface.opacity(0), QMXTheme.quickEntryStripSurface],
                            startPoint: .top,
                            endPoint: .bottom
                        )
                        .frame(height: 16)
                        .allowsHitTesting(false)
                    }
                }
            }
        }
        .background(QMXTheme.quickEntryStripSurface)
        .onDisappear {
            hoveredContextCandidateId = nil
            removeContextPickerKeyMonitor()
        }
    }

    private var filteredContextCandidates: [QuickEntryContextCandidate] {
        let needle = contextPickerQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !needle.isEmpty else { return contextCandidates }
        return contextCandidates.filter {
            $0.title.lowercased().contains(needle)
                || $0.ref.lowercased().contains(needle)
                || $0.subtitle.lowercased().contains(needle)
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
            HStack(spacing: 8) {
                Image(systemName: contextKindIcon(candidate.kind))
                    .font(.system(size: 12.5, weight: .regular))
                    .foregroundStyle(
                        selected || isHighlighted
                            ? contextKindColor(candidate.kind)
                            : QMXTheme.textTertiary
                    )
                    .frame(width: 16)

                Text(candidate.title)
                    .font(.system(size: 13, weight: selected ? .medium : .regular))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .layoutPriority(1)

                Text(candidate.subtitle)
                    .font(.system(size: 12))
                    .foregroundStyle(selected ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                    .lineLimit(1)

                Spacer(minLength: 8)

                HStack(spacing: 6) {
                    if selected {
                        Image(systemName: "checkmark")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)
                    }
                    if isHighlighted {
                        Text("↵")
                            .font(.system(size: 11, weight: .medium, design: .monospaced))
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

    private func openContextPicker(query: String = "") {
        guard !QMXTheme.isHeadlessDump else { return }
        showSkillDrawer = false
        showContextPicker = true
        contextPickerQuery = query
        contextPickerSelectedIndex = 0
        showFilesDrawer = false
        showModelDrawer = false
        isContextPickerFocused = true
        installContextPickerKeyMonitor()
        onDesiredHeightChange(chatHeight, true)
        Task { await loadContextCandidates() }
    }

    private func closeContextPicker() {
        removeContextPickerKeyMonitor()
        showContextPicker = false
        isContextPickerFocused = false
        onDesiredHeightChange(chatHeight, true)
        inputState.focusRequestToken = UUID()
    }

    private func toggleHighlightedContextCandidate() {
        let items = filteredContextCandidates
        guard !items.isEmpty else { return }
        let clamped = min(max(0, contextPickerSelectedIndex), items.count - 1)
        toggleContextCandidate(items[clamped])
    }

    private func installContextPickerKeyMonitor() {
        removeContextPickerKeyMonitor()
        contextPickerKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard showContextPicker || showSkillDrawer else { return event }
            let hasMarkedText = (NSApp.keyWindow?.firstResponder as? NSTextInputClient)?.hasMarkedText() ?? false
            guard ComposerPaletteModel.shouldHandlePaletteKeyEvent(
                hasMarkedText: hasMarkedText,
                modifiers: event.modifierFlags
            ) else { return event }
            switch event.keyCode {
            case 125: // Down arrow
                _ = handlePaletteKey(.down)
                return nil
            case 126: // Up arrow
                _ = handlePaletteKey(.up)
                return nil
            case 53: // Escape
                _ = handlePaletteKey(.escape)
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
            removeInsertedWorkerMention()
            inputState.targetWorkerSlug = candidate.ref
            inputState.suppressWorkerMentionFallback = false
            let alias = WorkersStore.callAlias(for: WorkerSpec.blankCustom(slug: candidate.ref))
            let mention = candidate.subtitle.split(separator: "·").last.map(String.init)?.trimmingCharacters(in: .whitespaces) ?? alias
            inputState.insertedWorkerMention = mention
            if !inputState.text.contains(mention) {
                inputState.text = "\(mention) " + inputState.text
                inputState.insertedWorkerMentionLength = mention.count
            } else {
                inputState.insertedWorkerMentionLength = nil
            }
            closeContextPicker()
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

    private var filesManagementDrawer: some View {
        let needle = filesFilterQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filteredFiles = needle.isEmpty
            ? inputState.stagedAttachments
            : inputState.stagedAttachments.filter { $0.filename.lowercased().contains(needle) }

        return VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text("已附加 \(totalAttachedFileCount) 个文件")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)

                TextField("筛选文件名…", text: $filesFilterQuery)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(.horizontal, 8)
                    .frame(width: 170, height: 24)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                            .fill(QMXTheme.surface)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                            .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                    )

                Spacer()

                Button("清空全部") {
                    inputState.stagedAttachments.removeAll()
                    filesFilterQuery = ""
                    showFilesDrawer = false
                }
                .buttonStyle(.plain)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.danger)

                Button("收起 ▴") {
                    withAnimation(QMXMotion.animation(.qmxExit, reduceMotion: reduceMotion)) {
                        showFilesDrawer = false
                    }
                }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.accent)
            }
            .padding(.horizontal, 24)
            .frame(height: 38)
            .background(QMXTheme.listSurface.opacity(0.75))

            Divider().opacity(0.6)

            ScrollView {
                LazyVGrid(
                    columns: [
                        GridItem(.flexible(), spacing: 24),
                        GridItem(.flexible(), spacing: 24),
                    ],
                    spacing: 0
                ) {
                    ForEach(filteredFiles) { attachment in
                        VStack(spacing: 0) {
                            HStack(spacing: 8) {
                                Image(systemName: attachmentSymbol(attachment.kind))
                                    .font(.system(size: 11))
                                    .foregroundStyle(QMXTheme.accent)
                                Text(attachment.filename)
                                    .font(.system(size: 12, design: .monospaced))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                Spacer(minLength: 4)
                                Button {
                                    inputState.stagedAttachments.removeAll { $0.id == attachment.id }
                                } label: {
                                    Text("×")
                                        .font(.system(size: 13))
                                        .foregroundStyle(QMXTheme.textTertiary)
                                        .frame(width: 18, height: 18)
                                        .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                            }
                            .frame(height: 32)
                            Divider().opacity(0.45)
                        }
                    }

                    ForEach(inputState.uploadingNames, id: \.self) { name in
                        VStack(spacing: 0) {
                            HStack(spacing: 8) {
                                ProgressView()
                                    .controlSize(.mini)
                                    .scaleEffect(0.7)
                                Text(name)
                                    .font(.system(size: 12, design: .monospaced))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .lineLimit(1)
                                Spacer(minLength: 4)
                            }
                            .frame(height: 32)
                            Divider().opacity(0.45)
                        }
                    }
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 6)
            }
            .frame(maxHeight: 130)
            .background(QMXTheme.surface)
        }
    }

    // MARK: Model Picker Full-Width 2-Column Drawer (Screen 17)

    private var modelPickerDrawer: some View {
        let cols = modelDrawerColumns
        return VStack(spacing: 0) {
            HStack(spacing: 12) {
                Text("切换推理模型")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button("模型设置 →") {
                    showModelDrawer = false
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "routing")
                }
                .buttonStyle(.plain)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.accent)

                Button("收起 ▾") {
                    withAnimation(QMXMotion.animation(.qmxExit, reduceMotion: reduceMotion)) {
                        showModelDrawer = false
                    }
                }
                .buttonStyle(.plain)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textSecondary)
            }
            .padding(.horizontal, 24)
            .frame(height: 36)
            .background(QMXTheme.listSurface.opacity(0.85))

            Divider().opacity(0.6)

            ScrollView {
                HStack(alignment: .top, spacing: 28) {
                    modelPickerColumn(
                        cols.left,
                        headerTitle: cols.hasLocalSplit ? "云端模型" : nil,
                        footerNote: nil
                    )
                    if !cols.right.isEmpty || cols.hasLocalSplit {
                        modelPickerColumn(
                            cols.right,
                            headerTitle: cols.hasLocalSplit ? "本地离线" : nil,
                            footerNote: cols.hasLocalSplit ? "本地模型已就绪 · 零外发" : nil
                        )
                    }
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 10)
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
        let columnHasActive = items.contains { $0.name == brainClient.activeProfile }
        return VStack(alignment: .leading, spacing: 0) {
            if let headerTitle {
                Text(headerTitle)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.leading, columnHasActive ? 30 : 8)
                    .padding(.bottom, 4)
            }
            ForEach(Array(items.enumerated()), id: \.element.id) { index, profile in
                modelPickerRow(profile, reserveCheckmarkSlot: columnHasActive)
                if index < items.count - 1 || footerNote != nil {
                    Divider().opacity(0.45)
                }
            }
            if let footerNote {
                Text(footerNote)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.leading, columnHasActive ? 30 : 8)
                    .padding(.trailing, 8)
                    .frame(height: 34, alignment: .leading)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func modelPickerRow(_ profile: ProfileMeta, reserveCheckmarkSlot: Bool) -> some View {
        let isActive = profile.name == brainClient.activeProfile
        let isHovered = hoveredModelProfileName == profile.name
        let modelName = profile.displayModelName
        let metaTag = profile.capabilityTag
        return Button {
            brainClient.setActiveProfile(profile.name)
            withAnimation(QMXMotion.animation(.qmxExit, reduceMotion: reduceMotion)) {
                showModelDrawer = false
            }
        } label: {
            HStack(spacing: 8) {
                if reserveCheckmarkSlot {
                    Image(systemName: "checkmark")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(isActive ? QMXTheme.accent : .clear)
                        .frame(width: 14)
                }

                Text(modelName)
                    .font(.system(size: 13.5, weight: isActive ? .medium : .regular))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .layoutPriority(1)

                Spacer(minLength: 8)

                Text(metaTag)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(
                        isActive
                            ? QMXTheme.accent
                            : (profile.isLocal ? QMXTheme.success : QMXTheme.textTertiary)
                    )
                    .monospacedDigit()
                    .lineLimit(1)
                    .fixedSize()
            }
            .padding(.horizontal, 8)
            .frame(height: 34)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(
                        isActive
                            ? QMXTheme.accentSoft.opacity(0.55)
                            : (isHovered ? QMXTheme.listSurface : .clear)
                    )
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

    // MARK: Live stage (Stitch 2B Editorial Prompt Anchor + 3B Quiet Sources/Media Strip + Single Scroll Flow)

    private var liveStage: some View {
        let historyTurns = earlierTurnsInCurrentThread
        return ScrollView(.vertical, showsIndicators: false) {
            VStack(alignment: .leading, spacing: 12) {
                if !historyTurns.isEmpty {
                    earlierTurnsStrip(historyTurns)
                }

                if let turn = latestTurn, !turn.prompt.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(turn.prompt)
                            .font(.system(size: 16.5, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(6)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.bottom, 6)

                        if let summary = foldedStatusSummary, !isThinking, !turn.answer.isEmpty {
                            TurnStatusLane(
                                phase: .completed,
                                reasoningText: turn.reasoningText,
                                reasoningElapsedSec: turn.reasoningElapsedSec,
                                foldedSummary: summary,
                                compact: true
                            )
                            .transition(reduceMotion ? .identity : .opacity)
                        }
                    }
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
                            compact: true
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
                            compact: true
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
                    // Card-only answers have no spoken text; the card is the answer.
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
                    HStack(spacing: 8) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(QMXTheme.warning)
                        Text(brainClient.errorBannerText)
                            .font(.system(size: 13))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    Text("…")
                        .font(.system(size: 22))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .padding(.horizontal, 32)
            .padding(.vertical, 20)
            .frame(maxWidth: .infinity, alignment: .topLeading)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: latestTurn?.sources.isEmpty ?? true)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: latestTurn?.media.isEmpty ?? true)
    }

    private func reasoningStrip(_ turn: LiveTurn, isLive: Bool) -> some View {
        let elapsedText = String(format: "%.1fs", max(0.1, turn.reasoningElapsedSec))
        let hasReasoning = !turn.reasoningText.isEmpty
        let statusText = brainClient.toolStatusText.isEmpty
            ? "正在思考与调度…"
            : brainClient.toolStatusText

        return VStack(alignment: .leading, spacing: 6) {
            Button {
                withAnimation(QMXMotion.animation(showReasoningDetail ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion)) {
                    showReasoningDetail.toggle()
                }
            } label: {
                HStack(spacing: 6) {
                    if isLive {
                        GlobeSpinner(size: 14, color: QMXTheme.accent)
                    } else {
                        Image(systemName: "brain")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(showReasoningDetail ? QMXTheme.accent : QMXTheme.textTertiary)
                    }
                    Text(isLive ? statusText : "思考过程 · \(elapsedText)")
                        .font(.system(size: isLive ? 13 : 11.5, weight: .medium))
                        .foregroundStyle(isLive ? QMXTheme.textSecondary : (showReasoningDetail ? QMXTheme.accent : QMXTheme.textTertiary))
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Spacer(minLength: 8)
                    if hasReasoning {
                        Text(isLive ? "思考过程 \(elapsedText) \(showReasoningDetail ? "▴" : "▾")" : "\(showReasoningDetail ? "▴" : "▾")")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(showReasoningDetail ? QMXTheme.accent : QMXTheme.textTertiary)
                            .fixedSize()
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!hasReasoning)

            if showReasoningDetail, hasReasoning {
                ScrollView(.vertical, showsIndicators: true) {
                    Text(turn.reasoningText)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                }
                .frame(maxHeight: 150)
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(QMXTheme.listSurface)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                )
            }
        }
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

        return VStack(alignment: .leading, spacing: 8) {
            Divider().opacity(0.6)
            HStack(spacing: 10) {
                Button {
                    let opening = !showSourcesDrawer
                    withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
                        showSourcesDrawer.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "link")
                            .font(.system(size: 11.5, weight: .regular))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text("\(summaryLabel) \(showSourcesDrawer ? "▴" : "▾")")
                            .font(.system(size: 12))
                            .foregroundStyle(showSourcesDrawer ? QMXTheme.accent : QMXTheme.textSecondary)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                Spacer(minLength: 8)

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
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.accent)
                    }
                    .buttonStyle(.plain)
                }
            }

            if showSourcesDrawer {
                VStack(alignment: .leading, spacing: 8) {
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

    private func cardsView(_ turn: LiveTurn) -> some View {
        let maxH = maxCardsContentHeight
        let needsScroll = cardsContentHeight > maxH + 0.5
        return ScrollView(.vertical, showsIndicators: needsScroll) {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(turn.cards) { card in
                    QMXOutputCardView(
                        card: card,
                        isBusy: brainClient.isGenerating,
                        onOpenTable: { table in openCardTable(table, turn: turn) },
                        onCopy: { copyText($0) },
                        onCollapsedChange: { _ in
                            DispatchQueue.main.async {
                                turnPeakHeight = naturalAnswerChatHeight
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

    private func promoteResultToLiveDoc(_ turn: LiveTurn) {
        let cleanBody = QMXCardMarkers.strip(primaryPayload(turn))
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanBody.isEmpty else { return }
        let rawTitle = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let title = rawTitle.isEmpty
            ? "对话沉淀"
            : (rawTitle.count <= 48 ? rawTitle : String(rawTitle.prefix(48)))
        let markdown = cleanBody.hasPrefix("# ") ? (cleanBody + "\n") : "# \(title)\n\n\(cleanBody)\n"
        Task { @MainActor in
            if await workspaceStore.createWikiPage(
                title: title,
                kind: "doc",
                markdown: markdown,
                origin: "ai"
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
        return QMXCardMarkers.strip(primaryPayload(turn))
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
        promoteMode = .liveDoc
        promoteTitle = defaultPromoteTitle
        promoteNote = ""
        promoteNoteIsError = false
        promoteTargetSheet = workspaceStore.sheetSummaries.first?.path ?? ""
        promoteTargetColumns = []
        promoteTargetSchema = []
        promoteTargetRevision = ""
        promoteBusy = false
        showPromoteDrawer = true
        showContextPicker = false
        showFilesDrawer = false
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
        showPromoteDrawer = false
        promoteNote = ""
        onDesiredHeightChange(chatHeight, true)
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
            HStack(spacing: 8) {
                Image(systemName: "tray.and.arrow.down")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                Text("沉淀结果")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Text(promoteSourceTable?.summary ?? "文本")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                Button {
                    closePromoteDrawer()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 22, height: 22)
                }
                .buttonStyle(.plain)
                .disabled(promoteBusy)
            }
            .padding(.horizontal, 14)
            .frame(height: 34)

            Divider().opacity(0.6)

            Picker("", selection: $promoteMode) {
                ForEach(QuickEntryPromoteMode.allCases) { mode in
                    Text(mode.rawValue).tag(mode)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .disabled(promoteBusy)

            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        Text("名称")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 44, alignment: .leading)
                        TextField("产物名称", text: $promoteTitle)
                            .textFieldStyle(.plain)
                            .font(.system(size: 13))
                            .padding(.horizontal, 8)
                            .frame(height: 26)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(QMXTheme.surfaceRaised)
                            )
                    }

                    if promoteMode == .appendSheet {
                        HStack(spacing: 8) {
                            Text("目标表")
                                .font(.system(size: 12))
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
                                    .font(.system(size: 12.5, weight: .medium))
                                    .lineLimit(1)
                                    Image(systemName: "chevron.down")
                                        .font(.system(size: 9, weight: .semibold))
                                }
                                .foregroundStyle(QMXTheme.accent)
                                .padding(.horizontal, 8)
                                .frame(height: 26)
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
                        Text(promoteSourceText.isEmpty ? "没有可沉淀的正文。" : String(promoteSourceText.prefix(220)))
                            .font(.system(size: 12.5))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(4)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    } else if promoteMode == .newSheet {
                        promoteTablePreview
                    } else {
                        promoteMappingPreview
                    }
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 6)
            }
            .frame(maxHeight: 150)
            .disabled(promoteBusy)

            if !promoteNote.isEmpty {
                Text(promoteNote)
                    .font(.system(size: 12))
                    .foregroundStyle(promoteNoteIsError ? QMXTheme.warning : QMXTheme.success)
                    .padding(.horizontal, 14)
                    .padding(.bottom, 4)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }

            Divider().opacity(0.6)
            HStack(spacing: 8) {
                Spacer()
                Button {
                    closePromoteDrawer()
                } label: {
                    Text("取消")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                }
                .buttonStyle(.plain)
                .disabled(promoteBusy)

                Button {
                    confirmPromote()
                } label: {
                    Text(promoteButtonTitle)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.primaryText)
                        .padding(.horizontal, 12)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.primaryFill)
                        )
                }
                .buttonStyle(.plain)
                .disabled(promoteBusy)
            }
            .padding(.horizontal, 12)
            .frame(height: 40)
        }
        .background(QMXTheme.listSurface)
    }

    private var promoteButtonTitle: String {
        if promoteBusy {
            return promoteMode == .liveDoc ? "正在沉淀…" : "正在写入…"
        }
        switch promoteMode {
        case .liveDoc:
            return "保存为文档"
        case .newSheet:
            return "创建智能表"
        case .appendSheet:
            return "追加到表格"
        }
    }

    private var promoteTablePreview: some View {
        Group {
            if let table = promoteSourceTable {
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 0) {
                        ForEach(Array(table.columns.prefix(5).enumerated()), id: \.offset) { _, column in
                            Text(column)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .frame(width: 96, alignment: .leading)
                                .padding(.vertical, 5)
                        }
                    }
                    .background(QMXTheme.surfaceRaised)
                    ForEach(Array(table.rows.prefix(3).enumerated()), id: \.offset) { _, row in
                        HStack(spacing: 0) {
                            ForEach(Array(row.prefix(5).enumerated()), id: \.offset) { _, cell in
                                Text(cell.isEmpty ? "—" : cell)
                                    .font(.system(size: 12))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                    .frame(width: 96, alignment: .leading)
                                    .padding(.vertical, 4)
                            }
                        }
                        Divider().opacity(0.5)
                    }
                }
                .padding(.horizontal, 8)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
                if table.totalRows > table.rows.count {
                    Text("表格超过 100 行，本次仅写入前 \(table.rows.count) 行。")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.warning)
                }
            } else {
                Text("未检测到 Markdown 表格；将按单列「内容」生成。")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
    }

    private var promoteMappingPreview: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(promoteSourceColumns.prefix(6), id: \.self) { source in
                let matched = promoteTargetColumns.first {
                    $0.caseInsensitiveCompare(source) == .orderedSame
                }
                HStack(spacing: 8) {
                    Text(source)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Image(systemName: "arrow.right")
                        .font(.system(size: 9))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(matched ?? "新建列")
                        .font(.system(size: 12))
                        .foregroundStyle(matched == nil ? QMXTheme.warning : QMXTheme.accent)
                        .lineLimit(1)
                    Spacer()
                    Text(matched == nil ? "+ 新建列" : "映射")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.vertical, 3)
            }
            if let table = promoteSourceTable, table.totalRows > table.rows.count {
                Text("表格超过 100 行，本次仅追加前 \(table.rows.count) 行。")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.warning)
                    .padding(.top, 3)
            }
        }
    }

    // MARK: 4B Unified 48pt Smart Compact Footer (Stitch Screen 15 & 17)

    private var footer: some View {
        let activeTurn = inputState.isExpanded ? latestTurn : nil
        let hasResult = activeTurn.map {
            !$0.answer.isEmpty || !$0.cards.isEmpty || !$0.media.isEmpty || !$0.sources.isEmpty
        } ?? false
        let actionsEnabled = activeTurn.map { !$0.isStreaming && !brainClient.isGenerating } ?? false

        return HStack(spacing: 8) {
            // Left: Merged result primary + secondary actions (4B)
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
                                .font(.system(size: 12, weight: .medium))
                            Text("⌘↩")
                                .font(.system(size: 11.5, design: .monospaced))
                                .opacity(0.75)
                        }
                        .foregroundStyle(QMXTheme.primaryText)
                        .padding(.horizontal, 12)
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
                    onCopy: { copyResult(turn) },
                    onPromote: { openPromoteDrawer(turn) },
                    onRate: !turn.answer.isEmpty ? { rating in rateAnswer(rating, turn: turn) } : nil,
                    onOpenWorkspace: { openCurrentThreadInWorkspace(anchorTurnID: turn.id) }
                )
            } else {
                Button {
                    openCurrentThreadInWorkspace(anchorTurnID: latestTurn?.id)
                } label: {
                    Text("打开工作区 →")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("在主工作区打开当前对话")
            }

            Spacer(minLength: 8)

            // Right: Aligned precision control bar matching QMXChatComposer (Permission + Thinking + Model + Tools + New + Send/Stop)
            HStack(spacing: 6) {
                permissionModeButton
                thinkingModeButton

                if brainClient.profiles.isEmpty {
                    Button {
                        NotificationCenter.default.post(name: .qmxOpenSettings, object: "routing")
                    } label: {
                        Text("配置模型")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.accent)
                    }
                    .buttonStyle(.plain)
                    .help("先连接模型服务商并选择对话模型")
                } else {
                    Button {
                        let opening = !showModelDrawer
                        withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
                            showModelDrawer.toggle()
                            if showModelDrawer { showFilesDrawer = false }
                        }
                    } label: {
                        let isOpen = showModelDrawer || previewShowModelDrawer
                        HStack(spacing: 4) {
                            Text(activeModelLabel)
                                .font(QMXTypography.label)
                                .lineLimit(1)
                            Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                                .font(.system(size: 9.5, weight: .semibold))
                                .opacity(0.75)
                        }
                        .foregroundStyle(isOpen ? QMXTheme.accent : (isModelButtonHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary))
                        .padding(.horizontal, 9)
                        .frame(height: 28)
                        .background(
                            Capsule(style: .continuous)
                                .fill(isOpen ? QMXTheme.accentSoft : (isModelButtonHovered ? QMXTheme.quickEntryRowHover : .clear))
                        )
                        .contentShape(Capsule(style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .onHover { hovering in
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                            isModelButtonHovered = hovering
                        }
                    }
                    .help("切换推理模型")
                }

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
                        .font(.system(size: 13, weight: .regular))
                }
                .help("添加文件、屏幕圈选或切换语音工具")

                Button(action: startNewConversation) {
                    Image(systemName: "square.and.pencil")
                        .font(.system(size: 12.5, weight: .regular))
                }
                .buttonStyle(.qmxIcon)
                .keyboardShortcut("n", modifiers: .command)
                .help("新对话 (⌘N)")

                if brainClient.isGenerating {
                    Button {
                        brainClient.cancelActiveTurn()
                    } label: {
                        Image(systemName: "stop.fill")
                            .font(.system(size: 10, weight: .bold))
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
                    .help("停止生成")
                } else {
                    Button(action: submitMessage) {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 11.5, weight: .bold))
                            .frame(width: 28, height: 28)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(canSend ? QMXTheme.primaryFill : QMXTheme.surfaceRaised)
                            )
                            .foregroundStyle(canSend ? QMXTheme.primaryText : QMXTheme.textTertiary)
                    }
                    .buttonStyle(TactileButtonStyle(haptic: .generic))
                    .disabled(!canSend)
                    .help("发送 (⏎)")
                }
            }
        }
        .padding(.horizontal, 20)
        .frame(height: QuickEntryLayout.footerHeight)
    }

    private var permissionModeButton: some View {
        let mode = brainClient.permissionMode
        let tint: Color
        let hoverFill: Color
        switch mode {
        case .plan:
            tint = QMXTheme.warning
            hoverFill = QMXTheme.warningSoft
        case .confirm:
            tint = QMXTheme.textSecondary
            hoverFill = QMXTheme.quickEntryRowHover
        case .autonomous, .full:
            tint = QMXTheme.success
            hoverFill = QMXTheme.successSoft
        }
        return QMXDropdownButton(
            variant: .secondary,
            options: AgentPermissionMode.allCases.map { option in
                QMXDropdownOption(
                    id: option.rawValue,
                    title: option.label,
                    icon: option.icon,
                    isSelected: mode == option
                ) {
                    brainClient.setPermissionMode(option)
                }
            },
            arrowEdge: .top,
            minMenuWidth: 176,
            customTint: tint,
            customFill: Color.clear,
            showBorder: false,
            useCapsule: true,
            hoverFill: hoverFill
        ) {
            HStack(spacing: 5) {
                Image(systemName: mode.icon)
                    .font(QMXTypography.caption)
                Text(mode.label)
                    .font(QMXTypography.label)
            }
        }
        .help("Agent 权限范围：计划模式、变更前确认、自主模式或完全访问")
        .accessibilityLabel("Agent 权限范围")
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
            HStack(spacing: 4) {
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

    // MARK: Data

    private var answerLineHeight: CGFloat {
        ceil(CGFloat(answerFontSize) * 1.4) + 3
    }

    /// Content height allowed before the panel switches to a fixed height.
    /// The screen height is a hard upper bound so a tall setting can never
    /// push the window off the display.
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

    private var mediaBarHeight: CGFloat {
        // Unified into 3B sourcesAndMediaStrip height above.
        return 0
    }

    private var cardsBarHeight: CGFloat {
        guard let turn = latestTurn, !turn.cards.isEmpty else { return 0 }
        let rawHeight: CGFloat
        if cardsContentHeight > 0 {
            rawHeight = cardsContentHeight
        } else {
            // Headless dumps render synchronously and may not receive the
            // GeometryReader preference before the second pass.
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
        let mediaGap: CGFloat = mediaBarHeight > 0 ? 10 : 0
        let answerCap = max(
            120,
            min(CGFloat(answerMaxLines) * answerLineHeight, visibleHeight * 0.35)
        )
        let answerBlock: CGFloat = answerContentHeight > 0 ? (min(answerContentHeight, answerCap) + 10) : 0
        let budget = visibleHeight - 24 - QuickEntryLayout.panelChrome - inputExtraHeight
            - contextStripHeight - filesDrawerHeight - contextPickerDrawerHeight - skillDrawerHeight
            - promoteDrawerHeight - modelDrawerHeight - errorBannerHeight
            - 40 - prompt - promptSpacing - foldedStatusHeight - answerBlock
            - sourceBarHeight - sourceGap - mediaBarHeight - mediaGap
            - resultActionBarHeight - 24
        return max(160, floor(budget))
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
        let charsPerLine = 42
        var lines = 0
        for line in prompt.components(separatedBy: "\n") {
            lines += max(1, Int(ceil(Double(line.count) / Double(charsPerLine))))
        }
        return CGFloat(min(max(lines, 1), 6)) * 24 + 8
    }

    private var foldedStatusHeight: CGFloat {
        (foldedStatusSummary != nil && hasAnswer) ? 24 : 0
    }

    private var resultActionBarHeight: CGFloat {
        // Unified into 4B 48pt compact footer.
        return 0
    }

    private var maxLinesContentHeight: CGFloat {
        let visibleHeight = NSScreen.main?.visibleFrame.height ?? 960
        let prompt = promptBlockHeight
        let promptSpacing: CGFloat = prompt > 0 ? 12 : 0
        let sourceGap: CGFloat = sourceBarHeight > 0 ? 12 : 0
        let mediaGap: CGFloat = mediaBarHeight > 0 ? 12 : 0
        let cardsGap: CGFloat = cardsBarHeight > 0 ? 12 : 0
        let screenCap = max(
            160,
            visibleHeight - 24 - QuickEntryLayout.panelChrome - inputExtraHeight - 40 - prompt - promptSpacing
                - foldedStatusHeight - contextStripHeight - filesDrawerHeight - contextPickerDrawerHeight - skillDrawerHeight
                - promoteDrawerHeight - modelDrawerHeight
                - sourceBarHeight - sourceGap - mediaBarHeight - mediaGap - cardsBarHeight - cardsGap
                - resultActionBarHeight - errorBannerHeight
        )
        return min(CGFloat(answerMaxLines) * answerLineHeight, screenCap)
    }

    private var drawerChromeHeight: CGFloat {
        filesDrawerHeight + contextPickerDrawerHeight + skillDrawerHeight + promoteDrawerHeight
            + modelDrawerHeight + (showSourcesDrawer ? max(0, sourceBarHeight - 34) : 0)
    }

    private var baseSourceBarHeight: CGFloat {
        guard let turn = latestTurn else { return 0 }
        let stripMedia = qmxMediaWithoutInlineTables(turn.media, answer: turn.answer, cards: turn.cards)
        return (!turn.sources.isEmpty || !stripMedia.isEmpty) ? 34 : 0
    }

    private var naturalAnswerChatHeight: CGFloat {
        let baseChrome = contextStripHeight + errorBannerHeight
        let thinkingBase = QuickEntryLayout.compactThinkingHeight(
            promptHeight: promptBlockHeight,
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
        let stage = 40 + promptBlock + promptSpacing + foldedStatusHeight + answerBlock
            + baseSourceBarHeight + sourceGap + cardsBarHeight + cardsGap
            + baseChrome
        return max(
            thinkingBase,
            QuickEntryLayout.panelChrome + inputExtraHeight + stage
        )
    }

    /// Pure chat-column height. Monotonically grows during streaming for the base
    /// answer while transient drawers (files/model/sources) add and retract cleanly
    /// without permanently inflating `turnPeakHeight`.
    private var chatHeight: CGFloat {
        let baseChrome = contextStripHeight + errorBannerHeight
        if !inputState.isExpanded {
            return QuickEntryLayout.idleHeight + baseChrome + drawerChromeHeight + inputExtraHeight
        }
        let thinkingBase = QuickEntryLayout.compactThinkingHeight(
            promptHeight: promptBlockHeight,
            attachmentBarHeight: baseChrome,
            inputExtraHeight: inputExtraHeight
        )
        let hasCards = !(latestTurn?.cards.isEmpty ?? true)
        if isThinking || ((latestTurn?.answer.isEmpty ?? true) && !hasCards) {
            return max(turnPeakHeight, thinkingBase) + drawerChromeHeight
        }
        let natural = naturalAnswerChatHeight
        return max(thinkingBase, turnPeakHeight, natural) + drawerChromeHeight
    }

    private func completeRevealIfReady() {
        guard !brainClient.isGenerating else { return }
        let count = latestTurn?.answer.count ?? -1
        guard count >= 0, caughtUpAnswerCount == count else { return }
        answerRevealFinished = true
        turnPeakHeight = naturalAnswerChatHeight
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

    /// Cached derived state: recomputed once per messages/thread publish instead of on every body evaluation.
    private var latestTurn: LiveTurn? {
        if let cachedLatestTurn {
            return cachedLatestTurn
        }
        // Headless snapshot hosts never run onReceive/onAppear; derive directly.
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

    /// Earlier turns of the currently projected conversation thread (H5), capped at 20 turns.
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
                    HStack(spacing: QMXSpacing.xs) {
                        Image(systemName: "clock.arrow.circlepath")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text("查看本对话历史（前 \(turns.count) 轮）\(showEarlierTurnsDrawer ? "▴" : "▾")")
                            .font(QMXTypography.label)
                            .foregroundStyle(showEarlierTurnsDrawer ? QMXTheme.accent : QMXTheme.textSecondary)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                Spacer(minLength: QMXSpacing.sm)

                Button {
                    openCurrentThreadInWorkspace(anchorTurnID: turns.first?.id)
                } label: {
                    Text("在工作区查看全部 →")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                }
                .buttonStyle(.plain)
            }

            if showEarlierTurnsDrawer {
                VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                    ForEach(turns) { item in
                        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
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
                            HStack(spacing: QMXSpacing.sm) {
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
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                                .fill(QMXTheme.listSurface)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                        )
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
        if let profile = brainClient.profiles.first(where: { $0.name == brainClient.activeProfile }) {
            return profile.displayModelName
        }
        return brainClient.activeProfile.isEmpty ? "未选择模型" : brainClient.activeProfile
    }

    private var canSend: Bool {
        brainClient.phase == .connected &&
        !brainClient.profiles.isEmpty &&
        inputState.uploadingNames.isEmpty &&
        (!inputState.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
         !inputState.stagedAttachments.isEmpty ||
         !inputState.selectedSkillIDs.isEmpty)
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
        showEarlierTurnsDrawer = false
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
        showContextPicker = false
        showPromoteDrawer = false
        contextPickerQuery = ""
        // H4: Create a fresh conversation thread via `thread_new` instead of wiping global history.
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
        inputState.forceExpanded = true
        isSyncingQuickEntryDraft = true
        inputState.resetForNewMessage()
        isSyncingQuickEntryDraft = false
        closeSkillDrawer()
        showContextPicker = false
        let activeThreadID = workspaceStore.ensureActiveBrainThreadID()
        workspaceStore.clearDraft(for: activeThreadID)
        let workerSlug = inputState.targetWorkerSlug
        let isWorkerTest = inputState.isWorkerTest
        let allowWorkerMentionFallback = !inputState.suppressWorkerMentionFallback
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
        inputState.targetWorkerSlug = nil
        inputState.insertedWorkerMention = nil
        inputState.insertedWorkerMentionLength = nil
        inputState.suppressWorkerMentionFallback = false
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
        // The modal panel steals key status; put the caret back in the input.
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
