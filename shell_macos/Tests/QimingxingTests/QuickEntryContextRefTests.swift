import XCTest
@testable import QimingxingUI

@MainActor
final class QuickEntryContextRefTests: XCTestCase {
    func testContextRefPayloadCarriesProtocolFields() {
        let ref = QuickEntryContextRef(
            kind: "live_sheet",
            ref: "projects.qtable.json",
            title: "项目跟踪",
            subtitle: "智能表",
            revision: "abc123def456",
            viewId: "all",
            mode: "explicit"
        )
        let payload = ref.payload
        XCTAssertEqual(payload["kind"] as? String, "live_sheet")
        XCTAssertEqual(payload["ref"] as? String, "projects.qtable.json")
        XCTAssertEqual(payload["revision"] as? String, "abc123def456")
        XCTAssertEqual(payload["view_id"] as? String, "all")
        XCTAssertEqual(payload["mode"] as? String, "explicit")
        XCTAssertEqual(ref.badge, "智能表")
    }

    func testContextCandidateBecomesExplicitRef() {
        let candidate = QuickEntryContextCandidate(
            kind: "topic",
            ref: "topics/arch.md",
            title: "架构",
            subtitle: "主题库",
            revision: nil
        )
        let ref = candidate.asRef
        XCTAssertEqual(ref.kind, "topic")
        XCTAssertEqual(ref.ref, "topics/arch.md")
        XCTAssertEqual(ref.mode, "explicit")
        XCTAssertEqual(ref.badge, "主题库")
        XCTAssertNil(ref.payload["revision"])
    }

    func testQuickEntryStateStartsWithoutContextRefs() {
        let state = QuickEntryInputState()
        XCTAssertTrue(state.contextRefs.isEmpty)
    }

    func testPromoteModesExposeTheThreeTargets() {
        XCTAssertEqual(
            QuickEntryPromoteMode.allCases.map(\.rawValue),
            ["活文档", "新智能表", "追加至现有表"]
        )
    }
}
