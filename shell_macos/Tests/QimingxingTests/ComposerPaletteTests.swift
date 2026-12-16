import AppKit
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

    func testTrailingWhitespaceAndNewlineDoNotCrashTriggerParser() {
        for text in [" ", "   ", "\n", "你好 ", "你好\n", "第一行\n第二行  ", "@资料 ", "/skill\n"] {
            _ = ComposerPaletteModel.trigger(in: text, mode: .resourceMention)
            _ = ComposerPaletteModel.trigger(in: text, mode: .skillInvocation)
            _ = ComposerPaletteModel.activeTrigger(in: text)
        }
        XCTAssertNil(ComposerPaletteModel.activeTrigger(in: "你好 "))
        XCTAssertNil(ComposerPaletteModel.activeTrigger(in: "你好\n"))
        XCTAssertEqual(ComposerPaletteModel.activeTrigger(in: "@资料 ")?.query, "资料")
        XCTAssertEqual(ComposerPaletteModel.activeTrigger(in: "/review\n")?.query, "review")
    }

    func testActiveTriggerPrefersRightmostToken() throws {
        let skill = try XCTUnwrap(ComposerPaletteModel.activeTrigger(in: "参考 @预算 /review"))
        XCTAssertEqual(skill.mode, .skillInvocation)
        XCTAssertEqual(skill.query, "review")

        let resource = try XCTUnwrap(ComposerPaletteModel.activeTrigger(in: "用 /review 检查 @预算"))
        XCTAssertEqual(resource.mode, .resourceMention)
        XCTAssertEqual(resource.query, "预算")
    }

    func testOrderedSkillsMatchesGroupedVisualOrder() {
        let skills = [
            skill("z_codex", source: "codex"),
            skill("b_managed", source: "managed"),
            skill("a_managed", source: "managed"),
            skill("c_claude", source: "claude"),
            skill("d_learned", source: "learned"),
        ]
        let groups = ComposerPaletteModel.skillGroups(skills)
        let ordered = ComposerPaletteModel.orderedSkills(skills)
        XCTAssertEqual(ordered.map(\.skillId), groups.flatMap(\.items).map(\.skillId))
        XCTAssertEqual(ordered.map(\.skillId), ["a_managed", "b_managed", "d_learned", "c_claude", "z_codex"])
    }

    func testPaletteKeyMonitorGuardsIMEAndModifiedShortcuts() {
        XCTAssertTrue(ComposerPaletteModel.shouldHandlePaletteKeyEvent(hasMarkedText: false, modifiers: []))
        XCTAssertFalse(ComposerPaletteModel.shouldHandlePaletteKeyEvent(hasMarkedText: true, modifiers: []))
        XCTAssertFalse(ComposerPaletteModel.shouldHandlePaletteKeyEvent(hasMarkedText: false, modifiers: [.shift]))
        XCTAssertFalse(ComposerPaletteModel.shouldHandlePaletteKeyEvent(hasMarkedText: false, modifiers: [.command]))
        XCTAssertFalse(ComposerPaletteModel.shouldHandlePaletteKeyEvent(hasMarkedText: false, modifiers: [.option]))
        XCTAssertFalse(ComposerPaletteModel.shouldHandlePaletteKeyEvent(hasMarkedText: false, modifiers: [.control]))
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

    func testBuiltinCommandsSearchMatchesChineseEnglishAndSlashPrefix() {
        let items = [
            PluginCommandItem(
                name: "plugins",
                description: "查看已安装插件",
                inputHint: "",
                risk: "safe",
                pluginId: nil,
                core: true
            ),
            PluginCommandItem(
                name: "compact",
                description: "压缩当前对话历史（0 Token）",
                inputHint: "",
                risk: "safe",
                pluginId: nil,
                core: true
            ),
            PluginCommandItem(
                name: "find-files",
                description: "搜索本地文件",
                inputHint: "关键词",
                risk: "safe",
                pluginId: "file-search",
                core: false
            ),
        ]

        XCTAssertEqual(ComposerPaletteModel.builtinCommandGroupTitle, "内置命令")
        for query in ["插件", "plugins", "/plugins", "PLUGINS"] {
            let matched = ComposerPaletteModel.builtinCommands(items, query: query)
            XCTAssertEqual(matched.map(\.name), ["plugins"], "query=\(query)")
        }
        // Core commands stay separated from plugin commands.
        XCTAssertEqual(ComposerPaletteModel.pluginCommands(items, query: "").map(\.name), ["find-files"])
        XCTAssertEqual(ComposerPaletteModel.pluginCommands(items, query: "/find").map(\.name), ["find-files"])
    }

    func testPrimarySidebarSpacesShortcutsAlignWithSheetsAndConversations() {
        let spaces = WorkspaceFilter.primarySidebarSpaces
        XCTAssertGreaterThanOrEqual(spaces.count, 5)
        // ⌘4 = 表格 (.sheets), ⌘5 = 对话 (.conversations)
        XCTAssertEqual(spaces[3], .sheets)
        XCTAssertEqual(spaces[4], .conversations)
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
