import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

enum QuickEntryDrawer: Equatable {
    case none
    case contextPicker
    case skill
    case files
    case model
    case promote
}

enum QuickEntryEscapeAction: Equatable {
    case closeDrawer(QuickEntryDrawer)
    case closeSources
    case closeEarlierTurns
    case closeWing
    case closePanel
}

enum QuickEntryLayout {
    static let chatWidth: CGFloat = 760
    static let wingWidth: CGFloat = 380
    /// Unified horizontal rail for header, context strip, drawers, and footer.
    static let chromeInset: CGFloat = 20
    /// Reading stage horizontal inset for editorial prose & cards.
    static let stageInset: CGFloat = 24
    static let answerWidth: CGFloat = chatWidth - stageInset * 2 // 712
    static let inputHeight: CGFloat = 68
    static let footerHeight: CGFloat = 48
    static let idleHeight: CGFloat = 120       // 68 input + 4 breathing + 48 footer
    static let contextStripHeight: CGFloat = 38
    static let statusBarHeight: CGFloat = 28
    static let thinkingHeight: CGFloat = 248   // Legacy reference only; live panel uses compactThinkingHeight
    static let answeringHeight: CGFloat = 520
    static let wingMinHeight: CGFloat = 430
    static let panelChrome: CGFloat = inputHeight + 2 + footerHeight // 118

    static func compactThinkingHeight(
        promptHeight: CGFloat,
        attachmentBarHeight: CGFloat,
        inputExtraHeight: CGFloat
    ) -> CGFloat {
        let stagePadding: CGFloat = 40
        let promptSpacing: CGFloat = promptHeight > 0 ? 10 : 0
        return panelChrome + inputExtraHeight + attachmentBarHeight + stagePadding + promptHeight + promptSpacing + statusBarHeight
    }

    static func attachmentBarHeight(stagedCount: Int, uploadingCount: Int) -> CGFloat {
        (stagedCount == 0 && uploadingCount == 0) ? 0 : contextStripHeight
    }

    /// Estimates extra vertical height for multi-line composer input using visual width units:
    /// CJK / wide scalars count as 1.0 unit while ASCII / narrow scalars count as 0.54 units,
    /// matching the ~510pt usable width of the 17pt spotlight input without inflating English text.
    static func inputExtraHeight(for text: String) -> CGFloat {
        guard !text.isEmpty else { return 0 }
        let unitsPerLine: Double = 30.0
        var lines = 0
        for line in text.components(separatedBy: "\n") {
            if line.isEmpty {
                lines += 1
                continue
            }
            var visualUnits: Double = 0
            for scalar in line.unicodeScalars {
                visualUnits += isWideScalar(scalar) ? 1.0 : 0.54
            }
            lines += max(1, Int(ceil(visualUnits / unitsPerLine)))
        }
        return CGFloat(min(max(lines - 1, 0), 8)) * 24
    }

    static func resolveEscapeAction(
        activeDrawer: QuickEntryDrawer,
        showSourcesDrawer: Bool,
        showEarlierTurnsDrawer: Bool,
        isWorkspaceWingOpen: Bool
    ) -> QuickEntryEscapeAction {
        if activeDrawer != .none {
            return .closeDrawer(activeDrawer)
        }
        if showSourcesDrawer {
            return .closeSources
        }
        if showEarlierTurnsDrawer {
            return .closeEarlierTurns
        }
        if isWorkspaceWingOpen {
            return .closeWing
        }
        return .closePanel
    }

    private static func isWideScalar(_ scalar: UnicodeScalar) -> Bool {
        let v = scalar.value
        return (0x1100...0x115F).contains(v)
            || (0x2E80...0xA4CF).contains(v)
            || (0xAC00...0xD7A3).contains(v)
            || (0xF900...0xFAFF).contains(v)
            || (0xFE10...0xFE6F).contains(v)
            || (0xFF00...0xFF60).contains(v)
            || (0xFFE0...0xFFE6).contains(v)
            || (0x20000...0x2FFFD).contains(v)
    }
}
