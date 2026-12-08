import type { WorkbookSheet } from "./model";

export interface SheetTabsCallbacks {
  onSelect: (sheetId: string) => void;
  onAdd: () => void;
  onRename: (sheetId: string, newName: string) => void;
  onCancelRename?: () => void;
  onDelete: (sheetId: string) => void;
}

export class SheetTabsBar {
  private readonly root: HTMLElement;
  private readonly callbacks: SheetTabsCallbacks;
  private readonly statsEl: HTMLSpanElement;

  constructor(container: HTMLElement, callbacks: SheetTabsCallbacks) {
    this.root = document.createElement("div");
    this.root.className = "wb-tabs-bar";
    this.root.setAttribute("role", "tablist");
    this.statsEl = document.createElement("span");
    this.statsEl.className = "wb-selection-stats";
    this.callbacks = callbacks;
    container.appendChild(this.root);
  }

  setSelectionStats(text: string): void {
    this.statsEl.textContent = text;
  }

  render(sheets: WorkbookSheet[], activeSheetId: string, readOnly: boolean): void {
    this.root.innerHTML = "";
    const list = document.createElement("div");
    list.className = "wb-tabs-list";

    for (const sheet of sheets) {
      const tab = document.createElement("div");
      tab.className = `wb-tab${sheet.sheet_id === activeSheetId ? " is-active" : ""}`;
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(sheet.sheet_id === activeSheetId));
      tab.dataset.sheetId = sheet.sheet_id;

      const label = document.createElement("button");
      label.type = "button";
      label.className = "wb-tab-label";
      label.textContent = sheet.name;
      label.addEventListener("click", () => this.callbacks.onSelect(sheet.sheet_id));
      if (!readOnly) {
        label.addEventListener("dblclick", (e) => {
          e.stopPropagation();
          this.beginInlineRename(tab, sheet);
        });
      }
      tab.appendChild(label);

      if (!readOnly && sheets.length > 1) {
        const del = document.createElement("button");
        del.type = "button";
        del.className = "wb-tab-close";
        del.textContent = "×";
        del.title = `删除工作表「${sheet.name}」`;
        del.addEventListener("click", (e) => {
          e.stopPropagation();
          this.callbacks.onDelete(sheet.sheet_id);
        });
        tab.appendChild(del);
      }

      list.appendChild(tab);
    }

    if (!readOnly) {
      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "wb-tab-add";
      addBtn.textContent = "+";
      addBtn.title = "新建工作表";
      addBtn.addEventListener("click", () => this.callbacks.onAdd());
      list.appendChild(addBtn);
    }

    this.root.append(list, this.statsEl);
  }

  private beginInlineRename(tab: HTMLElement, sheet: WorkbookSheet): void {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "wb-tab-input";
    input.value = sheet.name;
    tab.innerHTML = "";
    tab.appendChild(input);
    input.focus();
    input.select();

    let settled = false;
    let cancelled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      const next = input.value.trim();
      if (cancelled || !next || next === sheet.name) {
        if (this.callbacks.onCancelRename) {
          this.callbacks.onCancelRename();
        } else {
          this.callbacks.onSelect(sheet.sheet_id);
        }
        return;
      }
      this.callbacks.onRename(sheet.sheet_id, next);
    };
    input.addEventListener("blur", finish);
    input.addEventListener("keydown", (e) => {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") {
        e.preventDefault();
        finish();
      } else if (e.key === "Escape") {
        e.preventDefault();
        cancelled = true;
        finish();
      }
    });
  }

  destroy(): void {
    this.root.remove();
  }
}
