import Foundation
import XCTest
@testable import QimingxingUI

@MainActor
final class ComposerPaletteTests: XCTestCase {
    func testResourceAndSkillTriggersAreSeparate() throws {
        let resource = try XCTUnwrap(ComposerPaletteModel.trigger(in: "请分析 @采购", mode: .resourceMention))
        XCTAssertEqual(resource.query, "采购")
        XCTAssertEqual(resource.range.location, "请分析 ".utf16.count)
        XCTAssertNil(ComposerPaletteModel.trigger(in: "请分析 @采购", mode: .skillInvocation))

        let skill = try XCTUnwrap(ComposerPaletteModel.trigger(in: "帮我 /review 代码", mode: .skillInvocation))
        XCTAssertEqual(skill.query, "review")
        XCTAssertEqual(skill.textByRemoving(from: "帮我 /review 代码"), "帮我  代码")
        XCTAssertNil(ComposerPaletteModel.trigger(in: "帮我 /review 代码", mode: .resourceMention))
    }

    func testTriggerRequiresWordStartOrWhitespace() {
        XCTAssertNotNil(ComposerPaletteModel.trigger(in: "@资料", mode: .resourceMention))
        XCTAssertNotNil(ComposerPaletteModel.trigger(in: "问题\n@资料", mode: .resourceMention))
        XCTAssertNotNil(ComposerPaletteModel.trigger(in: "问题\t/技能", mode: .skillInvocation))
        XCTAssertNil(ComposerPaletteModel.trigger(in: "邮箱name@example.com", mode: .resourceMention))
        XCTAssertNil(ComposerPaletteModel.trigger(in: "foo/技能", mode: .skillInvocation))
        XCTAssertNil(ComposerPaletteModel.trigger(in: "路径/资料/@", mode: .resourceMention))
    }

    func testURLAndFilesystemPathDoNotTrigger() {
        for text in ["https://example.com/", "https://example.com/@", "file:///tmp/测试/", "/Users/test/file", "a/b/c/"] {
            XCTAssertNil(ComposerPaletteModel.trigger(in: text, mode: .skillInvocation), text)
        }
        for text in ["https://example.com/@", "mailto:user@", "/tmp/@"] {
            XCTAssertNil(ComposerPaletteModel.trigger(in: text, mode: .resourceMention), text)
        }
    }

    func testKeyboardHighlightWrapsInBothDirections() {
        XCTAssertEqual(ComposerPaletteModel.movedHighlight(0, delta: -1, count: 3), 2)
        XCTAssertEqual(ComposerPaletteModel.movedHighlight(2, delta: 1, count: 3), 0)
        XCTAssertEqual(ComposerPaletteModel.movedHighlight(1, delta: 1, count: 3), 2)
        XCTAssertEqual(ComposerPaletteModel.movedHighlight(0, delta: -1, count: 0), 0)
    }

    func testSkillFilteringAndGrouping() {
        let skills = [
            skill("managed", source: "managed"),
            skill("learned", source: "learned"),
            skill("claude", source: "claude"),
            skill("agents", source: "agents"),
            skill("codex", source: "codex"),
            skill("inactive", source: "managed", status: "disabled"),
            skill("integrity", source: "managed", integrityOK: false),
            skill("blocked", source: "managed", securityBlocked: true),
            skill("hidden", source: "managed", userInvocable: false),
        ]
        let filtered = ComposerPaletteModel.skills(skills, query: "")
        XCTAssertEqual(filtered.map(\.skillId), ["managed", "learned", "claude", "agents", "codex"])
        XCTAssertEqual(ComposerPaletteModel.skillGroups(filtered).map(\.source), ["启明星", "经验", "Claude Code", "Agent Skills", "其他来源"])
        XCTAssertEqual(ComposerPaletteModel.skills(filtered, query: "MAN").map(\.skillId), ["managed"])
        XCTAssertEqual(ComposerPaletteModel.skills(filtered, query: "", safetyBlockedIDs: ["managed"]).count, 4)
    }

    func testPayloadIncludesSelectedSkillIDsWithoutMutatingReferences() {
        let ref: [String: Any] = ["kind": "live_doc", "ref": "docs/a.md", "mode": "explicit"]
        let payload = BrainClient.makeTextPayload(
            text: "执行", attachments: [], turnMode: nil, sourceText: nil,
            contextRefs: [ref], skillIDs: ["b", "a", "a", ""], thinkingMode: "auto",
            permissionMode: "confirm", workerSlug: nil, allowWorkerMentionFallback: true
        )
        XCTAssertEqual(payload["selected_skill_ids"] as? [String], ["a", "b"])
        XCTAssertEqual((payload["context_refs"] as? [[String: Any]])?.count, 1)
        XCTAssertNil(payload["allowed_tools"], "Skill metadata must never grant tool permissions")
    }

    func testQuickEntryDraftResetClearsSkillsAndOtherSelections() {
        let state = QuickEntryInputState()
        state.text = "测试"
        state.stagedAttachments = [StagedAttachment(artifactId: "a1", filename: "a.txt", kind: "file")]
        state.contextRefs = [QuickEntryContextCandidate(kind: "topic", ref: "topics/a", title: "A", subtitle: "", revision: nil).asRef]
        state.selectedSkillIDs = ["review"]
        state.capturedSelection = nil
        state.linkedLiveDoc = nil

        state.resetForNewMessage()

        XCTAssertEqual(state.text, "")
        XCTAssertTrue(state.stagedAttachments.isEmpty)
        XCTAssertTrue(state.contextRefs.isEmpty)
        XCTAssertTrue(state.selectedSkillIDs.isEmpty)
    }

    private func skill(
        _ id: String,
        source: String,
        status: String = "active",
        integrityOK: Bool = true,
        securityBlocked: Bool = false,
        userInvocable: Bool = true
    ) -> DiscoverableSkill {
        DiscoverableSkill(
            skillId: id, name: "技能 \(id)", description: "描述 \(id)", source: source,
            readOnly: true, userInvocable: userInvocable, argumentHint: "", compatibility: "",
            fingerprint: "fp", kind: "procedure", status: status, integrityOK: integrityOK,
            securityRiskLevel: securityBlocked ? "blocked" : "low",
            securityBlocked: securityBlocked, path: ""
        )
    }
}
