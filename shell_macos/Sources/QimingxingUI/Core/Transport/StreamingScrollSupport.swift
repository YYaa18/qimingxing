import AppKit
import CoreVideo
import Foundation
import SwiftUI

// MARK: - Monotonic Panel Height Engine

/// Guarantees panel height grows monotonically downward within a turn, only
/// fires resizes when height changes by >= 0.5pt (or aligns at screen/max cap),
/// never shrinks on turn completion, and resets only on explicit collapse.
struct MonotonicPanelHeightEngine {
    private(set) var monotonicHeight: CGFloat
    private let baseHeight: CGFloat
    private let minStepThreshold: CGFloat = 0.5

    init(baseHeight: CGFloat = 120) {
        self.baseHeight = baseHeight
        self.monotonicHeight = baseHeight
    }

    mutating func reset() {
        monotonicHeight = baseHeight
    }

    mutating func evaluate(
        measured: CGFloat,
        maxAllowed: CGFloat,
        currentHeight: CGFloat,
        isExpanded: Bool,
        allowShrink: Bool = false
    ) -> (target: CGFloat, shouldUpdate: Bool) {
        let boundedMax = max(baseHeight, maxAllowed)
        guard isExpanded else {
            monotonicHeight = baseHeight
            let idleTarget = min(boundedMax, max(baseHeight, measured))
            return (idleTarget, abs(idleTarget - currentHeight) >= 0.5)
        }

        let candidate = min(boundedMax, max(baseHeight, measured))
        if allowShrink {
            monotonicHeight = candidate
            return (candidate, abs(candidate - currentHeight) >= 0.5)
        }

        let nextMonotonic = max(monotonicHeight, candidate)
        monotonicHeight = nextMonotonic

        let diff = nextMonotonic - currentHeight
        let atCapNeedsAlign = nextMonotonic >= boundedMax - 0.5 && abs(diff) >= 0.5
        let shouldUpdate = diff >= minStepThreshold || atCapNeedsAlign
        return (nextMonotonic, shouldUpdate)
    }
}

// MARK: - Smart Auto-Scroll Controller & Native QMXScrollView

final class QMXFlippedDocumentView: NSView {
    override var isFlipped: Bool { true }
}

final class QMXScrollView: NSScrollView {
    var onUserScrollUp: (() -> Void)?

    override func scrollWheel(with event: NSEvent) {
        if event.scrollingDeltaY > 0, let doc = documentView {
            let scrollable = doc.bounds.height > contentView.bounds.height + 1.0
            if scrollable {
                onUserScrollUp?()
            }
        }
        super.scrollWheel(with: event)
    }
}

@MainActor
final class SmartAutoScrollController: ObservableObject {
    @Published private(set) var isPinnedToBottom: Bool = true
    @Published private(set) var hasUnreadContentBelow: Bool = false

    weak var scrollView: QMXScrollView?
    private var isProgrammaticScroll = false
    private let bottomThreshold: CGFloat = 24.0
    nonisolated(unsafe) private var observers: [NSObjectProtocol] = []

    func attach(to scrollView: QMXScrollView) {
        guard self.scrollView !== scrollView else { return }
        detach()
        self.scrollView = scrollView
        scrollView.contentView.postsBoundsChangedNotifications = true
        scrollView.onUserScrollUp = { [weak self] in
            MainActor.assumeIsolated {
                self?.handleUserScrollUp()
            }
        }

        let center = NotificationCenter.default
        observers.append(
            center.addObserver(
                forName: NSScrollView.didLiveScrollNotification,
                object: scrollView,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.handleViewportChanged()
                }
            }
        )
        observers.append(
            center.addObserver(
                forName: NSView.boundsDidChangeNotification,
                object: scrollView.contentView,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    self?.handleViewportChanged()
                }
            }
        )
    }

    func detach() {
        let center = NotificationCenter.default
        for observer in observers {
            center.removeObserver(observer)
        }
        observers.removeAll()
        scrollView?.onUserScrollUp = nil
        scrollView = nil
    }

    func resetForNewTurn() {
        isPinnedToBottom = true
        hasUnreadContentBelow = false
        guard let scrollView else { return }
        isProgrammaticScroll = true
        scrollView.contentView.scroll(to: .zero)
        scrollView.reflectScrolledClipView(scrollView.contentView)
        isProgrammaticScroll = false
    }

    func syncToBottomIfPinned() {
        guard let scrollView, let doc = scrollView.documentView else { return }
        let docHeight = doc.bounds.height
        let clipHeight = scrollView.contentView.bounds.height
        guard docHeight > clipHeight + 0.5 else {
            isPinnedToBottom = true
            hasUnreadContentBelow = false
            return
        }
        guard isPinnedToBottom else {
            hasUnreadContentBelow = true
            return
        }

        isProgrammaticScroll = true
        let targetY = max(0, docHeight - clipHeight)
        scrollView.contentView.scroll(to: NSPoint(x: 0, y: targetY))
        scrollView.reflectScrolledClipView(scrollView.contentView)
        isProgrammaticScroll = false
        hasUnreadContentBelow = false
    }

    func scrollToBottomAnimated() {
        guard let scrollView, let doc = scrollView.documentView else { return }
        let targetY = max(0, doc.bounds.height - scrollView.contentView.bounds.height)
        isPinnedToBottom = true
        hasUnreadContentBelow = false
        isProgrammaticScroll = true

        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            scrollView.contentView.scroll(to: NSPoint(x: 0, y: targetY))
            scrollView.reflectScrolledClipView(scrollView.contentView)
            isProgrammaticScroll = false
            return
        }

        NSAnimationContext.runAnimationGroup({ context in
            context.duration = 0.18
            context.timingFunction = CAMediaTimingFunction(name: .easeOut)
            scrollView.contentView.animator().setBoundsOrigin(NSPoint(x: 0, y: targetY))
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, let scrollView = self.scrollView else { return }
                scrollView.reflectScrolledClipView(scrollView.contentView)
                self.isProgrammaticScroll = false
            }
        })
    }

    private func handleUserScrollUp() {
        if isPinnedToBottom {
            isPinnedToBottom = false
        }
    }

    private func handleViewportChanged() {
        guard !isProgrammaticScroll, let scrollView, let doc = scrollView.documentView else { return }
        let docHeight = doc.bounds.height
        let clipBounds = scrollView.contentView.bounds
        guard docHeight > clipBounds.height + 0.5 else {
            isPinnedToBottom = true
            hasUnreadContentBelow = false
            return
        }
        let distanceToBottom = max(0, docHeight - clipBounds.maxY)
        if distanceToBottom <= bottomThreshold {
            isPinnedToBottom = true
            hasUnreadContentBelow = false
        }
    }

    deinit {
        for observer in observers {
            NotificationCenter.default.removeObserver(observer)
        }
    }
}
