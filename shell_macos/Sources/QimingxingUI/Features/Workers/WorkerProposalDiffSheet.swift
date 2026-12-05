import SwiftUI

/// Proposal review surface. The backend supplies the authoritative unified
/// diff; Swift never synthesizes YAML patches.
struct WorkerProposalDiffSheet: View {
    let proposal: WorkerProposal
    var isMutating = false
    let onClose: () -> Void
    let onAction: (WorkerProposalAction) -> Void

    private var isRegressed: Bool {
        guard let before = proposal.beforeMetrics.pitfallRate,
              let after = proposal.afterMetrics.pitfallRate else { return false }
        return after > before
    }

    var body: some View {
        QMXSheetScaffold(
            title: proposal.title,
            subtitle: "\(proposal.workerSlug) · \(proposal.pitfallCode?.label ?? "配置优化") · \(proposal.status.label)",
            indexLabel: "EVO",
            actions: {
                if proposal.status == .pending {
                    Button("忽略") {
                        onAction(.dismiss)
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(isMutating)

                    Button(isMutating ? "应用中…" : "确认应用") {
                        onAction(.apply)
                    }
                    .buttonStyle(.qmxProminent)
                    .disabled(isMutating)
                } else if proposal.status == .applied {
                    Button(isMutating ? "回滚中…" : "一键回滚") {
                        onAction(.revert)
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
                VStack(alignment: .leading, spacing: 14) {
                    if !proposal.rationale.isEmpty {
                        Text(proposal.rationale)
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    if isRegressed {
                        HStack(spacing: 7) {
                            Image(systemName: "exclamationmark.triangle.fill")
                                .font(.system(size: 12))
                            Text("应用后同类踩坑率上升，建议回滚并重新评估。")
                                .font(QMXTypography.caption)
                            Spacer()
                        }
                        .foregroundStyle(QMXTheme.warning)
                        .padding(10)
                        .background(RoundedRectangle(cornerRadius: 8).fill(QMXTheme.warningSoft))
                    }

                    metricsComparison

                    VStack(alignment: .leading, spacing: 6) {
                        Text("worker.yaml 改动")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(QMXTheme.textSecondary)

                        if proposal.unifiedDiff.isEmpty {
                            Text("后端未返回 unified_diff。")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                        } else {
                            Text(proposal.unifiedDiff)
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(10)
                                .background(
                                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                                        .fill(QMXTheme.quickEntryKeycapFill)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.6)
                                )
                        }
                    }

                    DisclosureGroup("查看完整 before / after YAML 与 Git 提交") {
                        VStack(alignment: .leading, spacing: 8) {
                            commitLine("base", proposal.baseGitCommit)
                            commitLine("applied", proposal.appliedGitCommit)
                            commitLine("reverted", proposal.revertedGitCommit)

                            Text("before_yaml")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text(proposal.beforeYAML.isEmpty ? "—" : proposal.beforeYAML)
                                .font(.system(size: 10.5, design: .monospaced))
                                .textSelection(.enabled)

                            Text("after_yaml")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text(proposal.afterYAML.isEmpty ? "—" : proposal.afterYAML)
                                .font(.system(size: 10.5, design: .monospaced))
                                .textSelection(.enabled)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, 6)
                    }
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                }
            }
        )
    }

    private var metricsComparison: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("前后 7 天对照")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(QMXTheme.textSecondary)

            HStack(spacing: 8) {
                metricColumn("指标", header: true)
                metricColumn("改动前")
                metricColumn("改动后")
            }

            metricRow("同类踩坑率", before: percent(proposal.beforeMetrics.pitfallRate), after: percent(proposal.afterMetrics.pitfallRate))
            metricRow("成功率", before: percent(proposal.beforeMetrics.successRate), after: percent(proposal.afterMetrics.successRate))
            metricRow("平均步数", before: number(proposal.beforeMetrics.averageSteps), after: number(proposal.afterMetrics.averageSteps))
            metricRow("单次成本", before: cost(proposal.beforeMetrics.averageCostCNY), after: cost(proposal.afterMetrics.averageCostCNY))
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 8).fill(QMXTheme.listSurface))
    }

    private func metricColumn(_ title: String, header: Bool = false) -> some View {
        Text(title)
            .font(.system(size: 10.5, weight: header ? .semibold : .regular, design: header ? .default : .monospaced))
            .foregroundStyle(header ? QMXTheme.textTertiary : QMXTheme.textPrimary)
            .frame(maxWidth: .infinity, alignment: header ? .leading : .trailing)
    }

    private func metricRow(_ label: String, before: String, after: String) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(before)
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundStyle(QMXTheme.textSecondary)
                .frame(maxWidth: .infinity, alignment: .trailing)
            Text(after)
                .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                .foregroundStyle(QMXTheme.textPrimary)
                .frame(maxWidth: .infinity, alignment: .trailing)
        }
    }

    private func commitLine(_ label: String, _ value: String) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(QMXTypography.monoLabel)
                .foregroundStyle(QMXTheme.textTertiary)
                .frame(width: 54, alignment: .leading)
            Text(value.isEmpty ? "—" : String(value.prefix(12)))
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundStyle(QMXTheme.textSecondary)
                .textSelection(.enabled)
        }
    }

    private func percent(_ value: Double?) -> String {
        guard let value else { return "—" }
        return String(format: "%.1f%%", value * 100)
    }

    private func number(_ value: Double?) -> String {
        guard let value else { return "—" }
        return String(format: "%.1f", value)
    }

    private func cost(_ value: Double?) -> String {
        guard let value else { return "—" }
        return String(format: "¥%.3f", value)
    }
}
