import XCTest
@testable import QimingxingUI

@MainActor
final class TurnExportAndTaskStatusTests: XCTestCase {
    // MARK: - A3: TurnExportFormatter

    private func makeCard(
        id: String = "c1",
        type: String = "markdown",
        title: String = "",
        markdown: String = "",
        html: String = ""
    ) -> OutputCardItem {
        OutputCardItem(
            cardId: id,
            cardType: type,
            title: title,
            contentMarkdown: markdown,
            actions: [],
            catalogId: type == "interactive_html" ? "qmx.interactive_html" : "",
            surfaceVersion: 1,
            htmlContent: html,
            heightHint: 240,
            dataModelJSON: ""
        )
    }

    func testPluginsSlashCommandExportPreservesCardTableAndSystemOrigin() {
        let tableCard = makeCard(
            id: "c_plugins",
            type: "plugin_list",
            title: "已安装插件",
            markdown: """
            | 插件 | 版本 | 状态 |
            | --- | --- | --- |
            | dsh_fs_search | 0.1.0 | active |
            """
        )
        let exported = TurnExportFormatter.format(
            prompt: "/plugins",
            body: "已安装 1 个插件。",
            cards: [tableCard],
            sources: []
        )
        XCTAssertEqual(exported.origin, "system")
        XCTAssertEqual(exported.title, "/plugins")
        XCTAssertFalse(exported.hasDynamicFallbackNotice)
        XCTAssertTrue(exported.plainCopyText.contains("已安装 1 个插件。"))
        XCTAssertTrue(exported.plainCopyText.contains("## 已安装插件"))
        XCTAssertTrue(exported.plainCopyText.contains("dsh_fs_search"))
        XCTAssertTrue(exported.plainCopyText.contains("0.1.0"))
        XCTAssertTrue(exported.plainCopyText.contains("active"))
        XCTAssertTrue(exported.markdown.hasPrefix("# /plugins\n\n"))
        XCTAssertTrue(exported.markdown.contains("| dsh_fs_search | 0.1.0 | active |"))
    }

    func testPureTextCardOnlyMixedAndDeduplication() {
        // Pure text
        let pure = TurnExportFormatter.format(
            prompt: "总结本周进展",
            body: "本周完成了两项核心修复。",
            cards: [],
            sources: []
        )
        XCTAssertEqual(pure.origin, "ai")
        XCTAssertEqual(pure.plainCopyText, "本周完成了两项核心修复。")

        // Card-only
        let cardOnly = TurnExportFormatter.format(
            prompt: "",
            body: "",
            cards: [makeCard(title: "核对清单", markdown: "- 项目 A\n- 项目 B")],
            sources: []
        )
        XCTAssertEqual(cardOnly.title, "核对清单")
        XCTAssertTrue(cardOnly.plainCopyText.contains("## 核对清单"))
        XCTAssertTrue(cardOnly.plainCopyText.contains("- 项目 A"))

        // Mixed + deduplication + sources in original order
        let dupCard = makeCard(id: "c1", title: "", markdown: "本周完成了两项核心修复。")
        let extraCard = makeCard(id: "c2", title: "数据明细", markdown: "| 项目 | 金额 |\n| --- | --- |\n| 甲 | 12000 |")
        let sources = [
            SourceItem(title: "官方文档", url: "https://example.test/doc"),
            SourceItem(title: "重复来源", url: "https://example.test/doc"),
        ]
        let mixed = TurnExportFormatter.format(
            prompt: "输出明细",
            body: "本周完成了两项核心修复。",
            cards: [dupCard, extraCard],
            sources: sources
        )
        let bodyRange = try! XCTUnwrap(mixed.plainCopyText.range(of: "本周完成了两项核心修复。"))
        let cardRange = try! XCTUnwrap(mixed.plainCopyText.range(of: "## 数据明细"))
        let srcRange = try! XCTUnwrap(mixed.plainCopyText.range(of: "## 参考来源"))
        XCTAssertLessThan(bodyRange.lowerBound, cardRange.lowerBound)
        XCTAssertLessThan(cardRange.lowerBound, srcRange.lowerBound)
        // Duplicate card must not appear twice
        let occurrences = mixed.plainCopyText.components(separatedBy: "本周完成了两项核心修复。").count - 1
        XCTAssertEqual(occurrences, 1)
        // Duplicate source URL must appear once
        let urlOccurrences = mixed.plainCopyText.components(separatedBy: "https://example.test/doc").count - 1
        XCTAssertEqual(urlOccurrences, 1)
    }

    func testInteractiveHTMLCardProducesStaticSnapshotAndExplicitNotice() {
        let withSnapshot = makeCard(
            id: "c_html_1",
            type: "interactive_html",
            title: "交互图表",
            markdown: "核心指标：98%",
            html: "<div><button>Refresh</button></div>"
        )
        let res1 = TurnExportFormatter.format(prompt: "画图", body: "", cards: [withSnapshot], sources: [])
        XCTAssertTrue(res1.hasDynamicFallbackNotice)
        XCTAssertTrue(res1.plainCopyText.contains("核心指标：98%"))
        XCTAssertTrue(res1.plainCopyText.contains("静态快照"))

        let unconvertible = makeCard(
            id: "c_html_2",
            type: "interactive_html",
            title: "纯脚本画布",
            markdown: "",
            html: "<script>render()</script><canvas></canvas>"
        )
        let res2 = TurnExportFormatter.format(prompt: "画图", body: "", cards: [unconvertible], sources: [])
        XCTAssertTrue(res2.hasDynamicFallbackNotice)
        XCTAssertTrue(res2.plainCopyText.contains("无法直接转为纯 Markdown"))
    }

    func testSystemOriginLabelOnWikiModels() {
        let summary = WikiPageSummary(
            path: "docs/plugins.md",
            title: "/plugins",
            kind: "doc",
            origin: "system",
            summary: "",
            tags: [],
            updatedAt: Date(),
            isPrivate: false,
            linkCount: 0
        )
        XCTAssertEqual(summary.originLabel, "系统命令")
        XCTAssertFalse(summary.isAIOrigin)
    }

    // MARK: - A4: TaskDeliveryAssessment

    private func makeTask(
        status: String,
        body: String = "",
        path: String = "",
        verificationStatus: String? = nil,
        verificationIssues: [String]? = nil,
        blockReason: String? = nil
    ) -> WorkspaceItem {
        WorkspaceItem(
            id: "task_demo",
            kind: .task,
            title: "季度周报生成",
            prompt: "",
            body: body,
            status: status,
            progress: status == "completed" ? 100 : 80,
            path: path,
            createdAt: Date(),
            updatedAt: Date(),
            blockReason: blockReason,
            verificationStatus: verificationStatus,
            verificationIssues: verificationIssues
        )
    }

    func testTaskDeliveryAssessmentDistinguishesFourStatesAndDraftCopyGuardrail() {
        // 1. Verified success
        let passed = makeTask(status: "completed", body: "正式周报正文", path: "/tmp/report.md", verificationStatus: "passed")
        let aPassed = TaskDeliveryAssessment.assess(passed, deliverableCount: 1)
        XCTAssertEqual(aPassed.category, .verifiedSuccess)
        XCTAssertFalse(aPassed.isDraft)
        XCTAssertEqual(aPassed.statusLabel, "已完成")
        XCTAssertEqual(aPassed.deliverablesTitle, "交付文件")
        XCTAssertEqual(TaskDeliveryAssessment.copyableConclusionText(for: passed, deliverableCount: 1), "正式周报正文")

        // 2. Verification failed (even if status == completed) with files
        let verFailed = makeTask(
            status: "completed",
            body: "初版周报正文",
            path: "/tmp/draft.md",
            verificationStatus: "failed",
            verificationIssues: ["缺少 Q4 预算对比表"]
        )
        let aVerFailed = TaskDeliveryAssessment.assess(verFailed, deliverableCount: 1)
        XCTAssertEqual(aVerFailed.category, .verificationFailed)
        XCTAssertTrue(aVerFailed.isDraft)
        XCTAssertEqual(aVerFailed.statusLabel, "草稿 · 验收未通过")
        XCTAssertEqual(aVerFailed.deliverablesTitle, "草稿文件（验收未通过）")
        XCTAssertEqual(aVerFailed.failureReasons, ["缺少 Q4 预算对比表"])
        let copiedDraft = TaskDeliveryAssessment.copyableConclusionText(for: verFailed, deliverableCount: 1)
        XCTAssertTrue(copiedDraft.contains("草稿警示"))
        XCTAssertTrue(copiedDraft.contains("缺少 Q4 预算对比表"))
        XCTAssertTrue(copiedDraft.contains("初版周报正文"))

        let retry = TaskDeliveryAssessment.retryPrompt(for: verFailed, deliverableCount: 1)
        XCTAssertTrue(retry.contains("/tmp/draft.md"))
        XCTAssertTrue(retry.contains("不要重复执行已完成的外部写入操作"))

        // 3. Failed without files and without explicit reason -> honest disclosure
        let failedNoFiles = makeTask(status: "failed", body: "", path: "")
        let aFailedNoFiles = TaskDeliveryAssessment.assess(failedNoFiles, deliverableCount: 0)
        XCTAssertEqual(aFailedNoFiles.category, .failed)
        XCTAssertTrue(aFailedNoFiles.isDraft)
        XCTAssertEqual(aFailedNoFiles.statusLabel, "执行失败")
        XCTAssertTrue(aFailedNoFiles.failureReasons.first?.contains("未记录明确失败原因") == true)
        XCTAssertTrue(aFailedNoFiles.usablePartsSummary.contains("未生成可用正文或落盘文件"))

        // 4. User cancelled
        let cancelled = makeTask(status: "cancelled", body: "半成品", path: "")
        let aCancelled = TaskDeliveryAssessment.assess(cancelled, deliverableCount: 0)
        XCTAssertEqual(aCancelled.category, .cancelled)
        XCTAssertTrue(aCancelled.isDraft)
        XCTAssertEqual(aCancelled.shortBadgeLabel, "已取消")
        XCTAssertTrue(TaskDeliveryAssessment.copyableConclusionText(for: cancelled).contains("草稿警示"))
    }
}
