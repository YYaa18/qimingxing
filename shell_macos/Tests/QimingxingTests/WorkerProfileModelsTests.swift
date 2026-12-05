import XCTest
@testable import QimingxingUI

final class WorkerProfileModelsTests: XCTestCase {
    func testSummaryAndDetailParseWithoutPathLeakage() {
        let raw: [String: Any] = [
            "profile_id": "doc_office_strict",
            "name": "办公文档严格交付",
            "description": "只使用 doc_office",
            "version": 3,
            "source": "seed",
            "seed": true,
            "is_default": true,
            "summary": [
                "allowed_packs": ["doc_office"],
                "disabled_tools": ["shell_exec"],
                "argument_narrowing_tools": ["doc_generate"],
                "skill_visibility": "scoped",
                "verifier_criteria": ["产物必须落盘"],
            ],
            "components": [
                "packs_and_tools": ["allowed_packs": ["doc_office"]],
                "verifier": ["acceptance_criteria": ["产物必须落盘"]],
            ],
            "path": "/Users/alice/private/profile.json",
        ]
        let summary = WorkerProfileSummary.parse(raw)
        XCTAssertEqual(summary?.profileId, "doc_office_strict")
        XCTAssertEqual(summary?.version, 3)
        XCTAssertTrue(summary?.isDefault == true)
        XCTAssertEqual(summary?.domains.disabledTools, ["shell_exec"])

        let detail = WorkerProfileDetail.parse(raw)
        XCTAssertEqual(detail?.domains.skillVisibility, "scoped")
        XCTAssertTrue(detail?.componentsJSON.contains("doc_office") == true)
        XCTAssertFalse(detail?.componentsJSON.contains("/Users/alice") == true)
    }

    @MainActor
    func testDraftSerializesInheritResetAndValue() throws {
        let draft = WorkerProfileDraft(newProfileId: "eval_profile")
        draft.name = "评测"
        draft.allowedPacks = ProfileListState(mode: .value, values: ["doc_office"])
        draft.disabledTools = ProfileListState(mode: .value, values: ["shell_exec"])
        draft.maxSteps = ProfileIntState(mode: .value, text: "9")
        draft.browserMode = ProfileChoiceState(mode: .reset)
        draft.allowDownloads = ProfileBoolState(mode: .value, value: true)
        draft.skillVisibility = ProfileChoiceState(mode: .value, value: "scoped")
        draft.verifierCriteria = ProfileListState(
            mode: .value, values: ["产物必须落盘", "不得覆盖源文件"]
        )

        let components = try draft.toComponents()
        let packs = components["packs_and_tools"] as? [String: Any]
        XCTAssertEqual(packs?["allowed_packs"] as? [String], ["doc_office"])
        XCTAssertEqual(packs?["disable_tools"] as? [String], ["shell_exec"])

        let mandate = components["mandate"] as? [String: Any]
        XCTAssertEqual(mandate?["max_steps"] as? Int, 9)
        XCTAssertTrue(mandate?["browser_mode"] is NSNull)
        XCTAssertEqual(mandate?["allow_downloads"] as? Bool, true)

        let skills = components["skills"] as? [String: Any]
        XCTAssertEqual(skills?["visibility"] as? String, "scoped")
        let verifier = components["verifier"] as? [String: Any]
        XCTAssertEqual(
            verifier?["acceptance_criteria"] as? [String],
            ["产物必须落盘", "不得覆盖源文件"]
        )
        XCTAssertNil(components["instructions"])
    }

    @MainActor
    func testDraftParsesNullAsReset() {
        let detail = WorkerProfileDetail(
            profileId: "p",
            name: "P",
            description: "",
            version: 1,
            source: "local",
            seed: false,
            isDefault: false,
            domains: WorkerProfileDomainSummary(),
            componentsJSON: WorkerProfileDetail.prettyJSON([
                "mandate": ["max_steps": NSNull(), "browser_mode": "live"],
                "skills": ["visibility": NSNull()],
            ])
        )
        let draft = WorkerProfileDraft(detail: detail)
        XCTAssertEqual(draft.maxSteps.mode, .reset)
        XCTAssertEqual(draft.browserMode.mode, .value)
        XCTAssertEqual(draft.browserMode.value, "live")
        XCTAssertEqual(draft.skillVisibility.mode, .reset)
    }

    @MainActor
    func testAdvancedJSONRejectsNonObject() {
        XCTAssertThrowsError(
            try WorkerProfileDraft.parseComponentsJSON("[]")
        )
        let object = try? WorkerProfileDraft.parseComponentsJSON("{\"mandate\":{}}")
        XCTAssertNotNil(object)
    }

    func testWorkersPromotedOutOfSettingsToWorkspace() {
        XCTAssertTrue(WorkspaceFilter.primarySidebarSpaces.contains(.workers))
        XCTAssertEqual(WorkspaceFilter.workers.rawValue, "专职代理")
        XCTAssertEqual(WorkspaceFilter.workers.icon, "cpu.fill")
        XCTAssertFalse(
            SettingsSection.allCases.map(\.title).contains("Worker 配置")
        )
    }
}
