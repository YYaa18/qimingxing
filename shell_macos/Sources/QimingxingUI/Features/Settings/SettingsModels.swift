import AppKit
import ApplicationServices
import AVFoundation
import ServiceManagement
import Speech
import SwiftUI

enum StepFunReasoningEffort: String, CaseIterable, Identifiable {
    case automatic = ""
    case low
    case medium
    case high
    case xhigh
    case max

    var id: String { rawValue }

    var title: String {
        switch self {
        case .automatic: return "默认"
        case .low: return "低"
        case .medium: return "中"
        case .high: return "高"
        case .xhigh: return "最高"
        case .max: return "Max"
        }
    }

    static func normalized(_ raw: String) -> StepFunReasoningEffort {
        StepFunReasoningEffort(rawValue: raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) ?? .automatic
    }
}

enum SettingsSection: String, CaseIterable, Identifiable, Hashable {
    case general = "通用与外观"
    case routing = "模型与路由"
    case voicePrivacy = "语音与隐私"
    case knowledge = "知识与后台"
    case skills = "技能与经验"
    case shortcuts = "快捷键"
    case browser = "浏览器自动化"
    case mcp = "MCP 服务"
    case connectors = "连接器与自动化"
    case plugins = "插件"
    case experimental = "实验性功能"

    var id: Self { self }
    var title: String { rawValue }

    var iconName: String {
        switch self {
        case .general: return "gearshape"
        case .routing: return "cpu"
        case .voicePrivacy: return "waveform.and.mic"
        case .knowledge: return "books.vertical"
        case .skills: return "square.grid.2x2"
        case .shortcuts: return "command"
        case .browser: return "safari"
        case .mcp: return "puzzlepiece.extension"
        case .connectors: return "bolt.horizontal.circle"
        case .plugins: return "puzzlepiece.extension"
        case .experimental: return "flask"
        }
    }

    /// P1: 5 user-facing top-level preference tabs aligned with DualModeSettingsSpec.
    static let primaryPreferenceTabs: [SettingsSection] = [
        .general, .routing, .shortcuts, .voicePrivacy, .knowledge, .experimental
    ]

    /// Maps secondary/extension sections under the 5th top-level tab ("知识与扩展").
    var primaryPreferenceTab: SettingsSection {
        switch self {
        case .general: return .general
        case .routing: return .routing
        case .shortcuts: return .shortcuts
        case .voicePrivacy: return .voicePrivacy
        case .knowledge, .skills, .browser, .mcp, .connectors, .plugins:
            return .knowledge
        case .experimental: return .experimental
        }
    }

    var isKnowledgeExtensionSubtab: Bool {
        primaryPreferenceTab == .knowledge
    }

    var subtitle: String {
        switch self {
        case .general: return "启动、外观与系统权限"
        case .routing: return "服务商池与模型路由"
        case .voicePrivacy: return "隐私模式与语音播报"
        case .knowledge: return "知识库、技能、浏览器与 MCP 扩展"
        case .plugins: return "本地插件安装、配置、启停与版本回滚"
        case .skills: return "避坑经验、外部技能与定时任务"
        case .shortcuts: return "全局与壳内快捷键"
        case .browser: return "隔离浏览器与实时接管"
        case .mcp: return "第三方 MCP 服务扩展"
        case .connectors: return "连接器目录、事件触发规则与审计日志"
        case .experimental: return "默认关闭的实验性能力"
        }
    }
}

enum RouteSlotKind {
    case chat
    case vision
    case fast
    case asr
    case tts
}

let chatExcludedTokens = [
    "ocr", "asr", "tts", "embedding", "whisper", "transcribe",
    "sensevoice", "cosyvoice", "audio", "image", "live",
    "computer-use", "deep-research", "antigravity", "translate"
]
let audioExcludedTokens = [
    "asr", "tts", "whisper", "transcribe", "sensevoice", "cosyvoice",
    "audio", "embedding", "live"
]
let asrModelTokens = ["asr", "whisper", "transcribe", "sensevoice"]
let ttsModelTokens = ["tts", "speech", "voice", "cosyvoice"]

func modelMatches(_ model: String, anyOf tokens: [String]) -> Bool {
    let lower = model.lowercased()
    return tokens.contains { lower.contains($0) }
}

func isChatCapableModel(_ model: String) -> Bool {
    !modelMatches(model, anyOf: chatExcludedTokens)
}

func compatibleModels(_ models: [String], kind: RouteSlotKind) -> [String] {
    models.filter { model in
        switch kind {
        case .chat, .fast:
            return isChatCapableModel(model)
        case .vision:
            return !modelMatches(model, anyOf: audioExcludedTokens)
        case .asr:
            return modelMatches(model, anyOf: asrModelTokens)
        case .tts:
            return modelMatches(model, anyOf: ttsModelTokens)
        }
    }
}

func modelSortRank(_ model: String) -> Int {
    let lower = model.lowercased()
    if lower.hasPrefix("gemini-") || lower.hasPrefix("gpt-") {
        let prefix = lower.hasPrefix("gemini-") ? "gemini-" : "gpt-"
        let rest = lower.dropFirst(prefix.count)
        let numberPart = rest.prefix { $0.isNumber || $0 == "." }
        let version = Double(numberPart) ?? 0
        var rank = Int((10.0 - version) * 100)
        if rest.contains("carbon") {
            rank += 0
        } else if rest.contains("neon") {
            rank += 1
        } else if rest.contains("hydrogen") {
            rank += 2
        } else if rest.contains("argon") {
            rank += 3
        } else if rest.contains("mini") || rest.contains("flash") {
            rank += 10
        } else {
            rank += 5
        }
        return max(0, rank)
    }
    if lower == "step-router-v1" { return 0 }
    if lower == "step-5-preview" { return 1 }
    if lower == "step-5" { return 2 }
    if lower == "step-3.7-flash" { return 3 }
    if lower.hasPrefix("step-3.5-flash") { return 4 }
    if lower.contains("deepseek-flash") { return 0 }
    if lower.contains("deepseek-v4-pro") { return 1 }
    if lower.hasPrefix("deepseek-") { return 5 }
    return 1000
}

func orderedModels(_ models: [String]) -> [String] {
    models.sorted { lhs, rhs in
        let l = modelSortRank(lhs)
        let r = modelSortRank(rhs)
        if l != r { return l < r }
        return lhs.localizedStandardCompare(rhs) == .orderedAscending
    }
}

func preferredDefaultModel(_ models: [String], kind: RouteSlotKind) -> String {
    guard !models.isEmpty else { return "" }
    let preference: [String]
    switch kind {
    case .chat, .fast:
        // Prefer Step Router V1 on StepFun Step Plan, Gemini 4 Hydrogen, or DeepSeek Flash.
        preference = ["step-router-v1", "hydrogen", "carbon", "neon", "flash", "pro", "gpt-4o"]
    case .vision:
        // Note: step-router-v1 does not support vision; prefer step-3.7-flash for StepFun vision.
        preference = ["step-3.7-flash", "carbon", "neon", "hydrogen", "flash", "pro", "ocr"]
    case .asr:
        preference = ["asr", "whisper", "transcribe", "sensevoice"]
    case .tts:
        preference = ["tts", "speech", "voice", "cosyvoice", "audio"]
    }
    for needle in preference {
        if let match = models.first(where: { $0.lowercased().contains(needle) }) {
            return match
        }
    }
    return models[0]
}

enum FailoverSlotOption: String, CaseIterable, Identifiable {
    case none = ""
    case chat = "chat"
    case fastUtility = "fast_utility"
    case worker = "worker"
    case workerPlanner = "worker_planner"
    case workerCritic = "worker_critic"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .none: return "不启用"
        case .chat: return "对话模型"
        case .fastUtility: return "轻量辅助任务"
        case .worker: return "后台任务执行"
        case .workerPlanner: return "规划模型"
        case .workerCritic: return "复核模型"
        }
    }

    static func choices(excluding selfSlot: String) -> [FailoverSlotOption] {
        let excluded = selfSlot.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return allCases.filter { $0 == .none || $0.rawValue != excluded }
    }
}

func normalizedSlot(
    _ slot: SlotRouteViewModel,
    kind: RouteSlotKind,
    providers: [ProviderViewModel]
) -> SlotRouteViewModel {
    guard let provider = providers.first(where: { $0.name == slot.provider }) else {
        return SlotRouteViewModel(
            provider: "",
            model: "",
            voice: slot.voice,
            fallbackSlots: slot.fallbackSlots
        )
    }
    let options = compatibleModels(provider.models, kind: kind)
    if options.contains(slot.model) {
        return slot
    }
    return SlotRouteViewModel(
        provider: provider.name,
        model: preferredDefaultModel(options, kind: kind),
        voice: slot.voice,
        fallbackSlots: slot.fallbackSlots
    )
}
