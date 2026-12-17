import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

/// AppKit's clip view is independent of SwiftUI's draft/palette height transitions.
@MainActor
struct QMXDraftViewport {
    private let text: String
    private let selections: [NSValue]
    private let affinity: NSSelectionAffinity
    private let origin: NSPoint

    init(scrollView: NSScrollView, textView: NSTextView) {
        text = textView.string
        selections = textView.selectedRanges
        affinity = textView.selectionAffinity
        origin = scrollView.contentView.bounds.origin
    }

    func restore(scrollView: NSScrollView, textView: NSTextView) {
        // A reset, recall or edit after reopening should not restore another draft.
        guard textView.string == text else { return }
        if textView.selectedRanges != selections || textView.selectionAffinity != affinity {
            textView.setSelectedRanges(selections, affinity: affinity, stillSelecting: false)
        }
        if let container = textView.textContainer {
            textView.layoutManager?.ensureLayout(for: container)
        }
        scrollView.layoutSubtreeIfNeeded()
        let clip = scrollView.contentView
        var proposedBounds = clip.bounds
        proposedBounds.origin = origin
        clip.scroll(to: clip.constrainBoundsRect(proposedBounds).origin)
        scrollView.reflectScrolledClipView(clip)
    }
}

struct ChineseIMETextView: NSViewRepresentable {
    @Binding var text: String
    let focusToken: UUID
    let fontSize: CGFloat
    let placeholder: String
    var isInputLocked: Bool = false
    let onSubmit: () -> Void
    let onEscape: () -> Void
    var onKeyCommand: ((ComposerPaletteKey) -> Bool)? = nil
    var onExplicitPaletteTrigger: ((ComposerPaletteMode) -> Void)? = nil
    var onLockedClick: (() -> Void)? = nil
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
        tv.isInputLocked = isInputLocked
        tv.onSubmit = onSubmit
        tv.onEscape = onEscape
        tv.onKeyCommand = onKeyCommand
        tv.onExplicitPaletteTrigger = onExplicitPaletteTrigger
        tv.onLockedClick = onLockedClick
        tv.onPasteImage = onPasteImage

        scroll.documentView = tv
        context.coordinator.textView = tv
        context.coordinator.focusObserver = NotificationCenter.default.addObserver(
            forName: .qmxFocusComposer,
            object: nil,
            queue: .main
        ) { [weak tv] _ in
            Task { @MainActor [weak tv] in
                guard let tv, !tv.isInputLocked, let window = tv.window else { return }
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
        let coordinator = context.coordinator
        guard let tv = coordinator.textView else { return }
        coordinator.parent = self

        if isInputLocked, !tv.isInputLocked, coordinator.parkedViewport == nil {
            coordinator.parkedViewport = QMXDraftViewport(scrollView: nsView, textView: tv)
        }

        if tv.font?.pointSize != fontSize {
            tv.font = NSFont.systemFont(ofSize: fontSize)
            tv.needsDisplay = true
        }
        if !tv.hasMarkedText() && tv.string != text {
            tv.string = text
            tv.needsDisplay = true
        }
        tv.placeholder = placeholder
        if tv.isInputLocked != isInputLocked {
            tv.isInputLocked = isInputLocked
        }
        tv.onSubmit = onSubmit
        tv.onEscape = onEscape
        tv.onKeyCommand = onKeyCommand
        tv.onExplicitPaletteTrigger = onExplicitPaletteTrigger
        tv.onLockedClick = onLockedClick
        tv.onPasteImage = onPasteImage

        let width = nsView.contentSize.width
        let height = max(68, nsView.contentSize.height)
        if width > 0 {
            // This is the document view, not the viewport. Shrinking a long document
            // to the clip height every update clamps its scroll offset to the top.
            if abs(tv.frame.width - width) > 0.5 {
                tv.textContainer?.containerSize = NSSize(
                    width: width,
                    height: CGFloat.greatestFiniteMagnitude
                )
                tv.setFrameSize(NSSize(width: width, height: max(height, tv.frame.height)))
            } else if tv.frame.height < height - 0.5 {
                tv.setFrameSize(NSSize(width: width, height: height))
            }
        }

        let focusChanged = coordinator.lastFocusToken != focusToken
        coordinator.lastFocusToken = focusToken
        let shouldRestoreViewport = !isInputLocked && coordinator.parkedViewport != nil
        if !isInputLocked, focusChanged || shouldRestoreViewport {
            let scheduledToken = focusToken
            DispatchQueue.main.async { [weak tv, weak nsView, weak coordinator] in
                guard let tv, let nsView, let coordinator, !tv.isInputLocked,
                      coordinator.lastFocusToken == scheduledToken, let window = tv.window
                else { return }
                if let responder = window.firstResponder as? NSTextView, responder !== tv {
                    return
                }
                window.makeFirstResponder(tv)
                // Restore after focus and layout; first-responder changes can scroll
                // to the caret, which is not necessarily where the user was reading.
                let viewport = coordinator.parkedViewport
                coordinator.parkedViewport = nil
                viewport?.restore(scrollView: nsView, textView: tv)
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
        var parkedViewport: QMXDraftViewport?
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
