import Foundation

@MainActor
extension BrainClient {
    private func workerProfileRequest(
        _ path: String,
        method: String = "GET",
        body: [String: Any]? = nil
    ) async -> (data: Data?, status: Int, error: String) {
        guard let url = URL(string: "\(apiBase)\(path)") else {
            return (nil, 0, "WorkerProfile 地址无效")
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        if let body {
            guard let payload = try? JSONSerialization.data(withJSONObject: body) else {
                return (nil, 0, "WorkerProfile 参数序列化失败")
            }
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = payload
        }
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (data, status, "")
            }
            let detail = JSONHelper.dict(from: data).flatMap { $0["detail"] as? String }
            return (data, status, detail ?? "WorkerProfile 请求失败（HTTP \(status)）")
        } catch {
            return (nil, 0, error.localizedDescription)
        }
    }

    func fetchWorkerProfiles() async -> (WorkerProfileListResponse?, String) {
        let result = await workerProfileRequest("/api/worker_profiles")
        guard result.status == 200, let data = result.data,
              let obj = JSONHelper.dict(from: data) else {
            return (nil, result.error)
        }
        let items = (obj["items"] as? [[String: Any]] ?? [])
            .compactMap(WorkerProfileSummary.parse)
        let invalid = (obj["invalid"] as? [[String: Any]] ?? []).compactMap {
            raw -> InvalidWorkerProfile? in
            guard let profileId = raw["profile_id"] as? String else { return nil }
            return InvalidWorkerProfile(
                profileId: profileId,
                error: (raw["error"] as? String) ?? "配置无法读取"
            )
        }
        return (
            WorkerProfileListResponse(
                enabled: (obj["enabled"] as? Bool) ?? true,
                defaultProfileId: (obj["default_profile_id"] as? String) ?? "",
                allowSharedImport: (obj["allow_shared_import"] as? Bool) ?? false,
                rootDir: (obj["root_dir"] as? String) ?? "",
                items: items,
                invalid: invalid
            ),
            ""
        )
    }

    func fetchWorkerProfile(
        profileId: String
    ) async -> (WorkerProfileDetail?, String) {
        guard let encoded = profileId.addingPercentEncoding(
            withAllowedCharacters: .urlPathAllowed
        ) else { return (nil, "Profile id 无效") }
        let result = await workerProfileRequest("/api/worker_profiles/\(encoded)")
        guard result.status == 200, let data = result.data,
              let obj = JSONHelper.dict(from: data),
              let raw = obj["item"] as? [String: Any] else {
            return (nil, result.error)
        }
        return (WorkerProfileDetail.parse(raw), "")
    }

    func fetchWorkerProfileOptions() async -> WorkerProfileOptions {
        let result = await workerProfileRequest("/api/worker_profiles/options")
        guard result.status == 200, let data = result.data,
              let obj = JSONHelper.dict(from: data) else {
            return .fallback
        }
        return WorkerProfileOptions(
            packs: (obj["packs"] as? [String]) ?? WorkerProfileOptions.fallback.packs,
            tools: (obj["tools"] as? [String]) ?? [],
            skillVisibilities: (obj["skill_visibilities"] as? [String])
                ?? WorkerProfileOptions.fallback.skillVisibilities,
            browserModes: (obj["browser_modes"] as? [String])
                ?? WorkerProfileOptions.fallback.browserModes
        )
    }

    func saveWorkerProfile(
        profileId: String,
        name: String,
        description: String,
        components: [String: Any]
    ) async -> (WorkerProfileDetail?, String) {
        guard let encoded = profileId.addingPercentEncoding(
            withAllowedCharacters: .urlPathAllowed
        ) else { return (nil, "Profile id 无效") }
        let result = await workerProfileRequest(
            "/api/worker_profiles/\(encoded)",
            method: "PUT",
            body: [
                "profile_id": profileId,
                "name": name,
                "description": description,
                "components": components,
            ]
        )
        guard result.status == 200, let data = result.data,
              let obj = JSONHelper.dict(from: data),
              let raw = obj["item"] as? [String: Any] else {
            return (nil, result.error)
        }
        return (WorkerProfileDetail.parse(raw), "")
    }

    func deleteWorkerProfile(profileId: String) async -> (Bool, String) {
        guard let encoded = profileId.addingPercentEncoding(
            withAllowedCharacters: .urlPathAllowed
        ) else { return (false, "Profile id 无效") }
        let result = await workerProfileRequest(
            "/api/worker_profiles/\(encoded)",
            method: "DELETE"
        )
        return (result.status == 200, result.error)
    }

    func validateWorkerProfile(
        components: [String: Any]
    ) async -> (Bool, String) {
        let result = await workerProfileRequest(
            "/api/worker_profiles/validate",
            method: "POST",
            body: ["components": components]
        )
        return (result.status == 200, result.error)
    }

    func exportWorkerProfile(
        profileId: String
    ) async -> ([String: Any]?, String) {
        guard let encoded = profileId.addingPercentEncoding(
            withAllowedCharacters: .urlPathAllowed
        ) else { return (nil, "Profile id 无效") }
        let result = await workerProfileRequest(
            "/api/worker_profiles/\(encoded)/export"
        )
        guard result.status == 200, let data = result.data,
              let obj = JSONHelper.dict(from: data),
              let payload = obj["profile"] as? [String: Any] else {
            return (nil, result.error)
        }
        return (payload, "")
    }

    func importWorkerProfile(
        payload: [String: Any]
    ) async -> (WorkerProfileDetail?, String) {
        let result = await workerProfileRequest(
            "/api/worker_profiles/import",
            method: "POST",
            body: ["profile": payload]
        )
        guard result.status == 200, let data = result.data,
              let obj = JSONHelper.dict(from: data),
              let raw = obj["item"] as? [String: Any] else {
            return (nil, result.error)
        }
        return (WorkerProfileDetail.parse(raw), "")
    }
}
