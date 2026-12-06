import Combine

/// Window-level sidebar state shared by the native toolbar and workspace content.
@MainActor
final class WorkspaceSidebarState: ObservableObject {
    @Published private(set) var isCollapsed: Bool

    init(isCollapsed: Bool = false) {
        self.isCollapsed = isCollapsed
    }

    func setCollapsed(_ collapsed: Bool) {
        isCollapsed = collapsed
    }

    func toggle() {
        isCollapsed.toggle()
    }
}
