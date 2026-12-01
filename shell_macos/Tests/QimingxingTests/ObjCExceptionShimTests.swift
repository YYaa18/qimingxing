import Foundation
import QMXObjCShims
import XCTest

final class ObjCExceptionShimTests: XCTestCase {
    func testCatchesObjectiveCExceptionWithoutUnwinding() {
        let message = QMXPerformCatchingException {
            NSException(
                name: .genericException,
                reason: "format mismatch",
                userInfo: nil
            ).raise()
        }
        XCTAssertNotNil(message)
        XCTAssertTrue(message?.contains("format mismatch") == true)
    }

    func testReturnsNilWhenNoExceptionIsRaised() {
        XCTAssertNil(QMXPerformCatchingException {})
    }
}
