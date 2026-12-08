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

describe("Workbook keyboard, IME, context menu, and sheet tab interactions", () => {
  it("ignores workbook shortcuts while typing inside inputs and respects IME composition", async () => {
    const { WorkbookEngine } = await import("./workbook_engine");
    const container = document.createElement("div");
    document.body.appendChild(container);
    const toasts: string[] = [];
    const engine = new WorkbookEngine({
      postMessage: () => {},
      showToast: (text) => toasts.push(text),
    });
    engine.mount(container);
    engine.load(samplePayload() as unknown as Parameters<typeof engine.load>[0]);

    const searchInput = container.querySelector<HTMLInputElement>("#wb-search-input")!;
    expect(searchInput).not.toBeNull();

    // Pressing Cmd+B inside an input must not format cell A1
    const keyInInput = new KeyboardEvent("keydown", {
      key: "b",
      metaKey: true,
      bubbles: true,
      cancelable: true,
    });
    searchInput.dispatchEvent(keyInInput);
    expect(keyInInput.defaultPrevented).toBe(false);

    // IME composing Enter in formula bar must not commit prematurely
    const formulaInput = container.querySelector<HTMLInputElement>(".wb-formula-input")!;
    formulaInput.value = "拼音组合中";
    const imeEnter = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
    });
    Object.defineProperty(imeEnter, "isComposing", { value: true });
    formulaInput.dispatchEvent(imeEnter);
    expect(imeEnter.defaultPrevented).toBe(false);

    // Search action from native host toolbar filters cells
    const handled = engine.handleMessage({
      type: "sheet.toolbar_action",
      action: "search",
      query: "研发部",
    } as unknown as Parameters<typeof engine.handleMessage>[0]);
    expect(handled).toBe(true);
    expect(container.querySelectorAll("td.wb-cell.is-search-hit").length).toBeGreaterThan(0);

    // Deleting a sheet shows an undo-hint toast
    const closeButtons = container.querySelectorAll<HTMLButtonElement>(".wb-tab-close");
    closeButtons[1]?.click();
    expect(toasts.some((msg) => msg.includes("⌘Z"))).toBe(true);

    engine.destroy();
    container.remove();
  });

  it("cancels inactive sheet tab rename on Escape without switching active sheet", async () => {
    const { WorkbookEngine } = await import("./workbook_engine");
    const container = document.createElement("div");
    document.body.appendChild(container);
    const engine = new WorkbookEngine({
      postMessage: () => {},
      showToast: () => {},
    });
    engine.mount(container);
    engine.load(samplePayload() as unknown as Parameters<typeof engine.load>[0]);

    const tabs = container.querySelectorAll<HTMLButtonElement>(".wb-tab-label");
    expect(tabs[0]?.textContent).toBe("总预算");
    expect(tabs[1]?.textContent).toBe("汇总");

    // Double-click inactive second tab to rename, then press Escape
    tabs[1].dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    const renameInput = container.querySelector<HTMLInputElement>(".wb-tab-input")!;
    expect(renameInput).not.toBeNull();
    renameInput.value = "新名字";

    // IME composing Enter should not close rename input
    const imeEnter = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    Object.defineProperty(imeEnter, "isComposing", { value: true });
    renameInput.dispatchEvent(imeEnter);
    expect(container.querySelector(".wb-tab-input")).not.toBeNull();

    // Escape cancels rename and keeps first sheet active
    renameInput.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    expect(engine.getContextSnapshot()?.active_view).toBe("总预算");
    expect(container.querySelectorAll(".wb-tab-label")[1]?.textContent).toBe("汇总");

    engine.destroy();
    container.remove();
  });

  it("supports keyboard navigation and restores focus in SheetContextMenu", async () => {
    const { SheetContextMenu } = await import("../core/context_menu");
    const trigger = document.createElement("button");
    document.body.appendChild(trigger);
    trigger.focus();

    const menu = new SheetContextMenu();
    let clicked = "";
    menu.show(40, 40, [
      { type: "item", label: "第一项", onSelect: () => { clicked = "1"; } },
      { type: "item", label: "禁用项", disabled: true, onSelect: () => { clicked = "2"; } },
      { type: "item", label: "第三项", onSelect: () => { clicked = "3"; } },
    ]);

    const items = Array.from(document.querySelectorAll<HTMLButtonElement>(".qmx-context-item"));
    expect(document.activeElement).toBe(items[0]);

    // ArrowDown skips disabled item and moves to item 3
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true }));
    expect(document.activeElement).toBe(items[2]);

    // Escape closes menu and restores focus to trigger
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    expect(document.querySelector(".qmx-context-menu")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(clicked).toBe("");
    trigger.remove();
  });

  it("selects entire row or column when right-clicking headers", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const renderer = new WorkbookGridRenderer(container, {
      onSelect: () => {},
      onEditCommit: () => {},
      onColResize: () => {},
      onContextMenu: () => {},
    });
    const payload = samplePayload();
    const sheet = payload.sheets[0];
    const engine = new OfflineFormulaEngine();
    engine.rebuild(payload);
    renderer.render(sheet, payload.styles, new MergeIndex(sheet.merges), engine, false);

    // Right-click row header 3 (index 2)
    const rowHeader = container.querySelector<HTMLElement>('th.wb-row-header[data-row="2"]')!;
    rowHeader.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }));
    expect(renderer.getSelection()).toEqual({ r1: 2, c1: 0, r2: 2, c2: 9 });

    // Right-click col header C (index 2)
    const colHeader = container.querySelector<HTMLElement>('th.wb-col-header[data-col="2"]')!;
    colHeader.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }));
    expect(renderer.getSelection()).toEqual({ r1: 0, c1: 2, r2: 19, c2: 2 });

    renderer.destroy();
    container.remove();
  });
});
