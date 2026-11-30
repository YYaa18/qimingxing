import XCTest
@testable import QimingxingUI

final class UXOverhaulTests: XCTestCase {
    func testMonotonicPanelHeightEngineAllowShrink() {
        var engine = MonotonicPanelHeightEngine(baseHeight: 120)

        let grown = engine.evaluate(measured: 420, maxAllowed: 760, currentHeight: 120, isExpanded: true)
        XCTAssertEqual(grown.target, 420, accuracy: 0.5)
        XCTAssertTrue(grown.shouldUpdate)

        let kept = engine.evaluate(measured: 280, maxAllowed: 760, currentHeight: 420, isExpanded: true, allowShrink: false)
        XCTAssertEqual(kept.target, 420, accuracy: 0.5)
        XCTAssertFalse(kept.shouldUpdate)

        let shrunk = engine.evaluate(measured: 280, maxAllowed: 760, currentHeight: 420, isExpanded: true, allowShrink: true)
        XCTAssertEqual(shrunk.target, 280, accuracy: 0.5)
        XCTAssertTrue(shrunk.shouldUpdate)
    }

    @MainActor
    func testCompletedStatusSummaryReplacesProgressiveVerb() {
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "正在联网检索…", elapsedSec: 3.4),
            "已联网检索 · 3.4s"
        )
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "正在思考与调度", elapsedSec: 1.2),
            "已完成思考 · 1.2s"
        )
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "", elapsedSec: 0.02),
            "已思考 · 0.1s"
        )
    }

    func testApprovalDetailOrderAndRiskTiering() {
        let sorted = ApprovalDetailOrder.sortedKeys([
            "reason", "custom_z", "preview_image_path", "path", "operation", "command", "custom_a"
        ])
        XCTAssertEqual(sorted, ["operation", "path", "command", "reason", "custom_a", "custom_z"])
        XCTAssertFalse(sorted.contains("preview_image_path"))

        XCTAssertFalse(ApprovalDetailOrder.requiresHold(riskLevel: "confirm", toolName: "files_write"))
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(riskLevel: "high", toolName: "shell_exec"))
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(riskLevel: "danger", toolName: "files_delete"))
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(riskLevel: "confirm", toolName: "browser_act"))
    }

    func testShortcutFormatterSymbols() {
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "cmd+shift+space"), "⇧⌘Space")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "option+l"), "⌥L")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "ctrl+opt+k"), "⌃⌥K")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "right_option"), "右 ⌥")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: ""), "未设置")
    }

    func testWorkspaceThreadDisplayTitleAndStaleWaiting() {
        let now = Date()
        let old = now.addingTimeInterval(-3600)
        let recent = now.addingTimeInterval(-60)

        let substantive = WorkspaceItem(
            id: "1",
            kind: .answer,
            title: "对比分析",
            prompt: "请对比 SwiftUI 和 AppKit 的渲染性能差异",
            body: "详细对比如下",
            status: "completed",
            progress: 100,
            path: "/tmp/1",
            createdAt: now.addingTimeInterval(-120),
            updatedAt: now.addingTimeInterval(-120)
        )
        let signoff = WorkspaceItem(
            id: "2",
            kind: .answer,
            title: "睡了",
            prompt: "睡了，明天再说",
            body: "晚安",
            status: "completed",
            progress: 100,
            path: "/tmp/2",
            createdAt: now,
            updatedAt: now
        )
        let thread = WorkspaceThread(id: "t1", day: now, turns: [substantive, signoff])
        XCTAssertEqual(thread.displayTitle, "请对比 SwiftUI 和 AppKit 的渲染性能差异")

        let staleItem = WorkspaceItem(
            id: "3",
            kind: .answer,
            title: "挂起",
            prompt: "等待测试",
            body: "",
            status: "waiting",
            progress: 0,
            path: "/tmp/3",
            createdAt: old,
            updatedAt: old
        )
        let freshItem = WorkspaceItem(
            id: "4",
            kind: .answer,
            title: "等待",
            prompt: "正在测试",
            body: "",
            status: "waiting",
            progress: 0,
            path: "/tmp/4",
            createdAt: recent,
            updatedAt: recent
        )
        XCTAssertTrue(WorkspaceThread.isStaleWaiting(staleItem, now: now))
        XCTAssertFalse(WorkspaceThread.isStaleWaiting(freshItem, now: now))
        XCTAssertEqual(WorkspaceThread(id: "t2", day: old, turns: [staleItem]).preview, "未完成")
        XCTAssertEqual(WorkspaceThread(id: "t3", day: recent, turns: [freshItem]).preview, "等待回复…")
    }
}
