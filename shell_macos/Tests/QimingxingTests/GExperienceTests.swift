import XCTest
@testable import QimingxingUI

final class GExperienceTests: XCTestCase {
    func testNestedChecklistAndCodeKeepTheirMeaning() {
        let text = "- [ ] 责任人\n  - [x] 回滚\n    - [ ] 证据\n\n---\n\n```sql\n---\n```\n"
        let blocks = StreamingBlockParser.parse(text, turnId: "g", isFinished: true).settled
        XCTAssertEqual(blocks.count, 5)
        guard blocks.count == 5 else { return }
        XCTAssertEqual(blocks.prefix(3).map(\.indent), [0, 2, 4])
        XCTAssertEqual(blocks.prefix(3).map(\.checked), [false, true, false])
        XCTAssertEqual(blocks[1].kind, .listItem(prefix: "•", text: "回滚"))
        XCTAssertEqual(blocks[3].kind, .divider)
        guard case .codeBlock(_, let body, _) = blocks[4].kind else { return XCTFail() }
        XCTAssertTrue(body.contains("---"))
    }

    func testDraftHeightRebaseDoesNotLeakAcrossTurns() {
        var engine = MonotonicPanelHeightEngine()
        for base in [CGFloat(286), 769, 286] {
            let draft = engine.evaluate(measured: base + 192, maxAllowed: 936, currentHeight: base,
                                        isExpanded: true, allowShrink: true)
            let reset = engine.evaluate(measured: base, maxAllowed: 936, currentHeight: draft.target,
                                        isExpanded: true, allowShrink: true)
            XCTAssertEqual(reset.target, base)
            XCTAssertEqual(engine.monotonicHeight, base)
        }
    }
}
