import SwiftUI

/// Proposal review surface (Stitch v3.0 precision instrument spec).
/// The backend supplies the authoritative unified diff and 7-day metrics;
/// Swift never synthesizes YAML patches.
struct WorkerProposalDiffSheet: View {
    let proposal: WorkerProposal
    var workerDisplayName: String? = nil
    var isMutating = false
    var regressionGate: ProposalRegressionGateResult? = nil
    var isRunningGate = false
    var actionErrorMessage: String = ""
    var onRunRegressionGate: (() -> Void)? = nil
    let onClose: () -> Void
    let onAction: (WorkerProposalAction) -> Void

    @State private var requireRegressionGateOnApply = false

    private var displayWorkerName: String {
        let trimmed = (workerDisplayName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? proposal.workerSlug : trimmed
    }

    private var effectiveGate: ProposalRegressionGateResult? {
        regressionGate ?? proposal.regressionGate
    }

    private var regressionMessage: String? {
        proposal.regressionAlertMessage
    }

    private var showObservationWindow: Bool {
        (proposal.status == .applied || proposal.status == .reverted) && (proposal.appliedAt ?? 0) > 0
    }

    var body: some View {
        QMXSheetScaffold(
            title: proposal.title,
            subtitle: "\(displayWorkerName) · \(proposal.pitfallCode?.label ?? "配置优化") · \(proposal.status.label)",
            indexLabel: "优化",
            actions: {
                if proposal.status == .pending {
                    Button("忽略") {
                        onAction(.dismiss)
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(isMutating || isRunningGate)

                    Button(isMutating ? "启用中…" : (requireRegressionGateOnApply ? "验证通过后启用" : "确认启用")) {
                        onAction(requireRegressionGateOnApply ? .applyWithGate : .apply)
                    }
                    .buttonStyle(.qmxProminent)
                    .disabled(isMutating || isRunningGate)
                } else if proposal.status == .applied {
                    Button {
                        onAction(.revert)
                    } label: {
                        HStack(spacing: QMXSpacing.xs) {
                            Image(systemName: "arrow.uturn.backward")
                                .font(QMXTypography.label)
                            Text(isMutating ? "撤销中…" : "撤销本次调整")
                        }
                    }
                    .buttonStyle(.qmxDestructive)
                    .disabled(isMutating)
                }

                Button("完成") {
                    onClose()
                }
                .buttonStyle(.qmxSecondary)
            },
            content: {
                VStack(alignment: .leading, spacing: QMXSpacing.md) {
                    if !proposal.rationale.isEmpty {
                        Text(proposal.rationale)
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    if !actionErrorMessage.isEmpty {
                        HStack(alignment: .top, spacing: QMXSpacing.sm) {
                            StatusDot(color: QMXTheme.danger, size: 7)
                                .padding(.top, 5)
                            Text(actionErrorMessage)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.danger)
                                .fixedSize(horizontal: false, vertical: true)
                            Spacer(minLength: 0)
                        }
                        .padding(.horizontal, QMXSpacing.ms)
                        .padding(.vertical, QMXSpacing.sm)
                        .qmxCard(radius: QMXTheme.controlRadius, fill: QMXTheme.dangerSoft)
                    }

                    if proposal.status == .pending || effectiveGate != nil {
                        regressionGateCard
                    }

                    if showObservationWindow {
                        observationWindowCard
                    }

                    metricsComparisonGrid

                    if let warning = regressionMessage {
                        HStack(alignment: .top, spacing: QMXSpacing.sm) {
                            StatusDot(color: QMXTheme.warning, size: 7)
                                .padding(.top, 5)
                            Text(warning)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.warning)
                                .fixedSize(horizontal: false, vertical: true)
                            Spacer(minLength: 0)
                        }
                        .padding(.horizontal, QMXSpacing.ms)
                        .padding(.vertical, QMXSpacing.sm)
                        .qmxCard(radius: QMXTheme.controlRadius, fill: QMXTheme.warningSoft)
                    }

                    unifiedDiffSection

                    DisclosureGroup("查看技术详情（原始配置与版本记录）") {
                        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                            commitLine("配置文件", "workers/\(proposal.workerSlug)/worker.yaml")
                            commitLine("调整前", proposal.baseGitCommit)
                            commitLine("启用版本", proposal.appliedGitCommit)
                            commitLine("撤销版本", proposal.revertedGitCommit)

                            Text("调整前配置 (YAML)")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text(proposal.beforeYAML.isEmpty ? "—" : proposal.beforeYAML)
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textSecondary)
                                .textSelection(.enabled)

                            Text("调整后配置 (YAML)")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text(proposal.afterYAML.isEmpty ? "—" : proposal.afterYAML)
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textSecondary)
                                .textSelection(.enabled)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, QMXSpacing.sm)
                    }
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                }
            }
        )
    }

    // MARK: - Dry-Run Regression Gate

    private var regressionGateCard: some View {
        let gate = effectiveGate
        let tint: Color = {
            guard let gate else { return QMXTheme.textTertiary }
            if gate.skipped { return QMXTheme.textSecondary }
            return gate.passed ? QMXTheme.success : QMXTheme.danger
        }()
        let statusText: String = {
            if isRunningGate { return "正在用近 30 天出错记录验证…" }
            guard let gate else { return "尚未用历史问题验证" }
            if gate.skipped { return gate.reason.isEmpty ? "近 30 天无出错记录，无需验证" : gate.reason }
            let pct = Int((gate.passRate * 100.0).rounded())
            return gate.passed
                ? "验证通过 \(gate.passedCases)/\(gate.totalCases) 项（\(pct)%）"
                : "验证未通过 \(gate.passedCases)/\(gate.totalCases) 项（\(pct)%）"
        }()

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: QMXSpacing.sm) {
                    StatusDot(color: tint, size: 7)
                    Text("启用前验证")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .fixedSize(horizontal: true, vertical: false)
                    Text(statusText)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(tint)
                        .monospacedDigit()
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Spacer(minLength: QMXSpacing.sm)
                    if proposal.status == .pending, let onRunRegressionGate {
                        Button(isRunningGate ? "验证中…" : "先验证一下") {
                            onRunRegressionGate()
                        }
                        .buttonStyle(.qmxSecondary)
                        .disabled(isRunningGate || isMutating)
                    }
                }
                VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                    HStack(spacing: QMXSpacing.sm) {
                        StatusDot(color: tint, size: 7)
                        Text("启用前验证")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Spacer(minLength: 0)
                        if proposal.status == .pending, let onRunRegressionGate {
                            Button(isRunningGate ? "验证中…" : "先验证一下") {
                                onRunRegressionGate()
                            }
                            .buttonStyle(.qmxSecondary)
                            .disabled(isRunningGate || isMutating)
                        }
                    }
                    Text(statusText)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(tint)
                        .monospacedDigit()
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            if proposal.status == .pending {
                Toggle("启用前先用历史问题验证（未通过时不启用）", isOn: $requireRegressionGateOnApply)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .toggleStyle(.checkbox)
                    .disabled(isMutating || isRunningGate)
            }

            if let gate, !gate.caseResults.isEmpty {
                VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                    ForEach(gate.caseResults.prefix(5)) { item in
                        HStack(spacing: QMXSpacing.xs) {
                            StatusDot(color: item.passed ? QMXTheme.success : QMXTheme.danger, size: 5)
                            Text(item.title.isEmpty ? item.caseID : item.title)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textSecondary)
                                .lineLimit(1)
                                .truncationMode(.tail)
                            Spacer(minLength: QMXSpacing.xs)
                            Text(item.passed ? "通过" : (item.issues.first ?? "未通过"))
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(item.passed ? QMXTheme.success : QMXTheme.danger)
                                .lineLimit(1)
                                .truncationMode(.tail)
                        }
                    }
                }
            }
        }
        .padding(QMXSpacing.ms)
        .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
    }

    // MARK: - 7-Day Observation Window Progress

    @ViewBuilder
    private var observationWindowCard: some View {
        if proposal.status == .applied && !proposal.isAfterWindowComplete {
            TimelineView(.periodic(from: .now, by: 60)) { context in
                observationWindowCardBody(now: context.date.timeIntervalSince1970)
            }
        } else {
            observationWindowCardBody(now: Date().timeIntervalSince1970)
        }
    }

    private func observationWindowCardBody(now: Double) -> some View {
        let complete = proposal.isWindowComplete(now: now) && proposal.status == .applied
        let days = proposal.observedDays(now: now)
        let progress = proposal.observationProgress(now: now)
        let runsSuffix: String = {
            guard let runs = proposal.afterMetrics.runs, runs > 0 else { return "" }
            return " · 已运行 \(runs) 次"
        }()
        let statusLabel: String = {
            if proposal.status == .reverted {
                return "已撤销 · 观察至第 \(days) / 7 天\(runsSuffix)"
            }
            if complete {
                return "7 天完整对比\(runsSuffix)"
            }
            return "观察中 第 \(days) / 7 天\(runsSuffix)"
        }()
        let tint: Color = {
            if proposal.status == .reverted { return QMXTheme.textTertiary }
            return complete ? QMXTheme.success : QMXTheme.accent
        }()

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: QMXSpacing.sm) {
                    StatusDot(color: tint, size: 7)
                    Text("效果观察（调整前后 7 天对比）")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .fixedSize(horizontal: true, vertical: false)
                    Spacer(minLength: QMXSpacing.sm)
                    Text(statusLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(tint)
                        .monospacedDigit()
                        .fixedSize(horizontal: true, vertical: false)
                }
                VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                    HStack(spacing: QMXSpacing.sm) {
                        StatusDot(color: tint, size: 7)
                        Text("效果观察")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.textPrimary)
                    }
                    Text(statusLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(tint)
                        .monospacedDigit()
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(QMXTheme.surfaceMuted)
                    Capsule()
                        .fill(tint)
                        .frame(width: max(6, geo.size.width * progress))
                }
            }
            .frame(height: 6)
        }
        .padding(QMXSpacing.ms)
        .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
    }

    // MARK: - 4-Column Before / After Telemetry Cards

    private var metricsComparisonGrid: some View {
        let columns = [
            GridItem(.adaptive(minimum: 148), spacing: QMXSpacing.sm)
        ]

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack {
                Text("调整前后 7 天对比")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textSecondary)
                Spacer()
                if let beforeRuns = proposal.beforeMetrics.runs, beforeRuns > 0 {
                    Text("调整前运行 \(beforeRuns) 次")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                }
            }

            LazyVGrid(columns: columns, alignment: .leading, spacing: QMXSpacing.sm) {
                metricComparisonCard(
                    title: "成功率",
                    beforeText: percent(proposal.beforeMetrics.successRate),
                    afterText: percent(proposal.afterMetrics.successRate),
                    delta: percentPointDelta(
                        before: proposal.beforeMetrics.successRate,
                        after: proposal.afterMetrics.successRate,
                        higherIsBetter: true
                    )
                )
                metricComparisonCard(
                    title: "平均步数",
                    beforeText: number(proposal.beforeMetrics.averageSteps),
                    afterText: number(proposal.afterMetrics.averageSteps, suffix: " 步"),
                    delta: relativePercentDelta(
                        before: proposal.beforeMetrics.averageSteps,
                        after: proposal.afterMetrics.averageSteps,
                        higherIsBetter: false
                    )
                )
                metricComparisonCard(
                    title: "单次成本",
                    beforeText: cost(proposal.beforeMetrics.averageCostCNY),
                    afterText: cost(proposal.afterMetrics.averageCostCNY),
                    delta: relativePercentDelta(
                        before: proposal.beforeMetrics.averageCostCNY,
                        after: proposal.afterMetrics.averageCostCNY,
                        higherIsBetter: false
                    )
                )
                metricComparisonCard(
                    title: "同类出错率",
                    beforeText: percent(proposal.beforeMetrics.pitfallRate),
                    afterText: percent(proposal.afterMetrics.pitfallRate),
                    delta: percentPointDelta(
                        before: proposal.beforeMetrics.pitfallRate,
                        after: proposal.afterMetrics.pitfallRate,
                        higherIsBetter: false
                    )
                )
            }
        }
    }

    private struct MetricDelta {
        let text: String
        let color: Color
        let isAfterPresent: Bool
    }

    private func metricComparisonCard(
        title: String,
        beforeText: String,
        afterText: String,
        delta: MetricDelta
    ) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            Text(title)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
                .lineLimit(1)

            HStack(alignment: .firstTextBaseline, spacing: QMXSpacing.xs) {
                if delta.isAfterPresent {
                    Text(beforeText)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .strikethrough(beforeText != "—", color: QMXTheme.textTertiary)
                        .monospacedDigit()
                        .lineLimit(1)
                    Text(afterText)
                        .font(QMXTypography.rowTitle)
                        .foregroundStyle(delta.color == QMXTheme.textTertiary ? QMXTheme.textPrimary : delta.color)
                        .monospacedDigit()
                        .lineLimit(1)
                } else {
                    Text(beforeText)
                        .font(QMXTypography.rowTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .monospacedDigit()
                        .lineLimit(1)
                }
            }

            Text(delta.text)
                .font(QMXTypography.monoLabel)
                .foregroundStyle(delta.color)
                .monospacedDigit()
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(QMXSpacing.ms)
        .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
    }

    // MARK: - Syntax-Highlighted Unified Diff

    private var unifiedDiffSection: some View {
        let diffLines = proposal.unifiedDiff
            .replacingOccurrences(of: "\r\n", with: "\n")
            .split(separator: "\n", omittingEmptySubsequences: false)
            .map(String.init)
        return VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            Text("具体调整内容")
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.textSecondary)

            if proposal.unifiedDiff.isEmpty {
                Text("暂无改动详情。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(QMXSpacing.ms)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
            } else {
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text("配置改动对比")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                        Spacer(minLength: QMXSpacing.sm)
                        Text("绿色为新增 · 红色为移除")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }
                    .padding(.horizontal, QMXSpacing.ms)
                    .padding(.vertical, QMXSpacing.sm)

                    Divider().opacity(0.6)

                    ScrollView(.horizontal, showsIndicators: true) {
                        VStack(alignment: .leading, spacing: 0) {
                            ForEach(Array(diffLines.enumerated()), id: \.offset) { _, line in
                                diffLineRow(line)
                            }
                        }
                        .frame(minWidth: 520, alignment: .leading)
                        .padding(.vertical, QMXSpacing.xs)
                    }
                }
                .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
            }
        }
    }

    private func diffLineRow(_ line: String) -> some View {
        let isAdd = line.hasPrefix("+") && !line.hasPrefix("+++")
        let isDel = line.hasPrefix("-") && !line.hasPrefix("---")
        let isHunk = line.hasPrefix("@@")
        let isMeta = line.hasPrefix("+++") || line.hasPrefix("---")

        let fg: Color = {
            if isAdd { return QMXTheme.success }
            if isDel { return QMXTheme.danger }
            if isHunk { return QMXTheme.accent }
            if isMeta { return QMXTheme.textTertiary }
            return QMXTheme.textSecondary
        }()

        let bg: Color = {
            if isAdd { return QMXTheme.successSoft.opacity(0.65) }
            if isDel { return QMXTheme.dangerSoft.opacity(0.65) }
            if isHunk { return QMXTheme.accentSoft.opacity(0.45) }
            return .clear
        }()

        return Text(line.isEmpty ? " " : line)
            .font(QMXTypography.monoLabel)
            .foregroundStyle(fg)
            .textSelection(.enabled)
            .padding(.horizontal, QMXSpacing.ms)
            .padding(.vertical, 2)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(bg)
    }

    // MARK: - Formatting & Delta Helpers

    private func commitLine(_ label: String, _ value: String) -> some View {
        HStack(spacing: QMXSpacing.sm) {
            Text(label)
                .font(QMXTypography.monoLabel)
                .foregroundStyle(QMXTheme.textTertiary)
                .frame(width: 60, alignment: .leading)
            Text(value.isEmpty ? "—" : String(value.prefix(12)))
                .font(QMXTypography.monoLabel)
                .foregroundStyle(QMXTheme.textSecondary)
                .textSelection(.enabled)
        }
    }

    private func percentPointDelta(
        before: Double?,
        after: Double?,
        higherIsBetter: Bool
    ) -> MetricDelta {
        guard let after else {
            return MetricDelta(text: "启用后开始统计", color: QMXTheme.textTertiary, isAfterPresent: false)
        }
        guard let before else {
            return MetricDelta(text: "首次统计", color: QMXTheme.textTertiary, isAfterPresent: true)
        }
        let diff = (after - before) * 100.0
        if abs(diff) < 0.05 {
            return MetricDelta(text: "持平 0.0%", color: QMXTheme.textTertiary, isAfterPresent: true)
        }
        let improved = higherIsBetter ? diff > 0 : diff < 0
        let sign = diff > 0 ? "+" : ""
        return MetricDelta(
            text: String(format: "%@%.1f%%", sign, diff),
            color: improved ? QMXTheme.success : QMXTheme.danger,
            isAfterPresent: true
        )
    }

    private func relativePercentDelta(
        before: Double?,
        after: Double?,
        higherIsBetter: Bool
    ) -> MetricDelta {
        guard let after else {
            return MetricDelta(text: "启用后开始统计", color: QMXTheme.textTertiary, isAfterPresent: false)
        }
        guard let before, before > 0 else {
            return MetricDelta(text: "首次统计", color: QMXTheme.textTertiary, isAfterPresent: true)
        }
        let pct = ((after - before) / before) * 100.0
        if abs(pct) < 0.05 {
            return MetricDelta(text: "持平 0.0%", color: QMXTheme.textTertiary, isAfterPresent: true)
        }
        let improved = higherIsBetter ? pct > 0 : pct < 0
        let sign = pct > 0 ? "+" : ""
        return MetricDelta(
            text: String(format: "%@%.1f%%", sign, pct),
            color: improved ? QMXTheme.success : QMXTheme.danger,
            isAfterPresent: true
        )
    }

    private func percent(_ value: Double?) -> String {
        guard let value else { return "—" }
        return String(format: "%.1f%%", value * 100)
    }

    private func number(_ value: Double?, suffix: String = "") -> String {
        guard let value else { return "—" }
        return String(format: "%.1f%@", value, suffix)
    }

    private func cost(_ value: Double?) -> String {
        guard let value else { return "—" }
        return String(format: "¥%.3f", value)
    }
}
