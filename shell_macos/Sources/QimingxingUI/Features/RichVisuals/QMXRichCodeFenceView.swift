import SwiftUI

struct QMXRichCodeFenceView: View {
    let language: String
    let code: String
    let codeFontSize: CGFloat
    let isClosed: Bool
    let selectable: Bool

    private var normalizedLanguage: String {
        language.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    var body: some View {
        switch normalizedLanguage {
        case "chart", "qmx-chart":
            if !isClosed {
                streamingPlaceholder(icon: "chart.bar.fill", label: "正在绘制数据图表…")
            } else if let spec = QMXChartSpec.parse(code) {
                QMXChartView(spec: spec, rawJSON: code)
            } else {
                fallbackCodeBlock
            }

        case "mermaid":
            if !isClosed {
                streamingPlaceholder(icon: "point.3.connected.trianglepath.dotted", label: "正在绘制流程图…")
            } else if let diagram = QMXMermaidParser.parse(code) {
                QMXDiagramView(diagram: diagram, rawSource: code)
            } else {
                fallbackCodeBlock
            }

        default:
            fallbackCodeBlock
        }
    }

    private var fallbackCodeBlock: some View {
        StreamingCodeBlockCard(
            language: language,
            code: code,
            codeFontSize: codeFontSize,
            isClosed: isClosed,
            selectable: selectable
        )
    }

    private func streamingPlaceholder(icon: String, label: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: icon)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.accent)
            Text(label)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textSecondary)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(QMXTheme.surfaceRaised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
    }
}
