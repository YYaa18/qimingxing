import Foundation

enum QMXChartType: String, Codable, Sendable, Equatable {
    case bar
    case horizontalBar = "horizontal_bar"
    case line
    case area
    case pie
}

struct QMXChartDatum: Sendable, Equatable, Identifiable {
    let label: String
    let value: Double

    var id: String { label }
}

struct QMXChartSeries: Sendable, Equatable, Identifiable {
    let name: String
    let data: [QMXChartDatum]

    var id: String { name }
}

struct QMXChartSpec: Sendable, Equatable {
    let type: QMXChartType
    let title: String
    let subtitle: String
    let unit: String
    let series: [QMXChartSeries]

    var allDataEmpty: Bool {
        series.allSatisfy { $0.data.isEmpty }
    }

    static func parse(_ raw: String) -> QMXChartSpec? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let data = trimmed.data(using: .utf8),
              let jsonObj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            return nil
        }

        let rawType = (jsonObj["type"] as? String ?? "bar").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let chartType: QMXChartType = {
            switch rawType {
            case "horizontal_bar", "hbar": return .horizontalBar
            case "line": return .line
            case "area": return .area
            case "pie", "donut": return .pie
            default: return .bar
            }
        }()

        let title = (jsonObj["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let subtitle = (jsonObj["subtitle"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let unit = (jsonObj["unit"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)

        func parseDatum(_ rawDatum: Any) -> QMXChartDatum? {
            guard let dict = rawDatum as? [String: Any] else { return nil }
            let label = String(describing: dict["label"] ?? dict["name"] ?? dict["x"] ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !label.isEmpty else { return nil }
            let rawVal = dict["value"] ?? dict["y"]
            let value: Double?
            if let num = rawVal as? NSNumber {
                value = num.doubleValue
            } else if let str = rawVal as? String {
                value = Double(str.trimmingCharacters(in: .whitespacesAndNewlines))
            } else {
                value = nil
            }
            guard let parsedVal = value, parsedVal.isFinite else { return nil }
            return QMXChartDatum(label: label, value: parsedVal)
        }

        var parsedSeries: [QMXChartSeries] = []
        if let rawSeries = jsonObj["series"] as? [[String: Any]] {
            for (idx, sDict) in rawSeries.enumerated() {
                let sName = (sDict["name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let points = (sDict["data"] as? [Any] ?? []).compactMap(parseDatum)
                if !points.isEmpty {
                    parsedSeries.append(
                        QMXChartSeries(name: sName.isEmpty ? "系列 \(idx + 1)" : sName, data: points)
                    )
                }
            }
        } else if let rawData = jsonObj["data"] as? [Any] {
            let points = rawData.compactMap(parseDatum)
            if !points.isEmpty {
                parsedSeries.append(QMXChartSeries(name: title.isEmpty ? "数值" : title, data: points))
            }
        }

        guard !parsedSeries.isEmpty else { return nil }
        return QMXChartSpec(
            type: chartType,
            title: title.isEmpty ? "数据图表" : title,
            subtitle: subtitle,
            unit: unit,
            series: parsedSeries
        )
    }

    func toCSV() -> String {
        func escapeCSV(_ cell: String) -> String {
            if cell.contains(",") || cell.contains("\"") || cell.contains("\n") {
                return "\"\(cell.replacingOccurrences(of: "\"", with: "\"\""))\""
            }
            return cell
        }

        if series.count <= 1, let only = series.first {
            let header = ["项目", unit.isEmpty ? only.name : "\(only.name) (\(unit))"]
                .map(escapeCSV)
                .joined(separator: ",")
            let rows = only.data.map { datum in
                [escapeCSV(datum.label), Self.formatNumber(datum.value)].joined(separator: ",")
            }
            return ([header] + rows).joined(separator: "\n")
        }

        var labels: [String] = []
        var seen: Set<String> = []
        for s in series {
            for d in s.data where !seen.contains(d.label) {
                seen.insert(d.label)
                labels.append(d.label)
            }
        }
        let header = (["项目"] + series.map(\.name)).map(escapeCSV).joined(separator: ",")
        let rows = labels.map { label in
            let vals = series.map { s -> String in
                guard let hit = s.data.first(where: { $0.label == label }) else { return "" }
                return Self.formatNumber(hit.value)
            }
            return ([escapeCSV(label)] + vals).joined(separator: ",")
        }
        return ([header] + rows).joined(separator: "\n")
    }

    static func formatNumber(_ value: Double) -> String {
        if value.rounded() == value, abs(value) < 1_000_000_000 {
            return String(Int(value))
        }
        let formatted = String(format: "%.2f", value)
        if formatted.contains(".") {
            return formatted
                .replacingOccurrences(of: #"0+$"#, with: "", options: .regularExpression)
                .replacingOccurrences(of: #"\.$"#, with: "", options: .regularExpression)
        }
        return formatted
    }
}
