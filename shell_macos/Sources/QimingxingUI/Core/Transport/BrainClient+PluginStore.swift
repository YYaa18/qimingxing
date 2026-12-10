import Foundation

extension BrainClient {
    func fetchPluginStoreCatalog() async throws -> PluginStoreCatalog {
        let (data, status) = try await pluginStoreRequest(path: "/api/plugin-store/catalog", method: "GET")
        guard status == 200, let object = JSONHelper.dict(from: data),
              let catalog = PluginStoreCatalog.parse(response: object) else {
            throw PluginAPIError(statusCode: status, message: "在线商店目录响应无效")
        }
        return catalog
    }

    func refreshPluginStoreCatalog() async throws -> PluginStoreCatalog {
        let (data, status) = try await pluginStoreRequest(path: "/api/plugin-store/refresh", method: "POST")
        guard status == 200, let object = JSONHelper.dict(from: data),
              let catalog = PluginStoreCatalog.parse(response: object) else {
            throw PluginAPIError(statusCode: status, message: "在线商店刷新响应无效")
        }
        return catalog
    }

    /// Download and integrity verification stay on the backend. The client only
    /// sends a catalog identity/version and consumes the returned one-shot grant.
    func preparePluginStoreInstall(plugin: PluginStorePlugin) async throws -> PluginPreparation {
        let (data, status) = try await pluginStoreRequest(
            path: "/api/plugin-store/prepare",
            method: "POST",
            body: ["plugin_id": plugin.pluginId, "version": plugin.version]
        )
        guard status == 200, let object = JSONHelper.dict(from: data),
              let prepared = PluginPreparation.parse(response: object, requestedTrustTier: plugin.trustTier) else {
            throw PluginAPIError(statusCode: status, message: "在线商店插件预检结果无效")
        }
        return prepared
    }

    // Keep the same loopback-only boundary as local plugin management. Store
    // source.repository/icon_url are display metadata, never request targets.
    private func pluginStoreRequest(
        path: String,
        method: String,
        body: [String: Any]? = nil
    ) async throws -> (Data, Int) {
        guard let base = URL(string: apiBase),
              let host = base.host?.lowercased(),
              host == "localhost" || host == "127.0.0.1" || host == "::1",
              base.scheme == "http" || base.scheme == "https",
              let url = URL(string: base.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + path) else {
            throw PluginAPIError(statusCode: 0, message: "在线商店仅允许通过本机回环地址访问")
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 45
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await urlSession.data(for: request)
        } catch {
            throw PluginAPIError(statusCode: 0, message: "无法连接本机插件服务，请确认服务已启动")
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "在线商店操作失败"
            throw PluginAPIError(statusCode: status, message: Self.redactedPluginMessage(detail))
        }
        return (data, status)
    }
}
