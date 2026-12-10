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

    @State private var showReasoningDetail = false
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
            }
        }
    }

    private var liveRow: some View {
        Button {
            guard hasReasoning else { return }
            withAnimation(QMXMotion.animation(showReasoningDetail ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion)) {
                showReasoningDetail.toggle()
            }
        } label: {
            HStack(spacing: QMXSpacing.sm) {
                QMXRingSpinner(size: compact ? 12 : 13, lineWidth: 1.75, color: QMXTheme.accent)
                Text(activeLabel)
                    .font(compact ? QMXTypography.label : QMXTypography.body)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.tail)

                Spacer(minLength: QMXSpacing.sm)

                if hasReasoning {
                    Text("思考过程 \(elapsedLabel) \(showReasoningDetail ? "▴" : "▾")")
                        .font(QMXTypography.label)
                        .foregroundStyle(showReasoningDetail ? QMXTheme.accent : QMXTheme.textTertiary)
                        .fixedSize()
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!hasReasoning)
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
            withAnimation(QMXMotion.animation(showReasoningDetail ? .qmxExit : .qmxGlide, reduceMotion: reduceMotion)) {
                showReasoningDetail.toggle()
            }
        } label: {
            HStack(spacing: QMXSpacing.xs) {
                Image(systemName: "brain")
                    .font(QMXTypography.label)
                    .foregroundStyle(showReasoningDetail ? QMXTheme.accent : QMXTheme.textTertiary)
                Text("思考过程 · \(elapsedLabel) \(showReasoningDetail ? "▴" : "▾")")
                    .font(QMXTypography.caption)
                    .foregroundStyle(showReasoningDetail ? QMXTheme.accent : QMXTheme.textTertiary)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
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
                .frame(maxWidth: .infinity, alignment: .leading)
                .textSelection(.enabled)
        }
        .frame(maxHeight: compact ? 150 : 220)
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
