import SwiftUI

/// Single unified status lane shared across QuickEntry, Workspace ThreadDetail, and Task headers.
/// Enforces one-phase-at-a-time presentation:
/// `queued -> thinking (collapsible reasoning) -> tooling (label) -> streaming -> completed (foldedSummary) | cancelled | error`.
struct TurnStatusLane: View {
    let phase: ConversationTurnPhase
    var toolStatusText: String = ""
    var reasoningText: String = ""
    var reasoningElapsedSec: Double = 0
    var foldedSummary: String? = nil
    var errorMessage: String? = nil
    var compact: Bool = false
    var onReasoningExpandedChange: ((Bool) -> Void)? = nil

    @State private var showReasoningDetail = false
    @State private var isReasoningHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var hasReasoning: Bool {
        !reasoningText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var elapsedLabel: String {
        String(format: "%.1fs", max(0.1, reasoningElapsedSec))
    }

    private var activeLabel: String {
        let trimmedTool = toolStatusText.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedTool.isEmpty {
            return trimmedTool
        }
        switch phase {
        case .queued:
            return "正在准备回复…"
        case .thinking:
            return "正在思考与调度…"
        case .tooling:
            return "正在调用工具…"
        case .streaming:
            return "正在生成回复…"
        case .completed:
            return foldedSummary ?? ""
        case .cancelled:
            return "已停止生成"
        case .error:
            return errorMessage?.isEmpty == false ? (errorMessage ?? "生成出错") : "生成出错"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            switch phase {
            case .queued, .thinking, .tooling, .streaming:
                liveRow
            case .completed:
                completedRow
            case .cancelled:
                terminalRow(icon: "stop.circle", color: QMXTheme.textTertiary, text: activeLabel)
            case .error:
                terminalRow(icon: "exclamationmark.triangle", color: QMXTheme.warning, text: activeLabel)
            }

            if showReasoningDetail, hasReasoning {
                reasoningBody
                    .transition(reduceMotion ? .opacity : .opacity.combined(with: .offset(y: -2)))
            }
        }
    }

    private func toggleReasoning() {
        let next = !showReasoningDetail
        withAnimation(QMXMotion.animation(next ? .qmxGlide : .qmxExit, reduceMotion: reduceMotion)) {
            showReasoningDetail = next
        }
        onReasoningExpandedChange?(next)
    }

    @ViewBuilder
    private var liveRow: some View {
        let rowContent = HStack(spacing: QMXSpacing.sm) {
            QMXRingSpinner(size: compact ? 12 : 13, lineWidth: 1.75, color: QMXTheme.accent)
            Text(activeLabel)
                .font(compact ? QMXTypography.label : QMXTypography.body)
                .foregroundStyle(QMXTheme.textSecondary)
                .lineLimit(1)
                .truncationMode(.tail)

            Spacer(minLength: QMXSpacing.sm)

            if hasReasoning {
                HStack(spacing: QMXSpacing.xs) {
                    Text("思考过程 \(elapsedLabel)")
                        .font(QMXTypography.label)
                        .monospacedDigit()
                    Image(systemName: showReasoningDetail ? "chevron.up" : "chevron.down")
                        .font(QMXTypography.caption)
                }
                .foregroundStyle(
                    showReasoningDetail
                        ? QMXTheme.accent
                        : (isReasoningHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                )
                .padding(.horizontal, QMXSpacing.sm)
                .frame(height: 22)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(
                            showReasoningDetail
                                ? QMXTheme.accentSoft
                                : (isReasoningHovered ? QMXTheme.quickEntryRowHover : .clear)
                        )
                )
                .fixedSize()
            }
        }
        .contentShape(Rectangle())

        if hasReasoning {
            Button {
                toggleReasoning()
            } label: {
                rowContent
            }
            .buttonStyle(.plain)
            .onHover { isReasoningHovered = $0 }
        } else {
            // Do not wrap in a disabled Button — macOS dims disabled button labels below 4.5:1 contrast.
            rowContent
        }
    }

    @ViewBuilder
    private var completedRow: some View {
        if let summary = foldedSummary, !summary.isEmpty {
            HStack(spacing: QMXSpacing.sm) {
                Image(systemName: "checkmark.circle")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.success)
                Text(summary)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                    .lineLimit(1)

                if hasReasoning {
                    Spacer(minLength: QMXSpacing.sm)
                    reasoningToggleChip
                }
            }
        } else if hasReasoning {
            reasoningToggleChip
        }
    }

    private var reasoningToggleChip: some View {
        Button {
            toggleReasoning()
        } label: {
            HStack(spacing: QMXSpacing.xs) {
                Image(systemName: "brain")
                    .font(QMXTypography.label)
                Text("思考过程 · \(elapsedLabel)")
                    .font(QMXTypography.caption)
                    .monospacedDigit()
                Image(systemName: showReasoningDetail ? "chevron.up" : "chevron.down")
                    .font(QMXTypography.caption)
            }
            .foregroundStyle(
                showReasoningDetail
                    ? QMXTheme.accent
                    : (isReasoningHovered ? QMXTheme.textPrimary : QMXTheme.textTertiary)
            )
            .padding(.horizontal, QMXSpacing.sm)
            .frame(height: 22)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(
                        showReasoningDetail
                            ? QMXTheme.accentSoft
                            : (isReasoningHovered ? QMXTheme.quickEntryRowHover : .clear)
                    )
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { isReasoningHovered = $0 }
    }

    private func terminalRow(icon: String, color: Color, text: String) -> some View {
        HStack(spacing: QMXSpacing.xs) {
            Image(systemName: icon)
                .font(QMXTypography.label)
                .foregroundStyle(color)
            Text(text)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
                .lineLimit(2)
        }
    }

    private var reasoningBody: some View {
        ScrollView(.vertical, showsIndicators: true) {
            Text(reasoningText)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .lineSpacing(3)
                .frame(maxWidth: .infinity, alignment: .leading)
                .textSelection(.enabled)
        }
        .frame(maxHeight: compact ? 148 : 220)
        .padding(.horizontal, QMXSpacing.ms)
        .padding(.vertical, QMXSpacing.sm)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }
}
