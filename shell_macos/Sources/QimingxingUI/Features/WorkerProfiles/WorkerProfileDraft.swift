import Foundation
import SwiftUI

enum ProfileValueMode: String, CaseIterable, Identifiable {
    case inherit
    case reset
    case value

    var id: String { rawValue }
    var label: String {
        switch self {
        case .inherit: return "继承"
        case .reset: return "重置"
        case .value: return "覆盖"
        }
    }
}

struct ProfileIntState: Equatable {
    var mode: ProfileValueMode = .inherit
    var text = ""
}

struct ProfileBoolState: Equatable {
    var mode: ProfileValueMode = .inherit
    var value = false
}

struct ProfileListState: Equatable {
    var mode: ProfileValueMode = .inherit
    var values: [String] = []
}

struct ProfileChoiceState: Equatable {
    var mode: ProfileValueMode = .inherit
    var value = ""
}

enum WorkerProfileDraftError: LocalizedError {
    case invalidNumber(String)
    case invalidArgumentNarrowing(String)
    case invalidComponents(String)

    var errorDescription: String? {
        switch self {
        case .invalidNumber(let field):
            return "\(field) 必须是整数"
        case .invalidArgumentNarrowing(let message):
            return "argument_narrowing 不是合法 JSON：\(message)"
        case .invalidComponents(let message):
            return "components 不是合法 JSON：\(message)"
        }
    }
}

@MainActor
final class WorkerProfileDraft: ObservableObject {
    @Published var profileId: String
    @Published var name: String
    @Published var description: String
    @Published var instructions: String
    @Published var allowedPacks = ProfileListState()
    @Published var enabledTools = ProfileListState()
    @Published var disabledTools = ProfileListState()
    @Published var argumentNarrowingJSON: String
    @Published var maxSteps = ProfileIntState()
    @Published var maxPromptTokens = ProfileIntState()
    @Published var maxWallSeconds = ProfileIntState()
    @Published var maxPageActions = ProfileIntState()
    @Published var browserMode = ProfileChoiceState()
    @Published var allowedDomains = ProfileListState()
    @Published var requireApprovalRisks = ProfileListState()
    @Published var allowDownloads = ProfileBoolState()
    @Published var allowPrivateBrowser = ProfileBoolState()
    @Published var skillVisibility = ProfileChoiceState()
    @Published var allowedSkillTags = ProfileListState()
    @Published var pinnedSkillIds = ProfileListState()
    @Published var mcpServers = ProfileListState()
    @Published var verifierCriteria = ProfileListState()
    let isNew: Bool

    init(newProfileId: String = "") {
        profileId = newProfileId
        name = ""
        description = ""
        instructions = ""
        argumentNarrowingJSON = ""
        isNew = true
    }

    init(detail: WorkerProfileDetail, profileIdOverride: String? = nil) {
        profileId = profileIdOverride ?? detail.profileId
        name = detail.name
        description = detail.description
        instructions = ""
        argumentNarrowingJSON = ""
        isNew = false
        applyComponents(detail.components)
    }

    func applyComponents(_ components: [String: Any]) {
        let instructionsDomain = components["instructions"] as? [String: Any]
        instructions = (instructionsDomain?["append_worker_prompt"] as? String) ?? ""

        let packs = components["packs_and_tools"] as? [String: Any]
        allowedPacks = Self.listState(packs, "allowed_packs")
        enabledTools = Self.listState(packs, "enable_tools")
        disabledTools = Self.listState(packs, "disable_tools")
        if let narrowing = packs?["argument_narrowing"], !(narrowing is NSNull) {
            argumentNarrowingJSON = WorkerProfileDetail.prettyJSON(narrowing)
        } else {
            argumentNarrowingJSON = ""
        }

        let mandate = components["mandate"] as? [String: Any]
        maxSteps = Self.intState(mandate, "max_steps")
        maxPromptTokens = Self.intState(mandate, "max_prompt_tokens_total")
        maxWallSeconds = Self.intState(mandate, "max_wall_seconds")
        maxPageActions = Self.intState(mandate, "max_page_actions")
        browserMode = Self.choiceState(mandate, "browser_mode")
        allowedDomains = Self.listState(mandate, "allowed_domains")
        requireApprovalRisks = Self.listState(mandate, "require_approval_risks")
        allowDownloads = Self.boolState(mandate, "allow_downloads")
        allowPrivateBrowser = Self.boolState(mandate, "allow_private_browser")

        let skills = components["skills"] as? [String: Any]
        skillVisibility = Self.choiceState(skills, "visibility")
        allowedSkillTags = Self.listState(skills, "allowed_tags")
        pinnedSkillIds = Self.listState(skills, "pinned_skill_ids")

        let integrations = components["integrations"] as? [String: Any]
        mcpServers = Self.listState(integrations, "mcp_servers")

        let verifier = components["verifier"] as? [String: Any]
        verifierCriteria = Self.listState(verifier, "acceptance_criteria")
    }

    func toComponents() throws -> [String: Any] {
        var components: [String: Any] = [:]

        let prompt = instructions.trimmingCharacters(in: .whitespacesAndNewlines)
        if !prompt.isEmpty {
            components["instructions"] = ["append_worker_prompt": prompt]
        }

        var packs: [String: Any] = [:]
        try Self.applyList(&packs, "allowed_packs", allowedPacks)
        try Self.applyList(&packs, "enable_tools", enabledTools)
        try Self.applyList(&packs, "disable_tools", disabledTools)
        let narrowingText = argumentNarrowingJSON
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !narrowingText.isEmpty {
            guard let data = narrowingText.data(using: .utf8),
                  let value = try? JSONSerialization.jsonObject(with: data),
                  let object = value as? [String: Any] else {
                throw WorkerProfileDraftError.invalidArgumentNarrowing("必须是 JSON 对象")
            }
            packs["argument_narrowing"] = object
        }
        if !packs.isEmpty {
            components["packs_and_tools"] = packs
        }

        var mandate: [String: Any] = [:]
        try Self.applyInt(&mandate, "max_steps", maxSteps)
        try Self.applyInt(&mandate, "max_prompt_tokens_total", maxPromptTokens)
        try Self.applyInt(&mandate, "max_wall_seconds", maxWallSeconds)
        try Self.applyInt(&mandate, "max_page_actions", maxPageActions)
        Self.applyChoice(&mandate, "browser_mode", browserMode)
        try Self.applyList(&mandate, "allowed_domains", allowedDomains)
        try Self.applyList(
            &mandate, "require_approval_risks", requireApprovalRisks
        )
        Self.applyBool(&mandate, "allow_downloads", allowDownloads)
        Self.applyBool(&mandate, "allow_private_browser", allowPrivateBrowser)
        if !mandate.isEmpty {
            components["mandate"] = mandate
        }

        var skills: [String: Any] = [:]
        Self.applyChoice(&skills, "visibility", skillVisibility)
        try Self.applyList(&skills, "allowed_tags", allowedSkillTags)
        try Self.applyList(&skills, "pinned_skill_ids", pinnedSkillIds)
        if !skills.isEmpty {
            components["skills"] = skills
        }

        var integrations: [String: Any] = [:]
        try Self.applyList(&integrations, "mcp_servers", mcpServers)
        if !integrations.isEmpty {
            components["integrations"] = integrations
        }

        var verifier: [String: Any] = [:]
        try Self.applyList(&verifier, "acceptance_criteria", verifierCriteria)
        if !verifier.isEmpty {
            components["verifier"] = verifier
        }
        return components
    }

    func componentsJSON() throws -> String {
        WorkerProfileDetail.prettyJSON(try toComponents())
    }

    static func parseComponentsJSON(_ text: String) throws -> [String: Any] {
        guard let data = text.data(using: .utf8),
              let value = try? JSONSerialization.jsonObject(with: data),
              let object = value as? [String: Any] else {
            throw WorkerProfileDraftError.invalidComponents("必须是 JSON 对象")
        }
        return object
    }

    // MARK: - Parsing helpers

    private static func listState(
        _ domain: [String: Any]?, _ key: String
    ) -> ProfileListState {
        guard let domain, let raw = domain[key] else { return ProfileListState() }
        if raw is NSNull { return ProfileListState(mode: .reset) }
        return ProfileListState(
            mode: .value,
            values: (raw as? [String]) ?? []
        )
    }

    private static func intState(
        _ domain: [String: Any]?, _ key: String
    ) -> ProfileIntState {
        guard let domain, let raw = domain[key] else { return ProfileIntState() }
        if raw is NSNull { return ProfileIntState(mode: .reset) }
        if let number = raw as? NSNumber {
            return ProfileIntState(mode: .value, text: number.stringValue)
        }
        return ProfileIntState()
    }

    private static func boolState(
        _ domain: [String: Any]?, _ key: String
    ) -> ProfileBoolState {
        guard let domain, let raw = domain[key] else { return ProfileBoolState() }
        if raw is NSNull { return ProfileBoolState(mode: .reset) }
        if let value = raw as? Bool {
            return ProfileBoolState(mode: .value, value: value)
        }
        return ProfileBoolState()
    }

    private static func choiceState(
        _ domain: [String: Any]?, _ key: String
    ) -> ProfileChoiceState {
        guard let domain, let raw = domain[key] else { return ProfileChoiceState() }
        if raw is NSNull { return ProfileChoiceState(mode: .reset) }
        if let value = raw as? String {
            return ProfileChoiceState(mode: .value, value: value)
        }
        return ProfileChoiceState()
    }

    // MARK: - Serialization helpers

    private static func applyList(
        _ domain: inout [String: Any],
        _ key: String,
        _ state: ProfileListState
    ) throws {
        switch state.mode {
        case .inherit:
            return
        case .reset:
            domain[key] = NSNull()
        case .value:
            domain[key] = state.values
        }
    }

    private static func applyInt(
        _ domain: inout [String: Any],
        _ key: String,
        _ state: ProfileIntState
    ) throws {
        switch state.mode {
        case .inherit:
            return
        case .reset:
            domain[key] = NSNull()
        case .value:
            guard let value = Int(state.text.trimmingCharacters(in: .whitespaces)),
                  value > 0 else {
                throw WorkerProfileDraftError.invalidNumber(key)
            }
            domain[key] = value
        }
    }

    private static func applyBool(
        _ domain: inout [String: Any],
        _ key: String,
        _ state: ProfileBoolState
    ) {
        switch state.mode {
        case .inherit:
            return
        case .reset:
            domain[key] = NSNull()
        case .value:
            domain[key] = state.value
        }
    }

    private static func applyChoice(
        _ domain: inout [String: Any],
        _ key: String,
        _ state: ProfileChoiceState
    ) {
        switch state.mode {
        case .inherit:
            return
        case .reset:
            domain[key] = NSNull()
        case .value:
            domain[key] = state.value
        }
    }
}
