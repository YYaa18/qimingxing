import AppKit
import ApplicationServices
import AVFoundation
import Combine
import ServiceManagement
import Speech
import SwiftUI

@MainActor
final class SettingsWindowController: NSObject, NSWindowDelegate {
    private var window: NSWindow?
    private let brainClient: BrainClient
    private let supervisor: ProcessSupervisor
    private let desktopActions: DesktopActions
    private let windowCoordinator: WindowCoordinator?
    private var windowLease: WindowLease?
    private let store = SettingsViewStore()
    private var cancellables = Set<AnyCancellable>()

    init(
        brainClient: BrainClient,
        supervisor: ProcessSupervisor,
        desktopActions: DesktopActions,
        windowCoordinator: WindowCoordinator? = nil
    ) {
        self.brainClient = brainClient
        self.supervisor = supervisor
        self.desktopActions = desktopActions
        self.windowCoordinator = windowCoordinator
        super.init()
        NotificationCenter.default.publisher(for: .qmxFocusSkill)
            .receive(on: RunLoop.main)
            .sink { [weak self] note in
                let skillID = note.object as? String
                Task { @MainActor [weak self] in
                    self?.store.pendingSkillFocus = skillID
                }
            }
            .store(in: &cancellables)
    }

    func show(tab: String? = nil) {
        if let tab, ["worker_profiles", "worker-profiles", "workers"].contains(tab.lowercased()) {
            NotificationCenter.default.post(name: .qmxOpenWorkspace, object: nil)
            return
        }
        if let tab, let sec = Self.section(for: tab) {
            store.selectedSection = sec
        }
        ensureWindow()
        desktopActions.refreshNotificationAuthorizationStatus()
        Task { await store.reload(brainClient: brainClient) }
        windowLease = windowCoordinator?.present(
            WindowRequest(role: .settings, activation: .required)
        )
        if windowCoordinator == nil {
            NSApp.activate(ignoringOtherApps: true)
        }
        window?.makeKeyAndOrderFront(nil)
    }

    private func hide() {
        window?.orderOut(nil)
        if let lease = windowLease, let windowCoordinator {
            windowCoordinator.dismiss(lease)
        }
        windowLease = nil
    }

    func focusIfVisible() {
        guard let window, window.isVisible, !window.isKeyWindow else { return }
        window.makeKeyAndOrderFront(nil)
    }

    /// Coordinator suspend: keep the window (and its draft) alive, just hide.
    func orderOutForSuspend() {
        window?.orderOut(nil)
    }

    func restoreFromSuspend() {
        if windowCoordinator?.keyOwner == .settings {
            window?.makeKeyAndOrderFront(nil)
        } else {
            window?.orderFront(nil)
        }
    }

    private static func section(for tab: String) -> SettingsSection? {
        switch tab.lowercased() {
        case "general": return .general
        case "routing", "models": return .routing
        case "voice", "privacy": return .voicePrivacy
        case "knowledge", "wiki", "sandbox": return .knowledge
        case "skills", "skill": return .skills
        case "plugins", "plugin": return .plugins
        case "shortcuts": return .shortcuts
        case "browser": return .browser
        case "mcp": return .mcp
        case "experimental", "labs": return .experimental
        default: return nil
        }
    }

    private func ensureWindow() {
        if window != nil { return }

        let root = SettingsRootView(
            store: store,
            brainClient: brainClient,
            supervisor: supervisor,
            desktopActions: desktopActions,
            onClose: { [weak self] in self?.hide() }
        )

        let hosting = NSHostingController(rootView: root)
        let win = NSWindow(contentViewController: hosting)
        win.title = "启明星设置"
        win.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        win.titlebarAppearsTransparent = true
        win.titleVisibility = .hidden
        win.isMovableByWindowBackground = true
        win.setContentSize(NSSize(width: 920, height: 700))
        win.minSize = NSSize(width: 780, height: 540)
        win.center()
        win.delegate = self
        self.window = win
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        hide()
        return false
    }
}
