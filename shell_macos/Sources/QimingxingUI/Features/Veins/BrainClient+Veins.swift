import Foundation

@MainActor
extension BrainClient {
    private func veinRequest(
        _ path: String,
        method: String = "GET",
        body: [String: Any]? = nil
    ) async -> (data: Data?, status: Int, error: String) {
        guard let url = URL(string: "\(apiBase)\(path)") else {
            return (nil, 0, "脉络接口地址无效")
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        if let body {
            guard let payload = try? JSONSerialization.data(withJSONObject: body) else {
                return (nil, 0, "脉络请求参数序列化失败")
            }
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = payload
        }
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if (200...299).contains(status) {
                return (data, status, "")
            }
            let detail = JSONHelper.dict(from: data).flatMap { $0["detail"] as? String }
            return (data, status, detail ?? "脉络请求失败 (HTTP \(status))")
        } catch {
            return (nil, 0, error.localizedDescription)
        }
    }

    private struct VeinListPayload: Decodable {
        let items: [VeinMap]
    }

    private struct VeinLibraryPayload: Decodable {
        let items: [VeinLibraryItem]
    }

    private struct VeinSearchPayload: Decodable {
        let items: [VeinSearchHit]
    }

    private struct VeinMapMutationPayload: Decodable {
        let map: VeinMap
    }

    func fetchVeinsList(status: String? = nil, query: String? = nil) async -> [VeinMap] {
        var queryItems: [String] = []
        if let status, !status.isEmpty, status != "all" {
            queryItems.append("status=\(status)")
        }
        if let query, !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
           let encoded = query.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            queryItems.append("q=\(encoded)")
        }
        let suffix = queryItems.isEmpty ? "" : "?" + queryItems.joined(separator: "&")
        let res = await veinRequest("/api/veins\(suffix)")
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinListPayload.self, from: data) else {
            return []
        }
        return decoded.items
    }

    func fetchVeinMap(id: String) async -> (VeinMap?, String) {
        let res = await veinRequest("/api/veins/\(id)")
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMap.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded, "")
    }

    func createVeinMap(
        title: String,
        desc: String,
        note: String = "",
        accent: VeinAccent = .cyan,
        initialBranches: [[String: Any]] = []
    ) async -> (VeinMap?, String) {
        var payload: [String: Any] = [
            "title": title,
            "desc": desc,
            "note": note,
            "accent": accent.rawValue,
        ]
        if !initialBranches.isEmpty {
            payload["initial_branches"] = initialBranches
        }
        let res = await veinRequest("/api/veins", method: "POST", body: payload)
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMap.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded, "")
    }

    func updateVeinMap(id: String, fields: [String: Any]) async -> (VeinMap?, String) {
        let res = await veinRequest("/api/veins/\(id)", method: "PATCH", body: fields)
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMap.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded, "")
    }

    func deleteVeinMap(id: String) async -> Bool {
        let res = await veinRequest("/api/veins/\(id)", method: "DELETE")
        return (200...299).contains(res.status)
    }

    func setAllVeinBranchesCollapsed(mapId: String, collapsed: Bool) async -> (VeinMap?, String) {
        let res = await veinRequest(
            "/api/veins/\(mapId)/branches/collapse-all",
            method: "POST",
            body: ["collapsed": collapsed]
        )
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMap.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded, "")
    }

    func createVeinNode(mapId: String, payload: [String: Any]) async -> (VeinMap?, String) {
        let res = await veinRequest("/api/veins/\(mapId)/nodes", method: "POST", body: payload)
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMapMutationPayload.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded.map, "")
    }

    func updateVeinNode(mapId: String, nodeId: String, fields: [String: Any]) async -> (VeinMap?, String) {
        let res = await veinRequest("/api/veins/\(mapId)/nodes/\(nodeId)", method: "PATCH", body: fields)
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMapMutationPayload.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded.map, "")
    }

    func deleteVeinNode(mapId: String, nodeId: String) async -> (VeinMap?, String) {
        let res = await veinRequest("/api/veins/\(mapId)/nodes/\(nodeId)", method: "DELETE")
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMapMutationPayload.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded.map, "")
    }

    func mountVeinResources(
        mapId: String,
        parentId: String,
        items: [VeinLibraryItem]
    ) async -> (VeinMap?, String) {
        let resources: [[String: Any]] = items.map { item in
            [
                "id": item.id,
                "kind": item.kind.rawValue,
                "title": item.title,
                "path": item.path,
                "sub": item.sub,
                "summary": item.summary ?? "",
                "resource_ref": [
                    "type": item.resourceRef.type,
                    "id": item.resourceRef.id,
                    "path": item.resourceRef.path,
                ],
            ]
        }
        let res = await veinRequest(
            "/api/veins/\(mapId)/nodes/mount",
            method: "POST",
            body: ["parent_id": parentId, "resources": resources]
        )
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMapMutationPayload.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded.map, "")
    }

    func createVeinEdge(
        mapId: String,
        edgeType: VeinEdgeType,
        sourceNodeId: String,
        targetNodeId: String,
        label: String? = nil
    ) async -> (VeinMap?, String) {
        var body: [String: Any] = [
            "edge_type": edgeType.rawValue,
            "source_node_id": sourceNodeId,
            "target_node_id": targetNodeId,
        ]
        if let label, !label.isEmpty {
            body["label"] = label
        }
        let res = await veinRequest("/api/veins/\(mapId)/edges", method: "POST", body: body)
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMapMutationPayload.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded.map, "")
    }

    func deleteVeinEdge(mapId: String, edgeId: String) async -> (VeinMap?, String) {
        let res = await veinRequest("/api/veins/\(mapId)/edges/\(edgeId)", method: "DELETE")
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMapMutationPayload.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded.map, "")
    }

    func clearVeinNodeEdges(mapId: String, nodeId: String) async -> (VeinMap?, String) {
        let res = await veinRequest("/api/veins/\(mapId)/nodes/\(nodeId)/edges", method: "DELETE")
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinMapMutationPayload.self, from: data) else {
            return (nil, res.error)
        }
        return (decoded.map, "")
    }

    func fetchVeinLibrary(
        mapId: String? = nil,
        kind: String = "all",
        query: String = ""
    ) async -> [VeinLibraryItem] {
        var params: [String] = ["kind=\(kind)"]
        if let mapId, !mapId.isEmpty {
            params.append("map_id=\(mapId)")
        }
        if !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
           let encoded = query.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            params.append("q=\(encoded)")
        }
        let res = await veinRequest("/api/veins/library?\(params.joined(separator: "&"))")
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinLibraryPayload.self, from: data) else {
            return []
        }
        return decoded.items
    }

    func searchVeins(query: String, limit: Int = 12) async -> [VeinSearchHit] {
        guard let encoded = query.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) else {
            return []
        }
        let res = await veinRequest("/api/veins/search?q=\(encoded)&limit=\(limit)")
        guard let data = res.data,
              let decoded = try? JSONDecoder().decode(VeinSearchPayload.self, from: data) else {
            return []
        }
        return decoded.items
    }
}
