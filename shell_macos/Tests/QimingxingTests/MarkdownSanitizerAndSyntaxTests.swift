import SwiftUI
import XCTest
@testable import QimingxingUI

@MainActor
final class MarkdownSanitizerAndSyntaxTests: XCTestCase {
    func testSanitizeStripsNumericAndHierarchicalCitations() {
        let raw = "多云 [2.1]（早间11:30版曾报晴或转晴 [1.2.2, 2.2]），均无预警信号 [1.4.6, 2.1, 2.3, 3.1.1, 3.3.1, 3.4.1]。另外参考 [1] 和 【2†source】。"
        let cleaned = qmxSanitizeDisplayMarkdown(raw)
        XCTAssertEqual(cleaned, "多云（早间11:30版曾报晴或转晴），均无预警信号。另外参考 和。")
    }

    func testSanitizeStripsLeakedEmotionAndAdvisorBlocks() {
        let raw = """
        [neutral]

        [Advisor consultation #1]
        [Advisor review]
        内部建议内容
        [End of advisor consultation #1]

        可以，我直接给你写一个计算器。
        """
        let cleaned = qmxSanitizeDisplayMarkdown(raw)
        XCTAssertEqual(cleaned, "可以，我直接给你写一个计算器。")
    }

    func testSanitizePreservesCodeLinksSubscriptsAndCheckboxes() {
        let raw = """
        查看[中央气象台](https://example.com)与 `cptable[874]` 和 arr[0]。
        - [ ] 待办事项
        ```js
        const items = [1, 2, 3];
        console.log(items[0]);
        ```
        """
        let cleaned = qmxSanitizeDisplayMarkdown(raw)
        XCTAssertTrue(cleaned.contains("[中央气象台](https://example.com)"))
        XCTAssertTrue(cleaned.contains("`cptable[874]`"))
        XCTAssertTrue(cleaned.contains("arr[0]"))
        XCTAssertTrue(cleaned.contains("- [ ] 待办事项"))
        XCTAssertTrue(cleaned.contains("const items = [1, 2, 3];"))
        XCTAssertTrue(cleaned.contains("console.log(items[0]);"))
    }

    func testExtractUserPromptMetadataParsesScreenAndAttachments() {
        let raw = "[附带屏幕] [附件:demo.png] 帮我看看这张图"
        let parsed = qmxExtractUserPromptMetadata(raw)
        XCTAssertEqual(parsed.badges.count, 2)
        XCTAssertEqual(parsed.badges[0].label, "附带屏幕")
        XCTAssertEqual(parsed.badges[1].label, "demo.png")
        XCTAssertEqual(parsed.body, "帮我看看这张图")
    }

    func testSyntaxHighlighterPreservesTextAndAppliesColors() {
        let swiftCode = """
        // Greeting
        struct Hello: View {
            let count = 42
            var body: some View { Text("Hi") }
        }
        """
        let highlighted = QMXCodeSyntaxHighlighter.highlight(swiftCode, language: "swift", isDark: false)
        XCTAssertEqual(String(highlighted.characters), swiftCode)
        let distinctColors = Set(highlighted.runs.compactMap { $0.foregroundColor?.description })
        XCTAssertGreaterThanOrEqual(distinctColors.count, 4)

        let jsonCode = "{\"name\": \"qmx\", \"ok\": true, \"n\": 12}"
        let jsonHighlighted = QMXCodeSyntaxHighlighter.highlight(jsonCode, language: "json", isDark: true)
        XCTAssertEqual(String(jsonHighlighted.characters), jsonCode)
        let jsonColors = Set(jsonHighlighted.runs.compactMap { $0.foregroundColor?.description })
        XCTAssertGreaterThanOrEqual(jsonColors.count, 4)
    }
}
