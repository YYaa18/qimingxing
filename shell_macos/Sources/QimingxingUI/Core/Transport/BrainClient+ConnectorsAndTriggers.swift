import Foundation

struct TriggerProvenanceInfo: Equatable, Sendable {
    let triggerId: String
    let connectorId: String
    let eventType: String
    let trustTier: String
    let verifiedIdentity: String

    var trustTierBadge: String {
        switch trustTier {
        case "local_event": return "T1 · 本地事件"
        case "verified_webhook": return "T2 · 已验签 Webhook"
        default: return "T3 · 外部不可信"
        }
    }

    static func parse(_ raw: Any?) -> TriggerProvenanceInfo? {
        guard let dict = raw as? [String: Any],
              let triggerId = dict["trigger_id"] as? String,
              !triggerId.isEmpty else { return nil }
        return TriggerProvenanceInfo(
            triggerId: triggerId,
            connectorId: (dict["connector_id"] as? String) ?? "",
            eventType: (dict["event_type"] as? String) ?? "",
            trustTier: (dict["trust_tier"] as? String) ?? "untrusted_external",
            verifiedIdentity: (dict["verified_identity"] as? String) ?? ""
        )
    }
}

struct AsyncParkedApprovalInfo: Equatable, Sendable {
    let approvalId: String
    let toolName: String
    let riskReason: String
    let egressPreview: String
    let createdAt: Double
    let expiresAt: Double
    /// ADR-0005 invariant: event-triggered approvals are strictly zero-cache.
    let allowRemember: Bool

    init(
        approvalId: String = "",
        toolName: String,
        riskReason: String,
        egressPreview: String,
        createdAt: Double,
        expiresAt: Double,
        allowRemember: Bool
    ) {
        self.approvalId = approvalId
        self.toolName = toolName
        self.riskReason = riskReason
        self.egressPreview = egressPreview
        self.createdAt = createdAt
        self.expiresAt = expiresAt
        self.allowRemember = allowRemember
    }

    var remainingSeconds: Int {
        remainingSeconds(at: Date())
    }

    func remainingSeconds(at now: Date) -> Int {
        guard expiresAt > 0 else { return 0 }
        return max(0, Int(expiresAt - now.timeIntervalSince1970))
    }

    var remainingLabel: String {
        remainingLabel(at: Date())
    }

    func remainingLabel(at now: Date) -> String {
        guard expiresAt > 0 else { return "待确认" }
        let secs = remainingSeconds(at: now)
        if secs <= 0 { return "已超时" }
        let hours = secs / 3600
        let mins = (secs % 3600) / 60
        if hours > 0 { return "剩余 \(hours)h \(mins)m" }
        return "剩余 \(max(1, mins)) 分钟"
    }

    var isExpired: Bool {
        isExpired(at: Date())
    }

    func isExpired(at now: Date) -> Bool {
        guard expiresAt > 0 else { return false }
        return remainingSeconds(at: now) <= 0
    }

    static func parse(
        _ raw: Any?,
        recoveryFallback: Any? = nil,
        taskApprovalId: String? = nil
    ) -> AsyncParkedApprovalInfo? {
        let fallbackId = (taskApprovalId ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if let dict = raw as? [String: Any],
           let toolName = dict["tool_name"] as? String,
           !toolName.isEmpty {
            let createdAt = (dict["created_at"] as? Double)
                ?? Double((dict["created_at"] as? Int) ?? 0)
            let expiresAt = (dict["expires_at"] as? Double)
                ?? Double((dict["expires_at"] as? Int) ?? 0)
            let rawId = ((dict["approval_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let approvalId = !rawId.isEmpty ? rawId : fallbackId
            return AsyncParkedApprovalInfo(
                approvalId: approvalId,
                toolName: toolName,
                riskReason: (dict["risk_reason"] as? String) ?? "高风险操作需人工确认",
                egressPreview: (dict["egress_preview"] as? String) ?? "",
                createdAt: createdAt,
                expiresAt: expiresAt,
                allowRemember: false
            )
        }
        if let recDict = recoveryFallback as? [String: Any] {
            let rawId = ((recDict["approval_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let approvalId = !rawId.isEmpty ? rawId : fallbackId
            guard !approvalId.isEmpty else { return nil }
            let createdAt = (recDict["created_at"] as? Double)
                ?? Double((recDict["created_at"] as? Int) ?? 0)
            let reasonCode = (recDict["reason"] as? String) ?? ""
            let riskReason: String
            switch reasonCode {
            case "pending_side_effect_receipt":
                riskReason = "存在未核对的写入回执，需确认后继续"
            case "checkpoint_has_side_effect":
                riskReason = "上次中断发生在写操作阶段，需确认后继续"
            default:
                riskReason = "任务重启后等待人工确认"
            }
            return AsyncParkedApprovalInfo(
                approvalId: approvalId,
                toolName: "中断恢复确认",
                riskReason: riskReason,
                egressPreview: "",
                createdAt: createdAt,
                expiresAt: 0,
                allowRemember: false
            )
        }
        return nil
    }
}

struct ConnectorCatalogItem: Identifiable, Equatable, Sendable {
    let connectorId: String
    let displayName: String
    let description: String
    let category: String
    let authKind: String
    let enabled: Bool
    let healthStatus: String
    let hasOAuthToken: Bool
    let lastError: String
    let connectedTools: [String]
    let eventTypes: [String]
    let toolCount: Int

    var id: String { connectorId }

    var requiresOAuth: Bool { authKind == "oauth2" }

    var authLabel: String {
        switch authKind {
        case "oauth2": return hasOAuthToken ? "OAuth 已授权" : "OAuth 2.0"
        case "keychain_secret": return "Keychain HMAC"
        default: return "免鉴权"
        }
    }

    var healthLabel: String {
        switch healthStatus {
        case "ready": return "已连接"
        case "needs_auth": return "需 OAuth 授权"
        case "offline": return "离线"
        case "error": return "异常"
        default: return enabled ? "待命" : "未启用"
        }
    }

    var categoryIcon: String {
        switch category {
        case "local": return "folder.badge.gearshape"
        case "os_native": return "apple.logo"
        case "webhook": return "arrow.down.left.circle"
        case "communication": return "envelope"
        case "productivity": return "chevron.left.forwardslash.chevron.right"
        default: return "puzzlepiece.extension"
        }
    }

    static func parse(_ raw: [String: Any]) -> ConnectorCatalogItem? {
        guard let manifest = raw["manifest"] as? [String: Any],
              let cid = manifest["connector_id"] as? String,
              !cid.isEmpty else { return nil }
        let auth = (manifest["auth"] as? [String: Any]) ?? [:]
        let tools = (manifest["tools"] as? [[String: Any]]) ?? []
        let sources = (manifest["event_sources"] as? [[String: Any]]) ?? []
        let events = sources.compactMap { $0["event_type"] as? String }
        return ConnectorCatalogItem(
            connectorId: cid,
            displayName: (manifest["display_name"] as? String) ?? cid,
            description: (manifest["description"] as? String) ?? "",
            category: (manifest["category"] as? String) ?? "local",
            authKind: (auth["kind"] as? String) ?? "none",
            enabled: (raw["enabled"] as? Bool) ?? false,
            healthStatus: (raw["health_status"] as? String) ?? "idle",
            hasOAuthToken: (raw["has_oauth_token"] as? Bool) ?? false,
            lastError: (raw["last_error"] as? String) ?? "",
            connectedTools: (raw["connected_tools"] as? [String]) ?? [],
            eventTypes: events,
            toolCount: tools.count
        )
    }
}

struct ConnectorAuthorizeOutcome: Equatable, Sendable {
    let ok: Bool
    let status: String
    let authUrl: String
    let message: String
}

struct TriggerRuleItem: Identifiable, Equatable, Sendable {
    let triggerId: String
    let connectorId: String
    let eventType: String
    let name: String
    let actionKind: String
    let trustTier: String
    let status: String
    let cooldownSec: Int
    let consecutiveRejections: Int
    let lastTriggeredAt: Double?

    var id: String { triggerId }

    var statusLabel: String {
        switch status {
        case "active": return "运行中"
        case "paused": return "已暂停"
        case "tripped": return "已熔断"
        default: return status
        }
    }

    var actionLabel: String {
        switch actionKind {
        case "proactive_notice": return "主动提醒"
        case "sheet_row": return "触发智能表"
        case "worker_task": return "受限 Worker"
        default: return actionKind
        }
    }

    static func parse(_ raw: [String: Any]) -> TriggerRuleItem? {
        guard let tid = raw["trigger_id"] as? String, !tid.isEmpty else { return nil }
        let lastTs = (raw["last_triggered_at"] as? Double)
            ?? (raw["last_triggered_at"] as? Int).map(Double.init)
        return TriggerRuleItem(
            triggerId: tid,
            connectorId: (raw["connector_id"] as? String) ?? "",
            eventType: (raw["event_type"] as? String) ?? "",
            name: (raw["name"] as? String) ?? tid,
            actionKind: (raw["action_kind"] as? String) ?? "proactive_notice",
            trustTier: (raw["trust_tier"] as? String) ?? "untrusted_external",
            status: (raw["status"] as? String) ?? "active",
            cooldownSec: (raw["cooldown_sec"] as? Int) ?? 30,
            consecutiveRejections: (raw["consecutive_rejections"] as? Int) ?? 0,
            lastTriggeredAt: lastTs
        )
    }
}

struct TriggerAuditEventItem: Identifiable, Equatable, Sendable {
    let eventId: String
    let triggerId: String
    let decision: String
    let trustTier: String
    let reason: String
    let linkedTaskId: String
    let createdAt: Double

    var id: String { eventId }

    static func parse(_ raw: [String: Any]) -> TriggerAuditEventItem? {
        guard let eid = raw["event_id"] as? String, !eid.isEmpty else { return nil }
        let created = (raw["created_at"] as? Double)
            ?? Double((raw["created_at"] as? Int) ?? 0)
        return TriggerAuditEventItem(
            eventId: eid,
            triggerId: (raw["trigger_id"] as? String) ?? "",
            decision: (raw["decision"] as? String) ?? "",
            trustTier: (raw["trust_tier"] as? String) ?? "",
            reason: (raw["reason"] as? String) ?? "",
            linkedTaskId: (raw["linked_task_id"] as? String) ?? "",
            createdAt: created
        )
    }
}

struct TriggerRecipeItem: Identifiable, Equatable, Sendable {
    let recipeId: String
    let title: String
    let description: String
    let category: String
    let connectorId: String
    let eventType: String
    let actionKind: String
    let trustTier: String
    let requiredParams: [String]
    let optionalParams: [String]
    let installed: Bool
    let enabled: Bool
    let existingTriggerId: String?
    let existingStatus: String?

    var id: String { recipeId }

    var requiresAllowSenders: Bool {
        requiredParams.contains("allow_senders")
    }

    var trustTierBadge: String {
        switch trustTier {
        case "local_event": return "T1 · 本地事件"
        case "verified_webhook": return "T2 · 已验签 Webhook"
        default: return "T3 · 外部不可信"
        }
    }

    var actionLabel: String {
        switch actionKind {
        case "proactive_notice": return "主动提醒"
        case "sheet_row": return "触发智能表"
        case "worker_task": return "受限 Worker"
        default: return actionKind
        }
    }

    var statusLabel: String {
        if enabled { return "运行中" }
        if installed { return existingStatus == "tripped" ? "已熔断" : "已暂停" }
        return "未启用"
    }

    static func parseAllowSendersInput(_ raw: String) -> [String] {
        let separators = CharacterSet(charactersIn: ",;，；\n\r")
        return raw
            .components(separatedBy: separators)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    static func parse(_ raw: [String: Any]) -> TriggerRecipeItem? {
        guard let rid = raw["recipe_id"] as? String, !rid.isEmpty else { return nil }
        return TriggerRecipeItem(
            recipeId: rid,
            title: (raw["title"] as? String) ?? rid,
            description: (raw["description"] as? String) ?? "",
            category: (raw["category"] as? String) ?? "local",
            connectorId: (raw["connector_id"] as? String) ?? "",
            eventType: (raw["event_type"] as? String) ?? "",
            actionKind: (raw["action_kind"] as? String) ?? "proactive_notice",
            trustTier: (raw["trust_tier"] as? String) ?? "untrusted_external",
            requiredParams: (raw["required_params"] as? [String]) ?? [],
            optionalParams: (raw["optional_params"] as? [String]) ?? [],
            installed: (raw["installed"] as? Bool) ?? false,
            enabled: (raw["enabled"] as? Bool) ?? false,
            existingTriggerId: raw["existing_trigger_id"] as? String,
            existingStatus: raw["existing_status"] as? String
        )
    }
}

struct EnableRecipeOutcome: Equatable, Sendable {
    let ok: Bool
    let created: Bool
    let message: String
    let webhookSecret: String?
}

extension BrainClient {
    func fetchConnectors() async -> [ConnectorCatalogItem] {
        guard let url = URL(string: "\(apiBase)/api/connectors") else { return [] }
        do {
            let (data, response) = try await urlSession.data(from: url)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let obj = JSONHelper.dict(from: data),
                  let items = obj["connectors"] as? [[String: Any]] else { return [] }
            return items.compactMap(ConnectorCatalogItem.parse)
        } catch {
            return []
        }
    }

    func fetchTriggerRecipes() async -> [TriggerRecipeItem] {
        guard let url = URL(string: "\(apiBase)/api/triggers/recipes") else { return [] }
        do {
            let (data, response) = try await urlSession.data(from: url)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let obj = JSONHelper.dict(from: data),
                  let items = obj["recipes"] as? [[String: Any]] else { return [] }
            return items.compactMap(TriggerRecipeItem.parse)
        } catch {
            return []
        }
    }

    func enableTriggerRecipe(recipeId: String, params: [String: Any] = [:]) async -> EnableRecipeOutcome {
        guard let encoded = recipeId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/triggers/recipes/\(encoded)/enable"),
              let body = try? JSONSerialization.data(withJSONObject: ["params": params]) else {
            return EnableRecipeOutcome(ok: false, created: false, message: "模板参数无效", webhookSecret: nil)
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, response) = try await urlSession.data(for: req)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            if code == 200 || code == 201 {
                let created = (obj["created"] as? Bool) ?? (code == 201)
                let secret = obj["webhook_secret"] as? String
                let msg = created ? "已创建并启用自动化模板" : "已恢复并启用自动化模板"
                return EnableRecipeOutcome(ok: true, created: created, message: msg, webhookSecret: secret)
            }
            let detail = (obj["detail"] as? String) ?? "启用模板失败"
            return EnableRecipeOutcome(ok: false, created: false, message: detail, webhookSecret: nil)
        } catch {
            return EnableRecipeOutcome(ok: false, created: false, message: error.localizedDescription, webhookSecret: nil)
        }
    }

    func toggleConnector(connectorId: String, enabled: Bool) async -> (ok: Bool, message: String) {
        guard let encoded = connectorId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/connectors/\(encoded)/toggle"),
              let body = try? JSONSerialization.data(withJSONObject: ["enabled": enabled]) else {
            return (false, "参数无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, response) = try await urlSession.data(for: req)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                return (true, enabled ? "已启用连接器" : "已停用连接器")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "更新连接器失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func authorizeConnector(connectorId: String) async -> ConnectorAuthorizeOutcome {
        guard let encoded = connectorId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/connectors/\(encoded)/authorize") else {
            return ConnectorAuthorizeOutcome(ok: false, status: "error", authUrl: "", message: "连接器 ID 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        do {
            let (data, response) = try await urlSession.data(for: req)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            let status = (obj["status"] as? String) ?? (code == 200 ? "connected" : "error")
            let authUrl = (obj["auth_url"] as? String) ?? ""
            if code == 200 && status != "error" {
                let msg = status == "authorizing" ? "已在浏览器打开 OAuth 授权页" : "连接器已完成 OAuth 授权"
                return ConnectorAuthorizeOutcome(ok: true, status: status, authUrl: authUrl, message: msg)
            }
            let err = (obj["error"] as? String) ?? (obj["detail"] as? String) ?? "发起 OAuth 授权失败"
            return ConnectorAuthorizeOutcome(ok: false, status: "error", authUrl: "", message: err)
        } catch {
            return ConnectorAuthorizeOutcome(ok: false, status: "error", authUrl: "", message: error.localizedDescription)
        }
    }

    func fetchTriggerRules() async -> [TriggerRuleItem] {
        guard let url = URL(string: "\(apiBase)/api/triggers") else { return [] }
        do {
            let (data, response) = try await urlSession.data(from: url)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let obj = JSONHelper.dict(from: data),
                  let items = obj["triggers"] as? [[String: Any]] else { return [] }
            return items.compactMap(TriggerRuleItem.parse)
        } catch {
            return []
        }
    }

    func updateTriggerStatus(triggerId: String, status: String) async -> (ok: Bool, message: String) {
        guard let encoded = triggerId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/triggers/\(encoded)"),
              let body = try? JSONSerialization.data(withJSONObject: ["status": status]) else {
            return (false, "参数无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "PATCH"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, response) = try await urlSession.data(for: req)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 {
                return (true, status == "active" ? "已恢复规则" : "已暂停规则")
            }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "更新规则失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func deleteTriggerRule(triggerId: String) async -> (ok: Bool, message: String) {
        guard let encoded = triggerId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/triggers/\(encoded)") else {
            return (false, "规则 ID 无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        do {
            let (data, response) = try await urlSession.data(for: req)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 { return (true, "已删除规则") }
            let detail = (JSONHelper.dict(from: data)?["detail"] as? String) ?? "删除规则失败"
            return (false, detail)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func fetchTriggerEvents(triggerId: String, limit: Int = 10) async -> [TriggerAuditEventItem] {
        guard let encoded = triggerId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/triggers/\(encoded)/events?limit=\(max(1, min(50, limit)))") else {
            return []
        }
        do {
            let (data, response) = try await urlSession.data(from: url)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let obj = JSONHelper.dict(from: data),
                  let items = obj["events"] as? [[String: Any]] else { return [] }
            return items.compactMap(TriggerAuditEventItem.parse)
        } catch {
            return []
        }
    }

    nonisolated static func buildAsyncTaskApprovalRequest(
        apiBase: String,
        taskId: String,
        approved: Bool,
        approvalId: String? = nil
    ) -> URLRequest? {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/tasks/\(encoded)/approval") else {
            return nil
        }
        var payload: [String: Any] = ["approved": approved]
        if let rawId = approvalId {
            let trimmed = rawId.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { return nil }
            payload["approval_id"] = trimmed
        }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else {
            return nil
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        return req
    }

    func resolveAsyncTaskApproval(
        taskId: String,
        approved: Bool,
        approvalId: String? = nil
    ) async -> (ok: Bool, message: String) {
        guard let req = Self.buildAsyncTaskApprovalRequest(
            apiBase: apiBase,
            taskId: taskId,
            approved: approved,
            approvalId: approvalId
        ) else {
            return (false, "审批参数无效")
        }
        do {
            let (data, response) = try await urlSession.data(for: req)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            let obj = JSONHelper.dict(from: data) ?? [:]
            let ok = code == 200 && ((obj["ok"] as? Bool) ?? true)
            let msg = (obj["message"] as? String)
                ?? (obj["detail"] as? String)
                ?? (ok ? (approved ? "已批准执行" : "已拒绝并中止") : "审批提交失败")
            await refreshTasks()
            return (ok, msg)
        } catch {
            return (false, error.localizedDescription)
        }
    }
}
