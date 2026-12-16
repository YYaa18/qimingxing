import Foundation

struct SheetConvertPreview: Sendable {
    let ok: Bool
    let message: String
    let detectedRange: String
    let headerRow: Int
    let gridHeaderRow: Int
    let rowCount: Int
    let columns: [(name: String, type: String)]
    let warnings: [String]
}

extension BrainClient {
    func previewWorkbookToRecord(
        sourcePath: String,
        sheet: String = "",
        range: String = "",
        headerRow: Int? = nil,
        gridHeaderRow: Int? = nil,
        excludeSummaryRows: Bool = true,
        excludedRows: [Int]? = nil
    ) async -> SheetConvertPreview {
        guard let url = URL(string: "\(apiBase)/api/sheet/convert") else {
            return SheetConvertPreview(
                ok: false, message: "接口地址无效", detectedRange: "",
                headerRow: 0, gridHeaderRow: 1, rowCount: 0, columns: [], warnings: []
            )
        }
        var payload: [String: Any] = [
            "direction": "workbook_to_record",
            "source_path": sourcePath,
            "preview": true,
            "exclude_summary_rows": excludeSummaryRows,
        ]
        if !sheet.isEmpty { payload["sheet"] = sheet }
        if !range.isEmpty { payload["range"] = range }
        if let headerRow { payload["header_row"] = headerRow }
        if let gridHeaderRow { payload["grid_header_row"] = gridHeaderRow }
        if let excludedRows, !excludedRows.isEmpty { payload["excluded_rows"] = excludedRows }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return SheetConvertPreview(
                ok: false, message: "预览参数无法序列化", detectedRange: "",
                headerRow: 0, gridHeaderRow: 1, rowCount: 0, columns: [], warnings: []
            )
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            guard status == 200 else {
                let detail = (obj["detail"] as? String) ?? "无法预览提取结果"
                return SheetConvertPreview(
                    ok: false, message: detail, detectedRange: "",
                    headerRow: 0, gridHeaderRow: 1, rowCount: 0, columns: [], warnings: []
                )
            }
            let rawCols = obj["columns"] as? [[String: Any]] ?? []
            let cols = rawCols.map {
                (
                    name: ($0["name"] as? String) ?? "",
                    type: ($0["type"] as? String) ?? "text"
                )
            }
            return SheetConvertPreview(
                ok: true,
                message: "",
                detectedRange: (obj["detected_range"] as? String) ?? "",
                headerRow: (obj["header_row"] as? Int) ?? 0,
                gridHeaderRow: (obj["grid_header_row"] as? Int) ?? 1,
                rowCount: (obj["row_count"] as? Int) ?? 0,
                columns: cols,
                warnings: (obj["warnings"] as? [String]) ?? []
            )
        } catch {
            return SheetConvertPreview(
                ok: false, message: error.localizedDescription, detectedRange: "",
                headerRow: 0, gridHeaderRow: 1, rowCount: 0, columns: [], warnings: []
            )
        }
    }

    func convertSheetMode(
        direction: String,
        sourcePath: String,
        sheet: String = "",
        range: String = "",
        viewId: String = "",
        title: String = "",
        headerRow: Int? = nil,
        gridHeaderRow: Int? = nil,
        excludeSummaryRows: Bool = true,
        excludedRows: [Int]? = nil
    ) async -> (ok: Bool, message: String, path: String, title: String) {
        guard let url = URL(string: "\(apiBase)/api/sheet/convert") else {
            return (false, "接口地址无效", "", "")
        }
        var payload: [String: Any] = [
            "direction": direction,
            "source_path": sourcePath,
            "exclude_summary_rows": excludeSummaryRows,
        ]
        if !sheet.isEmpty { payload["sheet"] = sheet }
        if !range.isEmpty { payload["range"] = range }
        if !viewId.isEmpty { payload["view_id"] = viewId }
        if !title.isEmpty { payload["title"] = title }
        if let headerRow { payload["header_row"] = headerRow }
        if let gridHeaderRow { payload["grid_header_row"] = gridHeaderRow }
        if let excludedRows, !excludedRows.isEmpty { payload["excluded_rows"] = excludedRows }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "转换参数无法序列化", "", "")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 || status == 201 {
                return (
                    true,
                    "",
                    (obj["sheet_path"] as? String) ?? "",
                    (obj["title"] as? String) ?? ""
                )
            }
            let detail = (obj["detail"] as? String) ?? "表格模式转换失败"
            return (false, detail, "", "")
        } catch {
            return (false, error.localizedDescription, "", "")
        }
    }

    func fetchSheetLineage(sheetPath: String) async -> [String: Any] {
        var components = URLComponents(string: "\(apiBase)/api/sheet/lineage")
        components?.queryItems = [URLQueryItem(name: "path", value: sheetPath)]
        guard let url = components?.url else { return [:] }
        do {
            let (data, _) = try await URLSession.shared.data(from: url)
            return JSONHelper.dict(from: data) ?? [:]
        } catch {
            return [:]
        }
    }

    func linkDocToSheet(
        sheetPath: String,
        docPath: String = "",
        docTitle: String = "",
        createIfMissing: Bool = false,
        rowId: String = "",
        columnId: String = "",
        sheetName: String = "",
        cellRef: String = ""
    ) async -> (ok: Bool, message: String, docPath: String) {
        guard let url = URL(string: "\(apiBase)/api/sheet/link_doc") else {
            return (false, "接口地址无效", "")
        }
        var payload: [String: Any] = [
            "sheet_path": sheetPath,
            "create_if_missing": createIfMissing,
        ]
        if !docPath.isEmpty { payload["doc_path"] = docPath }
        if !docTitle.isEmpty { payload["doc_title"] = docTitle }
        if !rowId.isEmpty { payload["row_id"] = rowId }
        if !columnId.isEmpty { payload["column_id"] = columnId }
        if !sheetName.isEmpty { payload["sheet_name"] = sheetName }
        if !cellRef.isEmpty { payload["cell_ref"] = cellRef }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "关联参数无法序列化", "")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if status == 200 || status == 201 {
                return (true, "", (obj["doc_path"] as? String) ?? docPath)
            }
            return (false, (obj["detail"] as? String) ?? "关联活文档失败", "")
        } catch {
            return (false, error.localizedDescription, "")
        }
    }
}
