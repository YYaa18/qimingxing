import {
  cellKey,
  colToLetters,
  normalizeRange,
  rangeToA1,
  rcToA1,
  type CellCoord,
  type CellRange,
  type CellStyle,
  type MergeIndex,
  type WorkbookSheet,
} from "./model";
import { formatDisplayValue, type IFormulaEngine } from "./formula_adapter";
import { attachmentIconSvg, attachmentItems, formatAttachmentSize } from "../format";

export interface GridRendererCallbacks {
  onSelect: (range: CellRange) => void;
  onEditCommit: (r: number, c: number, rawInput: string) => void;
  onColResize: (col: number, width: number) => void;
  onFillRange?: (source: CellRange, target: CellRange) => void;
  onOpenDoc?: (docPath: string, title: string) => void;
  onOpenAttachment?: (assetId: string, name: string) => void;
  onContextMenu?: (
    e: MouseEvent,
    target: { kind: "cell" | "row" | "col"; r: number; c: number },
  ) => void;
}

const DEFAULT_COL_WIDTH = 112;
const DEFAULT_ROW_HEIGHT = 28;
const ROW_HEADER_WIDTH = 44;

export class WorkbookGridRenderer {
  private readonly host: HTMLElement;
  private readonly callbacks: GridRendererCallbacks;
  private readonly formulaBar: HTMLDivElement;
  private readonly addressBadge: HTMLSpanElement;
  private readonly formulaInput: HTMLInputElement;
  private readonly scrollWrap: HTMLDivElement;

  private sheet: WorkbookSheet | null = null;
  private styles: Record<string, CellStyle> = {};
  private mergeIndex: MergeIndex | null = null;
  private formulaEngine: IFormulaEngine | null = null;
  private readOnly = false;
  private selection: CellRange = { r1: 0, c1: 0, r2: 0, c2: 0 };
  private anchor: CellCoord = { r: 0, c: 0 };
  private dragMode: "none" | "cell" | "col" | "row" = "none";
  private headerAnchor = 0;
  private filling = false;
  private fillSource: CellRange | null = null;
  private fillTarget: CellRange | null = null;
  private highlights: CellRange[] = [];
  private searchQuery = "";
  private editingCoord: CellCoord | null = null;

  constructor(container: HTMLElement, callbacks: GridRendererCallbacks) {
    this.host = document.createElement("div");
    this.host.className = "wb-grid-host";
    this.callbacks = callbacks;

    this.formulaBar = document.createElement("div");
    this.formulaBar.className = "wb-formula-bar";

    this.addressBadge = document.createElement("span");
    this.addressBadge.className = "wb-address-badge";
    this.addressBadge.textContent = "A1";

    const fxLabel = document.createElement("span");
    fxLabel.className = "wb-fx-label";
    fxLabel.textContent = "fx";

    this.formulaInput = document.createElement("input");
    this.formulaInput.type = "text";
    this.formulaInput.className = "wb-formula-input";
    this.formulaInput.placeholder = "输入数值、文本或公式（如 =SUM(B2:B10)）…";
    this.formulaInput.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") {
        e.preventDefault();
        this.commitFormulaBar();
      } else if (e.key === "Escape") {
        e.preventDefault();
        this.syncFormulaBar();
        this.formulaInput.blur();
        this.scrollWrap.focus({ preventScroll: true });
      }
    });

    this.formulaBar.append(this.addressBadge, fxLabel, this.formulaInput);

    this.scrollWrap = document.createElement("div");
    this.scrollWrap.className = "wb-scroll-wrap";
    this.scrollWrap.tabIndex = 0;

    this.host.append(this.formulaBar, this.scrollWrap);
    container.appendChild(this.host);

    window.addEventListener("mouseup", this.handleWindowMouseUp);
    this.scrollWrap.addEventListener("keydown", this.handleKeyDown);
  }

  getSelection(): CellRange {
    return normalizeRange(this.selection);
  }

  setHighlights(ranges: CellRange[]): void {
    this.highlights = ranges.map(normalizeRange);
    this.renderGrid();
    if (this.highlights.length > 0) {
      this.scrollToCell(this.highlights[0].r1, this.highlights[0].c1);
    }
  }

  setSearchQuery(query: string): void {
    this.searchQuery = query.trim().toLowerCase();
    this.renderGrid();
  }

  setSelection(
    range: CellRange,
    options?: { preserveAnchor?: boolean; expandMerges?: boolean },
  ): void {
    const shouldExpand = options?.expandMerges !== false;
    const norm =
      shouldExpand && this.mergeIndex
        ? this.mergeIndex.expandRange(range)
        : normalizeRange(range);
    this.selection = norm;
    if (!options?.preserveAnchor) {
      this.anchor = { r: norm.r1, c: norm.c1 };
    }
    this.updateSelectionVisuals();
    this.syncFormulaBar();
    this.callbacks.onSelect(norm);
  }

  render(
    sheet: WorkbookSheet,
    styles: Record<string, CellStyle>,
    mergeIndex: MergeIndex,
    formulaEngine: IFormulaEngine,
    readOnly: boolean,
  ): void {
    this.sheet = sheet;
    this.styles = styles;
    this.mergeIndex = mergeIndex;
    this.formulaEngine = formulaEngine;
    this.readOnly = readOnly;
    this.formulaInput.disabled = readOnly;
    this.renderGrid();
    this.syncFormulaBar();
  }

  getDisplayText(r: number, c: number): string {
    if (!this.sheet || !this.formulaEngine) return "";
    const cell = this.sheet.cells[cellKey(r, c)];
    if (!cell) return "";
    const val = cell.f
      ? this.formulaEngine.evaluateCell(this.sheet.sheet_id, r, c)
      : cell.v;
    const atts = attachmentItems(val);
    if (atts.length > 0) {
      return atts.map((item) => item.name).join("、");
    }
    return formatDisplayValue(val, cell.fmt);
  }

  private renderGrid(): void {
    if (!this.sheet || !this.mergeIndex) return;
    const sheet = this.sheet;
    const mergeIndex = this.mergeIndex;

    const colWidths: number[] = [];
    const colOffsets: number[] = [0];
    for (let c = 0; c < sheet.col_count; c += 1) {
      const w = sheet.col_widths[String(c)] ?? DEFAULT_COL_WIDTH;
      colWidths.push(w);
      colOffsets.push(colOffsets[c] + w);
    }

    const rowHeights: number[] = [];
    const rowOffsets: number[] = [0];
    for (let r = 0; r < sheet.row_count; r += 1) {
      const h = sheet.row_heights[String(r)] ?? DEFAULT_ROW_HEIGHT;
      rowHeights.push(h);
      rowOffsets.push(rowOffsets[r] + h);
    }

    const table = document.createElement("table");
    table.className = "wb-table";

    const colgroup = document.createElement("colgroup");
    const cornerCol = document.createElement("col");
    cornerCol.style.width = `${ROW_HEADER_WIDTH}px`;
    colgroup.appendChild(cornerCol);
    for (let c = 0; c < sheet.col_count; c += 1) {
      const colEl = document.createElement("col");
      colEl.style.width = `${colWidths[c]}px`;
      colgroup.appendChild(colEl);
    }
    table.appendChild(colgroup);

    // Header row (A, B, C...)
    const thead = document.createElement("thead");
    const headTr = document.createElement("tr");
    const cornerTh = document.createElement("th");
    cornerTh.className = "wb-corner-header";
    cornerTh.title = "点击全选当前工作表";
    cornerTh.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      this.scrollWrap.focus({ preventScroll: true });
      this.setSelection(
        { r1: 0, c1: 0, r2: Math.max(0, sheet.row_count - 1), c2: Math.max(0, sheet.col_count - 1) },
        { expandMerges: false },
      );
    });
    headTr.appendChild(cornerTh);

    for (let c = 0; c < sheet.col_count; c += 1) {
      const th = document.createElement("th");
      th.className = "wb-col-header";
      th.textContent = colToLetters(c);
      th.dataset.col = String(c);
      th.title = `点击选中 ${colToLetters(c)} 列（可拖拽多选）`;
      if (c < sheet.frozen.cols) {
        th.classList.add("is-frozen-col");
        th.style.left = `${ROW_HEADER_WIDTH + colOffsets[c]}px`;
      }
      th.addEventListener("mousedown", (e) => {
        if (e.button !== 0) return;
        if ((e.target as HTMLElement).closest(".wb-col-resizer")) return;
        e.preventDefault();
        this.scrollWrap.focus({ preventScroll: true });
        this.dragMode = "col";
        const startCol = e.shiftKey ? this.headerAnchor : c;
        if (!e.shiftKey) this.headerAnchor = c;
        this.setSelection(
          { r1: 0, c1: Math.min(startCol, c), r2: Math.max(0, sheet.row_count - 1), c2: Math.max(startCol, c) },
          { preserveAnchor: e.shiftKey, expandMerges: false },
        );
      });
      th.addEventListener("mouseenter", () => {
        if (this.dragMode !== "col") return;
        this.setSelection(
          {
            r1: 0,
            c1: Math.min(this.headerAnchor, c),
            r2: Math.max(0, sheet.row_count - 1),
            c2: Math.max(this.headerAnchor, c),
          },
          { preserveAnchor: true, expandMerges: false },
        );
      });
      if (!this.readOnly) {
        const resizer = document.createElement("span");
        resizer.className = "wb-col-resizer";
        resizer.title = "拖拽调整列宽，双击自适应内容";
        resizer.addEventListener("mousedown", (e) => this.startColResize(e, c, colWidths[c]));
        resizer.addEventListener("dblclick", (e) => {
          e.preventDefault();
          e.stopPropagation();
          this.autoFitColumn(c);
        });
        th.appendChild(resizer);
      }
      th.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        const sel = this.getSelection();
        const isColSelected =
          sel.r1 === 0 && sel.r2 === Math.max(0, sheet.row_count - 1) && c >= sel.c1 && c <= sel.c2;
        if (!isColSelected) {
          this.setSelection(
            { r1: 0, c1: c, r2: Math.max(0, sheet.row_count - 1), c2: c },
            { expandMerges: false },
          );
        }
        this.callbacks.onContextMenu?.(e, { kind: "col", r: 0, c });
      });
      headTr.appendChild(th);
    }
    thead.appendChild(headTr);
    table.appendChild(thead);

    // Body rows
    const tbody = document.createElement("tbody");
    for (let r = 0; r < sheet.row_count; r += 1) {
      const tr = document.createElement("tr");
      tr.style.height = `${rowHeights[r]}px`;

      const rowTh = document.createElement("th");
      rowTh.className = "wb-row-header";
      rowTh.dataset.row = String(r);
      rowTh.textContent = String(r + 1);
      rowTh.title = `点击选中第 ${r + 1} 行（可拖拽多选）`;
      if (r < sheet.frozen.rows) {
        rowTh.classList.add("is-frozen-row");
        rowTh.style.top = `${DEFAULT_ROW_HEIGHT + rowOffsets[r]}px`;
      }
      rowTh.addEventListener("mousedown", (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        this.scrollWrap.focus({ preventScroll: true });
        this.dragMode = "row";
        const startRow = e.shiftKey ? this.headerAnchor : r;
        if (!e.shiftKey) this.headerAnchor = r;
        this.setSelection(
          { r1: Math.min(startRow, r), c1: 0, r2: Math.max(startRow, r), c2: Math.max(0, sheet.col_count - 1) },
          { preserveAnchor: e.shiftKey, expandMerges: false },
        );
      });
      rowTh.addEventListener("mouseenter", () => {
        if (this.dragMode !== "row") return;
        this.setSelection(
          {
            r1: Math.min(this.headerAnchor, r),
            c1: 0,
            r2: Math.max(this.headerAnchor, r),
            c2: Math.max(0, sheet.col_count - 1),
          },
          { preserveAnchor: true, expandMerges: false },
        );
      });
      rowTh.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        const sel = this.getSelection();
        const isRowSelected =
          sel.c1 === 0 && sel.c2 === Math.max(0, sheet.col_count - 1) && r >= sel.r1 && r <= sel.r2;
        if (!isRowSelected) {
          this.setSelection(
            { r1: r, c1: 0, r2: r, c2: Math.max(0, sheet.col_count - 1) },
            { expandMerges: false },
          );
        }
        this.callbacks.onContextMenu?.(e, { kind: "row", r, c: 0 });
      });
      tr.appendChild(rowTh);

      for (let c = 0; c < sheet.col_count; c += 1) {
        if (mergeIndex.isCovered(r, c)) continue;
        const merge = mergeIndex.getMergeAt(r, c);
        const td = document.createElement("td");
        td.className = "wb-cell";
        td.dataset.r = String(r);
        td.dataset.c = String(c);
        if (merge) {
          td.rowSpan = merge.r2 - merge.r1 + 1;
          td.colSpan = merge.c2 - merge.c1 + 1;
          td.classList.add("is-merged");
        }
        if (r < sheet.frozen.rows) {
          td.classList.add("is-frozen-row");
          td.style.top = `${DEFAULT_ROW_HEIGHT + rowOffsets[r]}px`;
        }
        if (c < sheet.frozen.cols) {
          td.classList.add("is-frozen-col");
          td.style.left = `${ROW_HEADER_WIDTH + colOffsets[c]}px`;
        }

        const cell = sheet.cells[cellKey(r, c)];
        const text = this.getDisplayText(r, c);
        const docRef = resolveCellDocRef(cell, text);
        const cellAtts = attachmentItems(cell?.v);
        if (cellAtts.length > 0) {
          const wrap = document.createElement("span");
          wrap.className = "cell-attachments-wrap";
          for (const att of cellAtts.slice(0, 2)) {
            const chip = document.createElement("button");
            chip.type = "button";
            chip.className = "wb-att-chip";
            chip.dataset.openAttachment = att.asset_id;
            chip.dataset.attachmentName = att.name;
            chip.innerHTML = attachmentIconSvg(att);
            const nameSpan = document.createElement("span");
            nameSpan.className = "cell-att-name";
            nameSpan.textContent = att.name;
            chip.appendChild(nameSpan);
            const sizeLabel = formatAttachmentSize(att.size);
            chip.title = sizeLabel ? `点击打开附件：${att.name} (${sizeLabel})` : `点击打开附件：${att.name}`;
            chip.addEventListener("mousedown", (ev) => ev.stopPropagation());
            chip.addEventListener("click", (ev) => {
              ev.preventDefault();
              ev.stopPropagation();
              this.callbacks.onOpenAttachment?.(att.asset_id, att.name);
            });
            wrap.appendChild(chip);
          }
          if (cellAtts.length > 2) {
            const more = document.createElement("span");
            more.className = "cell-att-more";
            more.textContent = `+${cellAtts.length - 2}`;
            wrap.appendChild(more);
          }
          td.appendChild(wrap);
        } else if (docRef) {
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = "wb-doc-chip";
          chip.dataset.docPath = docRef.path;
          chip.innerHTML = `<svg class="task-doc-icon" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M4.5 2.5h4.75L12.5 5.75V13.5h-8V2.5Z" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linejoin="round"/><path d="M9 2.5V6h3.5M6 8.5h4M6 11h2.8" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg>`;
          const labelSpan = document.createElement("span");
          labelSpan.textContent = docRef.title;
          chip.appendChild(labelSpan);
          chip.title = `点击侧滑预览活文档：${docRef.path}`;
          chip.addEventListener("mousedown", (ev) => ev.stopPropagation());
          chip.addEventListener("click", (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            this.callbacks.onOpenDoc?.(docRef.path, docRef.title);
          });
          td.appendChild(chip);
        } else {
          td.textContent = text;
        }
        if (cell?.f) td.dataset.formula = cell.f;

        if (cell?.s && this.styles[cell.s]) {
          applyStyleToElement(td, this.styles[cell.s]);
        } else if (typeof cell?.v === "number" || (cell?.f && Number.isFinite(Number(text.replace(/[,¥$%]/g, ""))))) {
          td.style.textAlign = "right";
        }

        if (this.searchQuery && text.toLowerCase().includes(this.searchQuery)) {
          td.classList.add("is-search-hit");
        }
        if (this.isHighlighted(r, c, merge)) {
          td.classList.add("is-ai-highlight");
        }

        td.addEventListener("mousedown", (e) => this.handleCellMouseDown(e, r, c));
        td.addEventListener("mouseenter", () => this.handleCellMouseEnter(r, c));
        td.addEventListener("dblclick", () => this.beginInlineEdit(td, r, c));
        td.addEventListener("contextmenu", (e) => {
          e.preventDefault();
          const sel = this.getSelection();
          const inside = r >= sel.r1 && r <= sel.r2 && c >= sel.c1 && c <= sel.c2;
          if (!inside) this.setSelection({ r1: r, c1: c, r2: r, c2: c });
          this.callbacks.onContextMenu?.(e, { kind: "cell", r, c });
        });

        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);

    this.scrollWrap.innerHTML = "";
    this.scrollWrap.appendChild(table);
    this.updateSelectionVisuals();
  }

  private isHighlighted(r: number, c: number, merge: CellRange | null): boolean {
    const box: CellRange = merge ?? { r1: r, c1: c, r2: r, c2: c };
    return this.highlights.some(
      (h) => !(box.r2 < h.r1 || h.r2 < box.r1 || box.c2 < h.c1 || h.c2 < box.c1),
    );
  }

  private handleCellMouseDown(e: MouseEvent, r: number, c: number): void {
    if (e.button !== 0) return;
    const editingSame = this.editingCoord && this.editingCoord.r === r && this.editingCoord.c === c;
    if (editingSame) return;
    e.preventDefault();
    this.scrollWrap.focus({ preventScroll: true });
    this.dragMode = "cell";
    if (e.shiftKey) {
      this.setSelection(
        { r1: this.anchor.r, c1: this.anchor.c, r2: r, c2: c },
        { preserveAnchor: true },
      );
      return;
    }
    this.anchor = { r, c };
    this.setSelection({ r1: r, c1: c, r2: r, c2: c }, { preserveAnchor: true });
  }

  private handleCellMouseEnter(r: number, c: number): void {
    if (this.filling && this.fillSource) {
      const src = this.fillSource;
      const drDown = Math.max(0, r - src.r2);
      const drUp = Math.max(0, src.r1 - r);
      const dcRight = Math.max(0, c - src.c2);
      const dcLeft = Math.max(0, src.c1 - c);
      if (Math.max(drDown, drUp) >= Math.max(dcRight, dcLeft)) {
        this.fillTarget = {
          r1: Math.min(src.r1, r),
          c1: src.c1,
          r2: Math.max(src.r2, r),
          c2: src.c2,
        };
      } else {
        this.fillTarget = {
          r1: src.r1,
          c1: Math.min(src.c1, c),
          r2: src.r2,
          c2: Math.max(src.c2, c),
        };
      }
      this.updateSelectionVisuals();
      return;
    }
    if (this.dragMode !== "cell") return;
    this.setSelection(
      { r1: this.anchor.r, c1: this.anchor.c, r2: r, c2: c },
      { preserveAnchor: true },
    );
  }

  private handleWindowMouseUp = (): void => {
    this.dragMode = "none";
    if (this.filling && this.fillSource && this.fillTarget) {
      const src = this.fillSource;
      const dst = this.fillTarget;
      this.filling = false;
      this.fillSource = null;
      this.fillTarget = null;
      this.callbacks.onFillRange?.(src, dst);
      this.setSelection(dst);
    } else {
      this.filling = false;
      this.fillSource = null;
      this.fillTarget = null;
    }
  };

  private handleKeyDown = (e: KeyboardEvent): void => {
    if (e.isComposing || e.keyCode === 229) return;
    if (this.editingCoord) return;
    if (!this.sheet || !this.mergeIndex) return;
    const sel = this.getSelection();
    if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === "Tab") {
      e.preventDefault();
      let nr = sel.r1;
      let nc = sel.c1;
      if (e.key === "ArrowDown") nr = Math.min(this.sheet.row_count - 1, sel.r2 + 1);
      else if (e.key === "ArrowUp") nr = Math.max(0, sel.r1 - 1);
      else if (e.key === "ArrowRight" || (e.key === "Tab" && !e.shiftKey)) {
        nc = Math.min(this.sheet.col_count - 1, sel.c2 + 1);
      } else if (e.key === "ArrowLeft" || (e.key === "Tab" && e.shiftKey)) {
        nc = Math.max(0, sel.c1 - 1);
      }
      const m = this.mergeIndex.getMergeAt(nr, nc);
      const next: CellRange = m ?? { r1: nr, c1: nc, r2: nr, c2: nc };
      this.setSelection(next);
      return;
    }
    if (e.key === "Enter" && !this.readOnly) {
      e.preventDefault();
      const td = this.findCellElement(sel.r1, sel.c1);
      if (td) this.beginInlineEdit(td, sel.r1, sel.c1);
      return;
    }
    if ((e.key === "Backspace" || e.key === "Delete") && !this.readOnly) {
      e.preventDefault();
      this.callbacks.onEditCommit(sel.r1, sel.c1, "");
    }
  };

  private beginInlineEdit(td: HTMLTableCellElement, r: number, c: number): void {
    if (this.readOnly || !this.sheet) return;
    this.editingCoord = { r, c };
    const cell = this.sheet.cells[cellKey(r, c)];
    const initial = cell?.f ?? (cell?.v !== undefined ? String(cell.v) : "");
    const input = document.createElement("input");
    input.type = "text";
    input.className = "wb-cell-editor";
    input.value = initial;
    td.textContent = "";
    td.classList.add("is-editing");
    td.appendChild(input);
    input.focus();
    input.select();

    let finished = false;
    const commit = (cancel: boolean) => {
      if (finished) return;
      finished = true;
      this.editingCoord = null;
      td.classList.remove("is-editing");
      if (cancel) {
        td.textContent = this.getDisplayText(r, c);
      } else {
        this.callbacks.onEditCommit(r, c, input.value);
      }
    };

    input.addEventListener("blur", () => commit(false));
    input.addEventListener("keydown", (e) => {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") {
        e.preventDefault();
        commit(false);
        this.scrollWrap.focus({ preventScroll: true });
      } else if (e.key === "Escape") {
        e.preventDefault();
        commit(true);
        this.scrollWrap.focus({ preventScroll: true });
      }
    });
  }

  private commitFormulaBar(): void {
    if (this.readOnly) return;
    const sel = this.getSelection();
    this.callbacks.onEditCommit(sel.r1, sel.c1, this.formulaInput.value);
    this.scrollWrap.focus();
  }

  private syncFormulaBar(): void {
    const sel = this.getSelection();
    this.addressBadge.textContent = rangeToA1(sel);
    if (!this.sheet) {
      this.formulaInput.value = "";
      return;
    }
    const cell = this.sheet.cells[cellKey(sel.r1, sel.c1)];
    const atts = attachmentItems(cell?.v);
    this.formulaInput.value =
      cell?.f ??
      (atts.length > 0
        ? atts.map((item) => item.name).join("、")
        : cell?.v !== undefined
          ? String(cell.v)
          : "");
  }

  private updateSelectionVisuals(): void {
    const sel = this.getSelection();
    const fill = this.fillTarget;
    this.scrollWrap.querySelectorAll(".wb-fill-handle").forEach((el) => el.remove());
    this.scrollWrap.querySelectorAll<HTMLElement>("th.wb-col-header").forEach((th) => {
      const col = Number(th.dataset.col);
      th.classList.toggle("is-header-selected", col >= sel.c1 && col <= sel.c2);
    });
    this.scrollWrap.querySelectorAll<HTMLElement>("th.wb-row-header").forEach((th) => {
      const row = Number(th.dataset.row);
      th.classList.toggle("is-header-selected", row >= sel.r1 && row <= sel.r2);
    });
    const cells = this.scrollWrap.querySelectorAll<HTMLTableCellElement>("td.wb-cell");
    let handleHost: HTMLTableCellElement | null = null;
    cells.forEach((td) => {
      const r = Number(td.dataset.r);
      const c = Number(td.dataset.c);
      const r2 = r + (td.rowSpan || 1) - 1;
      const c2 = c + (td.colSpan || 1) - 1;
      const inside = !(r2 < sel.r1 || sel.r2 < r || c2 < sel.c1 || sel.c2 < c);
      td.classList.toggle("is-selected", inside);
      td.classList.toggle("is-active-cell", r === this.anchor.r && c === this.anchor.c);
      const inFill =
        Boolean(fill) &&
        !inside &&
        !(r2 < fill!.r1 || fill!.r2 < r || c2 < fill!.c1 || fill!.c2 < c);
      td.classList.toggle("is-fill-preview", inFill);
      if (inside && r2 === sel.r2 && c2 === sel.c2) {
        handleHost = td;
      }
    });
    if (handleHost && !this.readOnly && !this.editingCoord) {
      const handle = document.createElement("span");
      handle.className = "wb-fill-handle";
      handle.title = "拖拽向下或向右智能填充";
      handle.addEventListener("mousedown", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        this.filling = true;
        this.fillSource = this.getSelection();
        this.fillTarget = this.fillSource;
      });
      (handleHost as HTMLTableCellElement).appendChild(handle);
    }
  }

  private autoFitColumn(col: number): void {
    if (!this.sheet) return;
    let maxChars = 6;
    for (let r = 0; r < this.sheet.row_count; r += 1) {
      const txt = this.getDisplayText(r, col);
      if (!txt) continue;
      let len = 0;
      for (const ch of txt) len += ch.charCodeAt(0) > 255 ? 2 : 1;
      if (len > maxChars) maxChars = len;
    }
    const target = Math.max(72, Math.min(380, Math.round(maxChars * 7.5 + 28)));
    this.callbacks.onColResize(col, target);
    const colEl = this.scrollWrap.querySelectorAll("colgroup col")[col + 1] as HTMLElement | undefined;
    if (colEl) colEl.style.width = `${target}px`;
  }

  private findCellElement(r: number, c: number): HTMLTableCellElement | null {
    return this.scrollWrap.querySelector<HTMLTableCellElement>(
      `td.wb-cell[data-r="${r}"][data-c="${c}"]`,
    );
  }

  private scrollToCell(r: number, c: number): void {
    const td = this.findCellElement(r, c);
    if (td && typeof td.scrollIntoView === "function") {
      td.scrollIntoView({ block: "center", inline: "center", behavior: "smooth" });
    }
  }

  private startColResize(e: MouseEvent, col: number, initialWidth: number): void {
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const onMove = (ev: MouseEvent) => {
      const next = Math.max(48, Math.min(500, initialWidth + (ev.clientX - startX)));
      const colEl = this.scrollWrap.querySelectorAll("colgroup col")[col + 1] as HTMLElement | undefined;
      if (colEl) colEl.style.width = `${next}px`;
    };
    const onUp = (ev: MouseEvent) => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      const finalWidth = Math.max(48, Math.min(500, initialWidth + (ev.clientX - startX)));
      this.callbacks.onColResize(col, finalWidth);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }

  destroy(): void {
    window.removeEventListener("mouseup", this.handleWindowMouseUp);
    this.scrollWrap.removeEventListener("keydown", this.handleKeyDown);
    this.host.remove();
  }
}

function resolveCellDocRef(
  cell: { v?: unknown; doc_ref?: { path?: string; title?: string } } | undefined,
  displayText: string,
): { path: string; title: string } | null {
  if (cell?.doc_ref?.path) {
    const p = String(cell.doc_ref.path).trim();
    if (p) {
      return {
        path: p,
        title: String(cell.doc_ref.title || displayText || p).trim(),
      };
    }
  }
  const raw = displayText.trim();
  const m = raw.match(/^\[\[([^\]\n]+)\]\]$/);
  if (m && !m[1].toLowerCase().startsWith("metric:")) {
    const inner = m[1].trim();
    const pipeIdx = inner.indexOf("|");
    const target = pipeIdx >= 0 ? inner.slice(0, pipeIdx).trim() : inner;
    const label = pipeIdx >= 0 ? inner.slice(pipeIdx + 1).trim() || target : target;
    if (target) {
      const normalized = target.endsWith(".md")
        ? target
        : target.includes("/")
          ? `${target}.md`
          : `topics/${target}.md`;
      return { path: normalized, title: label };
    }
  }
  return null;
}

function applyStyleToElement(el: HTMLElement, style: CellStyle): void {
  if (style.bold) el.style.fontWeight = "600";
  if (style.italic) el.style.fontStyle = "italic";
  const deco: string[] = [];
  if (style.underline) deco.push("underline");
  if (style.strike) deco.push("line-through");
  if (deco.length > 0) el.style.textDecoration = deco.join(" ");
  if (style.fontSize) el.style.fontSize = `${style.fontSize}px`;
  if (style.color) el.style.color = style.color;
  if (style.bg) el.style.backgroundColor = style.bg;
  if (style.align) el.style.textAlign = style.align;
  if (style.valign) el.style.verticalAlign = style.valign;
  if (style.wrap) el.style.whiteSpace = "pre-wrap";
  if (style.border === "all") el.classList.add("wb-border-all");
  else if (style.border === "bottom") el.classList.add("wb-border-bottom");
  else if (style.border === "double-bottom") el.classList.add("wb-border-double-bottom");
}
