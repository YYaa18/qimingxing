import AppKit
import AVKit
import PDFKit
import SwiftUI

@MainActor
final class MediaViewerWindow: NSWindow {
    var onKeyDown: ((NSEvent) -> Bool)?

    override func sendEvent(_ event: NSEvent) {
        if event.type == .keyDown, onKeyDown?(event) == true {
            return
        }
        super.sendEvent(event)
    }
}

@MainActor
final class MediaViewerWindowController: NSObject, NSWindowDelegate {
    static let shared = MediaViewerWindowController()

    private var window: MediaViewerWindow?
    private var windowLease: WindowLease?
    /// Injected by AppDelegate; nil in previews so they keep the old behavior.
    var windowCoordinator: WindowCoordinator?

    var isVisible: Bool { window?.isVisible ?? false }

    func show(large: Bool = false) {
        let wantsLarge = large || (MediaViewerModel.shared.selectedItem?.isMarkdownTable ?? false)
        windowLease = windowCoordinator?.present(
            WindowRequest(role: .mediaDetached, activation: .required)
        )
        if let window {
            if wantsLarge {
                expandForTable(window)
            }
            window.makeKeyAndOrderFront(nil)
            if windowCoordinator == nil {
                NSApp.activate(ignoringOtherApps: true)
            }
            return
        }
        let host = NSHostingController(
            rootView: MediaViewerContent(model: MediaViewerModel.shared, mode: .detached)
        )
        host.sizingOptions = []
        let window = MediaViewerWindow(
            contentRect: NSRect(x: 0, y: 0, width: 860, height: 620),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "媒体预览"
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 640, height: 480)
        window.contentViewController = host
        window.delegate = self
        window.setContentSize(NSSize(width: 860, height: 620))
        window.setFrameAutosaveName("QMXMediaViewerWindow")
        if wantsLarge {
            expandForTable(window)
        } else if !window.setFrameUsingName("QMXMediaViewerWindow") {
            window.center()
        }
        window.onKeyDown = { [weak self] event in
            self?.handleKey(event) ?? false
        }
        self.window = window
        window.makeKeyAndOrderFront(nil)
        if windowCoordinator == nil {
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    private func expandForTable(_ window: NSWindow) {
        let screen = window.screen ?? NSScreen.main
        let visible = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let targetWidth = min(1180, max(960, visible.width - 120))
        let targetHeight = min(820, max(680, visible.height - 140))
        let target = NSRect(
            x: visible.midX - targetWidth / 2,
            y: visible.midY - targetHeight / 2,
            width: targetWidth,
            height: targetHeight
        )
        window.setFrame(target, display: true)
    }

    private func handleKey(_ event: NSEvent) -> Bool {
        switch event.keyCode {
        case 123: // left
            MediaViewerModel.shared.selectOffset(-1)
            return true
        case 124: // right
            MediaViewerModel.shared.selectOffset(1)
            return true
        case 49: // space
            NotificationCenter.default.post(name: .qmxToggleMediaPlayback, object: nil)
            return true
        case 53: // escape
            close()
            return true
        default:
            return false
        }
    }

    func close() {
        window?.close()
        window = nil
    }

    func windowWillClose(_ notification: Notification) {
        NotificationCenter.default.post(name: .qmxStopMediaPlayback, object: nil)
        NotificationCenter.default.post(name: .qmxMediaViewerClosed, object: nil)
        if let lease = windowLease, let windowCoordinator {
            windowCoordinator.dismiss(lease)
        }
        windowLease = nil
        window = nil
    }
}
