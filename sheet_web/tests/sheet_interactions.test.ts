/** @vitest-environment jsdom */
import fs from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it, vi } from "vitest";

import type { SheetPayload } from "../src/types";

class FakeResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

const postedMessages: Array<Record<string, unknown>> = [];

function lastMessage(type?: string): Record<string, unknown> | undefined {
  const list = type
    ? postedMessages.filter((msg) => msg.type === type)
    : postedMessages;
  return list[list.length - 1];
}

function makePayload(overrides: Partial<SheetPayload> = {}): SheetPayload {
  return {
    sheet_path: "demo.qtable.json",
    title: "测试台账",
    revision: "rev000000001",
    theme: "light",
    schema: {
      columns: [
        { column_id: "name", name: "名称", type: "text" },
        { column_id: "status", name: "状态", type: "select", options: ["待处理", "进行中", "已完成"] },
        { column_id: "amount", name: "金额", type: "currency" },
        { column_id: "done", name: "完成", type: "checkbox" },
        { column_id: "calc", name: "含税", type: "formula", formula: "=amount * 1.1" },
      ],
    },
    views: [{ view_id: "all", name: "全部", type: "table" }],
    rows: [
      { row_id: "row_1", name: "项目甲", status: "进行中", amount: "1000", done: false, calc: 1100 },
      { row_id: "row_2", name: "项目乙", status: "待处理", amount: "500", done: true, calc: 550 },
    ],
    ...overrides,
  };
}

function makeAutonomousPayload(status: string): SheetPayload {
  return makePayload({
    metadata: { preset: "autonomous_tasks" },
    schema: {
      columns: [
        { column_id: "title", name: "任务名称", type: "text" },
        { column_id: "status", name: "状态", type: "select", options: ["待办", "排队中", "执行中", "待审阅", "已完成", "失败"] },
        { column_id: "prompt", name: "执行指令", type: "long_text" },
      ],
    },
    views: [{ view_id: "all", name: "全部", type: "table" }],
    rows: [{ row_id: "row_1", title: "自主任务", status, prompt: "执行指令" }],
  });
}

function dragCardToLane(rowId: string, laneValue: string): void {
  const card = document.querySelector<HTMLElement>(`.kanban-card[data-row-id="${rowId}"]`);
  const lane = document.querySelector<HTMLElement>(`[data-kanban-lane][data-group-value="${laneValue}"]`);
  expect(card).not.toBeNull();
  expect(lane).not.toBeNull();
  const data = new Map<string, string>();
  const dataTransfer = {
    setData: (type: string, value: string) => data.set(type, value),
    getData: (type: string) => data.get(type) ?? "",
    effectAllowed: "move",
    dropEffect: "move",
  };
  const start = new Event("dragstart", { bubbles: true });
  Object.defineProperty(start, "dataTransfer", { value: dataTransfer });
  card?.dispatchEvent(start);
  const over = new Event("dragover", { bubbles: true });
  Object.defineProperty(over, "dataTransfer", { value: dataTransfer });
  lane?.dispatchEvent(over);
  const drop = new Event("drop", { bubbles: true });
  Object.defineProperty(drop, "dataTransfer", { value: dataTransfer });
  lane?.dispatchEvent(drop);
  card?.dispatchEvent(new Event("dragend", { bubbles: true }));
}

function receiveSaveSuccess(revision = "rev000000002"): void {
  window.QMXSheet?.receive({
    type: "sheet.save_result",
    ok: true,
    message: "已保存",
    revision,
  });
}

beforeAll(async () => {
  const html = fs.readFileSync(path.resolve(__dirname, "../index.html"), "utf-8");
  const bodyMatch = html.match(/<body>([\s\S]*?)<\/body>/i);
  document.body.innerHTML = bodyMatch ? bodyMatch[1] : "";

  Object.defineProperty(globalThis, "ResizeObserver", {
    value: FakeResizeObserver,
    configurable: true,
  });
  Object.defineProperty(window, "matchMedia", {
    value: () => ({
      matches: false,
      media: "",
      addEventListener: () => {},
      removeEventListener: () => {},
    }),
    configurable: true,
  });
  Object.defineProperty(window, "confirm", {
    value: () => true,
    configurable: true,
  });
  Object.defineProperty(window, "webkit", {
    value: {
      messageHandlers: {
        qmxSheet: {
          postMessage: (msg: Record<string, unknown>) => {
            postedMessages.push(msg);
          },
        },
      },
    },
    configurable: true,
  });

  await import("../src/main");
  const scroll = document.querySelector<HTMLElement>(".grid-scroll");
  if (scroll) {
    Object.defineProperty(scroll, "clientHeight", {
      value: 420,
      configurable: true,
    });
  }
});

describe("Smart Sheet button-by-button interactions", () => {
  it("marks embedded mode and loads sheet payload via bridge", () => {
    expect(document.getElementById("app")?.classList.contains("is-embedded")).toBe(true);
    expect(lastMessage("sheet.ready")).toBeTruthy();

    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });
    expect(document.querySelectorAll(".grid-row")).toHaveLength(2);
  });

  it("opens add-column drawer from + 添加列 and submits with generated column_id on Enter", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });

    const addColBtn = document.querySelector<HTMLButtonElement>(".grid-header-add-col");
    expect(addColBtn).not.toBeNull();
    addColBtn?.click();

    const fieldPanel = document.getElementById("field-panel")!;
    expect(fieldPanel.classList.contains("is-open")).toBe(true);

    // Select options must be localized in Chinese, not raw English
    const typeSelect = fieldPanel.querySelector<HTMLSelectElement>("#field-type")!;
    const optionTexts = Array.from(typeSelect.options).map((o) => o.textContent);
    expect(optionTexts).toContain("文本");
    expect(optionTexts).toContain("单选");
    expect(optionTexts).not.toContain("text");

    const nameInput = fieldPanel.querySelector<HTMLInputElement>("#field-name")!;
    nameInput.value = "预算";
    nameInput.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));

    const saveMsg = lastMessage("sheet.save_ops");
    expect(saveMsg).toBeTruthy();
    const ops = saveMsg?.ops as Array<Record<string, unknown>>;
    expect(ops[0].op).toBe("add_column");
    const col = ops[0].column as Record<string, unknown>;
    expect(col.name).toBe("预算");
    expect(String(col.column_id)).toMatch(/^c_\d+$/);

    receiveSaveSuccess();
  });

  it("disables deleting the last remaining column", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({
      type: "sheet.load",
      ...makePayload({
        schema: { columns: [{ column_id: "name", name: "名称", type: "text" }] },
      }),
    });

    document.getElementById("fields-button")?.click();
    const deleteBtn = document.querySelector<HTMLButtonElement>("[data-field-delete]");
    expect(deleteBtn).not.toBeNull();
    expect(deleteBtn?.disabled).toBe(true);
    deleteBtn?.click();
    expect(lastMessage("sheet.save_ops")).toBeUndefined();
  });

  it("supports + 新建行 with undo/redo history", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });

    document.getElementById("add-row-button")?.click();
    const insertMsg = lastMessage("sheet.save_ops");
    expect(insertMsg).toBeTruthy();
    const insertOps = insertMsg?.ops as Array<Record<string, unknown>>;
    expect(insertOps[0].op).toBe("insert_rows");
    const insertedRow = (insertOps[0].rows as Array<Record<string, unknown>>)[0];
    expect(String(insertedRow.row_id)).toMatch(/^row_\d+$/);

    receiveSaveSuccess();
    const undoBtn = document.getElementById("undo-button") as HTMLButtonElement;
    expect(undoBtn.disabled).toBe(false);

    postedMessages.length = 0;
    undoBtn.click();
    const undoMsg = lastMessage("sheet.save_ops");
    const undoOps = undoMsg?.ops as Array<Record<string, unknown>>;
    expect(undoOps[0].op).toBe("delete_rows");
    expect(undoOps[0].row_ids).toEqual([insertedRow.row_id]);

    receiveSaveSuccess();
  });

  it("makes row detail drawer fields directly editable and marks derived columns read-only", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });

    document.querySelector<HTMLElement>(".grid-cell.row-index")?.click();
    const rowDetail = document.getElementById("row-detail")!;
    expect(rowDetail.classList.contains("is-open")).toBe(true);

    // Derived formula column should show read-only badge, not an input
    expect(rowDetail.querySelector(".detail-readonly-badge")?.textContent).toBe("自动计算");
    expect(rowDetail.querySelector('[data-detail-col="calc"]')).toBeNull();

    // Text field should be directly editable
    const nameInput = rowDetail.querySelector<HTMLInputElement>(
      'input[data-detail-col="name"]'
    )!;
    expect(nameInput).not.toBeNull();
    nameInput.value = "项目甲-已更新";
    nameInput.dispatchEvent(new Event("change", { bubbles: true }));

    const saveMsg = lastMessage("sheet.save_ops");
    const ops = saveMsg?.ops as Array<Record<string, unknown>>;
    expect(ops[0].op).toBe("update_cells");
    expect(ops[0].cells).toEqual([
      { row_id: "row_1", column_id: "name", value: "项目甲-已更新" },
    ]);

    receiveSaveSuccess();
  });

  it("commits row detail select edits from the custom dropdown", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });

    document.querySelector<HTMLElement>(".grid-cell.row-index")?.click();
    const rowDetail = document.getElementById("row-detail")!;
    const selectButton = rowDetail.querySelector<HTMLButtonElement>(
      '.detail-select-editor[data-detail-col="status"]'
    );
    expect(selectButton).not.toBeNull();
    selectButton?.click();
    const option = document.querySelector<HTMLButtonElement>(
      '.cell-select-option[data-value="已完成"]'
    );
    expect(option).not.toBeNull();
    option?.click();

    const saveMsg = lastMessage("sheet.save_ops");
    const ops = saveMsg?.ops as Array<Record<string, unknown>>;
    expect(ops[0].op).toBe("update_cells");
    expect(ops[0].cells).toEqual([
      { row_id: "row_1", column_id: "status", value: "已完成" },
    ]);
    expect(document.querySelector(".cell-select-menu")).toBeNull();

    receiveSaveSuccess();
  });

  it("dispatches run intent when an autonomous card is dropped into a running lane", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makeAutonomousPayload("待办") });
    window.QMXSheet?.receive({ type: "sheet.set_render_mode", render_mode: "kanban" });

    dragCardToLane("row_1", "执行中");

    expect(lastMessage("sheet.run_row_task")?.row_id).toBe("row_1");
    expect(lastMessage("sheet.save_ops")).toBeUndefined();
  });

  it("blocks dragging a running autonomous card back to todo", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makeAutonomousPayload("执行中") });
    window.QMXSheet?.receive({ type: "sheet.set_render_mode", render_mode: "kanban" });

    dragCardToLane("row_1", "待办");

    expect(lastMessage("sheet.save_ops")).toBeUndefined();
    expect(lastMessage("sheet.run_row_task")).toBeUndefined();
    expect(document.getElementById("toast")?.textContent).toContain("请先停止");
  });

  it("dynamically toggles type-specific view config fields in Views drawer", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });

    document.querySelector<HTMLElement>("[data-view-add]")?.click();
    const viewPanel = document.getElementById("view-panel")!;
    expect(viewPanel.classList.contains("is-open")).toBe(true);

    // Default table mode hides gantt/kanban/dashboard-specific rows
    const startRow = viewPanel.querySelector("#view-start")?.closest(".field-form-row");
    expect(startRow?.classList.contains("is-visible")).toBe(false);

    // Switching to gantt reveals start/end rows
    const typeSelect = viewPanel.querySelector<HTMLSelectElement>("#view-type")!;
    typeSelect.value = "gantt";
    typeSelect.dispatchEvent(new Event("change", { bubbles: true }));
    expect(startRow?.classList.contains("is-visible")).toBe(true);

    // View list item shows Chinese label ("主表格"), not raw "table"
    expect(viewPanel.querySelector(".view-item-type")?.textContent).toContain("主表格");
    expect(viewPanel.querySelector(".view-item-type")?.textContent).not.toContain("table");
  });

  it("clears search input on Escape key", () => {
    vi.useFakeTimers();
    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });
    const search = document.getElementById("grid-search") as HTMLInputElement;
    search.value = "项目乙";
    search.dispatchEvent(new Event("input", { bubbles: true }));
    vi.advanceTimersByTime(200);
    expect(document.querySelectorAll(".grid-row")).toHaveLength(1);

    search.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(search.value).toBe("");
    expect(document.querySelectorAll(".grid-row")).toHaveLength(2);
    vi.useRealTimers();
  });

  it("provides actionable buttons in empty alt views and forwards AI button to host", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({
      type: "sheet.load",
      ...makePayload({ rows: [] }),
    });

    document
      .querySelector<HTMLElement>('[data-render-mode="dashboard"]')
      ?.click();
    const altRoot = document.getElementById("alt-view-root")!;
    expect(altRoot.querySelector('[data-alt-action="to-table"]')).not.toBeNull();
    expect(altRoot.querySelector('[data-alt-action="ask-ai"]')).not.toBeNull();

    altRoot.querySelector<HTMLButtonElement>('[data-alt-action="ask-ai"]')?.click();
    const aiMsg = lastMessage("sheet.open_ai_drawer");
    expect(aiMsg).toBeTruthy();
    expect(aiMsg?.toggle).toBe(false);

    altRoot.querySelector<HTMLButtonElement>('[data-alt-action="to-table"]')?.click();
    expect(
      document.querySelector('[data-render-mode="table"]')?.classList.contains("is-active")
    ).toBe(true);
  });

  it("auto-generates script_id when omitted in Script drawer", () => {
    postedMessages.length = 0;
    window.QMXSheet?.receive({ type: "sheet.load", ...makePayload() });

    document.getElementById("scripts-button")?.click();
    const scriptPanel = document.getElementById("script-panel")!;
    scriptPanel.querySelector<HTMLButtonElement>("[data-new-script]")?.click();

    const idInput = scriptPanel.querySelector<HTMLInputElement>("#script-id")!;
    idInput.value = "";
    scriptPanel.querySelector<HTMLButtonElement>("[data-save-script]")?.click();

    const saveScript = lastMessage("sheet.save_script");
    expect(saveScript).toBeTruthy();
    expect(String(saveScript?.script_id)).toMatch(/^script_/);
  });
});
