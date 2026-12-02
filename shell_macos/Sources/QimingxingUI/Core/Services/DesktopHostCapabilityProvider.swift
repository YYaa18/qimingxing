import AppKit
import Foundation

/// Testable clipboard seam backed by `NSPasteboard.general` in production.
public protocol ClipboardCapabilityBacking: Sendable {
    func readPlainText() async -> String
}

/// Testable desktop delivery action seam backed by `DesktopActions` in production.
public protocol DesktopActionCapabilityBacking: Sendable {
    func perform(action: String, path: String) async -> (ok: Bool, error: String)
}

public final class SystemClipboardBacking: ClipboardCapabilityBacking {
    public init() {}

    public func readPlainText() async -> String {
        await MainActor.run {
            NSPasteboard.general.string(forType: .string) ?? ""
        }
    }
}

final class SystemDesktopActionBacking: DesktopActionCapabilityBacking, @unchecked Sendable {
    private let desktopActions: DesktopActions

    init(desktopActions: DesktopActions) {
        self.desktopActions = desktopActions
    }

    func perform(action: String, path: String) async -> (ok: Bool, error: String) {
        await MainActor.run {
            switch action {
            case "quick_look":
                return desktopActions.quickLook(path)
            case "copy_file":
                return desktopActions.copyFile(path)
            case "reveal":
                return desktopActions.revealPath(path)
            case "open_external":
                return desktopActions.openPath(path)
            default:
                return (false, "unsupported_action")
            }
        }
    }
}

/// Native macOS provider implementing high-frequency zero-subprocess capabilities:
/// `clipboard.read` (via NSPasteboard) and `desktop.action` (via DesktopActions).
public final class DesktopHostCapabilityProvider: HostCapabilityProvider {
    public let supportedCapabilities: [String] = [
        "clipboard.read",
        "desktop.action"
    ]

    private static let allowedDesktopActions: Set<String> = [
        "quick_look", "copy_file", "reveal", "open_external"
    ]

    private let clipboardBacking: any ClipboardCapabilityBacking
    private let desktopActionBacking: any DesktopActionCapabilityBacking

    public init(
        clipboardBacking: any ClipboardCapabilityBacking = SystemClipboardBacking(),
        desktopActionBacking: any DesktopActionCapabilityBacking
    ) {
        self.clipboardBacking = clipboardBacking
        self.desktopActionBacking = desktopActionBacking
    }

    convenience init(desktopActions: DesktopActions) {
        self.init(
            clipboardBacking: SystemClipboardBacking(),
            desktopActionBacking: SystemDesktopActionBacking(desktopActions: desktopActions)
        )
    }

    public func invoke(
        capability: String,
        args: [String: HostCapabilityJSON]
    ) async -> HostCapabilityOutcome {
        switch capability {
        case "clipboard.read":
            let text = await clipboardBacking.readPlainText()
            return .success(["text": .string(text)])

        case "desktop.action":
            let action = (args["action"]?.stringValue ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
                .lowercased()
            let path = (args["path"]?.stringValue ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard Self.allowedDesktopActions.contains(action), !path.isEmpty else {
                return .failure(
                    code: .invalidArgs,
                    message: "非法的桌面动作参数：action=\(action)"
                )
            }
            let (ok, err) = await desktopActionBacking.perform(action: action, path: path)
            if ok {
                return .success([
                    "status": .string("ok"),
                    "action": .string(action),
                    "path": .string(path)
                ])
            }
            if err == "dangerous_executable_blocked" {
                return .failure(
                    code: .permissionDenied,
                    message: "安全拦截：禁止直接打开可执行文件。"
                )
            }
            return .failure(
                code: .executionFailed,
                message: err.isEmpty ? "桌面动作 `\(action)` 执行失败。" : err
            )

        default:
            return .failure(
                code: .notSupported,
                message: "桌面能力提供器不支持 `\(capability)`。"
            )
        }
    }
}
