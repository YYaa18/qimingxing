import XCTest
@testable import QimingxingUI

final class ReconnectPolicyTests: XCTestCase {
    func testDefaultExponentialBackoffCapsAtFiveSecondsAndResetsCleanly() {
        var policy = ReconnectPolicy()
        XCTAssertEqual(policy.attempt, 0)

        XCTAssertEqual(policy.nextDelay(), 1.0, accuracy: 0.0001)
        XCTAssertEqual(policy.attempt, 1)

        XCTAssertEqual(policy.nextDelay(), 2.0, accuracy: 0.0001)
        XCTAssertEqual(policy.attempt, 2)

        XCTAssertEqual(policy.nextDelay(), 4.0, accuracy: 0.0001)
        XCTAssertEqual(policy.attempt, 3)

        XCTAssertEqual(policy.nextDelay(), 5.0, accuracy: 0.0001)
        XCTAssertEqual(policy.nextDelay(), 5.0, accuracy: 0.0001)
        XCTAssertEqual(policy.attempt, 5)

        policy.reset()
        XCTAssertEqual(policy.attempt, 0)
        XCTAssertEqual(policy.nextDelay(), 1.0, accuracy: 0.0001)
        XCTAssertEqual(policy.attempt, 1)
    }

    func testCustomBoundsAndLargeAttemptNeverOverflow() {
        var policy = ReconnectPolicy(baseDelay: 0.5, maxDelay: 3.0)
        XCTAssertEqual(policy.nextDelay(), 0.5, accuracy: 0.0001)
        XCTAssertEqual(policy.nextDelay(), 1.0, accuracy: 0.0001)
        XCTAssertEqual(policy.nextDelay(), 2.0, accuracy: 0.0001)
        XCTAssertEqual(policy.nextDelay(), 3.0, accuracy: 0.0001)

        for _ in 0..<120 {
            let delay = policy.nextDelay()
            XCTAssertTrue(delay.isFinite)
            XCTAssertEqual(delay, 3.0, accuracy: 0.0001)
        }

        // Degenerate bounds are safely clamped
        var clamped = ReconnectPolicy(baseDelay: -2.0, maxDelay: 0.01)
        XCTAssertEqual(clamped.nextDelay(), 0.05, accuracy: 0.0001)
    }
}
