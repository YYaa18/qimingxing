import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

final class QMXTextView: NSTextView {
    var onSubmit: (() -> Void)?
    var onEscape: (() -> Void)?
    var onKeyCommand: ((ComposerPaletteKey) -> Bool)?
    var onPasteImage: ((Data) -> Void)?
    var placeholder: String = "" {
        didSet { needsDisplay = true }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        guard flags.contains(.command),
              let key = event.charactersIgnoringModifiers?.lowercased()
        else {
            return super.performKeyEquivalent(with: event)
        }
        switch key {
        case "c":
            copy(nil)
            return true
        case "v":
            paste(nil)
            return true
        case "x":
            cut(nil)
            return true
        case "a":
            selectAll(nil)
            return true
        case "z":
            if flags.contains(.shift) {
                undoManager?.redo()
            } else {
                undoManager?.undo()
            }
            return true
        default:
            return super.performKeyEquivalent(with: event)
        }
    }

    override func keyDown(with event: NSEvent) {
        if hasMarkedText() {
            super.keyDown(with: event)
            return
        }
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags.intersection([.shift, .option, .control, .command]).isEmpty {
            let key: ComposerPaletteKey?
            switch event.keyCode {
            case 126: key = .up
            case 125: key = .down
            case 53: key = .escape
            case 36, 76: key = .enter
            default: key = nil
            }
            if let key, onKeyCommand?(key) == true { return }
        }
        if event.keyCode == 53 { // Esc
            onEscape?()
            return
        }
        if (event.keyCode == 36 || event.keyCode == 76) && !event.modifierFlags.contains(.shift) {
            onSubmit?()
            return
        }
        super.keyDown(with: event)
        needsDisplay = true
    }

    override func didChangeText() {
        super.didChangeText()
        needsDisplay = true
        startCaretBlink()
    }

    override func layout() {
        super.layout()
        invalidateCaret()
    }

    private var caretTimer: Timer?
    private var caretVisible = false

    private var caretLineHeight: CGFloat {
        ceil((font ?? NSFont.systemFont(ofSize: 17)).boundingRectForFont.height)
    }

    /// AppKit's insertion rect for a multi-line composer can point at the
    /// first line (or above it). Locate the glyph at the caret and derive the
    /// line rect from the layout manager instead.
    private func caretRectInView() -> NSRect? {
        let origin = textContainerOrigin
        let lineHeight = caretLineHeight
        let length = textStorage?.length ?? 0
        let location = selectedRange().location
        var x = origin.x
        var y = origin.y
        var height = lineHeight

        if length > 0, location >= 0,
           let manager = layoutManager, let container = textContainer {
            if location < length {
                let glyph = manager.glyphIndexForCharacter(at: location)
                let rect = manager.boundingRect(
                    forGlyphRange: NSRange(location: glyph, length: 1),
                    in: container
                )
                x = origin.x + rect.minX
                y = origin.y + rect.minY
                height = max(rect.height, lineHeight)
            } else {
                let text = string as NSString
                if location > 0, text.character(at: location - 1) == 10 {
                    let extra = manager.extraLineFragmentRect
                    if extra.height > 0 {
                        y = origin.y + extra.minY
                        height = max(extra.height, lineHeight)
                    } else {
                        y = origin.y + manager.usedRect(for: container).maxY
                    }
                } else if location > 0 {
                    let glyph = manager.glyphIndexForCharacter(at: location - 1)
                    let rect = manager.boundingRect(
                        forGlyphRange: NSRange(location: glyph, length: 1),
                        in: container
                    )
                    x = origin.x + rect.maxX
                    y = origin.y + rect.minY
                    height = max(rect.height, lineHeight)
                }
            }
        }

        return NSRect(x: x - 1, y: y, width: 3, height: height)
    }

    private func invalidateCaret() {
        guard let rect = caretRectInView() else { return }
        setNeedsDisplay(rect.insetBy(dx: -4, dy: -1))
    }

    private func startCaretBlink() {
        caretTimer?.invalidate()
        caretVisible = true
        invalidateCaret()
        let timer = Timer(
            timeInterval: 0.5,
            repeats: true
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.blinkCaret()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        caretTimer = timer
    }

    private func stopCaretBlink() {
        caretTimer?.invalidate()
        caretTimer = nil
        caretVisible = false
        invalidateCaret()
    }

    private func blinkCaret() {
        caretVisible.toggle()
        invalidateCaret()
    }

    private var shouldDrawCaret: Bool {
        caretVisible
            && window?.isKeyWindow == true
            && selectedRange().length == 0
    }

    override func drawInsertionPoint(in rect: NSRect, color: NSColor, turnedOn flag: Bool) {
        // Custom caret is drawn in draw(_:) so it can be widened, snapped to
        // the text baseline and blinked independently of AppKit's 1pt bar.
    }

    override func becomeFirstResponder() -> Bool {
        let accepted = super.becomeFirstResponder()
        if accepted { startCaretBlink() }
        return accepted
    }

    override func resignFirstResponder() -> Bool {
        stopCaretBlink()
        return super.resignFirstResponder()
    }

    override func mouseDown(with event: NSEvent) {
        super.mouseDown(with: event)
        startCaretBlink()
    }

    override func setSelectedRange(
        _ charRange: NSRange,
        affinity: NSSelectionAffinity,
        stillSelecting stillSelectingFlag: Bool
    ) {
        super.setSelectedRange(charRange, affinity: affinity, stillSelecting: stillSelectingFlag)
        startCaretBlink()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window == nil {
            stopCaretBlink()
        } else {
            invalidateCaret()
        }
    }

    private static let accessiblePlaceholderColor = NSColor(name: nil) { appearance in
        let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        // Meets WCAG AA >= 4.5:1 on both #FFFFFF light surface (~7.0:1) and #17171A dark surface (~7.1:1).
        return isDark
            ? NSColor(srgbRed: 0xA1 / 255.0, green: 0xA1 / 255.0, blue: 0xAA / 255.0, alpha: 1.0)
            : NSColor(srgbRed: 0x59 / 255.0, green: 0x59 / 255.0, blue: 0x62 / 255.0, alpha: 1.0)
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        if string.isEmpty, !placeholder.isEmpty {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: font ?? NSFont.systemFont(ofSize: 17),
                .foregroundColor: Self.accessiblePlaceholderColor
            ]
            // The text container inset is what centers an empty single-line
            // composer, so the placeholder shares the caret's baseline.
            (placeholder as NSString).draw(at: textContainerOrigin, withAttributes: attrs)
        }
        if shouldDrawCaret, let caret = caretRectInView() {
            NSColor.labelColor.setFill()
            NSBezierPath(roundedRect: caret, xRadius: 1, yRadius: 1).fill()
        }
    }

    override func paste(_ sender: Any?) {
        let pb = NSPasteboard.general
        if let img = NSImage(pasteboard: pb),
           let tiff = img.tiffRepresentation,
           let rep = NSBitmapImageRep(data: tiff),
           let png = rep.representation(using: .png, properties: [:]) {
            onPasteImage?(png)
            return
        }
        super.paste(sender)
        scrollRangeToVisible(selectedRange())
    }
}
