import AppKit
import Combine
import EventKit
import SwiftUI
import UniformTypeIdentifiers

// MARK: - View

enum WorkspaceFilter: String, CaseIterable, Identifiable {
    // 用户工作区
    case docs = "文档"
    case sheets = "表格"
    case artifacts = "产物"
    // AI 沉淀
    case today = "今天"
    case conversations = "对话"
    case tasks = "任务"
    case journal = "日记"
    case topics = "主题库"
    case sources = "来源库"

    var id: Self { self }

    var isKnowledge: Bool {
        self == .journal || self == .topics || self == .sources
    }

    var isDocumentBacked: Bool {
        self == .docs || isKnowledge
    }

    var isPlaceholder: Bool {
        self == .sheets
    }

    var wikiKind: String {
        switch self {
        case .docs: return "doc"
        case .journal: return "journal"
        case .sources: return "source"
        default: return "topic"
        }
    }

    static let userWorkspaceFilters: [WorkspaceFilter] = [
        .docs, .sheets, .artifacts
    ]
    static let aiActivityFilters: [WorkspaceFilter] = [
        .today, .conversations, .tasks
    ]
    static let knowledgeFilters: [WorkspaceFilter] = [
        .journal, .topics, .sources
    ]

    var icon: String {
        switch self {
        case .docs: return "doc.text"
        case .sheets: return "tablecells"
        case .artifacts: return "doc.richtext"
        case .today: return "sun.max"
        case .conversations: return "bubble.left.and.bubble.right"
        case .tasks: return "clock"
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
    @State private var pendingSelectionID: String? = nil
    @State private var copiedThreadID: String?
    @State private var selectedWikiTag = ""
    @State private var selectedOriginFilter = ""
    @State private var expandedNeighborSections: Set<String> = []
    @State private var pitfallItem: WikiNeighborItem?
    @State private var wikiSourceMode = false
    @State private var isSidebarCollapsed = false
    @State private var isListCollapsed = false
    @State private var showNeighborsDrawer = false
    @State private var expandedTurnIDs: Set<String> = []
    @State private var expandedTurnSourcesIDs: Set<String> = []
    @State private var showEarlierIndexThreadID: String? = nil
    @State private var showAllEarlierTurnsThreadID: String? = nil
    @State private var threadFollowUpText = ""
    @State private var threadAttachments: [StagedAttachment] = []
    @State private var showThreadRefPopover = false
    @State private var threadRefCandidates: [WikiPageSummary] = []
    @State private var copiedTurnID: String? = nil
    @State private var promotingTurnID: String? = nil
    @State private var hoveredWikiPath: String? = nil
    @State private var pendingDeleteDoc: PendingDeleteDoc? = nil
    @State private var showUserWorkspaceGroup = true
    @State private var showAISedimentGroup = true
    private static let todayHubID = "__today_hub__"

    @State private var showQuickJump = false
    @State private var quickJumpQuery = ""
    @State private var quickJumpWikiPages: [WikiPageSummary] = []
    @State private var todayEvents: [TodayCalendarEvent] = []
    @State private var calendarAuthorized = false
    @State private var recentDocs: [WikiPageSummary] = []
    @FocusState private var isSearchFocused: Bool
    @FocusState private var isQuickJumpFocused: Bool

    private struct TodayCalendarEvent: Identifiable {
        let id: String
        let title: String
        let startDate: Date
        let endDate: Date
        let isAllDay: Bool
    }

    private struct PendingDeleteDoc: Identifiable, Equatable {
        let path: String
        let title: String
        var id: String { path }
    }

    init(
        store: WorkspaceStore,
        brainClient: BrainClient,
        initialFilter: WorkspaceFilter = .today
    ) {
        self.store = store
        self.brainClient = brainClient
        _filter = State(initialValue: initialFilter)
    }

    var body: some View {
        HStack(spacing: 0) {
            if !isSidebarCollapsed {
                filterSidebar
                    .transition(.move(edge: .leading).combined(with: .opacity))
                Divider().opacity(0.6)
            }
            if !isListCollapsed && !filter.isPlaceholder {
                timelineColumn
                    .transition(.move(edge: .leading).combined(with: .opacity))
                Divider().opacity(0.6)
            }
            detail
                .background(QMXTheme.surface)
        }
        .animation(.spring(response: 0.24, dampingFraction: 0.86), value: isSidebarCollapsed)
        .animation(.spring(response: 0.24, dampingFraction: 0.86), value: isListCollapsed)
        .frame(minWidth: 820, minHeight: 540)
        .background(QMXTheme.window)
        .overlay {
            if showQuickJump {
                quickJumpOverlay
                    .transition(.opacity)
            }
        }
        .onAppear {
            Task {
                await store.loadWikiCounts()
                if filter.isDocumentBacked {
                    await store.loadWiki(kind: filter.wikiKind)
                } else if filter == .today {
                    await loadTodayHubData()
                }
            }
            if selectedID == nil && !filter.isDocumentBacked && !filter.isPlaceholder {
                selectedID = filter == .today ? Self.todayHubID : filteredEntries.first?.id
            }
        }
        .onChange(of: filter) { _ in
            selectedOriginFilter = ""
            let preservedID = pendingSelectionID
            pendingSelectionID = nil
            if filter.isDocumentBacked {
                selectedID = preservedID
                selectedWikiTag = ""
                expandedNeighborSections.removeAll()
                pitfallItem = nil
                wikiSourceMode = false
                Task { await store.loadWiki(kind: filter.wikiKind) }
            } else {
                brainClient.liveDocBridge.sendClearContext()
                if let preservedID {
                    selectedID = preservedID
                    if filter == .today {
                        Task { await loadTodayHubData() }
                    }
                } else if filter == .today {
                    selectedID = Self.todayHubID
                    Task { await loadTodayHubData() }
                } else {
                    selectedID = filter.isPlaceholder ? nil : filteredEntries.first?.id
                }
            }
        }
        .onChange(of: search) { _ in
            if filter.isDocumentBacked {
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
        .onChange(of: store.wikiPages) { pages in
            let reconciled = reconciledWikiTag(selectedWikiTag, pages: pages)
            if reconciled != selectedWikiTag {
                selectedWikiTag = reconciled
            }
        }
        .onReceive(brainClient.liveDocBridge.$pendingOpenRequest.compactMap { $0 }) { req in
            handleLiveDocOpenRequest(req)
        }
        .onDisappear {
            brainClient.liveDocBridge.sendClearContext()
        }
        .alert(
            "删除文档？",
            isPresented: Binding(
                get: { pendingDeleteDoc != nil },
                set: { if !$0 { pendingDeleteDoc = nil } }
            ),
            presenting: pendingDeleteDoc
        ) { target in
            Button("取消", role: .cancel) {
                pendingDeleteDoc = nil
            }
            Button("删除", role: .destructive) {
                let path = target.path
                let kind = filter.isDocumentBacked ? filter.wikiKind : "doc"
                pendingDeleteDoc = nil
                Task {
                    let deleted = await store.deleteWikiPage(path: path, kind: kind)
                    if deleted {
                        if let nextPath = store.wikiPage?.path {
                            selectedID = nextPath
                        } else {
                            selectedID = nil
                            brainClient.liveDocBridge.sendClearContext()
                        }
                    }
                }
            }
        } message: { target in
            Text("将永久删除本地文件「\(target.title)」(\(target.path))，此操作不可撤销。")
        }
    }

    private func navigate(to targetFilter: WorkspaceFilter, selecting id: String) {
        if filter != targetFilter {
            pendingSelectionID = id
            filter = targetFilter
        }
        selectedID = id
    }

    private func handleLiveDocOpenRequest(_ req: LiveDocOpenRequest) {
        brainClient.liveDocBridge.pendingOpenRequest = nil
        let targetFilter: WorkspaceFilter
        if req.docPath.hasPrefix("docs/") {
            targetFilter = .docs
        } else if req.docPath.hasPrefix("Journal/") {
            targetFilter = .journal
        } else if req.docPath.hasPrefix("sources/") {
            targetFilter = .sources
        } else {
            targetFilter = .topics
        }
        navigate(to: targetFilter, selecting: req.docPath)
        Task {
            await store.openWikiPage(req.docPath)
            if !req.focusHeading.isEmpty {
                try? await Task.sleep(nanoseconds: 200_000_000)
                brainClient.liveDocBridge.focusHeading(req.focusHeading)
            }
        }
    }

    // MARK: Sidebar (Stitch Option B · 204pt Warm Morning Paper / Charcoal)

    private var filterSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Top Brand Header (aligned with 44pt toolbar height + traffic light clearance)
            HStack(spacing: 8) {
                MorningStarMark(size: 14, color: QMXTheme.textPrimary)
                Text("工作区")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button {
                    isSidebarCollapsed.toggle()
                } label: {
                    Image(systemName: "sidebar.leading")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 24, height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut("s", modifiers: [.command, .option])
                .help("收起左侧导航栏 (⌘⌥S)")
            }
            .padding(.horizontal, 14)
            .padding(.top, 34)
            .padding(.bottom, 10)

            // Quick Jump / Search Trigger (Stitch Option B · Cross-Category ⌘K Modal)
            Button {
                Task { await openQuickJump() }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 11.5, weight: .regular))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text("跳转或搜索…")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Spacer()
                    Text("⌘K")
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.horizontal, 9)
                .frame(height: 28)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(QMXTheme.surface.opacity(0.82))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
            }
            .buttonStyle(.plain)
            .keyboardShortcut("k", modifiers: .command)
            .padding(.horizontal, 10)
            .padding(.bottom, 14)

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    sidebarGroupHeader(
                        title: "用户工作区",
                        isExpanded: showUserWorkspaceGroup
                    ) {
                        withAnimation(.easeOut(duration: 0.16)) {
                            showUserWorkspaceGroup.toggle()
                        }
                    }

                    if showUserWorkspaceGroup {
                        VStack(spacing: 2) {
                            ForEach(WorkspaceFilter.userWorkspaceFilters) { item in
                                filterRow(item)
                            }
                        }
                    }

                    sidebarGroupHeader(
                        title: "AI 沉淀",
                        isExpanded: showAISedimentGroup
                    ) {
                        withAnimation(.easeOut(duration: 0.16)) {
                            showAISedimentGroup.toggle()
                        }
                    }
                    .padding(.top, 14)

                    if showAISedimentGroup {
                        VStack(spacing: 2) {
                            ForEach(WorkspaceFilter.aiActivityFilters) { item in
                                filterRow(item)
                            }

                            Divider()
                                .opacity(0.55)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 6)

                            ForEach(WorkspaceFilter.knowledgeFilters) { item in
                                filterRow(item)
                            }
                        }
                    }
                }
                .padding(.bottom, 16)
            }
            .scrollIndicators(.hidden)
        }
        .frame(width: QMXTheme.sidebarWidth)
        .background(QMXTheme.window)
    }

    // MARK: Global Cross-Category Quick Jump (⌘K)

    private struct QuickJumpTarget: Identifiable {
        let id: String
        let icon: String
        let category: String
        let title: String
        let subtitle: String
        let targetFilter: WorkspaceFilter
        let wikiPath: String?
        let entryID: String?
    }

    private var quickJumpTargets: [QuickJumpTarget] {
        let needle = quickJumpQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        var results: [QuickJumpTarget] = []

        for page in quickJumpWikiPages {
            let targetFilter: WorkspaceFilter = {
                switch page.kind {
                case "doc": return .docs
                case "journal": return .journal
                case "source": return .sources
                default: return .topics
                }
            }()
            if needle.isEmpty
                || page.title.lowercased().contains(needle)
                || page.path.lowercased().contains(needle)
                || page.summary.lowercased().contains(needle) {
                results.append(QuickJumpTarget(
                    id: "wiki:\(page.path)",
                    icon: targetFilter.icon,
                    category: targetFilter.rawValue,
                    title: page.title,
                    subtitle: page.summary.isEmpty ? page.path : page.summary,
                    targetFilter: targetFilter,
                    wikiPath: page.path,
                    entryID: nil
                ))
            }
        }

        for entry in allEntries {
            let title = entryTitle(entry)
            let subtitle = entrySubtitle(entry)
            let targetFilter: WorkspaceFilter = {
                switch entry {
                case .thread: return .conversations
                case .item(let item):
                    switch item.kind {
                    case .task: return .tasks
                    case .artifact: return .artifacts
                    default: return .today
                    }
                }
            }()
            if needle.isEmpty
                || title.lowercased().contains(needle)
                || subtitle.lowercased().contains(needle) {
                results.append(QuickJumpTarget(
                    id: "entry:\(entry.id)",
                    icon: entryIcon(entry),
                    category: targetFilter.rawValue,
                    title: title,
                    subtitle: subtitle,
                    targetFilter: targetFilter,
                    wikiPath: nil,
                    entryID: entry.id
                ))
            }
        }
        return Array(results.prefix(16))
    }

    private func openQuickJump() async {
        quickJumpQuery = ""
        showQuickJump = true
        isQuickJumpFocused = true
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        async let journal = brainClient.fetchWikiIndex(kind: "journal")
        async let sources = brainClient.fetchWikiIndex(kind: "source")
        quickJumpWikiPages = await docs + topics + journal + sources
    }

    private func jumpTo(_ target: QuickJumpTarget) {
        showQuickJump = false
        quickJumpQuery = ""
        if let wikiPath = target.wikiPath {
            navigate(to: target.targetFilter, selecting: wikiPath)
            Task { await store.openWikiPage(wikiPath) }
        } else if let entryID = target.entryID {
            navigate(to: target.targetFilter, selecting: entryID)
        } else {
            filter = target.targetFilter
        }
    }

    private var quickJumpOverlay: some View {
        let items = quickJumpTargets
        return ZStack(alignment: .top) {
            Color.black.opacity(0.24)
                .ignoresSafeArea()
                .onTapGesture {
                    showQuickJump = false
                }

            VStack(spacing: 0) {
                HStack(spacing: 10) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 14, weight: .regular))
                        .foregroundStyle(QMXTheme.accent)
                    TextField("搜索全部文档、主题、日记、对话、任务与产物…", text: $quickJumpQuery)
                        .textFieldStyle(.plain)
                        .font(.system(size: 15))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .focused($isQuickJumpFocused)
                        .onSubmit {
                            if let first = items.first {
                                jumpTo(first)
                            }
                        }
                    Button {
                        showQuickJump = false
                    } label: {
                        Text("esc")
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .padding(.horizontal, 6)
                            .frame(height: 22)
                            .background(
                                RoundedRectangle(cornerRadius: 4, style: .continuous)
                                    .fill(QMXTheme.surfaceRaised)
                            )
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.escape, modifiers: [])
                }
                .padding(.horizontal, 16)
                .frame(height: 48)

                Divider().opacity(0.6)

                if items.isEmpty {
                    VStack(spacing: 6) {
                        Text("没有匹配的内容")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text("试试换一个关键词，或按 Esc 关闭")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 28)
                } else {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 2) {
                            ForEach(items) { item in
                                Button {
                                    jumpTo(item)
                                } label: {
                                    HStack(spacing: 10) {
                                        Image(systemName: item.icon)
                                            .font(.system(size: 12.5))
                                            .foregroundStyle(QMXTheme.accent)
                                            .frame(width: 18)
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(item.title)
                                                .font(.system(size: 13.5, weight: .medium))
                                                .foregroundStyle(QMXTheme.textPrimary)
                                                .lineLimit(1)
                                            if !item.subtitle.isEmpty {
                                                Text(item.subtitle)
                                                    .font(.system(size: 12))
                                                    .foregroundStyle(QMXTheme.textTertiary)
                                                    .lineLimit(1)
                                            }
                                        }
                                        Spacer(minLength: 8)
                                        Text(item.category)
                                            .font(.system(size: 12))
                                            .foregroundStyle(QMXTheme.textSecondary)
                                            .padding(.horizontal, 7)
                                            .frame(height: 20)
                                            .background(
                                                RoundedRectangle(cornerRadius: 4, style: .continuous)
                                                    .fill(QMXTheme.listSurface)
                                            )
                                    }
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(6)
                    }
                    .frame(maxHeight: 340)
                }

                Divider().opacity(0.6)

                HStack {
                    Button {
                        showQuickJump = false
                        filter = .docs
                        Task { await createNewWikiDocument() }
                    } label: {
                        Label("新建文档", systemImage: "square.and.pencil")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.accent)
                    }
                    .buttonStyle(.plain)
                    Spacer()
                    Text("↵ 跳转  ·  Esc 关闭")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.horizontal, 14)
                .frame(height: 36)
                .background(QMXTheme.listSurface)
            }
            .frame(width: 540)
            .background(QMXTheme.surface)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
            )
            .shadow(color: Color.black.opacity(0.18), radius: 28, y: 12)
            .padding(.top, 64)
        }
    }

    private func sidebarGroupHeader(
        title: String,
        isExpanded: Bool,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack {
                Text(title)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Text(isExpanded ? "▾" : "▸")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 5)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func countFor(_ item: WorkspaceFilter) -> Int {
        if item.isDocumentBacked {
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
            HStack(spacing: 8) {
                Image(systemName: item.icon)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(
                        selected
                            ? QMXTheme.accent
                            : (item.isPlaceholder ? QMXTheme.textTertiary : QMXTheme.textSecondary)
                    )
                    .frame(width: 17)
                Text(item.rawValue)
                    .font(.system(size: 13, weight: selected ? .medium : .regular))
                    .foregroundStyle(
                        selected
                            ? QMXTheme.textPrimary
                            : (item.isPlaceholder ? QMXTheme.textTertiary : QMXTheme.textSecondary)
                    )
                Spacer()
                if item.isPlaceholder {
                    Text("待开发")
                        .font(.system(size: 11.5, weight: .regular))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.horizontal, 6)
                        .frame(height: 19)
                        .background(
                            RoundedRectangle(cornerRadius: 4, style: .continuous)
                                .fill(QMXTheme.surfaceRaised)
                        )
                } else {
                    Text("\(count)")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textTertiary)
                        .monospacedDigit()
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surface : .clear)
                    .shadow(color: selected ? Color.black.opacity(0.05) : .clear, radius: 2, y: 1)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.75)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 10)
    }

    private func originBadge(_ label: String, isAI: Bool) -> some View {
        Text(label)
            .font(.system(size: 12, weight: .regular))
            .foregroundStyle(isAI ? QMXTheme.accent : QMXTheme.textSecondary)
            .padding(.horizontal, 6)
            .frame(height: 20)
            .background(
                RoundedRectangle(cornerRadius: 4, style: .continuous)
                    .fill(isAI ? QMXTheme.accentSoft : QMXTheme.surfaceRaised)
            )
    }

    // MARK: Timeline

    @ViewBuilder
    private var timelineColumn: some View {
        if filter.isDocumentBacked {
            wikiTimeline
        } else {
            timeline
        }
    }

    private var availableWikiTags: [String] {
        Array(Set(store.wikiPages.flatMap(\.tags))).sorted()
    }

    private var visibleWikiPages: [WikiPageSummary] {
        store.wikiPages.filter { page in
            let tagMatch = selectedWikiTag.isEmpty || page.tags.contains(selectedWikiTag)
            let originMatch = selectedOriginFilter.isEmpty || page.origin == selectedOriginFilter
            return tagMatch && originMatch
        }
    }

    private func quietSearchField(_ placeholder: String) -> some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 11.5, weight: .regular))
                .foregroundStyle(QMXTheme.textTertiary)
            TextField(placeholder, text: $search)
                .textFieldStyle(.plain)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textPrimary)
                .focused($isSearchFocused)
            if !search.isEmpty {
                Button {
                    search = ""
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 8)
        .frame(height: 28)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(isSearchFocused ? QMXTheme.surface : QMXTheme.surfaceRaised.opacity(0.75))
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(isSearchFocused ? QMXTheme.accent.opacity(0.45) : .clear, lineWidth: 0.75)
        )
    }

    private var wikiSearchPlaceholder: String {
        switch filter {
        case .docs: return "搜索文档"
        case .journal: return "搜索日记与每日手记"
        case .topics: return "搜索主题与双链节点"
        case .sources: return "搜索来源与本地文件"
        default: return "搜索知识库"
        }
    }

    private var wikiTimeline: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                if isSidebarCollapsed {
                    sidebarRestoreButton
                }
                quietSearchField(wikiSearchPlaceholder)
                Button {
                    Task {
                        if filter == .journal {
                            await createOrOpenTodayJournal()
                        } else {
                            await createNewWikiDocument()
                        }
                    }
                } label: {
                    Image(systemName: "square.and.pencil")
                        .font(.system(size: 12, weight: .regular))
                }
                .buttonStyle(.qmxIcon)
                .help(filter == .journal ? "写今日日记" : "新建文档")
                .accessibilityLabel(filter == .journal ? "写今日日记" : "新建文档")

                Button {
                    Task {
                        await store.refreshWiki(kind: filter.wikiKind, query: search)
                    }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11.5, weight: .regular))
                }
                .buttonStyle(.qmxIcon)
                .help("刷新列表与计数（外部编辑 .md 后使用）")
            }
            .padding(.leading, isSidebarCollapsed ? 76 : 10)
            .padding(.trailing, 10)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            if filter == .docs {
                VStack(spacing: 0) {
                    HStack(spacing: 16) {
                        originFilterTab("全部", value: "")
                        originFilterTab("人工创建", value: "user")
                        originFilterTab("AI 产出", value: "ai")
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 14)
                    .padding(.top, 8)
                    Divider().opacity(0.6)
                }
            } else if filter == .sources {
                librarySwitchTabs
            }

            if !availableWikiTags.isEmpty {
                ScrollView(.horizontal) {
                    HStack(spacing: 12) {
                        wikiTagTab("全部", tag: "")
                        ForEach(availableWikiTags, id: \.self) { tag in
                            wikiTagTab(tag, tag: tag)
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.top, 8)
                }
                .scrollIndicators(.hidden)
                Divider().opacity(0.55)
            }

            if store.wikiLoading {
                ProgressView()
                    .controlSize(.small)
                    .padding(.top, 18)
                Spacer(minLength: 0)
            } else if visibleWikiPages.isEmpty {
                Text(
                    store.wikiPages.isEmpty
                        ? (filter == .docs
                            ? "还没有文档，点右上角新建一篇，或从对话中沉淀。"
                            : (store.wikiError.isEmpty ? "暂无知识页" : store.wikiError))
                        : "当前筛选下暂无文档"
                )
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .multilineTextAlignment(.center)
                    .padding(24)
                Spacer(minLength: 0)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        ForEach(visibleWikiPages) { page in
                            wikiRow(page)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 8)
                }
                .scrollIndicators(.hidden)
            }
        }
        .frame(width: QMXTheme.listColumnWidth)
        .background(QMXTheme.listSurface)
    }

    private func originFilterTab(_ label: String, value: String) -> some View {
        let selected = selectedOriginFilter == value
        return Button {
            selectedOriginFilter = value
        } label: {
            VStack(spacing: 6) {
                Text(label)
                    .font(.system(size: 12, weight: selected ? .medium : .regular))
                    .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                Rectangle()
                    .fill(selected ? QMXTheme.textPrimary : .clear)
                    .frame(height: 1.5)
            }
            .fixedSize()
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func wikiTagTab(_ label: String, tag: String) -> some View {
        let selected = selectedWikiTag == tag
        return Button {
            selectedWikiTag = tag
        } label: {
            VStack(spacing: 5) {
                Text(label)
                    .font(.system(size: 12, weight: selected ? .medium : .regular))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                Rectangle()
                    .fill(selected ? QMXTheme.accent : .clear)
                    .frame(height: 1.5)
            }
            .fixedSize()
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func wikiRow(_ page: WikiPageSummary) -> some View {
        let selected = selectedID == page.path
        let hovered = hoveredWikiPath == page.path
        return HStack(alignment: .top, spacing: 6) {
            Button {
                selectedID = page.path
                Task { await store.openWikiPage(page.path) }
            } label: {
                HStack(alignment: .top, spacing: 9) {
                    Image(systemName: filter.icon)
                        .font(.system(size: 13, weight: .regular))
                        .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                        .frame(width: 18)
                        .padding(.top, 1)
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Text(page.title)
                                .font(.system(size: 13.5, weight: .medium))
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(1)
                            Spacer(minLength: 4)
                            if page.isPrivate {
                                Image(systemName: "lock.fill")
                                    .font(.system(size: 10))
                                    .foregroundStyle(QMXTheme.textTertiary)
                            }
                        }
                        Text(page.summary.isEmpty ? page.path : page.summary)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(2)
                        HStack(spacing: 6) {
                            originBadge(page.originLabel, isAI: page.isAIOrigin)
                            if !page.tags.isEmpty {
                                Text(page.tags.prefix(2).joined(separator: " · "))
                                    .font(.system(size: 12))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .lineLimit(1)
                            }
                        }
                    }
                    Spacer(minLength: 0)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if hovered || selected {
                Button {
                    pendingDeleteDoc = PendingDeleteDoc(path: page.path, title: page.title)
                } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 11.5, weight: .regular))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 24, height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("删除文档")
                .accessibilityLabel("删除文档")
                .padding(.top, 1)
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 7)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(selected ? QMXTheme.surfaceRaised : (hovered ? QMXTheme.surfaceRaised.opacity(0.45) : .clear))
        )
        .onHover { inside in
            if inside {
                hoveredWikiPath = page.path
            } else if hoveredWikiPath == page.path {
                hoveredWikiPath = nil
            }
        }
        .contextMenu {
            Button(role: .destructive) {
                pendingDeleteDoc = PendingDeleteDoc(path: page.path, title: page.title)
            } label: {
                Label("删除文档…", systemImage: "trash")
            }
        }
    }

    private var librarySwitchTabs: some View {
        VStack(spacing: 0) {
            HStack(spacing: 18) {
                libraryTabButton("产物库", count: countFor(.artifacts), target: .artifacts)
                libraryTabButton("来源库", count: countFor(.sources), target: .sources)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14)
            .padding(.top, 8)
            Divider().opacity(0.6)
        }
    }

    private func libraryTabButton(_ label: String, count: Int, target: WorkspaceFilter) -> some View {
        let selected = filter == target
        return Button {
            filter = target
        } label: {
            VStack(spacing: 6) {
                HStack(spacing: 4) {
                    Text(label)
                        .font(.system(size: 12, weight: selected ? .medium : .regular))
                        .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                    if count > 0 {
                        Text("\(count)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .monospacedDigit()
                    }
                }
                Rectangle()
                    .fill(selected ? QMXTheme.accent : .clear)
                    .frame(height: 1.5)
            }
            .fixedSize()
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var timeline: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                if isSidebarCollapsed {
                    sidebarRestoreButton
                }
                quietSearchField(
                    filter == .today
                        ? "搜索今日事项"
                        : (filter == .artifacts ? "搜索产物或本地文件" : "搜索工作区")
                )
            }
            .padding(.leading, isSidebarCollapsed ? 76 : 10)
            .padding(.trailing, 10)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            if filter == .artifacts {
                librarySwitchTabs
            }

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 2) {
                    if filter == .today && search.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        todayHubRow
                            .padding(.top, 6)
                            .padding(.bottom, 4)
                    }

                    ForEach(groupedEntries, id: \.day) { group in
                        Text(dayLabel(group.day))
                            .font(.system(size: 12, weight: .medium))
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
        .frame(width: QMXTheme.listColumnWidth)
        .background(QMXTheme.listSurface)
    }

    private var todayHubRow: some View {
        let selected = selectedID == nil || selectedID == Self.todayHubID
        let todayEntries = entries(for: .today)
        let taskCount = todayEntries.filter {
            if case .item(let item) = $0 { return item.kind == .task }
            return false
        }.count
        let threadCount = todayEntries.filter {
            if case .thread = $0 { return true }
            return false
        }.count
        let subtitle: String = {
            if taskCount > 0 || threadCount > 0 {
                return "\(taskCount) 项任务 · \(threadCount) 场对话"
            }
            if !todayEvents.isEmpty {
                return "今日 \(todayEvents.count) 项日程 · 工作台概览"
            }
            return "今日日程、任务与最近文档"
        }()

        return Button {
            selectedID = Self.todayHubID
        } label: {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text("今日简报")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textTertiary)
                    Spacer(minLength: 4)
                    Text(shortTodayMonthDay)
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                }
                Text(subtitle)
                    .font(.system(size: 13.5, weight: selected ? .medium : .regular))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 9)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func timelineRow(_ entry: WorkspaceEntry) -> some View {
        let selected = selectedID == entry.id
        return Button {
            selectedID = entry.id
        } label: {
            Group {
                if case .item(let item) = entry, item.kind == .task {
                    // Stitch Screen 04: 6px status dot + full-width title + mono status/time
                    HStack(alignment: .top, spacing: 9) {
                        Circle()
                            .fill(taskStatusColor(item.status))
                            .frame(width: 6, height: 6)
                            .padding(.top, 6)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.title)
                                .font(.system(size: 13.5, weight: selected ? .medium : .regular))
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(
                                item.status == "completed"
                                    ? "已完成 · \(timeLabel(item.updatedAt))"
                                    : "\(statusLabel(item.status)) · \(item.progress)%"
                            )
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .monospacedDigit()
                            .lineLimit(1)
                        }
                        Spacer(minLength: 0)
                    }
                } else {
                    // Stitch Screen 02 & 05: top kind/time meta + full-width title + quiet preview
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            if case .item(let item) = entry, item.kind == .artifact {
                                originBadge(item.originLabel, isAI: item.isAIOrigin)
                            } else {
                                Text(entryKindLabel(entry))
                                    .font(.system(size: 12, weight: selected ? .medium : .regular))
                                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textTertiary)
                            }
                            Spacer(minLength: 4)
                            Text(timeLabel(entry.updatedAt))
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .monospacedDigit()
                        }
                        Text(entryTitle(entry))
                            .font(.system(size: 13.5, weight: selected ? .medium : .regular))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                        Text(entrySubtitle(entry))
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 9)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func entryKindLabel(_ entry: WorkspaceEntry) -> String {
        switch entry {
        case .thread(let thread):
            return "长对话 · \(thread.turnCount) 轮"
        case .item(let item):
            return item.kind.label
        }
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
        if filter == .sheets {
            sheetsPlaceholderView
        } else if filter.isDocumentBacked {
            if let page = store.wikiPage {
                wikiDetail(page)
            } else {
                wikiEmptyView
            }
        } else if filter == .today && (selectedID == nil || selectedID == Self.todayHubID) {
            todayHubView
        } else if let entry = filteredEntries.first(where: { $0.id == selectedID }) ?? filteredEntries.first {
            switch entry {
            case .thread(let thread):
                threadDetail(thread)
            case .item(let item):
                itemDetail(item)
            }
        } else if filter == .artifacts {
            artifactsEmptyView
        } else {
            VStack(alignment: .leading, spacing: 6) {
                Text("工作区")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("对话、后台任务与产物会自动出现在这里。")
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            .padding(32)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }

    // MARK: Stitch Screen 05 · Today Hub

    private var todayHubView: some View {
        let allTasks = store.items
            .filter { $0.kind == .task }
            .sorted { $0.updatedAt > $1.updatedAt }
        let allThreadsToday = allThreads.filter { Calendar.current.isDateInToday($0.updatedAt) }
        let latestDoc = recentDocs.first

        return VStack(spacing: 0) {
            // Quiet 44pt Single Top Toolbar
            HStack(spacing: 10) {
                focusModeToggleButton
                Text("今天 · \(todayFullDateLabel)")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                Spacer()
                Button {
                    filter = .docs
                    Task { await createNewWikiDocument() }
                } label: {
                    Text("新建文档")
                        .font(.system(size: 12.5, weight: .medium))
                }
                .buttonStyle(.qmxSecondary)

                Button {
                    NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                } label: {
                    HStack(spacing: 6) {
                        Text("快速提问")
                            .font(.system(size: 12.5, weight: .medium))
                        Text("⌥Space")
                            .font(.system(size: 11, design: .monospaced))
                            .opacity(0.72)
                    }
                }
                .buttonStyle(.qmxProminent)
            }
            .padding(.horizontal, 20)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    // Header & Editorial Daily Callout
                    VStack(alignment: .leading, spacing: 10) {
                        Text("今日工作台概览")
                            .font(.system(size: 24, weight: .bold))
                            .foregroundStyle(QMXTheme.textPrimary)

                        HStack(alignment: .center, spacing: 12) {
                            if let doc = latestDoc {
                                Text("最近编辑的活文档：「\(doc.title)」")
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                Spacer(minLength: 8)
                                Button("继续编辑 →") {
                                    navigate(to: .docs, selecting: doc.path)
                                    Task { await store.openWikiPage(doc.path) }
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            } else if let latestThread = allThreadsToday.first {
                                Text("今天已进行 \(latestThread.turnCount) 轮对话，随时可将结论沉淀为活文档。")
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                Spacer(minLength: 8)
                                Button("查看对话 →") {
                                    selectedID = WorkspaceEntry.thread(latestThread).id
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            } else {
                                Text("记录今天的工作脉络与手记，随时键入 /ai 协同整理。")
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                Spacer(minLength: 8)
                                Button("写今日日记 →") {
                                    Task { await createOrOpenTodayJournal() }
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            }
                        }
                        .padding(.leading, 14)
                        .padding(.vertical, 3)
                        .overlay(alignment: .leading) {
                            Rectangle()
                                .fill(QMXTheme.accent.opacity(0.55))
                                .frame(width: 2)
                        }
                    }

                    // Section 1: EventKit Schedule
                    VStack(alignment: .leading, spacing: 0) {
                        HStack(alignment: .firstTextBaseline) {
                            Text("今日日程")
                                .font(.system(size: 18.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textPrimary)
                            Spacer()
                            Text(calendarAuthorized ? "EventKit 已同步" : "未授权日历")
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .padding(.bottom, 8)
                        Divider().opacity(0.7)

                        if !calendarAuthorized {
                            HStack(spacing: 12) {
                                Text("开启系统日历权限后，可在此自动同步今日会议与会前简报入口。")
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(QMXTheme.textSecondary)
                                Spacer(minLength: 8)
                                Button("前往设置授权 →") {
                                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "general")
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            }
                            .padding(.vertical, 12)
                            Divider().opacity(0.55)
                        } else if todayEvents.isEmpty {
                            Text("今天暂无日程安排")
                                .font(.system(size: 13.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .padding(.vertical, 12)
                            Divider().opacity(0.55)
                        } else {
                            ForEach(todayEvents) { event in
                                let ended = !event.isAllDay && event.endDate < Date()
                                HStack(alignment: .firstTextBaseline, spacing: 14) {
                                    Text(eventTimeRange(event))
                                        .font(.system(size: 12, design: .monospaced))
                                        .fontWeight(ended ? .regular : .medium)
                                        .foregroundStyle(ended ? QMXTheme.textTertiary : QMXTheme.accent)
                                        .monospacedDigit()
                                        .frame(width: 96, alignment: .leading)
                                    Text(event.title)
                                        .font(.system(size: 14.5, weight: ended ? .regular : .medium))
                                        .foregroundStyle(ended ? QMXTheme.textSecondary : QMXTheme.textPrimary)
                                        .strikethrough(ended, color: QMXTheme.textTertiary)
                                        .lineLimit(1)
                                    Spacer(minLength: 8)
                                    if ended {
                                        Text("已结束")
                                            .font(.system(size: 12))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                    } else {
                                        Button("准备简报 →") {
                                            Task {
                                                if let created = await store.createWikiPage(
                                                    title: "\(event.title) · 会前简报",
                                                    kind: "doc",
                                                    markdown: "# \(event.title) · 会前简报\n\n- 时间：\(eventTimeRange(event))\n\n## 议程与背景\n\n## 待确认事项\n\n",
                                                    origin: "user"
                                                ) {
                                                    navigate(to: .docs, selecting: created.path)
                                                }
                                            }
                                        }
                                        .buttonStyle(.plain)
                                        .font(.system(size: 12, weight: .medium))
                                        .foregroundStyle(QMXTheme.accent)
                                    }
                                }
                                .padding(.vertical, 11)
                                Divider().opacity(0.55)
                            }
                        }
                    }

                    // Section 2: Active & Completed Tasks
                    VStack(alignment: .leading, spacing: 0) {
                        HStack(alignment: .firstTextBaseline) {
                            Text("后台任务与产物")
                                .font(.system(size: 18.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textPrimary)
                            Spacer()
                            if !allTasks.isEmpty {
                                Button("全部 \(allTasks.count) 项 →") {
                                    filter = .tasks
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            }
                        }
                        .padding(.bottom, 8)
                        Divider().opacity(0.7)

                        if allTasks.isEmpty {
                            Text("暂无后台任务 · 可在快速入口发起长任务研究或整理")
                                .font(.system(size: 13.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .padding(.vertical, 12)
                            Divider().opacity(0.55)
                        } else {
                            ForEach(Array(allTasks.prefix(4))) { task in
                                let isRunning = task.status != "completed" && task.status != "failed" && task.status != "cancelled"
                                VStack(alignment: .leading, spacing: 8) {
                                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                                        Text(task.title)
                                            .font(.system(size: 14.5, weight: isRunning ? .medium : .regular))
                                            .foregroundStyle(QMXTheme.textPrimary)
                                            .lineLimit(1)
                                        Spacer(minLength: 8)
                                        if isRunning {
                                            Text("\(statusLabel(task.status)) · \(task.progress)%")
                                                .font(.system(size: 12, design: .monospaced))
                                                .foregroundStyle(QMXTheme.accent)
                                                .monospacedDigit()
                                        } else {
                                            Text(dateLabel(task.updatedAt))
                                                .font(.system(size: 12, design: .monospaced))
                                                .foregroundStyle(QMXTheme.textTertiary)
                                                .monospacedDigit()
                                            Button("查看详情 →") {
                                                navigate(to: .tasks, selecting: WorkspaceEntry.item(task).id)
                                            }
                                            .buttonStyle(.plain)
                                            .font(.system(size: 12, weight: .medium))
                                            .foregroundStyle(QMXTheme.accent)
                                        }
                                    }
                                    if isRunning {
                                        let phase = taskPhaseIndex(task)
                                        HStack(spacing: 6) {
                                            Capsule()
                                                .fill(phase >= 0 ? QMXTheme.accent.opacity(0.38) : QMXTheme.surfaceMuted)
                                                .frame(height: 2)
                                            Capsule()
                                                .fill(phase >= 1 ? QMXTheme.accent.opacity(0.78) : QMXTheme.surfaceMuted)
                                                .frame(height: 2)
                                            Capsule()
                                                .fill(phase >= 2 ? QMXTheme.accent : QMXTheme.surfaceMuted)
                                                .frame(height: 2)
                                        }
                                    }
                                }
                                .padding(.vertical, 12)
                                .contentShape(Rectangle())
                                .onTapGesture {
                                    navigate(to: .tasks, selecting: WorkspaceEntry.item(task).id)
                                }
                                Divider().opacity(0.55)
                            }
                        }
                    }

                    // Section 3: Recent Docs & Daily Journal Shortcut
                    VStack(alignment: .leading, spacing: 0) {
                        HStack(alignment: .firstTextBaseline) {
                            Text("最近活文档")
                                .font(.system(size: 18.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textPrimary)
                            Spacer()
                            Button("全部 \(store.wikiCounts["doc", default: recentDocs.count]) 篇 →") {
                                filter = .docs
                            }
                            .buttonStyle(.plain)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.accent)
                        }
                        .padding(.bottom, 8)
                        Divider().opacity(0.7)

                        if recentDocs.isEmpty {
                            HStack(spacing: 12) {
                                Text("还没有文档，点击右侧新建一篇或直接写今日日记。")
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                Spacer(minLength: 8)
                                Button("写今日日记 →") {
                                    Task { await createOrOpenTodayJournal() }
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            }
                            .padding(.vertical, 12)
                            Divider().opacity(0.55)
                        } else {
                            ForEach(Array(recentDocs.prefix(4))) { doc in
                                HStack(alignment: .center, spacing: 10) {
                                    Text(doc.title)
                                        .font(.system(size: 14.5, weight: .medium))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    originBadge(doc.originLabel, isAI: doc.isAIOrigin)
                                    Spacer(minLength: 8)
                                    Button("打开 →") {
                                        navigate(to: .docs, selecting: doc.path)
                                        Task { await store.openWikiPage(doc.path) }
                                    }
                                    .buttonStyle(.plain)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(QMXTheme.accent)
                                }
                                .padding(.vertical, 11)
                                Divider().opacity(0.55)
                            }
                        }
                    }
                }
                .padding(.horizontal, 36)
                .padding(.top, 28)
                .padding(.bottom, 48)
                .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .scrollIndicators(.hidden)
        }
    }

    // MARK: Stitch Screens 06 / 07 / 08 Empty States

    private var wikiEmptyView: some View {
        let heading: String = {
            switch filter {
            case .docs: return "用户文档"
            case .journal: return "每日日记"
            case .topics: return "主题库"
            case .sources: return "来源库"
            default: return "AI 沉淀知识"
            }
        }()
        let subtitle: String = {
            switch filter {
            case .docs:
                return "在这里新建或深度编辑你的文档，随时在正文内键入 /ai 或 ⌘J 展开行内协作。"
            case .journal:
                return "按天串联对话脉络、后台任务与个人手记，支持 [[双链]] 与 /ai 整理。"
            case .topics:
                return "对话与任务完成后，启明星会自动提炼并关联结构化主题页与双链图谱。"
            case .sources:
                return "已授权索引的本地文件、网页快照与引用来源将归档在此，支持一键回溯出处。"
            default:
                return "任务与对话完成后，启明星会自动沉淀主题页、来源胶囊与每日日记。"
            }
        }()

        return VStack(alignment: .leading, spacing: 12) {
            Text(heading)
                .font(.system(size: 24, weight: .bold))
                .foregroundStyle(QMXTheme.textPrimary)
            Text(subtitle)
                .font(.system(size: 14.5))
                .lineSpacing(4)
                .foregroundStyle(QMXTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            if filter == .docs {
                Button {
                    Task { await createNewWikiDocument() }
                } label: {
                    Label("新建文档", systemImage: "square.and.pencil")
                        .font(.system(size: 13, weight: .medium))
                }
                .buttonStyle(.qmxProminent)
                .padding(.top, 6)
            } else if filter == .journal {
                Button {
                    Task { await createOrOpenTodayJournal() }
                } label: {
                    Label("写今日日记", systemImage: "square.and.pencil")
                        .font(.system(size: 13, weight: .medium))
                }
                .buttonStyle(.qmxProminent)
                .padding(.top, 6)
            } else if filter == .sources {
                Button("查看产物库 →") {
                    filter = .artifacts
                }
                .buttonStyle(.qmxSecondary)
                .padding(.top, 6)
            }
        }
        .padding(.horizontal, 40)
        .padding(.top, 36)
        .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var artifactsEmptyView: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                focusModeToggleButton
                Text("产物库 · 全部 \(countFor(.artifacts)) 项")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Button {
                    filter = .sources
                } label: {
                    Text("切换至来源库 →")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.accent)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 20)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            VStack(alignment: .leading, spacing: 18) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("产物与来源库")
                        .font(.system(size: 24, weight: .bold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("由对话与后台任务沉淀的本地产物，以及已授权索引的文件夹、源码与网页快照，全部存储于本地磁盘。")
                        .font(.system(size: 14.5))
                        .lineSpacing(4)
                        .foregroundStyle(QMXTheme.textSecondary)
                }

                HStack(spacing: 20) {
                    libraryTabButton("产物库", count: countFor(.artifacts), target: .artifacts)
                    libraryTabButton("来源库", count: countFor(.sources), target: .sources)
                    Spacer()
                    Text("全部存储于本地磁盘")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .overlay(alignment: .bottom) {
                    Divider().opacity(0.6)
                }

                Text("当前暂无产物记录。通过快速入口发起后台任务或生成研报、表格、代码文件后，将自动归档在此。")
                    .font(.system(size: 13.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.top, 8)
            }
            .padding(.horizontal, 40)
            .padding(.top, 32)
            .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        }
    }

    private var sheetsPlaceholderView: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                focusModeToggleButton
                Text("用户工作区 · 表格")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Text("等待开发")
                    .font(.system(size: 12, weight: .regular))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 8)
                    .frame(height: 22)
                    .background(
                        RoundedRectangle(cornerRadius: 4, style: .continuous)
                            .fill(QMXTheme.surfaceRaised)
                    )
            }
            .padding(.horizontal, 20)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            VStack(alignment: .leading, spacing: 24) {
                VStack(alignment: .leading, spacing: 10) {
                    Image(systemName: "tablecells")
                        .font(.system(size: 18, weight: .regular))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 40, height: 40)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(QMXTheme.listSurface)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                        )

                    Text("表格工作台 · 等待开发")
                        .font(.system(size: 24, weight: .bold))
                        .foregroundStyle(QMXTheme.textPrimary)

                    Text("作为用户工作区的下一阶段核心能力，表格工作台将直接读写本地结构化数据，并与活文档和对话产物保持双向引用。")
                        .font(.system(size: 15))
                        .lineSpacing(6)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                VStack(alignment: .leading, spacing: 12) {
                    Text("规划能力")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)

                    VStack(spacing: 0) {
                        tableRoadmapRow("本地 CSV / Excel 多 Sheet 原生编辑", badge: "Local-First")
                        Divider().opacity(0.6)
                        tableRoadmapRow("表内行内 AI 协作与公式生成", badge: "⌘J / /ai")
                        Divider().opacity(0.6)
                        tableRoadmapRow("与活文档、后台研报产物双向引用", badge: "[[Wikilink]]")
                    }
                }
                .padding(20)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(QMXTheme.listSurface)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
            }
            .padding(.horizontal, 40)
            .frame(maxWidth: 640, alignment: .leading)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
        }
    }

    private func tableRoadmapRow(_ title: String, badge: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(title)
                .font(.system(size: 13.5, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer(minLength: 8)
            Text(badge)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
        }
        .padding(.vertical, 10)
    }

    private func scrollThreadToBottom(_ proxy: ScrollViewProxy) {
        // LazyVStack may not have realized the last turn on first appearance.
        // Scroll a sentinel after the next layout pass instead of only to the
        // last lazy row (which can silently no-op).
        DispatchQueue.main.async {
            proxy.scrollTo("workspace-thread-bottom", anchor: .bottom)
        }
    }

    private var detailNeedsTrafficLightClearance: Bool {
        isSidebarCollapsed && (isListCollapsed || filter.isPlaceholder)
    }

    private var sidebarRestoreButton: some View {
        Button {
            isSidebarCollapsed = false
        } label: {
            Image(systemName: "sidebar.left")
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(QMXTheme.accent)
                .frame(width: 28, height: 28)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(QMXTheme.accentSoft)
                )
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .keyboardShortcut("s", modifiers: [.command, .option])
        .help("展开左侧导航栏 (⌘⌥S)")
        .accessibilityLabel("展开左侧导航栏")
    }

    @ViewBuilder
    private var focusModeToggleButton: some View {
        HStack(spacing: 6) {
            if detailNeedsTrafficLightClearance {
                sidebarRestoreButton
            }
            if !filter.isPlaceholder {
                Button {
                    isListCollapsed.toggle()
                } label: {
                    Image(systemName: isListCollapsed ? "rectangle.lefthalf.inset.filled" : "sidebar.squares.left")
                        .font(.system(size: 12.5, weight: .regular))
                        .foregroundStyle(isListCollapsed ? QMXTheme.accent : QMXTheme.textSecondary)
                        .frame(width: 28, height: 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(isListCollapsed ? QMXTheme.accentSoft : .clear)
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut("\\", modifiers: .command)
                .help(isListCollapsed ? "展开目录列表 (⌘\\)" : "专注模式：收起目录列表 (⌘\\)")
                .accessibilityLabel(isListCollapsed ? "展开目录列表" : "专注模式")
            }
        }
        .padding(.leading, detailNeedsTrafficLightClearance ? 62 : 0)
    }

    private func threadDetail(_ thread: WorkspaceThread) -> some View {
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

    private func threadContinueDock(_ thread: WorkspaceThread) -> some View {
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

    private var threadRefPopoverContent: some View {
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

    private func openThreadRefPopover() async {
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        let combined = await docs + topics
        threadRefCandidates = combined
        showThreadRefPopover = true
    }

    private func insertThreadWikiRef(_ page: WikiPageSummary) {
        if threadFollowUpText.hasSuffix("/") {
            threadFollowUpText.removeLast()
        }
        let prefix = threadFollowUpText.isEmpty || threadFollowUpText.hasSuffix(" ") ? "" : " "
        threadFollowUpText += "\(prefix)[[\(page.title)]] "
        showThreadRefPopover = false
    }

    private func pickThreadAttachment() {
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

    private func submitThreadFollowUp(_ raw: String, from thread: WorkspaceThread) {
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

    private func threadDisplayTitle(_ thread: WorkspaceThread) -> String {
        if let firstPrompt = thread.turns.first(where: { !$0.prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })?.prompt {
            let cleaned = firstPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
            if cleaned.count <= 36 { return cleaned }
            return String(cleaned.prefix(36)) + "…"
        }
        return "\(dayLabel(thread.day))的对话"
    }

    private func turnSummaryTitle(_ turn: WorkspaceItem, index: Int) -> String {
        let prompt = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        if !prompt.isEmpty {
            return prompt.count <= 28 ? prompt : String(prompt.prefix(28)) + "…"
        }
        return "第 \(index) 轮对话"
    }

    private func collapsedTurnRow(_ turn: WorkspaceItem, index: Int) -> some View {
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

    private func turnView(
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

    private func threadTurnSourcesFold(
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

    private func promoteTurnToLiveDoc(_ turn: WorkspaceItem) async {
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

    private func wikiDetail(_ page: WikiPageDetail) -> some View {
        GeometryReader { proxy in
            wikiDetailContent(page, compact: proxy.size.width < 380)
        }
    }

    private func wikiDetailContent(_ page: WikiPageDetail, compact: Bool) -> some View {
        let fileURL = URL(string: page.fileURL)
        let hasNeighbors = !page.topics.isEmpty || !page.sources.isEmpty || !page.pitfalls.isEmpty

        return VStack(spacing: 0) {
            // Single quiet 44pt utility topbar (document title lives in the canvas)
            HStack(alignment: .center, spacing: 8) {
                focusModeToggleButton

                if !store.wikiHistory.isEmpty {
                    Button {
                        Task { await store.wikiBack() }
                    } label: {
                        Image(systemName: "chevron.left")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .buttonStyle(.qmxIcon)
                    .help("返回上一页")
                }

                Text(displayWikiPath(page, compact: compact))
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .help(page.path)

                if !compact {
                    originBadge(page.originLabel, isAI: page.isAIOrigin)
                        .fixedSize()
                }

                if page.isPrivate {
                    Text("私密")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, 7)
                        .frame(height: 22)
                        .background(Capsule().fill(QMXTheme.warningSoft))
                }

                wikiSaveBadge

                Spacer(minLength: 8)

                // Stitch Screen 03 Focus Mode Top-Right Toolbar: 4 crisp controls (</>  🔒  协作  ···)
                HStack(spacing: 4) {
                    Button {
                        wikiSourceMode.toggle()
                    } label: {
                        Image(systemName: wikiSourceMode ? "doc.richtext" : "chevron.left.forwardslash.chevron.right")
                            .font(.system(size: 12.5, weight: .regular))
                            .foregroundStyle(wikiSourceMode ? QMXTheme.accent : QMXTheme.textSecondary)
                            .frame(width: 28, height: 28)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(wikiSourceMode ? QMXTheme.accentSoft : .clear)
                            )
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help(wikiSourceMode ? "切回富文本活文档模式" : "切换 Markdown 源码模式")

                    Button {
                        Task { await store.setWikiPrivate(!page.isPrivate) }
                    } label: {
                        Image(systemName: page.isPrivate ? "lock.fill" : "lock.open")
                            .font(.system(size: 12.5, weight: .regular))
                            .foregroundStyle(page.isPrivate ? QMXTheme.warning : QMXTheme.textSecondary)
                            .frame(width: 28, height: 28)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(page.isPrivate ? QMXTheme.warningSoft : .clear)
                            )
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help(page.isPrivate ? "恢复自动召回" : "本地隐私锁定（不参与自动召回）")

                    Button {
                        if wikiSourceMode {
                            wikiSourceMode = false
                        }
                        brainClient.liveDocBridge.openInlineAI()
                    } label: {
                        if compact {
                            MorningStarMark(size: 13, color: QMXTheme.surface)
                                .frame(width: 28, height: 28)
                        } else {
                            Text("协作")
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(QMXTheme.surface)
                                .fixedSize()
                                .padding(.horizontal, 14)
                                .frame(height: 28)
                        }
                    }
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.textPrimary)
                    )
                    .buttonStyle(.plain)
                    .padding(.leading, 4)
                    .keyboardShortcut("j", modifiers: .command)
                    .help("在文档光标处展开行内 AI 协同 (⌘J / 键入 /ai)")
                    .accessibilityLabel("文档内 AI 协作")

                    Menu {
                        Menu("插入多媒体…") {
                            Button {
                                pickAndInsertLocalMedia(kind: "image")
                            } label: {
                                Label("本地图片…", systemImage: "photo")
                            }
                            Button {
                                pickAndInsertLocalMedia(kind: "audio")
                            } label: {
                                Label("本地音频…", systemImage: "waveform")
                            }
                            Button {
                                pickAndInsertLocalMedia(kind: "video")
                            } label: {
                                Label("本地视频…", systemImage: "film")
                            }
                            Divider()
                            Button {
                                if wikiSourceMode { wikiSourceMode = false }
                                brainClient.liveDocBridge.openMediaPopover(kind: "image")
                            } label: {
                                Label("图片链接…", systemImage: "link")
                            }
                            Button {
                                if wikiSourceMode { wikiSourceMode = false }
                                brainClient.liveDocBridge.openMediaPopover(kind: "audio")
                            } label: {
                                Label("音频链接…", systemImage: "music.note")
                            }
                            Button {
                                if wikiSourceMode { wikiSourceMode = false }
                                brainClient.liveDocBridge.openMediaPopover(kind: "video")
                            } label: {
                                Label("视频链接（B站 / YouTube）…", systemImage: "play.rectangle")
                            }
                        }
                        Divider()
                        if page.kind != "doc" {
                            Button("复制到用户工作区（文档）") {
                                Task {
                                    if let copied = await store.createWikiPage(
                                        title: page.title,
                                        kind: "doc",
                                        markdown: page.markdown,
                                        origin: page.origin
                                    ) {
                                        navigate(to: .docs, selecting: copied.path)
                                    }
                                }
                            }
                            Divider()
                        }
                        if let fileURL {
                            Button("在 Finder 显示") {
                                NSWorkspace.shared.activateFileViewerSelecting([fileURL])
                            }
                            Button("在外部编辑器打开") {
                                NSWorkspace.shared.open(fileURL)
                            }
                            Divider()
                        }
                        Button("复制文件路径") {
                            copyToPasteboard(page.path)
                        }
                        Button("复制 Markdown 原文") {
                            copyToPasteboard(page.markdown)
                        }
                        Divider()
                        Button(role: .destructive) {
                            pendingDeleteDoc = PendingDeleteDoc(path: page.path, title: page.title)
                        } label: {
                            Label("删除文档…", systemImage: "trash")
                        }
                    } label: {
                        Image(systemName: "ellipsis")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(width: 28, height: 28)
                            .contentShape(Rectangle())
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .frame(width: 28, height: 28)
                    .help("更多操作")
                }
            }
            .padding(.horizontal, 16)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            LiveDocEditorView(
                page: page,
                sourceMode: wikiSourceMode,
                assetBaseURL: brainClient.wikiAssetBaseURL,
                bridge: brainClient.liveDocBridge,
                onSaveRequested: { docPath, markdown in
                    Task { await store.saveWikiPage(path: docPath, markdown: markdown) }
                },
                onDirtyChanged: { dirty in
                    store.setWikiDirty(dirty)
                },
                onOpenWikiLink: { target in
                    openLinkedWikiTarget(target)
                },
                onInlineAIRequest: { reqId, docPath, docTitle, markdown, selectedText, instruction, preset, history in
                    let bridge = brainClient.liveDocBridge
                    let client = brainClient
                    let task = Task { @MainActor in
                        await client.streamInlineAssist(
                            docPath: docPath,
                            docTitle: docTitle,
                            markdown: markdown,
                            selectedText: selectedText,
                            instruction: instruction,
                            preset: preset,
                            history: history,
                            onMeta: { facts, memories, wiki, tools in
                                bridge.sendInlineAIMeta(
                                    requestId: reqId,
                                    factsCount: facts,
                                    memoriesCount: memories,
                                    wikiCount: wiki,
                                    toolsEnabled: tools
                                )
                            },
                            onStatus: { status, tool, label in
                                bridge.sendInlineAIStatus(
                                    requestId: reqId,
                                    status: status,
                                    tool: tool,
                                    label: label
                                )
                            },
                            onChunk: { chunk in
                                bridge.sendInlineAIChunk(requestId: reqId, text: chunk)
                            },
                            onDone: { fullText, diffStaged in
                                bridge.sendInlineAIDone(
                                    requestId: reqId,
                                    text: fullText,
                                    diffStaged: diffStaged
                                )
                            },
                            onError: { message in
                                bridge.sendInlineAIError(requestId: reqId, message: message)
                            }
                        )
                    }
                    bridge.registerInlineAITask(requestId: reqId, task: task)
                },
                onPickMedia: { kind in
                    pickAndInsertLocalMedia(kind: kind)
                },
                onUploadAsset: { filename, dataBase64 in
                    let bridge = brainClient.liveDocBridge
                    let client = brainClient
                    Task { @MainActor in
                        if let uploaded = await client.uploadWikiAsset(
                            filename: filename,
                            dataBase64: dataBase64
                        ) {
                            bridge.insertMedia(
                                mediaType: uploaded.mediaType,
                                src: uploaded.path,
                                title: uploaded.filename
                            )
                        }
                    }
                },
                onOpenTable: { table in
                    store.openCardTable(
                        table,
                        media: nil,
                        contextTitle: page.title
                    )
                }
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            if hasNeighbors {
                Divider().opacity(0.55)
                VStack(spacing: 0) {
                    if showNeighborsDrawer {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 10) {
                                wikiNeighborSection("关联主题", items: page.topics, icon: "books.vertical")
                                wikiNeighborSection("引用来源", items: page.sources, icon: "link")
                                wikiNeighborSection("关联避坑", items: page.pitfalls, icon: "exclamationmark.triangle")
                            }
                            .padding(.horizontal, 24)
                            .padding(.vertical, 12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 160)
                        .scrollIndicators(.hidden)
                        .background(QMXTheme.listSurface)
                        Divider().opacity(0.4)
                    }

                    Button {
                        withAnimation(.easeOut(duration: 0.18)) {
                            showNeighborsDrawer.toggle()
                        }
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "point.3.connected.trianglepath.dotted")
                                .font(.system(size: 11.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text(wikiNeighborsSummary(page))
                                .font(.system(size: 12))
                                .foregroundStyle(QMXTheme.textSecondary)
                            Spacer()
                            Image(systemName: showNeighborsDrawer ? "chevron.down" : "chevron.up")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .padding(.horizontal, 20)
                        .frame(height: QMXTheme.footerStripHeight)
                        .background(QMXTheme.window.opacity(0.7))
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private func wikiNeighborsSummary(_ page: WikiPageDetail) -> String {
        var parts: [String] = []
        if !page.topics.isEmpty { parts.append("\(page.topics.count) 主题") }
        if !page.sources.isEmpty { parts.append("\(page.sources.count) 来源") }
        if !page.pitfalls.isEmpty { parts.append("\(page.pitfalls.count) 避坑") }
        return "关联：" + parts.joined(separator: " · ")
    }

    @ViewBuilder
    private var wikiSaveBadge: some View {
        switch store.wikiSaveState {
        case .idle, .saved:
            // Progressive disclosure: silent when saved (DESIGN.md v2.1.0)
            EmptyView()
        case .dirty:
            Circle()
                .fill(QMXTheme.unsavedDot)
                .frame(width: 6, height: 6)
                .help("有未保存更改，即将自动落盘 (⌘S 立即保存)")
        case .saving:
            Text("保存中…")
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textTertiary)
        case .conflict:
            Button {
                Task { await store.reloadCurrentWikiPage() }
            } label: {
                Text("磁盘已更新 · 点此重载")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(QMXTheme.warning)
                    .padding(.horizontal, 8)
                    .frame(height: 22)
                    .background(Capsule().fill(QMXTheme.warningSoft))
            }
            .buttonStyle(.plain)
        case .failed(let message):
            Text("保存失败")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.danger)
                .padding(.horizontal, 8)
                .frame(height: 22)
                .background(Capsule().fill(QMXTheme.dangerSoft))
                .help(message)
        }
    }

    private func displayWikiPath(_ page: WikiPageDetail, compact: Bool) -> String {
        var path = page.path
        if path.hasSuffix(".md") {
            path.removeLast(3)
        }
        if compact {
            return (path as NSString).lastPathComponent
        }
        if path.hasPrefix("docs/") {
            return "文档 / " + path.dropFirst(5)
        } else if path.hasPrefix("topics/") {
            return "主题 / " + path.dropFirst(7)
        } else if path.hasPrefix("Journal/") {
            return "日记 / " + path.dropFirst(8)
        } else if path.hasPrefix("sources/") {
            return "来源 / " + path.dropFirst(8)
        }
        return path
    }

    private func loadTodayHubData() async {
        calendarAuthorized = PermissionGuideHelper.isGranted(.calendars)
        if !QMXTheme.isHeadlessDump && calendarAuthorized {
            let ekStore = EKEventStore()
            let cal = Calendar.current
            let startOfDay = cal.startOfDay(for: Date())
            if let endOfDay = cal.date(byAdding: .day, value: 1, to: startOfDay) {
                let predicate = ekStore.predicateForEvents(withStart: startOfDay, end: endOfDay, calendars: nil)
                let fetched = ekStore.events(matching: predicate)
                    .sorted { $0.startDate < $1.startDate }
                    .prefix(6)
                    .map { ev in
                        TodayCalendarEvent(
                            id: ev.eventIdentifier ?? UUID().uuidString,
                            title: ev.title?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false ? ev.title! : "未命名日程",
                            startDate: ev.startDate,
                            endDate: ev.endDate,
                            isAllDay: ev.isAllDay
                        )
                    }
                todayEvents = Array(fetched)
            }
        } else {
            todayEvents = []
        }
        recentDocs = await brainClient.fetchWikiIndex(kind: "doc")
    }

    private var shortTodayMonthDay: String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "M月d日"
        return formatter.string(from: Date())
    }

    private var todayFullDateLabel: String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "M月d日 EEE"
        return formatter.string(from: Date())
    }

    private var todayJournalHeading: String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "yyyy年M月d日 EEE"
        return formatter.string(from: Date())
    }

    private func eventTimeRange(_ event: TodayCalendarEvent) -> String {
        if event.isAllDay { return "全天" }
        return "\(timeLabel(event.startDate)) – \(timeLabel(event.endDate))"
    }

    private func createOrOpenTodayJournal() async {
        selectedWikiTag = ""
        selectedOriginFilter = ""
        search = ""
        wikiSourceMode = false
        filter = .journal
        let heading = todayJournalHeading
        let starter = "# \(heading)\n\n## 今日脉络\n\n## 手记与思考\n\n"
        if let created = await store.createWikiPage(
            title: heading,
            kind: "journal",
            markdown: starter,
            origin: "user"
        ) {
            selectedID = created.path
        }
    }

    private func createNewWikiDocument() async {
        selectedWikiTag = ""
        selectedOriginFilter = ""
        search = ""
        wikiSourceMode = false
        let targetKind = filter.isDocumentBacked ? filter.wikiKind : "doc"
        if let created = await store.createWikiPage(
            title: "",
            kind: targetKind,
            origin: "user"
        ) {
            selectedID = created.path
        }
    }

    private func openLinkedWikiTarget(_ rawTarget: String) {
        let trimmed = rawTarget.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if trimmed.hasPrefix("skill:") {
            NotificationCenter.default.post(name: .qmxFocusSkill, object: trimmed)
            NotificationCenter.default.post(name: .qmxOpenSettings, object: "skills")
            return
        }
        var normalized = trimmed
        if !normalized.hasSuffix(".md") && !normalized.contains("/") {
            normalized = "topics/\(normalized).md"
        } else if !normalized.hasSuffix(".md") {
            normalized += ".md"
        }
        let targetFilter: WorkspaceFilter
        if normalized.hasPrefix("docs/") {
            targetFilter = .docs
        } else if normalized.hasPrefix("Journal/") {
            targetFilter = .journal
        } else if normalized.hasPrefix("sources/") {
            targetFilter = .sources
        } else {
            targetFilter = .topics
        }
        navigate(to: targetFilter, selecting: normalized)
        Task { await store.openWikiPage(normalized) }
    }

    private func copyToPasteboard(_ value: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(value, forType: .string)
    }

    private func pickAndInsertLocalMedia(kind: String) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        switch kind {
        case "audio":
            panel.prompt = "插入音频"
            panel.allowedContentTypes = [.audio, .mp3, .wav, .mpeg4Audio]
        case "video":
            panel.prompt = "插入视频"
            panel.allowedContentTypes = [.movie, .mpeg4Movie, .quickTimeMovie, .video]
        default:
            panel.prompt = "插入图片"
            panel.allowedContentTypes = [.image, .png, .jpeg, .gif, .webP, .svg, .heic]
        }
        guard panel.runModal() == .OK else { return }
        let urls = panel.urls
        guard !urls.isEmpty else { return }
        if wikiSourceMode {
            wikiSourceMode = false
        }
        let bridge = brainClient.liveDocBridge
        let client = brainClient
        Task { @MainActor in
            for url in urls {
                if let uploaded = await client.uploadWikiAsset(fileURL: url) {
                    bridge.insertMedia(
                        mediaType: uploaded.mediaType,
                        src: uploaded.path,
                        title: uploaded.filename
                    )
                }
            }
        }
    }

    @ViewBuilder
    private func wikiNeighborSection(
        _ title: String,
        items: [WikiNeighborItem],
        icon: String
    ) -> some View {
        if !items.isEmpty {
            let expanded = expandedNeighborSections.contains(title)
            let visible = expanded ? items : Array(items.prefix(8))
            let hiddenCount = max(0, items.count - visible.count)

            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 5) {
                    Image(systemName: icon)
                        .font(.system(size: 10, weight: .medium))
                    Text(title)
                        .font(.system(size: 10.5, weight: .medium))
                    Text("\(items.count)")
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary.opacity(0.8))
                }
                .foregroundStyle(QMXTheme.textTertiary)

                QMXFlowLayout(spacing: 6, lineSpacing: 6) {
                    ForEach(visible) { item in
                        wikiNeighborChip(item, section: title)
                    }
                    if hiddenCount > 0 {
                        Button {
                            expandedNeighborSections.insert(title)
                        } label: {
                            Text("+\(hiddenCount)")
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .padding(.horizontal, 8)
                                .frame(height: 24)
                                .background(Capsule().fill(QMXTheme.surfaceMuted))
                                .contentShape(Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
    }

    private func wikiNeighborChip(
        _ item: WikiNeighborItem,
        section: String
    ) -> some View {
        let isPitfall = section == "关联避坑" || item.isSkill
        return Button {
            if isPitfall {
                pitfallItem = item
            } else {
                selectedID = item.path
                Task { await store.openWikiPage(item.path) }
            }
        } label: {
            HStack(spacing: 5) {
                if isPitfall {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 9))
                        .foregroundStyle(QMXTheme.warning)
                }
                Text(item.displayLabel)
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                if !item.isSkill {
                    Image(systemName: "arrow.up.right")
                        .font(.system(size: 8, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 24)
            .background(Capsule().fill(QMXTheme.surfaceRaised))
            .overlay(Capsule().strokeBorder(QMXTheme.hairline, lineWidth: 0.5))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(item.path)
        .popover(
            isPresented: Binding(
                get: { pitfallItem?.id == item.id },
                set: { if !$0 { pitfallItem = nil } }
            ),
            arrowEdge: .bottom
        ) {
            pitfallPopover(item)
        }
    }

    private func pitfallPopover(_ item: WikiNeighborItem) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 7) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.warning)
                    .padding(.top, 2)
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.displayLabel)
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("关联避坑经验")
                        .font(.system(size: 10))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }

            if !item.summary.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("触发场景")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(item.summary)
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            if !item.antiPatterns.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("避坑要点")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                    ForEach(Array(item.antiPatterns.prefix(5).enumerated()), id: \.offset) { _, line in
                        HStack(alignment: .top, spacing: 5) {
                            Text("·")
                                .foregroundStyle(QMXTheme.warning)
                            Text(line)
                                .font(.system(size: 11.5))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }

            if !item.packTags.isEmpty {
                Text(item.packTags.joined(separator: " · "))
                    .font(.system(size: 9.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            if item.path.hasPrefix("skill:") {
                Divider().opacity(0.35)
                HStack {
                    Spacer()
                    Button("前往技能管理 →") {
                        pitfallItem = nil
                        // SettingsWindowController stores this before the
                        // window is shown; the pane consumes it after loading.
                        NotificationCenter.default.post(
                            name: .qmxFocusSkill,
                            object: item.path
                        )
                        NotificationCenter.default.post(
                            name: .qmxOpenSettings,
                            object: "skills"
                        )
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                }
            }
        }
        .padding(14)
        .frame(width: 300, alignment: .leading)
    }

    private func itemDetail(_ item: WorkspaceItem) -> some View {
        let dirTarget = (item.bundlePath?.isEmpty == false) ? (item.bundlePath ?? "") : item.path
        return VStack(spacing: 0) {
            HStack(spacing: 8) {
                focusModeToggleButton
                Text("\(item.kind == .task ? "后台任务" : item.kind.label) · \(dateLabel(item.updatedAt))")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                if item.kind == .artifact {
                    originBadge(item.originLabel, isAI: item.isAIOrigin)
                }
                Spacer()
                if (item.kind == .task || item.kind == .artifact), !dirTarget.isEmpty {
                    Button("打开产物目录") {
                        _ = DesktopActions().revealPath(dirTarget)
                    }
                    .buttonStyle(.qmxSecondary)
                }
            }
            .padding(.horizontal, 20)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    Text(item.title)
                        .font(.system(size: 24, weight: .bold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)

                    itemBody(item)
                }
                .padding(.horizontal, 36)
                .padding(.top, 28)
                .padding(.bottom, 48)
                .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .scrollIndicators(.hidden)
        }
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
            // Stitch Screen 04: Option B Dawn Indigo 3-Segment Micro-Track (zero pill soup)
            taskPhaseTrajectory(item)

            // Understated Knowledge Promotion Margin Note (Option B)
            if let wikiPath = item.wikiTopicPath, !wikiPath.isEmpty {
                HStack(spacing: 12) {
                    HStack(spacing: 8) {
                        Text("知识沉淀")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text("/")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.borderSubtle)
                        Text("已自动并入主题「\(item.wikiTopicTitle ?? wikiPath)」")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 8)
                    Button("查看活文档 →") {
                        navigate(to: .topics, selecting: wikiPath)
                        Task { await store.openWikiPage(wikiPath) }
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                }
                .padding(.leading, 14)
                .padding(.vertical, 3)
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(QMXTheme.accent.opacity(0.55))
                        .frame(width: 2)
                }
            }

            if let reason = taskInterceptionReason(item) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.status == "failed" ? "任务已安全中止" : "已拦截 · 等待你的下一步")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(QMXTheme.warning)
                    Text(reason)
                        .font(.system(size: 13.5))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.leading, 14)
                .padding(.vertical, 4)
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(QMXTheme.warning.opacity(0.75))
                        .frame(width: 2)
                }
            }

            if !item.body.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    Text("执行结论")
                        .font(.system(size: 18.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    MarkdownMessageView(
                        text: item.body,
                        inlineMaxColumns: 4,
                        fontSize: 15,
                        onOpenTable: { table in
                            store.openCardTable(
                                table,
                                media: item.media,
                                contextTitle: "任务产物"
                            )
                        }
                    )
                }
            }
            if let media = item.media, !media.isEmpty {
                MediaStripView(media: media, mode: .expanded, contextTitle: "任务产物")
            }
            artifactActions(item)

        case .artifact:
            artifactActions(item)
        }
    }

    @ViewBuilder
    private func artifactActions(_ item: WorkspaceItem) -> some View {
        let bundlePath = item.bundlePath ?? ""
        if !item.path.isEmpty || !bundlePath.isEmpty {
            let fileURL = URL(fileURLWithPath: item.path.isEmpty ? bundlePath : item.path)
            let fileName = fileURL.lastPathComponent
            let extLabel = fileURL.pathExtension.isEmpty ? "目录" : fileURL.pathExtension.uppercased()

            // Stitch Screen 04: Native macOS Deliverables Hairline Table (Option B)
            VStack(alignment: .leading, spacing: 10) {
                Text("交付产物")
                    .font(.system(size: 18.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)

                VStack(spacing: 0) {
                    HStack {
                        Text("文件名称")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Spacer()
                        Text("格式")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 52, alignment: .leading)
                        Text("操作")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 172, alignment: .trailing)
                    }
                    .padding(.vertical, 8)
                    Divider().opacity(0.7)

                    HStack(spacing: 8) {
                        HStack(spacing: 8) {
                            Image(systemName: item.path.isEmpty ? "folder" : "doc.text")
                                .font(.system(size: 12.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text(fileName)
                                .font(.system(size: 13.5, design: .monospaced))
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                        Spacer(minLength: 8)
                        Text(extLabel)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(width: 52, alignment: .leading)
                        HStack(spacing: 10) {
                            if !item.path.isEmpty {
                                Button("快速预览") { _ = DesktopActions().quickLook(item.path) }
                                    .buttonStyle(.plain)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(QMXTheme.accent)
                                Button("复制") { _ = DesktopActions().copyFile(item.path) }
                                    .buttonStyle(.plain)
                                    .font(.system(size: 12))
                                    .foregroundStyle(QMXTheme.textSecondary)
                            }
                            Button("在访达中显示") {
                                _ = DesktopActions().revealPath(item.path.isEmpty ? bundlePath : item.path)
                            }
                            .buttonStyle(.plain)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textSecondary)
                        }
                        .fixedSize()
                        .frame(width: 172, alignment: .trailing)
                    }
                    .padding(.vertical, 10)
                    Divider().opacity(0.55)
                }

                if !item.path.isEmpty {
                    Text(item.path)
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .textSelection(.enabled)
                        .lineLimit(2)
                        .truncationMode(.middle)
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
        case .docs, .sheets, .journal, .topics, .sources:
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

    private func taskStatusColor(_ status: String) -> Color {
        switch status {
        case "completed": return QMXTheme.success
        case "failed", "stalled", "cancelled": return QMXTheme.danger
        case "waiting_approval", "waiting_input": return QMXTheme.warning
        case "verifying": return QMXTheme.accent
        default: return QMXTheme.accent
        }
    }

    private func taskPhaseIndex(_ item: WorkspaceItem) -> Int {
        switch item.status {
        case "queued", "planning": return 0
        case "verifying": return 2
        case "completed": return 3
        case "failed", "stalled", "cancelled":
            return item.progress >= 90 ? 2 : 1
        default: return 1
        }
    }

    private func taskPhaseTrajectory(_ item: WorkspaceItem) -> some View {
        let current = taskPhaseIndex(item)
        let isCompleted = item.status == "completed"
        let rework = item.reworkCount ?? 0
        let hasInterceptionNotice = taskInterceptionReason(item) != nil
        var metaParts: [String] = []
        if !hasInterceptionNotice {
            metaParts.append(statusLabel(item.status))
        }
        metaParts.append("\(item.progress)%")
        if item.sandboxUsed == true {
            metaParts.append("沙箱隔离")
        }

        return VStack(alignment: .leading, spacing: 8) {
            // Stitch Screen 04 Option B: 3-Segment Dawn Indigo Micro-Track
            HStack(spacing: 6) {
                Capsule()
                    .fill(current >= 0 ? QMXTheme.accent.opacity(isCompleted ? 0.35 : (current > 0 ? 0.35 : 0.85)) : QMXTheme.surfaceMuted)
                    .frame(height: 2)
                Capsule()
                    .fill(current >= 1 ? QMXTheme.accent.opacity(isCompleted ? 0.60 : (current > 1 ? 0.60 : 0.90)) : QMXTheme.surfaceMuted)
                    .frame(height: 2)
                Capsule()
                    .fill(current >= 2 ? QMXTheme.accent : QMXTheme.surfaceMuted)
                    .frame(height: 2)
            }

            HStack(alignment: .firstTextBaseline, spacing: 8) {
                HStack(spacing: 12) {
                    Text("01 规划")
                        .font(.system(size: 12, weight: current == 0 ? .medium : .regular))
                        .foregroundStyle(current == 0 ? QMXTheme.accent : QMXTheme.textSecondary)
                        .fixedSize()
                    Text("02 执行")
                        .font(.system(size: 12, weight: current == 1 ? .medium : .regular))
                        .foregroundStyle(current == 1 ? QMXTheme.accent : (current > 1 ? QMXTheme.textSecondary : QMXTheme.textTertiary))
                        .fixedSize()
                    HStack(spacing: 5) {
                        Text(isCompleted ? "03 验收完成" : "03 验收")
                            .font(.system(size: 12, weight: current >= 2 ? .medium : .regular))
                            .foregroundStyle(current >= 2 ? QMXTheme.accent : QMXTheme.textTertiary)
                            .fixedSize()
                        if rework > 0 {
                            Text("返工 ×\(rework)")
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(QMXTheme.warning)
                                .fixedSize()
                        }
                    }
                }
                Spacer(minLength: 8)
                Text(metaParts.joined(separator: " · "))
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                    .lineLimit(1)
            }
        }
    }

    private func taskInterceptionReason(_ item: WorkspaceItem) -> String? {
        guard ["waiting_input", "waiting_approval", "failed", "stalled", "cancelled"]
            .contains(item.status) else { return nil }
        let raw = (item.blockReason?.isEmpty == false)
            ? (item.blockReason ?? "")
            : (item.watchdogReason ?? "")
        let cleaned = sanitizedTaskReason(raw)
        return cleaned.isEmpty ? nil : cleaned
    }

    private func statusLabel(_ status: String) -> String {
        switch status {
        case "queued": return "排队中"
        case "planning": return "规划中"
        case "running": return "运行中"
        case "waiting_approval": return "等待审批"
        case "waiting_input": return "等待补充"
        case "verifying": return "验收中"
        case "completed": return "已完成"
        case "failed": return "失败"
        case "cancelled": return "已取消"
        case "interrupted": return "已中断"
        case "stalled": return "已停滞"
        case "waiting": return "等待回复"
        case "streaming": return "生成中"
        case "ready": return "已就绪"
        default: return status
        }
    }
}
