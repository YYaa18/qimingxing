import AppKit
import SwiftUI
import UniformTypeIdentifiers

extension WorkspaceRootView {
    func scrollThreadToBottom(_ proxy: ScrollViewProxy) {
        DispatchQueue.main.async {
            proxy.scrollTo("workspace-thread-bottom", anchor: .bottom)
        }
    }

    func threadDetail(_ thread: WorkspaceThread) -> some View {
        let isThreadActive = thread.isStreaming
            || (brainClient.isGenerating && thread.turns.last?.status == "waiting" && !WorkspaceThread.isStaleWaiting(thread.turns.last!))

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
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }

                    Spacer(minLength: 8)

                    if thread.turnCount > 1 {
                        Menu {
                            ForEach(Array(thread.turns.enumerated()), id: \.element.id) { idx, turn in
                                let label = turnSummaryTitle(turn, index: idx + 1)
                                Button("\(idx + 1). \(timeLabel(turn.createdAt))  \(label)") {
                                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.04) {
                                        withAnimation(.easeOut(duration: 0.2)) {
                                            proxy.scrollTo(turn.id, anchor: .top)
                                        }
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 5) {
                                Text("目录 (\(thread.turnCount) 轮)")
                                    .font(.system(size: 12.5, weight: .medium))
                                Image(systemName: "chevron.down")
                                    .font(.system(size: 9.5, weight: .semibold))
                            }
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, 8)
                            .frame(height: 28)
                            .contentShape(Rectangle())
                        }
                        .menuStyle(.borderlessButton)
                        .menuIndicator(.hidden)
                        .fixedSize()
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
                                .font(.system(size: 12, weight: .medium))
                        }
                        .buttonStyle(.qmxIcon)
                        .help("复制整段对话")
                    }

                    Button {
                        startNewWorkspaceConversation()
                    } label: {
                        Label("新对话", systemImage: "plus")
                            .font(.system(size: 12.5, weight: .medium))
                    }
                    .buttonStyle(.qmxSecondary)
                    .help("在工作区开启一段新的独立对话")
                }
                .padding(.horizontal, 20)
                .frame(height: QMXTheme.topbarHeight)

                Divider().opacity(0.45)

                // Traditional Chat Stream (Right-aligned user bubbles + Left-aligned AI prose)
                ScrollView {
                    if thread.turns.isEmpty {
                        newThreadEmptyWelcome(thread)
                            .padding(.horizontal, 36)
                            .padding(.top, 72)
                            .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .center)
                            .frame(maxWidth: .infinity, alignment: .center)
                    } else {
                        LazyVStack(alignment: .leading, spacing: 26) {
                            ForEach(Array(thread.turns.enumerated()), id: \.element.id) { idx, turn in
                                let isLast = idx == thread.turns.count - 1
                                turnView(turn, isLatestTurn: isLast)
                                    .id(turn.id)
                            }

                            Color.clear
                                .frame(height: 1)
                                .id("workspace-thread-bottom")
                        }
                        .padding(.horizontal, 36)
                        .padding(.top, 24)
                        .padding(.bottom, 20)
                        .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                        .frame(maxWidth: .infinity, alignment: .center)
                    }
                }
                .scrollIndicators(.hidden)
                .onAppear {
                    scrollThreadToBottom(proxy)
                }
                .onChange(of: thread.id) { _ in
                    scrollThreadToBottom(proxy)
                }
                .onChange(of: thread.turns.count) { _ in
                    scrollThreadToBottom(proxy)
                }
                .onChange(of: thread.turns.last?.body) { _ in
                    scrollThreadToBottom(proxy)
                }
                .onChange(of: thread.turns.last?.media?.count) { _ in
                    scrollThreadToBottom(proxy)
                }
                .onChange(of: thread.updatedAt) { _ in
                    scrollThreadToBottom(proxy)
                }

                // Floating Rounded Traditional Chat Composer
                threadContinueDock(thread)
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
        return VStack(spacing: 16) {
            ZStack {
                Circle()
                    .fill(QMXTheme.spaceConversations.opacity(0.12))
                    .frame(width: 54, height: 54)
                MorningStarMark(size: 28, color: QMXTheme.spaceConversations)
            }

            VStack(spacing: 5) {
                Text("开始一段新对话")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("在这里持续多轮探讨、引用本地文档，随时可将回答沉淀为活文档。")
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textSecondary)
            }

            HStack(spacing: 8) {
                ForEach(starters, id: \.self) { prompt in
                    Button {
                        submitThreadFollowUp(prompt, from: thread)
                    } label: {
                        Text(prompt)
                            .font(.system(size: 12.5))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, 12)
                            .frame(height: 30)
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
            .padding(.top, 6)
        }
    }

    func threadContinueDock(_ thread: WorkspaceThread) -> some View {
        let isTodayThread = Calendar.current.isDateInToday(thread.day)
        let isGenerating = brainClient.isGenerating
        let hasInput = !threadFollowUpText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !threadAttachments.isEmpty
        let canSend = hasInput && !isGenerating
        let activeModelName: String = {
            if let match = brainClient.profiles.first(where: { $0.name == brainClient.activeProfile }) {
                return match.label.isEmpty ? match.name : match.label
            }
            return brainClient.activeProfile.isEmpty ? "默认模型" : brainClient.activeProfile
        }()

        return VStack(spacing: 8) {
            // Subtle floating status pill above composer while generating (matches modern chat UX)
            if isGenerating {
                HStack(spacing: 7) {
                    QMXRingSpinner(size: 11, lineWidth: 1.75, color: QMXTheme.accent)
                    Text(brainClient.toolStatusText.isEmpty ? "启明星正在思考与生成…" : brainClient.toolStatusText)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                }
                .padding(.horizontal, 12)
                .frame(height: 26)
                .background(
                    Capsule(style: .continuous)
                        .fill(QMXTheme.surfaceRaised)
                )
                .overlay(
                    Capsule(style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
                .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            // Floating Rounded Composer Card (Screenshot 2 style)
            VStack(spacing: 0) {
                if !threadAttachments.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(threadAttachments) { att in
                                HStack(spacing: 5) {
                                    Image(systemName: "paperclip")
                                        .font(.system(size: 10.5))
                                        .foregroundStyle(QMXTheme.accent)
                                    Text(att.filename)
                                        .font(.system(size: 12, design: .monospaced))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Button {
                                        threadAttachments.removeAll { $0.id == att.id }
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 9, weight: .semibold))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                    }
                                    .buttonStyle(.plain)
                                }
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(
                                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                                        .fill(QMXTheme.accentSoft)
                                )
                            }
                        }
                        .padding(.horizontal, 14)
                        .padding(.top, 10)
                    }
                }

                TextField(
                    thread.turns.isEmpty
                        ? "输入消息，或输入 / 引用本地文档与主题…"
                        : (isTodayThread ? "继续对话，或输入 / 引用文档…" : "基于这段历史对话继续延伸…"),
                    text: $threadFollowUpText,
                    axis: .vertical
                )
                .textFieldStyle(.plain)
                .font(.system(size: 14.5))
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(1...6)
                .padding(.horizontal, 16)
                .padding(.top, 13)
                .padding(.bottom, 10)
                .onChange(of: threadFollowUpText) { newVal in
                    if newVal == "/" || newVal.hasSuffix(" /") {
                        Task { await openThreadRefPopover() }
                    }
                }
                .onSubmit {
                    submitThreadFollowUp(threadFollowUpText, from: thread)
                }

                // Bottom Toolbar inside Composer
                HStack(spacing: 8) {
                    Button {
                        pickThreadAttachment()
                    } label: {
                        Image(systemName: "plus")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(threadAttachments.isEmpty ? QMXTheme.textSecondary : QMXTheme.accent)
                            .frame(width: 28, height: 28)
                            .background(
                                Circle()
                                    .fill(threadAttachments.isEmpty ? Color.clear : QMXTheme.accentSoft)
                            )
                            .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .help("附带本地文件")

                    Button {
                        Task { await openThreadRefPopover() }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "doc.text")
                                .font(.system(size: 11, weight: .medium))
                            Text("引用")
                                .font(.system(size: 12, weight: .medium))
                        }
                        .foregroundStyle(showThreadRefPopover ? QMXTheme.accent : QMXTheme.textSecondary)
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                        .background(
                            Capsule(style: .continuous)
                                .fill(showThreadRefPopover ? QMXTheme.accentSoft : QMXTheme.surfaceRaised.opacity(0.65))
                        )
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .popover(isPresented: $showThreadRefPopover, arrowEdge: .top) {
                        threadRefPopoverContent
                    }
                    .help("引用本地文档或主题页（输入 / 也可呼出）")

                    if !isTodayThread && !thread.turns.isEmpty {
                        Text("延续 \(dayLabel(thread.day)) 上下文")
                            .font(.system(size: 11.5))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }

                    Spacer(minLength: 8)

                    if !brainClient.profiles.isEmpty {
                        Menu {
                            ForEach(brainClient.profiles) { profile in
                                Button {
                                    brainClient.setActiveProfile(profile.name)
                                } label: {
                                    let label = profile.label.isEmpty ? profile.name : profile.label
                                    if profile.name == brainClient.activeProfile {
                                        Label(label, systemImage: "checkmark")
                                    } else {
                                        Text(label)
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Text(activeModelName)
                                    .font(.system(size: 12, weight: .medium))
                                Image(systemName: "chevron.down")
                                    .font(.system(size: 9, weight: .semibold))
                            }
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, 8)
                            .frame(height: 26)
                            .contentShape(Rectangle())
                        }
                        .menuStyle(.borderlessButton)
                        .menuIndicator(.hidden)
                        .fixedSize()
                    } else {
                        Text(activeModelName)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }

                    Button {
                        NotificationCenter.default.post(name: .qmxToggleWalkieTalkie, object: nil)
                    } label: {
                        Image(systemName: "mic")
                            .font(.system(size: 13, weight: .regular))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(width: 28, height: 28)
                            .contentShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .help("语音输入")

                    if isGenerating {
                        Button {
                            brainClient.cancelActiveTurn(reason: "user_cancelled")
                        } label: {
                            Image(systemName: "stop.fill")
                                .font(.system(size: 10.5, weight: .bold))
                                .foregroundStyle(QMXTheme.primaryText)
                                .frame(width: 28, height: 28)
                                .background(
                                    Circle().fill(QMXTheme.primaryFill)
                                )
                        }
                        .buttonStyle(.plain)
                        .help("停止生成")
                    } else {
                        Button {
                            submitThreadFollowUp(threadFollowUpText, from: thread)
                        } label: {
                            Image(systemName: "arrow.up")
                                .font(.system(size: 12, weight: .bold))
                                .foregroundStyle(canSend ? QMXTheme.primaryText : QMXTheme.textTertiary)
                                .frame(width: 28, height: 28)
                                .background(
                                    Circle()
                                        .fill(canSend ? QMXTheme.primaryFill : QMXTheme.surfaceRaised)
                                )
                        }
                        .buttonStyle(.plain)
                        .disabled(!canSend)
                        .help("发送 (↵)")
                    }
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 10)
            }
            .background(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(QMXTheme.cardSurface)
                    .shadow(color: QMXTheme.cardShadow.opacity(1.25), radius: 10, y: 3)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .strokeBorder(QMXTheme.cardBorderHover.opacity(0.75), lineWidth: 0.9)
            )
        }
        .padding(.horizontal, 36)
        .padding(.top, 6)
        .padding(.bottom, 16)
        .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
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
        guard (!trimmed.isEmpty || !threadAttachments.isEmpty), !brainClient.isGenerating else { return }

        let displayPrompt = trimmed.isEmpty
            ? threadAttachments.map { "[附件:\($0.filename)]" }.joined(separator: " ")
            : trimmed
        let needsHistoryContext = !thread.turns.isEmpty
            && (!Calendar.current.isDateInToday(thread.day) || store.lastActiveBrainThreadID != thread.id)

        let outgoing: String
        if needsHistoryContext {
            let recentContext = thread.turns.suffix(3).map { turn -> String in
                let q = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
                let a = String(QMXCardMarkers.strip(turn.body).trimmingCharacters(in: .whitespacesAndNewlines).prefix(240))
                return "用户：\(q)\n助手：\(a)"
            }.joined(separator: "\n---\n")
            let question = trimmed.isEmpty ? "请分析我附带的文件" : trimmed
            outgoing = "[延续 \(dayLabel(thread.day)) 历史对话上下文]\n\(recentContext)\n\n当前追问：\(question)"
        } else {
            outgoing = trimmed
        }

        let staged = threadAttachments
        threadFollowUpText = ""
        threadAttachments = []
        showThreadRefPopover = false

        if let turnId = brainClient.sendText(outgoing, attachments: staged) {
            store.registerTurn(turnId, inThread: thread.id, displayPrompt: displayPrompt)
            selectedID = thread.id
            syncActiveTab()
        }
    }

    func threadDisplayTitle(_ thread: WorkspaceThread) -> String {
        if let firstPrompt = thread.turns.first(where: { !$0.prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })?.prompt {
            let cleaned = firstPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
            if cleaned.count <= 36 { return cleaned }
            return String(cleaned.prefix(36)) + "…"
        }
        return thread.turns.isEmpty ? "新对话" : "\(dayLabel(thread.day))的对话"
    }

    func turnSummaryTitle(_ turn: WorkspaceItem, index: Int) -> String {
        let prompt = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        if !prompt.isEmpty {
            return prompt.count <= 28 ? prompt : String(prompt.prefix(28)) + "…"
        }
        return "第 \(index) 轮对话"
    }

    func turnView(
        _ turn: WorkspaceItem,
        isLatestTurn: Bool = false
    ) -> some View {
        let isCopied = copiedTurnID == turn.id
        let isPromoting = promotingTurnID == turn.id
        let hasAnswer = !turn.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let isStreamingThisTurn = turn.status == "streaming"
            || (isLatestTurn && brainClient.isGenerating && turn.status == "waiting" && !WorkspaceThread.isStaleWaiting(turn))

        return VStack(alignment: .leading, spacing: 16) {
            // 1. User Message: Right-aligned rounded bubble (Screenshot 2 style)
            if !turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                HStack {
                    Spacer(minLength: 72)
                    Text(turn.prompt)
                        .font(.system(size: 14.5, weight: .regular))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineSpacing(4)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 11)
                        .background(
                            RoundedRectangle(cornerRadius: 18, style: .continuous)
                                .fill(QMXTheme.surfaceRaised)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 18, style: .continuous)
                                .strokeBorder(QMXTheme.borderSubtle.opacity(0.65), lineWidth: 0.75)
                        )
                }
            }

            // 2. Assistant Message: Left-aligned clean full-width prose
            VStack(alignment: .leading, spacing: 12) {
                if isStreamingThisTurn {
                    HStack(spacing: 7) {
                        QMXRingSpinner(size: 11.5, lineWidth: 1.75, color: QMXTheme.accent)
                        Text(
                            brainClient.toolStatusText.isEmpty
                                ? (turn.body.isEmpty ? "正在思考…" : "正在生成回复…")
                                : brainClient.toolStatusText
                        )
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                    }
                    .padding(.bottom, 2)
                }

                if turn.body.isEmpty && (turn.cards?.isEmpty ?? true) {
                    if !isStreamingThisTurn {
                        Text(turn.status == "waiting" ? (WorkspaceThread.isStaleWaiting(turn) ? "未完成" : "等待回复…") : statusLabel(turn.status))
                            .font(.system(size: 14))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                } else {
                    if !turn.body.isEmpty {
                        MarkdownMessageView(
                            text: turn.body,
                            inlineMaxColumns: 4,
                            fontSize: 15,
                            onOpenTable: { table in
                                store.openCardTable(
                                    table,
                                    media: turn.media,
                                    contextTitle: "工作区"
                                )
                            }
                        )
                    }
                    if let cards = turn.cards, !cards.isEmpty {
                        ForEach(cards) { card in
                            QMXOutputCardView(
                                card: card,
                                onOpenTable: { table in
                                    store.openCardTable(
                                        table,
                                        media: turn.media,
                                        contextTitle: "工作区"
                                    )
                                },
                                onAction: { action in
                                    store.sendCardAction(card, action: action, turnItemID: turn.id)
                                }
                            )
                        }
                    }
                    let turnSources = turn.sources ?? []
                    let turnStripMedia = qmxMediaWithoutInlineTables(
                        turn.media ?? [], answer: turn.body, cards: turn.cards ?? []
                    )
                    if !turnSources.isEmpty || !turnStripMedia.isEmpty {
                        threadTurnSourcesFold(
                            turnID: turn.id,
                            sources: turnSources,
                            media: turnStripMedia
                        )
                    }

                    // Quiet bottom action bar beneath assistant reply (Screenshot 2 style)
                    if hasAnswer && !isStreamingThisTurn {
                        HStack(spacing: 12) {
                            Button {
                                copyToPasteboard(QMXCardMarkers.strip(turn.body))
                                copiedTurnID = turn.id
                                DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                                    if copiedTurnID == turn.id { copiedTurnID = nil }
                                }
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: isCopied ? "checkmark" : "doc.on.doc")
                                        .font(.system(size: 11.5, weight: .regular))
                                    if isCopied {
                                        Text("已复制")
                                            .font(.system(size: 11.5))
                                    }
                                }
                                .foregroundStyle(isCopied ? QMXTheme.success : QMXTheme.textTertiary)
                                .frame(height: 22)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .help("复制本轮回答")

                            Button {
                                Task { await promoteTurnToLiveDoc(turn) }
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "doc.badge.plus")
                                        .font(.system(size: 11.5, weight: .regular))
                                    Text(isPromoting ? "正在沉淀…" : "沉淀为活文档")
                                        .font(.system(size: 11.5, weight: .medium))
                                }
                                .foregroundStyle(QMXTheme.textSecondary)
                                .frame(height: 22)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .disabled(isPromoting)
                            .help("把这轮回答一键转为可编辑的本地活文档")

                            Text(timeLabel(turn.updatedAt))
                                .font(.system(size: 11.5, design: .monospaced))
                                .foregroundStyle(QMXTheme.textTertiary.opacity(0.85))
                                .monospacedDigit()

                            Spacer()
                        }
                        .padding(.top, 2)
                    }
                }
            }
            .padding(.horizontal, 2)
        }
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
                        Text("\(summary) \(isOpen ? "▴" : "▾")")
                            .font(.system(size: 12))
                            .foregroundStyle(isOpen ? QMXTheme.accent : QMXTheme.textSecondary)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                Spacer()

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

        let cleanBody = QMXCardMarkers.strip(turn.body).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanBody.isEmpty else { return }

        let rawTitle = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let title = rawTitle.isEmpty
            ? "对话沉淀"
            : (rawTitle.count <= 48 ? rawTitle : String(rawTitle.prefix(48)))
        let markdown: String
        if cleanBody.hasPrefix("# ") {
            markdown = cleanBody + "\n"
        } else {
            markdown = "# \(title)\n\n\(cleanBody)\n"
        }

        if let created = await store.createWikiPage(
            title: title,
            kind: "doc",
            markdown: markdown,
            origin: "ai"
        ) {
            selectedWikiTag = ""
            selectedOriginFilter = ""
            search = ""
            wikiSourceMode = false
            navigate(to: .docs, selecting: created.path)
        }
    }
}
