import XCTest
@testable import QimingxingUI

final class WorkspaceWikiTests: XCTestCase {
    func testKnowledgeFiltersAndKinds() {
        XCTAssertEqual(
            WorkspaceFilter.primarySidebarSpaces,
            [.today, .docs, .sheets, .conversations, .artifacts]
        )
        XCTAssertEqual(WorkspaceFilter.journal.primarySpace, .docs)
        XCTAssertEqual(WorkspaceFilter.topics.primarySpace, .docs)
        XCTAssertEqual(WorkspaceFilter.tasks.primarySpace, .conversations)
        XCTAssertEqual(WorkspaceFilter.sources.primarySpace, .artifacts)
        XCTAssertEqual(
            WorkspaceFilter.userWorkspaceFilters,
            [.docs, .sheets, .artifacts]
        )
        XCTAssertEqual(
            WorkspaceFilter.aiActivityFilters,
            [.today, .conversations, .tasks]
        )
        XCTAssertEqual(
            WorkspaceFilter.knowledgeFilters,
            [.journal, .topics, .sources]
        )
        XCTAssertTrue(WorkspaceFilter.docs.isDocumentBacked)
        XCTAssertFalse(WorkspaceFilter.docs.isKnowledge)
        XCTAssertFalse(WorkspaceFilter.sheets.isPlaceholder)
        XCTAssertTrue(WorkspaceFilter.journal.isKnowledge)
        XCTAssertTrue(WorkspaceFilter.topics.isKnowledge)
        XCTAssertTrue(WorkspaceFilter.sources.isKnowledge)
        XCTAssertFalse(WorkspaceFilter.tasks.isKnowledge)
        XCTAssertEqual(WorkspaceFilter.docs.wikiKind, "doc")
        XCTAssertEqual(WorkspaceFilter.journal.wikiKind, "journal")
        XCTAssertEqual(WorkspaceFilter.topics.wikiKind, "topic")
        XCTAssertEqual(WorkspaceFilter.sources.wikiKind, "source")
    }

    func testFileOriginTagsDistinguishUserAndAI() {
        let userDoc = WikiPageSummary(
            path: "docs/plan.md",
            title: "季度规划",
            kind: "doc",
            origin: "user",
            summary: "",
            tags: [],
            updatedAt: Date(timeIntervalSince1970: 0),
            isPrivate: false,
            linkCount: 0
        )
        XCTAssertEqual(userDoc.originLabel, "人工创建")
        XCTAssertFalse(userDoc.isAIOrigin)

        let aiDoc = WikiPageSummary(
            path: "docs/summary.md",
            title: "调研总结",
            kind: "doc",
            origin: "ai",
            summary: "",
            tags: [],
            updatedAt: Date(timeIntervalSince1970: 0),
            isPrivate: false,
            linkCount: 0
        )
        XCTAssertEqual(aiDoc.originLabel, "AI 产出")
        XCTAssertTrue(aiDoc.isAIOrigin)

        let aiArtifact = WorkspaceItem(
            id: "art_1",
            kind: .artifact,
            title: "report.pdf",
            prompt: "",
            body: "",
            status: "ready",
            progress: 100,
            path: "/tmp/report.pdf",
            createdAt: Date(timeIntervalSince1970: 0),
            updatedAt: Date(timeIntervalSince1970: 0)
        )
        XCTAssertEqual(aiArtifact.originLabel, "AI 产出")
        XCTAssertTrue(aiArtifact.isAIOrigin)
    }

    func testWikiPageSummaryAndNeighborIdentity() {
        let page = WikiPageSummary(
            path: "topics/invoice.md",
            title: "发票核对",
            kind: "topic",
            summary: "核对流程",
            tags: ["finance"],
            updatedAt: Date(timeIntervalSince1970: 0),
            isPrivate: false,
            linkCount: 2
        )
        XCTAssertEqual(page.id, "topics/invoice.md")
        let neighbor = WikiNeighborItem(
            path: "sources/2026/12/src_a.md",
            relation: "derived_from",
            weight: 1
        )
        XCTAssertEqual(neighbor.id, "sources/2026/12/src_a.md|derived_from")
        XCTAssertEqual(neighbor.displayLabel, "src_a")
        XCTAssertFalse(neighbor.isSkill)
    }

    func testWikiNeighborSkillMetadataAndReadableLabels() {
        let skill = WikiNeighborItem(
            path: "skill:skill_invoice",
            relation: "avoids_pitfall",
            weight: 1,
            title: "发票金额核对",
            summary: "含税/未税两列并存时",
            antiPatterns: ["不要直接相加未税金额"],
            packTags: ["doc_office"]
        )
        XCTAssertTrue(skill.isSkill)
        XCTAssertEqual(skill.displayLabel, "发票金额核对")
        XCTAssertEqual(skill.antiPatterns.count, 1)

        let topic = WikiNeighborItem(
            path: "topics/billing-sop.md",
            relation: "mentions",
            weight: 1
        )
        XCTAssertEqual(topic.displayLabel, "billing-sop")
        XCTAssertEqual(topic.title, "")
    }

    func testKnowledgeSectionAddedToSettings() {
        XCTAssertEqual(SettingsSection.knowledge.title, "知识与后台")
        XCTAssertEqual(SettingsSection.knowledge.iconName, "books.vertical")
        XCTAssertTrue(SettingsSection.allCases.contains(.knowledge))
        XCTAssertEqual(
            SettingsSection.primaryPreferenceTabs,
            [.general, .routing, .shortcuts, .voicePrivacy, .knowledge]
        )
        XCTAssertEqual(SettingsSection.skills.primaryPreferenceTab, .knowledge)
        XCTAssertEqual(SettingsSection.workerProfiles.primaryPreferenceTab, .knowledge)
        XCTAssertEqual(SettingsSection.browser.primaryPreferenceTab, .knowledge)
        XCTAssertEqual(SettingsSection.mcp.primaryPreferenceTab, .knowledge)
    }

    func testWikiTagSelectionDropsWhenResultsLoseTheTag() {
        let pages = [
            WikiPageSummary(
                path: "topics/a.md",
                title: "A",
                kind: "topic",
                summary: "",
                tags: ["finance", "sop"],
                updatedAt: Date(timeIntervalSince1970: 0),
                isPrivate: false,
                linkCount: 0
            )
        ]
        XCTAssertEqual(reconciledWikiTag("finance", pages: pages), "finance")
        XCTAssertEqual(reconciledWikiTag("worker", pages: pages), "")
        XCTAssertEqual(reconciledWikiTag("", pages: pages), "")
        XCTAssertEqual(reconciledWikiTag("finance", pages: []), "")
    }

    func testWorkspaceItemDecodesLegacyJSONWithoutWikiFields() throws {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        let item = WorkspaceItem(
            id: "task_1",
            kind: .task,
            title: "任务",
            prompt: "",
            body: "完成",
            status: "completed",
            progress: 100,
            path: "",
            createdAt: Date(timeIntervalSince1970: 1),
            updatedAt: Date(timeIntervalSince1970: 2)
        )
        let data = try encoder.encode(item)
        var object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: data) as? [String: Any]
        )
        object.removeValue(forKey: "wikiTopicPath")
        object.removeValue(forKey: "wikiTopicTitle")
        let legacy = try JSONSerialization.data(withJSONObject: object)
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        let decoded = try decoder.decode(WorkspaceItem.self, from: legacy)
        XCTAssertNil(decoded.wikiTopicPath)
        XCTAssertNil(decoded.wikiTopicTitle)
    }

    func testBackgroundTaskWikiFieldsDefaultEmpty() {
        let item = BackgroundTaskItem(
            taskId: "t",
            title: "t",
            status: "completed",
            progressPct: 100,
            currentStep: "",
            resultSummary: "",
            artifactPath: "",
            errorMessage: ""
        )
        XCTAssertEqual(item.wikiTopicPath, "")
        XCTAssertEqual(item.wikiTopicTitle, "")
    }

    func testDiagnosticsExporterRedactsSecrets() {
        let raw = "Bearer abcdefgh12345678 sk-secret99887766 AIzaSyD-1234567890abcdef123456 api_key=topsecret"
        let redacted = DiagnosticsExporter.redactSecrets(raw)
        XCTAssertFalse(redacted.contains("abcdefgh12345678"))
        XCTAssertFalse(redacted.contains("sk-secret99887766"))
        XCTAssertFalse(redacted.contains("AIzaSyD"))
        XCTAssertFalse(redacted.contains("topsecret"))

        let structured = DiagnosticsExporter.redactSecrets(
            #"{"api_key": "json-secret", "access_token": "token-secret"}"#
                + "\napi-key: 'yaml-secret'"
                + "\nhttps://example.test/?api_key=query-secret&limit=10"
        )
        XCTAssertFalse(structured.contains("json-secret"))
        XCTAssertFalse(structured.contains("token-secret"))
        XCTAssertFalse(structured.contains("yaml-secret"))
        XCTAssertFalse(structured.contains("query-secret"))
        XCTAssertTrue(structured.contains("limit=10"))
        XCTAssertEqual(structured.components(separatedBy: "***REDACTED***").count - 1, 4)

        let report = DiagnosticsExporter.buildReport(
            appVersion: "2.0.0",
            connectionStatus: "connected",
            sensesConnected: true,
            activeProfileLabel: "阶跃星辰 Step Plan · step-router-v1",
            privacyMode: "meta_only",
            appearanceMode: "深色",
            permissions: [("辅助功能", true)],
            logsDirectory: URL(fileURLWithPath: "/nonexistent-qmx-logs")
        )
        XCTAssertTrue(report.contains("v2.0.0"))
        XCTAssertTrue(report.contains("阶跃星辰 Step Plan · step-router-v1"))
        XCTAssertTrue(report.contains("辅助功能: 已授权"))
    }
}
