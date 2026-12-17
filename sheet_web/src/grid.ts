import {
  sharedContextMenu,
  toMarkdownTable,
  type ContextMenuItem,
} from "./core/context_menu";
import {
  isAutonomousTaskSheet,
  renderTaskActionButton,
} from "./tasks/task_controls";
import {
  closeSchedulePicker,
  openSchedulePickerPopover,
} from "./tasks/schedule_picker";
import {
  attachmentIconSvg,
  attachmentItems,
  columnWidth,
  fieldTypeIcon,
  fieldTypeLabel,
  formatAttachmentSize,
  formatCellValue,
  pillPaletteTone,
  rawCellText,
} from "./format";
import type {
  RelationTarget,
  SheetColumn,
  SheetFilter,
  SheetPayload,
  SheetRow,
  SheetSelection,
  SheetSort,
} from "./types";

export const ROW_HEIGHT = 36;
export const HEADER_HEIGHT = 40;
export const INDEX_WIDTH = 48;
const OVERSCAN = 6;
const collator = new Intl.Collator("zh-Hans", { numeric: true, sensitivity: "base" });

export interface VisibleRangeInput {
  scrollTop: number;
  viewportHeight: number;
  rowHeight: number;
  headerHeight: number;
  totalRows: number;
  overscan: number;
}

export interface VisibleRange {
  start: number;
  end: number;
}

export interface GridCallbacks {
  onSelectionChange: (selection: SheetSelection) => void;
  onOpenRow: (rowId: string) => void;
  onEditCell?: (rowId: string, columnId: string, value: unknown) => void;
  onBulkEdit?: (
    updates: Array<{ rowId: string; columnId: string; value: unknown }>,
    label: string
  ) => void;
  onAddColumn?: () => void;
  onEditColumn?: (columnId: string) => void;
  onAddRow?: () => void;
  onDeleteRow?: (rowId: string) => void;
  onAskAI?: (prefill?: string) => void;
  onClearFilters?: () => void;
  onOpenDoc?: (docTarget: string) => void;
  onOpenAttachment?: (assetId: string, name: string) => void;
  onPickAttachment?: (rowId: string, columnId: string) => void;
  onRunRowTask?: (rowId: string) => void;
  onCancelRowTask?: (rowId: string) => void;
  onToast?: (message: string) => void;
}

interface CellSelectOption {
  value: string;
  label: string;
}

interface CellSelectMenu {
  element: HTMLElement;
  anchor: HTMLElement;
  options: CellSelectOption[];
  activeIndex: number;
  onPointerDown: (event: PointerEvent) => void;
  onSelect: (value: string) => void;
}


export function computeVisibleRange(input: VisibleRangeInput): VisibleRange {
  const totalRows = Math.max(0, input.totalRows);
  if (totalRows === 0) return { start: 0, end: 0 };
  const start = Math.min(
    totalRows - 1,
    Math.max(0, Math.floor((input.scrollTop - input.headerHeight) / input.rowHeight))
  );
  const end = Math.min(
    totalRows,
    Math.max(
      start,
      Math.ceil(
        (input.scrollTop + input.viewportHeight - input.headerHeight) / input.rowHeight
      ) + input.overscan
    )
  );
  return { start, end };
}

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (character) => {
    switch (character) {
      case "&":
        return "&amp;";
      case "<":
        return "&lt;";
      case ">":
        return "&gt;";
      case '"':
        return "&quot;";
      case "'":
        return "&#39;";
      default:
        return character;
    }
  });
}

function resolveColumn(
  columns: SheetColumn[],
  requested: string
): SheetColumn | undefined {
  const key = String(requested || "").trim();
  return columns.find(
    (column) =>
      column.column_id === key ||
      column.name === key ||
      (column as unknown as { title?: string }).title === key
  );
}

function asNumber(value: unknown): number | null {
  if (typeof value === "boolean") return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string") {
    const text = value.trim();
    if (!text) return null;
    const number = Number(text);
    return Number.isFinite(number) ? number : null;
  }
  return null;
}

function isEmpty(value: unknown): boolean {
  if (value === null || value === undefined || value === "") return true;
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length === 0;
  return false;
}

function matchesFilter(value: unknown, filter: SheetFilter): boolean {
  const op = String(filter.op || "eq").toLowerCase();
  if (op === "is_empty") return isEmpty(value);
  if (op === "is_not_empty") return !isEmpty(value);
  if (op === "contains") {
    return rawCellText(value).toLocaleLowerCase().includes(
      rawCellText(filter.value).toLocaleLowerCase()
    );
  }
  if (op === "not_contains") {
    return !rawCellText(value).toLocaleLowerCase().includes(
      rawCellText(filter.value).toLocaleLowerCase()
    );
  }
  if (op === "in" || op === "not_in") {
    const candidates = Array.isArray(filter.value) ? filter.value : [filter.value];
    const hit = candidates.some((candidate) => rawCellText(candidate) === rawCellText(value));
    return op === "in" ? hit : !hit;
  }
  const leftNumber = asNumber(value);
  const rightNumber = asNumber(filter.value);
  if (leftNumber !== null && rightNumber !== null) {
    switch (op) {
      case "eq":
        return leftNumber === rightNumber;
      case "ne":
        return leftNumber !== rightNumber;
      case "gt":
        return leftNumber > rightNumber;
      case "gte":
        return leftNumber >= rightNumber;
      case "lt":
        return leftNumber < rightNumber;
      case "lte":
        return leftNumber <= rightNumber;
      default:
        return true;
    }
  }
  const left = rawCellText(value);
  const right = rawCellText(filter.value);
  switch (op) {
    case "eq":
      return left === right;
    case "ne":
      return left !== right;
    case "gt":
      return left > right;
    case "gte":
      return left >= right;
    case "lt":
      return left < right;
    case "lte":
      return left <= right;
    default:
      return true;
  }
}

export function filterRowsByFilters(
  rows: SheetRow[],
  columns: SheetColumn[],
  filters: SheetFilter[] | undefined
): SheetRow[] {
  if (!filters || filters.length === 0) return rows;
  const resolved = filters
    .map((filter) => {
      const column = resolveColumn(columns, filter.column);
      return column ? { column, filter } : null;
    })
    .filter((item): item is { column: SheetColumn; filter: SheetFilter } => item !== null);
  if (resolved.length === 0) return rows;
  return rows.filter((row) =>
    resolved.every(({ column, filter }) => matchesFilter(row[column.column_id], filter))
  );
}

export function filterRowsBySearch(
  rows: SheetRow[],
  columns: SheetColumn[],
  query: string
): SheetRow[] {
  const needle = String(query || "").trim().toLocaleLowerCase();
  if (!needle) return rows;
  return rows.filter((row) =>
    columns.some((column) =>
      rawCellText(row[column.column_id]).toLocaleLowerCase().includes(needle)
    )
  );
}

function compareValues(left: unknown, right: unknown, column: SheetColumn): number {
  if (left === null || left === undefined || left === "") {
    return right === null || right === undefined || right === "" ? 0 : 1;
  }
  if (right === null || right === undefined || right === "") return -1;
  if (column.type === "number" || column.type === "currency" || column.type === "formula") {
    const leftNumber = asNumber(left);
    const rightNumber = asNumber(right);
    if (leftNumber !== null && rightNumber !== null) return leftNumber - rightNumber;
  }
  if (column.type === "checkbox") {
    return Number(Boolean(left)) - Number(Boolean(right));
  }
  return collator.compare(rawCellText(left), rawCellText(right));
}

export function sortRows(
  rows: SheetRow[],
  columns: SheetColumn[],
  columnId: string,
  direction: "asc" | "desc"
): SheetRow[] {
  const column = resolveColumn(columns, columnId);
  if (!column) return rows;
  const factor = direction === "desc" ? -1 : 1;
  return [...rows].sort(
    (left, right) =>
      factor * compareValues(left[column.column_id], right[column.column_id], column)
  );
}

export class VirtualSheetGrid {
  private readonly root: HTMLElement;
  private readonly callbacks: GridCallbacks;
  private readonly scrollEl: HTMLElement;
  private readonly canvasEl: HTMLElement;
  private readonly headerEl: HTMLElement;
  private readonly rowsEl: HTMLElement;
  private readonly summaryEl: HTMLElement;
  private readonly emptyEl: HTMLElement;
  private columns: SheetColumn[] = [];
  private allRows: SheetRow[] = [];
  private rows: SheetRow[] = [];
  private rowIdWhitelist: Set<string> | null = null;
  private filters: SheetFilter[] = [];
  private search = "";
  private sort: { columnId: string; direction: "asc" | "desc" } | null = null;
  private activeCell: { rowId: string; columnId: string } | null = null;
  private selectionAnchor: { rowId: string; columnId: string } | null = null;
  private selecting = false;
  private selectedRowId = "";
  private readOnly = false;
  private isTaskSheet = false;
  private pendingTaskRowIds = new Set<string>();
  private relationTargets: Record<string, RelationTarget[]> = {};
  private proposedCells = new Set<string>();
  private proposedRows = new Set<string>();
  private widthOverrides = new Map<string, number>();
  private summaryModes = new Map<string, "sum" | "avg" | "max" | "min" | "count">();
  private suppressHeaderSortUntil = 0;
  private start = -1;
  private end = -1;
  private frame = 0;
  private resizeObserver: ResizeObserver | null = null;
  private docClickTimer: number | null = null;
  private selectMenu: CellSelectMenu | null = null;

  constructor(root: HTMLElement, callbacks: GridCallbacks) {
    this.root = root;
    this.callbacks = callbacks;
    this.root.classList.add("sheet-grid");
    this.root.innerHTML = `
      <div class="grid-scroll" tabindex="0" role="grid" aria-label="智能表格">
        <div class="grid-canvas">
          <div class="grid-header"></div>
          <div class="grid-rows"></div>
          <div class="grid-summary-footer hidden"></div>
        </div>
      </div>
      <div class="grid-empty hidden">当前视图没有匹配的行</div>
    `;
    this.scrollEl = this.requireElement(".grid-scroll");
    this.canvasEl = this.requireElement(".grid-canvas");
    this.headerEl = this.requireElement(".grid-header");
    this.rowsEl = this.requireElement(".grid-rows");
    this.summaryEl = this.requireElement(".grid-summary-footer");
    this.emptyEl = this.requireElement(".grid-empty");
    this.bindEvents();
  }

  setData(payload: SheetPayload): void {
    this.closeSelectMenu();
    this.columns = Array.isArray(payload.schema?.columns) ? payload.schema.columns : [];
    this.allRows = Array.isArray(payload.rows) ? payload.rows : [];
    this.rowIdWhitelist = null;
    this.filters = [];
    this.search = "";
    this.sort = null;
    this.activeCell = null;
    this.selectionAnchor = null;
    this.selecting = false;
    this.selectedRowId = "";
    this.readOnly = Boolean(payload.read_only);
    this.isTaskSheet = isAutonomousTaskSheet(payload);
    this.relationTargets = payload.relation_targets ?? {};
    this.proposedCells = new Set<string>();
    this.proposedRows = new Set<string>();
    this.scrollEl.scrollTop = 0;
    this.renderHeader();
    this.apply(false);
  }

  setPendingTaskRows(rowIds: Iterable<string>): void {
    this.pendingTaskRowIds = new Set(rowIds);
    this.renderVisible(true);
  }

  /**
   * Incrementally syncs updated rows from background polling without resetting
   * scroll position, selection, filters, or interrupting an active cell edit.
   */
  syncRowsInPlace(rows: SheetRow[]): void {
    this.allRows = Array.isArray(rows) ? rows : [];
    const hasInlineEditor = Boolean(
      this.rowsEl.querySelector("input, textarea, select")
    );
    if (hasInlineEditor || this.selectMenu !== null) {
      return;
    }
    this.apply(false);
  }

  setSearch(query: string): void {
    this.search = String(query || "");
    this.apply(false);
  }

  setReadOnly(readOnly: boolean): void {
    this.readOnly = Boolean(readOnly);
  }

  setFilters(filters: SheetFilter[] | undefined): void {
    this.filters = Array.isArray(filters) ? filters : [];
    this.apply(false);
  }

  setRowIdFilter(rowIds: string[] | null | undefined): void {
    this.rowIdWhitelist = Array.isArray(rowIds)
      ? new Set(rowIds.map((id) => String(id).trim()).filter(Boolean))
      : null;
    this.apply(true);
  }

  hasRowIdFilter(): boolean {
    return this.rowIdWhitelist !== null;
  }

  setProposalHighlights(highlights: {
    cells: Set<string>;
    rows: Set<string>;
  }): void {
    this.proposedCells = new Set(highlights.cells);
    this.proposedRows = new Set(highlights.rows);
    this.renderVisible(true);
  }

  clearSort(): void {
    this.sort = null;
    this.apply(false);
  }

  setSort(columnId: string, direction: "asc" | "desc"): void {
    const normalized = String(direction || "asc").toLowerCase() === "desc" ? "desc" : "asc";
    this.sort = columnId ? { columnId, direction: normalized } : null;
    this.apply(true);
  }

  getRows(): SheetRow[] {
    return this.rows;
  }

  getColumns(): SheetColumn[] {
    return this.columns;
  }

  getScopeState(): {
    filters: SheetFilter[];
    search: string;
    sort: SheetSort | null;
    row_ids: string[] | null;
    filtered_row_count: number;
  } {
    return {
      filters: this.filters.map((f) => ({ ...f })),
      search: this.search,
      sort: this.sort ? { column: this.sort.columnId, direction: this.sort.direction } : null,
      row_ids: this.rowIdWhitelist ? Array.from(this.rowIdWhitelist) : null,
      filtered_row_count: this.rows.length,
    };
  }

  getSelection(): SheetSelection {
    const bounds = this.selectionBounds();
    if (!bounds || !this.activeCell) {
      return { row_ids: [], column_ids: [], cell_range: "", selected_text: "" };
    }
    const selectedRows = this.rows.slice(bounds.rowStart, bounds.rowEnd + 1);
    const selectedColumns = this.columns.slice(
      bounds.columnStart,
      bounds.columnEnd + 1
    );
    const lines: string[] = [];
    for (const row of selectedRows) {
      lines.push(
        selectedColumns
          .map((column) => rawCellText(row[column.column_id]))
          .join("\t")
      );
    }
    const firstRow = selectedRows[0]?.row_id ?? "";
    const lastRow = selectedRows[selectedRows.length - 1]?.row_id ?? "";
    const firstColumn = selectedColumns[0]?.column_id ?? "";
    const lastColumn = selectedColumns[selectedColumns.length - 1]?.column_id ?? "";
    return {
      row_ids: selectedRows.map((row) => row.row_id),
      column_ids: selectedColumns.map((column) => column.column_id),
      cell_range: `${firstRow}!${firstColumn}:${lastRow}!${lastColumn}`,
      selected_text: lines.join("\n").slice(0, 4000),
    };
  }

  private selectionBounds(): {
    rowStart: number;
    rowEnd: number;
    columnStart: number;
    columnEnd: number;
  } | null {
    if (!this.activeCell) return null;
    const anchor = this.selectionAnchor ?? this.activeCell;
    const anchorRow = this.rows.findIndex((row) => row.row_id === anchor.rowId);
    const focusRow = this.rows.findIndex(
      (row) => row.row_id === this.activeCell?.rowId
    );
    const anchorColumn = this.columns.findIndex(
      (column) => column.column_id === anchor.columnId
    );
    const focusColumn = this.columns.findIndex(
      (column) => column.column_id === this.activeCell?.columnId
    );
    if (anchorRow < 0 || focusRow < 0 || anchorColumn < 0 || focusColumn < 0) {
      return null;
    }
    return {
      rowStart: Math.min(anchorRow, focusRow),
      rowEnd: Math.max(anchorRow, focusRow),
      columnStart: Math.min(anchorColumn, focusColumn),
      columnEnd: Math.max(anchorColumn, focusColumn),
    };
  }

  private setActiveCell(rowId: string, columnId: string, extend = false): void {
    const previous = this.activeCell;
    this.activeCell = { rowId, columnId };
    this.selectedRowId = rowId;
    if (
      !extend ||
      !this.selectionAnchor ||
      !previous ||
      !this.selectionAnchor.rowId ||
      !this.selectionAnchor.columnId
    ) {
      this.selectionAnchor = { rowId, columnId };
    }
    this.updateSelectionClasses();
  }

  private updateSelectionClasses(): void {
    const bounds = this.selectionBounds();
    const rowIndex = new Map(
      this.rows.map((row, index) => [row.row_id, index] as const)
    );
    const columnIndex = new Map(
      this.columns.map((column, index) => [column.column_id, index] as const)
    );
    this.rowsEl.querySelectorAll<HTMLElement>(".grid-cell[data-column-id]").forEach(
      (cell) => {
        const row = rowIndex.get(cell.dataset.rowId ?? "");
        const column = columnIndex.get(cell.dataset.columnId ?? "");
        const selected =
          Boolean(bounds) &&
          row !== undefined &&
          column !== undefined &&
          row >= (bounds?.rowStart ?? 0) &&
          row <= (bounds?.rowEnd ?? -1) &&
          column >= (bounds?.columnStart ?? 0) &&
          column <= (bounds?.columnEnd ?? -1);
        const active =
          cell.dataset.rowId === this.activeCell?.rowId &&
          cell.dataset.columnId === this.activeCell?.columnId;
        cell.classList.toggle("is-selected", selected);
        cell.classList.toggle("is-active", active);
      }
    );
    this.rowsEl.querySelectorAll<HTMLElement>(".grid-row").forEach((row) => {
      row.classList.toggle(
        "is-row-selected",
        row.dataset.rowId === this.activeCell?.rowId
      );
    });
  }

  getSampleRows(limit = 8): SheetRow[] {
    return this.rows.slice(0, Math.max(0, limit)).map((row) => {
      const sample: SheetRow = { row_id: row.row_id };
      this.columns.forEach((column) => {
        sample[column.column_id] = row[column.column_id];
      });
      return sample;
    });
  }

  scrollToRow(rowId: string): void {
    const index = this.rows.findIndex((row) => row.row_id === rowId);
    if (index < 0) return;
    const targetTop = HEADER_HEIGHT + index * ROW_HEIGHT;
    this.scrollEl.scrollTop = Math.max(
      0,
      targetTop - Math.max(0, (this.scrollEl.clientHeight - ROW_HEIGHT) / 2)
    );
    this.activeCell = {
      rowId,
      columnId: this.columns[0]?.column_id ?? "",
    };
    this.selectionAnchor = { ...this.activeCell };
    this.selectedRowId = rowId;
    this.renderVisible(true);
    this.emitSelection();
  }

  destroy(): void {
    if (this.frame) cancelAnimationFrame(this.frame);
    if (this.docClickTimer !== null) window.clearTimeout(this.docClickTimer);
    this.closeSelectMenu();
    this.resizeObserver?.disconnect();
    this.root.innerHTML = "";
  }

  private closeSelectMenu(): void {
    closeSchedulePicker();
    const menu = this.selectMenu;
    if (!menu) return;
    this.selectMenu = null;
    menu.anchor.setAttribute("aria-expanded", "false");
    menu.element.remove();
    document.removeEventListener("pointerdown", menu.onPointerDown, true);
  }

  private showSelectMenu(
    anchor: HTMLElement,
    options: CellSelectOption[],
    selectedValue: string,
    onSelect: (value: string) => void
  ): void {
    this.closeSelectMenu();
    const element = document.createElement("div");
    const menuId = `cell-select-menu-${Date.now()}`;
    element.className = "cell-select-menu";
    element.id = menuId;
    element.setAttribute("role", "listbox");
    element.setAttribute("aria-label", "单元格选项");
    anchor.setAttribute("aria-controls", menuId);
    anchor.setAttribute("aria-expanded", "true");

    const selectedIndex = Math.max(0, options.findIndex((option) => option.value === selectedValue));
    const buttons = options.map((option, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "cell-select-option";
      button.id = `${menuId}-${index}`;
      button.dataset.value = option.value;
      button.textContent = option.label || "未关联";
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", String(index === selectedIndex));
      button.classList.toggle("is-selected", index === selectedIndex);
      button.addEventListener("mousedown", (event) => event.preventDefault());
      button.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        this.closeSelectMenu();
        onSelect(option.value);
      });
      element.appendChild(button);
      return button;
    });

    const onPointerDown = (event: PointerEvent): void => {
      const target = event.target as Node;
      if (!element.contains(target) && !anchor.contains(target)) this.closeSelectMenu();
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    document.body.appendChild(element);
    this.selectMenu = { element, anchor, options, activeIndex: selectedIndex, onPointerDown, onSelect };

    const rect = anchor.getBoundingClientRect();
    const width = Math.max(rect.width || 180, 180);
    element.style.width = `${width}px`;
    const height = Math.min(element.scrollHeight || 240, 240);
    const left = Math.min(Math.max(8, rect.left), Math.max(8, window.innerWidth - width - 8));
    let top = rect.bottom + 3;
    if (top + height > window.innerHeight - 8) top = Math.max(8, rect.top - height - 3);
    element.style.left = `${left}px`;
    element.style.top = `${top}px`;
    if (buttons[selectedIndex]) buttons[selectedIndex].scrollIntoView?.({ block: "nearest" });
  }

  private moveSelectMenu(delta: number): void {
    const menu = this.selectMenu;
    if (!menu || menu.options.length === 0) return;
    menu.activeIndex = (menu.activeIndex + delta + menu.options.length) % menu.options.length;
    const buttons = Array.from(menu.element.querySelectorAll<HTMLButtonElement>(".cell-select-option"));
    buttons.forEach((button, index) => {
      const selected = index === menu.activeIndex;
      button.classList.toggle("is-selected", selected);
      button.setAttribute("aria-selected", String(selected));
    });
    menu.anchor.setAttribute("aria-activedescendant", buttons[menu.activeIndex]?.id ?? "");
    buttons[menu.activeIndex]?.scrollIntoView?.({ block: "nearest" });
  }

  private chooseSelectMenu(): void {
    const menu = this.selectMenu;
    if (!menu) return;
    const option = menu.options[menu.activeIndex];
    const onSelect = menu.onSelect;
    this.closeSelectMenu();
    if (option) onSelect(option.value);
  }

  private requireElement<T extends HTMLElement = HTMLElement>(selector: string): T {
    const node = this.root.querySelector(selector);
    if (!node) throw new Error(`Missing grid element: ${selector}`);
    return node as T;
  }

  private bindEvents(): void {
    this.scrollEl.addEventListener(
      "scroll",
      () => {
        if (this.frame) return;
        this.frame = requestAnimationFrame(() => {
          this.frame = 0;
          this.renderVisible(false);
        });
      },
      { passive: true }
    );

    this.headerEl.addEventListener("mousedown", (event) => {
      const resizer = (event.target as HTMLElement).closest<HTMLElement>(".grid-col-resizer");
      if (!resizer) return;
      const colId = resizer.dataset.resizeCol ?? "";
      const col = this.columns.find((c) => c.column_id === colId);
      if (!col) return;
      event.preventDefault();
      event.stopPropagation();
      const startX = event.clientX;
      const startW = this.effectiveColWidth(col);
      const onMove = (ev: MouseEvent) => {
        const next = Math.max(76, Math.min(480, Math.round(startW + (ev.clientX - startX))));
        this.widthOverrides.set(colId, next);
        this.renderHeader();
        this.renderAll();
      };
      const onUp = () => {
        this.suppressHeaderSortUntil = Date.now() + 180;
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    this.headerEl.addEventListener("click", (event) => {
      if (Date.now() < this.suppressHeaderSortUntil) return;
      if ((event.target as HTMLElement).closest(".grid-col-resizer")) return;
      const addColBtn = (event.target as HTMLElement).closest<HTMLElement>(
        ".grid-header-add-col"
      );
      if (addColBtn) {
        event.preventDefault();
        event.stopPropagation();
        this.callbacks.onAddColumn?.();
        return;
      }
      const target = (event.target as HTMLElement).closest<HTMLElement>(
        ".grid-header-cell[data-column-id]"
      );
      if (!target) return;
      const columnId = target.dataset.columnId ?? "";
      if (!columnId) return;
      const direction =
        this.sort?.columnId === columnId && this.sort.direction === "asc" ? "desc" : "asc";
      this.sort = { columnId, direction };
      this.apply(true);
    });

    this.headerEl.addEventListener("dblclick", (event) => {
      const resizer = (event.target as HTMLElement).closest<HTMLElement>(".grid-col-resizer");
      if (resizer) {
        const colId = resizer.dataset.resizeCol ?? "";
        const col = this.columns.find((c) => c.column_id === colId);
        if (col) {
          event.preventDefault();
          event.stopPropagation();
          this.autoFitColumn(col);
        }
        return;
      }
      if (this.readOnly || !this.callbacks.onEditColumn) return;
      const target = (event.target as HTMLElement).closest<HTMLElement>(
        ".grid-header-cell[data-column-id]"
      );
      if (!target) return;
      const columnId = target.dataset.columnId ?? "";
      if (!columnId) return;
      event.preventDefault();
      event.stopPropagation();
      this.callbacks.onEditColumn(columnId);
    });

    this.headerEl.addEventListener("contextmenu", (event) => {
      const target = (event.target as HTMLElement).closest<HTMLElement>(
        ".grid-header-cell[data-column-id]"
      );
      if (!target) return;
      const columnId = target.dataset.columnId ?? "";
      const column = this.columns.find((c) => c.column_id === columnId);
      if (!column) return;
      event.preventDefault();
      const items: ContextMenuItem[] = [
        {
          type: "item",
          label: "按此列升序排列",
          onSelect: () => this.setSort(columnId, "asc"),
        },
        {
          type: "item",
          label: "按此列降序排列",
          onSelect: () => this.setSort(columnId, "desc"),
        },
        {
          type: "item",
          label: "自适应列宽",
          onSelect: () => this.autoFitColumn(column),
        },
      ];
      if (!this.readOnly && this.callbacks.onEditColumn) {
        items.push(
          { type: "divider" },
          {
            type: "item",
            label: "编辑字段属性…",
            onSelect: () => this.callbacks.onEditColumn?.(columnId),
          }
        );
      }
      if (!this.readOnly && this.callbacks.onAddColumn) {
        items.push({
          type: "item",
          label: "+ 新增字段列…",
          onSelect: () => this.callbacks.onAddColumn?.(),
        });
      }
      sharedContextMenu.show(event.clientX, event.clientY, items);
    });

    this.summaryEl.addEventListener("click", (event) => {
      const cell = (event.target as HTMLElement).closest<HTMLElement>("[data-summary-col]");
      if (!cell) return;
      const colId = cell.dataset.summaryCol ?? "";
      if (!colId) return;
      const order: Array<"sum" | "avg" | "max" | "min" | "count"> = ["sum", "avg", "max", "min", "count"];
      const cur = this.summaryModes.get(colId) ?? "sum";
      const next = order[(order.indexOf(cur) + 1) % order.length];
      this.summaryModes.set(colId, next);
      this.renderSummaryFooter();
    });

    this.emptyEl.addEventListener("click", (event) => {
      const btn = (event.target as HTMLElement).closest<HTMLElement>("[data-empty-action]");
      if (!btn) return;
      const action = btn.dataset.emptyAction;
      if (action === "add-row") this.callbacks.onAddRow?.();
      else if (action === "add-col") this.callbacks.onAddColumn?.();
      else if (action === "ask-ai") {
        this.callbacks.onAskAI?.("请帮我为这张表格设计合理的字段列并生成 5 条示例数据");
      } else if (action === "clear-filter") {
        this.callbacks.onClearFilters?.();
      }
    });

    this.rowsEl.addEventListener("mousedown", (event) => {
      const cell = (event.target as HTMLElement).closest<HTMLElement>(
        ".grid-cell[data-column-id]"
      );
      if (!cell) return;
      const rowId = cell.dataset.rowId ?? "";
      const columnId = cell.dataset.columnId ?? "";
      if (!rowId || !columnId) return;
      this.scrollEl.focus({ preventScroll: true });
      this.setActiveCell(rowId, columnId, event.shiftKey);
      this.selecting = true;
      this.emitSelection();
    });

    this.rowsEl.addEventListener("mouseover", (event) => {
      if (!this.selecting) return;
      const cell = (event.target as HTMLElement).closest<HTMLElement>(
        ".grid-cell[data-column-id]"
      );
      if (!cell) return;
      const rowId = cell.dataset.rowId ?? "";
      const columnId = cell.dataset.columnId ?? "";
      if (!rowId || !columnId) return;
      this.setActiveCell(rowId, columnId, true);
      this.emitSelection();
    });

    document.addEventListener("mouseup", () => {
      this.selecting = false;
    });

    this.rowsEl.addEventListener("click", (event) => {
      const target = event.target as HTMLElement;
      const taskRunBtn = target.closest<HTMLElement>("[data-task-run]");
      if (taskRunBtn && this.callbacks.onRunRowTask) {
        const rid = (taskRunBtn.dataset.taskRun ?? "").trim();
        if (rid) {
          event.preventDefault();
          event.stopPropagation();
          this.callbacks.onRunRowTask(rid);
          return;
        }
      }
      const taskCancelBtn = target.closest<HTMLElement>("[data-task-cancel]");
      if (taskCancelBtn && this.callbacks.onCancelRowTask) {
        const rid = (taskCancelBtn.dataset.taskCancel ?? "").trim();
        if (rid) {
          event.preventDefault();
          event.stopPropagation();
          this.callbacks.onCancelRowTask(rid);
          return;
        }
      }
      const openAttachmentBtn = target.closest<HTMLElement>("[data-open-attachment]");
      if (openAttachmentBtn && !event.shiftKey && this.callbacks.onOpenAttachment) {
        const assetId = (openAttachmentBtn.dataset.openAttachment ?? "").trim();
        const name = (openAttachmentBtn.dataset.attachmentName ?? "").trim() || assetId;
        if (assetId) {
          event.preventDefault();
          event.stopPropagation();
          this.callbacks.onOpenAttachment(assetId, name);
          return;
        }
      }
      const uploadAttachmentBtn = target.closest<HTMLElement>("[data-upload-attachment]");
      if (uploadAttachmentBtn && !event.shiftKey && !this.readOnly && this.callbacks.onPickAttachment) {
        const rid = (uploadAttachmentBtn.dataset.uploadAttachment ?? "").trim();
        const cid = (uploadAttachmentBtn.dataset.attachmentColumn ?? "").trim();
        if (rid && cid) {
          event.preventDefault();
          event.stopPropagation();
          this.callbacks.onPickAttachment(rid, cid);
          return;
        }
      }
      const docChip = target.closest<HTMLElement>(".cell-doc-chip[data-doc-target]");
      if (docChip && !event.shiftKey && this.callbacks.onOpenDoc) {
        const docTarget = (docChip.dataset.docTarget ?? "").trim();
        if (docTarget) {
          event.preventDefault();
          event.stopPropagation();
          if (this.docClickTimer !== null) window.clearTimeout(this.docClickTimer);
          this.docClickTimer = window.setTimeout(() => {
            this.docClickTimer = null;
            this.callbacks.onOpenDoc?.(docTarget);
          }, 220);
          return;
        }
      }
      const openRow = target.closest<HTMLElement>("[data-role='open-row']");
      if (openRow) {
        const rowId = openRow.dataset.rowId ?? "";
        if (rowId) {
          this.selectedRowId = rowId;
          this.callbacks.onOpenRow(rowId);
          this.renderVisible(true);
        }
        return;
      }
      const cell = target.closest<HTMLElement>(".grid-cell[data-column-id]");
      if (!cell) return;
      const rowId = cell.dataset.rowId ?? "";
      const columnId = cell.dataset.columnId ?? "";
      if (!rowId || !columnId) return;
      if (
        this.activeCell?.rowId !== rowId ||
        this.activeCell?.columnId !== columnId
      ) {
        this.setActiveCell(rowId, columnId, event.shiftKey);
      }
      this.emitSelection();
      if (!this.readOnly && !event.shiftKey && this.callbacks.onEditCell) {
        const column = this.columns.find((item) => item.column_id === columnId);
        if (column?.type === "checkbox") {
          const row = this.allRows.find((item) => item.row_id === rowId);
          if (row) {
            this.callbacks.onEditCell(rowId, columnId, !Boolean(row[columnId]));
          }
        }
      }
    });

    this.scrollEl.addEventListener("copy", (event) => {
      if (this.isEditing()) return;
      const text = this.selectionAsText();
      if (!text) return;
      event.clipboardData?.setData("text/plain", text);
      event.preventDefault();
    });

    this.scrollEl.addEventListener("cut", (event) => {
      if (this.isEditing()) return;
      const text = this.selectionAsText();
      if (!text) return;
      event.clipboardData?.setData("text/plain", text);
      event.preventDefault();
      this.clearSelection("剪切");
    });

    this.scrollEl.addEventListener("paste", (event) => {
      if (this.isEditing()) return;
      const text = event.clipboardData?.getData("text/plain") ?? "";
      if (!text) return;
      event.preventDefault();
      this.pasteSelection(text);
    });

    this.rowsEl.addEventListener("dblclick", (event) => {
      if (this.docClickTimer !== null) {
        window.clearTimeout(this.docClickTimer);
        this.docClickTimer = null;
      }
      const target = event.target as HTMLElement;
      const cell = target.closest<HTMLElement>(".grid-cell[data-column-id]");
      if (cell) {
        const columnId = cell.dataset.columnId ?? "";
        const column = this.columns.find((item) => item.column_id === columnId);
        if (column?.type === "checkbox") {
          event.preventDefault();
          return;
        }
        event.preventDefault();
        this.beginEdit(cell.dataset.rowId ?? "", columnId);
        return;
      }
      const row = target.closest<HTMLElement>(".grid-row");
      const rowId = row?.dataset.rowId ?? "";
      if (rowId) this.callbacks.onOpenRow(rowId);
    });

    this.rowsEl.addEventListener("contextmenu", (event) => {
      const target = event.target as HTMLElement;
      const rowEl = target.closest<HTMLElement>(".grid-row");
      const rowId = rowEl?.dataset.rowId ?? "";
      if (!rowId) return;
      event.preventDefault();
      const cellEl = target.closest<HTMLElement>(".grid-cell[data-column-id]");
      const colId = cellEl?.dataset.columnId ?? this.columns[0]?.column_id ?? "";
      const sel = this.getSelection();
      if (!sel.row_ids.includes(rowId) && colId) {
        this.setActiveCell(rowId, colId, false);
        this.emitSelection();
      }
      const items: ContextMenuItem[] = [
        {
          type: "item",
          label: "打开行详情",
          shortcut: "Enter",
          onSelect: () => this.callbacks.onOpenRow(rowId),
        },
      ];
      if (!this.readOnly && this.callbacks.onAddRow) {
        items.push({
          type: "item",
          label: "+ 新增一行",
          onSelect: () => this.callbacks.onAddRow?.(),
        });
      }
      items.push(
        { type: "divider" },
        {
          type: "item",
          label: "复制选中区为 Markdown",
          onSelect: () => this.copySelectionAsMarkdown(rowId),
        }
      );
      if (!this.readOnly && this.callbacks.onBulkEdit) {
        items.push({
          type: "item",
          label: "清空选中单元格",
          shortcut: "⌫",
          onSelect: () => this.clearSelection("清空"),
        });
      }
      if (!this.readOnly && this.callbacks.onDeleteRow) {
        items.push(
          { type: "divider" },
          {
            type: "item",
            label: "删除这一行",
            danger: true,
            onSelect: () => this.callbacks.onDeleteRow?.(rowId),
          }
        );
      }
      sharedContextMenu.show(event.clientX, event.clientY, items);
    });

    this.scrollEl.addEventListener("keydown", (event) => this.handleKeyDown(event));

    this.resizeObserver = new ResizeObserver(() => this.renderVisible(true));
    this.resizeObserver.observe(this.root);
  }

  private isEditing(): boolean {
    return Boolean(this.rowsEl.querySelector(".cell-editor"));
  }

  private copySelectionAsMarkdown(fallbackRowId: string): void {
    const bounds = this.selectionBounds();
    const targetRows = bounds
      ? this.rows.slice(bounds.rowStart, bounds.rowEnd + 1)
      : this.rows.filter((r) => r.row_id === fallbackRowId);
    const targetCols = bounds
      ? this.columns.slice(bounds.columnStart, bounds.columnEnd + 1)
      : this.columns;
    if (targetRows.length === 0 || targetCols.length === 0) return;
    const headers = targetCols.map((c) => c.name);
    const matrix = targetRows.map((row) =>
      targetCols.map((col) =>
        col.type === "relation"
          ? this.relationDisplay(col, row[col.column_id])
          : formatCellValue(row[col.column_id], col)
      )
    );
    const md = toMarkdownTable(matrix, headers);
    if (!md) return;
    navigator.clipboard?.writeText(md).then(
      () => this.callbacks.onToast?.("已复制为 Markdown 表格"),
      () => this.callbacks.onToast?.("复制失败，请检查剪贴板权限")
    );
  }

  private selectionAsText(): string {
    const bounds = this.selectionBounds();
    if (!bounds) return "";
    const lines: string[] = [];
    for (let rowIndex = bounds.rowStart; rowIndex <= bounds.rowEnd; rowIndex += 1) {
      const row = this.rows[rowIndex];
      if (!row) continue;
      const values: string[] = [];
      for (
        let columnIndex = bounds.columnStart;
        columnIndex <= bounds.columnEnd;
        columnIndex += 1
      ) {
        const column = this.columns[columnIndex];
        if (!column) continue;
        values.push(rawCellText(row[column.column_id]));
      }
      lines.push(values.join("\t"));
    }
    return lines.join("\n");
  }

  private firstEditableColumnIndex(start: number): number {
    for (let index = start; index < this.columns.length; index += 1) {
      if (!this.isDerivedColumn(this.columns[index])) return index;
    }
    return -1;
  }

  private isDerivedColumn(column: SheetColumn | undefined): boolean {
    if (!column) return true;
    return ["formula", "lookup", "rollup", "ai", "attachment"].includes(column.type);
  }

  private coercePasteValue(raw: string, column: SheetColumn): unknown {
    const text = raw.trim();
    if (column.type === "checkbox") {
      return ["true", "1", "yes", "y", "是", "✓", "已完成", "已勾选"].includes(
        text.toLowerCase()
      );
    }
    if (!text) return "";
    if (column.type === "number") {
      const number = Number(text.replace(/[¥￥,\s]/g, ""));
      return Number.isFinite(number) ? number : text;
    }
    if (column.type === "currency") {
      const cleaned = text.replace(/[¥￥,\s]/g, "");
      return Number.isFinite(Number(cleaned)) ? cleaned : text;
    }
    if (column.type === "multi_select") {
      return text
        .split(/[、,，]/)
        .map((item) => item.trim())
        .filter(Boolean);
    }
    return raw;
  }

  private clearSelection(label: string): void {
    const bounds = this.selectionBounds();
    if (!bounds || !this.callbacks.onBulkEdit) return;
    const updates: Array<{ rowId: string; columnId: string; value: unknown }> = [];
    for (let rowIndex = bounds.rowStart; rowIndex <= bounds.rowEnd; rowIndex += 1) {
      const row = this.rows[rowIndex];
      if (!row) continue;
      for (
        let columnIndex = bounds.columnStart;
        columnIndex <= bounds.columnEnd;
        columnIndex += 1
      ) {
        const column = this.columns[columnIndex];
        if (!column || this.isDerivedColumn(column)) continue;
        updates.push({
          rowId: row.row_id,
          columnId: column.column_id,
          value: column.type === "checkbox" ? false : "",
        });
      }
    }
    if (updates.length > 0) this.callbacks.onBulkEdit(updates, label);
  }

  private pasteSelection(text: string): void {
    if (!this.callbacks.onBulkEdit || !this.activeCell) return;
    const startRow = this.rows.findIndex(
      (row) => row.row_id === this.activeCell?.rowId
    );
    const startColumn = this.columns.findIndex(
      (column) => column.column_id === this.activeCell?.columnId
    );
    if (startRow < 0 || startColumn < 0) return;
    const matrix = text
      .replace(/\r\n/g, "\n")
      .replace(/\r/g, "\n")
      .split("\n")
      .filter((line, index, lines) => line.length > 0 || index < lines.length - 1)
      .map((line) => line.split("\t"));
    if (matrix.length === 0) return;
    const updates: Array<{ rowId: string; columnId: string; value: unknown }> = [];
    for (let rowOffset = 0; rowOffset < matrix.length; rowOffset += 1) {
      const row = this.rows[startRow + rowOffset];
      if (!row) break;
      for (
        let columnOffset = 0;
        columnOffset < matrix[rowOffset].length;
        columnOffset += 1
      ) {
        const column = this.columns[startColumn + columnOffset];
        if (!column || this.isDerivedColumn(column)) continue;
        updates.push({
          rowId: row.row_id,
          columnId: column.column_id,
          value: this.coercePasteValue(matrix[rowOffset][columnOffset], column),
        });
      }
    }
    if (updates.length > 0) this.callbacks.onBulkEdit(updates, "粘贴");
  }

  private beginEdit(rowId: string, columnId: string): void {
    if (this.readOnly || !rowId || !columnId || !this.callbacks.onEditCell) return;
    const row = this.allRows.find((item) => item.row_id === rowId);
    const column = this.columns.find((item) => item.column_id === columnId);
    if (!row || !column) return;
    if (column.type === "formula" || column.type === "ai") return;
    if (column.type === "lookup" || column.type === "rollup") return;
    if (column.type === "attachment") {
      const existing = attachmentItems(row[columnId]);
      if (existing.length === 0 && this.callbacks.onPickAttachment) {
        this.callbacks.onPickAttachment(rowId, columnId);
      } else {
        this.callbacks.onOpenRow(rowId);
      }
      return;
    }
    const value = row[columnId];
    if (column.type === "checkbox") {
      this.callbacks.onEditCell(rowId, columnId, !Boolean(value));
      return;
    }
    const cell = Array.from(
      this.rowsEl.querySelectorAll<HTMLElement>(".grid-cell[data-column-id]")
    ).find(
      (item) =>
        item.dataset.rowId === rowId && item.dataset.columnId === columnId
    );
    if (!cell || cell.querySelector(".cell-editor")) return;

    const original = rawCellText(value);
    if (
      this.isTaskSheet &&
      (column.column_id === "schedule_expr" || column.name === "定时规则")
    ) {
      openSchedulePickerPopover({
        anchor: cell,
        initialValue: original,
        onApply: (rule) => {
          if (rule !== original) {
            this.callbacks.onEditCell?.(rowId, columnId, rule);
          }
        },
      });
      return;
    }
    let editor: HTMLInputElement | HTMLTextAreaElement | HTMLButtonElement;
    let currentRaw = original;
    let selectOptions: CellSelectOption[] = [];
    if (column.type === "relation") {
      const targets = this.relationTargets[columnId] ?? [];
      const blank: CellSelectOption = { value: "", label: "未关联" };
      const currentIds = Array.isArray(value)
        ? value.map((item) => rawCellText(item))
        : [rawCellText(value)];
      const currentId = currentIds[0] ?? "";
      const visibleTargets = targets.slice(0, 500);
      selectOptions = [
        blank,
        ...visibleTargets.map((target) => ({
          value: target.row_id,
          label: target.display || target.row_id,
        })),
      ];
      if (currentId && !visibleTargets.some((target) => target.row_id === currentId)) {
        selectOptions.push({ value: currentId, label: currentId });
      }
      const button = document.createElement("button");
      button.type = "button";
      button.className = "cell-editor cell-select-editor";
      button.dataset.value = currentId;
      button.textContent = selectOptions.find((option) => option.value === currentId)?.label || "未关联";
      button.setAttribute("aria-haspopup", "listbox");
      button.setAttribute("aria-expanded", "false");
      editor = button;
    } else if (column.type === "select") {
      const options = Array.isArray(column.options) ? [...column.options] : [];
      if (original && !options.includes(original)) options.unshift(original);
      selectOptions = options.map((option) => ({ value: option, label: option }));
      const button = document.createElement("button");
      button.type = "button";
      button.className = "cell-editor cell-select-editor";
      button.dataset.value = original;
      button.textContent = original;
      button.setAttribute("aria-haspopup", "listbox");
      button.setAttribute("aria-expanded", "false");
      editor = button;
    } else if (column.type === "long_text") {
      const textarea = document.createElement("textarea");
      textarea.className = "cell-editor";
      textarea.rows = 2;
      textarea.value = original;
      editor = textarea;
    } else {
      const input = document.createElement("input");
      input.className = "cell-editor";
      input.value =
        column.type === "date" ? original.slice(0, 10) : original;
      input.type =
        column.type === "date"
          ? "date"
          : column.type === "number" || column.type === "currency"
            ? "text"
            : "text";
      if (column.type === "number" || column.type === "currency") {
        input.inputMode = "decimal";
      }
      editor = input;
    }

    let done = false;
    const restore = (): void => {
      this.closeSelectMenu();
      this.renderVisible(true);
    };
    const commit = (): void => {
      if (done) return;
      done = true;
      const raw = editor instanceof HTMLButtonElement ? currentRaw : editor.value;
      if (raw === original) {
        restore();
        return;
      }
      let next: unknown = raw;
      if (column.type === "number" || column.type === "currency") {
        const cleaned = raw.replace(/[¥￥,\s]/g, "");
        if (cleaned === "") {
          next = "";
        } else if (column.type === "currency") {
          const number = Number(cleaned);
          if (!Number.isFinite(number)) {
            restore();
            return;
          }
          next = cleaned;
        } else {
          const number = Number(cleaned);
          if (!Number.isFinite(number)) {
            restore();
            return;
          }
          next = number;
        }
      } else if (column.type === "multi_select") {
        next = raw
          .split(/[、,，]/)
          .map((item) => item.trim())
          .filter(Boolean);
      }
      restore();
      this.callbacks.onEditCell?.(rowId, columnId, next);
    };
    const cancel = (): void => {
      if (done) return;
      done = true;
      restore();
    };

    if (editor instanceof HTMLButtonElement) {
      editor.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        if (this.selectMenu?.anchor === editor) {
          this.closeSelectMenu();
          return;
        }
        this.showSelectMenu(editor, selectOptions, currentRaw, (next) => {
          currentRaw = next;
          commit();
        });
      });
      editor.addEventListener("blur", commit);
      editor.addEventListener("keydown", (event: Event) => {
        const keyEvent = event as KeyboardEvent;
        if (keyEvent.key === "Escape") {
          keyEvent.preventDefault();
          keyEvent.stopPropagation();
          cancel();
          return;
        }
        if (!this.selectMenu) return;
        if (keyEvent.key === "ArrowDown" || keyEvent.key === "ArrowUp") {
          keyEvent.preventDefault();
          keyEvent.stopPropagation();
          this.moveSelectMenu(keyEvent.key === "ArrowDown" ? 1 : -1);
          return;
        }
        if (keyEvent.key === "Enter" || keyEvent.key === " ") {
          keyEvent.preventDefault();
          keyEvent.stopPropagation();
          this.chooseSelectMenu();
        }
      });
    } else {
      editor.addEventListener("blur", commit);
      editor.addEventListener("keydown", (event: Event) => {
        const keyEvent = event as KeyboardEvent;
        if (keyEvent.key === "Escape") {
          keyEvent.preventDefault();
          cancel();
          return;
        }
        if (keyEvent.key === "Enter") {
          if (editor instanceof HTMLTextAreaElement && !(keyEvent.metaKey || keyEvent.ctrlKey)) {
            return;
          }
          keyEvent.preventDefault();
          commit();
        }
      });
    }
    cell.innerHTML = "";
    cell.appendChild(editor);
    editor.focus();
    if (editor instanceof HTMLInputElement) editor.select();
    if (editor instanceof HTMLButtonElement) {
      this.showSelectMenu(editor, selectOptions, currentRaw, (next) => {
        currentRaw = next;
        commit();
      });
    }
  }

  private handleKeyDown(event: KeyboardEvent): void {
    if (
      event.target instanceof HTMLInputElement ||
      event.target instanceof HTMLTextAreaElement ||
      event.target instanceof HTMLSelectElement
    ) {
      return;
    }
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        this.moveActive(1, 0, event.shiftKey);
        break;
      case "ArrowUp":
        event.preventDefault();
        this.moveActive(-1, 0, event.shiftKey);
        break;
      case "ArrowLeft":
        event.preventDefault();
        this.moveActive(0, -1, event.shiftKey);
        break;
      case "ArrowRight":
        event.preventDefault();
        this.moveActive(0, 1, event.shiftKey);
        break;
      case "Delete":
      case "Backspace":
        event.preventDefault();
        this.clearSelection("清除");
        break;
      case "Enter":
        if (this.selectedRowId) {
          event.preventDefault();
          this.callbacks.onOpenRow(this.selectedRowId);
        }
        break;
      default:
        break;
    }
  }

  private moveActive(
    rowDelta: number,
    columnDelta: number,
    extend = false
  ): void {
    if (this.rows.length === 0 || this.columns.length === 0) return;
    const currentRowIndex = this.activeCell
      ? this.rows.findIndex((row) => row.row_id === this.activeCell?.rowId)
      : -1;
    const currentColumnIndex = this.activeCell
      ? this.columns.findIndex((column) => column.column_id === this.activeCell?.columnId)
      : -1;
    const nextRowIndex = Math.max(
      0,
      Math.min(
        this.rows.length - 1,
        (currentRowIndex < 0 ? 0 : currentRowIndex) + rowDelta
      )
    );
    const nextColumnIndex = Math.max(
      0,
      Math.min(
        this.columns.length - 1,
        (currentColumnIndex < 0 ? 0 : currentColumnIndex) + columnDelta
      )
    );
    const row = this.rows[nextRowIndex];
    const column = this.columns[nextColumnIndex];
    this.setActiveCell(row.row_id, column.column_id, extend);
    this.ensureRowVisible(nextRowIndex);
    this.renderVisible(true);
    this.emitSelection();
  }

  private ensureRowVisible(index: number): void {
    const rowTop = HEADER_HEIGHT + index * ROW_HEIGHT;
    const rowBottom = rowTop + ROW_HEIGHT;
    const viewportTop = this.scrollEl.scrollTop + HEADER_HEIGHT;
    const viewportBottom = this.scrollEl.scrollTop + this.scrollEl.clientHeight;
    if (rowTop < viewportTop) {
      this.scrollEl.scrollTop = Math.max(0, rowTop - HEADER_HEIGHT);
    } else if (rowBottom > viewportBottom) {
      this.scrollEl.scrollTop = rowBottom - this.scrollEl.clientHeight;
    }
  }

  private emitSelection(): void {
    this.callbacks.onSelectionChange(this.getSelection());
  }

  private apply(resetScroll: boolean): void {
    let rows = this.allRows;
    if (this.rowIdWhitelist !== null) {
      const allowed = this.rowIdWhitelist;
      rows = rows.filter((row) => allowed.has(row.row_id));
    }
    rows = filterRowsByFilters(rows, this.columns, this.filters);
    rows = filterRowsBySearch(rows, this.columns, this.search);
    if (this.sort) {
      rows = sortRows(rows, this.columns, this.sort.columnId, this.sort.direction);
    }
    const activeRowStillVisible =
      this.activeCell !== null &&
      rows.some((row) => row.row_id === this.activeCell?.rowId);
    if (!activeRowStillVisible) {
      this.activeCell = null;
      this.selectionAnchor = null;
      this.selecting = false;
      this.selectedRowId = "";
    } else if (
      this.selectionAnchor &&
      !rows.some((row) => row.row_id === this.selectionAnchor?.rowId)
    ) {
      this.selectionAnchor = this.activeCell;
    }
    this.rows = rows;
    this.renderHeader();
    this.renderAll();
    if (resetScroll) {
      this.start = -1;
      this.end = -1;
      this.renderVisible(true);
    }
  }

  private hasAddColumnButton(): boolean {
    return !this.readOnly && Boolean(this.callbacks.onAddColumn);
  }

  private effectiveColWidth(column: SheetColumn): number {
    const override = this.widthOverrides.get(column.column_id);
    if (override !== undefined) return override;
    const base = columnWidth(column);
    if (this.isTaskSheet) {
      if (column.column_id === "status" || column.name === "状态") {
        return Math.max(base, 148);
      }
      if (column.column_id === "schedule_enabled" || column.name === "启用定时") {
        return Math.max(base, 108);
      }
    }
    return base;
  }

  private autoFitColumn(column: SheetColumn): void {
    let maxUnits = Math.max(6, column.name.length * 2 + 4);
    const sample = this.rows.slice(0, 120);
    for (const row of sample) {
      const txt = formatCellValue(row[column.column_id], column);
      let u = 0;
      for (const ch of txt) u += ch.charCodeAt(0) > 255 ? 2 : 1;
      if (u > maxUnits) maxUnits = u;
    }
    const next = Math.max(88, Math.min(420, Math.round(maxUnits * 7.5 + 34)));
    this.widthOverrides.set(column.column_id, next);
    this.renderHeader();
    this.renderAll();
  }

  private totalWidth(): number {
    return (
      INDEX_WIDTH +
      this.columns.reduce((sum, column) => sum + this.effectiveColWidth(column), 0) +
      (this.hasAddColumnButton() ? 96 : 0)
    );
  }

  private renderHeader(): void {
    const sortColumn = this.sort?.columnId ?? "";
    const sortMark = this.sort?.direction === "desc" ? "↓" : "↑";
    const cells = [
      `<div class="grid-header-cell row-index" role="columnheader">#</div>`,
      ...this.columns.map((column, index) => {
        const width = this.effectiveColWidth(column);
        const sticky = index === 0 ? " sticky-col" : "";
        const marker = sortColumn === column.column_id ? sortMark : "";
        const icon = fieldTypeIcon(column.type);
        return `<div class="grid-header-cell${sticky}" role="columnheader" data-column-id="${escapeHtml(
          column.column_id
        )}" style="width:${width}px" title="${escapeHtml(
          `${column.name} · ${fieldTypeLabel(column.type)}${
            this.readOnly ? "" : "（单击排序，双击编辑）"
          }`
        )}">
          <span class="header-type-icon" aria-hidden="true">${escapeHtml(icon)}</span>
          <span class="header-name">${escapeHtml(column.name)}</span>
          <span class="sort-indicator">${marker}</span>
          <span class="grid-col-resizer" data-resize-col="${escapeHtml(column.column_id)}" title="拖拽调整列宽，双击自适应"></span>
        </div>`;
      }),
    ];
    if (this.hasAddColumnButton()) {
      cells.push(
        `<button class="grid-header-add-col" type="button" title="新增字段列">+ 添加列</button>`
      );
    }
    this.headerEl.innerHTML = `<div class="grid-header-row">${cells.join("")}</div>`;
  }

  private renderEmptyState(): void {
    if (this.rows.length > 0) {
      this.emptyEl.classList.add("hidden");
      this.emptyEl.classList.remove("is-interactive");
      return;
    }

    const hasActions = Boolean(
      this.callbacks.onAddRow || this.callbacks.onAddColumn || this.callbacks.onAskAI
    );
    if (this.allRows.length === 0 && !this.readOnly && hasActions) {
      this.emptyEl.classList.add("is-interactive");
      this.emptyEl.innerHTML = `
        <div class="grid-empty-card">
          <div class="grid-empty-title">这张智能表还没有数据</div>
          <p class="grid-empty-desc">可直接录入第一行、添加字段列，或让 AI 按你的场景一键生成表头与示例数据。</p>
          <div class="grid-empty-actions">
            ${
              this.callbacks.onAddRow
                ? `<button class="grid-empty-btn primary" type="button" data-empty-action="add-row">+ 添加第一行</button>`
                : ""
            }
            ${
              this.callbacks.onAddColumn
                ? `<button class="grid-empty-btn" type="button" data-empty-action="add-col">+ 新增字段列</button>`
                : ""
            }
            ${
              this.callbacks.onAskAI
                ? `<button class="grid-empty-btn accent" type="button" data-empty-action="ask-ai">⌘J 让 AI 生成表结构</button>`
                : ""
            }
          </div>
        </div>
      `;
    } else if (this.allRows.length > 0 && this.callbacks.onClearFilters) {
      this.emptyEl.classList.add("is-interactive");
      this.emptyEl.innerHTML = `
        <div class="grid-empty-card is-compact">
          <div class="grid-empty-title">没有匹配的行</div>
          <p class="grid-empty-desc">调整搜索关键词或清空当前筛选条件即可恢复显示。</p>
          <div class="grid-empty-actions">
            <button class="grid-empty-btn" type="button" data-empty-action="clear-filter">清空搜索</button>
          </div>
        </div>
      `;
    } else {
      this.emptyEl.classList.remove("is-interactive");
      this.emptyEl.textContent = "当前视图没有匹配的行";
    }
    this.emptyEl.classList.remove("hidden");
  }

  private renderAll(): void {
    const width = this.totalWidth();
    const summaryHeight = this.rows.length > 0 ? 32 : 0;
    const height = HEADER_HEIGHT + this.rows.length * ROW_HEIGHT + summaryHeight;
    this.canvasEl.style.width = `${width}px`;
    this.canvasEl.style.height = `${Math.max(height, HEADER_HEIGHT + 1)}px`;
    this.rowsEl.style.top = `${HEADER_HEIGHT}px`;
    this.renderEmptyState();
    this.renderSummaryFooter();
    this.root.setAttribute("aria-rowcount", String(this.rows.length));
    this.renderVisible(true);
  }

  private renderSummaryFooter(): void {
    if (this.rows.length === 0) {
      this.summaryEl.classList.add("hidden");
      this.summaryEl.innerHTML = "";
      return;
    }
    const modeLabels: Record<string, string> = {
      sum: "求和",
      avg: "均值",
      max: "最大",
      min: "最小",
      count: "计数",
    };
    const cells = [
      `<div class="grid-summary-cell row-index" title="当前可见行数">${this.rows.length}</div>`,
      ...this.columns.map((column, idx) => {
        const w = this.effectiveColWidth(column);
        const sticky = idx === 0 ? " sticky-col" : "";
        const isNumLike = ["number", "currency", "formula", "rollup"].includes(column.type);
        if (!isNumLike) {
          return `<div class="grid-summary-cell${sticky}" style="width:${w}px"></div>`;
        }
        const nums: number[] = [];
        for (const r of this.rows) {
          const n = asNumber(String(r[column.column_id] ?? "").replace(/[¥￥,\s]/g, ""));
          if (n !== null) nums.push(n);
        }
        if (nums.length === 0) {
          return `<div class="grid-summary-cell${sticky}" style="width:${w}px"></div>`;
        }
        const mode = this.summaryModes.get(column.column_id) ?? "sum";
        let val = 0;
        if (mode === "sum") val = nums.reduce((a, b) => a + b, 0);
        else if (mode === "avg") val = nums.reduce((a, b) => a + b, 0) / nums.length;
        else if (mode === "max") val = Math.max(...nums);
        else if (mode === "min") val = Math.min(...nums);
        else val = nums.length;
        const formatted =
          mode === "count"
            ? String(val)
            : column.type === "currency"
              ? `¥${val.toLocaleString("zh-CN", { maximumFractionDigits: 2 })}`
              : val.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
        return `<button type="button" class="grid-summary-cell is-numeric${sticky}" data-summary-col="${escapeHtml(
          column.column_id
        )}" style="width:${w}px" title="点击切换聚合方式（求和/均值/最大/最小/计数）"><span class="summary-mode">${modeLabels[mode]}</span><span class="summary-val">${escapeHtml(formatted)}</span></button>`;
      }),
    ];
    this.summaryEl.innerHTML = `<div class="grid-summary-row">${cells.join("")}</div>`;
    this.summaryEl.style.top = `${HEADER_HEIGHT + this.rows.length * ROW_HEIGHT}px`;
    this.summaryEl.classList.remove("hidden");
  }

  private renderVisible(force: boolean): void {
    this.closeSelectMenu();
    const range = computeVisibleRange({
      scrollTop: this.scrollEl.scrollTop,
      viewportHeight: this.scrollEl.clientHeight,
      rowHeight: ROW_HEIGHT,
      headerHeight: HEADER_HEIGHT,
      totalRows: this.rows.length,
      overscan: OVERSCAN,
    });
    if (!force && range.start === this.start && range.end === this.end) return;
    this.start = range.start;
    this.end = range.end;
    const rows = this.rows.slice(range.start, range.end);
    const bounds = this.selectionBounds();
    this.rowsEl.innerHTML = rows
      .map((row, index) => this.renderRow(row, range.start + index, bounds))
      .join("");
  }

  private relationDisplay(column: SheetColumn, value: unknown): string {
    const targets = this.relationTargets[column.column_id] ?? [];
    const ids = Array.isArray(value)
      ? value.map((item) => rawCellText(item)).filter(Boolean)
      : value && typeof value === "object" && "row_id" in (value as object)
        ? [rawCellText((value as { row_id?: unknown }).row_id)]
        : rawCellText(value)
            .split(/[、,，]/)
            .filter(Boolean);
    if (ids.length === 0) return "";
    const labels = ids.map((rowId) => {
      const target = targets.find((item) => item.row_id === rowId);
      return target?.display || rowId;
    });
    return labels.join("、");
  }

  private renderRow(
    row: SheetRow,
    absoluteIndex: number,
    bounds?: {
      rowStart: number;
      rowEnd: number;
      columnStart: number;
      columnEnd: number;
    } | null
  ): string {
    const indexCell = `<div class="grid-cell row-index" data-role="open-row" data-row-id="${escapeHtml(
      row.row_id
    )}" role="gridcell" title="打开行详情">${absoluteIndex + 1}</div>`;
    const cells = this.columns.map((column, columnIndex) => {
      const value = row[column.column_id];
      const rendered =
        column.type === "relation"
          ? this.relationDisplay(column, value)
          : formatCellValue(value, column);
      const selected =
        Boolean(bounds) &&
        absoluteIndex >= (bounds?.rowStart ?? 0) &&
        absoluteIndex <= (bounds?.rowEnd ?? -1) &&
        columnIndex >= (bounds?.columnStart ?? 0) &&
        columnIndex <= (bounds?.columnEnd ?? -1);
      const active =
        this.activeCell?.rowId === row.row_id &&
        this.activeCell?.columnId === column.column_id;
      const annotations = Array.isArray(row.annotations)
        ? (row.annotations as Array<Record<string, unknown>>).filter(
            (item) => item && item.column_id === column.column_id
          )
        : [];
      const classes = [
        "grid-cell",
        `type-${column.type}`,
        columnIndex === 0 ? "sticky-col" : "",
        selected ? "is-selected" : "",
        active ? "is-active" : "",
        annotations.length > 0 ? "has-annotation" : "",
        this.proposedCells.has(`${row.row_id}!${column.column_id}`)
          ? "is-proposed"
          : "",
      ]
        .filter(Boolean)
        .join(" ");
      const cellAttachments = attachmentItems(value);
      let content = escapeHtml(rendered);
      if (column.type === "attachment" || cellAttachments.length > 0) {
        const visibleChips = cellAttachments.slice(0, 2).map((att) => {
          const sizeText = formatAttachmentSize(att.size);
          const tip = sizeText ? `点击打开附件：${att.name} (${sizeText})` : `点击打开附件：${att.name}`;
          return `<button type="button" class="cell-att-chip" data-open-attachment="${escapeHtml(
            att.asset_id
          )}" data-attachment-name="${escapeHtml(att.name)}" title="${escapeHtml(
            tip
          )}">${attachmentIconSvg(att)}<span class="cell-att-name">${escapeHtml(
            att.name
          )}</span></button>`;
        });
        const moreBadge =
          cellAttachments.length > 2
            ? `<button type="button" class="cell-att-more" data-role="open-row" data-row-id="${escapeHtml(
                row.row_id
              )}" title="查看全部 ${cellAttachments.length} 个附件">+${cellAttachments.length - 2}</button>`
            : "";
        const uploadBtn =
          column.type === "attachment" && !this.readOnly
            ? cellAttachments.length === 0
              ? `<button type="button" class="cell-att-add is-empty" data-upload-attachment="${escapeHtml(
                  row.row_id
                )}" data-attachment-column="${escapeHtml(
                  column.column_id
                )}" title="上传附件">+ 添加附件</button>`
              : `<button type="button" class="cell-att-add is-compact" data-upload-attachment="${escapeHtml(
                  row.row_id
                )}" data-attachment-column="${escapeHtml(
                  column.column_id
                )}" title="继续添加附件" aria-label="添加附件">+</button>`
            : "";
        content = `<span class="cell-attachments-wrap">${visibleChips.join("")}${moreBadge}${uploadBtn}</span>`;
      } else if (column.type === "ai") {
        content = `<span class="cell-ai-badge">AI</span>${content}`;
      } else if (column.type === "wikilink" || column.type === "doc") {
        const rawTarget = rawCellText(value).trim();
        const linkBody = rawTarget.replace(/^\[\[|\]\]$/g, "").trim();
        const pipeIndex = linkBody.indexOf("|");
        const docPath = (pipeIndex >= 0 ? linkBody.slice(0, pipeIndex) : linkBody).trim();
        const docLabel = (pipeIndex >= 0 ? linkBody.slice(pipeIndex + 1) : linkBody).trim() || docPath;
        content = docPath
          ? `<button type="button" class="cell-link cell-doc-chip" data-doc-target="${escapeHtml(docPath)}" title="点击预览关联活文档">${escapeHtml(docLabel)}</button>`
          : `<span class="cell-link">${content}</span>`;
      } else if (column.type === "url") {
        content = `<span class="cell-url">${content}</span>`;
      } else if (column.type === "checkbox") {
        content = `<span class="checkbox-mark">${content}</span>`;
      } else if (column.type === "formula") {
        content = `<span class="cell-formula">${content}</span>`;
      } else if (column.type === "select") {
        const isStatusCol =
          this.isTaskSheet && (column.column_id === "status" || column.name === "状态");
        if (isStatusCol) {
          const isPending = this.pendingTaskRowIds.has(row.row_id);
          const actionBtn = !this.readOnly
            ? renderTaskActionButton(row, value, isPending)
            : "";
          const pillHtml = rendered
            ? `<span class="cell-pill pill-${pillPaletteTone(rendered)}"><span class="pill-dot"></span>${escapeHtml(rendered)}</span>`
            : `<span class="cell-pill pill-neutral is-placeholder">待设状态</span>`;
          content = `<span class="cell-status-action-wrap">${actionBtn}${pillHtml}</span>`;
        } else if (rendered) {
          const isSecondaryTaskAttr =
            this.isTaskSheet &&
            (column.column_id === "exec_mode" ||
              column.name === "执行方式" ||
              column.column_id === "approval_policy" ||
              column.name === "交付策略");
          const tone = isSecondaryTaskAttr ? "neutral" : pillPaletteTone(rendered);
          content = `<span class="cell-pill pill-${tone}"><span class="pill-dot"></span>${escapeHtml(rendered)}</span>`;
        }
      } else if (column.type === "multi_select" && rendered) {
        const tags = Array.isArray(value)
          ? value.map(rawCellText).filter(Boolean)
          : rendered.split(/[、,，]/).map((s) => s.trim()).filter(Boolean);
        content = `<span class="cell-pills-wrap">${tags
          .slice(0, 4)
          .map((t) => `<span class="cell-pill pill-${pillPaletteTone(t)}">${escapeHtml(t)}</span>`)
          .join("")}${tags.length > 4 ? `<span class="cell-pill pill-neutral">+${tags.length - 4}</span>` : ""}</span>`;
      }
      return `<div class="${classes}" role="gridcell" data-row-id="${escapeHtml(
        row.row_id
      )}" data-column-id="${escapeHtml(
        column.column_id
      )}" style="width:${this.effectiveColWidth(column)}px" title="${escapeHtml(
        rendered
      )}"><span class="cell-text">${content}</span>${
        annotations.length > 0
          ? `<span class="annotation-dot" title="${escapeHtml(
              annotations
                .map((item) => String(item.note ?? ""))
                .filter(Boolean)
                .join(" / ")
            )}"></span>`
          : ""
      }</div>`;
    });
    const rowClasses = [
      "grid-row",
      this.selectedRowId === row.row_id ? "is-row-selected" : "",
      this.proposedRows.has(row.row_id) ? "is-proposed-delete" : "",
    ]
      .filter(Boolean)
      .join(" ");
    return `<div class="${rowClasses}" role="row" data-row-id="${escapeHtml(
      row.row_id
    )}" style="top:${absoluteIndex * ROW_HEIGHT}px;height:${ROW_HEIGHT}px">${indexCell}${cells.join("")}</div>`;
  }
}
