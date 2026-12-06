import XCTest
@testable import QimingxingUI

final class SettingsFailoverTests: XCTestCase {
    func testNormalizedSlotPreservesFallbackSlots() {
        let providers = [
            ProviderViewModel(
                name: "deepseek",
                label: "DeepSeek",
                protocolName: "openai_compatible",
                baseURL: "https://api.deepseek.com/v1",
                authRequired: true,
                hasKey: true,
                keyMasked: "sk-****1234",
                models: ["deepseek-flash", "deepseek-v4-pro"]
            )
        ]

        let slot = SlotRouteViewModel(
            provider: "deepseek",
            model: "missing-model",
            voice: "",
            fallbackSlots: ["fast_utility", "worker"]
        )
        let normalized = normalizedSlot(slot, kind: .chat, providers: providers)
        XCTAssertEqual(normalized.provider, "deepseek")
        XCTAssertEqual(normalized.model, "deepseek-flash")
        XCTAssertEqual(normalized.fallbackSlots, ["fast_utility", "worker"])
    }

    func testFailoverSlotOptionsExcludeSelfSlot() {
        let chatChoices = FailoverSlotOption.choices(excluding: "chat")
        XCTAssertTrue(chatChoices.contains(.none))
        XCTAssertFalse(chatChoices.contains(.chat))
        XCTAssertTrue(chatChoices.contains(.fastUtility))
        XCTAssertTrue(chatChoices.contains(.worker))

        let workerChoices = FailoverSlotOption.choices(excluding: "worker")
        XCTAssertTrue(workerChoices.contains(.none))
        XCTAssertFalse(workerChoices.contains(.worker))
        XCTAssertTrue(workerChoices.contains(.chat))
    }
}
