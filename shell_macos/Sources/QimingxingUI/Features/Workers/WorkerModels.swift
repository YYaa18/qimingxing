import Foundation
import SwiftUI

struct WorkerTriggersSpec: Equatable, Sendable {
    var mentions: [String] = []
    var autoDispatchKeywords: [String] = []
    var scheduleCron: String = ""

    static func parse(_ raw: Any?) -> WorkerTriggersSpec {
        guard let dict = raw as? [String: Any] else { return WorkerTriggersSpec() }
        return WorkerTriggersSpec(
            mentions: (dict["mentions"] as? [String]) ?? [],
            autoDispatchKeywords: (dict["auto_dispatch_keywords"] as? [String]) ?? [],
            scheduleCron: (dict["schedule_cron"] as? String) ?? ""
        )
    }

    func toDict() -> [String: Any] {
        [
            "mentions": mentions,
            "auto_dispatch_keywords": autoDispatchKeywords,
            "schedule_cron": scheduleCron,
        ]
    }
}

struct WorkerIdentitySpec: Equatable, Sendable {
    var slug: String
    var name: String
    var icon: String = "cpu.fill"
    var accentColor: String = "blue"
    var description: String = ""
    var enabled: Bool = true
    var builtin: Bool = false
    var triggers: WorkerTriggersSpec = WorkerTriggersSpec()

    static func parse(_ raw: Any?) -> WorkerIdentitySpec? {
        guard let dict = raw as? [String: Any],
              let slug = dict["slug"] as? String, !slug.isEmpty
        else { return nil }
        return WorkerIdentitySpec(
            slug: slug,
            name: (dict["name"] as? String) ?? slug,
            icon: (dict["icon"] as? String) ?? "cpu.fill",
            accentColor: (dict["accent_color"] as? String) ?? "blue",
            description: (dict["description"] as? String) ?? "",
            enabled: (dict["enabled"] as? Bool) ?? true,
            builtin: (dict["builtin"] as? Bool) ?? false,
            triggers: WorkerTriggersSpec.parse(dict["triggers"])
        )
    }

    func toDict() -> [String: Any] {
        [
            "slug": slug,
            "name": name,
            "icon": icon,
            "accent_color": accentColor,
            "description": description,
            "enabled": enabled,
            "builtin": builtin,
            "triggers": triggers.toDict(),
        ]
    }

    var swiftUIColor: Color {
        switch accentColor.lowercased() {
        case "indigo": return .indigo
        case "green": return .green
        case "orange": return .orange
        case "teal": return .teal
        case "purple": return .purple
        case "pink": return .pink
        default: return .blue
        }
    }
}

struct WorkerModelSpec: Equatable, Sendable {
    var profileName: String = ""
    var thinkingEffort: String = "medium"
    var maxSteps: Int = 16
    var maxReworks: Int = 1
    var maxWallSeconds: Int = 300
    var maxCostCny: Double = 2.0

    static func parse(_ raw: Any?) -> WorkerModelSpec {
        guard let dict = raw as? [String: Any] else { return WorkerModelSpec() }
        return WorkerModelSpec(
            profileName: (dict["profile_name"] as? String) ?? "",
            thinkingEffort: (dict["thinking_effort"] as? String) ?? "medium",
            maxSteps: (dict["max_steps"] as? Int) ?? 16,
            maxReworks: (dict["max_reworks"] as? Int) ?? 1,
            maxWallSeconds: (dict["max_wall_seconds"] as? Int) ?? 300,
            maxCostCny: (dict["max_cost_cny"] as? Double)
                ?? Double((dict["max_cost_cny"] as? Int) ?? 2)
        )
    }

    func toDict() -> [String: Any] {
        [
            "profile_name": profileName,
            "thinking_effort": thinkingEffort,
            "max_steps": maxSteps,
            "max_reworks": maxReworks,
            "max_wall_seconds": maxWallSeconds,
            "max_cost_cny": maxCostCny,
        ]
    }

    var effortLabel: String {
        switch thinkingEffort.lowercased() {
        case "off": return "关闭思考"
        case "low": return "低思考"
        case "high": return "深度思考"
        default: return "标准思考"
        }
    }
}

struct WorkerMandateSpec: Equatable, Sendable {
    var allowedPaths: [String] = []
    var allowNetwork: Bool = true
    var shellPolicy: String = "deny"
    var surfaceWritePolicy: String = "propose_diff"
    var browserMode: String = "isolated"
    var allowedDomains: [String] = []
    var requireApprovalRisks: [String] = ["high", "destructive"]

    static func parse(_ raw: Any?) -> WorkerMandateSpec {
        guard let dict = raw as? [String: Any] else { return WorkerMandateSpec() }
        return WorkerMandateSpec(
            allowedPaths: (dict["allowed_paths"] as? [String]) ?? [],
            allowNetwork: (dict["allow_network"] as? Bool) ?? true,
            shellPolicy: (dict["shell_policy"] as? String) ?? "deny",
            surfaceWritePolicy: (dict["surface_write_policy"] as? String) ?? "propose_diff",
            browserMode: (dict["browser_mode"] as? String) ?? "isolated",
            allowedDomains: (dict["allowed_domains"] as? [String]) ?? [],
            requireApprovalRisks: (dict["require_approval_risks"] as? [String])
                ?? ["high", "destructive"]
        )
    }

    func toDict() -> [String: Any] {
        [
            "allowed_paths": allowedPaths,
            "allow_network": allowNetwork,
            "shell_policy": shellPolicy,
            "surface_write_policy": surfaceWritePolicy,
            "browser_mode": browserMode,
            "allowed_domains": allowedDomains,
            "require_approval_risks": requireApprovalRisks,
        ]
    }
}

struct WorkerToolsSpec: Equatable, Sendable {
    var allowedPacks: [String] = []
    var enableTools: [String] = []
    var disableTools: [String] = []
    var pinnedSkills: [String] = []
    var mcpServers: [String] = []

    static func parse(_ raw: Any?) -> WorkerToolsSpec {
        guard let dict = raw as? [String: Any] else { return WorkerToolsSpec() }
        return WorkerToolsSpec(
            allowedPacks: (dict["allowed_packs"] as? [String]) ?? [],
            enableTools: (dict["enable_tools"] as? [String]) ?? [],
            disableTools: (dict["disable_tools"] as? [String]) ?? [],
            pinnedSkills: (dict["pinned_skills"] as? [String]) ?? [],
            mcpServers: (dict["mcp_servers"] as? [String]) ?? []
        )
    }

    func toDict() -> [String: Any] {
        [
            "allowed_packs": allowedPacks,
            "enable_tools": enableTools,
            "disable_tools": disableTools,
            "pinned_skills": pinnedSkills,
            "mcp_servers": mcpServers,
        ]
    }
}

struct WorkerOutputSpec: Equatable, Sendable {
    var defaultSurface: String = "chat_report"
    var docTemplate: String = ""
    var sheetTarget: String = ""
    var sheetSchemaColumns: [String] = []
    var systemInstructions: String = ""

    static func parse(_ raw: Any?) -> WorkerOutputSpec {
        guard let dict = raw as? [String: Any] else { return WorkerOutputSpec() }
        return WorkerOutputSpec(
            defaultSurface: (dict["default_surface"] as? String) ?? "chat_report",
            docTemplate: (dict["doc_template"] as? String) ?? "",
            sheetTarget: (dict["sheet_target"] as? String) ?? "",
            sheetSchemaColumns: (dict["sheet_schema_columns"] as? [String]) ?? [],
            systemInstructions: (dict["system_instructions"] as? String) ?? ""
        )
    }

    func toDict() -> [String: Any] {
        [
            "default_surface": defaultSurface,
            "doc_template": docTemplate,
            "sheet_target": sheetTarget,
            "sheet_schema_columns": sheetSchemaColumns,
            "system_instructions": systemInstructions,
        ]
    }
}

struct WorkerVerifierSpec: Equatable, Sendable {
    var requireSourceURLs: Bool = false
    var requireNonEmptySections: [String] = []
    var requiredColumns: [String] = []
    var checkFormulas: Bool = false
    var acceptanceCriteria: [String] = []

    static func parse(_ raw: Any?) -> WorkerVerifierSpec {
        guard let dict = raw as? [String: Any] else { return WorkerVerifierSpec() }
        return WorkerVerifierSpec(
            requireSourceURLs: (dict["require_source_urls"] as? Bool) ?? false,
            requireNonEmptySections: (dict["require_non_empty_sections"] as? [String]) ?? [],
            requiredColumns: (dict["required_columns"] as? [String]) ?? [],
            checkFormulas: (dict["check_formulas"] as? Bool) ?? false,
            acceptanceCriteria: (dict["acceptance_criteria"] as? [String]) ?? []
        )
    }

    func toDict() -> [String: Any] {
        [
            "require_source_urls": requireSourceURLs,
            "require_non_empty_sections": requireNonEmptySections,
            "required_columns": requiredColumns,
            "check_formulas": checkFormulas,
            "acceptance_criteria": acceptanceCriteria,
        ]
    }
}

struct WorkerSpec: Equatable, Sendable {
    var version: Int = 2
    var identity: WorkerIdentitySpec
    var model: WorkerModelSpec = WorkerModelSpec()
    var mandate: WorkerMandateSpec = WorkerMandateSpec()
    var tools: WorkerToolsSpec = WorkerToolsSpec()
    var output: WorkerOutputSpec = WorkerOutputSpec()
    var verifier: WorkerVerifierSpec = WorkerVerifierSpec()

    var slug: String { identity.slug }

    static func parse(_ raw: Any?) -> WorkerSpec? {
        guard let dict = raw as? [String: Any],
              let identity = WorkerIdentitySpec.parse(dict["identity"])
        else { return nil }
        return WorkerSpec(
            version: (dict["version"] as? Int) ?? 2,
            identity: identity,
            model: WorkerModelSpec.parse(dict["model"]),
            mandate: WorkerMandateSpec.parse(dict["mandate"]),
            tools: WorkerToolsSpec.parse(dict["tools"]),
            output: WorkerOutputSpec.parse(dict["output"]),
            verifier: WorkerVerifierSpec.parse(dict["verifier"])
        )
    }

    func toDict() -> [String: Any] {
        [
            "version": version,
            "identity": identity.toDict(),
            "model": model.toDict(),
            "mandate": mandate.toDict(),
            "tools": tools.toDict(),
            "output": output.toDict(),
            "verifier": verifier.toDict(),
        ]
    }

    static func blankCustom(slug: String = "custom_worker") -> WorkerSpec {
        WorkerSpec(
            identity: WorkerIdentitySpec(
                slug: slug,
                name: "新建专职助手",
                icon: "cpu.fill",
                accentColor: "blue",
                description: "在独立安全环境中执行专属任务。",
                enabled: true,
                builtin: false,
                triggers: WorkerTriggersSpec(mentions: ["@\(slug)"])
            ),
            tools: WorkerToolsSpec(allowedPacks: ["doc_office"])
        )
    }
}

struct WorkerPitfallStat: Identifiable, Equatable, Sendable {
    let code: PitfallCode
    let count: Int
    let rate: Double?

    var id: PitfallCode { code }

    static func parse(_ raw: Any?) -> WorkerPitfallStat? {
        guard let dict = raw as? [String: Any] else { return nil }
        let rawCode = (dict["pitfall_code"] as? String)
            ?? (dict["code"] as? String)
            ?? ""
        guard let code = PitfallCode(rawValue: rawCode) else { return nil }
        let count = (dict["count"] as? Int)
            ?? (dict["occurrences"] as? Int)
            ?? 0
        let rate = (dict["rate"] as? Double)
            ?? (dict["rate"] as? Int).map(Double.init)
        return WorkerPitfallStat(code: code, count: count, rate: rate)
    }
}

struct WorkerStats7d: Equatable, Sendable {
    let runs7d: Int
    let completed7d: Int
    let failed7d: Int
    let successRate7d: Double?
    let avgDurationMs7d: Int?
    let lastRunAt: Double?
    var topPitfalls: [WorkerPitfallStat] = []

    static let empty = WorkerStats7d(
        runs7d: 0,
        completed7d: 0,
        failed7d: 0,
        successRate7d: nil,
            avgDurationMs7d: nil,
            lastRunAt: nil,
            topPitfalls: []
        )

    static func parse(_ raw: Any?) -> WorkerStats7d {
        guard let dict = raw as? [String: Any] else { return .empty }
        let rate: Double? = {
            if let d = dict["success_rate_7d"] as? Double { return d }
            if let i = dict["success_rate_7d"] as? Int { return Double(i) }
            return nil
        }()
        return WorkerStats7d(
            runs7d: (dict["runs_7d"] as? Int) ?? 0,
            completed7d: (dict["completed_7d"] as? Int) ?? 0,
            failed7d: (dict["failed_7d"] as? Int) ?? 0,
            successRate7d: rate,
            avgDurationMs7d: dict["avg_duration_ms_7d"] as? Int,
            lastRunAt: dict["last_run_at"] as? Double,
            topPitfalls: ((dict["top_pitfalls"] as? [Any]) ?? [])
                .compactMap(WorkerPitfallStat.parse)
                .prefix(3)
                .map { $0 }
        )
    }

    var successRateLabel: String {
        guard let rate = successRate7d else { return "—" }
        return "\(Int((rate * 100).rounded()))%"
    }

    var avgDurationLabel: String {
        guard let ms = avgDurationMs7d, ms > 0 else { return "—" }
        if ms < 1000 { return "\(ms)ms" }
        return String(format: "%.1fs", Double(ms) / 1000.0)
    }
}

struct WorkerListItem: Identifiable, Equatable, Sendable {
    let slug: String
    var spec: WorkerSpec
    let resolvedTools: [String]
    let stats: WorkerStats7d

    var id: String { slug }

    static func parse(_ raw: [String: Any]) -> WorkerListItem? {
        guard let spec = WorkerSpec.parse(raw["spec"]) else { return nil }
        let slug = (raw["slug"] as? String) ?? spec.slug
        return WorkerListItem(
            slug: slug,
            spec: spec,
            resolvedTools: (raw["resolved_tools"] as? [String]) ?? [],
            stats: WorkerStats7d.parse(raw["stats"])
        )
    }
}

struct WorkerOptions: Equatable, Sendable {
    let packs: [String]
    let tools: [String]
    let thinkingEfforts: [String]
    let shellPolicies: [String]
    let surfaceWritePolicies: [String]
    let defaultSurfaces: [String]
    let browserModes: [String]
    let iconPresets: [String]
    let accentColors: [String]
    let mcpServers: [String]

    static let fallback = WorkerOptions(
        packs: [
            "web_research", "doc_office", "knowledge_wiki",
            "dev_ops", "browser_auto", "macos_office", "media_studio",
        ],
        tools: ["web_search", "doc_generate", "sheet_read", "python_sandbox", "shell_exec"],
        thinkingEfforts: ["off", "low", "medium", "high"],
        shellPolicies: ["deny", "safe_only", "confirm"],
        surfaceWritePolicies: ["read_only", "propose_diff", "direct"],
        defaultSurfaces: ["chat_report", "live_doc", "live_sheet", "file_bundle"],
        browserModes: ["isolated", "live"],
        iconPresets: [
            "magnifyingglass.circle.fill", "doc.text.fill", "tablecells.fill",
            "chevron.left.forwardslash.chevron.right", "safari.fill",
            "cpu.fill", "wand.and.stars", "chart.bar.xaxis",
        ],
        accentColors: ["blue", "indigo", "green", "orange", "teal", "purple", "pink"],
        mcpServers: []
    )

    static func parse(_ raw: [String: Any]) -> WorkerOptions {
        let rawPluginIDs = (raw["plugins"] as? [String] ?? [])
            + (raw["plugin_ids"] as? [String] ?? [])
        let pluginPacks = rawPluginIDs.compactMap { id -> String? in
            let normalized = id.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !normalized.isEmpty else { return nil }
            return normalized.hasPrefix("plugin:") ? normalized : "plugin:\(normalized)"
        }
        let packs = ((raw["packs"] as? [String]) ?? fallback.packs) + pluginPacks
        return WorkerOptions(
            packs: packs.reduce(into: [String]()) { result, pack in
                if !result.contains(pack) { result.append(pack) }
            },
            tools: (raw["tools"] as? [String]) ?? fallback.tools,
            thinkingEfforts: (raw["thinking_efforts"] as? [String]) ?? fallback.thinkingEfforts,
            shellPolicies: (raw["shell_policies"] as? [String]) ?? fallback.shellPolicies,
            surfaceWritePolicies: (raw["surface_write_policies"] as? [String]) ?? fallback.surfaceWritePolicies,
            defaultSurfaces: (raw["default_surfaces"] as? [String]) ?? fallback.defaultSurfaces,
            browserModes: (raw["browser_modes"] as? [String]) ?? fallback.browserModes,
            iconPresets: (raw["icon_presets"] as? [String]) ?? fallback.iconPresets,
            accentColors: (raw["accent_colors"] as? [String]) ?? fallback.accentColors,
            mcpServers: (raw["mcp_servers"] as? [String]) ?? []
        )
    }

    static func packLabel(_ pack: String) -> String {
        switch pack {
        case "web_research": return "联网调研"
        case "doc_office": return "办公文档"
        case "knowledge_wiki": return "知识库"
        case "dev_ops": return "代码与脚本"
        case "browser_auto": return "浏览器自动化"
        case "macos_office": return "macOS 办公"
        case "media_studio": return "多媒体"
        case "external_skills": return "外部技能"
        default:
            if pack.hasPrefix("plugin:") {
                let pluginId = String(pack.dropFirst("plugin:".count))
                return pluginId.isEmpty ? "插件" : "插件 · \(pluginId)"
            }
            return pack
        }
    }
}

struct WorkerGitDiffFile: Identifiable, Equatable, Sendable {
    let status: String
    let path: String
    let insertions: Int
    let deletions: Int

    var id: String { "\(status):\(path)" }

    static func parse(_ raw: [String: Any]) -> WorkerGitDiffFile? {
        guard let path = raw["path"] as? String, !path.isEmpty else { return nil }
        return WorkerGitDiffFile(
            status: (raw["status"] as? String) ?? "M",
            path: path,
            insertions: (raw["insertions"] as? Int) ?? 0,
            deletions: (raw["deletions"] as? Int) ?? 0
        )
    }
}

struct WorkerGitDiffSummary: Equatable, Sendable {
    let ticketId: String
    let branchName: String
    let hasChanges: Bool
    let totalInsertions: Int
    let totalDeletions: Int
    let files: [WorkerGitDiffFile]

    static func parse(_ raw: [String: Any]?) -> WorkerGitDiffSummary? {
        guard let dict = raw else { return nil }
        let rawFiles = (dict["files"] as? [[String: Any]]) ?? []
        return WorkerGitDiffSummary(
            ticketId: (dict["ticket_id"] as? String) ?? "",
            branchName: (dict["branch_name"] as? String) ?? "",
            hasChanges: (dict["has_changes"] as? Bool) ?? !rawFiles.isEmpty,
            totalInsertions: (dict["total_insertions"] as? Int) ?? 0,
            totalDeletions: (dict["total_deletions"] as? Int) ?? 0,
            files: rawFiles.compactMap(WorkerGitDiffFile.parse)
        )
    }
}

struct WorkerDryRunTraceStep: Identifiable, Equatable, Sendable {
    let step: Int
    let tool: String
    let status: String
    let summary: String
    let elapsedMs: Int

    var id: String { "\(step):\(tool):\(summary)" }

    static func parse(_ raw: [String: Any]) -> WorkerDryRunTraceStep? {
        guard let tool = raw["tool"] as? String else { return nil }
        return WorkerDryRunTraceStep(
            step: (raw["step"] as? Int) ?? 0,
            tool: tool,
            status: (raw["status"] as? String) ?? "ok",
            summary: (raw["summary"] as? String) ?? "",
            elapsedMs: (raw["elapsed_ms"] as? Int) ?? 0
        )
    }
}

struct WorkerDryRunReport: Equatable, Sendable {
    let ok: Bool
    let workerSlug: String
    let dryRunId: String
    let summary: String
    let resolvedTools: [String]
    let toolTrace: [WorkerDryRunTraceStep]
    let verifierPassed: Bool
    let verifierIssues: [String]
    let gitDiff: WorkerGitDiffSummary?
    let isGitBacked: Bool
    let elapsedMs: Int
    let error: String

    var attributedSummary: AttributedString {
        (try? AttributedString(markdown: summary)) ?? AttributedString(summary)
    }

    var elapsedLabel: String {
        if elapsedMs < 1000 { return "\(elapsedMs)ms" }
        return String(format: "%.1fs", Double(elapsedMs) / 1000.0)
    }

    static func parse(_ raw: [String: Any]) -> WorkerDryRunReport {
        let trace = ((raw["tool_trace"] as? [[String: Any]]) ?? [])
            .compactMap(WorkerDryRunTraceStep.parse)
        return WorkerDryRunReport(
            ok: (raw["ok"] as? Bool) ?? false,
            workerSlug: (raw["worker_slug"] as? String) ?? "",
            dryRunId: (raw["dry_run_id"] as? String) ?? "",
            summary: (raw["summary"] as? String) ?? "",
            resolvedTools: (raw["resolved_tools"] as? [String]) ?? [],
            toolTrace: trace,
            verifierPassed: (raw["verifier_passed"] as? Bool) ?? false,
            verifierIssues: (raw["verifier_issues"] as? [String]) ?? [],
            gitDiff: WorkerGitDiffSummary.parse(raw["git_diff"] as? [String: Any]),
            isGitBacked: (raw["is_git_backed"] as? Bool) ?? false,
            elapsedMs: (raw["elapsed_ms"] as? Int) ?? 0,
            error: (raw["error"] as? String) ?? ""
        )
    }
}

struct TaskGitState: Equatable, Sendable {
    let mergedCommit: String
    let revertedCommit: String
    let canRevert: Bool

    static let empty = TaskGitState(mergedCommit: "", revertedCommit: "", canRevert: false)

    static func parse(_ raw: [String: Any]) -> TaskGitState {
        TaskGitState(
            mergedCommit: (raw["merged_commit"] as? String) ?? "",
            revertedCommit: (raw["reverted_commit"] as? String) ?? "",
            canRevert: (raw["can_revert"] as? Bool) ?? false
        )
    }
}

struct TaskMergeResult: Equatable, Sendable {
    let ok: Bool
    let commit: String
    let hasConflict: Bool
    let conflictFiles: [String]
    let message: String
}
