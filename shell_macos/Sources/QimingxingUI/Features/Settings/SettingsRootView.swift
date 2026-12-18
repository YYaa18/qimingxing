import AppKit
import ApplicationServices
import AVFoundation
import EventKit
import ServiceManagement
import Speech
import SwiftUI

struct SettingsRootView: View {
    @AppStorage("qmx.answerFontSize") private var answerFontSize: Double = 16
    @AppStorage("qmx.answerMaxLines") private var answerMaxLines: Int = 30
    @AppStorage("qmx.dropPocket.dragShakeEnabled") private var dragShakeEnabled: Bool = false
    @AppStorage(QMXAppearanceMode.defaultsKey) private var appearanceModeRaw: String = QMXAppearanceMode.system.rawValue
    @AppStorage(DesktopActions.inAppToastEnabledKey) private var inAppToastEnabled: Bool = true
    @AppStorage(DesktopActions.nativeNotificationsEnabledKey) private var nativeNotificationsEnabled: Bool = true
    @ObservedObject var store: SettingsViewStore
    @ObservedObject var brainClient: BrainClient
    let supervisor: ProcessSupervisor
    @ObservedObject var desktopActions: DesktopActions
    let onClose: () -> Void
    var previewSkills: SkillsSnapshot? = nil
    var previewScheduledTasks: [ScheduledTaskListItem] = []
    var previewSkillsTab: Int = 0

    @State private var showingCustomProvider = false
    @State private var providerPendingRemoval: String?
    @State private var removedProviderIDs: Set<String> = []
    @State private var providerFeedback: [String: ProviderFeedback] = [:]
    @State private var busyProviders: Set<String> = []
    @State private var autoSaveTask: Task<Void, Never>?
    @State private var lastSyncedFingerprint: String = ""
    @State private var accessibilityGranted = AXIsProcessTrusted()
    @State private var screenRecordingGranted = CGPreflightScreenCaptureAccess()
    @State private var microphoneGranted = PermissionGuideHelper.isGranted(.microphone)
    @State private var speechGranted = PermissionGuideHelper.isGranted(.speechRecognition)
    @State private var calendarsGranted = PermissionGuideHelper.isGranted(.calendars)
    @State private var remindersGranted = PermissionGuideHelper.isGranted(.reminders)
    @State private var diagnosticsCopied = false
    @State private var backupExporting = false
    @State private var backupStatusMessage = ""
    @State private var pluginPreparation: PluginPreparation?
    @State private var isInstallingPlugin = false
    @State private var pluginInstallError = ""
    @State private var pluginRefreshTrigger = 0

    var body: some View {
        // Stitch Screen 18 (Settings.html): Standalone macOS Preferences Window
        // with top titlebar + centered preference tabs + warm archival paper body + 40pt footer
        VStack(spacing: 0) {
            preferencesHeader
            Divider().opacity(0.65)
            detailBody
            Divider().opacity(0.6)
            footer
                .background(QMXTheme.listSurface)
        }
        .frame(minWidth: 760, minHeight: 520)
        .background(QMXTheme.surface)
        .tint(QMXTheme.accent)
        .onAppear {
            refreshSystemPermissionStatuses()
            store.statusMessage = ""
            lastSyncedFingerprint = persistedSettingsFingerprint
            Task {
                await store.loadTodayUsage(brainClient: brainClient)
                await store.loadDeepSeekBalance(brainClient: brainClient)
                await store.loadStepPlanUsage(brainClient: brainClient)
                lastSyncedFingerprint = persistedSettingsFingerprint
            }
        }
        .onChange(of: store.isLoadingSettings) { isLoading in
            if !isLoading {
                lastSyncedFingerprint = persistedSettingsFingerprint
            }
        }
        .onChange(of: persistedSettingsFingerprint) { newValue in
            guard !QMXTheme.isHeadlessDump,
                  !lastSyncedFingerprint.isEmpty,
                  newValue != lastSyncedFingerprint,
                  !store.isLoadingSettings,
                  !store.isSaving
            else { return }
            scheduleAutoSave()
        }
        .onDisappear {
            autoSaveTask?.cancel()
            autoSaveTask = nil
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            refreshSystemPermissionStatuses()
        }
        .sheet(isPresented: $showingCustomProvider) {
            CustomProviderSheet { provider in
                store.providers.append(provider)
                showingCustomProvider = false
                Task { await saveAll() }
            }
        }
        .sheet(item: $pluginPreparation) { preparation in
            if let scan = PluginInstallScan.parse(details: preparation.approvalPayload.mapValues(JSONHelper.stringified)) {
                PluginInstallApprovalView(
                    scan: scan,
                    isBusy: isInstallingPlugin,
                    errorMessage: pluginInstallError
                ) {
                    commitPreparedPlugin(preparation)
                } onCancel: {
                    guard !isInstallingPlugin else { return }
                    pluginPreparation = nil
                    pluginInstallError = ""
                }
            } else {
                QMXPageStateView(
                    style: .error,
                    title: "无法展示安装审批",
                    message: "预检结果缺少必要的信任信息，请刷新后重新安装。",
                    actionTitle: "关闭"
                ) {
                    pluginPreparation = nil
                }
            }
        }
        .alert("移除自定义厂商？", isPresented: removalAlertBinding) {
            Button("移除", role: .destructive) {
                if let pid = providerPendingRemoval {
                    removeCustomProvider(pid)
                }
            }
            Button("取消", role: .cancel) {
                providerPendingRemoval = nil
            }
        } message: {
            Text("会同时清除该厂商的 Key 与关联路由，并立即生效。")
        }
    }

    private func commitPreparedPlugin(_ preparation: PluginPreparation) {
        guard !isInstallingPlugin else { return }
        isInstallingPlugin = true
        pluginInstallError = ""
        Task { @MainActor in
            defer { isInstallingPlugin = false }
            do {
                _ = try await brainClient.commitPluginInstall(preparation)
                pluginPreparation = nil
                pluginRefreshTrigger += 1
            } catch let error as PluginAPIError {
                pluginInstallError = error.isConflict
                    ? "安装状态已变化，请取消审批并重新安装。"
                    : error.message
            } catch {
                pluginInstallError = "插件安装失败，请稍后重试。"
            }
        }
    }

    private var removalAlertBinding: Binding<Bool> {
        Binding(
            get: { providerPendingRemoval != nil },
            set: { if !$0 { providerPendingRemoval = nil } }
        )
    }

    private func removeCustomProvider(_ pid: String) {
        store.providers.removeAll { $0.name == pid }
        removedProviderIDs.insert(pid)
        if store.chatSlot.provider == pid { store.chatSlot = SlotRouteViewModel(provider: "", model: "") }
        if store.visionSlot.provider == pid { store.visionSlot = SlotRouteViewModel(provider: "", model: "") }
        if store.fastSlot.provider == pid { store.fastSlot = SlotRouteViewModel(provider: "", model: "") }
        if store.workerSlot.provider == pid { store.workerSlot = SlotRouteViewModel(provider: "", model: "") }
        if store.plannerSlot.provider == pid { store.plannerSlot = SlotRouteViewModel(provider: "", model: "") }
        if store.criticSlot.provider == pid { store.criticSlot = SlotRouteViewModel(provider: "", model: "") }
        if store.decisionSlot.provider == pid {
            store.decisionSlot = SlotRouteViewModel(provider: "", model: "")
            store.decisionCustomModel = false
        }
        if store.imageGenSlot.provider == pid {
            store.imageGenSlot = SlotRouteViewModel(provider: "", model: "")
            store.imageGenAuto = true
        }
        if store.asrSlot.provider == pid { store.asrSlot = SlotRouteViewModel(provider: "", model: "") }
        if store.ttsSlot.provider == pid { store.ttsSlot = SlotRouteViewModel(provider: "", model: "", voice: "stella") }
        providerPendingRemoval = nil
        scheduleAutoSave(delayMs: 120)
    }

    private var persistedSettingsFingerprint: String {
        let providerPart = store.providers.map { p in
            let caps = p.modelCapabilities.keys.sorted().map { k -> String in
                let c = p.modelCapabilities[k]
                return "\(k):\(c?.contextWindow ?? 0):\(c?.supportsVision ?? false):\(c?.supportsReasoning ?? false)"
            }.joined(separator: ",")
            return "\(p.name)|\(p.baseURL)|\(p.draftApiKey)|\(p.models.count)|\(caps)"
        }.joined(separator: ";")
        let removedPart = removedProviderIDs.sorted().joined(separator: ",")
        return [
            providerPart,
            removedPart,
            "\(store.earconsEnabled)|\(store.roamEnabled)|\(store.ambientEnabled)|\(store.privacyMode)|\(store.audioEnabled)",
            "\(store.deepseekThinking)|\(store.deepseekEffort)|\(store.deepseekNativeWeb)|\(store.deepseekSafety)",
            "\(store.geminiThinkingLevel)|\(store.geminiGoogleSearch)|\(store.geminiURLContext)",
            store.stepfunReasoningEffort,
            "\(store.imageSearchEnabled)|\(store.imageSearchProvider)|\(store.imageSearchKey)",
            "\(store.chatSlot.provider)/\(store.chatSlot.model)/\(store.chatSlot.fallbackSlots.joined(separator: ","))|\(store.visionSlot.provider)/\(store.visionSlot.model)|\(store.fastSlot.provider)/\(store.fastSlot.model)/\(store.fastSlot.fallbackSlots.joined(separator: ","))",
            "\(store.workerFollowsChat)|\(store.workerSlot.provider)/\(store.workerSlot.model)/\(store.workerSlot.fallbackSlots.joined(separator: ","))|\(store.plannerFollowsWorker)|\(store.plannerSlot.provider)/\(store.plannerSlot.model)|\(store.criticFollowsWorker)|\(store.criticSlot.provider)/\(store.criticSlot.model)",
            "\(store.retryMaxAttempts)|\(store.retryBaseDelaySec)|\(store.retryMaxDelaySec)",
            "\(store.decisionCustomModel)|\(store.decisionSlot.provider)/\(store.decisionSlot.model)|\(store.decisionTimeout)|\(store.watchdogMinConfidence)|\(store.recallMinNoul)|\(store.criticFastpassNoul)|\(store.criticFastpassScore)",
            "\(store.imageGenAuto)|\(store.imageGenSlot.provider)/\(store.imageGenSlot.model)|\(store.asrSlot.provider)/\(store.asrSlot.model)|\(store.ttsSlot.provider)/\(store.ttsSlot.model)/\(store.ttsSlot.voice)",
            "\(store.autoResumeTasks)|\(store.planEnabled)|\(store.criticEnabled)|\(store.parallelReadonlyTools)|\(store.watchdogEnabled)|\(store.leanHarnessEnabled)",
            "\(store.wikiEnabled)|\(store.wikiAutoCompile)|\(store.wikiRootDir)|\(store.wikiReadMinNoul)|\(store.wikiWriteMinNoul)|\(store.wikiJournalMinNoul)",
            "\(store.sandboxEnabled)|\(store.sandboxUseSeatbelt)|\(store.cdpEndpoint)",
            "\(store.pttHotkey)|\(store.chatInputHotkey)|\(store.cancelHotkey)|\(store.settingsHotkey)|\(store.insertAtCursorHotkey)|\(store.dropPocketHotkey)|\(store.spatialLassoHotkey)|\(store.workspaceHotkey)"
        ].joined(separator: "#")
    }

    private func scheduleAutoSave(delayMs: UInt64 = 600) {
        autoSaveTask?.cancel()
        autoSaveTask = Task { @MainActor in
            try? await Task.sleep(nanoseconds: delayMs * 1_000_000)
            guard !Task.isCancelled else { return }
            await saveAll()
        }
    }

    private static let extensionSubtabs: [(label: String, section: SettingsSection)] = [
        ("知识与后台", .knowledge),
        ("技能与定时", .skills),
        ("连接器与自动化", .connectors),
        ("插件", .plugins),
        ("浏览器", .browser),
        ("MCP 扩展", .mcp),
    ]

    private func shortTabTitle(for section: SettingsSection) -> String {
        switch section {
        case .general: return "通用"
        case .routing: return "模型与服务"
        case .shortcuts: return "快捷键"
        case .voicePrivacy: return "语音与隐私"
        case .knowledge, .skills, .connectors, .plugins, .browser, .mcp: return "知识与扩展"
        case .experimental: return "实验性"
        }
    }

    private var preferencesHeader: some View {
        VStack(spacing: 10) {
            // Top macOS Titlebar Row (traffic-light clearance on left, centered title)
            HStack(spacing: 6) {
                MorningStarMark(size: 16, color: QMXTheme.textPrimary)
                Text("启明星设置")
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
            }
            .frame(maxWidth: .infinity, alignment: .center)
            .padding(.horizontal, 20)
            .padding(.top, 12)

            // Centered 5-Tab macOS Preference Bar (Herdr Graphite / Crisp Paper)
            HStack(spacing: 4) {
                ForEach(SettingsSection.primaryPreferenceTabs) { section in
                    preferenceTabButton(section)
                }
            }
            .padding(.horizontal, 16)
            .frame(maxWidth: .infinity, alignment: .center)
            .padding(.bottom, store.selectedSection.isKnowledgeExtensionSubtab ? 6 : 10)

            if store.selectedSection.isKnowledgeExtensionSubtab {
                HStack(spacing: 4) {
                    ForEach(Self.extensionSubtabs, id: \.section) { item in
                        let active = store.selectedSection == item.section
                        Button {
                            store.selectedSection = item.section
                        } label: {
                            Text(item.label)
                                .font(.system(size: 11.5, weight: active ? .medium : .regular))
                                .foregroundStyle(active ? QMXTheme.accent : QMXTheme.textSecondary)
                                .padding(.horizontal, 10)
                                .frame(height: 24)
                                .background(
                                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                                        .fill(active ? QMXTheme.accentSoft : .clear)
                                )
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.bottom, 8)
            }
        }
        .background(QMXTheme.window)
    }

    private func preferenceTabButton(_ section: SettingsSection) -> some View {
        let selected = store.selectedSection.primaryPreferenceTab == section
        return Button {
            if section == .knowledge && store.selectedSection.isKnowledgeExtensionSubtab {
                return
            }
            store.selectedSection = section
        } label: {
            HStack(spacing: 5) {
                Image(systemName: section.iconName)
                    .font(.system(size: 11.5, weight: .regular))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textTertiary)
                Text(shortTabTitle(for: section))
                    .font(.system(size: 12, weight: selected ? .medium : .regular))
                    .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
            }
            .padding(.horizontal, 12)
            .frame(height: 28)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surface : .clear)
                    .shadow(color: selected ? Color.black.opacity(0.04) : .clear, radius: 1.5, y: 0.5)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.75)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(section.subtitle)
    }

    @ViewBuilder
    private var detailBody: some View {
        switch store.selectedSection {
        case .general, .knowledge, .voicePrivacy, .shortcuts, .mcp, .connectors, .plugins, .routing, .browser, .experimental:
            ScrollView {
                VStack(alignment: .leading, spacing: 28) {
                    switch store.selectedSection {
                    case .general: generalEditorialPane
                    case .knowledge: knowledgeEditorialPane
                    case .voicePrivacy: voicePrivacyEditorialPane
                    case .shortcuts: shortcutsEditorialPane
                    case .mcp: mcpEditorialPane
                    case .connectors: ConnectorsSettingsPane(brainClient: brainClient)
                    case .plugins:
                        PluginsSettingsPane(
                            brainClient: brainClient,
                            onCommitInstall: { preparation in
                                pluginInstallError = ""
                                pluginPreparation = preparation
                            },
                            refreshTrigger: pluginRefreshTrigger,
                            externalSection: $store.selectedPluginsSection
                        )
                    case .routing: routingPane
                    case .browser: BrowserSettingsPane(brainClient: brainClient, store: store)
                    case .experimental: experimentalPane
                    default: EmptyView()
                    }
                }
                .padding(.horizontal, 32)
                .padding(.top, 26)
                .padding(.bottom, 44)
                .frame(maxWidth: 780, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .scrollIndicators(.hidden)
            .background(QMXTheme.surface)

        case .skills:
            SkillsSettingsPane(
                brainClient: brainClient,
                previewSnapshot: previewSkills,
                previewTasks: previewScheduledTasks,
                previewTab: previewSkillsTab,
                focusSkillID: $store.pendingSkillFocus
            )
            .frame(maxWidth: 820)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(QMXTheme.surface)

        }
    }

    private var footer: some View {
        HStack(spacing: 12) {
            Text("启明星 macOS v\(supervisor.appVersion) · 本地优先")
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
                .lineLimit(1)

            Spacer()

            if store.isSaving {
                HStack(spacing: 6) {
                    ProgressView().scaleEffect(0.55)
                    Text("正在保存更改…")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
            } else if !store.statusMessage.isEmpty {
                let isError = store.statusMessage.contains("失败") || store.statusMessage.contains("请先切换")
                HStack(spacing: 5) {
                    Image(systemName: isError ? "exclamationmark.circle.fill" : "checkmark.circle.fill")
                        .font(QMXTypography.caption)
                        .foregroundStyle(isError ? QMXTheme.danger : QMXTheme.success)
                    Text(store.statusMessage)
                        .font(QMXTypography.caption)
                        .foregroundStyle(isError ? QMXTheme.danger : QMXTheme.textSecondary)
                        .lineLimit(1)
                }
            } else if !lastSyncedFingerprint.isEmpty && persistedSettingsFingerprint != lastSyncedFingerprint {
                Text("有未保存的更改，即将自动保存…")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.warning)
                    .lineLimit(1)
            } else {
                Text(
                    store.selectedSection == .routing
                        ? "API Key 由 macOS 钥匙串托管 · 不以明文存入数据库"
                        : "修改设置后会自动保存并热生效"
                )
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
                .lineLimit(1)
            }
        }
        .padding(.horizontal, 24)
        .frame(height: 40)
    }

    // MARK: - Editorial Settings Helpers (Stitch Screen 18)

    private func editorialSection<Content: View>(
        _ title: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title)
                .font(.system(size: 18.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)
            VStack(alignment: .leading, spacing: 0) {
                Divider().opacity(0.65)
                content()
                Divider().opacity(0.65)
            }
        }
    }

    private func editorialRow<Control: View>(
        title: String,
        subtitle: String? = nil,
        @ViewBuilder control: () -> Control
    ) -> some View {
        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.system(size: 14.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 12)
            control()
        }
        .padding(.vertical, 13)
    }

    private func flatSegmentedPicker<T: Hashable>(
        selection: Binding<T>,
        options: [(label: String, value: T)]
    ) -> some View {
        HStack(spacing: 2) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                let isSelected = selection.wrappedValue == option.value
                Button {
                    selection.wrappedValue = option.value
                } label: {
                    Text(option.label)
                        .font(.system(size: 12, weight: isSelected ? .medium : .regular))
                        .foregroundStyle(isSelected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        .padding(.horizontal, 12)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .fill(isSelected ? QMXTheme.surface : .clear)
                                .shadow(color: isSelected ? Color.black.opacity(0.06) : .clear, radius: 1.5, y: 0.5)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 5, style: .continuous)
                                .strokeBorder(isSelected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.75)
                        )
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .padding(3)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
        )
    }

    // MARK: - Panes

    private var experimentalPane: some View {
        editorialSection("后台 Agent 实验") {
            editorialRow(
                title: "精简后台 Agent（Lean Harness）",
                subtitle: "减少默认工具与自动技能注入，用更少步骤完成文档、代码和浏览器任务"
            ) {
                Toggle("", isOn: $store.leanHarnessEnabled)
                    .labelsHidden()
                    .toggleStyle(.switch)
            }
            Divider().opacity(0.55)
            Text("默认关闭，仍在验证。仅对符合条件的后台任务生效；不改变前台对话、安全审批、固定技能与知识类任务。关闭后新任务立即恢复原有策略。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.vertical, 12)
        }
    }

    private var generalEditorialPane: some View {
        Group {
            editorialSection("运行与外观") {
                editorialRow(
                    title: "外观主题",
                    subtitle: "浅色为纸张白，深色为炭黑，或跟随系统自动切换"
                ) {
                    flatSegmentedPicker(
                        selection: $appearanceModeRaw,
                        options: QMXAppearanceMode.allCases.map { ($0.label, $0.rawValue) }
                    )
                    .onChange(of: appearanceModeRaw) { newValue in
                        QMXAppearanceMode.apply(QMXAppearanceMode(rawValue: newValue) ?? .system)
                    }
                }
                Divider().opacity(0.55)

                editorialRow(
                    title: "开机自动启动启明星",
                    subtitle: "登录 macOS 时静默驻留菜单栏，随时 ⌥Space 唤起"
                ) {
                    Toggle("", isOn: $store.launchAtLogin)
                        .labelsHidden()
                        .toggleStyle(.switch)
                        .onChange(of: store.launchAtLogin) { enabled in
                            if #available(macOS 13.0, *), Bundle.main.bundleURL.pathExtension == "app" {
                                if enabled {
                                    try? SMAppService.mainApp.register()
                                } else {
                                    try? SMAppService.mainApp.unregister()
                                }
                            }
                        }
                }
                Divider().opacity(0.55)

                editorialRow(
                    title: "状态提示音",
                    subtitle: "语音收音、任务完成等关键节点播放轻提示音"
                ) {
                    Toggle("", isOn: $store.earconsEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)

                editorialRow(
                    title: "拖拽文件时晃动鼠标唤出暂存袋",
                    subtitle: "在访达中拖起文件并左右快速晃动鼠标，将在屏边弹出文件暂存袋"
                ) {
                    Toggle("", isOn: $dragShakeEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                        .onChange(of: dragShakeEnabled) { enabled in
                            NotificationCenter.default.post(name: .qmxDragShakeSettingChanged, object: enabled)
                        }
                }
            }

            editorialSection("回答显示") {
                editorialRow(title: "回答字体大小") {
                    flatSegmentedPicker(
                        selection: $answerFontSize,
                        options: [
                            ("小 · 14", 14.0),
                            ("标准 · 16", 16.0),
                            ("大 · 18", 18.0),
                            ("特大 · 20", 20.0),
                        ]
                    )
                }
                Divider().opacity(0.55)

                HStack {
                    Text("启明星支持 Markdown 排版、行内代码与表格速览。")
                        .font(.system(size: answerFontSize))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Spacer()
                }
                .padding(.vertical, 12)
                Divider().opacity(0.55)

                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("回答超过 \(answerMaxLines) 行后固定高度")
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                        Spacer()
                        Text("滚动查看")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    Slider(
                        value: Binding(
                            get: { Double(answerMaxLines) },
                            set: { answerMaxLines = Int($0.rounded()) }
                        ),
                        in: 5...80
                    )
                }
                .padding(.vertical, 12)
            }

            editorialSection("通知与提示") {
                editorialRow(title: "显示应用内提示弹窗") {
                    Toggle("", isOn: $inAppToastEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)

                editorialRow(
                    title: "同步推送 macOS 原生系统通知",
                    subtitle: "通过通知中心横幅推送结果与权限提醒，点击「查看结果」可回到启明星"
                ) {
                    Toggle("", isOn: $nativeNotificationsEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)

                editorialRow(
                    title: "macOS 通知权限",
                    subtitle: desktopActions.notificationAuthState.displayLabel
                ) {
                    HStack(spacing: 8) {
                        Button("测试通知") {
                            TaskToastController.shared.show(
                                title: "已原位替换",
                                message: "内容已写回目标应用选区 · 通知样式与系统横幅测试",
                                style: .success,
                                actionTitle: "查看结果",
                                route: .quickEntry,
                                mirrorToSystem: true
                            ) {
                                NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                            }
                        }
                        .buttonStyle(.qmxSecondary)

                        if desktopActions.notificationAuthState == .notDetermined {
                            Button("请求权限") {
                                desktopActions.requestNotificationAuthorization()
                            }
                            .buttonStyle(.qmxProminent)
                        } else {
                            Button("通知设置") {
                                desktopActions.openSystemNotificationSettings()
                            }
                            .buttonStyle(.qmxSecondary)
                        }
                    }
                }
            }

            editorialSection("系统权限与日志") {
                HStack(spacing: 14) {
                    DraggableAppBundleIcon(size: 40)
                        .frame(width: 40, height: 40)
                        .padding(5)
                        .background(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .fill(QMXTheme.listSurface)
                                .allowsHitTesting(false)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .strokeBorder(QMXTheme.accent.opacity(0.45), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                                .allowsHitTesting(false)
                        )

                    VStack(alignment: .leading, spacing: 3) {
                        Text("拖放「启明星」图标到系统设置即可授权")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text("按住左侧应用图标拖入系统设置，或点击下方「拖放授权」打开引导")
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textSecondary)
                    }
                    Spacer()
                    Button("刷新") {
                        refreshSystemPermissionStatuses()
                    }
                    .buttonStyle(.qmxSecondary)
                }
                .padding(.vertical, 12)
                Divider().opacity(0.55)

                permissionStatusRow(
                    title: "辅助功能（原位替换 / 划词）",
                    granted: accessibilityGranted,
                    actionTitle: accessibilityGranted ? "已就绪" : "拖放授权"
                ) {
                    PermissionGuideController.shared.show(for: .accessibility, openSettings: true)
                }
                .padding(.vertical, 10)
                Divider().opacity(0.55)

                permissionStatusRow(
                    title: "屏幕录制（圈选看屏 / 截屏）",
                    granted: screenRecordingGranted,
                    actionTitle: screenRecordingGranted ? "已就绪" : "拖放授权"
                ) {
                    PermissionGuideController.shared.show(for: .screenRecording, openSettings: true)
                }
                .padding(.vertical, 10)
                Divider().opacity(0.55)

                permissionStatusRow(
                    title: "麦克风与语音识别",
                    granted: microphoneGranted && speechGranted,
                    actionTitle: (microphoneGranted && speechGranted) ? "已就绪" : "请求授权"
                ) {
                    Task { @MainActor in
                        var micOK = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
                        if !micOK, AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                            micOK = await AVCaptureDevice.requestAccess(for: .audio)
                        }
                        var speechOK = SFSpeechRecognizer.authorizationStatus() == .authorized
                        if !speechOK, SFSpeechRecognizer.authorizationStatus() == .notDetermined {
                            let status = await withCheckedContinuation { continuation in
                                SFSpeechRecognizer.requestAuthorization { authStatus in
                                    continuation.resume(returning: authStatus)
                                }
                            }
                            speechOK = (status == .authorized)
                        }
                        refreshSystemPermissionStatuses()
                        if !(micOK && speechOK) {
                            PermissionGuideHelper.openSystemSettings(for: micOK ? .speechRecognition : .microphone)
                        }
                    }
                }
                .padding(.vertical, 10)
                Divider().opacity(0.55)

                permissionStatusRow(
                    title: "日历与提醒事项",
                    granted: calendarsGranted && remindersGranted,
                    actionTitle: (calendarsGranted && remindersGranted) ? "已就绪" : "预授权"
                ) {
                    Task { @MainActor in
                        let store = EKEventStore()
                        var calOK = PermissionGuideHelper.isGranted(.calendars)
                        if !calOK, EKEventStore.authorizationStatus(for: .event) == .notDetermined {
                            if #available(macOS 14.0, *) {
                                calOK = (try? await store.requestFullAccessToEvents()) ?? false
                            } else {
                                calOK = (try? await withCheckedThrowingContinuation { (cont: CheckedContinuation<Bool, Error>) in
                                    store.requestAccess(to: .event) { granted, err in
                                        if let err { cont.resume(throwing: err) } else { cont.resume(returning: granted) }
                                    }
                                }) ?? false
                            }
                            if calOK { store.reset() }
                        }
                        var remOK = PermissionGuideHelper.isGranted(.reminders)
                        if !remOK, EKEventStore.authorizationStatus(for: .reminder) == .notDetermined {
                            if #available(macOS 14.0, *) {
                                remOK = (try? await store.requestFullAccessToReminders()) ?? false
                            } else {
                                remOK = (try? await withCheckedThrowingContinuation { (cont: CheckedContinuation<Bool, Error>) in
                                    store.requestAccess(to: .reminder) { granted, err in
                                        if let err { cont.resume(throwing: err) } else { cont.resume(returning: granted) }
                                    }
                                }) ?? false
                            }
                            if remOK { store.reset() }
                        }
                        refreshSystemPermissionStatuses()
                        if !(calOK && remOK) {
                            PermissionGuideHelper.openSystemSettings(for: calOK ? .reminders : .calendars)
                        }
                    }
                }
                .padding(.vertical, 10)
                Divider().opacity(0.55)

                editorialRow(title: "新手引导", subtitle: "重新查看 60 秒快速上手与模型配置引导") {
                    Button("打开引导…") {
                        NotificationCenter.default.post(name: .qmxOpenOnboarding, object: nil)
                    }
                    .buttonStyle(.qmxSecondary)
                }
                Divider().opacity(0.55)

                editorialRow(
                    title: "运行日志与问题诊断",
                    subtitle: "一键复制已隐藏隐私信息的诊断信息，方便反馈问题"
                ) {
                    HStack(spacing: 8) {
                        Button(diagnosticsCopied ? "已复制诊断 ✓" : "复制诊断信息") {
                            let activeLabel = brainClient.profiles.first(where: { $0.name == brainClient.activeProfile })?.label
                                ?? brainClient.activeProfile
                            let modeLabel = (QMXAppearanceMode(rawValue: appearanceModeRaw) ?? .system).label
                            DiagnosticsExporter.copyToPasteboard(
                                appVersion: supervisor.appVersion,
                                connectionStatus: "\(brainClient.phase)",
                                sensesConnected: brainClient.sensesConnected,
                                activeProfileLabel: activeLabel,
                                privacyMode: brainClient.privacyMode,
                                appearanceMode: modeLabel,
                                permissions: [
                                    ("辅助功能", accessibilityGranted),
                                    ("屏幕录制", screenRecordingGranted),
                                    ("麦克风", microphoneGranted),
                                    ("语音识别", speechGranted),
                                    ("日历", calendarsGranted),
                                    ("提醒事项", remindersGranted),
                                ]
                            )
                            diagnosticsCopied = true
                            DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) {
                                diagnosticsCopied = false
                            }
                        }
                        .buttonStyle(.qmxSecondary)

                        Button("打开日志目录") {
                            desktopActions.openLogsDirectory()
                        }
                        .buttonStyle(.qmxSecondary)
                    }
                }
            }
        }
    }

    private func refreshSystemPermissionStatuses() {
        accessibilityGranted = PermissionGuideHelper.isGranted(.accessibility)
        screenRecordingGranted = PermissionGuideHelper.isGranted(.screenRecording)
        microphoneGranted = PermissionGuideHelper.isGranted(.microphone)
        speechGranted = PermissionGuideHelper.isGranted(.speechRecognition)
        calendarsGranted = PermissionGuideHelper.isGranted(.calendars)
        remindersGranted = PermissionGuideHelper.isGranted(.reminders)
    }

    private func permissionStatusRow(
        title: String,
        granted: Bool,
        actionTitle: String,
        action: @escaping () -> Void
    ) -> some View {
        HStack(spacing: 8) {
            StatusDot(color: granted ? QMXTheme.success : QMXTheme.warning, size: 7)
            Text(title)
                .font(.system(size: 13))
            Spacer()
            Text(granted ? "已授权" : "未授权")
                .font(.system(size: 11))
                .foregroundStyle(granted ? QMXTheme.success : QMXTheme.textTertiary)
            if granted {
                Button(actionTitle, action: action)
                    .buttonStyle(.qmxSecondary)
            } else {
                Button(actionTitle, action: action)
                    .buttonStyle(.qmxProminent)
            }
        }
        .frame(minHeight: 38)
    }

    private var knowledgeEditorialPane: some View {
        Group {
            editorialSection("本地知识库") {
                editorialRow(
                    title: "启用本地知识库",
                    subtitle: "资料以本地文件保存，私密页面不会被 AI 自动读取"
                ) {
                    Toggle("", isOn: $store.wikiEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)
                editorialRow(
                    title: "后台任务完成后自动整理主题页与日记",
                    subtitle: "自动整理每日摘要、关联主题与任务报告"
                ) {
                    Toggle("", isOn: $store.wikiAutoCompile)
                        .labelsHidden()
                        .toggleStyle(.switch)
                        .disabled(!store.wikiEnabled)
                }
                Divider().opacity(0.55)
                editorialRow(
                    title: "知识库主数据目录",
                    subtitle: store.wikiRootDir.isEmpty ? "默认（应用支持目录）" : store.wikiRootDir
                ) {
                    HStack(spacing: 8) {
                        Button("更改目录…") {
                            chooseWikiDirectory()
                        }
                        .buttonStyle(.qmxSecondary)
                        .disabled(!store.wikiEnabled)
                        Button("在访达中打开") {
                            openWikiDirectory()
                        }
                        .buttonStyle(.qmxSecondary)
                        .disabled(store.wikiRootDir.isEmpty)
                    }
                }
                Divider().opacity(0.55)
                editorialRow(
                    title: "一键导出本地知识库备份",
                    subtitle: backupStatusMessage.isEmpty
                        ? "打包全部文档、智能表与附件为 .zip（自动排除回收站与 API 密钥）"
                        : backupStatusMessage
                ) {
                    Button(backupExporting ? "正在打包…" : "导出备份 (.zip)…") {
                        Task { @MainActor in await exportWorkspaceBackup() }
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(backupExporting || !store.wikiEnabled)
                }
            }

            editorialSection("后台任务与数据分析环境") {
                editorialRow(
                    title: "重启后自动恢复中断的后台任务",
                    subtitle: "中断的任务会自动从断点继续；涉及修改文件的步骤仍会先征得你的同意"
                ) {
                    Toggle("", isOn: $store.autoResumeTasks)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)
                editorialRow(
                    title: "启用本地数据分析环境",
                    subtitle: "在受限安全环境中运行分析脚本，默认禁止越界访问"
                ) {
                    Toggle("", isOn: $store.sandboxEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)
                DisclosureGroup("高级引擎与底层参数") {
                    VStack(alignment: .leading, spacing: 0) {
                        editorialRow(
                            title: "任务执行前自动规划",
                            subtitle: "先产出可核对的步骤计划，执行中允许按证据显式重规划"
                        ) {
                            Toggle("", isOn: $store.planEnabled)
                                .labelsHidden()
                                .toggleStyle(.switch)
                        }
                        Divider().opacity(0.55)
                        editorialRow(
                            title: "交付前自动复核",
                            subtitle: "执行确定性检查与独立验收，不通过时自动触发有限返工"
                        ) {
                            Toggle("", isOn: $store.criticEnabled)
                                .labelsHidden()
                                .toggleStyle(.switch)
                        }
                        Divider().opacity(0.55)
                        editorialRow(
                            title: "只读工具并行提速",
                            subtitle: "同一批只读工具并行执行，写操作仍串行保持有序回写"
                        ) {
                            Toggle("", isOn: $store.parallelReadonlyTools)
                                .labelsHidden()
                                .toggleStyle(.switch)
                        }
                        Divider().opacity(0.55)
                        editorialRow(
                            title: "启用长任务停滞检测",
                            subtitle: "长时间无进展时自动判断继续、重规划或中止"
                        ) {
                            Toggle("", isOn: $store.watchdogEnabled)
                                .labelsHidden()
                                .toggleStyle(.switch)
                        }
                        Divider().opacity(0.55)
                        editorialRow(
                            title: "强制安全隔离运行",
                            subtitle: "开启后禁止联网与越界读取；若安全环境不可用则直接拦截"
                        ) {
                            Toggle("", isOn: $store.sandboxUseSeatbelt)
                                .labelsHidden()
                                .toggleStyle(.switch)
                                .disabled(!store.sandboxEnabled)
                        }
                        Divider().opacity(0.55)
                        VStack(spacing: 8) {
                            settingThresholdRow(
                                "资料联想严格度",
                                value: $store.wikiReadMinNoul,
                                range: 0.30...1.0,
                                step: 0.05,
                                format: "%.2f"
                            )
                            settingThresholdRow(
                                "自动整理门槛",
                                value: $store.wikiWriteMinNoul,
                                range: 0.30...1.0,
                                step: 0.05,
                                format: "%.2f"
                            )
                            settingThresholdRow(
                                "日记记录门槛",
                                value: $store.wikiJournalMinNoul,
                                range: 0.30...1.0,
                                step: 0.05,
                                format: "%.2f"
                            )
                        }
                        .padding(.top, 10)
                        .disabled(!store.wikiEnabled)
                    }
                    .padding(.top, 6)
                }
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(QMXTheme.textSecondary)
                .padding(.vertical, 12)
            }

            editorialSection("今日用量概览") {
                todayUsageCard
                    .padding(.vertical, 12)
            }
        }
    }

    private var todayUsageCard: some View {
        HStack(spacing: 14) {
            usageMetric(
                title: "今日调用",
                value: "\(store.todayUsage.calls)",
                unit: "次"
            )
            Divider().frame(height: 22)
            usageMetric(
                title: "今日费用",
                value: String(format: "¥%.2f", store.todayUsage.totalCostCny),
                unit: ""
            )
            Divider().frame(height: 22)
            usageMetric(
                title: "缓存节省率",
                value: String(format: "%.0f%%", store.todayUsage.cacheHitRate * 100),
                unit: ""
            )
            Spacer(minLength: 0)
            Button {
                Task { await store.loadTodayUsage(brainClient: brainClient) }
            } label: {
                if store.usageLoading {
                    ProgressView().controlSize(.mini)
                } else {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 12, weight: .semibold))
                }
            }
            .buttonStyle(.qmxIcon)
            .disabled(store.usageLoading)
            .help("刷新今日用量")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(QMXTheme.surfaceRaised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }

    private func usageMetric(title: String, value: String, unit: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textTertiary)
            HStack(spacing: 2) {
                Text(value)
                    .font(.system(size: 13.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .monospacedDigit()
                if !unit.isEmpty {
                    Text(unit)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
        }
    }

    private func chooseWikiDirectory() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.prompt = "选择知识库目录"
        if !store.wikiRootDir.isEmpty {
            panel.directoryURL = URL(
                fileURLWithPath: (store.wikiRootDir as NSString).expandingTildeInPath
            )
        }
        if panel.runModal() == .OK, let url = panel.url {
            store.wikiRootDir = url.path
        }
    }

    private func openWikiDirectory() {
        let expanded = (store.wikiRootDir as NSString).expandingTildeInPath
        guard !expanded.isEmpty else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: expanded))
    }

    @MainActor
    private func exportWorkspaceBackup() async {
        backupExporting = true
        backupStatusMessage = "正在打包本地文档与智能表…"
        let result = await brainClient.downloadWorkspaceBackup()
        backupExporting = false
        guard result.ok else {
            backupStatusMessage = "导出失败：\(result.message)"
            return
        }
        let panel = NSSavePanel()
        panel.title = "导出启明星知识库备份"
        panel.canCreateDirectories = true
        panel.nameFieldStringValue = result.filename
        if panel.runModal() == .OK, let dest = panel.url {
            do {
                try result.data.write(to: dest, options: .atomic)
                backupStatusMessage = "已保存至 \(dest.lastPathComponent)"
            } catch {
                backupStatusMessage = "保存失败：\(error.localizedDescription)"
            }
        } else {
            backupStatusMessage = ""
        }
    }

    private var routingPane: some View {
        let deepseekReady = store.providers.first(where: { $0.name == "deepseek" })?.hasKey == true
            || store.chatSlot.provider == "deepseek"
        let geminiReady = store.providers.first(where: { $0.name == "gemini" })?.hasKey == true
            || store.chatSlot.provider == "gemini"
        let stepfunReady = store.providers.first(where: { $0.name == "stepfun" })?.hasKey == true
            || store.chatSlot.provider == "stepfun"
        return Group {
            if store.providers.allSatisfy({ !$0.hasKey }) || store.chatSlot.model.isEmpty {
                editorialSection("开始使用") {
                    Text("先在下方服务商卡片填写 API Key，点击「刷新模型」获取列表，再在「对话与感知」中选择对话模型。")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.vertical, 12)
                }
            }

            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("服务商与 API Key")
                        .font(.system(size: 18.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Spacer()
                    Button {
                        showingCustomProvider = true
                    } label: {
                        Label("添加自定义厂商", systemImage: "plus")
                            .font(.system(size: 12, weight: .medium))
                    }
                    .buttonStyle(.qmxSecondary)
                }
                VStack(alignment: .leading, spacing: 12) {
                    ForEach($store.providers) { $prov in
                        providerCard($prov)
                    }
                }
            }

            editorialSection("常用模型") {
                slotRow("对话", slot: $store.chatSlot, kind: .chat, showVoice: false)
                    .padding(.vertical, 8)
                Divider().opacity(0.55)
                slotRow("看图与屏幕识别", slot: $store.visionSlot, kind: .vision, showVoice: false)
                    .padding(.vertical, 8)
                Divider().opacity(0.55)
                slotRow("轻量辅助任务", slot: $store.fastSlot, kind: .fast, showVoice: false)
                    .padding(.vertical, 8)
            }

            editorialSection("高级模型分配与容错") {
                DisclosureGroup("展开自定义任务分工、失败重试与备用模型") {
                    VStack(alignment: .leading, spacing: 0) {
                        editorialRow(
                            title: "后台任务跟随对话模型",
                            subtitle: "关闭后可为后台长任务单独指定高性价比模型"
                        ) {
                            Toggle("", isOn: $store.workerFollowsChat)
                                .labelsHidden()
                                .toggleStyle(.switch)
                                .onChange(of: store.workerFollowsChat) { follows in
                                    if !follows && store.workerSlot.provider.isEmpty {
                                        store.workerSlot = store.chatSlot
                                    }
                                }
                        }
                        if !store.workerFollowsChat {
                            Divider().opacity(0.55)
                            slotRow("后台任务执行", slot: $store.workerSlot, kind: .fast, showVoice: false)
                                .padding(.vertical, 8)
                        }
                        Divider().opacity(0.55)
                        editorialRow(
                            title: "规划模型跟随后台任务",
                            subtitle: "关闭后可在复杂任务规划阶段单独指定推理模型"
                        ) {
                            Toggle("", isOn: $store.plannerFollowsWorker)
                                .labelsHidden()
                                .toggleStyle(.switch)
                                .onChange(of: store.plannerFollowsWorker) { follows in
                                    if !follows && store.plannerSlot.provider.isEmpty {
                                        store.plannerSlot = store.workerFollowsChat
                                            ? store.chatSlot
                                            : store.workerSlot
                                    }
                                }
                        }
                        if !store.plannerFollowsWorker {
                            Divider().opacity(0.55)
                            slotRow("规划模型", slot: $store.plannerSlot, kind: .fast, showVoice: false)
                                .padding(.vertical, 8)
                        }
                        Divider().opacity(0.55)
                        editorialRow(
                            title: "检查复核模型跟随后台任务",
                            subtitle: "关闭后可为自动复核阶段单独指定评审模型"
                        ) {
                            Toggle("", isOn: $store.criticFollowsWorker)
                                .labelsHidden()
                                .toggleStyle(.switch)
                                .onChange(of: store.criticFollowsWorker) { follows in
                                    if !follows && store.criticSlot.provider.isEmpty {
                                        store.criticSlot = store.workerFollowsChat
                                            ? store.chatSlot
                                            : store.workerSlot
                                    }
                                }
                        }
                        if !store.criticFollowsWorker {
                            Divider().opacity(0.55)
                            slotRow("复核模型", slot: $store.criticSlot, kind: .fast, showVoice: false)
                                .padding(.vertical, 8)
                        }
                        Divider().opacity(0.55)
                        editorialRow(
                            title: "单独指定轻量判断模型",
                            subtitle: store.decisionCustomModel
                                ? "用于任务卡顿检测、资料筛选与快速检查"
                                : "未单独指定时，自动使用「轻量辅助任务」模型"
                        ) {
                            Toggle("", isOn: $store.decisionCustomModel)
                                .labelsHidden()
                                .toggleStyle(.switch)
                                .onChange(of: store.decisionCustomModel) { enabled in
                                    if enabled && store.decisionSlot.provider.isEmpty {
                                        store.decisionSlot = store.fastSlot
                                    }
                                }
                        }
                        if store.decisionCustomModel {
                            Divider().opacity(0.55)
                            slotRow("轻量判断模型", slot: $store.decisionSlot, kind: .fast, showVoice: false)
                                .padding(.vertical, 8)
                        }
                        Divider().opacity(0.55)
                        VStack(alignment: .leading, spacing: 8) {
                            settingThresholdRow(
                                "单次判断超时",
                                value: $store.decisionTimeout,
                                range: 1...30,
                                step: 1,
                                format: "%.0fs"
                            )
                            settingThresholdRow(
                                "卡顿检测敏感度",
                                value: $store.watchdogMinConfidence,
                                range: 0.30...0.95,
                                step: 0.05,
                                format: "%.2f"
                            )
                            settingThresholdRow(
                                "资料筛选门槛",
                                value: $store.recallMinNoul,
                                range: 0.30...0.95,
                                step: 0.05,
                                format: "%.2f"
                            )
                            settingThresholdRow(
                                "快速检查门槛",
                                value: $store.criticFastpassNoul,
                                range: 0.50...1.0,
                                step: 0.05,
                                format: "%.2f"
                            )
                            settingThresholdRow(
                                "快速检查最低评分",
                                value: $store.criticFastpassScore,
                                range: 0...5,
                                step: 0.25,
                                format: "%.2f"
                            )
                        }
                        .padding(.top, 10)
                        Divider().opacity(0.55)
                            .padding(.top, 10)
                        VStack(alignment: .leading, spacing: 8) {
                            Text("失败重试与备用模型")
                                .font(QMXTypography.label)
                                .foregroundStyle(QMXTheme.textPrimary)
                            Text("当主模型繁忙、超时或出错时，自动等待后重试，仍失败则切换到备用模型。")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                                .fixedSize(horizontal: false, vertical: true)
                            failoverSlotRow(
                                "对话备用模型",
                                selfSlot: "chat",
                                slot: $store.chatSlot
                            )
                            if !store.workerFollowsChat {
                                failoverSlotRow(
                                    "后台任务备用模型",
                                    selfSlot: "worker",
                                    slot: $store.workerSlot
                                )
                            }
                            HStack(spacing: 10) {
                                Text("失败重试次数")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textSecondary)
                                    .frame(width: 150, alignment: .leading)
                                QMXSelectField(
                                    selection: $store.retryMaxAttempts,
                                    options: (0...5).map { count in
                                        (count, count == 0 ? "不重试 (0)" : "\(count) 次")
                                    },
                                    minMenuWidth: 150
                                )
                                .frame(width: 140)
                                Spacer(minLength: 0)
                            }
                            .frame(minHeight: 32)
                            settingThresholdRow(
                                "首次重试等待",
                                value: Binding(
                                    get: { store.retryBaseDelaySec },
                                    set: { newValue in
                                        store.retryBaseDelaySec = newValue
                                        if store.retryMaxDelaySec < newValue {
                                            store.retryMaxDelaySec = newValue
                                        }
                                    }
                                ),
                                range: 0.2...5.0,
                                step: 0.2,
                                format: "%.1fs"
                            )
                            settingThresholdRow(
                                "最长重试等待",
                                value: Binding(
                                    get: { max(store.retryBaseDelaySec, store.retryMaxDelaySec) },
                                    set: { newValue in
                                        store.retryMaxDelaySec = max(store.retryBaseDelaySec, newValue)
                                    }
                                ),
                                range: 1.0...30.0,
                                step: 1.0,
                                format: "%.0fs"
                            )
                        }
                        .padding(.top, 10)
                    }
                    .padding(.top, 6)
                }
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(QMXTheme.textSecondary)
                .padding(.vertical, 12)
            }

            editorialSection("语音与生图") {
                editorialRow(title: "图像生成自动探测可用模型") {
                    Toggle("", isOn: $store.imageGenAuto)
                        .labelsHidden()
                        .toggleStyle(.switch)
                        .onChange(of: store.imageGenAuto) { isAuto in
                            if !isAuto && store.imageGenSlot.provider.isEmpty {
                                store.imageGenSlot = store.chatSlot
                            }
                        }
                }
                if !store.imageGenAuto {
                    Divider().opacity(0.55)
                    slotRow("图像生成", slot: $store.imageGenSlot, kind: .chat, showVoice: false)
                        .padding(.vertical, 8)
                }
                Divider().opacity(0.55)
                slotRow("语音识别", slot: $store.asrSlot, kind: .asr, showVoice: false)
                    .padding(.vertical, 8)
                Divider().opacity(0.55)
                slotRow("语音合成", slot: $store.ttsSlot, kind: .tts, showVoice: true)
                    .padding(.vertical, 8)
            }

            editorialSection("图片搜索") {
                editorialRow(
                    title: "启用联网图片搜索",
                    subtitle: "留空 Tavily Key 也可直接搜图；自动模式下无 Key 将回退 Wikimedia / Openverse 公开图库"
                ) {
                    Toggle("", isOn: $store.imageSearchEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)
                editorialRow(title: "图库来源") {
                    QMXSelectField(
                        selection: $store.imageSearchProvider,
                        options: [
                            ("auto", "自动（优先 Tavily，免 Key 回退公开图库）"),
                            ("tavily", "Tavily（需 Key）"),
                            ("wikimedia", "Wikimedia Commons（免 Key）"),
                            ("openverse", "Openverse（免 Key）"),
                        ],
                        minMenuWidth: 280
                    )
                    .frame(maxWidth: 320, alignment: .trailing)
                }
                Divider().opacity(0.55)
                editorialRow(title: "Tavily Key") {
                    SecureField(
                        "",
                        text: $store.imageSearchKey,
                        prompt: Text(store.imageSearchHasKey ? "已配置 \(store.imageSearchMasked)" : "可选：粘贴 Tavily Key")
                    )
                    .textFieldStyle(.plain)
                    .font(QMXTypography.body)
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .qmxField()
                    .frame(maxWidth: 320)
                }
            }

            if deepseekReady {
                deepseekCapabilitiesSection
            }
            if geminiReady {
                geminiCapabilitiesSection
            }
            if stepfunReady {
                stepfunCapabilitiesSection
            }
            if !deepseekReady || !geminiReady || !stepfunReady {
                editorialSection("未配置厂商高级选项") {
                    DisclosureGroup("展开配置 DeepSeek / Gemini / StepFun 专属能力") {
                        VStack(alignment: .leading, spacing: 0) {
                            if !deepseekReady {
                                deepseekControls
                            }
                            if !geminiReady {
                                if !deepseekReady {
                                    Divider().opacity(0.55)
                                }
                                geminiControls
                            }
                            if !stepfunReady {
                                if !deepseekReady || !geminiReady {
                                    Divider().opacity(0.55)
                                }
                                stepfunControls
                            }
                        }
                        .padding(.top, 8)
                    }
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.vertical, 12)
                }
            }
        }
    }

    private var deepseekCapabilitiesSection: some View {
        editorialSection("DeepSeek 能力") {
            deepseekControls
        }
    }

    @ViewBuilder
    private var deepseekControls: some View {
        editorialRow(title: "深度思考") {
            flatSegmentedPicker(
                selection: $store.deepseekThinking,
                options: [
                    ("自动", "auto"),
                    ("开启", "enabled"),
                    ("关闭", "disabled"),
                ]
            )
        }
        Divider().opacity(0.55)
        editorialRow(
            title: "思考强度",
            subtitle: "DeepSeek 思考模式下生效；关闭思考后不可用"
        ) {
            QMXSelectField(
                selection: $store.deepseekEffort,
                options: [
                    ("", "默认"),
                    ("low", "低"),
                    ("high", "高"),
                    ("max", "最高"),
                ],
                minMenuWidth: 140
            )
            .frame(width: 140)
            .disabled(store.deepseekThinking == "disabled")
        }
        Divider().opacity(0.55)
        editorialRow(
            title: "原生联网搜索",
            subtitle: "由 DeepSeek 直接联网搜索并附带来源"
        ) {
            Toggle("", isOn: $store.deepseekNativeWeb)
                .labelsHidden()
                .toggleStyle(.switch)
        }
        Divider().opacity(0.55)
        editorialRow(
            title: "内容安全审核",
            subtitle: "开启更严格的内容安全审核"
        ) {
            Toggle("", isOn: $store.deepseekSafety)
                .labelsHidden()
                .toggleStyle(.switch)
        }
        Divider().opacity(0.55)
        deepSeekBalanceCard
    }

    private var deepSeekBalanceCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "creditcard")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                Text("DeepSeek 余额")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                if store.deepSeekBalanceLoading {
                    ProgressView().controlSize(.small)
                } else {
                    Button {
                        Task { await store.loadDeepSeekBalance(brainClient: brainClient) }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 11, weight: .medium))
                    }
                    .buttonStyle(.plain)
                    .help("刷新 DeepSeek 余额")
                }
            }

            if store.deepSeekBalance.ok {
                if store.deepSeekBalance.balances.isEmpty {
                    Text("暂未返回余额数据")
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                } else {
                    ForEach(store.deepSeekBalance.balances) { balance in
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 6) {
                                Text(balance.currency)
                                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                                    .foregroundStyle(QMXTheme.textSecondary)
                                Text(String(format: "%.2f", balance.totalBalance))
                                    .font(.system(size: 13, weight: .semibold, design: .monospaced))
                                    .foregroundStyle(store.deepSeekBalance.isAvailable ? QMXTheme.textPrimary : QMXTheme.danger)
                            }
                            Text(
                                "赠送 \(String(format: "%.2f", balance.grantedBalance)) · "
                                    + "充值 \(String(format: "%.2f", balance.toppedUpBalance))"
                            )
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }
                    if !store.deepSeekBalance.isAvailable {
                        Text("账户当前不可用或余额不足")
                            .font(.system(size: 11.5))
                            .foregroundStyle(QMXTheme.danger)
                    }
                }
            } else if !store.deepSeekBalance.message.isEmpty {
                Text(store.deepSeekBalance.message)
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text("正在读取 DeepSeek 余额…")
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .padding(.vertical, 12)
    }

    private var geminiCapabilitiesSection: some View {
        editorialSection("Gemini 能力") {
            geminiControls
        }
    }

    @ViewBuilder
    private var geminiControls: some View {
        editorialRow(
            title: "思考强度",
            subtitle: "控制推理深度，最高档位仅 Neon / Hydrogen 支持"
        ) {
            QMXSelectField(
                selection: $store.geminiThinkingLevel,
                options: [
                    ("auto", "自动"),
                    ("low", "低"),
                    ("medium", "中"),
                    ("high", "高"),
                    ("xhigh", "最高"),
                ],
                minMenuWidth: 140
            )
            .frame(width: 140)
        }
        Divider().opacity(0.55)
        editorialRow(
            title: "Google 联网搜索",
            subtitle: "启用 Google 联网搜索并附带来源"
        ) {
            Toggle("", isOn: $store.geminiGoogleSearch)
                .labelsHidden()
                .toggleStyle(.switch)
        }
        Divider().opacity(0.55)
        editorialRow(
            title: "自动读取网页链接",
            subtitle: "自动读取消息中的网页链接内容"
        ) {
            Toggle("", isOn: $store.geminiURLContext)
                .labelsHidden()
                .toggleStyle(.switch)
        }
    }

    private var stepfunCapabilitiesSection: some View {
        editorialSection("阶跃星辰 Step Plan 能力") {
            stepfunControls
        }
    }

    @ViewBuilder
    private var stepfunControls: some View {
        editorialRow(
            title: "思考强度",
            subtitle: "Step 5 支持五档；Preview / 3.7 / Router 自动收窄到低中高"
        ) {
            QMXSelectField(
                selection: $store.stepfunReasoningEffort,
                options: StepFunReasoningEffort.allCases.map { ($0.rawValue, $0.title) },
                minMenuWidth: 140
            )
            .frame(width: 140)
        }
        Divider().opacity(0.55)
        stepPlanUsageCard
    }

    private var stepPlanUsageCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "chart.bar.xaxis")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                Text("Step Plan 用量")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                if store.stepPlanUsageLoading {
                    ProgressView().controlSize(.small)
                } else {
                    Button {
                        Task { await store.loadStepPlanUsage(brainClient: brainClient) }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 11, weight: .medium))
                    }
                    .buttonStyle(.plain)
                    .help("刷新 Step Plan 用量")
                }
            }

            if store.stepPlanUsage.ok {
                if store.stepPlanUsage.totalCredits > 0 {
                    ProgressView(
                        value: min(1, max(0, store.stepPlanUsage.usedPercent / 100)),
                        label: { EmptyView() }
                    )
                    .progressViewStyle(.linear)
                    .tint(stepPlanUsageTint)
                    Text(
                        "剩余额度 \(Self.creditNumber(store.stepPlanUsage.remainingCredits)) / "
                            + "\(Self.creditNumber(store.stepPlanUsage.totalCredits)) · "
                            + String(format: "已用 %.1f%%", store.stepPlanUsage.usedPercent)
                    )
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                } else {
                    Text("暂未返回额度数据")
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                if !store.stepPlanUsage.planName.isEmpty {
                    Text(store.stepPlanUsage.planName)
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                if store.stepPlanUsage.planExpiresAtMs > 0 {
                    Text("套餐到期：\(Self.stepPlanDate(store.stepPlanUsage.planExpiresAtMs))")
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            } else if !store.stepPlanUsage.message.isEmpty {
                Text(store.stepPlanUsage.message)
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text("正在读取 Step Plan 额度…")
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .padding(.vertical, 12)
    }

    private var stepPlanUsageTint: Color {
        if store.stepPlanUsage.usedPercent >= 90 { return QMXTheme.danger }
        if store.stepPlanUsage.usedPercent >= 75 { return QMXTheme.warning }
        return QMXTheme.accent
    }

    private static func creditNumber(_ value: Int) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.maximumFractionDigits = 0
        return formatter.string(from: NSNumber(value: value)) ?? String(value)
    }

    private static func stepPlanDate(_ milliseconds: Int) -> String {
        guard milliseconds > 0, milliseconds < 8_640_000_000_000_000 else { return "—" }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: Date(timeIntervalSince1970: Double(milliseconds) / 1000))
    }

    private func providerCard(_ prov: Binding<ProviderViewModel>) -> some View {
        let value = prov.wrappedValue
        let statusText = !value.draftApiKey.isEmpty
            ? "保存中…"
            : (value.hasKey ? "已配置" : "未配置")
        let statusColor = (value.hasKey && value.draftApiKey.isEmpty)
            ? QMXTheme.success
            : QMXTheme.warning
        let isBusy = busyProviders.contains(value.name)
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                StatusDot(
                    color: value.hasKey
                        ? QMXTheme.success
                        : (value.authRequired ? QMXTheme.warning : QMXTheme.textTertiary),
                    size: 6
                )
                Text(value.label)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                Text(value.protocolName == "anthropic" ? "Anthropic" : "OpenAI 兼容")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(Capsule().fill(QMXTheme.surfaceRaised))
                Spacer(minLength: 0)
                Text(statusText)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(statusColor)
                if value.name.hasPrefix("custom_") {
                    Button {
                        providerPendingRemoval = value.name
                    } label: {
                        Image(systemName: "trash")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 22, height: 22)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("移除自定义厂商")
                }
            }

            HStack(spacing: 8) {
                Text("Base URL")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 68, alignment: .leading)
                TextField("https://…", text: prov.baseURL)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(.horizontal, 9)
                    .frame(height: 28)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(QMXTheme.field)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                    )
            }
            .labelsHidden()

            HStack(spacing: 8) {
                Text("API Key")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 68, alignment: .leading)
                SecureField(
                    "",
                    text: prov.draftApiKey,
                    prompt: Text(value.hasKey ? "已配置 \(value.keyMasked)" : "输入 API Key")
                )
                .textFieldStyle(.plain)
                .font(.system(size: 12.5))
                .foregroundStyle(QMXTheme.textPrimary)
                .padding(.horizontal, 9)
                .frame(height: 28)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(QMXTheme.field)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
            }
            .labelsHidden()

            HStack(spacing: 8) {
                if !value.models.isEmpty {
                    Text("\(value.models.count) 个模型")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer(minLength: 0)
                Button(isBusy ? "刷新中…" : "刷新模型") {
                    refreshModels(for: value)
                }
                .buttonStyle(.qmxSecondary)
                .disabled(isBusy || !value.isPersisted)
                .help(value.isPersisted ? "从厂商 API 同步最新模型" : "配置保存完成后即可刷新模型")
                Button(isBusy ? "测试中…" : "测连通") {
                    testProvider(for: value)
                }
                .buttonStyle(.qmxSecondary)
                .disabled(isBusy)
            }

            if let feedback = providerFeedback[value.name] {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    if isBusy {
                        ProgressView()
                            .controlSize(.small)
                    }
                    Text(feedback.text)
                        .font(.system(size: 12))
                        .foregroundStyle(feedback.isError ? QMXTheme.danger : QMXTheme.success)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }

            if !value.models.isEmpty {
                DisclosureGroup {
                    VStack(spacing: 8) {
                        ForEach(orderedModels(value.models), id: \.self) { model in
                            modelCapabilityRow(provider: prov, model: model)
                        }
                    }
                    .padding(.top, 8)
                } label: {
                    Text("模型能力 · \(value.models.count)")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }

    private func modelCapabilityRow(
        provider: Binding<ProviderViewModel>,
        model: String
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text(model)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(1)
                if provider.wrappedValue.modelCapabilities[model]?.isPreview == true {
                    Text("预览")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(QMXTheme.warning.opacity(0.12)))
                }
                Spacer(minLength: 0)
                Text(Self.modelSourceLabel(provider.wrappedValue.modelCapabilities[model]?.source))
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            HStack(spacing: 8) {
                Text("上下文")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("上下文", value: capabilityIntBinding(provider, model, \.contextWindow), format: .number)
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 88)
                Text("输出")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("输出", value: capabilityIntBinding(provider, model, \.maxOutputTokens), format: .number)
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 72)
                Toggle("工具", isOn: capabilityBoolBinding(provider, model, \.supportsTools))
                    .toggleStyle(.checkbox)
                    .font(.system(size: 12))
                Toggle("视觉", isOn: capabilityBoolBinding(provider, model, \.supportsVision))
                    .toggleStyle(.checkbox)
                    .font(.system(size: 12))
                Spacer(minLength: 0)
            }
        }
        .padding(.vertical, 4)
    }

    private func capabilityIntBinding(
        _ provider: Binding<ProviderViewModel>,
        _ model: String,
        _ keyPath: WritableKeyPath<ModelCapabilityViewModel, Int>
    ) -> Binding<Int> {
        Binding(
            get: { provider.wrappedValue.modelCapabilities[model]?[keyPath: keyPath] ?? 0 },
            set: { value in
                var cap = provider.wrappedValue.modelCapabilities[model] ?? ModelCapabilityViewModel()
                cap[keyPath: keyPath] = value
                cap.source = "manual"
                provider.wrappedValue.modelCapabilities[model] = cap
            }
        )
    }

    private func capabilityBoolBinding(
        _ provider: Binding<ProviderViewModel>,
        _ model: String,
        _ keyPath: WritableKeyPath<ModelCapabilityViewModel, Bool>
    ) -> Binding<Bool> {
        Binding(
            get: { provider.wrappedValue.modelCapabilities[model]?[keyPath: keyPath] ?? false },
            set: { value in
                var cap = provider.wrappedValue.modelCapabilities[model] ?? ModelCapabilityViewModel()
                cap[keyPath: keyPath] = value
                cap.source = "manual"
                provider.wrappedValue.modelCapabilities[model] = cap
            }
        )
    }

    private func slotRow(
        _ title: String,
        slot: Binding<SlotRouteViewModel>,
        kind: RouteSlotKind,
        showVoice: Bool
    ) -> some View {
        let current = slot.wrappedValue
        var options = modelsForSlot(kind, provider: current.provider)
        if !current.model.isEmpty && !options.contains(current.model) {
            options.append(current.model)
        }
        return HStack(spacing: 8) {
            Text(title)
                .font(.system(size: 13))
                .frame(width: 100, alignment: .leading)

            QMXSelectField(
                selection: providerBinding(slot, kind: kind),
                options: store.providers.map { ($0.name, $0.label) },
                placeholder: "选择服务商",
                arrowEdge: .top,
                minMenuWidth: 160
            )
            .frame(width: 140)

            if options.isEmpty {
                Text("暂无可用模型")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.warning)
                    .frame(minWidth: 120, maxWidth: .infinity, alignment: .leading)
            } else {
                RouteModelMenu(selection: slot.model, options: options)
                    .frame(minWidth: 120, maxWidth: .infinity, alignment: .leading)
            }

            if showVoice {
                HStack(spacing: 4) {
                    Text("音色")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                    TextField("音色", text: slot.voice)
                        .labelsHidden()
                        .textFieldStyle(.plain)
                        .font(QMXTypography.body)
                        .padding(.horizontal, 8)
                        .frame(width: 78, height: 30)
                        .qmxField()
                }
            }
            Spacer(minLength: 0)
        }
        .labelsHidden()
        .frame(minHeight: 40)
    }

    private func failoverSlotRow(
        _ title: String,
        selfSlot: String,
        slot: Binding<SlotRouteViewModel>
    ) -> some View {
        let options = FailoverSlotOption.choices(excluding: selfSlot)
        let selection = Binding<String>(
            get: { slot.wrappedValue.fallbackSlots.first ?? "" },
            set: { newTarget in
                let cleaned = newTarget.trimmingCharacters(in: .whitespacesAndNewlines)
                if cleaned.isEmpty {
                    slot.wrappedValue.fallbackSlots = []
                } else {
                    let tail = slot.wrappedValue.fallbackSlots.dropFirst().filter { $0 != cleaned }
                    slot.wrappedValue.fallbackSlots = [cleaned] + tail
                }
            }
        )
        return HStack(spacing: 10) {
            Text(title)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .frame(width: 150, alignment: .leading)
            QMXSelectField(
                selection: selection,
                options: options.map { ($0.rawValue, $0.label) },
                minMenuWidth: 220
            )
            .frame(maxWidth: 240, alignment: .leading)
            Spacer(minLength: 0)
        }
        .frame(minHeight: 32)
    }

    private func settingThresholdRow(
        _ title: String,
        value: Binding<Double>,
        range: ClosedRange<Double>,
        step: Double,
        format: String
    ) -> some View {
        HStack(spacing: 10) {
            Text(title)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textSecondary)
                .frame(width: 150, alignment: .leading)
            Slider(value: value, in: range, step: step)
                .frame(maxWidth: 200)
            Text(String(format: format, value.wrappedValue))
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
                .monospacedDigit()
                .frame(width: 42, alignment: .trailing)
            Spacer(minLength: 0)
        }
        .frame(minHeight: 32)
    }

    private func refreshModels(for provider: ProviderViewModel) {
        guard provider.isPersisted, !busyProviders.contains(provider.name) else { return }
        busyProviders.insert(provider.name)
        providerFeedback[provider.name] = ProviderFeedback(
            text: "正在从 \(provider.label) 刷新模型…",
            isError: false
        )
        Task { @MainActor in
            let (ok, message, _) = await brainClient.discoverModels(
                providerId: provider.name,
                apiKey: provider.draftApiKey
            )
            busyProviders.remove(provider.name)
            providerFeedback[provider.name] = ProviderFeedback(text: message, isError: !ok)
            store.statusMessage = "\(provider.label)：\(message)"
            if ok {
                await store.reload(brainClient: brainClient)
            }
        }
    }

    private func testProvider(for provider: ProviderViewModel) {
        guard !busyProviders.contains(provider.name) else { return }
        busyProviders.insert(provider.name)
        providerFeedback[provider.name] = ProviderFeedback(
            text: "正在测试 \(provider.label) 连通性…",
            isError: false
        )
        Task { @MainActor in
            let (ok, message) = await brainClient.testProvider([
                "provider_id": provider.name,
                "base_url": provider.baseURL,
                "api_key": provider.draftApiKey,
                "protocol": provider.protocolName
            ])
            busyProviders.remove(provider.name)
            providerFeedback[provider.name] = ProviderFeedback(
                text: "\(provider.label)：\(message)",
                isError: !ok
            )
        }
    }

    private func modelsForSlot(_ kind: RouteSlotKind, provider: String) -> [String] {
        guard let prov = store.providers.first(where: { $0.name == provider }) else {
            return []
        }
        return orderedModels(compatibleModels(prov.models, kind: kind))
    }

    private func providerBinding(
        _ slot: Binding<SlotRouteViewModel>,
        kind: RouteSlotKind
    ) -> Binding<String> {
        Binding(
            get: { slot.wrappedValue.provider },
            set: { newProvider in
                slot.wrappedValue.provider = newProvider
                let options = modelsForSlot(kind, provider: newProvider)
                if !options.contains(slot.wrappedValue.model) {
                    slot.wrappedValue.model = preferredDefaultModel(options, kind: kind)
                }
            }
        )
    }

    private var voicePrivacyEditorialPane: some View {
        Group {
            editorialSection("隐私模式") {
                editorialRow(
                    title: "桌面上下文感知级别",
                    subtitle: "控制启明星读取当前窗口标题或按需截屏的边界"
                ) {
                    flatSegmentedPicker(
                        selection: $store.privacyMode,
                        options: [
                            ("关闭", "off"),
                            ("仅窗口信息", "meta_only"),
                            ("按需看屏", "full_on_demand"),
                        ]
                    )
                }
            }

            editorialSection("语音输入与播报") {
                editorialRow(
                    title: "启用语音输入与播报",
                    subtitle: "开启后支持长按快捷键说话（PTT）与语音回复"
                ) {
                    Toggle("", isOn: $store.audioEnabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                Divider().opacity(0.55)
                editorialRow(
                    title: "朗读回答",
                    subtitle: "关闭后会立即停止当前播报，并静音后续回答；语音输入不受影响"
                ) {
                    Toggle("", isOn: Binding(
                        get: { brainClient.ttsEnabled },
                        set: { brainClient.setTTSEnabled($0) }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                }
            }
        }
    }

    private var shortcutsEditorialPane: some View {
        editorialSection("全局与壳内快捷键") {
            Text("点击右侧按钮录制快捷键，按 Esc 取消、⌫ 清空；修改后自动生效。")
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textSecondary)
                .padding(.vertical, 10)
            Divider().opacity(0.55)
            shortcutRow("呼出对话 / 长按说话", value: $store.chatInputHotkey, defaultValue: "option+space")
            Divider().opacity(0.55)
            shortcutRow("打开工作区", value: $store.workspaceHotkey, defaultValue: "option+w")
            Divider().opacity(0.55)
            shortcutRow("光标处插入", value: $store.insertAtCursorHotkey, defaultValue: "")
            Divider().opacity(0.55)
            shortcutRow("文件暂存袋", value: $store.dropPocketHotkey, defaultValue: "")
            Divider().opacity(0.55)
            shortcutRow("屏幕圈选问答", value: $store.spatialLassoHotkey, defaultValue: "")
            Divider().opacity(0.55)
            shortcutRow("打开设置（应用内默认 ⌘,）", value: $store.settingsHotkey, defaultValue: "")
            Divider().opacity(0.55)
            shortcutRow("紧急停止（面板内默认 Esc）", value: $store.cancelHotkey, defaultValue: "")
            Divider().opacity(0.55)
            shortcutRow("独立按住说话键（可选）", value: $store.pttHotkey, defaultValue: "", allowSingleModifier: true)
        }
    }

    private func shortcutRow(
        _ title: String,
        value: Binding<String>,
        defaultValue: String,
        allowSingleModifier: Bool = false
    ) -> some View {
        HStack {
            Text(title)
                .font(.system(size: 13))
            Spacer()
            ShortcutRecorderField(
                value: value,
                defaultValue: defaultValue,
                actionName: title,
                allowSingleModifier: allowSingleModifier
            )
        }
        .frame(minHeight: 40)
    }

    private static func modelSourceLabel(_ raw: String?) -> String {
        switch (raw ?? "manual").lowercased() {
        case "catalog": return "内置"
        case "provider_api", "api": return "自动同步"
        default: return "手动"
        }
    }

    private var mcpEditorialPane: some View {
        editorialSection("外部工具扩展 (MCP)") {
            editorialRow(
                title: "已连接 \(store.mcpServers.count) 个外部扩展",
                subtitle: "连接第三方服务与工具；可在配置文件中添加自定义服务"
            ) {
                HStack(spacing: 8) {
                    Button("打开配置文件") {
                        NSWorkspace.shared.activateFileViewerSelecting([supervisor.configFile])
                    }
                    .buttonStyle(.qmxSecondary)
                    Button("刷新") {
                        Task { store.mcpServers = await brainClient.fetchMCPServers() }
                    }
                    .buttonStyle(.qmxSecondary)
                }
            }

            if store.mcpServers.isEmpty {
                Divider().opacity(0.55)
                Text("当前未配置第三方 MCP Server。编辑配置文件保存后点击「刷新」即可挂载。")
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.vertical, 14)
            } else {
                ForEach(store.mcpServers) { srv in
                    Divider().opacity(0.55)
                    editorialRow(
                        title: "\(srv.name) · \(srv.transport)",
                        subtitle: srv.error.isEmpty ? srv.status : "\(srv.status) \(srv.error)"
                    ) {
                        HStack(spacing: 8) {
                            if srv.authMode == "oauth" {
                                Button(srv.hasOAuthToken ? "重新授权" : "授权") {
                                    Task {
                                        let (_, msg, authURL) = await brainClient.authorizeMCPServer(name: srv.name)
                                        store.statusMessage = msg
                                        if let authURL, let u = URL(string: authURL) {
                                            NSWorkspace.shared.open(u)
                                        }
                                        store.mcpServers = await brainClient.fetchMCPServers()
                                    }
                                }
                                .buttonStyle(.qmxSecondary)
                            }
                            Button("移除") {
                                Task {
                                    await brainClient.deleteMCPServer(name: srv.name)
                                    store.mcpServers = await brainClient.fetchMCPServers()
                                }
                            }
                            .buttonStyle(.qmxDestructive)
                        }
                    }
                }
            }
        }
    }

    private func saveAll() async {
        store.isSaving = true
        defer { store.isSaving = false }

        var provPatch: [String: Any] = [:]
        for p in store.providers {
            var entry: [String: Any] = [
                "label": p.label,
                "protocol": p.protocolName,
                "base_url": p.baseURL,
                "auth_required": p.authRequired,
                "models": p.models,
                "model_capabilities": p.modelCapabilities.mapValues { $0.payload }
            ]
            if !p.draftApiKey.isEmpty {
                entry["api_key"] = p.draftApiKey
            }
            provPatch[p.name] = entry
        }
        for pid in removedProviderIDs {
            provPatch[pid] = ["delete": true]
        }

        var payload: [String: Any] = [
            "ui": [
                "earcons": store.earconsEnabled,
                "roam": store.roamEnabled,
                "ambient": store.ambientEnabled
            ],
            "privacy": ["default_mode": store.privacyMode],
            "audio": ["enabled": store.audioEnabled],
            "deepseek": [
                "thinking": store.deepseekThinking,
                "reasoning_effort": store.deepseekEffort,
                "native_web_tools": store.deepseekNativeWeb,
                "safety_check": store.deepseekSafety
            ],
            "gemini": [
                "thinking_level": store.geminiThinkingLevel,
                "google_search": store.geminiGoogleSearch,
                "url_context": store.geminiURLContext
            ],
            "stepfun": [
                "reasoning_effort": store.stepfunReasoningEffort
            ],
            "image_search": [
                "enabled": store.imageSearchEnabled,
                "provider": store.imageSearchProvider,
                "api_key": store.imageSearchKey
            ],
            "shortcuts": [
                "ptt_hotkey": store.pttHotkey,
                "chat_input_hotkey": store.chatInputHotkey,
                "cancel_hotkey": store.cancelHotkey,
                "settings_hotkey": store.settingsHotkey
            ],
            "browser": [
                "cdp_endpoint": store.cdpEndpoint
            ],
            "providers": provPatch,
            "model_routing": [
                "chat": [
                    "provider": store.chatSlot.provider,
                    "model": store.chatSlot.model,
                    "fallback_slots": store.chatSlot.fallbackSlots
                ],
                "vision_ocr": [
                    "provider": store.visionSlot.provider,
                    "model": store.visionSlot.model,
                    "fallback_slots": store.visionSlot.fallbackSlots
                ],
                "fast_utility": [
                    "provider": store.fastSlot.provider,
                    "model": store.fastSlot.model,
                    "fallback_slots": store.fastSlot.fallbackSlots
                ],
                "worker": store.workerFollowsChat
                    ? ["provider": "", "model": "", "fallback_slots": []]
                    : [
                        "provider": store.workerSlot.provider,
                        "model": store.workerSlot.model,
                        "fallback_slots": store.workerSlot.fallbackSlots
                    ],
                "worker_planner": store.plannerFollowsWorker
                    ? ["provider": "", "model": "", "fallback_slots": []]
                    : [
                        "provider": store.plannerSlot.provider,
                        "model": store.plannerSlot.model,
                        "fallback_slots": store.plannerSlot.fallbackSlots
                    ],
                "worker_critic": store.criticFollowsWorker
                    ? ["provider": "", "model": "", "fallback_slots": []]
                    : [
                        "provider": store.criticSlot.provider,
                        "model": store.criticSlot.model,
                        "fallback_slots": store.criticSlot.fallbackSlots
                    ],
                "decision": store.decisionCustomModel
                    ? [
                        "provider": store.decisionSlot.provider,
                        "model": store.decisionSlot.model,
                        "fallback_slots": store.decisionSlot.fallbackSlots
                    ]
                    : ["provider": "", "model": "", "fallback_slots": []],
                "image_gen": store.imageGenAuto
                    ? ["provider": "", "model": "", "fallback_slots": []]
                    : [
                        "provider": store.imageGenSlot.provider,
                        "model": store.imageGenSlot.model,
                        "fallback_slots": store.imageGenSlot.fallbackSlots
                    ],
                "asr": ["provider": store.asrSlot.provider, "model": store.asrSlot.model],
                "tts": ["provider": store.ttsSlot.provider, "model": store.ttsSlot.model, "voice": store.ttsSlot.voice],
                "retry_max_attempts": store.retryMaxAttempts,
                "retry_base_delay_sec": store.retryBaseDelaySec,
                "retry_max_delay_sec": max(store.retryBaseDelaySec, store.retryMaxDelaySec)
            ],
            "background_tasks": [
                "auto_resume_on_restart": store.autoResumeTasks,
                "plan_enabled": store.planEnabled,
                "critic_enabled": store.criticEnabled,
                "parallel_readonly_tools": store.parallelReadonlyTools,
                "watchdog_enabled": store.watchdogEnabled
            ],
            "decision": [
                "timeout_sec": store.decisionTimeout,
                "watchdog_min_confidence": store.watchdogMinConfidence,
                "recall_min_noul": store.recallMinNoul,
                "critic_fastpass_noul": store.criticFastpassNoul,
                "critic_fastpass_score": store.criticFastpassScore
            ],
            "wiki": [
                "enabled": store.wikiEnabled,
                "auto_compile_enabled": store.wikiAutoCompile,
                "root_dir": store.wikiRootDir,
                "read_min_noul": store.wikiReadMinNoul,
                "write_min_noul": store.wikiWriteMinNoul,
                "journal_min_noul": store.wikiJournalMinNoul
            ],
            "python_sandbox": [
                "enabled": store.sandboxEnabled,
                "use_seatbelt": store.sandboxUseSeatbelt
            ]
        ]
        payload.merge(store.experimentalSettingsPayload) { _, new in new }

        let (ok, msg) = await brainClient.saveSettings(payload)
        store.statusMessage = msg
        if ok {
            removedProviderIDs.removeAll()
            UserDefaults.standard.set(store.insertAtCursorHotkey, forKey: ShortcutFormatter.insertAtCursorDefaultsKey)
            UserDefaults.standard.set(store.dropPocketHotkey, forKey: ShortcutFormatter.dropPocketDefaultsKey)
            UserDefaults.standard.set(store.spatialLassoHotkey, forKey: ShortcutFormatter.spatialLassoDefaultsKey)
            UserDefaults.standard.set(store.workspaceHotkey, forKey: ShortcutFormatter.workspaceDefaultsKey)
            brainClient.insertAtCursorHotkey = store.insertAtCursorHotkey
            brainClient.dropPocketHotkey = store.dropPocketHotkey
            brainClient.spatialLassoHotkey = store.spatialLassoHotkey
            brainClient.workspaceHotkey = store.workspaceHotkey
            brainClient.chatInputHotkey = store.chatInputHotkey
            brainClient.settingsHotkey = store.settingsHotkey
            brainClient.cancelHotkey = store.cancelHotkey
            brainClient.onShortcutsSynced?(store.chatInputHotkey, store.settingsHotkey, store.cancelHotkey)
            brainClient.setUIStatePatch(["earcons": store.earconsEnabled])
            await store.reload(brainClient: brainClient)
            store.clearDraftKeys()
            lastSyncedFingerprint = persistedSettingsFingerprint
        }
    }
}

