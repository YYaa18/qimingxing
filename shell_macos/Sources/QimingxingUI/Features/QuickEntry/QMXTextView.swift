import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

final class QMXTextView: NSTextView {
    var onSubmit: (() -> Void)?
    var onEscape: (() -> Void)?
    var onKeyCommand: ((ComposerPaletteKey) -> Bool)?
    var onPasteImage: ((Data) -> Void)?
    /// Fired only when the user explicitly types `@` or `/` at a valid word boundary
    /// (never on paste, undo/redo, or programmatic text assignment).
    var onExplicitPaletteTrigger: ((ComposerPaletteMode) -> Void)?
    /// Fired when the user clicks the locked draft while a palette drawer is open.
    var onLockedClick: (() -> Void)?
    private var isPasting: Bool = false
    /// When true (e.g. `/` or `@` drawer is open), block all focus, key, and paste routing
    /// so the auxiliary search field is the sole input target.
    var isInputLocked: Bool = false {
        didSet {
            isEditable = !isInputLocked
            if isInputLocked, window?.firstResponder === self {
                stopCaretBlink()
                window?.makeFirstResponder(nil)
            }
            needsDisplay = true
        }
    }
    var placeholder: String = "" {
        didSet { needsDisplay = true }
    }

    /// Determines whether an explicitly typed character should open the `@` or `/` palette.
    /// Only single-character `@` or `/` at index 0 or immediately following whitespace triggers.
    static func explicitPaletteTriggerMode(
        forInsertedText inserted: String,
        in currentText: String,
        atUTF16Location location: Int
    ) -> ComposerPaletteMode? {
        let mode: ComposerPaletteMode
        if inserted == "@" {
            mode = .resourceMention
        } else if inserted == "/" {
            mode = .skillInvocation
        } else {
            return nil
        }
        guard location >= 0 else { return nil }
        if location == 0 {
            return mode
        }
        let utf16 = currentText.utf16
        guard location <= utf16.count,
              let endIdx = utf16.index(utf16.startIndex, offsetBy: location, limitedBy: utf16.endIndex),
              let scalarEnd = endIdx.samePosition(in: currentText),
              scalarEnd > currentText.startIndex
        else {
            return nil
        }
        let preceding = currentText[currentText.index(before: scalarEnd)]
        guard preceding.isWhitespace else { return nil }
        return mode
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        guard !isInputLocked, window?.firstResponder === self else {
            return false
        }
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
        guard !isInputLocked else { return }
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
        guard !isInputLocked else { return false }
        let accepted = super.becomeFirstResponder()
        if accepted { startCaretBlink() }
        return accepted
    }

    override func resignFirstResponder() -> Bool {
        stopCaretBlink()
        return super.resignFirstResponder()
    }

    override func mouseDown(with event: NSEvent) {
        if isInputLocked {
            onLockedClick?()
            return
        }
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

    override func insertText(_ string: Any, replacementRange: NSRange) {
        guard !isInputLocked else { return }
        if !isPasting,
           !hasMarkedText(),
           undoManager?.isUndoing != true,
           undoManager?.isRedoing != true,
           let raw = (string as? String) ?? (string as? NSAttributedString)?.string {
            let location = replacementRange.location == NSNotFound
                ? selectedRange().location
                : replacementRange.location
            if let mode = Self.explicitPaletteTriggerMode(
                forInsertedText: raw,
                in: self.string,
                atUTF16Location: location
            ) {
                onExplicitPaletteTrigger?(mode)
                return
            }
        }
        super.insertText(string, replacementRange: replacementRange)
    }

    override func paste(_ sender: Any?) {
        guard !isInputLocked, window?.firstResponder === self else { return }
        isPasting = true
        defer { isPasting = false }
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

    override func pasteAsPlainText(_ sender: Any?) {
        guard !isInputLocked, window?.firstResponder === self else { return }
        isPasting = true
        defer { isPasting = false }
        super.pasteAsPlainText(sender)
        scrollRangeToVisible(selectedRange())
    }
}
