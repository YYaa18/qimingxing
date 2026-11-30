import AppKit
import CoreVideo
import Foundation
import SwiftUI

// MARK: - Adaptive Stream Revealer

/// Display-refresh-synchronized adaptive character revealer.
/// Uses `[Character]` (Unicode grapheme clusters) so CJK and ZWJ emoji never
/// split mid-codepoint, smoothly catches up on network bursts, and sprints to
/// completion within ~150-220ms after `output.turn_end`.
@MainActor
final class AdaptiveStreamRevealer: ObservableObject {
    @Published private(set) var revealedText: String = ""
    @Published private(set) var isRevealing: Bool = false

    private(set) var activeTurnId: String = ""
    private var fullCharacters: [Character] = []
    private(set) var revealedCount: Int = 0
    private var fractionalCarry: Double = 0.0
    private var serverTurnEnded: Bool = false
    private var onFinishCallback: (() -> Void)?
    private var didFireFinish: Bool = false

    private let driver = DisplayLinkDriver()

    // Velocity tuning parameters
    private let baseCPS: Double = 55.0
    private let catchUpTau: Double = 0.25
    private let finishTau: Double = 0.14
    private let maxCharsPerFrame: Int = 28

    var backlogCount: Int {
        max(0, fullCharacters.count - revealedCount)
    }

    var totalCharacterCount: Int {
        fullCharacters.count
    }

    func reset(turnId: String, onFinish: (() -> Void)? = nil) {
        driver.stop()
        activeTurnId = turnId
        fullCharacters = []
        revealedCount = 0
        fractionalCarry = 0.0
        serverTurnEnded = false
        didFireFinish = false
        revealedText = ""
        isRevealing = false
        onFinishCallback = onFinish
    }

    func updateOnFinish(_ onFinish: @escaping () -> Void) {
        onFinishCallback = onFinish
    }

    /// Appends an incremental delta for `turnId`.
    func appendDelta(_ delta: String, turnId: String) {
        guard turnId == activeTurnId, !delta.isEmpty else { return }
        fullCharacters.append(contentsOf: delta)
        handleBufferUpdated()
    }

    /// Synchronizes full accumulated answer text from `BrainClient` without
    /// discarding already-revealed progress when the string only appends.
    func updateFullText(_ fullText: String, turnId: String) {
        guard turnId == activeTurnId else { return }
        let nextChars = Array(fullText)
        if nextChars.count < revealedCount || !startsWithRevealed(nextChars) {
            revealedCount = 0
            revealedText = ""
            fractionalCarry = 0.0
        }
        fullCharacters = nextChars
        handleBufferUpdated()
    }

    /// Marks the server stream as ended (`output.turn_end` / `isStreaming == false`).
    func markServerTurnEnded(turnId: String) {
        guard turnId == activeTurnId else { return }
        serverTurnEnded = true

        if shouldBypassAnimation || revealedCount >= fullCharacters.count {
            flushImmediately()
        } else if !driver.isRunning {
            isRevealing = true
            startDriver()
        }
    }

    func stop() {
        driver.stop()
        isRevealing = false
    }

    /// Advances revealed characters for frame interval `dt` (seconds).
    /// Exposed internally for deterministic testing.
    func tick(dt: TimeInterval) {
        guard isRevealing else { return }
        let clampedDt = min(max(dt, 1.0 / 240.0), 0.05)
        let backlog = fullCharacters.count - revealedCount

        guard backlog > 0 else {
            if serverTurnEnded {
                completeReveal()
            } else {
                driver.stop()
                isRevealing = false
            }
            return
        }

        let targetCPS = currentTargetCPS(backlog: backlog)
        fractionalCarry += targetCPS * clampedDt
        let step = min(backlog, min(maxCharsPerFrame, Int(floor(fractionalCarry))))

        if step > 0 {
            fractionalCarry -= Double(step)
            revealedCount += step
            revealedText = String(fullCharacters.prefix(revealedCount))
        }

        if serverTurnEnded && revealedCount >= fullCharacters.count {
            completeReveal()
        }
    }

    /// Computes target reveal speed in characters/second for a given backlog.
    func currentTargetCPS(backlog: Int) -> Double {
        if serverTurnEnded {
            return max(120.0, Double(backlog) / finishTau)
        } else if backlog <= 15 {
            return baseCPS
        } else {
            return max(baseCPS, Double(backlog) / catchUpTau)
        }
    }

    private var shouldBypassAnimation: Bool {
        QMXTheme.isHeadlessDump || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    }

    private func startsWithRevealed(_ candidate: [Character]) -> Bool {
        guard revealedCount > 0 else { return true }
        guard candidate.count >= revealedCount else { return false }
        for i in 0..<revealedCount where candidate[i] != fullCharacters[i] {
            return false
        }
        return true
    }

    private func handleBufferUpdated() {
        if shouldBypassAnimation {
            flushImmediately()
            return
        }
        if revealedCount < fullCharacters.count {
            isRevealing = true
            startDriver()
        } else if serverTurnEnded {
            completeReveal()
        }
    }

    private func startDriver() {
        guard !driver.isRunning else { return }
        driver.start { [weak self] dt in
            self?.tick(dt: dt)
        }
    }

    private func flushImmediately() {
        driver.stop()
        revealedCount = fullCharacters.count
        revealedText = String(fullCharacters)
        if serverTurnEnded {
            completeReveal()
        } else {
            isRevealing = false
        }
    }

    private func completeReveal() {
        driver.stop()
        isRevealing = false
        fractionalCarry = 0.0
        guard !didFireFinish else { return }
        didFireFinish = true
        onFinishCallback?()
    }
}
