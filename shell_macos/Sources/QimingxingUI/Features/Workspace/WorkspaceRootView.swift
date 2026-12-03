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

    /// Sheets graduated from the placeholder in Phase 1b-2.
    var isPlaceholder: Bool { false }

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

    @State var filter: WorkspaceFilter = .today
    @State var search = ""
    @State var selectedID: String?
    @State var pendingSelectionID: String? = nil
    @State var copiedThreadID: String?
    @State var selectedWikiTag = ""
    @State var selectedOriginFilter = ""
    @State var expandedNeighborSections: Set<String> = []
    @State var pitfallItem: WikiNeighborItem?
    @State var wikiSourceMode = false
    @AppStorage("qmx.workspace.sidebarWidth") var storedSidebarWidth: Double = Double(QMXTheme.sidebarWidth)
    @State var sidebarDragStartWidth: CGFloat? = nil
    @State var isHoveringSidebarResize = false
    @Environment(\.accessibilityReduceMotion) var reduceMotion
    @State var isSidebarCollapsed = false
    @State var isListCollapsed = false
    @State var showNeighborsDrawer = false
    @State var expandedTurnIDs: Set<String> = []
    @State var expandedTurnSourcesIDs: Set<String> = []
    @State var showEarlierIndexThreadID: String? = nil
    @State var showAllEarlierTurnsThreadID: String? = nil
    @State var threadFollowUpText = ""
    @State var threadAttachments: [StagedAttachment] = []
    @State var showThreadRefPopover = false
    @State var threadRefCandidates: [WikiPageSummary] = []
    @State var copiedTurnID: String? = nil
    @State var promotingTurnID: String? = nil
    @State var hoveredWikiPath: String? = nil
    @State var pendingDeleteDoc: PendingDeleteDoc? = nil
    @State var showUserWorkspaceGroup = true
    @State var showAISedimentGroup = true
    @State var isImportingSheet = false
    @State var sheetTransferMessage = ""
    @State var sheetTransferIsError = false
    static let todayHubID = "__today_hub__"

    @State var showQuickJump = false
    @State var quickJumpQuery = ""
    @State var quickJumpWikiPages: [WikiPageSummary] = []
    @State var todayEvents: [TodayCalendarEvent] = []
    @State var calendarAuthorized = false
    @State var recentDocs: [WikiPageSummary] = []
    @FocusState var isSearchFocused: Bool
    @FocusState var isQuickJumpFocused: Bool

    struct TodayCalendarEvent: Identifiable {
        let id: String
        let title: String
        let startDate: Date
        let endDate: Date
        let isAllDay: Bool
    }

    struct PendingDeleteDoc: Identifiable, Equatable {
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
                    .transition(QMXMotion.drawerTransition(edge: .leading, reduceMotion: reduceMotion))
                sidebarResizeHandle
            }
            if !isListCollapsed && filter == .sheets {
                sheetListColumn
                    .transition(QMXMotion.drawerTransition(edge: .leading, reduceMotion: reduceMotion))
                Divider().opacity(0.6)
            } else if !isListCollapsed && !filter.isPlaceholder {
                timelineColumn
                    .transition(QMXMotion.drawerTransition(edge: .leading, reduceMotion: reduceMotion))
                Divider().opacity(0.6)
            }
            detail
                .background(QMXTheme.surface)
        }
        .animation(
            QMXMotion.animation(isSidebarCollapsed ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion),
            value: isSidebarCollapsed
        )
        .animation(
            QMXMotion.animation(isListCollapsed ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion),
            value: isListCollapsed
        )
        .frame(minWidth: 820, minHeight: 540)
        .background(QMXTheme.window)
        .overlay {
            if showQuickJump {
                quickJumpOverlay
                    .transition(QMXMotion.popoverTransition(anchor: .top, reduceMotion: reduceMotion))
            }
        }
        .animation(
            QMXMotion.animation(showQuickJump ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion),
            value: showQuickJump
        )
        .onAppear {
            if let request = brainClient.liveSheetBridge.pendingOpenRequest {
                handleSheetOpenRequest(request)
            }
            Task {
                await store.loadWikiCounts()
                if filter == .sheets {
                    await store.loadSheetIndex()
                    if selectedID == nil {
                        selectedID = store.sheetSummaries.first?.path
                    }
                    if let path = selectedID {
                        await store.loadSheet(path: path)
                    }
                } else if filter.isDocumentBacked {
                    await store.loadWiki(kind: filter.wikiKind)
                } else if filter == .today {
                    await loadTodayHubData()
                }
            }
            if selectedID == nil && !filter.isDocumentBacked
                && filter != .sheets && !filter.isPlaceholder {
                selectedID = filter == .today ? Self.todayHubID : filteredEntries.first?.id
            }
        }
        .onChange(of: filter) { _ in
            selectedOriginFilter = ""
            let preservedID = pendingSelectionID
            pendingSelectionID = nil
            if filter == .sheets {
                brainClient.liveDocBridge.sendClearContext()
                brainClient.liveSheetBridge.sendClearContext()
                selectedWikiTag = ""
                expandedNeighborSections.removeAll()
                pitfallItem = nil
                wikiSourceMode = false
                selectedID = preservedID
                Task {
                    await store.loadSheetIndex()
                    if selectedID == nil
                        || !store.sheetSummaries.contains(where: { $0.path == selectedID }) {
                        selectedID = store.sheetSummaries.first?.path
                    }
                    if let path = selectedID {
                        await store.loadSheet(path: path)
                    } else {
                        store.clearSheet()
                    }
                }
            } else if filter.isDocumentBacked {
                brainClient.liveSheetBridge.sendClearContext()
                store.clearSheet()
                selectedID = preservedID
                selectedWikiTag = ""
                expandedNeighborSections.removeAll()
                pitfallItem = nil
                wikiSourceMode = false
                Task { await store.loadWiki(kind: filter.wikiKind) }
            } else {
                brainClient.liveDocBridge.sendClearContext()
                brainClient.liveSheetBridge.sendClearContext()
                store.clearSheet()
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
            if filter == .sheets {
                if let selectedID,
                   filteredSheetSummaries.contains(where: { $0.path == selectedID }) {
                    return
                }
                selectedID = filteredSheetSummaries.first?.path
                if let path = selectedID {
                    Task { await store.loadSheet(path: path) }
                } else {
                    store.clearSheet()
                }
            } else if filter.isDocumentBacked {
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
        .onReceive(brainClient.liveSheetBridge.$pendingOpenRequest.compactMap { $0 }) { req in
            handleSheetOpenRequest(req)
        }
        .onDisappear {
            brainClient.liveDocBridge.sendClearContext()
            brainClient.liveSheetBridge.sendClearContext()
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

    func navigate(to targetFilter: WorkspaceFilter, selecting id: String) {
        if filter != targetFilter {
            pendingSelectionID = id
            filter = targetFilter
        }
        selectedID = id
    }

    func handleSheetOpenRequest(_ req: SheetOpenRequest) {
        brainClient.liveSheetBridge.pendingOpenRequest = nil
        navigate(to: .sheets, selecting: req.sheetPath)
        Task {
            if store.sheetSummaries.isEmpty {
                await store.loadSheetIndex()
            }
            selectedID = req.sheetPath
            await store.loadSheet(path: req.sheetPath)
            if !req.focusRowId.isEmpty {
                try? await Task.sleep(nanoseconds: 250_000_000)
                brainClient.liveSheetBridge.focusRow(req.focusRowId)
            }
        }
    }

    func handleLiveDocOpenRequest(_ req: LiveDocOpenRequest) {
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

    // MARK: Detail

    @ViewBuilder
    var detail: some View {
        if filter == .sheets {
            sheetDetailView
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


    var detailNeedsTrafficLightClearance: Bool {
        isSidebarCollapsed && (isListCollapsed || filter.isPlaceholder)
    }

    var sidebarRestoreButton: some View {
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
    var focusModeToggleButton: some View {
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


    // MARK: Filtering

    var allThreads: [WorkspaceThread] {
        WorkspaceThread.group(store.items.filter { $0.kind == .answer })
    }

    var allEntries: [WorkspaceEntry] {
        let threads = allThreads.map(WorkspaceEntry.thread)
        let others = store.items
            .filter { $0.kind != .answer }
            .map(WorkspaceEntry.item)
        return (threads + others).sorted { $0.updatedAt > $1.updatedAt }
    }

    func entries(for filter: WorkspaceFilter) -> [WorkspaceEntry] {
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

    var filteredEntries: [WorkspaceEntry] {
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

    struct TimelineDay: Identifiable {
        let day: Date
        let entries: [WorkspaceEntry]
        var id: Date { day }
    }

    var groupedEntries: [TimelineDay] {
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

    func dayLabel(_ day: Date) -> String {
        let calendar = Calendar.current
        if calendar.isDateInToday(day) { return "今天" }
        if calendar.isDateInYesterday(day) { return "昨天" }
        let formatter = DateFormatter()
        formatter.dateFormat = "MM月dd日"
        return formatter.string(from: day)
    }

    func timeLabel(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "HH:mm"
        return formatter.string(from: date)
    }

    func dateLabel(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "MM-dd HH:mm"
        return formatter.string(from: date)
    }

}
