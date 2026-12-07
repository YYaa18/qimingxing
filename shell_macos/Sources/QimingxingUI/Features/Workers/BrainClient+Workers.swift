import Foundation

extension BrainClient {
    // MARK: - Workers V2 REST API (/api/workers)

    func fetchWorkerOptions() async -> WorkerOptions {
        guard let url = URL(string: "\(apiBase)/api/workers/options") else {
            return .fallback
        }
        do {
            let (data, resp) = try await URLSession.shared.data(from: url)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let obj = JSONHelper.dict(from: data)
            else { return .fallback }
            return WorkerOptions.parse(obj)
        } catch {
            return .fallback
        }
    }

    func fetchWorkers() async -> [WorkerListItem] {
        await fetchWorkersResult().items
    }

    func fetchWorkersResult() async -> (items: [WorkerListItem], error: String) {
        guard let url = URL(string: "\(apiBase)/api/workers") else {
            return ([], "专职助手接口地址无效")
        }
        do {
            let (data, resp) = try await URLSession.shared.data(from: url)
            guard let http = resp as? HTTPURLResponse else {
                return ([], "专职助手接口响应无效")
            }
            guard http.statusCode == 200 else {
                return ([], "加载专职助手失败（HTTP \(http.statusCode)）")
            }
            guard let obj = JSONHelper.dict(from: data),
                  let rawItems = obj["items"] as? [[String: Any]] else {
                return ([], "专职助手数据解析失败")
            }
            return (rawItems.compactMap(WorkerListItem.parse), "")
        } catch {
            return ([], error.localizedDescription)
        }
    }

    func refreshWorkerCount() async {
        let result = await fetchWorkersResult()
        guard result.error.isEmpty else { return }
        workerCount = result.items.count
    }

    func createWorker(_ spec: WorkerSpec) async -> (ok: Bool, item: WorkerListItem?, commit: String, message: String) {
        guard let url = URL(string: "\(apiBase)/api/workers"),
              let body = try? JSONSerialization.data(withJSONObject: ["spec": spec.toDict()])
        else { return (false, nil, "", "参数序列化失败") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if (200..<300).contains(code),
               let rawItem = obj["item"] as? [String: Any],
               let parsed = WorkerListItem.parse(rawItem) {
                return (true, parsed, (obj["git_commit"] as? String) ?? "", "已创建并写入 Git 版本库")
            }
            return (false, nil, "", (obj["detail"] as? String) ?? "创建失败（HTTP \(code)）")
        } catch {
            return (false, nil, "", error.localizedDescription)
        }
    }

    func updateWorker(slug: String, spec: WorkerSpec) async -> (ok: Bool, item: WorkerListItem?, commit: String, message: String) {
        guard let encoded = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/workers/\(encoded)"),
              let body = try? JSONSerialization.data(withJSONObject: ["spec": spec.toDict()])
        else { return (false, nil, "", "参数序列化失败") }
        var req = URLRequest(url: url)
        req.httpMethod = "PUT"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if (200..<300).contains(code),
               let rawItem = obj["item"] as? [String: Any],
               let parsed = WorkerListItem.parse(rawItem) {
                return (true, parsed, (obj["git_commit"] as? String) ?? "", "已保存配置")
            }
            return (false, nil, "", (obj["detail"] as? String) ?? "保存失败（HTTP \(code)）")
        } catch {
            return (false, nil, "", error.localizedDescription)
        }
    }

    func deleteWorker(slug: String) async -> (ok: Bool, message: String) {
        guard let encoded = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/workers/\(encoded)")
        else { return (false, "slug 无效") }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if (200..<300).contains(code) {
                return (true, "已删除专职助手")
            }
            let obj = JSONHelper.dict(from: data) ?? [:]
            return (false, (obj["detail"] as? String) ?? "删除失败（HTTP \(code)）")
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func toggleWorker(slug: String, enabled: Bool) async -> (ok: Bool, item: WorkerListItem?, message: String) {
        guard let encoded = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/workers/\(encoded)/toggle"),
              let body = try? JSONSerialization.data(withJSONObject: ["enabled": enabled])
        else { return (false, nil, "参数无效") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if (200..<300).contains(code),
               let rawItem = obj["item"] as? [String: Any],
               let parsed = WorkerListItem.parse(rawItem) {
                return (true, parsed, enabled ? "已启用" : "已停用")
            }
            return (false, nil, (obj["detail"] as? String) ?? "切换状态失败")
        } catch {
            return (false, nil, error.localizedDescription)
        }
    }

    func draftWorker(
        prompt: String,
        currentSpec: WorkerSpec? = nil,
        contextRefs: [QuickEntryContextRef] = [],
        skillIDs: [String] = []
    ) async -> (ok: Bool, spec: WorkerSpec?, source: String, changedModules: [String], message: String) {
        var payload: [String: Any] = ["prompt": prompt]
        if !skillIDs.isEmpty { payload["selected_skill_ids"] = skillIDs }
        if !contextRefs.isEmpty {
            payload["context_refs"] = contextRefs.map(\.payload)
        }
        if let currentSpec {
            payload["current_spec"] = currentSpec.toDict()
            payload["slug"] = currentSpec.slug
        }
        guard let url = URL(string: "\(apiBase)/api/workers/draft"),
              let body = try? JSONSerialization.data(withJSONObject: payload)
        else { return (false, nil, "", [], "参数无效") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if (200..<300).contains(code),
               let spec = WorkerSpec.parse(obj["spec"]) {
                let changed = (obj["changed_modules"] as? [String]) ?? []
                return (true, spec, (obj["source"] as? String) ?? "deterministic", changed, "已更新代理配置")
            }
            return (false, nil, "", [], (obj["detail"] as? String) ?? "生成草稿失败")
        } catch {
            return (false, nil, "", [], error.localizedDescription)
        }
    }

    func dryRunWorker(
        slug: String,
        prompt: String,
        spec: WorkerSpec? = nil,
        contextRefs: [QuickEntryContextRef] = [],
        skillIDs: [String] = []
    ) async -> (ok: Bool, report: WorkerDryRunReport?, message: String) {
        guard let encoded = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/workers/\(encoded)/dry-run")
        else { return (false, nil, "地址无效") }
        var payload: [String: Any] = ["prompt": prompt, "max_steps": 6]
        if !skillIDs.isEmpty { payload["selected_skill_ids"] = skillIDs }
        if !contextRefs.isEmpty {
            payload["context_refs"] = contextRefs.map(\.payload)
        }
        if let spec {
            payload["spec"] = spec.toDict()
        }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return (false, nil, "参数序列化失败")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if (200..<300).contains(code),
               let rawReport = obj["report"] as? [String: Any] {
                let report = WorkerDryRunReport.parse(rawReport)
                return (report.ok, report, report.error)
            }
            return (false, nil, (obj["detail"] as? String) ?? "试运行失败（HTTP \(code)）")
        } catch {
            return (false, nil, error.localizedDescription)
        }
    }

    // MARK: - Task Steer & Git Worktree Diff / Merge / Revert

    func steerBackgroundTask(taskId: String, instruction: String) async -> (ok: Bool, message: String) {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/tasks/\(encoded)/steer"),
              let body = try? JSONSerialization.data(withJSONObject: ["instruction": instruction])
        else { return (false, "参数无效") }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            let ok = (200..<300).contains(code) && ((obj["ok"] as? Bool) ?? false)
            return (ok, (obj["message"] as? String) ?? (obj["detail"] as? String) ?? (ok ? "已发送实时纠偏" : "纠偏失败"))
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func fetchTaskGitState(taskId: String) async -> TaskGitState {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/tasks/\(encoded)/git-state")
        else { return .empty }
        do {
            let (data, resp) = try await URLSession.shared.data(from: url)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let obj = JSONHelper.dict(from: data),
                  let state = obj["git_state"] as? [String: Any]
            else { return .empty }
            return TaskGitState.parse(state)
        } catch {
            return .empty
        }
    }

    func fetchTaskGitDiff(taskId: String) async -> WorkerGitDiffSummary? {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/tasks/\(encoded)/diff")
        else { return nil }
        do {
            let (data, resp) = try await URLSession.shared.data(from: url)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let obj = JSONHelper.dict(from: data),
                  let diffDict = obj["diff"] as? [String: Any]
            else { return nil }
            return WorkerGitDiffSummary.parse(diffDict)
        } catch {
            return nil
        }
    }

    func mergeTaskWorktree(taskId: String) async -> TaskMergeResult {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/tasks/\(encoded)/merge")
        else {
            return TaskMergeResult(ok: false, commit: "", hasConflict: false, conflictFiles: [], message: "地址无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            let obj = JSONHelper.dict(from: data) ?? [:]
            return TaskMergeResult(
                ok: (obj["ok"] as? Bool) ?? false,
                commit: (obj["merged_commit"] as? String) ?? "",
                hasConflict: (obj["has_conflict"] as? Bool) ?? false,
                conflictFiles: (obj["conflict_files"] as? [String]) ?? [],
                message: (obj["message"] as? String) ?? ""
            )
        } catch {
            return TaskMergeResult(ok: false, commit: "", hasConflict: false, conflictFiles: [], message: error.localizedDescription)
        }
    }

    func revertTaskMerge(taskId: String) async -> TaskMergeResult {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/tasks/\(encoded)/revert")
        else {
            return TaskMergeResult(ok: false, commit: "", hasConflict: false, conflictFiles: [], message: "地址无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            let obj = JSONHelper.dict(from: data) ?? [:]
            return TaskMergeResult(
                ok: (obj["ok"] as? Bool) ?? false,
                commit: (obj["reverted_commit"] as? String) ?? "",
                hasConflict: (obj["has_conflict"] as? Bool) ?? false,
                conflictFiles: (obj["conflict_files"] as? [String]) ?? [],
                message: (obj["message"] as? String) ?? ""
            )
        } catch {
            return TaskMergeResult(ok: false, commit: "", hasConflict: false, conflictFiles: [], message: error.localizedDescription)
        }
    }
}
