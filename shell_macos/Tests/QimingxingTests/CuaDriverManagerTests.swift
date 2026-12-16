import XCTest
@testable import QimingxingUI

final class CuaDriverManagerTests: XCTestCase {
    func testDecodesManifest() throws {
        let json = """
        {
          "version": "0.73.7",
          "asset_sha256": "aaa",
          "binary_sha256": "bbb",
          "signed_identifier": "com.qimingxing.runtime.cua-driver",
          "signed_with_local_certificate": true,
          "installed_at": "2026-12-10T00:00:00Z",
          "binary_path": "/tmp/cua-driver"
        }
        """.data(using: .utf8)!
        let manifest = try JSONDecoder().decode(CuaDriverManifest.self, from: json)
        XCTAssertEqual(manifest.version, "0.73.7")
        XCTAssertTrue(manifest.signedWithLocalCertificate)
        XCTAssertEqual(manifest.signedIdentifier, "com.qimingxing.runtime.cua-driver")
    }

    func testInspectReportsUnsupportedBeforeReadingFiles() {
        let status = CuaDriverManager.inspect(
            binary: URL(fileURLWithPath: "/nonexistent/cua-driver"),
            manifest: URL(fileURLWithPath: "/nonexistent/installed.json"),
            macOSMajor: 13,
            minMacOSMajor: 14,
            fileExists: { _ in
                XCTFail("unsupported 状态不应检查文件")
                return true
            }
        )
        XCTAssertEqual(status, .unsupported(current: "macOS 13"))
    }

    func testInspectReportsNotInstalled() {
        let status = CuaDriverManager.inspect(
            binary: URL(fileURLWithPath: "/nonexistent/cua-driver"),
            manifest: URL(fileURLWithPath: "/nonexistent/installed.json"),
            macOSMajor: 14,
            minMacOSMajor: 14,
            fileExists: { _ in false }
        )
        XCTAssertEqual(status, .notInstalled)
    }

    func testInspectFailsWithoutManifest() {
        let status = CuaDriverManager.inspect(
            binary: URL(fileURLWithPath: "/tmp/cua-driver"),
            manifest: URL(fileURLWithPath: "/tmp/installed.json"),
            macOSMajor: 14,
            minMacOSMajor: 14,
            fileExists: { _ in true },
            readManifest: { _ in nil }
        )
        guard case .failed = status else {
            return XCTFail("缺少 installed.json 时应为 failed，实际 \(status)")
        }
    }

    func testInspectReadyFromManifest() {
        let json = """
        {
          "version": "0.73.7",
          "asset_sha256": "aaa",
          "binary_sha256": "bbb",
          "signed_identifier": "com.qimingxing.runtime.cua-driver",
          "signed_with_local_certificate": false,
          "installed_at": "2026-12-10T00:00:00Z",
          "binary_path": "/tmp/cua-driver"
        }
        """.data(using: .utf8)!
        let status = CuaDriverManager.inspect(
            binary: URL(fileURLWithPath: "/tmp/cua-driver"),
            manifest: URL(fileURLWithPath: "/tmp/installed.json"),
            macOSMajor: 15,
            minMacOSMajor: 14,
            fileExists: { _ in true },
            readManifest: { _ in json }
        )
        XCTAssertEqual(
            status,
            .ready(
                version: "0.73.7",
                identifier: "com.qimingxing.runtime.cua-driver",
                installedAt: "2026-12-10T00:00:00Z",
                usesLocalCertificate: false
            )
        )
    }

    @MainActor
    func testBundledPinAndInstallerScriptArePackaged() throws {
        let dir = try XCTUnwrap(CuaDriverManager.bundledDirectory())
        let script = try XCTUnwrap(CuaDriverManager.bundledScriptURL())
        XCTAssertTrue(FileManager.default.fileExists(atPath: script.path))
        let pinURL = dir.appendingPathComponent("cua_driver_pin.json")
        let data = try Data(contentsOf: pinURL)
        let pin = try JSONDecoder().decode(CuaDriverPin.self, from: data)
        XCTAssertEqual(pin.version, "0.73.7")
        XCTAssertEqual(pin.sha256.count, 64)
        XCTAssertTrue(pin.url.hasPrefix("https://github.com/trycua/cua/releases/download/"))
    }

    @MainActor
    func testDismissErrorReinspectsStatus() {
        let tempRoot = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let manager = CuaDriverManager(runtimeRoot: tempRoot, previewStatus: .failed("临时错误"))
        XCTAssertEqual(manager.status, .failed("临时错误"))
        manager.dismissError()
        XCTAssertEqual(manager.status, .notInstalled)
    }
}
