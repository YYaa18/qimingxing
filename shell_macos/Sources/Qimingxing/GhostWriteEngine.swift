import AppKit
import ApplicationServices
import Carbon
import Foundation

// MARK: - Selection Model & Prompt Formatting

struct CapturedSelectionContext: Equatable, Sendable {
    let text: String
    let appName: String
    let appBundleId: String
    let lineCount: Int

    var summaryLabel: String {
        let target = appName.isEmpty ? "当前应用" : appName
        if lineCount > 1 {
            return "已捕获 · \(target) 选区 · \(lineCount) 行"
        }
        return "已捕获 · \(target) 选区 · \(text.count) 字"
    }

    static func make(text: String, appName: String, bundleId: String) -> CapturedSelectionContext? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let capped = text.count > 16_000 ? String(text.prefix(16_000)) : text
        let lines = capped.components(separatedBy: .newlines).count
        return CapturedSelectionContext(
            text: capped,
            appName: appName,
            appBundleId: bundleId,
            lineCount: max(1, lines)
        )
    }
}

// MARK: - Lossless Multi-Type Pasteboard Snapshot

struct PasteboardSnapshotItem: Equatable {
    struct Entry: Equatable {
        let typeRawValue: String
        let data: Data
    }

    let entries: [Entry]
}

enum PasteboardSnapshot {
    static func capture(from pasteboard: NSPasteboard = .general) -> [PasteboardSnapshotItem] {
        guard let pbItems = pasteboard.pasteboardItems else { return [] }
        return pbItems.compactMap { item in
            let entries: [PasteboardSnapshotItem.Entry] = item.types.compactMap { type in
                guard let data = item.data(forType: type) else { return nil }
                return PasteboardSnapshotItem.Entry(typeRawValue: type.rawValue, data: data)
            }
            return entries.isEmpty ? nil : PasteboardSnapshotItem(entries: entries)
        }
    }

    static func restore(_ snapshot: [PasteboardSnapshotItem], to pasteboard: NSPasteboard = .general) {
        pasteboard.clearContents()
        guard !snapshot.isEmpty else { return }
        let restored: [NSPasteboardItem] = snapshot.map { snap in
            let pbItem = NSPasteboardItem()
            for entry in snap.entries {
                pbItem.setData(entry.data, forType: NSPasteboard.PasteboardType(entry.typeRawValue))
            }
            return pbItem
        }
        pasteboard.writeObjects(restored)
    }

    static func roundTripVerify(items: [PasteboardSnapshotItem]) -> Bool {
        let name = NSPasteboard.Name("com.qimingxing.verify.pb.\(UUID().uuidString.prefix(8))")
        let pb = NSPasteboard(name: name)
        defer { pb.releaseGlobally() }

        restore(items, to: pb)
        let original = capture(from: pb)

        pb.clearContents()
        pb.setString("temporary-overwrite-payload", forType: .string)

        restore(original, to: pb)
        let restored = capture(from: pb)
        return restored == items
    }
}

// MARK: - Ghost Write Engine (AX Primary + Silent Clipboard Transaction Fallback)

@MainActor
enum GhostWriteEngine {
    static func captureSelection(from frontApp: NSRunningApplication?) -> CapturedSelectionContext? {
        guard let frontApp else { return nil }
        if frontApp.bundleIdentifier == Bundle.main.bundleIdentifier {
            return nil
        }
        let appName = frontApp.localizedName ?? "前台应用"
        let bundleId = frontApp.bundleIdentifier ?? ""

        // Primary path: Accessibility API (zero clipboard pollution)
        if AXIsProcessTrusted() {
            if let axText = readSelectedTextViaAX(pid: frontApp.processIdentifier),
               let ctx = CapturedSelectionContext.make(text: axText, appName: appName, bundleId: bundleId) {
                return ctx
            }
            // Fallback path for Electron / Chrome / webviews: silent Cmd+C + 60ms restore
            if let clipText = readSelectedTextViaSilentCopy(),
               let ctx = CapturedSelectionContext.make(text: clipText, appName: appName, bundleId: bundleId) {
                return ctx
            }
        }
        return nil
    }

    /// Capture the richer write-back context used by P1-D focus validation.
    static func captureTurnSource(from frontApp: NSRunningApplication?) -> TurnSourceContext? {
        guard let frontApp, frontApp.bundleIdentifier != Bundle.main.bundleIdentifier else {
            return nil
        }
        let appName = frontApp.localizedName ?? "前台应用"
        let bundleId = frontApp.bundleIdentifier ?? ""
        let pid = frontApp.processIdentifier
        guard AXIsProcessTrusted() else { return nil }

        let raw: String?
        if let axText = readSelectedTextViaAX(pid: pid) {
            raw = axText
        } else if let clipText = readSelectedTextViaSilentCopy() {
            raw = clipText
        } else {
            raw = nil
        }
        guard let selected = raw?.trimmingCharacters(in: .whitespacesAndNewlines),
              !selected.isEmpty
        else { return nil }
        let capped = selected.count > 16_000 ? String(selected.prefix(16_000)) : selected
        return TurnSourceContext(
            appName: appName,
            bundleId: bundleId,
            pid: pid,
            selectedText: capped,
            isEditable: isSelectedTextSettable(pid: pid),
            selectionRange: readSelectedRangeViaAX(pid: pid)
        )
    }

    /// Capture a cursor-entry context for insert turns. Requires an editable
    /// focused element (same AXSelectedText rule as replace); the surrounding
    /// text is passed to Brain as context, not as a selection to rewrite.
    static func captureInsertionSource(from frontApp: NSRunningApplication?) -> TurnSourceContext? {
        guard let frontApp, frontApp.bundleIdentifier != Bundle.main.bundleIdentifier else {
            return nil
        }
        let pid = frontApp.processIdentifier
        guard AXIsProcessTrusted(), isSelectedTextSettable(pid: pid) else { return nil }
        let range = readSelectedRangeViaAX(pid: pid)
        return TurnSourceContext(
            appName: frontApp.localizedName ?? "前台应用",
            bundleId: frontApp.bundleIdentifier ?? "",
            pid: pid,
            selectedText: readCursorContextViaAX(pid: pid, range: range),
            isEditable: true,
            selectionRange: range
        )
    }

    static func replaceSelection(
        with text: String,
        originalText: String,
        targetApp: NSRunningApplication?,
        onComplete: @escaping @MainActor (UndoReplacementSnapshot?) -> Void
    ) {
        let clean = qmxCleanAssistantText(text)
        guard !clean.isEmpty else {
            onComplete(nil)
            return
        }

        if let targetApp, !targetApp.isTerminated {
            targetApp.activate(options: [])
        }

        let targetPid = targetApp?.processIdentifier
        let bundleId = targetApp?.bundleIdentifier ?? ""
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 120_000_000)

            // Read the range before writing: AX collapses the selection after
            // the replacement, so the undo window needs the original start.
            let startLocation = targetPid.flatMap {
                readSelectedRangeViaAX(pid: $0)?.location
            }

            // Primary path: AX direct attribute replacement
            if AXIsProcessTrusted(), let pid = targetPid, writeSelectedTextViaAX(clean, pid: pid) {
                NSHapticFeedbackManager.defaultPerformer.perform(.generic, performanceTime: .now)
                onComplete(
                    UndoReplacementSnapshot(
                        targetPid: pid,
                        bundleId: bundleId,
                        originalText: originalText,
                        insertedText: clean,
                        startLocationUTF16: startLocation
                    )
                )
                return
            }

            // Fallback path: lossless pasteboard snapshot + Cmd+V + 60ms restore
            guard AXIsProcessTrusted() else {
                copyToPasteboard(clean)
                let prefsURL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
                TaskToastController.shared.show(
                    title: "已复制到剪贴板",
                    message: "拖放图标到系统「辅助功能」即可直接原位覆盖写回",
                    style: .info,
                    actionTitle: "去拖放授权",
                    route: .systemURL(prefsURL)
                ) {
                    PermissionGuideController.shared.show(for: .accessibility, openSettings: true)
                }
                onComplete(nil)
                return
            }

            let pb = NSPasteboard.general
            let backup = PasteboardSnapshot.capture(from: pb)
            pb.clearContents()
            pb.setString(clean, forType: .string)
            postCommandKey(virtualKey: CGKeyCode(kVK_ANSI_V))

            try? await Task.sleep(nanoseconds: 65_000_000)
            PasteboardSnapshot.restore(backup, to: pb)
            NSHapticFeedbackManager.defaultPerformer.perform(.generic, performanceTime: .now)
            onComplete(
                targetPid.map {
                    UndoReplacementSnapshot(
                        targetPid: $0,
                        bundleId: bundleId,
                        originalText: originalText,
                        insertedText: clean,
                        startLocationUTF16: startLocation
                    )
                }
            )
        }
    }

    /// Insert `text` at the target app's current insertion point. If the app
    /// still has a selection, collapse it first so insertion never destroys
    /// text; that is the whole point of `insert` vs `replace`.
    static func insertAtCursor(
        with text: String,
        targetApp: NSRunningApplication?,
        onComplete: @escaping @MainActor (UndoInsertionSnapshot?) -> Void
    ) {
        let clean = qmxCleanAssistantText(text)
        guard !clean.isEmpty, let targetApp, !targetApp.isTerminated else {
            onComplete(nil)
            return
        }
        targetApp.activate(options: [])
        let pid = targetApp.processIdentifier
        let bundleId = targetApp.bundleIdentifier ?? ""

        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 120_000_000)

            let originalRange = readSelectedRangeViaAX(pid: pid)
            let startLocation = originalRange?.location
            if let originalRange, originalRange.length > 0 {
                _ = setSelectedRangeViaAX(
                    NSRange(location: originalRange.location, length: 0),
                    pid: pid
                )
            }

            if AXIsProcessTrusted(), writeSelectedTextViaAX(clean, pid: pid) {
                NSHapticFeedbackManager.defaultPerformer.perform(.generic, performanceTime: .now)
                onComplete(
                    UndoInsertionSnapshot(
                        targetPid: pid,
                        bundleId: bundleId,
                        insertedText: clean,
                        startLocationUTF16: startLocation
                    )
                )
                return
            }

            let pb = NSPasteboard.general
            let backup = PasteboardSnapshot.capture(from: pb)
            pb.clearContents()
            pb.setString(clean, forType: .string)
            postCommandKey(virtualKey: CGKeyCode(kVK_ANSI_V))
            try? await Task.sleep(nanoseconds: 65_000_000)
            PasteboardSnapshot.restore(backup, to: pb)
            NSHapticFeedbackManager.defaultPerformer.perform(.generic, performanceTime: .now)
            onComplete(
                UndoInsertionSnapshot(
                    targetPid: pid,
                    bundleId: bundleId,
                    insertedText: clean,
                    startLocationUTF16: startLocation
                )
            )
        }
    }

    /// Remove the inserted range within the 10-second window. The range is
    /// re-selected and verified first, so we never delete user edits.
    @discardableResult
    static func undoInsertion(_ snapshot: UndoInsertionSnapshot) -> Bool {
        guard Date().timeIntervalSince(snapshot.writtenAt) <= 10,
              let start = snapshot.startLocationUTF16
        else { return false }
        if let app = NSRunningApplication(processIdentifier: snapshot.targetPid), !app.isTerminated {
            app.activate(options: [])
        }
        guard AXIsProcessTrusted(),
              setSelectedRangeViaAX(
                NSRange(location: start, length: snapshot.insertedText.utf16.count),
                pid: snapshot.targetPid
              )
        else { return false }

        let current = readSelectedTextViaAX(pid: snapshot.targetPid) ?? ""
        guard normalizeSelectionText(current) == normalizeSelectionText(snapshot.insertedText) else {
            _ = setSelectedRangeViaAX(NSRange(location: start, length: 0), pid: snapshot.targetPid)
            return false
        }
        if deleteSelectedTextViaAX(pid: snapshot.targetPid) {
            NSHapticFeedbackManager.defaultPerformer.perform(.generic, performanceTime: .now)
            return true
        }
        postDeleteKey()
        NSHapticFeedbackManager.defaultPerformer.perform(.generic, performanceTime: .now)
        return true
    }

    /// Restore the original selection within the 10-second window. Never
    /// assumes the target app put the AX write into its own undo stack.
    @discardableResult
    static func undoReplacement(_ snapshot: UndoReplacementSnapshot) -> Bool {
        guard Date().timeIntervalSince(snapshot.writtenAt) <= 10 else {
            copyToPasteboard(snapshot.originalText)
            return false
        }
        if let app = NSRunningApplication(processIdentifier: snapshot.targetPid), !app.isTerminated {
            app.activate(options: [])
        }
        guard AXIsProcessTrusted(),
              let start = snapshot.startLocationUTF16,
              setSelectedRangeViaAX(
                NSRange(location: start, length: snapshot.insertedText.utf16.count),
                pid: snapshot.targetPid
              )
        else {
            copyToPasteboard(snapshot.originalText)
            return false
        }

        let current = readSelectedTextViaAX(pid: snapshot.targetPid) ?? ""
        guard normalizeSelectionText(current) == normalizeSelectionText(snapshot.insertedText),
              writeSelectedTextViaAX(snapshot.originalText, pid: snapshot.targetPid)
        else {
            copyToPasteboard(snapshot.originalText)
            return false
        }
        NSHapticFeedbackManager.defaultPerformer.perform(.generic, performanceTime: .now)
        return true
    }

    static func formatPromptWithSelection(
        userPrompt: String,
        selection: CapturedSelectionContext
    ) -> String {
        let appLabel = selection.appName.isEmpty ? "当前应用" : selection.appName
        let trimmedPrompt = userPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        return """
        以下是我在「\(appLabel)」中选中的内容：
        ```
        \(selection.text)
        ```

        请根据我的要求直接输出处理后的最终结果（不要添加多余寒暄，以便我一键原位替换）：
        \(trimmedPrompt)
        """
    }

    // MARK: - Private AX & CGEvent Helpers

    private static func isSelectedTextSettable(pid: pid_t) -> Bool {
        guard let element = focusedAXElement(pid: pid) else { return false }
        var settable = DarwinBoolean(false)
        let status = AXUIElementIsAttributeSettable(
            element,
            kAXSelectedTextAttribute as CFString,
            &settable
        )
        return status == .success && settable.boolValue
    }

    private static func readSelectedRangeViaAX(pid: pid_t) -> NSRange? {
        guard let element = focusedAXElement(pid: pid) else { return nil }
        var valueRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(
            element,
            kAXSelectedTextRangeAttribute as CFString,
            &valueRef
        ) == .success,
            let valueRef,
            CFGetTypeID(valueRef) == AXValueGetTypeID()
        else { return nil }
        let value = valueRef as! AXValue
        var range = CFRange()
        guard AXValueGetValue(value, .cfRange, &range) else { return nil }
        return NSRange(location: range.location, length: range.length)
    }

    private static func setSelectedRangeViaAX(_ range: NSRange, pid: pid_t) -> Bool {
        guard let element = focusedAXElement(pid: pid) else { return false }
        var cfRange = CFRange(location: range.location, length: range.length)
        guard let value = AXValueCreate(.cfRange, &cfRange) else { return false }
        return AXUIElementSetAttributeValue(
            element,
            kAXSelectedTextRangeAttribute as CFString,
            value
        ) == .success
    }

    private static func normalizeSelectionText(_ text: String) -> String {
        text
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
    }

    private static func copyToPasteboard(_ text: String) {
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        pasteboard.setString(text, forType: .string)
    }

    private static func focusedAXElement(pid: pid_t) -> AXUIElement? {
        let appElement = AXUIElementCreateApplication(pid)
        var focusedRef: CFTypeRef?
        let appStatus = AXUIElementCopyAttributeValue(
            appElement,
            kAXFocusedUIElementAttribute as CFString,
            &focusedRef
        )
        if appStatus == .success, let focusedRef {
            return (focusedRef as! AXUIElement)
        }
        let sysElement = AXUIElementCreateSystemWide()
        var sysFocused: CFTypeRef?
        let sysStatus = AXUIElementCopyAttributeValue(
            sysElement,
            kAXFocusedUIElementAttribute as CFString,
            &sysFocused
        )
        if sysStatus == .success, let sysFocused {
            return (sysFocused as! AXUIElement)
        }
        return nil
    }

    private static func readSelectedTextViaAX(pid: pid_t) -> String? {
        guard let element = focusedAXElement(pid: pid) else { return nil }
        var selectedRef: CFTypeRef?
        let status = AXUIElementCopyAttributeValue(
            element,
            kAXSelectedTextAttribute as CFString,
            &selectedRef
        )
        guard status == .success, let str = selectedRef as? String else { return nil }
        return str
    }

    /// A bounded window of the focused element's value around the insertion
    /// point. Used only as Brain context for insert turns; empty when the
    /// element does not expose AXValue (e.g. some web editors).
    private static func readCursorContextViaAX(pid: pid_t, range: NSRange?) -> String {
        guard let element = focusedAXElement(pid: pid) else { return "" }
        var valueRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(
            element,
            kAXValueAttribute as CFString,
            &valueRef
        ) == .success,
            let full = valueRef as? String,
            !full.isEmpty
        else { return "" }
        let text = full as NSString
        let cursor = min(max(0, range?.location ?? text.length), text.length)
        let lower = max(0, cursor - 600)
        let upper = min(text.length, cursor + 600)
        guard upper > lower else { return "" }
        return text.substring(with: NSRange(location: lower, length: upper - lower))
    }

    private static func deleteSelectedTextViaAX(pid: pid_t) -> Bool {
        guard let element = focusedAXElement(pid: pid) else { return false }
        return AXUIElementSetAttributeValue(
            element,
            kAXSelectedTextAttribute as CFString,
            "" as CFTypeRef
        ) == .success
    }

    private static func writeSelectedTextViaAX(_ text: String, pid: pid_t) -> Bool {
        guard let element = focusedAXElement(pid: pid) else { return false }
        var isSettable = DarwinBoolean(false)
        let settableErr = AXUIElementIsAttributeSettable(
            element,
            kAXSelectedTextAttribute as CFString,
            &isSettable
        )
        guard settableErr == .success, isSettable.boolValue else { return false }
        return AXUIElementSetAttributeValue(
            element,
            kAXSelectedTextAttribute as CFString,
            text as CFTypeRef
        ) == .success
    }

    private static func readSelectedTextViaSilentCopy() -> String? {
        let pb = NSPasteboard.general
        let backup = PasteboardSnapshot.capture(from: pb)
        let beforeCount = pb.changeCount
        defer {
            PasteboardSnapshot.restore(backup, to: pb)
        }

        postCommandKey(virtualKey: CGKeyCode(kVK_ANSI_C))
        for _ in 0..<4 {
            usleep(15_000)
            if pb.changeCount != beforeCount {
                return pb.string(forType: .string)
            }
        }
        return nil
    }

    private static func postCommandKey(virtualKey: CGKeyCode) {
        guard let source = CGEventSource(stateID: .combinedSessionState),
              let down = CGEvent(keyboardEventSource: source, virtualKey: virtualKey, keyDown: true),
              let up = CGEvent(keyboardEventSource: source, virtualKey: virtualKey, keyDown: false)
        else { return }
        down.flags = .maskCommand
        up.flags = .maskCommand
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
    }

    private static func postDeleteKey() {
        guard let source = CGEventSource(stateID: .combinedSessionState),
              let down = CGEvent(keyboardEventSource: source, virtualKey: CGKeyCode(kVK_Delete), keyDown: true),
              let up = CGEvent(keyboardEventSource: source, virtualKey: CGKeyCode(kVK_Delete), keyDown: false)
        else { return }
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
    }
}
