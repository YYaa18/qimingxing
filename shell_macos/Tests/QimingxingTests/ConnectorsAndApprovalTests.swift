import XCTest
@testable import QimingxingUI

final class ConnectorsAndApprovalTests: XCTestCase {
    func testParseConnectorCatalogItem() {
        let raw: [String: Any] = [
            "enabled": true,
            "health_status": "needs_auth",
            "has_oauth_token": false,
            "last_error": "需要完成 OAuth 授权",
            "connected_tools": ["mcp__connector_email_gmail__gmail_search"],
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
        XCTAssertEqual(item?.requiresOAuth, true)
        XCTAssertEqual(item?.hasOAuthToken, false)
        XCTAssertEqual(item?.healthLabel, "需 OAuth 授权")
        XCTAssertEqual(item?.authLabel, "OAuth 2.0")
        XCTAssertEqual(item?.lastError, "需要完成 OAuth 授权")
        XCTAssertEqual(item?.connectedTools.count, 1)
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

    func testApprovalExpiryUsesInjectedClock() {
        let approval = AsyncParkedApprovalInfo(
            toolName: "mcp__gmail__send",
            riskReason: "外部邮件发送",
            egressPreview: "To: partner@example.com",
            createdAt: 90,
            expiresAt: 100,
            allowRemember: false
        )
        let beforeExpiry = Date(timeIntervalSince1970: 99)
        let atExpiry = Date(timeIntervalSince1970: 100)

        XCTAssertFalse(approval.isExpired(at: beforeExpiry))
        XCTAssertEqual(approval.remainingSeconds(at: beforeExpiry), 1)
        XCTAssertEqual(approval.remainingLabel(at: beforeExpiry), "剩余 1 分钟")
        XCTAssertTrue(approval.isExpired(at: atExpiry))
        XCTAssertEqual(approval.remainingSeconds(at: atExpiry), 0)
        XCTAssertEqual(approval.remainingLabel(at: atExpiry), "已超时")
    }

    func testParseTriggerRecipeItemAndAllowSendersInput() {
        let raw: [String: Any] = [
            "recipe_id": "vip_email_reply_draft",
            "title": "VIP 邮件自动起草回复",
            "description": "仅针对白名单发件人起草回复",
            "category": "communication",
            "connector_id": "email_gmail",
            "event_type": "email.received",
            "action_kind": "worker_task",
            "trust_tier": "untrusted_external",
            "required_params": ["allow_senders"],
            "optional_params": ["contains_any", "worker_slug"],
            "installed": false,
            "enabled": false,
        ]
        let recipe = TriggerRecipeItem.parse(raw)
        XCTAssertNotNil(recipe)
        XCTAssertEqual(recipe?.recipeId, "vip_email_reply_draft")
        XCTAssertEqual(recipe?.requiresAllowSenders, true)
        XCTAssertEqual(recipe?.trustTierBadge, "T3 · 外部不可信")
        XCTAssertEqual(recipe?.actionLabel, "受限 Worker")
        XCTAssertEqual(recipe?.statusLabel, "未启用")

        let parsed = TriggerRecipeItem.parseAllowSendersInput(" @vip.com, ceo@partner.io；\n  billing@vendor.com ")
        XCTAssertEqual(parsed, ["@vip.com", "ceo@partner.io", "billing@vendor.com"])
        XCTAssertEqual(TriggerRecipeItem.parseAllowSendersInput("  , ； \n "), [])
    }
}
