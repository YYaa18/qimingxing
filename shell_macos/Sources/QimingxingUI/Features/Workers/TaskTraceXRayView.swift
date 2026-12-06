import SwiftUI

/// Paired summary comparing an abandoned execution branch against the active
/// branch that superseded it.
struct TraceBranchComparison: Identifiable, Equatable, Sendable {
    let abandonedBranch: String
    let abandonedSpans: [TraceSpan]
    let activeBranchName: String
    let activeSpans: [TraceSpan]
    let isTaskCompleted: Bool
    let hasMorePages: Bool

    var id: String { abandonedBranch }

    var abandonedDurationMS: Int {
        Self.wallClockDurationMS(for: abandonedSpans)
    }

    var activeDurationMS: Int {
        Self.wallClockDurationMS(for: activeSpans)
    }

    var abandonedPitfallCount: Int {
        abandonedSpans.filter(\.isPitfall).count
    }

    var activePitfallCount: Int {
        activeSpans.filter(\.isPitfall).count
    }

    var abandonedDidFail: Bool {
        abandonedSpans.contains { $0.outcome.isFailure || $0.isPitfall }
    }

    var activeDidFail: Bool {
        activeSpans.contains { $0.outcome.isFailure || $0.isUnresolvedPitfall }
    }

    var activeSucceeded: Bool {
        guard !activeSpans.isEmpty, !activeDidFail, !hasMorePages else { return false }
        return isTaskCompleted || activeSpans.contains { $0.phase == .deliver && $0.outcome == .ok }
    }

    var abandonedHeadline: String {
        if let hit = abandonedSpans.first(where: { ($0.outcome.isFailure || $0.isPitfall) && !$0.summary.isEmpty }) {
            return hit.summary
        }
        if let summary = abandonedSpans.last(where: { !$0.summary.isEmpty })?.summary {
            return summary
        }
        return abandonedSpans.last?.component ?? "分支已中断"
    }

    var activeHeadline: String {
        if let summary = activeSpans.last(where: { !$0.summary.isEmpty })?.summary {
            return summary
        }
        return activeSpans.last?.component ?? "当前采用主分支"
    }

    /// Wall-clock span duration avoiding parent-child double counting.
    static func wallClockDurationMS(for spans: [TraceSpan]) -> Int {
        guard !spans.isEmpty else { return 0 }
        let timed = spans.filter { $0.startedAt > 0 }
        if timed.count == spans.count,
           let minStart = timed.map(\.startedAt).min(),
           let maxEnd = timed.map({ $0.startedAt + Double(max(0, $0.durationMS)) / 1000.0 }).max() {
            return max(0, Int(((maxEnd - minStart) * 1000.0).rounded()))
        }
        // Fallback when synthetic spans omit startedAt: sum only local roots.
        let ids = Set(spans.map(\.spanID))
        let localRoots = spans.filter { $0.parentSpanID.isEmpty || !ids.contains($0.parentSpanID) }
        return (localRoots.isEmpty ? spans : localRoots).reduce(0) { $0 + max(0, $1.durationMS) }
    }
}

/// Lightweight execution X-Ray embedded in task details (Stitch v3.0 precision
/// instrument spec). Healthy traces stay a single capsule; failures and
/// unresolved pitfalls open automatically.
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
            HStack(spacing: QMXSpacing.sm) {
                StatusDot(
                    color: viewModel.unresolvedPitfallCount > 0
                        ? QMXTheme.danger
                        : (viewModel.shouldAutoExpand ? QMXTheme.warning : QMXTheme.accent),
                    size: 7
                )

                Text("执行透视镜")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .fixedSize(horizontal: true, vertical: false)

                Text(capsuleSummary)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .monospacedDigit()
                    .lineLimit(1)
                    .truncationMode(.tail)

                Spacer(minLength: QMXSpacing.sm)

                if viewModel.isLoading {
                    QMXRingSpinner(size: 11, lineWidth: 1.5, color: QMXTheme.textTertiary)
                }

                Image(systemName: "chevron.down")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .rotationEffect(.degrees(viewModel.isExpanded ? 180 : 0))
            }
            .padding(.horizontal, QMXSpacing.ms)
            .frame(maxWidth: .infinity, minHeight: 38)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .fill(viewModel.shouldAutoExpand ? QMXTheme.warningSoft.opacity(0.55) : QMXTheme.listSurface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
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
        if let cacheLabel = viewModel.cacheHitLabel {
            parts.append(cacheLabel)
        }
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
        VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            filterToolbar

            if !viewModel.exportEvalNotice.isEmpty {
                HStack(spacing: QMXSpacing.sm) {
                    StatusDot(color: viewModel.exportEvalIsError ? QMXTheme.danger : QMXTheme.success, size: 6)
                    Text(viewModel.exportEvalNotice)
                        .font(QMXTypography.caption)
                        .foregroundStyle(viewModel.exportEvalIsError ? QMXTheme.danger : QMXTheme.textSecondary)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, QMXSpacing.ms)
                .padding(.vertical, QMXSpacing.xs)
                .qmxCard(radius: QMXTheme.controlRadius, fill: viewModel.exportEvalIsError ? QMXTheme.dangerSoft : QMXTheme.listSurface)
            }

            if !viewModel.errorMessage.isEmpty {
                HStack(spacing: QMXSpacing.sm) {
                    Image(systemName: "wifi.exclamationmark")
                        .font(QMXTypography.label)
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

            if viewModel.includeAbandoned && !viewModel.branchComparisons.isEmpty {
                branchComparisonSection
            }

            if viewModel.visibleNodes.isEmpty {
                Text(viewModel.pitfallsOnly ? "这次执行没有踩坑。" : "暂无可展示的执行节点。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, QMXSpacing.sm)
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
        .padding(.top, QMXSpacing.ms)
    }

    // MARK: - Filter Bar

    private var filterToolbar: some View {
        let pitfallTitle = viewModel.pitfallCount > 0
            ? "仅看踩坑 (\(viewModel.pitfallCount))"
            : "仅看踩坑"
        let branchTitle = viewModel.abandonedBranches.count > 1
            ? "对比已放弃分支 (\(viewModel.abandonedBranches.count))"
            : "对比已放弃分支"

        return ViewThatFits(in: .horizontal) {
            HStack(spacing: QMXSpacing.sm) {
                filterCapsule(
                    title: pitfallTitle,
                    symbol: "ant.fill",
                    isActive: viewModel.pitfallsOnly,
                    activeTint: QMXTheme.warning,
                    activeFill: QMXTheme.warningSoft
                ) {
                    viewModel.pitfallsOnly.toggle()
                }

                if !viewModel.abandonedBranches.isEmpty {
                    filterCapsule(
                        title: branchTitle,
                        symbol: "arrow.triangle.branch",
                        isActive: viewModel.includeAbandoned,
                        activeTint: QMXTheme.accent,
                        activeFill: QMXTheme.accentSoft
                    ) {
                        viewModel.includeAbandoned.toggle()
                    }
                }

                if viewModel.pitfallCount > 0, viewModel.effectiveTraceID != nil {
                    exportEvalCapsule
                }

                Spacer(minLength: QMXSpacing.sm)

                loadMoreButton
            }

            VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                HStack(spacing: QMXSpacing.sm) {
                    filterCapsule(
                        title: pitfallTitle,
                        symbol: "ant.fill",
                        isActive: viewModel.pitfallsOnly,
                        activeTint: QMXTheme.warning,
                        activeFill: QMXTheme.warningSoft
                    ) {
                        viewModel.pitfallsOnly.toggle()
                    }

                    if !viewModel.abandonedBranches.isEmpty {
                        filterCapsule(
                            title: "已放弃分支",
                            symbol: "arrow.triangle.branch",
                            isActive: viewModel.includeAbandoned,
                            activeTint: QMXTheme.accent,
                            activeFill: QMXTheme.accentSoft
                        ) {
                            viewModel.includeAbandoned.toggle()
                        }
                    }

                    Spacer(minLength: 0)
                }

                HStack(spacing: QMXSpacing.sm) {
                    if viewModel.pitfallCount > 0, viewModel.effectiveTraceID != nil {
                        exportEvalCapsule
                    }
                    if viewModel.hasMorePages {
                        loadMoreButton
                    }
                }
            }
        }
    }

    private var exportEvalCapsule: some View {
        filterCapsule(
            title: viewModel.isExportingEval ? "导出中…" : "导出回归用例",
            symbol: "square.and.arrow.up",
            isActive: false,
            activeTint: QMXTheme.accent,
            activeFill: QMXTheme.accentSoft
        ) {
            Task { await viewModel.exportEvalCase() }
        }
        .disabled(viewModel.isExportingEval)
    }

    @ViewBuilder
    private var loadMoreButton: some View {
        if viewModel.hasMorePages {
            Button {
                Task { await viewModel.loadNextPage() }
            } label: {
                HStack(spacing: QMXSpacing.xs) {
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

    private func filterCapsule(
        title: String,
        symbol: String,
        isActive: Bool,
        activeTint: Color,
        activeFill: Color,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: QMXSpacing.xs) {
                Image(systemName: symbol)
                    .font(QMXTypography.label)
                Text(title)
                    .font(QMXTypography.label)
                    .monospacedDigit()
            }
            .foregroundStyle(isActive ? activeTint : QMXTheme.textSecondary)
            .padding(.horizontal, QMXSpacing.ms)
            .frame(height: 28)
            .background(
                Capsule().fill(isActive ? activeFill : QMXTheme.driveGlassTrack)
            )
            .overlay(
                Capsule().strokeBorder(
                    isActive ? activeTint.opacity(0.38) : QMXTheme.driveGlassBorder,
                    lineWidth: 0.75
                )
            )
            .fixedSize(horizontal: true, vertical: false)
        }
        .buttonStyle(.plain)
    }

    // MARK: - Side-by-Side Abandoned vs Adopted Branch Comparison

    private var branchComparisonSection: some View {
        let columns = [
            GridItem(.adaptive(minimum: 230), spacing: QMXSpacing.sm)
        ]

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            ForEach(viewModel.branchComparisons) { comparison in
                LazyVGrid(columns: columns, alignment: .leading, spacing: QMXSpacing.sm) {
                    branchSummaryCard(
                        tag: "已放弃分支 · \(comparison.abandonedBranch)",
                        headline: comparison.abandonedHeadline,
                        steps: comparison.abandonedSpans.count,
                        durationMS: comparison.abandonedDurationMS,
                        pitfallCount: comparison.abandonedPitfallCount,
                        statusText: comparison.abandonedDidFail ? "中断" : "已替换",
                        statusColor: comparison.abandonedDidFail ? QMXTheme.danger : QMXTheme.warning,
                        borderColor: QMXTheme.hairline,
                        tagColor: QMXTheme.textTertiary
                    )

                    branchSummaryCard(
                        tag: "当前采用分支 · \(comparison.activeBranchName)",
                        headline: comparison.activeHeadline,
                        steps: comparison.activeSpans.count,
                        durationMS: comparison.activeDurationMS,
                        pitfallCount: comparison.activePitfallCount,
                        statusText: comparison.activeDidFail ? "异常" : (comparison.activeSucceeded ? "已通过" : "进行中"),
                        statusColor: comparison.activeDidFail ? QMXTheme.danger : (comparison.activeSucceeded ? QMXTheme.success : QMXTheme.accent),
                        borderColor: comparison.activeDidFail ? QMXTheme.danger.opacity(0.4) : QMXTheme.accent.opacity(0.45),
                        tagColor: QMXTheme.accent
                    )
                }
            }
        }
    }

    private func branchSummaryCard(
        tag: String,
        headline: String,
        steps: Int,
        durationMS: Int,
        pitfallCount: Int,
        statusText: String,
        statusColor: Color,
        borderColor: Color,
        tagColor: Color
    ) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            HStack(spacing: QMXSpacing.xs) {
                Text(tag)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(tagColor)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: QMXSpacing.xs)
                Text(statusText)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(statusColor)
                    .fixedSize(horizontal: true, vertical: false)
            }

            Text(headline)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: QMXSpacing.sm) {
                Text("\(steps) 步 · \(formatDuration(durationMS))")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                if pitfallCount > 0 {
                    Text("\(pitfallCount) 次踩坑")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.warning)
                        .monospacedDigit()
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(QMXSpacing.ms)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .fill(QMXTheme.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .strokeBorder(borderColor, lineWidth: 0.75)
        )
    }

    // MARK: - 5-Phase Causal Timeline

    private func phaseHeader(_ phase: TracePhase, count: Int) -> some View {
        HStack(spacing: QMXSpacing.sm) {
            Text(phase.label)
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.textSecondary)
            Text("\(count)")
                .font(QMXTypography.monoLabel)
                .foregroundStyle(QMXTheme.textTertiary)
                .monospacedDigit()
            Rectangle()
                .fill(QMXTheme.driveListDivider)
                .frame(height: 0.75)
        }
        .padding(.top, QMXSpacing.sm)
        .padding(.bottom, QMXSpacing.xs)
    }

    private func timelineRow(_ node: TraceTreeNode, isLast: Bool) -> some View {
        let span = node.span
        let hasChildren = viewModel.treeIndex.childrenByParent[span.id]?.isEmpty == false
        return HStack(alignment: .top, spacing: QMXSpacing.sm) {
            VStack(spacing: 0) {
                StatusDot(color: color(for: span), size: 6)
                    .padding(.top, 6)
                if !isLast {
                    Rectangle()
                        .fill(QMXTheme.driveListDivider)
                        .frame(width: 1)
                }
            }
            .frame(width: 6)

            VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                HStack(spacing: QMXSpacing.xs) {
                    if hasChildren {
                        Button {
                            viewModel.toggleExpanded(span.id)
                        } label: {
                            Image(systemName: viewModel.collapsedSpanIDs.contains(span.id) ? "chevron.right" : "chevron.down")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                                .frame(width: 14, height: 14)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(viewModel.collapsedSpanIDs.contains(span.id) ? "展开子节点" : "收起子节点")
                    }

                    Text(span.component)
                        .font(QMXTypography.monoValue)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)

                    if span.branch != "main" {
                        Text(span.branch)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(span.isAbandoned ? QMXTheme.warning : QMXTheme.accent)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }

                    Spacer(minLength: QMXSpacing.xs)

                    if span.durationMS > 0 {
                        Text(formatDuration(span.durationMS))
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .monospacedDigit()
                            .fixedSize(horizontal: true, vertical: false)
                    }
                }

                if !span.summary.isEmpty {
                    Text(span.summary)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if let pitfall = span.pitfallCode {
                    HStack(spacing: QMXSpacing.sm) {
                        Label(pitfall.label, systemImage: pitfall.symbol)
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.warning)
                        Text(span.resolved ? "已自愈" : "未自愈")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(span.resolved ? QMXTheme.success : QMXTheme.danger)
                        if !span.recoverySpanID.isEmpty {
                            Text("→ \(String(span.recoverySpanID.prefix(12)))")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }
                }

                if span.isAbandoned {
                    Text("已放弃分支")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.warning)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.leading, CGFloat(node.depth) * 12)
            .padding(.bottom, QMXSpacing.ms)
        }
        .onAppear {
            if isLast && viewModel.hasMorePages {
                Task { await viewModel.loadNextPage() }
            }
        }
    }

    private func formatDuration(_ ms: Int) -> String {
        if ms < 1000 { return "\(ms)ms" }
        return String(format: "%.1fs", Double(ms) / 1000.0)
    }

    private func color(for span: TraceSpan) -> Color {
        if span.isUnresolvedPitfall { return QMXTheme.danger }
        if span.isPitfall { return QMXTheme.warning }
        if span.outcome.isFailure { return QMXTheme.danger }
        if span.isAbandoned { return QMXTheme.textTertiary }
        return QMXTheme.success
    }
}
