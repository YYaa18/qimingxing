import { columnWidth, fieldTypeLabel, formatCellValue, rawCellText } from "./format";
import { normalizeTone } from "./views";
import type {
  RelationTarget,
  SheetColumn,
  SheetFilter,
  SheetPayload,
  SheetRow,
  SheetSelection,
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
  onAskAI?: (prefill?: string) => void;
  onClearFilters?: () => void;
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
  private readonly emptyEl: HTMLElement;
  private columns: SheetColumn[] = [];
  private allRows: SheetRow[] = [];
  private rows: SheetRow[] = [];
  private filters: SheetFilter[] = [];
  private search = "";
  private sort: { columnId: string; direction: "asc" | "desc" } | null = null;
  private activeCell: { rowId: string; columnId: string } | null = null;
  private selectionAnchor: { rowId: string; columnId: string } | null = null;
  private selecting = false;
  private selectedRowId = "";
  private readOnly = false;
  private relationTargets: Record<string, RelationTarget[]> = {};
  private proposedCells = new Set<string>();
  private proposedRows = new Set<string>();
  private start = -1;
  private end = -1;
  private frame = 0;
  private resizeObserver: ResizeObserver | null = null;

  constructor(root: HTMLElement, callbacks: GridCallbacks) {
    this.root = root;
    this.callbacks = callbacks;
    this.root.classList.add("sheet-grid");
    this.root.innerHTML = `
      <div class="grid-scroll" tabindex="0" role="grid" aria-label="智能表格">
        <div class="grid-canvas">
          <div class="grid-header"></div>
          <div class="grid-rows"></div>
        </div>
      </div>
      <div class="grid-empty hidden">当前视图没有匹配的行</div>
    `;
    this.scrollEl = this.requireElement(".grid-scroll");
    this.canvasEl = this.requireElement(".grid-canvas");
    this.headerEl = this.requireElement(".grid-header");
    this.rowsEl = this.requireElement(".grid-rows");
    this.emptyEl = this.requireElement(".grid-empty");
    this.bindEvents();
  }

  setData(payload: SheetPayload): void {
    this.columns = Array.isArray(payload.schema?.columns) ? payload.schema.columns : [];
    this.allRows = Array.isArray(payload.rows) ? payload.rows : [];
    this.filters = [];
    this.search = "";
    this.sort = null;
    this.activeCell = null;
    this.selectionAnchor = null;
    this.selecting = false;
    this.selectedRowId = "";
    this.readOnly = Boolean(payload.read_only);
    this.relationTargets = payload.relation_targets ?? {};
    this.proposedCells = new Set<string>();
    this.proposedRows = new Set<string>();
    this.scrollEl.scrollTop = 0;
    this.renderHeader();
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
    this.resizeObserver?.disconnect();
    this.root.innerHTML = "";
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

    this.headerEl.addEventListener("click", (event) => {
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

    this.scrollEl.addEventListener("keydown", (event) => this.handleKeyDown(event));

    this.resizeObserver = new ResizeObserver(() => this.renderVisible(true));
    this.resizeObserver.observe(this.root);
  }

  private isEditing(): boolean {
    return Boolean(this.rowsEl.querySelector(".cell-editor"));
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
    if (column.type === "attachment") return;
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
    let editor: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;
    if (column.type === "relation") {
      const select = document.createElement("select");
      select.className = "cell-editor";
      const targets = this.relationTargets[columnId] ?? [];
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = "未关联";
      select.appendChild(blank);
      const currentIds = Array.isArray(value)
        ? value.map((item) => rawCellText(item))
        : [rawCellText(value)];
      const currentId = currentIds[0] ?? "";
      const visibleTargets = targets.slice(0, 500);
      for (const target of visibleTargets) {
        const option = document.createElement("option");
        option.value = target.row_id;
        option.textContent = target.display || target.row_id;
        select.appendChild(option);
      }
      if (currentId && !visibleTargets.some((target) => target.row_id === currentId)) {
        const option = document.createElement("option");
        option.value = currentId;
        option.textContent = currentId;
        select.appendChild(option);
      }
      select.value = currentId;
      editor = select;
    } else if (column.type === "select") {
      const select = document.createElement("select");
      select.className = "cell-editor";
      const options = Array.isArray(column.options) ? [...column.options] : [];
      if (original && !options.includes(original)) options.unshift(original);
      for (const option of options) {
        const node = document.createElement("option");
        node.value = option;
        node.textContent = option;
        select.appendChild(node);
      }
      select.value = original;
      editor = select;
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
      this.renderVisible(true);
    };
    const commit = (): void => {
      if (done) return;
      done = true;
      const raw = editor.value;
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

    editor.addEventListener("blur", commit);
    if (editor instanceof HTMLSelectElement) {
      editor.addEventListener("change", commit);
    }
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
    cell.innerHTML = "";
    cell.appendChild(editor);
    editor.focus();
    if (editor instanceof HTMLInputElement) editor.select();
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
    let rows = filterRowsByFilters(this.allRows, this.columns, this.filters);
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

  private totalWidth(): number {
    return (
      INDEX_WIDTH +
      this.columns.reduce((sum, column) => sum + columnWidth(column), 0) +
      (this.hasAddColumnButton() ? 96 : 0)
    );
  }

  private renderHeader(): void {
    const sortColumn = this.sort?.columnId ?? "";
    const sortMark = this.sort?.direction === "desc" ? "↓" : "↑";
    const cells = [
      `<div class="grid-header-cell row-index" role="columnheader">#</div>`,
      ...this.columns.map((column, index) => {
        const width = columnWidth(column);
        const sticky = index === 0 ? " sticky-col" : "";
        const marker = sortColumn === column.column_id ? sortMark : "";
        return `<div class="grid-header-cell${sticky}" role="columnheader" data-column-id="${escapeHtml(
          column.column_id
        )}" style="width:${width}px" title="${escapeHtml(
          `${column.name} · ${fieldTypeLabel(column.type)}${
            this.readOnly ? "" : "（单击排序，双击编辑）"
          }`
        )}">
          <span class="header-name">${escapeHtml(column.name)}</span>
          <span class="sort-indicator">${marker}</span>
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
    const height = HEADER_HEIGHT + this.rows.length * ROW_HEIGHT;
    this.canvasEl.style.width = `${width}px`;
    this.canvasEl.style.height = `${Math.max(height, HEADER_HEIGHT + 1)}px`;
    this.rowsEl.style.top = `${HEADER_HEIGHT}px`;
    this.renderEmptyState();
    this.root.setAttribute("aria-rowcount", String(this.rows.length));
    this.renderVisible(true);
  }

  private renderVisible(force: boolean): void {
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
      let content = escapeHtml(rendered);
      if (column.type === "ai") {
        content = `<span class="cell-ai-badge">AI</span>${content}`;
      } else if (column.type === "wikilink") {
        content = `<span class="cell-link">${content}</span>`;
      } else if (column.type === "url") {
        content = `<span class="cell-url">${content}</span>`;
      } else if (column.type === "checkbox") {
        content = `<span class="checkbox-mark">${content}</span>`;
      } else if (column.type === "formula") {
        content = `<span class="cell-formula">${content}</span>`;
      } else if (column.type === "select" && rendered) {
        const tone = normalizeTone(rendered);
        const isStatusLike =
          tone !== "neutral" ||
          /状态|阶段|status|stage/i.test(`${column.column_id} ${column.name}`);
        if (isStatusLike) {
          content = `<span class="cell-status-wrap"><span class="tone-dot tone-${tone}"></span><span>${content}</span></span>`;
        }
      }
      return `<div class="${classes}" role="gridcell" data-row-id="${escapeHtml(
        row.row_id
      )}" data-column-id="${escapeHtml(
        column.column_id
      )}" style="width:${columnWidth(column)}px" title="${escapeHtml(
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
