import { describe, expect, it } from "vitest";
import { isValidPresentation, presentationToMarkdown } from "../presentation";
import type { SheetPresentationPayload } from "../types";

describe("sheet presentation rendering & export (E4.3–E4.5)", () => {
  it("validates structured presentation payloads safely", () => {
    expect(isValidPresentation(null)).toBe(false);
    expect(isValidPresentation({})).toBe(false);
    expect(isValidPresentation({ blocks: [] })).toBe(false);
    expect(
      isValidPresentation({
        schema_version: 1,
        request_id: "r1",
        revision: "rev1",
        scope_ref: "filtered",
        blocks: [{ kind: "sentence", text: "ok" }],
      })
    ).toBe(true);
  });

  it("exports scope, bar chart static table, edited draft, and source row IDs to Markdown", () => {
    const payload: SheetPresentationPayload = {
      schema_version: 1,
      request_id: "demo-01",
      revision: "r1",
      scope_ref: "completed",
      scope_label: "华东 · 10–12 月",
      blocks: [
        { kind: "sentence", text: "增速由 20% 降至 5%，差 15 个百分点。" },
        {
          kind: "bar_chart",
          title: "区域回款",
          items: [
            { label: "10月", value: 100, display_value: "¥100", percent: "—" },
            { label: "11月", value: 120, display_value: "¥120", percent: "+20%" },
          ],
        },
        { kind: "draft", title: "追问草稿", text: "原始草稿" },
        { kind: "source", row_ids: ["e10", "e11", "e12"] },
      ],
    };

    const md = presentationToMarkdown(payload, "华东回款分析结论", { 2: "手动修改后的追问草稿" });
    expect(md).toContain("口径：华东 · 10–12 月");
    expect(md).toContain("华东回款分析结论");
    expect(md).toContain("| 11月 | ¥120 | +20% |");
    expect(md).toContain("手动修改后的追问草稿");
    expect(md).not.toContain("原始草稿");
    expect(md).toContain("`e10`, `e11`, `e12`");
  });

  it("normalizes real-model aliases (bar_chart.data, table.columns) and strips revision noise", () => {
    const payload = {
      schema_version: 1,
      request_id: "r-alias",
      revision: "rev1",
      scope_ref: "filtered",
      scope_label: "01-项目 · revision 1d89d39a29c3",
      blocks: [
        {
          kind: "bar_chart",
          title: "构成",
          data: [{ name: "官网改版", amount: 12000, share: "48%" }],
        },
        {
          kind: "table",
          title: "明细",
          columns: ["项目", "金额"],
          rows: [{ 项目: "官网改版", 金额: 12000 }],
        },
      ],
    } as unknown as SheetPresentationPayload;

    const md = presentationToMarkdown(payload, "");
    expect(md).toContain("口径：01-项目");
    expect(md).not.toContain("1d89d39a29c3");
    expect(md).toContain("| 官网改版 | 12000 | 48% |");
    expect(md).toContain("| 项目 | 金额 |");
    expect(md).toContain("| 官网改版 | 12000 |");
  });

  it("unwraps {row_id, cells} table rows (model-01) and categories+series bar charts (model-20)", () => {
    const model01 = {
      schema_version: 1,
      request_id: "qa-1",
      revision: "r1",
      scope_ref: "all",
      blocks: [
        {
          kind: "table",
          title: "明细",
          columns: ["项目", "金额", "占比", "负责人", "状态", "计划结束日期"],
          rows: [
            { row_id: "r1", cells: ["官网改版", 12000, "48%", "张三", "已完成", "2026-12-12"] },
          ],
        },
      ],
    } as unknown as SheetPresentationPayload;
    const md01 = presentationToMarkdown(model01, "");
    expect(md01).toContain("| 官网改版 | 12000 | 48% | 张三 | 已完成 | 2026-12-12 |");

    const model20 = {
      schema_version: 1,
      request_id: "qa-20",
      revision: "r2",
      scope_ref: "all",
      blocks: [
        {
          kind: "bar_chart",
          title: "各分组的行数",
          categories: ["A", "B"],
          series: [{ name: "行数", values: [300, 300] }],
        },
      ],
    } as unknown as SheetPresentationPayload;
    const md20 = presentationToMarkdown(model20, "");
    expect(md20).toContain("| A | 300 | — |");
    expect(md20).toContain("| B | 300 | — |");
  });
});
