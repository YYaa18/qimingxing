import XCTest
@testable import QimingxingUI

final class QuickEntryHeightEngineTests: XCTestCase {
    func testSubPointContentGrowthUpdatesPanelHeight() {
        var engine = MonotonicPanelHeightEngine(baseHeight: 120)
        let initial = engine.evaluate(
            measured: 200,
            maxAllowed: 800,
            currentHeight: 200,
            isExpanded: true
        )
        XCTAssertEqual(initial.target, 200)

        let growth = engine.evaluate(
            measured: 201,
            maxAllowed: 800,
            currentHeight: 200,
            isExpanded: true
        )
        XCTAssertEqual(growth.target, 201)
        XCTAssertTrue(growth.shouldUpdate, "1pt content growth must not be dropped by the panel height threshold")
    }

    func testCompletionCanShrinkToMeasuredContentHeight() {
        var engine = MonotonicPanelHeightEngine(baseHeight: 120)
        _ = engine.evaluate(measured: 240, maxAllowed: 800, currentHeight: 240, isExpanded: true)
        let completed = engine.evaluate(
            measured: 180,
            maxAllowed: 800,
            currentHeight: 240,
            isExpanded: true,
            allowShrink: true
        )
        XCTAssertEqual(completed.target, 180)
        XCTAssertTrue(completed.shouldUpdate)
    }
}
