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
    let toolName: String
    let riskReason: String
    let egressPreview: String
    let createdAt: Double
    let expiresAt: Double
    /// ADR-0005 invariant: event-triggered approvals are strictly zero-cache.
    let allowRemember: Bool

    var remainingSeconds: Int {
        remainingSeconds(at: Date())
    }

    func remainingSeconds(at now: Date) -> Int {
        max(0, Int(expiresAt - now.timeIntervalSince1970))
    }

    var remainingLabel: String {
        remainingLabel(at: Date())
    }

    func remainingLabel(at now: Date) -> String {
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
        remainingSeconds(at: now) <= 0
    }

    static func parse(_ raw: Any?) -> AsyncParkedApprovalInfo? {
        guard let dict = raw as? [String: Any],
              let toolName = dict["tool_name"] as? String,
              !toolName.isEmpty else { return nil }
        let createdAt = (dict["created_at"] as? Double)
            ?? Double((dict["created_at"] as? Int) ?? 0)
        let expiresAt = (dict["expires_at"] as? Double)
            ?? Double((dict["expires_at"] as? Int) ?? 0)
        return AsyncParkedApprovalInfo(
            toolName: toolName,
            riskReason: (dict["risk_reason"] as? String) ?? "高风险操作需人工确认",
            egressPreview: (dict["egress_preview"] as? String) ?? "",
            createdAt: createdAt,
            expiresAt: expiresAt,
            allowRemember: false
        )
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
    let eventTypes: [String]
    let toolCount: Int

    var id: String { connectorId }

    var authLabel: String {
        switch authKind {
        case "oauth2": return "OAuth 2.0"
        case "keychain_secret": return "Keychain HMAC"
        default: return "免鉴权"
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
            eventTypes: events,
            toolCount: tools.count
        )
    }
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

    func resolveAsyncTaskApproval(taskId: String, approved: Bool) async -> (ok: Bool, message: String) {
        guard let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/tasks/\(encoded)/approval"),
              let body = try? JSONSerialization.data(withJSONObject: ["approved": approved]) else {
            return (false, "审批参数无效")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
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
