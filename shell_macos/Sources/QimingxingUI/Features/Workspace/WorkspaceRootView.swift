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

    /// P0-2: 5 orthogonal primary spaces displayed in the Herdr Graphite sidebar.
    static let primarySidebarSpaces: [WorkspaceFilter] = [
        .today, .docs, .sheets, .conversations, .artifacts
    ]

    /// Maps sub-tab filters back to their parent primary sidebar space.
    var primarySpace: WorkspaceFilter {
        switch self {
        case .today: return .today
        case .docs, .journal, .topics: return .docs
        case .sheets: return .sheets
        case .conversations, .tasks: return .conversations
        case .artifacts, .sources: return .artifacts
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
    @State var showShortcutCheatSheet = false
    @State var quickJumpQuery = ""
    @State var quickJumpWikiPages: [WikiPageSummary] = []
    @State var quickJumpSheetSummaries: [SheetSummary] = []
    @State var quickJumpSelectedIndex = 0
    @State var quickJumpKeyMonitor: Any? = nil
    @State var workspaceKeyMonitor: Any? = nil
    @State var openTabs: [WorkspaceTab] = []
    @State var hoveredTabID: String? = nil
    @State var todayEvents: [TodayCalendarEvent] = []
    @State var calendarAuthorized = false
    @State var recentDocs: [WikiPageSummary] = []
    @FocusState var isSearchFocused: Bool
    @FocusState var isQuickJumpFocused: Bool

    struct WorkspaceTab: Identifiable, Equatable {
        let id: String
        let filter: WorkspaceFilter
        let selectionID: String
        var title: String
        let icon: String
    }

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
            HStack(spacing: 0) {
                if !isListCollapsed && filter == .sheets {
                    sheetListColumn
                        .transition(QMXMotion.drawerTransition(edge: .leading, reduceMotion: reduceMotion))
                    Divider().opacity(0.6)
                } else if !isListCollapsed && !filter.isPlaceholder {
                    timelineColumn
                        .transition(QMXMotion.drawerTransition(edge: .leading, reduceMotion: reduceMotion))
                    Divider().opacity(0.6)
                }
                VStack(spacing: 0) {
                    if !openTabs.isEmpty {
                        workspaceTabBar
                        Rectangle()
                            .fill(QMXTheme.hairline)
                            .frame(height: 1)
                    }
                    detail
                }
                .background(QMXTheme.surface)
            }
            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(QMXTheme.canvasBorder, lineWidth: 1)
            )
            .overlay(alignment: .top) {
                Rectangle()
                    .fill(QMXTheme.canvasTopHighlight)
                    .frame(height: 1)
                    .padding(.horizontal, 10)
                    .allowsHitTesting(false)
            }
            .padding(.top, 6)
            .padding(.trailing, 6)
            .padding(.bottom, 6)
            .padding(.leading, isSidebarCollapsed ? 6 : 2)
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
            } else if showShortcutCheatSheet {
                shortcutCheatSheetOverlay
                    .transition(QMXMotion.popoverTransition(anchor: .center, reduceMotion: reduceMotion))
            }
        }
        .animation(
            QMXMotion.animation(showQuickJump ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion),
            value: showQuickJump
        )
        .animation(
            QMXMotion.animation(showShortcutCheatSheet ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion),
            value: showShortcutCheatSheet
        )
        .onAppear {
            installWorkspaceKeyMonitor()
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
        .onChange(of: selectedID) { _ in
            syncActiveTab()
        }
        .onChange(of: store.wikiPage?.path) { _ in
            syncActiveTab()
        }
        .onChange(of: store.sheetPayload?["sheet_path"] as? String) { _ in
            syncActiveTab()
        }
        .onChange(of: showQuickJump) { opened in
            if opened {
                installQuickJumpKeyMonitor()
            } else {
                removeQuickJumpKeyMonitor()
            }
        }
        .onChange(of: quickJumpQuery) { _ in
            quickJumpSelectedIndex = 0
        }
        .onDisappear {
            removeWorkspaceKeyMonitor()
            removeQuickJumpKeyMonitor()
            brainClient.liveDocBridge.sendClearContext()
            brainClient.liveSheetBridge.sendClearContext()
        }
        .alert(
            "移入回收站？",
            isPresented: Binding(
                get: { pendingDeleteDoc != nil },
                set: { if !$0 { pendingDeleteDoc = nil } }
            ),
            presenting: pendingDeleteDoc
        ) { target in
            Button("取消", role: .cancel) {
                pendingDeleteDoc = nil
            }
            Button("移入回收站", role: .destructive) {
                let path = target.path
                let kind = filter.isDocumentBacked ? filter.wikiKind : "doc"
                pendingDeleteDoc = nil
                Task {
                    let deleted = await store.deleteWikiPage(path: path, kind: kind)
                    if deleted {
                        openTabs.removeAll { $0.selectionID == path }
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
            Text("文档「\(target.title)」(\(target.path)) 将移入本地回收站 (.trash)，可随时从文件夹恢复。")
        }
    }

    // MARK: Workspace Multi-Tab Bar

    func syncActiveTab() {
        let tab: WorkspaceTab? = {
            if filter == .sheets,
               let path = selectedID,
               !path.isEmpty {
                let title = (store.sheetPayload?["title"] as? String)
                    ?? store.sheetSummaries.first(where: { $0.path == path })?.title
                    ?? path
                return WorkspaceTab(
                    id: "sheet:\(path)",
                    filter: .sheets,
                    selectionID: path,
                    title: title,
                    icon: "tablecells"
                )
            }
            if filter.isDocumentBacked,
               let page = store.wikiPage {
                return WorkspaceTab(
                    id: "wiki:\(page.path)",
                    filter: filter,
                    selectionID: page.path,
                    title: page.title.isEmpty ? page.path : page.title,
                    icon: filter.icon
                )
            }
            if let selectedID, selectedID != Self.todayHubID,
               let entry = filteredEntries.first(where: { $0.id == selectedID }) {
                return WorkspaceTab(
                    id: "entry:\(entry.id)",
                    filter: filter,
                    selectionID: entry.id,
                    title: entryTitle(entry),
                    icon: entryIcon(entry)
                )
            }
            return nil
        }()

        guard let tab else { return }
        if let idx = openTabs.firstIndex(where: { $0.id == tab.id }) {
            openTabs[idx] = tab
        } else {
            openTabs.append(tab)
            if openTabs.count > 8 {
                openTabs.removeFirst(openTabs.count - 8)
            }
        }
    }

    var activeTabID: String? {
        if filter == .sheets, let path = selectedID {
            return "sheet:\(path)"
        }
        if filter.isDocumentBacked, let path = store.wikiPage?.path {
            return "wiki:\(path)"
        }
        if let selectedID, selectedID != Self.todayHubID {
            return "entry:\(selectedID)"
        }
        return nil
    }

    func activateTab(_ tab: WorkspaceTab) {
        navigate(to: tab.filter, selecting: tab.selectionID)
        if tab.filter == .sheets {
            Task { await store.loadSheet(path: tab.selectionID) }
        } else if tab.filter.isDocumentBacked {
            Task { await store.openWikiPage(tab.selectionID) }
        }
    }

    func closeTab(_ tab: WorkspaceTab) {
        let wasActive = activeTabID == tab.id
        openTabs.removeAll { $0.id == tab.id }
        if wasActive, let fallback = openTabs.last {
            activateTab(fallback)
        }
    }

    func closeOtherTabs(keeping tab: WorkspaceTab) {
        openTabs = [tab]
        if activeTabID != tab.id {
            activateTab(tab)
        }
    }

    func closeTabsToRight(of tab: WorkspaceTab) {
        guard let idx = openTabs.firstIndex(where: { $0.id == tab.id }) else { return }
        let removedIDs = Set(openTabs.suffix(from: idx + 1).map(\.id))
        guard !removedIDs.isEmpty else { return }
        openTabs.removeAll { removedIDs.contains($0.id) }
        if let activeID = activeTabID, removedIDs.contains(activeID) {
            activateTab(tab)
        }
    }

    func closeAllTabs() {
        openTabs.removeAll()
        hoveredTabID = nil
    }

    var currentActiveTab: WorkspaceTab? {
        if let activeID = activeTabID,
           let matched = openTabs.first(where: { $0.id == activeID }) {
            return matched
        }
        return openTabs.last
    }

    var workspaceTabBar: some View {
        let activeTab = currentActiveTab
        let activeIndex = activeTab.flatMap { t in openTabs.firstIndex(where: { $0.id == t.id }) }
        let hasRightTabs = activeIndex.map { $0 < openTabs.count - 1 } ?? false

        return HStack(spacing: 4) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 4) {
                    ForEach(Array(openTabs.enumerated()), id: \.element.id) { idx, tab in
                        let isActive = activeTabID == tab.id
                        let isHovered = hoveredTabID == tab.id
                        HStack(spacing: 6) {
                            Button {
                                activateTab(tab)
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: tab.icon)
                                        .font(.system(size: 10.5))
                                        .foregroundStyle(isActive ? QMXTheme.accent : QMXTheme.textTertiary)
                                    Text(tab.title)
                                        .font(.system(size: 12, weight: isActive ? .medium : .regular))
                                        .foregroundStyle(isActive ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                        .lineLimit(1)
                                        .frame(maxWidth: 140, alignment: .leading)
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)

                            Button {
                                closeTab(tab)
                            } label: {
                                Image(systemName: "xmark")
                                    .font(.system(size: 8.5, weight: .semibold))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .frame(width: 14, height: 14)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .opacity(isActive || isHovered ? 0.85 : 0)
                            .help("关闭标签页")
                        }
                        .padding(.horizontal, 9)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(isActive ? QMXTheme.surfaceRaised : (isHovered ? QMXTheme.surfaceRaised.opacity(0.45) : .clear))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .strokeBorder(isActive ? QMXTheme.borderSubtle : .clear, lineWidth: 0.75)
                        )
                        .onHover { inside in
                            hoveredTabID = inside ? tab.id : (hoveredTabID == tab.id ? nil : hoveredTabID)
                        }
                        .contextMenu {
                            Button("关闭标签页") {
                                closeTab(tab)
                            }
                            Button("关闭其他标签页") {
                                closeOtherTabs(keeping: tab)
                            }
                            .disabled(openTabs.count <= 1)
                            Button("关闭右侧标签页") {
                                closeTabsToRight(of: tab)
                            }
                            .disabled(idx >= openTabs.count - 1)
                            Divider()
                            Button("关闭全部标签页") {
                                closeAllTabs()
                            }
                        }
                    }
                }
                .padding(.horizontal, 8)
            }

            Spacer(minLength: 4)

            Menu {
                Button("新建文档 (⌘N)") {
                    filter = .docs
                    Task { await createNewWikiDocument() }
                }
                Button("新建空白表格") {
                    filter = .sheets
                    Task { @MainActor in await createSheetDirectly() }
                }
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 24, height: 24)
                    .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .help("新建文档或表格")

            Menu {
                if let activeTab {
                    Button("关闭当前标签页 (⌘W)") {
                        closeTab(activeTab)
                    }
                    Button("关闭其他标签页") {
                        closeOtherTabs(keeping: activeTab)
                    }
                    .disabled(openTabs.count <= 1)
                    Button("关闭右侧标签页") {
                        closeTabsToRight(of: activeTab)
                    }
                    .disabled(!hasRightTabs)
                    Divider()
                }
                Button("关闭全部标签页 (⌘⇧W)") {
                    closeAllTabs()
                }
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 24, height: 24)
                    .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .help("管理与批量关闭标签页")
            .padding(.trailing, 8)
        }
        .frame(height: 36)
        .background(QMXTheme.listSurface)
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
