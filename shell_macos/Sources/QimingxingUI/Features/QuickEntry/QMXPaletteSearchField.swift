import AppKit
import SwiftUI

/// AppKit-backed single-line search input for QuickEntry `/` and `@` drawers.
/// Guarantees immediate `firstResponder` acquisition on mount (whether opened via mouse click
/// or keyboard trigger), native Cmd+V / right-click paste, and IME-safe Esc/Return handling.
struct QMXPaletteSearchField: NSViewRepresentable {
    let placeholder: String
    @Binding var text: String
    let focusToken: UUID
    let onSubmit: () -> Void
    var onFocusChange: ((Bool) -> Void)? = nil

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> QMXPaletteSearchNSTextField {
        let field = QMXPaletteSearchNSTextField()
        field.delegate = context.coordinator
        field.isBordered = false
        field.isBezeled = false
        field.drawsBackground = false
        field.focusRingType = .none
        field.font = NSFont.systemFont(ofSize: 13)
        field.textColor = .labelColor
        field.placeholderString = placeholder
        field.lineBreakMode = .byTruncatingTail
        field.usesSingleLineMode = true
        field.cell?.isScrollable = true
        field.cell?.wraps = false
        field.stringValue = text
        field.setAccessibilityLabel(placeholder)
        field.setAccessibilityPlaceholderValue(placeholder)
        field.onDidMoveToWindow = { [weak field] in
            field?.acquireFocusIfNeeded()
        }
        context.coordinator.textField = field
        context.coordinator.lastFocusToken = focusToken
        return field
    }

    func updateNSView(_ nsView: QMXPaletteSearchNSTextField, context: Context) {
        context.coordinator.parent = self
        if nsView.placeholderString != placeholder {
            nsView.placeholderString = placeholder
            nsView.setAccessibilityLabel(placeholder)
            nsView.setAccessibilityPlaceholderValue(placeholder)
        }
        let hasMarkedText = (nsView.currentEditor() as? NSTextView)?.hasMarkedText() ?? false
        if !hasMarkedText && nsView.stringValue != text {
            nsView.stringValue = text
        }
        if context.coordinator.lastFocusToken != focusToken {
            context.coordinator.lastFocusToken = focusToken
            nsView.acquireFocusIfNeeded()
        }
    }

    @MainActor
    final class Coordinator: NSObject, NSTextFieldDelegate {
        var parent: QMXPaletteSearchField
        weak var textField: QMXPaletteSearchNSTextField?
        var lastFocusToken: UUID = UUID()

        init(_ parent: QMXPaletteSearchField) {
            self.parent = parent
        }

        func controlTextDidBeginEditing(_ obj: Notification) {
            parent.onFocusChange?(true)
        }

        func controlTextDidEndEditing(_ obj: Notification) {
            parent.onFocusChange?(false)
        }

        func controlTextDidChange(_ obj: Notification) {
            guard let field = textField else { return }
            let next = field.stringValue
            if parent.text != next {
                parent.text = next
            }
        }

        func control(
            _ control: NSControl,
            textView: NSTextView,
            doCommandBy commandSelector: Selector
        ) -> Bool {
            if commandSelector == #selector(NSResponder.insertNewline(_:)) {
                if textView.hasMarkedText() {
                    return false
                }
                parent.onSubmit()
                return true
            }
            if commandSelector == #selector(NSResponder.moveUp(_:))
                || commandSelector == #selector(NSResponder.moveDown(_:)) {
                return true
            }
            if commandSelector == #selector(NSResponder.cancelOperation(_:)) {
                return !textView.hasMarkedText()
            }
            return false
        }
    }
}

final class QMXPaletteSearchNSTextField: NSTextField {
    var onDidMoveToWindow: (() -> Void)?

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil {
            onDidMoveToWindow?()
        }
    }

    @MainActor
    func acquireFocusIfNeeded() {
        guard let window else { return }
        if !isCurrentlyFocused(in: window) {
            window.makeFirstResponder(self)
        }
        DispatchQueue.main.async { [weak self] in
            guard let self, let win = self.window else { return }
            if !self.isCurrentlyFocused(in: win) {
                win.makeFirstResponder(self)
            }
        }
    }

    @MainActor
    private func isCurrentlyFocused(in window: NSWindow) -> Bool {
        if window.firstResponder === self {
            return true
        }
        if let editor = currentEditor(), window.firstResponder === editor {
            return true
        }
        return false
    }
}
