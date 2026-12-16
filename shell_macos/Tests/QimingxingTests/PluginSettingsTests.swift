import XCTest
@testable import QimingxingUI

@MainActor
final class PluginSettingsTests: XCTestCase {
    private func pluginJSON() -> [String: Any] {
        [
            "plugin_id": "mail_digest",
            "name": "邮件摘要",
            "version": "1.2.0",
            "generation": "gen_2",
            "generation_hash": String(repeating: "b", count: 64),
            "previous_digest": String(repeating: "a", count: 64),
            "trust_tier": "sandboxed",
            "status": "degraded",
            "enabled": true,
            "revision": 7,
            "config_epoch": 3,
            "error": "hook timed out",
            "permissions": ["allow_network": true],
            "config": [
                "endpoint": "https://mail.example.test",
                "limit": 20,
                "threshold": 0.75,
                "enabled": true,
                "mode": "daily",
                "api_token": "********",
                "nested": ["token": "keychain:com.qimingxing.plugin-secret:mail_digest:token"]
            ],
            "config_schema": [
                "type": "object",
                "required": ["endpoint", "limit", "mode"],
                "properties": [
                    "endpoint": ["type": "string", "title": "服务地址", "minLength": 4],
                    "limit": ["type": "integer", "default": 10, "minimum": 1, "maximum": 100],
                    "threshold": ["type": "number", "default": 0.5],
                    "enabled": ["type": "boolean", "default": false],
                    "mode": ["type": "string", "enum": ["daily", "weekly"]],
                    "api_token": ["type": "string", "title": "访问令牌", "x-qmx-secret": true],
                    "nested": ["type": "object", "properties": [:]]
                ]
            ]
        ]
    }

    func testSchemaDecodesControlledSubset() throws {
        let plugin = try XCTUnwrap(PluginListItem.parse(pluginJSON()))
        let fields = Dictionary(uniqueKeysWithValues: plugin.configSchema.fields.map { ($0.name, $0) })
        XCTAssertEqual(fields["endpoint"]?.kind, .string)
        XCTAssertEqual(fields["limit"]?.kind, .integer)
        XCTAssertEqual(fields["threshold"]?.kind, .number)
        XCTAssertEqual(fields["enabled"]?.kind, .boolean)
        XCTAssertEqual(fields["mode"]?.kind, .enumeration(["daily", "weekly"]))
        XCTAssertEqual(fields["api_token"]?.kind, .string)
        XCTAssertTrue(fields["api_token"]?.isSecret == true)
        XCTAssertTrue(fields["nested"]?.kind == .unsupported)
        XCTAssertTrue(plugin.configSchema.hasUnsupportedFields)
        XCTAssertTrue(plugin.isDegraded)
        XCTAssertTrue(plugin.canRollback)
        XCTAssertEqual(plugin.revision, 7)
    }

    func testConfigAndNestedSentinelsAreMaskedInAPIModel() throws {
        let plugin = try XCTUnwrap(PluginListItem.parse(pluginJSON()))
        XCTAssertEqual(plugin.config["api_token"], .string(PluginConfigValue.maskedSecret))
        guard case .object(let nested)? = plugin.config["nested"],
              case .string(let nestedValue)? = nested["token"] else {
            return XCTFail("Expected nested object")
        }
        XCTAssertEqual(nestedValue, PluginConfigValue.maskedSecret)
        let rendered = String(describing: plugin.config)
        XCTAssertFalse(rendered.contains("keychain:com.qimingxing.plugin-secret:"))
        XCTAssertEqual(plugin.permissions["allow_network"], .boolean(true))
    }

    func testStoredSecretStaysMaskedUntilExplicitReplacement() throws {
        let plugin = try XCTUnwrap(PluginListItem.parse(pluginJSON()))
        let draft = PluginConfigFormDraft(plugin: plugin)
        XCTAssertTrue(draft.storedSecrets.contains("api_token"))
        XCTAssertTrue(draft.secretInputs.isEmpty)
        XCTAssertFalse(draft.values.keys.contains("api_token"))

        let unchanged = try XCTUnwrap(draft.validatedUpdate())
        XCTAssertTrue(unchanged.secrets.isEmpty)
        XCTAssertTrue(unchanged.clearSecrets.isEmpty)
        XCTAssertNil(unchanged.config["api_token"])
        XCTAssertEqual(unchanged.config["limit"], .integer(20))

        draft.setSecret(draft.plugin.configSchema.fields.first { $0.name == "api_token" }!, input: "new-token")
        let replaced = try XCTUnwrap(draft.validatedUpdate())
        XCTAssertEqual(replaced.secrets, ["api_token": "new-token"])
        XCTAssertFalse(String(describing: replaced.config).contains("new-token"))
    }

    func testSecretClearRequiresExplicitAction() throws {
        let plugin = try XCTUnwrap(PluginListItem.parse(pluginJSON()))
        let draft = PluginConfigFormDraft(plugin: plugin)
        let field = try XCTUnwrap(draft.plugin.configSchema.fields.first { $0.name == "api_token" })
        draft.clearStoredSecret(field)
        let update = try XCTUnwrap(draft.validatedUpdate())
        XCTAssertEqual(update.clearSecrets, ["api_token"])
        XCTAssertTrue(update.secrets.isEmpty)
        XCTAssertFalse(draft.storedSecrets.contains("api_token"))

        draft.setSecret(field, input: "replacement")
        let replaced = try XCTUnwrap(draft.validatedUpdate())
        XCTAssertEqual(replaced.secrets["api_token"], "replacement")
        XCTAssertTrue(replaced.clearSecrets.isEmpty)
    }

    func testFormValidatesRequiredNumberRangeAndChoice() throws {
        let plugin = try XCTUnwrap(PluginListItem.parse(pluginJSON()))
        let draft = PluginConfigFormDraft(plugin: plugin)
        draft.setValue(try XCTUnwrap(draft.plugin.configSchema.fields.first { $0.name == "limit" }), value: .integer(101))
        XCTAssertNil(draft.validatedUpdate())
        XCTAssertEqual(draft.errors["limit"], .outOfRange)

        draft.setValue(try XCTUnwrap(draft.plugin.configSchema.fields.first { $0.name == "limit" }), value: .integer(20))
        draft.setValue(try XCTUnwrap(draft.plugin.configSchema.fields.first { $0.name == "mode" }), value: .string("hourly"))
        XCTAssertNil(draft.validatedUpdate())
        XCTAssertEqual(draft.errors["mode"], .invalidChoice)

        draft.values["mode"] = nil
        XCTAssertNil(draft.validatedUpdate())
        XCTAssertEqual(draft.errors["mode"], .required)
    }

    func testPreparationMapsApprovalPayloadAndExpiryMilliseconds() throws {
        let response: [String: Any] = [
            "challenge": "one-time-challenge",
            "staging": [
                "staging_id": "stg_abc",
                "plugin_id": "mail_digest",
                "pkg_sha256": String(repeating: "c", count: 64),
                "permissions": ["allow_network": false],
                "host_version": "3.0.0",
                "owner": "tester",
                "trust_tier": "sandboxed",
                "expires_at": 1_800_000_000_000
            ]
        ]
        let prepared = try XCTUnwrap(PluginPreparation.parse(response: response, requestedTrustTier: "declarative"))
        let payload = prepared.approvalPayload
        XCTAssertEqual(payload["plugin_id"] as? String, "mail_digest")
        XCTAssertEqual(payload["staging_id"] as? String, "stg_abc")
        XCTAssertEqual(payload["pkg_sha256"] as? String, prepared.digest)
        XCTAssertEqual(payload["trust_tier"] as? String, "sandboxed")
        XCTAssertEqual(payload["challenge"] as? String, "one-time-challenge")
        XCTAssertEqual(payload["expires_at"] as? String, "1800000000000")
        XCTAssertEqual((payload["permissions"] as? [String: Bool])?["allow_network"], false)
        XCTAssertNotNil(try? JSONSerialization.data(withJSONObject: payload["permissions"]!))
        let scan = try XCTUnwrap(PluginInstallScan.parse(details: payload.mapValues(JSONHelper.stringified)))
        XCTAssertEqual(scan.pluginId, prepared.pluginId)
        XCTAssertEqual(scan.digest, prepared.digest)
        XCTAssertEqual(scan.trustTier, .sandboxed)
        XCTAssertEqual(scan.challenge, prepared.challenge)
    }

    func testErrorMessageRedactsSecretsAndConflictsAreTyped() {
        let message = BrainClient.redactedPluginMessage(
            "token=super-secret Bearer abc.def keychain:com.qimingxing.plugin-secret:mail_digest:api_token"
        )
        XCTAssertFalse(message.contains("super-secret"))
        XCTAssertFalse(message.contains("abc.def"))
        XCTAssertFalse(message.contains("keychain:com.qimingxing.plugin-secret:"))
        XCTAssertTrue(message.contains("[已脱敏]"))
        XCTAssertTrue(PluginAPIError(statusCode: 409, message: "conflict").isConflict)
        XCTAssertFalse(PluginAPIError(statusCode: 400, message: "bad request").isConflict)
    }

    func testPluginListItemMetadataAndContributesSummary() throws {
        var payload = pluginJSON()
        payload["title"] = "邮件智能摘要"
        payload["summary"] = "自动汇总每日未读邮件并推送关键行动项。"
        payload["contributes_summary"] = [
            "tools": 2,
            "commands": 1,
            "skills": 1,
            "workers": 0,
            "connectors": 0,
            "hooks": 0,
            "cards": 1,
        ]
        let plugin = try XCTUnwrap(PluginListItem.parse(payload))
        XCTAssertEqual(plugin.displayName, "邮件智能摘要")
        XCTAssertEqual(plugin.summary, "自动汇总每日未读邮件并推送关键行动项。")
        XCTAssertTrue(plugin.hasConfigurableFields)
        XCTAssertEqual(plugin.contributesSummary.badges, ["2 工具", "1 指令", "1 技能", "1 卡片"])

        var minimal = pluginJSON()
        minimal["config_schema"] = [:]
        minimal["title"] = ""
        minimal["summary"] = ""
        minimal["contributes_summary"] = nil
        let noConfigPlugin = try XCTUnwrap(PluginListItem.parse(minimal))
        XCTAssertEqual(noConfigPlugin.displayName, "邮件摘要")
        XCTAssertFalse(noConfigPlugin.hasConfigurableFields)
        XCTAssertTrue(noConfigPlugin.contributesSummary.badges.isEmpty)
    }
}
