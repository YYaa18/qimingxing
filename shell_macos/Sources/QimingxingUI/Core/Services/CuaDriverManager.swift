import Combine
import Foundation

struct CuaDriverPin: Decodable, Equatable {
    let version: String
    let tag: String
    let asset: String
    let url: String
    let sha256: String
    let minMacOS: String

    enum CodingKeys: String, CodingKey {
        case version, tag, asset, url, sha256
        case minMacOS = "min_macos"
    }
}

struct CuaDriverManifest: Decodable, Equatable {
    let version: String
    let assetSHA256: String
    let binarySHA256: String
    let signedIdentifier: String
    let signedWithLocalCertificate: Bool
    let installedAt: String
    let binaryPath: String

    enum CodingKeys: String, CodingKey {
        case version
        case assetSHA256 = "asset_sha256"
        case binarySHA256 = "binary_sha256"
        case signedIdentifier = "signed_identifier"
        case signedWithLocalCertificate = "signed_with_local_certificate"
        case installedAt = "installed_at"
        case binaryPath = "binary_path"
    }
}

enum CuaDriverStatus: Equatable {
    case unsupported(current: String)
    case notInstalled
    case ready(version: String, identifier: String, installedAt: String, usesLocalCertificate: Bool)
    case failed(String)
}

/// Owns the bundled cua-driver installer: detection, one-click install and
/// uninstall. The app never downloads an executable itself; it runs the script
/// that ships inside the bundle, and the script pins the upstream archive by
/// SHA-256.
@MainActor
final class CuaDriverManager: ObservableObject {
    static let signedIdentifier = "com.qimingxing.runtime.cua-driver"

    @Published private(set) var status: CuaDriverStatus = .notInstalled
    @Published private(set) var isBusy = false
    @Published private(set) var logLines: [String] = []
    @Published private(set) var pin: CuaDriverPin?

    let runtimeRoot: URL
    let binaryURL: URL
    let manifestURL: URL
    let isPreview: Bool

    private var activeProcess: Process?

    init(
        runtimeRoot: URL? = nil,
        previewStatus: CuaDriverStatus? = nil,
        previewPin: CuaDriverPin? = nil,
        previewLogLines: [String] = []
    ) {
        let root = runtimeRoot ?? FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Qimingxing/runtime/cua-driver", isDirectory: true)
        self.runtimeRoot = root
        self.binaryURL = root.appendingPathComponent("bin/cua-driver")
        self.manifestURL = root.appendingPathComponent("installed.json")
        self.isPreview = previewStatus != nil
        if let previewStatus {
            self.status = previewStatus
        }
        if let previewPin {
            self.pin = previewPin
        }
        if !previewLogLines.isEmpty {
            self.logLines = previewLogLines
        }
    }

    // MARK: - Detection

    nonisolated static func inspect(
        binary: URL,
        manifest: URL,
        macOSMajor: Int,
        minMacOSMajor: Int,
        fileExists: (URL) -> Bool = { FileManager.default.fileExists(atPath: $0.path) },
        readManifest: (URL) -> Data? = { try? Data(contentsOf: $0) }
    ) -> CuaDriverStatus {
        if macOSMajor < minMacOSMajor {
            return .unsupported(current: "macOS \(macOSMajor)")
        }
        guard fileExists(binary) else { return .notInstalled }
        guard let data = readManifest(manifest) else {
            return .failed("运行时文件存在，但缺少 installed.json；请重新安装。")
        }
        do {
            let decoded = try JSONDecoder().decode(CuaDriverManifest.self, from: data)
            return .ready(
                version: decoded.version,
                identifier: decoded.signedIdentifier,
                installedAt: decoded.installedAt,
                usesLocalCertificate: decoded.signedWithLocalCertificate
            )
        } catch {
            return .failed("installed.json 无法解析：\(error.localizedDescription)")
        }
    }

    func loadPin() {
        guard !isPreview else { return }
        guard let url = Self.bundledDirectory()?.appendingPathComponent("cua_driver_pin.json"),
              let data = try? Data(contentsOf: url) else { return }
        pin = try? JSONDecoder().decode(CuaDriverPin.self, from: data)
    }

    func refresh() async {
        guard !isPreview else { return }
        let major = ProcessInfo.processInfo.operatingSystemVersion.majorVersion
        let minMajor = Int(pin?.minMacOS.split(separator: ".").first ?? "14") ?? 14
        status = Self.inspect(
            binary: binaryURL,
            manifest: manifestURL,
            macOSMajor: major,
            minMacOSMajor: minMajor
        )
        guard case .ready = status else { return }
        let result = await Self.runProcess(binaryURL.path, ["--version"], timeout: 6)
        if result.status != 0 {
            status = .failed("运行时无法执行（退出码 \(result.status)）：\(Self.tail(result.stderr))")
        }
    }

    func dismissError() {
        guard case .failed = status else { return }
        let major = ProcessInfo.processInfo.operatingSystemVersion.majorVersion
        let minMajor = Int(pin?.minMacOS.split(separator: ".").first ?? "14") ?? 14
        let inspected = Self.inspect(
            binary: binaryURL,
            manifest: manifestURL,
            macOSMajor: major,
            minMacOSMajor: minMajor
        )
        status = inspected
    }

    // MARK: - Install / uninstall

    func install(force: Bool = false) async {
        guard !isBusy else { return }
        guard let script = Self.bundledScriptURL() else {
            status = .failed("应用包内缺少安装脚本（Resources/CuaDriver）。")
            return
        }
        logLines = []
        isBusy = true
        status = .notInstalled
        let args = force ? ["--force"] : []
        let exitCode = await runScript(script, arguments: args)
        isBusy = false
        if exitCode == 0 || exitCode == 143 {
            await refresh()
        } else {
            status = .failed("安装未完成（退出码 \(exitCode)）：\(logLines.suffix(2).joined(separator: " "))")
        }
    }

    func uninstall() async {
        guard !isBusy, let script = Self.bundledScriptURL() else { return }
        logLines = []
        isBusy = true
        let exitCode = await runScript(script, arguments: ["--uninstall"])
        isBusy = false
        if exitCode == 0 {
            await refresh()
        } else {
            status = .failed("卸载未完成（退出码 \(exitCode)）。")
        }
    }

    func cancel() {
        guard let process = activeProcess, process.isRunning else { return }
        let pid = process.processIdentifier
        process.terminate()
        DispatchQueue.global().asyncAfter(deadline: .now() + 2) {
            if kill(pid, 0) == 0 { kill(pid, SIGKILL) }
        }
        appendLog("已请求取消安装…")
    }

    // MARK: - Process plumbing

    private func runScript(_ script: URL, arguments: [String]) async -> Int32 {
        await withCheckedContinuation { continuation in
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/bin/bash")
            process.arguments = [script.path] + arguments
            var environment = ProcessInfo.processInfo.environment
            environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:" + (environment["PATH"] ?? "")
            process.environment = environment
            let pipe = Pipe()
            process.standardOutput = pipe
            process.standardError = pipe
            activeProcess = process

            pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
                let data = handle.availableData
                guard !data.isEmpty else { return }
                let chunk = String(decoding: data, as: UTF8.self)
                Task { @MainActor [weak self] in self?.appendLog(chunk) }
            }
            process.terminationHandler = { [weak self] finished in
                pipe.fileHandleForReading.readabilityHandler = nil
                Task { @MainActor in
                    self?.activeProcess = nil
                }
                continuation.resume(returning: finished.terminationStatus)
            }
            do {
                try process.run()
            } catch {
                pipe.fileHandleForReading.readabilityHandler = nil
                Task { @MainActor [weak self] in
                    self?.activeProcess = nil
                    self?.appendLog("无法启动安装脚本：\(error.localizedDescription)\n")
                }
                continuation.resume(returning: -1)
            }
        }
    }

    private static func runProcess(_ executable: String, _ arguments: [String], timeout: TimeInterval) async -> ProcessResult {
        await withCheckedContinuation { continuation in
            let process = Process()
            process.executableURL = URL(fileURLWithPath: executable)
            process.arguments = arguments
            let out = Pipe()
            let err = Pipe()
            process.standardOutput = out
            process.standardError = err
            let box = ProcessBox(process)
            DispatchQueue.global().asyncAfter(deadline: .now() + timeout) {
                if box.process.isRunning { box.process.terminate() }
            }
            process.terminationHandler = { finished in
                let outData = (try? out.fileHandleForReading.readToEnd()) ?? Data()
                let errData = (try? err.fileHandleForReading.readToEnd()) ?? Data()
                continuation.resume(returning: ProcessResult(
                    status: finished.terminationStatus,
                    stdout: String(decoding: outData, as: UTF8.self),
                    stderr: String(decoding: errData, as: UTF8.self)
                ))
            }
            do {
                try process.run()
            } catch {
                continuation.resume(returning: ProcessResult(
                    status: -1,
                    stdout: "",
                    stderr: error.localizedDescription
                ))
            }
        }
    }

    private func appendLog(_ chunk: String) {
        let normalized = chunk.replacingOccurrences(of: "\r", with: "")
        for line in normalized.split(separator: "\n", omittingEmptySubsequences: false) {
            let text = String(line)
            guard !text.isEmpty else { continue }
            logLines.append(text)
        }
        if logLines.count > 240 {
            logLines.removeFirst(logLines.count - 240)
        }
    }

    // MARK: - Bundled resources

    static func bundledDirectory() -> URL? {
        if let override = ProcessInfo.processInfo.environment["QMX_CUA_DRIVER_DIR"],
           !override.isEmpty {
            return URL(fileURLWithPath: override)
        }
        return Bundle.module.url(forResource: "CuaDriver", withExtension: nil)
    }

    static func bundledScriptURL() -> URL? {
        bundledDirectory()?.appendingPathComponent("install_cua_driver.sh")
    }

    private static func tail(_ text: String) -> String {
        let lines = text.split(separator: "\n").map(String.init).filter { !$0.isEmpty }
        return lines.suffix(2).joined(separator: " ")
    }
}

private struct ProcessResult {
    let status: Int32
    let stdout: String
    let stderr: String
}

private final class ProcessBox: @unchecked Sendable {
    let process: Process
    init(_ process: Process) { self.process = process }
}
