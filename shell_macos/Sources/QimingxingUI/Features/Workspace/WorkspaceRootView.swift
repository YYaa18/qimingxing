import AppKit
import Combine
import EventKit
import SwiftUI
import UniformTypeIdentifiers

// MARK: - View

enum WorkspaceFilter: String, CaseIterable, Identifiable {
    // 用户工作区
    case veins = "脉络"
    case docs = "文档"
    case sheets = "表格"
    case artifacts = "产物"
    // AI 沉淀
    case today = "今天"
    case conversations = "对话"
    case tasks = "任务"
    case workers = "专职助手"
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

    /// Docs, Sheets, Conversations, and Artifacts all use the spacious 2-column Netdisk virtual folder browser.
    var usesDriveBrowser: Bool {
        self != .today && self != .workers && self != .veins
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

    /// Primary spaces displayed in the Herdr Graphite sidebar.
    static let primarySidebarSpaces: [WorkspaceFilter] = [
        .today, .veins, .docs, .sheets, .conversations, .artifacts, .workers
    ]

    /// Maps sub-tab filters back to their parent primary sidebar space.
    var primarySpace: WorkspaceFilter {
        switch self {
        case .today: return .today
        case .veins: return .veins
        case .docs, .journal, .topics: return .docs
        case .sheets: return .sheets
        case .conversations, .tasks: return .conversations
        case .artifacts, .sources: return .artifacts
        case .workers: return .workers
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
        case .veins: return "point.3.connected.trianglepath.dotted"
        case .docs: return "doc.text"
        case .sheets: return "tablecells"
        case .artifacts: return "doc.richtext"
        case .today: return "sun.max"
        case .conversations: return "bubble.left.and.bubble.right"
        case .tasks: return "clock"
        case .workers: return "cpu.fill"
        case .journal: return "calendar"
        case .topics: return "books.vertical"
        case .sources: return "link"
        }
    }

    var accentColor: Color {
        switch primarySpace {
        case .today: return QMXTheme.spaceToday
        case .veins: return QMXTheme.spaceVeins
        case .docs: return QMXTheme.spaceDocs
        case .sheets: return QMXTheme.spaceSheets
        case .conversations: return QMXTheme.spaceConversations
        case .artifacts: return QMXTheme.spaceArtifacts
        case .workers: return QMXTheme.accent
        default: return QMXTheme.accent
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
    @AppStorage("qmx.workspace.sidebarWidth.v3") var storedSidebarWidth: Double = Double(QMXTheme.sidebarWidth)
    @State var sidebarDragStartWidth: CGFloat? = nil
    @State var isHoveringSidebarResize = false
    @Environment(\.accessibilityReduceMotion) var reduceMotion
    @StateObject var sidebarState: WorkspaceSidebarState
    @State var isListCollapsed = false
    @State var showNeighborsDrawer = false
    @State var expandedTurnIDs: Set<String> = []
    @State var expandedTurnSourcesIDs: Set<String> = []
    @State var showEarlierIndexThreadID: String? = nil
    @State var showAllEarlierTurnsThreadID: String? = nil
    @State var threadFollowUpText = ""
    @State var threadAttachments: [StagedAttachment] = []
    @State var threadContextRefs: [QuickEntryContextRef] = []
    @State var threadSelectedSkillIDs: [String] = []
    @State var isSyncingThreadDraft = false
    @State var pendingAnchorTurnID: String? = nil
    @State var threadScrollState = StickyBottomScrollState()
    @State var turnRatings: [String: String] = [:]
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
    @State var quickJumpFocusOrigin: WorkspaceModalFocusOrigin?
    @State var quickJumpSearchFocusToken = UUID()
    @State var narrowSidebarFocus: WorkspaceSidebarFocusTarget?
    @State var workspaceKeyMonitor: Any? = nil
    @State var openTabs: [WorkspaceTab] = []
    @State var hoveredTabID: String? = nil
    @State var draggingTabID: String? = nil
    @State var draggingTabOffsetX: CGFloat = 0
    @State var tabSwitchForward: Bool = true
    @State var todayEvents: [TodayCalendarEvent] = []
    @State var calendarAuthorized = false
    @State var recentDocs: [WikiPageSummary] = []
    @StateObject var folderStore = VirtualFolderStore.shared
    @State var showDriveBrowser = true
    @State var currentDocsFolderID: String? = nil
    @State var currentSheetsFolderID: String? = nil
    @State var currentConversationsFolderID: String? = nil
    @State var currentArtifactsFolderID: String? = nil
    @State var selectedBrowserItemPath: String? = nil
    @State var selectedBrowserItemPaths: Set<String> = []
    @State var hoveredDriveItemID: String? = nil
    @State var hoveredSidebarItemID: String? = nil
    @AppStorage("qmx.workspace.seenAgentTaskIDs") var seenAgentTaskIDsRaw: String = ""
    @State var marqueeStartPoint: CGPoint? = nil
    @State var marqueeCurrentPoint: CGPoint? = nil
    @State var driveCardFrames: [String: CGRect] = [:]
    @State var driveSearchState = WorkspaceDriveSearchState()
    @State var driveSortMode: DriveSortMode = .updatedDesc
    @State var driveListPage: Int = 1
    @State var drivePageForward: Bool = true
    @AppStorage("qmx.workspace.driveViewMode") var driveViewModeRaw: String = DriveViewMode.grid.rawValue
    @State var showNewFolderPopover = false
    @State var newFolderName = ""
    @State var newFolderColor: FolderColorToken = .blue
    @State var renamingFolder: VirtualFolder? = nil
    @State var renameFolderText = ""
    @State var dropTargetFolderID: String? = nil
    @State var showTrashSheet = false
    @State var trashItems: [BrainClient.WorkspaceTrashItem] = []
    @State var trashLoading = false
    @State var trashMessage = ""
    @State var navBackStack: [WorkspaceRoute] = []
    @State var navForwardStack: [WorkspaceRoute] = []
    @State var lastRecordedRoute: WorkspaceRoute? = nil
    @State var isApplyingNavHistory = false
    @State var activeWorkerRoute: String? = nil
    @State var activeVeinMapID: String? = nil
    @StateObject var veinsStore: VeinsStore
    @State var isEditingWikiTitle = false
    @State var wikiTitleDraft = ""
    @FocusState var isWikiTitleFocused: Bool
    @State var isEditingSheetTitle = false
    @State var sheetTitleDraft = ""
    @FocusState var isSheetTitleFocused: Bool
    @State var isSheetAIDrawerOpen = false
    @State var sheetPreviewDocPath: String? = nil
    @State var sheetTaskPollTask: Task<Void, Never>? = nil
    @AppStorage("qmx.sheet.aiDrawerWidth") var sheetAIDrawerWidth: Double = 380
    @State var sheetAIChatText = ""
    @State var sheetAIAttachments: [StagedAttachment] = []
    @State var sheetAIContextRefs: [QuickEntryContextRef] = []
    @State var sheetAISelectedSkillIDs: [String] = []
    @State var sheetAITurnIDs: [String] = []
    @State var sheetAIPendingRefreshTurnID: String? = nil
    @State var sheetAIPendingProposals: [[String: Any]] = []
    @State var sheetAIDrawerBoundPath: String = ""
    @FocusState var isSearchFocused: Bool
    @Namespace var driveToolbarNamespace
    @Namespace var tabBarNamespace

    var isNarrowSidebarModalVisible: Bool {
        sidebarState.isNarrow && sidebarState.isNarrowDrawerOpen
    }

    var workspaceBackgroundLocked: Bool {
        isNarrowSidebarModalVisible || showQuickJump || showShortcutCheatSheet
    }

    struct WorkspaceRoute: Equatable {
        let filter: WorkspaceFilter
        let selectedID: String?
        let showDriveBrowser: Bool
        let folderID: String?
        let workerRoute: String?
        let veinMapID: String?
    }

    struct WorkspaceTab: Identifiable, Equatable {
        let id: String
        let filter: WorkspaceFilter
        let selectionID: String
        var title: String
        let icon: String
        var isPrivate: Bool = false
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

    var isSidebarCollapsed: Bool {
        get { sidebarState.isCollapsed || sidebarState.isNarrow }
        set { sidebarState.setCollapsed(newValue) }
    }

    init(
        store: WorkspaceStore,
        brainClient: BrainClient,
        initialFilter: WorkspaceFilter = .today,
        previewSidebarCollapsed: Bool = false,
        sidebarState: WorkspaceSidebarState? = nil
    ) {
        self.store = store
        self.brainClient = brainClient
        _filter = State(initialValue: initialFilter)
        _sidebarState = StateObject(wrappedValue: sidebarState ?? WorkspaceSidebarState(isCollapsed: previewSidebarCollapsed))
        _veinsStore = StateObject(wrappedValue: VeinsStore(brainClient: brainClient))
    }

    var body: some View {
        HStack(spacing: 0) {
            if !isSidebarCollapsed {
                filterSidebar
                    .padding(.leading, 8)
                    .padding(.top, 4)
                    .padding(.bottom, 8)
                    .ignoresSafeArea(.container, edges: .top)
                    .transition(QMXMotion.drawerTransition(edge: .leading, reduceMotion: reduceMotion))
                sidebarResizeHandle
                    .padding(.vertical, 10)
            }
            let rightPaneShape = RoundedRectangle(cornerRadius: 14, style: .continuous)
            let showsTimeline = !isListCollapsed && !filter.usesDriveBrowser && !filter.isPlaceholder && filter != .workers && filter != .today && filter != .veins
            let showsTabBar = !currentSpaceTabs.isEmpty || (filter.usesDriveBrowser && !showDriveBrowser)
            let collapsedClearance: CGFloat = isSidebarCollapsed ? sidebarState.collapsedLeadingClearance : 0
            HStack(spacing: 0) {
                if showsTimeline {
                    timelineColumn
                        .environment(\.qmxTopLeadingClearance, collapsedClearance)
                        .transition(QMXMotion.drawerTransition(edge: .leading, reduceMotion: reduceMotion))
                    Divider().opacity(0.6)
                }
                VStack(spacing: 0) {
                    if showsTabBar {
                        workspaceTabBar
                            .environment(\.qmxTopLeadingClearance, showsTimeline ? 0 : collapsedClearance)
                            .fixedSize(horizontal: false, vertical: true)
                            .layoutPriority(2)
                            .zIndex(10)
                    }
                    ZStack {
                        detail
                            .environment(\.qmxTopLeadingClearance, (showsTimeline || showsTabBar) ? 0 : collapsedClearance)
                            .id(activeTabContentTransitionKey)
                            .transition(tabContentTransition)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .clipped()
                    .animation(
                        QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion),
                        value: activeTabContentTransitionKey
                    )
                }
                .background(QMXTheme.surface)
            }
            .clipShape(rightPaneShape)
            .overlay(
                rightPaneShape
                    .strokeBorder(QMXTheme.floatingSidebarBorder, lineWidth: 0.75)
            )
            .shadow(color: QMXTheme.cardShadow.opacity(0.55), radius: 8, y: 2)
            .padding(.leading, isSidebarCollapsed ? 8 : 6)
            .padding(.top, 4)
            .padding(.trailing, 8)
            .padding(.bottom, 8)
            .ignoresSafeArea(.container, edges: .top)
        }
        .environment(\.qmxBackgroundInputLocked, workspaceBackgroundLocked)
        .disabled(workspaceBackgroundLocked)
        .allowsHitTesting(!workspaceBackgroundLocked)
        .accessibilityHidden(workspaceBackgroundLocked)
        .animation(
            QMXMotion.animation(isSidebarCollapsed ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion),
            value: isSidebarCollapsed
        )
        .animation(
            QMXMotion.animation(isListCollapsed ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion),
            value: isListCollapsed
        )
        .frame(minWidth: 820, minHeight: 540)
        .background(QMXTheme.surface.ignoresSafeArea())
        .overlay {
            if isNarrowSidebarModalVisible {
                narrowSidebarOverlay
                    .disabled(showQuickJump || showShortcutCheatSheet)
                    .accessibilityHidden(showQuickJump || showShortcutCheatSheet)
            }
        }
        .animation(
            QMXMotion.animation(sidebarState.isNarrowDrawerOpen ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion),
            value: sidebarState.isNarrowDrawerOpen
        )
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
            consumePendingTaskOpenRequest()
            if let request = brainClient.liveSheetBridge.pendingOpenRequest {
                handleSheetOpenRequest(request)
            }
            Task {
                await brainClient.refreshWorkerCount()
                await store.loadWikiCounts()
                await veinsStore.loadMaps()
                if filter == .sheets {
                    await store.loadSheetIndex()
                    if let path = selectedID, !path.isEmpty {
                        showDriveBrowser = false
                        await store.loadSheet(path: path)
                    } else {
                        showDriveBrowser = true
                    }
                } else if filter.isDocumentBacked {
                    await store.loadWiki(kind: filter.wikiKind)
                    if filter.usesDriveBrowser {
                        showDriveBrowser = (selectedID == nil)
                    }
                } else if filter == .today {
                    await loadTodayHubData()
                }
            }
            consumePendingWorkspaceHandoff()
            if selectedID == nil && !filter.isDocumentBacked
                && filter != .sheets && !filter.isPlaceholder {
                if filter == .today {
                    selectedID = Self.todayHubID
                } else if filter.usesDriveBrowser {
                    showDriveBrowser = true
                } else {
                    selectedID = filteredEntries.first?.id
                }
            }
            lastRecordedRoute = currentWorkspaceRoute
        }
        .onChange(of: currentWorkspaceRoute) { newRoute in
            recordWorkspaceRouteTransition(newRoute)
        }
        .onChange(of: filter) { _ in
            if filter == .journal || filter == .topics {
                currentDocsFolderID = nil
                search = ""
            }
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
                showDriveBrowser = (preservedID == nil)
                Task {
                    await store.loadSheetIndex()
                    if let path = preservedID, !path.isEmpty {
                        await store.loadSheet(path: path)
                    }
                }
            } else if filter.isDocumentBacked {
                brainClient.liveSheetBridge.sendClearContext()
                store.clearSheet()
                selectedID = preservedID
                if filter.usesDriveBrowser {
                    showDriveBrowser = (preservedID == nil)
                }
                selectedWikiTag = ""
                expandedNeighborSections.removeAll()
                pitfallItem = nil
                wikiSourceMode = false
                Task {
                    await store.loadWiki(kind: filter.wikiKind)
                    if let path = preservedID, !path.isEmpty {
                        await store.openWikiPage(path)
                    }
                }
            } else {
                brainClient.liveDocBridge.sendClearContext()
                brainClient.liveSheetBridge.sendClearContext()
                store.clearSheet()
                if let preservedID {
                    selectedID = preservedID
                    if filter.usesDriveBrowser {
                        showDriveBrowser = false
                    }
                    if filter == .today {
                        Task { await loadTodayHubData() }
                    }
                } else if filter == .today {
                    selectedID = Self.todayHubID
                    Task { await loadTodayHubData() }
                } else if filter.usesDriveBrowser {
                    selectedID = nil
                    showDriveBrowser = true
                } else {
                    selectedID = filter.isPlaceholder ? nil : filteredEntries.first?.id
                }
            }
        }
        .onChange(of: store.pendingTaskOpenRequest) { _ in
            consumePendingTaskOpenRequest()
        }
        .onChange(of: store.pendingWorkspaceHandoff) { _ in
            consumePendingWorkspaceHandoff()
        }
        .onChange(of: selectedID) { newID in
            if filter == .conversations, !showDriveBrowser, let newID, !newID.isEmpty {
                store.activateBrainThread(newID)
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
            isEditingWikiTitle = false
            syncActiveTab()
        }
        .onChange(of: store.wikiPage?.title) { _ in
            syncActiveTab()
        }
        .onChange(of: store.wikiPage?.isPrivate) { _ in
            syncActiveTab()
        }
        .onChange(of: store.sheetPayload?["sheet_path"] as? String) { _ in
            isEditingSheetTitle = false
            syncActiveTab()
        }
        .onChange(of: store.sheetPayload?["title"] as? String) { _ in
            syncActiveTab()
        }
        .onChange(of: isNarrowSidebarModalVisible) { opened in
            updateNarrowSidebarFocus(opened: opened)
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
            quickJumpFocusOrigin = nil
            sidebarState.narrowFocusOrigin = nil
            brainClient.liveDocBridge.sendClearContext()
            brainClient.liveSheetBridge.sendClearContext()
        }
        .sheet(isPresented: $showTrashSheet) {
            workspaceTrashSheet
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
                        folderStore.removeItemMetadata(path)
                        openTabs.removeAll { $0.selectionID == path }
                        if currentSpaceTabs.isEmpty && filter.usesDriveBrowser {
                            selectedID = nil
                            showDriveBrowser = true
                            brainClient.liveDocBridge.sendClearContext()
                        } else if let nextPath = store.wikiPage?.path {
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
        if filter.usesDriveBrowser && showDriveBrowser {
            return
        }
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
            if filter.isDocumentBacked {
                if let page = store.wikiPage,
                   (selectedID == nil || selectedID == page.path) {
                    return WorkspaceTab(
                        id: "wiki:\(page.path)",
                        filter: filter,
                        selectionID: page.path,
                        title: page.title.isEmpty ? page.path : page.title,
                        icon: filter.icon,
                        isPrivate: page.isPrivate
                    )
                }
                if let path = selectedID, !path.isEmpty {
                    let summary = store.wikiPages.first(where: { $0.path == path })
                    let existing = openTabs.first(where: { $0.id == "wiki:\(path)" })
                    let title = summary?.title ?? existing?.title ?? path
                    return WorkspaceTab(
                        id: "wiki:\(path)",
                        filter: filter,
                        selectionID: path,
                        title: title.isEmpty ? path : title,
                        icon: filter.icon,
                        isPrivate: summary?.isPrivate ?? existing?.isPrivate ?? false
                    )
                }
                return nil
            }
            if let selectedID, selectedID != Self.todayHubID,
               let entry = filteredEntries.first(where: { $0.id == selectedID })
                   ?? allEntries.first(where: { $0.id == selectedID }) {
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
            let space = tab.filter.primarySpace
            let spaceTabs = openTabs.filter { $0.filter.primarySpace == space }
            if spaceTabs.count > 8 {
                let overflowIDs = Set(spaceTabs.prefix(spaceTabs.count - 8).map(\.id))
                openTabs.removeAll { overflowIDs.contains($0.id) }
            }
        }
    }

    var currentSpaceTabs: [WorkspaceTab] {
        let space = filter.primarySpace
        return openTabs.filter { $0.filter.primarySpace == space }
    }

    var driveLibraryTabTitle: String {
        switch filter.primarySpace {
        case .docs: return "文档库"
        case .sheets: return "表格库"
        case .conversations: return "对话库"
        case .artifacts: return "产物库"
        default: return "文件库"
        }
    }

    var activeTabID: String? {
        if filter.usesDriveBrowser && showDriveBrowser {
            return nil
        }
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

    var activeTabOrderIndex: Int {
        if filter.usesDriveBrowser && showDriveBrowser {
            return -1
        }
        if let activeID = activeTabID,
           let idx = currentSpaceTabs.firstIndex(where: { $0.id == activeID }) {
            return idx
        }
        return 0
    }

    var activeTabContentTransitionKey: String {
        if filter.usesDriveBrowser && showDriveBrowser {
            return "drive:\(filter.primarySpace.rawValue)"
        }
        // Keep WKWebView-backed Live Doc & Smart Sheet surfaces mounted across same-space tab
        // switches so switching tabs updates content in-place instead of destroying & recreating
        // overlapping WKWebViews during the opacity transition.
        if filter == .sheets {
            return "surface:live-sheet"
        }
        if filter.isDocumentBacked && store.wikiPage != nil {
            return "surface:live-doc"
        }
        if let activeID = activeTabID {
            return "tab:\(activeID)"
        }
        return "space:\(filter.primarySpace.rawValue)|\(selectedID ?? "")"
    }

    var tabContentTransition: AnyTransition {
        .opacity
    }

    func activateTab(_ tab: WorkspaceTab) {
        if filter.isDocumentBacked, !showDriveBrowser,
           !(tab.filter.isDocumentBacked && tab.selectionID == store.wikiPage?.path) {
            brainClient.liveDocBridge.flushSave()
        }
        let currentIdx = activeTabOrderIndex
        let targetIdx = currentSpaceTabs.firstIndex(where: { $0.id == tab.id }) ?? (currentIdx + 1)
        tabSwitchForward = targetIdx >= currentIdx
        draggingTabID = nil
        draggingTabOffsetX = 0
        withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
            showDriveBrowser = false
            navigate(to: tab.filter, selecting: tab.selectionID)
        }
        if tab.filter == .sheets {
            Task { await store.loadSheet(path: tab.selectionID) }
        } else if tab.filter.isDocumentBacked {
            Task { await store.openWikiPage(tab.selectionID) }
        }
    }

    func closeTab(_ tab: WorkspaceTab) {
        let wasActive = activeTabID == tab.id
        let space = tab.filter.primarySpace
        if hoveredTabID == tab.id {
            hoveredTabID = nil
        }
        if draggingTabID == tab.id {
            draggingTabID = nil
            draggingTabOffsetX = 0
        }
        withAnimation(QMXMotion.animation(.qmxSnap, reduceMotion: reduceMotion)) {
            openTabs.removeAll { $0.id == tab.id }
        }
        store.removeDraftThread(id: tab.selectionID)
        if wasActive {
            tabSwitchForward = false
            if let fallback = openTabs.last(where: { $0.filter.primarySpace == space }) {
                activateTab(fallback)
            } else if filter.usesDriveBrowser {
                withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                    selectedID = nil
                    showDriveBrowser = true
                }
            }
        }
    }

    enum TabExecutionState {
        case idle
        case running
        case needsAttention
    }

    func tabExecutionState(_ tab: WorkspaceTab) -> TabExecutionState {
        guard tab.id.hasPrefix("entry:") else { return .idle }
        let targetID = tab.selectionID
        if let thread = allThreads.first(where: { $0.id == targetID }) {
            if thread.isStreaming {
                return .running
            }
            if brainClient.isGenerating, let last = thread.turns.last, last.status == "waiting", !WorkspaceThread.isStaleWaiting(last) {
                return .running
            }
            return .idle
        }
        if let item = store.items.first(where: { $0.id == targetID && $0.kind == .task }) {
            switch item.status {
            case "running", "queued", "planning", "verifying":
                return .running
            case "waiting_input", "waiting_approval":
                return .needsAttention
            default:
                return .idle
            }
        }
        return .idle
    }

    func startNewWorkspaceConversation() {
        let draft = store.startNewBrainThread()
        isSyncingThreadDraft = true
        threadFollowUpText = ""
        threadAttachments = []
        threadContextRefs = []
        threadSelectedSkillIDs = []
        isSyncingThreadDraft = false
        showThreadRefPopover = false
        showDriveBrowser = false
        threadScrollState.forceAnchorToBottom()
        navigate(to: .conversations, selecting: draft.id)
        syncActiveTab()
    }

    func closeOtherTabs(keeping tab: WorkspaceTab) {
        let space = tab.filter.primarySpace
        openTabs.removeAll { $0.filter.primarySpace == space && $0.id != tab.id }
        if activeTabID != tab.id {
            activateTab(tab)
        }
    }

    func closeTabsToRight(of tab: WorkspaceTab) {
        let spaceTabs = openTabs.filter { $0.filter.primarySpace == tab.filter.primarySpace }
        guard let idx = spaceTabs.firstIndex(where: { $0.id == tab.id }) else { return }
        let removedIDs = Set(spaceTabs.suffix(from: idx + 1).map(\.id))
        guard !removedIDs.isEmpty else { return }
        openTabs.removeAll { removedIDs.contains($0.id) }
        if let activeID = activeTabID, removedIDs.contains(activeID) {
            activateTab(tab)
        }
    }

    func closeAllTabs() {
        let space = filter.primarySpace
        openTabs.removeAll { $0.filter.primarySpace == space }
        hoveredTabID = nil
        draggingTabID = nil
        if filter.usesDriveBrowser {
            selectedID = nil
            showDriveBrowser = true
        }
    }

    func moveTab(sourceID: String, toTargetID targetID: String) {
        guard sourceID != targetID,
              let fromIndex = openTabs.firstIndex(where: { $0.id == sourceID }),
              let toIndex = openTabs.firstIndex(where: { $0.id == targetID }),
              openTabs[fromIndex].filter.primarySpace == openTabs[toIndex].filter.primarySpace
        else { return }
        withAnimation(reduceMotion ? nil : .qmxSnap) {
            let moved = openTabs.remove(at: fromIndex)
            openTabs.insert(moved, at: toIndex)
        }
    }

    var currentActiveTab: WorkspaceTab? {
        let tabs = currentSpaceTabs
        if let activeID = activeTabID,
           let matched = tabs.first(where: { $0.id == activeID }) {
            return matched
        }
        return tabs.last
    }

    @ViewBuilder
    private func attachedActiveTabBackground(accent: Color, isDriveCanvas: Bool) -> some View {
        let shape = AttachedTabShape(cornerRadius: 9)
        ZStack(alignment: .top) {
            if isDriveCanvas {
                shape.fill(QMXTheme.driveCanvasBed)
                shape.fill(
                    LinearGradient(
                        colors: [accent.opacity(0.16), accent.opacity(0.10)],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                )
            } else {
                shape.fill(QMXTheme.surface)
            }

            // Soft downward top-edge semantic glow
            shape.fill(
                LinearGradient(
                    colors: [accent.opacity(0.13), Color.clear],
                    startPoint: .top,
                    endPoint: UnitPoint(x: 0.5, y: 0.45)
                )
            )

            // Crisp hairline semantic highlight along the top edge only
            Capsule(style: .continuous)
                .fill(
                    LinearGradient(
                        colors: [accent.opacity(0.15), accent, accent.opacity(0.15)],
                        startPoint: .leading,
                        endPoint: .trailing
                    )
                )
                .frame(height: 2)
                .padding(.horizontal, 10)
                .padding(.top, 0.5)
        }
        .overlay(
            AttachedTabBorderShape(cornerRadius: 9)
                .stroke(QMXTheme.tabAttachedBorder, lineWidth: 0.75)
        )
    }

    var workspaceTabBar: some View {
        let spaceTabs = currentSpaceTabs
        let isDriveCanvas = filter.usesDriveBrowser && showDriveBrowser

        return HStack(alignment: .bottom, spacing: 4) {
            if filter.usesDriveBrowser {
                let libHovered = hoveredTabID == "__library__"
                let libAccent = filter.primarySpace.accentColor
                Button {
                    guard !showDriveBrowser else { return }
                    tabSwitchForward = false
                    draggingTabID = nil
                    draggingTabOffsetX = 0
                    withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                        showDriveBrowser = true
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: filter.primarySpace.icon)
                            .font(.system(size: 11.5, weight: showDriveBrowser ? .semibold : .medium))
                            .foregroundStyle(libAccent.opacity(showDriveBrowser ? 1.0 : (libHovered ? 0.92 : 0.72)))
                        Text(driveLibraryTabTitle)
                            .font(.system(size: 12.5, weight: showDriveBrowser ? .semibold : .medium))
                            .foregroundStyle(showDriveBrowser || libHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                    }
                    .padding(.horizontal, 12)
                    .frame(height: showDriveBrowser ? 34 : 28)
                    .background {
                        if showDriveBrowser {
                            attachedActiveTabBackground(accent: libAccent, isDriveCanvas: true)
                        } else if libHovered {
                            RoundedRectangle(cornerRadius: 7, style: .continuous)
                                .fill(QMXTheme.tabHoverFill)
                        }
                    }
                    .padding(.bottom, showDriveBrowser ? 0 : 4)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .zIndex(showDriveBrowser ? 2 : 0)
                .onHover { inside in
                    hoveredTabID = inside ? "__library__" : (hoveredTabID == "__library__" ? nil : hoveredTabID)
                }
                .qmxTopBarLeadingClearance(base: 10)
                .help("返回\(driveLibraryTabTitle)")

                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(width: 1, height: 15)
                    .padding(.bottom, 10)
                    .padding(.horizontal, 2)
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .bottom, spacing: 4) {
                    ForEach(Array(spaceTabs.enumerated()), id: \.element.id) { idx, tab in
                        let isActive = activeTabID == tab.id
                        let isHovered = hoveredTabID == tab.id
                        let isDragging = draggingTabID == tab.id
                        let tabAccent = tab.filter.accentColor
                        let execState = tabExecutionState(tab)
                        HStack(spacing: 6) {
                            Button {
                                activateTab(tab)
                            } label: {
                                HStack(spacing: 6) {
                                    Image(systemName: tab.icon)
                                        .font(.system(size: 11.5, weight: isActive ? .semibold : .medium))
                                        .foregroundStyle(tabAccent.opacity(isActive ? 1.0 : (isHovered ? 0.92 : 0.70)))
                                    Text(tab.title)
                                        .font(.system(size: 12.5, weight: isActive ? .semibold : .medium))
                                        .foregroundStyle(isActive || isHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                        .lineLimit(1)
                                        .frame(maxWidth: 152, alignment: .leading)
                                    if tab.isPrivate {
                                        Image(systemName: "lock.fill")
                                            .font(.system(size: 9.5, weight: .semibold))
                                            .foregroundStyle(QMXTheme.warning)
                                            .help("私密文档（不参与 AI 自动召回）")
                                    }
                                    if execState == .running {
                                        QMXRingSpinner(size: 11, lineWidth: 1.75, color: QMXTheme.accent)
                                            .help("正在执行中")
                                    } else if execState == .needsAttention {
                                        Circle()
                                            .fill(QMXTheme.warning)
                                            .frame(width: 6.5, height: 6.5)
                                            .help("等待你的确认")
                                    }
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .simultaneousGesture(
                                DragGesture(minimumDistance: 8)
                                    .onChanged { value in
                                        if draggingTabID == nil {
                                            draggingTabID = tab.id
                                        }
                                        guard draggingTabID == tab.id else { return }
                                        // Lock strictly to horizontal X-axis only (zero vertical movement)
                                        let dx = value.translation.width
                                        draggingTabOffsetX = dx
                                        let threshold: CGFloat = 58
                                        let currentTabs = currentSpaceTabs
                                        guard let curIdx = currentTabs.firstIndex(where: { $0.id == tab.id }) else { return }
                                        if dx > threshold, curIdx < currentTabs.count - 1 {
                                            moveTab(sourceID: tab.id, toTargetID: currentTabs[curIdx + 1].id)
                                            draggingTabOffsetX = 0
                                        } else if dx < -threshold, curIdx > 0 {
                                            moveTab(sourceID: tab.id, toTargetID: currentTabs[curIdx - 1].id)
                                            draggingTabOffsetX = 0
                                        }
                                    }
                                    .onEnded { _ in
                                        withAnimation(reduceMotion ? nil : .qmxSnap) {
                                            draggingTabID = nil
                                            draggingTabOffsetX = 0
                                        }
                                    }
                            )

                            Button {
                                closeTab(tab)
                            } label: {
                                Image(systemName: "xmark")
                                    .font(.system(size: 8.5, weight: .semibold))
                                    .foregroundStyle(QMXTheme.textSecondary)
                                    .frame(width: 18, height: 18)
                                    .background(
                                        Circle()
                                            .fill(isHovered ? QMXTheme.tabHoverFill : .clear)
                                    )
                                    .contentShape(Circle())
                            }
                            .buttonStyle(.plain)
                            .opacity(isActive || isHovered ? 0.92 : 0)
                            .allowsHitTesting(isActive || isHovered)
                            .help("关闭标签页")
                        }
                        .padding(.leading, 12)
                        .padding(.trailing, 8)
                        .frame(height: isActive ? 34 : 28)
                        .background {
                            if isActive {
                                attachedActiveTabBackground(accent: tabAccent, isDriveCanvas: false)
                            } else if isHovered || isDragging {
                                RoundedRectangle(cornerRadius: 7, style: .continuous)
                                    .fill(QMXTheme.tabHoverFill)
                            }
                        }
                        .padding(.bottom, isActive ? 0 : 4)
                        .offset(x: isDragging ? draggingTabOffsetX : 0, y: 0)
                        .zIndex(isDragging ? 10 : (isActive ? 2 : 0))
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
                            .disabled(spaceTabs.count <= 1)
                            Button("关闭右侧标签页") {
                                closeTabsToRight(of: tab)
                            }
                            .disabled(idx >= spaceTabs.count - 1)
                            Divider()
                            Button("关闭全部标签页") {
                                closeAllTabs()
                            }
                        }
                    }
                }
                .frame(height: 40, alignment: .bottom)
                .padding(.trailing, 8)
                .background(HorizontalScrollLock())
            }
            .frame(height: 40)
            .clipped()
            .qmxTopBarLeadingClearance(base: 4, enabled: !filter.usesDriveBrowser)

            Spacer(minLength: 4)

            QMXDropdownButton(
                variant: .icon,
                options: [
                    QMXDropdownOption(
                        id: "new_conversation",
                        title: "新建对话",
                        icon: "bubble.left.and.bubble.right",
                        iconColor: QMXTheme.spaceConversations
                    ) {
                        startNewWorkspaceConversation()
                    },
                    QMXDropdownOption(
                        id: "new_doc",
                        title: "新建文档",
                        icon: "doc.text",
                        iconColor: QMXTheme.spaceDocs,
                        shortcut: "⌘N"
                    ) {
                        filter = .docs
                        Task { @MainActor in await createDocInCurrentFolder() }
                    },
                    QMXDropdownOption(
                        id: "new_sheet",
                        title: "新建空白表格",
                        icon: "tablecells",
                        iconColor: QMXTheme.spaceSheets
                    ) {
                        filter = .sheets
                        Task { @MainActor in await createSheetInCurrentFolder() }
                    },
                ],
                minMenuWidth: 196,
                showChevron: false,
                customTint: QMXTheme.textPrimary,
                customFill: QMXTheme.surface
            ) {
                Image(systemName: "plus")
                    .font(.system(size: 12, weight: .semibold))
                    .frame(width: 10, height: 12)
            }
            .shadow(color: QMXTheme.cardShadow.opacity(0.45), radius: 2, y: 1)
            .padding(.bottom, 6)
            .padding(.trailing, 10)
            .accessibilityLabel("新建标签页")
            .help("新建标签页（对话、文档或表格）")
        }
        .frame(height: 40, alignment: .bottom)
        .animation(
            QMXMotion.animation(.qmxSnap, reduceMotion: reduceMotion),
            value: activeTabID
        )
        .background {
            ZStack(alignment: .bottom) {
                if isDriveCanvas {
                    QMXTheme.tabRailTint
                } else {
                    QMXTheme.tabRail.opacity(0.92)
                }
                Rectangle()
                    .fill(QMXTheme.tabAttachedBorder.opacity(0.85))
                    .frame(height: 0.75)
            }
        }
    }

    func consumePendingTaskOpenRequest() {
        guard let taskId = store.pendingTaskOpenRequest else { return }
        let itemID = taskId.hasPrefix("task_") ? taskId : "task_\(taskId)"
        search = ""
        navigate(to: .tasks, selecting: itemID)
        store.pendingTaskOpenRequest = nil
    }

    func consumePendingWorkspaceHandoff() {
        guard let handoff = store.pendingWorkspaceHandoff else { return }
        store.pendingWorkspaceHandoff = nil
        let targetThreadID = ConversationThreadID.normalize(handoff.threadID)
            ?? store.ensureActiveBrainThreadID()
        if store.thread(for: targetThreadID) == nil {
            _ = store.createDraftThread(id: targetThreadID)
        }
        store.activateBrainThread(targetThreadID, notifyBrain: true)
        search = ""
        showDriveBrowser = false
        pendingAnchorTurnID = handoff.anchorTurnID
        navigate(to: .conversations, selecting: targetThreadID)
        syncActiveTab()
    }

    var currentWorkspaceRoute: WorkspaceRoute {
        let normalizedSelection: String? = (filter.usesDriveBrowser && showDriveBrowser) ? nil : selectedID
        let folder: String? = filter.usesDriveBrowser ? currentDriveFolderID : nil
        let worker: String? = filter == .workers ? activeWorkerRoute : nil
        let veinID: String? = filter == .veins ? activeVeinMapID : nil
        return WorkspaceRoute(
            filter: filter,
            selectedID: normalizedSelection,
            showDriveBrowser: filter.usesDriveBrowser ? showDriveBrowser : false,
            folderID: folder,
            workerRoute: worker,
            veinMapID: veinID
        )
    }

    var canNavigateBack: Bool {
        !navBackStack.isEmpty
    }

    var canNavigateForward: Bool {
        !navForwardStack.isEmpty
    }

    func recordWorkspaceRouteTransition(_ newRoute: WorkspaceRoute) {
        if isApplyingNavHistory {
            lastRecordedRoute = newRoute
            return
        }
        if let previous = lastRecordedRoute, previous != newRoute {
            if navBackStack.last != previous {
                navBackStack.append(previous)
                if navBackStack.count > 50 {
                    navBackStack.removeFirst(navBackStack.count - 50)
                }
            }
            navForwardStack.removeAll()
        }
        lastRecordedRoute = newRoute
    }

    func navigateBack() {
        guard let target = navBackStack.popLast() else { return }
        let current = currentWorkspaceRoute
        if navForwardStack.last != current {
            navForwardStack.append(current)
        }
        applyWorkspaceRoute(target)
    }

    func navigateForward() {
        guard let target = navForwardStack.popLast() else { return }
        let current = currentWorkspaceRoute
        if navBackStack.last != current {
            navBackStack.append(current)
        }
        applyWorkspaceRoute(target)
    }

    func applyWorkspaceRoute(_ route: WorkspaceRoute) {
        isApplyingNavHistory = true
        lastRecordedRoute = route
        let applyFolder = {
            switch route.filter.primarySpace {
            case .sheets: currentSheetsFolderID = route.folderID
            case .conversations: currentConversationsFolderID = route.folderID
            case .artifacts: currentArtifactsFolderID = route.folderID
            case .docs: currentDocsFolderID = route.folderID
            default: break
            }
        }
        applyFolder()
        if route.filter == .workers {
            activeWorkerRoute = route.workerRoute
        } else {
            activeWorkerRoute = nil
        }
        if route.filter == .veins {
            activeVeinMapID = route.veinMapID
        }

        if filter != route.filter {
            pendingSelectionID = route.showDriveBrowser ? nil : route.selectedID
            showDriveBrowser = route.showDriveBrowser
            filter = route.filter
            if route.filter == .today && route.selectedID == nil {
                selectedID = Self.todayHubID
            } else {
                selectedID = route.selectedID
            }
        } else {
            showDriveBrowser = route.showDriveBrowser
            selectedID = route.selectedID
            if !route.showDriveBrowser, let id = route.selectedID, !id.isEmpty {
                if route.filter == .sheets {
                    Task { await store.loadSheet(path: id) }
                } else if route.filter.isDocumentBacked {
                    Task { await store.openWikiPage(id) }
                }
            }
        }

        DispatchQueue.main.async {
            isApplyingNavHistory = false
            lastRecordedRoute = currentWorkspaceRoute
        }
    }

    func navigate(to targetFilter: WorkspaceFilter, selecting id: String) {
        if targetFilter.usesDriveBrowser {
            showDriveBrowser = false
        }
        if filter != targetFilter {
            pendingSelectionID = id
            filter = targetFilter
        }
        selectedID = id
    }

    func handleSheetOpenRequest(_ req: SheetOpenRequest) {
        brainClient.liveSheetBridge.pendingOpenRequest = nil
        showDriveBrowser = false
        navigate(to: .sheets, selecting: req.sheetPath)
        Task {
            if store.sheetSummaries.isEmpty {
                await store.loadSheetIndex()
            }
            selectedID = req.sheetPath
            await store.loadSheet(path: req.sheetPath)
            if !req.viewId.isEmpty {
                try? await Task.sleep(nanoseconds: 200_000_000)
                brainClient.liveSheetBridge.setView(req.viewId)
            }
            if !req.focusRowId.isEmpty {
                try? await Task.sleep(nanoseconds: 250_000_000)
                brainClient.liveSheetBridge.focusRow(req.focusRowId)
            }
        }
    }

    func handleLiveDocOpenRequest(_ req: LiveDocOpenRequest) {
        brainClient.liveDocBridge.pendingOpenRequest = nil
        brainClient.liveDocBridge.prepareForExplicitOpen()
        showDriveBrowser = false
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
        if filter == .veins {
            VeinsCenterView(
                store: veinsStore,
                brainClient: brainClient,
                externalActiveMapID: $activeVeinMapID
            )
        } else if filter == .workers {
            WorkersCenterView(
                brainClient: brainClient,
                externalWorkerRoute: $activeWorkerRoute
            )
        } else if filter.usesDriveBrowser && showDriveBrowser {
            driveBrowserView
        } else if filter == .sheets {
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
            .qmxTopBarLeadingClearance(base: 32)
            .padding(.trailing, 32)
            .padding(.vertical, 32)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }


    var detailNeedsTrafficLightClearance: Bool {
        isSidebarCollapsed && (isListCollapsed || filter.usesDriveBrowser || filter.isPlaceholder || filter == .workers || filter == .today || filter == .veins)
    }

    @ViewBuilder
    var focusModeToggleButton: some View {
        if !filter.isPlaceholder && !filter.usesDriveBrowser && filter != .today {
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
            .padding(.leading, 0)
        }
    }


    // MARK: Filtering

    var allThreads: [WorkspaceThread] {
        let grouped = WorkspaceThread.group(store.items.filter { $0.kind == .answer })
        let existingIDs = Set(grouped.map(\.id))
        let activeDrafts = store.draftThreads.filter { !existingIDs.contains($0.id) }
        return (activeDrafts + grouped).sorted { $0.updatedAt > $1.updatedAt }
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
        case .veins, .docs, .sheets, .workers, .journal, .topics, .sources:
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

/// Locks an enclosing SwiftUI `ScrollView(.horizontal)` strictly to the X axis on macOS,
/// preventing `.fullSizeContentView` titlebar safe-area insets from enabling vertical scroll/bounce.
private struct HorizontalScrollLock: NSViewRepresentable {
    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSView {
        let view = NSView(frame: .zero)
        DispatchQueue.main.async { [weak view] in
            context.coordinator.attach(from: view)
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        DispatchQueue.main.async { [weak nsView] in
            context.coordinator.attach(from: nsView)
        }
    }

    @MainActor
    final class Coordinator: NSObject {
        private weak var observedClipView: NSClipView?

        func attach(from view: NSView?) {
            guard let scrollView = view?.enclosingScrollView else { return }
            scrollView.automaticallyAdjustsContentInsets = false
            scrollView.contentInsets = NSEdgeInsetsZero
            scrollView.scrollerInsets = NSEdgeInsetsZero
            scrollView.hasVerticalScroller = false
            scrollView.verticalScrollElasticity = .none
            clampVerticalOrigin(scrollView.contentView)
            if observedClipView !== scrollView.contentView {
                if let old = observedClipView {
                    NotificationCenter.default.removeObserver(self, name: NSView.boundsDidChangeNotification, object: old)
                }
                observedClipView = scrollView.contentView
                scrollView.contentView.postsBoundsChangedNotifications = true
                NotificationCenter.default.addObserver(
                    self,
                    selector: #selector(handleBoundsChanged(_:)),
                    name: NSView.boundsDidChangeNotification,
                    object: scrollView.contentView
                )
            }
        }

        @objc private func handleBoundsChanged(_ notification: Notification) {
            guard let clipView = notification.object as? NSClipView else { return }
            clampVerticalOrigin(clipView)
        }

        private func clampVerticalOrigin(_ clipView: NSClipView) {
            let origin = clipView.bounds.origin
            if abs(origin.y) > 0.5 {
                clipView.scroll(to: NSPoint(x: origin.x, y: 0))
                clipView.enclosingScrollView?.reflectScrolledClipView(clipView)
            }
        }

        deinit {
            NotificationCenter.default.removeObserver(self)
        }
    }
}
