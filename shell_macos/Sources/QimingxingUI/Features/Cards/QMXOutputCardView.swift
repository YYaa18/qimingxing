import SwiftUI

/// Native renderer for `output.card` (title, type badge, markdown body,
/// server-issued actions). `dismiss` is fold/unfold and never leaves the app.
struct QMXOutputCardView: View {
    let card: OutputCardItem
    var isBusy: Bool = false
    var onOpenTable: ((QMXMarkdownTable) -> Void)? = nil
    var onCopy: ((String) -> Void)? = nil
    var onCollapsedChange: ((Bool) -> Void)? = nil
    var onAction: (CardActionItem) -> Void = { _ in }
    var onSurfaceAction: ((String, [String: Any]) -> Void)? = nil

    @State private var isCollapsed = false
    @State private var pendingActionId: String?
    @State private var isHeaderHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header

            if !isCollapsed, (!card.contentMarkdown.isEmpty || card.isInteractiveHTML) {
                cardBodyContent
            }

            if !isCollapsed, (!card.actions.isEmpty || isPluginCard) {
                actionRow
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .fill(QMXTheme.surfaceRaised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                .stroke(QMXTheme.hairline, lineWidth: 1)
        )
        .accessibilityElement(children: .contain)
        .onChange(of: isBusy) { busy in
            if !busy { pendingActionId = nil }
        }
    }

    private var header: some View {
        Button {
            toggleCollapsed()
        } label: {
            HStack(spacing: 8) {
                Text(card.title.isEmpty ? "提示" : card.title)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(2)

                Text(badgeLabel)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(QMXTheme.surfaceMuted, in: Capsule())

                Spacer(minLength: 0)

                Image(systemName: isCollapsed ? "chevron.down" : "chevron.up")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(isHeaderHovered ? QMXTheme.textPrimary : QMXTheme.textTertiary)
                    .frame(width: 22, height: 22)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { isHeaderHovered = $0 }
        .help(isCollapsed ? "展开卡片" : "收起卡片")
    }

    private var actionRow: some View {
        HStack(spacing: 8) {
            if let onCopy, !card.actions.contains(where: { $0.id == "copy" }) {
                Button("复制") { onCopy(card.contentMarkdown) }
                    .buttonStyle(.plain)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(QMXTheme.surfaceMuted.opacity(0.75), in: Capsule())
            }

            ForEach(card.actions) { action in
                let disabled = isActionDisabled(action)
                Button(action.label) { handle(action) }
                    .buttonStyle(QMXReadablePlainButtonStyle())
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(
                        disabled ? QMXTheme.textSecondary : QMXTheme.textPrimary
                    )
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(QMXTheme.surfaceMuted.opacity(disabled ? 0.58 : 0.78), in: Capsule())
                    .disabled(disabled)
            }
            if isPluginCard, !card.actions.contains(where: { $0.id == "open_plugins" || $0.id == "manage_plugins" }) {
                Button("管理插件") {
                    NotificationCenter.default.post(name: .qmxOpenSettings, object: "plugins")
                }
                .buttonStyle(QMXReadablePlainButtonStyle())
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.accent)
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(QMXTheme.accentSoft, in: Capsule())
            }
            Spacer(minLength: 0)
        }
    }

    @ViewBuilder
    private var cardBodyContent: some View {
        let stripped = QMXCardMarkers.strip(card.contentMarkdown)
        if card.isInteractiveHTML {
            QMXInteractiveHTMLView(
                cardId: card.cardId,
                htmlContent: card.htmlContent,
                dataModelJSON: card.dataModelJSON,
                heightHint: card.heightHint,
                onAction: { actionId, data in
                    if let onSurfaceAction {
                        onSurfaceAction(actionId, data)
                    } else {
                        onAction(CardActionItem(id: actionId, label: actionId))
                    }
                },
                onCopy: onCopy
            )
        } else {
            switch card.cardType.lowercased() {
            case "metrics":
                if let metrics = QMXStructuredCardParser.parseMetrics(stripped) {
                    QMXMetricsCardBodyView(data: metrics)
                } else {
                    fallbackMarkdown(stripped)
                }
            case "timeline":
                if let timeline = QMXStructuredCardParser.parseTimeline(stripped) {
                    QMXTimelineCardBodyView(data: timeline)
                } else {
                    fallbackMarkdown(stripped)
                }
            case "comparison":
                if let comparison = QMXStructuredCardParser.parseComparison(stripped) {
                    QMXComparisonCardBodyView(data: comparison)
                } else {
                    fallbackMarkdown(stripped)
                }
            default:
                fallbackMarkdown(stripped)
            }
        }
    }

    private func fallbackMarkdown(_ markdown: String) -> some View {
        MarkdownMessageView(
            text: markdown,
            inlineMaxColumns: 4,
            onOpenTable: onOpenTable
        )
    }

    private var isPluginCard: Bool {
        let lower = card.cardType.lowercased()
        return lower == "plugin" || lower == "plugin_list"
    }

    private var badgeLabel: String {
        if card.isInteractiveHTML { return "交互组件" }
        switch card.cardType.lowercased() {
        case "spoiler_steps": return "防剧透"
        case "metrics": return "指标"
        case "timeline": return "时间线"
        case "comparison": return "对比"
        case "interactive_html": return "交互组件"
        case "plugin": return "插件结果"
        case "plugin_list": return "插件列表"
        case "markdown": return "卡片"
        default: return card.cardType.isEmpty ? "卡片" : card.cardType
        }
    }

    private func isActionDisabled(_ action: CardActionItem) -> Bool {
        guard action.id != "dismiss",
              action.id != "copy",
              action.id != "open_plugins",
              action.id != "manage_plugins" else { return false }
        return isBusy || pendingActionId != nil
    }

    private func toggleCollapsed() {
        let next = !isCollapsed
        withAnimation(QMXMotion.animation(next ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion)) {
            isCollapsed = next
        }
        onCollapsedChange?(next)
    }

    private func handle(_ action: CardActionItem) {
        if action.id == "dismiss" {
            if !isCollapsed {
                toggleCollapsed()
            }
            return
        }
        if action.id == "copy", let onCopy {
            onCopy(card.contentMarkdown)
            return
        }
        if action.id == "open_plugins" || action.id == "manage_plugins" {
            NotificationCenter.default.post(name: .qmxOpenSettings, object: "plugins")
            return
        }
        guard pendingActionId == nil, !isBusy else { return }
        pendingActionId = action.id
        onAction(action)
    }
}
