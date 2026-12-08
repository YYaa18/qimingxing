import XCTest
@testable import QimingxingUI

final class ConnectorsAndApprovalTests: XCTestCase {
    func testParseConnectorCatalogItem() {
        let raw: [String: Any] = [
            "enabled": true,
            "health_status": "ready",
            "manifest": [
                "connector_id": "email_gmail",
                "display_name": "Gmail 邮件",
                "description": "增量游标拉取",
                "category": "communication",
                "auth": ["kind": "oauth2"],
                "tools": [["name": "gmail_search"], ["name": "gmail_create_draft"]],
                "event_sources": [["event_type": "email.received"]],
            ],
        ]
        let item = ConnectorCatalogItem.parse(raw)
        XCTAssertNotNil(item)
        XCTAssertEqual(item?.connectorId, "email_gmail")
        XCTAssertEqual(item?.enabled, true)
        XCTAssertEqual(item?.authLabel, "OAuth 2.0")
        XCTAssertEqual(item?.toolCount, 2)
        XCTAssertEqual(item?.eventTypes, ["email.received"])
    }

    func testParseAsyncParkedApprovalEnforcesZeroCache() {
        let now = Date().timeIntervalSince1970
        let raw: [String: Any] = [
            "tool_name": "mcp__gmail__send",
            "risk_reason": "外部邮件发送",
            "egress_preview": "To: partner@example.com",
            "created_at": now,
            "expires_at": now + 3600,
            "allow_remember": true, // Even if upstream sent true, parser MUST pin false
        ]
        let approval = AsyncParkedApprovalInfo.parse(raw)
        XCTAssertNotNil(approval)
        XCTAssertEqual(approval?.toolName, "mcp__gmail__send")
        XCTAssertEqual(approval?.allowRemember, false)
        XCTAssertEqual(approval?.egressPreview, "To: partner@example.com")
    }

    func testParseTriggerProvenanceBadges() {
        let raw: [String: Any] = [
            "trigger_id": "trg_abc123",
            "connector_id": "email_gmail",
            "event_type": "email.received",
            "trust_tier": "untrusted_external",
            "verified_identity": "billing@vendor.com",
        ]
        let prov = TriggerProvenanceInfo.parse(raw)
        XCTAssertNotNil(prov)
        XCTAssertEqual(prov?.trustTierBadge, "T3 · 外部不可信")
        XCTAssertEqual(prov?.verifiedIdentity, "billing@vendor.com")
    }
}
