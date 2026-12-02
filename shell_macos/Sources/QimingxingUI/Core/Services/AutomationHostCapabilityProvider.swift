import Foundation

public enum AutomationScriptLanguage: String, Sendable, Equatable {
    case jxa
    case appleScript
}

public struct AutomationScriptResult: Sendable, Equatable {
    public let exitCode: Int32
    public let stdout: String
    public let stderr: String
    public let timedOut: Bool
    public let missingExecutable: Bool

    public init(
        exitCode: Int32,
        stdout: String,
        stderr: String,
        timedOut: Bool = false,
        missingExecutable: Bool = false
    ) {
        self.exitCode = exitCode
        self.stdout = stdout
        self.stderr = stderr
        self.timedOut = timedOut
        self.missingExecutable = missingExecutable
    }
}

/// Testable seam for running JXA / AppleScript via `osascript` without shell interpolation.
public protocol AutomationScriptBacking: Sendable {
    func run(
        language: AutomationScriptLanguage,
        script: String,
        arguments: [String],
        timeoutSeconds: TimeInterval
    ) async -> AutomationScriptResult
}

/// Thread-safe holder allowing cancellation and timeout timers to terminate a running Process.
private final class ProcessTerminationBox: @unchecked Sendable {
    private let lock = NSLock()
    private var process: Process?
    private var timedOutFlag = false
    private var cancelledFlag = false

    func attach(_ proc: Process) -> Bool {
        lock.lock()
        let alreadyCancelled = cancelledFlag
        if !alreadyCancelled {
            process = proc
        }
        lock.unlock()
        return !alreadyCancelled
    }

    func markTimedOutAndTerminate() {
        lock.lock()
        timedOutFlag = true
        let proc = process
        lock.unlock()
        if let proc, proc.isRunning {
            proc.terminate()
        }
    }

    func markCancelledAndTerminate() {
        lock.lock()
        cancelledFlag = true
        let proc = process
        lock.unlock()
        if let proc, proc.isRunning {
            proc.terminate()
        }
    }

    func clear() -> Bool {
        lock.lock()
        let didTimeout = timedOutFlag
        process = nil
        lock.unlock()
        return didTimeout
    }
}

/// Production `osascript` runner hosted inside signed `Qimingxing.app`.
/// Scripts are delivered via stdin and parameters via argv (zero shell interpolation).
public final class ProcessOSAScriptBacking: AutomationScriptBacking {
    private let executablePath: String

    public init(executablePath: String = "/usr/bin/osascript") {
        self.executablePath = executablePath
    }

    public func run(
        language: AutomationScriptLanguage,
        script: String,
        arguments: [String],
        timeoutSeconds: TimeInterval
    ) async -> AutomationScriptResult {
        guard FileManager.default.isExecutableFile(atPath: executablePath) else {
            return AutomationScriptResult(
                exitCode: 127,
                stdout: "",
                stderr: "当前环境未找到 osascript（仅 macOS 可用）。",
                missingExecutable: true
            )
        }

        let boundedTimeout = max(0.2, min(30.0, timeoutSeconds))
        let box = ProcessTerminationBox()

        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                DispatchQueue.global(qos: .userInitiated).async {
                    let proc = Process()
                    proc.executableURL = URL(fileURLWithPath: self.executablePath)
                    switch language {
                    case .jxa:
                        proc.arguments = ["-l", "JavaScript", "-"] + arguments
                    case .appleScript:
                        proc.arguments = ["-"] + arguments
                    }

                    let stdinPipe = Pipe()
                    let stdoutPipe = Pipe()
                    let stderrPipe = Pipe()
                    proc.standardInput = stdinPipe
                    proc.standardOutput = stdoutPipe
                    proc.standardError = stderrPipe

                    guard box.attach(proc) else {
                        continuation.resume(
                            returning: AutomationScriptResult(
                                exitCode: 130,
                                stdout: "",
                                stderr: "脚本执行已取消。"
                            )
                        )
                        return
                    }

                    do {
                        try proc.run()
                    } catch {
                        _ = box.clear()
                        continuation.resume(
                            returning: AutomationScriptResult(
                                exitCode: 127,
                                stdout: "",
                                stderr: "启动 osascript 失败：\(error.localizedDescription)",
                                missingExecutable: true
                            )
                        )
                        return
                    }

                    // Write script via stdin and close EOF immediately so osascript executes.
                    if let data = script.data(using: .utf8) {
                        stdinPipe.fileHandleForWriting.write(data)
                    }
                    try? stdinPipe.fileHandleForWriting.close()

                    let timer = DispatchSource.makeTimerSource(queue: DispatchQueue.global(qos: .utility))
                    timer.schedule(deadline: .now() + boundedTimeout)
                    timer.setEventHandler {
                        box.markTimedOutAndTerminate()
                    }
                    timer.resume()

                    // Drain stdout and stderr concurrently to avoid pipe-buffer deadlocks.
                    let group = DispatchGroup()
                    final class DataBox: @unchecked Sendable {
                        var data = Data()
                    }
                    let outBox = DataBox()
                    let errBox = DataBox()

                    group.enter()
                    DispatchQueue.global(qos: .userInitiated).async {
                        outBox.data = stdoutPipe.fileHandleForReading.readDataToEndOfFile()
                        group.leave()
                    }
                    group.enter()
                    DispatchQueue.global(qos: .userInitiated).async {
                        errBox.data = stderrPipe.fileHandleForReading.readDataToEndOfFile()
                        group.leave()
                    }

                    proc.waitUntilExit()
                    timer.cancel()
                    group.wait()

                    let didTimeout = box.clear()
                    let stdoutStr = String(data: outBox.data, encoding: .utf8) ?? ""
                    let stderrStr = (String(data: errBox.data, encoding: .utf8) ?? "")
                        .trimmingCharacters(in: .whitespacesAndNewlines)

                    if didTimeout {
                        continuation.resume(
                            returning: AutomationScriptResult(
                                exitCode: 124,
                                stdout: "",
                                stderr: "osascript 执行超时（超过 \(String(format: "%.1f", boundedTimeout)) 秒）。",
                                timedOut: true
                            )
                        )
                        return
                    }

                    continuation.resume(
                        returning: AutomationScriptResult(
                            exitCode: proc.terminationStatus,
                            stdout: stdoutStr,
                            stderr: stderrStr
                        )
                    )
                }
            }
        } onCancel: {
            box.markCancelledAndTerminate()
        }
    }
}

/// Native macOS Automation provider hosted inside signed `Qimingxing.app` so TCC
/// automation grants belong cleanly to `Qimingxing.app` instead of Python/Terminal.
///
/// Batch 1: `desktop.get_selection`, `browser.tabs`.
/// Note: Brain-side security/privacy guards (`is_sensitive_path`, `filter_browser_tabs`,
/// `redact_secrets`) remain enforced in `brain/` regardless of Host execution.
public final class AutomationHostCapabilityProvider: HostCapabilityProvider {
    public let supportedCapabilities: [String] = [
        "desktop.get_selection",
        "browser.tabs"
    ]

    private static let allowedBrowsers: Set<String> = ["all", "safari", "chrome", "arc"]

    static let finderSelectionAppleScript = """
    tell application "Finder"
    set sel to selection
    set out to ""
    repeat with f in sel
    set out to out & (POSIX path of (f as alias)) & linefeed
    end repeat
    return out
    end tell
    """

    static let browserTabsJXA = """
    function run(argv) {
      var target = (argv[0] || "all").toLowerCase();
      var se = Application("System Events");
      var procs = se.processes.whose({backgroundOnly: false}).name();
      var out = [];
      var deniedError = null;
      function hasProc(name) {
        for (var i = 0; i < procs.length; i++) {
          if (String(procs[i]) === name) return true;
        }
        return false;
      }
      function isDenied(err) {
        var msg = String(err || "");
        var low = msg.toLowerCase();
        return msg.indexOf("-1743") >= 0
          || low.indexOf("not authorized to send apple events") >= 0
          || msg.indexOf("不允许发送 apple 事件") >= 0
          || low.indexOf("not permitted") >= 0;
      }
      if ((target === "all" || target === "safari") && hasProc("Safari")) {
        try {
          var Safari = Application("Safari");
          var wins = Safari.windows();
          for (var w = 0; w < wins.length; w++) {
            var tabs = wins[w].tabs();
            for (var t = 0; t < tabs.length; t++) {
              out.push({browser: "Safari", title: String(tabs[t].name() || ""), url: String(tabs[t].url() || "")});
            }
          }
        } catch (e) {
          if (isDenied(e)) deniedError = e;
        }
      }
      if ((target === "all" || target === "chrome") && hasProc("Google Chrome")) {
        try {
          var Chrome = Application("Google Chrome");
          var cwins = Chrome.windows();
          for (var w2 = 0; w2 < cwins.length; w2++) {
            if (String(cwins[w2].mode() || "") === "incognito") continue;
            var ctabs = cwins[w2].tabs();
            for (var t2 = 0; t2 < ctabs.length; t2++) {
              out.push({browser: "Chrome", title: String(ctabs[t2].title() || ""), url: String(ctabs[t2].url() || "")});
            }
          }
        } catch (e) {
          if (isDenied(e)) deniedError = e;
        }
      }
      if ((target === "all" || target === "arc") && hasProc("Arc")) {
        try {
          var Arc = Application("Arc");
          var awins = Arc.windows();
          for (var w3 = 0; w3 < awins.length; w3++) {
            if (awins[w3].incognito && awins[w3].incognito()) continue;
            var atabs = awins[w3].tabs();
            for (var t3 = 0; t3 < atabs.length; t3++) {
              out.push({browser: "Arc", title: String(atabs[t3].title() || ""), url: String(atabs[t3].url() || "")});
            }
          }
        } catch (e) {
          if (isDenied(e)) deniedError = e;
        }
      }
      if (out.length === 0 && deniedError !== null) {
        throw deniedError;
      }
      return JSON.stringify(out);
    }
    """

    private let backing: any AutomationScriptBacking
    private let defaultTimeoutSeconds: TimeInterval

    public init(
        backing: any AutomationScriptBacking = ProcessOSAScriptBacking(),
        defaultTimeoutSeconds: TimeInterval = 5.0
    ) {
        self.backing = backing
        self.defaultTimeoutSeconds = defaultTimeoutSeconds
    }

    public func invoke(
        capability: String,
        args: [String: HostCapabilityJSON]
    ) async -> HostCapabilityOutcome {
        switch capability {
        case "desktop.get_selection":
            return await handleDesktopGetSelection()
        case "browser.tabs":
            return await handleBrowserTabs(args)
        default:
            return .failure(
                code: .notSupported,
                message: "macOS 自动化能力提供器不支持 `\(capability)`。"
            )
        }
    }

    private func handleDesktopGetSelection() async -> HostCapabilityOutcome {
        let res = await backing.run(
            language: .appleScript,
            script: Self.finderSelectionAppleScript,
            arguments: [],
            timeoutSeconds: defaultTimeoutSeconds
        )
        if let failure = Self.mapFailureIfNeeded(res, appHint: "访达 (Finder)") {
            return failure
        }
        let paths: [HostCapabilityJSON] = res.stdout
            .components(separatedBy: .newlines)
            .compactMap { raw in
                let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmed.isEmpty else { return nil }
                if trimmed == "/" {
                    return .string("/")
                }
                var normalized = trimmed
                while normalized.count > 1 && normalized.hasSuffix("/") {
                    normalized.removeLast()
                }
                return .string(normalized)
            }
        return .success(["paths": .array(paths)])
    }

    private func handleBrowserTabs(_ args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome {
        let rawBrowser = (args["browser"]?.stringValue ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        let target = rawBrowser.isEmpty ? "all" : rawBrowser
        guard Self.allowedBrowsers.contains(target) else {
            return .failure(
                code: .invalidArgs,
                message: "不支持的浏览器参数：browser=\(target)（可选 all / safari / chrome / arc）。"
            )
        }
        return await runJXAList(
            script: Self.browserTabsJXA,
            arguments: [target],
            appHint: "浏览器 (Safari/Chrome/Arc)"
        )
    }

    func runJXAList(
        script: String,
        arguments: [String],
        appHint: String
    ) async -> HostCapabilityOutcome {
        let res = await backing.run(
            language: .jxa,
            script: script,
            arguments: arguments,
            timeoutSeconds: defaultTimeoutSeconds
        )
        if let failure = Self.mapFailureIfNeeded(res, appHint: appHint) {
            return failure
        }
        let trimmed = res.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let data = trimmed.data(using: .utf8),
              let parsed = try? JSONSerialization.jsonObject(with: data) as? [Any] else {
            return .success(["items": .array([])])
        }
        return .success(["items": .array(parsed.map(HostCapabilityJSON.init(any:)))])
    }

    static func isAutomationPermissionDenied(_ text: String) -> Bool {
        let low = text.lowercased()
        return text.contains("-1743")
            || low.contains("not authorized to send apple events")
            || text.contains("不允许发送 apple 事件")
            || low.contains("not permitted")
    }

    static func formatAutomationError(_ stderr: String, appHint: String) -> String {
        if isAutomationPermissionDenied(stderr) {
            return "未获得控制「\(appHint)」的 macOS 自动化权限（错误码 -1743）。\n"
                + "请前往「系统设置 → 隐私与安全性 → 自动化」，找到「Qimingxing.app」并勾选「\(appHint)」后重试。"
        }
        let trimmed = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "调用「\(appHint)」失败。" : trimmed
    }

    static func mapFailureIfNeeded(
        _ result: AutomationScriptResult,
        appHint: String
    ) -> HostCapabilityOutcome? {
        if result.exitCode == 0 && !result.timedOut && !result.missingExecutable {
            return nil
        }
        if result.missingExecutable || result.exitCode == 127 {
            return .failure(
                code: .notSupported,
                message: result.stderr.isEmpty ? "当前环境未找到 osascript（仅 macOS 可用）。" : result.stderr
            )
        }
        if result.timedOut || result.exitCode == 124 {
            return .failure(
                code: .timeout,
                message: result.stderr.isEmpty ? "调用「\(appHint)」超时。" : result.stderr
            )
        }
        let combined = result.stderr.isEmpty ? result.stdout : result.stderr
        if isAutomationPermissionDenied(combined) {
            return .failure(
                code: .permissionDenied,
                message: formatAutomationError(combined, appHint: appHint)
            )
        }
        return .failure(
            code: .executionFailed,
            message: formatAutomationError(combined, appHint: appHint)
        )
    }
}
