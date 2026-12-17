import Foundation

struct SkillOverlay: Equatable, Sendable {
    var whenToUse: [String] = []
    var whenNotToUse: [String] = []
    var bestPractices: [String] = []
    var localPitfalls: [String] = []

    static func parse(_ raw: Any?) -> SkillOverlay {
        guard let dict = raw as? [String: Any] else { return SkillOverlay() }
        func list(_ key: String) -> [String] {
            (dict[key] as? [String]) ?? []
        }
        return SkillOverlay(
            whenToUse: list("when_to_use"),
            whenNotToUse: list("when_not_to_use"),
            bestPractices: list("best_practices"),
            localPitfalls: list("local_pitfalls")
        )
    }

    var isEmpty: Bool {
        whenToUse.isEmpty && whenNotToUse.isEmpty
            && bestPractices.isEmpty && localPitfalls.isEmpty
    }
}

struct SkillListItem: Identifiable, Equatable, Sendable {
    let skillId: String
    let name: String
    let kind: String
    let status: String
    let triggerIntent: String
    let prerequisites: String
    let steps: [String]
    let antiPatterns: [String]
    let packTags: [String]
    let successCount: Int
    let failureCount: Int
    let useCount: Int
    let successRate: Double
    let updatedAt: Date
    let source: String
    let sourceTier: String
    let overlay: SkillOverlay
    var path: String = ""
    var integrityOK: Bool = true
    var detailText: String = ""
    var sourceURL: String = ""
    var lastUsedAt: Date? = nil
    var reworks: Int = 0
    var avgSteps: Double = 0
    var securityRiskLevel: String = "low"
    var securityBlocked: Bool = false
    var securityFindingsCount: Int = 0

    var id: String { skillId }
    var enabled: Bool { status == "active" }
    var isPitfall: Bool { kind == "pitfall" }
    var isExternal: Bool { source == "external" }
    var isQuarantined: Bool { status == "quarantined" }
    var isIntegrityOK: Bool { integrityOK && !isQuarantined }
    var hasSecurityRisk: Bool {
        securityBlocked || securityRiskLevel == "high" || securityRiskLevel == "blocked"
    }
    var typeLabel: String { isPitfall ? "避坑" : "经验" }
    var statsLabel: String {
        if isExternal {
            return "使用 \(useCount) 次 · 一次通过率 \(Int((successRate * 100).rounded()))%"
        }
        return "已复用 \(useCount) 次"
    }
}

/// A skill surfaced by the composer's `/` palette. `allowed-tools` is display
/// metadata only and never participates in authorization or permission grants.
struct DiscoverableSkill: Identifiable, Equatable, Sendable {
    let skillId: String
    let name: String
    let description: String
    let source: String
    let readOnly: Bool
    let userInvocable: Bool
    let argumentHint: String
    let compatibility: String
    let fingerprint: String
    let kind: String
    let status: String
    let integrityOK: Bool
    let securityRiskLevel: String
    let securityBlocked: Bool
    let path: String
    var disabledByUser: Bool = false
    var securityReason: String = ""

    var id: String { skillId }
    var displayDescription: String {
        if !description.isEmpty { return description }
        let normalized = compatibility.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch normalized {
        case "", "managed", "local", "qimingxing", "builtin":
            return "启明星托管技能"
        default:
            return compatibility
        }
    }

    var clientSourceDisplayName: String {
        switch source.lowercased() {
        case "managed", "local", "qimingxing", "builtin": return "启明星托管"
        case "agents", "agent-skills", "agent_skills": return "Agent Skills"
        case "codex": return "Codex"
        case "claude", "claude-command", "claude_code": return "Claude Code"
        case "cursor": return "Cursor"
        case "gemini": return "Gemini"
        case "zcode": return "ZCode"
        case "extra": return "自定义目录"
        case "project-agents", "project-claude", "project-oil": return "项目技能"
        default: return source.isEmpty ? "外部来源" : source
        }
    }

    var sourceGroup: String {
        switch source.lowercased() {
        case "managed", "local", "qimingxing", "builtin": return "启明星"
        case "learned", "experience", "pitfall": return "经验"
        case "claude", "claude-command", "claude_code": return "Claude Code"
        case "agents", "agent-skills", "agent_skills": return "Agent Skills"
        default: return "其他来源"
        }
    }

    var sourceLabel: String {
        let group = sourceGroup
        return group == "其他来源" && !source.isEmpty ? "\(group) · \(source)" : group
    }
}

struct SkillsSnapshot: Equatable, Sendable {
    var autoLearn: Bool = true
    var items: [SkillListItem] = []
    var external: [SkillListItem] = []
    var compatEnabled: Bool = true
    var compatExtraRoots: [String] = []
    var compatDisabledIDs: [String] = []
    var clientSkills: [DiscoverableSkill] = []
}

struct ScheduledTaskListItem: Identifiable, Equatable, Sendable {
    let taskId: String
    let title: String
    let taskType: String
    let scheduleKind: String
    let scheduleExpr: String
    let nextRunAt: Date?
    let lastRunAt: Date?
    let status: String
    let createdAt: Date

    var id: String { taskId }
    var isActive: Bool { status == "active" }
    var typeLabel: String {
        taskType == "llm_summary" ? "定时摘要" : "纯提醒 · 零 Token"
    }
    var scheduleLabel: String {
        let expr = scheduleExpr.trimmingCharacters(in: .whitespacesAndNewlines)
        if !expr.isEmpty { return expr }
        switch scheduleKind {
        case "daily": return "每日"
        case "interval": return "周期"
        default: return "单次"
        }
    }
}
