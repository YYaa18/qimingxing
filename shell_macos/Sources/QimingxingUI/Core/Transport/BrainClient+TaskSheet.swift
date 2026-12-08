import Foundation

extension BrainClient {
    func createAutonomousTaskSheet(
        title: String = "AI 自主任务总控表"
    ) async -> (ok: Bool, message: String, path: String, title: String) {
        guard let url = URL(string: "\(apiBase)/api/sheet/task/template") else {
            return (false, "接口地址无效", "", "")
        }
        let payload: [String: Any] = [
            "title": title,
            "include_samples": true,
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "请求参数无法序列化", "", "")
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
                    (obj["title"] as? String) ?? title
                )
            }
            return (false, (obj["detail"] as? String) ?? "创建自主任务表失败", "", "")
        } catch {
            return (false, error.localizedDescription, "", "")
        }
    }

    func runSheetRowTask(
        sheetPath: String,
        rowId: String
    ) async -> (ok: Bool, message: String, bgTaskId: String) {
        guard let url = URL(string: "\(apiBase)/api/sheet/task/run") else {
            return (false, "接口地址无效", "")
        }
        let payload: [String: Any] = [
            "path": sheetPath,
            "row_id": rowId,
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "请求参数无法序列化", "")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            let ok = (status == 200 || status == 201) && ((obj["ok"] as? Bool) ?? true)
            let msg = (obj["message"] as? String)
                ?? (obj["error"] as? String)
                ?? (obj["detail"] as? String)
                ?? (ok ? "已启动自主任务" : "启动自主任务失败")
            let bgId = (obj["bg_task_id"] as? String) ?? ""
            return (ok, msg, bgId)
        } catch {
            return (false, error.localizedDescription, "")
        }
    }

    func cancelSheetRowTask(
        sheetPath: String,
        rowId: String
    ) async -> (ok: Bool, message: String) {
        guard let url = URL(string: "\(apiBase)/api/sheet/task/cancel") else {
            return (false, "接口地址无效")
        }
        let payload: [String: Any] = [
            "path": sheetPath,
            "row_id": rowId,
        ]
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, "请求参数无法序列化")
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            let ok = (status == 200) && ((obj["ok"] as? Bool) ?? true)
            let msg = (obj["message"] as? String)
                ?? (obj["error"] as? String)
                ?? (ok ? "已停止自主任务" : "停止任务失败")
            return (ok, msg)
        } catch {
            return (false, error.localizedDescription)
        }
    }
}
