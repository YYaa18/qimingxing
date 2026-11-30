import AppKit
import CoreVideo
import Foundation
import SwiftUI

/// Bridges a SwiftUI answer content view into a flipped NSScrollView managed by
/// `SmartAutoScrollController`, keeping vertical scrollbars hidden for short
/// answers and giving zero-lag stick-to-bottom tracking for long streams.
struct QMXNativeAnswerScrollView<Content: View>: NSViewRepresentable {
    let width: CGFloat
    let maxHeight: CGFloat
    let turnID: String
    let isScrollable: Bool
    let controller: SmartAutoScrollController
    let onContentHeightChange: (CGFloat) -> Void
    /// Cheap identity of `content`. Rebuilding the NSHostingView root on every
    /// SwiftUI update forced a full AppKit layout per pass; comparing this
    /// string lets unchanged updates no-op instead of re-entering layout.
    let contentSignature: String
    @ViewBuilder let content: () -> Content

    func makeCoordinator() -> Coordinator {
        Coordinator(
            width: width,
            turnID: turnID,
            controller: controller,
            onContentHeightChange: onContentHeightChange
        )
    }

    func makeNSView(context: Context) -> QMXScrollView {
        let scroll = QMXScrollView()
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasHorizontalScroller = false
        scroll.hasVerticalScroller = isScrollable
        scroll.autohidesScrollers = false
        scroll.scrollerStyle = .overlay
        scroll.verticalScrollElasticity = .allowed

        let doc = QMXFlippedDocumentView(frame: NSRect(x: 0, y: 0, width: width, height: 1))
        let hosting = NSHostingView(rootView: content())
        hosting.translatesAutoresizingMaskIntoConstraints = false
        hosting.postsFrameChangedNotifications = true
        if #available(macOS 13.3, *) {
            hosting.safeAreaRegions = []
        }
        doc.addSubview(hosting)
        let widthConstraint = hosting.widthAnchor.constraint(equalToConstant: width)
        NSLayoutConstraint.activate([
            hosting.topAnchor.constraint(equalTo: doc.topAnchor),
            hosting.leadingAnchor.constraint(equalTo: doc.leadingAnchor),
            widthConstraint
        ])

        scroll.documentView = doc
        context.coordinator.scrollView = scroll
        context.coordinator.documentView = doc
        context.coordinator.hostingView = hosting
        context.coordinator.widthConstraint = widthConstraint
        context.coordinator.lastContentSignature = contentSignature
        context.coordinator.observeFrameChanges(of: hosting)
        controller.attach(to: scroll)
        return scroll
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: QMXScrollView, context: Context) -> CGSize? {
        let targetWidth = proposal.width ?? width
        let measured = context.coordinator.lastReportedHeight
        let fallback = min(maxHeight, proposal.height ?? maxHeight)
        let resolvedHeight = measured > 0 ? min(measured, maxHeight) : max(1, fallback)
        return CGSize(width: targetWidth, height: resolvedHeight)
    }

    func updateNSView(_ nsView: QMXScrollView, context: Context) {
        let coordinator = context.coordinator
        if nsView.hasVerticalScroller != isScrollable {
            nsView.hasVerticalScroller = isScrollable
        }
        var layoutInvalidated = false
        if let widthConstraint = coordinator.widthConstraint,
           abs(widthConstraint.constant - width) > 0.5 {
            widthConstraint.constant = width
            layoutInvalidated = true
        }
        coordinator.onContentHeightChange = onContentHeightChange
        if coordinator.lastContentSignature != contentSignature {
            coordinator.lastContentSignature = contentSignature
            coordinator.hostingView?.rootView = content()
            layoutInvalidated = true
        }

        if coordinator.lastTurnID != turnID {
            coordinator.lastTurnID = turnID
            controller.resetForNewTurn()
            layoutInvalidated = true
        }

        // The frame observer already syncs once the hosted content changes
        // size. Scheduling an unconditional sync on every update made each
        // sync invalidate layout, which re-ran updateNSView, which scheduled
        // another sync — a self-sustaining loop that pinned a CPU core.
        if layoutInvalidated {
            coordinator.scheduleSync()
        }
    }

    static func dismantleNSView(_ nsView: QMXScrollView, coordinator: Coordinator) {
        coordinator.stopObserving()
        coordinator.controller.detach()
    }

    @MainActor
    final class Coordinator {
        let width: CGFloat
        var lastTurnID: String
        let controller: SmartAutoScrollController
        var onContentHeightChange: (CGFloat) -> Void

        weak var scrollView: QMXScrollView?
        weak var documentView: QMXFlippedDocumentView?
        weak var hostingView: NSHostingView<Content>?
        var widthConstraint: NSLayoutConstraint?
        var lastContentSignature: String = ""
        private(set) var lastReportedHeight: CGFloat = 0
        private var syncScheduled = false
        nonisolated(unsafe) private var frameObserver: NSObjectProtocol?

        init(
            width: CGFloat,
            turnID: String,
            controller: SmartAutoScrollController,
            onContentHeightChange: @escaping (CGFloat) -> Void
        ) {
            self.width = width
            self.lastTurnID = turnID
            self.controller = controller
            self.onContentHeightChange = onContentHeightChange
        }

        func observeFrameChanges(of hosting: NSHostingView<Content>) {
            stopObserving()
            frameObserver = NotificationCenter.default.addObserver(
                forName: NSView.frameDidChangeNotification,
                object: hosting,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.scheduleSync()
                }
            }
        }

        /// Coalesces sync requests so a burst of layout notifications results
        /// in a single document-height pass per run loop turn.
        func scheduleSync() {
            guard !syncScheduled else { return }
            syncScheduled = true
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.syncScheduled = false
                self.syncDocumentHeight(syncScroll: true)
            }
        }

        func stopObserving() {
            if let frameObserver {
                NotificationCenter.default.removeObserver(frameObserver)
                self.frameObserver = nil
            }
        }

        func syncDocumentHeight(syncScroll: Bool) {
            guard let doc = documentView, let hosting = hostingView else { return }
            let fittingHeight = ceil(hosting.fittingSize.height)
            let frameHeight = ceil(hosting.frame.height)
            let targetHeight = max(1, max(fittingHeight, frameHeight))
            var heightChanged = false
            if abs(doc.frame.height - targetHeight) > 0.5 || abs(doc.frame.width - width) > 0.5 {
                doc.frame = NSRect(x: 0, y: 0, width: width, height: targetHeight)
                heightChanged = true
            }
            if abs(lastReportedHeight - targetHeight) > 0.5 {
                lastReportedHeight = targetHeight
                onContentHeightChange(targetHeight)
            }
            // Scrolling on every sync re-invalidated layout even when nothing
            // moved, so only follow the bottom when the content really grew.
            if syncScroll && heightChanged {
                controller.syncToBottomIfPinned()
            }
        }

        deinit {
            if let frameObserver {
                NotificationCenter.default.removeObserver(frameObserver)
            }
        }
    }
}
