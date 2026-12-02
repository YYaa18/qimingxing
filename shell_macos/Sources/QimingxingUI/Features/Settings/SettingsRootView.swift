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
    var previewWorkerProfiles: [WorkerProfileSummary]? = nil
    var previewWorkerProfileDetail: WorkerProfileDetail? = nil
    var previewWorkerProfileConfig: WorkerProfileConfig? = nil
    var previewWorkerProfileOptions: WorkerProfileOptions? = nil

    @State private var showingCustomProvider = false
    @State private var providerPendingRemoval: String?
    @State private var removedProviderIDs: Set<String> = []
    @State private var providerFeedback: [String: ProviderFeedback] = [:]
    @State private var busyProviders: Set<String> = []
    @State private var accessibilityGranted = AXIsProcessTrusted()
    @State private var screenRecordingGranted = CGPreflightScreenCaptureAccess()
    @State private var microphoneGranted = PermissionGuideHelper.isGranted(.microphone)
    @State private var speechGranted = PermissionGuideHelper.isGranted(.speechRecognition)
    @State private var calendarsGranted = PermissionGuideHelper.isGranted(.calendars)
    @State private var remindersGranted = PermissionGuideHelper.isGranted(.reminders)

    var body: some View {
        HStack(spacing: 0) {
            sidebar
            Divider().opacity(0.5)
            detail
        }
        .frame(minWidth: 760, minHeight: 520)
        .background(QMXTheme.window)
        .onAppear {
            refreshSystemPermissionStatuses()
            Task { await store.loadTodayUsage(brainClient: brainClient) }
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
            Text("会同时清除该厂商的 Key 与关联路由，点击设置页的「保存」后生效。")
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
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            brand
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    navSection("核心设置", items: [.general, .routing, .voicePrivacy])
                    navSection("知识与能力", items: [.knowledge, .skills, .workerProfiles])
                    navSection("系统与扩展", items: [.shortcuts, .browser, .mcp])
                }
                .padding(.bottom, 16)
            }
            .scrollIndicators(.hidden)
        }
        .frame(width: QMXTheme.sidebarWidth)
        .background(QMXTheme.window)
    }

    private var detail: some View {
        ZStack {
            QMXTheme.surface
            VStack(spacing: 0) {
                detailHeader
                Divider().opacity(0.55)
                if store.selectedSection == .general {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 28) {
                            generalEditorialPane
                        }
                        .padding(.horizontal, 28)
                        .padding(.vertical, 24)
                        .frame(maxWidth: 740, alignment: .leading)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .scrollIndicators(.hidden)
                } else if store.selectedSection == .skills {
                    SkillsSettingsPane(
                        brainClient: brainClient,
                        previewSnapshot: previewSkills,
                        previewTasks: previewScheduledTasks,
                        previewTab: previewSkillsTab,
                        focusSkillID: $store.pendingSkillFocus
                    )
                } else if store.selectedSection == .workerProfiles {
                    WorkerProfileSettingsPane(
                        brainClient: brainClient,
                        desktopActions: desktopActions,
                        previewProfiles: previewWorkerProfiles,
                        previewDetail: previewWorkerProfileDetail,
                        previewConfig: previewWorkerProfileConfig,
                        previewOptions: previewWorkerProfileOptions
                    )
                } else {
                    Form {
                        switch store.selectedSection {
                        case .general: EmptyView()
                        case .routing: routingPane
                        case .voicePrivacy: voicePrivacyPane
                        case .knowledge: knowledgePane
                        case .skills: EmptyView()
                        case .workerProfiles: EmptyView()
                        case .shortcuts: shortcutsPane
                        case .browser: BrowserSettingsPane(brainClient: brainClient, store: store)
                        case .mcp: mcpPane
                        }
                    }
                    .formStyle(.grouped)
                    .scrollContentBackground(.hidden)
                    .environment(\.defaultMinListRowHeight, 40)
                }

                Divider().opacity(0.6)
                footer
                    .background(QMXTheme.listSurface)
            }
        }
        .tint(QMXTheme.accent)
    }

    private var brand: some View {
        HStack(spacing: 8) {
            MorningStarMark(size: 14, color: QMXTheme.textPrimary)
            Text("启明星设置")
                .font(.system(size: 13.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer()
            Text("⌘ ,")
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
        }
        .padding(.horizontal, 14)
        .padding(.top, 34)
        .padding(.bottom, 12)
        .help("启明星 v\(supervisor.appVersion)")
    }

    private func navSection(_ title: String, items: [SettingsSection]) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textTertiary)
                .padding(.horizontal, 14)
                .padding(.top, 14)
                .padding(.bottom, 4)

            ForEach(items) { item in
                navButton(item)
            }
        }
    }

    private func navButton(_ item: SettingsSection) -> some View {
        let selected = store.selectedSection == item
        return Button {
            store.selectedSection = item
        } label: {
            HStack(spacing: 8) {
                Image(systemName: item.iconName)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                    .frame(width: 18, alignment: .center)
                Text(item.title)
                    .font(.system(size: 13, weight: selected ? .medium : .regular))
                    .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 10)
            .frame(height: 34)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surface : .clear)
                    .shadow(color: selected ? Color.black.opacity(0.05) : .clear, radius: 2, y: 1)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.75)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 10)
    }

    private var detailHeader: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(store.selectedSection.title)
                    .font(.system(size: 22, weight: .bold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text(store.selectedSection.subtitle)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            Spacer()
            HStack(spacing: 6) {
                StatusDot(color: brainClient.phase == .connected ? QMXTheme.success : QMXTheme.warning, size: 6)
                Text(brainClient.phase == .connected ? "已连接" : "重连中")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
        }
        .padding(.horizontal, 24)
        .padding(.top, 18)
        .padding(.bottom, 14)
    }

    private var showsSaveFooterButton: Bool {
        store.selectedSection != .general
            && store.selectedSection != .mcp
            && store.selectedSection != .skills
            && store.selectedSection != .workerProfiles
    }

    private var footer: some View {
        HStack(spacing: 12) {
            Text("启明星 macOS v\(supervisor.appVersion) · 本地优先")
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
                .lineLimit(1)

            Spacer()

            Text(
                store.statusMessage.isEmpty
                    ? (showsSaveFooterButton ? "密钥仅本机私密存储" : "所有配置实时写入本地磁盘")
                    : store.statusMessage
            )
            .font(.system(size: 12))
            .foregroundStyle(
                store.statusMessage.contains("失败") || store.statusMessage.contains("请先切换")
                    ? QMXTheme.danger
                    : QMXTheme.textTertiary
            )
            .lineLimit(1)

            if showsSaveFooterButton {
                Button {
                    Task { await saveAll() }
                } label: {
                    HStack(spacing: 6) {
                        if store.isSaving {
                            ProgressView().scaleEffect(0.55)
                        }
                        Text(store.isSaving ? "保存中" : "保存更改")
                    }
                }
                .buttonStyle(.qmxProminent)
                .disabled(store.isSaving)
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
            VStack(spacing: 0) {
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

    private var generalEditorialPane: some View {
        Group {
            editorialSection("运行与外观") {
                editorialRow(
                    title: "外观主题",
                    subtitle: "「浅色」呈现晨雾暖纸，「深色」呈现低蓝光炭墨"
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
                    title: "拖拽文件时晃动鼠标唤出托盘",
                    subtitle: "在 Finder 中拖起文件并左右快速晃动鼠标，将在屏边弹出投喂托盘"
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
                    title: "日历与提醒事项（EventKit）",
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

                editorialRow(title: "运行日志") {
                    Button("在访达中打开") {
                        desktopActions.openLogsDirectory()
                    }
                    .buttonStyle(.qmxSecondary)
                }
            }
        }
    }

    private var generalPane: some View {
        Group {
            Section("运行与外观") {
                Picker("外观主题", selection: $appearanceModeRaw) {
                    ForEach(QMXAppearanceMode.allCases) { mode in
                        Text(mode.label).tag(mode.rawValue)
                    }
                }
                .pickerStyle(.segmented)
                .frame(minHeight: 40)
                .onChange(of: appearanceModeRaw) { newValue in
                    QMXAppearanceMode.apply(QMXAppearanceMode(rawValue: newValue) ?? .system)
                }

                Toggle("开机自动启动启明星", isOn: $store.launchAtLogin)
                    .onChange(of: store.launchAtLogin) { enabled in
                        if #available(macOS 13.0, *), Bundle.main.bundleURL.pathExtension == "app" {
                            if enabled {
                                try? SMAppService.mainApp.register()
                            } else {
                                try? SMAppService.mainApp.unregister()
                            }
                        }
                    }
                    .frame(minHeight: 40)

                Toggle("状态提示音", isOn: $store.earconsEnabled)
                    .frame(minHeight: 40)
                Toggle(isOn: $dragShakeEnabled) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("拖拽文件时晃动鼠标唤出托盘")
                        Text("开启后，在 Finder 等应用中拖起文件并左右快速晃动鼠标，将在屏边自动弹出投喂托盘")
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }
                .onChange(of: dragShakeEnabled) { enabled in
                    NotificationCenter.default.post(name: .qmxDragShakeSettingChanged, object: enabled)
                }
                .padding(.vertical, 2)
            }

            Section("回答显示") {
                Picker("回答字体大小", selection: $answerFontSize) {
                    Text("小 · 14").tag(14.0)
                    Text("标准 · 16").tag(16.0)
                    Text("大 · 18").tag(18.0)
                    Text("特大 · 20").tag(20.0)
                }
                .pickerStyle(.segmented)
                .frame(minHeight: 40)

                Text("启明星支持 Markdown 排版、行内代码与表格速览。")
                    .font(.system(size: answerFontSize))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 6)
                    .help("回答在 Quick Entry 中的显示字号")

                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("回答超过 \(answerMaxLines) 行后固定高度")
                            .font(.system(size: 13))
                        Spacer()
                        Text("滚动查看")
                            .font(.system(size: 11))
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
                .padding(.vertical, 4)
                .help("不超过该行数时完整展示；超过后固定高度并允许滚动。")
            }

            Section("通知与提示") {
                Toggle("显示应用内毛玻璃提示弹窗", isOn: $inAppToastEnabled)
                    .frame(minHeight: 38)

                Toggle(isOn: $nativeNotificationsEnabled) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("同步推送 macOS 原生系统通知")
                        Text("通过通知中心横幅推送结果与权限提醒，点击「查看结果」可直接回到启明星")
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }
                .padding(.vertical, 2)

                HStack(spacing: 10) {
                    StatusDot(
                        color: desktopActions.notificationAuthState.isReady
                            ? QMXTheme.success
                            : (desktopActions.notificationAuthState == .denied ? QMXTheme.warning : QMXTheme.textTertiary),
                        size: 7
                    )
                    VStack(alignment: .leading, spacing: 2) {
                        Text("macOS 通知权限")
                            .font(.system(size: 13))
                        Text(desktopActions.notificationAuthState.displayLabel)
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    Spacer()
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
                .padding(.vertical, 2)
            }

            Section("系统权限") {
                HStack(spacing: 14) {
                    DraggableAppBundleIcon(size: 44)
                        .frame(width: 44, height: 44)
                        .padding(6)
                        .background(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .fill(QMXTheme.surfaceRaised)
                                .allowsHitTesting(false)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .strokeBorder(QMXTheme.accent.opacity(0.45), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                                .allowsHitTesting(false)
                        )

                    VStack(alignment: .leading, spacing: 3) {
                        Text("拖放「启明星」图标到系统设置即可授权")
                            .font(.system(size: 13, weight: .medium))
                        Text("按住左侧应用图标，直接拖入系统设置的「辅助功能」或「屏幕录制」列表中；也可点击右侧「拖放授权」打开置顶引导卡片")
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer()
                    Button("刷新") {
                        refreshSystemPermissionStatuses()
                    }
                    .buttonStyle(.qmxSecondary)
                }
                .padding(.vertical, 4)

                permissionStatusRow(
                    title: "辅助功能（原位替换 / 划词）",
                    granted: accessibilityGranted,
                    actionTitle: accessibilityGranted ? "已就绪" : "拖放授权"
                ) {
                    PermissionGuideController.shared.show(for: .accessibility, openSettings: true)
                }

                permissionStatusRow(
                    title: "屏幕录制（圈选看屏 / 截屏）",
                    granted: screenRecordingGranted,
                    actionTitle: screenRecordingGranted ? "已就绪" : "拖放授权"
                ) {
                    PermissionGuideController.shared.show(for: .screenRecording, openSettings: true)
                }

                permissionStatusRow(
                    title: "麦克风与语音识别",
                    granted: microphoneGranted && speechGranted,
                    actionTitle: (microphoneGranted && speechGranted) ? "已就绪" : "请求授权"
                ) {
                    // macOS only lists an app under 隐私与安全性 → 麦克风 after it
                    // has actually asked. Merely opening the settings pane
                    // leaves an un-requested app invisible there.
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

                permissionStatusRow(
                    title: "日历与提醒事项（EventKit）",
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

                HStack {
                    Text("运行日志")
                        .font(.system(size: 13))
                    Spacer()
                    Button("在访达中打开") {
                        desktopActions.openLogsDirectory()
                    }
                    .buttonStyle(.qmxSecondary)
                }
                .frame(minHeight: 40)

                if !brainClient.permissionHint.isEmpty {
                    Text(brainClient.permissionHint)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.warning)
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

    private var knowledgePane: some View {
        Group {
            Section("本地知识库（LLM Wiki）") {
                Toggle("启用本地知识库（LLM Wiki）", isOn: $store.wikiEnabled)
                    .frame(minHeight: 40)
                    .help("Wiki 以本地 Markdown 为唯一事实来源，SQLite 索引可随时重建；私密页不参与自动召回。")
                Toggle("后台任务完成后自动沉淀主题页与日记", isOn: $store.wikiAutoCompile)
                    .disabled(!store.wikiEnabled)
                    .frame(minHeight: 40)

                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("存储目录")
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text(store.wikiRootDir.isEmpty ? "默认（应用支持目录）" : store.wikiRootDir)
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    Spacer(minLength: 8)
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
                .frame(minHeight: 44)

                DisclosureGroup("沉淀与召回门槛") {
                    settingThresholdRow(
                        "读取导航最低 Noul",
                        value: $store.wikiReadMinNoul,
                        range: 0.30...1.0,
                        step: 0.05,
                        format: "%.2f"
                    )
                    settingThresholdRow(
                        "自动沉淀最低 Noul",
                        value: $store.wikiWriteMinNoul,
                        range: 0.30...1.0,
                        step: 0.05,
                        format: "%.2f"
                    )
                    settingThresholdRow(
                        "写入日记最低 Noul",
                        value: $store.wikiJournalMinNoul,
                        range: 0.30...1.0,
                        step: 0.05,
                        format: "%.2f"
                    )
                }
                .font(.system(size: 12))
                .disabled(!store.wikiEnabled)
            }

            Section("后台任务认知引擎") {
                Toggle("重启后自动恢复中断的后台任务", isOn: $store.autoResumeTasks)
                    .frame(minHeight: 40)
                    .help("开启时只读/排队任务从检查点续跑；写操作中断后仍会转为等待审批，绝不静默重放。关闭时所有中断任务保持挂起。")
                Toggle("任务执行前自动规划（Planner）", isOn: $store.planEnabled)
                    .frame(minHeight: 40)
                    .help("先产出可核对的步骤计划，执行中允许按证据显式重规划。")
                Toggle("交付前独立语义验收（Critic）", isOn: $store.criticEnabled)
                    .frame(minHeight: 40)
                    .help("用确定性检查 + 独立 Critic 验收交付；不通过时最多触发有限返工。")
                Toggle("只读工具并行执行", isOn: $store.parallelReadonlyTools)
                    .frame(minHeight: 40)
                    .help("同一批只读工具并行，写工具仍串行并保持有序回写。")
                Toggle("启用停滞看门狗（Watchdog）", isOn: $store.watchdogEnabled)
                    .frame(minHeight: 40)
                    .help("长时间无进展时先做一次低成本停滞判断，再决定继续、重规划或中止。")
            }

            Section("Python 代码沙箱（python_sandbox）") {
                Toggle("启用本地 Python 数据分析沙箱", isOn: $store.sandboxEnabled)
                    .frame(minHeight: 40)
                Toggle("强制 macOS Seatbelt 内核隔离（fail-closed）", isOn: $store.sandboxUseSeatbelt)
                    .disabled(!store.sandboxEnabled)
                    .frame(minHeight: 40)
                Text("开启后拒绝联网与越界读取；若系统隔离不可用则直接拦截，绝不降级裸跑。")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Section("今日用量概览") {
                todayUsageCard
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
                title: "前缀缓存命中率",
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
                        .font(.system(size: 10.5, weight: .semibold))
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
                .font(.system(size: 10))
                .foregroundStyle(QMXTheme.textTertiary)
            HStack(spacing: 2) {
                Text(value)
                    .font(.system(size: 13, weight: .semibold, design: .monospaced))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .monospacedDigit()
                if !unit.isEmpty {
                    Text(unit)
                        .font(.system(size: 10))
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

    private var routingPane: some View {
        let deepseekReady = store.providers.first(where: { $0.name == "deepseek" })?.hasKey == true
            || store.chatSlot.provider == "deepseek"
        let geminiReady = store.providers.first(where: { $0.name == "gemini" })?.hasKey == true
            || store.chatSlot.provider == "gemini"
        return Group {
            if store.providers.allSatisfy({ !$0.hasKey }) || store.chatSlot.model.isEmpty {
                Section("开始使用") {
                    Text("先在下方服务商卡片填写 API Key，点击「刷新模型」获取列表，再在「能力路由」中选择对话模型。")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.vertical, 6)
                }
            }

            Section {
                ForEach($store.providers) { $prov in
                    providerCard($prov)
                        .padding(.vertical, 4)
                }

                HStack(spacing: 8) {
                    Button {
                        showingCustomProvider = true
                    } label: {
                        Label("添加自定义厂商", systemImage: "plus")
                            .font(.system(size: 12, weight: .medium))
                    }
                    .buttonStyle(.qmxSecondary)

                    Spacer()
                }
                .frame(minHeight: 40)
            } header: {
                HStack(spacing: 8) {
                    Text("服务商与 API Key")
                    Spacer()
                    Button {
                        showingCustomProvider = true
                    } label: {
                        Label("自定义", systemImage: "plus")
                            .font(.system(size: 10.5, weight: .medium))
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(QMXTheme.accent)
                }
            }

            Section("对话与感知") {
                slotRow("对话", slot: $store.chatSlot, kind: .chat, showVoice: false)
                slotRow("识图 / 看屏 / OCR", slot: $store.visionSlot, kind: .vision, showVoice: false)
                slotRow("后台快任务", slot: $store.fastSlot, kind: .fast, showVoice: false)
            }

            Section("后台执行与认知") {
                HStack {
                    Toggle("后台 Worker 跟随对话模型", isOn: $store.workerFollowsChat)
                        .onChange(of: store.workerFollowsChat) { follows in
                            if !follows && store.workerSlot.provider.isEmpty {
                                store.workerSlot = store.chatSlot
                            }
                        }
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 40)
                if !store.workerFollowsChat {
                    slotRow("后台执行（Worker）", slot: $store.workerSlot, kind: .fast, showVoice: false)
                }
                HStack {
                    Toggle("规划 / 返工模型跟随 Worker", isOn: $store.plannerFollowsWorker)
                        .onChange(of: store.plannerFollowsWorker) { follows in
                            if !follows && store.plannerSlot.provider.isEmpty {
                                store.plannerSlot = store.workerFollowsChat
                                    ? store.chatSlot
                                    : store.workerSlot
                            }
                        }
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 40)
                .help("规划与 Watchdog/返工阶段可单独使用更强推理模型；关闭后自动回退 Worker -> 对话模型。")
                if !store.plannerFollowsWorker {
                    slotRow("规划 / 返工（Planner）", slot: $store.plannerSlot, kind: .fast, showVoice: false)
                }
                HStack {
                    Toggle("交付验收 Critic 跟随 Worker", isOn: $store.criticFollowsWorker)
                        .onChange(of: store.criticFollowsWorker) { follows in
                            if !follows && store.criticSlot.provider.isEmpty {
                                store.criticSlot = store.workerFollowsChat
                                    ? store.chatSlot
                                    : store.workerSlot
                            }
                        }
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 40)
                .help("独立语义验收可单独指定模型；关闭后自动回退 Worker -> 对话模型。")
                if !store.criticFollowsWorker {
                    slotRow("交付验收（Critic）", slot: $store.criticSlot, kind: .fast, showVoice: false)
                }
            }

            Section("决策快筛（System One）") {
                Toggle("启用独立 System One 决策模型", isOn: $store.decisionCustomModel)
                    .onChange(of: store.decisionCustomModel) { enabled in
                        if enabled && store.decisionSlot.provider.isEmpty {
                            store.decisionSlot = store.fastSlot
                        }
                    }
                    .frame(minHeight: 40)
                    .help("用于 Watchdog 停滞判断、召回精筛与 Critic 快筛。关闭时自动回退后台快任务模型。")

                if store.decisionCustomModel {
                    slotRow("决策模型", slot: $store.decisionSlot, kind: .fast, showVoice: false)
                } else {
                    Text("未单独指定时，自动回退至「后台快任务」模型执行 Watchdog、召回精筛与 Critic 快筛。")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.vertical, 4)
                }

                DisclosureGroup("高级决策阈值") {
                    settingThresholdRow(
                        "单次决策超时",
                        value: $store.decisionTimeout,
                        range: 1...30,
                        step: 1,
                        format: "%.0fs"
                    )
                    settingThresholdRow(
                        "Watchdog 最低置信度",
                        value: $store.watchdogMinConfidence,
                        range: 0.30...0.95,
                        step: 0.05,
                        format: "%.2f"
                    )
                    settingThresholdRow(
                        "召回精筛最低 Noul",
                        value: $store.recallMinNoul,
                        range: 0.30...0.95,
                        step: 0.05,
                        format: "%.2f"
                    )
                    settingThresholdRow(
                        "Critic 快筛最低 Noul",
                        value: $store.criticFastpassNoul,
                        range: 0.50...1.0,
                        step: 0.05,
                        format: "%.2f"
                    )
                    settingThresholdRow(
                        "Critic 快筛最低评分",
                        value: $store.criticFastpassScore,
                        range: 0...5,
                        step: 0.25,
                        format: "%.2f"
                    )
                }
                .font(.system(size: 12))
            }

            Section("语音与生图") {
                HStack {
                    Toggle("图像生成自动探测可用模型", isOn: $store.imageGenAuto)
                        .onChange(of: store.imageGenAuto) { isAuto in
                            if !isAuto && store.imageGenSlot.provider.isEmpty {
                                store.imageGenSlot = store.chatSlot
                            }
                        }
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 40)
                if !store.imageGenAuto {
                    slotRow("图像生成", slot: $store.imageGenSlot, kind: .chat, showVoice: false)
                }
                slotRow("语音识别", slot: $store.asrSlot, kind: .asr, showVoice: false)
                slotRow("语音合成", slot: $store.ttsSlot, kind: .tts, showVoice: true)
            }

            Section("图片搜索") {
                Toggle("启用联网图片搜索", isOn: $store.imageSearchEnabled)
                    .frame(minHeight: 40)
                    .help("未配置 Tavily Key 时自动走 Wikimedia Commons 与 Openverse 免 Key 公开图库，下载后展示在回答下方媒体条。")

                HStack(spacing: 8) {
                    Text("图库来源")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 72, alignment: .leading)
                    Picker("", selection: $store.imageSearchProvider) {
                        Text("自动（优先 Tavily，免 Key 回退公开图库）").tag("auto")
                        Text("Tavily（需 Key）").tag("tavily")
                        Text("Wikimedia Commons（免 Key）").tag("wikimedia")
                        Text("Openverse（免 Key）").tag("openverse")
                    }
                    .labelsHidden()
                    .pickerStyle(.menu)
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 34)

                HStack(spacing: 8) {
                    Text("Tavily Key")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 72, alignment: .leading)
                    SecureField(
                        "",
                        text: $store.imageSearchKey,
                        prompt: Text(store.imageSearchHasKey ? "已配置 \(store.imageSearchMasked)" : "可选：粘贴 Tavily Key（留空自动用免 Key 图库）")
                    )
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12))
                }
                .labelsHidden()
                .frame(minHeight: 34)

                Text("留空 Tavily Key 也可直接搜图；开启“自动”时有 Key 优先走 Tavily，否则自动回退 Wikimedia / Openverse。")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if deepseekReady {
                deepseekCapabilitiesSection
            }
            if geminiReady {
                geminiCapabilitiesSection
            }
            if !deepseekReady || !geminiReady {
                Section("未配置厂商高级选项") {
                    DisclosureGroup("展开配置 DeepSeek / Gemini 专属能力") {
                        if !deepseekReady {
                            deepseekControls
                        }
                        if !geminiReady {
                            geminiControls
                        }
                    }
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                }
            }
        }
    }

    private var deepseekCapabilitiesSection: some View {
        Section("DeepSeek 能力") {
            deepseekControls
        }
    }

    @ViewBuilder
    private var deepseekControls: some View {
        Picker("深度思考", selection: $store.deepseekThinking) {
            Text("自动").tag("auto")
            Text("开启").tag("enabled")
            Text("关闭").tag("disabled")
        }
        .pickerStyle(.segmented)
        .frame(maxWidth: 300)
        .frame(minHeight: 40)

        Picker("思考强度", selection: $store.deepseekEffort) {
            Text("默认").tag("")
            Text("低").tag("low")
            Text("高").tag("high")
            Text("最高").tag("max")
        }
        .pickerStyle(.menu)
        .frame(maxWidth: 180)
        .frame(minHeight: 40)
        .disabled(store.deepseekThinking == "disabled")
        .help("DeepSeek 思考模式下生效；关闭思考后此设置不可用。")

        Toggle("原生联网搜索", isOn: $store.deepseekNativeWeb)
            .frame(minHeight: 40)
            .help("DeepSeek Flash 使用服务端 deepseek_web_search / deepseek_read_url，回答可带来源引用；需在工具设置中开启联网搜索。")

        Toggle("内容安全校验", isOn: $store.deepseekSafety)
            .frame(minHeight: 40)
            .help("按 DeepSeek high 级别审核输入输出；会额外消耗少量安全 token，并可能拒答风险内容。")
    }

    private var geminiCapabilitiesSection: some View {
        Section("Gemini 能力") {
            geminiControls
        }
    }

    @ViewBuilder
    private var geminiControls: some View {
        Picker("思考强度", selection: $store.geminiThinkingLevel) {
            Text("自动").tag("auto")
            Text("低").tag("low")
            Text("中").tag("medium")
            Text("高").tag("high")
            Text("最高").tag("xhigh")
        }
        .pickerStyle(.menu)
        .frame(maxWidth: 180)
        .frame(minHeight: 40)
        .help("Gemini 4 无法完全关闭思考；低/中/高控制推理深度，最高仅 Neon / Hydrogen 支持。")

        Toggle("Google 搜索", isOn: $store.geminiGoogleSearch)
            .frame(minHeight: 40)
            .help("使用 Gemini 原生 googleSearch grounding，回答附带来源；按检索次数计费（每月 5000 次免费，之后 $14/1000 次）。")

        Toggle("网页上下文", isOn: $store.geminiURLContext)
            .frame(minHeight: 40)
            .help("使用 Gemini urlContext 读取消息中的链接；与 Google 搜索一起开启时会合并为服务端工具。")
    }

    private func providerCard(_ prov: Binding<ProviderViewModel>) -> some View {
        let value = prov.wrappedValue
        let statusText = !value.draftApiKey.isEmpty
            ? "待保存"
            : (value.hasKey ? "已配置" : "待配置 Key")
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
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                Text(value.protocolName == "anthropic" ? "Anthropic" : "OpenAI 兼容")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(Capsule().fill(QMXTheme.surfaceMuted))
                Spacer(minLength: 0)
                Text(statusText)
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(statusColor)
                if value.name.hasPrefix("custom_") {
                    Button {
                        providerPendingRemoval = value.name
                    } label: {
                        Image(systemName: "trash")
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 18, height: 18)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("移除自定义厂商")
                }
            }

            HStack(spacing: 8) {
                Text("Base URL")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 64, alignment: .leading)
                TextField("https://…", text: prov.baseURL)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12))
            }
            .labelsHidden()

            HStack(spacing: 8) {
                Text("API Key")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 64, alignment: .leading)
                SecureField(
                    "",
                    text: prov.draftApiKey,
                    prompt: Text(value.hasKey ? "已配置 \(value.keyMasked)" : "输入 API Key")
                )
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12))
            }
            .labelsHidden()

            HStack(spacing: 8) {
                if !value.models.isEmpty {
                    Text("\(value.models.count) 个模型")
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer(minLength: 0)
                Button(isBusy ? "刷新中…" : "刷新模型") {
                    refreshModels(for: value)
                }
                .buttonStyle(.qmxSecondary)
                .disabled(isBusy || !value.isPersisted)
                .help(value.isPersisted ? "从厂商 API 同步最新模型" : "先点击设置页「保存」，再刷新模型")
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
                        .font(.system(size: 10.5))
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
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(QMXTheme.surfaceRaised)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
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
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(1)
                if provider.wrappedValue.modelCapabilities[model]?.isPreview == true {
                    Text("预览")
                        .font(.system(size: 9, weight: .medium))
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(QMXTheme.warning.opacity(0.12)))
                }
                Spacer(minLength: 0)
                Text(provider.wrappedValue.modelCapabilities[model]?.source ?? "manual")
                    .font(.system(size: 9, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            HStack(spacing: 6) {
                Text("上下文")
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("上下文", value: capabilityIntBinding(provider, model, \.contextWindow), format: .number)
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 88)
                Text("输出")
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("输出", value: capabilityIntBinding(provider, model, \.maxOutputTokens), format: .number)
                    .labelsHidden()
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 72)
                Toggle("工具", isOn: capabilityBoolBinding(provider, model, \.supportsTools))
                    .toggleStyle(.checkbox)
                    .font(.system(size: 10.5))
                Toggle("视觉", isOn: capabilityBoolBinding(provider, model, \.supportsVision))
                    .toggleStyle(.checkbox)
                    .font(.system(size: 10.5))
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

            Picker("", selection: providerBinding(slot, kind: kind)) {
                ForEach(store.providers) { p in
                    Text(p.label).tag(p.name)
                }
            }
            .labelsHidden()
            .pickerStyle(.menu)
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
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 74)
                }
            }
            Spacer(minLength: 0)
        }
        .labelsHidden()
        .frame(minHeight: 40)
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

    private var voicePrivacyPane: some View {
        Group {
            Section("隐私") {
                Picker("隐私模式", selection: $store.privacyMode) {
                    Text("关闭").tag("off")
                    Text("仅窗口信息").tag("meta_only")
                    Text("按需看屏").tag("full_on_demand")
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 320)
                .frame(minHeight: 40)
            }

            Section("语音") {
                Toggle("启用语音输入与播报", isOn: $store.audioEnabled)
                    .frame(minHeight: 40)
                Toggle("朗读回答", isOn: Binding(
                    get: { brainClient.ttsEnabled },
                    set: { brainClient.setTTSEnabled($0) }
                ))
                .frame(minHeight: 40)
                .help("关闭后会停止当前播报，并静音后续回答；语音输入不受影响。")
            }
        }
    }

    private var shortcutsPane: some View {
        Section {
            shortcutRow("呼出对话", value: $store.chatInputHotkey, defaultValue: "option+space")
            shortcutRow("按住说话（PTT）", value: $store.pttHotkey, defaultValue: "right_option", allowSingleModifier: true)
            shortcutRow("光标处插入", value: $store.insertAtCursorHotkey, defaultValue: "option+i")
            shortcutRow("投喂口袋", value: $store.dropPocketHotkey, defaultValue: "option+d")
            shortcutRow("屏幕圈选问答", value: $store.spatialLassoHotkey, defaultValue: "option+shift+space")
            shortcutRow("打开工作区", value: $store.workspaceHotkey, defaultValue: "option+w")
            shortcutRow("打开设置", value: $store.settingsHotkey, defaultValue: "option+k")
            shortcutRow("紧急停止", value: $store.cancelHotkey, defaultValue: "option+esc")
        } header: {
            Text("点击按钮即可录制新快捷键；Esc 取消录制")
                .font(.system(size: 11))
                .foregroundStyle(QMXTheme.textTertiary)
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
                allowSingleModifier: allowSingleModifier
            )
        }
        .frame(minHeight: 40)
    }

    private var mcpPane: some View {
        Section {
            HStack {
                Text("已挂载 \(store.mcpServers.count) 个服务")
                    .font(.system(size: 13))
                Spacer()
                Button("刷新") {
                    Task { store.mcpServers = await brainClient.fetchMCPServers() }
                }
                .buttonStyle(.qmxSecondary)
            }
            .frame(minHeight: 40)

            if store.mcpServers.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text("当前未配置第三方 MCP Server")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("可在 config.yaml 的 mcp.servers 中配置 stdio / SSE / HTTP 服务，保存配置并点击右上角「刷新」即可挂载。")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button("打开配置文件") {
                        NSWorkspace.shared.activateFileViewerSelecting([supervisor.configFile])
                    }
                    .buttonStyle(.qmxSecondary)
                }
                .padding(.vertical, 6)
            } else {
                ForEach(store.mcpServers) { srv in
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("\(srv.name) · \(srv.transport)")
                                .font(.system(size: 13, weight: .medium))
                            Text(srv.error.isEmpty ? srv.status : "\(srv.status) \(srv.error)")
                                .font(.system(size: 11))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .lineLimit(1)
                        }
                        Spacer()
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
                    .frame(minHeight: 40)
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

        let payload: [String: Any] = [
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
                "chat": ["provider": store.chatSlot.provider, "model": store.chatSlot.model],
                "vision_ocr": ["provider": store.visionSlot.provider, "model": store.visionSlot.model],
                "fast_utility": ["provider": store.fastSlot.provider, "model": store.fastSlot.model],
                "worker": store.workerFollowsChat
                    ? ["provider": "", "model": ""]
                    : ["provider": store.workerSlot.provider, "model": store.workerSlot.model],
                "worker_planner": store.plannerFollowsWorker
                    ? ["provider": "", "model": ""]
                    : ["provider": store.plannerSlot.provider, "model": store.plannerSlot.model],
                "worker_critic": store.criticFollowsWorker
                    ? ["provider": "", "model": ""]
                    : ["provider": store.criticSlot.provider, "model": store.criticSlot.model],
                "decision": store.decisionCustomModel
                    ? ["provider": store.decisionSlot.provider, "model": store.decisionSlot.model]
                    : ["provider": "", "model": ""],
                "image_gen": store.imageGenAuto
                    ? ["provider": "", "model": ""]
                    : ["provider": store.imageGenSlot.provider, "model": store.imageGenSlot.model],
                "asr": ["provider": store.asrSlot.provider, "model": store.asrSlot.model],
                "tts": ["provider": store.ttsSlot.provider, "model": store.ttsSlot.model, "voice": store.ttsSlot.voice]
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
        }
    }
}

