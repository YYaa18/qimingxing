import XCTest
@testable import QimingxingUI

final class WorkersV2ModelsTests: XCTestCase {
    func testWorkerSpecParseAndSerializeRoundtrip() throws {
        let raw: [String: Any] = [
            "version": 2,
            "identity": [
                "slug": "finance_auditor",
                "name": "财务核对员",
                "icon": "tablecells.fill",
                "accent_color": "green",
                "description": "核对报销台账与公式。",
                "enabled": true,
                "builtin": false,
                "triggers": [
                    "mentions": ["@财务"],
                    "auto_dispatch_keywords": ["报销核对"],
                    "schedule_cron": "",
                ],
            ],
            "model": [
                "profile_name": "",
                "thinking_effort": "high",
                "max_steps": 14,
                "max_reworks": 2,
                "max_wall_seconds": 360,
                "max_cost_cny": 2.5,
            ],
            "mandate": [
                "allowed_paths": ["/tmp/out"],
                "allow_network": false,
                "shell_policy": "deny",
                "surface_write_policy": "propose_diff",
                "browser_mode": "isolated",
                "allowed_domains": [],
                "require_approval_risks": ["high", "destructive"],
            ],
            "tools": [
                "allowed_packs": ["doc_office", "knowledge_wiki"],
                "enable_tools": [],
                "disable_tools": ["shell_exec"],
                "pinned_skills": ["invoice_check"],
                "mcp_servers": [],
            ],
            "output": [
                "default_surface": "live_sheet",
                "doc_template": "",
                "sheet_target": "finance.qtable.json",
                "sheet_schema_columns": ["日期", "金额"],
                "system_instructions": "严禁口算。",
            ],
            "verifier": [
                "require_source_urls": true,
                "require_non_empty_sections": ["核对结论"],
                "required_columns": ["日期", "金额"],
                "check_formulas": true,
                "acceptance_criteria": ["所有字段完整"],
            ],
        ]

        let parsed = try XCTUnwrap(WorkerSpec.parse(raw))
        XCTAssertEqual(parsed.slug, "finance_auditor")
        XCTAssertEqual(parsed.identity.name, "财务核对员")
        XCTAssertEqual(parsed.model.thinkingEffort, "high")
        XCTAssertEqual(parsed.model.effortLabel, "深度思考")
        XCTAssertEqual(parsed.mandate.shellPolicy, "deny")
        XCTAssertEqual(parsed.tools.allowedPacks, ["doc_office", "knowledge_wiki"])
        XCTAssertEqual(parsed.output.defaultSurface, "live_sheet")
        XCTAssertTrue(parsed.verifier.checkFormulas)

        let reserialized = parsed.toDict()
        let roundtripped = try XCTUnwrap(WorkerSpec.parse(reserialized))
        XCTAssertEqual(roundtripped, parsed)
    }

    func testWorkerStats7dAndDryRunReportParsing() {
        let rawStats: [String: Any] = [
            "runs_7d": 10,
            "completed_7d": 9,
            "failed_7d": 1,
            "success_rate_7d": 0.9,
            "avg_duration_ms_7d": 12450,
            "last_run_at": 1_700_000_000.0,
        ]
        let stats = WorkerStats7d.parse(rawStats)
        XCTAssertEqual(stats.runs7d, 10)
        XCTAssertEqual(stats.successRateLabel, "90%")
        XCTAssertEqual(stats.avgDurationLabel, "12.4s")

        let report = WorkerDryRunReport.parse([
            "ok": true,
            "worker_slug": "research_analyst",
            "dry_run_id": "dryrun_abc123",
            "summary": "试运行完成 **Example Domain** https://example.com",
            "resolved_tools": ["ask_user", "web_search"],
            "tool_trace": [
                ["step": 1, "tool": "web_search", "status": "ok", "summary": "检索完成", "elapsed_ms": 320]
            ],
            "verifier_passed": true,
            "verifier_issues": [],
            "git_diff": [
                "has_changes": true,
                "total_insertions": 12,
                "total_deletions": 2,
                "files": [
                    ["status": "A", "path": "report.md", "insertions": 12, "deletions": 2]
                ],
            ],
            "is_git_backed": true,
            "elapsed_ms": 480,
            "error": "",
        ])
        XCTAssertTrue(report.ok)
        XCTAssertTrue(report.verifierPassed)
        XCTAssertEqual(report.toolTrace.count, 1)
        XCTAssertEqual(report.gitDiff?.files.first?.path, "report.md")
        XCTAssertEqual(report.gitDiff?.totalInsertions, 12)
        XCTAssertEqual(String(report.attributedSummary.characters), "试运行完成 Example Domain https://example.com")
        XCTAssertEqual(report.elapsedLabel, "480ms")

        let gitState = TaskGitState.parse([
            "merged_commit": "abc123",
            "reverted_commit": "",
            "can_revert": true,
        ])
        XCTAssertEqual(gitState.mergedCommit, "abc123")
        XCTAssertTrue(gitState.canRevert)
    }

    @MainActor
    func testWorkbenchTracksUnsavedChanges() {
        let spec = WorkerSpec.blankCustom(slug: "dirty_test")
        let item = WorkerListItem(
            slug: spec.slug,
            spec: spec,
            resolvedTools: [],
            stats: .empty
        )
        let store = WorkersStore(previewItems: [item])
        store.openWorkbench(for: item)
        XCTAssertFalse(store.hasUnsavedChanges)

        store.editingSpec?.identity.name = "已修改名称"
        XCTAssertTrue(store.hasUnsavedChanges)

        store.closeWorkbench()
        XCTAssertFalse(store.hasUnsavedChanges)
    }

    @MainActor
    func testCallAliasNormalizesMentionsAndFallsBackToSlug() {
        var spec = WorkerSpec.blankCustom(slug: "fallback_worker")
        XCTAssertEqual(WorkersStore.callAlias(for: spec), "@fallback_worker")

        spec.identity.triggers.mentions = ["文档秘书"]
        XCTAssertEqual(WorkersStore.callAlias(for: spec), "@文档秘书")

        spec.identity.triggers.mentions = ["@财务核对"]
        XCTAssertEqual(WorkersStore.callAlias(for: spec), "@财务核对")
    }

    @MainActor
    func testUnsupportedTriggersProduceHonestWarning() {
        let store = WorkersStore(previewItems: [])
        store.openBlankCustom()
        XCTAssertNil(store.unsupportedTriggerWarning)

        store.editingSpec?.identity.triggers.scheduleCron = "0 9 * * *"
        XCTAssertTrue(store.unsupportedTriggerWarning?.contains("不支持定时触发") == true)

        store.editingSpec?.identity.triggers.scheduleCron = ""
        store.editingSpec?.identity.triggers.autoDispatchKeywords = ["整理周报"]
        XCTAssertTrue(store.unsupportedTriggerWarning?.contains("不会自动触发") == true)
    }
}
