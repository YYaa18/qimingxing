import AppKit
import SwiftUI

extension Notification.Name {
    static let qmxOpenOnboarding = Notification.Name("com.qimingxing.openOnboarding")
}

@MainActor
final class OnboardingWindowController: NSObject, NSWindowDelegate {
    static let completedDefaultsKey = "qmx.onboarding.completed.v1"

    static var hasCompleted: Bool {
        get { UserDefaults.standard.bool(forKey: completedDefaultsKey) }
        set { UserDefaults.standard.set(newValue, forKey: completedDefaultsKey) }
    }

    private var window: NSWindow?
    private let brainClient: BrainClient
    private let onOpenWorkspace: () -> Void

    init(brainClient: BrainClient, onOpenWorkspace: @escaping () -> Void) {
        self.brainClient = brainClient
        self.onOpenWorkspace = onOpenWorkspace
        super.init()
    }

    func show() {
        if let existing = window {
            NSApp.activate(ignoringOtherApps: true)
            existing.makeKeyAndOrderFront(nil)
            return
        }
        let view = OnboardingRootView(
            brainClient: brainClient,
            onFinish: { [weak self] openWorkspace in
                Self.hasCompleted = true
                self?.close()
                if openWorkspace {
                    self?.onOpenWorkspace()
                }
            }
        )
        let hosting = NSHostingController(rootView: view)
        let win = NSWindow(contentViewController: hosting)
        win.title = "欢迎使用启明星"
        win.styleMask = [.titled, .closable, .fullSizeContentView]
        win.titlebarAppearsTransparent = true
        win.titleVisibility = .hidden
        win.isMovableByWindowBackground = true
        win.setContentSize(NSSize(width: 560, height: 470))
        win.center()
        win.isReleasedWhenClosed = false
        win.delegate = self
        self.window = win
        NSApp.activate(ignoringOtherApps: true)
        win.makeKeyAndOrderFront(nil)
    }

    func close() {
        window?.orderOut(nil)
        window = nil
    }

    func windowWillClose(_ notification: Notification) {
        Self.hasCompleted = true
        window = nil
    }
}

private struct OnboardingProviderPreset: Identifiable {
    let id: String
    let label: String
    let badge: String
    let baseURL: String
    let chatModel: String
    let visionModel: String
    let placeholder: String
}

private struct OnboardingRootView: View {
    @ObservedObject var brainClient: BrainClient
    let onFinish: (Bool) -> Void

    @AppStorage(QMXAppearanceMode.defaultsKey) private var appearanceModeRaw: String = QMXAppearanceMode.system.rawValue
    @State private var step = 0
    @State private var selectedProviderID = "stepfun"
    @State private var apiKey = ""
    @State private var isTesting = false
    @State private var statusText = ""
    @State private var statusIsError = false
    @State private var keySaved = false

    private let presets: [OnboardingProviderPreset] = [
        OnboardingProviderPreset(
            id: "stepfun",
            label: "阶跃星辰 Step Plan",
            badge: "智能路由省钱",
            baseURL: "https://api.stepfun.com/step_plan/v1",
            chatModel: "step-router-v1",
            visionModel: "step-3.7-flash",
            placeholder: "粘贴 StepFun API Key"
        ),
        OnboardingProviderPreset(
            id: "deepseek",
            label: "DeepSeek",
            badge: "国产主力",
            baseURL: "https://api.deepseek.com/v1",
            chatModel: "deepseek-flash",
            visionModel: "deepseek-flash",
            placeholder: "sk-..."
        ),
        OnboardingProviderPreset(
            id: "gemini",
            label: "Google Gemini",
            badge: "多模态长文",
            baseURL: "https://generativelanguage.googleapis.com/v1beta/openai/",
            chatModel: "gemini-4-hydrogen",
            visionModel: "gemini-4-carbon",
            placeholder: "AIza..."
        ),
        OnboardingProviderPreset(
            id: "openai",
            label: "OpenAI",
            badge: "通用兼容",
            baseURL: "https://api.openai.com/v1",
            chatModel: "gpt-4o",
            visionModel: "gpt-4o",
            placeholder: "sk-..."
        ),
    ]

    private var selectedPreset: OnboardingProviderPreset {
        presets.first(where: { $0.id == selectedProviderID }) ?? presets[0]
    }

    var body: some View {
        VStack(spacing: 0) {
            // Header
            HStack(spacing: 8) {
                MorningStarMark(size: 14, color: QMXTheme.textPrimary)
                Text("启明星 · 60 秒快速上手")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Text("\(step + 1) / 3")
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                Button("跳过") {
                    onFinish(false)
                }
                .buttonStyle(.plain)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textSecondary)
                .padding(.leading, 8)
            }
            .padding(.horizontal, 24)
            .padding(.top, 26)
            .padding(.bottom, 14)

            Divider().opacity(0.55)

            // Body
            Group {
                switch step {
                case 0:
                    appearanceStep
                case 1:
                    modelStep
                default:
                    readyStep
                }
            }
            .padding(.horizontal, 28)
            .padding(.vertical, 22)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)

            Divider().opacity(0.55)

            // Footer
            HStack {
                if step > 0 {
                    Button("上一步") {
                        step -= 1
                    }
                    .buttonStyle(.qmxSecondary)
                }
                Spacer()
                if step < 2 {
                    Button(step == 1 && !keySaved && apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "稍后配置" : "下一步") {
                        step += 1
                    }
                    .buttonStyle(.qmxProminent)
                } else {
                    Button("打开工作台并开始") {
                        onFinish(true)
                    }
                    .buttonStyle(.qmxProminent)
                }
            }
            .padding(.horizontal, 24)
            .frame(height: 54)
            .background(QMXTheme.listSurface)
        }
        .frame(width: 560, height: 470)
        .background(QMXTheme.surface)
    }

    private var appearanceStep: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 6) {
                Text("选择你的工作台外观")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("随时可在「设置 (⌘,)」切换。默认支持 Graphite 精密暗色与 Crisp Paper 清爽浅色。")
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textSecondary)
            }

            HStack(spacing: 10) {
                ForEach(QMXAppearanceMode.allCases) { mode in
                    let selected = appearanceModeRaw == mode.rawValue
                    Button {
                        appearanceModeRaw = mode.rawValue
                        QMXAppearanceMode.apply(mode)
                    } label: {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack {
                                Circle()
                                    .fill(selected ? QMXTheme.accent : QMXTheme.textTertiary.opacity(0.4))
                                    .frame(width: 7, height: 7)
                                Spacer()
                            }
                            Text(mode.label)
                                .font(.system(size: 13.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textPrimary)
                            Text(mode == .dark ? "Herdr Graphite" : (mode == .light ? "Crisp Paper" : "随 macOS 自动切换"))
                                .font(.system(size: 11.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .padding(14)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(selected ? QMXTheme.surfaceRaised : QMXTheme.listSurface)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .strokeBorder(selected ? QMXTheme.accent : QMXTheme.borderSubtle, lineWidth: selected ? 1.25 : 0.75)
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.top, 6)
        }
    }

    private var modelStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 5) {
                Text("接入 1 个主力模型")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("密钥仅保存在本机，不会上传任何第三方。支持阶跃星辰 Step Plan 智能路由。")
                    .font(.system(size: 12.5))
                    .foregroundStyle(QMXTheme.textSecondary)
            }

            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 8) {
                ForEach(presets) { preset in
                    let selected = selectedProviderID == preset.id
                    Button {
                        selectedProviderID = preset.id
                        statusText = ""
                        keySaved = false
                    } label: {
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 6) {
                                Text(preset.label)
                                    .font(.system(size: 13, weight: .semibold))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                Spacer(minLength: 4)
                                Text(preset.badge)
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textTertiary)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(
                                        RoundedRectangle(cornerRadius: 4, style: .continuous)
                                            .fill(selected ? QMXTheme.accentSoft : QMXTheme.surfaceRaised)
                                    )
                            }
                            Text("对话：\(preset.chatModel)")
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .lineLimit(1)
                        }
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(selected ? QMXTheme.surfaceRaised : QMXTheme.listSurface)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .strokeBorder(selected ? QMXTheme.accent : QMXTheme.borderSubtle, lineWidth: selected ? 1.25 : 0.75)
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }

            HStack(spacing: 8) {
                SecureField(selectedPreset.placeholder, text: $apiKey)
                    .textFieldStyle(.plain)
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(.horizontal, 10)
                    .frame(height: 32)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(QMXTheme.field)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                    )

                Button(isTesting ? "验证中…" : "测连通并保存") {
                    Task { await verifyAndSaveKey() }
                }
                .buttonStyle(.qmxProminent)
                .disabled(isTesting || apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            if !statusText.isEmpty {
                Text(statusText)
                    .font(.system(size: 12))
                    .foregroundStyle(statusIsError ? QMXTheme.danger : QMXTheme.success)
                    .lineLimit(2)
            }
        }
    }

    private var readyStep: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 5) {
                Text("一切就绪，记住 3 个快捷键")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("我们已在工作台为你准备好《欢迎使用启明星》活文档与《项目推进看板（示例）》智能表。")
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textSecondary)
            }

            VStack(spacing: 8) {
                shortcutHintRow(keys: "⌥Space", title: "快速对话面板", desc: "任意应用上方秒开提问，支持 @ 引用文档与表格")
                shortcutHintRow(keys: "⌥W", title: "主工作台", desc: "⌘1–⌘5 切换 5 大空间，⌘W 关闭当前标签页")
                shortcutHintRow(keys: "⌘K", title: "全局命令面板", desc: "跨文档、智能表、对话搜索或一键新建")
            }
        }
    }

    private func shortcutHintRow(keys: String, title: String, desc: String) -> some View {
        HStack(spacing: 12) {
            Text(keys)
                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                .foregroundStyle(QMXTheme.accent)
                .frame(width: 66, height: 26)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(QMXTheme.accentSoft)
                )
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text(desc)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
        )
    }

    @MainActor
    private func verifyAndSaveKey() async {
        let trimmed = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let preset = selectedPreset
        isTesting = true
        statusText = "正在测试 \(preset.label) 连通性…"
        statusIsError = false
        defer { isTesting = false }

        let (ok, testMsg) = await brainClient.testProvider([
            "provider_id": preset.id,
            "base_url": preset.baseURL,
            "api_key": trimmed,
            "protocol": "openai_compatible",
        ])
        guard ok else {
            statusText = "连通性测试未通过：\(testMsg)"
            statusIsError = true
            return
        }

        let payload: [String: Any] = [
            "providers": [
                preset.id: [
                    "label": preset.label,
                    "protocol": "openai_compatible",
                    "base_url": preset.baseURL,
                    "api_key": trimmed,
                    "auth_required": true,
                ]
            ],
            "model_routing": [
                "chat": ["provider": preset.id, "model": preset.chatModel],
                "fast_utility": ["provider": preset.id, "model": preset.chatModel],
                "vision_ocr": ["provider": preset.id, "model": preset.visionModel],
            ],
        ]
        let (saved, saveMsg) = await brainClient.saveSettings(payload)
        if saved {
            keySaved = true
            statusText = "已连通并设为默认主力模型（\(preset.chatModel)）"
            statusIsError = false
        } else {
            statusText = "保存失败：\(saveMsg)"
            statusIsError = true
        }
    }
}
