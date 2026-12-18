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

    func testAsyncParkedApprovalParsesApprovalIdAndRecoveryFallback() {
        let now = Date().timeIntervalSince1970
        let pendingRaw: [String: Any] = [
            "approval_id": "apv_round_001",
            "tool_name": "doc_generate",
            "risk_reason": "写入本地文档",
            "egress_preview": "path: /tmp/first.md",
            "created_at": now,
            "expires_at": now + 600,
        ]
        let pending = AsyncParkedApprovalInfo.parse(pendingRaw)
        XCTAssertEqual(pending?.approvalId, "apv_round_001")
        XCTAssertEqual(pending?.allowRemember, false)

        // Fallback to top-level task approval_id when pending_approval omits it
        let legacyPendingRaw: [String: Any] = [
            "tool_name": "doc_generate",
            "risk_reason": "写入本地文档",
            "created_at": now,
            "expires_at": now + 600,
        ]
        let withTaskId = AsyncParkedApprovalInfo.parse(legacyPendingRaw, taskApprovalId: "apv_top_002")
        XCTAssertEqual(withTaskId?.approvalId, "apv_top_002")

        // Recovery approval (no pending_approval, no TTL expiry)
        let recoveryRaw: [String: Any] = [
            "approval_id": "apv_rec_003",
            "reason": "checkpoint_has_side_effect",
            "created_at": now,
        ]
        let recovered = AsyncParkedApprovalInfo.parse(nil, recoveryFallback: recoveryRaw)
        XCTAssertNotNil(recovered)
        XCTAssertEqual(recovered?.approvalId, "apv_rec_003")
        XCTAssertEqual(recovered?.allowRemember, false)
        XCTAssertEqual(recovered?.isExpired(at: Date(timeIntervalSince1970: now + 99999)), false)
        XCTAssertEqual(recovered?.remainingLabel(at: Date(timeIntervalSince1970: now + 10)), "待确认")
    }

    func testBuildAsyncTaskApprovalRequestSerializesStrictApprovalId() throws {
        let reqApprove = try XCTUnwrap(
            BrainClient.buildAsyncTaskApprovalRequest(
                apiBase: "http://127.0.0.1:8765",
                taskId: "bg_123",
                approved: true,
                approvalId: "apv_round_2"
            )
        )
        XCTAssertEqual(reqApprove.httpMethod, "POST")
        XCTAssertEqual(reqApprove.url?.absoluteString, "http://127.0.0.1:8765/api/tasks/bg_123/approval")
        let approveObj = try XCTUnwrap(
            JSONSerialization.jsonObject(with: try XCTUnwrap(reqApprove.httpBody)) as? [String: Any]
        )
        XCTAssertEqual(approveObj["approved"] as? Bool, true)
        XCTAssertEqual(approveObj["approval_id"] as? String, "apv_round_2")

        let reqReject = try XCTUnwrap(
            BrainClient.buildAsyncTaskApprovalRequest(
                apiBase: "http://127.0.0.1:8765",
                taskId: "bg_123",
                approved: false,
                approvalId: "apv_round_1"
            )
        )
        let rejectObj = try XCTUnwrap(
            JSONSerialization.jsonObject(with: try XCTUnwrap(reqReject.httpBody)) as? [String: Any]
        )
        XCTAssertEqual(rejectObj["approved"] as? Bool, false)
        XCTAssertEqual(rejectObj["approval_id"] as? String, "apv_round_1")

        // Explicit blank approvalId is rejected rather than silently stripped
        XCTAssertNil(
            BrainClient.buildAsyncTaskApprovalRequest(
                apiBase: "http://127.0.0.1:8765",
                taskId: "bg_123",
                approved: true,
                approvalId: "   "
            )
        )
    }

    func testStaleApprovalCardSubmitsCapturedRoundIdNotLatestTaskRound() throws {
        let now = Date(timeIntervalSince1970: 1000)
        let staleCardApproval = AsyncParkedApprovalInfo(
            approvalId: "apv_first_round",
            toolName: "doc_generate",
            riskReason: "写 first.md",
            egressPreview: "first.md",
            createdAt: 900,
            expiresAt: 2000,
            allowRemember: false
        )
        // Even if the task has moved on to a newer round, preparing submission from the stale card
        // must bind strictly to the card's captured approvalId ("apv_first_round") for both approve & reject.
        for approved in [true, false] {
            let prepared = TodayAsyncApprovalCard.prepareSubmission(
                taskId: "bg_same",
                approved: approved,
                approval: staleCardApproval,
                now: now
            )
            XCTAssertTrue(prepared.ok)
            XCTAssertEqual(prepared.approvalId, "apv_first_round")

            let req = try XCTUnwrap(
                BrainClient.buildAsyncTaskApprovalRequest(
                    apiBase: "http://127.0.0.1:8765",
                    taskId: prepared.taskId,
                    approved: prepared.approved,
                    approvalId: prepared.approvalId
                )
            )
            let body = try XCTUnwrap(
                JSONSerialization.jsonObject(with: try XCTUnwrap(req.httpBody)) as? [String: Any]
            )
            XCTAssertEqual(body["approved"] as? Bool, approved)
            XCTAssertEqual(body["approval_id"] as? String, "apv_first_round")
        }
    }
}
