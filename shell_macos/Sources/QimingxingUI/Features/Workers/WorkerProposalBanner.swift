import SwiftUI

/// Compact evolution notice for the selected worker workbench.
struct WorkerProposalBanner: View {
    let proposals: [WorkerProposal]
    var isLoading = false
    let onSelect: (WorkerProposal) -> Void

    private var featured: WorkerProposal? {
        proposals.first(where: { $0.status == .pending })
            ?? proposals.first(where: { $0.status == .applied })
    }

    private var pendingCount: Int {
        proposals.filter { $0.status == .pending }.count
    }

    private func badgeText(for proposal: WorkerProposal, now: Double) -> String? {
        if proposal.status == .pending {
            return pendingCount > 1 ? "\(pendingCount) 项待确认" : nil
        }
        if proposal.status == .applied, (proposal.appliedAt ?? 0) > 0 {
            return proposal.isWindowComplete(now: now)
                ? "7 天完整对照"
                : "观察中 第 \(proposal.observedDays(now: now))/7 天"
        }
        return nil
    }

    var body: some View {
        if let featured {
            if featured.status == .applied && !featured.isAfterWindowComplete && (featured.appliedAt ?? 0) > 0 {
                TimelineView(.periodic(from: .now, by: 60)) { context in
                    bannerBody(for: featured, now: context.date.timeIntervalSince1970)
                }
            } else {
                bannerBody(for: featured, now: Date().timeIntervalSince1970)
            }
        }
    }

    private func bannerBody(for featured: WorkerProposal, now: Double) -> some View {
        let isPending = featured.status == .pending
        let accentColor = isPending ? QMXTheme.accent : QMXTheme.success

        return HStack(spacing: QMXSpacing.ms) {
            Image(systemName: isPending ? "sparkles" : "checkmark.seal.fill")
                .font(QMXTypography.cardTitle)
                .foregroundStyle(accentColor)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: QMXSpacing.sm) {
                    Text(isPending ? "配置进化提案" : "已应用配置优化")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textPrimary)
                    if let badge = badgeText(for: featured, now: now) {
                        Text(badge)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(accentColor)
                            .monospacedDigit()
                    }
                }
                Text(featured.title)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(1)
            }

            Spacer(minLength: QMXSpacing.sm)

            if isLoading {
                QMXRingSpinner(size: 11, lineWidth: 1.5, color: QMXTheme.textTertiary)
            }

            Button(isPending ? "查看 Diff" : "查看对照") {
                onSelect(featured)
            }
            .buttonStyle(.qmxSecondary)
        }
        .padding(.horizontal, QMXSpacing.md)
        .padding(.vertical, QMXSpacing.sm)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .fill(isPending ? QMXTheme.accentSoft.opacity(0.7) : QMXTheme.successSoft.opacity(0.6))
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .strokeBorder(accentColor.opacity(0.24), lineWidth: 0.75)
        )
    }
}
