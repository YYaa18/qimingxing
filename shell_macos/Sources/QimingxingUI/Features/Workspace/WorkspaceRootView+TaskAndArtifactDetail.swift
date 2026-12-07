import AppKit
import SwiftUI

extension WorkspaceRootView {
    func itemDetail(_ item: WorkspaceItem) -> some View {
        let dirTarget = (item.bundlePath?.isEmpty == false) ? (item.bundlePath ?? "") : item.path
        return VStack(spacing: 0) {
            QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                HStack(spacing: QMXSpacing.sm) {
                    focusModeToggleButton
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
                            Button {
                                _ = DesktopActions().revealPath(dirTarget)
                            } label: {
                                HStack(spacing: QMXSpacing.xs) {
                                    Image(systemName: "folder")
                                        .font(QMXTypography.caption)
                                    Text("打开产物目录")
                                        .font(QMXTypography.label)
                                }
                                .foregroundStyle(QMXTheme.textPrimary)
                                .padding(.horizontal, QMXSpacing.ms)
                                .qmxGlassCapsule(height: 30)
                                .contentShape(Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .background(QMXTheme.surface)
            .zIndex(2)

            Divider().opacity(0.6)

            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    Text(item.title)
                        .font(.system(size: 24, weight: .bold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)

                    itemBody(item)
                }
                .padding(.horizontal, 36)
                .padding(.top, 28)
                .padding(.bottom, 48)
                .frame(maxWidth: QMXTheme.readingMaxWidth, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .scrollIndicators(.hidden)
            .clipped()
        }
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
            // Stitch Screen 04: Option B Dawn Indigo 3-Segment Micro-Track (zero pill soup)
            taskPhaseTrajectory(item)

            TaskTraceXRayView(
                taskId: item.id,
                taskStatus: item.status,
                brainClient: brainClient
            )

            TaskWorktreeControlView(
                taskId: item.id,
                taskStatus: item.status,
                brainClient: brainClient
            )

            // Understated Knowledge Promotion Margin Note (Option B)
            if let wikiPath = item.wikiTopicPath, !wikiPath.isEmpty {
                HStack(spacing: 12) {
                    HStack(spacing: 8) {
                        Text("知识沉淀")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text("/")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.borderSubtle)
                        Text("已自动并入主题「\(item.wikiTopicTitle ?? wikiPath)」")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 8)
                    Button("查看文档 →") {
                        navigate(to: .topics, selecting: wikiPath)
                        Task { await store.openWikiPage(wikiPath) }
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                }
                .padding(.leading, 14)
                .padding(.vertical, 3)
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(QMXTheme.accent.opacity(0.55))
                        .frame(width: 2)
                }
            }

            if let reason = taskInterceptionReason(item) {
                VStack(alignment: .leading, spacing: 10) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(item.status == "failed" ? "任务已安全中止" : "已拦截 · 等待你的下一步")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(QMXTheme.warning)
                        Text(reason)
                            .font(.system(size: 13.5))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    HStack(spacing: 8) {
                        Button("在快速入口补充并重试") {
                            NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                        }
                        .buttonStyle(.qmxProminent)

                        if item.status != "failed" && item.status != "cancelled" {
                            Button("终止任务") {
                                Task { await brainClient.cancelBackgroundTask(taskId: item.id) }
                            }
                            .buttonStyle(.qmxSecondary)
                        }
                    }
                }
                .padding(.leading, 14)
                .padding(.vertical, 6)
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(QMXTheme.warning.opacity(0.75))
                        .frame(width: 2)
                }
            }

            if !item.body.isEmpty {
                let isIntercepted = taskInterceptionReason(item) != nil
                let isStaleInProgressBody = isIntercepted && item.body.trimmingCharacters(in: .whitespacesAndNewlines).hasPrefix("正在")
                if !isStaleInProgressBody {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(isIntercepted ? "中止前进展" : "执行结论")
                            .font(.system(size: 18.5, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)
                        MarkdownMessageView(
                            text: item.body,
                            inlineMaxColumns: 4,
                            fontSize: 15,
                            onOpenTable: { table in
                                store.openCardTable(
                                    table,
                                    media: item.media,
                                    contextTitle: "任务产物"
                                )
                            }
                        )
                    }
                }
            }
            if let media = item.media, !media.isEmpty {
                MediaStripView(media: media, mode: .expanded, contextTitle: "任务产物")
            }
            artifactActions(item)

        case .artifact:
            artifactActions(item)
        }
    }

    @ViewBuilder
    func artifactActions(_ item: WorkspaceItem) -> some View {
        let bundlePath = item.bundlePath ?? ""
        if !item.path.isEmpty || !bundlePath.isEmpty {
            let fileURL = URL(fileURLWithPath: item.path.isEmpty ? bundlePath : item.path)
            let fileName = fileURL.lastPathComponent
            let extLabel = fileURL.pathExtension.isEmpty ? "目录" : fileURL.pathExtension.uppercased()

            // Stitch Screen 04: Native macOS Deliverables Hairline Table (Option B)
            VStack(alignment: .leading, spacing: 10) {
                Text("交付产物")
                    .font(.system(size: 18.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)

                VStack(spacing: 0) {
                    HStack(spacing: 8) {
                        Text("文件名称")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Spacer()
                        Text("格式")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 40, alignment: .leading)
                        Text("操作")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 148, alignment: .trailing)
                    }
                    .padding(.vertical, 8)
                    Divider().opacity(0.7)

                    HStack(alignment: .center, spacing: 8) {
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: item.path.isEmpty ? "folder" : "doc.text")
                                .font(.system(size: 12.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .padding(.top, 2)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(fileName)
                                    .font(.system(size: 13.5, design: .monospaced))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                if !item.path.isEmpty {
                                    Text(item.path)
                                        .font(.system(size: 12, design: .monospaced))
                                        .foregroundStyle(QMXTheme.textTertiary)
                                        .textSelection(.enabled)
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                }
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .layoutPriority(1)
                        Text(extLabel)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(width: 40, alignment: .leading)
                        ViewThatFits(in: .horizontal) {
                            HStack(spacing: QMXSpacing.sm) {
                                if !item.path.isEmpty {
                                    Button("快速预览") { _ = DesktopActions().quickLook(item.path) }
                                        .buttonStyle(.plain)
                                        .font(QMXTypography.label)
                                        .foregroundStyle(QMXTheme.accent)
                                    Button("复制") { _ = DesktopActions().copyFile(item.path) }
                                        .buttonStyle(.plain)
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(QMXTheme.textSecondary)
                                }
                                Button("在访达中显示") {
                                    _ = DesktopActions().revealPath(item.path.isEmpty ? bundlePath : item.path)
                                }
                                .buttonStyle(.plain)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textSecondary)
                            }
                            .fixedSize()

                            Menu {
                                if !item.path.isEmpty {
                                    Button("快速预览") { _ = DesktopActions().quickLook(item.path) }
                                    Button("复制文件") { _ = DesktopActions().copyFile(item.path) }
                                }
                                Button("在访达中显示") {
                                    _ = DesktopActions().revealPath(item.path.isEmpty ? bundlePath : item.path)
                                }
                            } label: {
                                Image(systemName: "ellipsis")
                                    .font(QMXTypography.label)
                                    .foregroundStyle(QMXTheme.textSecondary)
                                    .frame(width: 28, height: 28)
                                    .contentShape(Rectangle())
                            }
                            .menuStyle(.borderlessButton)
                            .menuIndicator(.hidden)
                            .frame(width: 28, height: 28)
                        }
                    }
                    .padding(.vertical, 10)
                    Divider().opacity(0.55)
                }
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

    func taskPhaseTrajectory(_ item: WorkspaceItem) -> some View {
        let current = taskPhaseIndex(item)
        let isCompleted = item.status == "completed"
        let rework = item.reworkCount ?? 0
        let hasInterceptionNotice = taskInterceptionReason(item) != nil
        var metaParts: [String] = []
        if !hasInterceptionNotice {
            metaParts.append(statusLabel(item.status))
        }
        metaParts.append("\(item.progress)%")
        if item.sandboxUsed == true {
            metaParts.append("安全隔离")
        }

        return VStack(alignment: .leading, spacing: 8) {
            // Stitch Screen 04 Option B: 3-Segment Dawn Indigo Micro-Track
            HStack(spacing: 6) {
                Capsule()
                    .fill(current >= 0 ? QMXTheme.accent.opacity(isCompleted ? 0.35 : (current > 0 ? 0.35 : 0.85)) : QMXTheme.surfaceMuted)
                    .frame(height: 2)
                Capsule()
                    .fill(current >= 1 ? QMXTheme.accent.opacity(isCompleted ? 0.60 : (current > 1 ? 0.60 : 0.90)) : QMXTheme.surfaceMuted)
                    .frame(height: 2)
                Capsule()
                    .fill(current >= 2 ? QMXTheme.accent : QMXTheme.surfaceMuted)
                    .frame(height: 2)
            }

            HStack(alignment: .firstTextBaseline, spacing: 8) {
                HStack(spacing: 12) {
                    Text("01 规划")
                        .font(.system(size: 12, weight: current == 0 ? .medium : .regular))
                        .foregroundStyle(current == 0 ? QMXTheme.accent : QMXTheme.textSecondary)
                        .fixedSize()
                    Text("02 执行")
                        .font(.system(size: 12, weight: current == 1 ? .medium : .regular))
                        .foregroundStyle(current == 1 ? QMXTheme.accent : (current > 1 ? QMXTheme.textSecondary : QMXTheme.textTertiary))
                        .fixedSize()
                    HStack(spacing: 5) {
                        Text(isCompleted ? "03 验收完成" : "03 验收")
                            .font(.system(size: 12, weight: current >= 2 ? .medium : .regular))
                            .foregroundStyle(current >= 2 ? QMXTheme.accent : QMXTheme.textTertiary)
                            .fixedSize()
                        if rework > 0 {
                            Text("自动修正 ×\(rework)")
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(QMXTheme.warning)
                                .fixedSize()
                        }
                    }
                }
                Spacer(minLength: 8)
                Text(metaParts.joined(separator: " · "))
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                    .lineLimit(1)
            }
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
        case "failed": return "失败"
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
