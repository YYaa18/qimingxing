import XCTest
@testable import QimingxingUI

final class PluginApprovalTests: XCTestCase {
    func testPluginScanParsesTrustPermissionsAndHooks() {
        let scan = PluginInstallScan.parse(details: [
            "plugin_id": "jira-sync",
            "staging_id": "stg_123",
            "pkg_sha256": String(repeating: "a", count: 64),
            "trust_tier": "sandboxed",
            "host_version": "2.0.0",
            "permissions": #"{"allowed_domains":["api.atlassian.com"],"readable_paths":["~/Documents"],"writable_paths":["~/Documents/Jira"]}"#,
            "hooks": #"[{"point":"tools/post_execute","filter_tools":["jira__create"]}]"#,
            "expires_at": "1893456000000",
        ])

        XCTAssertEqual(scan?.pluginId, "jira-sync")
        XCTAssertEqual(scan?.trustTier, .sandboxed)
        XCTAssertEqual(scan?.tierLabel, "Tier 1 · 沙箱隔离")
        XCTAssertEqual(scan?.allowedDomains, ["api.atlassian.com"])
        XCTAssertEqual(scan?.readablePaths, ["~/Documents"])
        XCTAssertEqual(scan?.writablePaths, ["~/Documents/Jira"])
        XCTAssertEqual(scan?.hooks, ["tools/post_execute"])
        XCTAssertEqual(scan?.digest, String(repeating: "a", count: 64))
    }

    func testOnlyTierOneAndTwoRequireLongPress() {
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(
            riskLevel: "confirm", toolName: "plugin_install",
            details: ["trust_tier": "sandboxed"]
        ))
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(
            riskLevel: "confirm", toolName: "plugin_install",
            details: ["trust_tier": "in_process_trusted"]
        ))
        XCTAssertFalse(ApprovalDetailOrder.requiresHold(
            riskLevel: "confirm", toolName: "plugin_install",
            details: ["trust_tier": "declarative"]
        ))
        XCTAssertFalse(ApprovalDetailOrder.requiresHold(
            riskLevel: "confirm", toolName: "skill_install", details: [:]
        ))
    }

    func testPluginCommandsFilterCoreAndSortQuickGroupFirst() throws {
        let commands = try JSONDecoder().decode([PluginCommandItem].self, from: Data(#"""
        [
            {"name":"compact","description":"压缩","input_hint":"","risk":"safe","core":true},
            {"name":"zeta","description":"最后","input_hint":"项目","risk":"safe","plugin_id":"team"},
            {"name":"jira-sync","description":"同步 Jira","input_hint":"项目Key","risk":"confirm","plugin_id":"jira"}
        ]
        """#.utf8))

        let quick = ComposerPaletteModel.pluginCommands(commands, query: "")
        XCTAssertEqual(quick.map(\.name), ["jira-sync", "zeta"])
        XCTAssertEqual(quick.first?.invocationText, "/jira-sync")
        XCTAssertEqual(ComposerPaletteModel.pluginCommands(commands, query: "SYNC").map(\.name), ["jira-sync"])
        XCTAssertTrue(ComposerPaletteModel.pluginCommands(commands, query: "compact").isEmpty)
        XCTAssertEqual(ComposerPaletteModel.pluginCommandGroupTitle, "⚡ 快捷指令（即时执行）")
    }

    func testWorkerOptionsMergeAndNormalizePluginPacks() {
        let options = WorkerOptions.parse([
            "packs": ["doc_office"],
            "plugins": ["jira", "plugin:team", "jira", ""],
            "plugin_ids": ["linear"],
        ])
        XCTAssertEqual(options.packs, ["doc_office", "plugin:jira", "plugin:team", "plugin:linear"])
        XCTAssertEqual(WorkerOptions.packLabel("plugin:jira"), "插件 · jira")
    }

    func testHoldRequiresContinuousPointFourFiveSeconds() {
        var state = HoldToApproveState(appearedAt: Date(timeIntervalSince1970: 0))
        state.beginHold()
        XCTAssertFalse(state.advance(dt: 0.20))
        XCTAssertFalse(state.advance(dt: 0.20))
        XCTAssertFalse(state.advance(dt: 0.10))
        XCTAssertFalse(state.advance(dt: 0.10))
        XCTAssertFalse(state.advance(dt: 0.04))
        XCTAssertEqual(state.progress, 0.44 / 0.45, accuracy: 0.0001)
        XCTAssertFalse(state.advance(dt: 0.009))
        XCTAssertTrue(state.advance(dt: 0.001))
        XCTAssertTrue(state.didTrigger)
        XCTAssertFalse(state.advance(dt: 0.1))
    }

    func testInterruptedHoldCannotApprove() {
        var state = HoldToApproveState(appearedAt: Date(timeIntervalSince1970: 0))
        state.beginHold()
        XCTAssertFalse(state.advance(dt: 0.40))
        state.cancelHold()
        XCTAssertEqual(state.progress, 0)
        XCTAssertFalse(state.advance(dt: 0.40))
        XCTAssertFalse(state.didTrigger)
    }

    func testReduceMotionEquivalentHasShortAccidentalClickCooldown() {
        let state = HoldToApproveState(appearedAt: Date(timeIntervalSince1970: 0))
        XCTAssertFalse(state.canClickInReduceMotion(now: Date(timeIntervalSince1970: 0.39)))
        XCTAssertTrue(state.canClickInReduceMotion(now: Date(timeIntervalSince1970: 0.4001)))
    }
}
