import XCTest
@testable import QimingxingUI

final class TraceViewPerformanceTests: XCTestCase {
    func testTreeIndexHandlesOneThousandSpans() {
        let spans = makeChain(count: 1_000)
        measure {
            let index = TraceTreeIndex(spans)
            XCTAssertEqual(index.orderedSpans.count, 1_000)
            XCTAssertEqual(index.roots, ["spn_0"])
            XCTAssertEqual(index.childrenByParent["spn_998"]?.count, 1)
        }
    }

    func testTreeIndexHandlesTenThousandSpansWithoutRecursion() {
        let spans = makeChain(count: 10_000)
        measure {
            let index = TraceTreeIndex(spans)
            let visible = index.visibleNodes(
                collapsedSpanIDs: [],
                pitfallsOnly: false,
                includeAbandoned: true
            )
            XCTAssertEqual(index.orderedSpans.count, 10_000)
            XCTAssertEqual(visible.count, 10_000)
            XCTAssertEqual(visible.last?.depth, 9_999)
        }
    }

    func testTreeIndexHandlesTenThousandSpanFanOut() {
        let spans = makeFanOut(count: 10_000)
        measure {
            let index = TraceTreeIndex(spans)
            XCTAssertEqual(index.roots.count, 1)
            XCTAssertEqual(index.childrenByParent["spn_root"]?.count, 9_999)
            XCTAssertEqual(index.visibleNodes(
                collapsedSpanIDs: [],
                pitfallsOnly: false,
                includeAbandoned: true
            ).count, 10_000)
        }
    }

    func testWebSocketBatchAccumulatorIsLinearForTenThousandEvents() {
        var accumulator = TraceSpanBatchAccumulator()
        measure {
            accumulator = TraceSpanBatchAccumulator()
            for index in 0..<10_000 {
                let event = TraceSpanEvent(
                    spanID: "spn_\(index)",
                    parentSpanID: index == 0 ? "" : "spn_\(index - 1)",
                    traceID: "trc_perf",
                    phase: .execute,
                    component: "tool:test",
                    startedAt: Double(index)
                )
                XCTAssertTrue(accumulator.insert(event))
                XCTAssertFalse(accumulator.insert(event), "duplicate span_id must be a no-op")
            }
            XCTAssertEqual(accumulator.flush().count, 10_000)
            XCTAssertTrue(accumulator.flush().isEmpty)
        }
        XCTAssertEqual(accumulator.count, 10_000)
    }

    func testPitfallAndAbandonedFiltersPreserveTreeNodeCount() {
        var spans: [TraceSpan] = []
        spans.reserveCapacity(1_000)
        for index in 0..<1_000 {
            let pitfall: PitfallCode? = index % 10 == 0 ? .loopRepeat : nil
            spans.append(TraceSpan(
                spanID: "spn_\(index)",
                parentSpanID: index == 0 ? "" : "spn_\(index - 1)",
                phase: .execute,
                component: "tool:test",
                pitfallCode: pitfall,
                startedAt: Double(index),
                isAbandoned: index >= 900
            ))
        }
        let index = TraceTreeIndex(spans)
        XCTAssertEqual(index.visibleNodes(
            collapsedSpanIDs: [],
            pitfallsOnly: true,
            includeAbandoned: true
        ).count, 100)
        XCTAssertEqual(index.visibleNodes(
            collapsedSpanIDs: [],
            pitfallsOnly: false,
            includeAbandoned: false
        ).count, 900)
    }

    private func makeChain(count: Int) -> [TraceSpan] {
        (0..<count).map { index in
            TraceSpan(
                spanID: "spn_\(index)",
                parentSpanID: index == 0 ? "" : "spn_\(index - 1)",
                phase: .execute,
                component: "tool:test",
                startedAt: Double(index)
            )
        }
    }

    private func makeFanOut(count: Int) -> [TraceSpan] {
        [TraceSpan(
            spanID: "spn_root",
            phase: .dispatch,
            component: "dispatcher",
            startedAt: 0
        )] + (1..<count).map { index in
            TraceSpan(
                spanID: "spn_\(index)",
                parentSpanID: "spn_root",
                phase: .execute,
                component: "tool:read",
                startedAt: Double(index)
            )
        }
    }
}
