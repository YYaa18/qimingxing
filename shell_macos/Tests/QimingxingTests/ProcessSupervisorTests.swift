import XCTest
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
        XCTAssertEqual(env["PATH"], "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")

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
    func testSupervisorDefaultEndpointsAndIdempotentTerminate() {
        let supervisor = ProcessSupervisor()
        XCTAssertEqual(supervisor.httpBase, "http://\(supervisor.host):\(supervisor.port)")
        XCTAssertEqual(supervisor.wsURL, "ws://\(supervisor.host):\(supervisor.port)/ws")
        XCTAssertFalse(supervisor.brainRunning)
        XCTAssertFalse(supervisor.sensesRunning)
        supervisor.terminateAll()
        XCTAssertFalse(supervisor.brainRunning)
        XCTAssertFalse(supervisor.sensesRunning)
    }
}
