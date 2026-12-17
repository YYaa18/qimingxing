import AppKit
import XCTest
@testable import QimingxingUI

@MainActor
final class UXAuditFixesTests: XCTestCase {
    func testQMXTextViewDoesNotStealPasteWhenNotFirstResponderOrLocked() throws {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 240),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        let container = NSView(frame: window.contentRect(forFrameRect: window.frame))
        let draftView = QMXTextView(frame: NSRect(x: 0, y: 0, width: 400, height: 80))
        let searchField = NSTextField(frame: NSRect(x: 0, y: 100, width: 400, height: 28))
        container.addSubview(draftView)
        container.addSubview(searchField)
        window.contentView = container
        window.makeKeyAndOrderFront(nil)

        // Put text on pasteboard and focus the auxiliary search field.
        let pb = NSPasteboard.general
        let previous = pb.string(forType: .string)
        defer {
            pb.clearContents()
            if let previous { pb.setString(previous, forType: .string) }
        }
        pb.clearContents()
        pb.setString("612", forType: .string)

        XCTAssertTrue(window.makeFirstResponder(searchField))

        let pasteEvent = try XCTUnwrap(
            NSEvent.keyEvent(
                with: .keyDown,
                location: .zero,
                modifierFlags: [.command],
                timestamp: 0,
                windowNumber: window.windowNumber,
                context: nil,
                characters: "v",
                charactersIgnoringModifiers: "v",
                isARepeat: false,
                keyCode: 9
            )
        )

        // Draft must not hijack Cmd+V while search field has focus.
        XCTAssertFalse(draftView.performKeyEquivalent(with: pasteEvent))
        XCTAssertEqual(draftView.string, "")

        // Even direct paste call on non-first-responder draft must be ignored.
        draftView.paste(nil)
        XCTAssertEqual(draftView.string, "")

        // When locked, draft refuses focus, direct text insertion, and editing.
        draftView.isInputLocked = true
        XCTAssertFalse(draftView.isEditable)
        XCTAssertFalse(draftView.becomeFirstResponder())
        draftView.insertText("leaked", replacementRange: NSRange(location: 0, length: 0))
        XCTAssertEqual(draftView.string, "")
    }

    func testQMXComposerNSTextViewDoesNotStealPasteWhenNotFirstResponderOrLocked() throws {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 240),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        let container = NSView(frame: window.contentRect(forFrameRect: window.frame))
        let composer = QMXComposerNSTextView(frame: NSRect(x: 0, y: 0, width: 400, height: 80))
        let paletteSearch = NSTextField(frame: NSRect(x: 0, y: 100, width: 400, height: 28))
        container.addSubview(composer)
        container.addSubview(paletteSearch)
        window.contentView = container
        window.makeKeyAndOrderFront(nil)

        let pb = NSPasteboard.general
        let previous = pb.string(forType: .string)
        defer {
            pb.clearContents()
            if let previous { pb.setString(previous, forType: .string) }
        }
        pb.clearContents()
        pb.setString("612", forType: .string)

        XCTAssertTrue(window.makeFirstResponder(paletteSearch))

        let pasteEvent = try XCTUnwrap(
            NSEvent.keyEvent(
                with: .keyDown,
                location: .zero,
                modifierFlags: [.command],
                timestamp: 0,
                windowNumber: window.windowNumber,
                context: nil,
                characters: "v",
                charactersIgnoringModifiers: "v",
                isARepeat: false,
                keyCode: 9
            )
        )

        XCTAssertFalse(composer.performKeyEquivalent(with: pasteEvent))
        XCTAssertEqual(composer.string, "")

        composer.isInputLocked = true
        XCTAssertFalse(composer.isEditable)
        XCTAssertFalse(composer.becomeFirstResponder())
        composer.paste(nil)
        composer.insertText("leaked", replacementRange: NSRange(location: 0, length: 0))
        XCTAssertEqual(composer.string, "")
    }

    func testHighPrivilegePermissionModeMetadata() {
        XCTAssertTrue(AgentPermissionMode.full.isHighPrivilege)
        XCTAssertFalse(AgentPermissionMode.plan.isHighPrivilege)
        XCTAssertFalse(AgentPermissionMode.confirm.isHighPrivilege)
        XCTAssertFalse(AgentPermissionMode.autonomous.isHighPrivilege)
        for mode in AgentPermissionMode.allCases {
            XCTAssertFalse(mode.scopeSummary.isEmpty, "Missing scope summary for \(mode.rawValue)")
        }
    }

    func testManagedSkillTerminologyIsLocalizedToChinese() {
        let skill = DiscoverableSkill(
            skillId: "ext_demo",
            name: "demo",
            description: "",
            source: "managed",
            readOnly: false,
            userInvocable: true,
            argumentHint: "",
            compatibility: "managed",
            fingerprint: "fp",
            kind: "procedure",
            status: "active",
            integrityOK: true,
            securityRiskLevel: "low",
            securityBlocked: false,
            path: ""
        )
        XCTAssertEqual(skill.displayDescription, "启明星托管技能")
        XCTAssertEqual(skill.clientSourceDisplayName, "启明星托管")
        XCTAssertFalse(skill.displayDescription.lowercased().contains("managed"))
    }

    func testQMXTextViewPastePreservesLiteralAtDraftAndSlashDraftWithoutTriggering() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 240),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        let draftView = QMXTextView(frame: NSRect(x: 0, y: 0, width: 400, height: 80))
        window.contentView = draftView
        window.makeKeyAndOrderFront(nil)
        XCTAssertTrue(window.makeFirstResponder(draftView))

        var triggeredModes: [ComposerPaletteMode] = []
        draftView.onExplicitPaletteTrigger = { mode in
            triggeredModes.append(mode)
        }

        let pb = NSPasteboard.general
        let previous = pb.string(forType: .string)
        defer {
            pb.clearContents()
            if let previous { pb.setString(previous, forType: .string) }
        }

        let samples = [
            "请逐字保留：提到 @draft 作为记号，不触发。",
            "保留参数 /draft 作为示例，不执行",
            "联系邮箱 ux.qa@example.invalid 与 https://example.com/path",
        ]

        for sample in samples {
            draftView.string = ""
            pb.clearContents()
            pb.setString(sample, forType: .string)
            draftView.paste(nil)
            XCTAssertEqual(draftView.string, sample)
            XCTAssertTrue(triggeredModes.isEmpty, "Paste must not trigger palette for sample: \(sample)")
        }

        // Explicitly typing '@' or '/' at start or after whitespace triggers without mutating draft.
        draftView.string = "查看 "
        draftView.setSelectedRange(NSRange(location: draftView.string.utf16.count, length: 0))
        draftView.insertText("@", replacementRange: NSRange(location: NSNotFound, length: 0))
        XCTAssertEqual(triggeredModes, [.resourceMention])
        XCTAssertEqual(draftView.string, "查看 ")

        draftView.insertText("/", replacementRange: NSRange(location: NSNotFound, length: 0))
        XCTAssertEqual(triggeredModes, [.resourceMention, .skillInvocation])
        XCTAssertEqual(draftView.string, "查看 ")

        // Typing '@' inside an email address does NOT trigger and inserts literally.
        draftView.string = "ux.qa"
        draftView.setSelectedRange(NSRange(location: draftView.string.utf16.count, length: 0))
        draftView.insertText("@", replacementRange: NSRange(location: NSNotFound, length: 0))
        XCTAssertEqual(triggeredModes.count, 2)
        XCTAssertEqual(draftView.string, "ux.qa@")
    }

    func testExplicitPaletteTriggerBoundaryRules() {
        XCTAssertEqual(QMXTextView.explicitPaletteTriggerMode(forInsertedText: "@", in: "", atUTF16Location: 0), .resourceMention)
        XCTAssertEqual(QMXTextView.explicitPaletteTriggerMode(forInsertedText: "/", in: "", atUTF16Location: 0), .skillInvocation)
        XCTAssertEqual(QMXTextView.explicitPaletteTriggerMode(forInsertedText: "@", in: "hello ", atUTF16Location: 6), .resourceMention)
        XCTAssertEqual(QMXTextView.explicitPaletteTriggerMode(forInsertedText: "/", in: "line1\n", atUTF16Location: 6), .skillInvocation)
        XCTAssertNil(QMXTextView.explicitPaletteTriggerMode(forInsertedText: "@", in: "ux.qa", atUTF16Location: 5))
        XCTAssertNil(QMXTextView.explicitPaletteTriggerMode(forInsertedText: "/", in: "https:", atUTF16Location: 6))
        XCTAssertNil(QMXTextView.explicitPaletteTriggerMode(forInsertedText: "@draft", in: "", atUTF16Location: 0))
    }

    func testQMXDraftViewportRestoresSelectionAndScrollAfterPaletteResize() {
        let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 480, height: 200))
        let editor = NSTextView(frame: NSRect(x: 0, y: 0, width: 480, height: 1_200))
        editor.string = (1...40).map { "测试行 \($0)" }.joined(separator: "\n")
        scroll.documentView = editor
        let originalSelection = NSRange(location: 3, length: 2)
        editor.setSelectedRange(originalSelection)
        scroll.contentView.scroll(to: NSPoint(x: 0, y: 400))
        let originalOrigin = scroll.contentView.bounds.origin
        XCTAssertGreaterThan(originalOrigin.y, 0)
        let snapshot = QMXDraftViewport(scrollView: scroll, textView: editor)

        scroll.setFrameSize(NSSize(width: 480, height: 80))
        editor.setSelectedRange(NSRange(location: 0, length: 0))
        scroll.contentView.scroll(to: .zero)
        scroll.setFrameSize(NSSize(width: 480, height: 200))
        snapshot.restore(scrollView: scroll, textView: editor)

        XCTAssertEqual(editor.selectedRange(), originalSelection)
        XCTAssertEqual(scroll.contentView.bounds.origin.y, originalOrigin.y, accuracy: 0.5)
    }

    func testQMXDraftViewportDoesNotRestoreOverDifferentDraft() {
        let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 480, height: 80))
        let editor = NSTextView(frame: NSRect(x: 0, y: 0, width: 480, height: 400))
        scroll.documentView = editor
        editor.string = "First draft"
        editor.setSelectedRange(NSRange(location: 3, length: 2))
        let snapshot = QMXDraftViewport(scrollView: scroll, textView: editor)

        editor.string = "Second draft"
        editor.setSelectedRange(NSRange(location: 0, length: 0))
        snapshot.restore(scrollView: scroll, textView: editor)
        XCTAssertEqual(editor.selectedRange(), NSRange(location: 0, length: 0))
        XCTAssertEqual(editor.string, "Second draft")
    }

    func testPaletteSearchFieldAcquiresImmediateFocusOnWindowMount() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 240),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        let container = NSView(frame: window.contentRect(forFrameRect: window.frame))
        let draftView = QMXTextView(frame: NSRect(x: 0, y: 0, width: 400, height: 80))
        container.addSubview(draftView)
        window.contentView = container
        window.makeKeyAndOrderFront(nil)
        XCTAssertTrue(window.makeFirstResponder(draftView))

        // Lock draft and mount palette search field (mirrors opening / or @ drawer).
        draftView.isInputLocked = true
        let searchField = QMXPaletteSearchNSTextField(frame: NSRect(x: 0, y: 120, width: 400, height: 24))
        searchField.onDidMoveToWindow = { [weak searchField] in
            searchField?.acquireFocusIfNeeded()
        }
        container.addSubview(searchField)
        RunLoop.current.run(until: Date().addingTimeInterval(0.05))

        let focused = (window.firstResponder === searchField)
            || (searchField.currentEditor() != nil && window.firstResponder === searchField.currentEditor())
        XCTAssertTrue(focused, "Palette search field must immediately acquire first responder on mount")
    }
}
