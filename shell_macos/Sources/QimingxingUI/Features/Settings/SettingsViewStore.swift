import AppKit
import ApplicationServices
import AVFoundation
import ServiceManagement
import Speech
import SwiftUI

@MainActor
final class SettingsViewStore: ObservableObject {
    @Published var selectedSection: SettingsSection = .general
    @Published var statusMessage: String = ""
    @Published var isSaving: Bool = false
    /// Cross-window deep link: Workspace posts a skill id before opening
    /// Settings; SkillsSettingsPane consumes it after its first list load.
    @Published var pendingSkillFocus: String?

    @Published var earconsEnabled: Bool = true
    @Published var roamEnabled: Bool = true
    @Published var ambientEnabled: Bool = false
    @Published var launchAtLogin: Bool = false

    @Published var providers: [ProviderViewModel] = []
    @Published var chatSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-chat")
    @Published var visionSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-flash")
    @Published var fastSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-chat")
    @Published var workerSlot = SlotRouteViewModel(provider: "", model: "")
    @Published var workerFollowsChat = true
    @Published var plannerSlot = SlotRouteViewModel(provider: "", model: "")
    @Published var plannerFollowsWorker = true
    @Published var criticSlot = SlotRouteViewModel(provider: "", model: "")
    @Published var criticFollowsWorker = true
    @Published var decisionSlot = SlotRouteViewModel(provider: "", model: "")
    @Published var decisionCustomModel = false
    @Published var retryMaxAttempts: Int = 2
    @Published var retryBaseDelaySec: Double = 0.8
    @Published var retryMaxDelaySec: Double = 8.0
    @Published var decisionTimeout: Double = 8
    @Published var watchdogMinConfidence: Double = 0.70
    @Published var recallMinNoul: Double = 0.65
    @Published var criticFastpassNoul: Double = 0.85
    @Published var criticFastpassScore: Double = 4.0
    @Published var imageGenSlot = SlotRouteViewModel(provider: "", model: "")
    @Published var imageGenAuto = true
    @Published var autoResumeTasks = true
    @Published var planEnabled = true
    @Published var criticEnabled = true
    @Published var parallelReadonlyTools = true
    @Published var watchdogEnabled = true

    @Published var wikiEnabled = true
    @Published var wikiAutoCompile = true
    @Published var wikiRootDir = ""
    @Published var wikiReadMinNoul: Double = 0.70
    @Published var wikiWriteMinNoul: Double = 0.75
    @Published var wikiJournalMinNoul: Double = 0.70

    @Published var sandboxEnabled = true
    @Published var sandboxUseSeatbelt = true

    @Published var todayUsage = TodayUsageSnapshot()
    @Published var usageLoading = false
    @Published var asrSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-asr")
    @Published var ttsSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-tts", voice: "stella")
    @Published var privacyMode: String = "meta_only"
    @Published var audioEnabled: Bool = true
    @Published var deepseekThinking: String = "auto"
    @Published var deepseekEffort: String = ""
    @Published var deepseekNativeWeb: Bool = true
    @Published var deepseekSafety: Bool = false
    @Published var deepSeekBalance = DeepSeekBalanceSnapshot()
    @Published var deepSeekBalanceLoading = false
    @Published var geminiThinkingLevel: String = "auto"
    @Published var geminiGoogleSearch: Bool = false
    @Published var geminiURLContext: Bool = false
    @Published var stepfunReasoningEffort: String = ""
    @Published var stepPlanUsage = StepPlanUsageSnapshot()
    @Published var stepPlanUsageLoading = false
    @Published var imageSearchEnabled: Bool = true
    @Published var imageSearchProvider: String = "auto"
    @Published var imageSearchKey: String = ""
    @Published var imageSearchHasKey: Bool = false
    @Published var imageSearchMasked: String = ""
    @Published var pttHotkey: String = ""
    @Published var chatInputHotkey: String = "option+space"
    @Published var cancelHotkey: String = ""
    @Published var settingsHotkey: String = ""
    @Published var insertAtCursorHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.insertAtCursorDefaultsKey) ?? ""
    @Published var dropPocketHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.dropPocketDefaultsKey) ?? ""
    @Published var spatialLassoHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.spatialLassoDefaultsKey) ?? ""
    @Published var workspaceHotkey: String = UserDefaults.standard.string(forKey: ShortcutFormatter.workspaceDefaultsKey) ?? "option+w"
    @Published var cdpEndpoint: String = "http://127.0.0.1:9222"

    @Published var mcpServers: [MCPServerViewModel] = []

    private static func doubleValue(_ raw: Any?) -> Double? {
        if let value = raw as? Double { return value }
        if let value = raw as? Int { return Double(value) }
        if let value = raw as? NSNumber { return value.doubleValue }
        return nil
    }

    private static func intValue(_ raw: Any?) -> Int? {
        if let value = raw as? Int { return value }
        if let value = raw as? Double { return Int(value.rounded()) }
        if let value = raw as? NSNumber { return value.intValue }
        return nil
    }

    private static func stringListValue(_ raw: Any?) -> [String] {
        if let values = raw as? [String] {
            return values.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        }
        if let values = raw as? [Any] {
            return values.compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        }
        return []
    }

    private static func parseModelCapabilities(
        _ raw: [String: [String: Any]]
    ) -> [String: ModelCapabilityViewModel] {
        raw.reduce(into: [:]) { result, entry in
            let value = entry.value
            result[entry.key] = ModelCapabilityViewModel(
                contextWindow: (value["context_window"] as? Int) ?? 0,
                maxOutputTokens: (value["max_output_tokens"] as? Int) ?? 0,
                supportsTools: (value["supports_tools"] as? Bool) ?? true,
                supportsVision: (value["supports_vision"] as? Bool) ?? false,
                supportsCache: (value["supports_cache"] as? Bool) ?? false,
                supportsReasoning: (value["supports_reasoning"] as? Bool) ?? false,
                isPreview: (value["is_preview"] as? Bool) ?? false,
                source: (value["source"] as? String) ?? "manual"
            )
        }
    }

    func reload(brainClient: BrainClient) async {
        if #available(macOS 13.0, *), Bundle.main.bundleURL.pathExtension == "app" {
            launchAtLogin = SMAppService.mainApp.status == .enabled
        }
        if let settings = await brainClient.fetchSettings() {
            if let ui = settings["ui"] as? [String: Any] {
                earconsEnabled = (ui["earcons"] as? Bool) ?? true
                roamEnabled = (ui["roam"] as? Bool) ?? true
                ambientEnabled = (ui["ambient"] as? Bool) ?? false
            }
            if let priv = settings["privacy"] as? [String: Any] {
                privacyMode = (priv["default_mode"] as? String) ?? "meta_only"
            }
            if let audio = settings["audio"] as? [String: Any] {
                audioEnabled = (audio["enabled"] as? Bool) ?? true
            }
            if let ds = settings["deepseek"] as? [String: Any] {
                deepseekThinking = (ds["thinking"] as? String) ?? "auto"
                deepseekEffort = (ds["reasoning_effort"] as? String) ?? ""
                deepseekNativeWeb = (ds["native_web_tools"] as? Bool) ?? true
                deepseekSafety = (ds["safety_check"] as? Bool) ?? false
            }
            if let gem = settings["gemini"] as? [String: Any] {
                geminiThinkingLevel = (gem["thinking_level"] as? String) ?? "auto"
                geminiGoogleSearch = (gem["google_search"] as? Bool) ?? false
                geminiURLContext = (gem["url_context"] as? Bool) ?? false
            }
            if let step = settings["stepfun"] as? [String: Any] {
                stepfunReasoningEffort = StepFunReasoningEffort.normalized(
                    (step["reasoning_effort"] as? String) ?? ""
                ).rawValue
            }
            if let img = settings["image_search"] as? [String: Any] {
                imageSearchEnabled = (img["enabled"] as? Bool) ?? true
                imageSearchProvider = (img["provider"] as? String) ?? "auto"
                imageSearchHasKey = (img["has_key"] as? Bool) ?? false
                imageSearchMasked = (img["key_masked"] as? String) ?? ""
            }
            if let bg = settings["background_tasks"] as? [String: Any] {
                autoResumeTasks = (bg["auto_resume_on_restart"] as? Bool) ?? true
                planEnabled = (bg["plan_enabled"] as? Bool) ?? true
                criticEnabled = (bg["critic_enabled"] as? Bool) ?? true
                parallelReadonlyTools = (bg["parallel_readonly_tools"] as? Bool) ?? true
                watchdogEnabled = (bg["watchdog_enabled"] as? Bool) ?? true
            }
            if let d = settings["decision"] as? [String: Any] {
                decisionTimeout = Self.doubleValue(d["timeout_sec"]) ?? 8
                watchdogMinConfidence = Self.doubleValue(d["watchdog_min_confidence"]) ?? 0.70
                recallMinNoul = Self.doubleValue(d["recall_min_noul"]) ?? 0.65
                criticFastpassNoul = Self.doubleValue(d["critic_fastpass_noul"]) ?? 0.85
                criticFastpassScore = Self.doubleValue(d["critic_fastpass_score"]) ?? 4.0
            }
            if let w = settings["wiki"] as? [String: Any] {
                wikiEnabled = (w["enabled"] as? Bool) ?? true
                wikiAutoCompile = (w["auto_compile_enabled"] as? Bool) ?? true
                wikiRootDir = (w["root_dir"] as? String) ?? ""
                wikiReadMinNoul = Self.doubleValue(w["read_min_noul"]) ?? 0.70
                wikiWriteMinNoul = Self.doubleValue(w["write_min_noul"]) ?? 0.75
                wikiJournalMinNoul = Self.doubleValue(w["journal_min_noul"]) ?? 0.70
            }
            if let sb = settings["python_sandbox"] as? [String: Any] {
                sandboxEnabled = (sb["enabled"] as? Bool) ?? true
                sandboxUseSeatbelt = (sb["use_seatbelt"] as? Bool) ?? true
            }
            if let sc = settings["shortcuts"] as? [String: Any] {
                pttHotkey = (sc["ptt_hotkey"] as? String) ?? pttHotkey
                chatInputHotkey = (sc["chat_input_hotkey"] as? String) ?? chatInputHotkey
                cancelHotkey = (sc["cancel_hotkey"] as? String) ?? cancelHotkey
                settingsHotkey = (sc["settings_hotkey"] as? String) ?? settingsHotkey
            }
            if let provMap = settings["providers"] as? [String: [String: Any]] {
                let builtinOrder = ["deepseek": 0, "stepfun": 1, "gemini": 2, "openai": 3]
                let existingDrafts = Dictionary(
                    uniqueKeysWithValues: providers.compactMap { prov -> (String, String)? in
                        guard !prov.draftApiKey.isEmpty else { return nil }
                        return (prov.name, prov.draftApiKey)
                    }
                )
                providers = provMap.keys.sorted { a, b in
                    let ra = builtinOrder[a] ?? 99
                    let rb = builtinOrder[b] ?? 99
                    return ra == rb ? a < b : ra < rb
                }.compactMap { key -> ProviderViewModel? in
                    guard let p = provMap[key] else { return nil }
                    var prov = ProviderViewModel(
                        name: (p["name"] as? String) ?? key,
                        label: (p["label"] as? String) ?? key,
                        protocolName: (p["protocol"] as? String) ?? "openai_compatible",
                        baseURL: (p["base_url"] as? String) ?? "",
                        authRequired: (p["auth_required"] as? Bool) ?? true,
                        hasKey: (p["has_key"] as? Bool) ?? false,
                        keyMasked: (p["key_masked"] as? String) ?? "",
                        models: (p["models"] as? [String]) ?? [],
                        modelCapabilities: Self.parseModelCapabilities(
                            (p["model_capabilities"] as? [String: [String: Any]]) ?? [:]
                        )
                    )
                    prov.draftApiKey = existingDrafts[prov.name] ?? ""
                    return prov
                }
            }
            if let firstWithModels = providers.first(where: {
                $0.name == "deepseek" && !compatibleModels($0.models, kind: .chat).isEmpty
            }) ?? providers.first(where: {
                !compatibleModels($0.models, kind: .chat).isEmpty
            }), chatSlot.provider.isEmpty {
                chatSlot = SlotRouteViewModel(provider: firstWithModels.name, model: "")
            }
            if let mr = settings["model_routing"] as? [String: Any] {
                if let c = mr["chat"] as? [String: Any] {
                    chatSlot = SlotRouteViewModel(
                        provider: (c["provider"] as? String) ?? "deepseek",
                        model: (c["model"] as? String) ?? "",
                        fallbackSlots: Self.stringListValue(c["fallback_slots"])
                    )
                }
                if let v = mr["vision_ocr"] as? [String: Any] {
                    visionSlot = SlotRouteViewModel(
                        provider: (v["provider"] as? String) ?? "deepseek",
                        model: (v["model"] as? String) ?? "",
                        fallbackSlots: Self.stringListValue(v["fallback_slots"])
                    )
                }
                if let f = mr["fast_utility"] as? [String: Any] {
                    fastSlot = SlotRouteViewModel(
                        provider: (f["provider"] as? String) ?? "deepseek",
                        model: (f["model"] as? String) ?? "",
                        fallbackSlots: Self.stringListValue(f["fallback_slots"])
                    )
                }
                if let w = mr["worker"] as? [String: Any],
                   let wp = w["provider"] as? String, !wp.isEmpty,
                   let wm = w["model"] as? String, !wm.isEmpty {
                    workerSlot = SlotRouteViewModel(
                        provider: wp,
                        model: wm,
                        fallbackSlots: Self.stringListValue(w["fallback_slots"])
                    )
                    workerFollowsChat = false
                } else {
                    workerSlot = SlotRouteViewModel(provider: "", model: "")
                    workerFollowsChat = true
                }
                if let p = mr["worker_planner"] as? [String: Any],
                   let pp = p["provider"] as? String, !pp.isEmpty,
                   let pm = p["model"] as? String, !pm.isEmpty {
                    plannerSlot = SlotRouteViewModel(
                        provider: pp,
                        model: pm,
                        fallbackSlots: Self.stringListValue(p["fallback_slots"])
                    )
                    plannerFollowsWorker = false
                } else {
                    plannerSlot = SlotRouteViewModel(provider: "", model: "")
                    plannerFollowsWorker = true
                }
                if let c = mr["worker_critic"] as? [String: Any],
                   let cp = c["provider"] as? String, !cp.isEmpty,
                   let cm = c["model"] as? String, !cm.isEmpty {
                    criticSlot = SlotRouteViewModel(
                        provider: cp,
                        model: cm,
                        fallbackSlots: Self.stringListValue(c["fallback_slots"])
                    )
                    criticFollowsWorker = false
                } else {
                    criticSlot = SlotRouteViewModel(provider: "", model: "")
                    criticFollowsWorker = true
                }
                if let d = mr["decision"] as? [String: Any],
                   let dp = d["provider"] as? String, !dp.isEmpty,
                   let dm = d["model"] as? String, !dm.isEmpty {
                    decisionSlot = SlotRouteViewModel(
                        provider: dp,
                        model: dm,
                        fallbackSlots: Self.stringListValue(d["fallback_slots"])
                    )
                    decisionCustomModel = true
                } else {
                    decisionSlot = SlotRouteViewModel(provider: "", model: "")
                    decisionCustomModel = false
                }
                if let ig = mr["image_gen"] as? [String: Any],
                   let ip = ig["provider"] as? String, !ip.isEmpty,
                   let im = ig["model"] as? String, !im.isEmpty {
                    imageGenSlot = SlotRouteViewModel(
                        provider: ip,
                        model: im,
                        fallbackSlots: Self.stringListValue(ig["fallback_slots"])
                    )
                    imageGenAuto = false
                } else {
                    imageGenSlot = SlotRouteViewModel(provider: "", model: "")
                    imageGenAuto = true
                }
                if let a = mr["asr"] as? [String: Any] {
                    asrSlot = SlotRouteViewModel(
                        provider: (a["provider"] as? String) ?? "deepseek",
                        model: (a["model"] as? String) ?? "",
                        fallbackSlots: Self.stringListValue(a["fallback_slots"])
                    )
                }
                if let t = mr["tts"] as? [String: Any] {
                    ttsSlot = SlotRouteViewModel(
                        provider: (t["provider"] as? String) ?? "deepseek",
                        model: (t["model"] as? String) ?? "",
                        voice: (t["voice"] as? String) ?? "stella",
                        fallbackSlots: Self.stringListValue(t["fallback_slots"])
                    )
                }
                if let maxAttempts = Self.intValue(mr["retry_max_attempts"]) {
                    retryMaxAttempts = min(5, max(0, maxAttempts))
                }
                if let baseDelay = Self.doubleValue(mr["retry_base_delay_sec"]) {
                    retryBaseDelaySec = min(10.0, max(0.0, baseDelay))
                }
                if let maxDelay = Self.doubleValue(mr["retry_max_delay_sec"]) {
                    retryMaxDelaySec = min(60.0, max(retryBaseDelaySec, maxDelay))
                }
            }
            chatSlot = normalizedSlot(chatSlot, kind: .chat, providers: providers)
            visionSlot = normalizedSlot(visionSlot, kind: .vision, providers: providers)
            fastSlot = normalizedSlot(fastSlot, kind: .fast, providers: providers)
            if !workerFollowsChat {
                workerSlot = normalizedSlot(workerSlot, kind: .fast, providers: providers)
            }
            if !plannerFollowsWorker {
                plannerSlot = normalizedSlot(plannerSlot, kind: .fast, providers: providers)
            }
            if !criticFollowsWorker {
                criticSlot = normalizedSlot(criticSlot, kind: .fast, providers: providers)
            }
            if decisionCustomModel {
                decisionSlot = normalizedSlot(decisionSlot, kind: .fast, providers: providers)
            }
            if !imageGenAuto {
                imageGenSlot = normalizedSlot(imageGenSlot, kind: .chat, providers: providers)
            }
            asrSlot = normalizedSlot(asrSlot, kind: .asr, providers: providers)
            ttsSlot = normalizedSlot(ttsSlot, kind: .tts, providers: providers)
        }
        if let browserStatus = await brainClient.fetchBrowserStatus(),
           let endpoint = browserStatus["cdp_endpoint"] as? String,
           !endpoint.isEmpty {
            cdpEndpoint = endpoint
        }
        mcpServers = await brainClient.fetchMCPServers()
        if let snapshot = await brainClient.fetchTodayUsage() {
            todayUsage = snapshot
        }
    }

    func loadTodayUsage(brainClient: BrainClient) async {
        usageLoading = true
        defer { usageLoading = false }
        if let snapshot = await brainClient.fetchTodayUsage() {
            todayUsage = snapshot
        }
    }

    func loadStepPlanUsage(brainClient: BrainClient) async {
        stepPlanUsageLoading = true
        defer { stepPlanUsageLoading = false }
        if let snapshot = await brainClient.fetchStepPlanUsage() {
            stepPlanUsage = snapshot
        } else {
            stepPlanUsage = StepPlanUsageSnapshot(
                ok: false,
                errorCode: "NETWORK_ERROR",
                message: "无法连接用量服务，请稍后重试"
            )
        }
    }

    func loadDeepSeekBalance(brainClient: BrainClient) async {
        deepSeekBalanceLoading = true
        defer { deepSeekBalanceLoading = false }
        if let snapshot = await brainClient.fetchDeepSeekBalance() {
            deepSeekBalance = snapshot
        } else {
            deepSeekBalance = DeepSeekBalanceSnapshot(
                ok: false,
                errorCode: "NETWORK_ERROR",
                message: "无法连接余额服务，请稍后重试"
            )
        }
    }

    func clearDraftKeys() {
        for index in providers.indices {
            providers[index].draftApiKey = ""
        }
        imageSearchKey = ""
    }
}

struct ProviderFeedback: Equatable {
    var text: String
    var isError: Bool
}

struct RouteModelMenu: View {
    @Binding var selection: String
    let options: [String]
    @State private var isPresented = false

    var body: some View {
        Button {
            isPresented.toggle()
        } label: {
            HStack(spacing: 6) {
                Text(selection.isEmpty ? "选择模型" : selection)
                    .font(.system(size: 12))
                    .foregroundStyle(selection.isEmpty ? QMXTheme.textTertiary : QMXTheme.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 0)
                Image(systemName: "chevron.down")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 7)
            .frame(height: 22)
            .frame(maxWidth: .infinity)
            .background(
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .fill(QMXTheme.surfaceMuted)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("选择模型")
        .accessibilityValue(selection)
        .popover(isPresented: $isPresented, arrowEdge: .top) {
            let listHeight = min(CGFloat(options.count) * 27 + 8, 320)
            ScrollView {
                VStack(alignment: .leading, spacing: 1) {
                    ForEach(options, id: \.self) { model in
                        Button {
                            selection = model
                            isPresented = false
                        } label: {
                            HStack(spacing: 8) {
                                Text(model)
                                    .font(.system(size: 12))
                                    .lineLimit(1)
                                Spacer(minLength: 0)
                                if selection == model {
                                    Image(systemName: "checkmark")
                                        .font(.system(size: 10, weight: .semibold))
                                        .foregroundStyle(QMXTheme.accent)
                                }
                            }
                            .padding(.horizontal, 8)
                            .frame(height: 26)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(4)
            }
            .frame(width: 280, height: listHeight)
        }
    }
}
