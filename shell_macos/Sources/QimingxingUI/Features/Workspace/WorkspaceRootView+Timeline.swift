import AppKit
import SwiftUI

extension WorkspaceRootView {
    // MARK: Timeline

    @ViewBuilder
    var timelineColumn: some View {
        if filter.isDocumentBacked {
            wikiTimeline
        } else {
            timeline
        }
    }

    var availableWikiTags: [String] {
        Array(Set(store.wikiPages.flatMap(\.tags))).sorted()
    }

    var visibleWikiPages: [WikiPageSummary] {
        store.wikiPages.filter { page in
            let tagMatch = selectedWikiTag.isEmpty || page.tags.contains(selectedWikiTag)
            let originMatch = selectedOriginFilter.isEmpty || page.origin == selectedOriginFilter
            return tagMatch && originMatch
        }
    }

    func quietSearchField(_ placeholder: String) -> some View {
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

    var wikiSearchPlaceholder: String {
        switch filter {
        case .docs: return "搜索文档"
        case .journal: return "搜索日记与每日手记"
        case .topics: return "搜索主题与双链节点"
        case .sources: return "搜索来源与本地文件"
        default: return "搜索知识库"
        }
    }

    var wikiTimeline: some View {
        VStack(spacing: 0) {
            if isSidebarCollapsed {
                Color.clear
                    .frame(height: QMXTheme.topbarHeight)
                Divider().opacity(0.6)
            }

            HStack(spacing: 6) {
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
            .padding(.horizontal, 10)
            .frame(height: isSidebarCollapsed ? 40 : QMXTheme.topbarHeight)

            if !isSidebarCollapsed {
                Divider().opacity(0.6)
            }

            if filter == .docs || filter == .journal || filter == .topics {
                docsSpaceSwitchTabs
                if filter == .docs {
                    VStack(spacing: 0) {
                        HStack(spacing: 16) {
                            originFilterTab("全部", value: "")
                            originFilterTab("人工创建", value: "user")
                            originFilterTab("AI 产出", value: "ai")
                            Spacer(minLength: 0)
                        }
                        .padding(.horizontal, 14)
                        .padding(.top, 7)
                        Divider().opacity(0.6)
                    }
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
                    .padding(.leading, 14)
                    .padding(.trailing, 38)
                    .padding(.top, 8)
                }
                .scrollIndicators(.hidden)
                .overlay(alignment: .trailing) {
                    LinearGradient(
                        colors: [QMXTheme.listSurface.opacity(0), QMXTheme.listSurface.opacity(0.85), QMXTheme.listSurface],
                        startPoint: .leading,
                        endPoint: .trailing
                    )
                    .frame(width: 40)
                    .allowsHitTesting(false)
                }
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

    func originFilterTab(_ label: String, value: String) -> some View {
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

    func wikiTagTab(_ label: String, tag: String) -> some View {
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

    func wikiRow(_ page: WikiPageSummary) -> some View {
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

    var docsSpaceSwitchTabs: some View {
        VStack(spacing: 0) {
            HStack(spacing: 16) {
                libraryTabButton("文档", count: countFor(.docs), target: .docs)
                libraryTabButton("日记", count: countFor(.journal), target: .journal)
                libraryTabButton("主题", count: countFor(.topics), target: .topics)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14)
            .padding(.top, 8)
            Divider().opacity(0.6)
        }
    }

    var conversationSpaceSwitchTabs: some View {
        VStack(spacing: 0) {
            HStack(spacing: 18) {
                libraryTabButton("对话", count: countFor(.conversations), target: .conversations)
                libraryTabButton("任务", count: countFor(.tasks), target: .tasks)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14)
            .padding(.top, 8)
            Divider().opacity(0.6)
        }
    }

    var librarySwitchTabs: some View {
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

    func libraryTabButton(_ label: String, count: Int, target: WorkspaceFilter) -> some View {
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

    var timeline: some View {
        VStack(spacing: 0) {
            if isSidebarCollapsed {
                Color.clear
                    .frame(height: QMXTheme.topbarHeight)
                Divider().opacity(0.6)
            }

            HStack(spacing: 6) {
                quietSearchField(
                    {
                        switch filter {
                        case .today: return "筛选今日事项"
                        case .conversations: return "筛选对话"
                        case .tasks: return "筛选后台任务"
                        case .artifacts: return "筛选产物或本地文件"
                        default: return "筛选当前列表"
                        }
                    }()
                )
            }
            .padding(.horizontal, 10)
            .frame(height: isSidebarCollapsed ? 40 : QMXTheme.topbarHeight)

            if !isSidebarCollapsed {
                Divider().opacity(0.6)
            }

            if filter == .conversations || filter == .tasks {
                conversationSpaceSwitchTabs
            } else if filter == .artifacts {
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

    var todayHubRow: some View {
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
                        .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textTertiary)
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

    func timelineRow(_ entry: WorkspaceEntry) -> some View {
        let selected = selectedID == entry.id
        return Button {
            selectedID = entry.id
        } label: {
            Group {
                if case .item(let item) = entry, item.kind == .task {
                    let assessment = TaskDeliveryAssessment.assess(item)
                    // Stitch Screen 04: 6px status dot + full-width title + mono status/time
                    HStack(alignment: .top, spacing: 9) {
                        Circle()
                            .fill(assessment.statusColor)
                            .frame(width: 6, height: 6)
                            .padding(.top, 6)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.title)
                                .font(.system(size: 13.5, weight: selected ? .medium : .regular))
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(
                                assessment.category == .active
                                    ? "\(assessment.statusLabel) · \(item.progress)%"
                                    : "\(assessment.statusLabel) · \(timeLabel(item.updatedAt))"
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

    func entryKindLabel(_ entry: WorkspaceEntry) -> String {
        switch entry {
        case .thread(let thread):
            return "长对话 · \(thread.turnCount) 轮"
        case .item(let item):
            return item.kind.label
        }
    }

    func entryIcon(_ entry: WorkspaceEntry) -> String {
        switch entry {
        case .thread: return "bubble.left.and.bubble.right"
        case .item(let item): return item.kind.icon
        }
    }

    func entryTitle(_ entry: WorkspaceEntry) -> String {
        switch entry {
        case .thread(let thread):
            return thread.displayTitle
        case .item(let item):
            return item.title
        }
    }

    func entrySubtitle(_ entry: WorkspaceEntry) -> String {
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

}
