import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

struct ChineseIMETextView: NSViewRepresentable {
    @Binding var text: String
    let focusToken: UUID
    let fontSize: CGFloat
    let placeholder: String
    let onSubmit: () -> Void
    let onEscape: () -> Void
    var onKeyCommand: ((ComposerPaletteKey) -> Bool)? = nil
    let onPasteImage: (Data) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = true
        scroll.hasHorizontalScroller = false
        scroll.autohidesScrollers = true
        scroll.verticalScrollElasticity = .none

        let tv = QMXTextView()
        tv.delegate = context.coordinator
        tv.isRichText = false
        tv.allowsUndo = true
        tv.font = NSFont.systemFont(ofSize: fontSize)
        tv.textColor = .labelColor
        tv.insertionPointColor = .clear
        tv.drawsBackground = false
        tv.isEditable = true
        tv.isSelectable = true
        tv.isVerticallyResizable = true
        tv.isHorizontallyResizable = false
        tv.autoresizingMask = [.width]
        // Keep one stable optical inset so the 17pt single-line baseline centers cleanly
        // inside the 68pt input row alongside the 19pt brand mark and 26pt keycaps.
        tv.textContainerInset = NSSize(width: 0, height: 23)
        tv.textContainer?.lineFragmentPadding = 0
        tv.textContainer?.widthTracksTextView = true
        tv.textContainer?.containerSize = NSSize(
            width: 0,
            height: CGFloat.greatestFiniteMagnitude
        )
        tv.minSize = NSSize(width: 0, height: 68)
        tv.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        tv.frame = NSRect(x: 0, y: 0, width: 560, height: 68)
        tv.placeholder = placeholder
        tv.onSubmit = onSubmit
        tv.onEscape = onEscape
        tv.onKeyCommand = onKeyCommand
        tv.onPasteImage = onPasteImage

        scroll.documentView = tv
        context.coordinator.textView = tv
        context.coordinator.focusObserver = NotificationCenter.default.addObserver(
            forName: .qmxFocusComposer,
            object: nil,
            queue: .main
        ) { [weak tv] _ in
            Task { @MainActor [weak tv] in
                guard let tv, let window = tv.window else { return }
                // Respect active auxiliary editors (e.g. command/context palette search box).
                if let responder = window.firstResponder as? NSTextView, responder !== tv {
                    return
                }
                NSApp.activate(ignoringOtherApps: true)
                window.makeKey()
                window.makeFirstResponder(tv)
            }
        }
        return scroll
    }

    func updateNSView(_ nsView: NSScrollView, context: Context) {
        guard let tv = context.coordinator.textView else { return }

        if tv.font?.pointSize != fontSize {
            tv.font = NSFont.systemFont(ofSize: fontSize)
            tv.needsDisplay = true
        }
        if !tv.hasMarkedText() && tv.string != text {
            tv.string = text
            tv.needsDisplay = true
        }
        tv.placeholder = placeholder
        tv.onSubmit = onSubmit
        tv.onEscape = onEscape
        tv.onKeyCommand = onKeyCommand
        tv.onPasteImage = onPasteImage

        let width = nsView.contentSize.width
        let height = max(68, nsView.contentSize.height)
        if width > 0,
           abs(tv.frame.width - width) > 0.5 || abs(tv.frame.height - height) > 0.5 {
            tv.frame = NSRect(x: 0, y: 0, width: width, height: height)
            tv.textContainer?.containerSize = NSSize(
                width: width,
                height: CGFloat.greatestFiniteMagnitude
            )
        }

        if context.coordinator.lastFocusToken != focusToken {
            context.coordinator.lastFocusToken = focusToken
            DispatchQueue.main.async { [weak tv] in
                guard let tv, let window = tv.window else { return }
                if let responder = window.firstResponder as? NSTextView, responder !== tv {
                    return
                }
                window.makeFirstResponder(tv)
            }
        }
    }

    static func dismantleNSView(_ nsView: NSScrollView, coordinator: Coordinator) {
        if let observer = coordinator.focusObserver {
            NotificationCenter.default.removeObserver(observer)
        }
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: ChineseIMETextView
        weak var textView: QMXTextView?
        var lastFocusToken: UUID = UUID()
        var focusObserver: NSObjectProtocol?

        init(_ parent: ChineseIMETextView) {
            self.parent = parent
        }

        func textDidChange(_ notification: Notification) {
            guard let tv = textView else { return }
            tv.needsDisplay = true
            tv.scrollRangeToVisible(tv.selectedRange())
            guard !tv.hasMarkedText() else { return }
            parent.text = tv.string
        }
    }
}
