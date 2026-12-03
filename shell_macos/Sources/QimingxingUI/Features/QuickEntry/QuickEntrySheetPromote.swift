import Foundation

/// Pure builders for QuickEntry's "new sheet" and "append to sheet" promote modes.
/// Keeping this out of the view makes the write payload and column mapping testable.
enum QuickEntrySheetPromote {
    struct NewSheetDraft {
        let path: String
        let payload: [String: Any]
    }

    struct AppendPlan {
        let ops: [[String: Any]]
        let addedColumns: Int
        let sourceRows: Int
    }

    private struct SourceSheet {
        let columns: [String]
        let rows: [[String]]
    }

    static func newSheetDraft(
        title: String,
        sourceText: String,
        table: QMXMarkdownTable?,
        existingPaths: Set<String>
    ) -> NewSheetDraft? {
        let source = sourceSheet(sourceText: sourceText, table: table)
        guard !source.columns.isEmpty, !source.rows.isEmpty else { return nil }
        let cleanTitle = normalizedTitle(title)
        let columns = source.columns.enumerated().map { index, name in
            [
                "column_id": "c\(index + 1)",
                "name": name,
                "type": inferColumnType(
                    source.rows.map { row in
                        index < row.count ? row[index] : ""
                    }
                ),
            ] as [String: Any]
        }
        let rows = source.rows.enumerated().map { index, values in
            var row: [String: Any] = ["row_id": "row_\(index + 1)"]
            for (columnIndex, column) in columns.enumerated() {
                let columnId = (column["column_id"] as? String) ?? ""
                guard !columnId.isEmpty else { continue }
                row[columnId] = columnIndex < values.count ? values[columnIndex] : ""
            }
            return row
        }
        let payload: [String: Any] = [
            "schema_version": 1,
            "title": cleanTitle,
            "schema": ["columns": columns],
            "views": [[
                "view_id": "all",
                "name": "全部",
                "type": "table",
            ]],
            "rows": rows,
            "origin": "quick_entry",
            "linked_docs": [],
            "ai_columns": [],
        ]
        return NewSheetDraft(
            path: uniquePath(title: cleanTitle, existingPaths: existingPaths),
            payload: payload
        )
    }

    static func appendPlan(
        sourceText: String,
        table: QMXMarkdownTable?,
        targetColumns: [[String: Any]]
    ) -> AppendPlan? {
        let source = sourceSheet(sourceText: sourceText, table: table)
        guard !source.columns.isEmpty, !source.rows.isEmpty else { return nil }

        var usedIds = Set(targetColumns.compactMap { $0["column_id"] as? String })
        var targetByName: [String: String] = [:]
        for column in targetColumns {
            guard let columnId = column["column_id"] as? String else { continue }
            let name = ((column["name"] as? String) ?? columnId)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !name.isEmpty {
                targetByName[name.lowercased()] = columnId
            }
        }

        var mapping: [String] = []
        var addColumnOps: [[String: Any]] = []
        var nextId = targetColumns.count + 1
        for (index, name) in source.columns.enumerated() {
            if let matched = targetByName[name.lowercased()] {
                mapping.append(matched)
                continue
            }
            var columnId = "c_\(nextId)"
            while usedIds.contains(columnId) {
                nextId += 1
                columnId = "c_\(nextId)"
            }
            usedIds.insert(columnId)
            nextId += 1
            mapping.append(columnId)
            addColumnOps.append([
                "op": "add_column",
                "column": [
                    "column_id": columnId,
                    "name": name,
                    "type": inferColumnType(
                        source.rows.map { row in
                            index < row.count ? row[index] : ""
                        }
                    ),
                ],
            ])
        }

        let rows: [[String: Any]] = source.rows.map { values in
            var row: [String: Any] = [:]
            for (index, columnId) in mapping.enumerated() {
                row[columnId] = index < values.count ? values[index] : ""
            }
            return row
        }
        var ops = addColumnOps
        ops.append([
            "op": "insert_rows",
            "rows": rows,
        ])
        return AppendPlan(ops: ops, addedColumns: addColumnOps.count, sourceRows: rows.count)
    }

    static func inferColumnType(_ values: [String]) -> String {
        let cleaned = values
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        guard !cleaned.isEmpty else { return "text" }
        if cleaned.allSatisfy(isBooleanLike) { return "checkbox" }
        if cleaned.allSatisfy(isDateLike) { return "date" }
        if cleaned.allSatisfy({ numericValue($0) != nil }) {
            return cleaned.contains(where: { $0.contains("¥") || $0.contains("￥") })
                ? "currency"
                : "number"
        }
        return "text"
    }

    private static func sourceSheet(
        sourceText: String,
        table: QMXMarkdownTable?
    ) -> SourceSheet {
        if let table, !table.columns.isEmpty, !table.rows.isEmpty {
            let columns = uniqueColumnNames(table.columns)
            let rows = table.rows.map { row in
                (0..<columns.count).map { index in
                    index < row.count ? row[index] : ""
                }
            }
            return SourceSheet(columns: columns, rows: rows)
        }
        let text = sourceText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return SourceSheet(columns: [], rows: []) }
        return SourceSheet(columns: ["内容"], rows: [[text]])
    }

    private static func uniqueColumnNames(_ columns: [String]) -> [String] {
        var seen: [String: Int] = [:]
        return columns.enumerated().map { index, raw in
            let base = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            let name = base.isEmpty ? "列 \(index + 1)" : base
            let key = name.lowercased()
            let count = (seen[key] ?? 0) + 1
            seen[key] = count
            return count == 1 ? name : "\(name) (\(count))"
        }
    }

    private static func normalizedTitle(_ title: String) -> String {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "对话沉淀" }
        return trimmed.count <= 80 ? trimmed : String(trimmed.prefix(80))
    }

    private static func uniquePath(title: String, existingPaths: Set<String>) -> String {
        let base = slug(title)
        var candidate = "\(base).qtable.json"
        var suffix = 2
        while existingPaths.contains(candidate) {
            candidate = "\(base)-\(suffix).qtable.json"
            suffix += 1
        }
        return candidate
    }

    private static func slug(_ title: String) -> String {
        let allowed = CharacterSet.letters
            .union(.decimalDigits)
            .union(CharacterSet(charactersIn: "-_"))
        var output = ""
        var lastWasDash = false
        for scalar in title.unicodeScalars {
            if allowed.contains(scalar) {
                output.unicodeScalars.append(scalar)
                lastWasDash = false
            } else if !lastWasDash {
                output.append("-")
                lastWasDash = true
            }
        }
        let trimmed = output.trimmingCharacters(in: CharacterSet(charactersIn: "-_"))
        if trimmed.isEmpty {
            return "quick-entry-\(Int(Date().timeIntervalSince1970))"
        }
        return String(trimmed.prefix(48))
    }

    private static func isBooleanLike(_ value: String) -> Bool {
        ["true", "false", "是", "否", "已完成", "未完成", "已勾选", "未勾选"]
            .contains(value.lowercased())
    }

    private static func isDateLike(_ value: String) -> Bool {
        let pattern = #"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$"#
        return value.range(of: pattern, options: .regularExpression) != nil
    }

    private static func numericValue(_ value: String) -> Double? {
        let cleaned = value
            .replacingOccurrences(of: "¥", with: "")
            .replacingOccurrences(of: "￥", with: "")
            .replacingOccurrences(of: ",", with: "")
            .replacingOccurrences(of: "%", with: "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return Double(cleaned)
    }
}
