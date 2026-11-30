import SwiftUI

enum QMXMetricTone: String, Sendable, Equatable {
    case neutral
    case positive
    case negative
    case warning
}

struct QMXMetricItem: Sendable, Equatable, Identifiable {
    let id: String
    let label: String
    let value: String
    let delta: String
    let tone: QMXMetricTone
}

struct QMXMetricsCardData: Sendable, Equatable {
    let items: [QMXMetricItem]
}

enum QMXTimelineStatus: String, Sendable, Equatable {
    case done
    case active
    case pending
}

struct QMXTimelineStep: Sendable, Equatable, Identifiable {
    let id: String
    let title: String
    let detail: String
    let status: QMXTimelineStatus
}

struct QMXTimelineCardData: Sendable, Equatable {
    let steps: [QMXTimelineStep]
}

struct QMXComparisonColumn: Sendable, Equatable, Identifiable {
    let id: String
    let title: String
    let subtitle: String
    let points: [String]
}

struct QMXComparisonCardData: Sendable, Equatable {
    let columns: [QMXComparisonColumn]
}

enum QMXStructuredCardParser {
    static func parseMetrics(_ raw: String) -> QMXMetricsCardData? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        if let data = trimmed.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) {
            let rawItems: [[String: Any]]
            if let dict = obj as? [String: Any], let arr = dict["items"] as? [[String: Any]] {
                rawItems = arr
            } else if let arr = obj as? [[String: Any]] {
                rawItems = arr
            } else {
                rawItems = []
            }
            let parsed = rawItems.enumerated().compactMap { idx, entry -> QMXMetricItem? in
                let label = String(describing: entry["label"] ?? entry["name"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let value = String(describing: entry["value"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                guard !label.isEmpty, !value.isEmpty else { return nil }
                let delta = String(describing: entry["delta"] ?? entry["note"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let toneStr = String(describing: entry["tone"] ?? "").lowercased()
                let tone = inferTone(toneStr: toneStr, delta: delta)
                return QMXMetricItem(id: "m-\(idx)", label: label, value: value, delta: delta, tone: tone)
            }
            if !parsed.isEmpty {
                return QMXMetricsCardData(items: parsed)
            }
        }

        // Pipe shorthand: "冷启动耗时 | 1.0s | -0.2s"
        let lines = trimmed.components(separatedBy: .newlines).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        var items: [QMXMetricItem] = []
        for (idx, line) in lines.enumerated() {
            let clean = line.hasPrefix("- ") ? String(line.dropFirst(2)) : line
            let parts = clean.split(separator: "|", omittingEmptySubsequences: false).map { $0.trimmingCharacters(in: .whitespaces) }
            guard parts.count >= 2, !parts[0].isEmpty, !parts[1].isEmpty else { continue }
            let delta = parts.count >= 3 ? parts[2] : ""
            items.append(QMXMetricItem(id: "m-\(idx)", label: parts[0], value: parts[1], delta: delta, tone: inferTone(toneStr: "", delta: delta)))
        }
        return items.isEmpty ? nil : QMXMetricsCardData(items: items)
    }

    static func parseTimeline(_ raw: String) -> QMXTimelineCardData? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        if let data = trimmed.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) {
            let rawSteps: [[String: Any]]
            if let dict = obj as? [String: Any], let arr = dict["steps"] as? [[String: Any]] {
                rawSteps = arr
            } else if let arr = obj as? [[String: Any]] {
                rawSteps = arr
            } else {
                rawSteps = []
            }
            let parsed = rawSteps.enumerated().compactMap { idx, entry -> QMXTimelineStep? in
                let title = String(describing: entry["title"] ?? entry["label"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                guard !title.isEmpty else { return nil }
                let detail = String(describing: entry["detail"] ?? entry["description"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let status = QMXTimelineStatus(rawValue: String(describing: entry["status"] ?? "pending").lowercased()) ?? .pending
                return QMXTimelineStep(id: "t-\(idx)", title: title, detail: detail, status: status)
            }
            if !parsed.isEmpty {
                return QMXTimelineCardData(steps: parsed)
            }
        }

        // Line shorthand: "- [done] 标题：说明" or "- [active] 标题 | 说明"
        let lines = trimmed.components(separatedBy: .newlines).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        var steps: [QMXTimelineStep] = []
        for (idx, rawLine) in lines.enumerated() {
            var line = rawLine
            if line.hasPrefix("- ") || line.hasPrefix("* ") {
                line = String(line.dropFirst(2)).trimmingCharacters(in: .whitespaces)
            }
            var status: QMXTimelineStatus = .pending
            if line.lowercased().hasPrefix("[done]") || line.hasPrefix("[x]") || line.hasPrefix("[X]") {
                status = .done
                line = String(line.dropFirst(line.hasPrefix("[x]") || line.hasPrefix("[X]") ? 3 : 6)).trimmingCharacters(in: .whitespaces)
            } else if line.lowercased().hasPrefix("[active]") {
                status = .active
                line = String(line.dropFirst(8)).trimmingCharacters(in: .whitespaces)
            } else if line.lowercased().hasPrefix("[pending]") || line.hasPrefix("[ ]") {
                status = .pending
                line = String(line.dropFirst(line.hasPrefix("[ ]") ? 3 : 9)).trimmingCharacters(in: .whitespaces)
            } else {
                continue
            }
            let (title, detail) = splitTitleDetail(line)
            guard !title.isEmpty else { continue }
            steps.append(QMXTimelineStep(id: "t-\(idx)", title: title, detail: detail, status: status))
        }
        return steps.isEmpty ? nil : QMXTimelineCardData(steps: steps)
    }

    static func parseComparison(_ raw: String) -> QMXComparisonCardData? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let data = trimmed.data(using: .utf8),
              let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            return nil
        }

        func parseCol(_ rawCol: Any?, idx: Int) -> QMXComparisonColumn? {
            guard let entry = rawCol as? [String: Any] else { return nil }
            let title = String(describing: entry["title"] ?? entry["name"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !title.isEmpty else { return nil }
            let subtitle = String(describing: entry["subtitle"] ?? entry["tag"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let points = (entry["points"] as? [Any] ?? entry["pros"] as? [Any] ?? [])
                .map { String(describing: $0).trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
            guard !points.isEmpty else { return nil }
            return QMXComparisonColumn(id: "c-\(idx)", title: title, subtitle: subtitle, points: points)
        }

        if let rawCols = dict["columns"] as? [Any] {
            let cols = rawCols.enumerated().compactMap { parseCol($0.element, idx: $0.offset) }
            if cols.count >= 2 {
                return QMXComparisonCardData(columns: Array(cols.prefix(3)))
            }
        }
        if let left = parseCol(dict["left"], idx: 0), let right = parseCol(dict["right"], idx: 1) {
            return QMXComparisonCardData(columns: [left, right])
        }
        return nil
    }

    private static func inferTone(toneStr: String, delta: String) -> QMXMetricTone {
        if let explicit = QMXMetricTone(rawValue: toneStr) { return explicit }
        if delta.hasPrefix("+") || delta.contains("提升") || delta.contains("优化") { return .positive }
        if delta.hasPrefix("-") && (delta.contains("错误") || delta.contains("失败")) { return .positive }
        if delta.contains("警告") || delta.contains("偏高") { return .warning }
        return .neutral
    }

    private static func splitTitleDetail(_ line: String) -> (String, String) {
        for sep in ["：", ":", "|"] {
            if let range = line.range(of: sep) {
                let left = String(line[..<range.lowerBound]).trimmingCharacters(in: .whitespaces)
                let right = String(line[range.upperBound...]).trimmingCharacters(in: .whitespaces)
                return (left, right)
            }
        }
        return (line, "")
    }
}

struct QMXMetricsCardBodyView: View {
    let data: QMXMetricsCardData

    var body: some View {
        let cols = [GridItem(.adaptive(minimum: 128, maximum: 220), spacing: 10)]
        LazyVGrid(columns: cols, alignment: .leading, spacing: 10) {
            ForEach(data.items) { item in
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.label)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)

                    Text(item.value)
                        .font(.system(size: 20, weight: .semibold, design: .monospaced))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.75)

                    if !item.delta.isEmpty {
                        Text(item.delta)
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(toneColor(item.tone))
                            .lineLimit(1)
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(QMXTheme.surface.opacity(0.65))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                )
            }
        }
    }

    private func toneColor(_ tone: QMXMetricTone) -> Color {
        switch tone {
        case .positive: return QMXTheme.success
        case .negative: return QMXTheme.danger
        case .warning: return QMXTheme.warning
        case .neutral: return QMXTheme.textTertiary
        }
    }
}

struct QMXTimelineCardBodyView: View {
    let data: QMXTimelineCardData

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(data.steps.enumerated()), id: \.element.id) { idx, step in
                let isLast = idx == data.steps.count - 1
                HStack(alignment: .top, spacing: 10) {
                    VStack(spacing: 0) {
                        statusDot(step.status)
                            .padding(.top, 3)
                        if !isLast {
                            Rectangle()
                                .fill(QMXTheme.hairline)
                                .frame(width: 1.5)
                                .frame(minHeight: 20, maxHeight: .infinity)
                                .padding(.vertical, 3)
                        }
                    }
                    .frame(width: 14)

                    VStack(alignment: .leading, spacing: 2) {
                        Text(step.title)
                            .font(.system(size: 12.5, weight: step.status == .active ? .semibold : .medium))
                            .foregroundStyle(step.status == .pending ? QMXTheme.textSecondary : QMXTheme.textPrimary)
                        if !step.detail.isEmpty {
                            Text(step.detail)
                                .font(.system(size: 11.5))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .padding(.bottom, isLast ? 0 : 10)
                    Spacer(minLength: 0)
                }
            }
        }
    }

    @ViewBuilder
    private func statusDot(_ status: QMXTimelineStatus) -> some View {
        switch status {
        case .done:
            Image(systemName: "checkmark.circle.fill")
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.success)
        case .active:
            Circle()
                .fill(QMXTheme.accent)
                .frame(width: 9, height: 9)
                .overlay(Circle().stroke(QMXTheme.accent.opacity(0.35), lineWidth: 3))
        case .pending:
            Circle()
                .strokeBorder(QMXTheme.textTertiary, lineWidth: 1.5)
                .frame(width: 9, height: 9)
        }
    }
}

struct QMXComparisonCardBodyView: View {
    let data: QMXComparisonCardData

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            ForEach(data.columns) { col in
                VStack(alignment: .leading, spacing: 7) {
                    HStack(spacing: 6) {
                        Text(col.title)
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)
                        if !col.subtitle.isEmpty {
                            Text(col.subtitle)
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background(QMXTheme.surfaceMuted, in: Capsule())
                        }
                    }

                    ForEach(Array(col.points.enumerated()), id: \.offset) { _, point in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text("•")
                                .font(.system(size: 11))
                                .foregroundStyle(QMXTheme.accent)
                            Text(point)
                                .font(.system(size: 12))
                                .foregroundStyle(QMXTheme.textPrimary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .topLeading)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(QMXTheme.surface.opacity(0.65))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                )
            }
        }
    }
}
