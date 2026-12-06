import AppKit
import EventKit
import SwiftUI

extension WorkspaceRootView {
    // MARK: Stitch Screen 05 · Today Hub

    var todayHubView: some View {
        let allTasks = store.items
            .filter { $0.kind == .task }
            .sorted { $0.updatedAt > $1.updatedAt }
        let allThreadsToday = allThreads.filter { Calendar.current.isDateInToday($0.updatedAt) }
        let latestDoc = recentDocs.first

        return VStack(spacing: 0) {
            // Quiet 44pt Adaptive Top Toolbar (aligned with Docs & Sheets)
            QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                HStack(spacing: QMXSpacing.sm) {
                    focusModeToggleButton
                    Text(todayFullDateLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Spacer(minLength: QMXSpacing.sm)

                    Menu {
                        Button {
                            filter = .docs
                            Task { await createNewWikiDocument() }
                        } label: {
                            Label("新建文档", systemImage: "doc.badge.plus")
                        }
                        Button {
                            filter = .sheets
                            Task { @MainActor in await createSheetDirectly() }
                        } label: {
                            Label("新建表格", systemImage: "tablecells")
                        }
                        Divider()
                        Button {
                            Task { await createOrOpenTodayJournal() }
                        } label: {
                            Label("今日日记", systemImage: "calendar")
                        }
                    } label: {
                        HStack(spacing: QMXSpacing.xs) {
                            Image(systemName: "plus")
                                .font(QMXTypography.label)
                            if widthClass != .compact {
                                Text("新建")
                                    .font(QMXTypography.label)
                            }
                            Image(systemName: "chevron.down")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textSecondary)
                        }
                        .foregroundStyle(QMXTheme.textPrimary)
                        .padding(.horizontal, widthClass == .compact ? QMXSpacing.sm : QMXSpacing.ms)
                        .qmxGlassCapsule(height: 30)
                        .contentShape(Capsule())
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .fixedSize()
                    .help("新建文档、表格或今日日记")

                    Button {
                        NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                    } label: {
                        HStack(spacing: 6) {
                            if widthClass == .compact {
                                Image(systemName: "sparkles")
                                    .font(QMXTypography.label)
                            } else {
                                Text("快速提问")
                                    .font(QMXTypography.label)
                                if widthClass == .wide {
                                    Text("⌥Space")
                                        .font(QMXTypography.monoLabel)
                                        .opacity(0.72)
                                }
                            }
                        }
                    }
                    .buttonStyle(.qmxProminent)
                    .help("打开快速提问 (⌥Space)")
                }
            }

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
                                    .fixedSize(horizontal: false, vertical: true)
                                Spacer(minLength: 8)
                                Button("查看对话 →") {
                                    selectedID = WorkspaceEntry.thread(latestThread).id
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                                .fixedSize()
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

                    // Herdr Graphite Precision Telemetry Strip
                    todayTelemetryStrip(
                        eventCount: todayEvents.count,
                        runningCount: runningAgentCount,
                        totalTaskCount: allTasks.count,
                        docCount: store.wikiCounts["doc", default: recentDocs.count],
                        sheetCount: store.sheetSummaries.count
                    )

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
                                            let phaseLabel: String = {
                                                switch taskPhaseIndex(task) {
                                                case 0: return "01 规划"
                                                case 2: return "03 验收"
                                                default: return "02 执行"
                                                }
                                            }()
                                            Text("\(phaseLabel) · \(task.progress)%")
                                                .font(.system(size: 12, design: .monospaced))
                                                .foregroundStyle(QMXTheme.textSecondary)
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
                        let totalDocCount = store.wikiCounts["doc", default: recentDocs.count]
                        HStack(alignment: .firstTextBaseline) {
                            Text("最近活文档")
                                .font(.system(size: 18.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textPrimary)
                            Spacer()
                            if totalDocCount > 0 {
                                Button("全部 \(totalDocCount) 篇 →") {
                                    filter = .docs
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            }
                        }
                        .padding(.bottom, 8)
                        Divider().opacity(0.7)

                        if recentDocs.isEmpty {
                            HStack(spacing: 12) {
                                Text("还没有文档，可从顶栏新建，或直接写今日日记。")
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .fixedSize(horizontal: false, vertical: true)
                                Spacer(minLength: 8)
                                Button("写今日日记 →") {
                                    Task { await createOrOpenTodayJournal() }
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                                .fixedSize()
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

                    // Section 4: Recent Smart Tables
                    VStack(alignment: .leading, spacing: 0) {
                        let totalSheetCount = store.sheetSummaries.count
                        HStack(alignment: .firstTextBaseline) {
                            Text("最近智能表")
                                .font(.system(size: 18.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textPrimary)
                            Spacer()
                            if totalSheetCount > 0 {
                                Button("全部 \(totalSheetCount) 张 →") {
                                    filter = .sheets
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            }
                        }
                        .padding(.bottom, 8)
                        Divider().opacity(0.7)

                        if store.sheetSummaries.isEmpty {
                            HStack(spacing: 12) {
                                Text("还没有智能表，可一键新建空白表，或导入 CSV / XLSX。")
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .fixedSize(horizontal: false, vertical: true)
                                Spacer(minLength: 8)
                                Button("新建空白表格 →") {
                                    filter = .sheets
                                    Task { @MainActor in await createSheetDirectly() }
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                                .fixedSize()
                            }
                            .padding(.vertical, 12)
                            Divider().opacity(0.55)
                        } else {
                            ForEach(Array(store.sheetSummaries.prefix(4))) { sheet in
                                HStack(alignment: .center, spacing: 10) {
                                    Image(systemName: "tablecells")
                                        .font(.system(size: 12.5))
                                        .foregroundStyle(QMXTheme.textSecondary)
                                    Text(sheet.title)
                                        .font(.system(size: 14.5, weight: .medium))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Spacer(minLength: 8)
                                    Text("\(sheet.rowCount) 行 · \(sheet.columnCount) 列")
                                        .font(.system(size: 12, design: .monospaced))
                                        .foregroundStyle(QMXTheme.textTertiary)
                                        .monospacedDigit()
                                    Button("打开 →") {
                                        navigate(to: .sheets, selecting: sheet.path)
                                        Task { await store.loadSheet(path: sheet.path) }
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

    var wikiEmptyView: some View {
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

    var artifactsEmptyView: some View {
        VStack(spacing: 0) {
            QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                HStack(spacing: QMXSpacing.sm) {
                    focusModeToggleButton
                    Text("产物库 · 全部 \(countFor(.artifacts)) 项")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Spacer(minLength: QMXSpacing.sm)
                    Button {
                        filter = .sources
                    } label: {
                        Text(widthClass == .compact ? "来源库 →" : "切换至来源库 →")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.accent)
                    }
                    .buttonStyle(.plain)
                    .fixedSize()
                }
            }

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

    func loadTodayHubData() async {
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
        await store.loadSheetIndex()
    }

    func todayTelemetryStrip(
        eventCount: Int,
        runningCount: Int,
        totalTaskCount: Int,
        docCount: Int,
        sheetCount: Int
    ) -> some View {
        HStack(spacing: 10) {
            todayMetricTile(
                label: "今日日程",
                value: "\(eventCount)",
                detail: calendarAuthorized ? "已同步" : "去授权",
                dotColor: calendarAuthorized ? QMXTheme.accent : QMXTheme.textTertiary
            ) {
                if !calendarAuthorized {
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "general")
                }
            }
            todayMetricTile(
                label: "后台任务",
                value: runningCount > 0 ? "\(runningCount)" : "\(totalTaskCount)",
                detail: runningCount > 0 ? "运行中" : "累计记录",
                dotColor: runningCount > 0 ? QMXTheme.success : QMXTheme.textTertiary
            ) {
                filter = .tasks
            }
            todayMetricTile(
                label: "活文档",
                value: "\(docCount)",
                detail: "⌘2 切换",
                dotColor: QMXTheme.accent
            ) {
                filter = .docs
            }
            todayMetricTile(
                label: "智能表",
                value: "\(sheetCount)",
                detail: "⌘3 切换",
                dotColor: QMXTheme.accent
            ) {
                filter = .sheets
            }
        }
    }

    func todayMetricTile(
        label: String,
        value: String,
        detail: String,
        dotColor: Color,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Circle()
                        .fill(dotColor)
                        .frame(width: 6, height: 6)
                    Text(label)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                    Spacer(minLength: 0)
                }
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(value)
                        .font(.system(size: 20, weight: .semibold, design: .monospaced))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .monospacedDigit()
                    Text(detail)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(QMXTheme.listSurface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    var shortTodayMonthDay: String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "M月d日"
        return formatter.string(from: Date())
    }

    var todayFullDateLabel: String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "M月d日 EEE"
        return formatter.string(from: Date())
    }

    var todayJournalHeading: String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "yyyy年M月d日 EEE"
        return formatter.string(from: Date())
    }

    func eventTimeRange(_ event: TodayCalendarEvent) -> String {
        if event.isAllDay { return "全天" }
        return "\(timeLabel(event.startDate)) – \(timeLabel(event.endDate))"
    }

    func createOrOpenTodayJournal() async {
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

}
