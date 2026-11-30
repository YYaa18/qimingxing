import AppKit
import Charts
import SwiftUI

struct QMXChartView: View {
    let spec: QMXChartSpec
    let rawJSON: String

    @State private var showSource = false
    @State private var copiedCSV = false

    private static let palette: [Color] = [
        Color(red: 0.24, green: 0.52, blue: 0.96),
        Color(red: 0.16, green: 0.72, blue: 0.56),
        Color(red: 0.93, green: 0.60, blue: 0.22),
        Color(red: 0.58, green: 0.44, blue: 0.90),
        Color(red: 0.88, green: 0.36, blue: 0.44),
        Color(red: 0.34, green: 0.68, blue: 0.82),
    ]

    private struct FlatChartPoint: Identifiable {
        let id: String
        let seriesName: String
        let label: String
        let value: Double
    }

    private var flatPoints: [FlatChartPoint] {
        var result: [FlatChartPoint] = []
        for (sIdx, s) in spec.series.enumerated() {
            for (dIdx, d) in s.data.enumerated() {
                result.append(
                    FlatChartPoint(
                        id: "\(sIdx)-\(dIdx)-\(d.label)",
                        seriesName: s.name,
                        label: d.label,
                        value: d.value
                    )
                )
            }
        }
        return result
    }

    private var isMultiSeries: Bool {
        spec.series.count > 1
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            headerBar

            if showSource {
                Text(rawJSON)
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
                chartBody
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
            Image(systemName: headerIcon)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(QMXTheme.accent)

            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    Text(spec.title)
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    if !spec.unit.isEmpty {
                        Text(spec.unit)
                            .font(.system(size: 10, weight: .medium, design: .monospaced))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(QMXTheme.surfaceMuted, in: Capsule())
                    }
                }
                if !spec.subtitle.isEmpty {
                    Text(spec.subtitle)
                        .font(.system(size: 10.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
            }

            Spacer(minLength: 4)

            Button {
                let pb = NSPasteboard.general
                pb.clearContents()
                pb.setString(spec.toCSV(), forType: .string)
                copiedCSV = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                    copiedCSV = false
                }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: copiedCSV ? "checkmark" : "tablecells")
                        .font(.system(size: 10))
                    Text(copiedCSV ? "已复制 CSV" : "复制 CSV")
                        .font(.system(size: 10.5, weight: .medium))
                }
                .foregroundStyle(copiedCSV ? QMXTheme.success : QMXTheme.textTertiary)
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
                Text(showSource ? "图表" : "源码")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(QMXTheme.surfaceMuted.opacity(0.6), in: Capsule())
            }
            .buttonStyle(.plain)
        }
    }

    private var headerIcon: String {
        switch spec.type {
        case .line, .area: return "chart.xyaxis.line"
        case .pie: return "chart.pie.fill"
        case .bar, .horizontalBar: return "chart.bar.fill"
        }
    }

    @ViewBuilder
    private var chartBody: some View {
        switch spec.type {
        case .pie:
            pieChartBody
        case .horizontalBar:
            horizontalBarChartBody
        case .line:
            lineChartBody
        case .area:
            areaChartBody
        case .bar:
            verticalBarChartBody
        }
    }

    private var verticalBarChartBody: some View {
        Chart(flatPoints) { point in
            if isMultiSeries {
                BarMark(
                    x: .value("项目", point.label),
                    y: .value("数值", point.value)
                )
                .foregroundStyle(by: .value("系列", point.seriesName))
                .position(by: .value("系列", point.seriesName))
                .cornerRadius(4)
            } else {
                BarMark(
                    x: .value("项目", point.label),
                    y: .value("数值", point.value)
                )
                .foregroundStyle(Self.palette[0].gradient)
                .cornerRadius(5)
                .annotation(position: .top, spacing: 3) {
                    Text(QMXChartSpec.formatNumber(point.value))
                        .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
            }
        }
        .chartForegroundStyleScale(range: Self.palette)
        .chartLegend(isMultiSeries ? .visible : .hidden)
        .chartYAxis {
            AxisMarks(position: .leading) {
                AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3, 3]))
                    .foregroundStyle(QMXTheme.hairline)
                AxisValueLabel()
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .chartXAxis {
            AxisMarks {
                AxisValueLabel()
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
        }
        .frame(height: 204)
    }

    private var horizontalBarChartBody: some View {
        let count = max(3, spec.series.first?.data.count ?? 4)
        let chartH = min(280, max(140, CGFloat(count) * 34 + 28))
        return Chart(flatPoints) { point in
            if isMultiSeries {
                BarMark(
                    x: .value("数值", point.value),
                    y: .value("项目", point.label)
                )
                .foregroundStyle(by: .value("系列", point.seriesName))
                .position(by: .value("系列", point.seriesName))
                .cornerRadius(4)
            } else {
                BarMark(
                    x: .value("数值", point.value),
                    y: .value("项目", point.label)
                )
                .foregroundStyle(Self.palette[0].gradient)
                .cornerRadius(4)
                .annotation(position: .trailing, spacing: 4) {
                    Text(QMXChartSpec.formatNumber(point.value))
                        .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
            }
        }
        .chartForegroundStyleScale(range: Self.palette)
        .chartLegend(isMultiSeries ? .visible : .hidden)
        .chartXAxis {
            AxisMarks {
                AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3, 3]))
                    .foregroundStyle(QMXTheme.hairline)
                AxisValueLabel()
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .chartYAxis {
            AxisMarks {
                AxisValueLabel()
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
        }
        .frame(height: chartH)
    }

    private var lineChartBody: some View {
        Chart(flatPoints) { point in
            LineMark(
                x: .value("项目", point.label),
                y: .value("数值", point.value)
            )
            .foregroundStyle(by: .value("系列", point.seriesName))
            .interpolationMethod(.catmullRom)
            .lineStyle(StrokeStyle(lineWidth: 2))

            PointMark(
                x: .value("项目", point.label),
                y: .value("数值", point.value)
            )
            .foregroundStyle(by: .value("系列", point.seriesName))
            .symbolSize(26)
        }
        .chartForegroundStyleScale(range: Self.palette)
        .chartLegend(isMultiSeries ? .visible : .hidden)
        .chartYAxis {
            AxisMarks(position: .leading) {
                AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3, 3]))
                    .foregroundStyle(QMXTheme.hairline)
                AxisValueLabel()
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .chartXAxis {
            AxisMarks {
                AxisValueLabel()
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
        }
        .frame(height: 204)
    }

    private var areaChartBody: some View {
        Chart(flatPoints) { point in
            AreaMark(
                x: .value("项目", point.label),
                y: .value("数值", point.value)
            )
            .foregroundStyle(by: .value("系列", point.seriesName))
            .opacity(0.24)
            .interpolationMethod(.catmullRom)

            LineMark(
                x: .value("项目", point.label),
                y: .value("数值", point.value)
            )
            .foregroundStyle(by: .value("系列", point.seriesName))
            .interpolationMethod(.catmullRom)
            .lineStyle(StrokeStyle(lineWidth: 2))
        }
        .chartForegroundStyleScale(range: Self.palette)
        .chartLegend(isMultiSeries ? .visible : .hidden)
        .chartYAxis {
            AxisMarks(position: .leading) {
                AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3, 3]))
                    .foregroundStyle(QMXTheme.hairline)
                AxisValueLabel()
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .chartXAxis {
            AxisMarks {
                AxisValueLabel()
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
        }
        .frame(height: 204)
    }

    @ViewBuilder
    private var pieChartBody: some View {
        let items = spec.series.first?.data.filter { $0.value > 0 } ?? []
        let total = max(0.0001, items.reduce(0) { $0 + $1.value })

        HStack(alignment: .center, spacing: 18) {
            Group {
                if #available(macOS 14.0, *) {
                    Chart(items) { datum in
                        SectorMark(
                            angle: .value("数值", datum.value),
                            innerRadius: .ratio(0.46),
                            angularInset: 1.5
                        )
                        .cornerRadius(3)
                        .foregroundStyle(by: .value("项目", datum.label))
                    }
                    .chartForegroundStyleScale(range: Self.palette)
                    .chartLegend(.hidden)
                } else {
                    Canvas { context, size in
                        let center = CGPoint(x: size.width / 2, y: size.height / 2)
                        let outerR = min(size.width, size.height) * 0.46
                        let innerR = outerR * 0.48
                        var startAngle = -Angle.degrees(90)
                        for (idx, datum) in items.enumerated() {
                            let sweep = Angle.degrees(360.0 * (datum.value / total))
                            let endAngle = startAngle + sweep
                            var path = Path()
                            path.addArc(center: center, radius: outerR, startAngle: startAngle, endAngle: endAngle, clockwise: false)
                            path.addArc(center: center, radius: innerR, startAngle: endAngle, endAngle: startAngle, clockwise: true)
                            path.closeSubpath()
                            context.fill(path, with: .color(Self.palette[idx % Self.palette.count]))
                            startAngle = endAngle
                        }
                    }
                }
            }
            .frame(width: 156, height: 156)

            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(items.enumerated()), id: \.offset) { idx, datum in
                    let pct = (datum.value / total) * 100
                    HStack(spacing: 6) {
                        Circle()
                            .fill(Self.palette[idx % Self.palette.count])
                            .frame(width: 8, height: 8)
                        Text(datum.label)
                            .font(.system(size: 11.5))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                        Spacer(minLength: 4)
                        Text("\(QMXChartSpec.formatNumber(datum.value)) (\(String(format: "%.0f%%", pct)))")
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(QMXTheme.textSecondary)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(minHeight: 164)
    }
}
