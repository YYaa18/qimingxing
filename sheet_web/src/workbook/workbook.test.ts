// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { parseClipboardHTML, parseClipboardTSV, serializeRangeToHTML } from "./clipboard";
import { OfflineFormulaEngine } from "./formula_adapter";
import { WorkbookGridRenderer } from "./grid_renderer";
import {
  MergeIndex,
  WorkbookModel,
  colToLetters,
  lettersToCol,
  parseA1Range,
  type WorkbookPayload,
} from "./model";

function samplePayload(): WorkbookPayload {
  return {
    kind: "workbook",
    sheet_path: "budget.qsheet.json",
    title: "Q1 预算",
    revision: "rev1",
    active_sheet: "s1",
    sheets: [
      {
        sheet_id: "s1",
        name: "总预算",
        row_count: 20,
        col_count: 10,
        frozen: { rows: 1, cols: 0 },
        col_widths: {},
        row_heights: {},
        merges: [{ r1: 0, c1: 0, r2: 0, c2: 3 }],
        cells: {
          "0:0": { v: "2026 Q1 预算" },
          "1:0": { v: "研发部" },
          "1:1": { v: 100 },
          "1:2": { v: 250 },
          "1:3": { f: "=SUM(B2:C2)" },
          "2:3": { f: "=IF(D2>300, \"超标\", \"正常\")" },
        },
      },
      {
        sheet_id: "s2",
        name: "汇总",
        row_count: 10,
        col_count: 5,
        frozen: { rows: 0, cols: 0 },
        col_widths: {},
        row_heights: {},
        merges: [],
        cells: {
          "0:0": { f: "='总预算'!D2 * 2" },
        },
      },
    ],
    styles: {},
  };
}

describe("WorkbookModel & MergeIndex", () => {
  it("converts A1 coordinates and expands ranges across merges", () => {
    expect(colToLetters(0)).toBe("A");
    expect(colToLetters(26)).toBe("AA");
    expect(lettersToCol("AA")).toBe(26);
    const parsed = parseA1Range("'总预算'!B2:D5");
    expect(parsed?.sheet).toBe("总预算");
    expect(parsed?.range).toEqual({ r1: 1, c1: 1, r2: 4, c2: 3 });

    const idx = new MergeIndex([{ r1: 0, c1: 0, r2: 0, c2: 3 }]);
    expect(idx.isOrigin(0, 0)).toBe(true);
    expect(idx.isCovered(0, 2)).toBe(true);
    expect(idx.expandRange({ r1: 0, c1: 2, r2: 1, c2: 2 })).toEqual({
      r1: 0,
      c1: 0,
      r2: 1,
      c2: 3,
    });
  });

  it("supports merge, unmerge, and undo/redo", () => {
    const model = new WorkbookModel(samplePayload());
    expect(model.mergeRange({ r1: 3, c1: 0, r2: 4, c2: 1 })).toBe(true);
    expect(model.activeSheet.merges).toHaveLength(2);
    expect(model.undo()).toBe(true);
    expect(model.activeSheet.merges).toHaveLength(1);
    expect(model.redo()).toBe(true);
    expect(model.unmergeRange({ r1: 3, c1: 0, r2: 4, c2: 1 })).toBe(true);
    expect(model.activeSheet.merges).toHaveLength(1);
  });

  it("maps legacy light workbook backgrounds to theme tokens", () => {
    const payload = samplePayload();
    payload.styles = {
      st_title: { bg: "#F5F6F8" },
      st_header: { bg: "#F0F2F5" },
      st_summary: { bg: "#FAFBFD" },
      st_custom: { bg: "#123456" },
    };
    const model = new WorkbookModel(payload);
    expect(model.data.styles.st_title.bg).toBe("var(--surface)");
    expect(model.data.styles.st_header.bg).toBe("var(--grid-header-bg)");
    expect(model.data.styles.st_summary.bg).toBe("var(--surface-list)");
    expect(model.data.styles.st_custom.bg).toBe("#123456");
  });

  it("preserves the drag anchor when a selection crosses a merged title", () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const renderer = new WorkbookGridRenderer(container, {
      onSelect: () => {},
      onEditCommit: () => {},
      onColResize: () => {},
    });
    const payload = samplePayload();
    const sheet = payload.sheets[0];
    const engine = new OfflineFormulaEngine();
    engine.rebuild(payload);
    renderer.render(sheet, payload.styles, new MergeIndex(sheet.merges), engine, false);

    renderer.setSelection({ r1: 2, c1: 2, r2: 2, c2: 2 });
    renderer.setSelection(
      { r1: 2, c1: 2, r2: 0, c2: 2 },
      { preserveAnchor: true },
    );
    renderer.setSelection(
      { r1: 2, c1: 2, r2: 4, c2: 2 },
      { preserveAnchor: true },
    );

    expect(renderer.getSelection()).toEqual({ r1: 2, c1: 2, r2: 4, c2: 2 });
    renderer.destroy();
    container.remove();
  });
});

describe("OfflineFormulaEngine", () => {
  it("evaluates SUM, IF, and cross-sheet references", () => {
    const engine = new OfflineFormulaEngine();
    engine.rebuild(samplePayload());
    expect(engine.evaluateCell("s1", 1, 3)).toBe(350);
    expect(engine.evaluateCell("s1", 2, 3)).toBe("超标");
    expect(engine.evaluateCell("s2", 0, 0)).toBe(700);
  });
});

describe("Workbook clipboard HTML/TSV codec", () => {
  it("parses rowspan/colspan from HTML table and roundtrips HTML", () => {
    const html = `<table><tr><th colspan="2">季度</th></tr><tr><td>Q1</td><td>120</td></tr></table>`;
    const parsed = parseClipboardHTML(html);
    expect(parsed?.merges).toEqual([{ r1: 0, c1: 0, r2: 0, c2: 1 }]);
    expect(parsed?.cells.map((c) => c.value)).toEqual(["季度", "Q1", "120"]);

    const tsv = parseClipboardTSV("A\tB\n1\t2\n");
    expect(tsv.cells).toHaveLength(4);

    const payload = samplePayload();
    const outHtml = serializeRangeToHTML(
      payload.sheets[0],
      { r1: 0, c1: 0, r2: 0, c2: 3 },
      (r, c) => (r === 0 && c === 0 ? "2026 Q1 预算" : ""),
    );
    expect(outHtml).toContain('colspan="4"');
  });
});

describe("Workbook row/col mutations, skins, and markdown export", () => {
  it("inserts and deletes rows/cols while shifting cells and merges with undo", async () => {
    const { applyWorkbookSkin } = await import("./skins");
    const { toMarkdownTable } = await import("../core/context_menu");

    const model = new WorkbookModel(samplePayload());
    model.insertRow(1);
    expect(model.activeSheet.cells["2:0"]?.v).toBe("研发部");
    model.deleteRow(1);
    expect(model.activeSheet.cells["1:0"]?.v).toBe("研发部");

    model.insertCol(1);
    expect(model.activeSheet.cells["1:2"]?.v).toBe(100);
    expect(model.undo()).toBe(true);
    expect(model.activeSheet.cells["1:1"]?.v).toBe(100);

    // Apply finance skin and verify single-step undo restores styles
    const ok = applyWorkbookSkin(model, "finance");
    expect(ok).toBe(true);
    const headerStyleId = model.activeSheet.cells["0:0"]?.s;
    expect(headerStyleId).toBeTruthy();
    expect(model.data.styles[headerStyleId!]?.bold).toBe(true);
    expect(model.undo()).toBe(true);
    expect(model.activeSheet.cells["0:0"]?.s).toBeUndefined();

    // Markdown table formatting
    const md = toMarkdownTable([["研发", "100"]], ["部门", "预算"]);
    expect(md).toContain("| 部门 | 预算 |");
    expect(md).toContain("| 研发 | 100 |");
  });
});
