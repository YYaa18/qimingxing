import XCTest
@testable import QimingxingUI

final class SkillsP1Tests: XCTestCase {
    func testSanitizedTaskReasonDropsTracebackAndPaths() {
        let raw = """
        Traceback (most recent call last):
          File "/Users/demo/run.py", line 12, in <module>
            raise PermissionError("denied")
        PermissionError: [Errno 1] Operation not permitted: '/Users/demo/secret.txt'
        """
        let cleaned = sanitizedTaskReason(raw)
        XCTAssertFalse(cleaned.contains("Traceback"))
        XCTAssertFalse(cleaned.contains("File \""))
        XCTAssertFalse(cleaned.contains("/Users/demo"))
        XCTAssertTrue(cleaned.contains("<路径>"))
        XCTAssertTrue(cleaned.contains("PermissionError"))
    }

    func testSkillInstallRequiresHoldWhenScanWarns() {
        XCTAssertTrue(
            ApprovalDetailOrder.requiresHold(
                riskLevel: "confirm",
                toolName: "skill_install",
                details: ["risk_flags": "warning: network access"]
            )
        )
        XCTAssertTrue(
            ApprovalDetailOrder.requiresHold(
                riskLevel: "confirm",
                toolName: "skill_install",
                details: ["scan_summary": "语义扫描：需人工复核"]
            )
        )
        XCTAssertFalse(
            ApprovalDetailOrder.requiresHold(
                riskLevel: "confirm",
                toolName: "skill_install",
                details: ["scan_summary": "规则扫描与语义扫描均通过"]
            )
        )
        XCTAssertTrue(
            ApprovalDetailOrder.requiresHold(
                riskLevel: "high",
                toolName: "other_tool",
                details: [:]
            )
        )
    }

    func testSkillOverlayParsesFixedSlots() {
        let overlay = SkillOverlay.parse([
            "when_to_use": ["含税/未税两列并存"],
            "when_not_to_use": ["只有一张汇总表"],
            "best_practices": ["先确认列含义"],
            "local_pitfalls": ["不要直接相加未税金额"],
        ])
        XCTAssertEqual(overlay.whenToUse, ["含税/未税两列并存"])
        XCTAssertEqual(overlay.whenNotToUse, ["只有一张汇总表"])
        XCTAssertEqual(overlay.bestPractices, ["先确认列含义"])
        XCTAssertEqual(overlay.localPitfalls, ["不要直接相加未税金额"])
        XCTAssertFalse(overlay.isEmpty)
    }

    func testSkillsSectionAndTaskLabels() {
        XCTAssertEqual(SettingsSection.skills.title, "技能与经验")
        XCTAssertEqual(SettingsSection.skills.iconName, "square.grid.2x2")

        let task = ScheduledTaskListItem(
            taskId: "s",
            title: "提醒",
            taskType: "reminder",
            scheduleKind: "daily",
            scheduleExpr: "每日 22:00",
            nextRunAt: nil,
            lastRunAt: nil,
            status: "active",
            createdAt: Date(timeIntervalSince1970: 0)
        )
        XCTAssertEqual(task.typeLabel, "纯提醒 · 零 Token")
        XCTAssertEqual(task.scheduleLabel, "每日 22:00")
        XCTAssertTrue(task.isActive)
    }
}
