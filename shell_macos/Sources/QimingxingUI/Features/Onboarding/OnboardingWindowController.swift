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

// MARK: - Welcome Action Plan (Unconfigured vs Configured)

struct OnboardingActionPlan: Equatable {
    let hasConfiguredModel: Bool
    let statusBadgeText: String
    let primaryActionTitle: String
    let topRightActionTitle: String
    let canSkipSetup: Bool

    static func resolve(profiles: [ProfileMeta], activeProfile: String, keySaved: Bool) -> OnboardingActionPlan {
        let configured = keySaved || !profiles.isEmpty
        if configured {
            let modelName = profiles.first(where: { $0.name == activeProfile })?.displayModelName
                ?? profiles.first?.displayModelName
                ?? "已接入模型"
            return OnboardingActionPlan(
                hasConfiguredModel: true,
                statusBadgeText: "模型已就绪 · \(modelName)（真实处理）",
                primaryActionTitle: "继续上次工作",
                topRightActionTitle: "调整模型配置",
                canSkipSetup: false
            )
        }
        return OnboardingActionPlan(
            hasConfiguredModel: false,
            statusBadgeText: "未配置模型 · 可先看本地示例或跳过配置",
            primaryActionTitle: "用自己的资料开始",
            topRightActionTitle: "跳过配置，直接进入",
            canSkipSetup: true
        )
    }
}

// MARK: - Editorial Welcome Root View

private struct OnboardingRootView: View {
    @ObservedObject var brainClient: BrainClient
    let onFinish: (Bool) -> Void

    @AppStorage(QMXAppearanceMode.defaultsKey) private var appearanceModeRaw: String = QMXAppearanceMode.system.rawValue
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showSetupStage = false
    @State private var showSampleStage = false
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

    private var actionPlan: OnboardingActionPlan {
        OnboardingActionPlan.resolve(
            profiles: brainClient.profiles,
            activeProfile: brainClient.activeProfile,
            keySaved: keySaved
        )
    }

    static var versionFooterLabel: String {
        let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !raw.isEmpty {
            return "V\(raw.uppercased()) FOR MACOS"
        }
        return "FOR MACOS"
    }

    var body: some View {
        let plan = actionPlan
        return VStack(spacing: 0) {
            // Subtle macOS Top Bar
            HStack(alignment: .center) {
                Text("MORNINGSTAR · MACOS")
                    .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                    .tracking(0.8)
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    .padding(.leading, 68)

                Spacer()

                if !showSetupStage && !showSampleStage {
                    Button {
                        if plan.hasConfiguredModel {
                            showSetupStage = true
                        } else {
                            onFinish(true)
                        }
                    } label: {
                        Text(plan.topRightActionTitle)
                            .font(QMXTypography.label)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                            .padding(.horizontal, 14)
                            .frame(height: 32)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(hoveredButtonID == "topRight" ? OnboardingPalette.surfaceContainer : .clear)
                            )
                            .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .onHover { inside in
                        hoveredButtonID = inside ? "topRight" : (hoveredButtonID == "topRight" ? nil : hoveredButtonID)
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 20)

            Spacer(minLength: 14)

            // Main Stage (Hero Welcome <-> Inline Sample Preview <-> Inline Quick Setup)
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
                } else if showSampleStage {
                    sampleDeliverableStage
                        .transition(
                            reduceMotion
                                ? .opacity
                                : .asymmetric(
                                    insertion: .move(edge: .trailing).combined(with: .opacity),
                                    removal: .move(edge: .leading).combined(with: .opacity)
                                )
                        )
                } else {
                    heroWelcomeStage(plan: plan)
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
            .animation(
                reduceMotion ? .linear(duration: 0.12) : .timingCurve(0.2, 0.0, 0.0, 1.0, duration: 0.32),
                value: showSampleStage
            )

            Spacer(minLength: 14)

            // Quiet macOS Footer
            HStack {
                Text("本地优先 · 样例与真实资料完全隔离")
                    .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                    .tracking(0.4)
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                Spacer()
                Text(Self.versionFooterLabel)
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

    // MARK: Hero Welcome Stage (Brand + Real Deliverable Snippet + Single Primary CTA)

    private func heroWelcomeStage(plan: OnboardingActionPlan) -> some View {
        HStack(alignment: .center, spacing: 40) {
            // Left: Editorial brand introduction & single primary action
            VStack(alignment: .leading, spacing: 22) {
                VStack(alignment: .leading, spacing: 12) {
                    Text("启明星")
                        .font(.system(size: 44, weight: .semibold, design: .serif))
                        .tracking(-0.5)
                        .foregroundStyle(OnboardingPalette.onSurface)

                    Text("把零散表格与记录，整理成可核对的成果")
                        .font(.system(size: 21, weight: .semibold, design: .serif))
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)

                    Text("在本地直接整理周报、报表与行动清单，每一项数字都能回溯到原始来源行，冲突与未通过项清晰标注。")
                        .font(QMXTypography.body)
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                        .lineSpacing(5.5)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, 2)

                    HStack(spacing: 6) {
                        Circle()
                            .fill(plan.hasConfiguredModel ? QMXTheme.success : QMXTheme.warning)
                            .frame(width: 7, height: 7)
                        Text(plan.statusBadgeText)
                            .font(QMXTypography.caption)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    }
                    .padding(.top, 2)
                }

                // Single Primary Black CTA + Clear Secondary Paths
                VStack(alignment: .leading, spacing: 14) {
                    Button {
                        if plan.hasConfiguredModel {
                            onFinish(true)
                        } else {
                            showSetupStage = true
                        }
                    } label: {
                        HStack(spacing: 8) {
                            Text(plan.primaryActionTitle)
                                .font(QMXTypography.rowTitle)
                            Image(systemName: "arrow.right")
                                .font(QMXTypography.label)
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

                    // Clearly differentiated secondary choices: 看示例 / 用自己的资料 / 继续上次
                    HStack(spacing: 18) {
                        Button {
                            showSampleStage = true
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: "doc.text.magnifyingglass")
                                    .font(QMXTypography.caption)
                                Text("看本地示例")
                                    .font(QMXTypography.label)
                            }
                            .foregroundStyle(OnboardingPalette.onSurface)
                        }
                        .buttonStyle(.plain)

                        Text("·")
                            .foregroundStyle(OnboardingPalette.outlineVariant)

                        if plan.hasConfiguredModel {
                            Button {
                                onFinish(false)
                                NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: nil)
                            } label: {
                                Text("用自己的资料提问 →")
                                    .font(QMXTypography.label)
                                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                            }
                            .buttonStyle(.plain)
                        } else {
                            Button {
                                onFinish(true)
                            } label: {
                                Text("暂不配置，继续上次 →")
                                    .font(QMXTypography.label)
                                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                // Quiet Keyboard Hints
                HStack(spacing: 20) {
                    Text("⌘ N 新建")
                    Text("⌘ K 跳转")
                    Text("⌥ Space 随时提问")
                }
                .font(QMXTypography.monoLabel)
                .tracking(0.3)
                .foregroundStyle(OnboardingPalette.onSurfaceVariant.opacity(0.82))
                .padding(.top, 2)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .opacity(appeared ? 1 : 0)
            .offset(y: appeared ? 0 : 10)

            // Right: Brand Star Silhouette + Real Deliverable Snippet (clearly marked as sample)
            VStack(spacing: 12) {
                HStack(spacing: 14) {
                    MorningStarMark(size: 64, color: OnboardingPalette.ink)
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 6) {
                            Text("示例成果预览")
                                .font(QMXTypography.label)
                                .foregroundStyle(OnboardingPalette.onSurface)
                            Text("本地样例")
                                .font(QMXTypography.caption)
                                .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(
                                    Capsule(style: .continuous)
                                        .fill(OnboardingPalette.surfaceContainer)
                                )
                        }
                        Text("以下为模拟演示数据，非你的真实文件")
                            .font(QMXTypography.caption)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    }
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                        .fill(OnboardingPalette.surfaceLowest)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                        .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                )

                // Concrete deliverable card replacing abstract selling points
                VStack(alignment: .leading, spacing: 12) {
                    HStack(alignment: .firstTextBaseline) {
                        Text("本周项目周报 · 费用与进度")
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(OnboardingPalette.onSurface)
                        Spacer()
                        Text("合计 ¥25,000")
                            .font(QMXTypography.bodyMono)
                            .fontWeight(.semibold)
                            .monospacedDigit()
                            .foregroundStyle(OnboardingPalette.onSurface)
                    }

                    VStack(spacing: 7) {
                        sampleDeliverableRow(name: "渠道投放复盘", status: "已完成", amount: "¥12,000", completed: true)
                        Divider().opacity(0.45)
                        sampleDeliverableRow(name: "官网视觉改版", status: "已完成", amount: "¥8,000", completed: true)
                        Divider().opacity(0.45)
                        sampleDeliverableRow(name: "线下活动物料", status: "进行中", amount: "¥5,000", completed: false)
                    }

                    HStack(spacing: 6) {
                        Image(systemName: "checkmark.seal")
                            .font(QMXTypography.caption)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                        Text("3 条明细均关联来源行 · 冲突项自动标「待确认」")
                            .font(QMXTypography.caption)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                            .lineLimit(1)
                    }
                    .padding(.top, 2)

                    Button {
                        showSampleStage = true
                    } label: {
                        HStack(spacing: 4) {
                            Text("查看完整示例片段")
                                .font(QMXTypography.label)
                            Image(systemName: "arrow.right")
                                .font(QMXTypography.caption)
                        }
                        .foregroundStyle(OnboardingPalette.onSurface)
                    }
                    .buttonStyle(.plain)
                }
                .padding(16)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                        .fill(OnboardingPalette.surfaceLow)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                        .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                )
            }
            .frame(width: 356)
            .opacity(appeared ? 1 : 0)
            .offset(y: appeared ? 0 : 14)
        }
    }

    private func sampleDeliverableRow(name: String, status: String, amount: String, completed: Bool) -> some View {
        HStack(spacing: 8) {
            Circle()
                .fill(completed ? QMXTheme.success : QMXTheme.warning)
                .frame(width: 6, height: 6)
            Text(name)
                .font(QMXTypography.body)
                .fontWeight(.medium)
                .foregroundStyle(OnboardingPalette.onSurface)
                .lineLimit(1)
            Spacer(minLength: 6)
            Text(status)
                .font(QMXTypography.caption)
                .foregroundStyle(OnboardingPalette.onSurfaceVariant)
            Text(amount)
                .font(QMXTypography.bodyMono)
                .monospacedDigit()
                .foregroundStyle(OnboardingPalette.onSurface)
                .frame(width: 66, alignment: .trailing)
        }
    }

    // MARK: Inline Sample Deliverable Stage (No API Key Required)

    private var sampleDeliverableStage: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 8) {
                        Text("本地示例 · 本周项目周报")
                            .font(.system(size: 26, weight: .semibold, design: .serif))
                            .foregroundStyle(OnboardingPalette.onSurface)
                        Text("模拟样例 · 无需密钥")
                            .font(QMXTypography.caption)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(OnboardingPalette.surfaceContainer)
                            )
                    }
                    Text("展示启明星如何将原始表格与记录整理成可核对的摘要与行动表；不会读取或修改你的本地文件。")
                        .font(QMXTypography.body)
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                }
                Spacer()
                Button {
                    showSampleStage = false
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "arrow.left")
                            .font(QMXTypography.caption)
                        Text("返回欢迎页")
                            .font(QMXTypography.label)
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

            HStack(alignment: .top, spacing: 16) {
                VStack(alignment: .leading, spacing: 10) {
                    Text("项目明细（来源：示例预算表 第 2–4 行）")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    VStack(spacing: 9) {
                        sampleDeliverableRow(name: "渠道投放复盘 · 林静", status: "已完成", amount: "¥12,000", completed: true)
                        Divider().opacity(0.45)
                        sampleDeliverableRow(name: "官网视觉改版 · 陈涛", status: "已完成", amount: "¥8,000", completed: true)
                        Divider().opacity(0.45)
                        sampleDeliverableRow(name: "线下活动物料 · 周明", status: "进行中", amount: "¥5,000", completed: false)
                        Divider().opacity(0.6)
                        HStack {
                            Text("总计（3 项 · 2 完成 / 1 进行中）")
                                .font(QMXTypography.label)
                                .foregroundStyle(OnboardingPalette.onSurface)
                            Spacer()
                            Text("¥25,000")
                                .font(QMXTypography.bodyMono)
                                .fontWeight(.bold)
                                .monospacedDigit()
                                .foregroundStyle(OnboardingPalette.onSurface)
                        }
                    }
                    .padding(14)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                            .fill(OnboardingPalette.surfaceLowest)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                            .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                    )
                }
                .frame(maxWidth: .infinity)

                VStack(alignment: .leading, spacing: 10) {
                    Text("自动核对与待确认")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    VStack(alignment: .leading, spacing: 10) {
                        Text("1. 金额口径一致：明细合计 ¥25,000，与原表合计行一致。")
                            .font(QMXTypography.body)
                            .foregroundStyle(OnboardingPalette.onSurface)
                        Text("2. 冲突标注示例：若会议纪要与表格截止日期不一致，会在正文前自动标为「待确认」，不会静默覆盖。")
                            .font(QMXTypography.body)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                        Text("3. 下周复用：更新原表后仅标出新增、变更与移除，保留你的手写段落。")
                            .font(QMXTypography.body)
                            .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                    }
                    .padding(14)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                            .fill(OnboardingPalette.surfaceLow)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                            .strokeBorder(OnboardingPalette.outlineVariant, lineWidth: 1)
                    )
                }
                .frame(width: 300)
            }

            HStack {
                Button("暂不配置，直接进入工作台") {
                    onFinish(true)
                }
                .buttonStyle(.plain)
                .font(QMXTypography.label)
                .foregroundStyle(OnboardingPalette.onSurfaceVariant)

                Spacer()

                Button {
                    showSampleStage = false
                    if actionPlan.hasConfiguredModel {
                        onFinish(true)
                    } else {
                        showSetupStage = true
                    }
                } label: {
                    HStack(spacing: 7) {
                        Text(actionPlan.hasConfiguredModel ? "进入工作台处理真实资料" : "配置模型，处理我的资料")
                            .font(QMXTypography.rowTitle)
                        Image(systemName: "arrow.right")
                            .font(QMXTypography.label)
                    }
                    .foregroundStyle(OnboardingPalette.onPrimary)
                    .padding(.horizontal, 24)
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
                if !actionPlan.hasConfiguredModel {
                    Button("暂不配置，跳过进入工作台") {
                        onFinish(true)
                    }
                    .buttonStyle(.plain)
                    .font(QMXTypography.label)
                    .foregroundStyle(OnboardingPalette.onSurfaceVariant)
                }
                Spacer()
                Button {
                    onFinish(true)
                } label: {
                    HStack(spacing: 7) {
                        Text(actionPlan.hasConfiguredModel ? "进入工作台" : "跳过并进入工作台")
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
