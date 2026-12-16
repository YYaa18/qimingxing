import XCTest
@testable import QimingxingUI

@MainActor
final class PluginStoreTests: XCTestCase {
    private func catalogResponse(installed: String? = nil, update: Bool = false) -> [String: Any] {
        [
            "status": "ok",
            "store": [
                "id": "dsh",
                "display_name": "DSH 插件商店",
                "catalog_revision": 42,
                "published_at": "2026-12-10T00:00:00Z",
                "from_cache": false,
                "fetched_at": "2026-12-10T01:00:00Z"
            ],
            "plugins": [[
                "id": "jira_sync",
                "name": "Jira 同步",
                "summary": "把任务变更同步到 Jira。",
                "version": "2.1.0",
                "category": "productivity",
                "tags": ["jira", "tasks"],
                "trust_tier": "sandboxed",
                "compatibility": ["qimingxing": ">=3.0.0"],
                "license": "MIT",
                "source": [
                    "kind": "npm", "package": "@dsh/jira-sync", "version": "2.1.0",
                    "repository": "https://example.test/source", "commit": "abc123", "path": "packages/jira"
                ],
                "engines": ["qimingxing": ">=3.0.0"],
                "platforms": ["macos"],
                "icon_url": "https://example.test/icon.png",
                "archive_size": 12345,
                "archive_sha256": String(repeating: "a", count: 64),
                "tree_sha256": String(repeating: "b", count: 64),
                "installed_version": installed as Any? ?? NSNull(),
                "update_available": update
            ]]
        ]
    }

    private func installedPlugin(version: String = "2.1.0") -> PluginListItem {
        PluginListItem.parse([
            "plugin_id": "jira_sync", "name": "Jira 同步", "version": version,
            "trust_tier": "sandboxed", "status": "active", "enabled": true
        ])!
    }

    private func client(
        base: String = "http://127.0.0.1:8765",
        handler: @escaping @Sendable (URLRequest) throws -> (Int, Data)
    ) -> BrainClient {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [PluginStoreURLProtocol.self]
        PluginStoreURLProtocol.handler = handler
        let session = URLSession(configuration: configuration)
        return BrainClient(
            httpBase: base,
            wsURLString: "ws://127.0.0.1:8765/ws",
            appVersion: "3.0.0",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer(),
            urlSession: session
        )
    }

    func testCatalogDecodesStoreMetadataAndCompletePlugin() throws {
        let data = try JSONSerialization.data(withJSONObject: catalogResponse())
        let catalog = try XCTUnwrap(PluginStoreCatalog.parse(response: JSONHelper.dict(from: data)!))
        XCTAssertEqual(catalog.store.id, "dsh")
        XCTAssertEqual(catalog.store.displayName, "DSH 插件商店")
        XCTAssertEqual(catalog.store.catalogRevision, "42")
        XCTAssertFalse(catalog.store.fromCache)
        let plugin = try XCTUnwrap(catalog.plugins.first)
        XCTAssertEqual(plugin.id, "jira_sync")
        XCTAssertEqual(plugin.source.upstreamLabel, "@dsh/jira-sync @ 2.1.0")
        XCTAssertEqual(plugin.source.repository, "https://example.test/source")
        XCTAssertEqual(plugin.source.commit, "abc123")
        XCTAssertEqual(plugin.engines["qimingxing"], ">=3.0.0")
        XCTAssertEqual(plugin.platforms, ["macos"])
        XCTAssertEqual(plugin.archiveSize, 12345)
        XCTAssertEqual(plugin.archiveSHA256, String(repeating: "a", count: 64))
        XCTAssertEqual(plugin.treeSHA256, String(repeating: "b", count: 64))
        XCTAssertEqual(plugin.trustTierLabel, "T1 · 沙箱")
        XCTAssertEqual(plugin.compatibilityLabel, "启明星 >=3.0.0")
        XCTAssertEqual(plugin.installAction, .install)
    }

    func testCatalogDistinguishesInstalledAndUpdateActions() throws {
        let installed = try XCTUnwrap(PluginStoreCatalog.parse(response: catalogResponse(installed: "2.1.0")))
        let update = try XCTUnwrap(PluginStoreCatalog.parse(response: catalogResponse(installed: "1.0.0", update: true)))
        XCTAssertEqual(installed.plugins.first?.installAction, .installed)
        XCTAssertTrue(installed.plugins.first?.isInstalled == true)
        XCTAssertEqual(update.plugins.first?.installAction, .update)
        XCTAssertEqual(update.availableUpdateCount, 1)
    }

    func testCatalogRejectsInvalidEnvelopeAndMalformedPlugins() {
        XCTAssertNil(PluginStoreCatalog.parse(response: ["status": "error"]))
        XCTAssertNil(PluginStoreCatalog.parse(response: [
            "status": "ok", "store": ["id": "dsh"], "plugins": [["name": "missing id"]] as [[String: Any]]
        ]))
    }

    func testCatalogModelHandlesLoadingEmptyAndSuccessfulResults() throws {
        let model = PluginStoreCatalogModel()
        model.beginLoading()
        XCTAssertEqual(model.phase, .loading)
        let catalog = try XCTUnwrap(PluginStoreCatalog.parse(response: catalogResponse()))
        model.receive(catalog)
        XCTAssertEqual(model.phase, .loaded)
        model.beginLoading()
        XCTAssertEqual(model.phase, .loaded, "A refresh keeps cached results visible")
        XCTAssertEqual(model.plugins.count, 1)
        var emptyResponse = catalogResponse()
        emptyResponse["plugins"] = []
        model.receive(try XCTUnwrap(PluginStoreCatalog.parse(response: emptyResponse)))
        XCTAssertEqual(model.phase, .empty)
    }

    func testOfflineFailurePreservesCatalogAndReportsConnectionError() throws {
        let model = PluginStoreCatalogModel()
        model.receive(try XCTUnwrap(PluginStoreCatalog.parse(response: catalogResponse())))
        model.fail(PluginAPIError(statusCode: 0, message: "transport failed"))
        guard case .offline = model.phase else { return XCTFail("Expected offline phase") }
        XCTAssertEqual(model.plugins.count, 1)
        XCTAssertTrue(storeErrorMessage(model).contains("无法连接"))
    }

    func testServerFailureAndCommitReconcileInstalledState() throws {
        let model = PluginStoreCatalogModel()
        model.fail(PluginAPIError(statusCode: 503, message: "商店维护中"))
        guard case .error(let message) = model.phase else { return XCTFail("Expected error phase") }
        XCTAssertEqual(message, "商店维护中")
        model.receive(try XCTUnwrap(PluginStoreCatalog.parse(response: catalogResponse(installed: "1.0.0", update: true))))
        model.didCommit(installedPlugin(version: "2.1.0"))
        XCTAssertEqual(model.catalog?.plugins.first?.installedVersion, "2.1.0")
        XCTAssertEqual(model.catalog?.plugins.first?.installAction, .installed)
    }

    func testFetchUsesCatalogEndpointAndDoesNotUseSourceOrIconURLs() async throws {
        let expected = try JSONSerialization.data(withJSONObject: catalogResponse())
        let brainClient = client { request in
            XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:8765/api/plugin-store/catalog")
            XCTAssertEqual(request.httpMethod, "GET")
            XCTAssertNil(request.httpBody)
            return (200, expected)
        }
        let catalog = try await brainClient.fetchPluginStoreCatalog()
        XCTAssertEqual(catalog.plugins.first?.id, "jira_sync")
        XCTAssertEqual(catalog.store.catalogRevision, "42")
    }

    func testRefreshUsesPostAndPrepareSendsOnlyIdentityAndVersion() async throws {
        let catalogData = try JSONSerialization.data(withJSONObject: catalogResponse())
        let preparationData = try JSONSerialization.data(withJSONObject: [
            "challenge": "store-challenge",
            "staging": [
                "staging_id": "stg_store", "plugin_id": "jira_sync",
                "pkg_sha256": String(repeating: "c", count: 64),
                "trust_tier": "sandboxed", "host_version": "3.0.0",
                "permissions": ["allow_network": true], "owner": "tester", "expires_at": 1_800_000_000_000
            ],
            "store": ["id": "dsh", "name": "jira-sync", "version": "2.1.0", "source": ["kind": "npm"]]
        ])
        let brainClient = client { request in
            switch request.url?.path {
            case "/api/plugin-store/refresh":
                XCTAssertEqual(request.httpMethod, "POST")
                return (200, catalogData)
            case "/api/plugin-store/prepare":
                XCTAssertEqual(request.httpMethod, "POST")
                let body = try JSONSerialization.jsonObject(with: Self.requestBody(request)) as? [String: String]
                XCTAssertEqual(body, ["plugin_id": "jira_sync", "version": "2.1.0"])
                return (200, preparationData)
            default:
                XCTFail("Unexpected URL: \(request.url?.absoluteString ?? "")")
                return (500, Data())
            }
        }
        _ = try await brainClient.refreshPluginStoreCatalog()
        let catalog = try await brainClient.refreshPluginStoreCatalog()
        let plugin = try XCTUnwrap(catalog.plugins.first)
        let prepared = try await brainClient.preparePluginStoreInstall(plugin: plugin)
        XCTAssertEqual(prepared.pluginId, "jira_sync")
        XCTAssertEqual(prepared.approvalPayload["challenge"] as? String, "store-challenge")
        XCTAssertEqual(prepared.approvalPayload["pkg_sha256"] as? String, String(repeating: "c", count: 64))
    }

    func testNonLoopbackStoreRequestFailsBeforeNetworkAccess() async {
        let brainClient = client(base: "https://example.test") { _ in
            XCTFail("Must not contact arbitrary service URL")
            return (200, Data())
        }
        do {
            _ = try await brainClient.fetchPluginStoreCatalog()
            XCTFail("Expected non-loopback request to fail")
        } catch let error as PluginAPIError {
            XCTAssertEqual(error.statusCode, 0)
            XCTAssertTrue(error.message.contains("回环"))
        } catch {
            XCTFail("Unexpected error: \(error)")
        }
    }

    func testStoreErrorsAreRedactedAndMalformedPrepareFails() async {
        let errorData = Data(#"{"detail":"token=top-secret upstream failed"}"#.utf8)
        let brainClient = client { _ in (502, errorData) }
        do {
            _ = try await brainClient.fetchPluginStoreCatalog()
            XCTFail("Expected API failure")
        } catch let error as PluginAPIError {
            XCTAssertEqual(error.statusCode, 502)
            XCTAssertFalse(error.message.contains("top-secret"))
            XCTAssertTrue(error.message.contains("[已脱敏]"))
        } catch {
            XCTFail("Unexpected error: \(error)")
        }
    }

    func testPrepareRejectsMissingApprovalChallenge() async throws {
        let brainClient = client { _ in
            (200, Data(#"{"staging":{"staging_id":"stg","plugin_id":"jira_sync","pkg_sha256":"abc"}}"#.utf8))
        }
        let catalog = try XCTUnwrap(PluginStoreCatalog.parse(response: catalogResponse()))
        do {
            _ = try await brainClient.preparePluginStoreInstall(plugin: try XCTUnwrap(catalog.plugins.first))
            XCTFail("Expected invalid preparation to fail")
        } catch let error as PluginAPIError {
            XCTAssertEqual(error.message, "在线商店插件预检结果无效")
        } catch {
            XCTFail("Unexpected error: \(error)")
        }
    }

    private nonisolated static func requestBody(_ request: URLRequest) throws -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else {
            throw URLError(.badServerResponse)
        }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 1024)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(buffer, count: count)
        }
        return data
    }

    private func storeErrorMessage(_ model: PluginStoreCatalogModel) -> String {
        switch model.phase {
        case .offline(let message), .error(let message): return message
        default: return ""
        }
    }
}

private final class PluginStoreURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: (@Sendable (URLRequest) throws -> (Int, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (status, data) = try handler(request)
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}
