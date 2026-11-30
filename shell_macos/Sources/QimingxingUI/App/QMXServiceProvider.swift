import AppKit

/// Three one-way Services actions. The system menu sends the selected text on
/// the pasteboard; we capture the source app and start a turn in Quick Entry.
@MainActor
final class QMXServiceProvider: NSObject {
    static let shared = QMXServiceProvider()

    weak var quickEntryController: QuickEntryController?

    @objc func rewriteSelection(
        _ pboard: NSPasteboard,
        userData: String,
        error: AutoreleasingUnsafeMutablePointer<NSString>
    ) {
        handle(.rewrite, pboard: pboard, error: error)
    }

    @objc func explainSelection(
        _ pboard: NSPasteboard,
        userData: String,
        error: AutoreleasingUnsafeMutablePointer<NSString>
    ) {
        handle(.explain, pboard: pboard, error: error)
    }

    @objc func summarizeSelection(
        _ pboard: NSPasteboard,
        userData: String,
        error: AutoreleasingUnsafeMutablePointer<NSString>
    ) {
        handle(.summarize, pboard: pboard, error: error)
    }

    private func handle(
        _ mode: TurnMode,
        pboard: NSPasteboard,
        error: AutoreleasingUnsafeMutablePointer<NSString>
    ) {
        guard let text = pboard.string(forType: .string)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
            !text.isEmpty
        else {
            error.pointee = "没有选中文字" as NSString
            return
        }
        let frontmost = NSWorkspace.shared.frontmostApplication
        let sourceApp = frontmost?.bundleIdentifier == Bundle.main.bundleIdentifier
            ? nil
            : frontmost
        guard let controller = quickEntryController else {
            error.pointee = "启明星尚未就绪" as NSString
            return
        }
        controller.beginServiceTurn(text: text, mode: mode, sourceApp: sourceApp)
    }
}
