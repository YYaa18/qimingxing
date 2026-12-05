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

    var body: some View {
        if let featured {
            HStack(spacing: 10) {
                Image(systemName: featured.status == .pending ? "sparkles" : "checkmark.seal.fill")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(featured.status == .pending ? QMXTheme.accent : QMXTheme.success)

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(featured.status == .pending ? "配置进化提案" : "已应用配置优化")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)
                        if pendingCount > 1 {
                            Text("\(pendingCount) 项待确认")
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(QMXTheme.accent)
                        }
                    }
                    Text(featured.title)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                }

                Spacer(minLength: 8)

                if isLoading {
                    QMXRingSpinner(size: 11, lineWidth: 1.5, color: QMXTheme.textTertiary)
                }

                Button(featured.status == .pending ? "查看 Diff" : "查看对照") {
                    onSelect(featured)
                }
                .buttonStyle(.qmxSecondary)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(featured.status == .pending ? QMXTheme.accentSoft.opacity(0.7) : QMXTheme.successSoft.opacity(0.6))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .strokeBorder(featured.status == .pending ? QMXTheme.accent.opacity(0.25) : QMXTheme.success.opacity(0.22), lineWidth: 0.7)
            )
        }
    }
}
