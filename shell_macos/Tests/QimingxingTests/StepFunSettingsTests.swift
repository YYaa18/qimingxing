import XCTest
@testable import QimingxingUI

final class StepFunSettingsTests: XCTestCase {
    func testReasoningEffortOptionsAndNormalization() {
        XCTAssertEqual(StepFunReasoningEffort.allCases.map(\.rawValue), ["", "low", "medium", "high", "xhigh", "max"])
        XCTAssertEqual(StepFunReasoningEffort.normalized(" MAX "), .max)
        XCTAssertEqual(StepFunReasoningEffort.normalized("invalid"), .automatic)
        XCTAssertEqual(StepFunReasoningEffort.xhigh.title, "最高")
    }

    @MainActor
    func testStepFunSettingsDefaultToModelChoice() {
        let store = SettingsViewStore()
        XCTAssertEqual(store.stepfunReasoningEffort, "")
        XCTAssertFalse(store.stepPlanUsage.ok)
        XCTAssertEqual(store.stepPlanUsage.totalCredits, 0)
    }

    func testStepPlanUsageParsesCreditsAndExpiry() {
        let snapshot = StepPlanUsageSnapshot.parse([
            "ok": true,
            "observed_at_ms": 1767196800000,
            "plan": [
                "state": "known",
                "name": "Token-Plus",
                "expires_at_ms": 1769875200000,
            ],
            "quota": [
                "allowed": true,
                "credit_buckets": [[
                    "type": "subscription",
                    "total": "1600000000",
                    "remaining": "983000000",
                    "used_percent": 38.5625,
                    "expires_at_ms": 1769875200000,
                ]],
            ],
        ])
        XCTAssertTrue(snapshot.ok)
        XCTAssertEqual(snapshot.planName, "Token-Plus")
        XCTAssertEqual(snapshot.planExpiresAtMs, 1_769_875_200_000)
        XCTAssertEqual(snapshot.totalCredits, 1_600_000_000)
        XCTAssertEqual(snapshot.remainingCredits, 983_000_000)
        XCTAssertEqual(snapshot.usedPercent, 38.5625, accuracy: 0.001)
        XCTAssertEqual(snapshot.buckets.count, 1)
    }

    func testStepPlanUsageRejectsInvalidValuesAndClampsRemaining() {
        let snapshot = StepPlanUsageSnapshot.parse([
            "ok": true,
            "quota": [
                "allowed": true,
                "credit_buckets": [[
                    "type": "subscription",
                    "total": "100",
                    "remaining": "140",
                    "used_percent": "150",
                ]],
            ],
        ])
        XCTAssertEqual(snapshot.totalCredits, 100)
        XCTAssertEqual(snapshot.remainingCredits, 100)
        XCTAssertEqual(snapshot.usedPercent, 0)
        XCTAssertEqual(snapshot.buckets.first?.usedPercent, 100)
    }

    func testStepPlanUsageParsesProviderErrors() {
        let snapshot = StepPlanUsageSnapshot.parse([
            "ok": false,
            "error_code": "MISSING_API_KEY",
            "message": "请先配置阶跃星辰 Step Plan API Key",
        ])
        XCTAssertFalse(snapshot.ok)
        XCTAssertEqual(snapshot.errorCode, "MISSING_API_KEY")
        XCTAssertTrue(snapshot.message.contains("API Key"))
    }

    func testStepPlanUsageToleratesNonFiniteAndOversizedNumbers() {
        let snapshot = StepPlanUsageSnapshot.parse([
            "ok": true,
            "observed_at_ms": Double.nan,
            "quota": [
                "allowed": true,
                "credit_buckets": [[
                    "type": "subscription",
                    "total": Double.infinity,
                    "remaining": "999999999999999999999999999999999999",
                    "used_percent": Double.nan,
                ]],
            ],
        ])
        XCTAssertEqual(snapshot.observedAtMs, 0)
        XCTAssertEqual(snapshot.totalCredits, 0)
        XCTAssertEqual(snapshot.remainingCredits, 0)
        XCTAssertEqual(snapshot.usedPercent, 0)
        XCTAssertEqual(snapshot.buckets.first?.usedPercent, 0)
    }
}
