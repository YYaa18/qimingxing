import AppKit
import Foundation
import Darwin

@MainActor
final class ProcessSupervisor: ObservableObject {
    enum BackendStartupDecision {
        case launch
        case adoptOwned
        case failUnowned
    }

    @Published private(set) var brainRunning = false
    @Published private(set) var sensesRunning = false
    @Published private(set) var lastFatalError = ""

    let host: String
    let port: Int
    let appDir: URL
    let pythonBin: URL
    let dataDir: URL
    let logsDir: URL
    let configFile: URL
    let appVersion: String

    private var brainProcess: Process?
    private var sensesProcess: Process?
    private var isShuttingDown = false
    private var brainCrashCount = 0
    private var sensesCrashCount = 0
    private let ownershipStore: BackendProcessOwnershipStore
    private let processInspector = BackendProcessInspector.live
    private let processTerminator = BackendProcessTerminator.live
    private var signalSources: [DispatchSourceSignal] = []
    private var didInstallSignalHandlers = false

    var httpBase: String { "http://\(host):\(port)" }
    var wsURL: String { "ws://\(host):\(port)/ws" }

    init(ownershipStore: BackendProcessOwnershipStore? = nil) {
        self.host = ProcessInfo.processInfo.environment["QIMINGXING_HOST"] ?? "127.0.0.1"
        self.port = Int(ProcessInfo.processInfo.environment["QIMINGXING_PORT"] ?? "18790") ?? 18790

        let fm = FileManager.default
        let appSupport = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        self.dataDir = appSupport.appendingPathComponent("Qimingxing", isDirectory: true)
        self.logsDir = dataDir.appendingPathComponent("logs", isDirectory: true)
        self.ownershipStore = ownershipStore ?? BackendProcessOwnershipStore(
            fileURL: dataDir.appendingPathComponent("backend-processes.json")
        )
        try? fm.createDirectory(at: dataDir.appendingPathComponent("data", isDirectory: true), withIntermediateDirectories: true)
        try? fm.createDirectory(at: logsDir, withIntermediateDirectories: true)

        if let resDir = Bundle.main.resourceURL,
           fm.fileExists(atPath: resDir.appendingPathComponent("app/brain/main.py").path) {
            self.appDir = resDir.appendingPathComponent("app", isDirectory: true)
            let bundledPy = resDir.appendingPathComponent("python/bin/python3.12")
            self.pythonBin = fm.isExecutableFile(atPath: bundledPy.path)
                ? bundledPy
                : resDir.appendingPathComponent("python/bin/python3")
            let cfgTarget = dataDir.appendingPathComponent("config.yaml")
            if !fm.fileExists(atPath: cfgTarget.path) {
                let example = appDir.appendingPathComponent("config.example.yaml")
                if fm.fileExists(atPath: example.path) {
                    try? fm.copyItem(at: example, to: cfgTarget)
                    try? fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: cfgTarget.path)
                }
            }
            self.configFile = cfgTarget
        } else {
            let repoRoot = Self.discoverDevRepoRoot()
            self.appDir = repoRoot
            let venvPy = repoRoot.appendingPathComponent(".venv/bin/python")
            self.pythonBin = fm.isExecutableFile(atPath: venvPy.path)
                ? venvPy
                : URL(fileURLWithPath: "/usr/bin/python3")
            let repoCfg = repoRoot.appendingPathComponent("config.yaml")
            self.configFile = fm.fileExists(atPath: repoCfg.path)
                ? repoCfg
                : dataDir.appendingPathComponent("config.yaml")
        }

        self.appVersion = Self.resolveAppVersion(
            appDir: appDir,
            bundleInfo: Bundle.main.infoDictionary,
            fallback: "2.0.0"
        )
    }

    nonisolated static func resolveAppVersion(
        appDir: URL,
        bundleInfo: [String: Any]?,
        fallback: String = "2.0.0"
    ) -> String {
        let versionURL = appDir.appendingPathComponent("version.txt")
        if let ver = try? String(contentsOf: versionURL, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !ver.isEmpty {
            return ver
        }
        if let shortVer = bundleInfo?["CFBundleShortVersionString"] as? String,
           !shortVer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return shortVer.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return fallback
    }

    nonisolated static func discoverDevRepoRoot(
        envRoot: String? = ProcessInfo.processInfo.environment["QIMINGXING_ROOT"],
        cwd: String = FileManager.default.currentDirectoryPath,
        bundleURL: URL = Bundle.main.bundleURL,
        fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
    ) -> URL {
        var candidates: [URL] = []
        if let envRoot, !envRoot.isEmpty {
            candidates.append(URL(fileURLWithPath: envRoot))
        }
        candidates.append(URL(fileURLWithPath: cwd))
        var cursor = bundleURL
        for _ in 0..<8 {
            candidates.append(cursor)
            cursor = cursor.deletingLastPathComponent()
        }
        for c in candidates {
            if fileExists(c.appendingPathComponent("brain/main.py").path) {
                return c
            }
        }
        return URL(fileURLWithPath: cwd)
    }

    nonisolated static func resolveBaseEnvironment(
        baseEnv: [String: String],
        appDir: URL,
        configFile: URL,
        host: String,
        port: Int,
        appVersion: String
    ) -> [String: String] {
        var env = baseEnv
        let httpBase = "http://\(host):\(port)"
        let wsURL = "ws://\(host):\(port)/ws"
        env["QIMINGXING_CONFIG"] = env["QIMINGXING_CONFIG"] ?? configFile.path
        env["PYTHONPATH"] = appDir.path
        env["PYTHONNOUSERSITE"] = "1"
        // The app bundle is code-signed; never let Python write __pycache__
        // into Resources or the signature becomes invalid after first launch.
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["QIMINGXING_HOST"] = host
        env["QIMINGXING_PORT"] = String(port)
        env["QIMINGXING_HTTP_BASE"] = httpBase
        env["QIMINGXING_WS_URL"] = wsURL
        env["QIMINGXING_APP_VERSION"] = appVersion
        let curPath = env["PATH"] ?? "/usr/bin:/bin"
        let homeDir = FileManager.default.homeDirectoryForCurrentUser.path
        let extraBins = [
            "\(homeDir)/.local/bin",
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "\(homeDir)/.cargo/bin",
            "\(homeDir)/.bun/bin",
            "\(homeDir)/go/bin",
        ].joined(separator: ":")
        env["PATH"] = "\(extraBins):\(curPath)"
        return env
    }

    nonisolated static func startupDecision(healthy: Bool, owned: Bool) -> BackendStartupDecision {
        if healthy {
            return owned ? .adoptOwned : .failUnowned
        }
        return .launch
    }

    nonisolated static func crashRestartDelay(crashCount: Int, maxRestarts: Int = 3) -> TimeInterval? {
        guard crashCount >= 1, crashCount <= maxRestarts else { return nil }
        return pow(2.0, Double(crashCount - 1))
    }

    nonisolated static func healthPollIntervalNanoseconds(elapsed: TimeInterval) -> UInt64 {
        elapsed < 2.0 ? 50_000_000 : 250_000_000
    }

    func startAll(onReady: @escaping @MainActor () -> Void) async {
        isShuttingDown = false
        installSignalHandlers()
        recoverStaleOwnedProcesses()

        let alreadyHealthy = await checkBrainHealth()
        guard !isShuttingDown else { return }
        let ownsBrain = ownershipStore.load().brain.map(processInspector.owns) ?? false
        switch Self.startupDecision(healthy: alreadyHealthy, owned: ownsBrain) {
        case .launch:
            launchBrain()
            // Senses retries its WS connection on its own; starting it now
            // overlaps its cold import with Brain's Python startup instead of
            // adding them serially.
            launchSenses()
            let healthy = await waitForBrainHealthy(timeoutSeconds: 15.0)
            guard !isShuttingDown else { return }
            if !healthy {
                lastFatalError = "Brain 后端未能在 15 秒内启动就绪。"
                // Senses was started optimistically in parallel; stop it so it
                // does not retry forever behind a failed Brain.
                stopBackend(.senses, process: sensesProcess)
                sensesProcess = nil
                sensesRunning = false
                showCriticalFailureAlert(
                    title: "启明星启动失败",
                    message: "后端 Brain 未能就绪，请检查日志目录：\n\(logsDir.path)"
                )
                return
            }
        case .adoptOwned:
            brainRunning = true
            launchSenses()
        case .failUnowned:
            lastFatalError = "端口 \(port) 已被非启明星进程占用，已停止连接旧后端。"
            showCriticalFailureAlert(
                title: "启明星启动失败",
                message: "检测到端口 \(port) 上有无法验证所有权的 Brain 服务。\n请先关闭旧版启明星进程，再重新打开应用。\n日志目录：\n\(logsDir.path)"
            )
            return
        }

        onReady()
    }

    func terminateAll() {
        isShuttingDown = true

        stopBackend(.senses, process: sensesProcess)
        sensesProcess = nil
        sensesRunning = false

        stopBackend(.brain, process: brainProcess)
        brainProcess = nil
        brainRunning = false

        signalSources.forEach { $0.cancel() }
        signalSources.removeAll()
    }

    func installSignalHandlers() {
        guard !didInstallSignalHandlers else { return }
        didInstallSignalHandlers = true
        for signal in [SIGTERM, SIGINT] {
            Darwin.signal(signal, SIG_IGN)
            let source = DispatchSource.makeSignalSource(signal: signal, queue: .main)
            source.setEventHandler { [weak self] in
                self?.requestTermination()
            }
            source.resume()
            signalSources.append(source)
        }
    }

    private func requestTermination() {
        NSApp.terminate(nil)
    }

    private func recoverStaleOwnedProcesses() {
        let snapshot = ownershipStore.load()
        for service in BackendService.allCases {
            guard let record = snapshot[service] else { continue }
            if processInspector.owns(record) {
                processTerminator.terminate(record)
            }
            ownershipStore.remove(record)
        }
    }

    private func baseEnvironment(nonce: UUID) -> [String: String] {
        var environment = Self.resolveBaseEnvironment(
            baseEnv: ProcessInfo.processInfo.environment,
            appDir: appDir,
            configFile: configFile,
            host: host,
            port: port,
            appVersion: appVersion
        )
        environment["QIMINGXING_PROCESS_NONCE"] = nonce.uuidString
        return environment
    }

    private func launchBrain() {
        guard !isShuttingDown else { return }
        if !FileManager.default.isExecutableFile(atPath: pythonBin.path) {
            lastFatalError = "未找到 Python 运行时: \(pythonBin.path)"
            return
        }
        let nonce = UUID()
        let proc = Process()
        proc.executableURL = pythonBin
        proc.arguments = [
            "-c",
            "import os,sys; os.setpgid(0,0); os.execv(sys.argv[1], sys.argv[1:])",
            pythonBin.path,
            "-m",
            "brain.main",
        ]
        proc.currentDirectoryURL = appDir == Bundle.main.resourceURL?.appendingPathComponent("app") ? dataDir : appDir
        proc.environment = baseEnvironment(nonce: nonce)
        redirectOutput(proc: proc, logName: "brain.log")
        proc.terminationHandler = { [weak self] terminated in
            Task { @MainActor [weak self] in
                guard let self, !self.isShuttingDown else { return }
                self.brainRunning = false
                if self.brainProcess === terminated {
                    self.brainProcess = nil
                    self.removeOwnership(service: .brain, nonce: nonce)
                    self.brainCrashCount += 1
                    if let delay = Self.crashRestartDelay(crashCount: self.brainCrashCount) {
                        try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                        guard !self.isShuttingDown else { return }
                        self.launchBrain()
                    } else {
                        self.showCriticalFailureAlert(
                            title: "Brain 进程连续异常退出",
                            message: "Brain 服务已连续 3 次异常退出，请查看日志排查：\n\(self.logsDir.path)"
                        )
                    }
                }
            }
        }
        do {
            try proc.run()
            brainProcess = proc
            brainRunning = true
            ownershipStore.update(BackendProcessRecord(
                service: .brain,
                pid: proc.processIdentifier,
                pgid: proc.processIdentifier,
                nonce: nonce,
                startedAt: Date()
            ))
        } catch {
            lastFatalError = "启动 Brain 失败: \(error.localizedDescription)"
        }
    }

    private func launchSenses() {
        guard !isShuttingDown else { return }
        guard FileManager.default.isExecutableFile(atPath: pythonBin.path) else { return }
        let nonce = UUID()
        let proc = Process()
        proc.executableURL = pythonBin
        proc.arguments = [
            "-c",
            "import os,sys; os.setpgid(0,0); os.execv(sys.argv[1], sys.argv[1:])",
            pythonBin.path,
            "-m",
            "senses.main",
            "--ws-url",
            wsURL,
            "--http-base",
            httpBase,
        ]
        proc.currentDirectoryURL = appDir == Bundle.main.resourceURL?.appendingPathComponent("app") ? dataDir : appDir
        proc.environment = baseEnvironment(nonce: nonce)
        redirectOutput(proc: proc, logName: "senses.log")
        proc.terminationHandler = { [weak self] terminated in
            Task { @MainActor [weak self] in
                guard let self, !self.isShuttingDown else { return }
                self.sensesRunning = false
                if self.sensesProcess === terminated {
                    self.sensesProcess = nil
                    self.removeOwnership(service: .senses, nonce: nonce)
                    self.sensesCrashCount += 1
                    if let delay = Self.crashRestartDelay(crashCount: self.sensesCrashCount) {
                        try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                        guard !self.isShuttingDown else { return }
                        self.launchSenses()
                    }
                }
            }
        }
        do {
            try proc.run()
            sensesProcess = proc
            sensesRunning = true
            ownershipStore.update(BackendProcessRecord(
                service: .senses,
                pid: proc.processIdentifier,
                pgid: proc.processIdentifier,
                nonce: nonce,
                startedAt: Date()
            ))
        } catch {
            NSLog("Failed to launch senses: \(error)")
        }
    }

    private func redirectOutput(proc: Process, logName: String) {
        let logURL = logsDir.appendingPathComponent(logName)
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        if let fh = try? FileHandle(forWritingTo: logURL) {
            fh.seekToEndOfFile()
            proc.standardOutput = fh
            proc.standardError = fh
        }
    }

    private func stopBackend(_ service: BackendService, process: Process?) {
        let record = ownershipStore.load()[service]
        if let record, processInspector.owns(record) {
            processTerminator.terminate(record)
            ownershipStore.remove(record)
            return
        }
        if let process, process.isRunning {
            process.terminate()
            let deadline = Date().addingTimeInterval(1.5)
            while process.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if process.isRunning {
                Darwin.kill(process.processIdentifier, SIGKILL)
            }
        }
        if let record {
            ownershipStore.remove(record)
        }
    }

    private func removeOwnership(service: BackendService, nonce: UUID) {
        guard let record = ownershipStore.load()[service], record.nonce == nonce else { return }
        ownershipStore.remove(record)
    }

    func checkBrainHealth() async -> Bool {
        guard let url = URL(string: "\(httpBase)/health") else { return false }
        var req = URLRequest(url: url)
        req.timeoutInterval = 1.0
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                brainCrashCount = 0
                return true
            }
        } catch {}
        return false
    }

    private func waitForBrainHealthy(timeoutSeconds: TimeInterval) async -> Bool {
        let started = Date()
        let deadline = started.addingTimeInterval(timeoutSeconds)
        while Date() < deadline {
            guard !isShuttingDown else { return false }
            if await checkBrainHealth() {
                guard !isShuttingDown else { return false }
                brainRunning = true
                return true
            }
            if let p = brainProcess, !p.isRunning {
                return false
            }
            // Poll fast during the expected cold-start window, then back off.
            let interval = Self.healthPollIntervalNanoseconds(
                elapsed: Date().timeIntervalSince(started)
            )
            try? await Task.sleep(nanoseconds: interval)
        }
        return false
    }

    private func showCriticalFailureAlert(title: String, message: String) {
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = title
        alert.informativeText = message
        alert.addButton(withTitle: "打开日志目录")
        alert.addButton(withTitle: "关闭")
        NSApp.activate(ignoringOtherApps: true)
        let resp = alert.runModal()
        if resp == .alertFirstButtonReturn {
            NSWorkspace.shared.open(logsDir)
        }
    }
}
