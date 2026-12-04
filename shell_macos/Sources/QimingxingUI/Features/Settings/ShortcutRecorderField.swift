import AppKit
import Carbon
import SwiftUI

enum ShortcutFormatter {
    static let dropPocketDefaultsKey = "qmx.hotkey.dropPocket"
    static let spatialLassoDefaultsKey = "qmx.hotkey.spatialLasso"
    static let insertAtCursorDefaultsKey = "qmx.hotkey.insertAtCursor"
    static let workspaceDefaultsKey = "qmx.hotkey.workspace"

    static func displaySymbols(for spec: String) -> String {
        let trimmed = spec.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !trimmed.isEmpty else { return "未设置" }
        if trimmed == "right_option" { return "右 ⌥" }
        if trimmed == "left_option" { return "左 ⌥" }
        if trimmed == "right_command" { return "右 ⌘" }
        if trimmed == "right_control" { return "右 ⌃" }
        if trimmed == "fn" { return "Fn" }

        let parts = trimmed
            .split(separator: "+")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        guard let keyPart = parts.last else { return spec }

        var prefix = ""
        let mods = Set(parts.dropLast())
        if mods.contains("ctrl") || mods.contains("control") { prefix += "⌃" }
        if mods.contains("option") || mods.contains("opt") || mods.contains("alt") { prefix += "⌥" }
        if mods.contains("shift") { prefix += "⇧" }
        if mods.contains("cmd") || mods.contains("command") { prefix += "⌘" }

        let keyDisplay: String
        switch keyPart {
        case "space": keyDisplay = "Space"
        case "esc", "escape": keyDisplay = "Esc"
        case "return", "enter": keyDisplay = "↩"
        case "tab": keyDisplay = "⇥"
        case "delete", "backspace": keyDisplay = "⌫"
        case "up": keyDisplay = "↑"
        case "down": keyDisplay = "↓"
        case "left": keyDisplay = "←"
        case "right": keyDisplay = "→"
        case "comma": keyDisplay = ","
        case "period": keyDisplay = "."
        default: keyDisplay = keyPart.count == 1 ? keyPart.uppercased() : keyPart.capitalized
        }
        return prefix + keyDisplay
    }

    static func spec(from event: NSEvent) -> String? {
        let keyCode = Int(event.keyCode)
        // Modifier-only not handled here; requires key + at least one modifier
        let flags = event.modifierFlags.intersection([.control, .option, .shift, .command])
        guard !flags.isEmpty else { return nil }

        var parts: [String] = []
        if flags.contains(.control) { parts.append("ctrl") }
        if flags.contains(.option) { parts.append("option") }
        if flags.contains(.shift) { parts.append("shift") }
        if flags.contains(.command) { parts.append("command") }

        guard let keyName = keyName(forKeyCode: keyCode) else { return nil }
        parts.append(keyName)
        return parts.joined(separator: "+")
    }

    static func keyName(forKeyCode code: Int) -> String? {
        switch code {
        case kVK_Space: return "space"
        case kVK_Escape: return "esc"
        case kVK_Return: return "return"
        case kVK_Tab: return "tab"
        case kVK_Delete: return "delete"
        case kVK_UpArrow: return "up"
        case kVK_DownArrow: return "down"
        case kVK_LeftArrow: return "left"
        case kVK_RightArrow: return "right"
        case kVK_ANSI_A: return "a"
        case kVK_ANSI_B: return "b"
        case kVK_ANSI_C: return "c"
        case kVK_ANSI_D: return "d"
        case kVK_ANSI_E: return "e"
        case kVK_ANSI_F: return "f"
        case kVK_ANSI_G: return "g"
        case kVK_ANSI_H: return "h"
        case kVK_ANSI_I: return "i"
        case kVK_ANSI_J: return "j"
        case kVK_ANSI_K: return "k"
        case kVK_ANSI_L: return "l"
        case kVK_ANSI_M: return "m"
        case kVK_ANSI_N: return "n"
        case kVK_ANSI_O: return "o"
        case kVK_ANSI_P: return "p"
        case kVK_ANSI_Q: return "q"
        case kVK_ANSI_R: return "r"
        case kVK_ANSI_S: return "s"
        case kVK_ANSI_T: return "t"
        case kVK_ANSI_U: return "u"
        case kVK_ANSI_V: return "v"
        case kVK_ANSI_W: return "w"
        case kVK_ANSI_X: return "x"
        case kVK_ANSI_Y: return "y"
        case kVK_ANSI_Z: return "z"
        case kVK_ANSI_0: return "0"
        case kVK_ANSI_1: return "1"
        case kVK_ANSI_2: return "2"
        case kVK_ANSI_3: return "3"
        case kVK_ANSI_4: return "4"
        case kVK_ANSI_5: return "5"
        case kVK_ANSI_6: return "6"
        case kVK_ANSI_7: return "7"
        case kVK_ANSI_8: return "8"
        case kVK_ANSI_9: return "9"
        case kVK_ANSI_Comma: return ","
        case kVK_ANSI_Period: return "."
        case kVK_ANSI_Slash: return "/"
        case kVK_ANSI_Semicolon: return ";"
        case kVK_ANSI_Quote: return "'"
        case kVK_ANSI_LeftBracket: return "["
        case kVK_ANSI_RightBracket: return "]"
        case kVK_ANSI_Minus: return "-"
        case kVK_ANSI_Equal: return "="
        default: return nil
        }
    }
}

struct ShortcutRecorderField: View {
    @Binding var value: String
    let defaultValue: String
    var allowSingleModifier: Bool = false

    @State private var isRecording = false
    @State private var monitor: Any?

    var body: some View {
        let isEmpty = value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        HStack(spacing: 6) {
            Button {
                if isRecording {
                    stopRecording()
                } else {
                    startRecording()
                }
            } label: {
                HStack(spacing: 6) {
                    if isRecording {
                        Circle()
                            .fill(QMXTheme.accent)
                            .frame(width: 6, height: 6)
                        Text("按下快捷键…")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(QMXTheme.accent)
                    } else {
                        Text(ShortcutFormatter.displaySymbols(for: value))
                            .font(.system(size: 12, weight: isEmpty ? .regular : .medium, design: .monospaced))
                            .foregroundStyle(isEmpty ? QMXTheme.textTertiary : QMXTheme.textPrimary)
                    }
                }
                .padding(.horizontal, 10)
                .frame(minWidth: 112)
                .frame(height: 26)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(isRecording ? QMXTheme.accentSoft : QMXTheme.surfaceRaised)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(isRecording ? QMXTheme.accent.opacity(0.75) : QMXTheme.hairline, lineWidth: isRecording ? 1 : 0.5)
                )
            }
            .buttonStyle(.plain)
            .help(isRecording ? "按下组合键完成录制，按 Esc 取消，按 ⌫ 清空" : "点击以录制新的快捷键")

            if !isEmpty {
                Button {
                    stopRecording()
                    value = ""
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 22, height: 22)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("清空快捷键（取消全局绑定）")
            }

            if value != defaultValue {
                Button {
                    stopRecording()
                    value = defaultValue
                } label: {
                    Image(systemName: "arrow.counterclockwise")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 22, height: 22)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(defaultValue.isEmpty ? "恢复默认（未设置）" : "恢复默认 (\(ShortcutFormatter.displaySymbols(for: defaultValue)))")
            }
        }
        .onDisappear {
            stopRecording()
        }
    }

    private func startRecording() {
        stopRecording()
        isRecording = true
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .flagsChanged]) { event in
            if event.type == .keyDown {
                let noModifiers = event.modifierFlags.intersection([.command, .option, .control, .shift]).isEmpty
                if event.keyCode == UInt16(kVK_Escape), noModifiers {
                    stopRecording()
                    return nil
                }
                if (event.keyCode == UInt16(kVK_Delete) || event.keyCode == UInt16(kVK_ForwardDelete)), noModifiers {
                    value = ""
                    stopRecording()
                    return nil
                }
                if let recorded = ShortcutFormatter.spec(from: event) {
                    value = recorded
                    stopRecording()
                    return nil
                }
                return nil
            }
            if event.type == .flagsChanged, allowSingleModifier {
                // Capture right Option tap if pressed alone
                if event.keyCode == UInt16(kVK_RightOption), event.modifierFlags.contains(.option) {
                    value = "right_option"
                    stopRecording()
                    return nil
                }
            }
            return event
        }
    }

    private func stopRecording() {
        isRecording = false
        if let monitor {
            NSEvent.removeMonitor(monitor)
            self.monitor = nil
        }
    }
}
