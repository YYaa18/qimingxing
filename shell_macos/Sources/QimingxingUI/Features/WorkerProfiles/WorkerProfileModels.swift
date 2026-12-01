import Foundation

struct WorkerProfileDomainSummary: Equatable, Sendable {
    var allowedPacks: [String] = []
    var enabledTools: [String] = []
    var disabledTools: [String] = []
    var argumentNarrowingTools: [String] = []
    var skillVisibility: String = "inherit"
    var pinnedSkills: [String] = []
    var mcpServers: [String] = []
    var verifierCriteria: [String] = []

    static func parse(_ raw: [String: Any]?) -> WorkerProfileDomainSummary {
        guard let raw else { return WorkerProfileDomainSummary() }
        func strings(_ key: String) -> [String] {
            (raw[key] as? [String]) ?? []
        }
        return WorkerProfileDomainSummary(
            allowedPacks: strings("allowed_packs"),
            enabledTools: strings("enabled_tools"),
            disabledTools: strings("disabled_tools"),
            argumentNarrowingTools: strings("argument_narrowing_tools"),
            skillVisibility: (raw["skill_visibility"] as? String) ?? "inherit",
            pinnedSkills: strings("pinned_skills"),
            mcpServers: strings("mcp_servers"),
            verifierCriteria: strings("verifier_criteria")
        )
    }
}

struct WorkerProfileSummary: Identifiable, Equatable, Sendable {
    let profileId: String
    let name: String
    let description: String
    let version: Int
    let source: String
    let seed: Bool
    let isDefault: Bool
    let domains: WorkerProfileDomainSummary

    var id: String { profileId }
    var sourceLabel: String { seed ? "内置" : "本地" }

    static func parse(_ raw: [String: Any]) -> WorkerProfileSummary? {
        guard let profileId = raw["profile_id"] as? String, !profileId.isEmpty else {
            return nil
        }
        return WorkerProfileSummary(
            profileId: profileId,
            name: (raw["name"] as? String) ?? profileId,
            description: (raw["description"] as? String) ?? "",
            version: (raw["version"] as? Int) ?? 1,
            source: (raw["source"] as? String) ?? "local",
            seed: (raw["seed"] as? Bool) ?? false,
            isDefault: (raw["is_default"] as? Bool) ?? false,
            domains: WorkerProfileDomainSummary.parse(raw["summary"] as? [String: Any])
        )
    }
}

struct WorkerProfileDetail: Identifiable, Equatable, Sendable {
    let profileId: String
    let name: String
    let description: String
    let version: Int
    let source: String
    let seed: Bool
    let isDefault: Bool
    let domains: WorkerProfileDomainSummary
    let componentsJSON: String

    var id: String { profileId }

    static func parse(_ raw: [String: Any]) -> WorkerProfileDetail? {
        guard let summary = WorkerProfileSummary.parse(raw) else { return nil }
        let components = (raw["components"] as? [String: Any]) ?? [:]
        return WorkerProfileDetail(
            profileId: summary.profileId,
            name: summary.name,
            description: summary.description,
            version: summary.version,
            source: summary.source,
            seed: summary.seed,
            isDefault: summary.isDefault,
            domains: summary.domains,
            componentsJSON: prettyJSON(components)
        )
    }

    var components: [String: Any] {
        (try? JSONSerialization.jsonObject(with: Data(componentsJSON.utf8)))
            as? [String: Any] ?? [:]
    }

    static func prettyJSON(_ value: Any) -> String {
        guard JSONSerialization.isValidJSONObject(value),
              let data = try? JSONSerialization.data(
                withJSONObject: value,
                options: [.prettyPrinted, .sortedKeys]
              ),
              let text = String(data: data, encoding: .utf8) else {
            return "{}"
        }
        return text
    }
}

struct InvalidWorkerProfile: Identifiable, Equatable, Sendable {
    let profileId: String
    let error: String

    var id: String { profileId }
}

struct WorkerProfileListResponse: Equatable, Sendable {
    let enabled: Bool
    let defaultProfileId: String
    let allowSharedImport: Bool
    let rootDir: String
    let items: [WorkerProfileSummary]
    let invalid: [InvalidWorkerProfile]
}

struct WorkerProfileOptions: Equatable, Sendable {
    let packs: [String]
    let tools: [String]
    let skillVisibilities: [String]
    let browserModes: [String]

    static let fallback = WorkerProfileOptions(
        packs: [
            "web_research", "dev_ops", "macos_office", "media_studio",
            "doc_office", "knowledge_wiki", "external_skills", "browser_auto",
        ],
        tools: [],
        skillVisibilities: ["inherit", "scoped", "strict"],
        browserModes: ["isolated", "live"]
    )
}

struct WorkerProfileConfig: Equatable, Sendable {
    var enabled = true
    var defaultProfileId = ""
    var allowSharedImport = false
    var rootDir = ""
}
