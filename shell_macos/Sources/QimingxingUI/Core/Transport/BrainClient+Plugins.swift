import Foundation

struct PluginsSnapshot: Sendable {
    let plugins: [PluginListItem]
}

extension BrainClient {
    func fetchPlugins() async throws -> [PluginListItem] {
        let (data, status) = try await pluginRequest(path: "/api/plugins", method: "GET")
        guard status == 200,
              let object = JSONHelper.dict(from: data),
              let rawItems = object["plugins"] as? [[String: Any]] else {
            throw PluginAPIError(statusCode: status, message: "插件列表响应无效")
        }
        return rawItems.compactMap(PluginListItem.parse)
    }

    func preparePluginInstall(
        source: String,
        owner: String,
        permissions: [String: PluginConfigValue] = [:],
        requestedTrustTier: String? = nil
    ) async throws -> PluginPreparation {
        var body: [String: Any] = ["source": source, "owner": owner]
        if !permissions.isEmpty { body["permissions"] = permissions.mapValues(\.json) }
        let (data, status) = try await pluginRequest(
            path: "/api/plugins/prepare", method: "POST", body: body
        )
        guard status == 200, let object = JSONHelper.dict(from: data) else {
            throw PluginAPIError(statusCode: status, message: "插件预检响应无效")
        }
        guard let prepared = PluginPreparation.parse(response: object, requestedTrustTier: requestedTrustTier) else {
            throw PluginAPIError(statusCode: status, message: "插件预检结果无效")
        }
        return prepared
    }

    func commitPluginInstall(_ prepared: PluginPreparation) async throws -> PluginListItem {
        let body: [String: Any] = [
            "staging_id": prepared.stagingId,
            "challenge": prepared.challenge,
            "digest": prepared.digest,
            "permissions": prepared.permissions.mapValues(\.json),
            "host_version": prepared.hostVersion,
            "owner": prepared.owner,
        ]
        let (data, status) = try await pluginRequest(
            path: "/api/plugins/commit", method: "POST", body: body
        )
        guard let plugin = try pluginResponse(data: data, status: status) else {
            throw PluginAPIError(statusCode: status, message: "插件安装响应无效")
        }
        return plugin
    }

    func patchPlugin(
        pluginId: String,
        expectedRevision: Int,
        enabled: Bool? = nil,
        update: PluginConfigUpdate? = nil
    ) async throws -> PluginListItem {
        var body: [String: Any] = ["expected_revision": expectedRevision]
        if let enabled { body["enabled"] = enabled }
        if let update { body.merge(update.requestBody) { _, new in new } }
        let (data, status) = try await pluginRequest(
            path: "/api/plugins/\(try pluginPathComponent(pluginId))",
            method: "PATCH",
            body: body
        )
        guard let plugin = try pluginResponse(data: data, status: status) else {
            throw PluginAPIError(statusCode: status, message: "插件配置响应无效")
        }
        return plugin
    }

    func reloadPlugin(pluginId: String, expectedRevision: Int) async throws -> PluginListItem {
        let (data, status) = try await pluginRequest(
            path: "/api/plugins/\(try pluginPathComponent(pluginId))/reload",
            method: "POST",
            body: ["expected_revision": expectedRevision]
        )
        guard let plugin = try pluginResponse(data: data, status: status) else {
            throw PluginAPIError(statusCode: status, message: "插件重载响应无效")
        }
        return plugin
    }

    func rollbackPlugin(pluginId: String, expectedRevision: Int) async throws -> PluginListItem {
        let (data, status) = try await pluginRequest(
            path: "/api/plugins/\(try pluginPathComponent(pluginId))/rollback",
            method: "POST",
            body: ["expected_revision": expectedRevision]
        )
        guard let plugin = try pluginResponse(data: data, status: status) else {
            throw PluginAPIError(statusCode: status, message: "插件回滚响应无效")
        }
        return plugin
    }

    func uninstallPlugin(pluginId: String, expectedRevision: Int) async throws {
        let (data, status) = try await pluginRequest(
            path: "/api/plugins/\(try pluginPathComponent(pluginId))?expected_revision=\(expectedRevision)",
            method: "DELETE"
        )
        guard status == 200 else {
            throw pluginError(data: data, status: status, fallback: "卸载插件失败")
        }
    }

    // MARK: - Loopback request boundary

    private func pluginRequest(
        path: String,
        method: String,
        body: [String: Any]? = nil
    ) async throws -> (Data, Int) {
        guard let base = URL(string: apiBase),
              let host = base.host?.lowercased(),
              host == "localhost" || host == "127.0.0.1" || host == "::1",
              base.scheme == "http" || base.scheme == "https",
              let url = URL(string: base.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + path) else {
            throw PluginAPIError(statusCode: 0, message: "插件管理仅允许通过本机回环地址访问")
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 30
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
            // Do not surface localizedDescription: transport errors can include
            // request URLs or upstream diagnostics. Never log request bodies.
            throw PluginAPIError(statusCode: 0, message: "无法连接本机插件服务，请确认服务已启动")
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            throw pluginError(
                data: data,
                status: status,
                fallback: "插件操作失败",
                secretValues: body?["secrets"] as? [String: String] ?? [:]
            )
        }
        return (data, status)
    }

    private func pluginResponse(data: Data, status: Int) throws -> PluginListItem? {
        guard let object = JSONHelper.dict(from: data),
              let raw = object["plugin"] as? [String: Any],
              let plugin = PluginListItem.parse(raw) else { return nil }
        return plugin
    }

    private func pluginError(
        data: Data,
        status: Int,
        fallback: String,
        secretValues: [String: String] = [:]
    ) -> PluginAPIError {
        let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? fallback
        var message = Self.redactedPluginMessage(detail)
        for secret in secretValues.values where !secret.isEmpty {
            message = message.replacingOccurrences(of: secret, with: "[已脱敏]")
        }
        return PluginAPIError(statusCode: status, message: String(message.prefix(500)))
    }

    nonisolated static func redactedPluginMessage(_ message: String) -> String {
        var result = message
        let patterns = [
            #"keychain:com\.qimingxing\.plugin-secret:[^\s"',}]+"#,
            #"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"#,
            #"(?i)(api[_-]?key|token|secret|password|challenge)(["'\s:=]+)[^\s"',}]+"#,
        ]
        for pattern in patterns {
            result = result.replacingOccurrences(
                of: pattern,
                with: "[已脱敏]",
                options: .regularExpression
            )
        }
        // Errors are display-only; cap multiline and oversized upstream text.
        result = result.replacingOccurrences(of: "\n", with: " ")
        return String(result.prefix(500))
    }

    private func pluginPathComponent(_ pluginId: String) throws -> String {
        guard pluginId.range(of: #"^[a-z0-9][a-z0-9_-]{1,62}$"#, options: .regularExpression) != nil else {
            throw PluginAPIError(statusCode: 0, message: "插件 ID 无效")
        }
        return pluginId
    }
}
