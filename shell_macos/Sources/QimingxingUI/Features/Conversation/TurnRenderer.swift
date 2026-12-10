import SwiftUI

enum TurnRenderDensity: Equatable {
    case compact
    case full

    var defaultFontSize: CGFloat {
        switch self {
        case .compact: return 15
        case .full: return 15
        }
    }

    var tableActionLabel: String {
        switch self {
        case .compact: return "媒体区"
        case .full: return "表格预览"
        }
    }
}

/// Unified conversation turn answer renderer shared by QuickEntry and Workspace ThreadDetail.
/// Delegates both live streaming and settled historical turns to `StreamingAnswerContentView`,
/// guaranteeing identical Markdown, chart/Mermaid, code syntax, and table rendering across surfaces.
struct TurnRenderer: View {
    let text: String
    let turnID: String
    let isStreaming: Bool
    var settledOnly: Bool = false
    var density: TurnRenderDensity = .full
    var fontSize: CGFloat? = nil
    var tableMedia: [MediaItem] = []
    var onOpenTable: (Int, QMXMarkdownTable?) -> Void = { _, _ in }
    var onRevealProgress: () -> Void = {}
    var onFinish: () -> Void = {}

    var body: some View {
        StreamingAnswerContentView(
            text: text,
            fontSize: fontSize ?? density.defaultFontSize,
            turnID: turnID,
            isServerStreaming: isStreaming,
            settledOnly: settledOnly,
            tableMedia: tableMedia,
            tableActionLabel: density.tableActionLabel,
            onOpenTable: onOpenTable,
            onRevealProgress: onRevealProgress,
            onFinish: onFinish
        )
    }
}
