import XCTest
@testable import QimingxingUI

final class QuickEntrySheetPromoteTests: XCTestCase {
    private func table(
        columns: [String],
        rows: [[String]]
    ) -> QMXMarkdownTable {
        QMXMarkdownTable(
            id: 0,
            startLine: 0,
            endLine: rows.count + 1,
            raw: "",
            title: "测试表格",
            columns: columns,
            rows: rows,
            totalRows: rows.count,
            totalColumns: columns.count
        )
    }

    func testNewSheetDraftBuildsColumnsRowsAndPath() throws {
        let draft = try XCTUnwrap(
            QuickEntrySheetPromote.newSheetDraft(
                title: "Q4 渠道台账",
                sourceText: "",
                table: table(
                    columns: ["名称", "金额", "截止日期"],
                    rows: [
                        ["甲", "1,200", "2026-12-10"],
                        ["乙", "¥800", "2026-12-11"],
                    ]
                ),
                existingPaths: []
            )
        )
        XCTAssertEqual(draft.path, "Q4-渠道台账.qtable.json")
        let schema = try XCTUnwrap(draft.payload["schema"] as? [String: Any])
        let columns = try XCTUnwrap(schema["columns"] as? [[String: Any]])
        XCTAssertEqual(columns.map { $0["column_id"] as? String }, ["c1", "c2", "c3"])
        XCTAssertEqual(columns.map { $0["type"] as? String }, ["text", "currency", "date"])
        let rows = try XCTUnwrap(draft.payload["rows"] as? [[String: Any]])
        XCTAssertEqual(rows.count, 2)
        XCTAssertEqual(rows[0]["row_id"] as? String, "row_1")
        XCTAssertEqual(rows[0]["c1"] as? String, "甲")
        XCTAssertEqual(rows[1]["c2"] as? String, "¥800")
    }

    func testNewSheetDraftFallsBackToSingleTextColumn() throws {
        let draft = try XCTUnwrap(
            QuickEntrySheetPromote.newSheetDraft(
                title: "对话沉淀",
                sourceText: "结论：先做离线优先。",
                table: nil,
                existingPaths: []
            )
        )
        let schema = try XCTUnwrap(draft.payload["schema"] as? [String: Any])
        let columns = try XCTUnwrap(schema["columns"] as? [[String: Any]])
        XCTAssertEqual(columns.count, 1)
        XCTAssertEqual(columns[0]["name"] as? String, "内容")
        XCTAssertEqual(columns[0]["type"] as? String, "text")
        let rows = try XCTUnwrap(draft.payload["rows"] as? [[String: Any]])
        XCTAssertEqual(rows[0]["c1"] as? String, "结论：先做离线优先。")
    }

    func testNewSheetPathAvoidsCollision() throws {
        let draft = try XCTUnwrap(
            QuickEntrySheetPromote.newSheetDraft(
                title: "Q4 渠道台账",
                sourceText: "正文",
                table: nil,
                existingPaths: ["Q4-渠道台账.qtable.json"]
            )
        )
        XCTAssertEqual(draft.path, "Q4-渠道台账-2.qtable.json")
    }

    func testAppendPlanAddsMissingColumnsAndMapsExistingOnes() throws {
        let plan = try XCTUnwrap(
            QuickEntrySheetPromote.appendPlan(
                sourceText: "",
                table: table(
                    columns: ["名称", "金额", "备注"],
                    rows: [
                        ["甲", "1200", "重点"],
                        ["乙", "800", "常规"],
                    ]
                ),
                targetColumns: [
                    ["column_id": "name", "name": "名称", "type": "text"],
                    ["column_id": "amount", "name": "金额", "type": "number"],
                ]
            )
        )
        XCTAssertEqual(plan.sourceRows, 2)
        XCTAssertEqual(plan.addedColumns, 1)
        XCTAssertEqual(plan.ops.count, 2)
        let addColumn = try XCTUnwrap(plan.ops.first)
        XCTAssertEqual(addColumn["op"] as? String, "add_column")
        let column = try XCTUnwrap(addColumn["column"] as? [String: Any])
        XCTAssertEqual(column["column_id"] as? String, "c_3")
        XCTAssertEqual(column["name"] as? String, "备注")
        XCTAssertEqual(column["type"] as? String, "text")

        let insert = try XCTUnwrap(plan.ops.last)
        XCTAssertEqual(insert["op"] as? String, "insert_rows")
        let rows = try XCTUnwrap(insert["rows"] as? [[String: Any]])
        XCTAssertEqual(rows[0]["name"] as? String, "甲")
        XCTAssertEqual(rows[0]["amount"] as? String, "1200")
        XCTAssertEqual(rows[0]["c_3"] as? String, "重点")
    }

    func testColumnTypeInference() {
        XCTAssertEqual(QuickEntrySheetPromote.inferColumnType(["true", "false"]), "checkbox")
        XCTAssertEqual(QuickEntrySheetPromote.inferColumnType(["2026-12-10", "2026/12/11"]), "date")
        XCTAssertEqual(QuickEntrySheetPromote.inferColumnType(["1", "2.5"]), "number")
        XCTAssertEqual(QuickEntrySheetPromote.inferColumnType(["¥1,200", "¥800"]), "currency")
        XCTAssertEqual(QuickEntrySheetPromote.inferColumnType(["甲", "乙"]), "text")
    }
}
