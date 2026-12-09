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
        return VStack(spacing: 0) {
            QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                HStack(spacing: QMXSpacing.sm) {
                    focusModeToggleButton
                    if item.kind == .task {
                        StatusDot(color: taskStatusColor(item.status), size: 7)
                    }
                    Text("\(item.kind == .task ? "后台任务" : item.kind.label) · \(dateLabel(item.updatedAt))")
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
                    if item.kind == .task, !item.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        TaskCopyConclusionButton(text: item.body, compact: widthClass == .compact)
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
                TaskResultEditorialView(
                    item: item,
                    statusLabel: statusLabel(item.status),
                    statusColor: taskStatusColor(item.status),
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
        case "failed", "stalled", "cancelled": return QMXTheme.danger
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
        case "failed": return "已中止"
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
                Text(copied ? "已复制" : "复制结论")
                    .font(QMXTypography.label)
                    .foregroundStyle(copied ? QMXTheme.success : QMXTheme.textSecondary)
                    .padding(.horizontal, QMXSpacing.sm)
                    .frame(height: 28)
            }
        }
        .buttonStyle(.plain)
        .help("复制任务结论正文")
        .accessibilityLabel(copied ? "已复制任务结论" : "复制结论")
    }
}

// MARK: - Deliverable-First Editorial Task Detail

private struct TaskResultEditorialView: View {
    let item: WorkspaceItem
    let statusLabel: String
    let statusColor: Color
    let interceptionReason: String?
    @ObservedObject var brainClient: BrainClient
    let onOpenTable: (QMXMarkdownTable) -> Void
    let onOpenWikiTopic: (String) -> Void

    @State private var compactSection: TaskResultSectionTab = .brief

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
            parts.append("\(deliverables.count) 份交付文件")
        }
        if let rework = item.reworkCount, rework > 0 {
            parts.append("自动修正 ×\(rework)")
        }
        if item.sandboxUsed == true {
            parts.append("安全隔离")
        }
        return parts
    }

    private var showsBodyContent: Bool {
        let trimmed = item.body.trimmingCharacters(in: .whitespacesAndNewlines)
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
                        .background(QMXTheme.listSurface)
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
            Text(item.title)
                .font(QMXTypography.documentTitle)
                .foregroundStyle(QMXTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)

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
        let filesTitle = deliverables.isEmpty ? "交付文件" : "交付文件 (\(deliverables.count))"
        return QMXSegmentedControl(
            options: [
                (.brief, "结论报告"),
                (.deliverables, filesTitle),
                (.trajectory, "执行过程"),
            ],
            selection: $compactSection
        )
    }

    @ViewBuilder
    private var briefReportBlocks: some View {
        if let reason = interceptionReason {
            interceptionCallout(reason)
        }

        if showsBodyContent {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                if interceptionReason != nil {
                    Text("中止前进展")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                } else if isActiveTask {
                    Text("当前进展")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                }

                MarkdownMessageView(
                    text: item.body,
                    inlineMaxColumns: 4,
                    fontSize: 15,
                    onOpenTable: onOpenTable
                )
            }
        } else if interceptionReason == nil {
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

    // MARK: - Quiet Right Inspector Rail

    private var inspectorRailContent: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.lg) {
            deliverablesAndGitSection(showFullPath: false)
            trajectorySection
        }
    }

    @ViewBuilder
    private func deliverablesAndGitSection(showFullPath: Bool) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.lg) {
            VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                HStack(alignment: .firstTextBaseline) {
                    Text("交付文件")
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
            Text("执行过程")
                .font(QMXTypography.sectionTitle)
                .foregroundStyle(QMXTheme.textPrimary)

            TaskTraceXRayView(
                taskId: item.id,
                taskStatus: item.status,
                brainClient: brainClient
            )
        }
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
