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
/// Covers the 6 macOS automation Host Capabilities:
/// - Batch 1 (read-only): `desktop.get_selection`, `browser.tabs`
/// - Batch 2 (office): `notes.search`, `notes.create`, `mail.search`, `mail.draft`
///
/// Note: Brain-side security/privacy guards (`is_sensitive_path`, `filter_browser_tabs`,
/// `redact_secrets`, approval gates & per-app exclusive locks) remain enforced in `brain/`
/// regardless of Host execution.
public final class AutomationHostCapabilityProvider: HostCapabilityProvider {
    public let supportedCapabilities: [String] = [
        "desktop.get_selection",
        "browser.tabs",
        "notes.search",
        "notes.create",
        "mail.search",
        "mail.draft"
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

    static let notesSearchJXA = """
    function run(argv) {
      var query = (argv[0] || "").toLowerCase();
      var limit = parseInt(argv[1] || "10", 10) || 10;
      var Notes = Application("Notes");
      var allNotes = Notes.notes();
      var out = [];
      for (var i = 0; i < allNotes.length; i++) {
        var n = allNotes[i];
        var name = String(n.name() || "");
        var body = String(n.plaintext() || "");
        if (!query || name.toLowerCase().indexOf(query) >= 0 || body.toLowerCase().indexOf(query) >= 0) {
          out.push({name: name, body: body.slice(0, 1200)});
          if (out.length >= limit) break;
        }
      }
      return JSON.stringify(out);
    }
    """

    static let notesCreateJXA = """
    function run(argv) {
      var title = argv[0] || "启明星笔记";
      var body = argv[1] || "";
      var folderName = argv[2] || "";
      var Notes = Application("Notes");
      var htmlBody = "<h1>" + title.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;") + "</h1>"
        + "<p>" + body.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/\\n/g,"<br>") + "</p>";
      var note = Notes.Note({body: htmlBody});
      if (folderName) {
        var matches = Notes.folders.whose({name: folderName})();
        if (matches.length > 0) {
          matches[0].notes.push(note);
          return JSON.stringify({ok: true, title: title, folder: folderName});
        }
      }
      Notes.defaultAccount().defaultFolder().notes.push(note);
      return JSON.stringify({ok: true, title: title, folder: "default"});
    }
    """

    static let mailSearchJXA = """
    function run(argv) {
      var query = (argv[0] || "").toLowerCase();
      var limit = parseInt(argv[1] || "10", 10) || 10;
      var Mail = Application("Mail");
      var msgs = Mail.inbox.messages();
      var out = [];
      var scanLimit = Math.min(msgs.length, 60);
      for (var i = 0; i < scanLimit; i++) {
        var m = msgs[i];
        var subj = String(m.subject() || "");
        var sender = String(m.sender() || "");
        var content = String(m.content() || "").slice(0, 400);
        if (!query || subj.toLowerCase().indexOf(query) >= 0 || sender.toLowerCase().indexOf(query) >= 0 || content.toLowerCase().indexOf(query) >= 0) {
          out.push({
            subject: subj,
            sender: sender,
            date: m.dateReceived() ? m.dateReceived().toISOString() : "",
            snippet: content
          });
          if (out.length >= limit) break;
        }
      }
      return JSON.stringify(out);
    }
    """

    // Draft-only JXA: opens a visible compose window for human review; strictly NO transmit/deliver call.
    static let mailDraftJXA = """
    function run(argv) {
      var toAddr = argv[0] || "";
      var subject = argv[1] || "";
      var body = argv[2] || "";
      var ccAddr = argv[3] || "";
      var Mail = Application("Mail");
      var msg = Mail.OutgoingMessage({
        subject: subject,
        content: body,
        visible: true
      });
      Mail.outgoingMessages.push(msg);
      if (toAddr) {
        msg.toRecipients.push(Mail.Recipient({address: toAddr}));
      }
      if (ccAddr) {
        msg.ccRecipients.push(Mail.Recipient({address: ccAddr}));
      }
      Mail.activate();
      return JSON.stringify({ok: true, draft_created: true, to: toAddr, subject: subject});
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
        case "notes.search":
            return await handleNotesSearch(args)
        case "notes.create":
            return await handleNotesCreate(args)
        case "mail.search":
            return await handleMailSearch(args)
        case "mail.draft":
            return await handleMailDraft(args)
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

    private func handleNotesSearch(_ args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome {
        let query = (args["query"]?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rawLimit = args["limit"]?.intValue ?? 10
        let limit = max(1, min(30, rawLimit))
        return await runJXAList(
            script: Self.notesSearchJXA,
            arguments: [query, String(limit)],
            appHint: "备忘录 (Notes)"
        )
    }

    private func handleNotesCreate(_ args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome {
        let title = (args["title"]?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let body = args["body"]?.stringValue ?? ""
        let folder = (args["folder"]?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else {
            return .failure(
                code: .invalidArgs,
                message: "新建备忘录缺少必填参数 title。"
            )
        }
        let outcome = await runJXAObject(
            script: Self.notesCreateJXA,
            arguments: [title, body, folder],
            appHint: "备忘录 (Notes)"
        )
        guard outcome.ok else { return outcome }
        let resolvedTitle = outcome.data["title"]?.stringValue ?? title
        let resolvedFolder = outcome.data["folder"]?.stringValue ?? (folder.isEmpty ? "default" : folder)
        return .success([
            "title": .string(resolvedTitle),
            "folder": .string(resolvedFolder)
        ])
    }

    private func handleMailSearch(_ args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome {
        let query = (args["query"]?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rawLimit = args["limit"]?.intValue ?? 10
        let limit = max(1, min(20, rawLimit))
        return await runJXAList(
            script: Self.mailSearchJXA,
            arguments: [query, String(limit)],
            appHint: "邮件 (Mail)"
        )
    }

    private func handleMailDraft(_ args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome {
        let toAddr = (args["to"]?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let subject = (args["subject"]?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let body = args["body"]?.stringValue ?? ""
        let ccAddr = (args["cc"]?.stringValue ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !subject.isEmpty else {
            return .failure(
                code: .invalidArgs,
                message: "创建邮件草稿缺少必填参数 subject。"
            )
        }
        let outcome = await runJXAObject(
            script: Self.mailDraftJXA,
            arguments: [toAddr, subject, body, ccAddr],
            appHint: "邮件 (Mail)"
        )
        guard outcome.ok else { return outcome }
        return .success([
            "draft_created": .bool(true),
            "to": .string(outcome.data["to"]?.stringValue ?? toAddr),
            "subject": .string(outcome.data["subject"]?.stringValue ?? subject)
        ])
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

    func runJXAObject(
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
              let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return .success([:])
        }
        let mapped = HostCapabilityJSON.fromDictionary(parsed)
        if case .bool(false) = mapped["ok"] {
            let errText = mapped["error"]?.stringValue ?? "调用「\(appHint)」失败。"
            return .failure(code: .executionFailed, message: errText, data: mapped)
        }
        return .success(mapped)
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
