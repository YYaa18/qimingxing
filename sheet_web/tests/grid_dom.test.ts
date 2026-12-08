/** @vitest-environment jsdom */
import { beforeAll, describe, expect, it, vi } from "vitest";

import { buildFixture } from "../src/fixtures";
import { VirtualSheetGrid } from "../src/grid";

class FakeResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

beforeAll(() => {
  Object.defineProperty(globalThis, "ResizeObserver", {
    value: FakeResizeObserver,
    configurable: true,
  });
  if (!globalThis.requestAnimationFrame) {
    Object.defineProperty(globalThis, "requestAnimationFrame", {
      value: (callback: FrameRequestCallback) =>
        window.setTimeout(() => callback(performance.now()), 0),
      configurable: true,
    });
  }
  if (!globalThis.cancelAnimationFrame) {
    Object.defineProperty(globalThis, "cancelAnimationFrame", {
      value: (handle: number) => window.clearTimeout(handle),
      configurable: true,
    });
  }
});

function mount(clientHeight = 400) {
  document.body.innerHTML = '<div id="root"></div>';
  const root = document.getElementById("root") as HTMLElement;
  const onSelectionChange = vi.fn();
  const onOpenRow = vi.fn();
  const onEditCell = vi.fn();
  const onOpenDoc = vi.fn();
  const grid = new VirtualSheetGrid(root, { onSelectionChange, onOpenRow, onEditCell, onOpenDoc });
  const scroll = root.querySelector(".grid-scroll") as HTMLElement;
  Object.defineProperty(scroll, "clientHeight", {
    value: clientHeight,
    configurable: true,
  });
  return { root, scroll, grid, onSelectionChange, onOpenRow, onEditCell, onOpenDoc };
}

describe("VirtualSheetGrid", () => {
  it("renders a sticky header and virtual rows", () => {
    const { root, grid } = mount();
    grid.setData(buildFixture(10, 8));

    expect(root.querySelectorAll(".grid-header-cell")).toHaveLength(9);
    expect(root.querySelectorAll(".grid-row")).toHaveLength(10);
    expect(root.querySelector(".grid-row")?.getAttribute("style")).toContain("top:0px");
    expect(grid.getSampleRows(2)).toHaveLength(2);
  });

  it("selects cells and opens row details from the row index", () => {
    const { root, grid, onSelectionChange, onOpenRow } = mount();
    grid.setData(buildFixture(10, 8));

    const cell = root.querySelector<HTMLElement>('.grid-cell[data-column-id="name"]');
    expect(cell).not.toBeNull();
    cell?.click();
    expect(grid.getSelection().row_ids).toEqual(["r000001"]);
    expect(grid.getSelection().column_ids).toEqual(["name"]);
    expect(onSelectionChange).toHaveBeenCalled();

    root.querySelector<HTMLElement>(".grid-cell.row-index")?.click();
    expect(onOpenRow).toHaveBeenCalledWith("r000001");
  });

  it("renders doc chip labels and keeps double click available for editing", () => {
    vi.useFakeTimers();
    const { root, grid, onOpenDoc } = mount();
    const payload = buildFixture(1, 1);
    payload.schema.columns = [
      { column_id: "linked_doc", name: "关联文档", type: "wikilink" },
    ];
    payload.rows = [
      { row_id: "r1", linked_doc: "[[docs/project.md|项目说明]]" },
    ];
    grid.setData(payload);

    const chip = root.querySelector<HTMLButtonElement>(".cell-doc-chip");
    expect(chip?.textContent).toBe("项目说明");
    expect(chip?.dataset.docTarget).toBe("docs/project.md");

    chip?.click();
    expect(onOpenDoc).not.toHaveBeenCalled();
    vi.advanceTimersByTime(221);
    expect(onOpenDoc).toHaveBeenCalledWith("docs/project.md");

    onOpenDoc.mockClear();
    chip?.click();
    chip?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    vi.advanceTimersByTime(221);
    expect(onOpenDoc).not.toHaveBeenCalled();
    expect(root.querySelector(".cell-editor")).not.toBeNull();
    vi.useRealTimers();
  });

  it("filters rows through search and re-renders the viewport", async () => {
    const { root, scroll, grid } = mount();
    grid.setData(buildFixture(1000, 8));

    grid.setSearch("项目 001");
    expect(grid.getRows()).toHaveLength(1);
    expect(root.querySelectorAll(".grid-row")).toHaveLength(1);

    grid.setData(buildFixture(1000, 8));
    scroll.scrollTop = 3600;
    scroll.dispatchEvent(new Event("scroll"));
    await new Promise((resolve) => window.setTimeout(resolve, 20));

    const rendered = root.querySelectorAll(".grid-row").length;
    expect(rendered).toBeGreaterThan(5);
    expect(rendered).toBeLessThan(40);
    expect(root.querySelector(".grid-row")?.getAttribute("style")).not.toContain("top:0px");
  });

  it("sorts from the header and shows the direction indicator", () => {
    const { root, grid } = mount();
    grid.setData(buildFixture(10, 8));

    const indicator = () =>
      root.querySelector(
        '.grid-header-cell[data-column-id="amount"] .sort-indicator'
      )?.textContent;
    root
      .querySelector<HTMLElement>('.grid-header-cell[data-column-id="amount"]')
      ?.click();
    expect(indicator()).toBe("↑");
    root
      .querySelector<HTMLElement>('.grid-header-cell[data-column-id="amount"]')
      ?.click();
    expect(indicator()).toBe("↓");
  });

  it("opens an inline editor and emits a cell update", () => {
    const { root, grid, onEditCell } = mount();
    grid.setData(buildFixture(10, 8));

    const cell = root.querySelector<HTMLElement>(
      '.grid-cell[data-row-id="r000001"][data-column-id="name"]'
    );
    expect(cell).not.toBeNull();
    cell?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    const editor = root.querySelector<HTMLInputElement>(".cell-editor");
    expect(editor).not.toBeNull();

    editor!.value = "新项目名";
    editor!.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", bubbles: true })
    );
    expect(onEditCell).toHaveBeenCalledWith("r000001", "name", "新项目名");
    expect(root.querySelector(".cell-editor")).toBeNull();
  });

  it("commits a select edit from the custom dropdown", () => {
    const { root, grid, onEditCell } = mount();
    grid.setData(buildFixture(10, 8));

    const cell = root.querySelector<HTMLElement>(
      '.grid-cell[data-row-id="r000001"][data-column-id="status"]'
    );
    cell?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    const editor = root.querySelector<HTMLButtonElement>("button.cell-select-editor");
    expect(editor).not.toBeNull();
    expect(editor?.getAttribute("aria-expanded")).toBe("true");

    const option = document.querySelector<HTMLButtonElement>(
      '.cell-select-option[data-value="已完成"]'
    );
    expect(option).not.toBeNull();
    option?.click();
    expect(onEditCell).toHaveBeenCalledWith("r000001", "status", "已完成");
    expect(root.querySelector(".cell-editor")).toBeNull();
    expect(document.querySelector(".cell-select-menu")).toBeNull();
  });

  it("supports keyboard selection and escape in the custom dropdown", () => {
    const { root, grid, onEditCell } = mount();
    grid.setData(buildFixture(10, 8));

    const cell = root.querySelector<HTMLElement>(
      '.grid-cell[data-row-id="r000001"][data-column-id="status"]'
    );
    cell?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    const editor = root.querySelector<HTMLButtonElement>("button.cell-select-editor");
    expect(editor).not.toBeNull();
    expect(document.querySelector(".cell-select-menu")).not.toBeNull();
    editor?.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    editor?.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    expect(onEditCell).toHaveBeenCalledWith("r000001", "status", "未开始");

    onEditCell.mockClear();
    root
      .querySelector<HTMLElement>(
        '.grid-cell[data-row-id="r000001"][data-column-id="status"]'
      )
      ?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    const reopened = root.querySelector<HTMLButtonElement>("button.cell-select-editor");
    reopened?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(onEditCell).not.toHaveBeenCalled();
    expect(document.querySelector(".cell-select-menu")).toBeNull();
  });

  it("does not open an editor in read-only mode", () => {
    const { root, grid, onEditCell } = mount();
    grid.setData({ ...buildFixture(10, 8), read_only: true });

    const cell = root.querySelector<HTMLElement>(
      '.grid-cell[data-row-id="r000001"][data-column-id="name"]'
    );
    cell?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    expect(root.querySelector(".cell-editor")).toBeNull();
    expect(onEditCell).not.toHaveBeenCalled();
  });

  it("renders + 添加列 header button and interactive empty-table actions", () => {
    const root = document.createElement("div");
    document.body.appendChild(root);
    const onAddColumn = vi.fn();
    const onAddRow = vi.fn();
    const onAskAI = vi.fn();
    const grid = new VirtualSheetGrid(root, {
      onSelectionChange: vi.fn(),
      onOpenRow: vi.fn(),
      onAddColumn,
      onAddRow,
      onAskAI,
    });
    const emptyPayload = { ...buildFixture(1, 3), rows: [] };
    grid.setData(emptyPayload);

    const addColBtn = root.querySelector<HTMLButtonElement>(".grid-header-add-col");
    expect(addColBtn).not.toBeNull();
    addColBtn?.click();
    expect(onAddColumn).toHaveBeenCalledTimes(1);

    const addRowBtn = root.querySelector<HTMLButtonElement>('[data-empty-action="add-row"]');
    const aiBtn = root.querySelector<HTMLButtonElement>('[data-empty-action="ask-ai"]');
    expect(addRowBtn).not.toBeNull();
    expect(aiBtn).not.toBeNull();
    addRowBtn?.click();
    aiBtn?.click();
    expect(onAddRow).toHaveBeenCalledTimes(1);
    expect(onAskAI).toHaveBeenCalledTimes(1);
  });

  it("toggles checkbox on single click without double toggling on dblclick", () => {
    const { root, grid, onEditCell } = mount();
    const fixture = buildFixture(4, 9);
    grid.setData(fixture);

    const checkboxCell = root.querySelector<HTMLElement>(
      '.grid-cell[data-row-id="r000001"][data-column-id="done"]'
    );
    expect(checkboxCell).not.toBeNull();
    const initial = Boolean(fixture.rows[0].done);

    checkboxCell?.click();
    expect(onEditCell).toHaveBeenCalledTimes(1);
    expect(onEditCell).toHaveBeenCalledWith("r000001", "done", !initial);

    checkboxCell?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    expect(onEditCell).toHaveBeenCalledTimes(1);
  });

  it("uses Chinese field type labels in header tooltips and supports dblclick column edit", () => {
    const root = document.createElement("div");
    document.body.appendChild(root);
    const onEditColumn = vi.fn();
    const grid = new VirtualSheetGrid(root, {
      onSelectionChange: vi.fn(),
      onOpenRow: vi.fn(),
      onEditColumn,
    });
    grid.setData(buildFixture(3, 5));

    const amountHeader = root.querySelector<HTMLElement>(
      '.grid-header-cell[data-column-id="amount"]'
    );
    expect(amountHeader).not.toBeNull();
    expect(amountHeader?.getAttribute("title")).toContain("货币");
    expect(amountHeader?.getAttribute("title")).not.toContain("currency");

    amountHeader?.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    expect(onEditColumn).toHaveBeenCalledWith("amount");
  });

  it("renders attachment cells as clickable chips and supports inline upload", () => {
    const root = document.createElement("div");
    document.body.appendChild(root);
    const onOpenAttachment = vi.fn();
    const onPickAttachment = vi.fn();
    const grid = new VirtualSheetGrid(root, {
      onSelectionChange: vi.fn(),
      onOpenRow: vi.fn(),
      onOpenAttachment,
      onPickAttachment,
    });
    const base = buildFixture(2, 2);
    base.schema.columns.push({
      column_id: "att",
      name: "附件",
      type: "attachment",
    });
    base.rows[0].att = [
      {
        asset_id: "asset_1",
        name: "验收附件.txt",
        size: 79,
        mime: "text/plain",
      },
    ];
    base.rows[1].att = [];
    grid.setData(base);

    const chip = root.querySelector<HTMLButtonElement>(
      '.grid-cell[data-row-id="r000001"][data-column-id="att"] .cell-att-chip'
    );
    expect(chip).not.toBeNull();
    expect(chip?.textContent).toContain("验收附件.txt");
    chip?.click();
    expect(onOpenAttachment).toHaveBeenCalledWith("asset_1", "验收附件.txt");

    const addEmpty = root.querySelector<HTMLButtonElement>(
      '.grid-cell[data-row-id="r000002"][data-column-id="att"] .cell-att-add.is-empty'
    );
    expect(addEmpty).not.toBeNull();
    addEmpty?.click();
    expect(onPickAttachment).toHaveBeenCalledWith("r000002", "att");
  });
});
