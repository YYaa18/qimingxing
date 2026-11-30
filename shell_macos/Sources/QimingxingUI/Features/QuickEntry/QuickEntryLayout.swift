import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

enum QuickEntryLayout {
    static let chatWidth: CGFloat = 760
    static let wingWidth: CGFloat = 380
    static let answerWidth: CGFloat = 696
    static let inputHeight: CGFloat = 68
    static let footerHeight: CGFloat = 48
    static let idleHeight: CGFloat = 120       // 68 input + 4 breathing + 48 footer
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
        (stagedCount == 0 && uploadingCount == 0) ? 0 : 38
    }

    static func inputExtraHeight(for text: String) -> CGFloat {
        guard !text.isEmpty else { return 0 }
        let charsPerLine = 28
        var lines = 0
        for line in text.components(separatedBy: "\n") {
            lines += max(1, Int(ceil(Double(line.count) / Double(charsPerLine))))
        }
        return CGFloat(min(max(lines - 1, 0), 8)) * 24
    }
}

