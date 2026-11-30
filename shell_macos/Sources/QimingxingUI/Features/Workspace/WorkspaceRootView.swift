import AppKit
import Combine
import SwiftUI

// MARK: - View

enum WorkspaceFilter: String, CaseIterable, Identifiable {
    case today = "今天"
    case all = "全部"
    case conversations = "对话"
    case tasks = "任务"
    case artifacts = "产物"
    case journal = "日记"
    case topics = "主题库"
    case sources = "来源库"

    var id: Self { self }

    var isKnowledge: Bool {
        self == .journal || self == .topics || self == .sources
    }

    var wikiKind: String {
        switch self {
        case .journal: return "journal"
        case .sources: return "source"
        default: return "topic"
        }
    }

    static let dynamicFilters: [WorkspaceFilter] = [
        .today, .all, .conversations, .tasks, .artifacts
    ]
    static let knowledgeFilters: [WorkspaceFilter] = [
        .journal, .topics, .sources
    ]

    var icon: String {
        switch self {
        case .today: return "sun.max"
        case .all: return "tray.full"
        case .conversations: return "bubble.left.and.bubble.right"
        case .tasks: return "clock"
        case .artifacts: return "doc.richtext"
        case .journal: return "calendar"
        case .topics: return "books.vertical"
        case .sources: return "link"
        }
    }
}

struct WorkspaceRootView: View {
    @ObservedObject var store: WorkspaceStore
    @ObservedObject var brainClient: BrainClient

    @State private var filter: WorkspaceFilter = .today
    @State private var search = ""
    @State private var selectedID: String?
    @State private var copiedThreadID: String?

    var body: some View {
        HStack(spacing: 0) {
            filterSidebar
            Divider().opacity(0.5)
            timelineColumn
            Divider().opacity(0.5)
            detail
        }
        .frame(minWidth: 820, minHeight: 540)
        .background(QMXTheme.window)
        .onAppear {
            Task { await store.loadWikiCounts() }
            if selectedID == nil {
                selectedID = filteredEntries.first?.id
            }
        }
        .onChange(of: filter) { _ in
            if filter.isKnowledge {
                selectedID = nil
                Task { await store.loadWiki(kind: filter.wikiKind) }
            } else {
                selectedID = filteredEntries.first?.id
            }
        }
        .onChange(of: search) { _ in
            if filter.isKnowledge {
                let query = search.trimmingCharacters(in: .whitespacesAndNewlines)
                Task {
                    if query.isEmpty {
                        await store.loadWiki(kind: filter.wikiKind)
                    } else {
                        await store.searchWiki(query: query)
                    }
                }
            } else {
                selectedID = filteredEntries.first?.id
            }
        }
    }

    // MARK: Sidebar

    private var filterSidebar: some View {
        ZStack {
            VisualEffectBlur(material: .sidebar, blendingMode: .behindWindow)
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 8) {
                    MorningStarMark(size: 15, color: QMXTheme.textPrimary)
                    Text("工作区")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Spacer()
                }
                .padding(.horizontal, 18)
                .padding(.top, 38)
                .padding(.bottom, 16)

                Text("动态")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.horizontal, 18)
                    .padding(.bottom, 4)
                ForEach(WorkspaceFilter.dynamicFilters) { item in
                    filterRow(item)
                }
                Text("知识")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.horizontal, 18)
                    .padding(.top, 12)
                    .padding(.bottom, 4)
                ForEach(WorkspaceFilter.knowledgeFilters) { item in
                    filterRow(item)
                }
                Spacer(minLength: 0)
            }
        }
        .frame(width: 190)
    }

    private func countFor(_ item: WorkspaceFilter) -> Int {
        if item.isKnowledge {
            return store.wikiCounts[item.wikiKind] ?? 0
        }
        return entries(for: item).count
    }

    private func filterRow(_ item: WorkspaceFilter) -> some View {
        let selected = filter == item
        let count = countFor(item)
        return Button {
            filter = item
        } label: {
            HStack(spacing: 9) {
                Image(systemName: item.icon)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                    .frame(width: 18)
                Text(item.rawValue)
                    .font(.system(size: 13))
                    .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                Spacer()
                Text("\(count)")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
            }
            .padding(.horizontal, 10)
            .frame(height: 36)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 8)
    }

    // MARK: Timeline

    @ViewBuilder
    private var timelineColumn: some View {
        if filter.isKnowledge {
            wikiTimeline
        } else {
            timeline
        }
    }

    private var wikiTimeline: some View {
        VStack(spacing: 0) {
            TextField("搜索知识库", text: $search)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12))
                .padding(12)

            if store.wikiLoading {
                ProgressView()
                    .controlSize(.small)
                    .padding(.top, 18)
            } else if store.wikiPages.isEmpty {
                Text(store.wikiError.isEmpty ? "暂无知识页" : store.wikiError)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .multilineTextAlignment(.center)
                    .padding(24)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 2) {
                        ForEach(store.wikiPages) { page in
                            wikiRow(page)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.bottom, 12)
                }
                .scrollIndicators(.hidden)
            }
        }
        .frame(width: 300)
        .background(QMXTheme.surface.opacity(0.25))
    }

    private func wikiRow(_ page: WikiPageSummary) -> some View {
        let selected = selectedID == page.path
        return Button {
            selectedID = page.path
            Task { await store.openWikiPage(page.path) }
        } label: {
            HStack(alignment: .top, spacing: 9) {
                Image(systemName: filter.icon)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                    .frame(width: 18)
                    .padding(.top, 1)
                VStack(alignment: .leading, spacing: 3) {
                    Text(page.title)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Text(page.summary.isEmpty ? page.path : page.summary)
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(2)
                    if !page.tags.isEmpty {
                        Text(page.tags.prefix(2).joined(separator: " · "))
                            .font(.system(size: 10))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 0)
                if page.isPrivate {
                    Image(systemName: "lock.fill")
                        .font(.system(size: 9))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var timeline: some View {
        VStack(spacing: 0) {
            TextField("搜索工作区", text: $search)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12))
                .padding(12)

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 2) {
                    ForEach(groupedEntries, id: \.day) { group in
                        Text(dayLabel(group.day))
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .padding(.horizontal, 12)
                            .padding(.top, 10)
                            .padding(.bottom, 4)

                        ForEach(group.entries) { entry in
                            timelineRow(entry)
                        }
                    }
                }
                .padding(.horizontal, 8)
                .padding(.bottom, 12)
            }
            .scrollIndicators(.hidden)
        }
        .frame(width: 300)
        .background(QMXTheme.surface.opacity(0.25))
    }

    private func timelineRow(_ entry: WorkspaceEntry) -> some View {
        let selected = selectedID == entry.id
        return Button {
            selectedID = entry.id
        } label: {
            HStack(alignment: .top, spacing: 9) {
                Text(timeLabel(entry.updatedAt))
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(width: 38, alignment: .leading)
                    .padding(.top, 2)

                Image(systemName: entryIcon(entry))
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                    .frame(width: 18)
                    .padding(.top, 1)

                VStack(alignment: .leading, spacing: 3) {
                    Text(entryTitle(entry))
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Text(entrySubtitle(entry))
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .frame(height: 54)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(selected ? QMXTheme.hairline : .clear, lineWidth: 0.5)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func entryIcon(_ entry: WorkspaceEntry) -> String {
        switch entry {
        case .thread: return "bubble.left.and.bubble.right"
        case .item(let item): return item.kind.icon
        }
    }

    private func entryTitle(_ entry: WorkspaceEntry) -> String {
        switch entry {
        case .thread(let thread):
            return thread.displayTitle
        case .item(let item):
            return item.title
        }
    }

    private func entrySubtitle(_ entry: WorkspaceEntry) -> String {
        switch entry {
        case .thread(let thread):
            let head = "\(thread.turnCount) 轮"
            if thread.isStreaming { return head + " · 生成中…" }
            let preview = thread.preview
            return preview.isEmpty ? head : head + " · " + preview
        case .item(let item):
            return item.body.isEmpty ? statusLabel(item.status) : item.body
        }
    }

    // MARK: Detail

    @ViewBuilder
    private var detail: some View {
        if filter.isKnowledge {
            if let page = store.wikiPage {
                wikiDetail(page)
            } else {
                VStack(alignment: .leading, spacing: 6) {
                    Text("知识库")
                        .font(.system(size: 20, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("任务完成后会自动沉淀主题页、来源胶囊与日记。")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .padding(24)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        } else if let entry = filteredEntries.first(where: { $0.id == selectedID }) ?? filteredEntries.first {
            switch entry {
            case .thread(let thread):
                threadDetail(thread)
            case .item(let item):
                itemDetail(item)
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                Text("工作区")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("对话、后台任务和产物会自动出现在这里。")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            .padding(24)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }

    private func scrollThreadToBottom(_ proxy: ScrollViewProxy) {
        // LazyVStack may not have realized the last turn on first appearance.
        // Scroll a sentinel after the next layout pass instead of only to the
        // last lazy row (which can silently no-op).
        DispatchQueue.main.async {
            proxy.scrollTo("workspace-thread-bottom", anchor: .bottom)
        }
    }

    private func threadDetail(_ thread: WorkspaceThread) -> some View {
        let lastAnswer = thread.turns.last(where: { !$0.body.isEmpty })?.body ?? ""
        let isCopied = copiedThreadID == thread.id
        return VStack(spacing: 0) {
            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Image(systemName: "bubble.left.and.bubble.right")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(QMXTheme.textSecondary)
                        Text("对话 · \(dayLabel(thread.day)) · \(thread.turnCount) 轮")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    Text("\(dayLabel(thread.day))的对话")
                        .font(.system(size: 19, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                }

                Spacer(minLength: 8)

                if !lastAnswer.isEmpty {
                    Button {
                        let pb = NSPasteboard.general
                        pb.clearContents()
                        pb.setString(QMXCardMarkers.strip(lastAnswer), forType: .string)
                        copiedThreadID = thread.id
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                            if copiedThreadID == thread.id {
                                copiedThreadID = nil
                            }
                        }
                    } label: {
                        Label(isCopied ? "已复制" : "复制最近回答", systemImage: isCopied ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 11.5, weight: .medium))
                    }
                    .buttonStyle(.qmxSecondary)
                }

                Button("继续对话") {
                    NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                }
                .buttonStyle(.qmxSecondary)
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 14)

            Divider().opacity(0.45)

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 24) {
                        ForEach(thread.turns) { turn in
                            turnView(turn)
                                .id(turn.id)
                        }

                        Color.clear
                            .frame(height: 1)
                            .id("workspace-thread-bottom")
                    }
                    .padding(24)
                    .frame(maxWidth: .infinity, alignment: .leading)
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
            }
        }
    }

    private func turnView(_ turn: WorkspaceItem) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text(timeLabel(turn.createdAt))
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                if !turn.prompt.isEmpty {
                    Text(turn.prompt)
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 0)
            }

            if turn.body.isEmpty && (turn.cards?.isEmpty ?? true) {
                Text(turn.status == "waiting" ? (WorkspaceThread.isStaleWaiting(turn) ? "未完成" : "等待回复…") : statusLabel(turn.status))
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textTertiary)
            } else {
                if !turn.body.isEmpty {
                    MarkdownMessageView(
                        text: turn.body,
                        inlineMaxColumns: 4,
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
                if let sources = turn.sources, !sources.isEmpty {
                    SourceChipsView(sources: sources)
                }
                if let media = turn.media {
                    let stripMedia = qmxMediaWithoutInlineTables(
                        media, answer: turn.body, cards: turn.cards ?? []
                    )
                    if !stripMedia.isEmpty {
                        MediaStripView(media: stripMedia, mode: .expanded, contextTitle: "工作区")
                    }
                }
            }
        }
        .padding(.leading, 12)
        .overlay(alignment: .leading) {
            RoundedRectangle(cornerRadius: 1, style: .continuous)
                .fill(QMXTheme.hairline)
                .frame(width: 2)
        }
    }

    private func wikiDetail(_ page: WikiPageDetail) -> some View {
        let fileURL = URL(string: page.fileURL)
        return VStack(spacing: 0) {
            HStack(alignment: .center, spacing: 8) {
                if !store.wikiHistory.isEmpty {
                    Button {
                        Task { await store.wikiBack() }
                    } label: {
                        Image(systemName: "chevron.left")
                    }
                    .buttonStyle(.qmxSecondary)
                }
                Text(page.title)
                    .font(.system(size: 19, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer()
                if let fileURL {
                    Button("在 Finder 显示") {
                        NSWorkspace.shared.activateFileViewerSelecting([fileURL])
                    }
                    .buttonStyle(.qmxSecondary)
                    Button("外部编辑器打开") {
                        NSWorkspace.shared.open(fileURL)
                    }
                    .buttonStyle(.qmxSecondary)
                }
                Button(page.isPrivate ? "恢复召回" : "设为私密") {
                    Task { await store.setWikiPrivate(!page.isPrivate) }
                }
                .buttonStyle(.qmxSecondary)
                Button("让启明星更新这页") {
                    NotificationCenter.default.post(
                        name: .qmxOpenQuickEntry,
                        object: "请基于 Wiki 页面 \(page.path) 更新并补充最新结论。"
                    )
                }
                .buttonStyle(.qmxSecondary)
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 14)

            Divider().opacity(0.45)

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(spacing: 6) {
                        Image(systemName: "books.vertical")
                        Text(page.path)
                            .font(.system(size: 10.5, design: .monospaced))
                        Spacer()
                    }
                    .foregroundStyle(QMXTheme.textTertiary)

                    MarkdownMessageView(
                        text: page.markdown,
                        inlineMaxColumns: 4,
                        onOpenTable: { _ in }
                    )

                    if !page.topics.isEmpty || !page.sources.isEmpty || !page.pitfalls.isEmpty {
                        Divider().opacity(0.3)
                        wikiNeighborSection("关联主题", items: page.topics)
                        wikiNeighborSection("引用来源", items: page.sources)
                        wikiNeighborSection("关联避坑", items: page.pitfalls)
                    }
                }
                .padding(24)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollIndicators(.hidden)
        }
    }

    @ViewBuilder
    private func wikiNeighborSection(_ title: String, items: [WikiNeighborItem]) -> some View {
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                Text(title)
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                HStack(spacing: 6) {
                    ForEach(items.prefix(4)) { item in
                        Button(item.path) {
                            selectedID = item.path
                            Task { await store.openWikiPage(item.path) }
                        }
                        .buttonStyle(.qmxSecondary)
                    }
                }
            }
        }
    }

    private func itemDetail(_ item: WorkspaceItem) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 6) {
                    Image(systemName: item.kind.icon)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                    Text(item.kind.label)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                    Text(dateLabel(item.updatedAt))
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Spacer()
                }

                Text(item.title)
                    .font(.system(size: 22, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)

                itemBody(item)
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollIndicators(.hidden)
    }

    @ViewBuilder
    private func itemBody(_ item: WorkspaceItem) -> some View {
        switch item.kind {
        case .answer, .note:
            if !item.body.isEmpty {
                MarkdownMessageView(
                    text: item.body,
                    inlineMaxColumns: 4,
                    onOpenTable: { table in
                        store.openCardTable(
                            table,
                            media: item.media,
                            contextTitle: "工作区"
                        )
                    }
                )
            }
            if let cards = item.cards, !cards.isEmpty {
                ForEach(cards) { card in
                    QMXOutputCardView(
                        card: card,
                        onOpenTable: { table in
                            store.openCardTable(
                                table,
                                media: item.media,
                                contextTitle: "工作区"
                            )
                        },
                        onAction: { action in
                            store.sendCardAction(card, action: action, turnItemID: item.id)
                        }
                    )
                }
            }
            if let sources = item.sources, !sources.isEmpty {
                SourceChipsView(sources: sources)
            }
            if let media = item.media, !media.isEmpty {
                MediaStripView(media: media, mode: .expanded)
            }

        case .task:
            if let wikiPath = item.wikiTopicPath, !wikiPath.isEmpty {
                Button {
                    filter = .topics
                    selectedID = wikiPath
                    Task { await store.openWikiPage(wikiPath) }
                } label: {
                    Label(
                        "已沉淀至主题：\(item.wikiTopicTitle ?? wikiPath) →",
                        systemImage: "books.vertical"
                    )
                    .font(.system(size: 11.5, weight: .medium))
                }
                .buttonStyle(.qmxSecondary)
            }
            HStack(spacing: 10) {
                Text(statusLabel(item.status))
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                Text("\(item.progress)%")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(QMXTheme.surfaceMuted).frame(height: 2)
                    Capsule()
                        .fill(QMXTheme.accent)
                        .frame(width: max(2, geo.size.width * CGFloat(item.progress) / 100.0), height: 2)
                }
            }
            .frame(height: 2)

            if !item.body.isEmpty {
                Text(item.body)
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .qmxCard(fill: QMXTheme.surfaceRaised)
            }
            if let media = item.media, !media.isEmpty {
                MediaStripView(media: media, mode: .expanded, contextTitle: "任务产物")
            }
            artifactActions(item)

        case .artifact:
            Text(item.path)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(QMXTheme.textSecondary)
                .textSelection(.enabled)
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
                .qmxCard(fill: QMXTheme.surfaceRaised)
            artifactActions(item)
        }
    }

    @ViewBuilder
    private func artifactActions(_ item: WorkspaceItem) -> some View {
        let bundlePath = item.bundlePath ?? ""
        if !item.path.isEmpty || !bundlePath.isEmpty {
            HStack(spacing: 8) {
                if !bundlePath.isEmpty {
                    Button("打开产物文件夹") { _ = DesktopActions().revealPath(bundlePath) }
                        .buttonStyle(.qmxSecondary)
                }
                if !item.path.isEmpty {
                    Button("快速预览") { _ = DesktopActions().quickLook(item.path) }
                        .buttonStyle(.qmxSecondary)
                    Button("复制文件") { _ = DesktopActions().copyFile(item.path) }
                        .buttonStyle(.qmxSecondary)
                    Button("在访达中显示") { _ = DesktopActions().revealPath(item.path) }
                        .buttonStyle(.qmxSecondary)
                }
            }
        }
    }

    // MARK: Filtering

    private var allThreads: [WorkspaceThread] {
        WorkspaceThread.group(store.items.filter { $0.kind == .answer })
    }

    private var allEntries: [WorkspaceEntry] {
        let threads = allThreads.map(WorkspaceEntry.thread)
        let others = store.items
            .filter { $0.kind != .answer }
            .map(WorkspaceEntry.item)
        return (threads + others).sorted { $0.updatedAt > $1.updatedAt }
    }

    private func entries(for filter: WorkspaceFilter) -> [WorkspaceEntry] {
        switch filter {
        case .today:
            return allEntries.filter { Calendar.current.isDateInToday($0.updatedAt) }
        case .all:
            return allEntries
        case .conversations:
            return allThreads.map(WorkspaceEntry.thread)
        case .tasks:
            return store.items
                .filter { $0.kind == .task }
                .sorted { $0.updatedAt > $1.updatedAt }
                .map(WorkspaceEntry.item)
        case .artifacts:
            return store.items
                .filter { $0.kind == .artifact }
                .sorted { $0.updatedAt > $1.updatedAt }
                .map(WorkspaceEntry.item)
        case .journal, .topics, .sources:
            return []
        }
    }

    private var filteredEntries: [WorkspaceEntry] {
        let needle = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !needle.isEmpty else { return entries(for: filter) }
        return entries(for: filter).filter { entry in
            switch entry {
            case .thread(let thread):
                return thread.turns.contains { turn in
                    turn.title.lowercased().contains(needle)
                        || turn.prompt.lowercased().contains(needle)
                        || turn.body.lowercased().contains(needle)
                }
            case .item(let item):
                return item.title.lowercased().contains(needle)
                    || item.prompt.lowercased().contains(needle)
                    || item.body.lowercased().contains(needle)
                    || item.path.lowercased().contains(needle)
            }
        }
    }

    private struct TimelineDay: Identifiable {
        let day: Date
        let entries: [WorkspaceEntry]
        var id: Date { day }
    }

    private var groupedEntries: [TimelineDay] {
        let calendar = Calendar.current
        let grouped = Dictionary(grouping: filteredEntries) {
            calendar.startOfDay(for: $0.updatedAt)
        }
        return grouped.keys.sorted(by: >).map { day in
            TimelineDay(
                day: day,
                entries: grouped[day, default: []].sorted { $0.updatedAt > $1.updatedAt }
            )
        }
    }

    private func dayLabel(_ day: Date) -> String {
        let calendar = Calendar.current
        if calendar.isDateInToday(day) { return "今天" }
        if calendar.isDateInYesterday(day) { return "昨天" }
        let formatter = DateFormatter()
        formatter.dateFormat = "MM月dd日"
        return formatter.string(from: day)
    }

    private func timeLabel(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "HH:mm"
        return formatter.string(from: date)
    }

    private func dateLabel(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "MM-dd HH:mm"
        return formatter.string(from: date)
    }

    private func statusLabel(_ status: String) -> String {
        switch status {
        case "queued": return "排队中"
        case "running": return "运行中"
        case "waiting_approval": return "等待审批"
        case "completed": return "已完成"
        case "failed": return "失败"
        case "cancelled": return "已取消"
        case "interrupted": return "已中断"
        case "waiting": return "等待回复"
        case "streaming": return "生成中"
        case "ready": return "已就绪"
        default: return status
        }
    }
}
