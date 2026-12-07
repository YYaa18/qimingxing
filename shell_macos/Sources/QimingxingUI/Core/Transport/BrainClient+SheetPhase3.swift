import Foundation

extension BrainClient {
    func convertSheetMode(
        direction: String,
        sourcePath: String,
        sheet: String = "",
        range: String = "",
        viewId: String = "",
        title: String = ""
    ) async -> (ok: Bool, message: String, path: String, title: String) {
        guard let url = URL(string: "\(apiBase)/api/sheet/convert") else {
            return (false, "接口地址无效", "", "")
        }
        var payload: [String: Any] = [
            "direction": direction,
            "source_path": sourcePath,
        ]
        if !sheet.isEmpty { payload["sheet"] = sheet }
        if !range.isEmpty { payload["range"] = range }
        if !viewId.isEmpty { payload["view_id"] = viewId }
        if !title.isEmpty { payload["title"] = title }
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
