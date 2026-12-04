import AppKit
import Combine
import SwiftUI

@MainActor
final class MenuBarController: NSObject {
    private let statusItem: NSStatusItem
    private let popover = NSPopover()
    private let contextMenu = NSMenu()

    private let brainClient: BrainClient
    private let supervisor: ProcessSupervisor
    private let desktopActions: DesktopActions
    private let onOpenQuickEntry: () -> Void
    private let onOpenInsert: (() -> Void)?
    private let onOpenSettings: () -> Void
    private let onOpenWorkspace: () -> Void
    private let onOpenDropPocket: (() -> Void)?
    private let onSpatialLasso: (() -> Void)?
    private var dropPocketBadgeCount: Int = 0
    private var cancellables = Set<AnyCancellable>()

    init(
        brainClient: BrainClient,
        supervisor: ProcessSupervisor,
        desktopActions: DesktopActions,
        onOpenQuickEntry: @escaping () -> Void,
        onOpenInsert: (() -> Void)? = nil,
        onOpenSettings: @escaping () -> Void,
        onOpenWorkspace: @escaping () -> Void,
        onOpenDropPocket: (() -> Void)? = nil,
        onSpatialLasso: (() -> Void)? = nil
    ) {
        self.brainClient = brainClient
        self.supervisor = supervisor
        self.desktopActions = desktopActions
        self.onOpenQuickEntry = onOpenQuickEntry
        self.onOpenInsert = onOpenInsert
        self.onOpenSettings = onOpenSettings
        self.onOpenWorkspace = onOpenWorkspace
        self.onOpenDropPocket = onOpenDropPocket
        self.onSpatialLasso = onSpatialLasso
        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        super.init()

        configureButton()
        configurePopover()
        configureContextMenu()
        brainClient.$backgroundTasks
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.refreshBadge() }
            .store(in: &cancellables)
        NotificationCenter.default.publisher(for: .qmxAppearanceModeChanged)
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in
                self?.popover.appearance = QMXAppearanceMode.current.nsAppearance
            }
            .store(in: &cancellables)
    }

    func setDropPocketBadgeCount(_ count: Int) {
        dropPocketBadgeCount = max(0, count)
        refreshBadge()
    }

    func refreshShortcuts() {
        contextMenu.removeAllItems()
        configureContextMenu()
    }

    private var activeTaskCount: Int {
        brainClient.backgroundTasks.filter(\.isActive).count
    }

    private func refreshBadge() {
        let tasks = activeTaskCount
        let hasBadge = dropPocketBadgeCount > 0 || tasks > 0
        statusItem.button?.image = Self.makeStarImage(size: 16, hasBadge: hasBadge)
        if tasks > 0, dropPocketBadgeCount > 0 {
            statusItem.button?.toolTip = "启明星 Qimingxing（\(tasks) 个后台任务 · 投喂口袋 \(dropPocketBadgeCount) 项素材）"
        } else if tasks > 0 {
            statusItem.button?.toolTip = "启明星 Qimingxing（\(tasks) 个后台任务）"
        } else if dropPocketBadgeCount > 0 {
            statusItem.button?.toolTip = "启明星 Qimingxing（投喂口袋中有 \(dropPocketBadgeCount) 项素材）"
        } else {
            statusItem.button?.toolTip = "启明星 Qimingxing"
        }
    }

    private func configureButton() {
        guard let btn = statusItem.button else { return }
        btn.image = Self.makeStarImage(size: 16, hasBadge: dropPocketBadgeCount > 0)
        btn.toolTip = "启明星 Qimingxing"
        btn.target = self
        btn.action = #selector(handleStatusButtonClick(_:))
        btn.sendAction(on: [.leftMouseUp, .rightMouseUp])
    }

    private static func makeStarImage(size: CGFloat, hasBadge: Bool = false) -> NSImage {
        let image = NSImage(size: NSSize(width: size, height: size), flipped: false) { rect in
            let center = CGPoint(x: rect.midX, y: rect.midY)
            let outer = min(rect.width, rect.height) / 2 - 1
            let inner = outer * 0.26
            let path = NSBezierPath()
            for i in 0..<8 {
                let angle = -Double.pi / 2 + Double(i) * Double.pi / 4
                let radius = i.isMultiple(of: 2) ? outer : inner
                let point = CGPoint(
                    x: center.x + CGFloat(cos(angle)) * radius,
                    y: center.y + CGFloat(sin(angle)) * radius
                )
                if i == 0 { path.move(to: point) } else { path.line(to: point) }
            }
            path.close()
            NSColor.black.setFill()
            path.fill()

            if hasBadge {
                let badgeRect = NSRect(x: rect.maxX - 4.5, y: rect.maxY - 4.5, width: 4, height: 4)
                NSColor.black.setFill()
                NSBezierPath(ovalIn: badgeRect).fill()
            }
            return true
        }
        image.isTemplate = true
        return image
    }

    private func configurePopover() {
        let root = MenuBarPopoverView(
            brainClient: brainClient,
            supervisor: supervisor,
            desktopActions: desktopActions,
            onOpenQuickEntry: { [weak self] in
                self?.popover.performClose(nil)
                self?.onOpenQuickEntry()
            },
            onOpenInsert: { [weak self] in
                self?.popover.performClose(nil)
                self?.onOpenInsert?()
            },
            onOpenDropPocket: { [weak self] in
                self?.popover.performClose(nil)
                self?.onOpenDropPocket?()
            },
            onSpatialLasso: { [weak self] in
                self?.popover.performClose(nil)
                self?.onSpatialLasso?()
            },
            onOpenSettings: { [weak self] in
                self?.popover.performClose(nil)
                self?.onOpenSettings()
            },
            onOpenWorkspace: { [weak self] in
                self?.popover.performClose(nil)
                self?.onOpenWorkspace()
            },
            onQuit: { NSApp.terminate(nil) }
        )
        popover.contentViewController = NSHostingController(rootView: root)
        popover.behavior = .transient
        updatePopoverSize()
    }

    private func updatePopoverSize() {
        guard let view = popover.contentViewController?.view else { return }
        view.layoutSubtreeIfNeeded()
        let fitting = view.fittingSize
        let height = fitting.height > 80 ? ceil(fitting.height) : 400
        popover.contentSize = NSSize(width: 280, height: height)
    }

    private func configureContextMenu() {
        func titled(_ base: String, hotkey: String) -> String {
            let trimmed = hotkey.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { return base }
            return "\(base) (\(ShortcutFormatter.displaySymbols(for: trimmed)))"
        }

        func addAction(_ title: String, _ sel: Selector) {
            let mi = NSMenuItem(title: title, action: sel, keyEquivalent: "")
            mi.target = self
            contextMenu.addItem(mi)
        }

        // 核心入口
        addAction(titled("呼出对话", hotkey: brainClient.chatInputHotkey), #selector(menuQuickEntry))
        addAction(titled("打开工作区", hotkey: brainClient.workspaceHotkey), #selector(menuWorkspace))

        contextMenu.addItem(.separator())

        // 桌面工具
        addAction(titled("光标处插入", hotkey: brainClient.insertAtCursorHotkey), #selector(menuInsert))
        addAction(titled("投喂口袋", hotkey: brainClient.dropPocketHotkey), #selector(menuDropPocket))
        addAction(titled("屏幕圈选问答", hotkey: brainClient.spatialLassoHotkey), #selector(menuSpatialLasso))

        contextMenu.addItem(.separator())

        // 窗口与控制
        addAction(titled("设置…", hotkey: brainClient.settingsHotkey.isEmpty ? "command+," : brainClient.settingsHotkey), #selector(menuSettings))
        addAction("打开日志目录", #selector(menuOpenLogs))
        addAction("紧急停止", #selector(menuEmergencyStop))

        contextMenu.addItem(.separator())
        addAction("退出启明星", #selector(menuQuit))
    }

    @objc private func handleStatusButtonClick(_ sender: Any?) {
        guard let event = NSApp.currentEvent else {
            togglePopover()
            return
        }
        if event.type == .rightMouseUp {
            statusItem.menu = contextMenu
            statusItem.button?.performClick(nil)
            statusItem.menu = nil
        } else {
            togglePopover()
        }
    }

    private func togglePopover() {
        guard let btn = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(nil)
        } else {
            popover.appearance = QMXAppearanceMode.current.nsAppearance
            updatePopoverSize()
            popover.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
            Task { [weak self] in
                guard let self else { return }
                await brainClient.refreshTasks()
                updatePopoverSize()
            }
        }
    }

    @objc private func menuQuickEntry() { onOpenQuickEntry() }
    @objc private func menuInsert() { onOpenInsert?() }
    @objc private func menuDropPocket() { onOpenDropPocket?() }
    @objc private func menuSpatialLasso() { onSpatialLasso?() }
    @objc private func menuSettings() { onOpenSettings() }
    @objc private func menuWorkspace() { onOpenWorkspace() }
    @objc private func menuOpenLogs() { desktopActions.openLogsDirectory() }
    @objc private func menuEmergencyStop() { brainClient.cancelActiveTurn(reason: "menu_stop") }
    @objc private func menuQuit() { NSApp.terminate(nil) }
}

struct MenuBarPopoverView: View {
    @ObservedObject var brainClient: BrainClient
    let supervisor: ProcessSupervisor
    let desktopActions: DesktopActions
    let onOpenQuickEntry: () -> Void
    var onOpenInsert: (() -> Void)? = nil
    var onOpenDropPocket: (() -> Void)? = nil
    var onSpatialLasso: (() -> Void)? = nil
    let onOpenSettings: () -> Void
    let onOpenWorkspace: () -> Void
    let onQuit: () -> Void

    private func displayKeycap(_ spec: String) -> String {
        let trimmed = spec.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        return ShortcutFormatter.displaySymbols(for: trimmed)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            // 核心高频入口
            MenuActionRow(
                icon: "bubble.left.and.bubble.right",
                title: "呼出对话",
                keycap: displayKeycap(brainClient.chatInputHotkey),
                action: onOpenQuickEntry
            )
            MenuActionRow(
                icon: "square.grid.2x2",
                title: "打开工作区",
                keycap: displayKeycap(brainClient.workspaceHotkey),
                action: onOpenWorkspace
            )

            menuDivider

            // 桌面工具（无默认全局键位，按需触发）
            if let onOpenInsert {
                MenuActionRow(
                    icon: "text.insert",
                    title: "光标处插入",
                    keycap: displayKeycap(brainClient.insertAtCursorHotkey),
                    action: onOpenInsert
                )
            }
            if let onOpenDropPocket {
                MenuActionRow(
                    icon: "tray.and.arrow.down",
                    title: "投喂口袋",
                    keycap: displayKeycap(brainClient.dropPocketHotkey),
                    action: onOpenDropPocket
                )
            }
            if let onSpatialLasso {
                MenuActionRow(
                    icon: "viewfinder",
                    title: "屏幕圈选问答",
                    keycap: displayKeycap(brainClient.spatialLassoHotkey),
                    action: onSpatialLasso
                )
            }

            if !activeTasks.isEmpty {
                menuDivider
                Text("后台任务")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.horizontal, 8)
                    .padding(.top, 2)

                ForEach(activeTasks.prefix(2)) { task in
                    TaskRow(task: task) {
                        Task { await brainClient.cancelBackgroundTask(taskId: task.taskId) }
                    }
                }
            }

            menuDivider

            // 隐私与系统
            MenuActionRow(
                icon: "eye",
                title: "隐私模式",
                keycap: "",
                trailing: AnyView(
                    Menu {
                        Button("关闭") { brainClient.setPrivacyMode("off") }
                        Button("仅窗口") { brainClient.setPrivacyMode("meta_only") }
                        Button("按需看屏") { brainClient.setPrivacyMode("full_on_demand") }
                    } label: {
                        Text("\(privacyShortLabel(brainClient.privacyMode)) ▾")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.accent)
                    }
                    .menuStyle(.borderlessButton)
                    .menuIndicator(.hidden)
                    .fixedSize()
                ),
                action: {}
            )

            MenuActionRow(
                icon: "gearshape",
                title: "设置…",
                keycap: brainClient.settingsHotkey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    ? "⌘,"
                    : displayKeycap(brainClient.settingsHotkey),
                action: onOpenSettings
            )

            MenuActionRow(
                icon: "power",
                title: "退出启明星",
                keycap: "⌘Q",
                action: onQuit
            )
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 8)
        .frame(width: 264, alignment: .topLeading)
        .background(QMXTheme.surface)
        .tint(QMXTheme.accent)
        .clipShape(RoundedRectangle(cornerRadius: QMXTheme.popoverRadius, style: .continuous))
        .overlay(HairlineBorderOverlay(cornerRadius: QMXTheme.popoverRadius))
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.popoverRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }

    private var menuDivider: some View {
        Divider()
            .opacity(0.45)
            .padding(.horizontal, 6)
            .padding(.vertical, 4)
    }

    private var activeTasks: [BackgroundTaskItem] {
        brainClient.backgroundTasks.filter(\.isActive)
    }


    private func privacyShortLabel(_ mode: String) -> String {
        switch mode {
        case "off": return "关闭"
        case "meta_only": return "仅窗口"
        default: return "按需看屏"
        }
    }
}

private struct MenuActionRow: View {
    let icon: String
    let title: String
    let keycap: String
    var trailing: AnyView? = nil
    let action: () -> Void
    @State private var isHovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 9) {
                Image(systemName: icon)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 18, alignment: .center)
                Text(title)
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                if let trailing {
                    trailing
                } else if !keycap.isEmpty {
                    KeyCapBadge(keycap)
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 30)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(isHovering ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { isHovering = $0 }
    }
}

private struct ToggleRow: View {
    let icon: String
    let title: String
    @Binding var isOn: Bool

    var body: some View {
        HStack(spacing: 9) {
            Image(systemName: icon)
                .font(.system(size: 13, weight: .regular))
                .foregroundStyle(QMXTheme.textSecondary)
                .frame(width: 18, alignment: .center)
            Text(title)
                .font(.system(size: 13))
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer()
            Toggle("", isOn: $isOn)
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.mini)
        }
        .padding(.horizontal, 8)
        .frame(height: 30)
    }
}

private struct TaskRow: View {
    let task: BackgroundTaskItem
    let onCancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Text(task.title)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer()
                Text("\(task.progressPct)%")
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                Button(action: onCancel) {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .help("取消任务")
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(QMXTheme.surfaceMuted)
                        .frame(height: 2)
                    Capsule()
                        .fill(QMXTheme.accent)
                        .frame(width: max(2, geo.size.width * CGFloat(task.progressPct) / 100.0), height: 2)
                }
            }
            .frame(height: 2)

            Text(task.currentStep.isEmpty ? task.status : task.currentStep)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textTertiary)
                .lineLimit(1)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 7)
    }
}
