import SwiftUI

/// Unified answer action bar reused across QuickEntry (compact footer) and Workspace ThreadDetail.
/// Surfaces consistent copy, promote (沉淀), optional feedback rating, timestamp, and workspace handoff.
struct TurnActionBar: View {
    let isCopied: Bool
    var isPromoting: Bool = false
    var isPromoted: Bool = false
    var rating: String? = nil
    var timestampText: String? = nil
    var promoteLabel: String = "沉淀"
    var workspaceButtonLabel: String? = nil
    var enabled: Bool = true
    let onCopy: () -> Void
    var onPromote: (() -> Void)? = nil
    var onRate: ((String) -> Void)? = nil
    var onOpenWorkspace: (() -> Void)? = nil

    var body: some View {
        HStack(spacing: QMXSpacing.ms) {
            Button(action: onCopy) {
                HStack(spacing: QMXSpacing.xs) {
                    Image(systemName: isCopied ? "checkmark" : "doc.on.doc")
                        .font(QMXTypography.label)
                    Text(isCopied ? "已复制" : "复制")
                        .font(QMXTypography.label)
                }
                .foregroundStyle(
                    isCopied
                        ? QMXTheme.success
                        : (enabled ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                )
                .frame(height: 24)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!enabled)
            .help("复制本轮回答")

            if let onPromote {
                Button(action: onPromote) {
                    HStack(spacing: QMXSpacing.xs) {
                        Image(systemName: isPromoted ? "checkmark.circle" : "doc.badge.plus")
                            .font(QMXTypography.label)
                        Text(isPromoting ? "正在沉淀…" : (isPromoted ? "已沉淀" : promoteLabel))
                            .font(QMXTypography.label)
                    }
                    .foregroundStyle(
                        isPromoted
                            ? QMXTheme.success
                            : (enabled ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                    )
                    .frame(height: 24)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!enabled || isPromoting)
                .help("将本轮回答沉淀为本地文档或智能表格")
            }

            if let onRate, enabled {
                HStack(spacing: QMXSpacing.xs) {
                    ratingButton(symbol: "hand.thumbsup", active: rating == "up", help: "有帮助") {
                        onRate("up")
                    }
                    ratingButton(symbol: "hand.thumbsdown", active: rating == "down", help: "没帮助") {
                        onRate("down")
                    }
                }
            }

            if let timestampText, !timestampText.isEmpty {
                Text(timestampText)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
            }

            if let workspaceButtonLabel, let onOpenWorkspace {
                Button(action: onOpenWorkspace) {
                    Text(workspaceButtonLabel)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .frame(height: 24)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("在工作区查看当前对话完整上下文")
            }
        }
    }

    private func ratingButton(
        symbol: String,
        active: Bool,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: active ? "\(symbol).fill" : symbol)
                .font(QMXTypography.label)
                .foregroundStyle(active ? QMXTheme.accent : QMXTheme.textTertiary)
                .frame(width: 24, height: 24)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(help)
    }
}
