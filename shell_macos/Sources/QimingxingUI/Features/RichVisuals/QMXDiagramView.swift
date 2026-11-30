import AppKit
import SwiftUI

struct QMXDiagramView: View {
    let diagram: QMXMermaidDiagram
    let rawSource: String

    @Environment(\.colorScheme) private var colorScheme
    @State private var showSource = false
    @State private var copied = false

    private var badgeTitle: String {
        switch diagram {
        case .flowchart(let flow):
            return flow.direction == .leftRight ? "横向流程图" : "流程图"
        case .sequence:
            return "时序图"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            headerBar

            if showSource {
                Text(rawSource)
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.primary.opacity(0.04))
                    )
            } else {
                switch diagram {
                case .flowchart(let flow):
                    FlowchartCanvasView(diagram: flow, isDark: colorScheme == .dark)
                case .sequence(let seq):
                    SequenceCanvasView(diagram: seq, isDark: colorScheme == .dark)
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(QMXTheme.surfaceRaised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
    }

    private var headerBar: some View {
        HStack(spacing: 8) {
            Image(systemName: "point.3.connected.trianglepath.dotted")
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(QMXTheme.accent)

            Text(badgeTitle)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)

            Spacer(minLength: 4)

            Button {
                let pb = NSPasteboard.general
                pb.clearContents()
                pb.setString(rawSource, forType: .string)
                copied = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                    copied = false
                }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: copied ? "checkmark" : "doc.on.doc")
                        .font(.system(size: 10))
                    Text(copied ? "已复制" : "复制")
                        .font(.system(size: 10.5, weight: .medium))
                }
                .foregroundStyle(copied ? QMXTheme.success : QMXTheme.textTertiary)
                .padding(.horizontal, 7)
                .padding(.vertical, 3)
                .background(QMXTheme.surfaceMuted.opacity(0.6), in: Capsule())
            }
            .buttonStyle(.plain)

            Button {
                withAnimation(.easeOut(duration: 0.14)) {
                    showSource.toggle()
                }
            } label: {
                Text(showSource ? "视图" : "源码")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(QMXTheme.surfaceMuted.opacity(0.6), in: Capsule())
            }
            .buttonStyle(.plain)
        }
    }
}

private struct FlowchartCanvasView: View {
    let diagram: QMXFlowchartDiagram
    let isDark: Bool

    private struct LayoutResult {
        let frames: [String: CGRect]
        let canvasSize: CGSize
    }

    private var layout: LayoutResult {
        let layers = diagram.layers()
        guard !layers.isEmpty else { return LayoutResult(frames: [:], canvasSize: CGSize(width: 240, height: 120)) }

        func nodeSize(for node: QMXFlowNode) -> CGSize {
            let charCount = max(3, min(18, node.label.count))
            let baseW = CGFloat(charCount) * 8.5 + 32
            let w = min(168, max(88, baseW))
            let h: CGFloat = node.shape == .diamond ? 48 : 36
            return CGSize(width: w, height: h)
        }

        var frames: [String: CGRect] = [:]
        let pad: CGFloat = 18

        if diagram.direction == .leftRight {
            let hasLabels = diagram.edges.contains { !$0.label.isEmpty }
            let colGap: CGFloat = hasLabels ? 88 : 56
            let rowGap: CGFloat = 34
            let maxRows = layers.map(\.count).max() ?? 1
            let layerWidths = layers.map { col in col.map { nodeSize(for: $0).width }.max() ?? 100 }
            let rowHeightsMax = (0..<maxRows).map { rIdx -> CGFloat in
                layers.compactMap { col in rIdx < col.count ? nodeSize(for: col[rIdx]).height : nil }.max() ?? 36
            }
            let totalH = max(120, pad * 2 + rowHeightsMax.reduce(0, +) + CGFloat(max(0, maxRows - 1)) * rowGap)
            var curX = pad
            for (cIdx, col) in layers.enumerated() {
                let colW = layerWidths[cIdx]
                let colContentH = col.map { nodeSize(for: $0).height }.reduce(0, +) + CGFloat(max(0, col.count - 1)) * rowGap
                var curY = (totalH - colContentH) / 2
                for node in col {
                    let sz = nodeSize(for: node)
                    let rect = CGRect(x: curX + (colW - sz.width) / 2, y: curY, width: sz.width, height: sz.height)
                    frames[node.id] = rect
                    curY += sz.height + rowGap
                }
                curX += colW + colGap
            }
            let totalW = max(280, curX - colGap + pad)
            return LayoutResult(frames: frames, canvasSize: CGSize(width: totalW, height: totalH))
        } else {
            let hasLabels = diagram.edges.contains { !$0.label.isEmpty }
            let rowGap: CGFloat = hasLabels ? 52 : 40
            let colGap: CGFloat = 28
            let rowWidths = layers.map { row in
                row.map { nodeSize(for: $0).width }.reduce(0, +) + CGFloat(max(0, row.count - 1)) * colGap
            }
            let totalW = max(320, (rowWidths.max() ?? 200) + pad * 2)
            var curY = pad
            for (rIdx, row) in layers.enumerated() {
                let rowH = row.map { nodeSize(for: $0).height }.max() ?? 36
                let rowW = rowWidths[rIdx]
                var curX = (totalW - rowW) / 2
                for node in row {
                    let sz = nodeSize(for: node)
                    let rect = CGRect(x: curX, y: curY + (rowH - sz.height) / 2, width: sz.width, height: sz.height)
                    frames[node.id] = rect
                    curX += sz.width + colGap
                }
                curY += rowH + rowGap
            }
            let totalH = max(120, curY - rowGap + pad)
            return LayoutResult(frames: frames, canvasSize: CGSize(width: totalW, height: totalH))
        }
    }

    var body: some View {
        let res = layout
        ScrollView([.horizontal, .vertical], showsIndicators: true) {
            Canvas { context, _ in
                let lineColor = isDark ? Color.white.opacity(0.36) : Color.black.opacity(0.32)
                let labelBg = isDark ? Color(red: 0.14, green: 0.16, blue: 0.21) : Color.white
                let nodeFill = isDark ? Color(red: 0.12, green: 0.14, blue: 0.19) : Color(white: 0.98)
                let nodeStroke = isDark ? Color.white.opacity(0.20) : Color.black.opacity(0.16)
                let textColor = isDark ? Color.white.opacity(0.92) : Color(white: 0.12)
                let edgeTextColor = isDark ? Color.white.opacity(0.75) : Color(white: 0.30)

                // 1. Edges
                for edge in diagram.edges {
                    guard let fromRect = res.frames[edge.from],
                          let toRect = res.frames[edge.to]
                    else { continue }

                    let start: CGPoint
                    let end: CGPoint
                    if diagram.direction == .leftRight {
                        if toRect.minX >= fromRect.maxX - 4 {
                            start = CGPoint(x: fromRect.maxX, y: fromRect.midY)
                            end = CGPoint(x: toRect.minX, y: toRect.midY)
                        } else {
                            start = CGPoint(x: fromRect.midX, y: fromRect.maxY)
                            end = CGPoint(x: toRect.midX, y: toRect.minY)
                        }
                    } else {
                        if toRect.minY >= fromRect.maxY - 4 {
                            start = CGPoint(x: fromRect.midX, y: fromRect.maxY)
                            end = CGPoint(x: toRect.midX, y: toRect.minY)
                        } else {
                            start = CGPoint(x: fromRect.maxX, y: fromRect.midY)
                            end = CGPoint(x: toRect.minX, y: toRect.midY)
                        }
                    }

                    var path = Path()
                    path.move(to: start)
                    if diagram.direction == .leftRight {
                        let midX = (start.x + end.x) / 2
                        path.addCurve(
                            to: end,
                            control1: CGPoint(x: midX, y: start.y),
                            control2: CGPoint(x: midX, y: end.y)
                        )
                    } else {
                        let midY = (start.y + end.y) / 2
                        path.addCurve(
                            to: end,
                            control1: CGPoint(x: start.x, y: midY),
                            control2: CGPoint(x: end.x, y: midY)
                        )
                    }

                    let strokeStyle: StrokeStyle
                    switch edge.style {
                    case .dashed:
                        strokeStyle = StrokeStyle(lineWidth: 1.4, dash: [4, 3])
                    case .thick:
                        strokeStyle = StrokeStyle(lineWidth: 2.2)
                    case .solid:
                        strokeStyle = StrokeStyle(lineWidth: 1.4)
                    }
                    context.stroke(path, with: .color(lineColor), style: strokeStyle)

                    // Arrowhead
                    let angle: CGFloat
                    if diagram.direction == .leftRight && toRect.minX >= fromRect.maxX - 4 {
                        angle = 0
                    } else if diagram.direction == .topDown && toRect.minY >= fromRect.maxY - 4 {
                        angle = .pi / 2
                    } else {
                        angle = atan2(end.y - start.y, end.x - start.x)
                    }
                    let arrowLen: CGFloat = 7
                    var arrow = Path()
                    arrow.move(to: end)
                    arrow.addLine(to: CGPoint(x: end.x - arrowLen * cos(angle - .pi / 6), y: end.y - arrowLen * sin(angle - .pi / 6)))
                    arrow.addLine(to: CGPoint(x: end.x - arrowLen * cos(angle + .pi / 6), y: end.y - arrowLen * sin(angle + .pi / 6)))
                    arrow.closeSubpath()
                    context.fill(arrow, with: .color(lineColor))

                    if !edge.label.isEmpty {
                        let mid = CGPoint(x: (start.x + end.x) / 2, y: (start.y + end.y) / 2)
                        let pillW = min(110, max(26, CGFloat(edge.label.count) * 7.5 + 14))
                        let pillRect = CGRect(x: mid.x - pillW / 2, y: mid.y - 9, width: pillW, height: 18)
                        context.fill(Path(roundedRect: pillRect, cornerRadius: 6), with: .color(labelBg))
                        context.stroke(Path(roundedRect: pillRect, cornerRadius: 6), with: .color(nodeStroke), lineWidth: 0.5)
                        let resolved = context.resolve(
                            Text(edge.label)
                                .font(.system(size: 9.5, weight: .medium))
                                .foregroundColor(edgeTextColor)
                        )
                        context.draw(resolved, at: mid, anchor: .center)
                    }
                }

                // 2. Nodes
                for node in diagram.nodes {
                    guard let rect = res.frames[node.id] else { continue }
                    let shapePath: Path
                    switch node.shape {
                    case .rect:
                        shapePath = Path(roundedRect: rect, cornerRadius: 5)
                    case .rounded:
                        shapePath = Path(roundedRect: rect, cornerRadius: 10)
                    case .pill:
                        shapePath = Path(roundedRect: rect, cornerRadius: rect.height / 2)
                    case .circle:
                        shapePath = Path(roundedRect: rect, cornerRadius: rect.height / 2)
                    case .diamond:
                        var p = Path()
                        p.move(to: CGPoint(x: rect.midX, y: rect.minY))
                        p.addLine(to: CGPoint(x: rect.maxX, y: rect.midY))
                        p.addLine(to: CGPoint(x: rect.midX, y: rect.maxY))
                        p.addLine(to: CGPoint(x: rect.minX, y: rect.midY))
                        p.closeSubpath()
                        shapePath = p
                    }

                    context.fill(shapePath, with: .color(nodeFill))
                    context.stroke(shapePath, with: .color(nodeStroke), lineWidth: 1)

                    let resolved = context.resolve(
                        Text(node.label)
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundColor(textColor)
                    )
                    context.draw(resolved, at: CGPoint(x: rect.midX, y: rect.midY), anchor: .center)
                }
            }
            .frame(width: res.canvasSize.width, height: res.canvasSize.height)
        }
        .frame(maxWidth: .infinity)
        .frame(height: min(320, res.canvasSize.height))
    }
}

private struct SequenceCanvasView: View {
    let diagram: QMXSequenceDiagram
    let isDark: Bool

    var body: some View {
        let count = max(1, diagram.participants.count)
        let colW: CGFloat = max(116, min(160, 560 / CGFloat(count)))
        let padX: CGFloat = 24
        let totalW = max(320, padX * 2 + CGFloat(count) * colW)
        let topBoxY: CGFloat = 28
        let rowStep: CGFloat = 42
        let firstMsgY: CGFloat = 76
        let totalH = max(150, firstMsgY + CGFloat(diagram.messages.count) * rowStep + 18)

        let xByID: [String: CGFloat] = Dictionary(
            uniqueKeysWithValues: diagram.participants.enumerated().map { idx, part in
                (part.id, padX + colW * (CGFloat(idx) + 0.5))
            }
        )

        return ScrollView([.horizontal, .vertical], showsIndicators: true) {
            Canvas { context, _ in
                let boxFill = isDark ? Color(red: 0.12, green: 0.14, blue: 0.19) : Color(white: 0.98)
                let boxStroke = isDark ? Color.white.opacity(0.22) : Color.black.opacity(0.16)
                let lineColor = isDark ? Color.white.opacity(0.22) : Color.black.opacity(0.18)
                let arrowColor = isDark ? Color.white.opacity(0.55) : Color.black.opacity(0.50)
                let textColor = isDark ? Color.white.opacity(0.92) : Color(white: 0.12)
                let msgTextColor = isDark ? Color.white.opacity(0.84) : Color(white: 0.22)

                // Lifelines & headers
                for part in diagram.participants {
                    guard let cx = xByID[part.id] else { continue }
                    let boxW = min(colW - 14, max(74, CGFloat(part.label.count) * 9 + 24))
                    let boxRect = CGRect(x: cx - boxW / 2, y: topBoxY - 16, width: boxW, height: 32)
                    let boxPath = Path(roundedRect: boxRect, cornerRadius: 8)
                    context.fill(boxPath, with: .color(boxFill))
                    context.stroke(boxPath, with: .color(boxStroke), lineWidth: 1)

                    let headerText = context.resolve(
                        Text(part.label)
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundColor(textColor)
                    )
                    context.draw(headerText, at: CGPoint(x: cx, y: topBoxY), anchor: .center)

                    var lifeline = Path()
                    lifeline.move(to: CGPoint(x: cx, y: boxRect.maxY + 2))
                    lifeline.addLine(to: CGPoint(x: cx, y: totalH - 12))
                    context.stroke(lifeline, with: .color(lineColor), style: StrokeStyle(lineWidth: 1, dash: [4, 4]))
                }

                // Messages
                for (idx, msg) in diagram.messages.enumerated() {
                    guard let fromX = xByID[msg.from], let toX = xByID[msg.to] else { continue }
                    let y = firstMsgY + CGFloat(idx) * rowStep

                    if abs(fromX - toX) < 1 {
                        // Self-message loop
                        var loop = Path()
                        loop.move(to: CGPoint(x: fromX, y: y - 8))
                        loop.addLine(to: CGPoint(x: fromX + 34, y: y - 8))
                        loop.addLine(to: CGPoint(x: fromX + 34, y: y + 10))
                        loop.addLine(to: CGPoint(x: fromX + 4, y: y + 10))
                        context.stroke(loop, with: .color(arrowColor), style: StrokeStyle(lineWidth: 1.4, dash: msg.dashed ? [4, 3] : []))
                        let resolved = context.resolve(
                            Text(msg.text)
                                .font(.system(size: 10.5))
                                .foregroundColor(msgTextColor)
                        )
                        context.draw(resolved, at: CGPoint(x: fromX + 40, y: y + 1), anchor: .leading)
                    } else {
                        var line = Path()
                        line.move(to: CGPoint(x: fromX, y: y))
                        line.addLine(to: CGPoint(x: toX, y: y))
                        context.stroke(
                            line,
                            with: .color(arrowColor),
                            style: StrokeStyle(lineWidth: 1.5, dash: msg.dashed ? [5, 3] : [])
                        )

                        let dir: CGFloat = toX > fromX ? 1 : -1
                        var head = Path()
                        head.move(to: CGPoint(x: toX, y: y))
                        head.addLine(to: CGPoint(x: toX - 7 * dir, y: y - 4))
                        head.addLine(to: CGPoint(x: toX - 7 * dir, y: y + 4))
                        head.closeSubpath()
                        context.fill(head, with: .color(arrowColor))

                        let midX = (fromX + toX) / 2
                        let resolved = context.resolve(
                            Text(msg.text)
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundColor(msgTextColor)
                        )
                        context.draw(resolved, at: CGPoint(x: midX, y: y - 11), anchor: .center)
                    }
                }
            }
            .frame(width: totalW, height: totalH)
        }
        .frame(maxWidth: .infinity)
        .frame(height: min(320, totalH))
    }
}
