import AppKit
import SwiftUI

extension Notification.Name {
    static let qmxOpenOnboarding = Notification.Name("com.qimingxing.openOnboarding")
}

// MARK: - Editorial Monochrome Palette (Stitch: MorningStar Design System)

private enum OnboardingPalette {
    private static func dynamic(light: NSColor, dark: NSColor) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return isDark ? dark : light
        })
    }

    private static func hex(_ rgb: UInt32, alpha: CGFloat = 1.0) -> NSColor {
        let r = CGFloat((rgb >> 16) & 0xFF) / 255.0
        let g = CGFloat((rgb >> 8) & 0xFF) / 255.0
        let b = CGFloat(rgb & 0xFF) / 255.0
        return NSColor(srgbRed: r, green: g, blue: b, alpha: alpha)
    }

    static let surface = dynamic(light: hex(0xFDF8F8), dark: hex(0x141313))
    static let surfaceLowest = dynamic(light: hex(0xFFFFFF), dark: hex(0x0E0E0E))
    static let surfaceLow = dynamic(light: hex(0xF7F3F2), dark: hex(0x1C1B1C))
    static let surfaceContainer = dynamic(light: hex(0xF1EDED), dark: hex(0x201F20))
    static let onSurface = dynamic(light: hex(0x1C1B1C), dark: hex(0xE5E2E1))
    static let onSurfaceVariant = dynamic(light: hex(0x47464B), dark: hex(0xC8C5CB))
    static let outlineVariant = dynamic(light: hex(0xC8C5CB), dark: hex(0x47464B))
    static let primary = dynamic(light: hex(0x000000), dark: hex(0xE5E2E1))
    static let primaryHover = dynamic(light: hex(0x1B1B1E), dark: hex(0xC8C5CA))
    static let onPrimary = dynamic(light: hex(0xFFFFFF), dark: hex(0x141313))
    static let ink = dynamic(light: hex(0x111111), dark: hex(0xE5E2E1))
}

// Uses shared MorningStarShape from DesignSystem.swift

// MARK: - Window Controller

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
            positionTrafficLights(in: existing)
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
        win.title = "启明星"
        win.styleMask = [.titled, .closable, .miniaturizable, .fullSizeContentView]
        win.titlebarAppearsTransparent = true
        win.titleVisibility = .hidden
        win.isMovableByWindowBackground = true
        win.setContentSize(NSSize(width: 880, height: 590))
        win.center()
        win.isReleasedWhenClosed = false
        win.delegate = self
        self.window = win
        NSApp.activate(ignoringOtherApps: true)
        win.makeKeyAndOrderFront(nil)
        positionTrafficLights(in: win)
    }

    func close() {
        window?.orderOut(nil)
        window = nil
    }

    func windowWillClose(_ notification: Notification) {
        Self.hasCompleted = true
        window = nil
    }

    func windowDidBecomeKey(_ notification: Notification) {
        if let win = window {
            positionTrafficLights(in: win)
        }
    }

    private func positionTrafficLights(in win: NSWindow) {
        let buttons: [NSWindow.ButtonType] = [.closeButton, .miniaturizeButton, .zoomButton]
        guard let closeBtn = win.standardWindowButton(.closeButton),
              let titlebar = closeBtn.superview else { return }
        let startX: CGFloat = 22
        let spacing: CGFloat = 20
        let topOffset: CGFloat = 22
        let y = titlebar.bounds.height - topOffset - closeBtn.frame.height
        for (idx, type) in buttons.enumerated() {
            guard let btn = win.standardWindowButton(type) else { continue }
            var frame = btn.frame
            frame.origin.x = startX + CGFloat(idx) * spacing
            frame.origin.y = y
            btn.frame = frame
        }
    }
}

// MARK: - Provider Presets

private struct OnboardingProviderPreset: Identifiable {
    let id: String
    let label: String
    let badge: String
    let baseURL: String
    let chatModel: String
    let visionModel: String
    let placeholder: String
}

// MARK: - Editorial Welcome Root View

private struct OnboardingRootView: View {
    @ObservedObject var brainClient: BrainClient
    let onFinish: (Bool) -> Void

    @AppStorage(QMXAppearanceMode.defaultsKey) private var appearanceModeRaw: String = QMXAppearanceMode.system.rawValue
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showSetupStage = false
    @State private var appeared = false
    @State private var hoveredButtonID: String? = nil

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
            // Subtle macOS Top Bar
            HStack(alignment: .center) {
                Text("MORNINGSTAR · MACOS")
                    .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                    .tracking(0.8)
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    .padding(.leading, 68)

                Spacer()

                Button {
                    onFinish(true)
                } label: {
                    Text("打开最近空间")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(OnboardingPalette.onSurface)
                        .padding(.horizontal, 18)
                        .frame(height: 36)
                        .background(
                            Capsule(style: .continuous)
                                .fill(hoveredButtonID == "recent" ? OnboardingPalette.surfaceContainer : OnboardingPalette.surfaceLow)
                        )
                        .overlay(
                            Capsule(style: .continuous)
                                .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                        )
                        .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .onHover { inside in
                    hoveredButtonID = inside ? "recent" : (hoveredButtonID == "recent" ? nil : hoveredButtonID)
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 20)

            Spacer(minLength: 16)

            // Main Stage (Hero Welcome <-> Inline Quick Setup)
            Group {
                if showSetupStage {
                    quickSetupStage
                        .transition(
                            reduceMotion
                                ? .opacity
                                : .asymmetric(
                                    insertion: .move(edge: .trailing).combined(with: .opacity),
                                    removal: .move(edge: .leading).combined(with: .opacity)
                                )
                        )
                } else {
                    heroWelcomeStage
                        .transition(
                            reduceMotion
                                ? .opacity
                                : .asymmetric(
                                    insertion: .move(edge: .leading).combined(with: .opacity),
                                    removal: .move(edge: .trailing).combined(with: .opacity)
                                )
                        )
                }
            }
            .padding(.horizontal, 44)
            .animation(
                reduceMotion ? .linear(duration: 0.12) : .timingCurve(0.2, 0.0, 0.0, 1.0, duration: 0.32),
                value: showSetupStage
            )

            Spacer(minLength: 16)

            // Quiet macOS Footer
            HStack {
                Text("本地优先 · 纯净专注工作区")
                    .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                    .tracking(0.4)
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                Spacer()
                Text("V1.0 FOR MACOS")
                    .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                    .tracking(0.5)
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
            }
            .padding(.horizontal, 36)
            .padding(.bottom, 24)
        }
        .frame(width: 880, height: 590)
        .background(OnboardingPalette.surface)
        .ignoresSafeArea(.container, edges: .top)
        .onAppear {
            if reduceMotion {
                appeared = true
            } else {
                withAnimation(.timingCurve(0.2, 0.0, 0.0, 1.0, duration: 0.36)) {
                    appeared = true
                }
            }
        }
    }

    // MARK: Hero Welcome Stage (1-to-1 Stitch Editorial Layout)

    private var heroWelcomeStage: some View {
        HStack(alignment: .center, spacing: 44) {
            // Left: Editorial brand introduction & primary actions (7/12)
            VStack(alignment: .leading, spacing: 26) {
                VStack(alignment: .leading, spacing: 14) {
                    Text("启明星")
                        .font(.system(size: 44, weight: .semibold, design: .serif))
                        .tracking(-0.5)
                        .foregroundStyle(OnboardingPalette.onSurface)

                    Text("在安静的推演中，看见思维之光")
                        .font(.system(size: 22, weight: .semibold, design: .serif))
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)

                    Text("为深度思考者打造的桌面端智能伙伴。将零散的灵感收敛为清晰脉络，在无干扰的画布与对话中持续拓展思路。")
                        .font(.system(size: 15, weight: .regular))
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                        .lineSpacing(6)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, 2)
                }

                // Pill CTA Buttons
                HStack(spacing: 12) {
                    Button {
                        if brainClient.profiles.isEmpty && !keySaved {
                            showSetupStage = true
                        } else {
                            onFinish(true)
                        }
                    } label: {
                        HStack(spacing: 8) {
                            Text("开启思考")
                                .font(.system(size: 14, weight: .medium))
                            Image(systemName: "arrow.right")
                                .font(.system(size: 13, weight: .semibold))
                        }
                        .foregroundStyle(OnboardingPalette.onPrimary)
                        .padding(.horizontal, 28)
                        .frame(height: 44)
                        .background(
                            Capsule(style: .continuous)
                                .fill(hoveredButtonID == "start" ? OnboardingPalette.primaryHover : OnboardingPalette.primary)
                        )
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .onHover { inside in
                        hoveredButtonID = inside ? "start" : (hoveredButtonID == "start" ? nil : hoveredButtonID)
                    }

                    Button {
                        showSetupStage = true
                    } label: {
                        Text("快速配置")
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(OnboardingPalette.onSurface)
                            .padding(.horizontal, 22)
                            .frame(height: 44)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(hoveredButtonID == "setup" ? OnboardingPalette.surfaceContainer : OnboardingPalette.surfaceLow)
                            )
                            .overlay(
                                Capsule(style: .continuous)
                                    .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                            )
                            .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .onHover { inside in
                        hoveredButtonID = inside ? "setup" : (hoveredButtonID == "setup" ? nil : hoveredButtonID)
                    }
                }

                // Quiet Keyboard Hints
                HStack(spacing: 22) {
                    Text("⌘ N 新建思考")
                    Text("⌘ K 快速唤起")
                    Text("⌥ Space 随时对话")
                }
                .font(.system(size: 12, weight: .medium, design: .monospaced))
                .tracking(0.3)
                .foregroundStyle(OnboardingPalette.onSurfaceVariant.opacity(0.88))
                .padding(.top, 4)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .opacity(appeared ? 1 : 0)
            .offset(y: appeared ? 0 : 10)

            // Right: Flagship calligraphic mark & two core thinking pillars (5/12)
            VStack(spacing: 14) {
                ZStack {
                    RoundedRectangle(cornerRadius: 24, style: .continuous)
                        .fill(OnboardingPalette.surfaceLowest)
                        .overlay(
                            RoundedRectangle(cornerRadius: 24, style: .continuous)
                                .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                        )
                    MorningStarMark(size: 124, color: OnboardingPalette.ink)
                }
                .frame(height: 232)

                VStack(spacing: 10) {
                    thinkingPillarCard(
                        icon: "lightbulb",
                        title: "灵感梳理",
                        subtitle: "将碎片想法整理为可推演的结构"
                    )
                    thinkingPillarCard(
                        icon: "safari",
                        title: "思维引路",
                        subtitle: "通过启发式追问打开新的思考维度"
                    )
                }
            }
            .frame(width: 336)
            .opacity(appeared ? 1 : 0)
            .offset(y: appeared ? 0 : 14)
        }
    }

    private func thinkingPillarCard(icon: String, title: String, subtitle: String) -> some View {
        HStack(alignment: .center, spacing: 14) {
            Image(systemName: icon)
                .font(.system(size: 18, weight: .regular))
                .foregroundStyle(OnboardingPalette.onSurface)
                .frame(width: 24)
            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(OnboardingPalette.onSurface)
                Text(subtitle)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    .lineLimit(2)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 14)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(OnboardingPalette.surfaceLow)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
        )
    }

    // MARK: Inline Quick Setup Stage (Monochrome Editorial Match)

    private var quickSetupStage: some View {
        VStack(alignment: .leading, spacing: 22) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("外观与主力模型")
                        .font(.system(size: 28, weight: .semibold, design: .serif))
                        .foregroundStyle(OnboardingPalette.onSurface)
                    Text("密钥仅保存在本机，随时可在「设置 (⌘,)」中调整。")
                        .font(.system(size: 13.5))
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                }
                Spacer()
                Button {
                    showSetupStage = false
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "arrow.left")
                            .font(.system(size: 11.5, weight: .semibold))
                        Text("返回欢迎页")
                            .font(.system(size: 12.5, weight: .medium))
                    }
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    .padding(.horizontal, 14)
                    .frame(height: 32)
                    .background(
                        Capsule(style: .continuous)
                            .fill(OnboardingPalette.surfaceLow)
                    )
                    .overlay(
                        Capsule(style: .continuous)
                            .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                    )
                }
                .buttonStyle(.plain)
            }

            HStack(alignment: .top, spacing: 24) {
                // Appearance column
                VStack(alignment: .leading, spacing: 10) {
                    Text("工作台外观")
                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    VStack(spacing: 8) {
                        ForEach(QMXAppearanceMode.allCases) { mode in
                            let selected = appearanceModeRaw == mode.rawValue
                            Button {
                                appearanceModeRaw = mode.rawValue
                                QMXAppearanceMode.apply(mode)
                            } label: {
                                HStack(spacing: 10) {
                                    Circle()
                                        .fill(selected ? OnboardingPalette.primary : OnboardingPalette.outlineVariant)
                                        .frame(width: 8, height: 8)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(mode.label)
                                            .font(.system(size: 13.5, weight: .semibold))
                                            .foregroundStyle(OnboardingPalette.onSurface)
                                        Text(mode == .dark ? "深邃炭黑" : (mode == .light ? "温润宣纸白" : "跟随 macOS 自动切换"))
                                            .font(.system(size: 11.5))
                                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                                    }
                                    Spacer()
                                }
                                .padding(.horizontal, 14)
                                .padding(.vertical, 11)
                                .background(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .fill(selected ? OnboardingPalette.surfaceLowest : OnboardingPalette.surfaceLow)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .strokeBorder(selected ? OnboardingPalette.primary : OnboardingPalette.outlineVariant, lineWidth: selected ? 1.5 : 1)
                                )
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .frame(width: 230)

                // Model provider column
                VStack(alignment: .leading, spacing: 10) {
                    Text("接入主力模型")
                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)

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
                                            .foregroundStyle(OnboardingPalette.onSurface)
                                            .lineLimit(1)
                                        Spacer(minLength: 4)
                                        Text(preset.badge)
                                            .font(.system(size: 10.5, weight: .medium))
                                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 2)
                                            .background(
                                                Capsule(style: .continuous)
                                                    .fill(OnboardingPalette.surfaceContainer)
                                            )
                                    }
                                    Text(preset.chatModel)
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                                        .lineLimit(1)
                                }
                                .padding(11)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .fill(selected ? OnboardingPalette.surfaceLowest : OnboardingPalette.surfaceLow)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .strokeBorder(selected ? OnboardingPalette.primary : OnboardingPalette.outlineVariant, lineWidth: selected ? 1.5 : 1)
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
                            .foregroundStyle(OnboardingPalette.onSurface)
                            .padding(.horizontal, 12)
                            .frame(height: 38)
                            .background(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .fill(OnboardingPalette.surfaceLowest)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                            )

                        Button {
                            Task { await verifyAndSaveKey() }
                        } label: {
                            Text(isTesting ? "验证中…" : "测连通并保存")
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(OnboardingPalette.onPrimary)
                                .padding(.horizontal, 16)
                                .frame(height: 38)
                                .background(
                                    Capsule(style: .continuous)
                                        .fill(OnboardingPalette.primary)
                                )
                        }
                        .buttonStyle(.plain)
                        .opacity(isTesting || apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? 0.4 : 1)
                        .disabled(isTesting || apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }

                    if !statusText.isEmpty {
                        Text(statusText)
                            .font(.system(size: 12))
                            .foregroundStyle(statusIsError ? QMXTheme.danger : QMXTheme.success)
                            .lineLimit(2)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            HStack {
                Spacer()
                Button {
                    onFinish(true)
                } label: {
                    HStack(spacing: 7) {
                        Text("进入工作台")
                            .font(.system(size: 14, weight: .medium))
                        Image(systemName: "arrow.right")
                            .font(.system(size: 12.5, weight: .semibold))
                    }
                    .foregroundStyle(OnboardingPalette.onPrimary)
                    .padding(.horizontal, 26)
                    .frame(height: 42)
                    .background(
                        Capsule(style: .continuous)
                            .fill(OnboardingPalette.primary)
                    )
                }
                .buttonStyle(.plain)
            }
        }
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
