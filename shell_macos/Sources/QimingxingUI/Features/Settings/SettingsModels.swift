import AppKit
import ApplicationServices
import AVFoundation
import ServiceManagement
import Speech
import SwiftUI

enum SettingsSection: String, CaseIterable, Identifiable, Hashable {
    case general = "通用与外观"
    case routing = "模型与路由"
    case voicePrivacy = "语音与隐私"
    case knowledge = "知识与后台"
    case skills = "技能与经验"
    case workerProfiles = "Worker 配置"
    case shortcuts = "快捷键"
    case browser = "浏览器自动化"
    case mcp = "MCP 服务"

    var id: Self { self }
    var title: String { rawValue }

    var iconName: String {
        switch self {
        case .general: return "gearshape"
        case .routing: return "cpu"
        case .voicePrivacy: return "waveform.and.mic"
        case .knowledge: return "books.vertical"
        case .skills: return "square.grid.2x2"
        case .workerProfiles: return "person.crop.rectangle.stack"
        case .shortcuts: return "command"
        case .browser: return "safari"
        case .mcp: return "puzzlepiece.extension"
        }
    }

    var subtitle: String {
        switch self {
        case .general: return "启动、外观与系统权限"
        case .routing: return "服务商池、能力槽位与 System One"
        case .voicePrivacy: return "隐私模式与语音闭环"
        case .knowledge: return "本地 Wiki、后台认知与沙箱隔离"
        case .skills: return "避坑经验、外部技能与定时任务"
        case .workerProfiles: return "运行配置、工具边界与验收条款"
        case .shortcuts: return "全局与壳内快捷键"
        case .browser: return "隔离浏览器与 live 接管"
        case .mcp: return "第三方 MCP Server"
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
        // Gemini 4 Hydrogen is the vendor's default general-purpose model;
        // DeepSeek flash is preferred for cost/latency.
        preference = ["hydrogen", "carbon", "neon", "flash", "pro", "gpt-4o"]
    case .vision:
        preference = ["carbon", "neon", "hydrogen", "flash", "pro", "ocr"]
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

func normalizedSlot(
    _ slot: SlotRouteViewModel,
    kind: RouteSlotKind,
    providers: [ProviderViewModel]
) -> SlotRouteViewModel {
    guard let provider = providers.first(where: { $0.name == slot.provider }) else {
        return SlotRouteViewModel(provider: "", model: "", voice: slot.voice)
    }
    let options = compatibleModels(provider.models, kind: kind)
    if options.contains(slot.model) {
        return slot
    }
    return SlotRouteViewModel(
        provider: provider.name,
        model: preferredDefaultModel(options, kind: kind),
        voice: slot.voice
    )
}
