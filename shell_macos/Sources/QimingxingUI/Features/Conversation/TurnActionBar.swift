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
    var compact: Bool = false
    let onCopy: () -> Void
    var onPromote: (() -> Void)? = nil
    var onRate: ((String) -> Void)? = nil
    var onOpenWorkspace: (() -> Void)? = nil

    @State private var hoveredID: String? = nil

    var body: some View {
        HStack(spacing: compact ? QMXSpacing.xs : QMXSpacing.sm) {
            actionPill(
                id: "copy",
                icon: isCopied ? "checkmark" : "doc.on.doc",
                label: isCopied ? "已复制" : "复制",
                tint: isCopied ? QMXTheme.success : nil,
                disabled: !enabled,
                help: "复制本轮回答",
                action: onCopy
            )

            if let onPromote {
                actionPill(
                    id: "promote",
                    icon: isPromoted ? "checkmark.circle" : "doc.badge.plus",
                    label: isPromoting ? "正在沉淀…" : (isPromoted ? "已沉淀" : promoteLabel),
                    tint: isPromoted ? QMXTheme.success : nil,
                    disabled: !enabled || isPromoting,
                    help: "将本轮回答沉淀为本地文档或智能表格",
                    action: onPromote
                )
            }

            if let onRate, enabled {
                HStack(spacing: 2) {
                    ratingButton(id: "up", symbol: "hand.thumbsup", active: rating == "up", help: "有帮助") {
                        onRate("up")
                    }
                    ratingButton(id: "down", symbol: "hand.thumbsdown", active: rating == "down", help: "没帮助") {
                        onRate("down")
                    }
                }
            }

            if let timestampText, !timestampText.isEmpty {
                Text(timestampText)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                    .padding(.horizontal, QMXSpacing.xs)
            }

            if let workspaceButtonLabel, let onOpenWorkspace {
                let isHovered = hoveredID == "workspace"
                Button(action: onOpenWorkspace) {
                    Text(workspaceButtonLabel)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                        .padding(.horizontal, compact ? 7 : 8)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(isHovered ? QMXTheme.accentSoft : .clear)
                        )
                        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
                .buttonStyle(.plain)
                .onHover { hoveredID = $0 ? "workspace" : (hoveredID == "workspace" ? nil : hoveredID) }
                .help("在工作区查看当前对话完整上下文")
            }
        }
    }

    private func actionPill(
        id: String,
        icon: String,
        label: String,
        tint: Color?,
        disabled: Bool,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        let isHovered = hoveredID == id && !disabled
        let fg: Color = {
            if let tint { return tint }
            if disabled { return QMXTheme.textTertiary }
            return isHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary
        }()
        return Button(action: action) {
            HStack(spacing: QMXSpacing.xs) {
                Image(systemName: icon)
                    .font(QMXTypography.label)
                Text(label)
                    .font(QMXTypography.label)
                    .lineLimit(1)
            }
            .foregroundStyle(fg)
            .padding(.horizontal, compact ? 6 : 8)
            .frame(height: 26)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(isHovered ? QMXTheme.quickEntryRowHover : .clear)
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .onHover { hoveredID = $0 ? id : (hoveredID == id ? nil : hoveredID) }
        .help(help)
    }

    private func ratingButton(
        id: String,
        symbol: String,
        active: Bool,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        let isHovered = hoveredID == id
        return Button(action: action) {
            Image(systemName: active ? "\(symbol).fill" : symbol)
                .font(QMXTypography.label)
                .foregroundStyle(
                    active
                        ? QMXTheme.accent
                        : (isHovered ? QMXTheme.textPrimary : QMXTheme.textTertiary)
                )
                .frame(width: 24, height: 24)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(active ? QMXTheme.accentSoft : (isHovered ? QMXTheme.quickEntryRowHover : .clear))
                )
                .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { hoveredID = $0 ? id : (hoveredID == id ? nil : hoveredID) }
        .help(help)
    }
}
