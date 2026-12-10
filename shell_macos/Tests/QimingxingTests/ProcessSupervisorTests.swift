import XCTest
import Darwin
@testable import QimingxingUI

final class ProcessSupervisorTests: XCTestCase {
    func testResolveBaseEnvironmentPreservesSignatureSafetyAndInjectsEndpoints() {
        let appDir = URL(fileURLWithPath: "/Applications/Qimingxing.app/Contents/Resources/app")
        let cfgFile = URL(fileURLWithPath: "/Users/demo/Library/Application Support/Qimingxing/config.yaml")

        let env = ProcessSupervisor.resolveBaseEnvironment(
            baseEnv: ["PATH": "/usr/bin:/bin"],
            appDir: appDir,
            configFile: cfgFile,
            host: "127.0.0.1",
            port: 18790,
            appVersion: "1.9.0"
        )
        XCTAssertEqual(env["PYTHONPATH"], appDir.path)
        XCTAssertEqual(env["PYTHONNOUSERSITE"], "1")
        XCTAssertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
        XCTAssertEqual(env["QIMINGXING_CONFIG"], cfgFile.path)
        XCTAssertEqual(env["QIMINGXING_HOST"], "127.0.0.1")
        XCTAssertEqual(env["QIMINGXING_PORT"], "18790")
        XCTAssertEqual(env["QIMINGXING_HTTP_BASE"], "http://127.0.0.1:18790")
        XCTAssertEqual(env["QIMINGXING_WS_URL"], "ws://127.0.0.1:18790/ws")
        XCTAssertEqual(env["QIMINGXING_APP_VERSION"], "1.9.0")
        let pathEntries = (env["PATH"] ?? "").split(separator: ":").map(String.init)
        XCTAssertTrue(pathEntries.contains("/opt/homebrew/bin"))
        XCTAssertTrue(pathEntries.contains("/usr/local/bin"))
        XCTAssertTrue(pathEntries.contains("\(FileManager.default.homeDirectoryForCurrentUser.path)/.local/bin"))
        XCTAssertEqual(pathEntries.suffix(2), ["/usr/bin", "/bin"])

        // Explicit QIMINGXING_CONFIG in parent environment is preserved
        let customEnv = ProcessSupervisor.resolveBaseEnvironment(
            baseEnv: ["QIMINGXING_CONFIG": "/tmp/custom.yaml"],
            appDir: appDir,
            configFile: cfgFile,
            host: "127.0.0.1",
            port: 19999,
            appVersion: "1.9.0"
        )
        XCTAssertEqual(customEnv["QIMINGXING_CONFIG"], "/tmp/custom.yaml")
        XCTAssertEqual(customEnv["QIMINGXING_HTTP_BASE"], "http://127.0.0.1:19999")
    }

    func testCrashRestartBackoffAndHealthPollSchedule() {
        XCTAssertNil(ProcessSupervisor.crashRestartDelay(crashCount: 0))
        XCTAssertEqual(ProcessSupervisor.crashRestartDelay(crashCount: 1), 1.0)
        XCTAssertEqual(ProcessSupervisor.crashRestartDelay(crashCount: 2), 2.0)
        XCTAssertEqual(ProcessSupervisor.crashRestartDelay(crashCount: 3), 4.0)
        XCTAssertNil(ProcessSupervisor.crashRestartDelay(crashCount: 4))

        XCTAssertEqual(ProcessSupervisor.healthPollIntervalNanoseconds(elapsed: 0.0), 50_000_000)
        XCTAssertEqual(ProcessSupervisor.healthPollIntervalNanoseconds(elapsed: 1.9), 50_000_000)
        XCTAssertEqual(ProcessSupervisor.healthPollIntervalNanoseconds(elapsed: 2.0), 250_000_000)
        XCTAssertEqual(ProcessSupervisor.healthPollIntervalNanoseconds(elapsed: 10.0), 250_000_000)
    }

    func testResolveAppVersionAndDiscoverDevRepoRoot() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx_supervisor_test_\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }

        // Falls back to bundle CFBundleShortVersionString, then default fallback when version.txt absent
        XCTAssertEqual(
            ProcessSupervisor.resolveAppVersion(appDir: tmp, bundleInfo: ["CFBundleShortVersionString": "1.9.0"]),
            "1.9.0"
        )
        XCTAssertEqual(
            ProcessSupervisor.resolveAppVersion(appDir: tmp, bundleInfo: nil, fallback: "1.9.0"),
            "1.9.0"
        )

        // version.txt takes precedence over Info.plist
        try "1.9.1\n".write(
            to: tmp.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )
        XCTAssertEqual(
            ProcessSupervisor.resolveAppVersion(appDir: tmp, bundleInfo: ["CFBundleShortVersionString": "1.9.0"]),
            "1.9.1"
        )

        // discoverDevRepoRoot honors QIMINGXING_ROOT, then cwd, then bundle ancestor
        let envWinner = ProcessSupervisor.discoverDevRepoRoot(
            envRoot: "/opt/qmx_env",
            cwd: "/tmp/other",
            bundleURL: URL(fileURLWithPath: "/a/b/c/App.app"),
            fileExists: { $0 == "/opt/qmx_env/brain/main.py" }
        )
        XCTAssertEqual(envWinner.path, "/opt/qmx_env")

        let ancestorWinner = ProcessSupervisor.discoverDevRepoRoot(
            envRoot: nil,
            cwd: "/tmp/other",
            bundleURL: URL(fileURLWithPath: "/repo/shell_macos/.build/debug/Qimingxing"),
            fileExists: { $0 == "/repo/brain/main.py" }
        )
        XCTAssertEqual(ancestorWinner.path, "/repo")
    }

    @MainActor
    func testSupervisorDefaultEndpointsAndIdempotentTerminate() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx_supervisor_default_\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let supervisor = ProcessSupervisor(
            ownershipStore: BackendProcessOwnershipStore(
                fileURL: tmp.appendingPathComponent("backend-processes.json")
            )
        )
        XCTAssertEqual(supervisor.httpBase, "http://\(supervisor.host):\(supervisor.port)")
        XCTAssertEqual(supervisor.wsURL, "ws://\(supervisor.host):\(supervisor.port)/ws")
        XCTAssertFalse(supervisor.brainRunning)
        XCTAssertFalse(supervisor.sensesRunning)
        supervisor.terminateAll()
        XCTAssertFalse(supervisor.brainRunning)
        XCTAssertFalse(supervisor.sensesRunning)
    }

    func testBackendOwnershipRecordRoundTripAndServiceIsolation() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx_ownership_test_\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let store = BackendProcessOwnershipStore(fileURL: tmp.appendingPathComponent("backend-processes.json"))
        let record = BackendProcessRecord(
            service: .brain,
            pid: 1234,
            pgid: 1234,
            nonce: UUID(),
            startedAt: Date(timeIntervalSince1970: 100)
        )

        store.update(record)
        XCTAssertEqual(store.load().brain, record)
        XCTAssertNil(store.load().senses)

        store.remove(service: .brain)
        XCTAssertNil(store.load().brain)
    }

    func testBackendProcessInspectorRequiresMatchingIdentity() {
        let record = BackendProcessRecord(
            service: .brain,
            pid: 1234,
            pgid: 1234,
            nonce: UUID(uuidString: "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA")!,
            startedAt: Date(timeIntervalSince1970: 100)
        )
        let matchingNonce = record.nonce.uuidString
        let matchingInspector = BackendProcessInspector(
            command: { _ in "/python -m brain.main" },
            environment: { _ in "QIMINGXING_PROCESS_NONCE=\(matchingNonce)" },
            groupID: { _ in 1234 }
        )
        XCTAssertTrue(matchingInspector.owns(record))

        let mismatchedInspector = BackendProcessInspector(
            command: { _ in "/python -m brain.main" },
            environment: { _ in "QIMINGXING_PROCESS_NONCE=BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB" },
            groupID: { _ in 1234 }
        )
        XCTAssertFalse(mismatchedInspector.owns(record))
    }

    func testStartupDecisionRejectsHealthyUnownedBrain() {
        XCTAssertEqual(ProcessSupervisor.startupDecision(healthy: true, owned: false), .failUnowned)
        XCTAssertEqual(ProcessSupervisor.startupDecision(healthy: true, owned: true), .adoptOwned)
        XCTAssertEqual(ProcessSupervisor.startupDecision(healthy: false, owned: false), .launch)
    }

    func testProcessGroupTerminatorEscalatesWhenGroupSurvives() {
        let state = ProcessTerminatorTestState()
        let terminator = BackendProcessTerminator(
            signalGroup: { _, signal in
                state.append(signal)
                return true
            },
            groupExists: { _ in state.groupExists },
            sleep: { _ in }
        )
        let record = BackendProcessRecord(
            service: .brain,
            pid: 1234,
            pgid: 1234,
            nonce: UUID(),
            startedAt: Date()
        )

        terminator.terminate(record, gracePeriod: 0)
        XCTAssertEqual(state.signals, [SIGTERM, SIGKILL])

        state.groupExists = false
        state.clearSignals()
        terminator.terminate(record, gracePeriod: 0)
        XCTAssertEqual(state.signals, [SIGTERM])
    }
}

private final class ProcessTerminatorTestState: @unchecked Sendable {
    private let lock = NSLock()
    private var storedSignals: [Int32] = []
    private var storedGroupExists = true

    var signals: [Int32] {
        lock.lock()
        defer { lock.unlock() }
        return storedSignals
    }

    var groupExists: Bool {
        get {
            lock.lock()
            defer { lock.unlock() }
            return storedGroupExists
        }
        set {
            lock.lock()
            defer { lock.unlock() }
            storedGroupExists = newValue
        }
    }

    func append(_ signal: Int32) {
        lock.lock()
        defer { lock.unlock() }
        storedSignals.append(signal)
    }

    func clearSignals() {
        lock.lock()
        defer { lock.unlock() }
        storedSignals.removeAll()
    }
}
