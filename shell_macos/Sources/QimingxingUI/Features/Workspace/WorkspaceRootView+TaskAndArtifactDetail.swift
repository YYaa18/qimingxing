import AppKit
import SwiftUI

private enum TaskResultSectionTab: Hashable {
    case brief
    case deliverables
    case trajectory
}

private struct TaskDeliverableRowItem: Identifiable, Equatable {
    let id: String
    let name: String
    let path: String
    let formatLabel: String
    let sizeLabel: String
    let isPrimary: Bool
    let isDirectory: Bool
}

extension WorkspaceRootView {
    func itemDetail(_ item: WorkspaceItem) -> some View {
        let dirTarget = (item.bundlePath?.isEmpty == false) ? (item.bundlePath ?? "") : item.path
        let deliverables = item.kind == .task ? TaskDeliverablesResolver.resolve(for: item) : []
        let assessment = item.kind == .task ? TaskDeliveryAssessment.assess(item, deliverableCount: deliverables.count) : nil
        return VStack(spacing: 0) {
            QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                HStack(spacing: QMXSpacing.sm) {
                    focusModeToggleButton
                    if let assessment {
                        StatusDot(color: assessment.statusColor, size: 7)
                    }
                    Text("\(item.kind == .task ? (assessment?.statusLabel ?? "后台任务") : item.kind.label) · \(dateLabel(item.updatedAt))")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                        .lineLimit(1)
                        .truncationMode(.tail)
                    if item.kind == .artifact && widthClass != .compact {
                        originBadge(item.originLabel, isAI: item.isAIOrigin)
                            .fixedSize()
                    }
                    Spacer(minLength: QMXSpacing.sm)
                    let copyableBody = (item.resultBody?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)
                        ? (item.resultBody ?? "")
                        : item.body
                    if item.kind == .task, !copyableBody.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        let copyText = TaskDeliveryAssessment.copyableConclusionText(
                            for: item,
                            deliverableCount: deliverables.count
                        )
                        TaskCopyConclusionButton(
                            text: copyText,
                            isDraft: assessment?.isDraft ?? false,
                            compact: widthClass == .compact
                        )
                    }
                    if (item.kind == .task || item.kind == .artifact), !dirTarget.isEmpty {
                        if widthClass == .compact {
                            Button {
                                _ = DesktopActions().revealPath(dirTarget)
                            } label: {
                                Image(systemName: "folder")
                            }
                            .buttonStyle(.qmxIcon)
                            .help("打开产物目录")
                            .accessibilityLabel("打开产物目录")
                        } else {
                            Button("打开产物目录") {
                                _ = DesktopActions().revealPath(dirTarget)
                            }
                            .buttonStyle(.qmxProminent)
                        }
                    }
                }
            }
            .background(QMXTheme.surface)
            .zIndex(2)

            Divider().opacity(0.6)

            if item.kind == .task {
                let resolvedAssessment = assessment ?? TaskDeliveryAssessment.assess(item, deliverableCount: deliverables.count)
                TaskResultEditorialView(
                    item: item,
                    assessment: resolvedAssessment,
                    interceptionReason: taskInterceptionReason(item),
                    brainClient: brainClient,
                    onOpenTable: { table in
                        store.openCardTable(
                            table,
                            media: item.media,
                            contextTitle: "任务产物"
                        )
                    },
                    onOpenWikiTopic: { wikiPath in
                        navigate(to: .topics, selecting: wikiPath)
                        Task { await store.openWikiPage(wikiPath) }
                    }
                )
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: QMXSpacing.lg) {
                        Text(item.title)
                            .font(QMXTypography.documentTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)

                        itemBody(item)
                    }
                    .padding(.horizontal, QMXSpacing.xl)
                    .padding(.top, QMXSpacing.lg)
                    .padding(.bottom, QMXSpacing.xl)
                    .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                    .frame(maxWidth: .infinity, alignment: .center)
                }
                .scrollIndicators(.hidden)
                .clipped()
            }
        }
        .background(QMXTheme.surface)
    }

    @ViewBuilder
    func itemBody(_ item: WorkspaceItem) -> some View {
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
            EmptyView()

        case .artifact:
            artifactActions(item)
        }
    }

    @ViewBuilder
    func artifactActions(_ item: WorkspaceItem) -> some View {
        let deliverables = TaskDeliverablesResolver.resolve(for: item)
        if !deliverables.isEmpty {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                Text("交付产物")
                    .font(QMXTypography.sectionTitle)
                    .foregroundStyle(QMXTheme.textPrimary)

                TaskDeliverablesListView(deliverables: deliverables, showFullPath: true)
            }
        }
    }

    func taskStatusColor(_ status: String) -> Color {
        switch status {
        case "completed": return QMXTheme.success
        case "failed", "stalled": return QMXTheme.danger
        case "cancelled": return QMXTheme.textTertiary
        case "waiting_approval", "waiting_input": return QMXTheme.warning
        case "verifying": return QMXTheme.accent
        default: return QMXTheme.accent
        }
    }

    func taskPhaseIndex(_ item: WorkspaceItem) -> Int {
        switch item.status {
        case "queued", "planning": return 0
        case "verifying": return 2
        case "completed": return 3
        case "failed", "stalled", "cancelled":
            return item.progress >= 90 ? 2 : 1
        default: return 1
        }
    }

    func taskInterceptionReason(_ item: WorkspaceItem) -> String? {
        guard ["waiting_input", "waiting_approval", "failed", "stalled", "cancelled"]
            .contains(item.status) else { return nil }
        let raw = (item.blockReason?.isEmpty == false)
            ? (item.blockReason ?? "")
            : (item.watchdogReason ?? "")
        let cleaned = sanitizedTaskReason(raw)
        return cleaned.isEmpty ? nil : cleaned
    }

    func statusLabel(_ status: String) -> String {
        switch status {
        case "queued": return "排队中"
        case "planning": return "规划中"
        case "running": return "运行中"
        case "waiting_approval": return "已拦截 · 待审批"
        case "waiting_input": return "已拦截 · 待处理"
        case "verifying": return "验收中"
        case "completed": return "已完成"
        case "failed": return "执行失败"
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

// MARK: - Copy Action

private struct TaskCopyConclusionButton: View {
    let text: String
    var isDraft: Bool = false
    let compact: Bool
    @State private var copied = false

    var body: some View {
        Button {
            let pb = NSPasteboard.general
            pb.clearContents()
            pb.setString(text, forType: .string)
            copied = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                copied = false
            }
        } label: {
            if compact {
                Image(systemName: copied ? "checkmark" : "doc.on.doc")
                    .font(QMXTypography.label)
            } else {
                Text(copied ? "已复制" : (isDraft ? "复制草稿（含警示）" : "复制结论"))
                    .font(QMXTypography.label)
                    .foregroundStyle(copied ? QMXTheme.success : QMXTheme.textSecondary)
                    .padding(.horizontal, QMXSpacing.sm)
                    .frame(height: 28)
            }
        }
        .buttonStyle(.plain)
        .help(isDraft ? "复制草稿正文并自动附带未通过验收警示" : "复制任务结论正文")
        .accessibilityLabel(copied ? "已复制任务结论" : (isDraft ? "复制草稿（含警示）" : "复制结论"))
    }
}

// MARK: - Deliverable-First Editorial Task Detail

private struct TaskResultEditorialView: View {
    let item: WorkspaceItem
    let assessment: TaskDeliveryAssessment
    let interceptionReason: String?
    @ObservedObject var brainClient: BrainClient
    let onOpenTable: (QMXMarkdownTable) -> Void
    let onOpenWikiTopic: (String) -> Void

    @State private var compactSection: TaskResultSectionTab = .brief
    @State private var showOriginalRequest = false
    @State private var showTechnicalTrajectory = false

    private var statusLabel: String { assessment.statusLabel }
    private var statusColor: Color { assessment.statusColor }
    private var shortResultTitle: String { TaskPresentationFormatter.shortResultTitle(for: item) }
    private var expandableOriginalRequest: String? { TaskPresentationFormatter.expandableOriginalRequest(for: item) }

    private var isActiveTask: Bool {
        ["queued", "planning", "running", "verifying"].contains(item.status)
    }

    private var deliverables: [TaskDeliverableRowItem] {
        TaskDeliverablesResolver.resolve(for: item)
    }

    /// Keep visual media (images/audio/video) inline while avoiding duplicating
    /// ordinary file attachments already surfaced in the deliverables list.
    private var inlineVisualMedia: [MediaItem] {
        let deliverablePaths = Set(deliverables.map(\.path))
        return (item.media ?? []).filter { media in
            if media.kind == "image" || media.kind == "audio" || media.kind == "video" {
                return true
            }
            if media.isMarkdownTable {
                return false
            }
            let path = media.localPath.trimmingCharacters(in: .whitespacesAndNewlines)
            return !path.isEmpty && !deliverablePaths.contains(path)
        }
    }

    private var metaSummaryParts: [String] {
        var parts: [String] = []
        if isActiveTask {
            parts.append("进度 \(item.progress)%")
        }
        if !deliverables.isEmpty {
            parts.append(assessment.isDraft ? "\(deliverables.count) 份草稿文件" : "\(deliverables.count) 份交付文件")
        }
        if let rework = item.reworkCount, rework > 0 {
            parts.append("自动修正 ×\(rework)")
        }
        if item.sandboxUsed == true {
            parts.append("安全隔离")
        }
        return parts
    }

    private var displayBody: String {
        if let full = item.resultBody?.trimmingCharacters(in: .whitespacesAndNewlines),
           !full.isEmpty {
            return full
        }
        return item.body
    }

    private var showsBodyContent: Bool {
        let trimmed = displayBody.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        if interceptionReason != nil && trimmed.hasPrefix("正在") {
            return false
        }
        return true
    }

    var body: some View {
        GeometryReader { geo in
            let isWide = geo.size.width >= 820
            Group {
                if isWide {
                    HStack(spacing: 0) {
                        ScrollView {
                            briefColumn(includeCompactTabs: false)
                                .padding(.horizontal, QMXSpacing.xl)
                                .padding(.top, QMXSpacing.lg)
                                .padding(.bottom, QMXSpacing.xl)
                                .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                                .frame(maxWidth: .infinity, alignment: .center)
                        }
                        .scrollIndicators(.hidden)
                        .clipped()

                        Divider().opacity(0.6)

                        ScrollView {
                            inspectorRailContent
                                .padding(.horizontal, QMXSpacing.md)
                                .padding(.vertical, QMXSpacing.lg)
                        }
                        .scrollIndicators(.hidden)
                        .frame(width: 292)
                        .background(QMXTheme.surface)
                    }
                } else {
                    ScrollView {
                        VStack(alignment: .leading, spacing: QMXSpacing.lg) {
                            briefHeaderBlock

                            compactTabBar

                            switch compactSection {
                            case .brief:
                                briefReportBlocks
                            case .deliverables:
                                deliverablesAndGitSection(showFullPath: false)
                            case .trajectory:
                                trajectorySection
                            }
                        }
                        .padding(.horizontal, geo.size.width < 560 ? QMXSpacing.md : QMXSpacing.lg)
                        .padding(.top, QMXSpacing.lg)
                        .padding(.bottom, QMXSpacing.xl)
                        .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                        .frame(maxWidth: .infinity, alignment: .center)
                    }
                    .scrollIndicators(.hidden)
                    .clipped()
                }
            }
        }
        .onChange(of: item.id) { _ in
            compactSection = .brief
            showOriginalRequest = false
            showTechnicalTrajectory = isActiveTask
        }
        .onAppear {
            showTechnicalTrajectory = isActiveTask
        }
    }

    // MARK: - Main Editorial Brief

    @ViewBuilder
    private func briefColumn(includeCompactTabs: Bool) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.lg) {
            briefHeaderBlock
            if includeCompactTabs {
                compactTabBar
            }
            briefReportBlocks
        }
    }

    private var briefHeaderBlock: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            Text(shortResultTitle)
                .font(QMXTypography.documentTitle)
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)
                .truncationMode(.tail)
                .fixedSize(horizontal: false, vertical: true)

            if let original = expandableOriginalRequest {
                VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                    Button {
                        withAnimation(.easeOut(duration: 0.16)) {
                            showOriginalRequest.toggle()
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: showOriginalRequest ? "chevron.down" : "chevron.right")
                                .font(.system(size: 10, weight: .semibold))
                            Text(showOriginalRequest ? "收起原请求" : "展开原请求")
                                .font(QMXTypography.caption)
                        }
                        .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .buttonStyle(.plain)

                    if showOriginalRequest {
                        Text(original)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.leading, 10)
                            .overlay(alignment: .leading) {
                                Rectangle()
                                    .fill(QMXTheme.hairline)
                                    .frame(width: 1.5)
                            }
                    }
                }
            }

            QMXFlowLayout(spacing: QMXSpacing.ms, lineSpacing: QMXSpacing.xs) {
                HStack(spacing: QMXSpacing.xs) {
                    StatusDot(color: statusColor, size: 7)
                    Text(statusLabel)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textPrimary)
                }

                ForEach(metaSummaryParts, id: \.self) { part in
                    Text(part)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .monospacedDigit()
                }
            }

            if isActiveTask {
                liveProgressBlock
            }

            Divider().opacity(0.6)
        }
    }

    private var liveProgressBlock: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            GeometryReader { barGeo in
                let ratio = CGFloat(max(0, min(100, item.progress))) / 100.0
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(QMXTheme.surfaceMuted)
                        .frame(height: 3)
                    Capsule()
                        .fill(QMXTheme.accent)
                        .frame(width: max(6, barGeo.size.width * ratio), height: 3)
                }
            }
            .frame(height: 3)

            TaskWorktreeControlView(
                taskId: item.id,
                taskStatus: item.status,
                brainClient: brainClient,
                displayMode: .steerOnly
            )
        }
        .padding(.top, QMXSpacing.xs)
    }

    private var compactTabBar: some View {
        let baseTitle = assessment.isDraft ? "草稿文件" : "交付文件"
        let filesTitle = deliverables.isEmpty ? baseTitle : "\(baseTitle) (\(deliverables.count))"
        return QMXSegmentedControl(
            options: [
                (.brief, assessment.isDraft ? "草稿报告" : "结论报告"),
                (.deliverables, filesTitle),
                (.trajectory, "执行过程"),
            ],
            selection: $compactSection
        )
    }

    @ViewBuilder
    private var briefReportBlocks: some View {
        if assessment.isDraft {
            draftStatusCallout
        } else if let reason = interceptionReason {
            interceptionCallout(reason)
        }

        if showsBodyContent {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                if assessment.isDraft {
                    Text(assessment.category == .verificationFailed ? "草稿正文（未通过验收）" : "中止前进展（草稿）")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                } else if interceptionReason != nil {
                    Text("中止前进展")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                } else if isActiveTask {
                    Text("当前进展")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                }

                MarkdownMessageView(
                    text: displayBody,
                    inlineMaxColumns: 4,
                    fontSize: 15,
                    onOpenTable: onOpenTable
                )
            }
        } else if !assessment.isDraft && interceptionReason == nil {
            Text(isActiveTask ? "任务正在后台推进，阶段性结果将实时更新。" : "任务已完成，暂无正文摘要，请在交付文件中查看详细产物。")
                .font(QMXTypography.body)
                .foregroundStyle(QMXTheme.textSecondary)
        }

        if !inlineVisualMedia.isEmpty {
            MediaStripView(media: inlineVisualMedia, mode: .expanded, contextTitle: "任务产物")
        }

        if let wikiPath = item.wikiTopicPath, !wikiPath.isEmpty {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                Divider().opacity(0.6)
                HStack(alignment: .firstTextBaseline, spacing: QMXSpacing.sm) {
                    Text("已自动沉淀至知识主题「\(item.wikiTopicTitle ?? wikiPath)」")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(2)
                    Spacer(minLength: QMXSpacing.sm)
                    Button("查看文档 →") {
                        onOpenWikiTopic(wikiPath)
                    }
                    .buttonStyle(.plain)
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.accent)
                    .fixedSize()
                }
            }
            .padding(.top, QMXSpacing.sm)
        }
    }

    private var draftStatusCallout: some View {
        let ruleColor = assessment.category == .cancelled ? QMXTheme.textTertiary : QMXTheme.danger
        return VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            HStack(spacing: QMXSpacing.xs) {
                StatusDot(color: assessment.statusColor, size: 7)
                Text(assessment.draftBannerTitle)
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
            }

            VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                Text("可用部分：\(assessment.usablePartsSummary)")
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)

                if !assessment.failureReasons.isEmpty {
                    Text(assessment.category == .verificationFailed ? "未通过要求：" : "中止/取消说明：")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .padding(.top, 2)
                    ForEach(assessment.failureReasons, id: \.self) { reason in
                        Text("• \(reason)")
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }

                if !assessment.nextStepGuidance.isEmpty {
                    Text("下一步：\(assessment.nextStepGuidance)")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, 2)
                }
            }

            HStack(spacing: QMXSpacing.sm) {
                Button("基于原稿补充重试") {
                    let retryText = TaskDeliveryAssessment.retryPrompt(
                        for: item,
                        deliverableCount: deliverables.count
                    )
                    let pb = NSPasteboard.general
                    pb.clearContents()
                    pb.setString(retryText, forType: .string)
                    NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                }
                .buttonStyle(.qmxProminent)
                .help("已将保留原稿且避免重复写入的重试提示复制到剪贴板，并打开快问")
            }
        }
        .padding(.leading, QMXSpacing.md)
        .padding(.vertical, QMXSpacing.xs)
        .overlay(alignment: .leading) {
            Rectangle()
                .fill(ruleColor)
                .frame(width: 2)
        }
    }

    private func interceptionCallout(_ reason: String) -> some View {
        let isFailed = item.status == "failed" || item.status == "cancelled" || item.status == "stalled"
        let ruleColor = isFailed ? QMXTheme.danger : QMXTheme.warning
        return VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                Text(isFailed ? "任务已安全中止" : "已拦截，等待你的下一步确认")
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text(reason)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: QMXSpacing.sm) {
                Button("在快速入口补充并重试") {
                    NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                }
                .buttonStyle(.qmxProminent)

                if !isFailed {
                    Button("终止任务") {
                        Task { await brainClient.cancelBackgroundTask(taskId: item.id) }
                    }
                    .buttonStyle(.qmxSecondary)
                }
            }
        }
        .padding(.leading, QMXSpacing.md)
        .padding(.vertical, QMXSpacing.xs)
        .overlay(alignment: .leading) {
            Rectangle()
                .fill(ruleColor)
                .frame(width: 2)
        }
    }

    // MARK: - Quiet Right Inspector Rail (Verification Conclusion First, Trajectory Collapsible)

    private var inspectorRailContent: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.lg) {
            verificationSummarySection
            Divider().opacity(0.55)
            deliverablesAndGitSection(showFullPath: false)
            Divider().opacity(0.55)
            trajectorySection
        }
    }

    private var verificationSummarySection: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            Text("检查结论")
                .font(QMXTypography.sectionTitle)
                .foregroundStyle(QMXTheme.textPrimary)

            HStack(spacing: QMXSpacing.xs) {
                StatusDot(color: assessment.statusColor, size: 7)
                Text(assessment.statusLabel)
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)
            }

            Text(assessment.usablePartsSummary)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            if !assessment.failureReasons.isEmpty {
                ForEach(assessment.failureReasons.prefix(2), id: \.self) { reason in
                    Text("• \(reason)")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.danger)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    @ViewBuilder
    private func deliverablesAndGitSection(showFullPath: Bool) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.lg) {
            VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                HStack(alignment: .firstTextBaseline) {
                    Text(assessment.deliverablesTitle)
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Spacer()
                    Text("\(deliverables.count) 项")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                }

                if deliverables.isEmpty {
                    Text(isActiveTask ? "文件生成后会汇总在这里。" : "本次任务未产生独立落盘文件。")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.vertical, QMXSpacing.xs)
                } else {
                    TaskDeliverablesListView(deliverables: deliverables, showFullPath: showFullPath)
                }
            }

            TaskWorktreeControlView(
                taskId: item.id,
                taskStatus: item.status,
                brainClient: brainClient,
                displayMode: .gitOnly
            )
        }
    }

    private var trajectorySection: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            Button {
                withAnimation(.easeOut(duration: 0.16)) {
                    showTechnicalTrajectory.toggle()
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: showTechnicalTrajectory ? "chevron.down" : "chevron.right")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text("技术轨迹")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Spacer()
                    Text(showTechnicalTrajectory ? "收起" : "展开")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if showTechnicalTrajectory {
                TaskTraceXRayView(
                    taskId: item.id,
                    taskStatus: item.status,
                    brainClient: brainClient
                )
            }
        }
    }
}

/// Pure formatter for concise task result titles and expandable original requests (C3).
enum TaskPresentationFormatter {
    static func shortResultTitle(for item: WorkspaceItem, maxLength: Int = 28) -> String {
        var raw = item.title.trimmingCharacters(in: .whitespacesAndNewlines)
        if raw.isEmpty {
            raw = item.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if raw.isEmpty { return "未命名任务" }
        // Take first line and strip noisy conversational request prefixes when overly long.
        let firstLine = raw.components(separatedBy: .newlines).first?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? raw
        var cleaned = firstLine
        for prefix in ["请帮我", "帮我", "麻烦帮我", "麻烦", "请你", "请"] {
            if cleaned.hasPrefix(prefix), cleaned.count > prefix.count + 4 {
                cleaned = String(cleaned.dropFirst(prefix.count))
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                break
            }
        }
        if cleaned.count <= maxLength {
            return cleaned
        }
        let endIdx = cleaned.index(cleaned.startIndex, offsetBy: maxLength)
        return String(cleaned[..<endIdx]).trimmingCharacters(in: .whitespacesAndNewlines) + "…"
    }

    static func expandableOriginalRequest(for item: WorkspaceItem) -> String? {
        let prompt = item.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let title = item.title.trimmingCharacters(in: .whitespacesAndNewlines)
        let full = prompt.isEmpty ? title : prompt
        let short = shortResultTitle(for: item)
        guard !full.isEmpty, full != short else { return nil }
        return full
    }
}

// MARK: - Unified Deliverables Resolver & Hairline List

private enum TaskDeliverablesResolver {
    static func resolve(for item: WorkspaceItem) -> [TaskDeliverableRowItem] {
        var rows: [TaskDeliverableRowItem] = []
        var seen: Set<String> = []

        func appendPath(_ raw: String, isPrimary: Bool = false) {
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { return }
            let url = URL(fileURLWithPath: trimmed).standardizedFileURL
            let key = url.path
            guard !seen.contains(key) else { return }

            let name = url.lastPathComponent
            if name.hasPrefix(".") || name.hasPrefix("_") {
                return
            }

            var isDir: ObjCBool = false
            let exists = FileManager.default.fileExists(atPath: key, isDirectory: &isDir)
            if isDir.boolValue {
                return
            }

            seen.insert(key)
            let ext = url.pathExtension.isEmpty ? "文件" : url.pathExtension.uppercased()
            let sizeText = exists ? formattedFileSize(at: url) : ""
            rows.append(
                TaskDeliverableRowItem(
                    id: key,
                    name: name,
                    path: key,
                    formatLabel: ext,
                    sizeLabel: sizeText,
                    isPrimary: isPrimary,
                    isDirectory: false
                )
            )
        }

        if !item.path.isEmpty {
            appendPath(item.path, isPrimary: true)
        }

        for ref in item.resultRefs ?? [] {
            appendPath(ref)
        }

        for media in item.media ?? [] {
            if !media.isMarkdownTable, !media.localPath.isEmpty {
                appendPath(media.localPath)
            }
        }

        if let bundle = item.bundlePath, !bundle.isEmpty {
            let bundleURL = URL(fileURLWithPath: bundle).standardizedFileURL
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: bundleURL.path, isDirectory: &isDir), isDir.boolValue {
                if let entries = try? FileManager.default.contentsOfDirectory(
                    at: bundleURL,
                    includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
                    options: [.skipsHiddenFiles]
                ) {
                    for entry in entries.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
                        appendPath(entry.path)
                    }
                }
            }
        }

        if rows.isEmpty, let bundle = item.bundlePath, !bundle.isEmpty {
            let url = URL(fileURLWithPath: bundle).standardizedFileURL
            rows.append(
                TaskDeliverableRowItem(
                    id: url.path,
                    name: url.lastPathComponent,
                    path: url.path,
                    formatLabel: "目录",
                    sizeLabel: "",
                    isPrimary: true,
                    isDirectory: true
                )
            )
        }

        return rows
    }

    private static func formattedFileSize(at url: URL) -> String {
        guard let values = try? url.resourceValues(forKeys: [.fileSizeKey]),
              let bytes = values.fileSize,
              bytes > 0 else {
            return ""
        }
        return ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file)
    }
}

private struct TaskDeliverablesListView: View {
    let deliverables: [TaskDeliverableRowItem]
    let showFullPath: Bool

    var body: some View {
        VStack(spacing: 0) {
            Divider().opacity(0.6)
            ForEach(deliverables) { file in
                deliverableRow(file)
                Divider().opacity(0.55)
            }
        }
    }

    private func deliverableRow(_ file: TaskDeliverableRowItem) -> some View {
        var metaParts: [String] = [file.formatLabel]
        if !file.sizeLabel.isEmpty {
            metaParts.append(file.sizeLabel)
        }
        if file.isPrimary && !file.isDirectory {
            metaParts.append("主报告")
        }

        return HStack(alignment: .center, spacing: QMXSpacing.sm) {
            VStack(alignment: .leading, spacing: 2) {
                Text(file.name)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(metaParts.joined(separator: " · "))
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                    .lineLimit(1)
                if showFullPath {
                    Text(file.path)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .textSelection(.enabled)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            HStack(spacing: QMXSpacing.xs) {
                if !file.isDirectory {
                    Button("预览") {
                        _ = DesktopActions().quickLook(file.path)
                    }
                    .buttonStyle(.plain)
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.accent)
                }

                Menu {
                    if !file.isDirectory {
                        Button("快速预览") { _ = DesktopActions().quickLook(file.path) }
                        Button("复制文件") { _ = DesktopActions().copyFile(file.path) }
                    }
                    Button("在访达中显示") { _ = DesktopActions().revealPath(file.path) }
                } label: {
                    Image(systemName: "ellipsis")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 24, height: 24)
                        .contentShape(Rectangle())
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .frame(width: 24, height: 24)
                .accessibilityLabel("更多文件操作")
            }
        }
        .padding(.vertical, QMXSpacing.sm)
    }
}
