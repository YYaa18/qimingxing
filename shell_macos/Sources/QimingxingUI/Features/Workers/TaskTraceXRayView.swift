import SwiftUI

/// Lightweight execution X-Ray embedded in task details. Healthy traces stay a
/// single capsule; failures and unresolved pitfalls open automatically.
struct TaskTraceXRayView: View {
    @StateObject private var viewModel: TaskTraceViewModel
    private let taskStatus: String

    init(
        taskId: String,
        taskStatus: String,
        brainClient: BrainClient,
        previewResponse: TraceResponse? = nil,
        initialExpanded: Bool? = nil,
        initialPitfallsOnly: Bool = false,
        initialIncludeAbandoned: Bool = false
    ) {
        self.taskStatus = taskStatus
        _viewModel = StateObject(wrappedValue: TaskTraceViewModel(
            taskId: taskId,
            taskStatus: taskStatus,
            brainClient: brainClient,
            previewResponse: previewResponse,
            initialExpanded: initialExpanded,
            initialPitfallsOnly: initialPitfallsOnly,
            initialIncludeAbandoned: initialIncludeAbandoned
        ))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            capsule
                .contentShape(Rectangle())

            if viewModel.isExpanded {
                expandedContent
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .animation(.qmxSnap, value: viewModel.isExpanded)
        .task {
            await viewModel.start()
        }
        .onChange(of: taskStatus) { status in
            viewModel.updateTaskStatus(status)
        }
    }

    private var capsule: some View {
        Button {
            withAnimation(.qmxSnap) {
                viewModel.isExpanded.toggle()
            }
        } label: {
            HStack(spacing: 9) {
                Image(systemName: viewModel.shouldAutoExpand ? "exclamationmark.triangle.fill" : "scope")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(viewModel.shouldAutoExpand ? QMXTheme.warning : QMXTheme.accent)

                Text("执行透视镜")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)

                Text(capsuleSummary)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(1)

                Spacer(minLength: 8)

                if viewModel.isLoading {
                    QMXRingSpinner(size: 11, lineWidth: 1.5, color: QMXTheme.textTertiary)
                }

                Image(systemName: "chevron.down")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .rotationEffect(.degrees(viewModel.isExpanded ? 180 : 0))
            }
            .padding(.horizontal, 12)
            .frame(maxWidth: .infinity, minHeight: 38)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(viewModel.shouldAutoExpand ? QMXTheme.warningSoft.opacity(0.55) : QMXTheme.listSurface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(
                        viewModel.shouldAutoExpand ? QMXTheme.warning.opacity(0.35) : QMXTheme.hairline,
                        lineWidth: 0.75
                    )
            )
        }
        .buttonStyle(.plain)
        .accessibilityLabel("执行透视镜，\(capsuleSummary)")
        .accessibilityHint(viewModel.isExpanded ? "收起执行时间线" : "展开执行时间线")
    }

    private var capsuleSummary: String {
        if viewModel.isLoading && viewModel.spans.isEmpty { return "正在读取执行轨迹…" }
        if viewModel.spans.isEmpty && !viewModel.errorMessage.isEmpty { return "轨迹暂不可用" }
        guard viewModel.stepCount > 0 else { return "暂无执行轨迹" }
        var parts = ["\(viewModel.stepCount) 步", viewModel.durationLabel]
        if viewModel.pitfallCount > 0 {
            if viewModel.unresolvedPitfallCount == 0 {
                parts.append("\(viewModel.pitfallCount) 次踩坑已自愈")
            } else {
                parts.append("\(viewModel.pitfallCount) 次踩坑 · \(viewModel.unresolvedPitfallCount) 次未自愈")
            }
        }
        return parts.joined(separator: " · ")
    }

    private var expandedContent: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                filterButton(
                    title: "仅看踩坑",
                    symbol: "ant.fill",
                    isActive: viewModel.pitfallsOnly
                ) {
                    viewModel.pitfallsOnly.toggle()
                }

                if !viewModel.abandonedBranches.isEmpty {
                    filterButton(
                        title: "已放弃分支",
                        symbol: "arrow.triangle.branch",
                        isActive: viewModel.includeAbandoned
                    ) {
                        viewModel.includeAbandoned.toggle()
                    }
                }

                Spacer()

                if viewModel.hasMorePages {
                    Button {
                        Task { await viewModel.loadNextPage() }
                    } label: {
                        HStack(spacing: 5) {
                            if viewModel.isLoading {
                                QMXRingSpinner(size: 10, lineWidth: 1.5, color: QMXTheme.textTertiary)
                            }
                            Text(viewModel.isLoading ? "加载中…" : "加载更多")
                                .font(QMXTypography.caption)
                        }
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(viewModel.isLoading)
                }
            }

            if !viewModel.errorMessage.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "wifi.exclamationmark")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.warning)
                    Text(viewModel.errorMessage)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                    Spacer()
                    Button("重试") {
                        Task { await viewModel.loadInitialPage(forceRefresh: true) }
                    }
                    .buttonStyle(.qmxSecondary)
                }
            }

            if viewModel.visibleNodes.isEmpty {
                Text(viewModel.pitfallsOnly ? "这次执行没有踩坑。" : "暂无可展示的执行节点。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 8)
            } else {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(TracePhase.allCases, id: \.index) { phase in
                        let nodes = viewModel.visibleNodes.filter { $0.span.phase == phase }
                        if !nodes.isEmpty {
                            phaseHeader(phase, count: nodes.count)
                            ForEach(nodes) { node in
                                timelineRow(node, isLast: node.id == viewModel.visibleNodes.last?.id)
                            }
                        }
                    }
                }
            }
        }
        .padding(.top, 10)
    }

    private func filterButton(
        title: String,
        symbol: String,
        isActive: Bool,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: symbol)
                    .font(.system(size: 10, weight: .semibold))
                Text(title)
                    .font(.system(size: 11.5, weight: .medium))
            }
            .foregroundStyle(isActive ? QMXTheme.accent : QMXTheme.textSecondary)
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(
                Capsule().fill(isActive ? QMXTheme.accentSoft : QMXTheme.quickEntryKeycapFill)
            )
            .overlay(
                Capsule().strokeBorder(isActive ? QMXTheme.accent.opacity(0.28) : QMXTheme.hairline, lineWidth: 0.6)
            )
        }
        .buttonStyle(.plain)
    }

    private func phaseHeader(_ phase: TracePhase, count: Int) -> some View {
        HStack(spacing: 7) {
            Text(phase.label)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(QMXTheme.textSecondary)
            Text("\(count)")
                .font(.system(size: 10, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
            Rectangle()
                .fill(QMXTheme.driveListDivider)
                .frame(height: 0.75)
        }
        .padding(.top, 8)
        .padding(.bottom, 5)
    }

    private func timelineRow(_ node: TraceTreeNode, isLast: Bool) -> some View {
        let span = node.span
        let hasChildren = viewModel.treeIndex.childrenByParent[span.id]?.isEmpty == false
        return HStack(alignment: .top, spacing: 8) {
            VStack(spacing: 0) {
                Circle()
                    .fill(color(for: span))
                    .frame(width: 6, height: 6)
                    .padding(.top, 6)
                if !isLast {
                    Rectangle()
                        .fill(QMXTheme.driveListDivider)
                        .frame(width: 1)
                }
            }
            .frame(width: 6)

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    if hasChildren {
                        Button {
                            viewModel.toggleExpanded(span.id)
                        } label: {
                            Image(systemName: viewModel.collapsedSpanIDs.contains(span.id) ? "chevron.right" : "chevron.down")
                                .font(.system(size: 8.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .frame(width: 10, height: 10)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(viewModel.collapsedSpanIDs.contains(span.id) ? "展开子节点" : "收起子节点")
                    }

                    Text(span.component)
                        .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)

                    if span.branch != "main" {
                        Text(span.branch)
                            .font(.system(size: 9.5, design: .monospaced))
                            .foregroundStyle(span.isAbandoned ? QMXTheme.warning : QMXTheme.accent)
                            .lineLimit(1)
                    }

                    Spacer(minLength: 4)

                    if span.durationMS > 0 {
                        Text(span.durationMS < 1000 ? "\(span.durationMS)ms" : String(format: "%.1fs", Double(span.durationMS) / 1000))
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }

                if !span.summary.isEmpty {
                    Text(span.summary)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if let pitfall = span.pitfallCode {
                    HStack(spacing: 5) {
                        Label(pitfall.label, systemImage: pitfall.symbol)
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(QMXTheme.warning)
                        Text(span.resolved ? "已自愈" : "未自愈")
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(span.resolved ? QMXTheme.success : QMXTheme.danger)
                        if !span.recoverySpanID.isEmpty {
                            Text("→ \(String(span.recoverySpanID.prefix(12)))")
                                .font(.system(size: 9.5, design: .monospaced))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }
                }

                if span.isAbandoned {
                    Text("已放弃分支")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(QMXTheme.warning)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.leading, CGFloat(node.depth) * 12)
            .padding(.bottom, 9)
        }
        .onAppear {
            if isLast && viewModel.hasMorePages {
                Task { await viewModel.loadNextPage() }
            }
        }
    }

    private func color(for span: TraceSpan) -> Color {
        if span.isUnresolvedPitfall { return QMXTheme.danger }
        if span.isPitfall { return QMXTheme.warning }
        if span.outcome.isFailure { return QMXTheme.danger }
        if span.isAbandoned { return QMXTheme.textTertiary }
        return QMXTheme.success
    }
}
