import AppKit
import SwiftUI
import UniformTypeIdentifiers

extension WorkspaceRootView {
    func scrollThreadToBottom(_ proxy: ScrollViewProxy, animated: Bool = false) {
        DispatchQueue.main.async {
            if animated && !reduceMotion {
                withAnimation(.easeOut(duration: 0.18)) {
                    proxy.scrollTo("workspace-thread-bottom", anchor: .bottom)
                }
            } else {
                proxy.scrollTo("workspace-thread-bottom", anchor: .bottom)
            }
        }
    }

    private func loadDraftIntoComposer(for threadID: String) {
        let draft = store.draft(for: threadID)
        isSyncingThreadDraft = true
        if threadFollowUpText != draft.text { threadFollowUpText = draft.text }
        if threadAttachments != draft.attachments { threadAttachments = draft.attachments }
        if threadContextRefs != draft.contextRefs { threadContextRefs = draft.contextRefs }
        if threadSelectedSkillIDs != draft.selectedSkillIDs { threadSelectedSkillIDs = draft.selectedSkillIDs }
        isSyncingThreadDraft = false
    }

    private func persistComposerDraft(for threadID: String) {
        guard !isSyncingThreadDraft else { return }
        store.updateDraft(for: threadID) { draft in
            draft.text = threadFollowUpText
            draft.attachments = threadAttachments
            draft.contextRefs = threadContextRefs
            draft.selectedSkillIDs = threadSelectedSkillIDs
        }
    }

    private func resolvedTurnItemID(_ rawAnchor: String, in thread: WorkspaceThread) -> String? {
        if thread.turns.contains(where: { $0.id == rawAnchor }) {
            return rawAnchor
        }
        let prefixed = rawAnchor.hasPrefix("turn_") ? rawAnchor : "turn_\(rawAnchor)"
        if thread.turns.contains(where: { $0.id == prefixed }) {
            return prefixed
        }
        return nil
    }

    private func applyPendingAnchorIfNeeded(_ thread: WorkspaceThread, proxy: ScrollViewProxy) -> Bool {
        guard let anchor = pendingAnchorTurnID, !anchor.isEmpty else { return false }
        pendingAnchorTurnID = nil
        if let targetID = resolvedTurnItemID(anchor, in: thread) {
            let isLatest = thread.turns.last?.id == targetID
            if isLatest {
                threadScrollState.forceAnchorToBottom()
            } else {
                threadScrollState.detachForAnchorJump()
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.2)) {
                    proxy.scrollTo(targetID, anchor: .top)
                }
            }
            return true
        }
        return false
    }

    func threadDetail(_ thread: WorkspaceThread) -> some View {
        let isThreadActive = thread.isStreaming
            || (brainClient.isGenerating
                && (brainClient.currentThreadId == nil || brainClient.currentThreadId == thread.id)
                && thread.turns.last?.status == "waiting"
                && !WorkspaceThread.isStaleWaiting(thread.turns.last!))

        return ScrollViewReader { proxy in
            VStack(spacing: 0) {
                // Minimal Chat Top Bar
                HStack(alignment: .center, spacing: 10) {
                    focusModeToggleButton

                    HStack(spacing: 6) {
                        if isThreadActive {
                            QMXRingSpinner(size: 11, lineWidth: 1.75, color: QMXTheme.accent)
                        }
                        Text(thread.turns.isEmpty ? "新对话" : "\(dayLabel(thread.day)) · 共 \(thread.turnCount) 轮")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }

                    Spacer(minLength: 8)

                    if thread.turnCount > 1 {
                        QMXDropdownButton(
                            variant: .secondary,
                            options: Array(thread.turns.enumerated()).map { idx, turn in
                                let label = turnSummaryTitle(turn, index: idx + 1)
                                return QMXDropdownOption(
                                    id: turn.id,
                                    title: "\(idx + 1). \(label)",
                                    subtitle: timeLabel(turn.createdAt)
                                ) {
                                    threadScrollState.detachForAnchorJump()
                                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.04) {
                                        withAnimation(.easeOut(duration: 0.2)) {
                                            proxy.scrollTo(turn.id, anchor: .top)
                                        }
                                    }
                                }
                            },
                            minMenuWidth: 240
                        ) {
                            Text("目录 (\(thread.turnCount) 轮)")
                                .font(QMXTypography.label)
                        }
                    }

                    if !thread.turns.isEmpty {
                        Button {
                            let fullTranscript = thread.turns
                                .map { t in
                                    let q = t.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
                                    let a = QMXCardMarkers.strip(t.body).trimmingCharacters(in: .whitespacesAndNewlines)
                                    return (q.isEmpty ? "" : "### \(q)\n\n") + a
                                }
                                .joined(separator: "\n\n---\n\n")
                            copyToPasteboard(fullTranscript)
                            copiedThreadID = thread.id
                            DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                                if copiedThreadID == thread.id { copiedThreadID = nil }
                            }
                        } label: {
                            Image(systemName: copiedThreadID == thread.id ? "checkmark" : "doc.on.doc")
                                .font(QMXTypography.label)
                        }
                        .buttonStyle(.qmxIcon)
                        .help("复制整段对话")
                    }
                }
                .qmxTopBarLeadingClearance(base: 20)
                .padding(.trailing, 20)
                .frame(height: QMXTheme.topbarHeight)
                .background(QMXTheme.surface)
                .zIndex(2)

                Divider().opacity(0.45)

                // Traditional Chat Stream + Sticky-Bottom Scroll + Adaptive Floating Composer
                GeometryReader { paneGeo in
                    let paneWidth = paneGeo.size.width
                    let lanePadding: CGFloat = paneWidth < 560 ? 14 : (paneWidth < 760 ? 22 : 32)
                    let laneMaxWidth: CGFloat = min(920, max(QMXTheme.readingMaxWidth, paneWidth - lanePadding * 2))
                    VStack(spacing: 0) {
                        ZStack(alignment: .bottom) {
                            GeometryReader { scrollViewportGeo in
                                let viewportHeight = scrollViewportGeo.size.height
                                ScrollView {
                                    if thread.turns.isEmpty {
                                        VStack(spacing: 0) {
                                            Spacer(minLength: 24)
                                            newThreadEmptyWelcome(thread)
                                                .padding(.horizontal, lanePadding)
                                                .padding(.bottom, 16)
                                                .frame(maxWidth: laneMaxWidth, alignment: .center)
                                        }
                                        .frame(maxWidth: .infinity, minHeight: max(220, viewportHeight - 12), alignment: .bottom)
                                    } else {
                                        VStack(alignment: .leading, spacing: 0) {
                                            LazyVStack(alignment: .leading, spacing: 26) {
                                                ForEach(Array(thread.turns.enumerated()), id: \.element.id) { idx, turn in
                                                    let isLast = idx == thread.turns.count - 1
                                                    turnView(turn, isLatestTurn: isLast)
                                                        .id(turn.id)
                                                }
                                            }

                                            // Bottom sentinel sits outside LazyVStack so GeometryReader never participates in lazy size estimation.
                                            Color.clear
                                                .frame(height: 1)
                                                .id("workspace-thread-bottom")
                                                .background(
                                                    GeometryReader { bottomGeo in
                                                        let bottomY = bottomGeo.frame(in: .named("workspace-thread-scroll")).maxY
                                                        let isNearBottom = max(0, bottomY - viewportHeight) <= StickyBottomScrollState.bottomSnapThreshold
                                                        Color.clear.preference(
                                                            key: ThreadNearBottomKey.self,
                                                            value: isNearBottom
                                                        )
                                                    }
                                                )
                                        }
                                        .padding(.horizontal, lanePadding)
                                        .padding(.top, 24)
                                        .padding(.bottom, 20)
                                        .frame(maxWidth: laneMaxWidth, alignment: .leading)
                                        .frame(maxWidth: .infinity, alignment: .center)
                                    }
                                }
                                .coordinateSpace(name: "workspace-thread-scroll")
                                .onPreferenceChange(ThreadNearBottomKey.self) { isNearBottom in
                                    // Defer state mutation out of the layout/preference pass and skip no-op writes to avoid SwiftUI graph loops.
                                    let targetDistance: CGFloat = isNearBottom ? 0 : (StickyBottomScrollState.bottomSnapThreshold + 1)
                                    var next = threadScrollState
                                    next.updateDistanceFromBottom(targetDistance)
                                    guard next != threadScrollState else { return }
                                    DispatchQueue.main.async {
                                        var updated = threadScrollState
                                        updated.updateDistanceFromBottom(targetDistance)
                                        if updated != threadScrollState {
                                            threadScrollState = updated
                                        }
                                    }
                                }
                            }
                            .scrollIndicators(.hidden)
                            .clipped()

                            // P0 / F10 Floating "回到底部" pill when user scrolls up away from bottom
                            if !thread.turns.isEmpty && !threadScrollState.isPinnedToBottom {
                                Button {
                                    threadScrollState.forceAnchorToBottom()
                                    scrollThreadToBottom(proxy, animated: true)
                                } label: {
                                    HStack(spacing: QMXSpacing.xs) {
                                        if threadScrollState.hasUnreadBelow {
                                            Circle()
                                                .fill(QMXTheme.accent)
                                                .frame(width: 6, height: 6)
                                        }
                                        Image(systemName: "arrow.down")
                                            .font(QMXTypography.label)
                                        Text(threadScrollState.hasUnreadBelow ? "回到底部 · 有新回复" : "回到底部")
                                            .font(QMXTypography.label)
                                    }
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .padding(.horizontal, QMXSpacing.ms)
                                    .frame(height: 30)
                                    .background(
                                        Capsule(style: .continuous)
                                            .fill(QMXTheme.cardSurface)
                                            .shadow(color: QMXTheme.cardShadow, radius: 6, y: 2)
                                    )
                                    .overlay(
                                        Capsule(style: .continuous)
                                            .strokeBorder(QMXTheme.cardBorder, lineWidth: 0.75)
                                    )
                                }
                                .buttonStyle(.plain)
                                .padding(.bottom, QMXSpacing.ms)
                                .transition(reduceMotion ? .identity : .opacity.combined(with: .move(edge: .bottom)))
                                .help("滚动至最新消息底部")
                            }
                        }
                        .onAppear {
                            loadDraftIntoComposer(for: thread.id)
                            store.activateBrainThread(thread.id)
                            if !applyPendingAnchorIfNeeded(thread, proxy: proxy) {
                                threadScrollState.forceAnchorToBottom()
                                scrollThreadToBottom(proxy)
                            }
                        }
                        .onChange(of: thread.id) { newThreadID in
                            loadDraftIntoComposer(for: newThreadID)
                            store.activateBrainThread(newThreadID)
                            if !applyPendingAnchorIfNeeded(thread, proxy: proxy) {
                                threadScrollState.forceAnchorToBottom()
                                scrollThreadToBottom(proxy)
                            }
                        }
                        .onChange(of: pendingAnchorTurnID) { _ in
                            _ = applyPendingAnchorIfNeeded(thread, proxy: proxy)
                        }
                        .onChange(of: store.composerDrafts[thread.id]) { _ in
                            loadDraftIntoComposer(for: thread.id)
                        }
                        .onChange(of: threadFollowUpText) { _ in
                            persistComposerDraft(for: thread.id)
                        }
                        .onChange(of: threadAttachments) { _ in
                            persistComposerDraft(for: thread.id)
                        }
                        .onChange(of: threadContextRefs) { _ in
                            persistComposerDraft(for: thread.id)
                        }
                        .onChange(of: threadSelectedSkillIDs) { _ in
                            persistComposerDraft(for: thread.id)
                        }
                        .onChange(of: thread.turns.count) { _ in
                            if threadScrollState.handleStreamGrowth() {
                                scrollThreadToBottom(proxy)
                            }
                        }
                        .onChange(of: thread.turns.last?.body) { _ in
                            if threadScrollState.handleStreamGrowth() {
                                scrollThreadToBottom(proxy)
                            }
                        }
                        .onChange(of: thread.turns.last?.media?.count) { _ in
                            if threadScrollState.handleStreamGrowth() {
                                scrollThreadToBottom(proxy)
                            }
                        }

                        // Floating Rounded Adaptive Chat Composer
                        threadContinueDock(thread, lanePadding: lanePadding, laneMaxWidth: laneMaxWidth)
                    }
                }
            }
            .background(QMXTheme.surface)
        }
    }

    private func newThreadEmptyWelcome(_ thread: WorkspaceThread) -> some View {
        let starters = [
            "帮我梳理今天的工作重点",
            "总结我最近的文档与待办",
            "对比两个方案的优缺点",
        ]
        return VStack(spacing: 12) {
            VStack(spacing: 4) {
                Text("开始一段新对话")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("支持引用本地资料或直接点选下方示例开始")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            HStack(spacing: 8) {
                ForEach(starters, id: \.self) { prompt in
                    Button {
                        submitThreadFollowUp(prompt, from: thread)
                    } label: {
                        Text(prompt)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(1)
                            .padding(.horizontal, 12)
                            .frame(height: 28)
                            .background(
                                Capsule().fill(QMXTheme.surfaceRaised)
                            )
                            .overlay(
                                Capsule().strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                            )
                    }
                    .buttonStyle(.plain)
                    .disabled(brainClient.isGenerating)
                }
            }
        }
    }

    func threadContinueDock(
        _ thread: WorkspaceThread,
        lanePadding: CGFloat = 28,
        laneMaxWidth: CGFloat = QMXTheme.readingMaxWidth
    ) -> some View {
        let isTodayThread = Calendar.current.isDateInToday(thread.day)
        return QMXChatComposer(
            brainClient: brainClient,
            text: $threadFollowUpText,
            attachments: $threadAttachments,
            contextRefs: $threadContextRefs,
            selectedSkillIDs: $threadSelectedSkillIDs,
            placeholder: thread.turns.isEmpty
                ? "输入消息；@ 引用资料，/ 使用技能…"
                : (isTodayThread ? "继续对话；@ 引用资料，/ 使用技能…" : "基于这段历史对话继续延伸；@ 引用资料，/ 使用技能…"),
            isBusy: brainClient.isGenerating,
            busyStatusText: brainClient.toolStatusText.isEmpty ? "启明星正在思考与生成…" : brainClient.toolStatusText,
            contextHint: (!isTodayThread && !thread.turns.isEmpty) ? "延续 \(dayLabel(thread.day)) 上下文" : nil,
            accessibilityIDPrefix: "qmx.threadComposer",
            onSubmit: {
                submitThreadFollowUp(threadFollowUpText, from: thread)
            },
            onCancel: {
                brainClient.cancelActiveTurn(reason: "user_cancelled")
            }
        )
        .padding(.horizontal, lanePadding)
        .padding(.top, 6)
        .padding(.bottom, 16)
        .frame(maxWidth: laneMaxWidth, alignment: .leading)
        .frame(maxWidth: .infinity, alignment: .center)
    }

    var threadRefPopoverContent: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("引用本地文档 / 主题")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Text("插入 [[双链]]")
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.6)

            if threadRefCandidates.isEmpty {
                Text("暂无可引用的文档或主题页")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(16)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(threadRefCandidates.prefix(12)) { page in
                            Button {
                                insertThreadWikiRef(page)
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: page.kind == "doc" ? "doc.text" : "books.vertical")
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(QMXTheme.accent)
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(page.title)
                                            .font(.system(size: 12.5, weight: .medium))
                                            .foregroundStyle(QMXTheme.textPrimary)
                                            .lineLimit(1)
                                        Text(page.path)
                                            .font(.system(size: 11.5, design: .monospaced))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                            .lineLimit(1)
                                    }
                                    Spacer()
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(6)
                }
                .frame(maxHeight: 240)
            }
        }
        .frame(width: 300)
        .background(QMXTheme.surface)
    }

    func openThreadRefPopover() async {
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        let combined = await docs + topics
        threadRefCandidates = combined
        showThreadRefPopover = true
    }

    func insertThreadWikiRef(_ page: WikiPageSummary) {
        if threadFollowUpText.hasSuffix("/") {
            threadFollowUpText.removeLast()
        }
        let prefix = threadFollowUpText.isEmpty || threadFollowUpText.hasSuffix(" ") ? "" : " "
        threadFollowUpText += "\(prefix)[[\(page.title)]] "
        showThreadRefPopover = false
    }

    func pickThreadAttachment() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK else { return }
        let urls = panel.urls
        Task { @MainActor in
            for url in urls {
                if let uploaded = await brainClient.uploadArtifact(fileURL: url) {
                    threadAttachments.append(uploaded)
                }
            }
        }
    }

    func submitThreadFollowUp(_ raw: String, from thread: WorkspaceThread) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (!trimmed.isEmpty || !threadAttachments.isEmpty || !threadContextRefs.isEmpty
                || !threadSelectedSkillIDs.isEmpty), !brainClient.isGenerating else { return }

        let staged = threadAttachments
        let stagedRefs = threadContextRefs
        let stagedSkills = threadSelectedSkillIDs
        let displayPrompt: String = {
            if !trimmed.isEmpty { return trimmed }
            let parts = stagedRefs.map { "@\($0.displayLabel)" } + stagedSkills.map { "/\($0)" } + staged.map { "[附件:\($0.filename)]" }
            return parts.joined(separator: " ")
        }()
        // True multi-thread continuity: send the clean prompt + thread_id directly to Brain;
        // Brain assembles authentic session history & rolling summary from SQLite (eliminates F4 text injection).
        let outgoing = trimmed.isEmpty ? "请分析我引用的上下文与文件" : trimmed

        isSyncingThreadDraft = true
        threadFollowUpText = ""
        threadAttachments = []
        threadContextRefs = []
        threadSelectedSkillIDs = []
        isSyncingThreadDraft = false
        store.clearDraft(for: thread.id)
        showThreadRefPopover = false
        threadScrollState.forceAnchorToBottom()

        if let turnId = brainClient.sendText(
            outgoing,
            attachments: staged,
            contextRefs: stagedRefs.map(\.payload),
            skillIDs: stagedSkills,
            threadId: thread.id
        ) {
            store.registerTurn(turnId, inThread: thread.id, displayPrompt: displayPrompt)
            selectedID = thread.id
            syncActiveTab()
        }
    }

    func threadDisplayTitle(_ thread: WorkspaceThread) -> String {
        if let storedTitle = store.threadTitles[thread.id]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !storedTitle.isEmpty {
            return storedTitle
        }
        if let firstPrompt = thread.turns.first(where: { !$0.prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })?.prompt {
            let parsed = qmxExtractUserPromptMetadata(firstPrompt)
            let cleaned = (parsed.body.isEmpty ? firstPrompt : parsed.body)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if cleaned.count <= 36 { return cleaned }
            return String(cleaned.prefix(36)) + "…"
        }
        return thread.turns.isEmpty ? "新对话" : "\(dayLabel(thread.day))的对话"
    }

    func turnSummaryTitle(_ turn: WorkspaceItem, index: Int) -> String {
        let rawPrompt = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let parsed = qmxExtractUserPromptMetadata(rawPrompt)
        let prompt = parsed.body.isEmpty ? rawPrompt : parsed.body
        if !prompt.isEmpty {
            return prompt.count <= 28 ? prompt : String(prompt.prefix(28)) + "…"
        }
        return "第 \(index) 轮对话"
    }

    func turnView(
        _ turn: WorkspaceItem,
        isLatestTurn: Bool = false
    ) -> some View {
        let rawTurnID = turn.id.hasPrefix("turn_") ? String(turn.id.dropFirst("turn_".count)) : turn.id
        let liveEntry = brainClient.messages.last {
            !$0.isUser && ConversationTurnID.isSame($0.turnId, turn.id)
        }
        let liveUserEntry = brainClient.messages.last {
            $0.isUser && ConversationTurnID.isSame($0.turnId, turn.id)
        }
        let prompt = WorkspaceTranscriptPrompt(
            recorded: turn.prompt,
            liveUserText: liveUserEntry?.text
        )
        let cards = turn.cards ?? []
        let sources = turn.sources ?? []
        let visibleMedia = qmxMediaWithoutInlineTables(turn.media ?? [], answer: turn.body, cards: cards)
        let isStreamingThisTurn = turn.status == "streaming"
            || (isLatestTurn && brainClient.isGenerating && turn.status == "waiting" && !WorkspaceThread.isStaleWaiting(turn))
        let toolStatus = isStreamingThisTurn ? brainClient.toolStatusText : ""
        let reasoning = liveEntry?.reasoningText ?? ""
        let phase = ConversationTurnPhase.resolve(
            status: turn.status,
            isLive: isStreamingThisTurn,
            hasAnswer: !turn.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
            hasCards: !cards.isEmpty,
            isReasoning: liveEntry?.isReasoningStreaming ?? false,
            toolStatusText: toolStatus,
            isStale: WorkspaceThread.isStaleWaiting(turn)
        )
        let presentation = WorkspaceTranscriptTurnPresentation(
            phase: phase,
            isStreaming: isStreamingThisTurn,
            hasAnswer: !turn.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
            hasCards: !cards.isEmpty,
            hasReasoning: !reasoning.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        )

        return VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            if prompt.isVisible {
                WorkspaceTranscriptPromptHeader(prompt: prompt)
                Divider().opacity(0.45)
            }

            HStack(alignment: .top, spacing: QMXSpacing.sm) {
                MorningStarMark(size: 16, color: QMXTheme.textSecondary)
                    .frame(width: WorkspaceTranscriptPromptHeader.authorLaneWidth, height: 22)

                VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                    // The title occupies this row in every phase. Inline status can
                    // fold away without taking the first line of the answer with it.
                    HStack(alignment: .top, spacing: QMXSpacing.ms) {
                        Text("启明星")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .frame(minHeight: 22, alignment: .leading)
                            .accessibilityAddTraits(.isHeader)

                        if presentation.showsStatus {
                            TurnStatusLane(
                                phase: phase,
                                toolStatusText: toolStatus,
                                reasoningText: reasoning,
                                reasoningElapsedSec: liveEntry?.reasoningElapsedSec ?? 0,
                                compact: false
                            )
                            .frame(minHeight: 22, alignment: .leading)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)

                    // Partial answers remain available on stop/failure. Only the
                    // status changes; the renderer keeps its identity and position.
                    if presentation.hasAnswer {
                        workspaceTranscriptAnswer(turn, isStreaming: isStreamingThisTurn)
                    }
                    if presentation.showsCompletedFallback {
                        Text(statusLabel(turn.status))
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textTertiary)
                    }

                    ForEach(cards) { card in
                        QMXOutputCardView(
                            card: card,
                            onOpenTable: { table in
                                store.openCardTable(table, media: turn.media, contextTitle: "工作区")
                            },
                            onAction: { action in
                                store.sendCardAction(card, action: action, turnItemID: turn.id)
                            }
                        )
                    }

                    if !sources.isEmpty || !visibleMedia.isEmpty {
                        threadTurnSourcesFold(turnID: turn.id, sources: sources, media: visibleMedia)
                    }

                    if presentation.showsActions {
                        workspaceTranscriptActions(turn, rawTurnID: rawTurnID)
                            .padding(.top, QMXSpacing.xs)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func workspaceTranscriptAnswer(_ turn: WorkspaceItem, isStreaming: Bool) -> TurnRenderer {
        let tableMedia = (turn.media ?? []).filter(\.isMarkdownTable)
        return TurnRenderer(
            text: turn.body,
            turnID: turn.id,
            isStreaming: isStreaming,
            settledOnly: !isStreaming,
            density: .full,
            fontSize: 15,
            tableMedia: tableMedia,
            onOpenTable: { index, parsedTable in
                if tableMedia.indices.contains(index) {
                    let mediaItem = tableMedia[index]
                    MediaViewerLauncher.open(
                        items: [mediaItem],
                        selectedID: mediaItem.mediaId,
                        title: mediaItem.title.isEmpty ? "表格" : mediaItem.title,
                        contextLabel: "工作区",
                        prefersLargeWindow: true
                    )
                } else if let parsedTable {
                    store.openCardTable(parsedTable, media: turn.media, contextTitle: "工作区")
                }
            }
        )
    }

    private func workspaceTranscriptActions(_ turn: WorkspaceItem, rawTurnID: String) -> TurnActionBar {
        TurnActionBar(
            isCopied: copiedTurnID == turn.id,
            isPromoting: promotingTurnID == turn.id,
            rating: turnRatings[turn.id],
            timestampText: timeLabel(turn.updatedAt),
            promoteLabel: "保存为文档",
            onCopy: {
                let exported = TurnExportFormatter.format(
                    prompt: turn.prompt,
                    body: turn.body,
                    cards: turn.cards ?? [],
                    sources: turn.sources ?? []
                )
                copyToPasteboard(exported.plainCopyText)
                copiedTurnID = turn.id
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                    if copiedTurnID == turn.id { copiedTurnID = nil }
                }
            },
            onPromote: {
                Task { await promoteTurnToLiveDoc(turn) }
            },
            onRate: { rating in
                turnRatings[turn.id] = rating
                Task {
                    await brainClient.sendFeedback(
                        turnId: rawTurnID,
                        rating: rating,
                        prompt: turn.prompt,
                        answer: turn.body
                    )
                }
            }
        )
    }

    func threadTurnSourcesFold(
        turnID: String,
        sources: [SourceItem],
        media: [MediaItem]
    ) -> some View {
        let isOpen = expandedTurnSourcesIDs.contains(turnID)
        var parts: [String] = []
        if !sources.isEmpty { parts.append("参考 \(sources.count) 处来源") }
        if !media.isEmpty { parts.append("附 \(media.count) 项媒体") }
        let summary = parts.joined(separator: " · ")

        return VStack(alignment: .leading, spacing: 8) {
            Divider().opacity(0.6)
            HStack(spacing: 10) {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) {
                        if isOpen {
                            _ = expandedTurnSourcesIDs.remove(turnID)
                        } else {
                            _ = expandedTurnSourcesIDs.insert(turnID)
                        }
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "link")
                            .font(.system(size: 11.5, weight: .regular))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text(summary)
                            .font(QMXTypography.caption)
                            .foregroundStyle(isOpen ? QMXTheme.accent : QMXTheme.textSecondary)
                        Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .accessibilityHidden(true)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(summary)
                .accessibilityValue(isOpen ? "已展开" : "已折叠")

                Spacer(minLength: QMXSpacing.xs)

                if let firstMedia = media.first {
                    Button {
                        MediaViewerLauncher.open(
                            items: media,
                            selectedID: firstMedia.mediaId,
                            title: firstMedia.title.isEmpty ? "对话附件" : firstMedia.title,
                            contextLabel: "工作区",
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

            if isOpen {
                VStack(alignment: .leading, spacing: 8) {
                    if !sources.isEmpty {
                        SourceChipsView(sources: sources)
                    }
                    if !media.isEmpty {
                        MediaStripView(media: media, mode: .expanded, contextTitle: "工作区")
                    }
                }
                .padding(.top, 2)
            }
        }
        .padding(.top, 4)
    }

    func promoteTurnToLiveDoc(_ turn: WorkspaceItem) async {
        guard promotingTurnID == nil else { return }
        promotingTurnID = turn.id
        defer { promotingTurnID = nil }

        let exported = TurnExportFormatter.format(
            prompt: turn.prompt,
            body: turn.body,
            cards: turn.cards ?? [],
            sources: turn.sources ?? []
        )
        guard !exported.markdown.isEmpty else { return }

        if let created = await store.createWikiPage(
            title: exported.title,
            kind: "doc",
            markdown: exported.markdown,
            origin: exported.origin
        ) {
            selectedWikiTag = ""
            selectedOriginFilter = ""
            search = ""
            wikiSourceMode = false
            navigate(to: .docs, selecting: created.path)
        }
    }
}

private struct ThreadNearBottomKey: PreferenceKey {
    static let defaultValue: Bool = true

    static func reduce(value: inout Bool, nextValue: () -> Bool) {
        value = nextValue()
    }
}


// MARK: - Workspace transcript presentation

/// Display only leading metadata the existing transport actually recorded.
/// Prefer the stored prompt for the user's words even if the live entry has an
/// attachment prefix or backend-generated fallback text.
struct WorkspaceTranscriptPrompt: Equatable {
    let body: String
    let badges: [QMXUserPromptBadge]

    init(recorded: String, liveUserText: String? = nil) {
        let stored = qmxExtractUserPromptMetadata(recorded)
        body = stored.badges.isEmpty ? recorded : stored.body
        if !stored.badges.isEmpty {
            badges = stored.badges
        } else if let liveUserText {
            badges = qmxExtractUserPromptMetadata(liveUserText).badges
        } else {
            badges = []
        }
    }

    var hasBody: Bool { !body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    var isVisible: Bool { hasBody || !badges.isEmpty }
}

/// Answers and cards survive terminal states; only settled, exportable content
/// receives the per-turn actions.
struct WorkspaceTranscriptTurnPresentation: Equatable {
    let phase: ConversationTurnPhase
    let isStreaming: Bool
    let hasAnswer: Bool
    let hasCards: Bool
    let hasReasoning: Bool

    var showsStatus: Bool {
        phase.isActive || phase == .cancelled || phase == .error || hasReasoning
    }
    var showsActions: Bool {
        !phase.isActive && !isStreaming && (hasAnswer || hasCards)
    }
    var showsCompletedFallback: Bool {
        phase == .completed && !isStreaming && !hasAnswer && !hasCards
    }
}

private struct WorkspaceTranscriptPromptHeader: View {
    static let authorLaneWidth: CGFloat = 22
    let prompt: WorkspaceTranscriptPrompt

    var body: some View {
        HStack(alignment: .top, spacing: QMXSpacing.sm) {
            Text("你")
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.textTertiary)
                .frame(width: Self.authorLaneWidth, height: 22, alignment: .leading)

            VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                if prompt.hasBody {
                    Text(verbatim: prompt.body)
                        .font(QMXTypography.rowTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineSpacing(3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, minHeight: 22, alignment: .leading)
                        .textSelection(.enabled)
                        .accessibilityAddTraits(.isHeader)
                }

                if !prompt.badges.isEmpty {
                    HStack(alignment: .top, spacing: QMXSpacing.sm) {
                        Text("本轮输入")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .fixedSize()
                            .padding(.top, QMXSpacing.xs)
                        WorkspaceTranscriptBadgeFlow {
                            ForEach(prompt.badges) { badge in
                                badgeView(badge)
                            }
                        }
                    }
                    .accessibilityElement(children: .contain)
                    .accessibilityLabel("本轮输入")
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func badgeView(_ badge: QMXUserPromptBadge) -> some View {
        let accessibilityLabel = badge.icon == "paperclip" ? "附件：\(badge.label)" : badge.label
        return HStack(alignment: .top, spacing: QMXSpacing.xs) {
            Image(systemName: badge.icon)
                .accessibilityHidden(true)
            Text(verbatim: badge.label)
                .fixedSize(horizontal: false, vertical: true)
        }
        .font(QMXTypography.caption)
        .foregroundStyle(QMXTheme.textSecondary)
        .padding(.horizontal, QMXSpacing.sm)
        .padding(.vertical, QMXSpacing.xs)
        .background(QMXTheme.surfaceMuted.opacity(0.48), in: RoundedRectangle(cornerRadius: QMXTheme.controlRadius))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityLabel)
        .help(badge.label)
    }
}


/// Unlike the generic single-line chip layout, transcript inputs must be
/// measured again after width is capped so line breaks reserve their real height.
private struct WorkspaceTranscriptBadgeFlow: Layout {
    private let spacing = QMXSpacing.xs
    private let maxChipWidth: CGFloat = 216

    private struct Chip {
        let origin: CGPoint
        let proposedWidth: CGFloat
    }

    private func layout(for proposedWidth: CGFloat?, subviews: Subviews) -> (size: CGSize, chips: [Chip]) {
        let availableWidth = proposedWidth.flatMap { $0.isFinite ? max(1, $0) : nil }
        let chipLimit = min(maxChipWidth, availableWidth ?? maxChipWidth)
        var chips: [Chip] = []
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var contentWidth: CGFloat = 0

        for subview in subviews {
            let natural = subview.sizeThatFits(.unspecified)
            let width = min(chipLimit, max(1, ceil(natural.width)))
            let proposal = ProposedViewSize(width: width, height: nil)
            let height = ceil(subview.sizeThatFits(proposal).height)
            if let availableWidth, x > 0, x + width > availableWidth {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            chips.append(Chip(origin: CGPoint(x: x, y: y), proposedWidth: width))
            contentWidth = max(contentWidth, x + width)
            x += width + spacing
            rowHeight = max(rowHeight, height)
        }
        return (CGSize(width: availableWidth ?? contentWidth, height: y + rowHeight), chips)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) -> CGSize {
        layout(for: proposal.width, subviews: subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) {
        let chips = layout(for: bounds.width, subviews: subviews).chips
        for (subview, chip) in zip(subviews, chips) {
            subview.place(
                at: CGPoint(x: bounds.minX + chip.origin.x, y: bounds.minY + chip.origin.y),
                anchor: .topLeading,
                proposal: ProposedViewSize(width: chip.proposedWidth, height: nil)
            )
        }
    }
}
