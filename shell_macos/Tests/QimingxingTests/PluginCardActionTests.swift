import XCTest
@testable import QimingxingUI

final class PluginCardActionTests: XCTestCase {
    func testServerIssuedPluginActionDecodesCapabilityAndBinding() throws {
        let action = try JSONDecoder().decode(CardActionItem.self, from: Data(#"""
        {
            "id":"resolve_issue",
            "label":"解决问题",
            "handler":"plugin_action",
            "capability_token":"opaque-token",
            "card_id":"card_1",
            "thread_id":"thread_1",
            "plugin_id":"jira",
            "action_id":"resolve_issue",
            "expires_at":1893456000000,
            "args":{"issue_key":"QM-1"}
        }
        """#.utf8))

        XCTAssertEqual(action.capabilityToken, "opaque-token")
        XCTAssertEqual(CardActionRouter.route(action), .remote)
        let data = CardActionRouter.data(for: action)
        XCTAssertEqual(data["capability_token"] as? String, "opaque-token")
        XCTAssertEqual(data["plugin_id"] as? String, "jira")
        XCTAssertEqual(data["action_id"] as? String, "resolve_issue")
        XCTAssertEqual(data["expires_at"] as? Int, 1_893_456_000_000)
        XCTAssertEqual((data["args"] as? [String: String])?["issue_key"], "QM-1")
    }

    func testPluginActionPrefersCapabilityTokenAlias() throws {
        let action = try JSONDecoder().decode(CardActionItem.self, from: Data(#"""
        {
            "id":"plugin_action","label":"执行","handler":"plugin_action",
            "capability_token":"current","capability":"legacy"
        }
        """#.utf8))
        XCTAssertEqual(action.capabilityToken, "current")
        XCTAssertEqual(CardActionRouter.data(for: action)["capability_token"] as? String, "current")
    }

    func testIncompletePluginActionCannotFallBackToPrompt() {
        let action = CardActionItem(dict: [
            "id": "plugin_action",
            "label": "执行",
            "handler": "plugin_action",
            "plugin_id": "jira",
            "action_id": "resolve_issue",
        ])
        XCTAssertNotNil(action)
        XCTAssertEqual(CardActionRouter.route(action!), .ignore)
        XCTAssertTrue(CardActionRouter.data(for: action!).isEmpty)
    }

    func testLegacyRoutesRemainUnchanged() {
        XCTAssertEqual(CardActionRouter.route(CardActionItem(id: "dismiss", label: "收起")), .local)
        XCTAssertEqual(CardActionRouter.route(CardActionItem(id: "copy", label: "复制")), .local)
        XCTAssertEqual(CardActionRouter.route(CardActionItem(id: "more_hint", label: "提示")), .remote)
        XCTAssertEqual(CardActionRouter.route(CardActionItem(id: "unknown_prompt", label: "追问")), .ignore)
        XCTAssertTrue(CardActionRouter.data(for: CardActionItem(id: "dismiss", label: "收起")).isEmpty)
    }

    func testActionCodableRoundTripPreservesCapability() throws {
        let action = CardActionItem(
            id: "plugin_action", label: "执行", handler: "plugin_action",
            capabilityToken: "token", pluginId: "jira", actionId: "resolve_issue"
        )
        let decoded = try JSONDecoder().decode(CardActionItem.self, from: JSONEncoder().encode(action))
        XCTAssertEqual(decoded, action)
    }
}
