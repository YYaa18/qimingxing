import Combine
import CoreGraphics

/// Window-level sidebar state shared by the native toolbar and workspace content.
@MainActor
final class WorkspaceSidebarState: ObservableObject {
    @Published private(set) var isCollapsed: Bool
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

    func updateWindowWidth(_ width: CGFloat) {
        guard width.isFinite, abs(windowWidth - width) > 0.5 else { return }
        windowWidth = width
    }

    func updateCollapsedLeadingClearance(_ clearance: CGFloat) {
        guard clearance.isFinite else { return }
        let clamped = max(QMXTheme.collapsedSidebarLeadingClearance, ceil(clearance))
        guard abs(collapsedLeadingClearance - clamped) > 0.5 else { return }
        collapsedLeadingClearance = clamped
    }

    func setCollapsed(_ collapsed: Bool) {
        isCollapsed = collapsed
    }

    func toggle() {
        isCollapsed.toggle()
    }
}
