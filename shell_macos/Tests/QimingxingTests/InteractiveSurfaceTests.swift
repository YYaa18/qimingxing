import XCTest
@testable import QimingxingUI

final class InteractiveSurfaceTests: XCTestCase {
    func testOutputCardItemDecodesA2UIInteractiveHTMLPayload() {
        let dict: [String: Any] = [
            "card_id": "card_html_1",
            "card_type": "interactive_html",
            "catalog_id": "qmx.interactive_html",
            "surface_version": 1,
            "title": "房贷计算器",
            "content_markdown": "月供约 5,321 元",
            "props": [
                "html": "<div><input type='range' /></div>",
                "height_hint": 360,
            ],
            "data_model": [
                "principal": 1000000,
                "years": 30,
            ],
            "actions": [
                ["id": "export_doc", "label": "保存为文档"],
                ["id": "dismiss", "label": "收起"],
            ],
        ]

        let card = OutputCardItem(dict: dict)
        XCTAssertNotNil(card)
        XCTAssertEqual(card?.cardId, "card_html_1")
        XCTAssertEqual(card?.catalogId, "qmx.interactive_html")
        XCTAssertEqual(card?.surfaceVersion, 1)
        XCTAssertEqual(card?.isInteractiveHTML, true)
        XCTAssertEqual(card?.heightHint, 360)
        XCTAssertTrue(card?.htmlContent.contains("input type='range'") ?? false)
        XCTAssertTrue(card?.dataModelJSON.contains("1000000") ?? false)
        XCTAssertEqual(card?.actions.count, 2)
    }

    func testOutputCardItemRemainsBackwardCompatibleWithLegacyCards() {
        let legacy: [String: Any] = [
            "card_id": "card_legacy_1",
            "card_type": "metrics",
            "title": "指标",
            "content_markdown": "命中率 | 80% | +5%",
            "actions": [],
        ]

        let card = OutputCardItem(dict: legacy)
        XCTAssertNotNil(card)
        XCTAssertEqual(card?.isInteractiveHTML, false)
        XCTAssertEqual(card?.catalogId, "")
        XCTAssertEqual(card?.htmlContent, "")
        XCTAssertEqual(card?.dataModelJSON, "{}")
    }

    func testInteractiveHTMLDocumentBuilderInjectsCSPThemeTokensAndBridge() {
        let lightDoc = QMXInteractiveHTMLDocumentBuilder.buildDocument(
            cardId: "card_1",
            bodyHTML: "<button>Click</button>",
            initialDataModelJSON: "{\"count\":3}",
            isDark: false
        )
        XCTAssertTrue(lightDoc.contains("default-src 'none'"))
        XCTAssertTrue(lightDoc.contains("color-scheme: light"))
        XCTAssertTrue(lightDoc.contains("--qmx-accent: #2563EB"))
        XCTAssertTrue(lightDoc.contains("window.qmx"))
        XCTAssertTrue(lightDoc.contains("qmxResize"))
        XCTAssertTrue(lightDoc.contains("<button>Click</button>"))

        let darkDoc = QMXInteractiveHTMLDocumentBuilder.buildDocument(
            cardId: "card_1",
            bodyHTML: "<p>Dark</p>",
            initialDataModelJSON: "{}",
            isDark: true
        )
        XCTAssertTrue(darkDoc.contains("color-scheme: dark"))
        XCTAssertTrue(darkDoc.contains("--qmx-accent: #5E9EFF"))
    }
}
