import AppKit
import AVKit
import PDFKit
import SwiftUI

enum MediaViewerMode {
    case attached
    case detached
}

@MainActor
final class MediaViewerModel: ObservableObject {
    static let shared = MediaViewerModel()

    @Published private(set) var items: [MediaItem] = []
    @Published private(set) var selectedID: String?
    @Published private(set) var title: String = ""
    @Published private(set) var contextLabel: String = ""
    @Published private(set) var pendingItems: [MediaItem] = []
    @Published private(set) var pendingTitle: String = ""

    var selectedItem: MediaItem? {
        guard let selectedID else { return nil }
        return items.first { $0.mediaId == selectedID }
    }

    func load(items: [MediaItem], selectedID: String?, title: String, contextLabel: String) {
        self.items = items
        self.title = title
        self.contextLabel = contextLabel
        pendingItems = []
        pendingTitle = ""
        if let selectedID, items.contains(where: { $0.mediaId == selectedID }) {
            self.selectedID = selectedID
        } else {
            self.selectedID = items.first?.mediaId
        }
    }

    func select(_ id: String) {
        guard items.contains(where: { $0.mediaId == id }) else { return }
        selectedID = id
    }

    func selectOffset(_ offset: Int) {
        guard !items.isEmpty else { return }
        let current = items.firstIndex { $0.mediaId == selectedID } ?? 0
        let next = min(items.count - 1, max(0, current + offset))
        selectedID = items[next].mediaId
    }

    func offerPending(items: [MediaItem], title: String) {
        guard !items.isEmpty else { return }
        guard items.map(\.mediaId) != self.items.map(\.mediaId) else {
            pendingItems = []
            pendingTitle = ""
            return
        }
        pendingItems = items
        pendingTitle = title
    }

    func acceptPending() {
        guard !pendingItems.isEmpty else { return }
        let next = pendingItems
        let nextTitle = pendingTitle.isEmpty ? title : pendingTitle
        pendingItems = []
        pendingTitle = ""
        load(
            items: next,
            selectedID: next.first?.mediaId,
            title: nextTitle,
            contextLabel: "本轮回答"
        )
    }

    func dismissPending() {
        pendingItems = []
        pendingTitle = ""
    }
}

@MainActor
enum MediaViewerLauncher {
    /// Installed by AppDelegate. It decides between the attached wing and the
    /// detached window based on whether Quick Entry is currently visible.
    static var openHandler: ((Bool) -> Void)?
    static var attachHandler: (() -> Void)?

    static func open(
        items: [MediaItem],
        selectedID: String?,
        title: String,
        contextLabel: String,
        prefersLargeWindow: Bool = false
    ) {
        guard !items.isEmpty else { return }
        MediaViewerModel.shared.load(
            items: items,
            selectedID: selectedID,
            title: title,
            contextLabel: contextLabel
        )
        if let openHandler {
            openHandler(prefersLargeWindow)
        } else {
            MediaViewerWindowController.shared.show(large: prefersLargeWindow)
        }
    }

    static func dock() {
        MediaViewerWindowController.shared.close()
        attachHandler?()
    }
}
