import XCTest
@testable import QimingxingUI

final class ExperimentalSettingsTests: XCTestCase {
    @MainActor
    func testExperimentalSectionMetadataAndDefaultOff() {
        XCTAssertEqual(SettingsSection.experimental.title, "实验性功能")
        XCTAssertEqual(SettingsSection.experimental.iconName, "flask")
        XCTAssertEqual(SettingsSection.experimental.primaryPreferenceTab, .experimental)
        XCTAssertFalse(SettingsSection.experimental.isKnowledgeExtensionSubtab)
        XCTAssertTrue(SettingsSection.primaryPreferenceTabs.contains(.experimental))

        let store = SettingsViewStore()
        XCTAssertFalse(store.leanHarnessEnabled)
    }

    @MainActor
    func testExperimentalSettingsParseAndPayload() {
        let store = SettingsViewStore()
        store.applyExperimentalSettings(["lean_harness": true])
        XCTAssertTrue(store.leanHarnessEnabled)
        let payload = store.experimentalSettingsPayload
        XCTAssertEqual((payload["experimental"] as? [String: Any])?["lean_harness"] as? Bool, true)

        store.applyExperimentalSettings(["lean_harness": false])
        XCTAssertFalse(store.leanHarnessEnabled)
        store.applyExperimentalSettings(nil)
        XCTAssertFalse(store.leanHarnessEnabled)
    }
}
