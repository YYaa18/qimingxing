import { columnWidth, formatCellValue, rawCellText } from "./format";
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

  getRows(): SheetRow[] {
    return this.rows;
  }

  getColumns(): SheetColumn[] {
    return this.columns;
  }

  getSelection(): SheetSelection {
    if (!this.activeCell) {
      return { row_ids: [], column_ids: [], cell_range: "", selected_text: "" };
    }
    const row = this.allRows.find((item) => item.row_id === this.activeCell?.rowId);
    const column = this.columns.find(
      (item) => item.column_id === this.activeCell?.columnId
    );
    const selectedText =
      row && column ? formatCellValue(row[column.column_id], column) : "";
    return {
      row_ids: [this.activeCell.rowId],
      column_ids: [this.activeCell.columnId],
      cell_range: `${this.activeCell.rowId}!${this.activeCell.columnId}`,
      selected_text: selectedText,
    };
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
      this.activeCell = { rowId, columnId };
      this.selectedRowId = rowId;
      this.rowsEl
        .querySelectorAll(".grid-cell.is-selected")
        .forEach((node) => node.classList.remove("is-selected"));
      this.rowsEl
        .querySelectorAll(".grid-row.is-row-selected")
        .forEach((node) => node.classList.remove("is-row-selected"));
      cell.classList.add("is-selected");
      cell.closest(".grid-row")?.classList.add("is-row-selected");
      this.emitSelection();
    });

    this.rowsEl.addEventListener("dblclick", (event) => {
      const target = event.target as HTMLElement;
      const cell = target.closest<HTMLElement>(".grid-cell[data-column-id]");
      if (cell) {
        event.preventDefault();
        this.beginEdit(cell.dataset.rowId ?? "", cell.dataset.columnId ?? "");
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
        this.moveActive(1, 0);
        break;
      case "ArrowUp":
        event.preventDefault();
        this.moveActive(-1, 0);
        break;
      case "ArrowLeft":
        event.preventDefault();
        this.moveActive(0, -1);
        break;
      case "ArrowRight":
        event.preventDefault();
        this.moveActive(0, 1);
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

  private moveActive(rowDelta: number, columnDelta: number): void {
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
    this.activeCell = { rowId: row.row_id, columnId: column.column_id };
    this.selectedRowId = row.row_id;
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
      this.selectedRowId = "";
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

  private totalWidth(): number {
    return (
      INDEX_WIDTH +
      this.columns.reduce((sum, column) => sum + columnWidth(column), 0)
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
          `${column.name} · ${column.type}`
        )}">
          <span class="header-name">${escapeHtml(column.name)}</span>
          <span class="sort-indicator">${marker}</span>
        </div>`;
      }),
    ];
    this.headerEl.innerHTML = `<div class="grid-header-row">${cells.join("")}</div>`;
  }

  private renderAll(): void {
    const width = this.totalWidth();
    const height = HEADER_HEIGHT + this.rows.length * ROW_HEIGHT;
    this.canvasEl.style.width = `${width}px`;
    this.canvasEl.style.height = `${Math.max(height, HEADER_HEIGHT + 1)}px`;
    this.rowsEl.style.top = `${HEADER_HEIGHT}px`;
    this.emptyEl.classList.toggle("hidden", this.rows.length > 0);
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
    this.rowsEl.innerHTML = rows
      .map((row, index) => this.renderRow(row, range.start + index))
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

  private renderRow(row: SheetRow, absoluteIndex: number): string {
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
