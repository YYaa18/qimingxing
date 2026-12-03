import AppKit
import SwiftUI

extension WorkspaceRootView {
    // MARK: Sidebar (Adaptive Warm Morning Paper / Charcoal, default 176pt, resizable 160-240pt)

    var effectiveSidebarWidth: CGFloat {
        min(max(CGFloat(storedSidebarWidth), QMXTheme.sidebarMinWidth), QMXTheme.sidebarMaxWidth)
    }

    var sidebarResizeHandle: some View {
        let active = isHoveringSidebarResize || sidebarDragStartWidth != nil
        return ZStack {
            Rectangle()
                .fill(active ? QMXTheme.accent.opacity(0.45) : QMXTheme.hairline)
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

    var filterSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Top Brand Header (aligned with 44pt toolbar height + traffic light clearance)
            HStack(spacing: 7) {
                MorningStarMark(size: 14, color: QMXTheme.textPrimary)
                Text("工作区")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button {
                    Task { await openQuickJump() }
                } label: {
                    Text("⌘K")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 6)
                        .frame(height: 22)
                        .background(
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .fill(QMXTheme.surfaceRaised)
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut("k", modifiers: .command)
                .help("全局跳转或搜索 (⌘K)")

                Button {
                    isSidebarCollapsed.toggle()
                } label: {
                    Image(systemName: "chevron.left.to.line")
                        .font(.system(size: 12, weight: .regular))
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
                    sidebarGroupHeader(
                        title: "用户工作区",
                        isExpanded: showUserWorkspaceGroup
                    ) {
                        let opening = !showUserWorkspaceGroup
                        withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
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
                        let opening = !showAISedimentGroup
                        withAnimation(QMXMotion.animation(opening ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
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
        .frame(width: effectiveSidebarWidth)
        .background(QMXTheme.window)
    }

    // MARK: Global Cross-Category Quick Jump (⌘K)

    struct QuickJumpTarget: Identifiable {
        let id: String
        let icon: String
        let category: String
        let title: String
        let subtitle: String
        let targetFilter: WorkspaceFilter
        let wikiPath: String?
        let entryID: String?
    }

    var quickJumpTargets: [QuickJumpTarget] {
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

    func openQuickJump() async {
        quickJumpQuery = ""
        showQuickJump = true
        isQuickJumpFocused = true
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        async let journal = brainClient.fetchWikiIndex(kind: "journal")
        async let sources = brainClient.fetchWikiIndex(kind: "source")
        quickJumpWikiPages = await docs + topics + journal + sources
    }

    func jumpTo(_ target: QuickJumpTarget) {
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

    var quickJumpOverlay: some View {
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

    func sidebarGroupHeader(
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

    func countFor(_ item: WorkspaceFilter) -> Int {
        if item == .sheets {
            return store.sheetSummaries.count
        }
        if item.isDocumentBacked {
            return store.wikiCounts[item.wikiKind] ?? 0
        }
        return entries(for: item).count
    }

    func filterRow(_ item: WorkspaceFilter) -> some View {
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
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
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

}
