import AppKit
import Combine
import SwiftUI

// MARK: - Window

@MainActor
final class WorkspaceWindowController: NSObject, NSWindowDelegate {
    static let windowIdentifier = NSUserInterfaceItemIdentifier("com.qimingxing.workspaceWindow")
    private var window: NSWindow?
    private var windowLease: WindowLease?

    var isVisible: Bool { window?.isVisible ?? false }
    private let store: WorkspaceStore
    private let brainClient: BrainClient
    private let windowCoordinator: WindowCoordinator?

    init(
        store: WorkspaceStore,
        brainClient: BrainClient,
        windowCoordinator: WindowCoordinator? = nil
    ) {
        self.store = store
        self.brainClient = brainClient
        self.windowCoordinator = windowCoordinator
        super.init()
    }

    func show(anchoredTo anchor: NSRect? = nil, movePanelBy: ((CGFloat) -> Void)? = nil) {
        ensureWindow()
        positionWindow(anchoredTo: anchor, movePanelBy: movePanelBy)
        // Decision: the full workspace docks beside QuickEntry instead of
        // suspending it; it only takes the key.
        windowLease = windowCoordinator?.present(
            WindowRequest(role: .workspaceWindow, activation: .required)
        )
        if windowCoordinator == nil {
            NSApp.activate(ignoringOtherApps: true)
        }
        window?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        if let lease = windowLease, let windowCoordinator {
            windowCoordinator.dismiss(lease)
        }
        windowLease = nil
    }

    func windowDidResize(_ notification: Notification) {
        positionTrafficLights()
    }

    func windowDidBecomeKey(_ notification: Notification) {
        positionTrafficLights()
    }

    /// Gently insets the 3 macOS traffic light buttons so they sit cleanly inside
    /// the top-left corner of the floating rounded sidebar card (Gemini macOS style).
    private func positionTrafficLights() {
        guard let win = window,
              let closeBtn = win.standardWindowButton(.closeButton),
              let miniBtn = win.standardWindowButton(.miniaturizeButton),
              let zoomBtn = win.standardWindowButton(.zoomButton),
              let titlebarView = closeBtn.superview
        else { return }
        let buttons = [closeBtn, miniBtn, zoomBtn]
        let startX: CGFloat = 20
        let spacing: CGFloat = 20
        let topOffset: CGFloat = 21
        let titlebarHeight = titlebarView.bounds.height
        for (idx, btn) in buttons.enumerated() {
            let btnHeight = btn.frame.height
            let y = titlebarView.isFlipped
                ? topOffset
                : max(2, titlebarHeight - topOffset - btnHeight)
            btn.setFrameOrigin(NSPoint(x: startX + CGFloat(idx) * spacing, y: y))
        }
    }

    func focusIfVisible() {
        guard let window, window.isVisible, !window.isKeyWindow else { return }
        window.makeKeyAndOrderFront(nil)
    }

    func orderOutForSuspend() {
        window?.orderOut(nil)
    }

    func restoreFromSuspend() {
        if windowCoordinator?.keyOwner == .workspaceWindow {
            window?.makeKeyAndOrderFront(nil)
        } else {
            window?.orderFront(nil)
        }
    }

    /// Opens the workspace beside the Quick Entry panel when there is room,
    /// otherwise below/above it, and only falls back to centering when the
    /// panel is not visible.
    private func positionWindow(anchoredTo anchor: NSRect?, movePanelBy: ((CGFloat) -> Void)?) {
        guard let window else { return }
        let size = window.frame.size
        guard let anchor, anchor.width > 0, anchor.height > 0 else {
            window.center()
            return
        }

        let screen = NSScreen.screens.first {
            $0.frame.contains(NSPoint(x: anchor.midX, y: anchor.midY))
        } ?? NSScreen.main
        guard let visible = screen?.visibleFrame else {
            window.center()
            return
        }

        let gap: CGFloat = 14
        let candidates = [
            // Right of the dialog, top edges aligned.
            NSRect(x: anchor.maxX + gap, y: anchor.maxY - size.height,
                   width: size.width, height: size.height),
            // Left of the dialog.
            NSRect(x: anchor.minX - gap - size.width, y: anchor.maxY - size.height,
                   width: size.width, height: size.height),
            // Below, horizontally centered.
            NSRect(x: anchor.midX - size.width / 2, y: anchor.minY - gap - size.height,
                   width: size.width, height: size.height),
            // Above, horizontally centered.
            NSRect(x: anchor.midX - size.width / 2, y: anchor.maxY + gap,
                   width: size.width, height: size.height),
        ]

        if let fit = candidates.first(where: { visible.contains($0) }) {
            window.setFrame(fit, display: true)
            return
        }

        // No room next to the centered dialog: slide the dialog aside and
        // dock the workspace on the freed side. This keeps both visible on
        // screens that cannot host 760pt + 920pt side by side while centered.
        let total = anchor.width + gap + size.width
        if total <= visible.width {
            let panelX = visible.maxX - total
            let dx = panelX - anchor.minX
            let shiftedRight = NSRect(
                x: panelX + anchor.width + gap,
                y: anchor.maxY - size.height,
                width: size.width,
                height: size.height
            )
            var frame = shiftedRight
            frame.origin.y = min(max(frame.origin.y, visible.minY), visible.maxY - size.height)
            movePanelBy?(dx)
            window.setFrame(frame, display: true)
            return
        }

        var frame = candidates[0]
        frame.origin.x = min(max(frame.origin.x, visible.minX), visible.maxX - size.width)
        frame.origin.y = min(max(frame.origin.y, visible.minY), visible.maxY - size.height)
        window.setFrame(frame, display: true)
    }

    private func ensureWindow() {
        if window != nil { return }
        let root = WorkspaceRootView(store: store, brainClient: brainClient)
        let hosting = NSHostingController(rootView: root)
        let win = NSWindow(contentViewController: hosting)
        win.identifier = Self.windowIdentifier
        win.title = "启明星工作区"
        win.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        win.titlebarAppearsTransparent = true
        win.titleVisibility = .hidden
        // Unified empty toolbar expands the native titlebar hit-area to 52pt so traffic lights
        // can sit comfortably lower inside the floating sidebar card (Gemini macOS style).
        let spacerToolbar = NSToolbar(identifier: "com.qimingxing.workspace.spacerToolbar")
        spacerToolbar.showsBaselineSeparator = false
        win.toolbar = spacerToolbar
        win.toolbarStyle = .unified
        win.isOpaque = true
        // Keep window dragging strictly on the titlebar so canvas marquee box-selection,
        // tab reordering, and text selection inside the workspace never drag the window.
        win.isMovableByWindowBackground = false
        win.setContentSize(Self.preferredWindowSize(for: NSScreen.main?.visibleFrame))
        win.minSize = NSSize(width: 820, height: 540)
        win.center()
        win.isReleasedWhenClosed = false
        win.delegate = self
        self.window = win
        positionTrafficLights()
    }

    /// Adaptive flagship window sizing from `design-tokens.json` v2.1.0:
    /// default 1200x780, scaling up to 78%x80% of visible screen (capped at 1360x880).
    static func preferredWindowSize(for visibleFrame: NSRect?) -> NSSize {
        guard let visible = visibleFrame, visible.width > 0, visible.height > 0 else {
            return NSSize(width: 1200, height: 780)
        }
        let maxW = max(820, visible.width - 40)
        let maxH = max(540, visible.height - 40)
        let targetW = min(1360, max(1200, visible.width * 0.78))
        let targetH = min(880, max(780, visible.height * 0.80))
        return NSSize(
            width: min(targetW, maxW).rounded(),
            height: min(targetH, maxH).rounded()
        )
    }
}
