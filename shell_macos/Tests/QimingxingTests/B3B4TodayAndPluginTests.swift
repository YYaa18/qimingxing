import Foundation
import XCTest
@testable import QimingxingUI

@MainActor
final class B3B4TodayAndPluginTests: XCTestCase {
    func testTodayDeskSnapshotDeduplicatesAndSeparatesParkedRunningDeliverablesAndFailures() {
        let now = Date()
        let parkedSummary = BackgroundTaskItem(
            taskId: "task-approve",
            title: "待确认的导出",
            status: "waiting_approval",
            progressPct: 40,
            currentStep: "等待用户确认写入",
            resultSummary: "",
            artifactPath: "",
            errorMessage: ""
        )

        let items: [WorkspaceItem] = [
            // Same task appears with both "task:task-approve" and "task-approve"; must deduplicate
            WorkspaceItem(
                id: "task-approve",
                kind: .task,
                title: "待确认的导出（旧）",
                prompt: "",
                body: "",
                status: "running",
                progress: 20,
                path: "",
                createdAt: now.addingTimeInterval(-60),
                updatedAt: now.addingTimeInterval(-60)
            ),
            WorkspaceItem(
                id: "task:task-approve",
                kind: .task,
                title: "待确认的导出",
                prompt: "",
                body: "",
                status: "waiting_approval",
                progress: 40,
                path: "",
                createdAt: now,
                updatedAt: now
            ),
            // Active running task (duplicated with and without prefix)
            WorkspaceItem(
                id: "task:task-run",
                kind: .task,
                title: "周报整理",
                prompt: "",
                body: "分析中",
                status: "running",
                progress: 55,
                path: "",
                createdAt: now,
                updatedAt: now
            ),
            WorkspaceItem(
                id: "task-run",
                kind: .task,
                title: "周报整理",
                prompt: "",
                body: "旧进度",
                status: "running",
                progress: 10,
                path: "",
                createdAt: now.addingTimeInterval(-30),
                updatedAt: now.addingTimeInterval(-30)
            ),
            // Verified completed deliverable
            WorkspaceItem(
                id: "task:task-ok",
                kind: .task,
                title: "季度总结",
                prompt: "",
                body: "已完成",
                status: "completed",
                progress: 100,
                path: "",
                createdAt: now.addingTimeInterval(-10),
                updatedAt: now.addingTimeInterval(-10),
                verificationStatus: "passed"
            ),
            // Failed verification draft & failed task -> demoted
            WorkspaceItem(
                id: "task:task-draft-fail",
                kind: .task,
                title: "未通过验收的草稿",
                prompt: "",
                body: "草稿",
                status: "completed",
                progress: 100,
                path: "",
                createdAt: now.addingTimeInterval(-20),
                updatedAt: now.addingTimeInterval(-20),
                verificationStatus: "failed",
                verificationIssues: ["缺少数据来源"]
            ),
            WorkspaceItem(
                id: "task:task-failed",
                kind: .task,
                title: "网络超时任务",
                prompt: "",
                body: "失败",
                status: "failed",
                progress: 0,
                path: "",
                createdAt: now.addingTimeInterval(-40),
                updatedAt: now.addingTimeInterval(-40)
            ),
            WorkspaceItem(
                id: "task:task-cancelled",
                kind: .task,
                title: "已取消任务",
                prompt: "",
                body: "",
                status: "cancelled",
                progress: 0,
                path: "",
                createdAt: now.addingTimeInterval(-50),
                updatedAt: now.addingTimeInterval(-50)
            ),
        ]

        let snapshot = TodayDeskSnapshot.build(items: items, parkedApprovals: [parkedSummary])

        // Parked approval task must NOT leak into running or demoted sections.
        XCTAssertEqual(snapshot.parkedApprovalTaskIds, ["task-approve"])
        XCTAssertEqual(snapshot.runningTasks.map(TodayDeskSnapshot.canonicalTaskKey), ["task-run"])
        XCTAssertEqual(snapshot.recentDeliverableTasks.map(TodayDeskSnapshot.canonicalTaskKey), ["task-ok"])
        XCTAssertEqual(
            snapshot.demotedHistoryTasks.map(TodayDeskSnapshot.canonicalTaskKey),
            ["task-draft-fail", "task-failed", "task-cancelled"]
        )
        XCTAssertEqual(snapshot.failedOrDraftHistoryCount, 2)
    }

    func testPluginListItemScopeDirectoryDetectionAndUsageExample() {
        let schemaJSON: [String: Any] = [
            "type": "object",
            "properties": [
                "search_dir": [
                    "type": "string",
                    "title": "搜索目录",
                    "description": "允许搜索的本地目录路径",
                ],
                "max_results": [
                    "type": "integer",
                    "title": "最大条数",
                ],
            ],
            "required": ["search_dir"],
        ]
        let schema = PluginConfigSchema(json: schemaJSON)

        let unconfigured = PluginListItem(
            pluginId: "file-search",
            name: "file-search",
            title: "本地文件搜索",
            summary: "在授权目录内快速检索文件与正文",
            version: "1.0.0",
            generation: "g1",
            generationHash: "abcdef1234567890",
            previousDigest: nil,
            trustTier: "sandboxed",
            status: "active",
            enabled: true,
            config: [:],
            configSchema: schema,
            configEpoch: 1,
            revision: 1,
            permissions: [:],
            owner: "alice",
            hostVersion: "2.4.0",
            error: "",
            cards: []
        )

        XCTAssertEqual(unconfigured.primaryDirectoryField?.name, "search_dir")
        XCTAssertTrue(unconfigured.needsDirectoryConfiguration)
        XCTAssertTrue(unconfigured.accessibleScopeSummary.contains("尚未授权访问目录"))

        let configured = PluginListItem(
            pluginId: "file-search",
            name: "file-search",
            title: "本地文件搜索",
            summary: "在授权目录内快速检索文件与正文",
            version: "1.0.0",
            generation: "g1",
            generationHash: "abcdef1234567890",
            previousDigest: nil,
            trustTier: "sandboxed",
            status: "active",
            enabled: true,
            config: ["search_dir": .string("/tmp/qmx-demo")],
            configSchema: schema,
            configEpoch: 2,
            revision: 2,
            permissions: [:],
            owner: "alice",
            hostVersion: "2.4.0",
            error: "",
            cards: []
        )

        XCTAssertFalse(configured.needsDirectoryConfiguration)
        XCTAssertTrue(configured.accessibleScopeSummary.contains("/tmp/qmx-demo"))

        let commands = [
            PluginCommandItem(
                name: "find-files",
                description: "搜索授权目录",
                inputHint: "关键词",
                risk: "safe",
                pluginId: "file-search",
                core: false
            ),
        ]
        let example = configured.usageExample(commands: commands)
        XCTAssertEqual(example?.display, "/find-files 关键词")
        XCTAssertEqual(example?.prefill, "/find-files ")
    }

    func testOnboardingActionPlanDifferentiatesUnconfiguredAndConfiguredStates() {
        let unconfigured = OnboardingActionPlan.resolve(profiles: [], activeProfile: "", keySaved: false)
        XCTAssertFalse(unconfigured.hasConfiguredModel)
        XCTAssertTrue(unconfigured.canSkipSetup)
        XCTAssertTrue(unconfigured.topRightActionTitle.contains("跳过"))
        XCTAssertTrue(unconfigured.statusBadgeText.contains("未配置模型"))

        let profile = ProfileMeta(name: "deepseek", label: "DeepSeek", provider: "deepseek", model: "deepseek-chat", supportsVision: false)
        let configured = OnboardingActionPlan.resolve(profiles: [profile], activeProfile: "deepseek", keySaved: false)
        XCTAssertTrue(configured.hasConfiguredModel)
        XCTAssertFalse(configured.canSkipSetup)
        XCTAssertEqual(configured.primaryActionTitle, "继续上次工作")
        XCTAssertTrue(configured.statusBadgeText.contains("真实处理"))
    }

    func testTaskPresentationFormatterShortensLongPromptAndPreservesExpandableRequest() {
        let longPrompt = "请帮我把第四季度三个部门的费用明细汇总成一份管理层周报并核对是否存在重复小计与异常波动情况"
        let item = WorkspaceItem(
            id: "task:t-long",
            kind: .task,
            title: longPrompt,
            prompt: longPrompt,
            body: "汇总正文",
            status: "failed",
            progress: 100,
            path: "",
            createdAt: Date(),
            updatedAt: Date()
        )
        let short = TaskPresentationFormatter.shortResultTitle(for: item)
        XCTAssertFalse(short.hasPrefix("请帮我"))
        XCTAssertTrue(short.hasSuffix("…"))
        XCTAssertLessThanOrEqual(short.count, 29)
        XCTAssertEqual(TaskPresentationFormatter.expandableOriginalRequest(for: item), longPrompt)
    }

    func testA3DeduplicatesIdenticalTableAcrossBodyAndTitledCardAndPreservesPrefixURLSources() {
        let table = "| 项目 | 金额 |\n| --- | --- |\n| 甲 | 12,000 |"
        let card = OutputCardItem(
            cardId: "c-dup",
            cardType: "markdown",
            title: "月报明细",
            contentMarkdown: table,
            actions: []
        )
        let doc = TurnExportFormatter.format(
            prompt: "整理月报",
            body: "摘要\n\n\(table)\n\n详情见 /file/10",
            cards: [card],
            sources: [
                SourceItem(title: "来源一", url: "/file/1"),
                SourceItem(title: "来源十", url: "/file/10"),
            ]
        )
        // Table row must appear exactly once, not twice.
        let occurrences = doc.markdown.components(separatedBy: "| 甲 | 12,000 |").count - 1
        XCTAssertEqual(occurrences, 1)
        // `/file/1` must NOT be swallowed by `/file/10`.
        XCTAssertTrue(doc.markdown.contains("(/file/1)"))
        XCTAssertFalse(doc.markdown.contains("(/file/10)"))
    }

    func testA3BareTableDedupDoesNotSwallowFencedExamplesOrDistinctNamedResults() {
        let table = "| 项目 | 金额 |\n| --- | --- |\n| 甲 | 12,000 |"
        let monthly = OutputCardItem(cardId: "month", cardType: "markdown", title: "月报明细", contentMarkdown: table, actions: [])
        let yearly = OutputCardItem(cardId: "year", cardType: "markdown", title: "年报明细", contentMarkdown: table, actions: [])

        let example = TurnExportFormatter.format(
            prompt: "整理月报",
            body: "示例代码\n\n~~~markdown\n\n\(table)\n\n~~~",
            cards: [monthly],
            sources: []
        )
        XCTAssertTrue(example.markdown.contains("## 月报明细"))
        XCTAssertEqual(example.markdown.components(separatedBy: "| 甲 | 12,000 |").count - 1, 2)

        let distinct = TurnExportFormatter.format(
            prompt: "对比",
            body: table,
            cards: [monthly, yearly],
            sources: []
        )
        XCTAssertTrue(distinct.markdown.contains("## 月报明细"))
        XCTAssertTrue(distinct.markdown.contains("## 年报明细"))

        let amount = OutputCardItem(cardId: "amount", cardType: "markdown", title: "未付金额", contentMarkdown: "2000 元", actions: [])
        let prose = TurnExportFormatter.format(prompt: "汇总", body: "2000 元", cards: [amount], sources: [])
        XCTAssertTrue(prose.markdown.contains("## 未付金额"))
    }

    func testA4ExplicitPassedVerificationIsNotOverriddenByProseKeywords() {
        let item = WorkspaceItem(
            id: "task:t-passed",
            kind: .task,
            title: "复核报告",
            prompt: "",
            body: "上一版验收未通过，本次已全部修复。",
            status: "completed",
            progress: 100,
            path: "/tmp/report.md",
            createdAt: Date(),
            updatedAt: Date(),
            verificationStatus: "passed"
        )
        let assessment = TaskDeliveryAssessment.assess(item, deliverableCount: 1)
        XCTAssertEqual(assessment.category, .verifiedSuccess)
        XCTAssertFalse(assessment.isDraft)
    }

    func testB3StalledAndInterruptedTasksAreNotCountedAsRunning() {
        let now = Date()
        let items = [
            WorkspaceItem(id: "task:r1", kind: .task, title: "运行中", prompt: "", body: "", status: "running", progress: 40, path: "", createdAt: now, updatedAt: now),
            WorkspaceItem(id: "task:s1", kind: .task, title: "已停滞", prompt: "", body: "", status: "stalled", progress: 40, path: "", createdAt: now, updatedAt: now),
            WorkspaceItem(id: "task:i1", kind: .task, title: "已中断", prompt: "", body: "", status: "interrupted", progress: 40, path: "", createdAt: now, updatedAt: now),
            WorkspaceItem(id: "task:f1", kind: .task, title: "已失败", prompt: "", body: "", status: "failed", progress: 0, path: "", createdAt: now, updatedAt: now),
            WorkspaceItem(id: "task:c1", kind: .task, title: "已完成", prompt: "", body: "", status: "completed", progress: 100, path: "", createdAt: now, updatedAt: now, verificationStatus: "passed"),
        ]
        let snapshot = TodayDeskSnapshot.build(items: items, parkedApprovals: [])
        XCTAssertEqual(snapshot.runningTasks.map(TodayDeskSnapshot.canonicalTaskKey), ["r1"])
        XCTAssertEqual(snapshot.recentDeliverableTasks.map(TodayDeskSnapshot.canonicalTaskKey), ["c1"])
        XCTAssertEqual(Set(snapshot.demotedHistoryTasks.map(TodayDeskSnapshot.canonicalTaskKey)), ["s1", "i1", "f1"])
    }

    func testB4BackendPermissionKeysAndToolOnlyPluginTryOutExample() {
        let plugin = PluginListItem(
            pluginId: "dsh_fs_search",
            name: "dsh_fs_search",
            title: "本地文件搜索",
            summary: "在授权目录内检索文件",
            version: "0.1.1",
            generation: "g1",
            generationHash: "1234567890abcdef",
            previousDigest: nil,
            trustTier: "sandboxed",
            status: "active",
            enabled: true,
            config: [:],
            configSchema: PluginConfigSchema(json: [:]),
            configEpoch: 1,
            revision: 1,
            permissions: [
                "readable_paths": .array([.string("/tmp/read_dir")]),
                "writable_paths": .array([.string("/tmp/write_dir")]),
                "allow_network": .boolean(true),
                "allowed_domains": .array([.string("api.example.com")]),
            ],
            owner: "alice",
            hostVersion: "2.4.0",
            error: "",
            cards: [],
            contributesSummary: PluginContributesSummary(tools: 2)
        )
        let scope = plugin.accessibleScopeSummary
        XCTAssertTrue(scope.contains("/tmp/read_dir"), scope)
        XCTAssertTrue(scope.contains("/tmp/write_dir"), scope)
        XCTAssertTrue(scope.contains("api.example.com"), scope)
        XCTAssertFalse(scope.contains("未申请额外目录"))

        let example = plugin.usageExample(commands: [])
        XCTAssertNotNil(example)
        XCTAssertTrue(example?.prefill.contains("本地文件搜索") == true)
    }

    func testC2UploadingAttachmentsReportInProgressInsteadOfReady() {
        let state = QuickEntryInputState()
        state.uploadingNames = ["a.pdf", "b.pdf"]
        XCTAssertTrue(state.attachmentContextSummary.contains("正在上传 2 个"))
        XCTAssertFalse(state.attachmentContextSummary.contains("已附加"))
        XCTAssertEqual(state.attachmentButtonBadge, "正在上传 2 个")

        state.stagedAttachments = [StagedAttachment(artifactId: "1", filename: "ok.md", kind: "file")]
        state.uploadingNames = ["b.pdf"]
        XCTAssertTrue(state.attachmentContextSummary.contains("已就绪 1 个"))
        XCTAssertTrue(state.attachmentContextSummary.contains("正在上传 1 个"))
    }

    func testC3DriveFileDisambiguatorSurfacesShortestDistinguishingRegionSegment() {
        let shPath = "/tmp/qa/上海/2026-Q4-汇总-长目录/月报.xlsx"
        let hzPath = "/tmp/qa/杭州/2026-Q4-汇总-长目录/月报.xlsx"
        let hints = DriveFileDisambiguator.distinctPathHints(for: [
            (title: "月报", path: shPath),
            (title: "月报", path: hzPath),
        ])
        XCTAssertTrue(hints[shPath]?.contains("上海") == true)
        XCTAssertTrue(hints[hzPath]?.contains("杭州") == true)
    }

    func testA3PreservesDistinctAmountCardsRegionTablesAndCaseSensitivePaths() {
        // 1. "总金额 12000 元。" must NOT swallow card "未付金额" / "2000 元"
        let unpaidCard = OutputCardItem(
            cardId: "c-unpaid",
            cardType: "markdown",
            title: "未付金额",
            contentMarkdown: "2000 元",
            actions: []
        )
        let amountDoc = TurnExportFormatter.format(
            prompt: "汇总金额",
            body: "总金额 12000 元。",
            cards: [unpaidCard],
            sources: []
        )
        XCTAssertTrue(amountDoc.markdown.contains("未付金额"))
        XCTAssertTrue(amountDoc.markdown.contains("2000 元"))
        XCTAssertTrue(amountDoc.plainCopyText.contains("未付金额"))

        // 2. Two cards with distinct titles ("上海", "杭州") and identical tables must BOTH be kept
        let sameTable = "| 项目 | 金额 |\n| --- | --- |\n| 物料 | 5,000 |"
        let shCard = OutputCardItem(cardId: "sh", cardType: "markdown", title: "上海", contentMarkdown: sameTable, actions: [])
        let hzCard = OutputCardItem(cardId: "hz", cardType: "markdown", title: "杭州", contentMarkdown: sameTable, actions: [])
        let regionDoc = TurnExportFormatter.format(prompt: "区域对比", body: "", cards: [shCard, hzCard], sources: [])
        XCTAssertTrue(regionDoc.markdown.contains("## 上海"))
        XCTAssertTrue(regionDoc.markdown.contains("## 杭州"))

        // 3. Case-distinct source paths (/file/Qa vs /file/qa) must BOTH be preserved
        let caseDoc = TurnExportFormatter.format(
            prompt: "核对路径",
            body: "已完成核对",
            cards: [],
            sources: [
                SourceItem(title: "Qa", url: "/file/Qa"),
                SourceItem(title: "qa", url: "/file/qa"),
            ]
        )
        XCTAssertTrue(caseDoc.markdown.contains("(/file/Qa)"))
        XCTAssertTrue(caseDoc.markdown.contains("(/file/qa)"))

        // 4. Body "## 上海" table vs card "杭州" with identical table must BOTH be preserved
        let bodyRegionDoc = TurnExportFormatter.format(
            prompt: "上海与杭州明细",
            body: "## 上海\n\n\(sameTable)",
            cards: [hzCard],
            sources: []
        )
        XCTAssertTrue(bodyRegionDoc.markdown.contains("## 上海"))
        XCTAssertTrue(bodyRegionDoc.markdown.contains("## 杭州"))
        XCTAssertEqual(bodyRegionDoc.markdown.components(separatedBy: "| 物料 | 5,000 |").count - 1, 2)
    }

    func testB3WaitingInputAndUnderscoreTaskPrefixDedup() {
        let now = Date()
        // 1. waiting_input must land in waitingActionTasks, NOT demotedHistoryTasks
        let waitingItem = WorkspaceItem(
            id: "task_101",
            kind: .task,
            title: "补充周报范围",
            prompt: "",
            body: "请确认时间区间",
            status: "waiting_input",
            progress: 30,
            path: "",
            createdAt: now,
            updatedAt: now
        )
        let waitingSnap = TodayDeskSnapshot.build(items: [waitingItem], parkedApprovals: [])
        XCTAssertEqual(waitingSnap.waitingActionTasks.map(\.id), ["task_101"])
        XCTAssertTrue(waitingSnap.demotedHistoryTasks.isEmpty)

        // 2. Parked approval taskId "22" must match WorkspaceItem id "task_22"
        let parkedSummary = BackgroundTaskItem(
            taskId: "22",
            title: "待审批写入",
            status: "waiting_approval",
            progressPct: 50,
            currentStep: "等待审批",
            resultSummary: "",
            artifactPath: "",
            errorMessage: ""
        )
        let parkedWorkspaceItem = WorkspaceItem(
            id: "task_22",
            kind: .task,
            title: "待审批写入",
            prompt: "",
            body: "",
            status: "waiting_approval",
            progress: 50,
            path: "",
            createdAt: now,
            updatedAt: now
        )
        let parkedSnap = TodayDeskSnapshot.build(items: [parkedWorkspaceItem], parkedApprovals: [parkedSummary])
        XCTAssertTrue(parkedSnap.waitingActionTasks.isEmpty)
        XCTAssertTrue(parkedSnap.runningTasks.isEmpty)
        XCTAssertTrue(parkedSnap.demotedHistoryTasks.isEmpty)
    }
}
