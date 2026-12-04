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

    var recentAgentTasks: [WorkspaceItem] {
        Array(
            store.items
                .filter { $0.kind == .task }
                .sorted { lhs, rhs in
                    let lhsActive = lhs.status == "running" || lhs.status == "queued" || lhs.status == "waiting"
                    let rhsActive = rhs.status == "running" || rhs.status == "queued" || rhs.status == "waiting"
                    if lhsActive != rhsActive { return lhsActive }
                    return lhs.updatedAt > rhs.updatedAt
                }
                .prefix(4)
        )
    }

    var runningAgentCount: Int {
        store.items.filter {
            $0.kind == .task && ($0.status == "running" || $0.status == "queued" || $0.status == "waiting")
        }.count
    }

    var filterSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Top Brand Header (aligned with traffic light clearance)
            HStack(spacing: 7) {
                MorningStarMark(size: 14, color: QMXTheme.textPrimary)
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
            .padding(.top, 34)
            .padding(.bottom, 12)

            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    // 5 Orthogonal Primary Spaces (⌘1 – ⌘5)
                    VStack(spacing: 2) {
                        ForEach(Array(WorkspaceFilter.primarySidebarSpaces.enumerated()), id: \.element.id) { index, item in
                            filterRow(item, shortcutIndex: index + 1)
                        }
                    }

                    // Herdr-style AGENTS 2-line telemetry section
                    HStack(spacing: 6) {
                        Text("AGENTS")
                            .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                            .tracking(0.8)
                            .foregroundStyle(QMXTheme.textTertiary)
                        Spacer(minLength: 4)
                        if runningAgentCount > 0 {
                            HStack(spacing: 4) {
                                Circle()
                                    .fill(QMXTheme.success)
                                    .frame(width: 5, height: 5)
                                Text("\(runningAgentCount) 运行中")
                                    .font(.system(size: 10.5, design: .monospaced))
                                    .foregroundStyle(QMXTheme.success)
                                    .monospacedDigit()
                            }
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.top, 18)
                    .padding(.bottom, 6)

                    if recentAgentTasks.isEmpty {
                        Text("暂无后台任务")
                            .font(.system(size: 11.5))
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
                Button {
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: nil)
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "gearshape")
                            .font(.system(size: 12.5, weight: .regular))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(width: 17)
                        Text("设置")
                            .font(.system(size: 12.5, weight: .regular))
                            .foregroundStyle(QMXTheme.textSecondary)
                        Spacer()
                        Text("⌘,")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .padding(.horizontal, 10)
                    .frame(height: 32)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                Button {
                    showShortcutCheatSheet.toggle()
                } label: {
                    Image(systemName: "keyboard")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(showShortcutCheatSheet ? QMXTheme.accent : QMXTheme.textTertiary)
                        .frame(width: 28, height: 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(showShortcutCheatSheet ? QMXTheme.accentSoft : .clear)
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("快捷键速查 (⌘/)")
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
        }
        .frame(width: effectiveSidebarWidth)
        .background(QMXTheme.window)
    }

    func agentTelemetryRow(_ task: WorkspaceItem) -> some View {
        let isSelected = filter == .tasks && selectedID == task.id
        let isRunning = task.status == "running" || task.status == "queued" || task.status == "waiting"
        let telemetry: String = {
            if task.status == "completed" {
                return "已完成 · \(timeLabel(task.updatedAt))"
            }
            if task.status == "failed" {
                return "失败 · \(timeLabel(task.updatedAt))"
            }
            return "\(statusLabel(task.status)) · \(task.progress)%"
        }()

        return Button {
            navigate(to: .tasks, selecting: task.id)
        } label: {
            HStack(alignment: .top, spacing: 8) {
                Circle()
                    .fill(taskStatusColor(task.status))
                    .frame(width: 6, height: 6)
                    .padding(.top, 5)
                VStack(alignment: .leading, spacing: 2) {
                    Text(task.title)
                        .font(.system(size: 12, weight: isSelected ? .medium : .regular))
                        .foregroundStyle(isSelected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        .lineLimit(1)
                    Text(telemetry)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(isRunning ? QMXTheme.success : QMXTheme.textTertiary)
                        .monospacedDigit()
                        .lineLimit(1)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(isSelected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 10)
    }

    // MARK: Global Command Palette & Quick Jump (⌘K)

    enum QuickJumpActionKind: Equatable {
        case newDoc
        case newSheet
        case todayJournal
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
                if !openTabs.isEmpty {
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
            case "1", "2", "3", "4", "5":
                if let idx = Int(chars), idx >= 1, idx <= WorkspaceFilter.primarySidebarSpaces.count {
                    filter = WorkspaceFilter.primarySidebarSpaces[idx - 1]
                    return nil
                }
                return event
            case "n":
                if filter == .sheets {
                    Task { @MainActor in await createSheetDirectly() }
                } else if filter == .journal {
                    Task { await createOrOpenTodayJournal() }
                } else {
                    filter = .docs
                    Task { await createNewWikiDocument() }
                }
                return nil
            case "w":
                if !openTabs.isEmpty {
                    if let activeID = activeTabID,
                       let active = openTabs.first(where: { $0.id == activeID }) {
                        closeTab(active)
                    } else if let last = openTabs.last {
                        closeTab(last)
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
                Task { await createNewWikiDocument() }
            case .newSheet:
                filter = .sheets
                Task { @MainActor in await createSheetDirectly() }
            case .todayJournal:
                filter = .journal
                Task { await createOrOpenTodayJournal() }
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
        let count = spaceAggregateCount(item)
        return Button {
            filter = item
        } label: {
            HStack(spacing: 8) {
                Image(systemName: item.icon)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                    .frame(width: 17)
                Text(item.rawValue)
                    .font(.system(size: 13, weight: selected ? .medium : .regular))
                    .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                Spacer()
                Text("\(count)")
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textTertiary)
                    .monospacedDigit()
            }
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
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
                            ("⌘1 – ⌘5", "切换 5 大空间"),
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
}
