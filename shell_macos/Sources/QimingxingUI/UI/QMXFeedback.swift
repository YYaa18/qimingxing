import SwiftUI

/// Non-blocking feedback attached to the page or operation that produced it.
struct QMXInlineStatusBanner: View {
    enum Tone {
        case success
        case error
    }

    let message: String
    let isError: Bool
    let onDismiss: () -> Void

    var body: some View {
        HStack(spacing: QMXSpacing.sm) {
            Image(systemName: isError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                .font(QMXTypography.label)
                .foregroundStyle(isError ? QMXTheme.danger : QMXTheme.success)
            Text(message)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: QMXSpacing.sm)
            Button(action: onDismiss) {
                Image(systemName: "xmark")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(width: 24, height: 24)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("关闭提示")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, QMXSpacing.sm)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(isError ? QMXTheme.dangerSoft : QMXTheme.successSoft)
        )
    }
}

/// Shared loading, empty, error, and no-results presentation for native workbench pages.
struct QMXPageStateView: View {
    enum Style {
        case loading
        case empty
        case error
        case noResults
    }

    let style: Style
    var title: String? = nil
    var message: String? = nil
    var actionTitle: String? = nil
    var action: (() -> Void)? = nil
    var secondaryActionTitle: String? = nil
    var secondaryAction: (() -> Void)? = nil

    var body: some View {
        VStack(spacing: QMXSpacing.ms) {
            indicator
            Text(resolvedTitle)
                .font(QMXTypography.sectionTitle)
                .foregroundStyle(QMXTheme.textPrimary)
                .multilineTextAlignment(.center)
            if let message, !message.isEmpty {
                Text(message)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 420)
            }
            if let secondaryActionTitle, let secondaryAction {
                HStack(spacing: QMXSpacing.sm) {
                    if let actionTitle, let action {
                        Button(actionTitle, action: action)
                            .buttonStyle(.qmxProminent)
                    }
                    Button(secondaryActionTitle, action: secondaryAction)
                        .buttonStyle(.qmxSecondary)
                }
            } else if let actionTitle, let action {
                Button(actionTitle, action: action)
                    .buttonStyle(.qmxProminent)
            }
        }
        .padding(QMXSpacing.lg)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    @ViewBuilder
    private var indicator: some View {
        switch style {
        case .loading:
            QMXRingSpinner(size: 20, lineWidth: 2, color: QMXTheme.accent)
                .accessibilityHidden(true)
        case .empty:
            Image(systemName: "sparkles")
                .font(.system(size: 28, weight: .light))
                .foregroundStyle(QMXTheme.accent)
                .accessibilityHidden(true)
        case .error:
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 26, weight: .light))
                .foregroundStyle(QMXTheme.danger)
                .accessibilityHidden(true)
        case .noResults:
            Image(systemName: "magnifyingglass")
                .font(.system(size: 26, weight: .light))
                .foregroundStyle(QMXTheme.textTertiary)
                .accessibilityHidden(true)
        }
    }

    private var resolvedTitle: String {
        if let title { return title }
        switch style {
        case .loading: return "正在加载…"
        case .empty: return "暂无内容"
        case .error: return "加载失败"
        case .noResults: return "没有匹配的结果"
        }
    }
}
