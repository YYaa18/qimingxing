import XCTest
@testable import QimingxingUI

final class DeepSeekBalanceTests: XCTestCase {
    func testBalanceParsesCurrencyAndAmounts() {
        let snapshot = DeepSeekBalanceSnapshot.parse([
            "ok": true,
            "observed_at_ms": 1796376388349,
            "is_available": true,
            "balance_infos": [[
                "currency": "CNY",
                "total_balance": "88.50",
                "granted_balance": "12.00",
                "topped_up_balance": "76.50",
            ]],
        ])
        XCTAssertTrue(snapshot.ok)
        XCTAssertTrue(snapshot.isAvailable)
        XCTAssertEqual(snapshot.balances.count, 1)
        XCTAssertEqual(snapshot.balances.first?.currency, "CNY")
        XCTAssertEqual(snapshot.balances.first?.totalBalance, 88.5)
        XCTAssertEqual(snapshot.balances.first?.grantedBalance, 12.0)
        XCTAssertEqual(snapshot.balances.first?.toppedUpBalance, 76.5)
    }

    func testBalanceClampsInvalidAmountsAndParsesErrors() {
        let snapshot = DeepSeekBalanceSnapshot.parse([
            "ok": true,
            "is_available": false,
            "balance_infos": [[
                "currency": "usd",
                "total_balance": "-5",
                "granted_balance": "invalid",
                "topped_up_balance": 3.25,
            ]],
        ])
        XCTAssertFalse(snapshot.isAvailable)
        XCTAssertEqual(snapshot.balances.first?.currency, "USD")
        XCTAssertEqual(snapshot.balances.first?.totalBalance, 0)
        XCTAssertEqual(snapshot.balances.first?.grantedBalance, 0)
        XCTAssertEqual(snapshot.balances.first?.toppedUpBalance, 3.25)

        let error = DeepSeekBalanceSnapshot.parse([
            "ok": false,
            "error_code": "INVALID_API_KEY",
            "message": "DeepSeek API Key 无效或已过期",
        ])
        XCTAssertFalse(error.ok)
        XCTAssertEqual(error.errorCode, "INVALID_API_KEY")
    }

    @MainActor
    func testBalanceDefaultsToEmptyState() {
        let store = SettingsViewStore()
        XCTAssertFalse(store.deepSeekBalance.ok)
        XCTAssertTrue(store.deepSeekBalance.balances.isEmpty)
    }

    func testBalanceToleratesNonFiniteNumbers() {
        let snapshot = DeepSeekBalanceSnapshot.parse([
            "ok": true,
            "is_available": true,
            "balance_infos": [[
                "currency": "CNY",
                "total_balance": Double.infinity,
                "granted_balance": Double.nan,
                "topped_up_balance": "NaN",
            ]],
        ])
        XCTAssertEqual(snapshot.balances.first?.totalBalance, 0)
        XCTAssertEqual(snapshot.balances.first?.grantedBalance, 0)
        XCTAssertEqual(snapshot.balances.first?.toppedUpBalance, 0)
    }
}
