import AppKit
import SwiftUI

extension WorkspaceRootView {
    // MARK: Sidebar (Herdr Graphite Dark / Crisp Paper Light, 5 Orthogonal Spaces + Agents Telemetry)

    var effectiveSidebarWidth: CGFloat {
        min(max(CGFloat(storedSidebarWidth), QMXTheme.sidebarMinWidth), QMXTheme.sidebarMaxWidth)
    }

    var sidebarResizeHandle: some View {
        let active = isHoveringSidebarResize || sidebarDragStartWidth != nil
        return ZStack {
            Rectangle()
                .fill(active ? QMXTheme.accent.opacity(0.45) : Color.clear)
                .frame(width: active ? 2 : 1)
                .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: active)
            Color.clear
                .frame(width: 7)
                .contentShape(Rectangle())
                .onHover { hovering in
                    isHoveringSidebarResize = hovering
                    if hovering {
                        NSCursor.resizeLeftRight.push()
                    } else {
                        NSCursor.pop()
                    }
                }
                .gesture(
                    DragGesture(minimumDistance: 1)
                        .onChanged { value in
                            if sidebarDragStartWidth == nil {
                                sidebarDragStartWidth = effectiveSidebarWidth
                            }
                            let next = (sidebarDragStartWidth ?? effectiveSidebarWidth) + value.translation.width
                            storedSidebarWidth = Double(min(max(next, QMXTheme.sidebarMinWidth), QMXTheme.sidebarMaxWidth))
                        }
                        .onEnded { _ in
                            sidebarDragStartWidth = nil
                        }
                )
        }
        .frame(width: 1)
    }

    private func isAgentTaskRunning(_ status: String) -> Bool {
        status == "running" || status == "queued" || status == "planning" || status == "verifying" || status == "waiting"
    }

    private func isAgentTaskNeedsAttention(_ status: String) -> Bool {
        status == "waiting_input" || status == "waiting_approval"
    }

    var recentAgentTasks: [WorkspaceItem] {
        Array(
            store.items
                .filter { $0.kind == .task }
                .sorted { lhs, rhs in
                    let lhsActive = isAgentTaskRunning(lhs.status) || isAgentTaskNeedsAttention(lhs.status)
                    let rhsActive = isAgentTaskRunning(rhs.status) || isAgentTaskNeedsAttention(rhs.status)
                    if lhsActive != rhsActive { return lhsActive }
                    return lhs.updatedAt > rhs.updatedAt
                }
                .prefix(4)
        )
    }

    var runningAgentCount: Int {
        store.items.filter {
            $0.kind == .task && isAgentTaskRunning($0.status)
        }.count
    }

    var filterSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Top Brand Header (aligned with traffic light clearance)
            HStack(spacing: 7) {
                MorningStarMark(size: 20, color: QMXTheme.textPrimary)
                Text("启明星")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button {
                    Task { await openQuickJump() }
                } label: {
                    Text("⌘K")
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 6)
                        .frame(height: 22)
                        .background(
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .fill(QMXTheme.surfaceRaised)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut("k", modifiers: .command)
                .help("全局命令面板与跳转 (⌘K)")

                Button {
                    isSidebarCollapsed.toggle()
                } label: {
                    Image(systemName: "chevron.left.to.line")
                        .font(.system(size: 11.5, weight: .regular))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 24, height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut("s", modifiers: [.command, .option])
                .help("收起左侧导航栏 (⌘⌥S)")
            }
            .padding(.horizontal, 12)
            .padding(.top, 46)
            .padding(.bottom, 10)

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    Text("SPACES")
                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                        .tracking(0.9)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.horizontal, 14)
                        .padding(.top, 4)
                        .padding(.bottom, 6)

                    // 5 Orthogonal Primary Spaces (⌘1 – ⌘5)
                    VStack(spacing: 3) {
                        ForEach(Array(WorkspaceFilter.primarySidebarSpaces.enumerated()), id: \.element.id) { index, item in
                            filterRow(item, shortcutIndex: index + 1)
                        }
                    }

                    Divider()
                        .opacity(0.45)
                        .padding(.horizontal, 14)
                        .padding(.top, 14)

                    // Herdr-style AGENTS 2-line telemetry section
                    HStack(spacing: 6) {
                        Text("AGENTS")
                            .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                            .tracking(0.9)
                            .foregroundStyle(QMXTheme.textTertiary)
                        Spacer(minLength: 4)
                        if runningAgentCount > 0 {
                            HStack(spacing: 5) {
                                QMXRingSpinner(size: 10.5, lineWidth: 1.6, color: QMXTheme.accent)
                                Text("\(runningAgentCount) 运行中")
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(QMXTheme.accent)
                                    .monospacedDigit()
                            }
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.top, 14)
                    .padding(.bottom, 8)

                    if recentAgentTasks.isEmpty {
                        Text("暂无后台任务")
                            .font(.system(size: 12.5))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 6)
                    } else {
                        VStack(spacing: 2) {
                            ForEach(recentAgentTasks) { task in
                                agentTelemetryRow(task)
                            }
                        }
                    }
                }
                .padding(.bottom, 16)
            }
            .scrollIndicators(.hidden)

            Divider()
                .opacity(0.45)
                .padding(.horizontal, 12)

            // Bottom Settings & Shortcuts Utility Bar
            HStack(spacing: 4) {
                let settingsHovered = hoveredSidebarItemID == "util:settings"
                Button {
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: nil)
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "gearshape")
                            .font(.system(size: 12.5, weight: .regular))
                            .foregroundStyle(settingsHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                            .frame(width: 17)
                        Text("设置")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(settingsHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        Spacer()
                        Text("⌘,")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .padding(.horizontal, 10)
                    .frame(height: 32)
                    .background(
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .fill(settingsHovered ? QMXTheme.sidebarHoverRow : .clear)
                    )
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .onHover { inside in
                    hoveredSidebarItemID = inside ? "util:settings" : (hoveredSidebarItemID == "util:settings" ? nil : hoveredSidebarItemID)
                }

                let trashHovered = hoveredSidebarItemID == "util:trash"
                Button {
                    showTrashSheet = true
                    Task { await loadTrashItems() }
                } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(showTrashSheet ? QMXTheme.accent : (trashHovered ? QMXTheme.textPrimary : QMXTheme.textTertiary))
                        .frame(width: 28, height: 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(showTrashSheet ? QMXTheme.accentSoft : (trashHovered ? QMXTheme.sidebarHoverRow : .clear))
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .onHover { inside in
                    hoveredSidebarItemID = inside ? "util:trash" : (hoveredSidebarItemID == "util:trash" ? nil : hoveredSidebarItemID)
                }
                .help("回收站：恢复或清理已删除的文档与表格")

                let shortcutsHovered = hoveredSidebarItemID == "util:shortcuts"
                Button {
                    showShortcutCheatSheet.toggle()
                } label: {
                    Image(systemName: "keyboard")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(showShortcutCheatSheet ? QMXTheme.accent : (shortcutsHovered ? QMXTheme.textPrimary : QMXTheme.textTertiary))
                        .frame(width: 28, height: 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(showShortcutCheatSheet ? QMXTheme.accentSoft : (shortcutsHovered ? QMXTheme.sidebarHoverRow : .clear))
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .onHover { inside in
                    hoveredSidebarItemID = inside ? "util:shortcuts" : (hoveredSidebarItemID == "util:shortcuts" ? nil : hoveredSidebarItemID)
                }
                .help("快捷键速查 (⌘/)")
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
        }
        .frame(width: effectiveSidebarWidth)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(QMXTheme.floatingSidebarFill)
                .shadow(color: QMXTheme.floatingSidebarShadow, radius: 14, x: 0, y: 4)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(QMXTheme.floatingSidebarBorder, lineWidth: 0.75)
        )
    }

    private var seenAgentTaskIDSet: Set<String> {
        Set(seenAgentTaskIDsRaw.split(separator: "|").map(String.init))
    }

    private func markAgentTaskSeen(_ taskID: String) {
        guard !taskID.isEmpty else { return }
        var current = seenAgentTaskIDSet
        guard current.insert(taskID).inserted else { return }
        let limited = Array(current.suffix(200))
        seenAgentTaskIDsRaw = limited.joined(separator: "|")
    }

    func agentTelemetryRow(_ task: WorkspaceItem) -> some View {
        let isSelected = filter == .tasks && selectedID == task.id
        let hoverKey = "agent:\(task.id)"
        let isHovered = hoveredSidebarItemID == hoverKey
        let isRunning = isAgentTaskRunning(task.status)
        let needsAttention = isAgentTaskNeedsAttention(task.status)
        let isFailed = task.status == "failed"
        let isUnreadCompleted = task.status == "completed" && !seenAgentTaskIDSet.contains(task.id)
        let rightMeta: String = {
            if isRunning {
                return task.progress > 0 ? "\(task.progress)%" : "运行中"
            }
            if isFailed {
                return "失败"
            }
            return timeLabel(task.updatedAt)
        }()

        return Button {
            markAgentTaskSeen(task.id)
            navigate(to: .tasks, selecting: task.id)
        } label: {
            HStack(alignment: .center, spacing: 8) {
                if isRunning {
                    QMXRingSpinner(size: 11, lineWidth: 1.75, color: QMXTheme.accent)
                } else if needsAttention {
                    Circle()
                        .fill(QMXTheme.warning)
                        .frame(width: 6.5, height: 6.5)
                } else if isFailed || isUnreadCompleted {
                    Circle()
                        .fill(taskStatusColor(task.status))
                        .frame(width: 6.5, height: 6.5)
                }
                Text(task.title)
                    .font(.system(size: 13, weight: isSelected ? .semibold : .medium))
                    .foregroundStyle(isSelected || isHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .layoutPriority(0)
                Spacer(minLength: 6)
                if needsAttention {
                    Text("待确认")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, 6)
                        .frame(height: 18)
                        .background(
                            RoundedRectangle(cornerRadius: 4.5, style: .continuous)
                                .fill(QMXTheme.warningSoft)
                        )
                        .fixedSize()
                        .layoutPriority(1)
                } else {
                    Text(rightMeta)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(isRunning ? QMXTheme.accent : (isFailed ? QMXTheme.danger : QMXTheme.textTertiary))
                        .monospacedDigit()
                        .lineLimit(1)
                        .fixedSize()
                        .layoutPriority(1)
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(
                        isSelected
                            ? QMXTheme.sidebarActiveRow
                            : (isHovered ? QMXTheme.sidebarHoverRow : .clear)
                    )
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredSidebarItemID = inside ? hoverKey : (hoveredSidebarItemID == hoverKey ? nil : hoveredSidebarItemID)
        }
        .padding(.horizontal, 10)
    }

    // MARK: Global Command Palette & Quick Jump (⌘K)

    enum QuickJumpActionKind: Equatable {
        case newDoc
        case newSheet
        case todayJournal
        case openWorkers
        case toggleFocusMode
        case showShortcuts
        case openSettings
    }

    struct QuickJumpTarget: Identifiable {
        let id: String
        let icon: String
        let category: String
        let title: String
        let subtitle: String
        let targetFilter: WorkspaceFilter
        let wikiPath: String?
        let sheetPath: String?
        let entryID: String?
        let action: QuickJumpActionKind?
    }

    var quickJumpTargets: [QuickJumpTarget] {
        let needle = quickJumpQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        var results: [QuickJumpTarget] = []

        // 1. Quick Actions
        let actionCandidates: [(id: String, icon: String, title: String, subtitle: String, keywords: String, kind: QuickJumpActionKind)] = [
            ("action:new_doc", "square.and.pencil", "新建活文档", "在文档空间创建一篇空白 Markdown 文档", "new doc markdown 新建文档 写文档", .newDoc),
            ("action:new_sheet", "tablecells.badge.ellipsis", "新建空白智能表", "零弹窗直接创建一张空白智能表", "new sheet table 新建表格 智能表", .newSheet),
            ("action:journal", "calendar", "写今日日记", "打开或创建今天的日记页面", "journal today 日记 今日手记", .todayJournal),
            ("action:workers", "cpu.fill", "打开专职代理中心", "可视化管理内置与自定义 Worker 并隔离试跑", "worker agent 专职代理 模板 沙盒", .openWorkers),
            ("action:focus", "sidebar.squares.left", isListCollapsed ? "展开目录列表 (⌘\\)" : "专注模式：收起目录列表 (⌘\\)", "切换工作台双栏与沉浸单栏", "focus mode 专注模式 收起 展开", .toggleFocusMode),
            ("action:shortcuts", "keyboard", "快捷键速查表 (⌘/)", "查看全局入口、工作台导航与标签管理快捷键", "shortcut hotkey help 快捷键 速查 帮助", .showShortcuts),
            ("action:settings", "gearshape", "打开系统设置 (⌘,)", "外观主题、模型路由、快捷键与隐私配置", "settings config 设置 快捷键 主题", .openSettings),
        ]

        for act in actionCandidates {
            if needle.isEmpty
                || act.title.lowercased().contains(needle)
                || act.subtitle.lowercased().contains(needle)
                || act.keywords.lowercased().contains(needle) {
                results.append(QuickJumpTarget(
                    id: act.id,
                    icon: act.icon,
                    category: "指令",
                    title: act.title,
                    subtitle: act.subtitle,
                    targetFilter: .today,
                    wikiPath: nil,
                    sheetPath: nil,
                    entryID: nil,
                    action: act.kind
                ))
            }
        }

        // 2. Smart Tables
        for sheet in quickJumpSheetSummaries {
            if needle.isEmpty
                || sheet.title.lowercased().contains(needle)
                || sheet.path.lowercased().contains(needle) {
                results.append(QuickJumpTarget(
                    id: "sheet:\(sheet.path)",
                    icon: "tablecells",
                    category: "表格",
                    title: sheet.title,
                    subtitle: "\(sheet.rowCount) 行 · \(sheet.columnCount) 列 · \(sheet.path)",
                    targetFilter: .sheets,
                    wikiPath: nil,
                    sheetPath: sheet.path,
                    entryID: nil,
                    action: nil
                ))
            }
        }

        // 3. Wiki / LiveDocs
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
                    sheetPath: nil,
                    entryID: nil,
                    action: nil
                ))
            }
        }

        // 4. Conversations / Tasks / Artifacts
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
                    sheetPath: nil,
                    entryID: entry.id,
                    action: nil
                ))
            }
        }
        return Array(results.prefix(18))
    }

    func openQuickJump() async {
        quickJumpQuery = ""
        quickJumpSelectedIndex = 0
        showQuickJump = true
        isQuickJumpFocused = true
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        async let journal = brainClient.fetchWikiIndex(kind: "journal")
        async let sources = brainClient.fetchWikiIndex(kind: "source")
        async let sheets = brainClient.fetchSheetIndex()
        let (d, t, j, s, sh) = await (docs, topics, journal, sources, sheets)
        quickJumpWikiPages = d + t + j + s
        quickJumpSheetSummaries = sh
    }

    func installQuickJumpKeyMonitor() {
        removeQuickJumpKeyMonitor()
        quickJumpKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard showQuickJump else { return event }
            let items = quickJumpTargets
            switch event.keyCode {
            case 125: // Down arrow
                if !items.isEmpty {
                    quickJumpSelectedIndex = (quickJumpSelectedIndex + 1) % items.count
                }
                return nil
            case 126: // Up arrow
                if !items.isEmpty {
                    quickJumpSelectedIndex = (quickJumpSelectedIndex - 1 + items.count) % items.count
                }
                return nil
            case 36, 76: // Return / Enter
                if !items.isEmpty {
                    let idx = min(max(quickJumpSelectedIndex, 0), items.count - 1)
                    jumpTo(items[idx])
                    return nil
                }
                return event
            case 53: // Escape
                showQuickJump = false
                return nil
            default:
                return event
            }
        }
    }

    func removeQuickJumpKeyMonitor() {
        if let monitor = quickJumpKeyMonitor {
            NSEvent.removeMonitor(monitor)
            quickJumpKeyMonitor = nil
        }
    }

    // MARK: Workspace Keyboard Flow (⌘1–⌘5, ⌘N, ⌘W)

    func installWorkspaceKeyMonitor() {
        removeWorkspaceKeyMonitor()
        workspaceKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard !showQuickJump,
                  event.window?.identifier == WorkspaceWindowController.windowIdentifier else {
                return event
            }
            if showShortcutCheatSheet && event.keyCode == 53 {
                showShortcutCheatSheet = false
                return nil
            }
            let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            guard let chars = event.charactersIgnoringModifiers?.lowercased() else {
                return event
            }

            if flags == [.command, .shift], chars == "w" {
                if !currentSpaceTabs.isEmpty {
                    closeAllTabs()
                    return nil
                }
                return event
            }

            guard flags == .command else { return event }

            switch chars {
            case "/":
                showShortcutCheatSheet.toggle()
                return nil
            case "1", "2", "3", "4", "5", "6":
                if let idx = Int(chars), idx >= 1, idx <= WorkspaceFilter.primarySidebarSpaces.count {
                    let target = WorkspaceFilter.primarySidebarSpaces[idx - 1]
                    if target.usesDriveBrowser {
                        showDriveBrowser = true
                    }
                    filter = target
                    return nil
                }
                return event
            case "n":
                if filter == .sheets {
                    Task { @MainActor in await createSheetInCurrentFolder() }
                } else if filter == .journal {
                    showDriveBrowser = false
                    Task { await createOrOpenTodayJournal() }
                } else {
                    filter = .docs
                    Task { @MainActor in await createDocInCurrentFolder() }
                }
                return nil
            case "w":
                if !currentSpaceTabs.isEmpty {
                    if let active = currentActiveTab {
                        closeTab(active)
                    }
                    return nil
                }
                return event
            default:
                return event
            }
        }
    }

    func removeWorkspaceKeyMonitor() {
        if let monitor = workspaceKeyMonitor {
            NSEvent.removeMonitor(monitor)
            workspaceKeyMonitor = nil
        }
    }

    func jumpTo(_ target: QuickJumpTarget) {
        showQuickJump = false
        quickJumpQuery = ""
        if let action = target.action {
            switch action {
            case .newDoc:
                filter = .docs
                Task { @MainActor in await createDocInCurrentFolder() }
            case .newSheet:
                filter = .sheets
                Task { @MainActor in await createSheetInCurrentFolder() }
            case .todayJournal:
                showDriveBrowser = false
                filter = .journal
                Task { await createOrOpenTodayJournal() }
            case .openWorkers:
                showDriveBrowser = false
                filter = .workers
            case .toggleFocusMode:
                isListCollapsed.toggle()
            case .showShortcuts:
                showShortcutCheatSheet = true
            case .openSettings:
                NotificationCenter.default.post(name: .qmxOpenSettings, object: nil)
            }
            return
        }
        if let sheetPath = target.sheetPath {
            navigate(to: .sheets, selecting: sheetPath)
            Task { await store.loadSheet(path: sheetPath) }
        } else if let wikiPath = target.wikiPath {
            navigate(to: target.targetFilter, selecting: wikiPath)
            Task { await store.openWikiPage(wikiPath) }
        } else if let entryID = target.entryID {
            navigate(to: target.targetFilter, selecting: entryID)
        } else {
            filter = target.targetFilter
        }
    }

    var quickJumpOverlay: some View {
        let items = quickJumpTargets
        let clampedIndex = items.isEmpty ? 0 : min(max(quickJumpSelectedIndex, 0), items.count - 1)
        return ZStack(alignment: .top) {
            Color.black.opacity(0.32)
                .ignoresSafeArea()
                .onTapGesture {
                    showQuickJump = false
                }

            VStack(spacing: 0) {
                HStack(spacing: 10) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 14, weight: .regular))
                        .foregroundStyle(QMXTheme.accent)
                    TextField("搜索表格、文档、对话、任务或输入指令…", text: $quickJumpQuery)
                        .textFieldStyle(.plain)
                        .font(.system(size: 14.5))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .focused($isQuickJumpFocused)
                        .onSubmit {
                            if !items.isEmpty {
                                jumpTo(items[clampedIndex])
                            }
                        }
                    Button {
                        showQuickJump = false
                    } label: {
                        Text("esc")
                            .font(.system(size: 11.5, design: .monospaced))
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
                        Text("没有匹配的内容或指令")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text("试试换一个关键词，或按 Esc 关闭")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 28)
                } else {
                    ScrollViewReader { proxy in
                        ScrollView {
                            VStack(alignment: .leading, spacing: 2) {
                                ForEach(Array(items.enumerated()), id: \.element.id) { index, item in
                                    let isSelected = index == clampedIndex
                                    Button {
                                        jumpTo(item)
                                    } label: {
                                        HStack(spacing: 10) {
                                            Image(systemName: item.icon)
                                                .font(.system(size: 12.5))
                                                .foregroundStyle(isSelected ? QMXTheme.accent : QMXTheme.textSecondary)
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
                                                .font(.system(size: 11.5))
                                                .foregroundStyle(isSelected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                                .padding(.horizontal, 7)
                                                .frame(height: 20)
                                                .background(
                                                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                                                        .fill(isSelected ? QMXTheme.accentSoft : QMXTheme.listSurface)
                                                )
                                        }
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 8)
                                        .background(
                                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                                .fill(isSelected ? QMXTheme.surfaceRaised : .clear)
                                        )
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                    .id(item.id)
                                }
                            }
                            .padding(6)
                        }
                        .frame(maxHeight: 360)
                        .onChange(of: clampedIndex) { nextIdx in
                            if nextIdx < items.count {
                                proxy.scrollTo(items[nextIdx].id, anchor: .center)
                            }
                        }
                    }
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

                    Button {
                        showQuickJump = false
                        filter = .sheets
                        Task { @MainActor in await createSheetDirectly() }
                    } label: {
                        Label("新建表格", systemImage: "tablecells")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textSecondary)
                    }
                    .buttonStyle(.plain)
                    .padding(.leading, 12)

                    Spacer()
                    Text("↑↓ 选择  ·  ↵ 执行  ·  Esc 关闭")
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.horizontal, 14)
                .frame(height: 36)
                .background(QMXTheme.listSurface)
            }
            .frame(width: 560)
            .background(QMXTheme.surface)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(QMXTheme.canvasBorder, lineWidth: 1)
            )
            .shadow(color: Color.black.opacity(0.28), radius: 32, y: 14)
            .padding(.top, 64)
        }
    }

    func countFor(_ item: WorkspaceFilter) -> Int {
        if item == .sheets {
            return store.sheetSummaries.count
        }
        if item == .workers {
            return brainClient.workerCount
        }
        if item.isDocumentBacked {
            return store.wikiCounts[item.wikiKind] ?? 0
        }
        return entries(for: item).count
    }

    func spaceAggregateCount(_ space: WorkspaceFilter) -> Int {
        switch space {
        case .docs:
            return countFor(.docs) + countFor(.journal) + countFor(.topics)
        case .conversations:
            return countFor(.conversations) + countFor(.tasks)
        case .artifacts:
            return countFor(.artifacts) + countFor(.sources)
        default:
            return countFor(space)
        }
    }

    func filterRow(_ item: WorkspaceFilter, shortcutIndex: Int? = nil) -> some View {
        let selected = filter.primarySpace == item
        let hoverKey = "space:\(item.rawValue)"
        let isHovered = hoveredSidebarItemID == hoverKey
        let count = spaceAggregateCount(item)
        let iconColor = item.accentColor
        return Button {
            if item.usesDriveBrowser {
                showDriveBrowser = true
            }
            filter = item
        } label: {
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(iconColor.opacity(selected ? 0.18 : (isHovered ? 0.15 : 0.10)))
                        .frame(width: 24, height: 24)
                    Image(systemName: item.icon)
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(iconColor)
                }
                Text(item.rawValue)
                    .font(.system(size: 13.5, weight: selected ? .semibold : .medium))
                    .foregroundStyle(selected || isHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                Spacer()
                Text("\(count)")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(selected ? iconColor : (isHovered ? QMXTheme.textSecondary : QMXTheme.textTertiary))
                    .monospacedDigit()
            }
            .padding(.horizontal, 10)
            .frame(height: 36)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(
                        selected
                            ? QMXTheme.sidebarActiveRow
                            : (isHovered ? QMXTheme.sidebarHoverRow : .clear)
                    )
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredSidebarItemID = inside ? hoverKey : (hoveredSidebarItemID == hoverKey ? nil : hoveredSidebarItemID)
        }
        .help(shortcutIndex.map { "\(item.rawValue) (⌘\($0))" } ?? item.rawValue)
        .padding(.horizontal, 10)
    }

    func originBadge(_ label: String, isAI: Bool) -> some View {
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

    // MARK: Shortcut Cheat Sheet Overlay (⌘/)

    var shortcutCheatSheetOverlay: some View {
        ZStack {
            Color.black.opacity(0.32)
                .ignoresSafeArea()
                .onTapGesture { showShortcutCheatSheet = false }

            VStack(spacing: 0) {
                HStack {
                    Image(systemName: "keyboard")
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(QMXTheme.accent)
                    Text("快捷键速查")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Spacer()
                    Button {
                        showShortcutCheatSheet = false
                    } label: {
                        Text("esc")
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .padding(.horizontal, 6)
                            .frame(height: 22)
                            .background(
                                RoundedRectangle(cornerRadius: 4, style: .continuous)
                                    .fill(QMXTheme.surfaceRaised)
                            )
                    }
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 18)
                .frame(height: 46)

                Divider().opacity(0.55)

                HStack(alignment: .top, spacing: 24) {
                    VStack(alignment: .leading, spacing: 14) {
                        shortcutGroup("全局入口", items: [
                            (ShortcutFormatter.displaySymbols(for: brainClient.chatInputHotkey), "快速对话 / 长按说话"),
                            (ShortcutFormatter.displaySymbols(for: brainClient.workspaceHotkey), "打开主工作台"),
                            (
                                ShortcutFormatter.displaySymbols(
                                    for: brainClient.settingsHotkey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                        ? "command+,"
                                        : brainClient.settingsHotkey
                                ),
                                "系统设置"
                            ),
                        ])
                        shortcutGroup("标签与新建", items: [
                            ("⌘N", "当前空间一键新建"),
                            ("⌘W", "关闭当前标签页"),
                            ("⌘⇧W", "关闭全部标签页"),
                        ])
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)

                    VStack(alignment: .leading, spacing: 14) {
                        shortcutGroup("工作台导航", items: [
                            ("⌘1 – ⌘6", "切换工作区空间"),
                            ("⌘K", "全局命令面板"),
                            ("⌘\\", "切换专注模式"),
                            ("⌘⌥S", "收起 / 展开侧栏"),
                            ("⌘/", "显示 / 隐藏速查表"),
                        ])
                        shortcutGroup("文档与协作", items: [
                            ("/ai 或 ⌘J", "活文档行内 AI 协作"),
                            ("@", "快速对话引用文档 / 表格"),
                        ])
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(20)
            }
            .frame(width: 560)
            .background(QMXTheme.surface)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(QMXTheme.canvasBorder, lineWidth: 1)
            )
            .shadow(color: Color.black.opacity(0.28), radius: 32, y: 14)
        }
    }

    private func shortcutGroup(_ title: String, items: [(String, String)]) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title)
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
            ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                HStack(spacing: 8) {
                    Text(item.1)
                        .font(.system(size: 12.5))
                        .foregroundStyle(QMXTheme.textSecondary)
                    Spacer(minLength: 6)
                    Text(item.0)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .padding(.horizontal, 6)
                        .frame(height: 20)
                        .background(
                            RoundedRectangle(cornerRadius: 4, style: .continuous)
                                .fill(QMXTheme.surfaceRaised)
                        )
                }
            }
        }
    }

    // MARK: Workspace Trash Sheet (Docs + Sheets Visual Recovery)

    @MainActor
    func loadTrashItems() async {
        trashLoading = true
        trashItems = await brainClient.fetchTrashItems()
        trashLoading = false
    }

    var workspaceTrashSheet: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "trash")
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                Text("回收站")
                    .font(.system(size: 14.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                if !trashItems.isEmpty {
                    Text("\(trashItems.count)")
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1)
                        .background(RoundedRectangle(cornerRadius: 4, style: .continuous).fill(QMXTheme.surfaceRaised))
                }
                Spacer()
                if !trashItems.isEmpty {
                    Button("清空回收站", role: .destructive) {
                        Task { @MainActor in
                            let res = await brainClient.purgeTrash()
                            trashMessage = res.message
                            await loadTrashItems()
                        }
                    }
                    .buttonStyle(.qmxDestructive)
                }
                Button("关闭") {
                    showTrashSheet = false
                }
                .buttonStyle(.qmxSecondary)
            }
            .padding(.horizontal, 18)
            .frame(height: 50)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.6)

            if !trashMessage.isEmpty {
                HStack {
                    Text(trashMessage)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                    Spacer()
                    Button {
                        trashMessage = ""
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 9.5))
                    }
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 7)
                .background(QMXTheme.accentSoft)
            }

            if trashLoading {
                VStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("正在读取回收站…")
                        .font(.system(size: 12.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if trashItems.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "checkmark.circle")
                        .font(.system(size: 28, weight: .light))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text("回收站是空的")
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("删除的文档和智能表会先安全暂存在这里，支持随时恢复。")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .padding(24)
            } else {
                ScrollView {
                    VStack(spacing: 6) {
                        ForEach(trashItems) { item in
                            HStack(spacing: 10) {
                                ZStack {
                                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                                        .fill((item.kind == "sheet" ? QMXTheme.spaceSheets : QMXTheme.spaceDocs).opacity(0.12))
                                        .frame(width: 30, height: 30)
                                    Image(systemName: item.kind == "sheet" ? "tablecells" : "doc.text")
                                        .font(.system(size: 13, weight: .medium))
                                        .foregroundStyle(item.kind == "sheet" ? QMXTheme.spaceSheets : QMXTheme.spaceDocs)
                                }
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(item.title)
                                        .font(.system(size: 13.5, weight: .medium))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    HStack(spacing: 6) {
                                        Text(item.kind == "sheet" ? "表格" : "文档")
                                        if !item.summary.isEmpty {
                                            Text("·")
                                            Text(item.summary)
                                                .lineLimit(1)
                                        }
                                        Text("·")
                                        Text(dateLabel(item.deletedAt))
                                            .monospacedDigit()
                                    }
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                }
                                Spacer(minLength: 8)
                                Button("恢复") {
                                    Task { @MainActor in
                                        let res = await brainClient.restoreTrashItem(kind: item.kind, trashName: item.trashName)
                                        trashMessage = res.message
                                        await loadTrashItems()
                                        await store.loadWikiCounts()
                                        if item.kind == "sheet" {
                                            await store.loadSheetIndex()
                                        } else {
                                            await store.loadWiki(kind: "doc")
                                        }
                                    }
                                }
                                .buttonStyle(.qmxSecondary)

                                Button {
                                    Task { @MainActor in
                                        let res = await brainClient.purgeTrash(kind: item.kind, trashName: item.trashName)
                                        trashMessage = res.message
                                        await loadTrashItems()
                                    }
                                } label: {
                                    Image(systemName: "trash")
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(QMXTheme.danger)
                                        .frame(width: 26, height: 26)
                                }
                                .buttonStyle(.plain)
                                .help("彻底删除")
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 9)
                            .background(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .fill(QMXTheme.listSurface)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
                            )
                        }
                    }
                    .padding(16)
                }
            }
        }
        .frame(width: 560, height: 420)
        .background(QMXTheme.surface)
    }
}
