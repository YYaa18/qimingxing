import AppKit
import Foundation

enum DiagnosticsExporter {
    static func redactSecrets(_ text: String) -> String {
        guard !text.isEmpty else { return text }
        let patterns: [(String, String)] = [
            (#"Bearer\s+[A-Za-z0-9._\-]{8,}"#, "Bearer ***REDACTED***"),
            (#"\bsk-[A-Za-z0-9_\-]{8,}\b"#, "***REDACTED***"),
            (#"\bAIza[0-9A-Za-z_\-]{20,}\b"#, "***REDACTED***"),
            (#"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"#, "***REDACTED***"),
            (#"(?i)(["']?\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|secret[_-]?key)\b["']?\s*[:=]\s*["']?)[^\s"',;&}\]]+"#, "$1***REDACTED***"),
        ]
        var output = text
        for (pattern, replacement) in patterns {
            if let regex = try? NSRegularExpression(pattern: pattern) {
                let range = NSRange(output.startIndex..<output.endIndex, in: output)
                output = regex.stringByReplacingMatches(
                    in: output,
                    options: [],
                    range: range,
                    withTemplate: replacement
                )
            }
        }
        return output
    }

    static var defaultLogsDirectory: URL {
        let appSupport = FileManager.default.urls(
            for: .applicationSupportDirectory,
            in: .userDomainMask
        ).first!
        return appSupport.appendingPathComponent("Qimingxing/logs", isDirectory: true)
    }

    static func tailLatestLog(in logsDir: URL, maxLines: Int = 25) -> String {
        guard let entries = try? FileManager.default.contentsOfDirectory(
            at: logsDir,
            includingPropertiesForKeys: [.contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else {
            return "(暂无日志文件)"
        }
        let logFiles = entries.filter {
            let ext = $0.pathExtension.lowercased()
            return ext == "log" || ext == "txt"
        }
        guard let newest = logFiles.max(by: { lhs, rhs in
            let lDate = (try? lhs.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            let rDate = (try? rhs.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            return lDate < rDate
        }),
        let raw = try? String(contentsOf: newest, encoding: .utf8) else {
            return "(暂无日志文件)"
        }
        let lines = raw.components(separatedBy: .newlines).filter { !$0.isEmpty }
        let tail = lines.suffix(maxLines).joined(separator: "\n")
        return redactSecrets("[\(newest.lastPathComponent)]\n\(tail)")
    }

    static func buildReport(
        appVersion: String,
        connectionStatus: String,
        sensesConnected: Bool,
        activeProfileLabel: String,
        privacyMode: String,
        appearanceMode: String,
        permissions: [(String, Bool)],
        logsDirectory: URL? = nil
    ) -> String {
        #if arch(arm64)
        let arch = "arm64"
        #elseif arch(x86_64)
        let arch = "x86_64"
        #else
        let arch = "unknown"
        #endif

        let osVersion = ProcessInfo.processInfo.operatingSystemVersionString
        let permLines = permissions
            .map { "- \($0.0): \($0.1 ? "已授权" : "未授权")" }
            .joined(separator: "\n")
        let logTail = tailLatestLog(in: logsDirectory ?? defaultLogsDirectory)

        let rawReport = """
        ### 启明星环境诊断信息
        - 版本：v\(appVersion) (\(arch))
        - 系统：macOS \(osVersion)
        - 外观：\(appearanceMode)
        - Brain 状态：\(connectionStatus)
        - Senses 状态：\(sensesConnected ? "已连接" : "未连接")
        - 当前主力模型：\(activeProfileLabel.isEmpty ? "未配置" : activeProfileLabel)
        - 隐私模式：\(privacyMode)

        #### 系统权限
        \(permLines)

        #### 最近日志（已脱敏）
        ```text
        \(logTail)
        ```
        """
        return redactSecrets(rawReport)
    }

    @MainActor
    @discardableResult
    static func copyToPasteboard(
        appVersion: String,
        connectionStatus: String,
        sensesConnected: Bool,
        activeProfileLabel: String,
        privacyMode: String,
        appearanceMode: String,
        permissions: [(String, Bool)]
    ) -> String {
        let report = buildReport(
            appVersion: appVersion,
            connectionStatus: connectionStatus,
            sensesConnected: sensesConnected,
            activeProfileLabel: activeProfileLabel,
            privacyMode: privacyMode,
            appearanceMode: appearanceMode,
            permissions: permissions
        )
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(report, forType: .string)
        return report
    }
}
