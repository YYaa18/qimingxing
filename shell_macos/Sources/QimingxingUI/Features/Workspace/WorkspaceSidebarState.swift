import AppKit
import Combine
import CoreGraphics
import SwiftUI

/// The shared AppKit field editor belongs to a window, not to the input it was
/// editing. Keep the owning control so another modal cannot steal its identity.
@MainActor
final class WorkspaceModalFocusOrigin {
    weak var window: NSWindow?
    weak var view: NSView?

    init?(window: NSWindow?) {
        guard let window, window.identifier == WorkspaceWindowController.windowIdentifier else { return nil }
        self.window = window
        if let editor = window.firstResponder as? NSTextView, editor.isFieldEditor {
            self.view = editor.delegate as? NSView
        } else {
            self.view = window.firstResponder as? NSView
        }
    }

    func restore() {
        guard let window, window.isKeyWindow else { return }
        if let view, view.window === window {
            window.makeFirstResponder(view)
        } else {
            window.makeFirstResponder(nil)
        }
    }
}

enum WorkspaceSidebarFocusTarget: Hashable {
    case back, forward, close, quickJump
    case space(WorkspaceFilter)
    case task(String)
    case settings, trash, shortcuts

    static func order(canGoBack: Bool, canGoForward: Bool, taskIDs: [String]) -> [Self] {
        var targets: [Self] = []
        if canGoBack { targets.append(.back) }
        if canGoForward { targets.append(.forward) }
        targets += [.close, .quickJump]
        targets += WorkspaceFilter.primarySidebarSpaces.map(Self.space)
        targets += taskIDs.map(Self.task)
        targets += [.settings, .trash, .shortcuts]
        return targets
    }

    static func advance(from current: Self?, in targets: [Self], backwards: Bool) -> Self? {
        guard !targets.isEmpty else { return nil }
        guard let current, let index = targets.firstIndex(of: current) else {
            return backwards ? targets.last : targets.first
        }
        let offset = backwards ? -1 : 1
        return targets[(index + offset + targets.count) % targets.count]
    }
}

/// Real AppKit first-responder peer for a painted sidebar control. SwiftUI keeps
/// the pointer interactions; AppKit and VoiceOver get one named, actionable peer.
/// This does not depend on the macOS setting for moving focus between controls.
private struct WorkspaceSidebarNativeFocus: NSViewRepresentable {
    let label: String
    let selected: Bool
    let enabled: Bool
    let onActivate: () -> Void
    let onNavigationKey: (NSEvent) -> Bool

    func makeNSView(context: Context) -> WorkspaceSidebarFocusButton {
        let button = WorkspaceSidebarFocusButton()
        button.isBordered = false
        button.focusRingType = .none
        button.target = button
        button.action = #selector(WorkspaceSidebarFocusButton.activate(_:))
        return button
    }

    func updateNSView(_ button: WorkspaceSidebarFocusButton, context: Context) {
        button.isEnabled = enabled
        button.setAccessibilityLabel(label)
        button.setAccessibilityHelp(selected ? "当前键盘焦点" : nil)
        button.onActivate = onActivate
        button.onNavigationKey = onNavigationKey
        button.wantsKeyboardFocus = selected
        button.updateKeyboardFocus()
    }

    static func dismantleNSView(_ button: WorkspaceSidebarFocusButton, coordinator: ()) {
        button.wantsKeyboardFocus = false
        button.onNavigationKey = nil
        button.onActivate = nil
    }
}

@MainActor
private final class WorkspaceSidebarFocusButton: NSButton {
    var wantsKeyboardFocus = false
    var onActivate: (() -> Void)?
    var onNavigationKey: ((NSEvent) -> Bool)?

    override var acceptsFirstResponder: Bool { isEnabled }
    override func becomeFirstResponder() -> Bool { isEnabled }

    override func draw(_ dirtyRect: NSRect) {}
    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        updateKeyboardFocus()
    }

    func updateKeyboardFocus() {
        // Defer until AppKit has finished mounting the overlay or SwiftUI has
        // finished reconciling the selected row from the current keyboard event.
        DispatchQueue.main.async { [weak self] in
            guard let self, self.wantsKeyboardFocus, self.isEnabled,
                  let window = self.window, window.isKeyWindow,
                  window.identifier == WorkspaceWindowController.windowIdentifier,
                  window.firstResponder !== self else { return }
            window.makeFirstResponder(self)
        }
    }

    override func keyDown(with event: NSEvent) {
        // The scoped window monitor normally consumes these first. This path
        // also handles events sent straight to the native responder.
        _ = onNavigationKey?(event)
    }

    @objc func activate(_ sender: Any?) {
        onActivate?()
    }
}

/// Applied only to the slide-over sidebar, leaving docked navigation unchanged.
struct WorkspaceSidebarFocusModifier: ViewModifier {
    let active: Bool
    let target: WorkspaceSidebarFocusTarget
    let label: String
    let selected: Bool
    let enabled: Bool
    let onActivate: () -> Void
    let onNavigationKey: (NSEvent) -> Bool

    func body(content: Content) -> some View {
        if active {
            ZStack {
                content.accessibilityHidden(true)
                WorkspaceSidebarNativeFocus(
                    label: label,
                    selected: selected,
                    enabled: enabled,
                    onActivate: onActivate,
                    onNavigationKey: onNavigationKey
                )
                if selected {
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(QMXTheme.accent, lineWidth: 1.5)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }
            .id(target)
        } else {
            content
        }
    }
}

/// Window-level sidebar state shared by the native toolbar and workspace content.
@MainActor
final class WorkspaceSidebarState: ObservableObject {
    @Published private(set) var isCollapsed: Bool
    /// In narrow windows (< narrowWindowThreshold) the docked sidebar auto-hides,
    /// and toggling the sidebar opens an in-window slide-over navigation drawer.
    @Published private(set) var isNarrowDrawerOpen: Bool = false
    var narrowFocusOrigin: WorkspaceModalFocusOrigin?
    @Published private(set) var windowWidth: CGFloat = 1200
    /// Measured leading clearance inside the top-left pane card when the sidebar is collapsed,
    /// clearing both traffic-light buttons and the native toolbar sidebar toggle.
    @Published private(set) var collapsedLeadingClearance: CGFloat = QMXTheme.collapsedSidebarLeadingClearance

    /// Below this width the fixed 820pt detail minimum would otherwise compress
    /// the sidebar into a half-collapsed layout.
    static let narrowWindowThreshold: CGFloat = 1000

    init(isCollapsed: Bool = false) {
        self.isCollapsed = isCollapsed
    }

    var isNarrow: Bool {
        windowWidth < Self.narrowWindowThreshold
    }

    /// Whether navigation sidebar content is currently visible (either docked or narrow overlay drawer).
    var isSidebarVisible: Bool {
        isNarrow ? isNarrowDrawerOpen : !isCollapsed
    }

    func updateWindowWidth(_ width: CGFloat) {
        guard width.isFinite, abs(windowWidth - width) > 0.5 else { return }
        let wasNarrow = isNarrow
        windowWidth = width
        if wasNarrow != isNarrow {
            isNarrowDrawerOpen = false
        }
    }

    func updateCollapsedLeadingClearance(_ clearance: CGFloat) {
        guard clearance.isFinite else { return }
        let clamped = max(QMXTheme.collapsedSidebarLeadingClearance, ceil(clearance))
        guard abs(collapsedLeadingClearance - clamped) > 0.5 else { return }
        collapsedLeadingClearance = clamped
    }

    func setCollapsed(_ collapsed: Bool) {
        if isNarrow {
            setNarrowDrawerOpen(!collapsed)
        } else {
            isCollapsed = collapsed
        }
    }

    private func setNarrowDrawerOpen(_ opened: Bool) {
        guard isNarrowDrawerOpen != opened else { return }
        if opened {
            narrowFocusOrigin = WorkspaceModalFocusOrigin(window: NSApp?.keyWindow)
        }
        isNarrowDrawerOpen = opened
    }

    func closeNarrowDrawer() {
        setNarrowDrawerOpen(false)
    }

    func toggle() {
        if isNarrow {
            setNarrowDrawerOpen(!isNarrowDrawerOpen)
        } else {
            isCollapsed.toggle()
        }
    }
}
