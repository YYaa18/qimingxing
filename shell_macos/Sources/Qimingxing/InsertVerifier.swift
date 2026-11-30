import AppKit
import ApplicationServices
import Foundation

/// Headless acceptance for the v1.2 insert path. Uses an in-process NSTextView
/// so the AX write / re-select / delete mechanics are exercised without
/// touching the user's documents. Run via `Qimingxing --verify-insert`.
@MainActor
enum InsertVerifier {
    private static let baseline = "插入验证基线文本。"
    private static let inserted = "这是插入的验证内容。"

    static func runAll() {
        guard AXIsProcessTrusted() else {
            fail("accessibility permission is required")
            return
        }

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 420, height: 180),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        let textView = NSTextView(frame: NSRect(x: 0, y: 0, width: 420, height: 180))
        textView.string = baseline
        window.contentView = textView
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        window.makeFirstResponder(textView)
        textView.setSelectedRange(NSRange(location: (baseline as NSString).length, length: 0))
        pump(0.15)

        guard let snapshot = insertAndWait() else {
            fail("insertAtCursor returned no snapshot")
            return
        }
        let afterInsert = textView.string
        guard afterInsert == baseline + inserted else {
            fail("unexpected text after insert: \(afterInsert.debugDescription)")
            return
        }

        guard GhostWriteEngine.undoInsertion(snapshot) else {
            fail("undoInsertion returned false")
            return
        }
        pump(0.1)
        guard textView.string == baseline else {
            fail("unexpected text after undo: \(textView.string.debugDescription)")
            return
        }

        print("INSERT_VERIFY PASS")
    }

    private static func insertAndWait() -> UndoInsertionSnapshot? {
        var result: UndoInsertionSnapshot?
        let deadline = Date().addingTimeInterval(5)
        Task { @MainActor in
            GhostWriteEngine.insertAtCursor(
                with: inserted,
                targetApp: NSRunningApplication.current
            ) { snapshot in
                result = snapshot
            }
        }
        while result == nil, Date() < deadline {
            pump(0.05)
        }
        return result
    }

    private static func pump(_ seconds: TimeInterval) {
        RunLoop.current.run(until: Date().addingTimeInterval(seconds))
    }

    private static func fail(_ message: String) {
        print("INSERT_VERIFY FAIL: \(message)")
    }
}
