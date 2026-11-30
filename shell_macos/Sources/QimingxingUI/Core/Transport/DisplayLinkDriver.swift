import AppKit
import CoreVideo
import Foundation
import SwiftUI

// MARK: - DisplayLink Driver

/// Bridges CVDisplayLink (or Reduce-Motion-aware timer fallback) onto the main
/// actor so both AdaptiveStreamRevealer and MonotonicPanelHeightEngine tick in
/// lockstep with the display refresh rate instead of fixed 30Hz/60Hz sleeps.
@MainActor
final class DisplayLinkDriver {
    private final class CallbackBox: @unchecked Sendable {
        weak var driver: DisplayLinkDriver?
    }

    nonisolated(unsafe) private var displayLink: CVDisplayLink?
    private var callbackBox: CallbackBox?
    private var lastTickUptime: TimeInterval = 0
    private var onTick: (@MainActor (TimeInterval) -> Void)?
    nonisolated(unsafe) private var fallbackTimer: Timer?

    var isRunning: Bool {
        displayLink != nil || fallbackTimer != nil
    }

    func start(onTick: @escaping @MainActor (TimeInterval) -> Void) {
        self.onTick = onTick
        guard !isRunning else { return }
        lastTickUptime = ProcessInfo.processInfo.systemUptime

        var link: CVDisplayLink?
        let status = CVDisplayLinkCreateWithActiveCGDisplays(&link)
        guard status == kCVReturnSuccess, let link else {
            startFallbackTimer()
            return
        }

        let box = CallbackBox()
        box.driver = self
        self.callbackBox = box

        let userInfo = Unmanaged.passUnretained(box).toOpaque()
        let setResult = CVDisplayLinkSetOutputCallback(
            link,
            { _, _, _, _, _, userInfo in
                guard let userInfo else { return kCVReturnSuccess }
                let box = Unmanaged<CallbackBox>.fromOpaque(userInfo).takeUnretainedValue()
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        box.driver?.handleFrameTick()
                    }
                }
                return kCVReturnSuccess
            },
            userInfo
        )

        if setResult == kCVReturnSuccess, CVDisplayLinkStart(link) == kCVReturnSuccess {
            self.displayLink = link
        } else {
            self.callbackBox = nil
            startFallbackTimer()
        }
    }

    func stop() {
        if let link = displayLink {
            CVDisplayLinkStop(link)
            displayLink = nil
        }
        callbackBox?.driver = nil
        callbackBox = nil
        fallbackTimer?.invalidate()
        fallbackTimer = nil
        onTick = nil
    }

    private func startFallbackTimer() {
        let timer = Timer(timeInterval: 1.0 / 60.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.handleFrameTick()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        fallbackTimer = timer
    }

    private func handleFrameTick() {
        guard isRunning, let onTick else { return }
        let now = ProcessInfo.processInfo.systemUptime
        let rawDt = now - lastTickUptime
        lastTickUptime = now
        let dt = min(max(rawDt, 1.0 / 240.0), 0.05)
        onTick(dt)
    }

    deinit {
        if let link = displayLink {
            CVDisplayLinkStop(link)
        }
        fallbackTimer?.invalidate()
    }
}
