import { describe, expect, it } from "vitest";

import {
  formatProposalOp,
  proposalHighlights,
  proposalOpLines,
} from "../src/proposals";

describe("formatProposalOp", () => {
  it("formats common table operations", () => {
    expect(
      formatProposalOp({ op: "add_column", column: { name: "AI 风险研判" } })
    ).toBe("新增列「AI 风险研判」");
    expect(
      formatProposalOp({ op: "update_cells", cells: [{}, {}] })
    ).toBe("更新 2 个单元格");
    expect(formatProposalOp({ op: "delete_rows", row_ids: ["r1", "r2"] })).toBe(
      "删除 2 行"
    );
    expect(
      formatProposalOp({ op: "set_view", view: { name: "进行中" } })
    ).toBe("设置视图「进行中」");
  });

  it("falls back safely for unknown ops", () => {
    expect(formatProposalOp({ op: "something_new" })).toBe("操作：something_new");
    expect(formatProposalOp({})).toBe("未知操作");
  });

  it("renders every operation in a proposal", () => {
    const lines = proposalOpLines({
      proposal_id: "p1",
      sheet_path: "projects.qtable.json",
      base_revision: "abc",
      summary: "",
      ops: [
        { op: "add_column", column: { name: "状态" } },
        { op: "delete_rows", row_ids: ["r1"] },
      ],
      created_at: 0,
      expires_at: 0,
      status: "pending",
    });
    expect(lines).toEqual(["新增列「状态」", "删除 1 行"]);
  });

  it("extracts inline diff highlights", () => {
    const highlights = proposalHighlights([
      {
        proposal_id: "p1",
        sheet_path: "projects.qtable.json",
        base_revision: "abc",
        summary: "",
        ops: [
          {
            op: "update_cells",
            cells: [{ row_id: "r1", column_id: "name", value: "乙" }],
          },
          { op: "delete_rows", row_ids: ["r2"] },
        ],
        created_at: 0,
        expires_at: 0,
        status: "pending",
      },
    ]);
    expect(highlights.cells.has("r1!name")).toBe(true);
    expect(highlights.rows.has("r2")).toBe(true);
  });
});
