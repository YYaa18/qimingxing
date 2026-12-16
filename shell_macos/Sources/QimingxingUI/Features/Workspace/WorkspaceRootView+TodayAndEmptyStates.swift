import AppKit
import EventKit
import SwiftUI

extension WorkspaceRootView {
    // MARK: Today Desk (Wide 2-Column Editorial Command Desk)

    var todayHubView: some View {
        let parkedApprovals = brainClient.backgroundTasks.filter {
            $0.status == "waiting_approval" && $0.pendingApproval != nil
        }
        let snapshot = TodayDeskSnapshot.build(
            items: store.items,
            parkedApprovals: parkedApprovals
        )
        let runningTasks = snapshot.runningTasks
        let allThreadsToday = allThreads.filter { Calendar.current.isDateInToday($0.updatedAt) }
        let displayThreads = allThreadsToday.isEmpty ? Array(allThreads.prefix(4)) : Array(allThreadsToday.prefix(5))
        let todayArtifacts = store.items
            .filter { $0.kind == .artifact && Calendar.current.isDateInToday($0.updatedAt) }
            .sorted { $0.updatedAt > $1.updatedAt }
        let displayArtifacts = todayArtifacts.isEmpty
            ? Array(store.items.filter { $0.kind == .artifact }.sorted { $0.updatedAt > $1.updatedAt }.prefix(3))
            : Array(todayArtifacts.prefix(4))
        let docCount = store.wikiCounts["doc", default: recentDocs.count]

        return VStack(spacing: 0) {
                // Single 44pt Top Bar aligned pixel-for-pixel with Sidebar header
                QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                    HStack(spacing: QMXSpacing.sm) {
                        HStack(spacing: 7) {
                            Circle()
                                .fill(QMXTheme.spaceToday)
                                .frame(width: 7, height: 7)
                            Text("今天")
                                .font(QMXTypography.cardTitle)
                                .foregroundStyle(QMXTheme.textPrimary)
                        }

                        if widthClass != .compact && !runningTasks.isEmpty {
                            HStack(spacing: 5) {
                                QMXRingSpinner(size: 10.5, lineWidth: 1.5, color: QMXTheme.accent)
                                Text("\(runningTasks.count) 项任务推进中")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.accent)
                                    .monospacedDigit()
                            }
                            .padding(.leading, 6)
                        }

                        Spacer(minLength: QMXSpacing.sm)

                        QMXDropdownButton(
                            variant: .secondary,
                            options: [
                                QMXDropdownOption(
                                    id: "new_doc",
                                    title: "新建文档",
                                    icon: "doc.badge.plus",
                                    iconColor: QMXTheme.spaceDocs,
                                    shortcut: "⌘N"
                                ) {
                                    filter = .docs
                                    Task { await createNewWikiDocument() }
                                },
                                QMXDropdownOption(
                                    id: "new_sheet",
                                    title: "新建智能表",
                                    icon: "tablecells",
                                    iconColor: QMXTheme.spaceSheets
                                ) {
                                    filter = .sheets
                                    Task { @MainActor in await createSheetDirectly() }
                                },
                                QMXDropdownOption(
                                    id: "today_journal",
                                    title: "写今日日记",
                                    icon: "calendar",
                                    iconColor: QMXTheme.spaceToday,
                                    isDividerBefore: true
                                ) {
                                    Task { await createOrOpenTodayJournal() }
                                },
                            ],
                            minMenuWidth: 196
                        ) {
                            HStack(spacing: QMXSpacing.xs) {
                                Image(systemName: "plus")
                                    .font(QMXTypography.label)
                                if widthClass != .compact {
                                    Text("新建")
                                        .font(QMXTypography.label)
                                }
                            }
                        }
                        .help("新建文档、表格或今日日记")

                        Button {
                            NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                        } label: {
                            HStack(spacing: 6) {
                                Text("快速提问")
                                    .font(QMXTypography.label)
                                if widthClass == .wide {
                                    Text("⌥Space")
                                        .font(QMXTypography.monoLabel)
                                        .opacity(0.72)
                                }
                            }
                        }
                        .buttonStyle(.qmxProminent)
                        .help("打开快速提问 (⌥Space)")
                    }
                }
                .background(QMXTheme.surface)
                .overlay(alignment: .bottom) {
                    Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                }
                .zIndex(2)

                // Spacious Wide Editorial Canvas
                GeometryReader { proxy in
                    let isTwoColumn = proxy.size.width >= 660
                    let railWidth: CGFloat = proxy.size.width >= 880 ? 304 : 264

                    ScrollView {
                        VStack(alignment: .leading, spacing: 18) {
                            // 1. Editorial Greeting Masthead + Architectural Date Block
                            todayDeskMasthead(
                                parkedApprovals: parkedApprovals,
                                waitingActionTasks: snapshot.waitingActionTasks,
                                runningTasks: runningTasks,
                                todayThreadCount: allThreadsToday.count,
                                latestDoc: recentDocs.first,
                                latestThread: displayThreads.first,
                                latestArtifact: displayArtifacts.first
                            )

                            // 2. Unified Precision Pulse Bar
                            todayTelemetryStrip(
                                parkedApprovalCount: parkedApprovals.count + snapshot.waitingActionTasks.count,
                                runningCount: runningTasks.count,
                                deliverableCount: displayArtifacts.count + snapshot.recentDeliverableTasks.count,
                                todayThreadCount: allThreadsToday.count,
                                docCount: docCount,
                                sheetCount: store.sheetSummaries.count,
                                eventCount: todayEvents.count
                            )

                            // 3. Asymmetric 2-Column Workbench Bento (>= 660pt) / Single Column (Narrow)
                            if isTwoColumn {
                                HStack(alignment: .top, spacing: 16) {
                                    todayPrimaryFlowColumn(
                                        parkedApprovals: parkedApprovals,
                                        snapshot: snapshot,
                                        displayThreads: displayThreads,
                                        showingTodayThreadsOnly: !allThreadsToday.isEmpty,
                                        displayArtifacts: displayArtifacts,
                                        showingTodayArtifactsOnly: !todayArtifacts.isEmpty
                                    )
                                    .frame(maxWidth: .infinity, alignment: .topLeading)

                                    todayContextRailColumn(
                                        totalDocCount: docCount
                                    )
                                    .frame(width: railWidth, alignment: .topLeading)
                                }
                            } else {
                                VStack(alignment: .leading, spacing: 16) {
                                    todayPrimaryFlowColumn(
                                        parkedApprovals: parkedApprovals,
                                        snapshot: snapshot,
                                        displayThreads: displayThreads,
                                        showingTodayThreadsOnly: !allThreadsToday.isEmpty,
                                        displayArtifacts: displayArtifacts,
                                        showingTodayArtifactsOnly: !todayArtifacts.isEmpty
                                    )
                                    todayContextRailColumn(
                                        totalDocCount: docCount
                                    )
                                }
                            }
                        }
                        .padding(.horizontal, QMXSpacing.pageInset)
                        .padding(.top, 24)
                        .padding(.bottom, 44)
                        .frame(maxWidth: 960, alignment: .leading)
                        .frame(maxWidth: .infinity, alignment: .center)
                    }
                    .scrollIndicators(.hidden)
                    .clipped()
                }
                .clipped()
            }
            .background(QMXTheme.surface)
    }

    private func todayDeskMasthead(
        parkedApprovals: [BackgroundTaskItem],
        waitingActionTasks: [WorkspaceItem],
        runningTasks: [WorkspaceItem],
        todayThreadCount: Int,
        latestDoc: WikiPageSummary?,
        latestThread: WorkspaceThread?,
        latestArtifact: WorkspaceItem?
    ) -> some View {
        let totalPendingAttention = parkedApprovals.count + waitingActionTasks.count
        let summaryLine: String = {
            if let firstApproval = parkedApprovals.first {
                let extra = totalPendingAttention > 1 ? " 等 \(totalPendingAttention) 项" : ""
                return "「\(firstApproval.title)」\(extra)正在等待你确认，处理后即可继续推进。"
            }
            if let firstWaiting = waitingActionTasks.first {
                let extra = waitingActionTasks.count > 1 ? " 等 \(waitingActionTasks.count) 项" : ""
                return "「\(firstWaiting.title)」\(extra)正在等待你补充或确认，处理后即可继续推进。"
            }
            if let firstRunning = runningTasks.first {
                let extra = runningTasks.count > 1 ? " 等 \(runningTasks.count) 项任务" : ""
                return "「\(firstRunning.title)」\(extra)正在推进中，完成后会自动沉淀到最新成果。"
            }
            if let doc = latestDoc {
                return "上次编辑了「\(doc.title)」，可以直接继续，或按 ⌥Space 开启新对话。"
            }
            if let artifact = latestArtifact {
                return "最新成果「\(artifact.title)」已就绪，点击即可查看或继续完善。"
            }
            if let thread = latestThread {
                return "上次对话「\(thread.displayTitle)」共 \(thread.turnCount) 轮，可随时继续或沉淀为文档。"
            }
            if todayThreadCount > 0 {
                return "今天已进行 \(todayThreadCount) 场对话，随时可将关键结论沉淀为文档。"
            }
            return "当前没有待处理事项，随时按 ⌥Space 快速提问，或新建文档与智能表开始。"
        }()

        return HStack(alignment: .bottom, spacing: 20) {
            VStack(alignment: .leading, spacing: 7) {
                Text(todayGreetingTitle)
                    .font(.system(size: 26, weight: .bold))
                    .tracking(-0.4)
                    .foregroundStyle(QMXTheme.textPrimary)

                HStack(alignment: .center, spacing: 12) {
                    Text(summaryLine)
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)

                    if let firstApproval = parkedApprovals.first,
                       let taskItem = store.items.first(where: {
                           $0.kind == .task
                               && TodayDeskSnapshot.canonicalTaskKey(for: $0)
                                   == TodayDeskSnapshot.canonicalTaskID(firstApproval.taskId)
                       }) {
                        Button("查看待确认 →") {
                            navigate(to: .tasks, selecting: WorkspaceEntry.item(taskItem).id)
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.warning)
                        .fixedSize()
                    } else if let firstWaiting = waitingActionTasks.first {
                        Button("去处理 →") {
                            navigate(to: .tasks, selecting: WorkspaceEntry.item(firstWaiting).id)
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.warning)
                        .fixedSize()
                    } else if let firstRunning = runningTasks.first {
                        Button("查看进度 →") {
                            navigate(to: .tasks, selecting: WorkspaceEntry.item(firstRunning).id)
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .fixedSize()
                    } else if let doc = latestDoc {
                        Button("继续上次 →") {
                            navigate(to: .docs, selecting: doc.path)
                            Task { await store.openWikiPage(doc.path) }
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .fixedSize()
                    } else if let artifact = latestArtifact {
                        Button("查看成果 →") {
                            navigate(to: .artifacts, selecting: WorkspaceEntry.item(artifact).id)
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .fixedSize()
                    } else if let thread = latestThread {
                        Button("继续上次 →") {
                            navigate(to: .conversations, selecting: WorkspaceEntry.thread(thread).id)
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .fixedSize()
                    }
                }
            }

            Spacer(minLength: 16)

            // Quiet architectural date signature
            VStack(alignment: .trailing, spacing: 2) {
                Text(shortTodayMonthDay)
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .monospacedDigit()
                Text(todayWeekdayAndWeekLabel)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
            }
            .fixedSize()
        }
    }

    private func todayPrimaryFlowColumn(
        parkedApprovals: [BackgroundTaskItem],
        snapshot: TodayDeskSnapshot,
        displayThreads: [WorkspaceThread],
        showingTodayThreadsOnly: Bool,
        displayArtifacts: [WorkspaceItem],
        showingTodayArtifactsOnly: Bool
    ) -> some View {
        let waitingActionTasks = snapshot.waitingActionTasks
        let runningTasks = snapshot.runningTasks
        let recentDeliverables = snapshot.recentDeliverableTasks
        let demotedHistory = snapshot.demotedHistoryTasks
        let hasDeliverables = !displayArtifacts.isEmpty || !recentDeliverables.isEmpty

        return VStack(alignment: .leading, spacing: 16) {
            // 1. 待确认（最高优先级：待审批 + 待补充输入）
            if !parkedApprovals.isEmpty {
                TodayAsyncApprovalCard(
                    brainClient: brainClient,
                    tasks: parkedApprovals
                )
            }

            if !waitingActionTasks.isEmpty {
                TodaySurfaceCard(
                    title: "待你处理",
                    subtitle: "\(waitingActionTasks.count) 项待确认",
                    trailingActionTitle: "全部任务 →",
                    onTrailingAction: { filter = .tasks }
                ) {
                    VStack(spacing: 0) {
                        ForEach(Array(waitingActionTasks.prefix(4).enumerated()), id: \.element.id) { idx, task in
                            if idx > 0 {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            todayFinishedTaskRow(task)
                        }
                    }
                }
            }

            // 2. 正在推进（仅在有运行中任务，或完全无任务且无其他成果时展示）
            if !runningTasks.isEmpty {
                TodaySurfaceCard(
                    title: "正在推进",
                    subtitle: "\(runningTasks.count) 项运行中",
                    trailingActionTitle: "全部任务 →",
                    onTrailingAction: { filter = .tasks }
                ) {
                    VStack(spacing: 0) {
                        ForEach(Array(runningTasks.prefix(3).enumerated()), id: \.element.id) { idx, task in
                            if idx > 0 {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            todayRunningTaskRow(task)
                        }
                    }
                }
            } else if parkedApprovals.isEmpty && waitingActionTasks.isEmpty && !hasDeliverables && displayThreads.isEmpty {
                TodaySurfaceCard(
                    title: "开始今天的工作",
                    subtitle: nil,
                    trailingActionTitle: nil,
                    onTrailingAction: nil
                ) {
                    TodayEmptyRow(
                        message: "暂无待处理任务或记录，可在快速提问中直接发起研究、整理或生成文档。",
                        actionTitle: "快速提问 →"
                    ) {
                        NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                    }
                }
            }

            // 3. 最新成果（验收通过的交付物与最新产出）
            if hasDeliverables {
                TodaySurfaceCard(
                    title: showingTodayArtifactsOnly ? "今日成果" : "最新成果",
                    subtitle: "\(displayArtifacts.count + min(recentDeliverables.count, 3)) 项",
                    trailingActionTitle: displayArtifacts.isEmpty ? "全部任务 →" : "全部产物 →",
                    onTrailingAction: { filter = displayArtifacts.isEmpty ? .tasks : .artifacts }
                ) {
                    VStack(spacing: 0) {
                        ForEach(Array(displayArtifacts.enumerated()), id: \.element.id) { idx, artifact in
                            if idx > 0 {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            todayArtifactRow(artifact)
                        }
                        ForEach(Array(recentDeliverables.prefix(3).enumerated()), id: \.element.id) { idx, task in
                            if idx > 0 || !displayArtifacts.isEmpty {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            todayFinishedTaskRow(task)
                        }
                    }
                }
            }

            // 4. 继续上次 · 最近对话
            TodaySurfaceCard(
                title: showingTodayThreadsOnly ? "今日对话" : "继续上次",
                subtitle: displayThreads.isEmpty ? nil : "\(displayThreads.count) 场",
                trailingActionTitle: allThreads.isEmpty ? nil : "全部对话 →",
                onTrailingAction: { filter = .conversations }
            ) {
                if displayThreads.isEmpty {
                    TodayEmptyRow(
                        message: "今天还没有对话记录，随时按 ⌥Space 开始一次交流。",
                        actionTitle: "开始对话 →"
                    ) {
                        NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                    }
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(displayThreads.enumerated()), id: \.element.id) { idx, thread in
                            if idx > 0 {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            todayThreadRow(thread)
                        }
                    }
                }
            }

            // 5. 降级区：历史失败 / 未通过验收 / 已取消任务（默认收起，不挤占首屏主动作）
            if !demotedHistory.isEmpty {
                TodayDemotedHistorySection(
                    tasks: demotedHistory,
                    failedOrDraftCount: snapshot.failedOrDraftHistoryCount,
                    onSelectTask: { task in
                        navigate(to: .tasks, selecting: WorkspaceEntry.item(task).id)
                    },
                    onOpenAllTasks: { filter = .tasks }
                )
            }
        }
    }

    private func todayContextRailColumn(totalDocCount: Int) -> some View {
        let hasActiveEvents = calendarAuthorized && !todayEvents.isEmpty
        return VStack(alignment: .leading, spacing: 16) {
            // 有日程时置顶展示；空日程或未授权时降级到底部紧凑一行，不占主区域
            if hasActiveEvents {
                TodaySurfaceCard(
                    title: "今日日程",
                    subtitle: "\(todayEvents.count) 项",
                    trailingActionTitle: nil,
                    onTrailingAction: nil
                ) {
                    VStack(spacing: 0) {
                        ForEach(Array(todayEvents.enumerated()), id: \.element.id) { idx, event in
                            if idx > 0 {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            todayEventRow(event)
                        }
                    }
                }
            }

            // Card 2: Recent Docs & Daily Journal
            TodaySurfaceCard(
                title: "最近文档",
                subtitle: totalDocCount > 0 ? "\(totalDocCount) 篇" : nil,
                trailingActionTitle: totalDocCount > 0 ? "全部 →" : "写日记 →",
                onTrailingAction: {
                    if totalDocCount > 0 {
                        filter = .docs
                    } else {
                        Task { await createOrOpenTodayJournal() }
                    }
                }
            ) {
                if recentDocs.isEmpty {
                    TodayEmptyRow(
                        message: "还没有文档，可以从今日日记开始记录工作脉络。",
                        actionTitle: "写今日日记 →"
                    ) {
                        Task { await createOrOpenTodayJournal() }
                    }
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(recentDocs.prefix(4).enumerated()), id: \.element.id) { idx, doc in
                            if idx > 0 {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            TodayHoverRow {
                                navigate(to: .docs, selecting: doc.path)
                                Task { await store.openWikiPage(doc.path) }
                            } content: {
                                HStack(spacing: 10) {
                                    Image(systemName: "doc.text")
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(QMXTheme.spaceDocs)
                                        .frame(width: 16)
                                    Text(doc.title)
                                        .font(QMXTypography.body)
                                        .fontWeight(.medium)
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Spacer(minLength: 6)
                                    Text(doc.originLabel)
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(QMXTheme.textTertiary)
                                }
                            }
                        }
                        Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                        TodayHoverRow {
                            Task { await createOrOpenTodayJournal() }
                        } content: {
                            HStack(spacing: 8) {
                                Image(systemName: "square.and.pencil")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.accent)
                                    .frame(width: 16)
                                Text("打开今日日记")
                                    .font(QMXTypography.label)
                                    .foregroundStyle(QMXTheme.accent)
                                Spacer()
                            }
                        }
                    }
                }
            }

            // Card 3: Recent Smart Tables
            TodaySurfaceCard(
                title: "最近智能表",
                subtitle: store.sheetSummaries.isEmpty ? nil : "\(store.sheetSummaries.count) 张",
                trailingActionTitle: store.sheetSummaries.isEmpty ? nil : "全部 →",
                onTrailingAction: { filter = .sheets }
            ) {
                if store.sheetSummaries.isEmpty {
                    TodayEmptyRow(
                        message: "还没有智能表，支持新建空白表或导入 CSV / XLSX。",
                        actionTitle: "新建空白表 →"
                    ) {
                        filter = .sheets
                        Task { @MainActor in await createSheetDirectly() }
                    }
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(store.sheetSummaries.prefix(4).enumerated()), id: \.element.id) { idx, sheet in
                            if idx > 0 {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                            }
                            TodayHoverRow {
                                navigate(to: .sheets, selecting: sheet.path)
                                Task { await store.loadSheet(path: sheet.path) }
                            } content: {
                                HStack(spacing: 10) {
                                    Image(systemName: "tablecells")
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(QMXTheme.spaceSheets)
                                        .frame(width: 16)
                                    Text(sheet.title)
                                        .font(QMXTypography.body)
                                        .fontWeight(.medium)
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Spacer(minLength: 6)
                                    Text("\(sheet.rowCount) 行 · \(sheet.columnCount) 列")
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(QMXTheme.textTertiary)
                                        .monospacedDigit()
                                }
                            }
                        }
                    }
                }
            }

            // 空日程或日历未授权时收进底部紧凑一行，不占主区域
            if !hasActiveEvents {
                HStack(spacing: 8) {
                    Image(systemName: "calendar")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(calendarAuthorized ? "今日暂无日程" : "日历未授权")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                    Spacer(minLength: 6)
                    if !calendarAuthorized {
                        Button("去设置授权 →") {
                            NotificationCenter.default.post(name: .qmxOpenSettings, object: "general")
                        }
                        .buttonStyle(.plain)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.accent)
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                        .fill(QMXTheme.surface)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
                )
            }
        }
    }

    private func todayRunningTaskRow(_ task: WorkspaceItem) -> some View {
        let phase = taskPhaseIndex(task)
        let phaseLabel: String = {
            switch phase {
            case 0: return "规划中"
            case 2: return "验收中"
            default: return "执行中"
            }
        }()
        return TodayHoverRow {
            navigate(to: .tasks, selecting: WorkspaceEntry.item(task).id)
        } content: {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    QMXRingSpinner(size: 11.5, lineWidth: 1.75, color: QMXTheme.accent)
                    Text(task.title)
                        .font(QMXTypography.rowTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Spacer(minLength: 8)
                    Text("\(phaseLabel) · \(task.progress)%")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .monospacedDigit()
                }

                let stepSummary = task.body.trimmingCharacters(in: .whitespacesAndNewlines)
                if !stepSummary.isEmpty {
                    Text(stepSummary)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                        .padding(.leading, 21)
                }

                HStack(spacing: 6) {
                    Capsule()
                        .fill(phase >= 0 ? QMXTheme.accent.opacity(0.45) : QMXTheme.surfaceMuted)
                        .frame(height: 3)
                    Capsule()
                        .fill(phase >= 1 ? QMXTheme.accent.opacity(0.85) : QMXTheme.surfaceMuted)
                        .frame(height: 3)
                    Capsule()
                        .fill(phase >= 2 ? QMXTheme.accent : QMXTheme.surfaceMuted)
                        .frame(height: 3)
                }
                .padding(.leading, 21)
            }
        }
    }

    private func todayFinishedTaskRow(_ task: WorkspaceItem) -> some View {
        let assessment = TaskDeliveryAssessment.assess(task)
        return TodayHoverRow {
            navigate(to: .tasks, selecting: WorkspaceEntry.item(task).id)
        } content: {
            HStack(spacing: 10) {
                Circle()
                    .fill(assessment.statusColor)
                    .frame(width: 6, height: 6)
                Text(task.title)
                    .font(QMXTypography.body)
                    .fontWeight(.medium)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 8)
                Text(assessment.shortBadgeLabel)
                    .font(QMXTypography.caption)
                    .foregroundStyle(assessment.isDraft && assessment.category != .cancelled ? QMXTheme.danger : QMXTheme.textTertiary)
                    .fixedSize()
                Text(dateLabel(task.updatedAt))
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
            }
        }
    }

    private func todayThreadRow(_ thread: WorkspaceThread) -> some View {
        let snippet = thread.preview
        return TodayHoverRow {
            navigate(to: .conversations, selecting: WorkspaceEntry.thread(thread).id)
        } content: {
            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "bubble.left.and.bubble.right")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.spaceConversations)
                        .frame(width: 16)
                    Text(thread.displayTitle)
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Spacer(minLength: 8)
                    Text("\(thread.turnCount) 轮 · \(timeLabel(thread.updatedAt))")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                        .fixedSize()
                }
                if !snippet.isEmpty {
                    Text(snippet)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                        .padding(.leading, 24)
                }
            }
        }
    }

    private func todayArtifactRow(_ artifact: WorkspaceItem) -> some View {
        let pathHint = artifact.path.isEmpty ? artifact.body : artifact.path
        return TodayHoverRow {
            navigate(to: .artifacts, selecting: WorkspaceEntry.item(artifact).id)
        } content: {
            HStack(spacing: 10) {
                Image(systemName: "doc.richtext")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.spaceArtifacts)
                    .frame(width: 16)
                VStack(alignment: .leading, spacing: 2) {
                    Text(artifact.title)
                        .font(QMXTypography.body)
                        .fontWeight(.medium)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    if !pathHint.isEmpty {
                        Text(pathHint)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                }
                Spacer(minLength: 8)
                Text(timeLabel(artifact.updatedAt))
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
            }
        }
    }

    private func todayEventRow(_ event: TodayCalendarEvent) -> some View {
        let ended = !event.isAllDay && event.endDate < Date()
        return HStack(alignment: .center, spacing: 10) {
            RoundedRectangle(cornerRadius: 1.5, style: .continuous)
                .fill(ended ? QMXTheme.surfaceMuted : QMXTheme.spaceToday)
                .frame(width: 3, height: 26)
            VStack(alignment: .leading, spacing: 2) {
                Text(event.title)
                    .font(QMXTypography.body)
                    .fontWeight(ended ? .regular : .medium)
                    .foregroundStyle(ended ? QMXTheme.textSecondary : QMXTheme.textPrimary)
                    .strikethrough(ended, color: QMXTheme.textTertiary)
                    .lineLimit(1)
                Text(eventTimeRange(event))
                    .font(QMXTypography.caption)
                    .foregroundStyle(ended ? QMXTheme.textTertiary : QMXTheme.textSecondary)
                    .monospacedDigit()
            }
            Spacer(minLength: 6)
            if ended {
                Text("已结束")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            } else {
                Button("简报 →") {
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
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.accent)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 11)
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
        parkedApprovalCount: Int,
        runningCount: Int,
        deliverableCount: Int,
        todayThreadCount: Int,
        docCount: Int,
        sheetCount: Int,
        eventCount: Int
    ) -> some View {
        let primaryActionMetric: (label: String, value: String, detail: String, dotColor: Color, action: () -> Void) = {
            if parkedApprovalCount > 0 {
                return (
                    label: "待确认",
                    value: "\(parkedApprovalCount)",
                    detail: "需立即处理",
                    dotColor: QMXTheme.warning,
                    action: { filter = .tasks }
                )
            }
            if runningCount > 0 {
                return (
                    label: "正在推进",
                    value: "\(runningCount)",
                    detail: "运行中",
                    dotColor: QMXTheme.success,
                    action: { filter = .tasks }
                )
            }
            return (
                label: "最新成果",
                value: "\(deliverableCount)",
                detail: deliverableCount > 0 ? "可查看" : "暂无",
                dotColor: deliverableCount > 0 ? QMXTheme.spaceArtifacts : QMXTheme.textTertiary,
                action: { filter = .artifacts }
            )
        }()

        let items: [(label: String, value: String, detail: String, dotColor: Color, action: () -> Void)] = [
            primaryActionMetric,
            (
                label: "今日对话",
                value: "\(todayThreadCount)",
                detail: "⌘5 切换",
                dotColor: QMXTheme.spaceConversations,
                action: { filter = .conversations }
            ),
            (
                label: "文档与表格",
                value: "\(docCount + sheetCount)",
                detail: "\(docCount) 篇 · \(sheetCount) 张",
                dotColor: QMXTheme.spaceDocs,
                action: { filter = .docs }
            ),
            (
                label: "今日日程",
                value: calendarAuthorized ? "\(eventCount)" : "—",
                detail: calendarAuthorized ? (eventCount > 0 ? "已同步" : "今日空闲") : "未授权",
                dotColor: (calendarAuthorized && eventCount > 0) ? QMXTheme.spaceToday : QMXTheme.textTertiary,
                action: {
                    if !calendarAuthorized {
                        NotificationCenter.default.post(name: .qmxOpenSettings, object: "general")
                    }
                }
            ),
        ]

        return ViewThatFits(in: .horizontal) {
            // Wide layout: single unified 4-column precision instrument strip
            HStack(spacing: 0) {
                ForEach(Array(items.enumerated()), id: \.offset) { idx, item in
                    if idx > 0 {
                        Rectangle()
                            .fill(QMXTheme.hairline)
                            .frame(width: 0.75)
                            .padding(.vertical, 12)
                    }
                    TodayMetricCell(
                        label: item.label,
                        value: item.value,
                        detail: item.detail,
                        dotColor: item.dotColor,
                        minCellWidth: 144,
                        action: item.action
                    )
                }
            }
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .fill(QMXTheme.cardSurface)
                    .shadow(color: QMXTheme.cardShadow.opacity(0.45), radius: 6, y: 2)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .strokeBorder(QMXTheme.cardBorder, lineWidth: 0.75)
            )
            .clipShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))

            // Narrow layout: clean 2x2 grid so zero labels ever truncate
            VStack(spacing: 0) {
                HStack(spacing: 0) {
                    TodayMetricCell(
                        label: items[0].label,
                        value: items[0].value,
                        detail: items[0].detail,
                        dotColor: items[0].dotColor,
                        action: items[0].action
                    )
                    Rectangle().fill(QMXTheme.hairline).frame(width: 0.75)
                    TodayMetricCell(
                        label: items[1].label,
                        value: items[1].value,
                        detail: items[1].detail,
                        dotColor: items[1].dotColor,
                        action: items[1].action
                    )
                }
                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                HStack(spacing: 0) {
                    TodayMetricCell(
                        label: items[2].label,
                        value: items[2].value,
                        detail: items[2].detail,
                        dotColor: items[2].dotColor,
                        action: items[2].action
                    )
                    Rectangle().fill(QMXTheme.hairline).frame(width: 0.75)
                    TodayMetricCell(
                        label: items[3].label,
                        value: items[3].value,
                        detail: items[3].detail,
                        dotColor: items[3].dotColor,
                        action: items[3].action
                    )
                }
            }
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .fill(QMXTheme.cardSurface)
                    .shadow(color: QMXTheme.cardShadow.opacity(0.45), radius: 6, y: 2)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .strokeBorder(QMXTheme.cardBorder, lineWidth: 0.75)
            )
            .clipShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))
        }
    }

    var todayGreetingTitle: String {
        let hour = Calendar.current.component(.hour, from: Date())
        switch hour {
        case 5..<12: return "早上好"
        case 12..<14: return "中午好"
        case 14..<18: return "下午好"
        default: return "晚上好"
        }
    }

    var todayWeekdayAndWeekLabel: String {
        let now = Date()
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "EEEE"
        let week = Calendar.current.component(.weekOfYear, from: now)
        return "\(formatter.string(from: now)) · 第 \(week) 周"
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

// MARK: - Today Desk Visual Primitives

private struct TodayMetricCell: View {
    let label: String
    let value: String
    let detail: String
    let dotColor: Color
    var minCellWidth: CGFloat? = nil
    let action: () -> Void
    @State private var isHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 6) {
                    Circle()
                        .fill(dotColor)
                        .frame(width: 6, height: 6)
                    Text(label)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                        .fixedSize(horizontal: minCellWidth != nil, vertical: false)
                    Spacer(minLength: 4)
                    Image(systemName: "arrow.up.right")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .opacity(isHovered ? 0.9 : 0.0)
                }
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(value)
                        .font(.system(size: 20, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .monospacedDigit()
                        .fixedSize()
                    Text(detail)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                        .lineLimit(1)
                        .fixedSize(horizontal: minCellWidth != nil, vertical: false)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 14)
            .frame(minWidth: minCellWidth, maxWidth: .infinity, alignment: .leading)
            .background(isHovered ? QMXTheme.cardSurfaceHover : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                isHovered = hovering
            }
        }
    }
}

private struct TodaySurfaceCard<Content: View>: View {
    let title: String
    let subtitle: String?
    let trailingActionTitle: String?
    let onTrailingAction: (() -> Void)?
    @ViewBuilder let content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(title)
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                }
                Spacer(minLength: 8)
                if let trailingActionTitle, let onTrailingAction {
                    Button(trailingActionTitle, action: onTrailingAction)
                        .buttonStyle(.plain)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)

            Rectangle()
                .fill(QMXTheme.hairline)
                .frame(height: 0.75)

            content()
        }
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .fill(QMXTheme.cardSurface)
                .shadow(color: QMXTheme.cardShadow.opacity(0.45), radius: 6, y: 2)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .strokeBorder(QMXTheme.cardBorder, lineWidth: 0.75)
        )
        .clipShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))
    }
}

private struct TodayHoverRow<Content: View>: View {
    let action: () -> Void
    @ViewBuilder let content: () -> Content
    @State private var isHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            content()
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(isHovered ? QMXTheme.cardSurfaceHover : Color.clear)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                isHovered = hovering
            }
        }
    }
}

private struct TodayEmptyRow: View {
    let message: String
    let actionTitle: String?
    let action: (() -> Void)?

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            Text(message)
                .font(QMXTypography.body)
                .foregroundStyle(QMXTheme.textTertiary)
                .lineSpacing(3)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 8)
            if let actionTitle, let action {
                Button(actionTitle, action: action)
                    .buttonStyle(.plain)
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.accent)
                    .fixedSize()
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 14)
    }
}

/// Pure prioritization & deduplication model for the Today desk (B3).
struct TodayDeskSnapshot: Equatable {
    let parkedApprovalTaskIds: Set<String>
    let waitingActionTasks: [WorkspaceItem]
    let runningTasks: [WorkspaceItem]
    let recentDeliverableTasks: [WorkspaceItem]
    let demotedHistoryTasks: [WorkspaceItem]
    let failedOrDraftHistoryCount: Int

    static func build(
        items: [WorkspaceItem],
        parkedApprovals: [BackgroundTaskItem]
    ) -> TodayDeskSnapshot {
        let rawTasks = items
            .filter { $0.kind == .task }
            .sorted { $0.updatedAt > $1.updatedAt }

        var seenKeys: Set<String> = []
        var uniqueTasks: [WorkspaceItem] = []
        for task in rawTasks {
            let key = canonicalTaskKey(for: task)
            if seenKeys.insert(key).inserted {
                uniqueTasks.append(task)
            }
        }

        let parkedIds = Set(parkedApprovals.map { canonicalTaskID($0.taskId) })
        let nonParkedTasks = uniqueTasks.filter { !parkedIds.contains(canonicalTaskKey(for: $0)) }
        // B3 + A4: Share the exact same TaskDeliveryAssessment classification across Sidebar and Today.
        let waitingAction = nonParkedTasks.filter {
            TaskDeliveryAssessment.assess($0).category == .waitingAction
        }
        let running = nonParkedTasks.filter {
            TaskDeliveryAssessment.assess($0).category == .active
        }
        let deliverables = nonParkedTasks.filter {
            TaskDeliveryAssessment.assess($0).category == .verifiedSuccess
        }
        let demoted = nonParkedTasks.filter {
            let cat = TaskDeliveryAssessment.assess($0).category
            return cat == .failed || cat == .verificationFailed || cat == .cancelled
        }
        let failedOrDraftCount = demoted.filter {
            let cat = TaskDeliveryAssessment.assess($0).category
            return cat == .failed || cat == .verificationFailed
        }.count

        return TodayDeskSnapshot(
            parkedApprovalTaskIds: parkedIds,
            waitingActionTasks: waitingAction,
            runningTasks: running,
            recentDeliverableTasks: deliverables,
            demotedHistoryTasks: demoted,
            failedOrDraftHistoryCount: failedOrDraftCount
        )
    }

    static func canonicalTaskID(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.hasPrefix("task:") {
            return String(trimmed.dropFirst("task:".count))
        }
        if trimmed.hasPrefix("task_") {
            return String(trimmed.dropFirst("task_".count))
        }
        return trimmed
    }

    static func canonicalTaskKey(for item: WorkspaceItem) -> String {
        canonicalTaskID(item.id)
    }
}

/// Demoted collapsible section for failed, unverified-draft, or cancelled tasks.
private struct TodayDemotedHistorySection: View {
    let tasks: [WorkspaceItem]
    let failedOrDraftCount: Int
    let onSelectTask: (WorkspaceItem) -> Void
    let onOpenAllTasks: () -> Void

    @State private var isExpanded = false

    private var summaryLabel: String {
        if failedOrDraftCount > 0 {
            return "近期记录 · \(tasks.count) 项（含 \(failedOrDraftCount) 项未通过或失败）"
        }
        return "近期记录 · \(tasks.count) 项已取消或草稿"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) {
                        isExpanded.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: isExpanded ? "chevron.down" : "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text(summaryLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                Spacer(minLength: 8)

                Button("全部任务 →", action: onOpenAllTasks)
                    .buttonStyle(.plain)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            if isExpanded {
                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                VStack(spacing: 0) {
                    ForEach(Array(tasks.prefix(6).enumerated()), id: \.element.id) { idx, task in
                        if idx > 0 {
                            Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                        }
                        let assessment = TaskDeliveryAssessment.assess(task)
                        TodayHoverRow {
                            onSelectTask(task)
                        } content: {
                            HStack(spacing: 10) {
                                Circle()
                                    .fill(assessment.statusColor)
                                    .frame(width: 6, height: 6)
                                Text(task.title)
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textSecondary)
                                    .lineLimit(1)
                                Spacer(minLength: 8)
                                Text(assessment.shortBadgeLabel)
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(assessment.category == .cancelled ? QMXTheme.textTertiary : QMXTheme.danger)
                                    .fixedSize()
                            }
                        }
                    }
                }
            }
        }
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .fill(QMXTheme.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
    }
}
