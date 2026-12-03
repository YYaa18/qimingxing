import AppKit
import SwiftUI
import UniformTypeIdentifiers

extension WorkspaceRootView {
    func scrollThreadToBottom(_ proxy: ScrollViewProxy) {
        // LazyVStack may not have realized the last turn on first appearance.
        // Scroll a sentinel after the next layout pass instead of only to the
        // last lazy row (which can silently no-op).
        DispatchQueue.main.async {
            proxy.scrollTo("workspace-thread-bottom", anchor: .bottom)
        }
    }


    func threadDetail(_ thread: WorkspaceThread) -> some View {
        let shouldFoldEarlier = thread.turns.count >= 4
        let splitIndex = shouldFoldEarlier ? max(0, thread.turns.count - 3) : 0
        let earlierTurns = shouldFoldEarlier ? Array(thread.turns[0..<splitIndex]) : []
        let recentTurns = shouldFoldEarlier ? Array(thread.turns[splitIndex...]) : thread.turns
        let isEarlierIndexOpen = showEarlierIndexThreadID == thread.id
        let allEarlierExpanded = showAllEarlierTurnsThreadID == thread.id

        return ScrollViewReader { proxy in
            VStack(spacing: 0) {
                HStack(alignment: .center, spacing: 10) {
                    focusModeToggleButton

                    Text("\(dayLabel(thread.day)) · 共 \(thread.turnCount) 轮")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)

                    Spacer(minLength: 8)

                    if thread.turnCount > 1 {
                        Menu {
                            ForEach(Array(thread.turns.enumerated()), id: \.element.id) { idx, turn in
                                let label = turnSummaryTitle(turn, index: idx + 1)
                                Button("\(idx + 1). \(timeLabel(turn.createdAt))  \(label)") {
                                    showEarlierIndexThreadID = thread.id
                                    _ = expandedTurnIDs.insert(turn.id)
                                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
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

                    Button {
                        NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                    } label: {
                        Label("新对话", systemImage: "plus")
                            .font(.system(size: 12.5, weight: .medium))
                    }
                    .buttonStyle(.qmxSecondary)
                }
                .padding(.horizontal, 20)
                .frame(height: QMXTheme.topbarHeight)

                Divider().opacity(0.6)

                ScrollView {
                    VStack(alignment: .leading, spacing: 0) {
                        // Stitch Screen 02: State C ultra-quiet single-line fold -> State A borderless hairline index
                        if !earlierTurns.isEmpty {
                            VStack(alignment: .leading, spacing: 0) {
                                if !isEarlierIndexOpen && !allEarlierExpanded {
                                    let firstTime = timeLabel(earlierTurns.first!.createdAt)
                                    let lastTime = timeLabel(earlierTurns.last!.createdAt)
                                    Button {
                                        withAnimation(.easeOut(duration: 0.2)) {
                                            showEarlierIndexThreadID = thread.id
                                        }
                                    } label: {
                                        HStack(spacing: 12) {
                                            Rectangle()
                                                .fill(QMXTheme.hairline)
                                                .frame(height: 0.5)
                                            Text("已折叠更早 \(earlierTurns.count) 轮对话（\(firstTime) – \(lastTime)）· 展开查看")
                                                .font(.system(size: 12))
                                                .foregroundStyle(QMXTheme.textTertiary)
                                                .fixedSize()
                                            Rectangle()
                                                .fill(QMXTheme.hairline)
                                                .frame(height: 0.5)
                                        }
                                        .padding(.vertical, 6)
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                } else {
                                    HStack {
                                        Text("更早的 \(earlierTurns.count) 轮对话")
                                            .font(.system(size: 12, weight: .medium))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                        Spacer()
                                        Button(allEarlierExpanded ? "仅看索引" : "全部展开") {
                                            withAnimation(.easeOut(duration: 0.2)) {
                                                showAllEarlierTurnsThreadID = allEarlierExpanded ? nil : thread.id
                                            }
                                        }
                                        .buttonStyle(.plain)
                                        .font(.system(size: 12, weight: .medium))
                                        .foregroundStyle(QMXTheme.textSecondary)

                                        Button("收起 ↑") {
                                            withAnimation(.easeOut(duration: 0.2)) {
                                                showEarlierIndexThreadID = nil
                                                showAllEarlierTurnsThreadID = nil
                                                for t in earlierTurns {
                                                    _ = expandedTurnIDs.remove(t.id)
                                                }
                                            }
                                        }
                                        .buttonStyle(.plain)
                                        .font(.system(size: 12, weight: .medium))
                                        .foregroundStyle(QMXTheme.accent)
                                        .padding(.leading, 10)
                                    }
                                    .padding(.bottom, 8)
                                    Divider().opacity(0.6)

                                    ForEach(Array(earlierTurns.enumerated()), id: \.element.id) { idx, turn in
                                        let isExpanded = allEarlierExpanded || expandedTurnIDs.contains(turn.id)
                                        if isExpanded {
                                            turnView(turn, allowCollapse: !allEarlierExpanded, showTopDivider: idx > 0)
                                                .id(turn.id)
                                                .padding(.vertical, 14)
                                        } else {
                                            collapsedTurnRow(turn, index: idx + 1)
                                                .id(turn.id)
                                        }
                                    }
                                }
                            }
                            .padding(.bottom, 28)
                        }

                        LazyVStack(alignment: .leading, spacing: QMXTheme.turnSpacing) {
                            ForEach(Array(recentTurns.enumerated()), id: \.element.id) { idx, turn in
                                turnView(
                                    turn,
                                    allowCollapse: false,
                                    showTopDivider: idx > 0 || !earlierTurns.isEmpty
                                )
                                .id(turn.id)
                            }

                            Color.clear
                                .frame(height: 1)
                                .id("workspace-thread-bottom")
                        }
                    }
                    .padding(.horizontal, 36)
                    .padding(.top, 28)
                    .padding(.bottom, 24)
                    .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                    .frame(maxWidth: .infinity, alignment: .center)
                }
                .scrollIndicators(.hidden)
                .onAppear {
                    scrollThreadToBottom(proxy)
                }
                .onChange(of: thread.id) { _ in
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

                // Stitch Screen 13: Continue Chat Option B (Follow-up Chips + Refined Two-Tier Composer)
                threadContinueDock(thread)
            }
        }
    }

    func threadContinueDock(_ thread: WorkspaceThread) -> some View {
        let isTodayThread = Calendar.current.isDateInToday(thread.day)
        let suggestions = [
            "展开核心细节",
            "整理为对比表",
            "提炼行动清单",
        ]
        let canSend = (!threadFollowUpText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !threadAttachments.isEmpty)
            && !brainClient.isGenerating
        let activeModelName: String = {
            if let match = brainClient.profiles.first(where: { $0.name == brainClient.activeProfile }) {
                return match.label.isEmpty ? match.name : match.label
            }
            return brainClient.activeProfile.isEmpty ? "默认模型" : brainClient.activeProfile
        }()

        return VStack(spacing: 0) {
            Divider().opacity(0.55)
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(suggestions, id: \.self) { chip in
                                Button {
                                    submitThreadFollowUp(chip, from: thread)
                                } label: {
                                    Text("↳ \(chip)")
                                        .font(.system(size: 12))
                                        .foregroundStyle(QMXTheme.textSecondary)
                                        .fixedSize()
                                        .padding(.horizontal, 10)
                                        .frame(height: 24)
                                        .background(
                                            Capsule().fill(QMXTheme.listSurface)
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

                    Button {
                        Task { await openThreadRefPopover() }
                    } label: {
                        Text("/ 引用")
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(showThreadRefPopover ? QMXTheme.accent : QMXTheme.textTertiary)
                            .fixedSize()
                    }
                    .buttonStyle(.plain)
                    .popover(isPresented: $showThreadRefPopover, arrowEdge: .top) {
                        threadRefPopoverContent
                    }
                    .help("引用本地文档或主题页（输入 / 也可呼出）")
                }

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
                                            Text("×")
                                                .font(.system(size: 12))
                                                .foregroundStyle(QMXTheme.textTertiary)
                                        }
                                        .buttonStyle(.plain)
                                    }
                                    .padding(.horizontal, 8)
                                    .frame(height: 24)
                                    .background(
                                        RoundedRectangle(cornerRadius: 5, style: .continuous)
                                            .fill(QMXTheme.accentSoft)
                                    )
                                }
                            }
                            .padding(.horizontal, 12)
                            .padding(.top, 8)
                        }
                    }

                    TextField(
                        isTodayThread ? "继续追问，或输入 / 引用主题与文档…" : "基于这段历史对话继续追问（回复将进入今天的对话）…",
                        text: $threadFollowUpText
                    )
                    .textFieldStyle(.plain)
                    .font(.system(size: 14.5))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .onChange(of: threadFollowUpText) { newVal in
                        if newVal == "/" || newVal.hasSuffix(" /") {
                            Task { await openThreadRefPopover() }
                        }
                    }
                    .onSubmit {
                        submitThreadFollowUp(threadFollowUpText, from: thread)
                    }

                    Divider().opacity(0.55)

                    HStack(spacing: 8) {
                        Text(isTodayThread ? "延续当前对话上下文" : "承接 \(dayLabel(thread.day)) 对话并切至今日")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)

                        Spacer()

                        if brainClient.isGenerating {
                            ProgressView()
                                .controlSize(.mini)
                        }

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
                                Text("\(activeModelName) ▾")
                                    .font(.system(size: 12, design: .monospaced))
                                    .foregroundStyle(QMXTheme.textSecondary)
                            }
                            .menuStyle(.borderlessButton)
                            .menuIndicator(.hidden)
                            .fixedSize()
                        } else {
                            Text(activeModelName)
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }

                        Button {
                            NotificationCenter.default.post(name: .qmxToggleWalkieTalkie, object: nil)
                        } label: {
                            Image(systemName: "mic")
                                .font(.system(size: 12, weight: .regular))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .frame(width: 24, height: 24)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help("语音输入")

                        Button {
                            pickThreadAttachment()
                        } label: {
                            Image(systemName: "paperclip")
                                .font(.system(size: 12, weight: .regular))
                                .foregroundStyle(threadAttachments.isEmpty ? QMXTheme.textSecondary : QMXTheme.accent)
                                .frame(width: 24, height: 24)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help("附带本地文件继续追问")

                        Button {
                            submitThreadFollowUp(threadFollowUpText, from: thread)
                        } label: {
                            Image(systemName: "arrow.up")
                                .font(.system(size: 11, weight: .bold))
                                .foregroundStyle(canSend ? QMXTheme.primaryText : QMXTheme.textTertiary)
                                .frame(width: 24, height: 24)
                                .background(
                                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                                        .fill(canSend ? QMXTheme.primaryFill : QMXTheme.surfaceRaised)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                                        .strokeBorder(canSend ? Color.clear : QMXTheme.borderSubtle, lineWidth: 0.75)
                                )
                        }
                        .buttonStyle(.plain)
                        .disabled(!canSend)
                        .help("发送追问 (↵)")
                    }
                    .padding(.horizontal, 10)
                    .frame(height: 32)
                    .background(QMXTheme.listSurface.opacity(0.85))
                }
                .background(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(QMXTheme.surface)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            .padding(.horizontal, 36)
            .padding(.top, 10)
            .padding(.bottom, 16)
            .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .background(QMXTheme.surface)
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
        let isToday = Calendar.current.isDateInToday(thread.day)
        let outgoing: String
        if !isToday, let lastTurn = thread.turns.last {
            let ctxPrompt = lastTurn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
            let ctxBody = String(QMXCardMarkers.strip(lastTurn.body).trimmingCharacters(in: .whitespacesAndNewlines).prefix(260))
            outgoing = "[延续 \(dayLabel(thread.day)) 对话「\(ctxPrompt.prefix(40))」上下文]\n前情摘要：\(ctxBody)\n\n追问：\(trimmed.isEmpty ? "请分析我附带的文件" : trimmed)"
        } else {
            outgoing = trimmed
        }
        let staged = threadAttachments
        threadFollowUpText = ""
        threadAttachments = []
        showThreadRefPopover = false
        brainClient.sendText(outgoing, attachments: staged)

        if !isToday {
            // Ensure the user immediately sees the live streaming reply in Today's thread.
            let todayStart = Calendar.current.startOfDay(for: Date())
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) {
                if let todayThread = allThreads.first(where: { Calendar.current.isDate($0.day, inSameDayAs: todayStart) }) {
                    selectedID = WorkspaceEntry.thread(todayThread).id
                }
            }
        }
    }

    func threadDisplayTitle(_ thread: WorkspaceThread) -> String {
        if let firstPrompt = thread.turns.first(where: { !$0.prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })?.prompt {
            let cleaned = firstPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
            if cleaned.count <= 36 { return cleaned }
            return String(cleaned.prefix(36)) + "…"
        }
        return "\(dayLabel(thread.day))的对话"
    }

    func turnSummaryTitle(_ turn: WorkspaceItem, index: Int) -> String {
        let prompt = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        if !prompt.isEmpty {
            return prompt.count <= 28 ? prompt : String(prompt.prefix(28)) + "…"
        }
        return "第 \(index) 轮对话"
    }

    func collapsedTurnRow(_ turn: WorkspaceItem, index: Int) -> some View {
        let preview = QMXCardMarkers.strip(turn.body)
            .replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let cardCount = turn.cards?.count ?? 0
        let mediaCount = turn.media?.count ?? 0

        return Button {
            withAnimation(.easeOut(duration: 0.2)) {
                _ = expandedTurnIDs.insert(turn.id)
            }
        } label: {
            HStack(spacing: 12) {
                Text(timeLabel(turn.createdAt))
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()

                Text(turnSummaryTitle(turn, index: index))
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)

                if !preview.isEmpty {
                    Text("· \(preview)")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }

                Spacer(minLength: 8)

                if cardCount > 0 || mediaCount > 0 {
                    let countLabel = cardCount > 0 ? "\(cardCount) 卡片" : "\(mediaCount) 媒体"
                    Text(countLabel)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                }

                Image(systemName: "chevron.right")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 4)
            .frame(height: 40)
            .overlay(alignment: .bottom) {
                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(height: 0.5)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    func turnView(
        _ turn: WorkspaceItem,
        allowCollapse: Bool = false,
        showTopDivider: Bool = false
    ) -> some View {
        let isCopied = copiedTurnID == turn.id
        let isPromoting = promotingTurnID == turn.id
        let hasAnswer = !turn.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty

        return VStack(alignment: .leading, spacing: 14) {
            if showTopDivider {
                Divider().opacity(0.55)
                    .padding(.bottom, 6)
            }

            // Stitch Screen 02: Clean editorial question anchor (no box-in-box, no colored left bar)
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 8) {
                    Text("你 · \(timeLabel(turn.createdAt))")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                    Spacer()
                    if allowCollapse {
                        Button {
                            withAnimation(.easeOut(duration: 0.18)) {
                                _ = expandedTurnIDs.remove(turn.id)
                            }
                        } label: {
                            Text("收起 ↑")
                                .font(.system(size: 12))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .buttonStyle(.plain)
                    }
                }
                if !turn.prompt.isEmpty {
                    Text(turn.prompt)
                        .font(.system(size: 16.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                } else {
                    Text("对话提问")
                        .font(.system(size: 16.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
            }

            // AI Answer Block with Promote-to-Live-Doc action
            if turn.body.isEmpty && (turn.cards?.isEmpty ?? true) {
                Text(turn.status == "waiting" ? (WorkspaceThread.isStaleWaiting(turn) ? "未完成" : "等待回复…") : statusLabel(turn.status))
                    .font(.system(size: 14))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.horizontal, 4)
            } else {
                VStack(alignment: .leading, spacing: 14) {
                    if hasAnswer {
                        // Stitch Screen 02: Quiet borderless actions tucked top-right (no "+ 启明星" badge, no gray box)
                        HStack(spacing: 12) {
                            Spacer()
                            Button {
                                Task { await promoteTurnToLiveDoc(turn) }
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "doc.badge.plus")
                                        .font(.system(size: 11.5, weight: .regular))
                                    Text(isPromoting ? "正在沉淀…" : "沉淀为活文档")
                                        .font(.system(size: 12, weight: .medium))
                                }
                                .foregroundStyle(QMXTheme.accent)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .disabled(isPromoting)
                            .help("把这轮回答一键转为可编辑的本地活文档")

                            Button {
                                copyToPasteboard(QMXCardMarkers.strip(turn.body))
                                copiedTurnID = turn.id
                                DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                                    if copiedTurnID == turn.id { copiedTurnID = nil }
                                }
                            } label: {
                                Text(isCopied ? "已复制" : "复制")
                                    .font(.system(size: 12))
                                    .foregroundStyle(isCopied ? QMXTheme.success : QMXTheme.textSecondary)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .help("复制本轮回答")
                        }
                    }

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
                }
                .padding(.horizontal, 4)
            }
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
